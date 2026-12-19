#!/usr/bin/env python3
"""Which unit tests a pull request to main runs (MAIR-1485).

A pull request to `main` only runs the tests its diff can change: the Rust packages it touches and
the workspace packages that depend on them, or, for a jest project, the tests jest relates to the
changed files. Anything that can change every test (a lockfile, the test or CI configuration, a file
no package owns) or a detection that fails runs everything, as a push to `main` does.

    scope.py rust --root . --base <sha> --github-output <file> --command-file <file>
    scope.py node --root . --base <sha> --github-output <file> --command-file <file>

`--force-full <reason>` skips the detection (push to main, any event but a pull request to main).
`--base` is the commit the diff is taken from (empty: read from the checkout, see `diff_base`).
Outputs (GITHUB_OUTPUT): `mode` (`full`, `partial` or `none`), `reason`, `packages` (Rust,
space-separated). `--command-file` receives, for `partial`, the argv of the command to run, one
NUL-terminated argument each. `full` keeps the job's usual command (`cargo cov` / `npm test`), with
its coverage threshold. Standard library only.
"""
import argparse
import fnmatch
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tomllib

# Files that can change what every test does: they always run every test.
FULL_PATTERNS_COMMON = (
    '.github/*',
    'codecov.yml',
    '.codecov.yml',
)
FULL_PATTERNS_RUST = (
    'Cargo.lock',
    'Cargo.toml',  # the root manifest: workspace members, profiles, shared dependencies
    '.cargo/*',
    'rust-toolchain',
    'rust-toolchain.toml',
)
FULL_PATTERNS_NODE = (
    'package.json',
    'package-lock.json',
    'npm-shrinkwrap.json',
    '.npmrc',
    'jest.config.*',
    'jest.setup.*',
    'tsconfig*.json',
    'babel.config.*',
    '.babelrc*',
    '.swcrc',
)
# Files no test reads: a pull request that only changes these runs no unit test.
NON_CODE_PATTERNS = (
    '*.md',
    'docs/*',
    'LICENSE*',
    'CODEOWNERS',
    '.gitignore',
    '.gitattributes',
    '.gitleaks.toml',
    '.gitleaksignore',
    '.dockerignore',
    'renovate.json',
    '*.png',
    '*.jpg',
    '*.jpeg',
    '*.gif',
    '*.svg',
)
# Arguments of a `cov` alias that only make sense on the whole workspace.
WORKSPACE_FLAGS = {'--workspace', '--all'}
THRESHOLD_FLAGS = {
    '--fail-under-lines', '--fail-under-functions', '--fail-under-regions',
    '--fail-uncovered-lines', '--fail-uncovered-functions', '--fail-uncovered-regions',
}
SHELL_OPERATORS = {'&&', '||', ';', '|', '&', '>', '<'}


class Decision:
    def __init__(self, mode, reason, packages=(), command=()):
        self.mode = mode
        self.reason = reason
        self.packages = list(packages)
        self.command = list(command)

    def __repr__(self):
        return f'Decision({self.mode!r}, {self.reason!r}, {self.packages!r}, {self.command!r})'


def full(reason):
    return Decision('full', reason)


def matches(path, patterns):
    """Whether `path` (relative to the repository root) matches one of `patterns`:
    `dir/*` is everything below `dir/` (`docs/*` below any `docs/` folder), `*.ext` a file name at
    any depth, any other pattern a file name at the root of the repository only."""
    name = path.rsplit('/', 1)[-1]
    for pattern in patterns:
        if pattern.endswith('/*'):
            folder = pattern[:-2]
            if path.startswith(folder + '/') or (folder == 'docs' and '/docs/' in path):
                return True
        elif pattern.startswith('*'):
            if fnmatch.fnmatchcase(name, pattern):
                return True
        elif fnmatch.fnmatchcase(path, pattern):
            return True
    return False


def split_changes(changed, full_patterns):
    """(first file that runs everything or None, code files)."""
    code = []
    for path in changed:
        if matches(path, full_patterns):
            return path, []
        if not matches(path, NON_CODE_PATTERNS):
            code.append(path)
    return None, code


# --- Rust -------------------------------------------------------------------------------------

