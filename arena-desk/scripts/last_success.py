#!/usr/bin/env python3
"""从回执索引里算出「每类任务最后一次真正成功是什么时候」。

用途：失败数看着吓人（700 条里 331 条 fail），但绝大多数是同一个毛病
反复重试。这个脚本给出每类任务的最后成功时间与最近错误，用它判断
「坏了多久」比看总数有用。

    python3 arena-desk/scripts/last_success.py            # 表格
    python3 arena-desk/scripts/last_success.py --json     # 机器读
"""
from __future__ import annotations
import argparse, json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.path.join(ROOT, "arena-desk", "data", "receipts-index.json")


def load():
    with open(SRC, encoding="utf-8") as fh:
        return json.load(fh)["receipts"]


def table(rows):
    by_kind = {}
    for r in rows:
        k = r.get("kind") or "unknown"
        slot = by_kind.setdefault(k, {"ok": 0, "fail": 0, "last_ok": None, "last_fail": None,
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
                slot["last_error"] = (r.get("summary") or "")[:90]
    return dict(sorted(by_kind.items(), key=lambda kv: -(kv[1]["ok"] + kv[1]["fail"])))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rows = load()
    data = table(rows)
    if a.json:
        print(json.dumps(data, ensure_ascii=False, indent=1))
        return 0
    print("%-9s %5s %5s  %-17s %-17s %s" % ("kind", "ok", "fail", "last ok", "last fail", "last error"))
    print("-" * 100)
    for k, v in data.items():
        print("%-9s %5d %5d  %-17s %-17s %s" % (
            k, v["ok"], v["fail"],
            (v["last_ok"] or "never")[:16], (v["last_fail"] or "-")[:16], v["last_error"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
