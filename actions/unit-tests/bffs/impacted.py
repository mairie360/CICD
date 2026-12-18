#!/usr/bin/env python3
"""Which jest tests a pull request can impact (MAIR-1485).

Reads the changed files (one path per line, deleted ones excluded by the caller) and prints:

  full                  run every test (config, dependency, contract or CI change, or no way to tell)
  none                  nothing a unit test observes changed: run no test
  partial <file>...     the changed source and test files, for `jest --findRelatedTests`
"""
import argparse
import fnmatch
import sys

# No unit test observes these (the newman collection is run by the integration gate).
IGNORED_PATTERNS = (
    "*.md",
    "docs/*",
    "LICENSE*",
    "codecov.yml",
    "renovate.json",
    ".releaserc.json",
    ".gitignore",
    ".claudeignore",
    "CODEOWNERS",
    "tests/postman/*",
)

# Jest follows the imports of these to the tests that load them.
RELATED_DIRS = ("src", "tests")


def decide(changed):
    related = []
    for path in changed:
        path = path.strip()
        if not path:
            continue
        if any(fnmatch.fnmatch(path, pattern) for pattern in IGNORED_PATTERNS):
            continue
        if path.split("/", 1)[0] in RELATED_DIRS and "/" in path:
            related.append(path)
            continue
        # package.json, lockfile, jest / ts config, contracts, Dockerfile, workflows, scripts...
        return "full", []
    if not related:
        return "none", []
    return "partial", sorted(set(related))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--changed", required=True, help="file with the changed paths, one per line")
    args = parser.parse_args()
    with open(args.changed, encoding="utf-8") as handle:
        changed = handle.read().splitlines()
    mode, files = decide(changed)
    print(" ".join([mode, *files]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
