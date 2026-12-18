#!/usr/bin/env python3
"""Which workspace packages a pull request can impact (MAIR-1485).

Reads the changed files (one path per line) and `cargo metadata --no-deps` and prints one of:

  full                      run every test (something outside the crates changed, or no way to tell)
  none                      nothing that a unit test observes changed: run no test
  partial <pkg> [<pkg>...]  the packages that changed plus every workspace package depending on them

A package depends on another one through a `path` dependency (dev-dependencies included): that is
what makes the root server package rerun when a module crate changes.
"""
import argparse
import fnmatch
import json
import posixpath
import sys
import tomllib

# A change to one of these can alter any test: rerun everything.
FULL_PATTERNS = (
    "Cargo.lock",
    "Cargo.toml",  # the workspace manifest (a member's own Cargo.toml maps to that member)
    ".cargo/*",
    "rust-toolchain",
    "rust-toolchain.toml",
    ".github/*",
)

# No unit test observes these.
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
)

# Inside the root package, only these hold Rust code or its test data.
ROOT_PACKAGE_DIRS = ("src", "tests", "examples", "benches")
ROOT_PACKAGE_FILES = ("build.rs",)


def matches(path, patterns):
    return any(fnmatch.fnmatch(path, pattern) for pattern in patterns)


def members_by_directory(metadata):
    """Directory (relative to the workspace root) -> package name, for each workspace member."""
    root = metadata["workspace_root"].rstrip("/")
    members = {}
    for package in metadata["packages"]:
        if package["id"] not in metadata["workspace_members"]:
            continue
        directory = posixpath.dirname(package["manifest_path"])
        relative = posixpath.relpath(directory, root)
        members[relative] = package["name"]
    return members


def dependents(metadata):
    """Package name -> names of the workspace packages that depend on it through a path."""
    root = metadata["workspace_root"].rstrip("/")
    by_directory = {}
    for package in metadata["packages"]:
        if package["id"] in metadata["workspace_members"]:
            by_directory[posixpath.normpath(posixpath.dirname(package["manifest_path"]))] = package["name"]
    result = {name: set() for name in by_directory.values()}
    for package in metadata["packages"]:
        if package["id"] not in metadata["workspace_members"]:
            continue
        for dependency in package["dependencies"]:
            path = dependency.get("path")
            target = by_directory.get(posixpath.normpath(path)) if path else None
            if target and target != package["name"]:
                result[target].add(package["name"])
    return result


def package_of(path, members):
    """The workspace member a file belongs to, or None. The root package ("." ) owns only its own
    code directories, not every file of the repository."""
    best = None
    for directory in members:
        if directory == ".":
            continue
        if path == directory or path.startswith(directory + "/"):
            if best is None or len(directory) > len(best):
                best = directory
    if best is not None:
        return members[best]
    if "." in members:
        first = path.split("/", 1)[0]
        if first in ROOT_PACKAGE_DIRS or path in ROOT_PACKAGE_FILES:
            return members["."]
    return None


def decide(changed, metadata):
    members = members_by_directory(metadata)
    touched = set()
    for path in changed:
        path = path.strip()
        if not path:
            continue
        if matches(path, FULL_PATTERNS):
            # A member's own Cargo.toml is a manifest of that member, not the workspace's.
            owner = package_of(path, members) if path != "Cargo.toml" and path.endswith("/Cargo.toml") else None
            if owner is None:
                return "full", []
            touched.add(owner)
            continue
        if matches(path, IGNORED_PATTERNS):
            continue
        owner = package_of(path, members)
        if owner is None:
            # A file outside every crate that is not known to be harmless (fixtures, SQL, scripts
            # read by a test): do not guess.
            return "full", []
        touched.add(owner)
    if not touched:
        return "none", []
    reverse = dependents(metadata)
    impacted = set()
    pending = list(touched)
    while pending:
        name = pending.pop()
        if name in impacted:
            continue
        impacted.add(name)
        pending.extend(reverse.get(name, ()))
    return "partial", sorted(impacted)


def alias_ignore_regex(config_text, alias="cov"):
    """The `--ignore-filename-regex` value of the repo's `cargo cov` alias, or "" when it has none.

    A partial run measures the same files as the repo's own alias does: the repo stays the source
    of truth for what counts as code to cover."""
    value = tomllib.loads(config_text).get("alias", {}).get(alias, [])
    words = value.split() if isinstance(value, str) else list(value)
    for index, word in enumerate(words[:-1]):
        if word == "--ignore-filename-regex":
            return words[index + 1]
    return ""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--changed", help="file with the changed paths, one per line")
    parser.add_argument("--metadata", help="`cargo metadata --no-deps --format-version 1` output")
    parser.add_argument("--alias-config", help="print the ignore regex of the `cov` alias of this cargo config")
    args = parser.parse_args()
    if args.alias_config:
        with open(args.alias_config, encoding="utf-8") as handle:
            print(alias_ignore_regex(handle.read()))
        return 0
    if not (args.changed and args.metadata):
        parser.error("--changed and --metadata are required")
    with open(args.changed, encoding="utf-8") as handle:
        changed = handle.read().splitlines()
    with open(args.metadata, encoding="utf-8") as handle:
        metadata = json.load(handle)
    mode, packages = decide(changed, metadata)
    print(" ".join([mode, *packages]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
