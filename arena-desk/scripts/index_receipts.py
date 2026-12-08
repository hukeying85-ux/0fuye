#!/usr/bin/env python3
"""把 hub/mailbox 的 700+ 条回执压成一个可查的索引。

回执正文里有 logs_tail，单条能到 100 KB，全部入库会把仓库撑爆。
这里只留判断「这件事做成了没有」需要的字段，正文要细看时用
`git show origin/hub/mailbox:outbox/<id>.json` 现取。

用法：
    python3 arena-desk/scripts/index_receipts.py [--ref origin/hub/mailbox]
"""
from __future__ import annotations
import argparse, json, os, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "arena-desk", "data", "receipts-index.json")


def git(*args, binary=False):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    if r.returncode != 0:
        raise SystemExit("git %s failed: %s" % (" ".join(args), r.stderr.decode()[:400]))
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", default="origin/hub/mailbox")
    a = ap.parse_args(argv)

    names = [n for n in git("ls-tree", "-r", "--name-only", a.ref).splitlines()
             if n.startswith("outbox/") and n.endswith(".json")]
    rows = []
    for name in names:
        try:
            raw = git("show", "%s:%s" % (a.ref, name))
            d = json.loads(raw)
        except (SystemExit, ValueError):
            continue
        detail = d.get("detail") or {}
        rows.append({
            "id": d.get("id") or os.path.basename(name)[:-5],
            "kind": d.get("kind"),
            "status": d.get("status"),
            "seconds": d.get("seconds"),
            "started": d.get("started_at"),
            "finished": d.get("finished_at"),
            "worker": (d.get("worker") or {}).get("host") if isinstance(d.get("worker"), dict) else d.get("worker"),
            "requested_by": d.get("requested_by"),
            "summary": (d.get("summary") or "")[:300],
            "error": ((d.get("logs_tail") or [""])[-1] if d.get("status") in ("fail", "error", "timeout") else ""),
            "path": name,
        })
    rows.sort(key=lambda r: r.get("finished") or r.get("started") or "")
    doc = {
        "schema": "arena.receipts.index.v1",
        "ref": a.ref,
        "count": len(rows),
        "by_status": _count(rows, "status"),
        "by_kind": _count(rows, "kind"),
        "first": rows[0]["finished"] if rows else None,
        "last": rows[-1]["finished"] if rows else None,
        "receipts": rows,
    }
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)
    print("%s: %d receipts -> %s" % (a.ref, len(rows), os.path.relpath(OUT, ROOT)))
    return 0


def _count(rows, key):
    out = {}
    for r in rows:
        out[str(r.get(key))] = out.get(str(r.get(key)), 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


if __name__ == "__main__":
    sys.exit(main())
