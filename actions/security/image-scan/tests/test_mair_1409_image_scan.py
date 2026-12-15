"""Weekly scan of the published images, run against a fake `docker`."""

import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[4]
SCRIPT = ROOT / 'actions' / 'security' / 'image-scan' / 'scan.py'

FAKE_DOCKER = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ['FAKE_CALLS'], 'a') as calls:
    calls.write(' '.join(args) + '\\n')
registry = json.loads(os.environ['FAKE_REGISTRY'])
if args[0] == 'buildx':
    ref = args[3]
    value = registry.get(ref)
    if value is None:
        sys.stderr.write('ERROR: ' + ref + ': not found\\n'); sys.exit(1)
    if value == 'boom':
        sys.stderr.write('ERROR: 503 Service Unavailable\\n'); sys.exit(1)
    print(json.dumps({'digest': 'sha256:' + value * 64}))
else:
    codes = json.loads(os.environ['FAKE_TRIVY'])
    sys.exit(codes.get(args[-1].split(':')[-1][0], 0))
'''


class ScanTest(unittest.TestCase):
    def run_scan(self, registry, trivy=None, images='auth-api', ignore=False):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            docker = Path(tmp) / 'docker'
            docker.write_text(FAKE_DOCKER)
            docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
            if ignore:
                (Path(tmp) / '.trivyignore').write_text('CVE-0000-0000\n')
            calls = Path(tmp) / 'calls'
            calls.write_text('')
            summary = Path(tmp) / 'summary'
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ['PATH'],
                       IMAGES=images, TAGS='dev staging latest', IGNORE_DIR=tmp, SEVERITY='HIGH,CRITICAL',
                       TRIVY_IMAGE='trivy:pinned', GITHUB_REPOSITORY_OWNER='Mairie360', RUNNER_TEMP=tmp,
                       GITHUB_STEP_SUMMARY=str(summary), FAKE_CALLS=str(calls),
                       FAKE_REGISTRY=json.dumps(registry), FAKE_TRIVY=json.dumps(trivy or {}))
            result = subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True)
            scans = [line for line in calls.read_text().splitlines() if line.startswith('run ')]
            return result, scans, summary.read_text() if summary.exists() else ''

    def test_clean_images_pass_and_one_digest_is_scanned_once(self):
        result, scans, summary = self.run_scan({'ghcr.io/mairie360/auth-api:dev': 'a',
                                                'ghcr.io/mairie360/auth-api:staging': 'a'})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(len(scans), 1)
        self.assertTrue(scans[0].endswith('ghcr.io/mairie360/auth-api@sha256:' + 'a' * 64))
        self.assertIn('| auth-api | dev, staging | ok |', summary)
        self.assertIn('latest is not published', result.stdout)

    def test_a_fixable_cve_of_one_published_tag_fails_the_scan_after_scanning_the_others(self):
        result, scans, summary = self.run_scan({'ghcr.io/mairie360/auth-api:dev': 'a',
                                                'ghcr.io/mairie360/auth-api:latest': 'b'}, trivy={'a': 10})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(scans), 2)
        self.assertIn('| auth-api | dev | findings |', summary)
        self.assertIn('| auth-api | latest | ok |', summary)

    def test_a_trivy_failure_is_not_reported_as_clean(self):
        result, _, summary = self.run_scan({'ghcr.io/mairie360/auth-api:dev': 'a'}, trivy={'a': 1})
        self.assertEqual(result.returncode, 1)
        self.assertIn('| auth-api | dev | error |', summary)

    def test_a_registry_error_fails_instead_of_skipping_the_tag(self):
        result, scans, _ = self.run_scan({'ghcr.io/mairie360/auth-api:dev': 'boom'})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(scans, [])
        self.assertIn('cannot read', result.stdout)

    def test_an_image_without_any_published_tag_fails(self):
        result, _, _ = self.run_scan({}, images='misspelled')
        self.assertEqual(result.returncode, 1)
        self.assertIn('wrong image name', result.stdout)

    def test_the_accepted_risks_of_the_service_are_passed_to_trivy(self):
        _, scans, _ = self.run_scan({'ghcr.io/mairie360/auth-api:dev': 'a'}, ignore=True)
        self.assertIn('--ignorefile /src/.trivyignore', scans[0])


class WiringTest(unittest.TestCase):
    def test_trivy_is_the_image_of_the_release_scan(self):
        pin = re.compile(r'default: "(aquasec/trivy:[^"]+)"')
        actions = [ROOT / 'actions' / name / 'action.yml' for name in ('security/image-scan', 'release/docker-release')]
        self.assertEqual(*[pin.search(path.read_text()).group(1) for path in actions])

    def test_the_scan_is_weekly_and_notifies_a_failure(self):
        text = (ROOT / '.github' / 'workflows' / 'weekly-image-scan.yml').read_text()
        self.assertRegex(text, r'cron: "\d+ \d+ \* \* [0-7]"')
        self.assertIn('uses: ./actions/notify/cicd-failure', text)


if __name__ == '__main__':
    unittest.main()
