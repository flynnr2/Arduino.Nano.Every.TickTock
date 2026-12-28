"""Installer checks and reversible cutover without changing host services."""
import fcntl
import json
import importlib.util
import os
import shutil
import subprocess
import sys
import time

import pytest

from installer_fixtures import DEPLOY, SCRIPT, shell_function

ALL_PERIPHERALS = ('motion', 'sensors', 'oled')


def test_installer_check_remains_read_only():
    result = subprocess.run(['bash', str(SCRIPT), '--check'], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'No changes made.' in result.stdout


def run_cutover(tmp_path, fail_start, peripherals, fail_drain, raw_mode, allow_capture_gap,
                preserved=(), allow_recorders=True):
    """Run the installer cutover and its exit handler against temporary paths."""
    source = SCRIPT.read_text()
    declarations = source[source.index('SERVICES=('):source.index('\nROOT=')]
    cutover = source[source.index('printf \'%s\\n\' "$raw_mode"'):]
    shell = '\n'.join([declarations, shell_function(source, 'record_deployment'), shell_function(source, 'cleanup'),
                       shell_function(source, 'select_raw_action'), 'select_raw_action', cutover])
    for path in ('/etc/systemd/system', '/etc/tmpfiles.d', '/var/lib/pendulum'):
        shell = shell.replace(path, '.' + path)

    prelude = r'''
set -Eeuo pipefail
source "$DEPLOY/thingspeak-setup.sh"
SCRIPT_DIR="$DEPLOY"
ROOT="$HOST_ROOT/opt"
release="$ROOT/releases/candidate"
release_id=candidate
rollback="$ROOT/rollback"
mkdir -p "$rollback/units"
staging=''
cutover=0 storage_was_active=0 old_venv='' old_venv_kind=absent venv_swapped=0 baseline_moved=0
raw_cutover=0 raw_was_active=0 raw_enabled_state=''
worker_states=$WORKER_STATES
skip_recovery_backup=1
allow_capture_gap=$ALLOW_CAPTURE_GAP
allow_sensors_gap=$ALLOW_RECORDERS allow_motion_gap=$ALLOW_RECORDERS
source_revision=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
active_units=() enabled_units=() runtime_enabled_units=()
failed_start=0
python3() {
    # In an EXIT trap, a bare return on Bash 5 inherits the failure that
    # triggered cleanup. Model real guard processes with explicit exit codes.
    if [[ $1 == -B && $2 == "$SCRIPT_DIR/bus_guard.py" ]]; then
        echo "check${3:+ $3}" >> "$HOST_ROOT/bus-checks"
        return 0
    fi
    if [[ $1 == -B && $2 == "$SCRIPT_DIR/recording_guard.py" ]]; then
        echo "$3 ${*:5}" >> "$HOST_ROOT/recorder-checks"
        return 0
    fi
    if [[ $1 == -B && $2 == "$SCRIPT_DIR/deployment_history.py" ]]; then
        command python3 "$@"
        return $?
    fi
    if [[ $1 == "$SCRIPT_DIR/recorder_release.py" ]]; then
        for name in sensors motion; do
            if [[ " $PRESERVED " == *" $name "* ]]; then
                echo "$name preserve"
                echo pinned > "$4/$name.conf"
                echo receipt > "$4/$name.json"
                ln -s "$ROOT/releases/baseline/manifest.json" "$4/$name.manifest"
            elif [[ $name == motion ]]; then
                echo "$name start"
            else
                echo "$name restart"
            fi
        done
        return 0
    fi
    [[ $1 == "$SCRIPT_DIR/raw_release.py" ]] || return 99
    printf '%s\n' "$RAW_MODE"
}
systemctl() {
    printf '%s\n' "$*" >> "$HOST_ROOT/systemctl.log"
    case "$1" in
        is-enabled)
            case "$2" in
                pendulum-web.service) printf '%s\n' enabled ;;
                pendulum-i2c-recovery.service) printf '%s\n' enabled-runtime ;;
                pendulum-raw.service) printf '%s\n' enabled ;;
                *) printf '%s\n' disabled ;;
            esac ;;
        is-active)
            if [[ ${@: -1} == pendulum-storage.service && -f $HOST_ROOT/storage-stopped ]]; then
                return 3
            fi
            if [[ ${@: -1} == pendulum-motion.service && ! -f etc/systemd/system/pendulum-motion.service ]]; then
                return 3
            fi
            if [[ ${@: -1} == pendulum-raw.service && ! -f etc/systemd/system/pendulum-raw.service ]]; then
                return 3
            fi
            ;;
        show)
            if [[ $3 == --property=InvocationID ]]; then
                printf '%032d\n' 42
            elif [[ $3 == --property=ActiveState ]]; then
                printf '%s\n' inactive
            elif [[ ($2 == pendulum-motion.service || $2 == pendulum-raw.service) && ! -f etc/systemd/system/$2 ]]; then
                printf '%s\n' not-found
            else
                printf '%s\n' loaded
            fi ;;
        start)
            if ((FAIL_START && !failed_start)) && [[ " $* " == *' pendulum-web '* ]]; then
                failed_start=1
                return 23
            fi
            if [[ " $* " == *' pendulum-storage.service '* || " $* " == *' pendulum-storage '* ]]; then
                rm -f "$HOST_ROOT/storage-stopped"
            fi ;;
    esac
}
systemd-tmpfiles() { :; }
runuser() { return 99; }
validate_candidate_settings() { printf '%s\n' "$WORKER_STATES"; }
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
    wrapper = tmp_path / 'opt/releases/candidate/venv/bin/python'
    wrapper.parent.mkdir()
    wrapper.write_text("""#!/bin/bash
    if [[ $* != *drain-storage.py* ]]; then exit 91; fi
    printf 'drain pendulum-storage.service\n' >> "$HOST_ROOT/systemctl.log"
    touch "$HOST_ROOT/storage-stopped"
    if ((FAIL_DRAIN)); then exit 25; fi
    """)
    wrapper.chmod(0o700)
    return subprocess.run(
        ['bash', '-c', prelude + shell],
        env=dict(os.environ, HOST_ROOT=str(tmp_path), HOST_PYTHON=sys.executable,
                 DEPLOY=str(DEPLOY), FAIL_START=str(int(fail_start)), FAIL_DRAIN=str(int(fail_drain)),
                 PRESERVED=" ".join(preserved), ALLOW_RECORDERS=str(int(allow_recorders)),
                 RAW_MODE=raw_mode, ALLOW_CAPTURE_GAP=str(int(allow_capture_gap)),
                 WORKER_STATES=' '.join('enabled' if name in peripherals else 'disabled'
                                        for name in ALL_PERIPHERALS)),
        cwd=tmp_path, capture_output=True, text=True,
    )


@pytest.mark.parametrize('fail_start,peripherals,fail_drain,raw_mode,allow_capture_gap,preserved', [
    pytest.param(False, ALL_PERIPHERALS, False, 'preserve', False, ('sensors', 'motion'), id='protect-all'),
    pytest.param(True, ALL_PERIPHERALS, False, 'preserve', False, ('sensors', 'motion'), id='protect-all-rollback'),
    pytest.param(False, ALL_PERIPHERALS, False, 'preserve', False, ('motion',), id='protect-motion'),
    pytest.param(False, ALL_PERIPHERALS, False, 'preserve', False, (), id='success'),
    pytest.param(False, ('sensors',), False, 'preserve', False, (), id='sensors-only'),
    pytest.param(False, ('motion',), False, 'preserve', False, (), id='motion-only'),
    pytest.param(False, ('oled',), False, 'preserve', False, (), id='oled-only'),
    pytest.param(False, (), False, 'preserve', False, (), id='receiver-only'),
    pytest.param(True, (), False, 'preserve', False, (), id='receiver-only-rollback'),
    pytest.param(True, ALL_PERIPHERALS, False, 'preserve', False, (), id='rollback'),
    pytest.param(False, ALL_PERIPHERALS, True, 'preserve', False, (), id='storage-shutdown-failed'),
    pytest.param(False, ALL_PERIPHERALS, False, 'handover', False, (), id='handover-refused'),
    pytest.param(False, ALL_PERIPHERALS, False, 'restart', False, (), id='restart-refused'),
    pytest.param(False, ALL_PERIPHERALS, False, 'handover', True, (), id='handover-authorized'),
    pytest.param(False, ALL_PERIPHERALS, False, 'restart', True, (), id='restart-authorized'),
    pytest.param(True, ALL_PERIPHERALS, False, 'restart', True, (), id='raw-rollback'),
    pytest.param(True, ALL_PERIPHERALS, False, 'handover', True, (), id='handover-rollback'),
    pytest.param(False, (), False, 'start', False, (), id='receiver-first-start'),
])
def test_full_activation_reunifies_services_and_preserves_rollback(
        tmp_path, fail_start, peripherals, fail_drain, raw_mode, allow_capture_gap, preserved):
    motion_enabled = 'motion' in peripherals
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
    for service, label in (('web', 'web'), ('analyze', 'analysis'), ('sensors', 'sensors'), ('motion', 'motion'),
                           ('oled', 'oled'), ('storage', 'storage'), ('thingspeak', 'thingspeak'),
                           ('acquire', 'acquire')):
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
    raw = units / 'pendulum-raw.service'
    raw_venv = root / 'raw-venv'
    if raw_mode in {'preserve', 'restart'}:
        raw.write_text('synthetic previous raw unit\n')
        raw_venv.symlink_to(baseline / 'venv')

    for name in preserved:
        (units / f'pendulum-{name}.service').write_text('original unit')
    result = run_cutover(tmp_path, fail_start, peripherals, fail_drain, raw_mode, allow_capture_gap, preserved)
    if raw_mode in {'handover', 'restart'} and not allow_capture_gap:
        assert result.returncode == 1, result.stderr
        assert 'pass --allow-capture-gap with --activate' in result.stderr
        assert not (tmp_path / 'systemctl.log').exists()
        assert (root / 'venv').resolve() == baseline / 'venv'
        return

    assert result.returncode == (25 if fail_drain else 23 if fail_start else 0), result.stderr
    checks = ['check --before-activation'] * (1 if fail_drain else 2)
    if peripherals and not (fail_drain or fail_start):
        checks.append('check')
    assert (tmp_path / 'bus-checks').read_text().splitlines() == checks
    if not fail_drain:
        begin, end = (tmp_path / 'recorder-checks').read_text().splitlines()
        assert begin.split() == ['begin', '--preserved', *preserved, *(['raw'] if raw_mode == 'preserve' else [])]
        assert end.strip() == 'end'
    history = root / 'deployment-history.json'
    if not fail_drain:
        event, = json.loads(history.read_text())['events']
        assert event['result'] == ('rolled_back' if fail_start else 'activated')
        assert event['route'] == 'full'
        assert not set(preserved).intersection(event['targets'])
        assert ('raw' in event['targets']) == (raw_mode != 'preserve')
    active = baseline if fail_start or fail_drain else candidate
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
        if fail_start or fail_drain:
            assert dropin.read_bytes() == saved_dropin.read_bytes()
            assert receipt.read_bytes() == saved_receipt.read_bytes()
            assert pointer.resolve() == baseline / 'manifest.json'
        elif label in preserved:
            assert dropin.read_text().strip() == 'pinned'
            assert receipt.read_text().strip() == 'receipt'
            assert pointer.resolve() == baseline / 'manifest.json'
        else:
            assert not dropin.exists()
            assert not receipt.exists()
            assert not pointer.is_symlink()

    commands = [line.split() for line in (tmp_path / 'systemctl.log').read_text().splitlines()]
    for name in preserved:
        assert (units / f'pendulum-{name}.service').read_text() == 'original unit'
        assert not any(call[0] in ('stop', 'start', 'enable', 'disable', 'restart')
                       and {f'pendulum-{name}', f'pendulum-{name}.service'}.intersection(call[1:])
                       for call in commands)
    raw_lifecycle = [call for call in commands if call[0] in ('stop', 'start', 'enable', 'disable')
                     and raw.name in call[1:]]
    if raw_mode == 'preserve':
        assert raw_lifecycle == []
        assert raw_venv.resolve() == baseline / 'venv'
        assert raw.read_text() == 'synthetic previous raw unit\n'
    elif fail_start and raw_mode == 'restart':
        assert raw_venv.resolve() == baseline / 'venv'
        assert raw.read_text() == 'synthetic previous raw unit\n'
        assert ['enable', 'pendulum-web.service', raw.name] in raw_lifecycle
        assert sum(call[0] == 'start' for call in raw_lifecycle) == 2
    elif fail_start:
        assert not raw_venv.is_symlink()
        assert not raw.exists()
    else:
        assert raw_venv.resolve() == candidate / 'venv'
        assert raw.read_bytes() == (DEPLOY / raw.name).read_bytes()
        assert ['start', raw.name] in raw_lifecycle
    drain = commands.index(['drain', 'pendulum-storage.service'])
    if fail_drain:
        assert [call for call in commands if call[0] in ('stop', 'start')] == [['start', 'pendulum-storage.service']]
        assert 'previous storage worker restarted' in result.stderr
        return
    first_stop = next(i for i, call in enumerate(commands) if call[0] == 'stop' and recovery.name in call[1:])
    assert drain < first_stop
    assert 'pendulum-storage.service' not in commands[first_stop]
    if raw_mode == 'handover':
        assert 'pendulum-acquire.service' in commands[first_stop]
        assert 'pendulum-raw.service' not in commands[first_stop]
        assert first_stop < commands.index(['start', raw.name])
        if fail_start:
            assert commands.index(['stop', raw.name]) < next(
                i for i, call in enumerate(commands) if call[0] == 'start' and 'pendulum-acquire.service' in call)
    motion = units / 'pendulum-motion.service'
    for action in ('enable', 'start'):
        assert any(call[0] == action and recovery.stem in call[1:] for call in commands) == bool(peripherals)
        assert any(call[0] == action and motion.stem in call[1:] for call in commands) == (motion_enabled and 'motion' not in preserved)
    expected_recovery = rollback / 'units' / recovery.name if fail_start else DEPLOY / recovery.name
    assert recovery.read_bytes() == expected_recovery.read_bytes()
    if not peripherals:
        assert ['disable', recovery.name] in commands
        assert ['disable', '--runtime', recovery.name] in commands
        if fail_start:
            assert ['enable', '--runtime', recovery.name] in commands
            assert any(call[0] == 'start' and recovery.name in call[1:] for call in commands)
    if 'motion' in preserved:
        assert motion.read_text() == 'original unit'
    elif fail_start:
        assert not motion.exists()
        assert 'Previous installation restored.' in result.stderr
    else:
        assert motion.read_bytes() == (DEPLOY / motion.name).read_bytes()
        assert (['is-active', '--quiet', motion.stem] in commands) == (motion_enabled and 'motion' not in preserved)
        assert (['disable', motion.name] in commands) == (not motion_enabled)


def test_running_recorder_requires_independent_gap_approval(tmp_path):
    (tmp_path / 'opt/releases/candidate/venv').mkdir(parents=True)
    result = run_cutover(tmp_path, False, ALL_PERIPHERALS, False, 'preserve', True, allow_recorders=False)
    assert result.returncode == 1
    assert '--allow-sensors-gap' in result.stderr
    assert not (tmp_path / 'systemctl.log').exists()


@pytest.fixture
def storage_drain(monkeypatch):
    spec = importlib.util.spec_from_file_location('drain_storage', DEPLOY / 'drain-storage.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    active = {'LoadState': 'loaded', 'ActiveState': 'active', 'MainPID': '42',
              'ExecMainStartTimestampMonotonic': str(int((time.monotonic() - 5) * 1e6))}
    stopped = {'ActiveState': 'inactive', 'Result': 'success', 'ExecMainPID': '42',
               'ExecMainCode': '1', 'ExecMainStatus': '0'}
    monkeypatch.setattr(module, 'properties', lambda *keys: {key: (stopped if 'Result' in keys else active)[key]
                                                           for key in keys})
    return module, active, stopped


def test_drain_skips_missing_worker_without_loading_config(tmp_path, storage_drain):
    module, active, _ = storage_drain
    active.update(LoadState='not-found', ActiveState='inactive', MainPID='0')
    module.drain_storage(tmp_path / 'missing.json', wait_seconds=1)


@pytest.mark.parametrize('timeout', [False, True])
@pytest.mark.parametrize('worker_waiting', [False, True], ids=['active-pass', 'legacy-lock-wait'])
def test_drain_waits_for_storage_lock_and_checks_systemd(tmp_path, storage_drain, monkeypatch, timeout,
                                                       worker_waiting):
    module, _, stopped = storage_drain
    config = tmp_path / 'config.json'
    config.write_text('{"data_dir":"data","runtime_dir":"runtime"}')
    status = tmp_path / 'runtime/storage.json'
    status.parent.mkdir()
    status.write_text('{}')
    lock = tmp_path / 'data/.storage.lock'
    lock.parent.mkdir()
    stops = []
    waited = []

    def stop(command, **kwargs):
        assert command == ['systemctl', 'stop', module.UNIT]
        assert waited == [True]
        # The installer keeps a shared lock, so another maintenance pass
        # cannot start between the verified idle state and the stop request.
        with lock.open('rb') as contender, pytest.raises(BlockingIOError):
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stops.append(command)

    with lock.open('wb') as worker:
        fcntl.flock(worker, fcntl.LOCK_SH if worker_waiting else fcntl.LOCK_EX)

        def finish_pass(seconds):
            waited.append(True)
            status.write_text('{}')
            fcntl.flock(worker, fcntl.LOCK_UN)

        monkeypatch.setattr(module.time, 'sleep', finish_pass)
        monkeypatch.setattr(module, 'worker_has_lock_open', lambda *args: worker_waiting and not waited)
        monkeypatch.setattr(module.subprocess, 'run', stop)
        if timeout:
            stopped.update(Result='timeout', ExecMainCode='2', ExecMainStatus='9')
            with pytest.raises(RuntimeError, match='did not exit cleanly'):
                module.drain_storage(config, wait_seconds=1)
        else:
            module.drain_storage(config, wait_seconds=1)
    assert len(stops) == 1


def test_drain_does_not_use_status_from_previous_worker(tmp_path, storage_drain):
    module, _, _ = storage_drain
    status = tmp_path / 'storage.json'
    status.touch()
    old = time.time() - 15
    os.utime(status, (old, old))
    assert not module.recent_pass(status, started=time.monotonic() - 5, interval=60)
