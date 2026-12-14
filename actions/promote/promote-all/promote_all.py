#!/usr/bin/env python3
"""Promote the whole platform in one run (MAIR-1243, epic MAIR-1242).

Used by `.github/workflows/promote-all.yml` of this repo. A platform promotion used to be a chain
of releases, one repo after the other, each embedding the previous one (44 PRs for MAIR-1204).
Every service image is already built once on dev (`dev-<sha>`, release-dev of the stack
workflows): promoting is only retagging it, which each repo's `promote-staging.yml` /
`promote-prod.yml` does after its gates. This script drives them, layer after layer, and writes
the one Deploiment change that pins the new tags.

    promote_all.py plan --env staging|prod [--manifest releases/<v>.yaml] --out plan.json
    promote_all.py dispatch --env staging|prod --repo <Repo> --sha <sha>
    promote_all.py deploiment --env staging|prod --plan plan.json --dir <Deploiment checkout>
                              [--manifest releases/<v>.yaml] --summary summary.md

Layers: the staging / prod gates of a service run its compose stacks against the images of its
upstreams at the stage under test (`ghcr.io/mairie360/<name>:${UPSTREAM_TAG}`, MAIR-998), so an
upstream is promoted before what runs on top of it: the database, the authentication API, the
business and compliance APIs, the BFF, the fronts. Repos of one layer run in parallel.

A repo whose commit is already promoted (staging: every image has `staging-<sha7>`; prod: a
`v*` tag of the repo points at the commit) is not dispatched again: its tag still goes into the
Deploiment change when the environment does not pin it yet.

Contract pins (`@mairie360/*-openapi`) are never touched here: a consumer bumps its contract only
when its code needs a new route or field (MAIR-998), and its own CI proves it.

Standard library only (runs on a bare runner). Exit 0 / 1 (a promotion failed, nothing to do is
not a failure) / 2 (usage, API error).
"""
import argparse
import calendar
import importlib.util
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The skip rule of the promotions (release journal and `[skip ci]` commits have no pipeline) and
# the GHCR digest lookup of the nightly check: one definition each.
resolve = _load('resolve', HERE.parent / 'resolve' / 'resolve.py')
nightly = _load('nightly_check', HERE.parent / 'nightly-check' / 'check.py')

OWNER = 'mairie360'

# Every service repo of the merged platform (MAIR-1240), with its layer and the images its
# release-dev publishes. Same list as Deploiment's scripts/release-manifest.py (REPOS).
REPOS = [
    {'repo': 'Database', 'layer': 1, 'images': ['database', 'liquibase-migrations']},
    {'repo': 'Auth_API', 'layer': 2, 'images': ['auth-api']},
    {'repo': 'Mairie360_API', 'layer': 3, 'images': ['mairie360-api']},
    {'repo': 'Compliance_API', 'layer': 3, 'images': ['compliance-api']},
    {'repo': 'Mairie360_BFF', 'layer': 4, 'images': ['bff-mairie360']},
    {'repo': 'Login_Web_Service', 'layer': 5, 'images': ['login-front']},
    {'repo': 'Mairie360_Web_Service', 'layer': 5, 'images': ['mairie360-front']},
]
LAYERS = sorted({entry['layer'] for entry in REPOS})
ENVIRONMENTS = ('staging', 'prod')
WORKFLOWS = {'staging': 'promote-staging.yml', 'prod': 'promote-prod.yml'}
# Values file of the mairie360 group that pins the tags of each environment.
VALUES = {
    'staging': 'clusters/mairie360/instances/staging/values.yaml',
    'prod': 'clusters/_base/prod.yaml',
}
# Images pinned as a top-level block (`database:\n  image:\n    tag: "..."`) instead of an
# `image: { repository: ghcr.io/mairie360/<name>, tag: "..." }` entry of an instance list.
BLOCK_KEYS = {'database': 'database', 'liquibase-migrations': 'liquibase'}
SHA = re.compile(r'^[0-9a-f]{40}$')
SEMVER_TAG = re.compile(r'^v(\d+\.\d+\.\d+)$')


