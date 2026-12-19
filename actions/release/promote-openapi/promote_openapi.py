"""Republish an OpenAPI contract package under the version of a promotion (MAIR-999, MAIR-815).

The package of a commit is generated once, by `release-dev` (`X.Y.Z-dev.N` since MAIR-1270, then
`X.Y.Z-rc.N` on staging and `X.Y.Z` in prod). promote-staging and promote-prod used to regenerate it (`cargo
open_api` compiles the whole API, orval runs again) only to publish the same files under another
version. This script downloads the package of the source version, changes `version` in its
`package.json` and publishes it under the target version and dist-tag: the contents cannot differ
from what dev tested, and the promotion no longer compiles anything.

MAIR-815: a package is published only when its contract changes.

- A commit whose contract did not change has no dev (or rc) package of its own: the source is the
  package it reused (`reused_source`).
- When the package the target dist-tag (`staging`, `latest`) points at already carries the same
  `contractHash`, nothing is published: the consumers keep their pin, no bump.

Standard library only. Parameters come from the environment (see `main`); writes to $GITHUB_OUTPUT:

- `published`: `true` when a package carrying the commit's contract is available under the target
  dist-tag (published now, by an earlier attempt, or kept because the contract did not change);
  `false` when the source does not exist (a commit released before MAIR-999, a package removed):
  the caller falls back to generating the package;
- `republished`: `true` only when this run published a new version;
- `version`: the version carrying the contract for the consumers (empty when `published=false`).

Any other npm error fails the step: a registry or token problem must not silently fall back.
"""

import importlib.util
import json
import os
import sys
import tarfile
import tempfile
from pathlib import Path


def _load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[2] / 'lib' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prerelease = _load('prerelease')
package = _load('openapi_package')
Failed = package.Failed
npm = package.npm
not_found = package.not_found


def exists(spec, userconfig):
    """True when `spec` (name@version) is published, False on a 404, raises on any other error."""
    return package.view(spec, userconfig) is not None


def reused_source(name, source, userconfig):
    """The package a commit reused because its contract did not change (MAIR-815).

    publish-openapi-* skips a commit whose contract equals the package of the dist-tag, which is
    the newest version of that stage published before it. That package is the newest published
    version of the same stage (`-dev.` / `-rc.`) at or below `source`. Only a package carrying a
    `contractHash` can stand for it: one published before MAIR-815 was never reused.
    Returns (version, manifest) or None.
    """
    parsed = prerelease.parse_prerelease(source)
    if parsed is None:
        return None
    stage, limit = parsed[1], prerelease.version_key(source)
    candidates = []
    for version in package.versions(name, userconfig):
        other = prerelease.parse_prerelease(version)
        if other and other[1] == stage and prerelease.version_key(version) <= limit:
            candidates.append(version)
    if not candidates:
        return None
    newest = max(candidates, key=prerelease.version_key)
    manifest = package.view('{}@{}'.format(name, newest), userconfig)
    if manifest is None or package.stored_hash(manifest) is None:
        return None
    return newest, manifest


def safe_members(archive, root):
    """Members of the npm tarball, refusing anything that would land outside `root`."""
    base = Path(root).resolve()
    for member in archive.getmembers():
        target = (base / member.name).resolve()
        if base != target and base not in target.parents:
            raise Failed('unexpected path in the package tarball: {}'.format(member.name))
        if not (member.isfile() or member.isdir()):
            raise Failed('unexpected entry in the package tarball: {}'.format(member.name))
        yield member


def repack(name, source, target, dist_tag, userconfig, workdir):
    result = npm(['pack', '{}@{}'.format(name, source), '--json', '--pack-destination', str(workdir)], userconfig,
                 cwd=workdir)
    if result.returncode != 0:
        if not_found(result):
            return False
        raise Failed('npm pack {}@{} failed: {}'.format(name, source, (result.stderr or result.stdout).strip()))
    tarballs = sorted(Path(workdir).glob('*.tgz'))
    if len(tarballs) != 1:
        raise Failed('npm pack produced {} tarballs'.format(len(tarballs)))
    extract = Path(workdir) / 'extract'
    extract.mkdir()
    with tarfile.open(tarballs[0]) as archive:
        archive.extractall(extract, members=list(safe_members(archive, extract)))
    package_dir = extract / 'package'
    manifest_path = package_dir / 'package.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if manifest.get('name') != name:
        raise Failed('the tarball holds {}, expected {}'.format(manifest.get('name'), name))
    manifest['version'] = target
    manifest_path.write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    result = npm(['publish', str(package_dir), '--access', 'restricted', '--tag', dist_tag], userconfig, cwd=workdir)
    if result.returncode != 0:
        raise Failed('npm publish {}@{} failed: {}'.format(name, target, (result.stderr or result.stdout).strip()))
    return True


def main(env):
    owner = env['GITHUB_REPOSITORY_OWNER'].lower()
    name = package.full_name(owner, env['PACKAGE_NAME'])
    source, target = env['FROM_VERSION'].strip(), env['TO_VERSION'].strip()
    dist_tag = env.get('DIST_TAG', '').strip() or 'latest'
    if not source or not target:
        raise Failed('from_version and to_version are required')
    with tempfile.TemporaryDirectory() as tmp:
        userconfig = package.write_userconfig(tmp, owner)
        if exists('{}@{}'.format(name, target), userconfig):
            print('{}@{} is already published (earlier attempt): nothing to do'.format(name, target))
            return {'published': 'true', 'republished': 'false', 'version': target}
        manifest = package.view('{}@{}'.format(name, source), userconfig)
        if manifest is None:
            reused = reused_source(name, source, userconfig)
            if reused is None:
                print('::warning title=promote-openapi::{}@{} does not exist: the package is generated again'
                      .format(name, source))
                return {'published': 'false', 'republished': 'false', 'version': ''}
            print('{}@{} was not published (contract unchanged): its contract is the one of {}'
                  .format(name, source, reused[0]))
            source, manifest = reused
        wanted = package.stored_hash(manifest)
        if wanted:
            current = package.view('{}@{}'.format(name, dist_tag), userconfig)
            if current is not None and package.stored_hash(current) == wanted:
                kept = current.get('version', '')
                print('{}@{} (dist-tag {}) already holds this contract: nothing published'
                      .format(name, kept, dist_tag))
                package.summary('OpenAPI contract unchanged: `{}@{}` (dist-tag `{}`) is kept, no new version.'
                                .format(name, kept, dist_tag))
                return {'published': 'true', 'republished': 'false', 'version': kept}
        workdir = Path(tmp) / 'work'
        workdir.mkdir()
        if not repack(name, source, target, dist_tag, userconfig, workdir):
            print('::warning title=promote-openapi::{}@{} does not exist: the package is generated again'
                  .format(name, source))
            return {'published': 'false', 'republished': 'false', 'version': ''}
    print('Published {}@{} (dist-tag {}) from {}'.format(name, target, dist_tag, source))
    package.summary('OpenAPI contract published: `{}@{}` (dist-tag `{}`) from `{}`.'.format(name, target, dist_tag,
                                                                                         source))
    return {'published': 'true', 'republished': 'true', 'version': target}


if __name__ == '__main__':
    try:
        values = main(os.environ)
    except Failed as failure:
        print('::error title=promote-openapi::{}'.format(failure))
        sys.exit(1)
    package.output(values)
