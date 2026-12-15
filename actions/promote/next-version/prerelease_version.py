"""Dev version of a commit (MAIR-1270): `X.Y.Z-dev.N`, from the semantic-release dry run.

Reads PUBLISHED / NEXT_VERSION / LAST_TAG (outputs of the dry run) and SHA from the environment,
writes `target_version`, `count` and `dev_version` to $GITHUB_OUTPUT. See actions/lib/prerelease.py.
"""

import importlib.util
import os
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location('prerelease', Path(__file__).resolve().parents[2] / 'lib' / 'prerelease.py')
prerelease = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prerelease)


def compute(env, cwd=None):
    sha = env['SHA']
    last_tag = env.get('LAST_TAG', '').strip()
    version = prerelease.target_version(env.get('PUBLISHED', '').strip() == 'true',
                                        env.get('NEXT_VERSION', '').strip(), last_tag)
    count = prerelease.first_parent_count(sha, last_tag, cwd=cwd)
    return {
        'target_version': version,
        'count': str(count),
        'dev_version': prerelease.prerelease(version, 'dev', count),
    }


if __name__ == '__main__':
    try:
        outputs = compute(os.environ)
    except (ValueError, KeyError) as error:
        print('::error title=next-version::{}'.format(error))
        sys.exit(1)
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as out:
        for key, value in outputs.items():
            out.write('{}={}\n'.format(key, value))
    print('Dev version of {}: {}'.format(os.environ['SHA'][:7], outputs['dev_version']))
