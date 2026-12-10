"""Installer checks and reversible cutover without changing host services."""
import os
import shutil
import subprocess
import sys

import pytest

from installer_fixtures import DEPLOY, SCRIPT, shell_function


def test_installer_check_remains_read_only():
    result = subprocess.run(['bash', str(SCRIPT), '--check'], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'No changes made.' in result.stdout


def run_cutover(tmp_path, fail_start):
    """Run the installer cutover and its exit handler against temporary paths."""
    source = SCRIPT.read_text()
    declarations = source[source.index('SERVICES=('):source.index('\nROOT=')]
    cutover = source[source.index('for unit in "${MANAGED_UNITS[@]}"; do'):]
    shell = declarations + '\n' + shell_function(source, 'cleanup') + cutover
    for path in ('/etc/systemd/system', '/etc/tmpfiles.d', '/var/lib/pendulum'):
        shell = shell.replace(path, '.' + path)

    prelude = r'''
set -Eeuo pipefail
source "$DEPLOY/thingspeak-setup.sh"
ROOT="$HOST_ROOT/opt"
release="$ROOT/releases/candidate"
release_id=candidate
rollback="$ROOT/rollback"
mkdir -p "$rollback/units"
staging=''
cutover=0 old_venv='' old_venv_kind=absent venv_swapped=0 baseline_moved=0
active_units=() enabled_units=() runtime_enabled_units=()
failed_start=0
systemctl() {
    printf '%s\n' "$*" >> "$HOST_ROOT/systemctl.log"
    case "$1" in
        is-enabled)
            case "$2" in
                pendulum-web.service) printf '%s\n' enabled ;;
                pendulum-i2c-recovery.service) printf '%s\n' enabled-runtime ;;
                *) printf '%s\n' disabled ;;
            esac ;;
        show) printf '%s\n' loaded ;;
        start)
            if ((FAIL_START && !failed_start)); then
                failed_start=1
                return 23
            fi ;;
    esac
}
systemd-tmpfiles() { :; }
runuser() { return 99; }
validate_candidate_settings() { :; }
sleep() { :; }
install() {
    if [[ $1 == -m && $3 == -o && $5 == -g ]]; then
        local mode=$2
        shift 6
        command install -m "$mode" "$@"
    else
        command install "$@"
    fi
}
mv() {
    if [[ $1 == -Tf ]]; then
        "$HOST_PYTHON" -c 'import os, sys; os.replace(*sys.argv[1:])' "$2" "$3"
    else
        command mv "$@"
    fi
}
trap cleanup EXIT
'''
    return subprocess.run(
        ['bash', '-c', prelude + shell],
        env=dict(os.environ, HOST_ROOT=str(tmp_path), HOST_PYTHON=sys.executable,
                 DEPLOY=str(DEPLOY), FAIL_START=str(int(fail_start))),
        cwd=tmp_path, capture_output=True, text=True,
    )


@pytest.mark.parametrize('fail_start', [False, True], ids=['success', 'rollback'])
def test_full_activation_reunifies_services_and_preserves_rollback(tmp_path, fail_start):
    root = tmp_path / 'opt'
    baseline = root / 'releases/baseline'
    candidate = root / 'releases/candidate'
    for release in (baseline, candidate):
        (release / 'venv').mkdir(parents=True)
        (release / 'manifest.json').write_text(f'{{"release": "{release.name}"}}\n')
    (root / 'venv').symlink_to(baseline / 'venv')
    (root / 'installed-manifest.json').symlink_to(baseline / 'manifest.json')
    (candidate / 'deployment').mkdir()
    for name in ('pendulum.conf', *(path.name for path in DEPLOY.glob('pendulum-*.service')),
                 'pendulum-thingspeak.timer'):
        shutil.copyfile(DEPLOY / name, candidate / 'deployment' / name)

    units = tmp_path / 'etc/systemd/system'
    config = tmp_path / 'var/lib/pendulum/config.json'
    config.parent.mkdir(parents=True)
    config.write_text('{"synthetic": "baseline"}\n')
    (candidate / 'config.json').write_text('{"synthetic": "candidate"}\n')
    tmpfiles = tmp_path / 'etc/tmpfiles.d/pendulum.conf'
    tmpfiles.parent.mkdir(parents=True)
    tmpfiles.write_text('synthetic previous tmpfiles\n')
    overrides = {}
    for service, label in (('web', 'web'), ('analyze', 'analysis')):
        dropin = units / f'pendulum-{service}.service.d/90-pendulum-{label}-release.conf'
        dropin.parent.mkdir(parents=True)
        dropin.write_text(f'synthetic {label} override\n')
        receipt = root / f'{label}-activation.json'
        receipt.write_text(f'{{"component": "{label}"}}\n')
        pointer = root / f'{label}-installed-manifest.json'
        pointer.symlink_to(baseline / 'manifest.json')
        overrides[label] = dropin, receipt, pointer
    recovery = units / 'pendulum-i2c-recovery.service'
    recovery.write_text('synthetic previous recovery unit\n')

    result = run_cutover(tmp_path, fail_start)

    assert result.returncode == (23 if fail_start else 0), result.stderr
    active = baseline if fail_start else candidate
    assert (root / 'venv').resolve() == active / 'venv'
    assert (root / 'installed-manifest.json').resolve() == active / 'manifest.json'
    assert active.name in config.read_text()
    rollback = root / 'rollback'
    for label, (dropin, receipt, pointer) in overrides.items():
        saved_dropin = rollback / f'{label}-release.conf'
        assert saved_dropin.read_text() == f'synthetic {label} override\n'
        saved_receipt = rollback / receipt.name
        assert saved_receipt.read_text() == f'{{"component": "{label}"}}\n'
        assert (rollback / pointer.name).is_symlink()
        if fail_start:
            assert dropin.read_bytes() == saved_dropin.read_bytes()
            assert receipt.read_bytes() == saved_receipt.read_bytes()
            assert pointer.resolve() == baseline / 'manifest.json'
        else:
            assert not dropin.exists()
            assert not receipt.exists()
            assert not pointer.is_symlink()

    commands = [line.split() for line in (tmp_path / 'systemctl.log').read_text().splitlines()]
    assert any(call[0] == 'stop' and recovery.name in call[1:] for call in commands)
    for action in ('enable', 'start'):
        assert any(call[0] == action and recovery.stem in call[1:] for call in commands)
    expected_recovery = rollback / 'units' / recovery.name if fail_start else DEPLOY / recovery.name
    assert recovery.read_bytes() == expected_recovery.read_bytes()
    if fail_start:
        assert 'Previous installation restored.' in result.stderr
