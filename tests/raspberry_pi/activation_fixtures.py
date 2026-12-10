"""Synthetic release trees and service responses for activation tests."""
from hashlib import sha256
import json


def create_installation(tmp_path, config_values, services, baseline_manifest, candidate_manifest):
    root = tmp_path / 'opt'
    releases = root / 'releases'
    units = tmp_path / 'units'
    units.mkdir()
    config = tmp_path / 'config.json'
    config.write_text(json.dumps(config_values) + '\n')
    baseline = releases / (baseline_manifest['source_revision'][:12] + '-20261108T120000Z-1')
    candidate = releases / (candidate_manifest['source_revision'][:12] + '-20261108T130000Z-2')
    for release, manifest in ((baseline, baseline_manifest), (candidate, candidate_manifest)):
        (release / 'venv').mkdir(parents=True)
        (release / 'deployment').mkdir()
        (release / 'manifest.json').write_text(json.dumps(manifest))
        (release / 'config.json').write_bytes(config.read_bytes())
        (release / 'config-input.sha256').write_text(sha256(config.read_bytes()).hexdigest())
        for unit in services:
            (release / 'deployment' / unit).write_text('synthetic unit\n')
    for unit in services:
        (units / unit).write_text('synthetic unit\n')
    (root / 'venv').symlink_to(baseline / 'venv')
    (root / 'installed-manifest.json').symlink_to(baseline / 'manifest.json')
    (root / 'source-revision.txt').write_text(baseline_manifest['source_revision'])
    return root, baseline, candidate, units, config


def record_systemctl(monkeypatch, module, units, dropins):
    commands = []

    def systemctl(*args):
        commands.append(args)
        if args[0] != 'show':
            return ''
        if '--property=NeedDaemonReload' in args:
            return 'no'
        if '--property=DropInPaths' in args:
            name = dropins.get(args[1])
            if name is None:
                return ''
            override = units / (args[1] + '.d') / name
            return str(override) if override.exists() else ''
        return ('MainPID=123\nInvocationID=synthetic-fixed\nActiveState=active\n'
                'ExecMainStartTimestampMonotonic=456')

    monkeypatch.setattr(module, 'systemctl', systemctl)
    return commands
