#!/usr/bin/env python3
"""Delete the contract previews of a closed pull request (MAIR-1244, epic MAIR-1242).

`contract_preview` of APIs_cicd.yml publishes `@<owner>/<package>-openapi@0.0.0-pr-<n>-<sha7>` for
every push of pull request <n>. Once the pull request is closed (merged or not) they serve no one:
the consumers move to the `dev` package of the merge commit, and `contract_pins` refuses a preview
at merge time. This deletes every version `0.0.0-pr-<n>-*` of the package.

    cleanup.py --owner <owner> --package <name>-openapi --pr <n> [--dry-run]

Exit 0 (deleted, or nothing to delete) / 2 (API error).
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request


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


def previews_of(versions, number):
    pattern = re.compile(r'^0\.0\.0-pr-{}-[0-9a-f]{{7,40}}$'.format(int(number)))
    return [v for v in versions if pattern.match(v.get('name', ''))]


def cleanup(owner, package, number, call, dry_run=False, log=print):
    base = '/orgs/{}/packages/npm/{}/versions'.format(owner, urllib.parse.quote(package, safe=''))
    found = []
    for page in range(1, 21):
        try:
            versions = call('{}?per_page=100&page={}'.format(base, page))
        except urllib.error.HTTPError as error:
            if error.code == 404:  # the package was never published
                log('{}: no such package, nothing to delete'.format(package))
                return 0
            raise
        found += previews_of(versions, number)
        if len(versions) < 100:
            break
    if not found:
        log('{}: no preview of pull request #{}'.format(package, number))
        return 0
    for version in found:
        if dry_run:
            log('would delete {}@{}'.format(package, version['name']))
            continue
        try:
            call('{}/{}'.format(base, version['id']), method='DELETE')
            log('deleted {}@{}'.format(package, version['name']))
        except urllib.error.HTTPError as error:
            # The last version of a package cannot be deleted alone: say it, never fail the close.
            log('::warning::{}@{}: not deleted (HTTP {})'.format(package, version['name'], error.code))
    return 0


def main(argv, call=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--owner', required=True)
    parser.add_argument('--package', required=True)
    parser.add_argument('--pr', required=True, type=int)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    token = os.environ.get('GITHUB_TOKEN', '')
    call = call or (lambda path, method='GET': api(path, token, method))
    try:
        return cleanup(args.owner.lower(), args.package.lower(), args.pr, call, args.dry_run)
    except (urllib.error.URLError, ValueError) as error:
        print('::error::{}'.format(error))
        return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
