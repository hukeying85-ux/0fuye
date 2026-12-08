"""Offline tests for the workbench: no network, no Windows, no GPU.

    python3 arena-desk/tests/test_workbench.py      (plain python, always works)
    python3 -m pytest arena-desk/tests -q          (if pytest is available)

What is worth pinning here, in order of how expensive the mistake was in the
past: a ledger that silently invents rows, a size rule that stretches images
instead of cropping, a PowerShell script a GBK console cannot parse, and a
workbench that answers 200 with made-up data.
"""

import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DESK = os.path.dirname(HERE)
ROOT = os.path.dirname(DESK)
sys.path.insert(0, os.path.join(DESK, "scripts"))
sys.path.insert(0, DESK)

import plan_drive          # noqa: E402
import imagespec           # noqa: E402
import workbench           # noqa: E402


def _snapshot():
    with open(os.path.join(DESK, "data", "drive-root-20261208.json"), encoding="utf-8") as fh:
        return json.load(fh)


def test_plan_drive_never_invents_a_month():
    snapshot = _snapshot()
    plan = plan_drive.build(snapshot)
    assert plan["counts"]["items"] == len(snapshot["items"])
    for row in plan["moves"]:
        assert row["month_source"] in ("name", "modified", "pinned", "unknown"), row["name"]
        if row["month_source"] == "name":
            assert re.search(r"20\d{2}-\d{2}", row["name"]), row["name"]


def test_plan_drive_flags_the_plaintext_credential():
    plan = plan_drive.build(_snapshot())
    names = {w["name"] for w in plan["warnings"]}
    assert "kaggle_api_token.txt" in names
    cred = [m for m in plan["moves"] if m["name"] == "kaggle_api_token.txt"][0]
    assert cred["target"].startswith("99_"), cred["target"]


def test_plan_drive_buckets_by_name_not_by_extension():
    assert plan_drive.bucket_for("微信情侣头像第一轮-5对", "folder") == "头像"
    assert plan_drive.bucket_for("汤姆杰瑞-海上月-复刻4K-10张-2026-12-06", "folder") == "壁纸"
    assert plan_drive.bucket_for("技能-Skills", "folder") == "技能"


def test_specs_are_exact():
    assert imagespec.SPECS["wallpaper"][:2] == (3840, 2160)
    assert imagespec.SPECS["phone"][:2] == (1290, 2796)
    assert imagespec.SPECS["sticker"][:2] == (1080, 1080)


def test_apply_never_stretches_and_verify_passes():
    try:
        from PIL import Image
    except ImportError:
        return "skip: pillow not installed"
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "src")
        out = os.path.join(tmp, "out")
        os.makedirs(src)
        for name, size in (("a.jpg", (800, 600)), ("b.jpg", (600, 1200)),
                           ("c.jpg", (1920, 1080))):
            Image.new("RGB", size, (30, 40, 60)).save(os.path.join(src, name))
        assert imagespec.main(["apply", "--in", src, "--out", out,
                               "--kind", "wallpaper"]) == 0
        for name in ("a.jpg", "b.jpg", "c.jpg"):
            with Image.open(os.path.join(out, name)) as img:
                assert img.size == (3840, 2160), (name, img.size)
        assert imagespec.main(["verify", "--in", out, "--kind", "wallpaper"]) == 0


def test_powershell_scripts_are_pure_ascii():
    for name in ("wake_desktop.ps1", "muse_bridge.ps1", "disk_audit.ps1", "remote_setup.ps1"):
        with open(os.path.join(DESK, "scripts", name), "rb") as fh:
            raw = fh.read()
        bad = [i for i, line in enumerate(raw.splitlines(), 1)
               if any(b > 127 for b in line)]
        assert not bad, "%s has non-ASCII on lines %s" % (name, bad[:5])


def test_ledger_rows_all_come_from_git():
    with open(os.path.join(DESK, "data", "conversations.json"), encoding="utf-8") as fh:
        ledger = json.load(fh)
    assert ledger["schema"] == "arena.ledger.v1"
    for sess in ledger["sessions"]:
        assert re.match(r"^arena/[0-9a-f]{6,10}-", sess["branch"]), sess["branch"]
        for job in sess["jobs"]:
            assert re.match(r"^\d{8}T\d{6}-[0-9a-f]{4,8}$", job["id"]), job["id"]
            assert job["status"], job


def test_prompt_ledger_has_repro_commands():
    with open(os.path.join(DESK, "data", "prompt-ledger.json"), encoding="utf-8") as fh:
        items = json.load(fh)["items"]
    assert len(items) >= 8
    for item in items:
        for key in ("ask", "intent", "status", "evidence", "repro"):
            assert item.get(key), (item.get("id"), key)


def test_workbench_html_renders_every_tab():
    page = workbench.html()
    assert page.lstrip().startswith("<!doctype html")
    for label in ("对话存档", "总览", "工单台账", "提示词", "台式机 · Muse", "硬盘整理",
                  "尺寸规矩", "台式机空间", "Skills"):
        assert label in page, label
    for banned in ("cdn.", "unpkg", "googleapis", "jsdelivr"):
        assert banned not in page, banned


def test_chat_archive_round_trip():
    original = workbench.CHAT_DIR
    with tempfile.TemporaryDirectory() as tmp:
        workbench.CHAT_DIR = tmp
        try:
            chat = workbench.save_chat({"title": "t", "tags": ["a"],
                                        "messages": [{"role": "user", "text": "hi"}]})
            assert chat["schema"] == "arena.chat.v1"
            assert re.match(r"^\d{8}T\d{6}-[0-9a-f]{4}$", chat["id"])
            listed = workbench.list_chats()
            assert len(listed) == 1 and listed[0]["messages"] == 1
            assert workbench.read_chat(chat["id"])["messages"][0]["text"] == "hi"
            # a bad id must never reach the filesystem
            assert workbench.read_chat("../../etc/passwd") is None
            assert workbench.delete_chat(chat["id"]) is True
            assert workbench.list_chats() == []
        finally:
            workbench.CHAT_DIR = original


def test_workbench_state_is_rendered_from_files_not_guessed():
    state = workbench.api_state()
    for key in ("repo", "conversations", "prompts", "drive", "repos", "skills"):
        assert key in state
    assert state["repo"]["branch"], "git must provide the branch"
    assert isinstance(state["skills"], list)
    assert state["skills"], "at least one skill must be discoverable"


def main():
    failures = 0
    names = [n for n in sorted(globals()) if n.startswith("test_")]
    for name in names:
        try:
            note = globals()[name]()
            print("ok   %s%s" % (name, (" (%s)" % note) if note else ""))
        except AssertionError as exc:
            failures += 1
            print("FAIL %s: %s" % (name, exc))
        except Exception as exc:                      # noqa: BLE001
            failures += 1
            print("ERR  %s: %r" % (name, exc))
    print("\n%d test(s), %d failure(s)" % (len(names), failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