def workspace_packages(metadata):
    """{package name: manifest folder relative to the workspace root ('' for the root package)}."""
    root = pathlib.PurePosixPath(metadata['workspace_root'].replace('\\', '/'))
    members = set(metadata.get('workspace_members') or [])
    packages = {}
    for package in metadata['packages']:
        if members and package['id'] not in members:
            continue
        folder = pathlib.PurePosixPath(package['manifest_path'].replace('\\', '/')).parent
        relative = folder.relative_to(root).as_posix()
        packages[package['name']] = '' if relative == '.' else relative
    return packages


def dependents(metadata, names):
    """`names` plus every workspace package that depends on one of them, transitively (normal,
    dev and build dependencies: a dev-dependency's tests run the dependency's code too)."""
    members = set(workspace_packages(metadata))
    reverse = {name: set() for name in members}
    for package in metadata['packages']:
        if package['name'] not in members:
            continue
        for dependency in package.get('dependencies', []):
            target = dependency['name']  # the package name, whatever `rename` says
            if target in members and target != package['name']:
                reverse[target].add(package['name'])
    selected = set(names)
    todo = list(names)
    while todo:
        for user in reverse.get(todo.pop(), ()):
            if user not in selected:
                selected.add(user)
                todo.append(user)
    return selected


def owner(path, packages):
    """The package whose folder holds `path` (the deepest one), or None."""
    best = None
    for name, folder in packages.items():
        if folder == '' or path.startswith(folder + '/'):
            if best is None or len(folder) > len(packages[best]):
                best = name
    return best


def cov_alias(config_text):
    """The arguments of the `cov` cargo alias (list or string form), or None."""
    if config_text is None:
        return None
    alias = tomllib.loads(config_text).get('alias', {}).get('cov')
    if alias is None:
        return None
    return shlex.split(alias) if isinstance(alias, str) else [str(a) for a in alias]


def partial_cov_command(alias, packages):
    """`cargo llvm-cov` on `packages` only, without the workspace-wide threshold. Raises ValueError
    when the alias is not a plain `llvm-cov` invocation."""
    if alias is None:
        args = ['llvm-cov', '--codecov', '--output-path', 'codecov.json']
    else:
        if not alias or alias[0] != 'llvm-cov' or any(a in SHELL_OPERATORS for a in alias):
            raise ValueError('the `cov` alias is not a plain `cargo llvm-cov` invocation')
        args = []
        skip = False
        for argument in alias:
            if skip:
                skip = False
                continue
            if argument in WORKSPACE_FLAGS:
                continue
            if argument in THRESHOLD_FLAGS:
                skip = True
                continue
            if argument.split('=', 1)[0] in THRESHOLD_FLAGS:
                continue
            if argument in ('-p', '--package', '--exclude') or argument.startswith(('--package=', '--exclude=')):
                raise ValueError('the `cov` alias already selects packages')
            args.append(argument)
    command = ['cargo', *args]
    for name in sorted(packages):
        command += ['-p', name]
    return command


def decide_rust(changed, metadata, config_text):
    trigger, code = split_changes(changed, FULL_PATTERNS_COMMON + FULL_PATTERNS_RUST)
    if trigger:
        return full(f'{trigger} changed')
    if not code:
        return Decision('none', 'no code file changed')
    packages = workspace_packages(metadata)
    touched = set()
    for path in code:
        name = owner(path, packages)
        if name is None:
            return full(f'{path} belongs to no workspace package')
        touched.add(name)
    selected = dependents(metadata, touched)
    if selected >= set(packages):
        return full('every workspace package is impacted')
    try:
        command = partial_cov_command(cov_alias(config_text), selected)
    except (ValueError, tomllib.TOMLDecodeError) as error:
        return full(f'cannot narrow `cargo cov`: {error}')
    return Decision('partial', f'changed: {", ".join(sorted(touched))}', sorted(selected), command)


# --- Node (jest) ------------------------------------------------------------------------------

def jest_test_command(package_json):
    """The argv of `npm test` when it is a plain `jest …` call, else None."""
    script = (package_json.get('scripts') or {}).get('test')
    if not isinstance(script, str):
        return None
    try:
        argv = shlex.split(script)
    except ValueError:
        return None
    if not argv or argv[0] != 'jest' or any(a in SHELL_OPERATORS for a in argv):
        return None
    if any(a in ('--watch', '--watchAll') or a.startswith(('--changedSince', '--findRelatedTests',
                                                            '--onlyChanged', '-o')) for a in argv[1:]):
        return None
    return argv


