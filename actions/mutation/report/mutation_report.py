#!/usr/bin/env python3
"""Normalises mutation-testing results into one format, whatever the tool.

Sub-commands:

  rust-records      cargo-mutants output of the TU pass (+ optional TI pass) -> records JSON
  rust-ti-config    cargo-mutants config restricting the TI pass to the TU survivors
  cargo-args        the `cargo test` options matching the cargo-mutants arguments and config
  split-args        one shell-quoted argument string -> one argument per line, without eval
  node-records      Stryker JSON report(s)                                     -> records JSON
  merge             records JSON files of several suites on the same mutants -> best verdict each
  summary           records JSON files (shards, suites)                        -> summary JSON + markdown

A *record* is one mutant: {"file", "line", "name", "status"} where status is one of
killed_tu, killed_ti, survived, no_coverage, timeout, unviable.

Layers: a mutant a unit test kills is `killed_tu`; one that only an integration test kills is
`killed_ti`. Timeouts count as detected (the usual convention) and unviable mutants (they do not
compile) are left out of the score.
"""
import argparse
import json
import os
import re
import shlex
import sys
import tomllib
from collections import defaultdict

STATUSES = ("killed_tu", "killed_ti", "survived", "no_coverage", "timeout", "unviable")
DETECTED = ("killed_tu", "killed_ti", "timeout")
UNDETECTED = ("survived", "no_coverage")
# A TI pass that finds a mutant it cannot keep out of the TU survivors is a survivor again.
SCHEMA = 1


def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def write(path, data):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


# --------------------------------------------------------------------------- cargo-mutants

def rust_outcomes(out_dir):
    """The mutant outcomes of one cargo-mutants run: [(name, file, line, summary)]."""
    path = os.path.join(out_dir, "mutants.out", "outcomes.json")
    if not os.path.exists(path):
        return []
    result = []
    for outcome in load(path).get("outcomes", []):
        scenario = outcome.get("scenario")
        if not isinstance(scenario, dict) or "Mutant" not in scenario:
            continue  # the baseline
        mutant = scenario["Mutant"]
        span = mutant.get("span") or {}
        line = (span.get("start") or {}).get("line", 0)
        result.append((mutant.get("name", ""), mutant.get("file", ""), line, outcome.get("summary")))
    return result


def rust_records(tu_dir, ti_dir):
    """TU pass: caught = killed_tu. TI pass (only the TU survivors): caught = killed_ti."""
    ti = {name: summary for name, _, _, summary in rust_outcomes(ti_dir)} if ti_dir else {}
    records = []
    for name, file, line, summary in rust_outcomes(tu_dir):
        if summary == "CaughtMutant":
            status = "killed_tu"
        elif summary == "Timeout":
            status = "timeout"
        elif summary == "Unviable":
            status = "unviable"
        elif summary == "MissedMutant":
            second = ti.get(name)
            if second == "CaughtMutant":
                status = "killed_ti"
            elif second == "Timeout":
                status = "timeout"
            else:
                status = "survived"
        else:
            continue  # Failure / Success: no verdict on this mutant
        records.append({"file": file, "line": line, "name": name, "status": status})
    return records


def regex_escape(text):
    # The Rust `regex` crate, not Python's re.escape (it also escapes spaces and dashes).
    return re.sub(r"([\\.+*?()|\[\]{}^$])", r"\\\1", text)


def rust_ti_config(tu_dir, base=""):
    """A cargo-mutants config whose `examine_re` names exactly the TU survivors.

    `--config` replaces the repository's `.cargo/mutants.toml`, so the settings of `base` are carried over.
    """
    names = [name for name, _, _, summary in rust_outcomes(tu_dir) if summary == "MissedMutant"]
    lines = []
    if base and os.path.exists(base):
        with open(base, "rb") as handle:
            settings = tomllib.load(handle)
        for key, value in settings.items():
            if key == "examine_re":
                continue
            if isinstance(value, dict):
                raise ValueError("%s: table `%s` cannot be carried over to the TI pass" % (base, key))
            lines.append("%s = %s" % (key, json.dumps(value, ensure_ascii=False)))
    lines.append("examine_re = [")
    lines += ["  %s," % json.dumps("^" + regex_escape(name) + "$") for name in names]
    lines.append("]")
    return "\n".join(lines) + "\n", len(names)


