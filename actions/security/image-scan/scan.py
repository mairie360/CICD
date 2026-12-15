"""Scan the published images of one repository with Trivy.

Standard library only. Reads IMAGES, TAGS, IGNORE_DIR, SEVERITY, TRIVY_IMAGE and
GITHUB_REPOSITORY_OWNER from the environment. Exit 1 on a fixable vulnerability, on a scan or
registry error, or when an image has no published tag at all (a misspelled name must not pass).
Tags pointing to the same digest are scanned once.
"""

import json
import os
import re
import subprocess
import sys

# Trivy's own errors exit 1: findings get another code so that both are told apart.
FINDINGS_EXIT = 10
NOT_FOUND_RE = re.compile(r'not found|manifest unknown', re.IGNORECASE)


class ScanError(Exception):
    pass


def digest_of(ref):
    """Digest of an image tag, None when the tag is not published."""
    result = subprocess.run(['docker', 'buildx', 'imagetools', 'inspect', ref, '--format', '{{json .Manifest}}'],
                            capture_output=True, text=True)
    if result.returncode != 0:
        if NOT_FOUND_RE.search(result.stderr):
            return None
        raise ScanError('cannot read {}: {}'.format(ref, result.stderr.strip()))
    digest = json.loads(result.stdout).get('digest', '')
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
        raise ScanError('no digest for {}'.format(ref))
    return digest


def trivy_command(ref, env):
    ignore_dir = os.path.abspath(env.get('IGNORE_DIR') or '.')
    command = ['docker', 'run', '--rm',
               '-v', '{}:/src:ro'.format(ignore_dir),
               '-v', '{}:/root/.cache/trivy'.format(os.path.join(env.get('RUNNER_TEMP', '/tmp'), 'trivy-cache')),
               env['TRIVY_IMAGE'], 'image',
               '--scanners', 'vuln',
               '--severity', env['SEVERITY'],
               '--ignore-unfixed', '--no-progress', '--skip-version-check',
               '--exit-code', str(FINDINGS_EXIT)]
    if os.path.isfile(os.path.join(ignore_dir, '.trivyignore')):
        command += ['--ignorefile', '/src/.trivyignore']
    return command + [ref]


def scan(env):
    """Rows (image, tags, verdict) of every published image; verdict: ok | findings | error."""
    registry = 'ghcr.io/' + env['GITHUB_REPOSITORY_OWNER'].lower()
    images = env['IMAGES'].split()
    tags = env['TAGS'].split()
    if not images or not tags:
        raise ScanError('IMAGES and TAGS must not be empty')
    rows = []
    for name in images:
        image = '{}/{}'.format(registry, name)
        published = {}
        for tag in tags:
            digest = digest_of('{}:{}'.format(image, tag))
            if digest is None:
                print('::notice title=image-scan::{}:{} is not published, skipped'.format(image, tag))
                continue
            published.setdefault(digest, []).append(tag)
        if not published:
            raise ScanError('{} has none of the tags {}: wrong image name?'.format(image, ', '.join(tags)))
        for digest, same_tags in published.items():
            label = '{}:{}'.format(image, ','.join(same_tags))
            print('::group::Trivy {} ({})'.format(label, digest), flush=True)
            code = subprocess.run(trivy_command('{}@{}'.format(image, digest), env)).returncode
            print('::endgroup::', flush=True)
            verdict = 'ok' if code == 0 else 'findings' if code == FINDINGS_EXIT else 'error'
            if verdict == 'findings':
                print('::error title=Trivy::{} has fixable {} vulnerabilities'.format(label, env['SEVERITY']))
            elif verdict == 'error':
                print('::error title=Trivy::the scan of {} failed (exit code {})'.format(label, code))
            rows.append((name, ', '.join(same_tags), verdict))
    return rows


def main(env):
    try:
        rows = scan(env)
    except ScanError as error:
        print('::error title=image-scan::{}'.format(error))
        return 1
    with open(env.get('GITHUB_STEP_SUMMARY', os.devnull), 'a', encoding='utf-8') as summary:
        summary.write('| Image | Tags | Verdict |\n| --- | --- | --- |\n')
        for row in rows:
            summary.write('| {} | {} | {} |\n'.format(*row))
    return 0 if all(verdict == 'ok' for _, _, verdict in rows) else 1


if __name__ == '__main__':
    sys.exit(main(os.environ))