class ApiError(Exception):
    pass


def api(path, token, method='GET', body=None):
    """GitHub REST call; returns the decoded JSON (None for an empty answer)."""
    base = os.environ.get('GITHUB_API_URL', 'https://api.github.com')
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base + path, data=data, method=method, headers={
        'Accept': 'application/vnd.github+json',
        'Authorization': 'Bearer ' + token,
        'X-GitHub-Api-Version': '2022-11-28',
        **({'Content-Type': 'application/json'} if data else {}),
    })
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        raise ApiError('{} {}: HTTP {}'.format(method, path, error.code)) from error
    except urllib.error.URLError as error:
        raise ApiError('{} {}: {}'.format(method, path, error.reason)) from error
    return json.loads(raw) if raw.strip() else None


# -- plan ------------------------------------------------------------------------------------


def parse_manifest(text):
    """{repo: sha} of a Deploiment release manifest (releases/<version>.yaml, MAIR-1006).

    The format is fixed and checked by Deploiment's CI; reading it with a regex keeps this script
    free of PyYAML.
    """
    shas, current = {}, None
    for line in text.splitlines():
        repo = re.match(r'^  ([A-Za-z0-9_]+):\s*$', line)
        if repo:
            current = repo.group(1)
            continue
        sha = re.match(r'^    sha:\s*"?([0-9a-f]{40})"?\s*(#.*)?$', line)
        if sha and current:
            shas[current] = sha.group(1)
    missing = [entry['repo'] for entry in REPOS if entry['repo'] not in shas]
    if missing:
        raise ValueError('release manifest: no sha for {}'.format(', '.join(missing)))
    return shas


def newest_with_pipeline(repo, call):
    """Main's newest commit that had a pipeline (the default commit of the promotions)."""
    for commit in call('/repos/{}/{}/commits?sha=main&per_page=30'.format(OWNER, repo)):
        if not resolve.skipped(commit['commit']['message'].splitlines()[0]):
            return commit['sha']
    raise ApiError('{}: no commit with a pipeline in the last 30 commits of main'.format(repo))


def release_tag(repo, sha, call):
    """X.Y.Z of the `vX.Y.Z` tag of the repo that points at sha, None when there is none."""
    for page in range(1, 6):
        tags = call('/repos/{}/{}/tags?per_page=100&page={}'.format(OWNER, repo, page))
        for tag in tags:
            match = SEMVER_TAG.match(tag['name'])
            if match and tag['commit']['sha'] == sha:
                return match.group(1)
        if len(tags) < 100:
            break
    return None


def promoted(env, entry, sha, call, lookup):
    """(already promoted?, why) for one repo's commit."""
    if env == 'staging':
        tag = 'staging-' + sha[:7]
        missing = [image for image in entry['images'] if not lookup(image, tag)]
        if missing:
            return False, '{} not found'.format(', '.join('{}:{}'.format(i, tag) for i in missing))
        return True, '{} already published'.format(tag)
    version = release_tag(entry['repo'], sha, call)
    if version:
        return True, 'v{} already points at {}'.format(version, sha[:7])
    return False, 'no release tag on {}'.format(sha[:7])


def plan(env, call, lookup, manifest=None):
    """One entry per repo: its commit, whether to dispatch its promotion, and why."""
    entries = []
    for entry in REPOS:
        sha = manifest[entry['repo']] if manifest else newest_with_pipeline(entry['repo'], call)
        done, why = promoted(env, entry, sha, call, lookup)
        entries.append({
            'repo': entry['repo'], 'layer': entry['layer'], 'images': entry['images'],
            'sha': sha, 'action': 'skip' if done else 'promote', 'why': why,
        })
    return entries


def layer_outputs(entries):
    """{"layer1": "[...]", ...}: the repos to dispatch per layer, as JSON matrices."""
    return {
        'layer{}'.format(layer): json.dumps([
            {'repo': e['repo'], 'sha': e['sha']}
            for e in entries if e['layer'] == layer and e['action'] == 'promote'])
        for layer in LAYERS
    }


