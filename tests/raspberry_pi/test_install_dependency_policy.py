"""Dependency policy tests use synthetic releases and a fake pip executable."""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from installer_fixtures import DEPLOY, SCRIPT, shell_function


@pytest.mark.parametrize('upgrade', [False, True])
def test_frozen_default_and_opt_in_upgrade_use_different_pip_policy(tmp_path, upgrade):
    release = tmp_path / 'candidate release'
    deployment = release / 'deployment'
    deployment.mkdir(parents=True)
    baseline = b'flask==3.1.0\ngpiod==2.2.1\n'
    baseline_pins = tmp_path / 'installed-pins.txt'
    baseline_pins.write_bytes(baseline)
    constraints = deployment / 'baseline-constraints.txt'
    baseline_python = tmp_path / 'opt/venv/bin/python'
    baseline_python.parent.mkdir(parents=True)
    baseline_python.write_text('''#!/usr/bin/env bash
set -eu
[[ $# -eq 4 && $3 == constraints ]]
cp "$BASELINE_PINS" "$4"
''')
    baseline_python.chmod(0o700)
    candidate_python = tmp_path / 'candidate-python'
    candidate_python.write_text('''#!/usr/bin/env bash
exec "$HOST_PYTHON" - "$@" <<'FAKE_CANDIDATE'
import json, os, sys
from pathlib import Path

argv = sys.argv[1:]
if argv[:3] == ['-m', 'pip', 'wheel']:
    Path(argv[argv.index('--wheel-dir') + 1]).mkdir()
    Path(os.environ['ARGUMENT_LOG']).write_text(json.dumps(argv))
if argv[2:3] == ['create']:
    release = Path(argv[3])
    for name in ('manifest.json', 'source-revision.txt', 'requirements-installed.txt'):
        (release / name).touch()
FAKE_CANDIDATE
''')
    candidate_python.chmod(0o700)
    arguments = tmp_path / 'arguments.json'
    staging = tmp_path / 'source'
    staging.mkdir()

    # Use the installer build commands to verify that the baseline Python is
    # read-only, policy evidence reaches staging, and pip uses the candidate.
    source = SCRIPT.read_text()
    build_at = source.index('    constraints="$release/deployment/')
    build = source[build_at:source.index('\nelse\n    [[ $activate', build_at)]
    prelude = r'''
set -Eeuo pipefail
prepare_only=$upgrade_dependencies
rebuild_dependencies=0
skip_recovery_backup=0
activate=''
release_id=synthetic
expected_revision=''
python3() {
    case "$1 $2" in
        "$SCRIPT_DIR/source_revision.py "*) printf '%s\n' "$source_revision" ;;
        '-m venv')
            cmp "$release/deployment/baseline-constraints.txt" "$staging/deployment/baseline-constraints.txt"
            if ((upgrade_dependencies)); then
                cmp "$release/deployment/dependency-policy.json" "$staging/deployment/dependency-policy.json"
            fi
            mkdir -p "$3/bin"
            cp "$CANDIDATE_PYTHON" "$3/bin/python" ;;
        "$SCRIPT_DIR/release_manifest.py backup-check") return 64 ;;
        *) "$HOST_PYTHON" "$@" ;;
    esac
}
'''
    prepare_at = source.index('existing_station=0\n')
    prepare_gate = source[prepare_at:source.index('select_raw_action()', prepare_at)]
    shell = '\n'.join([prelude, shell_function(source, 'prepare_dependency_policy'), build,
                       prepare_gate, shell_function(source, 'check_recovery_backup'), 'check_recovery_backup'])
    result = subprocess.run(
        ['bash', '-c', shell],
        env=dict(os.environ, ARGUMENT_LOG=str(arguments), BASELINE_PINS=str(baseline_pins),
                 CANDIDATE_PYTHON=str(candidate_python), HOST_PYTHON=sys.executable,
                 SCRIPT_DIR=str(DEPLOY), SOURCE_DIR=str(DEPLOY.parent), ROOT=str(tmp_path / 'opt'),
                 release=str(release), source_revision='a' * 40, staging=str(staging),
                 upgrade_dependencies=str(int(upgrade))),
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert 'Prepared release: synthetic' in result.stdout
    assert 'deploy-components.py --revision' in result.stdout
    argv = json.loads(arguments.read_text())
    assert argv[:3] == ['-m', 'pip', 'wheel']
    assert argv[-2:] == [str(staging / 'pi[hardware]'), str(staging / 'runtime')]
    assert constraints.read_bytes() == baseline
    policy_path = deployment / 'dependency-policy.json'
    if upgrade:
        assert '--constraint' not in argv
        policy = json.loads(policy_path.read_text())
        assert policy['policy'] == 'upgrade-compatible'
        assert policy['opt_in'] == '--upgrade-dependencies'
        assert policy['baseline_constraints_applied'] is False
        assert policy['baseline_constraints_sha256'] == hashlib.sha256(baseline).hexdigest()
        assert policy['compatibility_source'] == 'pi/pyproject.toml'
    else:
        assert argv[argv.index('--constraint') + 1] == str(constraints)
        assert not policy_path.exists()


@pytest.mark.parametrize('arguments', [
    ['--upgrade-dependencies'],
    ['--upgrade-dependencies', '--activate', 'synthetic-release'],
    ['--prepare-only', '--upgrade-dependencies', '--activate', 'synthetic-release'],
    ['--prepare-only', '--upgrade-dependencies', '--install-prerequisites'],
    ['--prepare-only', '--upgrade-dependencies', '--check'],
    ['--check', '--prepare-only', '--upgrade-dependencies'],
])
def test_upgrade_misuse_is_rejected_before_any_host_or_package_operation(arguments):
    result = subprocess.run(['bash', str(SCRIPT), *arguments], capture_output=True, text=True)
    assert result.returncode == 2
    assert '--upgrade-dependencies requires --prepare-only' in result.stderr
    assert result.stdout == ''


def test_policy_and_baseline_are_sealed_by_existing_manifest_inventory(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('dependency_policy_manifest', DEPLOY / 'release_manifest.py')
    manifest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(manifest)
    monkeypatch.setattr(manifest.importlib.metadata, 'distributions', lambda: [
        SimpleNamespace(metadata={'Name': 'synthetic-driver'}, version='1.0', requires=[])])
    release = tmp_path / 'release'
    for name in ('venv', 'wheels', 'deployment', 'source/deployment'):
        (release / name).mkdir(parents=True)
    for name in ('baseline-constraints.txt', 'dependency-policy.json'):
        for directory in ('deployment', 'source/deployment'):
            (release / directory / name).write_text('synthetic-preserved-evidence\n')
    saved = manifest.create(release, 'a' * 40, release / 'source')
    for name in ('baseline-constraints.txt', 'dependency-policy.json'):
        assert name in saved['deployment']
        assert 'deployment/' + name in saved['source']
    manifest.verify(release)
    (release / 'deployment/dependency-policy.json').write_text('changed')
    with pytest.raises(ValueError, match='deployment differs'):
        manifest.verify(release)


@pytest.mark.parametrize('arguments', [[], ['--check'], ['--prepare-only'],
                                      ['--activate', 'synthetic-release', '--prepare-only']])
def test_backup_waiver_requires_explicit_activation(arguments):
    result = subprocess.run(['bash', str(SCRIPT), '--skip-recovery-backup', *arguments],
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert '--skip-recovery-backup requires --activate' in result.stderr


@pytest.mark.parametrize('waived', [False, True])
def test_explicit_backup_waiver_skips_only_the_backup_check(tmp_path, waived):
    fake_python = tmp_path / 'python3'
    fake_python.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CHECK_LOG"\nexit 7\n')
    fake_python.chmod(0o700)
    log = tmp_path / 'check.log'
    shell = shell_function(SCRIPT.read_text(), 'check_recovery_backup') + '\nskip_recovery_backup=$1\nSCRIPT_DIR=/synthetic/deploy\ncheck_recovery_backup\n'
    result = subprocess.run(['bash', '-c', shell, 'synthetic-waiver', str(int(waived))],
                            env=dict(os.environ, PATH=str(tmp_path)+os.pathsep+os.environ['PATH'], CHECK_LOG=str(log)),
                            capture_output=True, text=True)
    if waived:
        assert result.returncode == 0
        assert not log.exists()
        assert 'Operator waived' in result.stderr
    else:
        assert result.returncode == 7
        assert log.read_text().splitlines() == ['/synthetic/deploy/release_manifest.py', 'backup-check', '/var/lib/pendulum/backup-status.json']


@pytest.mark.parametrize('extra', [[], ['--check'], ['--prepare-only', '--upgrade-dependencies'],
                                   ['--prepare-only', '--activate', 'synthetic']])
def test_rebuild_is_frozen_and_preparation_only(extra):
    result = subprocess.run(['bash', str(SCRIPT), '--rebuild-dependencies', *extra], capture_output=True, text=True)
    assert result.returncode == 2
    assert '--rebuild-dependencies requires --prepare-only' in result.stderr


@pytest.mark.parametrize('helper_status,rebuild,upgrade,expected', [
    (0, 0, 0, ['reuse']), (10, 0, 0, ['reuse', 'standard']), (1, 0, 0, ['reuse']),
    (0, 1, 0, ['standard']), (0, 0, 1, ['standard']),
])
def test_preparation_path_never_falls_back_after_an_error(tmp_path, helper_status, rebuild, upgrade, expected):
    (tmp_path / 'installed-manifest.json').symlink_to('manifest.json')
    source = SCRIPT.read_text()
    start = source.index('    build_status=10')
    build = source[start:source.index('    "$release/venv/bin/python" -m pip install --no-index', start)]
    shell = '''
set -eu
SCRIPT_DIR=test staging=test prepare_only=1
dependency_constraints=()
python3() {
    if [[ $1 == -B ]]; then echo reuse; return "$HELPER_STATUS"; fi
    echo standard
    mkdir -p "$release/venv/bin"
    ln -s /usr/bin/true "$release/venv/bin/python"
}
''' + build
    result = subprocess.run(['bash', '-c', shell], capture_output=True, text=True, env=dict(
        os.environ, ROOT=str(tmp_path), release=str(tmp_path / 'candidate'), HELPER_STATUS=str(helper_status),
        rebuild_dependencies=str(rebuild), upgrade_dependencies=str(upgrade)))
    assert result.returncode == int(helper_status == 1), result.stderr
    assert result.stdout.splitlines()[-1] == expected[-1]
    assert ('reuse' in result.stdout) == ('reuse' in expected)
