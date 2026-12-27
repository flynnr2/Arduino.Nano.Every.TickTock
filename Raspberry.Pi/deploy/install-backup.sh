#!/usr/bin/env bash
# Install fixed root-owned backup commands from a clean merged Git checkout.
set -Eeuo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if [[ ${1:-} == --check ]]; then
    bash -n "$0"
    python3 - "$HERE" <<'PY'
import ast,pathlib,sys
for name in ('backup_snapshot.py','backup_receipt.py','backup_client.py','component_backup.py','gold_backup_stream.py','gold_backup_client.py'):
    ast.parse((pathlib.Path(sys.argv[1])/name).read_text())
ast.parse((pathlib.Path(sys.argv[1]).parents[1]/'scripts/components.py').read_text())
ast.parse((pathlib.Path(sys.argv[1]).parent/'pendulum_pi/gold_inventory.py').read_text())
print('Backup helper syntax checked; no changes made.')
PY
    exit 0
fi
[[ $# == 2 && $1 == --operator && $2 =~ ^[a-z_][a-z0-9_-]*$ ]] || { echo 'Usage: sudo bash install-backup.sh --operator SSH_ACCOUNT' >&2; exit 2; }
[[ $EUID == 0 && $(uname -s) == Linux ]] || { echo 'Run on the Pi as administrator.' >&2; exit 1; }
operator=$2
id "$operator" >/dev/null
command -v visudo >/dev/null
[[ -x /usr/bin/ionice ]] || { echo 'Install util-linux for low-priority backup I/O.' >&2; exit 1; }
revision=$(python3 "$HERE/source_revision.py" "$HERE/../..")
[[ $revision =~ ^[a-f0-9]{40}$ ]] || { echo 'A clean committed Git checkout is required.' >&2; exit 1; }
source "$HERE/guard-install.sh"
guard_install_begin "$HERE"
install -d -o root -g root -m 0755 /usr/local/lib/pendulum-backup
install -o root -g root -m 0644 "$HERE/backup_snapshot.py" /usr/local/lib/pendulum-backup/snapshot.py
install -o root -g root -m 0644 "$HERE/backup_receipt.py" /usr/local/lib/pendulum-backup/receipt.py
install -o root -g root -m 0644 "$HERE/backup_snapshot.py" /usr/local/lib/pendulum-backup/backup_snapshot.py
install -o root -g root -m 0644 "$HERE/component_backup.py" /usr/local/lib/pendulum-backup/component_backup.py
install -o root -g root -m 0644 "$HERE/../pendulum_pi/gold_inventory.py" /usr/local/lib/pendulum-backup/gold_inventory.py
install -o root -g root -m 0644 "$HERE/gold_backup_stream.py" /usr/local/lib/pendulum-backup/gold_backup_stream.py
install -o root -g root -m 0644 "$HERE/../../scripts/components.py" /usr/local/lib/pendulum-backup/components.py
for pair in stream:snapshot receipt:receipt; do
    name=${pair%%:*}; module=${pair##*:}
    wrapper=$(mktemp)
    printf '#!/bin/sh\nexec /usr/bin/python3 -I /usr/local/lib/pendulum-backup/%s.py "$@"\n' "$module" > "$wrapper"
    install -o root -g root -m 0755 "$wrapper" "/usr/local/sbin/pendulum-backup-$name"
    rm -- "$wrapper"
done
for mode in stream receipt; do
    wrapper=$(mktemp)
    printf '#!/bin/sh\n[ "$#" -eq 0 ] || exit 2\nexec /usr/bin/python3 -I /usr/local/lib/pendulum-backup/component_backup.py %s\n' "$mode" > "$wrapper"
    install -o root -g root -m 0755 "$wrapper" "/usr/local/sbin/pendulum-component-backup-$mode"
    rm -- "$wrapper"
done
rule=$(mktemp)
wrapper=$(mktemp)
trap 'status=$?; rm -f -- "$rule" "$wrapper"; guard_install_end "$status"' EXIT
printf '#!/bin/sh\nexec /usr/bin/ionice -c3 /usr/bin/nice -n 10 /opt/pendulum/venv/bin/python -I /usr/local/lib/pendulum-backup/gold_backup_stream.py "$@"\n' > "$wrapper"
install -o root -g root -m 0755 "$wrapper" /usr/local/sbin/pendulum-gold-backup
printf '%s ALL=(root) NOPASSWD: /usr/local/sbin/pendulum-backup-stream "", /usr/local/sbin/pendulum-backup-receipt "", /usr/local/sbin/pendulum-component-backup-stream "", /usr/local/sbin/pendulum-component-backup-receipt ""\n%s ALL=(pendulum) NOPASSWD: /usr/local/sbin/pendulum-gold-backup ""\n' "$operator" "$operator" > "$rule"
chmod 0440 "$rule"
visudo -cf "$rule"
install -o root -g root -m 0440 "$rule" /etc/sudoers.d/pendulum-backup
printf '%s\n' "$revision" > /usr/local/lib/pendulum-backup/source-revision.txt
echo 'Fixed backup and receipt commands installed. Capture services and recordings unchanged.'
