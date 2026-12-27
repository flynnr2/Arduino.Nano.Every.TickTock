#!/usr/bin/env bash
# Optional host diagnostics only; does not restart acquisition or reboot.
set -Eeuo pipefail
DIAGNOSTICS_SOURCE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
python3 - "$DIAGNOSTICS_SOURCE" <<'PY'
import ast, pathlib, sys
for name in ('diagnostics_deployment.py', 'recording_guard.py', 'reboot_health.py', 'diagnostics_clock.py', 'diagnostics_receiver.py', 'install-diagnostics-receiver.py', 'diagnostics_stress.py', 'diagnostics_network.py'):
    ast.parse((pathlib.Path(sys.argv[1]) / name).read_text())
PY
if [[ ${1:-} == --check ]]; then
    bash -n "$DIAGNOSTICS_SOURCE/install-diagnostics.sh"
    bash -n "$DIAGNOSTICS_SOURCE/guard-install.sh"
    echo 'Diagnostic installer inputs are valid; no changes made.'
    exit 0
fi
usage() {
    echo 'Usage: install-diagnostics.sh --revision MERGED_COMMIT [--plan | --activate --expect-plan ID | --setup-host]' >&2
    exit 2
}
[[ $# -ge 2 && $1 == --revision && -n $2 ]] || usage
REVISION=$2
shift 2
mode=${1:---plan}
case "$mode" in
    --plan|--setup-host) [[ $# -le 1 ]] || usage ;;
    --activate) [[ $# == 3 && $2 == --expect-plan && $3 =~ ^[a-f0-9]{64}$ ]] || usage ;;
    *) usage ;;
esac
[[ $EUID == 0 && $(uname -s) == Linux ]] || { echo 'Run with sudo on the Pi.' >&2; exit 1; }
if [[ $mode != --setup-host ]]; then
    exec python3 -B "$DIAGNOSTICS_SOURCE/diagnostics_deployment.py" "$REVISION" "$@"
fi
REPOSITORY=$(git -C "$DIAGNOSTICS_SOURCE" rev-parse --show-toplevel)
COMMIT=$(git -C "$REPOSITORY" rev-parse --verify --end-of-options "${REVISION}^{commit}")
[[ $(git -C "$REPOSITORY" rev-parse HEAD) == "$COMMIT" ]] || { echo 'Checkout differs from selected revision.' >&2; exit 1; }
[[ -z $(git -C "$REPOSITORY" status --porcelain) ]] || { echo 'Diagnostics installation requires a clean committed checkout.' >&2; exit 1; }
git -C "$REPOSITORY" merge-base --is-ancestor "$COMMIT" refs/remotes/origin/main || { echo 'Selected revision must have been merged into origin/main before installation.' >&2; exit 1; }
# Explicit host commissioning is the only mode that can modify persistent
# logging, boot configuration, enablement or the clock-floor schedule.
grep -q 'Raspberry Pi Zero 2 W' /proc/device-tree/model || { echo 'This crash-buffer configuration is for Raspberry Pi Zero 2 W only.' >&2; exit 1; }
BOOT_CONFIG=/boot/firmware/config.txt
[[ -f $BOOT_CONFIG && -f /boot/firmware/overlays/ramoops.dtbo ]] || { echo 'Pi boot configuration or ramoops overlay missing.' >&2; exit 1; }
# Refuse ambiguous existing crash-capture settings rather than overwrite them.
python3 - "$BOOT_CONFIG" <<'PY'
import pathlib, re, sys
text = pathlib.Path(sys.argv[1]).read_text()
expected = 'dtoverlay=ramoops,total-size=0x20000,record-size=0x8000,console-size=0x10000'
active = re.findall(r'^\s*(dtoverlay\s*=\s*ramoops[^\n]*)', text, re.M)
if active and active != [expected]:
    raise SystemExit('Existing ramoops configuration differs; review it before installation.')
PY
source "$DIAGNOSTICS_SOURCE/guard-install.sh"
guard_install_begin "$DIAGNOSTICS_SOURCE"
# Keep a reviewable rollback copy of diagnostics and prove capture invocation stays unchanged.
BEFORE=$(systemctl show pendulum-acquire.service -p InvocationID -p ExecMainPID)
ROLLBACK=/var/lib/pendulum-diagnostics/rollback
install -d -m 0755 /usr/local/lib/pendulum-diagnostics /etc/systemd/journald.conf.d /var/lib/pendulum-diagnostics
install -d -m 0700 "$ROLLBACK"
ROLLBACK=$(mktemp -d "$ROLLBACK/setup.XXXXXXXX")
for previous in /usr/local/lib/pendulum-diagnostics/{reboot_health,diagnostics_clock,diagnostics_network,diagnostics_stress}.py \
    /etc/systemd/system/pendulum-{health.service,clock-save.service,clock-save.timer} \
    /etc/systemd/journald.conf.d/90-pendulum-diagnostics.conf /var/lib/pendulum-diagnostics/installed.json "$BOOT_CONFIG"; do
    [[ ! -L $previous ]] || { echo "Refusing redirected host path: $previous" >&2; exit 1; }
    if [[ -f $previous ]]; then cp -p "$previous" "$ROLLBACK/$(basename "$previous")"; fi
done
echo "Saved diagnostics setup baseline under $ROLLBACK"
# Preserve existing timesync owner and mode; chrony remains the sole synchronizer.
if [[ ! -d /var/lib/systemd/timesync ]]; then install -d -m 0755 /var/lib/systemd/timesync; fi
install -m 0644 "$DIAGNOSTICS_SOURCE/reboot_health.py" /usr/local/lib/pendulum-diagnostics/reboot_health.py
install -m 0644 "$DIAGNOSTICS_SOURCE/diagnostics_stress.py" /usr/local/lib/pendulum-diagnostics/diagnostics_stress.py
install -m 0644 "$DIAGNOSTICS_SOURCE/diagnostics_network.py" /usr/local/lib/pendulum-diagnostics/diagnostics_network.py
install -m 0644 "$DIAGNOSTICS_SOURCE/diagnostics_clock.py" /usr/local/lib/pendulum-diagnostics/diagnostics_clock.py
install -m 0644 "$DIAGNOSTICS_SOURCE/pendulum-clock-save.service" /etc/systemd/system/pendulum-clock-save.service
install -m 0644 "$DIAGNOSTICS_SOURCE/pendulum-clock-save.timer" /etc/systemd/system/pendulum-clock-save.timer
install -m 0644 "$DIAGNOSTICS_SOURCE/pendulum-health.service" /etc/systemd/system/pendulum-health.service
install -m 0644 "$DIAGNOSTICS_SOURCE/90-pendulum-diagnostics.conf" /etc/systemd/journald.conf.d/90-pendulum-diagnostics.conf
systemd-analyze verify /etc/systemd/system/pendulum-health.service /etc/systemd/system/pendulum-clock-save.service /etc/systemd/system/pendulum-clock-save.timer
python3 - "$BOOT_CONFIG" <<'PY'
import os, pathlib, shutil, sys
path = pathlib.Path(sys.argv[1])
text = path.read_text()
line = 'dtoverlay=ramoops,total-size=0x20000,record-size=0x8000,console-size=0x10000'
if line not in text.splitlines():
    backup = path.with_name('config.txt.before-pendulum-diagnostics')
    if not backup.exists():
        shutil.copy2(path, backup)
    with path.open('a') as stream:
        stream.write('\n[all]\n# Preserve kernel crash and console evidence across warm resets.\n' + line + '\n')
        stream.flush()
        os.fsync(stream.fileno())
PY
systemctl daemon-reload
systemctl restart systemd-journald
journalctl --flush
journalctl --sync
systemctl enable pendulum-health.service
systemctl restart pendulum-health.service
systemctl enable --now pendulum-clock-save.timer
systemctl start pendulum-clock-save.service
sleep 2
systemctl is-active pendulum-health.service
test -s /var/log/pendulum-health/last-state.json
test -n "$(find /var/log/journal -name '*.journal' -print -quit)"
AFTER=$(systemctl show pendulum-acquire.service -p InvocationID -p ExecMainPID)
[[ $BEFORE == "$AFTER" ]] || { echo 'Acquisition invocation changed during installation; investigate before continuing.' >&2; exit 1; }
python3 - "$COMMIT" "$DIAGNOSTICS_SOURCE" <<'PY'
from datetime import datetime, timezone
import hashlib, json, pathlib, sys
files = {
 'reboot_health.py': '/usr/local/lib/pendulum-diagnostics/reboot_health.py',
 'diagnostics_stress.py': '/usr/local/lib/pendulum-diagnostics/diagnostics_stress.py',
 'diagnostics_network.py': '/usr/local/lib/pendulum-diagnostics/diagnostics_network.py',
 'diagnostics_clock.py': '/usr/local/lib/pendulum-diagnostics/diagnostics_clock.py',
 'pendulum-health.service': '/etc/systemd/system/pendulum-health.service',
 'pendulum-clock-save.service': '/etc/systemd/system/pendulum-clock-save.service',
 'pendulum-clock-save.timer': '/etc/systemd/system/pendulum-clock-save.timer',
 '90-pendulum-diagnostics.conf': '/etc/systemd/journald.conf.d/90-pendulum-diagnostics.conf',
}
hashes = {}
for name, installed in files.items():
    source = (pathlib.Path(sys.argv[2]) / name).read_bytes()
    actual = pathlib.Path(installed).read_bytes()
    if actual != source:
        raise SystemExit('Installed diagnostics bytes differ: ' + name)
    hashes[installed] = hashlib.sha256(actual).hexdigest()
record = dict(revision=sys.argv[1], installed_utc=datetime.now(timezone.utc).isoformat(), files=hashes)
pathlib.Path('/var/lib/pendulum-diagnostics/installed.json').write_text(json.dumps(record, indent=2) + '\n')
print('Verified installed diagnostic source and unit hashes for ' + sys.argv[1])
PY
echo 'Persistent journal, independent flight recorder and clock-floor timer are active.'
echo 'Crash buffer is configured; preservation across reset requires separate verification.'
echo 'No acquisition services were restarted and no reboot was requested.'
