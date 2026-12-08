#!/usr/bin/env python3
"""Turn the Drive root snapshot into a month-based move plan.

Rule set (what "按月份进行大的文件夹归类" means here):

  <YYYY-MM>/<bucket>/<original name>

* ``YYYY-MM`` comes from the file's date: the ``YYYY-MM-DD`` in its name when
  present (that is the素材生产月份 the user cares about), otherwise its
  ``modifiedTime``.  Colab / Google AI Studio are vendor folders that reset
  their own timestamps, so they go to ``_系统`` instead of a month.
* ``bucket`` is decided by name, not by mime type, because that is how the
  user already names things (壁纸/头像/漫画/技能/科研/论文/杂项).
* Nothing is ever guessed into a month: every row carries ``month_source``
  (``name`` | ``modified`` | ``pinned``) so a wrong-looking row can be checked.

    python3 arena-desk/scripts/plan_drive.py            # print the plan
    python3 arena-desk/scripts/plan_drive.py --write    # data/drive-plan.json

The plan is deliberately an *inert* JSON: executing it is a separate, explicit
step (the workbench's 硬盘 tab renders it, and moving files stays a decision the
user makes - see docs/DRIVE-ORGANIZER-zh.md).
"""

import argparse
import collections
import datetime
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(os.path.dirname(HERE), "data")

# name fragment -> bucket.  Order matters: the first hit wins.
BUCKETS = [
    ("头像", ("情侣头像", "情头", "头像")),
    ("壁纸", ("壁纸", "1920x1080", "3840x2160", "4K", "1080x2400", "1290x2796")),
    ("表情包", ("表情包", "碰拳", "PNG10", "新增PNG")),
    ("漫画", ("漫画", "第1-2轮", "第2轮", "第10轮", "轮-", "复刻", "梗图")),
    ("视频", ("视频", "mp4", "短片", "抖音", "d4a4b453", "海上月")),
    ("技能", ("技能", "Skills", "skills", "Skill", "laptop-link", "muse-relay")),
    ("科研", ("抗菌肽", "cgmd", "CGMD", "kaggle", "机器学习", "SVG", "TPU")),
    ("论文", ("论文", "初稿", "毕业论文", "SCI", "简历")),
]
PINNED = {
    "Colab Notebooks": "_系统/Colab",
    "Google AI Studio": "_系统/GoogleAIStudio",
}
SECRET_NAMES = ("kaggle_api_token.txt",)


def bucket_for(name, kind):
    for bucket, keys in BUCKETS:
        if any(k in name for k in keys):
            return bucket
    if kind == "doc":
        return "论文"
    if kind == "image":
        return "壁纸"
    if kind == "video":
        return "视频"
    if kind == "code":
        return "科研"
    return "杂项"


def month_of(item):
    name = item.get("name", "")
    m = re.search(r"(20\d{2})-(\d{2})-\d{2}", name)
    if m:
        return "%s-%s" % (m.group(1), m.group(2)), "name"
    modified = (item.get("modified") or "")[:7]
    if re.match(r"^\d{4}-\d{2}$", modified):
        return modified, "modified"
    return "日期不详", "unknown"


def build(snapshot):
    moves = []
    warnings = []
    for item in snapshot["items"]:
        name = item["name"]
        if name in SECRET_NAMES:
            warnings.append({
                "id": item["id"], "name": name,
                "why": "根目录明文凭据：先移到 99_凭据(私有,勿分享)，并考虑改用 GitHub Secrets / 本机环境变量",
            })
            target = "99_凭据-私有/密码与Token"
            moves.append(dict(item, target=target, bucket="凭据", month=None,
                              month_source="pinned"))
            continue
        if name in PINNED:
            target = PINNED[name]
            moves.append(dict(item, target=target, bucket="_系统",
                              month=None, month_source="pinned"))
            continue
        month, src = month_of(item)
        bucket = bucket_for(name, item.get("type", ""))
        target = "%s/%s" % (month, bucket)
        moves.append(dict(item, target=target, bucket=bucket, month=month,
                          month_source=src))

    groups = collections.OrderedDict()
    for row in moves:
        groups.setdefault(row["target"], []).append(
            {"id": row["id"], "name": row["name"], "type": row.get("type")})
    for target in sorted(groups):
        groups[target].sort(key=lambda r: r["name"])

    months = sorted({r["month"] for r in moves if r["month"]})
    return {
        "schema": "arena.drive.plan.v1",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "source": snapshot.get("captured_at"),
        "policy": "YYYY-MM/<bucket>/<原名>；月取自文件名里的 YYYY-MM-DD，否则 modifiedTime",
        "counts": {
            "items": len(moves),
            "targets": len(groups),
            "months": len(months),
        },
        "months": months,
        "targets": [{"path": k, "count": len(v), "items": v} for k, v in groups.items()],
        "warnings": warnings,
        "moves": moves,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--snapshot", default=os.path.join(DATA, "drive-root-20261208.json"))
    args = ap.parse_args()

    with open(args.snapshot, encoding="utf-8") as fh:
        snapshot = json.load(fh)
    plan = build(snapshot)

    if args.write:
        path = os.path.join(DATA, "drive-plan.json")
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(plan, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(path + ".tmp", path)
        print(path)
    else:
        print(json.dumps(plan["counts"], ensure_ascii=False))
        for t in plan["targets"]:
            print("%-34s %2d  %s" % (t["path"], t["count"],
                                     ", ".join(i["name"][:22] for i in t["items"][:3])))
    for w in plan["warnings"]:
        print("WARN %s: %s" % (w["name"], w["why"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
