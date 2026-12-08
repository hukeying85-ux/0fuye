#!/usr/bin/env bash
# Tailscale doorbell for Muse / the desktop, from Linux, WSL or Termux.
#
# The queue is the git mailbox. This script only makes the other side look
# sooner, and it carries one word ("pull") - never a task, a path or a receipt.
# Rules: muse-relay/RELAY.md sections 6, 7, 10 (in the user's Drive).
#
#   ./muse_bridge.sh status                 who is in the tailnet
#   ./muse_bridge.sh poke muse               ping + optional HTTP poke
#   ./muse_bridge.sh poke desk --dispatch    same, and queue one real ping job
#   ./muse_bridge.sh heal                    restart tailscaled if down (needs root)
#
# Env: MUSE_HOST, DESK_HOST, MUSE_POKE_URL, MUSE_POKE_TOKEN (never written to disk)
set -uo pipefail

ACTION="${1:-status}"
shift || true
TARGET=""
DISPATCH=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dispatch) DISPATCH=1 ;;
    --target) shift; TARGET="${1:-}" ;;
    *) [ -z "$TARGET" ] && TARGET="$1" ;;
  esac
  shift
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
say() { printf '[%s] %-5s %s\n' "$(date +%H:%M:%S)" "$1" "$2"; }

need_tailscale() {
  if ! command -v tailscale >/dev/null 2>&1; then
    say FAIL "tailscale CLI not on PATH (git mailbox still works without it)"
    return 1
  fi
  return 0
}

list_nodes() {
  need_tailscale || return 1
  if command -v python3 >/dev/null 2>&1; then
    tailscale status --json | python3 -c '
import json, sys
d = json.load(sys.stdin)
print("tailnet %s backend=%s" % (d.get("MagicDNSSuffix", ""), d.get("BackendState", "")))
self_node = d.get("Self") or {}
rows = [("self:" + str(self_node.get("HostName", "?")),
         (self_node.get("TailscaleIPs") or ["?"])[0], True, self_node.get("OS", ""))]
for peer in (d.get("Peer") or {}).values():
    rows.append((peer.get("HostName", "?"), (peer.get("TailscaleIPs") or ["?"])[0],
                 bool(peer.get("Online")), peer.get("OS", "")))
for name, ip, online, os_name in rows:
    print("  %-34s %-16s %-8s %s" % (name, ip, "online" if online else "OFFLINE", os_name))
if len(rows) <= 1:
    print("  ! only this node is visible - the other side is signed out or off")
'
  else
    tailscale status
  fi
}

resolve_target() {
  local want="$1"
  case "$want" in
    muse) want="${MUSE_HOST:-}" ;;
    desk) want="${DESK_HOST:-DESKTOP-IEUDGS5}" ;;
  esac
  [ -z "$want" ] && { echo ""; return; }
  tailscale status --json | python3 -c '
import json, sys, re
want = sys.argv[1].lower()
d = json.load(sys.stdin)
cands = []
self_node = d.get("Self") or {}
if self_node.get("HostName"):
    cands.append((self_node.get("HostName"), (self_node.get("TailscaleIPs") or [""])[0], True))
for peer in (d.get("Peer") or {}).values():
    cands.append((peer.get("HostName", ""), (peer.get("TailscaleIPs") or [""])[0],
                  bool(peer.get("Online"))))
for name, ip, online in cands:
    if want in (name or "").lower() or (ip or "").startswith(want):
        print("%s\t%s\t%s" % (name, ip, "1" if online else "0"))
        break
' "$want"
}

poke() {
  if [ -z "$TARGET" ]; then say FAIL "poke needs a target (muse / desk / a name)"; return 1; fi
  need_tailscale || return 1
  local line name ip online
  line="$(resolve_target "$TARGET")"
  if [ -z "$line" ]; then say FAIL "target not in the tailnet: $TARGET"; return 1; fi
  name="$(printf '%s' "$line" | cut -f1)"
  ip="$(printf '%s' "$line" | cut -f2)"
  online="$(printf '%s' "$line" | cut -f3)"
  if [ "$online" != "1" ]; then
    say WARN "$name is OFFLINE - a poke cannot wake a signed-out node"
    return 0
  fi
  say INFO "poking $name ($ip)"
  if tailscale ping -c 3 --timeout 3s "$ip" >/dev/null 2>&1; then
    say OK "tailscale ping ok"
  else
    say WARN "tailscale ping slow/failed (DERP relay?) - correctness unaffected"
  fi
  if [ -n "${MUSE_POKE_URL:-}" ]; then
    local body headers=(-H 'content-type: application/json')
    [ -n "${MUSE_POKE_TOKEN:-}" ] && headers+=(-H "x-poke-token: ${MUSE_POKE_TOKEN}")
    body=$(printf '{"from":"%s","to":"%s","event":"pull","at":"%s"}' \
      "$(hostname)" "$name" "$(date -u +%Y-%m-%dT%H:%M:%SZ)")
    if curl -fsS --max-time 12 "${headers[@]}" -d "$body" "$MUSE_POKE_URL" >/dev/null; then
      say OK "poke delivered"
    else
      say WARN "poke POST failed (endpoint down or token wrong)"
    fi
  else
    say WARN "MUSE_POKE_URL unset - skipped the HTTP poke"
  fi
  if [ "$DISPATCH" = "1" ] && [ -f "$ROOT/tools/desk.py" ]; then
    say INFO "queuing one real ping job"
    ( cd "$ROOT" && python3 tools/desk.py run ping --timeout 120 --no-wait \
        --note "muse_bridge poke from $(hostname)" ) || true
  fi
}

heal() {
  need_tailscale || return 1
  if tailscale status >/dev/null 2>&1; then say OK "tailscale is up"; return 0; fi
  say WARN "tailscale is down - trying to restart it"
  if command -v systemctl >/dev/null 2>&1; then
    sudo systemctl restart tailscaled && say OK "restarted tailscaled" && return 0
  fi
  say FAIL "could not restart tailscaled (needs root / different init system)"
}

case "$ACTION" in
  status|list) list_nodes ;;
  poke)        poke ;;
  heal)        heal ;;
  *) echo "usage: $0 {status|poke|heal} [target] [--dispatch]" >&2; exit 2 ;;
esac
