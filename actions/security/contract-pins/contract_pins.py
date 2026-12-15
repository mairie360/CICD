#!/usr/bin/env python3
"""No contract preview pinned at merge time (MAIR-1244, epic MAIR-1242).

A producer's pull request (API, BFF) publishes its contract as `0.0.0-pr-<n>-<sha7>`
(`contract_preview` of APIs_cicd.yml), so that the consumer's pull request can be developed and
tested against it before the producer is merged. That pin must not reach `main`: the preview is
deleted when the producer's pull request closes. This check fails while a `@<scope>/*` dependency
of package.json is a preview, and says what replaces it: the `dev` package of the producer's merge
commit (`0.0.0-dev-<sha7>`, published by its release-dev) once the producer is merged.

    contract_pins.py [--package package.json] [--summary summary.md]

Exit 0 (no preview pinned) / 1 (a preview is pinned) / 2 (unreadable package.json).
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

PREVIEW = re.compile(r'^0\.0\.0-pr-(\d+)-([0-9a-f]{7,40})$')
SCOPE = '@mairie360/'
OWNER = 'mairie360'
# Contracts published by pull requests (MAIR-1244), by package base name; the producer repo is
# derived from it (`auth-api` -> Auth_API, `bff-mairie360` -> Mairie360_BFF).
PRODUCER_PACKAGES = ('auth-api', 'mairie360-api', 'compliance-api', 'bff-mairie360')


def producer_repo(base):
    """Repo whose pull requests publish @<scope>/<base>-openapi, None for an unknown contract."""
    if base not in PRODUCER_PACKAGES:
        return None
    parts = base.split('-')
    if parts[0] == 'bff':
        return '_'.join(p.capitalize() for p in parts[1:]) + '_BFF'
    return '_'.join(p.capitalize() for p in parts[:-1]) + '_' + parts[-1].upper()


SECTIONS = ('dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies')


def previews(package):
    """[(section, name, version, pr number)] of the preview pins of a package.json."""
    found = []
    for section in SECTIONS:
        for name, version in (package.get(section) or {}).items():
            match = PREVIEW.match(str(version).lstrip('^~='))
            if name.startswith(SCOPE) and match:
                found.append((section, name, version, int(match.group(1))))
    return found


def producer_state(name, number, call):
    """(producer repo or None, advice) for one preview pin."""
    base = name[len(SCOPE):]
    repo = producer_repo(base[:-len('-openapi')]) if base.endswith('-openapi') else None
    if not repo:
        return None, 'replace it by a released or `dev` version of the package'
    try:
        pull = call('/repos/{}/{}/pulls/{}'.format(OWNER, repo, number))
    except Exception as error:  # the advice is a help, never the verdict
        return repo, 'producer {}#{} unreadable ({}): pin its `dev` package once it is merged'.format(repo, number, error)
    if pull.get('merged_at') and pull.get('merge_commit_sha'):
        # MAIR-1270: a producer on CICD v6 publishes `X.Y.Z-dev.N` instead, built from the same commit.
        return repo, ('producer {}#{} is merged: pin `0.0.0-dev-{}` (its release-dev package; '
                      '`X.Y.Z-dev.N` once the producer runs CICD v6)').format(repo, number, pull['merge_commit_sha'][:7])
    if pull.get('state') == 'closed':
        return repo, 'producer {}#{} was closed without merge: its preview is deleted, go back to a `dev` version'.format(repo, number)
    return repo, 'producer {}#{} is not merged yet: merge it first, then pin its `dev` package'.format(repo, number)


def api(path, token):
    base = os.environ.get('GITHUB_API_URL', 'https://api.github.com')
    headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    with urllib.request.urlopen(urllib.request.Request(base + path, headers=headers), timeout=30) as response:
        return json.load(response)


def main(argv, call=None, log=print):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--package', default='package.json')
    parser.add_argument('--summary')
    args = parser.parse_args(argv)
    path = Path(args.package)
    if not path.exists():
        log('{}: no package.json, nothing to check'.format(path))
        return 0
    try:
        package = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        log('::error::{}: unreadable ({})'.format(path, error))
        return 2
    token = os.environ.get('GITHUB_TOKEN', '')
    call = call or (lambda p: api(p, token))
    pins = previews(package)
    lines = ['## Contract pins', '']
    if not pins:
        lines.append('No contract preview (`0.0.0-pr-*`) pinned.')
    for section, name, version, number in pins:
        _, advice = producer_state(name, number, call)
        log('::error title=Contract preview pinned::{} {} is a pull request preview ({}): {}'.format(name, version, section, advice))
        lines.append('- `{}@{}`: {}.'.format(name, version, advice))
    if pins:
        lines += ['', 'A preview is deleted when its pull request closes: it cannot be merged.']
    text = '\n'.join(lines) + '\n'
    log(text)
    if args.summary:
        with open(args.summary, 'a', encoding='utf-8') as out:
            out.write(text)
    return 1 if pins else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
