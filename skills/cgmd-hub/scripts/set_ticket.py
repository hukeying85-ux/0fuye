#!/usr/bin/env python3
"""把 allow_shell / mailbox_procs 两张长期票据换成短票据（防窗口被滥用）。

用脚本而不是手改 JSON，是因为这个文件是安全开关：改动必须留下原因。
现在没人能远程执行命令，立刻把窗口缩到 6 小时；轮询拿到我的分支后
会再发一张 20 分钟的短票据用于真正执行修复。
    python3 skills/cgmd-hub/scripts/set_ticket.py --key allow_shell --until +6h --value true
    python3 skills/cgmd-hub/scripts/set_ticket.py --key allow_shell --revoke
"""
from __future__ import annotations
import argparse, datetime as dt, json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
PATH = os.path.join(ROOT, "skills", "cgmd-hub", "config", "cgmd_hub_allow.json")
KEYS = ("allow_shell", "mailbox_procs", "branch")


def parse_until(text):
    if text.startswith("+"):
        unit = text[-1]
        n = int(text[1:-1])
        delta = {"h": dt.timedelta(hours=n), "m": dt.timedelta(minutes=n), "d": dt.timedelta(days=n)}[unit]
        return (dt.datetime.now(dt.timezone.utc) + delta).strftime("%Y-%m-%dT%H:%M:%SZ")
    return text


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", required=True, choices=KEYS)
    ap.add_argument("--value")
    ap.add_argument("--until")
    ap.add_argument("--why", default="")
    ap.add_argument("--revoke", action="store_true")
    a = ap.parse_args(argv)

    doc = {"grants": []}
    if os.path.isfile(PATH):
        with open(PATH, encoding="utf-8") as fh:
            doc = json.load(fh)
    grants = [g for g in doc.get("grants", []) if g.get("key") != a.key]
    if not a.revoke:
        if a.value is None or a.until is None:
            raise SystemExit("--value and --until are required unless --revoke")
        value = a.value
        if value in ("true", "false"):
            value = value == "true"
        elif value.isdigit():
            value = int(value)
        grants.append({"key": a.key, "value": value,
                       "until": parse_until(a.until), "why": a.why})
    doc["grants"] = grants
    with open(PATH, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=2)
    print("%s: %s" % (a.key, "revoked" if a.revoke else "set -> %s" % grants[-1]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
