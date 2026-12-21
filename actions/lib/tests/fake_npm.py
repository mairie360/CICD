#!/usr/bin/env python3
"""Fake `npm` backed by a folder registry, shared by the OpenAPI package tests (MAIR-815).

Registry: $REGISTRY/<name with / as __>/<version>.tgz (+ <version>.tag, the dist-tag it was
published with) and dist-tags.json. Every call is appended to $NPM_LOG.
Commands: `view <name@version|name@tag> --json`, `view <name> versions --json`, `pack`, `publish`.
"""
import json
import os
import shutil
import sys
import tarfile
from pathlib import Path

args = [arg for arg in sys.argv[1:]]
if '--userconfig' in args:
    index = args.index('--userconfig')
    del args[index:index + 2]
with open(os.environ['NPM_LOG'], 'a') as log:
    log.write(' '.join(args) + '\n')
registry = Path(os.environ['REGISTRY'])
if os.environ.get('NPM_BROKEN'):
    print('npm error code E401 Unable to authenticate', file=sys.stderr)
    sys.exit(1)


def folder(name):
    return registry / name.replace('/', '__')


def tags(name):
    path = folder(name) / 'dist-tags.json'
    return json.loads(path.read_text()) if path.exists() else {}


def resolve(spec):
    name, _, ref = spec.rpartition('@')
    version = tags(name).get(ref, ref)
    return name, folder(name) / (version + '.tgz')


def manifest(path):
    with tarfile.open(path) as tar:
        return json.load(tar.extractfile('package/package.json'))


def missing():
    print('npm error code E404 404 Not Found', file=sys.stderr)
    sys.exit(1)


cmd = args[0]
if cmd == 'view':
    if len(args) > 2 and args[2] == 'versions':
        directory = folder(args[1])
        if not directory.exists():
            missing()
        print(json.dumps(sorted(path.name[:-4] for path in directory.glob('*.tgz'))))
    else:
        _, path = resolve(args[1])
        if not path.exists():
            missing()
        print(json.dumps(manifest(path)))
elif cmd == 'pack':
    _, path = resolve(args[1])
    if not path.exists():
        print('npm error code ETARGET No matching version found', file=sys.stderr)
        sys.exit(1)
    dest = Path(args[args.index('--pack-destination') + 1])
    shutil.copy(path, dest / 'pkg.tgz')
    print('[]')
elif cmd == 'publish':
    pkg = Path(args[1])
    # Like npm: a bare name ("generated") is a registry package spec, only a path (/x, ./x, ../x) is a folder.
    if not args[1].startswith(('/', './', '../')):
        print('npm error code ENEEDAUTH', file=sys.stderr)
        sys.exit(1)
    data = json.loads((pkg / 'package.json').read_text())
    out = folder(data['name'])
    out.mkdir(parents=True, exist_ok=True)
    target = out / (data['version'] + '.tgz')
    if target.exists():
        print('npm error code E409 Cannot publish over existing version', file=sys.stderr)
        sys.exit(1)
    with tarfile.open(target, 'w:gz') as tar:
        tar.add(pkg, arcname='package')
    tag = args[args.index('--tag') + 1]
    (out / (data['version'] + '.tag')).write_text(tag)
    current = tags(data['name'])
    current[tag] = data['version']
    (out / 'dist-tags.json').write_text(json.dumps(current))
else:
    sys.exit(2)
