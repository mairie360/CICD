#!/usr/bin/env python3
"""Delete the GitHub Actions caches nobody will read again (MAIR-1488).

The cache quota of a repository is 10 GB and GitHub only evicts the caches unused for 7 days, or the
oldest ones past the quota. The Rust keys change with every `Cargo.lock` (Renovate) and the
`node_modules` keys with every `package-lock.json`, so the stale ones stayed for days and the
eviction hit at random, the cache of `main` included (cold starts). Two modes:

    cleanup.py --repo <owner>/<name> --pr <n> [--dry-run]   # a pull request was closed
    cleanup.py --repo <owner>/<name> --daily [--dry-run]    # scheduled run

- `--pr`: the caches of the pull request's refs (`refs/pull/<n>/merge`, `.../head`) are deleted;
  no other ref can read them.
- `--daily`: the caches of every closed pull request are deleted, and on every other ref only the
  most recent cache of each job is kept (a job = the key without its trailing hashes).

Only the families the pipelines rewrite on every lockfile change are touched (`TARGETED_PREFIXES`:
Swatinem/rust-cache, setup-node's npm cache, `dependencies/node-install`). The BuildKit caches
(`buildkit-*`, `index-buildkit-*`) and every other cache (GDPR / RGAA AI verdicts...) never are.

Standard library only. Environment: GITHUB_TOKEN (`actions: write`, `pull-requests: read`),
GITHUB_API_URL; a table goes to $GITHUB_STEP_SUMMARY. Exit 0 / 1 (a deletion was refused in
`--daily` mode) / 2 (the caches or the pull requests could not be listed).
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

TARGETED_PREFIXES = ('v0-rust-', 'node-cache-', 'node-modules-')
PULL_REF = re.compile(r'^refs/pull/(\d+)/(?:merge|head)$')
HASH_TOKEN = re.compile(r'^[0-9a-f]{6,}$')
MAX_PAGES = 50


def api(path, token, method='GET'):
    base = os.environ.get('GITHUB_API_URL', 'https://api.github.com')
    request = urllib.request.Request(base + path, method=method, headers={
        'Accept': 'application/vnd.github+json',
        'Authorization': 'Bearer ' + token,
        'X-GitHub-Api-Version': '2022-11-28',
    })
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read()
    return json.loads(raw) if raw.strip() else None


def is_targeted(key):
    """Only the caches rewritten on every lockfile change; never a BuildKit cache."""
    return key.startswith(TARGETED_PREFIXES) and 'buildkit' not in key and 'buildx' not in key


def family(key):
    """The job a cache belongs to: its key without the trailing hashes (lockfile, environment).

    `v0-rust-lint-Linux-x64-1a2b3c4d-5e6f7a8b` -> `v0-rust-lint-Linux-x64`,
    `node-modules-Linux-node24-<sha256>` -> `node-modules-Linux-node24`.
    """
    tokens = key.split('-')
    while len(tokens) > 1 and HASH_TOKEN.match(tokens[-1]):
        tokens.pop()
    return '-'.join(tokens)


def pull_number(ref):
    match = PULL_REF.match(ref or '')
    return int(match.group(1)) if match else None


def recency(cache):
    return (cache.get('last_accessed_at') or '', cache.get('created_at') or '', cache.get('id') or 0)


def for_pull_request(caches, number):
    """The targeted caches of the refs of pull request `number`."""
    return [c for c in caches if is_targeted(c.get('key', '')) and pull_number(c.get('ref')) == number]


def daily(caches, open_pulls):
    """(to delete, kept): closed pull requests lose every targeted cache, the other refs keep the
    most recent cache of each job. Open pull requests are deduplicated like a branch."""
    delete, newest = [], {}
    for cache in caches:
        if not is_targeted(cache.get('key', '')):
            continue
        number = pull_number(cache.get('ref'))
        if number is not None and number not in open_pulls:
            delete.append(cache)
            continue
        group = (cache.get('ref'), family(cache['key']))
        current = newest.get(group)
        if current is None:
            newest[group] = cache
        elif recency(cache) > recency(current):
            delete.append(current)
            newest[group] = cache
        else:
            delete.append(cache)
    return sorted(delete, key=lambda c: c['id']), sorted(newest.values(), key=lambda c: c['id'])


def paged(call, path, field=None):
    items = []
    separator = '&' if '?' in path else '?'
    for page in range(1, MAX_PAGES + 1):
        body = call('{}{}per_page=100&page={}'.format(path, separator, page))
        batch = body.get(field, []) if field else body
        items += batch
        if len(batch) < 100:
            break
    return items


def size(caches):
    return '{:.1f} MB'.format(sum(c.get('size_in_bytes', 0) for c in caches) / 1e6)


def run(repo, call, number=None, dry_run=False, log=print):
    caches = paged(call, '/repos/{}/actions/caches'.format(repo), 'actions_caches')
    if number is not None:
        delete, kept = for_pull_request(caches, number), []
    else:
        pulls = paged(call, '/repos/{}/pulls?state=open'.format(repo))
        delete, kept = daily(caches, {p['number'] for p in pulls})
    refused = []
    for cache in delete:
        label = '{} ({}, {})'.format(cache['key'], cache.get('ref'), size([cache]))
        if dry_run:
            log('would delete ' + label)
            continue
        try:
            call('/repos/{}/actions/caches/{}'.format(repo, cache['id']), method='DELETE')
            log('deleted ' + label)
        except urllib.error.HTTPError as error:
            if error.code == 404:  # already evicted
                continue
            refused.append(cache)
            log('::warning::{}: not deleted (HTTP {})'.format(label, error.code))
    done = [c for c in delete if c not in refused]
    verb = 'to delete' if dry_run else 'deleted'
    log('{} cache(s) {} ({}), {} kept'.format(len(done), verb, size(done), len(kept)))
    return done, kept, len(refused)


def summary(delete, kept, dry_run, number):
    title = 'Cache cleanup ({}{})'.format('pull request #{}'.format(number) if number else 'daily',
                                          ', plan' if dry_run else '')
    lines = ['## ' + title, '', '| | Caches | Size |', '| --- | --- | --- |',
             '| {} | {} | {} |'.format('To delete' if dry_run else 'Deleted', len(delete), size(delete)),
             '| Kept (targeted) | {} | {} |'.format(len(kept), size(kept)), '']
    by_ref = {}
    for cache in delete:
        by_ref.setdefault(cache.get('ref'), []).append(cache)
    if by_ref:
        lines += ['| Ref | Caches | Size |', '| --- | --- | --- |']
        lines += ['| `{}` | {} | {} |'.format(ref, len(items), size(items)) for ref, items in sorted(by_ref.items())]
    return '\n'.join(lines) + '\n'


def main(argv, call=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--repo', required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--pr', type=int)
    mode.add_argument('--daily', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', args.repo):
        print('::error::`{}` is not <owner>/<name>'.format(args.repo))
        return 2
    token = os.environ.get('GITHUB_TOKEN', '')
    call = call or (lambda path, method='GET': api(path, token, method))
    try:
        delete, kept, refused = run(args.repo, call, args.pr, args.dry_run)
    except (urllib.error.URLError, ValueError, KeyError, AttributeError) as error:
        print('::error::listing failed: {}'.format(error))
        return 2
    summary_file = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary_file:
        with open(summary_file, 'a', encoding='utf-8') as handle:
            handle.write(summary(delete, kept, args.dry_run, args.pr))
    # A closed pull request of a fork gets a read-only token: never fail the close, the daily
    # run deletes what it could not. A refused deletion on the daily run is a permission problem.
    return 1 if refused and args.daily else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
