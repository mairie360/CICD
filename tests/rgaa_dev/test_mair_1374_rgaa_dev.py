"""MAIR-1374: the RGAA engine runs on every main push of a front, before release-dev."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[2]
FRONTEND = (ROOT / '.github' / 'workflows' / 'frontend-cicd.yml').read_text(encoding='utf-8')
LIBS = (ROOT / '.github' / 'workflows' / 'front-libs-cicd.yml').read_text(encoding='utf-8')
PROMOTE = (ROOT / '.github' / 'workflows' / 'promote-prod.yml').read_text(encoding='utf-8')
ACTION = (ROOT / 'actions' / 'promote' / 'rgaa-front' / 'action.yml').read_text(encoding='utf-8')


def job(text, name):
    start = text.index(f'\n  {name}:\n')
    rest = text[start + 1:]
    end = re.search(r'\n  [A-Za-z_-]+:\n', rest[len(name) + 4:])
    return rest[: end.start() + len(name) + 4] if end else rest


class DevCheck(unittest.TestCase):
    def test_runs_on_main_before_release_dev(self):
        check = job(FRONTEND, 'accessibility_dev')
        self.assertIn("if: github.ref == 'refs/heads/main' && inputs.rgaa_dev_gate != 'off'", check)
        self.assertIn('uses: ./cicd-repo/actions/promote/rgaa-front', check)
        self.assertIn('image_ref: ""', check, 'the stack builds the image of the commit')
        self.assertIn('rate_mode: complete', check)
        self.assertIn('revision: ${{ github.sha }}', check)
        release = job(FRONTEND, 'release-dev')
        self.assertIn('accessibility_dev', re.search(r'needs: \[([^\]]*)\]', release).group(1))
        self.assertIn("(needs.accessibility_dev.result == 'success' || needs.accessibility_dev.result == 'skipped')", release)

    def test_report_mode_alerts_and_never_blocks(self):
        check = job(FRONTEND, 'accessibility_dev')
        self.assertIn("continue-on-error: ${{ inputs.rgaa_dev_gate == 'report' }}", check)
        alert = check[check.index('Alert n8n'):]
        self.assertIn("if: steps.rgaa.outcome == 'failure' && inputs.rgaa_dev_gate == 'report'", alert)
        self.assertIn('uses: ./cicd-repo/actions/notify/cicd-failure', alert)
        self.assertRegex(FRONTEND, r'rgaa_dev_gate:\n        required: false\n        type: string\n        default: "report"')

    def test_no_write_scope(self):
        check = job(FRONTEND, 'accessibility_dev')
        self.assertNotIn('write', check)

    def test_same_ai_cache_as_the_prod_gate(self):
        self.assertIn('restore-keys: rgaa-ai-${{ github.repository }}-', ACTION)
        self.assertIn('RGAA_REVISION: ${{ inputs.revision || github.sha }}', ACTION)
        self.assertIn('RGAA_RATE: ${{ inputs.rate_mode }}', ACTION)


class Gates(unittest.TestCase):
    def test_prod_gate_is_the_complete_rate_of_the_promoted_commit(self):
        rgaa = job(PROMOTE, 'rgaa')
        self.assertIn("rate_mode: ${{ (inputs.dry_run && secrets.ANTHROPIC_REVIEW_API_KEY == '') && 'ci' || 'complete' }}", rgaa)
        self.assertIn('revision: ${{ needs.resolve.outputs.sha }}', rgaa)

    def test_lib_requires_its_exported_components(self):
        tests = job(LIBS, 'accessibility_tests')
        self.assertIn('node cicd-repo/tests/a11y/components.mjs --lib src rgaa-report "$@"', tests)
        self.assertIn('-e RGAA_REVISION', tests)
        self.assertRegex(LIBS, r'rgaa_require_components:\n        required: false\n        type: boolean\n        default: false')


if __name__ == '__main__':
    unittest.main()