def cargo_args(mutants_args, base=""):
    """The `cargo test` options cargo-mutants applies from its arguments and its repository config."""
    settings = {}
    if base and os.path.exists(base):
        with open(base, "rb") as handle:
            settings = tomllib.load(handle)
    result = []
    if settings.get("all_features"):
        result.append("--all-features")
    if settings.get("no_default_features"):
        result.append("--no-default-features")
    if settings.get("features"):
        result += ["--features", ",".join(settings["features"])]
    if settings.get("profile"):
        result += ["--profile", settings["profile"]]
    result += settings.get("additional_cargo_args", []) + settings.get("additional_cargo_test_args", [])

    flags = ("--all-features", "--no-default-features")
    options = ("--features", "-F", "--package", "-p", "--profile")
    arguments = iter(shlex.split(mutants_args))
    for argument in arguments:
        if argument in flags:
            result.append(argument)
        elif argument in options:
            result += [argument, next(arguments, "")]
        elif argument.startswith(tuple(option + "=" for option in options if option.startswith("--"))):
            result.append(argument)
    return result


# ------------------------------------------------------------------------------- Stryker

def node_status(mutant, layer, ti_pattern, test_files):
    status = mutant.get("status")
    if status == "Killed":
        if layer in ("tu", "ti"):
            return "killed_" + layer
        killers = [test_files.get(identifier, "") for identifier in mutant.get("killedBy") or []]
        pattern = re.compile(ti_pattern) if ti_pattern else None
        only_ti = pattern and killers and all(pattern.search(path) for path in killers)
        return "killed_ti" if only_ti else "killed_tu"
    if status == "Timeout":
        return "timeout"
    if status == "Survived":
        return "survived"
    if status == "NoCoverage":
        return "no_coverage"
    return "unviable"  # CompileError, RuntimeError, Ignored, Pending


def node_records(reports, layer, ti_pattern):
    """`reports`: Stryker JSON report paths. A mutant killed by any of them is killed."""
    merged = {}
    for path in reports:
        report = load(path)
        test_files = {}
        for test_file, content in (report.get("testFiles") or {}).items():
            for test in content.get("tests", []):
                test_files[test.get("id")] = test_file
        for file, content in (report.get("files") or {}).items():
            for mutant in content.get("mutants", []):
                start = (mutant.get("location") or {}).get("start") or {}
                name = "%s:%s: %s" % (file, start.get("line", 0), mutant.get("mutatorName", ""))
                if mutant.get("replacement"):
                    name += " -> " + str(mutant["replacement"])[:80]
                key = (file, start.get("line", 0), start.get("column", 0), mutant.get("mutatorName"), mutant.get("replacement"))
                # The display name drops the columns and cuts long replacements: it does not identify a mutant.
                identity = json.dumps([mutant.get("location"), mutant.get("mutatorName"), mutant.get("replacement")],
                                      sort_keys=True)
                record = {
                    "id": identity,
                    "file": file,
                    "line": start.get("line", 0),
                    "name": name,
                    "status": node_status(mutant, layer, ti_pattern, test_files),
                }
                previous = merged.get(key)
                if previous is None or rank(record["status"]) < rank(previous["status"]):
                    merged[key] = record
    return list(merged.values())


def rank(status):
    # Lower is stronger: the best verdict over several suites wins.
    return {"killed_tu": 0, "killed_ti": 1, "timeout": 2, "survived": 3, "no_coverage": 4, "unviable": 5}[status]


# ------------------------------------------------------------------------------- summary

def merge(paths):
    best = {}
    for path in paths:
        for record in load(path):
            key = (record["file"], record["line"], record.get("id") or record["name"])
            if key not in best or rank(record["status"]) < rank(best[key]["status"]):
                best[key] = record
    return list(best.values())


def counters(records):
    count = {status: 0 for status in STATUSES}
    for record in records:
        count[record["status"]] += 1
    detected = sum(count[s] for s in DETECTED)
    tested = detected + sum(count[s] for s in UNDETECTED)
    count["mutants"] = len(records)
    count["tested"] = tested
    count["score"] = round(100.0 * detected / tested, 2) if tested else None
    return count


