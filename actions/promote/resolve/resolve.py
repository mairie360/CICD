"""Resolve and check the commit a promote-staging / promote-prod run promotes (MAIR-494).

Standard library only. Reads its parameters from the environment (see `main`) and writes `sha`,
`image`, `digest`, `extra_digest`, `source_stage` and the versions of the commit (`source_version`,
`dev_version`, `rc_version`, `version`, `count`) to $GITHUB_OUTPUT. A promotion is refused (exit 1)
when the commit is not on main, or is not yet on the previous environment:

- staging: its dev image `X.Y.Z-dev.N` exists (both images for the database) and the main CI run
  of the commit released it (`release-dev` job green, no failed job);
- prod: its staging image `X.Y.Z-rc.N` exists. In a dry run (MAIR-1007: gates only, nothing
  promoted) a commit not on staging yet is accepted from its dev image, so the prod gates can run
  on main every night.

MAIR-1270: the tags no longer carry the commit. The image of a commit is the prerelease tag of the
source stage whose `N` is one the commit can have (first-parent commits since one of the release
tags it contains, see actions/lib/prerelease.py) and whose `org.opencontainers.image.revision`
label is the commit. The cosign signature (bound to the commit) and the digest are checked again by
`release/docker-release` when it tags.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path


def _load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[2] / 'lib' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prerelease = _load('prerelease')
ghcr = _load('ghcr')

# Commits that never get an image of their own: the release journal (pushed by the release app
# after a release) and anything else pushed with `[skip ci]`.
SKIP_RE = re.compile(r'^docs\(release-journal\):|\[skip ci\]|\[ci skip\]', re.IGNORECASE)
RELEASE_DEV_JOB_RE = re.compile(r'release[ _-](to[ _-])?dev$', re.IGNORECASE)
FAILED = {'failure', 'timed_out', 'startup_failure'}
SOURCE_STAGE = {'staging': 'dev', 'prod': 'staging'}
# MAIR-1007: stages a dry run may take the image from, in order of preference.
DRY_RUN_STAGES = {'staging': ['dev'], 'prod': ['staging', 'dev']}
# MAIR-1270: prerelease suffix of the images of each environment.
PRERELEASE_STAGE = {'dev': 'dev', 'staging': 'rc'}
MAX_COMMITS = 50


class Refused(Exception):
    pass


def git(*args):
    return subprocess.run(['git', *args], check=True, capture_output=True, text=True).stdout.strip()


def skipped(subject):
    return bool(SKIP_RE.search(subject))


def first_parent_commits(branch_ref):
    """(sha, subject) of the first-parent history of the branch, newest first."""
    out = git('log', '--first-parent', f'--max-count={MAX_COMMITS}', '--format=%H %s', branch_ref)
    return [tuple(line.split(' ', 1)) if ' ' in line else (line, '') for line in out.splitlines()]


def pick_default(commits, target, has_source_tag):
    """Commit promoted when no sha is given.

    staging: the newest commit of main that has a pipeline (journal / `[skip ci]` commits left
    out); it is refused later if its dev release is not done. prod: the newest commit of main
    already released on staging.
    """
    for sha, subject in commits:
        if skipped(subject):
            continue
        if target == 'staging' or has_source_tag(sha):
            return sha
    if target == 'staging':
        raise Refused('no commit with a pipeline in the last {} commits of main'.format(MAX_COMMITS))
    raise Refused('none of the last {} commits of main is released on staging'.format(MAX_COMMITS))


def check_ci_jobs(jobs):
    """Refusal reason for the jobs of the main CI run of the commit, or None when it is good."""
    release_dev = [job for job in jobs if RELEASE_DEV_JOB_RE.search(job.get('name', ''))]
    if not release_dev:
        return 'the main CI run has no release-dev job'
    if not any(job.get('conclusion') == 'success' for job in release_dev):
        states = ', '.join('{}={}'.format(job.get('status'), job.get('conclusion')) for job in release_dev)
        return 'release-dev of the main CI run did not succeed ({})'.format(states)
    failed = sorted(job['name'] for job in jobs if job.get('conclusion') in FAILED)
    if failed:
        return 'jobs of the main CI run failed: {}'.format(', '.join(failed))
    return None


def check_run_status(run):
    """Refusal reason while the main run of the commit can still fail, None once it is settled.

    `waiting` is a v4 run held on its Staging / Prod approval: every check before it has a verdict.
    """
    if run.get('status') in ('completed', 'waiting'):
        return None
    return 'the main CI run is still {}: wait for it to finish'.format(run.get('status'))


def latest_run(runs, branch):
    candidates = [run for run in runs if run.get('head_branch') == branch and run.get('event') == 'push']
    if not candidates:
        return None
    return max(candidates, key=lambda run: (run.get('run_number', 0), run.get('run_attempt', 0)))


def api(path, token):
    base = os.environ.get('GITHUB_API_URL', 'https://api.github.com')
    request = urllib.request.Request(base + path, headers={
        'Accept': 'application/vnd.github+json',
        'Authorization': 'Bearer ' + token,
        'X-GitHub-Api-Version': '2022-11-28',
    })
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def check_ci(repository, workflow, sha, branch, token):
    query = urllib.parse.urlencode({'head_sha': sha, 'event': 'push', 'per_page': 30})
    runs = api('/repos/{}/actions/workflows/{}/runs?{}'.format(repository, urllib.parse.quote(workflow), query), token)
    run = latest_run(runs.get('workflow_runs', []), branch)
    if run is None:
        raise Refused('no {} run on {} for {}'.format(workflow, branch, sha[:7]))
    reason = check_run_status(run)
    if reason:
        raise Refused('{} ({})'.format(reason, run.get('html_url', run['id'])))
    jobs = api('/repos/{}/actions/runs/{}/jobs?per_page=100'.format(repository, run['id']), token).get('jobs', [])
    reason = check_ci_jobs(jobs)
    if reason:
        raise Refused('{} ({})'.format(reason, run.get('html_url', run['id'])))
    print('Main CI run OK: {}'.format(run.get('html_url', run['id'])))


class Images:
    """Prerelease tags of the images of the repo, read once per image (MAIR-1270)."""

    def __init__(self, registry):
        self.registry = registry
        self._tags = {}
        self._revisions = {}

    def tags(self, image):
        if image not in self._tags:
            self._tags[image] = self.registry.tags(image)
        return self._tags[image]

    def revision(self, image, tag):
        if (image, tag) not in self._revisions:
            self._revisions[(image, tag)] = self.registry.revision(image, tag)
        return self._revisions[(image, tag)]

    def find(self, image, sha, stage, counts=None):
        """Prerelease tag of `sha` on `stage` (`X.Y.Z-dev.N` / `X.Y.Z-rc.N`), None without one.

        Only the tags whose N the commit can have are read (their revision label must be the
        commit); the highest version wins when a rerun of the dev build left two.
        """
        suffix = PRERELEASE_STAGE[stage]
        counts = prerelease.candidate_counts(sha) if counts is None else counts
        candidates = [tag for tag in self.tags(image)
                      if (prerelease.parse_prerelease(tag) or (None, None, None))[1] == suffix
                      and prerelease.parse_prerelease(tag)[2] in counts]
        for tag in sorted(candidates, key=prerelease.version_key, reverse=True):
            if self.revision(image, tag) == sha:
                return tag
        return None


def resolve_sha(requested, branch_ref):
    if not re.fullmatch(r'[0-9a-fA-F]{7,40}', requested):
        raise Refused('`{}` is not a commit sha'.format(requested))
    try:
        sha = git('rev-parse', '--verify', '--quiet', requested + '^{commit}')
    except subprocess.CalledProcessError:
        raise Refused('commit {} not found'.format(requested))
    if subprocess.run(['git', 'merge-base', '--is-ancestor', sha, branch_ref]).returncode != 0:
        raise Refused('commit {} is not on {}'.format(sha[:7], branch_ref))
    return sha


def main(env, registry=None):
    target = env['TARGET']
    if target not in SOURCE_STAGE:
        raise Refused('unknown target `{}` (staging | prod)'.format(target))
    dry_run = env.get('DRY_RUN', 'false').strip().lower() == 'true'
    stages = DRY_RUN_STAGES[target] if dry_run else [SOURCE_STAGE[target]]
    branch = env.get('BRANCH', 'main')
    branch_ref = 'origin/' + branch
    owner = env['GITHUB_REPOSITORY_OWNER'].lower()
    images = ['ghcr.io/{}/{}'.format(owner, env['PACKAGE_NAME'].lower())]
    if env.get('EXTRA_PACKAGE_NAME'):
        images.append('ghcr.io/{}/{}'.format(owner, env['EXTRA_PACKAGE_NAME'].lower()))
    registry = registry or ghcr.Registry(env.get('GITHUB_ACTOR', ''), env['GITHUB_TOKEN'])
    found = Images(registry)

    def released(candidate):
        counts = prerelease.candidate_counts(candidate)
        return any(found.find(images[0], candidate, stage, counts) for stage in stages)

    requested = env.get('SHA_INPUT', '').strip()
    if requested:
        sha = resolve_sha(requested, branch_ref)
    else:
        sha = pick_default(first_parent_commits(branch_ref), target, released)
        print('No sha given: promoting {}'.format(sha[:7]))

    # The first stage holding the primary image; every image must then have that same tag.
    counts = prerelease.candidate_counts(sha)
    stage, tag = next(((stage, found.find(images[0], sha, stage, counts)) for stage in stages
                       if found.find(images[0], sha, stage, counts)), (stages[0], None))
    if tag is None:
        raise Refused('{} has no {} image of {} (X.Y.Z-{}.N labelled with the commit): promote {} to {} first'.format(
            images[0], stage, sha[:7], PRERELEASE_STAGE[stage], sha[:7], stage))
    digests = []
    for image in images:
        digest = registry.digest(image, tag)
        if digest is None or found.revision(image, tag) != sha:
            raise Refused('{}:{} is not an image of {}: promote {} to {} first'.format(image, tag, sha[:7], sha[:7], stage))
        print('{}:{} -> {}'.format(image, tag, digest))
        digests.append(digest)
    if dry_run:
        print('Dry run: the gates run on the {} image, nothing is promoted'.format(stage))

    if target == 'staging':
        check_ci(env['GITHUB_REPOSITORY'], env.get('CI_WORKFLOW', 'cicd.yml'), sha, branch, env['GITHUB_TOKEN'])

    version, _, count = prerelease.parse_prerelease(tag)
    return {
        'sha': sha,
        'image': images[0],
        'digest': digests[0],
        'extra_digest': digests[1] if len(digests) > 1 else '',
        'source_stage': stage,
        'source_version': tag,
        'version': version,
        'count': str(count),
        'dev_version': prerelease.promoted(tag, 'dev'),
        'rc_version': prerelease.promoted(tag, 'rc'),
    }


if __name__ == '__main__':
    try:
        outputs = main(os.environ)
    except (Refused, ghcr.RegistryError) as refusal:
        print('::error title=promote::{}'.format(refusal))
        sys.exit(1)
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as out:
        for key, value in outputs.items():
            out.write('{}={}\n'.format(key, value))
    with open(os.environ.get('GITHUB_STEP_SUMMARY', os.devnull), 'a', encoding='utf-8') as summary:
        if os.environ.get('DRY_RUN', 'false').strip().lower() == 'true':
            summary.write('Dry run of the {} gates on `{}` (`{}`, `{}` from {}): nothing is promoted\n'.format(
                os.environ['TARGET'], outputs['sha'], outputs['digest'], outputs['source_version'], outputs['source_stage']))
        else:
            summary.write('Promoting `{}` to **{}** (`{}`, `{}`)\n'.format(
                outputs['sha'], os.environ['TARGET'], outputs['source_version'], outputs['digest']))
