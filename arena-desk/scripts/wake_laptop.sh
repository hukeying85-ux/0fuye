#!/usr/bin/env bash
# Linux / WSL / macOS side of wake_laptop.ps1.
#
# A non-Windows machine can only ever be a *client* of the 0fuye mailbox loop:
# the poll worker is a PowerShell script. So "wake" here means:
#
#   --status   read-only: is github reachable, which branch are we on,
#              can tools/desk.py see the desk?
#   --wake     fetch + reset the clone to the pinned branch, then doctor
#
# It never touches a scheduled task, never deletes anything, and stops before
# a hard reset if the work tree is dirty (unless --force).
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BRANCH="${BRANCH:-arena/4dd6f102-0fuye}"
MODE="status"
FORCE=0
for arg in "$@"; do
  case "$arg" in
    --status) MODE="status" ;;
    --wake) MODE="wake" ;;
    --force) FORCE=1 ;;
    --branch) shift ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
  esac
done
say() { printf '[%s] %-5s %s\n' "$(date +%H:%M:%S)" "$1" "$2"; }

say INFO "repo $ROOT"
if command -v git >/dev/null 2>&1; then
  say OK "git $(git -C "$ROOT" rev-parse --abbrev-ref HEAD) @ $(git -C "$ROOT" rev-parse --short HEAD)"
else
  say FAIL "git missing"; exit 1
fi

if curl -fsS --max-time 8 -o /dev/null https://github.com/ 2>/dev/null; then
  say OK "github.com reachable"
else
  say FAIL "github.com NOT reachable (VPN / proxy / DNS)"
fi

if [ "$MODE" = "wake" ]; then
  dirty="$(git -C "$ROOT" status --porcelain)"
  if [ -n "$dirty" ] && [ "$FORCE" != "1" ]; then
    say WARN "work tree is dirty - not resetting (re-run with --force to stash first)"
  else
    if [ -n "$dirty" ]; then
      git -C "$ROOT" stash push -u -m "wake_laptop.sh $(date +%s)" >/dev/null 2>&1 \
        && say WARN "stashed local changes"
    fi
    if git -C "$ROOT" fetch --quiet origin "+${BRANCH}:refs/remotes/origin/${BRANCH}"; then
      say OK "fetched $BRANCH"
    else
      say FAIL "git fetch failed"
    fi
    if git -C "$ROOT" checkout --force -B "$BRANCH" "origin/$BRANCH" >/dev/null 2>&1; then
      say OK "clone reset to $BRANCH"
    else
      say FAIL "git checkout failed"
    fi
  fi
  # Keep the machine available on AC while it is a dispatch client.
  if command -v systemd-inhibit >/dev/null 2>&1 && [ -d /sys/power ]; then
    say INFO "hint: sudo systemctl mask sleep.target suspend.target to stop sleeping"
  fi
fi

if [ -f "$ROOT/tools/desk.py" ]; then
  out="$(cd "$ROOT" && python3 tools/desk.py doctor 2>&1)"
  if printf '%s' "$out" | grep -q '"alive": true'; then
    say OK "desk ALIVE"
  else
    say WARN "desk reports alive:false (queued jobs wait; see docs/DESK-WAKE-zh.md)"
  fi
  printf '%s' "$out" | python3 -c '
import json, sys
text = sys.stdin.read()
try:
    d = json.loads(text[text.index("{"):])
except Exception:
    sys.exit(0)
print("[%s] INFO  desk=%s branch=%s heartbeat=%sm worker=%sm" % (
    __import__("time").strftime("%H:%M:%S"), d.get("desk"), d.get("desk_branch"),
    d.get("heartbeat_age_minutes"), d.get("worker_report_age_minutes")))
' 2>/dev/null
else
  say FAIL "tools/desk.py missing - is this a 0fuye clone?"
fi