def decide_node(changed, package_json, existing):
    trigger, code = split_changes(changed, FULL_PATTERNS_COMMON + FULL_PATTERNS_NODE)
    if trigger:
        return full(f'{trigger} changed')
    if not code:
        return Decision('none', 'no code file changed')
    argv = jest_test_command(package_json)
    if argv is None:
        return full('`npm test` is not a plain `jest` call')
    files = [path for path in code if existing(path)]
    if not files:
        # Only deletions: jest cannot relate a file that is gone to the tests that imported it.
        return full('only deleted files changed')
    # `--coverageThreshold {}`: the repository's global threshold is false on a subset. `--` keeps a
    # file name that starts with a dash from being read as an option.
    command = ['npx', '--no-install', *argv, '--ci', '--coverageThreshold', '{}', '--passWithNoTests',
               '--findRelatedTests', '--', *files]
    return Decision('partial', f'{len(files)} changed file(s)', (), command)


# --- git --------------------------------------------------------------------------------------

def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True,
                          text=True).stdout


def diff_base(root, base):
    """The commit the pull request is compared with. The checkout of a `pull_request` event is the
    merge commit `refs/pull/<n>/merge`: its first parent is the base branch it was merged onto,
    which can be newer than the event's `base.sha`. Otherwise the event's base."""
    parents = [line.split()[1] for line in git(root, 'cat-file', '-p', 'HEAD').splitlines()
               if line.startswith('parent ')]
    if len(parents) == 2:
        return parents[0]
    if not base:
        raise RuntimeError('HEAD is not a merge commit and no base commit was given')
    return base


def changed_files(root, base):
    commit = diff_base(root, base)
    try:
        git(root, 'cat-file', '-e', f'{commit}^{{commit}}')
    except subprocess.CalledProcessError:
        git(root, 'fetch', '--no-tags', '--depth=1', 'origin', commit)
    output = git(root, 'diff', '--name-only', '--no-renames', '-z', commit, 'HEAD')
    return [path for path in output.split('\0') if path]


# --- CLI --------------------------------------------------------------------------------------

def write_outputs(decision, github_output, command_file):
    lines = [f'mode={decision.mode}', f'reason={decision.reason}',
             f'packages={" ".join(decision.packages)}']
    if github_output:
        with open(github_output, 'a', encoding='utf-8') as handle:
            handle.write('\n'.join(line.replace('\n', ' ') for line in lines) + '\n')
    if command_file:
        pathlib.Path(command_file).write_bytes(b''.join(a.encode() + b'\0' for a in decision.command))
    summary = [f'### Unit tests: {decision.mode}', '', f'Reason: {decision.reason}.']
    if decision.mode == 'partial':
        summary.append('Impacted tests only, without the coverage threshold (it is checked on main).')
    if decision.packages:
        summary.append(f'Packages: `{" ".join(decision.packages)}`.')
    if decision.mode == 'none':
        summary.append('No unit test runs.')
    print('\n'.join(summary))
    step_summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if step_summary:
        with open(step_summary, 'a', encoding='utf-8') as handle:
            handle.write('\n'.join(summary) + '\n\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('stack', choices=('rust', 'node'))
    parser.add_argument('--root', default='.')
    parser.add_argument('--base', default='')
    parser.add_argument('--github-output', default='')
    parser.add_argument('--command-file', default='')
    parser.add_argument('--force-full', default='', metavar='REASON',
                        help='skip the detection and run every test (push to main, other events)')
    args = parser.parse_args(argv)
    root = pathlib.Path(args.root)
    if args.force_full:
        write_outputs(full(args.force_full), args.github_output, args.command_file)
        return 0
    try:
        changed = changed_files(root, args.base)
        if args.stack == 'rust':
            metadata = json.loads(subprocess.run(
                ['cargo', 'metadata', '--format-version', '1', '--no-deps'], cwd=root, check=True,
                capture_output=True, text=True).stdout)
            config = root / '.cargo' / 'config.toml'
            decision = decide_rust(changed, metadata, config.read_text() if config.is_file() else None)
        else:
            package_json = json.loads((root / 'package.json').read_text())
            decision = decide_node(changed, package_json, lambda path: (root / path).is_file())
    except Exception as error:  # any failure of the detection runs every test
        decision = full(f'detection failed ({type(error).__name__})')
        print(f'::warning::unit test scope: {error}', file=sys.stderr)
    write_outputs(decision, args.github_output, args.command_file)
    return 0


if __name__ == '__main__':
    sys.exit(main())
