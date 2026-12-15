#!/usr/bin/env python3
"""List the ZAP and k6 modules of the promoted repo (MAIR-1406).

A repo opts in with an executable `scripts/test-modules.sh <zap|k6>` that prints one module per line.
Without it the gate keeps one single pass: ["all"], for which the workflow sets TEST_MODULES
empty (a consumer script treats empty and unset alike).
An empty list means nothing to test for that kind: the gate is skipped.
"""
import json
import os
import re
import subprocess
import sys

KINDS = ('zap', 'k6')
NAME = re.compile(r'^[a-z0-9][a-z0-9-]*$')
SCRIPT = os.path.join('scripts', 'test-modules.sh')


def list_modules(repo_dir, kind, run=subprocess.run):
    """Return the modules of `kind`, ['all'] when the repo has no listing script."""
    if not os.path.isfile(os.path.join(repo_dir, SCRIPT)):
        return ['all']
    result = run(['bash', SCRIPT, kind], cwd=repo_dir, stdout=subprocess.PIPE, text=True, check=False)
    if result.returncode != 0:
        raise SystemExit('{} {} exited with {}'.format(SCRIPT, kind, result.returncode))
    modules = []
    for line in result.stdout.splitlines():
        name = line.strip()
        if not name:
            continue
        if not NAME.match(name) or name == 'all':
            raise SystemExit('{} {} printed an invalid module name: {!r}'.format(SCRIPT, kind, name))
        if name not in modules:
            modules.append(name)
    return modules


def main(argv):
    repo_dir = argv[1] if len(argv) > 1 else '.'
    lines = []
    for kind in KINDS:
        modules = list_modules(repo_dir, kind)
        print('{}: {}'.format(kind, ', '.join(modules) if modules else '(nothing to test, gate skipped)'))
        lines.append('{}={}'.format(kind, json.dumps(modules)))
    output = os.environ.get('GITHUB_OUTPUT')
    if output:
        with open(output, 'a', encoding='utf-8') as handle:
            handle.write('\n'.join(lines) + '\n')
    else:
        print('\n'.join(lines))


if __name__ == '__main__':
    main(sys.argv)
