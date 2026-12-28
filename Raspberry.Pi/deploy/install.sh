#!/usr/bin/env bash
# Build a verified fresh release before the short, reversible service cutover.
# Never changes boot/GPIO settings or existing recording contents.
set -Eeuo pipefail
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
SOURCE_DIR=$(cd -- "$SCRIPT_DIR/.." && pwd)
source "$SCRIPT_DIR/thingspeak-setup.sh"
SERVICES=(pendulum-i2c-recovery pendulum-acquire pendulum-analyze pendulum-sensors pendulum-motion pendulum-oled pendulum-web pendulum-storage)
RAW_UNIT=pendulum-raw.service
RETIRED_UNITS=(pendulum-views.service)
THINGSPEAK_UNITS=(pendulum-thingspeak.timer pendulum-thingspeak.service)
MANAGED_UNITS=("${SERVICES[@]/%/.service}" "${RETIRED_UNITS[@]}" "${THINGSPEAK_UNITS[@]}")
COMPONENT_OVERRIDES=(web:web analyze:analysis sensors:sensors motion:motion oled:oled storage:storage acquire:acquire thingspeak:thingspeak)
RELEASE_RECORDS=(source-revision.txt requirements-installed.txt installed-manifest.json)
for override in "${COMPONENT_OVERRIDES[@]}"; do
    label=${override#*:}
    RELEASE_RECORDS+=("$label-activation.json" "$label-installed-manifest.json")
done
ROOT=/opt/pendulum
usage() {
    cat <<'EOF'
Usage: sudo bash Raspberry.Pi/deploy/install.sh [--revision COMMIT] [--prepare-only [--rebuild-dependencies]]
       sudo bash Raspberry.Pi/deploy/install.sh --prepare-only --upgrade-dependencies [--revision COMMIT]
       sudo bash Raspberry.Pi/deploy/install.sh --activate RELEASE_ID [--revision COMMIT] [--skip-recovery-backup] [--allow-capture-gap] [--allow-sensors-gap] [--allow-motion-gap]
       sudo bash Raspberry.Pi/deploy/install.sh --install-prerequisites
       bash Raspberry.Pi/deploy/install.sh --check

Build a verified release. On existing stations, preparation prints the component plan command.
--prepare-only builds and validates only; never runs apt or changes services.
--rebuild-dependencies requires --prepare-only and bypasses verified wheel reuse
  while keeping existing runtime dependency pins.
--upgrade-dependencies requires --prepare-only and resolves newer compatible Python
  dependencies in a fresh environment; the previous baseline is retained for review.
--activate verifies the prepared release and a fresh root-owned recovery receipt
  at /var/lib/pendulum/backup-status.json (snapshot and verification both within the last hour).
It waits for storage maintenance to finish and verifies its exit before service changes.
--allow-capture-gap requires --activate and is required to replace running legacy
  acquisition or change the independently installed raw capture release.
--allow-sensors-gap and --allow-motion-gap each authorize replacement of
  one running recorder in a full activation. Unchanged recorders stay running.
--skip-recovery-backup requires --activate and an explicit operator waiver;
  skips only the backup gate and records the waiver with the rollback baseline.
The motion logger starts by default unless disabled in the station configuration.
I2C recovery is enabled only when a sensor, motion or OLED service is enabled.
Historical workers stay off.
--install-prerequisites explicitly installs OS build tools, then exits.
--history-max-mb MIB explicitly selects a history budget, bounded to 8–4096 MiB.
Existing recordings and configuration are preserved. No boot settings are edited.
Git sources must be committed and clean. Source pulls alone do not install code.
EOF
}

check_inputs() {
    bash -n "$SCRIPT_DIR/install.sh"
    bash -n "$SCRIPT_DIR/enable-thingspeak.sh"
    bash -n "$SCRIPT_DIR/thingspeak-setup.sh"
    python3 -c 'import ast, pathlib, sys; [ast.parse(pathlib.Path(p).read_text()) for p in sys.argv[1:]]' "$SCRIPT_DIR/source_revision.py" "$SCRIPT_DIR/prepare_wheels.py" "$SCRIPT_DIR/release_manifest.py" "$SCRIPT_DIR/raw_release.py" "$SCRIPT_DIR/recorder_release.py" "$SCRIPT_DIR/capture_continuity.py" "$SCRIPT_DIR/recording_guard.py" "$SCRIPT_DIR/bus_guard.py" "$SCRIPT_DIR/drain-storage.py" "$SCRIPT_DIR/runtime_support.py" "$SCRIPT_DIR/activate-web.py" "$SCRIPT_DIR/activate-logbook.py" "$SCRIPT_DIR/component_deployment.py" "$SCRIPT_DIR/deploy-components.py" "$SCRIPT_DIR/backup_rules.py" "$SCRIPT_DIR/component_backup.py" "$SCRIPT_DIR/publisher_activation.py" "$SCRIPT_DIR/worker_contracts.py" "$SCRIPT_DIR/deployment_history.py" "$SOURCE_DIR/../scripts/components.py"
    python3 "$SCRIPT_DIR/runtime_support.py" "$SOURCE_DIR/.." --check
    python3 - "$SOURCE_DIR" <<'PY'
import ast
from configparser import ConfigParser
from pathlib import Path
import sys

if sys.version_info < (3, 11):
    raise SystemExit('Python 3.11 or newer is required')
root = Path(sys.argv[1])
for name in ('pyproject.toml', 'pendulum_pi/__main__.py', 'deploy/pendulum.conf'):
    if not (root / name).is_file():
        raise SystemExit(f'Missing installation input: {name}')
ast.parse((root / 'pendulum_pi/__main__.py').read_text())
for name in ('pyproject.toml', 'pendulum_analysis/air_density.py', 'pendulum_analysis/operator_context.py', 'scripts/components.py'):
    if not (root.parent / name).is_file():
        raise SystemExit(f'Missing shared runtime installation input: {name}; use the complete repository')
for action in ('acquire', 'analyze', 'sensors', 'motion', 'oled', 'web', 'storage'):
    unit = root / 'deploy' / f'pendulum-{action}.service'
    config = ConfigParser(interpolation=None, strict=False)
    config.read(unit)
    expected = f'/opt/pendulum/venv/bin/python -m pendulum_pi {action} --config /var/lib/pendulum/config.json'
    if config.get('Service', 'ExecStart', fallback='') != expected:
        raise SystemExit(f'Invalid ExecStart: {unit.name}')
raw = ConfigParser(interpolation=None, strict=False)
raw.read(root / 'deploy/pendulum-raw.service')
if raw.get('Service', 'ExecStart', fallback='') != '/opt/pendulum/raw-venv/bin/python -m pendulum_pi.raw_capture --config /var/lib/pendulum/config.json':
    raise SystemExit('Invalid raw capture command')
ast.parse((root / 'pendulum_pi/raw_capture.py').read_text())
recovery = ConfigParser(interpolation=None, strict=False)
recovery.read(root / 'deploy/pendulum-i2c-recovery.service')
if recovery.get('Service', 'ExecStart', fallback='') != '/opt/pendulum/venv/bin/python -I -m pendulum_pi.i2c_recovery':
    raise SystemExit('Invalid recovery helper command')
ast.parse((root / 'pendulum_pi/i2c_recovery.py').read_text())
publisher = ConfigParser(interpolation=None, strict=False)
publisher.read(root / 'deploy/pendulum-thingspeak.service')
expected = ('/opt/pendulum/venv/bin/python -m pendulum_pi thingspeak '
            '--config /var/lib/pendulum/config.json '
            '--publisher-config /var/lib/pendulum/thingspeak.json')
required = {'Type': 'oneshot', 'ExecStart': expected,
            'ExecCondition': expected + ' --check-ready',
            'TimeoutStartSec': '20', 'Restart': 'no'}
for key, value in required.items():
    if publisher.get('Service', key, fallback='') != value:
        raise SystemExit(f'Invalid publisher service {key}')
timer = ConfigParser(interpolation=None, strict=False)
timer.read(root / 'deploy/pendulum-thingspeak.timer')
for key, value in {'OnActiveSec': '1h', 'OnUnitInactiveSec': '1h',
                   'Persistent': 'false', 'Unit': 'pendulum-thingspeak.service'}.items():
    if timer.get('Timer', key, fallback='') != value:
        raise SystemExit(f'Invalid publisher timer {key}')
print('Installer syntax and packaged service commands are valid. No changes made.')
PY
}

# Preserve the baseline for review even when its pins are explicitly not applied.
# Keep this policy separate from environment construction so the active environment
# is used only as an input, never as a pip installation destination.
prepare_dependency_policy() {
    local deployment=$1
    local constraints="$deployment/baseline-constraints.txt"
    dependency_constraints=(--constraint "$constraints")
    if ((upgrade_dependencies)); then
        dependency_constraints=()
        python3 - "$deployment/dependency-policy.json" "$constraints" <<'PY_POLICY'
import hashlib
import json
from pathlib import Path
import sys
policy = {'schema': 'pendulum-dependency-policy.v1',
          'policy': 'upgrade-compatible', 'opt_in': '--upgrade-dependencies',
          'baseline_constraints_applied': False,
          'baseline_constraints': 'baseline-constraints.txt',
          'baseline_constraints_sha256': hashlib.sha256(Path(sys.argv[2]).read_bytes()).hexdigest(),
          'compatibility_source': 'pi/pyproject.toml'}
Path(sys.argv[1]).write_text(json.dumps(policy, indent=2, sort_keys=True) + '\n')
PY_POLICY
    fi
}

expected_revision=''
history_max_mb=''
prepare_only=0
upgrade_dependencies=0
rebuild_dependencies=0
check_only=0
activate=''
prerequisites=0
skip_recovery_backup=0
allow_capture_gap=0
allow_sensors_gap=0
allow_motion_gap=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --help|-h) usage; exit 0 ;;
        --check) check_only=1; shift ;;
        --upgrade-dependencies) upgrade_dependencies=1; shift ;;
        --rebuild-dependencies) rebuild_dependencies=1; shift ;;
        --prepare-only) prepare_only=1; shift ;;
        --install-prerequisites) prerequisites=1; shift ;;
        --skip-recovery-backup) skip_recovery_backup=1; shift ;;
        --allow-sensors-gap) allow_sensors_gap=1; shift ;;
        --allow-motion-gap) allow_motion_gap=1; shift ;;
        --allow-capture-gap) allow_capture_gap=1; shift ;;
        --revision|--activate)
            [[ $# -ge 2 && -n $2 ]] || { usage >&2; exit 2; }
            if [[ $1 == --revision ]]; then expected_revision=$2; else activate=$2; fi
            shift 2 ;;
        --history-max-mb)
            [[ $# -ge 2 && $2 =~ ^[0-9]{1,4}$ ]] || { echo 'History budget must be 8–4096 MiB.' >&2; exit 2; }
            history_max_mb=$((10#$2))
            ((history_max_mb >= 8 && history_max_mb <= 4096)) || { echo 'History budget must be 8–4096 MiB.' >&2; exit 2; }
            shift 2 ;;
        *) usage >&2; exit 2 ;;
    esac
done
if ((skip_recovery_backup)) && [[ -z $activate || $prepare_only -ne 0 || $prerequisites -ne 0 || $check_only -ne 0 ]]; then
    echo '--skip-recovery-backup requires --activate and cannot be combined with preparation, prerequisites or --check.' >&2
    exit 2
fi
if ((allow_sensors_gap || allow_motion_gap)) && [[ -z $activate || $prepare_only -ne 0 || $prerequisites -ne 0 || $check_only -ne 0 ]]; then
    echo 'Recorder gap options require --activate alone with a prepared release.' >&2
    exit 2
fi
if ((allow_capture_gap)) && [[ -z $activate || $prepare_only -ne 0 || $prerequisites -ne 0 || $check_only -ne 0 ]]; then
    echo '--allow-capture-gap requires --activate and cannot be combined with preparation, prerequisites or --check.' >&2
    exit 2
fi
if ((rebuild_dependencies)) && [[ $prepare_only -ne 1 || $upgrade_dependencies -ne 0 || $prerequisites -ne 0 || $check_only -ne 0 || -n $activate ]]; then
    echo '--rebuild-dependencies requires --prepare-only without upgrading, activation, prerequisites or check.' >&2
    exit 2
fi
if ((upgrade_dependencies)) && [[ $prepare_only -ne 1 || $prerequisites -ne 0 || $check_only -ne 0 || -n $activate ]]; then
    echo '--upgrade-dependencies requires --prepare-only and cannot be combined with --activate, --install-prerequisites or --check.' >&2
    exit 2
fi
((prepare_only == 0 || prerequisites == 0)) || { echo '--prepare-only never installs OS prerequisites.' >&2; exit 2; }
[[ -z $activate || ( $prepare_only -eq 0 && -z $history_max_mb ) ]] || { echo 'Activate an existing release without build options.' >&2; exit 2; }
if ((check_only)); then check_inputs; exit 0; fi
[[ $(uname -s) == Linux && $EUID -eq 0 ]] || { echo 'Run with sudo on the Raspberry Pi; use --check elsewhere.' >&2; exit 1; }
[[ -d /run/systemd/system ]] || { echo 'A running systemd installation is required.' >&2; exit 1; }
if ((prerequisites)); then
    apt-get update
    apt-get install -y python3-venv python3-dev build-essential i2c-tools libjpeg-dev zlib1g-dev
    echo 'Prerequisites installed. Prepare the application separately.'
    exit 0
fi
for command in systemctl systemd-tmpfiles python3 runuser flock; do
    command -v "$command" >/dev/null || { echo "Missing required command: $command" >&2; exit 1; }
done
check_inputs
source_revision=$(python3 "$SCRIPT_DIR/source_revision.py" "$SOURCE_DIR/.." "$expected_revision")
[[ $source_revision =~ ^[a-f0-9]{40}$ ]] || { echo 'A committed Git checkout is required.' >&2; exit 1; }
umask 077
for directory in "$ROOT" "$ROOT/releases" /var/lib/pendulum /var/lib/pendulum/data /run/pendulum /run/pendulum-i2c; do
    [[ ! -L $directory ]] || { echo "Refusing symlink at managed path: $directory" >&2; exit 1; }
done
install -d -m 0755 -o root -g root "$ROOT" "$ROOT/releases"
exec 9>"$ROOT/install.lock"
flock -n 9 || { echo 'Another Pendulum installation is in progress.' >&2; exit 1; }
staging=''
cutover=0
storage_was_active=0
old_venv=''
old_venv_kind=absent
venv_swapped=0
baseline_moved=0
raw_cutover=0
raw_was_active=0
raw_enabled_state=''
rollback=''
active_units=()
enabled_units=()
runtime_enabled_units=()
thingspeak_was_enabled=0
record_deployment() {
    local service
    local targets=(--target thingspeak)
    for service in "${SERVICES[@]}"; do targets+=(--target "${service#pendulum-}"); done
    if [[ $raw_mode != preserve ]]; then targets+=(--target raw); fi
    python3 -B "$SCRIPT_DIR/deployment_history.py" --root "$ROOT" --revision "$source_revision" \
        --route full --result "$1" "${targets[@]}" || echo 'Deployment history unavailable.' >&2
}
cleanup() {
    local result=$?
    trap - EXIT
    set +e
    if ((result != 0 && cutover)); then
        echo 'Activation failed; restoring the previous environment, units and configuration.' >&2
        systemctl stop "${MANAGED_UNITS[@]}" >/dev/null 2>&1 || true
        local restore_ok=1 item label override
        rm -f -- "$ROOT/venv.next"
        if ((venv_swapped || baseline_moved)); then
            rm -f -- "$ROOT/venv"
            case "$old_venv_kind" in
                symlink) ln -s -- "$old_venv" "$ROOT/venv" || restore_ok=0 ;;
                directory) mv -- "$old_venv" "$ROOT/venv" || restore_ok=0 ;;
            esac
        fi
        for item in "${RELEASE_RECORDS[@]}"; do
            rm -f -- "$ROOT/$item"
            if [[ -e $rollback/$item || -L $rollback/$item ]]; then cp -a -- "$rollback/$item" "$ROOT/$item" || restore_ok=0; fi
        done
        if ((raw_cutover)); then
            if [[ $(systemctl show "$RAW_UNIT" --property=LoadState --value) != not-found ]]; then
                systemctl stop "$RAW_UNIT" || restore_ok=0
            fi
            if [[ -e /etc/systemd/system/$RAW_UNIT ]]; then systemctl disable "$RAW_UNIT" || restore_ok=0; fi
            rm -f -- "/etc/systemd/system/$RAW_UNIT" || restore_ok=0
            rm -f -- "$ROOT/raw-venv.next" "$ROOT/raw-venv" || restore_ok=0
            if [[ -L $rollback/raw-venv ]]; then cp -a -- "$rollback/raw-venv" "$ROOT/raw-venv" || restore_ok=0; fi
            if [[ -f $rollback/units/$RAW_UNIT ]]; then cp -a -- "$rollback/units/$RAW_UNIT" "/etc/systemd/system/$RAW_UNIT" || restore_ok=0; fi
            case "$raw_enabled_state" in
                enabled) enabled_units+=("$RAW_UNIT");;
                enabled-runtime) runtime_enabled_units+=("$RAW_UNIT");;
            esac
            if ((raw_was_active)); then active_units+=("$RAW_UNIT"); fi
        fi
        for item in "${COMPONENT_OVERRIDES[@]}"; do
            label=${item#*:}
            override=/etc/systemd/system/pendulum-${item%:*}.service.d/90-pendulum-$label-release.conf
            rm -f -- "$override" || restore_ok=0
            if [[ -e $rollback/$label-release.conf || -L $rollback/$label-release.conf ]]; then
                install -d -m 0755 "${override%/*}" || restore_ok=0
                cp -a -- "$rollback/$label-release.conf" "$override" || restore_ok=0
            fi
        done
        for item in "${MANAGED_UNITS[@]}"; do
            rm -f -- "/etc/systemd/system/$item"
            if [[ -e $rollback/units/$item || -L $rollback/units/$item ]]; then cp -a -- "$rollback/units/$item" "/etc/systemd/system/$item" || restore_ok=0; fi
        done
        if [[ -f $rollback/config.json ]]; then cp -p -- "$rollback/config.json" /var/lib/pendulum/config.json || restore_ok=0
        else rm -f -- /var/lib/pendulum/config.json; fi
        if [[ -f $rollback/pendulum.conf ]]; then cp -p -- "$rollback/pendulum.conf" /etc/tmpfiles.d/pendulum.conf || restore_ok=0
        else rm -f -- /etc/tmpfiles.d/pendulum.conf || restore_ok=0; fi
        systemctl daemon-reload || restore_ok=0
        systemctl disable "${MANAGED_UNITS[@]}" >/dev/null 2>&1 || true
        if ((${#enabled_units[@]})); then systemctl enable "${enabled_units[@]}" || restore_ok=0; fi
        if ((${#runtime_enabled_units[@]})); then systemctl enable --runtime "${runtime_enabled_units[@]}" || restore_ok=0; fi
        if ((restore_ok)) && ((${#active_units[@]})); then
            systemctl start "${active_units[@]}" || restore_ok=0
            for item in "${active_units[@]}"; do systemctl is-active --quiet "$item" || restore_ok=0; done
        fi
        if ((restore_ok)); then
            if python3 -B "$SCRIPT_DIR/recording_guard.py" end "$rollback/recorders.json"; then
                record_deployment rolled_back
            else
                echo 'Recording continuity was not confirmed after rollback. Inspect the streams.' >&2
                record_deployment failed
            fi
            echo 'Previous installation restored.' >&2
            if [[ $raw_mode == handover || $raw_mode == restart ]]; then echo 'Review the capture gap in the recording.' >&2; fi
        else
            systemctl stop "${MANAGED_UNITS[@]}" >/dev/null 2>&1 || true
            if ((raw_cutover)); then systemctl stop "$RAW_UNIT" >/dev/null 2>&1 || true; fi
            record_deployment failed
            echo "ROLLBACK BLOCKED: affected services stopped. Recover using $rollback and the preserved environment $old_venv." >&2
        fi
    elif ((result != 0 && storage_was_active)) && ! systemctl is-active --quiet pendulum-storage.service; then
        if systemctl start pendulum-storage.service && systemctl is-active --quiet pendulum-storage.service; then
            echo 'Activation stopped before recording cutover; previous storage worker restarted.' >&2
        else
            echo 'Activation stopped before recording cutover; could not restart the previous storage worker.' >&2
        fi
    fi
    [[ -z $staging ]] || rm -rf -- "$staging"
    exit "$result"
}
trap cleanup EXIT
if [[ -z $activate ]]; then
    release_id="${source_revision:0:12}-$(date -u +%Y%m%dT%H%M%SZ)-$$"
    release="$ROOT/releases/$release_id"
    install -d -m 0755 "$release" "$release/deployment"
    staging=$(mktemp -d /tmp/pendulum-install.XXXXXXXX)
    mkdir "$staging/pi"
    cp "$SOURCE_DIR/pyproject.toml" "$staging/pi/"
    cp -R "$SOURCE_DIR/pendulum_pi" "$staging/pi/"
    # Only byte-identical shared runtime modules; scientific analysis stays offline.
    python3 "$SCRIPT_DIR/runtime_support.py" "$SOURCE_DIR/.." "$staging/runtime"
    for service in "${SERVICES[@]}"; do cp "$SCRIPT_DIR/$service.service" "$release/deployment/"; done
    cp "$SCRIPT_DIR/$RAW_UNIT" "$release/deployment/"
    for unit in "${THINGSPEAK_UNITS[@]}"; do cp "$SCRIPT_DIR/$unit" "$release/deployment/"; done
    cp "$SCRIPT_DIR/pendulum.conf" "$SCRIPT_DIR/release_manifest.py" "$SCRIPT_DIR/runtime_support.py" "$release/deployment/"
    # Capture the current runtime drivers/frameworks for every update. Apply the
    # frozen pins by default; an explicit preparation-only upgrade retains them
    # as evidence while resolving within the committed project requirements.
    constraints="$release/deployment/baseline-constraints.txt"
    if [[ -e $ROOT/venv || -L $ROOT/venv ]]; then
        [[ -x $ROOT/venv/bin/python ]] || { echo 'Existing environment cannot provide dependency constraints.' >&2; exit 1; }
        "$ROOT/venv/bin/python" -I "$SCRIPT_DIR/release_manifest.py" constraints "$constraints"
    else
        : > "$constraints"
    fi
    prepare_dependency_policy "$release/deployment"
    cp -R "$release/deployment" "$staging/deployment"
    [[ $(python3 "$SCRIPT_DIR/source_revision.py" "$SOURCE_DIR/.." "$expected_revision") == "$source_revision" ]] || { echo 'Source changed while staging.' >&2; exit 1; }
    # A cache miss may select the conventional frozen build. Corruption or
    # failure after starting a build must stop preparation, never widen it.
    build_status=10
    if ((prepare_only && !upgrade_dependencies && !rebuild_dependencies)) && [[ -L $ROOT/installed-manifest.json ]]; then
        build_status=0
        python3 -B "$SCRIPT_DIR/prepare_wheels.py" "$ROOT" "$staging" "$release" || build_status=$?
    fi
    if ((build_status == 10)); then
        echo 'Building a fresh dependency wheel set.'
        python3 -m venv "$release/venv"
        "$release/venv/bin/python" -m pip install --upgrade pip
        "$release/venv/bin/python" -m pip wheel ${dependency_constraints[@]+"${dependency_constraints[@]}"} --wheel-dir "$release/wheels" "$staging/pi[hardware]" "$staging/runtime"
    elif ((build_status != 0)); then
        exit "$build_status"
    fi
    "$release/venv/bin/python" -m pip install --no-index --find-links "$release/wheels" \
        ${dependency_constraints[@]+"${dependency_constraints[@]}"} 'pendulum-pi[hardware]' pendulum-runtime-support
    "$release/venv/bin/python" -I -c 'import pendulum_pi.web, pendulum_pi.service, pendulum_pi.raw_capture, pendulum_analysis.air_density, pendulum_analysis.operator_context; import importlib.util; assert all(importlib.util.find_spec(name) is None for name in ("numpy", "scipy", "obspy"))'
    chmod -R a+rX "$release/venv" "$release/wheels"
    "$release/venv/bin/python" -I "$SCRIPT_DIR/release_manifest.py" create "$release" --revision "$source_revision" --source "$staging"
    chmod 0644 "$release/manifest.json" "$release/source-revision.txt" "$release/requirements-installed.txt" "$release/deployment/"*
else
    [[ $activate =~ ^[a-f0-9]{12}-[0-9]{8}T[0-9]{6}Z-[0-9]+$ ]] || { echo 'Invalid prepared release ID.' >&2; exit 2; }
    release_id=$activate
    release="$ROOT/releases/$release_id"
    [[ -d $release && ! -L $release && -x $release/venv/bin/python ]] || { echo 'Prepared release not found.' >&2; exit 1; }
fi
python3 "$SCRIPT_DIR/release_manifest.py" verify "$release" --revision "$source_revision"
"$release/venv/bin/python" -m pip check
# Validate current configuration using the candidate before touching services.
# A budget override is staged and only applied inside the reversible cutover.
[[ ! -L /var/lib/pendulum/config.json ]] || { echo 'Refusing symlink configuration.' >&2; exit 1; }
if [[ -z $activate ]]; then
"$release/venv/bin/python" -I - "$release" "$history_max_mb" <<'PY'
from dataclasses import replace
import hashlib
from pathlib import Path
import secrets
import sys
from pendulum_pi.config import Settings, load_settings, save_settings, validate
release = Path(sys.argv[1]); current = Path('/var/lib/pendulum/config.json')
if current.exists():
    settings = validate(load_settings(current))
    raw = current.read_bytes()
    (release / 'config-input.sha256').write_text(hashlib.sha256(raw).hexdigest())
    (release / 'config.json').write_bytes(raw)
else:
    settings = validate(replace(Settings(), data_dir=Path('/var/lib/pendulum/data'),
                                runtime_dir=Path('/run/pendulum'), web_host='0.0.0.0',
                                api_token=secrets.token_urlsafe(32)))
    save_settings(release / 'config.json', settings)
    (release / 'config-input.sha256').write_text('absent')
if sys.argv[2]:
    save_settings(release / 'config.json', validate(replace(settings, history_max_mb=int(sys.argv[2]))))
(release / 'config.json').chmod(0o600)
PY
fi
existing_station=0
if [[ -e $ROOT/venv || -L $ROOT/venv || -L $ROOT/raw-venv ||
      -e /etc/systemd/system/pendulum-acquire.service ]]; then
    existing_station=1
fi
if ((prepare_only)) || [[ -z $activate && $existing_station -eq 1 ]]; then
    echo "Prepared release: $release_id"
    if ((existing_station)); then
        echo 'Review the component deployment plan before choosing a recovery backup and activation route.'
        echo "sudo python3 Raspberry.Pi/deploy/deploy-components.py --revision $source_revision --release $release_id"
    else
        echo 'Verify a fresh recovery backup, then activate the prepared release.'
        echo "sudo bash Raspberry.Pi/deploy/install.sh --revision $source_revision --activate $release_id"
    fi
    exit 0
fi
select_raw_action() {
    raw_mode=$(python3 "$SCRIPT_DIR/raw_release.py" "$release" --root "$ROOT")
    case "$raw_mode" in
        handover|restart)
            if ((!allow_capture_gap)); then
                echo "Raw capture requires a $raw_mode. Review the recording gap and pass --allow-capture-gap with --activate to proceed." >&2
                exit 1
            fi ;;
        start|preserve) ;;
        *) echo "Unexpected raw capture action: $raw_mode" >&2; exit 1 ;;
    esac
}
select_raw_action
validate_candidate_settings() {
"$release/venv/bin/python" -I - "$release" <<'PY'
import hashlib
from pathlib import Path
import sys
from pendulum_pi.config import load_settings, validate
release = Path(sys.argv[1]); current = Path('/var/lib/pendulum/config.json')
actual = hashlib.sha256(current.read_bytes()).hexdigest() if current.exists() else 'absent'
if actual != (release / 'config-input.sha256').read_text():
    raise SystemExit('Configuration changed since preparation; prepare a new release before activating')
settings = validate(load_settings(release / 'config.json'))
print(*('enabled' if flag else 'disabled' for flag in
        (settings.motion_enabled, settings.sensors_enabled, settings.oled_enabled)))
PY
}
worker_states=$(validate_candidate_settings)
# A receipt certifies its recorded boundary, not all writes made since that time.
check_recovery_backup() {
    if ((skip_recovery_backup)); then
        echo 'Operator waived the fresh recovery backup for this activation; existing backup receipts are unchanged.' >&2
    else
        python3 "$SCRIPT_DIR/release_manifest.py" backup-check /var/lib/pendulum/backup-status.json
    fi
}
check_recovery_backup
for group in pendulum dialout i2c; do getent group "$group" >/dev/null || groupadd --system "$group"; done
id pendulum >/dev/null 2>&1 || useradd --system --gid pendulum --home-dir /var/lib/pendulum --no-create-home --shell /usr/sbin/nologin pendulum
usermod --append --groups dialout,i2c pendulum
install -d -m 0750 -o pendulum -g pendulum /var/lib/pendulum /var/lib/pendulum/data
runuser -u pendulum -- "$release/venv/bin/python" -I -c 'import pendulum_pi.web, pendulum_pi.service, pendulum_pi.raw_capture, pendulum_analysis.air_density, pendulum_analysis.operator_context'
rollback="$ROOT/rollback-$(date -u +%Y%m%dT%H%M%SZ)-$$"
install -d -m 0700 "$rollback" "$rollback/units"
if ((skip_recovery_backup)); then
    printf 'Operator waived recovery backup for revision %s at %s\n' "$source_revision" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$rollback/recovery-backup-waiver.txt"
fi
printf '%s\n' "$raw_mode" > "$rollback/raw-capture-action.txt"
if [[ $raw_mode == handover || $raw_mode == restart ]]; then
    printf 'Operator authorized raw capture %s for revision %s at %s\n' "$raw_mode" "$source_revision" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$rollback/capture-gap-waiver.txt"
fi
# Build the lifecycle list before recording rollback state. Neither the normal
# activation nor its error handler may stop, disable or start a protected unit.
pins="$rollback/recorder-pins"
install -d -m 0700 "$pins"
python3 "$SCRIPT_DIR/recorder_release.py" "$release" --stage "$pins" > "$rollback/recorder-actions.txt"
preserved=()
starting=()
while read -r name action; do
    case "$name" in
        sensors) approved=$allow_sensors_gap ;;
        motion) approved=$allow_motion_gap ;;
        *) echo "Unknown recorder: $name" >&2; exit 1 ;;
    esac
    case "$action" in
        preserve)
            unit="pendulum-$name.service"
            systemctl is-active --quiet "$unit"
            systemctl show "$unit" --property=InvocationID --value > "$pins/$name.invocation"
            grep -Eq '^[0-9a-f]{32}$' "$pins/$name.invocation"
            preserved+=("$name") ;;
        restart)
            if ((!approved)); then
                echo "Running $name recorder requires --allow-$name-gap. Review the plan before activating." >&2
                exit 1
            fi
            echo "Operator authorized $name restart for $source_revision" >> "$rollback/recorder-gap-waiver.txt" ;;
        start|disabled) starting+=("$name") ;;
        *) echo "Unknown recorder action: $action" >&2; exit 1 ;;
    esac
