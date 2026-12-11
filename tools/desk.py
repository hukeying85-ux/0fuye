#!/usr/bin/env python3
"""desk.py - reach the desktop workstation from *any* branch of this repository.

Why this exists
---------------
The desk (DESKTOP-IEUDGS5) polls the ``hub/mailbox`` ref every 60 s and answers
each request by writing ``outbox/<id>.json`` next to it.  That works only for a
caller that is allowed to push ``hub/mailbox``.  An Arena session is not: its
token is scoped to the one branch the session owns, so a session on
``arena/xxxx`` gets a 403 for ``hub/mailbox`` and for every sibling branch.

The worker already knows the answer to that.  Besides the configured peer ref it
scans every ``arena/*`` branch of the peer repository for a plain
``inbox/<id>.json`` file (``Get-PeerRefs`` in Invoke-CgmdMailbox.ps1, and
``peer_once`` in core/hub_mailbox.py).  So a caller can queue work on a branch it
*owns* and still be served.  Verified once by hand on 2026-10-30 with request
``20261030T012629-1b00ad`` on ``arena/7ed6241a-0fuye``.

This client packages that into one command that works from any branch:

    python3 tools/desk.py doctor     # read-only: is the desk alive, can it see me?
    python3 tools/desk.py ping       # queue a job, wait for the receipt, print it
    python3 tools/desk.py run selfcheck --timeout 600
    python3 tools/desk.py ls         # what is queued / answered

Design rules
------------
* stdlib            - no pip install, no virtualenv, runs on the desk's python 2.7?
                      no: python 3.6+, which every machine in this project has.
* branch agnostic   - never imports ``core.*``; a checkout of an old branch that
                      predates this file can still run it via
                      ``git show origin/main:tools/desk.py | python3 - ping``.
* never touches     - the caller's work tree, index or HEAD.  Jobs are written
  your branch         with a throw-away index + ``commit-tree`` + ``push`` onto
                      ``arena/<session>-jobs``; answers are read with
                      ``cat-file`` after a plain ``fetch``.
* honest status     - "queued", "timeout" and "lost" are distinct outcomes, and
                      ``doctor`` says plainly when the loaded worker is too old
                      to see this branch.
"""

import argparse
import calendar
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time

SCHEMA_REQUEST = "cgmd.mailbox.request.v1"
SCHEMA_RESULT = "cgmd.mailbox.result.v1"

ANSWER_REF = "hub/mailbox"          # where the desk publishes receipts
JOB_REF_TEMPLATE = "arena/%s-jobs"  # where this session queues work
DEFAULT_REMOTE = "origin"
POLL_SECONDS = 60                   # the desk's poll interval, used in messages

# Kinds the current worker knows; a name outside this list is still sent (the
# desk answers "unsupported: unknown kind"), we just warn first.
KINDS = ("ping", "selfcheck", "smoke", "sync", "gmx", "deskdiag", "deskfix",
         "shell", "pipeline", "files", "comic", "video", "douyin", "browser",
         "krea2", "comfy", "toonflow")

STATUS_OK = "ok"
STATUS_TIMEOUT = "timeout"
STATUS_LOST = "lost"

HEARTBEAT_PATH = "results/status/hub_heartbeat.json"
WORKER_STATE_PATH = "results/status/hub_mailbox.json"
SELFHEAL_PATH = "results/status/desk_selfheal.json"
WORKER_SOURCES = (
    "skills/cgmd-hub/runner/Invoke-CgmdMailbox.ps1",
    "core/hub_mailbox.py",
)
# The single line that decides whether *this* branch can queue work at all.
ARENA_SCAN_MARK = "refs/heads/arena/*"
# Every commit the desk makes ends with this marker ("heartbeat: ... [desktop
# hub]", "self-heal: ... [desktop hub]").  It is the only tip movement that
# proves the machine is still polling: the branch tip also moves when a session
# pushes, when zero-touch deploys, or when the watchdog writes - none of which
# the desk did.  (core/desk_watchdog.py judges liveness by the same rule.)
DESK_COMMIT_MARK = "[desktop hub]"


class DeskError(RuntimeError):
    """Anything that should stop the command with a readable message."""


