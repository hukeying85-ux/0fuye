"""数据层：只读仓库里已存在的证据文件，不编数字。"""
from __future__ import annotations
import json, os, re, subprocess, datetime as dt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DESK = os.path.join(ROOT, "arena-desk")
DATA = os.path.join(DESK, "data")


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default if default is not None else {}


def _git(*args):
    try:
        r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=30)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


# ---------------------------------------------------------------- sources
def conversations():
    return _read_json(os.path.join(DATA, "conversations.json"), {"sessions": []})


def prompts():
    return _read_json(os.path.join(DATA, "prompt-ledger.json"), {"items": []})


def repos():
    return _read_json(os.path.join(DATA, "repos.json"), {})


def disk_facts():
    return _read_json(os.path.join(DATA, "disk-facts.json"), {})


def drive_plan():
    return _read_json(os.path.join(DATA, "drive-plan.json"), {})


# ---------------------------------------------------------------- skills
SKILL_GLOBS = (("skills/", ""), ("arena-desk/skills/", "arena-desk/"))


def _frontmatter(text):
    meta = {}
    if not text.startswith("---"):
        return meta, text
    end = text.find("\n---", 3)
    if end < 0:
        return meta, text
    for line in text[3:end].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, text[end + 4:]


def _branches():
    out = _git("branch", "-r", "--format=%(refname:short)")
    return [b for b in out.split() if b and "HEAD" not in b]


def collect_skills():
    """扫所有远端分支里的 skills/*/SKILL.md，取每个 skill 最新的一份。

    这正是「没读完历史会话」的补救：技能散落在 14 条分支上，这里一次收齐。
    """
    found = {}
    for branch in _branches():
        tree = _git("ls-tree", "-r", "--name-only", branch)
        for path in tree.splitlines():
            m = re.match(r"^(arena-desk/)?skills/([^/]+)/(SKILL\.md|README\.md)$", path)
            if not m:
                continue
            name, fname = m.group(2), m.group(3)
            if fname == "README.md" and name + "/SKILL.md" in tree:
                continue
            date = _git("log", "-1", "--format=%cs", branch, "--", path).strip()
            commit = _git("log", "-1", "--format=%h", branch, "--", path).strip()
            cur = found.get(name)
            if cur and date <= cur["date"]:
                continue
            body = _git("show", "%s:%s" % (branch, path))
            meta, rest = _frontmatter(body)
            found[name] = {
                "name": name,
                "title": meta.get("name", name),
                "description": meta.get("description", ""),
                "date": date,
                "commit": commit,
                "branch": branch,
                "path": path,
                "chars": len(body),
                "body": body,
                "heading": (rest.strip().splitlines() or [""])[0].lstrip("# ").strip(),
            }
    return sorted(found.values(), key=lambda s: (s["path"].startswith("arena-desk"), s["name"]))


# ---------------------------------------------------------------- derived views
def ledger_rows():
    rows = []
    for s in conversations().get("sessions", []):
        for job in s.get("jobs", []):
            rows.append({
                "session": s.get("session"),
                "branch": s.get("branch"),
                "id": job.get("id"),
                "kind": job.get("kind"),
                "state": job.get("state") or job.get("status"),
                "queued": job.get("created_at") or job.get("queued_at"),
                "answered": job.get("answered_at"),
                "summary": (job.get("summary") or "")[:160],
            })
    return rows


def open_questions():
    """把「说过但没做完」的事挑出来：提示词状态里带未完成字样的，加上还没回执的工单。"""
    out = []
    for p in prompts().get("items", []):
        status = str(p.get("status") or "")
        if any(k in status for k in ("未执行", "部分", "未完成", "计划", "待", "需")):
            out.append({"from": "prompt " + p["id"], "ask": p.get("ask"),
                        "status": status, "next": p.get("repro"), "skill": p.get("skill")})
    live = {"queued", "running", "hold", "held", "pending"}
    for row in ledger_rows():
        if (row.get("state") or "").lower() in live:
            out.append({"from": "job " + str(row["id"]), "ask": row.get("kind"),
                        "status": "未回执（" + str(row.get("state")) + "）",
                        "next": "python3 tools/desk.py status " + str(row["id"]), "skill": None})
    return out


def overview():
    conv = conversations()
    sessions = conv.get("sessions", [])
    jobs = ledger_rows()
    skills = collect_skills()
    return {
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "sessions": len(sessions),
        "jobs": len(jobs),
        "receipts": conv.get("summary", {}).get("receipts_in_mailbox"),
        "prompts": len(prompts().get("items", [])),
        "skills": len(skills),
        "skill_branches": len({s["branch"] for s in skills}),
        "open": len(open_questions()),
        "kinds": conv.get("summary", {}).get("by_kind") or {},
        "by_status": conv.get("summary", {}).get("by_status") or {},
        "orphans": conv.get("summary", {}).get("orphan_receipts"),
        "head": _git("log", "-1", "--format=%h %cs %s").strip(),
        "branch": _git("rev-parse", "--abbrev-ref", "HEAD").strip(),
    }
