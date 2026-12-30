#!/usr/bin/env bash
# Connect to each VM in the local, git-ignored ansible/spapi_vm_ips.tsv as user Admin.
# Download spapi_vm_ips.tsv from the private Google Drive ops folder first.
# Usage:
#   ./ansible/connect_vms.sh                 # open a remote shell on each VM
#   ./ansible/connect_vms.sh 'hostname'      # run a command on each VM
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TSV="${TSV:-${SCRIPT_DIR}/spapi_vm_ips.tsv}"
SSH_USER="${SSH_USER:-Admin}"

if [[ ! -f "$TSV" ]]; then
  echo "Missing inventory: $TSV" >&2
  exit 1
fi

# Read the list on fd 3: ssh inherits stdin, so a list piped into the loop would
# be swallowed by the first ssh (or fed to its remote shell as commands).
failed=0
while IFS=$'\t' read -r _region ip _rest <&3; do
  [[ -z "${ip//[[:space:]]/}" ]] && continue

  echo "==> ${SSH_USER}@${ip}"
  if ! ssh -o ConnectTimeout=10 "${SSH_USER}@${ip}" "$@"; then
    echo "FAILED: ${ip}" >&2
    failed=1
  fi
done 3< <(tail -n +2 "$TSV")

exit "$failed"
