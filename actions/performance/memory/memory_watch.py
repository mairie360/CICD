#!/usr/bin/env python3
"""Memory of the containers of a k6 run.

`sample` runs in the background while the consumer's `performance_test.sh` runs: twice a
second it lists the containers (`docker ps`) and reads the memory of each from its cgroup (the
figure `docker stats` shows, `docker stats` itself only when the cgroup cannot be read, since one
call takes a second or two and a short-lived container slipped between two of them), caps the
container of the image under test at
its budget the first time it sees it (`docker update --memory`, the limit the chart gives the
pod) and keeps the peak of every container, and whether the one under test was OOM-killed, in a
JSON state file. `report` reads that file, writes the peaks to the job summary and exits 1 when
the service under test went over its budget, was OOM-killed, was never seen or never measured.

Standard library only: it runs on the bare GitHub runner.
"""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time

UNITS = {
    "b": 1 / (1024 * 1024),
    "kb": 1000 / (1024 * 1024),
    "kib": 1 / 1024,
    "mb": 1000 * 1000 / (1024 * 1024),
    "mib": 1,
    "gb": 1000 ** 3 / (1024 * 1024),
    "gib": 1024,
}
CGROUP_ROOT = "/sys/fs/cgroup"
MIB = 1024 * 1024
SIZE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]+)\s*$")


def to_mib(size):
    """`123.4MiB` (the used part of a `docker stats` MemUsage) in MiB, None when unreadable."""
    match = SIZE.match(size or "")
    if not match:
        return None
    factor = UNITS.get(match.group(2).lower())
    return None if factor is None else float(match.group(1)) * factor


def used_mib(mem_usage):
    """The used part of `docker stats`' MemUsage (`123.4MiB / 7.6GiB`)."""
    return to_mib((mem_usage or "").split("/")[0])


def cgroup_usage_mib(cid, root=CGROUP_ROOT):
    """Memory used by a running container, read from its cgroup v2: `memory.current` minus the
    `inactive_file` of `memory.stat`, the figure `docker stats` shows. Both layouts of dockerd are
    tried (systemd driver, the GitHub runners', then cgroupfs). None when unreadable (cgroup v1,
    container already gone)."""
    for directory in (f"{root}/system.slice/docker-{cid}.scope", f"{root}/docker/{cid}"):
        try:
            with open(f"{directory}/memory.current", encoding="utf-8") as handle:
                current = int(handle.read().strip())
        except (OSError, ValueError):
            continue
        inactive = 0
        try:
            with open(f"{directory}/memory.stat", encoding="utf-8") as handle:
                for line in handle:
                    key, _, value = line.partition(" ")
                    if key == "inactive_file":
                        inactive = int(value.strip())
                        break
        except (OSError, ValueError):
            pass
        return max(current - inactive, 0) / MIB
    return None


def is_target(image, target):
    """Whether a container runs the image under test (`docker ps` may drop `docker.io/`)."""
    if not target:
        return False
    strip = lambda ref: ref[len("docker.io/"):] if ref.startswith("docker.io/") else ref
    return strip(image) == strip(target)


def record(state, name, image, mib, target):
    """Keeps the peak of a container, by name: a stack started again (one per module) under the
    same name adds up to one row holding the highest peak."""
    entry = state["containers"].setdefault(name, {"image": image, "peak_mib": 0.0})
    if is_target(image, target):
        entry["target"] = True
    entry["measured"] = entry.get("measured", False) or mib is not None
    if mib is not None:
        if mib > entry["peak_mib"]:
            entry["peak_mib"] = round(mib, 1)


def to_cap(containers, capped, target):
    """Ids of the running containers of the image under test not capped yet: each new container
    (a stack started again keeps the name, not the id) gets the limit once."""
    return [cid for cid, (_, image) in containers.items() if is_target(image, target) and cid not in capped]


def verdict(state, budget_mib):
    """The failures of a run: target over budget, OOM-killed, never seen or never measured."""
    targets = {name: c for name, c in state["containers"].items() if c.get("target")}
    if not state.get("target"):
        return []
    if not targets:
        return [f"the container of {state['target']} was never seen: no memory was measured"]
    failures = [
        f"container {cid[:12]} of {state['target']} never got its {budget_mib} MiB cap: its memory was not limited"
        for cid in state.get("cap_failed", [])
    ]
    for name, entry in sorted(targets.items()):
        if entry.get("oom_killed"):
            failures.append(f"{name} was OOM-killed under its {budget_mib} MiB limit")
        elif not entry.get("measured", True):
            failures.append(f"{name} was seen but its memory could never be read")
        elif entry["peak_mib"] > budget_mib:
            failures.append(
                f"{name} peaked at {entry['peak_mib']} MiB, over its {budget_mib} MiB budget"
            )
    return failures


