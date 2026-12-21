#!/usr/bin/env python3
"""Build and verify the immutable application inventory for a prepared release."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import socket
import stat
import sys


def inventory(root):
    root = Path(root)
    result = {}
    for path in sorted(root.rglob('*')):
        if '__pycache__' in path.parts or path.suffix == '.pyc':
            continue
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[name] = {'symlink': os.readlink(path)}
        elif path.is_file():
            result[name] = {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                            'size': path.stat().st_size}
    return result


def baseline_constraints(distributions=None):
    """Pin installed runtime dependencies without accepting requirement syntax."""
    try:
        from packaging.version import Version, InvalidVersion
    except ImportError:
        from pip._vendor.packaging.version import Version, InvalidVersion
    excluded = {'pendulum-pi', 'pendulum-analysis', 'pendulum-air-density', 'pendulum-runtime-support',
                'pip', 'setuptools', 'wheel'}
    versions = {}
    for distribution in (importlib.metadata.distributions() if distributions is None else distributions):
        name = distribution.metadata['Name']
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?', name):
            raise ValueError('Installed dependency has an invalid distribution name')
        name = re.sub(r'[-_.]+', '-', name).lower()
        if name in excluded:
            continue
        try:
            version = str(Version(distribution.version))
        except (InvalidVersion, TypeError):
            raise ValueError(f'Installed dependency {name} has an invalid PEP 440 version') from None
        if name in versions and versions[name] != version:
            raise ValueError(f'Conflicting installed versions for {name}')
        versions[name] = version
    return ''.join(f'{name}=={versions[name]}\n' for name in sorted(versions))


def create(release, revision, source):
    release = Path(release)
    distributions = sorted(({'name': d.metadata['Name'], 'version': d.version,
                             'requires': d.requires or []}
                            for d in importlib.metadata.distributions()), key=lambda d: d['name'].lower())
    manifest = {'schema': 1, 'source_revision': revision,
                'python': sys.version, 'platform': platform.platform(),
                'environment': inventory(release / 'venv'),
                'deployment': inventory(release / 'deployment'),
                'dependency_artifacts': inventory(release / 'wheels'),
                'source': inventory(source), 'dependencies': distributions}
    (release / 'manifest.json').write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    (release / 'source-revision.txt').write_text(revision + '\n')
    (release / 'requirements-installed.txt').write_text('\n'.join(
        d['name'] + '==' + d['version'] for d in distributions) + '\n')
    return manifest


def verify(release, revision=None):
    release = Path(release)
    manifest = json.loads((release / 'manifest.json').read_text())
    if manifest.get('schema') != 1:
        raise ValueError('Unsupported release manifest schema')
    if revision is not None and manifest['source_revision'] != revision:
        raise ValueError('Prepared release does not match the selected source revision')
    if (release / 'source-revision.txt').read_text().strip() != manifest['source_revision']:
        raise ValueError('Installed source revision marker differs from the manifest')
    expected_requirements = ''.join(d['name'] + '==' + d['version'] + '\n' for d in manifest['dependencies'])
    if (release / 'requirements-installed.txt').read_text() != expected_requirements:
        raise ValueError('Installed dependency inventory differs from the manifest')
    for section, directory in [('environment', 'venv'), ('deployment', 'deployment'),
                               ('dependency_artifacts', 'wheels')]:
        if manifest[section] != inventory(release / directory):
            raise ValueError(f'Prepared release {section} differs from its verified manifest')
    return manifest


def verify_backup_status(path, max_age=3600, *, now=None, hostname=None):
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError('Backup status must be a root-owned regular file without group/world writes')
    status = json.loads(path.read_text())
    if not isinstance(status, dict):
        raise ValueError('Backup status must be a JSON object')
    if status.get('schema') == 'pendulum-component-backup.v1' or 'scopes' in status:
        raise ValueError('A component backup cannot satisfy the full-system recovery gate')
    if (status.get('state') != 'verified' or
            status.get('hostname') != (hostname or socket.gethostname()) or
            status.get('recovery_check') != 'hashes+sqlite+enriched-records+analysis-offsets'):
        raise ValueError('A verified same-host recovery backup is required before activation')
    for field in ('snapshot_id', 'manifest_sha256', 'snapshot_boundary_utc'):
        if not status.get(field):
            raise ValueError(f'Backup status is missing {field}')
    if 'replay_retirement_token' in status:
        token = status['replay_retirement_token']
        if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{32}', token):
            raise ValueError('Backup status replay retirement token is invalid')
    verified = datetime.fromisoformat(str(status.get('verified_utc', '')).replace('Z', '+00:00'))
    if verified.tzinfo is None:
        raise ValueError('Backup verification time must include a timezone')
    boundary = datetime.fromisoformat(str(status['snapshot_boundary_utc']).replace('Z', '+00:00'))
    if boundary.tzinfo is None or boundary > verified:
        raise ValueError('Backup snapshot boundary must precede its verification time')
    digest = status['manifest_sha256']
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValueError('Backup manifest SHA-256 is invalid')
    current = now or datetime.now(timezone.utc)
    age = (current - verified).total_seconds()
    if age < 0 or age > max_age:
        raise ValueError('Backup verification is stale or in the future; verify a fresh snapshot')
    if (current - boundary).total_seconds() > max_age:
        raise ValueError('Backup snapshot boundary is stale; capture and verify a fresh snapshot')
    return status


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['create', 'verify', 'backup-check', 'constraints'])
    parser.add_argument('release', type=Path)
    parser.add_argument('--revision')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--max-age', type=int, default=3600)
    args = parser.parse_args()
    try:
        if args.action == 'create':
            if not args.revision or not args.source:
                parser.error('create requires --revision and --source')
            create(args.release, args.revision, args.source)
        elif args.action == 'verify':
            verify(args.release, args.revision)
        elif args.action == 'backup-check':
            verify_backup_status(args.release, args.max_age)
        else:
            args.release.write_text(baseline_constraints())
        print({'backup-check': 'Recovery receipt verified.',
               'constraints': 'Installed dependency constraints validated and recorded.'}.get(
                   args.action, 'Release file hashes and source inventory verified.'))
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(str(error))
