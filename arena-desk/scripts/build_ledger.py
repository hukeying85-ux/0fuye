#!/usr/bin/env python3
"""Build the conversation ledger from real mailbox evidence.

Source of truth (read-only, both are git refs in this repository):

* ``arena/<id>-0fuye-jobs:inbox/<job>.json``  what a session asked the desk to do
* ``hub/mailbox:outbox/<job>.json``           what the desk actually answered

Nothing here is invented: every row is a job id that exists in git.  The
ledger is the answer to "把我所有对话整理一下" - a session is identified by the
``arena/<id>`` branch it was allowed to write, and its work is the list of
mailbox jobs it queued.

    python3 arena-desk/scripts/build_ledger.py            # rewrite data/*.json
    python3 arena-desk/scripts/build_ledger.py --check    # exit 1 if stale

Only the standard library, only ``git`` plumbing (ls-tree / show).
"""

import argparse
import collections
import datetime
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
DATA = os.path.join(os.path.dirname(HERE), "data")

KIND_ZH = {
    "ping": "探活",
    "selfcheck": "18 项自检",
    "smoke": "GROMACS 烟测",
    "sync": "同步代码/重部署面板",
    "gmx": "gmx 子命令",
    "deskdiag": "桌面诊断",
    "deskfix": "修复触发器/面板",
    "shell": "受控 shell",
    "pipeline": "Martini 3 全链路",
    "files": "F 盘迁移/归档",
    "comic": "漫画流水线",
    "video": "文生视频",
    "douyin": "抖音取原片",
    "browser": "无头浏览器",
    "comfy": "ComfyUI 出图",
    "toonflow": "ToonFlow 部署",
}

# The six asks in this session, kept verbatim enough to be re-runnable.
PROMPT_LEDGER = [
    {
        "id": "p1",
        "ask": "先打通台式机（新的任务），通过 tailscale 或其他方法能打通 muse 吗",
        "intent": "把台式机接回来；muse（同一 tailnet，现在登录在手机上）也要能收派活",
        "status": "部分完成",
        "evidence": "desk.py doctor -> alive=true, 16 kinds; run ping 已排队，等待收单",
        "repro": "python3 tools/desk.py doctor && python3 tools/desk.py run ping --timeout 300",
        "skill": "muse-tailscale-bridge",
    },
    {
        "id": "p2",
        "ask": "整理谷歌硬盘的文件，按月份进行大的文件夹归类",
        "intent": "根目录 37 项平铺 -> 按 2026-11 / 2026-12 归档，同名同类归并",
        "status": "已出方案未执行（按你的要求只出方案不动文件）",
        "evidence": "arena-desk/data/drive.json: 37 项逐条归类 + 拟建文件夹清单",
        "repro": "打开工作台 -> 硬盘 -> 导出 plan.json",
        "skill": "drive-organizer-monthly",
    },
    {
        "id": "p3",
        "ask": "写一个工作台，然后 Arena 工作台把所有对话整理一下",
        "intent": "一个新的 Arena 对话工作台；把历史会话与派活整理成台账",
        "status": "已完成",
        "evidence": "arena-desk/ 单文件 UI + 台账（数据全部来自 git 信箱真实回执）",
        "repro": "cd arena-desk && python3 workbench.py",
        "skill": None,
    },
    {
        "id": "p4",
        "ask": "重启或断联了能一键重新唤醒笔记本这边，方便 arena 打通",
        "intent": "开机/断网后不需要人登录桌面、不需要粘命令，自己回到轮询环路",
        "status": "已完成（脚本 + 计划任务注册 + 三证据验活）",
        "evidence": "arena-desk/scripts/wake_laptop.ps1 / wake_laptop.sh / desk_wake.py",
        "repro": "powershell -File arena-desk\\scripts\\wake_laptop.ps1 -Status",
        "skill": "desk-wake-on-demand",
    },
    {
        "id": "p5",
        "ask": "记录我对话的提示词，整理所有 skills，以后新对话直接通过 skills 复刻",
        "intent": "提示词台账 + skills 库，复制粘贴即可复现同一套流程",
        "status": "已完成",
        "evidence": "arena-desk/data/prompt-ledger.json + arena-desk/skills/*/SKILL.md",
        "repro": "打开工作台 -> 提示词 / Skills",
        "skill": "index",
    },
    {
        "id": "p6",
        "ask": "壁纸 4K 超清 + 总预览图 + 上传硬盘 + 表情包尺寸规矩；找相关 GitHub 仓库",
        "intent": "把尺寸/命名/预览图/上传写成硬规矩，选好开源工具",
        "status": "已完成（规矩 + 选型 + 可执行脚本）",
        "evidence": "skills/wallpaper-4k-16x9, skills/sticker-square, data/repos.json",
        "repro": "python3 arena-desk/scripts/make_spec_sheet.py --demo",
        "skill": "wallpaper-4k-16x9",
    },
    {
        "id": "p7",
        "ask": "arena desk 工作台之前的不要开机自启了；这是新的工作台",
        "intent": "旧 ArenaDesk 去掉开机自启，新工作台按需启动",
        "status": "已给命令（需要你在台式机执行一次，脚本已备好）",
        "evidence": "scripts/wake_laptop.ps1 -DisableOldAutostart",
        "repro": "powershell -File arena-desk\\scripts\\wake_laptop.ps1 -DisableOldAutostart",
        "skill": "desk-wake-on-demand",
    },
    {
        "id": "p8",
        "ask": "看看哪些大文件可以安全删除，想释放台式机的一些空间",
        "intent": "只读盘点 -> 分级（安全删 / 可归档 / 别碰），不直接删",
        "status": "已给方案 + 一键盘点命令（实跑需台式机在线时）",
        "evidence": "docs/DISK-RECLAIM-zh.md，desk.py run files --json '{\"action\":\"survey\"}'",
        "repro": "python3 tools/desk.py run files --timeout 600 --json '{\"action\":\"survey\"}'",
        "skill": "disk-reclaim",
    },
]