def summary(state, budget_mib):
    """Markdown table of the peaks, the service under test first."""
    rows = sorted(
        state["containers"].items(),
        key=lambda item: (not item[1].get("target"), -item[1]["peak_mib"], item[0]),
    )
    lines = [
        "### Memory of the k6 run",
        "",
        f"Service under test: `{state.get('target') or 'not given'}`, budget {budget_mib} MiB "
        f"(cap and threshold). Sampled every {state.get('interval', '?')} s from the containers' "
        "cgroups (`docker stats` where a cgroup cannot be read).",
        "",
        "| Container | Image | Peak (MiB) | Verdict |",
        "| --- | --- | ---: | --- |",
    ]
    for name, entry in rows:
        if entry.get("target"):
            if entry.get("oom_killed"):
                mark = "OOM-killed"
            elif not entry.get("measured", True):
                mark = "not measured"
            elif entry["peak_mib"] > budget_mib:
                mark = "over budget"
            else:
                mark = "within budget"
        else:
            mark = "—"
        lines.append(f"| `{name}` | `{entry['image']}` | {entry['peak_mib']} | {mark} |")
    if not rows:
        lines.append("| — | — | — | no container sampled |")
    failures = verdict(state, budget_mib)
    lines += ["", *(f"- **{failure}**" for failure in failures)] if failures else []
    return "\n".join(lines) + "\n"


def docker_run(*args):
    """Runs `docker <args>`: (exit code, stdout); 127 when docker is not installed."""
    try:
        result = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return 127, ""
    return result.returncode, result.stdout


def docker(*args):
    code, out = docker_run(*args)
    return out if code == 0 else ""


def cap(capped, cid, name, image, limit, state=None):
    """Caps a container of the image under test. It is recorded as capped only when
    `docker update` succeeded, so a failed cap is retried at the next poll and never reported
    as a capped measurement; while it has not succeeded the container is listed in the state's
    `cap_failed`, which fails the verdict."""
    failed = state.setdefault("cap_failed", []) if state is not None else []
    code, _ = docker_run("update", "--memory", limit, "--memory-swap", limit, cid)
    if code == 0:
        capped[cid] = (name, image)
        if cid in failed:
            failed.remove(cid)
        return True
    if cid not in failed:
        failed.append(cid)
    print(f"::warning title=Memory cap::docker update failed for {name}, retried at the next poll", flush=True)
    return False


def mark_oom_killed(state, capped, target):
    """Flags the capped containers the kernel stopped. A container killed before its first
    `docker stats` sample gets its row here, so the verdict names the OOM kill rather than a
    container never seen."""
    for cid, (name, image) in capped.items():
        if docker("inspect", "-f", "{{.State.OOMKilled}}", cid).strip() == "true":
            record(state, name, image, None, target)
            state["containers"][name]["oom_killed"] = True


def save(path, state):
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle)
    os.replace(tmp, path)


def poll(state, capped, limit, target, cgroup_root=CGROUP_ROOT):
    """One look at the running containers: caps the new ones of the image under test, then
    records the memory of each. Every container listed by `docker ps` gets its row at once, so a
    container gone before any measurement reads "not measured" rather than "never seen"."""
    containers = {}
    for line in docker("ps", "--no-trunc", "--format", "{{.ID}}\t{{.Names}}\t{{.Image}}").splitlines():
        cid, name, image = (line.split("\t") + ["", ""])[:3]
        if cid:
            containers[cid] = (name, image)
    for cid in to_cap(containers, capped, target):
        cap(capped, cid, *containers[cid], limit, state)
    unread = {}
    for cid, (name, image) in containers.items():
        mib = cgroup_usage_mib(cid, cgroup_root)
        record(state, name, image, mib, target)
        if mib is None:
            unread[name] = image
    if unread:
        # No readable cgroup (cgroup v1, another layout): `docker stats` of those containers only.
        for line in docker("stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}", *sorted(unread)).splitlines():
            name, _, usage = line.partition("\t")
            if name in unread:
                record(state, name, unread[name], used_mib(usage), target)
    # A container stopped by the kernel stays listed by `docker ps -a` until the stack is
    # dropped: read the flag of every container of the image under test seen so far.
    mark_oom_killed(state, capped, target)


def sample(args):
    state = {"target": args.target, "interval": args.interval, "containers": {}}
    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    capped = {}
    limit = f"{args.budget_mib}m"
    save(args.state, state)
    while running:
        poll(state, capped, limit, args.target)
        save(args.state, state)
        for _ in range(int(args.interval * 10)):
            if not running:
                break
            time.sleep(0.1)
    # An OOM kill between the last poll and the end of the load test.
    mark_oom_killed(state, capped, args.target)
    save(args.state, state)
    return 0


def report(args):
    try:
        with open(args.state, encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        state = {"target": args.target, "containers": {}}
    text = summary(state, args.budget_mib)
    print(text)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    failures = verdict(state, args.budget_mib)
    for failure in failures:
        print(f"::error title=Memory budget::{failure}")
    return 1 if failures else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("sample", "report"):
        p = sub.add_parser(command)
        p.add_argument("--state", required=True)
        p.add_argument("--target", default="")
        p.add_argument("--budget-mib", type=int, required=True)
        if command == "sample":
            p.add_argument("--interval", type=float, default=0.5)
        else:
            p.add_argument("--summary", default="")
    args = parser.parse_args(argv)
    return sample(args) if args.command == "sample" else report(args)


if __name__ == "__main__":
    sys.exit(main())
