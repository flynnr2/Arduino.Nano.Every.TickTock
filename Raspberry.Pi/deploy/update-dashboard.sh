#!/usr/bin/env bash
# In-place mutation cannot provide a consistent verified installation.
set -Eeuo pipefail
cat >&2 <<'EOF'
The dashboard-only in-place updater has been retired.
Pull the merged Git revision, prepare a clean release with install.sh --prepare-only,
then review the restart scope and backup requirements with deploy-components.py --plan.
No files or services have been changed by this command.
EOF
exit 2
