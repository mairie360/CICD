#!/usr/bin/env python3
"""Keep the GitHub Actions cache of a repository under its 10 GB quota (MAIR-1488).

GitHub only evicts a cache that has not been used for 7 days, or the oldest ones once the repository
passes 10 GB. The Rust caches (`v0-rust-<job>-<os>-<arch>-<hash>`) are keyed on the lockfile, so every
Renovate bump leaves one more multi-hundred-megabyte entry that nothing deletes, and the eviction
then hits whatever is oldest, `main`'s useful entry included.

Two modes:

    prune.py --repo <owner/name> --pr <n>     delete the caches of pull request <n> (closed)
    prune.py --repo <owner/name> --prune      per job and ref, keep the newest cache of each family,
                                              delete the others, and the caches of closed pull requests

Only the families listed in FAMILIES are ever touched. The Docker layer caches (`buildkit-blob-*`,
`index-buildkit-*`) and the verdict caches of the AI checks are left alone. `--dry-run` only prints.

Exit 0 (done, or nothing to delete) / 2 (API error).
"""
import argparse
import collections
import json
import os
import re
import sys
import urllib.error
import urllib.request

# (family name, regex whose first group is the key without its trailing lockfile hash). A family is
# one job's cache of one OS / toolchain: the newest entry of a family and ref is the one a run restores.
FAMILIES = (
    ("rust", re.compile(r"^(v0-rust-[A-Za-z0-9_]+)-")),
    ("npm", re.compile(r"^(node-cache-[A-Za-z0-9._]+-[A-Za-z0-9._]+-npm)-")),
    ("node_modules", re.compile(r"^(node-modules-[A-Za-z0-9._]+-node[0-9.]+)-")),
)


def family_of(key):
    """The family a cache key belongs to, or None for a cache this tool must not touch."""
    for _name, pattern in FAMILIES:
        match = pattern.match(key)
        if match:
            return match.group(1)
    return None


def api(path, token, method="GET"):
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    request = urllib.request.Request(base + path, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read()
    return json.loads(raw) if raw.strip() else None


def list_caches(repo, call):
    caches = []
    for page in range(1, 51):
        data = call("/repos/{}/actions/caches?per_page=100&page={}".format(repo, page))
        batch = data.get("actions_caches", [])
        caches += batch
        if len(batch) < 100:
            break
    return caches


def open_pull_refs(repo, call):
    refs = set()
    for page in range(1, 21):
        batch = call("/repos/{}/pulls?state=open&per_page=100&page={}".format(repo, page))
        refs |= {"refs/pull/{}/merge".format(pr["number"]) for pr in batch}
        if len(batch) < 100:
            break
    return refs


def caches_of_pull_request(caches, number):
    refs = {"refs/pull/{}/merge".format(int(number)), "refs/pull/{}/head".format(int(number))}
    return [cache for cache in caches if cache.get("ref") in refs]


def stale_caches(caches, open_refs):
    """The caches of the known families that nothing will restore any more.

    Per family and ref the newest one stays (`created_at`); the caches of a pull request that is no
    longer open all go, whatever their age."""
    groups = collections.defaultdict(list)
    for cache in caches:
        family = family_of(cache["key"])
        if family is not None:
            groups[(family, cache["ref"])].append(cache)
    stale = []
    for (_family, ref), items in groups.items():
        items.sort(key=lambda cache: cache["created_at"], reverse=True)
        if ref.startswith("refs/pull/") and ref not in open_refs:
            stale += items
        else:
            stale += items[1:]
    return stale


def delete(repo, caches, call, dry_run=False, log=print):
    freed = 0
    for cache in caches:
        size = cache.get("size_in_bytes", 0)
        if dry_run:
            log("would delete {} ({} MB, {})".format(cache["key"], size // 1048576, cache["ref"]))
        else:
            try:
                call("/repos/{}/actions/caches/{}".format(repo, cache["id"]), method="DELETE")
            except urllib.error.HTTPError as error:
                if error.code != 404:  # already evicted: nothing left to free
                    raise
                continue
        freed += size
    log("{} {} cache(s), {} MB".format("would free" if dry_run else "freed", len(caches), freed // 1048576))
    return freed


def run(repo, call, pr=None, prune=False, dry_run=False, log=print):
    caches = list_caches(repo, call)
    if pr is not None:
        selected = caches_of_pull_request(caches, pr)
        log("pull request #{}: {} cache(s)".format(int(pr), len(selected)))
    else:
        selected = stale_caches(caches, open_pull_refs(repo, call))
        log("{} cache(s) in the repository, {} stale".format(len(caches), len(selected)))
    delete(repo, selected, call, dry_run=dry_run, log=log)
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, help="<owner>/<name>")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pr", type=int, help="delete the caches of this (closed) pull request")
    mode.add_argument("--prune", action="store_true", help="keep the newest cache per family and ref")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        print("GITHUB_TOKEN is not set", file=sys.stderr)
        return 2
    try:
        return run(args.repo, lambda path, method="GET": api(path, token, method),
                   pr=args.pr, prune=args.prune, dry_run=args.dry_run)
    except urllib.error.URLError as error:
        print("API error: {}".format(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
