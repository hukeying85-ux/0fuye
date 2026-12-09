"""Live desktop bridge and workspace archive helpers for Arena Console.

Only git-backed evidence and the repository's existing desk.py protocol are
used here.  Remote fetches update remote-tracking refs only; dispatch queues a
bounded job through desk.py and never runs an arbitrary shell command.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time

from . import data

ROOT = data.ROOT
DATA = data.DATA
CHAT_DIR = os.path.join(DATA, "chats")
REMOTE = "origin"
MAILBOX_REF = "origin/hub/mailbox"
DESK_SCRIPT = os.path.join(ROOT, "tools", "desk.py")
GPU_POLICY_PATH = os.path.join(ROOT, "DESKTOP-DOWN-HOLD-GPU.md")

GPU_HOLD_KINDS = {"video", "comfy", "comic", "gmx", "pipeline"}
GPU_OVERRIDE_PHRASE = "OVERRIDE GPU HOLD"
SAFE_DISPATCH = {"ping", "selfcheck", "deskdiag", "files"}
CHAT_ID_RE = re.compile(r"^\d{8}T\d{6}-[0-9a-f]{4,16}$")
JOB_ID_RE = re.compile(r"^\d{8}T\d{6}-[A-Za-z0-9]{4,16}$")

_refresh_lock = threading.Lock()
_chat_lock = threading.Lock()
_refresh_at = 0.0
_refresh_result = {"ok": False, "refreshed_at": None, "error": "not refreshed"}
_desk_cache = None
_desk_cache_at = 0.0
_queue_cache = None
_queue_cache_at = 0.0


class DispatchError(ValueError):
    def __init__(self, message, status=400, payload=None):
        super().__init__(message)
        self.status = status
        self.payload = payload or {}


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _run_git(*args, timeout=90):
    try:
        proc = subprocess.run(["git", *args], cwd=ROOT, capture_output=True,
                              text=True, timeout=timeout)
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", str(exc)


def refresh_remote(force=False):
    """Refresh every arena ref and hub/mailbox without touching the worktree."""
    global _refresh_at, _refresh_result, _desk_cache, _queue_cache
    now = time.monotonic()
    if not force and _refresh_at and now - _refresh_at < 12:
        return dict(_refresh_result)
    with _refresh_lock:
        now = time.monotonic()
        if not force and _refresh_at and now - _refresh_at < 12:
            return dict(_refresh_result)
        code, out, err = _run_git(
            "fetch", "--quiet", "--no-tags", REMOTE,
            "+refs/heads/arena/*:refs/remotes/origin/arena/*",
            "+refs/heads/hub/mailbox:refs/remotes/origin/hub/mailbox",
            timeout=120,
        )
        _refresh_at = time.monotonic()
        _refresh_result = {
            "ok": code == 0,
            "refreshed_at": _now(),
            "error": "" if code == 0 else ((err or out).strip()[-500:]),
        }
        _desk_cache = None
        _queue_cache = None
        return dict(_refresh_result)


def _remote_arena_refs():
    code, out, _ = _run_git(
        "for-each-ref", "--format=%(refname:short) %(objectname)",
        "refs/remotes/origin/arena",
    )
    refs = []
    if code != 0:
        return refs
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].startswith("origin/arena/"):
            refs.append((parts[0][len("origin/"):], parts[1]))
    return sorted(refs)


def _tree_paths(ref, prefix):
    text = data._git("ls-tree", "-r", "--name-only", ref, prefix)
    return [line for line in text.splitlines() if line]


def _blob_text(ref, path):
    code, out, _ = _run_git("show", "%s:%s" % (ref, path), timeout=30)
    return out if code == 0 else None


def _blob_json(ref, path):
    raw = _blob_text(ref, path)
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _parse_stdout_json(text):
    start = text.find("{")
    if start < 0:
        return None
    try:
        return json.loads(text[start:])
    except ValueError:
        return None


def _latest_ping(recent=None, report_age=None):
    # A local mailbox-recent file can be several days old while another branch
    # supplies the current heartbeat. Ignore it unless its worker report itself
    # is fresh; the receipt index has the latest published ping otherwise.
    if not isinstance(report_age, (int, float)) or report_age > 75:
        recent = []
    rows = data.receipts().get("receipts", [])
    pings = [row for row in rows if row.get("kind") == "ping" and row.get("id")]
    pings.sort(key=lambda row: (row.get("finished") or row.get("started") or "", row["id"]))
    ids = []
    for row in (recent or []):
        if isinstance(row, dict) and row.get("kind") == "ping" and row.get("id"):
            ids.append(str(row["id"]))
    ids.extend(str(row["id"]) for row in reversed(pings))
    seen = set()
    for job_id in ids:
        if job_id in seen or not JOB_ID_RE.fullmatch(job_id):
            continue
        seen.add(job_id)
        doc = _blob_json(MAILBOX_REF, "outbox/%s.json" % job_id)
        if doc:
            detail = doc.get("detail") if isinstance(doc.get("detail"), dict) else {}
            lan = detail.get("lan") if isinstance(detail.get("lan"), list) else []
            tailscale = next((ip for ip in lan if str(ip).startswith("100.")), None)
            return {
                "id": doc.get("id", job_id),
                "status": doc.get("status"),
                "finished_at": doc.get("finished_at"),
                "summary": doc.get("summary", ""),
                "detail": detail,
                "tailscale_ip": tailscale,
            }
    return None


def live_desk(force=False):
    """Run desk.py doctor against freshly fetched refs, plus live status artifacts."""
    global _desk_cache, _desk_cache_at
    if not force and _desk_cache is not None and time.monotonic() - _desk_cache_at < 12:
        return json.loads(json.dumps(_desk_cache))
    refresh = refresh_remote(force=force)
    try:
        proc = subprocess.run(
            [sys.executable, DESK_SCRIPT, "--repo", ROOT, "doctor", "--no-fetch"],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        doctor = _parse_stdout_json(proc.stdout) or {}
        if not doctor:
            result = {"ok": False, "error": (proc.stderr or proc.stdout or "desk.py doctor returned no JSON")[-500:]}
        else:
            result = {"ok": True, **doctor}
            branch = str(doctor.get("desk_branch") or "")
            if branch and re.fullmatch(r"arena/[A-Za-z0-9._/-]+", branch):
                ref = "origin/" + branch
                result["heartbeat"] = _blob_json(ref, "results/status/hub_heartbeat.json") or {}
                result["selfheal"] = _blob_json(ref, "results/status/desk_selfheal.json") or {}
                worker = _blob_json(ref, "results/status/hub_mailbox.json") or {}
                # Avoid sending the lifetime attempts ledger and full logs to
                # the browser; retain the peer order needed by the inspector.
                result["worker"] = {
                    "generated_at": worker.get("generated_at"),
                    "state": worker.get("state"),
                    "queued": worker.get("queued"),
                    "max_jobs": worker.get("max_jobs"),
                    "allow_shell": worker.get("allow_shell"),
                    "peer_repos": worker.get("peer_repos") or [],
                    "peers": worker.get("peers") or [],
                    "peer_ref_scheduler": worker.get("peer_ref_scheduler", "alphabetical"),
                    "peer_ref_rotation": worker.get("peer_ref_rotation") or {},
                    "processed": worker.get("processed") or [],
                    "recent": worker.get("recent") or [],
                }
                script = _blob_text(ref, "skills/cgmd-hub/runner/Invoke-CgmdMailbox.ps1") or ""
                result["scheduler"] = ("least-recently-scanned"
                                        if "peer-ref-rotation.json" in script
                                        else "alphabetical")
                result["selfcheck"] = _blob_json(ref, "results/status/desktop_selfcheck.json") or {}
            else:
                result["heartbeat"] = {}
                result["selfheal"] = {}
                result["worker"] = {}
                result["scheduler"] = "unknown"
                result["selfcheck"] = data.selfcheck()
            result["latest_ping"] = _latest_ping((result.get("worker") or {}).get("recent"),
                                                result.get("worker_report_age_minutes"))
        result["refresh"] = refresh
        result["checked_at"] = _now()
    except (OSError, subprocess.SubprocessError) as exc:
        result = {"ok": False, "error": str(exc)[:500], "refresh": refresh,
                  "checked_at": _now()}
    _desk_cache = result
    _desk_cache_at = time.monotonic()
    return json.loads(json.dumps(result))


def _stamp_order(text):
    """Lexical order works for normalized ISO stamps; missing stamps sort first."""
    return str(text or "")


def _age_minutes(stamp):
    if not stamp:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return round((dt.datetime.now(dt.timezone.utc) - parsed.astimezone(dt.timezone.utc)).total_seconds() / 60, 1)
    except (TypeError, ValueError, OverflowError):
        return None


def queue_snapshot(force=False):
    """All pending arena/* mailbox items, ranked as the loaded worker will scan."""
    global _queue_cache, _queue_cache_at
    if not force and _queue_cache is not None and time.monotonic() - _queue_cache_at < 10:
        return json.loads(json.dumps(_queue_cache))
    refresh = refresh_remote(force=force)
    refs = _remote_arena_refs()
    mailbox_tip = "origin/hub/mailbox"
    outbox_paths = set(_tree_paths(mailbox_tip, "outbox/"))
    receipt_rows = {str(row.get("id")): row for row in data.receipts().get("receipts", [])
                    if row.get("id")}
    desk = live_desk(force=False)
    worker = desk.get("worker") or {}
    scheduler = desk.get("scheduler") or "unknown"
    worker_branch = desk.get("desk_branch")
    rotation = worker.get("peer_ref_rotation") or {}
    peer_entries = worker.get("peers") or []
    own_peer = next((p for p in peer_entries
                     if str(p.get("peer", "")).split("#", 1)[0].lower()
                     == "hukeying85-ux/0fuye"), None)
    peer_label = str((own_peer or {}).get("peer") or "")
    reported_refs = [str(ref) for ref in ((own_peer or {}).get("refs") or [])]
    reported_rank = {ref: index for index, ref in enumerate(reported_refs)}
    report_age = desk.get("worker_report_age_minutes")
    report_fresh = isinstance(report_age, (int, float)) and report_age <= 5

    branch_rows = []
    pending_jobs = []
    for branch, sha in refs:
        paths = [p for p in _tree_paths("origin/" + branch, "inbox/")
                 if p.startswith("inbox/") and p.endswith(".json")]
        pending = []
        for path in sorted(paths):
            job_id = os.path.basename(path)[:-5]
            if "outbox/%s.json" % job_id in outbox_paths:
                continue
            request = _blob_json("origin/" + branch, path) or {}
            created = str(request.get("created_at") or "")
            item = {
                "id": job_id,
                "kind": str(request.get("kind") or "unknown"),
                "branch": branch,
                "job_ref": branch,
                "queued_at": created,
                "note": str(request.get("note") or "")[:240],
                "from": str(request.get("from") or "unknown"),
                "args": request.get("args") if isinstance(request.get("args"), dict) else {},
                "status": "queued",
                "age_minutes": _age_minutes(created),
                "receipt": receipt_rows.get(job_id),
            }
            pending.append(item)
        branch_rows.append({
            "branch": branch,
            "sha": sha[:10],
            "inbox_files": len(paths),
            "pending_count": len(pending),
            "raw_pending_count": len(pending),
            "duplicate_count": 0,
            "ledgered_count": 0,
            "jobs": pending,
        })

    # A report is fresh enough to predict the next poll only within the peer
    # ref-cache window (5 min). Older reports still show useful history, but do
    # not prove the order of the queue the desktop can see right now.
    current_branches = {row["branch"] for row in branch_rows}
    complete_report = bool(reported_rank) and current_branches.issubset(set(reported_rank))
    order_report_fresh = bool(report_fresh and complete_report)
    unreported = sorted(current_branches - set(reported_rank))
    order_confidence = "provisional"
    order_source = "lexicographic fallback"
    if scheduler == "least-recently-scanned" and peer_label and rotation and order_report_fresh:
        for branch_row in branch_rows:
            key = peer_label + "|" + branch_row["branch"]
            branch_row["rotation_at"] = str(rotation.get(key) or "")
            branch_row["worker_scanned"] = True
        branch_rows.sort(key=lambda row: (_stamp_order(row.get("rotation_at")), row["branch"]))
        order_confidence = "reported"
        order_source = "worker peer-ref rotation map"
    elif scheduler == "alphabetical" and order_report_fresh:
        for branch_row in branch_rows:
            branch_row["worker_scanned"] = True
        branch_rows.sort(key=lambda row: (reported_rank[row["branch"]], row["branch"]))
        order_confidence = "reported"
        order_source = "worker latest ref order"
    else:
        if scheduler == "least-recently-scanned" and reported_rank:
            branch_rows.sort(key=lambda row: (
                0 if row["branch"] in reported_rank else 1,
                reported_rank.get(row["branch"], 10**9),
                row["branch"],
            ))
            order_source = "stale worker ref order; rotation not confirmed"
        elif scheduler == "alphabetical":
            branch_rows.sort(key=lambda row: row["branch"])
            order_source = "loaded worker code's alphabetical ref scan"
        elif reported_rank:
            branch_rows.sort(key=lambda row: (
                0 if row["branch"] in reported_rank else 1,
                reported_rank.get(row["branch"], 10**9),
                row["branch"],
            ))
            order_source = "stale worker report"
        else:
            branch_rows.sort(key=lambda row: row["branch"])
        for branch_row in branch_rows:
            branch_row["worker_scanned"] = (branch_row["branch"] in reported_rank
                                             if report_fresh else None)
    # The worker's ledger is keyed by job id, not by (branch, job id).  Forked
    # branches often carry the same inbox files; only the first occurrence in
    # actual scan order can run.  Mark later copies as shadowed instead of
    # inflating the actionable queue or promising multiple receipts.
    worker_seen = set()
    for item in (worker.get("processed") or []) + (worker.get("recent") or []):
        if isinstance(item, dict) and item.get("id"):
            worker_seen.add(str(item["id"]))
    seen_ids = {}
    duplicates = []
    pending_jobs = []
    for index, branch_row in enumerate(branch_rows, 1):
        branch_row["scan_order"] = index
        branch_row["jobs"].sort(key=lambda row: row["id"])
        effective = 0
        for job in branch_row["jobs"]:
            job["scan_order"] = index
            job_id = job["id"]
            if job_id in seen_ids:
                job["status"] = "shadowed_duplicate"
                job["effective"] = False
                job["duplicate_of"] = seen_ids[job_id]
                branch_row["duplicate_count"] += 1
                duplicates.append({"id": job_id, "kind": job.get("kind"),
                                   "queued_at": job.get("queued_at"),
                                   "branch": branch_row["branch"],
                                   "duplicate_of": seen_ids[job_id]})
            elif job_id in worker_seen:
                job["status"] = "worker_ledgered"
                job["effective"] = False
                job["duplicate_of"] = "desktop worker ledger"
                seen_ids[job_id] = branch_row["branch"]
                branch_row["ledgered_count"] += 1
            else:
                job["effective"] = True
                seen_ids[job_id] = branch_row["branch"]
                pending_jobs.append(job)
                effective += 1
        branch_row["pending_count"] = effective
    # Receive-PeerRefJobs uses Sort-Object Name inside each branch, so the
    # branch order is followed by the inbox filename/job id order.
    pending_jobs.sort(key=lambda row: (row["scan_order"], row["id"]))
    for index, job in enumerate(pending_jobs, 1):
        job["execution_order"] = index
    result = {
        "schema": "cgmd.queue.snapshot.v1",
        "generated_at": _now(),
        "fresh": bool(refresh.get("ok")),
        "refresh": refresh,
        "desk_branch": worker_branch,
        "scheduler": scheduler,
        "peer_label": peer_label or None,
        "branch_count": len(branch_rows),
        "pending_count": len(pending_jobs),
        "raw_pending_occurrences": sum(row["raw_pending_count"] for row in branch_rows),
        "shadowed_duplicates": duplicates,
        "branches": branch_rows,
        "jobs": pending_jobs,
        "reported_ref_count": len(reported_refs),
        "worker_report_age_minutes": report_age,
        "order_confidence": order_confidence,
        "order_source": order_source,
        "unreported_ref_branches": unreported,
        "unseen_ref_branches": [row["branch"] for row in branch_rows
                                 if row.get("worker_scanned") is False],
        "order_note": ("队列按桌面端 worker 的最近报告排序；每个分支内按 inbox 文件名排序。"
                       if order_confidence == "reported"
                       else ("这是预测顺序，不是实测执行顺序：桌面端 worker report 已过期或没有覆盖全部 refs；"
                             "当前代码规则为 %s。" % order_source)),
    }
    _queue_cache = result
    _queue_cache_at = time.monotonic()
    return json.loads(json.dumps(result))


def receipt_detail(job_id, force=True):
    if not JOB_ID_RE.fullmatch(str(job_id or "")):
        raise ValueError("invalid receipt id")
    if force:
        refresh_remote(force=True)
    result = _blob_json(MAILBOX_REF, "outbox/%s.json" % job_id)
    if result is None:
        return None
    # Guard the UI response from pathological log tails while preserving the
    # receipt's result fields and latest diagnostics.
    logs = result.get("logs_tail")
    if isinstance(logs, list) and len(logs) > 160:
        result["logs_tail"] = logs[-160:]
        result["logs_truncated"] = True
    return result


def drive_snapshot():
    root = os.path.join(DATA, "drive-root-20261208.json")
    return {
        "plan": data.drive_plan(),
        "root": data._read_json(root, {"items": []}),
        "read_only": True,
    }


def disk_snapshot():
    reclaim = os.path.join(DATA, "disk-reclaim.json")
    return {
        "facts": data.disk_facts(),
        "reclaim": data._read_json(reclaim, {"items": []}),
        "read_only": True,
        "note": "这是最近一次已保存的盘点快照；工作台不会删除或修改台式机文件。",
    }


def _valid_chat_id(chat_id):
    return bool(CHAT_ID_RE.fullmatch(str(chat_id or "")))


def _chat_path(chat_id):
    if not _valid_chat_id(chat_id):
        return None
    return os.path.join(CHAT_DIR, chat_id + ".json")


def _read_chat_file(chat_id):
    path = _chat_path(chat_id)
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def list_chats():
    os.makedirs(CHAT_DIR, exist_ok=True)
    rows = []
    for name in os.listdir(CHAT_DIR):
        if not name.endswith(".json"):
            continue
        chat_id = name[:-5]
        if not _valid_chat_id(chat_id):
            continue
        doc = _read_chat_file(chat_id)
        if not doc:
            continue
        messages = doc.get("messages") if isinstance(doc.get("messages"), list) else []
        last = messages[-1] if messages and isinstance(messages[-1], dict) else {}
        rows.append({
            "id": chat_id,
            "title": str(doc.get("title") or "(untitled)"),
            "tags": doc.get("tags") if isinstance(doc.get("tags"), list) else [],
            "created_at": doc.get("created_at"),
            "updated_at": doc.get("updated_at"),
            "message_count": len(messages),
            "committed": bool(doc.get("git_commit")),
            "preview": str(last.get("text") or "")[:180],
        })
    rows.sort(key=lambda row: (str(row.get("updated_at") or ""), row["id"]), reverse=True)
    return rows


def get_chat(chat_id):
    if not _valid_chat_id(chat_id):
        raise ValueError("invalid chat id")
    return _read_chat_file(chat_id)


def _clean_message(message):
    if not isinstance(message, dict):
        raise ValueError("each message must be an object")
    role = str(message.get("role") or "user").strip().lower()
    if role not in {"user", "assistant", "system", "tool"}:
        raise ValueError("role must be user, assistant, system, or tool")
    text = str(message.get("text") or "")
    if len(text) > 40000:
        raise ValueError("message exceeds 40000 characters")
    if not text.strip():
        raise ValueError("message text cannot be empty")
    return {"role": role, "text": text, "at": str(message.get("at") or _now())[:40]}


def save_chat(payload):
    """Create a new archive or append one/many messages to an existing one."""
    if not isinstance(payload, dict):
        raise ValueError("request body must be an object")
    action = str(payload.get("action") or ("append" if payload.get("id") else "create"))
    if action not in {"create", "append"}:
        raise ValueError("action must be create or append")
    incoming = payload.get("messages")
    if incoming is None:
        incoming = [payload["message"]] if isinstance(payload.get("message"), dict) else []
    if not isinstance(incoming, list):
        raise ValueError("messages must be a list")
    clean = [_clean_message(message) for message in incoming]
    if len(clean) > 200:
        raise ValueError("a single save can contain at most 200 messages")

    with _chat_lock:
        os.makedirs(CHAT_DIR, exist_ok=True)
        if action == "create":
            chat_id = ""
            for _ in range(8):
                now = dt.datetime.now(dt.timezone.utc)
                candidate = now.strftime("%Y%m%dT%H%M%S-") + secrets.token_hex(2)
                if not os.path.exists(_chat_path(candidate)):
                    chat_id = candidate
                    break
            if not chat_id:
                raise ValueError("could not allocate a unique chat id")
            existing = None
        else:
            chat_id = str(payload.get("id") or "")
            path = _chat_path(chat_id)
            existing = _read_chat_file(chat_id) if path else None
            if not path:
                raise ValueError("invalid chat id")
            if existing is None:
                raise FileNotFoundError("chat not found")
            if not clean:
                raise ValueError("append requires at least one message")

        now_text = _now()
        existing_messages = (existing or {}).get("messages") or []
        if len(existing_messages) + len(clean) > 400:
            raise ValueError("chat archive is limited to 400 messages; export it before continuing")
        title = str(payload.get("title") or (existing or {}).get("title") or "(untitled)").strip()
        title = title[:200] or "(untitled)"
        tags_in = payload.get("tags", (existing or {}).get("tags") or [])
        if not isinstance(tags_in, list):
            raise ValueError("tags must be a list")
        tags = [str(tag).strip()[:40] for tag in tags_in[:12] if str(tag).strip()]
        doc = {
            "schema": "arena.chat.v1",
            "id": chat_id,
            "title": title,
            "tags": tags,
            "created_at": (existing or {}).get("created_at") or now_text,
            "updated_at": now_text,
            "git_commit": None if clean else (existing or {}).get("git_commit"),
            "messages": existing_messages + clean,
        }
        path = _chat_path(chat_id)
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(doc, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        return doc


def dispatch_job(payload):
    """Queue one known, bounded desktop job; reject arbitrary command payloads."""
    if not isinstance(payload, dict):
        raise DispatchError("request body must be an object")
    kind = str(payload.get("kind") or "").strip().lower()
    override = payload.get("override_gpu_hold") is True
    confirmation = str(payload.get("confirmation") or "").strip()
    reason = str(payload.get("override_reason") or "").strip()[:240]

    if kind in GPU_HOLD_KINDS:
        try:
            with open(GPU_POLICY_PATH, encoding="utf-8") as handle:
                policy_text = handle.read().lower()
        except OSError:
            policy_text = ""
        if not policy_text or kind not in re.findall(r"[a-z][a-z0-9_-]*", policy_text):
            raise DispatchError("GPU hold policy is missing or does not list this kind; refusing dispatch",
                               status=503, payload={"policy": "DESKTOP-DOWN-HOLD-GPU.md"})
        if not (override and confirmation == GPU_OVERRIDE_PHRASE and reason):
            raise DispatchError(
                "GPU work is held by DESKTOP-DOWN-HOLD-GPU.md. To override explicitly, "
                "provide override_gpu_hold=true, the exact confirmation phrase, and a reason.",
                status=423,
                payload={"blocked": True, "policy": "DESKTOP-DOWN-HOLD-GPU.md",
                         "kinds": sorted(GPU_HOLD_KINDS), "confirmation_phrase": GPU_OVERRIDE_PHRASE},
            )
        # Require the live desk report to advertise the kind; an explicit
        # override must not turn into a blind queue of unsupported GPU work.
        worker_kinds = (live_desk().get("worker_caps") or {}).get("kinds") or []
        if kind not in worker_kinds:
            raise DispatchError("the loaded desktop worker does not advertise this job kind", status=422)
    elif kind not in SAFE_DISPATCH:
        raise DispatchError("only ping, selfcheck, deskdiag, and files survey are enabled", status=422)

    if kind == "files":
        args = {"action": "survey"}
    else:
        args = {}
    note = str(payload.get("note") or "").strip()[:240]
    note_parts = ["Arena Console explicit GPU override" if kind in GPU_HOLD_KINDS
                  else "Arena Console CPU-safe dispatch"]
    if note:
        note_parts.append(note)
    if kind in GPU_HOLD_KINDS:
        note_parts.append("GPU hold override: " + reason)
    timeout_s = 900 if kind in {"selfcheck", "files"} else 300
    command = [sys.executable, DESK_SCRIPT, "--repo", ROOT, "run", kind,
               "--json", json.dumps(args, ensure_ascii=False, separators=(",", ":")),
               "--note", " | ".join(note_parts), "--timeout", str(timeout_s), "--no-wait"]
    try:
        proc = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DispatchError("desk.py could not queue the job: %s" % str(exc)[:300], status=502)
    result = _parse_stdout_json(proc.stdout)
    if proc.returncode != 0 or not isinstance(result, dict) or not result.get("id"):
        detail = (proc.stderr or proc.stdout or "desk.py returned no job id").strip()[-500:]
        raise DispatchError("desk.py queue failed: " + detail, status=502)
    return {"ok": True, **result, "kind": kind, "queued_at": _now(), "args": args}
