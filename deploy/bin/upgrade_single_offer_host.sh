#!/usr/bin/env bash
# Upgrade one VM to origin/main and subscribe its offer worker to
# SpapiSingleItemOfferUpdate_{MP} (docs/PLAN_SINGLE_ITEM_OFFER_QUEUES.md).
#
# Run from the repo root on the operator machine, not on the VM:
#   deploy/bin/upgrade_single_offer_host.sh <vm-ip>
#
# Why it is driven from here over ssh: the config editor
# (add_single_offer_queues.py) is streamed over ssh stdin, so nothing is left
# in the VM's /tmp and local shell quoting cannot mangle it; and the two
# confirmation prompts need this terminal.
#
# Every "must be" check aborts instead of only printing, because set -e does
# not fail on a command that succeeds with unexpected output (a dirty tree, a
# feature branch). A worker whose last offer success is old was already hung
# before this run; its restart may end in SIGKILL after the 90s stop timeout,
# which is expected and not an upgrade failure.
set -euo pipefail

IP="${1:?usage: $0 <vm-ip>}"
SSH_USER="${SSH_USER:-Admin}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/google_compute_engine}"
REPO=/home/Admin/em-spapi-celery
UV=/home/Admin/.local/bin/uv
CONF=/etc/conf.d/em_celery
EDITOR_PY="$(cd "$(dirname "$0")" && pwd)/add_single_offer_queues.py"

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR -i "$SSH_KEY")
# -n keeps ssh off our stdin, so it cannot swallow answers to confirm prompts.
r() { ssh -n "${SSH_OPTS[@]}" "$SSH_USER@$IP" "$@"; }
# Only for streaming the config editor over stdin.
r_stdin() { ssh "${SSH_OPTS[@]}" "$SSH_USER@$IP" "$@"; }
g() { r "sudo -n -u Admin git -C $REPO $*"; }
die() { echo "ABORT: $*" >&2; exit 1; }
step() { printf '\n==== %s\n' "$*"; }
confirm() { read -r -p "$1 [y/N] " a; [[ "$a" == y || "$a" == Y ]] || die "stopped by operator"; }

[[ -f "$EDITOR_PY" ]] || die "missing $EDITOR_PY"

step "0) Pre-check $IP"
r 'sudo -n true' || die "sudo -n failed (password required?)"
echo "host: $(r hostname)"
branch=$(g symbolic-ref --short HEAD) || die "detached HEAD"
[[ "$branch" == main ]] || die "on branch '$branch', not main; switch with: git fetch origin main:main && git checkout main"
[[ -z "$(g status --porcelain)" ]] || die "working tree is dirty"
old_sha=$(g rev-parse --short HEAD)
perm_before=$(r "sudo -n stat -c '%U:%G %a' $CONF")
offer_before=$(r 'systemctl is-active em-spapi-celery-offer-worker' || true)
catalog_before=$(r 'systemctl is-active em-spapi-celery-catalog-worker' || true)
[[ "$offer_before" == active ]] || die "offer worker is '$offer_before', not active"
last_ok=$(r "sudo -n journalctl -u em-spapi-celery-offer-worker --no-pager -o short-iso -r | grep -m1 'succeeded in' | cut -c1-19" || true)
echo "HEAD=$old_sha  conf=$perm_before  offer=$offer_before  catalog=$catalog_before"
echo "last offer success: ${last_ok:-NONE IN JOURNAL}   (old => worker already hung; restart may SIGKILL after 90s)"

step "1) Review: incoming commits and config dry-run"
g fetch -q origin
g log --oneline HEAD..origin/main || true
r_stdin 'sudo -n python3 - ' < "$EDITOR_PY" || die "config dry-run aborted"
confirm "Proceed with pull, uv sync, config change and restart?"

step "2) Backup config, pull, sync"
r "sudo -n cp -a $CONF $CONF.bak.\$(date +%Y%m%d%H%M%S) && ls -1 $CONF.bak.* | sort | tail -1"
g pull --ff-only -q origin main
new_sha=$(g rev-parse --short HEAD)
[[ "$new_sha" == "$(g rev-parse --short origin/main)" ]] || die "HEAD $new_sha != origin/main"
r "sudo -n -u Admin bash -c 'cd $REPO && $UV sync --no-dev --locked -q'" || die "uv sync failed; code is at $new_sha (old $old_sha)"
r "sudo -n -u Admin bash -c 'cd $REPO && .venv/bin/python -c \"import em_celery.worker\" 2>/dev/null && test -x .venv/bin/spapi_fetch_item_offers'" \
  || die "import or entrypoint check failed"
[[ -z "$(g status --porcelain)" ]] || die "tree dirty after sync (uv.lock rewritten?)"
echo "code: $old_sha -> $new_sha, import ok, entrypoint ok"

step "3) Apply config change"
r_stdin 'sudo -n python3 - --apply' < "$EDITOR_PY" || die "config apply aborted"
perm_after=$(r "sudo -n stat -c '%U:%G %a' $CONF")
[[ "$perm_after" == "$perm_before" ]] || die "config perms changed: $perm_before -> $perm_after"
r "sudo -n -u Admin test -r $CONF" || die "Admin cannot read $CONF"

step "4) Restart"
confirm "Restart offer worker and try-restart catalog on $IP?"
t0=$(r 'date -u "+%F %T"')
r 'sudo -n systemctl restart em-spapi-celery-offer-worker' || true
r 'sudo -n systemctl try-restart em-spapi-celery-catalog-worker' || true

step "5) Verify (waits 30s for startup logs)"
sleep 30
offer_after=$(r 'systemctl is-active em-spapi-celery-offer-worker' || true)
catalog_after=$(r 'systemctl is-active em-spapi-celery-catalog-worker' || true)
echo "offer: $offer_after   catalog: $catalog_before -> $catalog_after"
[[ "$offer_after" == active ]] || die "offer worker not active"
[[ "$catalog_after" == "$catalog_before" ]] || die "catalog state changed"
q=$(r 'pid=$(systemctl show -p MainPID --value em-spapi-celery-offer-worker); ps -o args= -p $pid | grep -o -- "-Q [^ ]*" | cut -c4-')
echo "offer -Q: $q"
conf_q=$(r "sudo -n grep '^CELERY_OFFER_QUEUES=' $CONF | cut -d= -f2")
for want in ${conf_q//,/ }; do [[ ",$q," == *",$want,"* ]] || die "running worker is not subscribed to $want"; done
start=$(r 'date -u -d "$(systemctl show -p ActiveEnterTimestamp --value em-spapi-celery-offer-worker)" "+%F %T"')
echo "stop phase: $(r "sudo -n journalctl -u em-spapi-celery-offer-worker --no-pager -o cat --since '$t0' --until '$start' | grep -oE 'Warm shutdown|timed out. Killing|WorkerLostError' | sort -u | tr '\n' ' '")"
r "sudo -n journalctl -u em-spapi-celery-offer-worker --no-pager -o cat --since '$start' | grep -cE ' ready\.\$'" >/dev/null \
  || die "offer worker did not log ready"
errs=$(r "sudo -n journalctl -u em-spapi-celery-offer-worker -u em-spapi-celery-catalog-worker --no-pager -o short-iso --since '$start' | grep -iE 'error|exception|traceback|critical|unregistered' | grep -v ElasticsearchWarning" || true)
if [[ -n "$errs" ]]; then echo "errors since restart:"; echo "$errs" | tail -10; die "errors after restart, inspect before continuing"; fi
echo "OK: $IP upgraded $old_sha -> $new_sha, single queues subscribed, no errors since $start UTC"
