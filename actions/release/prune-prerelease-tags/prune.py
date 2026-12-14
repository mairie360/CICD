"""Remove the prerelease tags a prod release made obsolete (MAIR-1270).

Last step of promote-prod (`continue-on-error`). After `X.Y.Z` is released on a commit, the
`-dev.N` / `-rc.N` tags of that version, and of the lower versions that were never released, only
make the tag list grow. They are removed when the image they point to was built from the released
commit or one of its ancestors: a commit built after the release keeps its tags, and can still be
promoted. Only tags go: a digest is never deleted, so an image that was never promoted stays
pullable by `@sha256:…`, and the npm prereleases are not touched.

GHCR cannot delete a tag alone: the tag is moved onto an empty placeholder manifest (actions/lib/
ghcr.py), whose package version is then deleted through the GitHub Packages API. If that deletion
is refused, the tag is still off the image (a warning names the placeholder left behind).

Standard library only. Environment: IMAGES (one `ghcr.io/<owner>/<name>` per line), SHA, VERSION,
GITHUB_TOKEN, GITHUB_ACTOR, GITHUB_API_URL; a table goes to $GITHUB_STEP_SUMMARY.
"""

import importlib.util
import json
import os
import subprocess
import sys
import urllib.error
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


def is_ancestor(commit, sha):
    """True when `commit` is `sha` or one of its ancestors (unknown commits are not)."""
    return subprocess.run(['git', 'merge-base', '--is-ancestor', commit, sha],
                          capture_output=True).returncode == 0


def obsolete(tags, version):
    """Prerelease tags of `version` and of lower versions, highest first."""
    released = prerelease.parse_version(version)
    if released is None:
        raise ValueError('`{}` is not a X.Y.Z version'.format(version))
    found = [tag for tag in tags
             if prerelease.parse_prerelease(tag)
             and prerelease.parse_version(prerelease.parse_prerelease(tag)[0]) <= released]
    return sorted(found, key=prerelease.version_key, reverse=True)


class Packages:
    """GitHub Packages API: deletes the package version of a placeholder manifest."""

    def __init__(self, token, api=None):
        self.token = token
        self.api = api or os.environ.get('GITHUB_API_URL', 'https://api.github.com')

    def _call(self, path, method='GET'):
        request = urllib.request.Request(self.api + path, method=method, headers={
            'Accept': 'application/vnd.github+json', 'Authorization': 'Bearer ' + self.token,
            'X-GitHub-Api-Version': '2022-11-28'})
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read()
            return json.loads(body) if body else None

    def delete_digest(self, owner, name, digest):
        quoted = urllib.parse.quote(name, safe='')
        for scope in ('orgs', 'users'):
            base = '/{}/{}/packages/container/{}/versions'.format(scope, owner, quoted)
            try:
                for page in range(1, 6):
                    versions = self._call('{}?per_page=100&page={}'.format(base, page))
                    if not versions:
                        break
                    for version in versions:
                        if version.get('name') == digest:
                            self._call('{}/{}'.format(base, version['id']), method='DELETE')
                            return True
                return False
            except urllib.error.HTTPError as error:
                if error.code == 404 and scope == 'orgs':
                    continue
                raise
        return False


def prune(images, sha, version, registry, packages, ancestor=is_ancestor, log=print):
    """Rows (image, tag, outcome) of every prerelease tag looked at."""
    rows = []
    for image in images:
        owner, name = ghcr.repository(image).split('/', 1)
        for tag in obsolete(registry.tags(image), version):
            revision = registry.revision(image, tag)
            if not revision:
                rows.append((image, tag, 'kept: no revision label'))
                continue
            if not ancestor(revision, sha):
                rows.append((image, tag, 'kept: built from {}, after the release'.format(revision[:7])))
                continue
            note = 'Tag {} removed after the release of {} ({})'.format(tag, version, sha[:7])
            try:
                placeholder = registry.move_tag_to_placeholder(image, tag, note)
            except (ghcr.RegistryError, urllib.error.URLError) as error:
                log('::warning title=prune-prerelease-tags::{}:{} kept: {}'.format(image, tag, error))
                rows.append((image, tag, 'kept: {}'.format(error)))
                continue
            try:
                deleted = packages.delete_digest(owner, name, placeholder)
            except urllib.error.URLError as error:
                deleted = False
                log('::warning title=prune-prerelease-tags::placeholder {} of {} left: {}'.format(placeholder, tag, error))
            rows.append((image, tag, 'removed' if deleted else 'removed (placeholder {} left)'.format(placeholder[:19])))
            log('{}:{} removed'.format(image, tag))
    return rows


def main(env):
    images = [line.strip() for line in env.get('IMAGES', '').splitlines() if line.strip()]
    registry = ghcr.Registry(env.get('GITHUB_ACTOR', ''), env['GITHUB_TOKEN'])
    rows = prune(images, env['SHA'], env['VERSION'].strip(), registry, Packages(env['GITHUB_TOKEN']))
    with open(env.get('GITHUB_STEP_SUMMARY', os.devnull), 'a', encoding='utf-8') as summary:
        summary.write('### Prerelease tags after {}\n\n'.format(env['VERSION']))
        if not rows:
            summary.write('No prerelease tag to remove.\n')
        else:
            summary.write('| Image | Tag | Outcome |\n| --- | --- | --- |\n')
            for image, tag, outcome in rows:
                summary.write('| `{}` | `{}` | {} |\n'.format(image, tag, outcome))
    return rows


if __name__ == '__main__':
    try:
        main(os.environ)
    except (ValueError, KeyError, ghcr.RegistryError, urllib.error.URLError) as error:
        print('::warning title=prune-prerelease-tags::{}'.format(error))
        sys.exit(1)