done < "$rollback/recorder-actions.txt"
[[ $(cut -d ' ' -f1 "$rollback/recorder-actions.txt" | xargs) == 'sensors motion' ]] || exit 1
managed_services=()
for service in "${SERVICES[@]}"; do
    if [[ " ${preserved[*]-} " != *" ${service#pendulum-} "* ]]; then managed_services+=("$service"); fi
done
SERVICES=("${managed_services[@]}")
MANAGED_UNITS=("${SERVICES[@]/%/.service}" "${RETIRED_UNITS[@]}" "${THINGSPEAK_UNITS[@]}")
for unit in "${MANAGED_UNITS[@]}"; do
    [[ ! -e /etc/systemd/system/$unit && ! -L /etc/systemd/system/$unit ]] || cp -a "/etc/systemd/system/$unit" "$rollback/units/"
    if systemctl is-active --quiet "$unit"; then
        active_units+=("$unit")
        if [[ $unit == pendulum-storage.service ]]; then storage_was_active=1; fi
    fi
    case "$(systemctl is-enabled "$unit" 2>/dev/null || true)" in
        enabled) enabled_units+=("$unit");;
        enabled-runtime) runtime_enabled_units+=("$unit");;
    esac
done
for item in "${RELEASE_RECORDS[@]}"; do
    [[ ! -e $ROOT/$item && ! -L $ROOT/$item ]] || cp -a "$ROOT/$item" "$rollback/"
