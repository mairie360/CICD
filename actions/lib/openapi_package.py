"""OpenAPI contract packages versioned by their contract (MAIR-815).

Every build of an API or a BFF used to publish `@<owner>/<x>-openapi` under a new version, even
when the contract had not changed: the consumers pin an exact version, so each release of a
service meant a bump (and a release) of its fronts. And the package held only the orval output, so
the fronts rebuilt the OpenAPI document from it (lossy).

Now:

- the package carries the exported spec unchanged as `openapi.json`
  (`@<owner>/<x>-openapi/openapi.json`), and `contractHash` in its `package.json`: the sha256 of the
  spec in canonical JSON (keys sorted, no whitespace, so a reformatted spec is the same contract)
  together with what generates the package (`FORMAT`, the pinned orval version, the orval config);
- publish-openapi-rust / publish-openapi-typescript publish nothing when the package the dist-tag
  points at (`dev`) has the same hash: the dist-tag does not move, no consumer gets a bump;
- promote-openapi republishes the commit's package under the staging / prod version only when the
  package of `staging` / `latest` holds another contract.

The version scheme of MAIR-1270 is kept (`X.Y.Z-dev.N` -> `X.Y.Z-rc.N` -> `X.Y.Z`): a contract
gets the version of the first commit that publishes it. A commit whose contract did not change has
no package of its own; its promotion finds the package it reused with `reused_source`.

Standard library only. `python3 -I openapi_package.py decide|publish`, parameters from the
environment (see `decide` and `publish`), outputs to $GITHUB_OUTPUT. promote_openapi.py imports it
(importlib).
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# Bump when the layout of the package changes (files, package.json fields): every contract then
# gets a new package once.
FORMAT = 'mairie360-openapi-package/1'
NOT_FOUND = ('E404', '404 Not Found', 'is not in this registry', 'No matching version')
HASH = re.compile(r'^sha256:[0-9a-f]{64}$')


class Failed(Exception):
    pass


def canonical(spec_text):
    """The spec as canonical JSON: same contract, same text, whatever the formatting."""
    try:
        document = json.loads(spec_text)
    except ValueError as error:
        raise Failed('the OpenAPI spec is not valid JSON: {}'.format(error)) from None
    if not isinstance(document, dict) or not ('openapi' in document or 'swagger' in document):
        raise Failed('the file is not an OpenAPI document (no `openapi` field)')
    return json.dumps(document, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def generator(orval_version, label='', config_text=None):
    """What turns the spec into the package: a change of it is a new package too."""
    if not re.fullmatch(r'\d+\.\d+\.\d+', orval_version or ''):
        raise Failed('orval_version must be an exact X.Y.Z version, got `{}`'.format(orval_version))
    parts = [FORMAT, 'orval@' + orval_version]
    if label:
        parts.append(label)
    if config_text is not None:
        parts.append('config-sha256:' + hashlib.sha256(config_text.encode('utf-8')).hexdigest())
    return ';'.join(parts)


def contract_hash(spec_text, generator_text):
    digest = hashlib.sha256()
    digest.update(generator_text.encode('utf-8'))
    digest.update(b'\n')
    digest.update(canonical(spec_text).encode('utf-8'))
    return 'sha256:' + digest.hexdigest()


def stored_hash(manifest):
    """`contractHash` of a published package.json, None for a package published before MAIR-815."""
    value = (manifest or {}).get('contractHash')
    return value if isinstance(value, str) and HASH.fullmatch(value) else None


def full_name(owner, package_name):
    return '@{}/{}-openapi'.format(owner.lower(), package_name.lower())


def write_userconfig(directory, owner):
    """npm config of the run: the token stays in the environment (${NODE_AUTH_TOKEN})."""
    path = Path(directory) / '.npmrc'
    path.write_text('@{}:registry=https://npm.pkg.github.com\n'
                    '//npm.pkg.github.com/:_authToken=${{NODE_AUTH_TOKEN}}\n'.format(owner.lower()),
                    encoding='utf-8')
    return path


def npm(args, userconfig, cwd=None):
    return subprocess.run(['npm', *args, '--userconfig', str(userconfig)], cwd=cwd,
                          capture_output=True, text=True)


def not_found(result):
    return any(marker in (result.stderr or '') + (result.stdout or '') for marker in NOT_FOUND)


def view(spec, userconfig):
    """package.json of `spec` (name@version or name@dist-tag), None on a 404, raises otherwise."""
    result = npm(['view', spec, '--json'], userconfig)
    if result.returncode != 0:
        if not_found(result):
            return None
        raise Failed('npm view {} failed: {}'.format(spec, (result.stderr or result.stdout).strip()))
    text = result.stdout.strip()
    if not text:
        return None
    data = json.loads(text)
    if isinstance(data, list):
        data = data[-1] if data else None
    return data if isinstance(data, dict) else None


def versions(name, userconfig):
    """Every published version of `name` ([] when the package does not exist)."""
    result = npm(['view', name, 'versions', '--json'], userconfig)
    if result.returncode != 0:
        if not_found(result):
            return []
        raise Failed('npm view {} versions failed: {}'.format(name, (result.stderr or result.stdout).strip()))
    data = json.loads(result.stdout.strip() or '[]')
    return [data] if isinstance(data, str) else list(data)


def output(values):
    path = os.environ.get('GITHUB_OUTPUT')
    if path:
        with open(path, 'a', encoding='utf-8') as out:
            for key, value in values.items():
                out.write('{}={}\n'.format(key, value))


def summary(line):
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        with open(path, 'a', encoding='utf-8') as out:
            out.write(line + '\n')


def truthy(value):
    return (value or '').strip().lower() == 'true'


def read_inputs(env):
    spec_file = env.get('SPEC_FILE', '').strip()
    if not spec_file or not Path(spec_file).is_file() or Path(spec_file).stat().st_size == 0:
        raise Failed("OpenAPI spec not found or empty: '{}'".format(spec_file))
    spec_text = Path(spec_file).read_text(encoding='utf-8')
    config = env.get('ORVAL_CONFIG', '').strip()
    config_text = Path(config).read_text(encoding='utf-8') if config else None
    generator_text = generator(env.get('ORVAL_VERSION', '').strip(), env.get('GENERATOR_LABEL', '').strip(),
                               config_text)
    owner = env['GITHUB_REPOSITORY_OWNER']
    version = env.get('VERSION', '').strip()
    if not version:
        raise Failed('version is required')
    return {
        'spec_text': spec_text,
        'generator': generator_text,
        'hash': contract_hash(spec_text, generator_text),
        'owner': owner,
        'name': full_name(owner, env['PACKAGE_NAME']),
        'version': version,
        'dist_tag': env.get('DIST_TAG', '').strip() or 'latest',
    }


def decide(env, userconfig):
    """Whether this run publishes: outputs `publish`, `version` (of the package that carries the
    contract for the consumers), `contract_hash`."""
    inputs = read_inputs(env)
    name, version, wanted = inputs['name'], inputs['version'], inputs['hash']
    existing = view('{}@{}'.format(name, version), userconfig)
    if existing is not None:
        if truthy(env.get('SKIP_EXISTING')) or stored_hash(existing) == wanted:
            print('{}@{} is already published: nothing to do'.format(name, version))
            return {'publish': 'false', 'version': version, 'contract_hash': wanted}
        raise Failed('{}@{} is already published with another contract'.format(name, version))
    if truthy(env.get('SKIP_UNCHANGED')):
        current = view('{}@{}'.format(name, inputs['dist_tag']), userconfig)
        if current is not None and stored_hash(current) == wanted:
            kept = current.get('version', '')
            print('The contract of {} did not change since {} (dist-tag {}): nothing published'
                  .format(name, kept, inputs['dist_tag']))
            summary('OpenAPI contract unchanged: `{}@{}` (dist-tag `{}`) is kept, no new version.'
                    .format(name, kept, inputs['dist_tag']))
            return {'publish': 'false', 'version': kept, 'contract_hash': wanted}
    return {'publish': 'true', 'version': version, 'contract_hash': wanted}


def publish(env, userconfig):
    """Writes package.json and openapi.json into PACKAGE_DIR (the orval output) and publishes it."""
    inputs = read_inputs(env)
    package_dir = Path(env.get('PACKAGE_DIR', '').strip() or 'generated')
    if not package_dir.is_dir():
        raise Failed('no generated package in {}'.format(package_dir))
    # Exactly the file the service exported, not the canonical form the hash is computed on.
    (package_dir / 'openapi.json').write_text(inputs['spec_text'], encoding='utf-8')
    manifest = {
        'name': inputs['name'],
        'version': inputs['version'],
        'main': './index.ts',
        'types': './index.ts',
        'contractHash': inputs['hash'],
        'contractGenerator': inputs['generator'],
        'dependencies': {'axios': '^1.0.0'},
        'publishConfig': {'registry': 'https://npm.pkg.github.com'},
    }
    (package_dir / 'package.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    # A .npmrc left in the folder by an older step would be packed: the run's config is passed instead.
    stray = package_dir / '.npmrc'
    if stray.exists():
        stray.unlink()
    # npm reads a bare name ("generated") as a registry package, not as this folder: pass an absolute path.
    result = npm(['publish', str(package_dir.resolve()), '--access', 'restricted', '--tag', inputs['dist_tag']], userconfig)
    if result.returncode != 0:
        raise Failed('npm publish {}@{} failed: {}'.format(inputs['name'], inputs['version'],
                                                          (result.stderr or result.stdout).strip()))
    print('Published {}@{} (dist-tag {}, {})'.format(inputs['name'], inputs['version'], inputs['dist_tag'],
                                                    inputs['hash']))
    summary('OpenAPI contract published: `{}@{}` (dist-tag `{}`).'.format(inputs['name'], inputs['version'],
                                                                        inputs['dist_tag']))
    return {'published': 'true', 'version': inputs['version'], 'contract_hash': inputs['hash']}


def main(argv, env):
    if len(argv) != 2 or argv[1] not in ('decide', 'publish'):
        raise Failed('usage: openapi_package.py decide|publish')
    with tempfile.TemporaryDirectory() as tmp:
        userconfig = write_userconfig(tmp, env['GITHUB_REPOSITORY_OWNER'])
        return (decide if argv[1] == 'decide' else publish)(env, userconfig)


if __name__ == '__main__':
    try:
        values = main(sys.argv, os.environ)
    except Failed as failure:
        print('::error title=openapi-package::{}'.format(failure))
        sys.exit(1)
    output(values)
