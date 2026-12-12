"""Off-machine watchdog for the desktop hub: notice a silent desk, heal it, tell the phone.

Why this exists
---------------
Everything else in this repository assumes the desk is reachable.  On
2026-12-03 it was not: the last worker report was 15:20 (Beijing), the heartbeat
was 179 minutes old, and six queued jobs - two 4K wallpapers, a ``deskfix``, a
``ping`` - had no receipts.  Nothing noticed, nothing healed, and the only actor
that could act was somebody reading ``git log``.

A desk that is asleep, powered off, or wedged inside a hung job **cannot heal
itself**; and a desk whose *mailbox worker* is the broken part cannot even read
the job that would fix it.  So the watchdog lives outside the machine and uses
the two channels that do not depend on the broken part:

===========  =================================================  ==============
channel      what it is                                        who can use it
===========  =================================================  ==============
mailbox      ``inbox/<id>.json`` on an ``arena/*-jobs`` ref     any session
branch file  ``results/status/desk_heal_request.json`` on the   only the repo
             desk branch (``cgmd.desk.heal.v1``), read by the   token, i.e.
             *poll loop* before it calls the mailbox worker     GitHub Actions
===========  =================================================  ==============

The branch file is the important one: ``Invoke-CgmdPoll.ps1`` honours it *before*
it calls the mailbox worker, so a desk whose worker is dead still heals.

What it does, in order
----------------------
1. ``check`` - read the stamps the desk publishes (heartbeat, worker report, and
   the newest commit the desk itself made), decide ``alive | stale | down |
   unknown``, and list the jobs that were queued and never answered.  Read-only.
2. ``heal``  - queue a ``deskfix`` job on the caller's own jobs ref (channel 1),
   drop a heal request on the desk branch (channel 2, skipped when the token
   cannot write there or one is still pending), escalate to the phone over ntfy
   once the desk has been silent long enough, and record everything in
   ``hub/watchdog``.
3. ``show``  - read the last recorded report back.

Liveness is judged on *events*, not on a stopwatch.  An idle desk publishes a
heartbeat at most once an hour and a worker report only when its state changes,
so "nothing new in the last ten minutes" is normal.  Two traps are avoided:

* the branch tip moves whenever **anybody** pushes - including this watchdog and
  the zero-touch deploy - so a fresh tip is not evidence of a live desk.  Only a
  commit the desk itself made (its messages end with ``[desktop hub]``) counts;
* a deployment overwrites ``hub_heartbeat.json`` with the copy the branch
  carried, so a stale heartbeat alone is not evidence of a dead desk either.

Exit codes (``check``)
----------------------
======  ========
0       alive - the desk published recently, nothing to do
10      stale - past one heartbeat cadence; heal, escalate later
11      down - past the escalation threshold; heal and notify the phone
12      unknown - no desk found on any branch (wrong remote, or never deployed)
======  ========

``heal`` exits 0 when the desk is alive or a heal was dispatched, and 3 when it
could not dispatch anything.

CLI
---
    python3 -m core.desk_watchdog check --json
    python3 -m core.desk_watchdog heal --notify
    python3 -m core.desk_watchdog show
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

if __package__ in (None, ""):  # pragma: no cover - direct script execution
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core.ntfy_beacon import Beacon, format_message  # type: ignore
    from core.task_contract import beijing_iso, beijing_now  # type: ignore
else:
    from .ntfy_beacon import Beacon, format_message
    from .task_contract import beijing_iso, beijing_now

__all__ = [
    "SCHEMA_REPORT",
    "HEAL_REQUEST_SCHEMA",
    "HEAL_ACK_SCHEMA",
    "DESK_COMMIT_MARK",
    "REPORT_REF",
    "REPORT_PATH",
    "HEAL_REQUEST_PATH",
    "HEAL_ACK_PATH",
    "THRESHOLDS",
    "thresholds",
    "collect",
    "build_report",
    "classify",
    "needs_heal",
    "failed_repairs",
    "build_report",
    "should_notify",
    "heal",
    "publish_report",
    "read_report",
    "main",
]

SCHEMA_REPORT = "cgmd.deskwatchdog.v1"
HEAL_REQUEST_SCHEMA = "cgmd.desk.heal.v1"
HEAL_ACK_SCHEMA = "cgmd.desk.healack.v1"

# Every commit the desk makes ends with this marker ("heartbeat: ... [desktop
# hub]", "mailbox: worker report [desktop hub]", "diag: ... [desktop hub]").
# It is the only tip movement that proves the machine is still polling.
DESK_COMMIT_MARK = "[desktop hub]"

# Where the watchdog keeps its own history: a ref, not the working branch, so a
# sick desk does not produce a commit war with `reset --hard`.
REPORT_REF = "hub/watchdog"
REPORT_PATH = "results/status/desk_watchdog.json"

# The branch channel: written here, read and answered by Invoke-CgmdPoll.ps1.
HEAL_REQUEST_PATH = "results/status/desk_heal_request.json"
HEAL_ACK_PATH = "results/status/desk_heal_ack.json"

# Minutes.  Overridable per flag or through CGMD_WATCHDOG_* so an operator can
# tighten them without editing code.
THRESHOLDS: Dict[str, float] = {
    # one heartbeat cadence (HeartbeatMinutes = 60) plus one poll of slack
    "stale": 75.0,
    # four hours: past this the machine is asleep, off, or wedged
    "down": 240.0,
    # a worker report this fresh means the desk ran a poll in the last 20 min
    "report_fresh": 20.0,
    # ... or made a commit of its own in the last 10 min
    "tip_fresh": 10.0,
    # tell the phone only once the desk has been silent this long ...
    "notify_after": 120.0,
    # ... and never more often than this (state kept in the report itself)
    "notify_cooldown": 360.0,
    # do not re-drop a heal request while the previous one is still pending
    "heal_request_cooldown": 60.0,
    # a repair that ran and failed gets one retry at most this often
    "retry_window": 60.0,
}

# How many queued jobs per ref to inspect (ids sort chronologically).
MAX_JOBS_PER_REF = 12

_DESK: Any = None


class WatchdogError(RuntimeError):
    """Anything that should stop the command with a readable message."""


# ---------------------------------------------------------------------------
# tools/desk.py - one git implementation, loaded the way the workflow loads it
# ---------------------------------------------------------------------------
def desk_module():
    """Import ``tools/desk.py`` (a script, not a package) and keep it around."""
    global _DESK
    if _DESK is not None:
        return _DESK
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "tools", "desk.py")
    if not os.path.exists(path):
        raise WatchdogError("tools/desk.py is missing, cannot read the desk state")
    spec = importlib.util.spec_from_file_location("cgmd_desk_client", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _DESK = module
    return module


def _git_text(repo: str, args: List[str]) -> str:
    """The stdout of one git call, or "" (the watchdog never dies on git)."""
    try:
        proc = subprocess.run(["git"] + args, cwd=repo, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.decode("utf-8", "replace").strip()


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def thresholds(overrides: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    merged = dict(THRESHOLDS)
    merged["stale"] = _env_float("CGMD_WATCHDOG_STALE_MIN", merged["stale"])
    merged["down"] = _env_float("CGMD_WATCHDOG_DOWN_MIN", merged["down"])
    merged["report_fresh"] = _env_float("CGMD_WATCHDOG_REPORT_FRESH_MIN", merged["report_fresh"])
    merged["notify_after"] = _env_float("CGMD_WATCHDOG_NOTIFY_AFTER_MIN", merged["notify_after"])
    merged["notify_cooldown"] = _env_float("CGMD_WATCHDOG_NOTIFY_COOLDOWN_MIN",
                                           merged["notify_cooldown"])
    merged["retry_window"] = _env_float("CGMD_WATCHDOG_RETRY_WINDOW_MIN",
                                        merged["retry_window"])
    for key, value in (overrides or {}).items():
        if value is not None and key in merged:
            merged[key] = float(value)
    return merged


def _age_minutes(stamp: Any, now: Optional[float] = None) -> Optional[float]:
    """``2026-12-03T14:22:11+08:00`` -> minutes ago (None when unusable)."""
    if not stamp:
        return None
    text = str(stamp).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    moment = now if now is not None else time.time()
    return round((moment - parsed.timestamp()) / 60.0, 1)


# ---------------------------------------------------------------------------
# 1. collect the evidence
# ---------------------------------------------------------------------------
def _desk_tip_epoch(repo: str, sha: str) -> Optional[int]:
    """Epoch of the newest commit *the desk itself* made, or None.

    The marker must END a line: the desk's subjects all end with it
    ("heartbeat: ... [desktop hub]"), while a session commit once mentioned
    the marker mid-body and was then mistaken for the desk waking up.
    """
    out = _git_text(repo, ["log", "-1", "--format=%ct",
                           r"--grep=\[desktop hub\]$", sha])
    return int(out) if out.isdigit() else None


def _tip_epoch(repo: str, sha: str) -> Optional[int]:
    out = _git_text(repo, ["log", "-1", "--format=%ct", sha])
    return int(out) if out.isdigit() else None


def _receipt_at(repo: str, desk: Any, sha: str, job_id: str) -> Dict[str, Any]:
    """The receipt for ``job_id`` at ``sha``, or ``{}``."""
    return desk.read_json(repo, sha, "outbox/%s.json" % job_id) or {}


def _answered_elsewhere(repo: str, desk: Any, rows: List[Tuple[str, str]],
                        job_id: str, own_ref: str) -> bool:
    """Has ``job_id`` been answered on any ref other than its own queue?

    The mailbox worker answers on ``hub/mailbox``; the poll worker answers onto
    the peer ref it was reached through, which is not always the ref the job sat
    on. Both are evidence that somebody read the request.
    """
    for branch, sha in rows:
        if branch == own_ref:
            continue
        if _receipt_at(repo, desk, sha, job_id):
            return True
    return False


def _answered_at(desk: Any, repo: str, rows: List[Tuple[str, str]], job_id: str,
                 own_ref: str = "") -> str:
    """When ``job_id`` got a receipt, and on which ref - empty string if never.

    The desk writes receipts to ``hub/mailbox``, but the *poll* worker writes to
    its peer ref (``<peer>/<branch>``), so a receipt is looked for in both.
    """
    for branch, sha in rows:
        if branch != desk.ANSWER_REF and not (own_ref and branch == own_ref):
            continue
        if desk.read_blob(repo, sha, "outbox/%s.json" % job_id):
            receipt = desk.read_json(repo, sha, "outbox/%s.json" % job_id) or {}
            return str(receipt.get("generated_at") or "")
    return ""


def unanswered_jobs(repo: str, desk: Any, rows: List[Tuple[str, str]],
                    limit: int = MAX_JOBS_PER_REF) -> List[Dict[str, Any]]:
    """Queued requests on every ``arena/*-jobs`` ref that have no receipt yet.

    This is the part a heartbeat cannot tell you: the desk may be *up* and still
    not answering, because the job sat on a branch its loaded worker cannot see.
    """
    found: List[Dict[str, Any]] = []
    for branch, sha in rows:
        if not branch.endswith("-jobs"):
            continue
        paths = [path for path in sorted(desk.list_files(repo, sha, "inbox"))
                 if path.endswith(".json")][-limit:]
        for path in paths:
            job_id = os.path.basename(path)[:-5]
            if _answered_elsewhere(repo, desk, rows, job_id, branch):
                continue
            request = desk.read_json(repo, sha, path) or {}
            found.append({
                "id": job_id,
                "kind": request.get("kind", "?"),
                "queued_on": branch,
                "queued_at": request.get("created_at", ""),
                "note": (request.get("note") or "")[:120],
                "age_minutes": _age_minutes(request.get("created_at")),
            })
    return found


def failed_repairs(repo: str, desk: Any, rows: List[Tuple[str, str]],
                   limit: int = 5) -> List[Dict[str, Any]]:
    """A repair job that *ran* and still failed: the desk is up, but unhealed.

    Without this the watchdog would keep reporting ``alive`` while the panel is
    still down, because a ``fail`` receipt is itself proof of life. Only ``deskfix``
    counts: a rejected 4K render says nothing about the machine's health.
    """
    out: List[Dict[str, Any]] = []
    for branch, sha in rows:
        if not branch.endswith("-jobs"):
            continue
        paths = [path for path in sorted(desk.list_files(repo, sha, "inbox"))
                 if path.endswith(".json")][-MAX_JOBS_PER_REF:]
        for path in paths:
            request = desk.read_json(repo, sha, path) or {}
            if request.get("kind") != "deskfix":
                continue
            job_id = os.path.basename(path)[:-5]
            # the mailbox worker answers on hub/mailbox, the poll worker on the
            # peer ref it was reached through: read both before concluding that
            # the repair was never attempted
            receipt = {}
            for _, answer_sha in rows:
                receipt = _receipt_at(repo, desk, answer_sha, job_id)
                if receipt:
                    break
            if not receipt:
                continue
            if str(receipt.get("status") or "").lower() not in ("fail", "error"):
                continue
            out.append({
                "id": job_id,
                "status": receipt.get("status"),
                "summary": str(receipt.get("summary") or "")[:160],
                "answered_at": receipt.get("generated_at", ""),
                "branch": request.get("args", {}).get("branch", ""),
                "age_minutes": _age_minutes(receipt.get("generated_at")),
            })
    out.sort(key=lambda item: item.get("answered_at") or "", reverse=True)
    return out[:limit]


def _read_state_at(repo: str, desk: Any, branch: str, sha: str) -> Dict[str, Any]:
    """Heartbeat + worker report + capabilities + tip ages for one known ref."""
    heartbeat = desk.read_json(repo, sha, desk.HEARTBEAT_PATH) or {}
    worker = desk.read_json(repo, sha, desk.WORKER_STATE_PATH) or {}
    now = time.time()
    desk_tip = _desk_tip_epoch(repo, sha)
    tip = _tip_epoch(repo, sha)
    evidence = {
        "desk": heartbeat.get("host") or "",
        "desk_branch": branch,
        "desk_head": str(heartbeat.get("head") or sha)[:7],
        "worker_state": worker.get("state", ""),
        "worker_generated_at": worker.get("generated_at"),
        "poll_count": heartbeat.get("poll_count"),
        "heartbeat_at": heartbeat.get("at"),
        "heartbeat_age_minutes": _age_minutes(heartbeat.get("at"), now),
        "report_age_minutes": _age_minutes(worker.get("generated_at"), now),
        "desk_tip_age_minutes": (round((now - desk_tip) / 60.0, 1)
                                 if desk_tip else None),
        "branch_tip_age_minutes": (round((now - tip) / 60.0, 1) if tip else None),
        "last_processed": [
            {"id": item.get("id"), "kind": item.get("kind"),
             "status": item.get("status"),
             "summary": (item.get("summary") or "")[:160]}
            for item in (worker.get("recent") or [])[:5]
        ],
        "worker_queued": worker.get("queued"),
    }
    try:
        caps = desk.worker_caps(repo, sha)
    except Exception:  # a branch without the worker must not stop the watchdog
        caps = {}
    return {"found": True, "desk_branch": branch, "desk_sha": sha,
            "heartbeat": heartbeat, "worker_state": worker, "caps": caps,
            "evidence": evidence}


def classify(evidence: Dict[str, Any],
             limits: Dict[str, float]) -> Tuple[str, Optional[float]]:
    """Pure verdict: (``alive|stale|down``, silent minutes) from the three stamps.

    Kept free of git and of the network so the policy can be tested - and argued
    about - without a workstation.

    * ``report_age_minutes``  - the desk ran a mailbox/poll cycle in the last
      ``report_fresh`` minutes (it rewrites its ledger whenever anything changes);
    * ``desk_tip_age_minutes`` - the desk *committed* in the last ``tip_fresh``
      minutes.  Only a commit carrying ``[desktop hub]`` counts: the branch tip
      also moves when this watchdog, the zero-touch deploy or a session pushes;
    * ``heartbeat_age_minutes`` - the desk published its hourly heartbeat.

    Anything fresher than its threshold means alive.  Otherwise the newest of the
    three decides how long the machine has been silent, and that number is what
    the escalation is judged on.
    """
    ages = [value for value in (evidence.get("heartbeat_age_minutes"),
                                evidence.get("report_age_minutes"),
                                evidence.get("desk_tip_age_minutes"))
            if value is not None]
    silent = min(ages) if ages else None
    fresh_report = (evidence.get("report_age_minutes") is not None
                    and evidence["report_age_minutes"] <= limits["report_fresh"])
    fresh_tip = (evidence.get("desk_tip_age_minutes") is not None
                 and evidence["desk_tip_age_minutes"] <= limits["tip_fresh"])
    late_heartbeat = (evidence.get("heartbeat_age_minutes") is not None
                      and evidence["heartbeat_age_minutes"] <= limits["stale"])
    if fresh_report or fresh_tip or late_heartbeat:
        return "alive", silent
    if silent is not None and silent <= limits["down"]:
        return "stale", silent
    return "down", silent


def collect(repo: str, remote: str = "origin", fetch: bool = True,
            desk_branch: str = "",
            limits: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """Read everything the watchdog is allowed to know, without writing."""
    desk = desk_module()
    limits = limits or thresholds()
    rows = [(str(branch), str(sha))
            for branch, sha in desk.remote_branches(repo, remote, fetch=fetch)]
    if desk_branch:
        sha = dict(rows).get(desk_branch, "")
        if not sha:
            raise WatchdogError("branch %r is not on %s" % (desk_branch, remote))
        state = _read_state_at(repo, desk, desk_branch, sha)
    else:
        # desk_state() picks the branch by *which copy of the heartbeat agrees
        # with its own ref name*; the rows are already fetched, so no second
        # network round trip here.
        discovered = desk.desk_state(repo, remote, fetch=False)
        if not discovered.get("found"):
            return {"found": False, "branches": rows, "evidence": {},
                    "verdict": "unknown", "alive": False,
                    "reason": discovered.get("reason")
                    or "no heartbeat or worker report on any branch"}
        state = _read_state_at(repo, desk, discovered["desk_branch"],
                               discovered["desk_sha"])
        for key in ("peer_repos", "peer_covers_repo", "origin_slug", "all_branches"):
            if key in discovered:
                state[key] = discovered[key]
    state["branches"] = rows
    state["unanswered"] = unanswered_jobs(repo, desk, rows)
    state["failed_repairs"] = failed_repairs(repo, desk, rows)
    if not state.get("found"):
        return state

    evidence = state["evidence"]
    verdict, silent = classify(evidence, limits)
    evidence["freshest_age_minutes"] = silent
    state["verdict"] = verdict
    state["alive"] = verdict == "alive"
    # A `deskfix` receipt that says `fail` is proof the worker is *alive* - and
    # proof the panel is still down. Without this the watchdog would call the
    # desk healthy forever while the machine it watches stays broken.
    state["needs_retry"] = bool(state["failed_repairs"])
    return state


# ---------------------------------------------------------------------------
# 2. the report
# ---------------------------------------------------------------------------
def build_report(state: Dict[str, Any], limits: Dict[str, float],
                 previous: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """One document that answers "is the desk well, and what did we do about it"."""
    previous = previous or {}
    evidence = state.get("evidence") or {}
    verdict = state.get("verdict") or "unknown"
    silent = evidence.get("freshest_age_minutes")
    report: Dict[str, Any] = {
        "schema": SCHEMA_REPORT,
        "generated_at": beijing_iso(beijing_now()),
        "verdict": verdict,
        "desk": evidence.get("desk") or previous.get("desk") or "",
        "desk_branch": evidence.get("desk_branch") or state.get("desk_branch"),
        "desk_head": evidence.get("desk_head"),
        "worker_state": evidence.get("worker_state"),
        "poll_count": evidence.get("poll_count"),
        "heartbeat_at": evidence.get("heartbeat_at"),
        "heartbeat_age_minutes": evidence.get("heartbeat_age_minutes"),
        "report_age_minutes": evidence.get("report_age_minutes"),
        "desk_tip_age_minutes": evidence.get("desk_tip_age_minutes"),
        "branch_tip_age_minutes": evidence.get("branch_tip_age_minutes"),
        "silent_minutes": silent,
        "down_minutes": round(silent, 1) if silent is not None else None,
        "unanswered_jobs": state.get("unanswered") or [],
        "unanswered_count": len(state.get("unanswered") or []),
        "failed_repairs": state.get("failed_repairs") or [],
        "thresholds": {key: limits[key] for key in ("stale", "down", "notify_after")
                       if key in limits},
        "heal": previous.get("heal") or {},
    }
    if verdict == "unknown":
        report["reason"] = state.get("reason", "desk not found")
    entry = {"at": report["generated_at"], "verdict": verdict,
             "silent_minutes": report["down_minutes"],
             "unanswered": report["unanswered_count"]}
    history = list((previous.get("history") or [])[-19:])
    if not history or history[-1] != entry:
        history.append(entry)
    report["history"] = history
    return report


def should_notify(report: Dict[str, Any], previous: Optional[Dict[str, Any]],
                  limits: Dict[str, float]) -> Tuple[bool, str]:
    """Escalate to the phone at most once per cooldown, only past notify_after."""
    if report.get("verdict") not in ("stale", "down"):
        return False, "the desk answered; no escalation"
    silent = report.get("down_minutes")
    if silent is None:
        return False, "no timestamp to judge"
    if silent < limits["notify_after"]:
        return False, "silent %.0f min < notify_after %.0f min" % (
            silent, limits["notify_after"])
    old = (previous or {}).get("heal") or {}
    last = _age_minutes(old.get("notified_at"))
    if last is not None and last < limits["notify_cooldown"]:
        return False, "notified %.0f min ago, cooldown %.0f min" % (
            last, limits["notify_cooldown"])
    return True, "silent %.0f min, last notification %s" % (
        silent, old.get("notified_at") or "never")


# ---------------------------------------------------------------------------
# 3. heal
# ---------------------------------------------------------------------------
def heal_request_document(report: Dict[str, Any], origin: str) -> Dict[str, Any]:
    """``cgmd.desk.heal.v1`` - what Invoke-CgmdPoll.ps1 acts on."""
    return {
        "schema": HEAL_REQUEST_SCHEMA,
        "id": "heal-%s" % time.strftime("%Y%m%dT%H%M%S"),
        "requested_at": beijing_iso(beijing_now()),
        "requested_by": origin or "desk-watchdog",
        "reason": "verdict=%s, silent %s min, %d unanswered job(s)" % (
            report.get("verdict"), report.get("down_minutes"),
            report.get("unanswered_count") or 0),
        # every action is idempotent and cheap; the desk skips what is healthy
        "actions": ["poll-task", "watchdog-task", "power-plan", "panel", "mailbox"],
        "evidence": {
            "heartbeat_at": report.get("heartbeat_at"),
            "report_age_minutes": report.get("report_age_minutes"),
            "desk_tip_age_minutes": report.get("desk_tip_age_minutes"),
            "desk_head": report.get("desk_head"),
        },
        "expires_minutes": 1440,
    }


def _pending_heal_request(desk: Any, repo: str, branch: str,
                          limits: Dict[str, float]) -> Optional[Dict[str, Any]]:
    """A heal request that is still on the branch and younger than the cooldown."""
    sha = desk.fetch_ref(repo, branch, "origin")
    if not sha:
        return None
    request = desk.read_json(repo, sha, HEAL_REQUEST_PATH)
    if not request:
        return None
    age = _age_minutes(request.get("requested_at"))
    if age is not None and age > limits["heal_request_cooldown"]:
        return None                      # stale: re-drop it, it was never answered
    return request


def needs_heal(report: Dict[str, Any],
               limits: Optional[Dict[str, float]] = None) -> Tuple[bool, str]:
    """Is there anything to do? A repair that ran and failed counts as work.

    A ``deskfix`` receipt saying ``fail`` is evidence of two things at once: the
    worker is alive (so liveness says nothing) and the machine is still broken.
    Retrying is throttled by the same window as a pending heal request, so a
    desk that cannot fix itself is asked at most once an hour.
    """
    limits = limits or thresholds()
    verdict = report.get("verdict")
    if verdict in ("stale", "down"):
        return True, "verdict %s, silent %s min" % (verdict, report.get("down_minutes"))
    if verdict == "unknown":
        return True, "the desk is not discoverable: %s" % (report.get("reason") or "?")
    repairs = report.get("failed_repairs") or []
    if repairs:
        newest = repairs[0]
        age = _age_minutes(newest.get("answered_at"))
        if age is not None and age < limits["retry_window"]:
            return False, ("repair %s failed %s (%s); retry window has %.0f min left"
                           % (newest.get("id"), newest.get("answered_at"),
                              newest.get("summary"),
                              limits["retry_window"] - age))
        return True, "repair %s failed and was not retried: %s" % (
            newest.get("id"), newest.get("summary") or "no summary")
    return False, "the desk answered recently and every repair held"


def heal(repo: str, report: Dict[str, Any], remote: str = "origin",
         queue_deskfix: bool = True, push_heal: bool = True,
         notify: bool = True, origin: str = "desk-watchdog",
         dry_run: bool = False, previous: Optional[Dict[str, Any]] = None,
         limits: Optional[Dict[str, float]] = None,
         retry_job: Optional[Dict[str, Any]] = None,
         beacon: Optional[Beacon] = None) -> Dict[str, Any]:
    """Do everything that can be done from outside the machine."""
    desk = desk_module()
    limits = limits or thresholds()
    actions: List[Dict[str, Any]] = []
    verdict = report.get("verdict")

    if verdict == "alive" and not queue_deskfix:
        return {"actions": [{"action": "none", "status": "ok",
                             "detail": "the desk answered recently; nothing to heal"}],
                "report": report}

    # --- channel 1: a job on the caller's own ref (always allowed) ---------
    if queue_deskfix and dry_run:
        actions.append({"action": "queue-deskfix", "status": "dry-run",
                        "detail": "would queue a deskfix on %s"
                                  % desk.job_ref_for(desk.head_branch(repo))})
    elif queue_deskfix:
        try:
            # a retry has to name the branch that failed, or the desk would
            # "fix" a branch that is not the one it was broken on
            args = {}
            if retry_job and retry_job.get("branch"):
                args = {"branch": str(retry_job["branch"])}
            job_id, job_ref = desk.queue_job(
                repo, "deskfix", args=args,
                note="desk watchdog: %s%s" % (verdict,
                                              "" if not retry_job
                                              else " retry of %s" % retry_job.get("id")),
                timeout_s=900, remote=remote)
            actions.append({"action": "queue-deskfix", "status": "ok",
                            "job_id": job_id, "ref": job_ref,
                            "retry_of": (retry_job or {}).get("id")})
        except Exception as error:            # a 403 on somebody else's ref is normal
            actions.append({"action": "queue-deskfix", "status": "failed",
                            "detail": str(error)[:300]})

    # --- channel 2: the heal request on the desk branch --------------------
    if push_heal:
        branch = report.get("desk_branch")
        if not branch:
            actions.append({"action": "push-heal-request", "status": "skipped",
                            "detail": "no desk branch is known"})
        else:
            pending = None if dry_run else _pending_heal_request(desk, repo, branch, limits)
            if dry_run:
                actions.append({"action": "push-heal-request", "status": "dry-run",
                                "detail": "would drop %s on %s"
                                          % (HEAL_REQUEST_PATH, branch)})
            elif pending:
                actions.append({
                    "action": "push-heal-request", "status": "skipped",
                    "detail": "request %s from %s is still pending"
                              % (pending.get("id"), pending.get("requested_at"))})
            else:
                document = heal_request_document(report, origin)
                try:
                    sha = desk.push_files(
                        repo, branch,
                        {HEAL_REQUEST_PATH: json.dumps(document, ensure_ascii=False,
                                                       indent=2).encode("utf-8")},
                        (), "desk watchdog: heal request (%s)" % verdict, remote)
                    actions.append({"action": "push-heal-request", "status": "ok",
                                    "ref": branch, "commit": sha[:7],
                                    "id": document["id"]})
                except Exception as error:
                    actions.append({"action": "push-heal-request", "status": "failed",
                                    "detail": str(error)[:300]})

    # --- channel 3: the phone ---------------------------------------------
    want, why = should_notify(report, previous, limits)
    if notify and want:
        if dry_run:
            actions.append({"action": "notify", "status": "skipped",
                            "detail": "dry run: " + why})
        else:
            sender = beacon or Beacon()
            lines = [
                "branch %s head %s" % (report.get("desk_branch"), report.get("desk_head")),
                "heartbeat %s (%s min ago)" % (report.get("heartbeat_at"),
                                               report.get("heartbeat_age_minutes")),
                "unanswered jobs: %d" % (report.get("unanswered_count") or 0),
                why,
            ]
            for item in (report.get("unanswered_jobs") or [])[:4]:
                lines.append("- %s %s on %s" % (item.get("id"), item.get("kind"),
                                                item.get("queued_on")))
            ok = sender.send(
                "[CGMD] desk watchdog",
                format_message(
                    "台式机失联：%s，静默 %s 分钟，已自动派发自愈工单"
                    % ("down" if verdict == "down" else "stale",
                       report.get("down_minutes")),
                    lines, event="error"),
                event="error",
                tags=["rotating_light", "desktop_computer"])
            actions.append({"action": "notify", "status": "ok" if ok else "failed",
                            "detail": why})
    elif notify:
        actions.append({"action": "notify", "status": "skipped", "detail": why})

    now = beijing_iso(beijing_now())
    notified = any(item["action"] == "notify" and item["status"] == "ok"
                   for item in actions)
    report = dict(report)
    report["heal"] = {
        "at": now,
        "by": origin,
        "verdict": verdict,
        "actions": actions,
        "notified_at": (now if notified
                        else ((previous or {}).get("heal") or {}).get("notified_at")),
    }
    return {"actions": actions, "report": report}


# ---------------------------------------------------------------------------
# 4. persistence
# ---------------------------------------------------------------------------
def _signature(report: Dict[str, Any]) -> str:
    return json.dumps({key: report.get(key) for key in
                       ("verdict", "desk_head", "heartbeat_at", "down_minutes",
                        "unanswered_count")}, sort_keys=True)


def read_report(repo: str, remote: str = "origin", fetch: bool = True) -> Dict[str, Any]:
    """The last report on ``hub/watchdog`` ({} when the watchdog never ran)."""
    desk = desk_module()
    if fetch:
        try:
            sha = desk.fetch_ref(repo, REPORT_REF, remote)
        except desk.DeskError:
            sha = None                      # the ref does not exist yet
    else:
        sha = _git_text(repo, ["rev-parse", "--verify", "--quiet",
                               "refs/remotes/%s/%s" % (remote, REPORT_REF)]) or None
    if not sha:
        return {}
    return desk.read_json(repo, sha, REPORT_PATH) or {}


def publish_report(repo: str, report: Dict[str, Any], remote: str = "origin",
                   dry_run: bool = False) -> Optional[str]:
    """Keep the report on ``hub/watchdog``; identical content is not re-pushed."""
    desk = desk_module()
    previous = read_report(repo, remote, fetch=False)
    same = (previous and _signature(previous) == _signature(report)
            and (previous.get("heal") or {}).get("at")
            == (report.get("heal") or {}).get("at"))
    if same or dry_run:
        return None
    body = json.dumps(report, ensure_ascii=False, indent=2,
                      sort_keys=True).encode("utf-8")
    try:
        return desk.push_files(
            repo, REPORT_REF, {REPORT_PATH: body}, (),
            "desk watchdog: %s (silent %s min, %d unanswered)"
            % (report.get("verdict"), report.get("down_minutes"),
               report.get("unanswered_count") or 0), remote)
    except Exception as error:
        sys.stderr.write("desk watchdog: could not publish the report: %s\r\n"
                         % str(error)[:300])
        return None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _print(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2,
                                sort_keys=True) + "\n")


def _limits(args) -> Dict[str, float]:
    return thresholds({"stale": getattr(args, "stale", None),
                       "down": getattr(args, "down", None),
                       "notify_after": getattr(args, "notify_after", None)})


def cmd_check(args, repo: str) -> int:
    state = collect(repo, args.remote, fetch=not args.no_fetch,
                    desk_branch=args.desk_branch)
    report = build_report(state, _limits(args),
                          previous=read_report(repo, args.remote,
                                               fetch=not args.no_fetch))
    report["evidence"] = state.get("evidence") or {}
    report["caps"] = state.get("caps") or {}
    if args.json:
        _print(report)
    else:
        sys.stdout.write(
            "desk %s on %s @ %s: %s (silent %s min, %d unanswered job(s))\n"
            % (report.get("desk") or "?", report.get("desk_branch") or "?",
               report.get("desk_head") or "?", report.get("verdict"),
               report.get("down_minutes"), report.get("unanswered_count") or 0))
        for item in report.get("unanswered_jobs") or []:
            sys.stdout.write("  unanswered %s %s queued %s on %s\n"
                             % (item["id"], item["kind"], item.get("queued_at"),
                                item.get("queued_on")))
    return {"alive": 0, "stale": 10, "down": 11}.get(report["verdict"], 12)


def cmd_heal(args, repo: str) -> int:
    limits = _limits(args)
    state = collect(repo, args.remote, fetch=not args.no_fetch,
                    desk_branch=args.desk_branch)
    previous = read_report(repo, args.remote, fetch=False)
    report = build_report(state, limits, previous=previous)
    report["evidence"] = state.get("evidence") or {}
    # A `fail` deskfix receipt is evidence of two things at once: the worker is
    # alive, and the repair did not hold. Liveness alone must not end the chain.
    do_retry = bool(report.get("failed_repairs"))
    retry_ok, retry_why = needs_heal(report, limits)
    if report["verdict"] == "alive" and not args.force and not do_retry:
        report["heal"] = {"at": beijing_iso(beijing_now()), "by": args.origin,
                          "verdict": "alive",
                          "actions": [{"action": "none", "status": "ok",
                                       "detail": "the desk answered recently"}]}
        publish_report(repo, report, args.remote, dry_run=args.dry_run)
        if args.json:
            _print(dict(report, published=None))
        else:
            sys.stdout.write("desk is alive (%s @ %s); nothing to heal\n"
                             % (report.get("desk_branch"), report.get("desk_head")))
        return 0
    if do_retry and not retry_ok:
        report["heal"] = {"at": beijing_iso(beijing_now()), "by": args.origin,
                          "verdict": report["verdict"], "retry": retry_why,
                          "actions": [{"action": "none", "status": "skipped",
                                       "detail": retry_why}]}
        publish_report(repo, report, args.remote, dry_run=args.dry_run)
        if args.json:
            _print(dict(report, published=None))
        else:
            sys.stdout.write("desk is alive but the last repair failed (%s); waiting "
                             "out the retry window\n" % retry_why)
        return 0
    outcome = heal(repo, report, remote=args.remote,
                   queue_deskfix=not args.no_queue, push_heal=not args.no_push,
                   notify=not args.no_notify, origin=args.origin,
                   dry_run=args.dry_run, previous=previous, limits=limits,
                   retry_job=(report.get("failed_repairs") or [None])[0])
    report = outcome["report"]
    commit = publish_report(repo, report, args.remote, dry_run=args.dry_run)
    if args.json:
        _print(dict(report, published=commit))
    else:
        sys.stdout.write("desk %s: %d action(s)\n"
                         % (report["verdict"], len(outcome["actions"])))
        for item in outcome["actions"]:
            sys.stdout.write("  %-20s %-8s %s\n"
                             % (item["action"], item["status"],
                                item.get("detail") or item.get("ref")
                                or item.get("job_id") or ""))
        if commit:
            sys.stdout.write("report published on %s @ %s\n" % (REPORT_REF, commit[:7]))
    # A dry run has nothing to dispatch, so "ok" would be a lie and "failed"
    # would be noise: judge it by whether the actions it *would* take were refused.
    dispatched = any(item["action"] != "notify"
                     and item["status"] in ("ok", "dry-run")
                     for item in outcome["actions"])
    if report["verdict"] == "alive" or dispatched or not _refused(outcome):
        return 0
    # every channel was refused (no write access, git down): say so loudly
    sys.stderr.write("desk watchdog: could not dispatch any heal action - see the "
                     "report\r\n")
    return 3


def _refused(outcome: Dict[str, Any]) -> bool:
    """Was every write channel refused? (403, no ref, git down.)"""
    return any(item["action"] != "notify" and item["status"] == "failed"
               for item in outcome.get("actions") or [])


def cmd_show(args, repo: str) -> int:
    report = read_report(repo, args.remote, fetch=not args.no_fetch)
    if not report:
        sys.stdout.write("no report on %s yet (the watchdog has never run, or the "
                         "desk was healthy every time)\n" % REPORT_REF)
        return 0
    _print(report)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m core.desk_watchdog",
        description="notice a silent desktop hub, heal it, and record the evidence")
    parser.add_argument("--repo", default=".", help="checkout to read/write (default: cwd)")
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--desk-branch", default="",
                        help="skip branch discovery and read this ref instead")
    parser.add_argument("--no-fetch", action="store_true",
                        help="use what is already fetched")
    sub = parser.add_subparsers(dest="command")

    def common(sp):
        sp.add_argument("--json", action="store_true")
        sp.add_argument("--stale", type=float, default=None)
        sp.add_argument("--down", type=float, default=None)

    check = sub.add_parser("check", help="read-only verdict")
    common(check)
    check.set_defaults(func=cmd_check)

    healp = sub.add_parser("heal", help="queue a deskfix, drop a heal request, notify")
    common(healp)
    healp.add_argument("--notify-after", type=float, default=None)
    healp.add_argument("--no-queue", action="store_true")
    healp.add_argument("--no-push", action="store_true")
    healp.add_argument("--no-notify", action="store_true")
    healp.add_argument("--force", action="store_true",
                       help="heal even when the desk is alive")
    healp.add_argument("--dry-run", action="store_true")
    healp.add_argument("--origin",
                       default=os.environ.get("DESK_FROM") or "desk-watchdog")
    healp.set_defaults(func=cmd_heal)

    show = sub.add_parser("show", help="print the last recorded report")
    show.set_defaults(func=cmd_show)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    repo = os.path.abspath(args.repo)
    try:
        return int(args.func(args, repo))
    except WatchdogError as error:
        sys.stderr.write("desk watchdog: %s\r\n" % error)
        return 2
    except Exception as error:            # a watchdog that crashes is worse than useless
        sys.stderr.write("desk watchdog: unexpected %s: %s\r\n"
                         % (type(error).__name__, str(error)[:400]))
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())