def plan_summary(env, entries):
    lines = ['## Promote all: {}'.format(env), '', '| Layer | Repo | Commit | Action | Why |',
             '| --- | --- | --- | --- | --- |']
    for e in entries:
        lines.append('| {} | {} | `{}` | {} | {} |'.format(
            e['layer'], e['repo'], e['sha'][:7], e['action'], e['why']))
    return '\n'.join(lines) + '\n'


# -- dispatch --------------------------------------------------------------------------------


def dispatch(env, repo, sha, call, now=time.time, sleep=time.sleep, timeout=6 * 3600, poll=30, log=print):
    """Start the repo's promotion of sha and wait for it. True when it succeeded."""
    workflow = WORKFLOWS[env]
    base = '/repos/{}/{}/actions/workflows/{}'.format(OWNER, repo, workflow)
    started = now()
    answer = call(base + '/dispatches', method='POST',
                  body={'ref': 'main', 'inputs': {'sha': sha}, 'return_run_details': True})
    run_id = (answer or {}).get('workflow_run_id')
    deadline = started + timeout
    while run_id is None:
        # Older API without run details: the newest dispatch run created after ours started.
        runs = call(base + '/runs?event=workflow_dispatch&per_page=10').get('workflow_runs', [])
        mine = [r for r in runs if _epoch(r['created_at']) >= started - 5]
        if mine:
            run_id = min(mine, key=lambda r: _epoch(r['created_at']))['id']
            break
        if now() > deadline:
            log('::error::{}: the {} run never appeared'.format(repo, workflow))
            return False
        sleep(poll)
    url = 'https://github.com/{}/{}/actions/runs/{}'.format(OWNER, repo, run_id)
    log('{}: {} of {} -> {}'.format(repo, workflow, sha[:7], url))
    while True:
        run = call('/repos/{}/{}/actions/runs/{}'.format(OWNER, repo, run_id))
        if run.get('status') == 'completed':
            if run.get('conclusion') == 'success':
                log('{}: promoted ({})'.format(repo, url))
                return True
            log('::error::{}: {} ended {} ({})'.format(repo, workflow, run.get('conclusion'), url))
            return False
        if now() > deadline:
            log('::error::{}: {} still {} after {} h ({})'.format(
                repo, workflow, run.get('status'), timeout // 3600, url))
            return False
        sleep(poll)


def _epoch(stamp):
    return calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ'))


# -- deploiment ------------------------------------------------------------------------------


def set_tag(text, image, tag):
    """(text with image pinned to tag, previous tag or None when the image is not pinned there)."""
    inline = re.compile(r'(repository:\s*ghcr\.io/mairie360/{}\s*,\s*tag:\s*")([^"]*)(")'.format(re.escape(image)))
    match = inline.search(text)
    if match:
        return text[:match.start(2)] + tag + text[match.end(2):], match.group(2)
    key = BLOCK_KEYS.get(image)
    if key:
        block = re.compile(r'(?m)^{}:\n(?:[ \t].*\n|\n)*?  image:\n(?:    (?!tag:).*\n)*?    tag:\s*"([^"]*)"'.format(re.escape(key)))
        match = block.search(text)
        if match:
            return text[:match.start(1)] + tag + text[match.end(1):], match.group(1)
    return text, None


def target_tag(env, entry, call):
    if env == 'staging':
        return 'staging-' + entry['sha'][:7]
    return release_tag(entry['repo'], entry['sha'], call)


def fill_manifest(text, versions):
    """Release manifest with `semver` filled in for the repos released to prod (MAIR-1006)."""
    out, current = [], None
    for line in text.splitlines(keepends=True):
        repo = re.match(r'^  ([A-Za-z0-9_]+):\s*$', line)
        if repo:
            current = repo.group(1)
        semver = re.match(r'^(    semver:\s*)null\s*$', line)
        if semver and versions.get(current):
            line = '{}"{}"\n'.format(semver.group(1), versions[current])
        out.append(line)
    return ''.join(out)


def update_deploiment(env, entries, root, call, manifest_path=None):
    """Pin the promoted tags in the environment's values; returns the rows of the change."""
    values_path = Path(root) / VALUES[env]
    text = values_path.read_text(encoding='utf-8')
    rows, versions = [], {}
    for entry in entries:
        tag = target_tag(env, entry, call)
        if not tag:
            rows.append((entry['repo'], '-', '-', '-', 'no release tag on {}: prod keeps its version'.format(entry['sha'][:7])))
            continue
        versions[entry['repo']] = tag
        for image in entry['images']:
            text, previous = set_tag(text, image, tag)
            if previous is None:
                rows.append((entry['repo'], image, '-', tag, 'not declared in {}: left out'.format(VALUES[env])))
            elif previous == tag:
                rows.append((entry['repo'], image, previous, tag, 'already pinned'))
            else:
                rows.append((entry['repo'], image, previous, tag, 'updated'))
    values_path.write_text(text, encoding='utf-8')
    if env == 'prod' and manifest_path:
        path = Path(root) / manifest_path
        path.write_text(fill_manifest(path.read_text(encoding='utf-8'), versions), encoding='utf-8')
    return rows


def deploiment_summary(env, rows):
    lines = ['## Deploiment change ({})'.format(VALUES[env]), '',
             '| Repo | Image | From | To | |', '| --- | --- | --- | --- | --- |']
    for row in rows:
        lines.append('| {} | {} | `{}` | `{}` | {} |'.format(*row))
    return '\n'.join(lines) + '\n'


# -- CLI -------------------------------------------------------------------------------------


def _github_output(values):
    path = os.environ.get('GITHUB_OUTPUT')
    if path:
        with open(path, 'a', encoding='utf-8') as out:
            for key, value in values.items():
                out.write('{}={}\n'.format(key, value))


def main(argv, call=None, lookup=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('plan')
    p.add_argument('--env', choices=ENVIRONMENTS, required=True)
    p.add_argument('--manifest')
    p.add_argument('--out', required=True)
    p.add_argument('--summary')
    d = sub.add_parser('dispatch')
    d.add_argument('--env', choices=ENVIRONMENTS, required=True)
    d.add_argument('--repo', choices=[e['repo'] for e in REPOS], required=True)
    d.add_argument('--sha', required=True)
    u = sub.add_parser('deploiment')
    u.add_argument('--env', choices=ENVIRONMENTS, required=True)
    u.add_argument('--plan', required=True)
    u.add_argument('--dir', required=True)
    u.add_argument('--manifest')
    u.add_argument('--summary')
    args = parser.parse_args(argv)

    token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN') or ''
    call = call or (lambda path, **kw: api(path, token, **kw))
    lookup = lookup or (lambda image, tag: nightly.registry_digest(image, tag, token))
    try:
        if args.command == 'plan':
            manifest = None
            if args.manifest:
                manifest = parse_manifest(Path(args.manifest).read_text(encoding='utf-8'))
            entries = plan(args.env, call, lookup, manifest)
            Path(args.out).write_text(json.dumps(entries, indent=2) + '\n', encoding='utf-8')
            text = plan_summary(args.env, entries)
            print(text)
            if args.summary:
                Path(args.summary).write_text(text, encoding='utf-8')
            _github_output(layer_outputs(entries))
            return 0
        if args.command == 'dispatch':
            if not SHA.match(args.sha):
                print('--sha must be a full commit sha', file=sys.stderr)
                return 2
            return 0 if dispatch(args.env, args.repo, args.sha, call) else 1
        entries = json.loads(Path(args.plan).read_text(encoding='utf-8'))
        rows = update_deploiment(args.env, entries, args.dir, call, args.manifest)
        text = deploiment_summary(args.env, rows)
        print(text)
        if args.summary:
            Path(args.summary).write_text(text, encoding='utf-8')
        _github_output({'changed': 'true' if any(r[4] == 'updated' for r in rows) else 'false'})
        return 0
    except (ApiError, ValueError, OSError) as error:
        print('::error::{}'.format(error))
        return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
