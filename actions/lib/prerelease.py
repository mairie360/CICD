"""Semver prerelease versions of the service images and contract packages (MAIR-1270).

One version from dev to prod: `release-dev` publishes `X.Y.Z-dev.N`, promote-staging retags the
same digest `X.Y.Z-rc.N`, promote-prod `X.Y.Z`. `X.Y.Z` is the version semantic-release computes
for the commit from the last `v*` tag (`fix` / `perf` -> patch, `feat` -> minor, breaking -> major;
a patch when no commit calls for a release), `N` the number of first-parent commits of main since
that tag. Both are computed once, at the dev build, and carried by the tags: `-rc.N` is always the
same commit and digest as `-dev.N`, even if a later release moved the last tag.

Standard library only; imported by next-version, resolve and prune-prerelease-tags
(`importlib`, the actions run their scripts with `python3 -I`).
"""

import re
import subprocess

STAGES = ('dev', 'rc')
RELEASE_TAG = re.compile(r'^v(\d+)\.(\d+)\.(\d+)$')
VERSION = re.compile(r'^(\d+)\.(\d+)\.(\d+)$')
PRERELEASE = re.compile(r'^(\d+\.\d+\.\d+)-(dev|rc)\.(\d+)$')
# What the stage of a promotion reads its image from, and the prerelease stage it writes.
SOURCE_STAGE = {'staging': 'dev', 'prod': 'rc'}


def parse_version(text):
    """(major, minor, patch) of `X.Y.Z`, None for anything else."""
    match = VERSION.fullmatch(text or '')
    return tuple(int(part) for part in match.groups()) if match else None


def parse_release_tag(tag):
    """(major, minor, patch) of a `vX.Y.Z` tag, None for anything else (prerelease tags included)."""
    match = RELEASE_TAG.fullmatch(tag or '')
    return tuple(int(part) for part in match.groups()) if match else None


def parse_prerelease(tag):
    """(version, stage, n) of `X.Y.Z-dev.N` / `X.Y.Z-rc.N`, None for anything else."""
    match = PRERELEASE.fullmatch(tag or '')
    if not match:
        return None
    return match.group(1), match.group(2), int(match.group(3))


def prerelease(version, stage, count):
    if parse_version(version) is None:
        raise ValueError('`{}` is not a X.Y.Z version'.format(version))
    if stage not in STAGES:
        raise ValueError('unknown prerelease stage `{}` (dev | rc)'.format(stage))
    if int(count) < 0:
        raise ValueError('negative commit count')
    return '{}-{}.{}'.format(version, stage, int(count))


def promoted(tag, stage):
    """The same prerelease on another stage: `1.4.1-dev.5` -> `1.4.1-rc.5`."""
    parsed = parse_prerelease(tag)
    if parsed is None:
        raise ValueError('`{}` is not a prerelease version'.format(tag))
    return prerelease(parsed[0], stage, parsed[2])


def target_version(published, next_version, last_tag):
    """Version the commit is heading for.

    semantic-release's next version when it would release one; otherwise (only commits that do not
    trigger a release) the next patch of the last release, so that the dev version still sorts
    after it; `1.0.0` (semantic-release's first release) in a repo without any release tag.
    """
    if published:
        if parse_version(next_version) is None:
            raise ValueError('semantic-release published `{}`, not a X.Y.Z version'.format(next_version))
        return next_version
    last = parse_release_tag(last_tag)
    if last_tag and last is None:
        raise ValueError('last release tag `{}` is not vX.Y.Z'.format(last_tag))
    if last is None:
        return '1.0.0'
    return '{}.{}.{}'.format(last[0], last[1], last[2] + 1)


def git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def first_parent_count(sha, base_tag='', cwd=None):
    """First-parent commits of `sha` since `base_tag` (every first-parent commit without one)."""
    span = '{}..{}'.format(base_tag, sha) if base_tag else sha
    return int(git('rev-list', '--first-parent', '--count', span, cwd=cwd))


def release_tags_merged(sha, cwd=None):
    """`vX.Y.Z` tags reachable from `sha`, highest version first."""
    tags = [tag for tag in git('tag', '--list', 'v*', '--merged', sha, cwd=cwd).splitlines()
            if parse_release_tag(tag) is not None]
    return sorted(tags, key=parse_release_tag, reverse=True)


def candidate_counts(sha, cwd=None):
    """Every `N` the dev build of `sha` may have used: one per release tag it contains (the last
    one at build time is one of them), plus the count without any tag."""
    counts = {first_parent_count(sha, cwd=cwd)}
    for tag in release_tags_merged(sha, cwd=cwd):
        counts.add(first_parent_count(sha, tag, cwd=cwd))
    return counts


def version_key(version):
    """Sort key of a release or prerelease version (semver precedence, dev < rc < release)."""
    parsed = parse_prerelease(version)
    if parsed:
        base, stage, count = parsed
        return parse_version(base) + (STAGES.index(stage), count)
    release = parse_version(version)
    if release is None:
        raise ValueError('`{}` is not a version'.format(version))
    return release + (len(STAGES), 0)