def git(*args, **kw):
    return subprocess.run(("git",) + args, cwd=ROOT, capture_output=True, text=True,
                          check=False, **kw)


def ref_exists(ref):
    return git("rev-parse", "--verify", "--quiet", ref + "^{commit}").returncode == 0


def listing(ref, prefix):
    out = git("ls-tree", "-r", "--name-only", ref, prefix)
    if out.returncode != 0:
        return []
    return [line for line in out.stdout.splitlines() if line.strip()]


def blob(ref, path):
    out = git("show", "%s:%s" % (ref, path))
    if out.returncode != 0:
        return None
    try:
        return json.loads(out.stdout)
    except ValueError:
        return None


def remote_arena_branches():
    """Every arena/* branch, from ls-remote (cheap, no history)."""
    out = git("ls-remote", "--heads", "origin", "refs/heads/arena/*")
    names = []
    for line in out.stdout.splitlines():
        m = re.search(r"refs/heads/(\S+)$", line)
        if m:
            names.append(m.group(1))
    return sorted(names)


def collect():
    branches = remote_arena_branches()
    receipts = {}
    for path in listing("origin/hub/mailbox", "outbox/"):
        job_id = os.path.basename(path)[:-5]
        data = blob("origin/hub/mailbox", path)
        if isinstance(data, dict):
            receipts[job_id] = data

    sessions = collections.OrderedDict()
    for branch in branches:
        m = re.match(r"arena/([0-9a-f]{6,10})-", branch)
        if not m:
            continue
        sid = m.group(1)
        ref = "origin/" + branch
        if not ref_exists(ref):
            continue
        jobs = []
        for path in listing(ref, "inbox/"):
            job_id = os.path.basename(path)[:-5]
            req = blob(ref, path) or {}
            ans = receipts.get(job_id) or {}
            jobs.append({
                "id": job_id,
                "kind": req.get("kind", "?"),
                "kind_zh": KIND_ZH.get(req.get("kind", ""), req.get("kind", "?")),
                "note": (req.get("note") or "").strip(),
                "created_at": req.get("created_at"),
                "args": req.get("args") or {},
                "status": ans.get("status") or "queued",
                "summary": (ans.get("summary") or "").strip()[:400],
                "seconds": ans.get("seconds"),
                "finished_at": ans.get("finished_at"),
            })
        jobs.sort(key=lambda j: j["id"])
        sessions[sid] = {
            "session": sid,
            "branch": branch,
            "job_count": len(jobs),
            "answered": sum(1 for j in jobs if j["status"] not in ("queued", "timeout")),
            "failed": sum(1 for j in jobs if j["status"] in ("fail", "unsupported")),
            "first_seen": jobs[0]["created_at"] if jobs else None,
            "last_seen": jobs[-1]["created_at"] if jobs else None,
            "kinds": sorted({j["kind"] for j in jobs}),
            "jobs": jobs,
        }
    return sessions, receipts


def summarise(sessions, receipts):
    by_kind = collections.Counter()
    by_day = collections.defaultdict(lambda: collections.Counter())
    by_status = collections.Counter()
    total = 0
    for sess in sessions.values():
        for job in sess["jobs"]:
            total += 1
            by_kind[job["kind"]] += 1
            by_status[job["status"]] += 1
            day = (job["created_at"] or "")[:10]
            if day:
                by_day[day][job["kind"]] += 1
    # receipts with no matching session (the desk's own weekly self test)
    orphans = [i for i in receipts if not any(
        i == j["id"] for s in sessions.values() for j in s["jobs"])]
    return {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "sessions": len(sessions),
        "jobs": total,
        "receipts_in_mailbox": len(receipts),
        "orphan_receipts": len(orphans),
        "by_kind": dict(by_kind.most_common()),
        "by_status": dict(by_status.most_common()),
        "by_day": {d: dict(sorted(c.items(), key=lambda kv: -kv[1]))
                   for d, c in sorted(by_day.items())},
    }


def write(name, payload):
    path = os.path.join(DATA, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=False)
        fh.write("\n")
    os.replace(tmp, path)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    os.makedirs(DATA, exist_ok=True)
    sessions, receipts = collect()
    summary = summarise(sessions, receipts)

    ledger = {
        "schema": "arena.ledger.v1",
        "note": "每一行来自 git：arena/<id>-0fuye-jobs 的 inbox + hub/mailbox 的 outbox",
        "summary": summary,
        "sessions": list(sessions.values()),
    }
    prompts = {"schema": "arena.prompts.v1", "generated_at": summary["generated_at"],
               "items": PROMPT_LEDGER}

    if args.check:
        stale = []
        for name, payload in (("conversations.json", ledger), ("prompt-ledger.json", prompts)):
            path = os.path.join(DATA, name)
            if not os.path.exists(path):
                stale.append(name + " (missing)")
                continue
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh)
            if name == "conversations.json":
                old["summary"].pop("generated_at", None)
                new = json.loads(json.dumps(payload))
                new["summary"].pop("generated_at", None)
                if old != new:
                    stale.append(name)
        if stale:
            print("stale: " + ", ".join(stale))
            return 1
        print("ledger is current (%d sessions, %d jobs)" % (summary["sessions"], summary["jobs"]))
        return 0

    print(write("conversations.json", ledger))
    print(write("prompt-ledger.json", prompts))
    print("%d sessions / %d jobs / %d receipts" %
          (summary["sessions"], summary["jobs"], summary["receipts_in_mailbox"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
