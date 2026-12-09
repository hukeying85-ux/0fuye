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


def receipts():
    return _read_json(os.path.join(DATA, "receipts-index.json"),
                      {"receipts": [], "count": 0, "by_status": {}, "by_kind": {}})


def last_success():
    """每类任务最后一次成功 / 最后一次失败：判断「坏了多久」。"""
    out = {}
    for r in receipts().get("receipts", []):
        k = r.get("kind") or "unknown"
        slot = out.setdefault(k, {"ok": 0, "fail": 0, "last_ok": None, "last_fail": None,
                                 "last_ok_id": None, "last_error": ""})
        stamp = r.get("finished") or r.get("started") or ""
        if r.get("status") == "ok":
            slot["ok"] += 1
            if not slot["last_ok"] or stamp > slot["last_ok"]:
                slot["last_ok"], slot["last_ok_id"] = stamp, r.get("id")
        elif r.get("status") in ("fail", "error", "timeout"):
            slot["fail"] += 1
            if not slot["last_fail"] or stamp > slot["last_fail"]:
                slot["last_fail"] = stamp
                slot["last_error"] = (r.get("summary") or "")[:160]
    return dict(sorted(out.items(), key=lambda kv: -(kv[1]["ok"] + kv[1]["fail"])))


def grants():
    return _read_json(os.path.join(ROOT, "skills", "cgmd-hub", "config", "cgmd_hub_allow.json"),
                      {"grants": []})


def repair_plan():
    """把「坏了很久的东西」变成一条条可执行的修复项，按可远程修复排序。"""
    plan = []
    ls = last_success()
    dfx = ls.get("deskfix") or {}
    if (dfx.get("fail") or 0) > (dfx.get("ok") or 0):
        plan.append({
            "id": "panel",
            "title": "Arena Desk 面板起不来（近 260 次 deskfix 都挂在同一处）",
            "evidence": "最后一次失败 %s：%s" % (dfx.get("last_fail") or "—",
                                              dfx.get("last_error") or ""),
            "why": "panel_attempts 的最后一句是 nothing listening on 18765 or 8765 —— pythonw 起了但进程立刻退出。",
            "steps": [
                "deskdiag 拿 tasks / session / desk_root 现状",
                "shell: 在 18765 端口上启动并记录 stderr（pythonw 没有窗口，必须落日志）",
            ],
            "auto": False,
        })
    sc = ls.get("selfcheck") or {}
    if not sc.get("last_ok"):
        plan.append({
            "id": "selfcheck",
            "title": "selfcheck 从没被记成 ok（18 次全是 fail，但摘要写的是 0 fail）",
            "evidence": "最后一次 %s：%s" % (sc.get("last_fail") or "—", sc.get("last_error") or ""),
            "why": "这是判据不一致，不是机器坏了：有 warn 就返回 fail。要先改判据，否则永远红。",
            "steps": ["把 warn 与 fail 分开计：0 fail 即 ok，warn 单独报"],
            "auto": False,
        })
    br = ls.get("browser") or {}
    if br.get("fail"):
        plan.append({
            "id": "browser",
            "title": "Playwright 浏览器装不上（抖音/小红书抓取全卡在这）",
            "evidence": br.get("last_error") or "",
            "why": "cdn.playwright.dev 下载被断；Playwright 1.49+ 支持 PLAYWRIGHT_DOWNLOAD_HOST 走镜像。",
            "steps": [
                "shell: 设 PLAYWRIGHT_DOWNLOAD_HOST 指向 npmmirror 镜像后 pip install playwright + install chromium",
                "shell: 用 --with-deps 的等价物检查 ms-playwright 目录里是否出现 chromium-*",
            ],
            "auto": False,
        })
    return plan


def selfcheck():
    """最近一次台式机自检报告：checks 里可能有 status=info 的原始网络事实。"""
    return _read_json(os.path.join(ROOT, "results", "status", "desktop_selfcheck.json"), {})


def network_evidence():
    """把桌面自检里的网络事实摊平，给面板的「为什么连不上」表用。"""
    rep = selfcheck()
    net = None
    for c in rep.get("checks") or []:
        if c.get("id") == "network":
            net = c
            break
    if not net or not isinstance(net.get("detail"), dict):
        return {"available": False,
                "checked_at": rep.get("checked_at"),
                "hint": "the desk has not run the self-check that carries the network probe yet"}
    facts = net["detail"]
    relay = facts.get("relay_tcp443") or {}
    return {
        "available": True,
        "checked_at": rep.get("checked_at"),
        "verdict": net.get("status"),
        "summary": net.get("detail") if isinstance(net.get("detail"), str) else "",
        "proxy_enabled": facts.get("proxy_enable"),
        "proxy_server": facts.get("proxy_server"),
        "proxy_bypass": facts.get("proxy_bypass"),
        "bypass_has_rustdesk": "rustdesk" in str(facts.get("proxy_bypass", "")).lower(),
        "dns": facts.get("dns") or {},
        "relay": relay,
        "relay_ok": any(bool(v) for v in relay.values()),
        "rustdesk": facts.get("rustdesk") or {},
        "clock_source": facts.get("clock_source"),
    }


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
        "receipts": receipts().get("count") or conv.get("summary", {}).get("receipts_in_mailbox"),
        "receipt_kinds": receipts().get("by_kind") or {},
        "receipt_status": receipts().get("by_status") or {},
        "receipt_span": [receipts().get("first"), receipts().get("last")],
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
