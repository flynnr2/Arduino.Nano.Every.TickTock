#!/usr/bin/env bash
# In-place mutation cannot provide a consistent verified installation.
set -Eeuo pipefail
cat >&2 <<'EOF'
The dashboard-only in-place updater has been retired.
Pull the merged Git revision, prepare a clean release with install.sh --prepare-only,
verify a recovery backup, then activate that release with install.sh --activate.
No files or services have been changed by this command.
EOF
exit 2
