#!/usr/bin/env python3
"""The crates the unit tests of a Rust API run as a matrix, one job per crate (MAIR-1413).

`list <repo_dir>` writes two outputs:
  crates  JSON array of the workspace members, or ["all"] for a single-crate repo (one job that
          runs the consumer's `cargo cov` alias unchanged);
  saver   the matrix entry whose job writes the coverage cache on main: the root package of the
          workspace (it depends on the other members, so it compiles the largest dependency set),
          else the first member; "all" for a single-crate repo.

`args <repo_dir> <crate>` prints, one per line, the arguments added to `cargo cov` so that it tests
and reports `<crate>` only: `--exclude <member>` for every other member (`cargo llvm-cov` drops the
excluded packages from the test run and from the report). The consumer's alias keeps its
threshold, its ignore regex and its `--workspace` (required by `--exclude`). Nothing for "all".
"""
import json
import os
import subprocess
import sys

ALL = 'all'


def members(repo_dir, run=subprocess.run):
    """Return (names, root): the workspace members (sorted) and the root package name or None."""
    result = run(
        ['cargo', 'metadata', '--no-deps', '--format-version', '1'],
        cwd=repo_dir, stdout=subprocess.PIPE, text=True, check=False,
    )
    if result.returncode != 0:
        raise SystemExit('cargo metadata exited with {}'.format(result.returncode))
    metadata = json.loads(result.stdout)
    ids = set(metadata.get('workspace_members') or [])
    packages = [p for p in metadata.get('packages', []) if not ids or p['id'] in ids]
    if not packages:
        raise SystemExit('cargo metadata listed no workspace member')
    root_manifest = os.path.join(metadata['workspace_root'], 'Cargo.toml')
    root = next((p['name'] for p in packages if os.path.normpath(p['manifest_path']) == os.path.normpath(root_manifest)), None)
    return sorted(p['name'] for p in packages), root


def crates(repo_dir, run=subprocess.run):
    """Return (matrix, saver) for the unit tests of the repo."""
    names, root = members(repo_dir, run)
    if len(names) == 1:
        return [ALL], ALL
    if ALL in names:
        # `all` is the whole-repo entry (no --exclude, no Codecov flag): a member of that name would
        # run the whole workspace under an empty flag.
        raise SystemExit('a workspace member is named {!r}, the reserved whole-repo entry: rename it'.format(ALL))
    return names, root or names[0]


def cov_args(repo_dir, crate, run=subprocess.run):
    """Return the arguments that restrict `cargo cov` to `crate`."""
    if crate in ('', ALL):
        return []
    names, _ = members(repo_dir, run)
    if crate not in names:
        raise SystemExit('{!r} is not a member of the workspace ({})'.format(crate, ', '.join(names)))
    args = []
    for name in names:
        if name != crate:
            args += ['--exclude', name]
    return args


def main(argv):
    if len(argv) >= 3 and argv[1] == 'list':
        matrix, saver = crates(argv[2])
        print('crates: {} (coverage cache written by {})'.format(', '.join(matrix), saver))
        lines = ['crates={}'.format(json.dumps(matrix)), 'saver={}'.format(saver)]
        output = os.environ.get('GITHUB_OUTPUT')
        if output:
            with open(output, 'a', encoding='utf-8') as handle:
                handle.write('\n'.join(lines) + '\n')
        else:
            print('\n'.join(lines))
    elif len(argv) == 4 and argv[1] == 'args':
        for arg in cov_args(argv[2], argv[3]):
            print(arg)
    else:
        raise SystemExit('usage: list_crates.py list <repo_dir> | args <repo_dir> <crate>')


if __name__ == '__main__':
    main(sys.argv)