def summary(records, repo, sha, stack, date, run_url):
    per_file = defaultdict(list)
    for record in records:
        per_file[record["file"]].append(record)
    survivors = sorted(
        ({"file": r["file"], "line": r["line"], "mutation": r["name"], "no_coverage": r["status"] == "no_coverage"}
         for r in records if r["status"] in UNDETECTED),
        key=lambda s: (s["file"], s["line"], s["mutation"]),
    )
    return {
        "schema": SCHEMA,
        "repo": repo,
        "sha": sha,
        "stack": stack,
        "date": date,
        "run_url": run_url,
        "totals": counters(records),
        "files": {file: counters(items) for file, items in sorted(per_file.items())},
        "survivors": survivors,
    }


def markdown(data, limit=40):
    totals = data["totals"]
    score = "n/a" if totals["score"] is None else "%.1f %%" % totals["score"]
    lines = [
        "### Mutation testing: %s @ %s" % (data["repo"], (data["sha"] or "")[:7]),
        "",
        "Mutation score **%s** (%d tested: %d killed by unit tests, %d only by integration tests, "
        "%d timeouts, %d survivors, %d never reached; %d unviable left out)."
        % (score, totals["tested"], totals["killed_tu"], totals["killed_ti"], totals["timeout"],
           totals["survived"], totals["no_coverage"], totals["unviable"]),
        "",
        "| File | Score | TU | TI | Survivors |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    worst = sorted(
        (item for item in data["files"].items() if item[1]["tested"]),
        key=lambda item: (item[1]["score"], -item[1]["tested"]),
    )
    for file, count in worst[:limit]:
        lines.append("| `%s` | %.1f %% | %d | %d | %d |" % (
            file, count["score"], count["killed_tu"], count["killed_ti"], count["survived"] + count["no_coverage"]))
    if len(worst) > limit:
        lines.append("| … %d more files in `mutation-summary.json` | | | | |" % (len(worst) - limit))
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------ CLI

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    cmd = sub.add_parser("rust-records")
    cmd.add_argument("--tu", required=True, help="--output dir of the TU pass")
    cmd.add_argument("--ti", default="", help="--output dir of the TI pass (optional)")
    cmd.add_argument("--out", required=True)

    cmd = sub.add_parser("rust-ti-config")
    cmd.add_argument("--tu", required=True)
    cmd.add_argument("--out", required=True)
    cmd.add_argument("--base", default="", help="repository cargo-mutants config to keep")

    cmd = sub.add_parser("split-args")
    cmd.add_argument("line")

    cmd = sub.add_parser("cargo-args")
    cmd.add_argument("line")
    cmd.add_argument("--base", default="", help="repository cargo-mutants config")

    cmd = sub.add_parser("node-records")
    cmd.add_argument("--layer", choices=("tu", "ti", "auto"), default="auto")
    cmd.add_argument("--ti-pattern", default="")
    cmd.add_argument("--out", required=True)
    cmd.add_argument("reports", nargs="+")

    cmd = sub.add_parser("merge")
    cmd.add_argument("--out", required=True)
    cmd.add_argument("records", nargs="+")

    cmd = sub.add_parser("summary")
    cmd.add_argument("--repo", required=True)
    cmd.add_argument("--sha", default="")
    cmd.add_argument("--stack", required=True)
    cmd.add_argument("--date", required=True)
    cmd.add_argument("--run-url", default="")
    cmd.add_argument("--out", required=True)
    cmd.add_argument("--markdown", default="")
    cmd.add_argument("records", nargs="+")

    args = parser.parse_args(argv)
    if args.command == "rust-records":
        write(args.out, rust_records(args.tu, args.ti or None))
    elif args.command == "rust-ti-config":
        text, count = rust_ti_config(args.tu, args.base)
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text)
        print(count)
    elif args.command == "split-args":
        for argument in shlex.split(args.line):
            print(argument)
    elif args.command == "cargo-args":
        for argument in cargo_args(args.line, args.base):
            print(argument)
    elif args.command == "node-records":
        write(args.out, node_records(args.reports, args.layer, args.ti_pattern))
    elif args.command == "merge":
        write(args.out, merge(args.records))
    else:
        records = []
        for path in args.records:
            records += load(path)
        data = summary(records, args.repo, args.sha, args.stack, args.date, args.run_url)
        write(args.out, data)
        if args.markdown:
            with open(args.markdown, "w", encoding="utf-8") as handle:
                handle.write(markdown(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