done
if [[ $raw_mode == restart ]]; then
    cp -a "$ROOT/raw-venv" "$rollback/"
    cp -a "/etc/systemd/system/$RAW_UNIT" "$rollback/units/"
    if systemctl is-active --quiet "$RAW_UNIT"; then raw_was_active=1; fi
    raw_enabled_state=$(systemctl is-enabled "$RAW_UNIT" 2>/dev/null || true)
fi
for item in "${COMPONENT_OVERRIDES[@]}"; do
    label=${item#*:}
    override=/etc/systemd/system/pendulum-${item%:*}.service.d/90-pendulum-$label-release.conf
    [[ ! -e $override && ! -L $override ]] || cp -a -- "$override" "$rollback/$label-release.conf"
done
[[ ! -f /var/lib/pendulum/config.json ]] || cp -p /var/lib/pendulum/config.json "$rollback/config.json"
[[ ! -f /etc/tmpfiles.d/pendulum.conf ]] || cp -p /etc/tmpfiles.d/pendulum.conf "$rollback/pendulum.conf"
if [[ -L $ROOT/venv ]]; then old_venv_kind=symlink; old_venv=$(readlink "$ROOT/venv")
elif [[ -d $ROOT/venv ]]; then old_venv_kind=directory; old_venv="$rollback/venv-baseline"
elif [[ -e $ROOT/venv ]]; then echo 'Unexpected existing environment path.' >&2; exit 1; fi
printf '%s\n' "${active_units[@]}" > "$rollback/active-units.txt"
printf '%s\n' "${enabled_units[@]}" > "$rollback/enabled-units.txt"
printf '%s\n' "${runtime_enabled_units[@]}" > "$rollback/runtime-enabled-units.txt"
printf '%s\n' "$old_venv_kind" "$old_venv" > "$rollback/previous-environment.txt"
python3 -B "$SCRIPT_DIR/bus_guard.py" --before-activation
"$release/venv/bin/python" -I "$SCRIPT_DIR/drain-storage.py" /var/lib/pendulum/config.json
validate_candidate_settings >/dev/null
if ((!skip_recovery_backup)); then check_recovery_backup; fi
if [[ $raw_mode == preserve ]]; then
    raw_invocation=$(systemctl show "$RAW_UNIT" --property=InvocationID --value)
    systemctl is-active --quiet "$RAW_UNIT"
fi
if [[ $raw_mode == start ]]; then
    # A legacy worker could have started while storage drained.
    legacy_state=$(systemctl show pendulum-acquire.service --property=ActiveState --value)
    if [[ $legacy_state != inactive && $legacy_state != failed ]]; then
        echo 'Legacy capture started during preflight. Review the recording gap and retry with --allow-capture-gap.' >&2
        exit 1
    fi
fi
for name in ${starting[@]+"${starting[@]}"}; do
    status=$(systemctl show "pendulum-$name.service" --property=ActiveState --value)
    [[ $status == inactive || $status == failed ]] || { echo "$name started during preflight. Re-plan." >&2; exit 1; }
done
for name in ${preserved[@]+"${preserved[@]}"}; do
    [[ $(systemctl show "pendulum-$name.service" --property=InvocationID --value) == "$(cat "$pins/$name.invocation")" ]]
done
protected_recorders=(${preserved[@]+"${preserved[@]}"})
if [[ $raw_mode == preserve ]]; then protected_recorders+=(raw); fi
python3 -B "$SCRIPT_DIR/recording_guard.py" begin "$rollback/recorders.json" --preserved \
    ${protected_recorders[@]+"${protected_recorders[@]}"}
python3 -B "$SCRIPT_DIR/bus_guard.py" --before-activation
cutover=1
thingspeak_stop_for_upgrade
loaded_units=()
for unit in "${MANAGED_UNITS[@]}"; do
    [[ $unit != pendulum-storage.service ]] || continue
    [[ $(systemctl show "$unit" --property=LoadState --value) == not-found ]] || loaded_units+=("$unit")
done
if ((${#loaded_units[@]})); then systemctl stop "${loaded_units[@]}"; fi
# Remove superseded overrides and keep each unchanged recorder on its current release.
for item in "${COMPONENT_OVERRIDES[@]}"; do
    label=${item#*:}
    if [[ " ${preserved[*]-} " == *" $label "* ]]; then
        directory=/etc/systemd/system/pendulum-$label.service.d
        install -d -m 0755 "$directory"
        install -m 0644 "$pins/$label.conf" "$directory/90-pendulum-$label-release.conf"
        install -m 0644 "$pins/$label.json" "$ROOT/$label-activation.json"
        ln -sfn "$(readlink "$pins/$label.manifest")" "$ROOT/$label-installed-manifest.json"
        continue
    fi
    rm -f -- "/etc/systemd/system/pendulum-${item%:*}.service.d/90-pendulum-$label-release.conf" \
        "$ROOT/$label-activation.json" "$ROOT/$label-installed-manifest.json"
done
# Capture the final configuration after its web writer has stopped. Refuse a
# candidate prepared against different settings; rollback preserves the latest.
[[ ! -f /var/lib/pendulum/config.json ]] || cp -p /var/lib/pendulum/config.json "$rollback/config.json"
if [[ $(validate_candidate_settings) != "$worker_states" ]]; then
    echo 'Prepared peripheral settings changed during activation. Re-plan.' >&2
    exit 1
fi
read -r motion_state sensors_state oled_state <<< "$worker_states"
recovery_state=enabled
if [[ $motion_state == disabled && $sensors_state == disabled && $oled_state == disabled ]]; then
    recovery_state=disabled
fi
# No dependency installation or historical replay occurs inside this gap.
if [[ $old_venv_kind == directory ]]; then mv -- "$ROOT/venv" "$old_venv"; baseline_moved=1; fi
ln -s "$release/venv" "$ROOT/venv.next"
mv -Tf "$ROOT/venv.next" "$ROOT/venv"
venv_swapped=1
for item in source-revision.txt requirements-installed.txt; do ln -sfn "$release/$item" "$ROOT/$item"; done
ln -sfn "$release/manifest.json" "$ROOT/installed-manifest.json"
if [[ $raw_mode != preserve ]]; then
    raw_cutover=1
    if [[ $raw_mode == restart ]]; then systemctl stop "$RAW_UNIT"; fi
    ln -s "$release/venv" "$ROOT/raw-venv.next"
    mv -Tf "$ROOT/raw-venv.next" "$ROOT/raw-venv"
    install -m 0644 -o root -g root "$release/deployment/$RAW_UNIT" "/etc/systemd/system/$RAW_UNIT"
fi
install -m 0600 -o pendulum -g pendulum "$release/config.json" /var/lib/pendulum/config.json
install -m 0644 -o root -g root "$release/deployment/pendulum.conf" /etc/tmpfiles.d/pendulum.conf
systemd-tmpfiles --create /etc/tmpfiles.d/pendulum.conf
for service in "${SERVICES[@]}"; do install -m 0644 -o root -g root "$release/deployment/$service.service" "/etc/systemd/system/$service.service"; done
for unit in "${THINGSPEAK_UNITS[@]}"; do install -m 0644 -o root -g root "$release/deployment/$unit" "/etc/systemd/system/$unit"; done
systemctl disable "${RETIRED_UNITS[@]}" >/dev/null 2>&1 || true
for unit in "${RETIRED_UNITS[@]}"; do rm -f "/etc/systemd/system/$unit"; done
systemctl daemon-reload
if [[ $raw_mode != preserve ]]; then
    systemctl enable "$RAW_UNIT"
    systemctl start "$RAW_UNIT"
fi
start_services=()
for service in "${SERVICES[@]}"; do
    if [[ ($service == pendulum-i2c-recovery && $recovery_state == disabled) ||
          ($service == pendulum-motion && $motion_state == disabled) ||
          ($service == pendulum-sensors && $sensors_state == disabled) ||
          ($service == pendulum-oled && $oled_state == disabled) ]]; then
        systemctl disable "$service.service"
        if [[ $service == pendulum-i2c-recovery ]]; then systemctl disable --runtime "$service.service"; fi
    else
        start_services+=("$service")
    fi
done
systemctl enable "${start_services[@]}"
systemctl start "${start_services[@]}"
sleep 3
systemctl is-active --quiet "$RAW_UNIT"
if [[ $raw_mode == preserve && $(systemctl show "$RAW_UNIT" --property=InvocationID --value) != "$raw_invocation" ]]; then
    echo 'Raw capture restarted during activation. Inspect the recorded sequence and loss counters.' >&2
    exit 1
fi
for service in "${start_services[@]}"; do systemctl is-active --quiet "$service"; done
for name in ${preserved[@]+"${preserved[@]}"}; do
    unit="pendulum-$name.service"
    systemctl is-active --quiet "$unit"
    if [[ $(systemctl show "$unit" --property=InvocationID --value) != "$(cat "$pins/$name.invocation")" ]]; then
        echo "Protected $name recorder restarted during activation. Inspect recording continuity." >&2
        exit 1
    fi
    echo "Preserved running $name recorder."
done
python3 -B "$SCRIPT_DIR/recording_guard.py" end "$rollback/recorders.json"
if [[ $recovery_state == enabled ]]; then
    python3 -B "$SCRIPT_DIR/bus_guard.py"
else
    recovery_status=$(systemctl show pendulum-i2c-recovery.service --property=ActiveState --value)
    [[ $recovery_status == inactive || $recovery_status == failed ]] || {
        echo 'I2C recovery started with all peripheral workers disabled.' >&2; exit 1;
    }
fi
cutover=0
thingspeak_resume_after_upgrade
record_deployment activated
printf '%s\n' "Installed release: $release_id" \
    "Started station services (continuous motion logging: $motion_state)." \
    "Installed file/source/dependency record: $ROOT/installed-manifest.json" \
    "Raw capture release: $(readlink "$ROOT/raw-venv")" \
    "Preserved rollback baseline: $rollback" \
    'Verify fresh recording counters, environment samples and local dashboard separately.'