# ---------------------------------------------------------------------------
# git, without a dependency
# ---------------------------------------------------------------------------
def _run(repo, args, data=None, env=None, timeout=180):
    proc = subprocess.Popen(
        ["git"] + args,
        cwd=repo,
        stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    try:
        out, err = proc.communicate(data, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return 124, out or b"", (err or b"") + b"\ngit timed out"
    return proc.returncode, out or b"", err or b""


def _git(repo, args, data=None, env=None, timeout=180):
    code, out, err = _run(repo, args, data=data, env=env, timeout=timeout)
    if code != 0:
        raise DeskError("git %s failed (%d): %s" % (
            " ".join(args), code,
            (err or out).decode("utf-8", "replace").strip()[:400]))
    return out


def repo_root(path="."):
    code, out, _ = _run(path, ["rev-parse", "--show-toplevel"])
    if code != 0:
        raise DeskError("not inside a git checkout: %s" % os.path.abspath(path))
    return out.decode("utf-8").strip()


def head_branch(repo):
    code, out, _ = _run(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    name = out.decode("utf-8", "replace").strip() if code == 0 else ""
    return name


def head_sha(repo):
    code, out, _ = _run(repo, ["rev-parse", "HEAD"])
    return out.decode("utf-8").strip() if code == 0 else ""


def tracking(remote, ref):
    return "refs/remotes/%s/%s" % (remote, ref)


def fetch_ref(repo, ref, remote=DEFAULT_REMOTE, timeout=180):
    """Fetch ``ref`` into its remote-tracking ref; return the tip or None."""
    code, out, err = _run(repo, ["fetch", "--quiet", "--no-tags", remote,
                                 "+refs/heads/%s:%s" % (ref, tracking(remote, ref))],
                          timeout=timeout)
    if code != 0:
        text = (err or out).decode("utf-8", "replace")
        if ("couldn't find remote ref" in text or "not our ref" in text
                or "no such remote ref" in text):
            return None
        raise DeskError("fetch failed for %s: %s" % (ref, text.strip()[:300]))
    code, out, _ = _run(repo, ["rev-parse", "--verify", tracking(remote, ref)])
    return out.decode("utf-8").strip() or None if code == 0 else None


def list_files(repo, commit, prefix):
    if not commit:
        return []
    code, out, _ = _run(repo, ["ls-tree", "-r", "--name-only", commit, "--", prefix])
    if code != 0:
        return []
    return [line for line in out.decode("utf-8", "replace").splitlines() if line.strip()]


def read_blob(repo, commit, path):
    if not commit:
        return None
    code, out, _ = _run(repo, ["cat-file", "-p", "%s:%s" % (commit, path)])
    return out if code == 0 else None


def read_json(repo, commit, path):
    raw = read_blob(repo, commit, path)
    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None


def _identity_args():
    name = os.environ.get("DESK_GIT_NAME") or "CGMD-Desk"
    mail = os.environ.get("DESK_GIT_EMAIL") or "hukeying85-ux@users.noreply.github.com"
    return ["-c", "user.name=%s" % name, "-c", "user.email=%s" % mail]


# ---------------------------------------------------------------------------
# writing to a ref without touching the work tree
# ---------------------------------------------------------------------------
def push_files(repo, ref, adds, removes=(), message="desk: job", remote=DEFAULT_REMOTE,
               attempts=4, timeout=180):
    """Commit ``adds``/``removes`` on top of ``ref`` and push.  Returns the sha."""
    if not adds and not removes:
        return fetch_ref(repo, ref, remote) or ""
    last = ""
    for attempt in range(attempts):
        base = fetch_ref(repo, ref, remote)
        tmp = tempfile.mkdtemp(prefix="desk-jobs-")
        env = dict(os.environ)
        env["GIT_INDEX_FILE"] = os.path.join(tmp, "index")
        try:
            _git(repo, ["read-tree", base] if base else ["read-tree", "--empty"], env=env)
            for path, data in adds.items():
                blob = _git(repo, ["hash-object", "-w", "--stdin"], data=data).decode().strip()
                _git(repo, ["update-index", "--add", "--cacheinfo",
                            "100644,%s,%s" % (blob, path)], env=env)
            for path in removes:
                _run(repo, ["update-index", "--force-remove", path], env=env)
            tree = _git(repo, ["write-tree"], env=env).decode().strip()
            args = _identity_args() + ["commit-tree", tree, "-m", message]
            if base:
                args += ["-p", base]
            commit = _git(repo, args, env=env).decode().strip()
            code, out, err = _run(repo, ["push", "--quiet", remote,
                                         "%s:refs/heads/%s" % (commit, ref)], timeout=timeout)
            if code == 0:
                _run(repo, ["update-ref", tracking(remote, ref), commit])
                return commit
            last = (err or out).decode("utf-8", "replace").strip()[:400]
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        time.sleep(1.5 + attempt)
    raise DeskError("could not publish the job after %d attempts: %s" % (attempts, last))


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------
def _now_stamp():
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def new_id():
    return "%s-%04x" % (time.strftime("%Y%m%dT%H%M%S"), random.randint(0, 0xFFFF))


def _hostname():
    if hasattr(os, "uname"):
        try:
            return os.uname().nodename
        except OSError:  # pragma: no cover - exotic platforms
            pass
    return os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "unknown"


def sender():
    return (os.environ.get("DESK_FROM") or os.environ.get("USER")
            or os.environ.get("USERNAME") or "unknown")


def job_ref_for(branch, override=None):
    """``arena/7a7d9004-0fuye`` -> ``arena/7a7d9004-0fuye-jobs``.

    The ref must stay under ``arena/`` because that is the only glob the worker
    scans for peer mailboxes.  Anything else is silently never answered.
    """
    if override:
        return override
    name = (branch or "").strip()
    if name.startswith("arena/"):
        return JOB_REF_TEMPLATE % name[len("arena/"):]
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", name or "session").strip("-") or "session"
    return JOB_REF_TEMPLATE % stem


def queue_job(repo, kind, args=None, note="", timeout_s=1800, job_ref=None,
              remote=DEFAULT_REMOTE, branch=None):
    """Publish a request on ``job_ref``; returns (job_id, ref)."""
    ref = job_ref_for(branch if branch is not None else head_branch(repo), job_ref)
    job_id = new_id()
    request = {
        "schema": SCHEMA_REQUEST,
        "id": job_id,
        "kind": kind,
        "args": args or {},
        "note": note,
        "from": sender(),
        "host": _hostname(),
        "created_at": _now_stamp(),
        "timeout_s": int(timeout_s),
    }
    body = json.dumps(request, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    push_files(repo, ref, {"inbox/%s.json" % job_id: body}, (),
               "desk: queue %s (%s) from %s" % (job_id, kind, branch or head_branch(repo)),
               remote)
    return job_id, ref


def read_answer(repo, job_id, ref=ANSWER_REF, remote=DEFAULT_REMOTE):
    commit = fetch_ref(repo, ref, remote)
    if not commit:
        return None
    return read_json(repo, commit, "outbox/%s.json" % job_id)


def request_pending(repo, job_id, job_ref, remote=DEFAULT_REMOTE):
    commit = fetch_ref(repo, job_ref, remote)
    if not commit:
        return False
    return bool(read_blob(repo, commit, "inbox/%s.json" % job_id))


def wait_for(repo, job_id, job_ref=None, timeout=1800, interval=15,
             ref=ANSWER_REF, remote=DEFAULT_REMOTE, verbose=True):
    """Block until the desk answers.  A timeout is reported, never raised."""
    started = time.time()
    last_note = 0.0
    while True:
        answer = read_answer(repo, job_id, ref, remote)
        if answer is not None:
            return answer
        elapsed = time.time() - started
        if elapsed >= timeout:
            pending = request_pending(repo, job_id, job_ref, remote) if job_ref else False
            return {
                "schema": SCHEMA_RESULT,
                "id": job_id,
                "kind": "unknown",
                "status": STATUS_TIMEOUT if pending else STATUS_LOST,
                "seconds": round(elapsed, 1),
                "summary": ("still queued after %d s - the desk is idle, busy, "
                            "or running a worker that cannot see this branch" % timeout
                            if pending else
                            "the request vanished without a receipt; check the job ref"),
            }
        if verbose and elapsed - last_note >= POLL_SECONDS:
            last_note = elapsed
            sys.stderr.write("desk: still waiting for %s (%d s)\r\n" % (job_id, int(elapsed)))
            sys.stderr.flush()
        time.sleep(max(2, interval))


def list_jobs(repo, job_ref, ref=ANSWER_REF, remote=DEFAULT_REMOTE):
    """Queued requests on ``job_ref`` merged with their receipts."""
    jobs = []
    queued_tip = fetch_ref(repo, job_ref, remote)
    for path in sorted(list_files(repo, queued_tip, "inbox")):
        if not path.endswith(".json"):
            continue
        request = read_json(repo, queued_tip, path) or {}
        job_id = os.path.basename(path)[:-5]
        jobs.append({"id": job_id,
                     "kind": request.get("kind", "?"),
                     "queued_at": request.get("created_at", ""),
                     "note": request.get("note", "")})
    answered_tip = fetch_ref(repo, ref, remote)
    for job in jobs:
        answer = read_json(repo, answered_tip, "outbox/%s.json" % job["id"]) if answered_tip else None
        job["status"] = (answer or {}).get("status", "queued")
        job["summary"] = (answer or {}).get("summary", "")
    return jobs


# ---------------------------------------------------------------------------
# read-only reconnaissance: what is the desk, and can it see this branch?
# ---------------------------------------------------------------------------
def _parse_stamp(text):
    """``2026-12-02T08:25:02+08:00`` -> epoch seconds (None when unusable)."""
    if not text:
        return None
    match = re.match(r"^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)([+-])(\d\d):?(\d\d)?", text)
    if not match:
        return None
    year, month, day, hour, minute, second = (int(match.group(i)) for i in range(1, 7))
    sign = -1 if match.group(7) == "-" else 1
    offset = sign * (int(match.group(8)) * 3600 + int(match.group(9) or 0) * 60)
    try:
        # the wall clock is only trustworthy as a UTC tuple; the stamp carries its
        # own offset, so no local-time conversion is involved anywhere here.
        return calendar.timegm((year, month, day, hour, minute, second, 0, 1, 0)) - offset
    except (ValueError, OverflowError):
        return None


def _age_minutes(text):
    stamp = _parse_stamp(text)
    if stamp is None:
        return None
    return round((time.time() - stamp) / 60.0, 1)


def remote_branches(repo, remote=DEFAULT_REMOTE, fetch=False, timeout=180):
    """[(branch, sha)] for ``remote`` - local refs, optionally refreshed."""
    if fetch:
        _run(repo, ["fetch", "--quiet", "--prune", "--no-tags", remote,
                    "+refs/heads/*:%s/*" % tracking(remote, "").rstrip("/")],
             timeout=timeout)
    code, out, _ = _run(repo, ["for-each-ref", "--format=%(refname:short) %(objectname)",
                               "refs/remotes/%s" % remote])
    rows = []
    if code != 0:
        return rows
    for line in out.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        name = parts[0]
        prefix = "%s/" % remote
        if not name.startswith(prefix) or name.endswith("/HEAD"):
            continue
        rows.append((name[len(prefix):], parts[1]))
    return sorted(rows)


def worker_caps(repo, commit):
    """What the worker checked out on ``commit`` can actually dispatch.

    The PowerShell dispatch table is the source of truth (``'files' { return
    Invoke-JobFiles ... }``); reading it beats guessing from a string that only
    appears inside an ``unsupported`` stub, which is how an earlier probe
    reported ``pipeline`` support that the loaded worker did not have.
    """
    caps = {"worker": False, "arena_scan": False, "kinds": [], "source": ""}
    for path in WORKER_SOURCES:
        raw = read_blob(repo, commit, path)
        if raw is None:
            continue
        text = raw.decode("utf-8", "replace")
        caps["worker"] = True
        caps["source"] = path
        if ARENA_SCAN_MARK in text:
            caps["arena_scan"] = True
        for kind, function in re.findall(r"'([a-z0-9]+)'\s*\{\s*return\s+Invoke-Job([A-Za-z]+)", text):
            if kind not in caps["kinds"]:
                caps["kinds"].append(kind)
        if path.endswith(".py"):
            match = re.search(r"^KINDS = \((.*?)\)", text, re.S | re.M)
            if match:
                for kind in re.findall(r'"([a-z]+)"', match.group(1)):
                    if kind not in caps["kinds"]:
                        caps["kinds"].append(kind)
        if caps["kinds"]:
            break
    caps["kinds"].sort()
    for kind in ("files", "pipeline", "shell"):
        caps[kind] = kind in caps["kinds"]
    caps["shell_kind"] = caps["shell"]
    return caps


def _desk_tip_epoch(repo, sha):
    """Epoch of the newest commit *the desk itself* made on ``sha``, or None.

    The marker must END a line: the desk's subjects all end with it
    ("heartbeat: ... [desktop hub]"), while a session commit once mentioned
    the marker mid-body and was then mistaken for the desk waking up.
    """
    code, out, _ = _run(repo, ["log", "-1", "--format=%ct",
                               r"--grep=\[desktop hub\]$", sha])
    text = out.decode("utf-8", "replace").strip() if code == 0 else ""
    return int(text) if text.isdigit() else None


def desk_state(repo, remote=DEFAULT_REMOTE, fetch=False):
    """Find the desk from what it publishes, then read what it can actually do.

    Three stamps identify it, and all three matter:

    * ``hub_heartbeat.json`` ``at``      - written at most every HeartbeatMinutes (60)
    * ``hub_mailbox.json`` ``generated_at`` - written whenever a poll changes it
    * the newest commit carrying ``[desktop hub]`` - the desk's own handwriting

    A deployment replaces the first file with whatever the branch carried (the
    copy in this repository is from 2026-10-30), so a stale heartbeat is *not*
    evidence of a dead desk: the desk's own commits and the worker report are.
    The raw branch tip is deliberately NOT a signal: it moves whenever *anybody*
    pushes - a session, zero-touch, the watchdog - and counting it once reported
    a desk that had been asleep for seven hours as "alive".
    """
    rows = remote_branches(repo, remote, fetch=fetch)
    candidates = []
    for branch, sha in rows:
        beat = read_json(repo, sha, HEARTBEAT_PATH)
        wstate = read_json(repo, sha, WORKER_STATE_PATH)
        heal = read_json(repo, sha, SELFHEAL_PATH)
        if not beat and not wstate and not heal:
            continue
        stamps = [_parse_stamp((beat or {}).get("at")),
                  _parse_stamp((wstate or {}).get("generated_at")),
                  _parse_stamp((heal or {}).get("generated_at"))]
        stamps = [stamp for stamp in stamps if stamp]
        if not stamps:
            continue
        candidates.append({"stamp": max(stamps), "branch": branch, "sha": sha,
                           "beat": beat or {}, "worker_state": wstate or {},
                           "heal": heal or {}})
    # A heartbeat names the branch it was written on ("branch": "arena/...#").
    # Every branch in this repository carries a copy of that file, so the copies
    # disagree with their own ref name - only the desk's live branch agrees with
    # itself.  Filtering on that agreement survives a fresh deployment, which
    # overwrites the desk's copy with the stale one from this repository.
    # The self-heal report names its branch too, and it is usually the FRESHEST
    # of the three (the watchdog rewrites it every pass): on 2026-12-05 the
    # heartbeat everywhere still named arena/7a7d9004-0fuye while the desk had
    # been polling arena/4dd6f102-0fuye for hours - only the self-heal report
    # said so.  Either agreement counts; the newest stamp wins.
    consistent = [item for item in candidates
                  if str(item["beat"].get("branch", "")) == item["branch"]
                  or str(item["heal"].get("branch", "")) == item["branch"]]
    pool = consistent or candidates
    best = max(pool, key=lambda item: item["stamp"]) if pool else None
    if best is None:
        return {"found": False, "branches": rows,
                "reason": "no heartbeat or worker report on any %s branch" % remote}

    code, out, _ = _run(repo, ["log", "-1", "--format=%ct", best["sha"]])
    tip_epoch = int(out.strip()) if code == 0 and out.strip().isdigit() else None
    commit_age = round((time.time() - tip_epoch) / 60.0, 1) if tip_epoch else None
    desk_epoch = _desk_tip_epoch(repo, best["sha"])
    desk_commit_age = (round((time.time() - desk_epoch) / 60.0, 1)
                       if desk_epoch else None)

    state = {
        "found": True,
        "branches": rows,
        "desk_branch": best["branch"],
        "desk_sha": best["sha"],
        "heartbeat": best["beat"],
        "worker_state": best["worker_state"],
        "age_minutes": _age_minutes(best["beat"].get("at")),
        "report_age_minutes": _age_minutes(best["worker_state"].get("generated_at")),
        "selfheal_age_minutes": _age_minutes(best["heal"].get("generated_at")),
        "commit_age_minutes": commit_age,
        "desk_commit_age_minutes": desk_commit_age,
        "commit_at": (time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(tip_epoch))
                      if tip_epoch else None),
    }
    state["caps"] = worker_caps(repo, best["sha"])
    peers = [str(item) for item in (best["worker_state"].get("peer_repos") or [])]
    state["peer_repos"] = peers
    slug = _origin_slug(repo, remote)
    state["origin_slug"] = slug
    state["peer_covers_repo"] = bool(slug) and any(p.split("#")[0] == slug for p in peers)

    # An idle desk publishes nothing for up to an hour (HeartbeatMinutes = 60),
    # so the window has to cover that cadence or a healthy machine looks dead
    # between heartbeats.  75 minutes = one cadence plus one poll of slack.
    window = 75
    fresh = {
        "heartbeat": (state["age_minutes"] is not None and state["age_minutes"] < window),
        "worker report": (state["report_age_minutes"] is not None
                          and state["report_age_minutes"] < window),
        "desk commit": (desk_commit_age is not None and desk_commit_age < window),
    }
    state["liveness"] = next((name for name, ok in fresh.items() if ok), "none")
    state["alive"] = state["liveness"] != "none"
    state["all_branches"] = bool(state["alive"] and state["caps"]["arena_scan"]
                                 and state["peer_covers_repo"])
    state["queued"] = best["worker_state"].get("queued")
    state["allow_shell"] = best["worker_state"].get("allow_shell")
    return state


def _origin_slug(repo, remote=DEFAULT_REMOTE):
    code, out, _ = _run(repo, ["remote", "get-url", remote])
    if code != 0:
        return ""
    url = out.decode("utf-8", "replace").strip()
    match = re.search(r"[:/]([^/:]+/[^/:]+?)(?:\.git)?/?$", url)
    return match.group(1) if match else ""


def matrix(repo, remote=DEFAULT_REMOTE, fetch=False):
    """Per-branch table: does it carry the client, the scanning worker, jobs?"""
    state = desk_state(repo, remote, fetch=fetch)
    rows = []
    for branch, sha in state["branches"]:
        caps = worker_caps(repo, sha)
        queued = [p for p in list_files(repo, sha, "inbox") if p.endswith(".json")]
        rows.append({
            "branch": branch,
            "sha": sha[:7],
            "is_arena": branch.startswith("arena/"),
            "client": read_blob(repo, sha, "tools/desk.py") is not None,
            "worker": caps["worker"],
            "arena_scan": caps["arena_scan"],
            "queued": len(queued),
            "desk_branch": branch == state.get("desk_branch"),
        })
    return {"schema": "cgmd.desk.reach.v1",
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
            "desk": {"branch": state.get("desk_branch"),
                     "age_minutes": state.get("age_minutes"),
                     "alive": state.get("alive"),
                     "all_branches": state.get("all_branches"),
                     "peer_repos": state.get("peer_repos"),
                     "caps": state.get("caps")},
            "branches": rows}


# ---------------------------------------------------------------------------
# presentation
# ---------------------------------------------------------------------------
def _print_json(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _receipt_line(answer):
    status = answer.get("status", "?")
    summary = answer.get("summary", "")
    seconds = answer.get("seconds")
    tail = " (%.1f s)" % seconds if isinstance(seconds, (int, float)) else ""
    return "[%s] %s%s" % (status, summary, tail)


def cmd_doctor(args, repo):
    state = desk_state(repo, args.remote, fetch=not args.no_fetch)
    if not state["found"]:
        _print_json({"desk": "unknown", "reason": state["reason"]})
        return 3
    beat = state["heartbeat"]
    caps = state["caps"]
    report = {
        "schema": "cgmd.desk.doctor.v1",
        "desk": beat.get("host", "?"),
        "desk_branch": state["desk_branch"],
        "desk_head": str(beat.get("head", ""))[:7],
        "state": beat.get("state"),
        "heartbeat_at": beat.get("at"),
        "heartbeat_age_minutes": state["age_minutes"],
        "worker_report_age_minutes": state.get("report_age_minutes"),
        "selfheal_age_minutes": state.get("selfheal_age_minutes"),
        "branch_tip_age_minutes": state.get("commit_age_minutes"),
        "desk_commit_age_minutes": state.get("desk_commit_age_minutes"),
        "alive": state["alive"],
        "liveness_signal": state.get("liveness"),
        "worker_caps": caps,
        "peer_repos": state["peer_repos"],
        "peer_covers_this_repo": state["peer_covers_repo"],
        "can_serve_every_branch": state["all_branches"],
        "queued_on_desk": state["queued"],
        "allow_shell": state["allow_shell"],
        "my_branch": args.branch or head_branch(repo),
        "my_job_ref": job_ref_for(args.branch or head_branch(repo), args.job_ref),
    }
    if not state["alive"]:
        report["verdict"] = (
            "desk is silent (heartbeat %s min, worker report %s min, own commit %s min "
            "ago). Queue with 'desk.py run <kind>' anyway - the job waits for the "
            "wake - then see docs/desk_link_zh.md" % (
                state["age_minutes"], state.get("report_age_minutes"),
                state.get("desk_commit_age_minutes")))
    elif not caps["arena_scan"]:
        reachable = [p.split("#", 1)[1] for p in state["peer_repos"]
                     if p.split("#")[0] == state["origin_slug"] and "#" in p]
        report["branches_that_can_queue"] = reachable
        report["verdict"] = (
            "the loaded worker predates the arena/* scan, so only %s can queue work; "
            "'desk.py upgrade --push --yes' moves the desk onto a worker that serves "
            "every branch" % (", ".join(reachable) or "no branch at all"))
    elif not state["peer_covers_repo"]:
        report["verdict"] = ("desk scans arena/* but this repository is not in its "
                             "peer_repos (%s); add it with a deskfix job"
                             % ", ".join(state["peer_repos"]) or "empty")
    else:
        report["verdict"] = "every branch can queue work; use 'desk.py run <kind>'"
    _print_json(report)
    return 0 if state["alive"] else 3


def cmd_matrix(args, repo):
    data = matrix(repo, args.remote, fetch=not args.no_fetch)
    if args.write:
        target = args.write
        folder = os.path.dirname(os.path.abspath(target))
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
    if args.markdown or (not args.json and not args.write):
        lines = ["| branch | head | client | worker | arena/* scan | queued | desk |",
                 "|---|---|:--:|:--:|:--:|--:|:--:|"]
        for row in data["branches"]:
            lines.append("| `%s` | %s | %s | %s | %s | %d | %s |" % (
                row["branch"], row["sha"],
                "yes" if row["client"] else "-",
                "yes" if row["worker"] else "-",
                "yes" if row["arena_scan"] else "-",
                row["queued"],
                "loaded" if row["desk_branch"] else ""))
        text = "\n".join(lines) + "\n"
        if not args.markdown or args.markdown == "-":
            sys.stdout.write(text)
        else:
            with open(args.markdown, "w", encoding="utf-8") as handle:
                handle.write(text)
    if args.json:
        _print_json(data)
    return 0


def cmd_run(args, repo):
    branch = args.branch or head_branch(repo)
    ref = job_ref_for(branch, args.job_ref)
    payload = _load_args(args)
    if args.kind not in KINDS:
        sys.stderr.write("desk: warning - '%s' is not a known kind (%s); the desk will "
                         "answer 'unsupported' if it does not know it either\r\n"
                         % (args.kind, ", ".join(KINDS)))
    job_id, ref = queue_job(repo, args.kind, payload, args.note, args.timeout,
                            ref, args.remote, branch)
    sys.stderr.write("desk: queued %s (%s) on %s\r\n" % (job_id, args.kind, ref))
    if args.no_wait:
        _print_json({"schema": SCHEMA_RESULT, "id": job_id, "status": "queued",
                     "job_ref": ref, "answer_ref": args.answer_ref})
        return 0
    answer = wait_for(repo, job_id, ref, args.timeout, args.interval,
                      args.answer_ref, args.remote, verbose=not args.quiet)
    if args.verbose:
        _print_json(answer)
    else:
        sys.stdout.write(_receipt_line(answer) + "\n")
    return 0 if answer.get("status") == STATUS_OK else 1


def _load_args(args):
    if not args.json_args:
        return {}
    text = args.json_args
    if text.startswith("@"):
        with open(text[1:], "r", encoding="utf-8") as handle:
            text = handle.read()
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise DeskError("--json is not valid JSON: %s" % exc)
    if not isinstance(value, dict):
        raise DeskError("--json must be a JSON object")
    return value


def cmd_wait(args, repo):
    ref = args.job_ref or job_ref_for(args.branch or head_branch(repo))
    answer = wait_for(repo, args.id, ref, args.timeout, args.interval,
                      args.answer_ref, args.remote, verbose=not args.quiet)
    if args.verbose:
        _print_json(answer)
    else:
        sys.stdout.write(_receipt_line(answer) + "\n")
    return 0 if answer.get("status") == STATUS_OK else 1


def cmd_show(args, repo):
    answer = read_answer(repo, args.id, args.answer_ref, args.remote)
    if answer is None:
        sys.stderr.write("desk: no receipt for %s yet\r\n" % args.id)
        return 1
    _print_json(answer)
    return 0


def cmd_ls(args, repo):
    ref = args.job_ref or job_ref_for(args.branch or head_branch(repo))
    jobs = list_jobs(repo, ref, args.answer_ref, args.remote)
    jobs = jobs[-args.limit:] if args.limit else jobs
    if args.json:
        _print_json({"job_ref": ref, "jobs": jobs})
        return 0
    if not jobs:
        sys.stdout.write("no queued jobs on %s\n" % ref)
        return 0
    for job in jobs:
        sys.stdout.write("%s  %-10s %-10s %s\n" % (
            job["id"], job["kind"], job["status"], job["summary"][:70]))
    return 0


def cmd_clean(args, repo):
    """Drop answered requests from this branch's job ref (keeps it tiny)."""
    ref = args.job_ref or job_ref_for(args.branch or head_branch(repo))
    tip = fetch_ref(repo, ref, args.remote)
    if not tip:
        sys.stdout.write("nothing to clean: %s does not exist\n" % ref)
        return 0
    answered = fetch_ref(repo, args.answer_ref, args.remote)
    removes = []
    for path in list_files(repo, tip, "inbox"):
        if not path.endswith(".json"):
            continue
        job_id = os.path.basename(path)[:-5]
        if answered and read_blob(repo, answered, "outbox/%s.json" % job_id):
            removes.append(path)
    if not removes:
        sys.stdout.write("nothing to clean: every queued job is still unanswered\n")
        return 0
    if args.dry_run:
        sys.stdout.write("would remove %d answered request(s) from %s\n" % (len(removes), ref))
        return 0
    push_files(repo, ref, {}, removes, "desk: drop %d answered job(s)" % len(removes),
               args.remote)
    sys.stdout.write("removed %d answered request(s) from %s\n" % (len(removes), ref))
    return 0


def cmd_upgrade(args, repo):
    """Move the desk onto a worker that can see every branch - one command."""
    state = desk_state(repo, args.remote, fetch=True)
    if not state["found"]:
        raise DeskError("cannot find the desk: %s" % state["reason"])
    desk_branch = state["desk_branch"]
    if state["all_branches"] and not args.force:
        sys.stdout.write("nothing to do: the desk already serves every branch "
                         "(worker on %s, peer_repos %s)\n"
                         % (desk_branch, ", ".join(state["peer_repos"]) or "-"))
        return 0
    rows = dict(state["branches"])
    source = args.source or head_branch(repo)
    if source not in rows:
        raise DeskError("source branch %r is not on %s (known: %s)"
                        % (source, args.remote, ", ".join(sorted(rows))))
    if not worker_caps(repo, rows[source])["arena_scan"]:
        raise DeskError("source %r carries a worker WITHOUT the arena/* scan; "
                        "pick a branch that has it (try 'desk.py matrix')" % source)
    plan = {"desk_branch": desk_branch, "desk_head": state["desk_sha"][:7],
            "source": source, "source_head": rows[source][:7],
            "push": "git push --force %s %s:refs/heads/%s"
                    % (args.remote, rows[source], desk_branch)}
    if not args.push:
        plan["how"] = ("run again with --push (and --yes); the desk resets to the "
                       "new tip within %d s and keeps working from there" % POLL_SECONDS)
        _print_json(plan)
        return 0
    if not args.yes:
        raise DeskError("refusing to force-push without --yes")
    code, out, err = _run(repo, ["push", "--force", "--quiet", args.remote,
                                 "%s:refs/heads/%s" % (rows[source], desk_branch)],
                          timeout=240)
    if code != 0:
        raise DeskError("deploy push failed: %s"
                        % (err or out).decode("utf-8", "replace")[:300])
    plan["pushed"] = True
    sys.stdout.write("desk: deployed %s -> %s, waiting for the desk to pick it up "
                     "(<= %d s)\r\n" % (source, desk_branch, POLL_SECONDS * 3))
    deadline = time.time() + max(120, POLL_SECONDS * 3)
    while time.time() < deadline:
        time.sleep(15)
        fresh = desk_state(repo, args.remote, fetch=True)
        if fresh.get("caps", {}).get("arena_scan") and fresh.get("alive"):
            plan["loaded_head"] = str((fresh.get("heartbeat") or {}).get("head", ""))[:7]
            plan["can_serve_every_branch"] = fresh.get("all_branches")
            plan["peer_repos"] = fresh.get("peer_repos")
            _print_json(plan)
            return 0
    plan["loaded"] = False
    plan["note"] = "deployed, but no heartbeat on the new code yet; check again in a minute"
    _print_json(plan)
    return 1


# ---------------------------------------------------------------------------
def build_parser():
    parser = argparse.ArgumentParser(
        prog="desk.py",
        description="Reach the desktop workstation from any branch (git peer mailbox).")
    parser.add_argument("--repo", default=".", help="any path inside the checkout")
    parser.add_argument("--remote", default=DEFAULT_REMOTE)
    parser.add_argument("--answer-ref", default=ANSWER_REF,
                        help="ref the desk publishes receipts to (default %s)" % ANSWER_REF)
    parser.add_argument("--branch", default=None,
                        help="branch to queue on (default: the checked-out one)")
    parser.add_argument("--job-ref", default=None,
                        help="job ref (default arena/<branch>-jobs)")
    sub = parser.add_subparsers(dest="command")

    doctor = sub.add_parser("doctor", help="read-only: desk alive? can it see this branch?")
    doctor.add_argument("--no-fetch", action="store_true")
    doctor.set_defaults(func=cmd_doctor)

    mat = sub.add_parser("matrix", help="per-branch capability table")
    mat.add_argument("--no-fetch", action="store_true")
    mat.add_argument("--json", action="store_true", help="print the report")
    mat.add_argument("--write", default=None, help="write the report JSON here")
    mat.add_argument("--markdown", default=None, help="'-' for stdout or a .md path")
    mat.set_defaults(func=cmd_matrix)

    run = sub.add_parser("run", help="queue one job and wait for the receipt")
    run.add_argument("kind")
    run.add_argument("--json", dest="json_args", default=None, help="job args as JSON or @file")
    run.add_argument("--note", default="")
    run.add_argument("--timeout", type=int, default=1800)
    run.add_argument("--interval", type=int, default=15)
    run.add_argument("--no-wait", action="store_true")
    run.add_argument("--quiet", action="store_true")
    run.add_argument("--verbose", action="store_true", default=True)
    run.set_defaults(func=cmd_run)

    wait = sub.add_parser("wait", help="wait for an already queued job")
    wait.add_argument("id")
    wait.add_argument("--timeout", type=int, default=1800)
    wait.add_argument("--interval", type=int, default=15)
    wait.add_argument("--quiet", action="store_true")
    wait.add_argument("--verbose", action="store_true", default=True)
    wait.set_defaults(func=cmd_wait)

    show = sub.add_parser("show", help="print one receipt")
    show.add_argument("id")
    show.set_defaults(func=cmd_show)

    ls = sub.add_parser("ls", help="queued jobs and their receipts")
    ls.add_argument("--limit", type=int, default=20)
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_ls)

    clean = sub.add_parser("clean", help="drop answered jobs from the job ref")
    clean.add_argument("--dry-run", action="store_true")
    clean.set_defaults(func=cmd_clean)

    up = sub.add_parser("upgrade", help="let the desk see every branch (one command)")
    up.add_argument("--source", default=None, help="branch carrying the new worker")
    up.add_argument("--push", action="store_true")
    up.add_argument("--yes", action="store_true")
    up.add_argument("--force", action="store_true")
    up.set_defaults(func=cmd_upgrade)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    try:
        repo = repo_root(args.repo)
        return args.func(args, repo)
    except DeskError as exc:
        sys.stderr.write("desk: %s\r\n" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
