"""Tests for deploy_comic.py - executed, not just inspected.

The batch versions could not be run in this sandbox, so every defect surfaced on
the operator's machine instead.  This module is Python precisely so the logic can
be exercised here before the operator touches it.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE = REPO_ROOT / "skills" / "cgmd-hub" / "scripts" / "deploy_comic.py"


def load_module():
    spec = importlib.util.spec_from_file_location("deploy_comic", MODULE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["deploy_comic"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def dc():
    return load_module()


# --------------------------------------------------------------- environment

def test_module_imports_without_third_party_deps(dc) -> None:
    """The box may have no pip at all, so stdlib only.

    Check real import statements at column zero, not the string passed to
    `python -c "import PIL"`, which is how Pillow is probed in a subprocess.
    """
    import re as _re
    source = MODULE.read_text(encoding="utf-8")
    tops = _re.findall(r"^(?:import|from)\s+([A-Za-z_][\w.]*)", source, _re.M)
    third_party = {"requests", "numpy", "PIL", "yaml", "urllib3"}
    imported = {name.split(".")[0] for name in tops}
    assert not (imported & third_party), f"third-party imports: {imported & third_party}"


def test_free_bytes_is_locale_independent(dc, tmp_path) -> None:
    """`dir | findstr "bytes free"` fails on a zh-CN box; disk_usage does not."""
    value = dc.free_bytes(str(tmp_path))
    assert value is None or value > 0
    assert dc.free_bytes("/definitely/not/a/path/here") is None


def test_environment_reports_the_cjk_font(dc, tmp_path) -> None:
    info = dc.stage_environment(tmp_path)
    assert "cjk_font" in info
    # on Linux the stock font list is absent; the key must still exist
    assert info["cjk_font"] is None or Path(info["cjk_font"]).is_file()


def test_environment_refuses_a_tiny_drive(dc, tmp_path, monkeypatch) -> None:
    """A nearly full disk must stop us before gigabytes get written."""
    monkeypatch.setattr(dc, "free_bytes", lambda _p: 100)
    with pytest.raises(dc.StepFailed) as excinfo:
        dc.stage_environment(tmp_path / "root")
    assert excinfo.value.step == "environment"
    assert "free" in excinfo.value.message


# ------------------------------------------------------------------- cloning

def test_leanrea_creates_the_parent_directory_first(dc, tmp_path, monkeypatch) -> None:
    """`git clone <url> F:\\apps\\healing-comic\\leanrea` failed because the
    parent did not exist yet.  stage_leanrea must create it."""
    calls = []

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        calls.append(cmd)
        if "clone" in cmd:
            target = Path(cmd[-1])
            (target / ".git").mkdir(parents=True)
            (target / "healing-comic").mkdir(parents=True)
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    root = tmp_path / "apps"
    root.mkdir()
    hc = dc.stage_leanrea(root, ["git"])
    assert hc.is_dir()
    assert (root / "healing-comic").is_dir(), "parent directory must exist before clone"


def test_an_incomplete_earlier_copy_is_replaced(dc, tmp_path, monkeypatch, no_network) -> None:
    """A git clone without scripts/compose.py is not usable; replace it.

    Refreshing it in place was tried in g6 and could never work: the leftover
    sparse state survived fetch + reset.
    """
    repo = tmp_path / "healing-comic" / "leanrea"
    (repo / ".git").mkdir(parents=True)
    (repo / "healing-comic").mkdir()
    notices = []

    monkeypatch.setattr(dc, "run", lambda *a, **k: (0, ""))
    try:
        dc.stage_leanrea(tmp_path, ["git"], notice=notices.append)
    except dc.StepFailed:
        pass          # no usable source in this stub; the cleanup is what matters
    assert any("leftover clone" in n for n in notices), "an incomplete copy must be cleared"


def test_missing_healing_comic_is_reported(dc, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(dc, "run", lambda *a, **k: (0, ""))
    (tmp_path / "healing-comic" / "leanrea" / ".git").mkdir(parents=True)
    with pytest.raises(dc.StepFailed) as excinfo:
        dc.stage_leanrea(tmp_path, ["git"])
    assert excinfo.value.step == "leanrea"


# ------------------------------------------------------------------ composing

def test_find_spec_prefers_the_known_good_spec(dc, tmp_path) -> None:
    examples = tmp_path / "examples"
    examples.mkdir()
    (examples / "spec.json").write_text("[]", encoding="utf-8")
    (examples / "spec-xhs8.json").write_text("[]", encoding="utf-8")
    assert dc.find_spec(tmp_path).name == "spec-xhs8.json"


def test_find_spec_explains_a_missing_spec(dc, tmp_path) -> None:
    with pytest.raises(dc.StepFailed):
        dc.find_spec(tmp_path)


def test_compose_passes_the_font_when_we_have_one(dc, tmp_path, monkeypatch) -> None:
    hc = tmp_path / "hc"
    (hc / "scripts").mkdir(parents=True)
    (hc / "examples").mkdir()
    (hc / "examples" / "spec-xhs8.json").write_text("[]", encoding="utf-8")
    (hc / "scripts" / "compose.py").write_text("", encoding="utf-8")
    seen = {}

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        seen["cmd"] = cmd
        out = Path(cmd[cmd.index("--outdir") + 1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "page1.png").write_bytes(b"x")
        return 0, "[compose] 1 pages"

    monkeypatch.setattr(dc, "run", fake_run)
    count, _ = dc.stage_compose("py", hc, tmp_path / "out", r"C:\Windows\Fonts\msyh.ttc")
    assert count == 1
    assert "--font" in seen["cmd"]


def test_compose_without_font_still_runs(dc, tmp_path, monkeypatch) -> None:
    hc = tmp_path / "hc"
    (hc / "scripts").mkdir(parents=True)
    (hc / "examples").mkdir()
    (hc / "examples" / "spec-xhs8.json").write_text("[]", encoding="utf-8")
    (hc / "scripts" / "compose.py").write_text("", encoding="utf-8")
    seen = {}

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        seen["cmd"] = cmd
        out = Path(cmd[cmd.index("--outdir") + 1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "p.png").write_bytes(b"x")
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    dc.stage_compose("py", hc, tmp_path / "out", None)
    assert "--font" not in seen["cmd"]


def test_compose_that_writes_nothing_is_a_failure(dc, tmp_path, monkeypatch) -> None:
    """Success exit code with no output would otherwise be reported as green."""
    hc = tmp_path / "hc"
    (hc / "scripts").mkdir(parents=True)
    (hc / "examples").mkdir()
    (hc / "examples" / "spec-xhs8.json").write_text("[]", encoding="utf-8")
    (hc / "scripts" / "compose.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(dc, "run", lambda *a, **k: (0, "claimed success"))
    with pytest.raises(dc.StepFailed) as excinfo:
        dc.stage_compose("py", hc, tmp_path / "out", None)
    assert "no PNGs" in excinfo.value.message


# --------------------------------------------------------------------- video

def test_video_is_skipped_without_ffmpeg(dc, tmp_path) -> None:
    assert dc.stage_video("", [tmp_path / "a.png", tmp_path / "b.png"], tmp_path / "v.mp4") is False


def test_video_is_skipped_with_too_few_pages(dc, tmp_path) -> None:
    ffmpeg = "/usr/bin/ffmpeg"
    assert dc.stage_video(ffmpeg, [tmp_path / "a.png"], tmp_path / "v.mp4") is False


def test_video_lists_pages_as_concatenation_input(dc, tmp_path, monkeypatch) -> None:
    pages = []
    for name in ("a.png", "b.png", "c.png"):
        page = tmp_path / name
        page.write_bytes(b"x")
        pages.append(page)
    seen = {}

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        seen["cmd"] = cmd
        Path(cmd[-1]).write_bytes(b"fake")
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    ok = dc.stage_video("/usr/bin/ffmpeg", pages, tmp_path / "carousel.mp4")
    assert ok is True
    listing = (tmp_path / "_frames.txt").read_text(encoding="utf-8")
    assert "a.png" in listing and "c.png" in listing
    # forward slashes keep ffmpeg's concat demuxer happy on Windows
    assert "\\" not in listing


# ------------------------------------------------------------------ readiness

def test_http_ok_is_false_for_a_dead_port(dc) -> None:
    assert dc.http_ok("http://127.0.0.1:9/", timeout=0.5) is False


def test_port_open_is_false_for_a_free_port(dc) -> None:
    assert dc.port_open(9) is False


# ------------------------------------------------------------------- receipt

def test_write_receipt_is_valid_json_with_unicode(dc, tmp_path) -> None:
    path = dc.write_receipt(tmp_path, {"schema": dc.SCHEMA, "note": "治愈漫画", "ok": True})
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["note"] == "治愈漫画"
    assert data["schema"] == dc.SCHEMA


def test_failure_writes_a_receipt_and_returns_one(dc, tmp_path, monkeypatch) -> None:
    """A failed run must still leave a machine-readable record."""
    def boom(*_a, **_k):
        raise dc.StepFailed("compose", "simulated", "do the thing")

    monkeypatch.setattr(dc, "deploy", boom)
    code = dc.main(["--root", str(tmp_path / "apps")])
    assert code == 1
    receipt = json.loads((tmp_path / "apps" / "_receipt.json").read_text(encoding="utf-8"))
    assert receipt["ok"] is False
    assert receipt["failed_step"] == "compose"
    assert receipt["hint"] == "do the thing"


def test_check_mode_reports_environment_without_deploying(dc, tmp_path, capsys) -> None:
    code = dc.main(["--root", str(tmp_path / "apps"), "--check"])
    assert code == 0
    out = capsys.readouterr().out
    assert "python" in out
    assert "free_bytes" in out


# ------------------------------------------------------- real end-to-end run

def test_end_to_end_video_only_with_a_stub_composer(dc, tmp_path, monkeypatch) -> None:
    """Drive deploy() through every stage with git/ffmpeg/tar stubbed out.

    This is the test the batch scripts could never have: it runs the actual
    orchestration and asserts the receipt shape.
    """
    root = tmp_path / "apps"

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        text = " ".join(str(c) for c in cmd)
        if "clone" in text:
            target = Path(str(cmd[-1]))
            (target / ".git").mkdir(parents=True, exist_ok=True)
            (target / "healing-comic" / "scripts").mkdir(parents=True, exist_ok=True)
            (target / "healing-comic" / "examples").mkdir(parents=True, exist_ok=True)
            (target / "healing-comic" / "scripts" / "compose.py").write_text("", encoding="utf-8")
            (target / "healing-comic" / "examples" / "spec-xhs8.json").write_text("[]", encoding="utf-8")
            return 0, ""
        if "compose.py" in text:
            out = Path(str(cmd[cmd.index("--outdir") + 1]))
            out.mkdir(parents=True, exist_ok=True)
            for i in range(3):
                (out / f"p{i}.png").write_bytes(b"x")
            return 0, "[compose] 3 pages"
        if "--frozen-lockfile" in text:
            return 0, ""
        if "build:server" in text:
            entry = Path(cwd) / "build" / "server"
            entry.mkdir(parents=True, exist_ok=True)
            (entry / "index.js").write_text("", encoding="utf-8")
            return 0, ""
        if "-c" in cmd and "import PIL" in text:
            return 0, ""
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    monkeypatch.setattr(dc, "git_cmd", lambda: ["git"])
    monkeypatch.setattr(dc, "which", lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None)
    monkeypatch.setattr(dc, "free_bytes", lambda _p: 50 * 1024 ** 3)

    receipt = dc.deploy(root, "py", skip_toonflow=True, say=lambda *_a: None)
    assert receipt["ok"] is True
    assert receipt["pages"]["count"] == 3
    names = [s["step"] for s in receipt["steps"]]
    assert "compose" in names
    assert "toonflow-serve" not in names


def test_unwritable_root_explains_itself_and_exits_one(dc, capsys) -> None:
    """A traceback is not an error message; the operator needs a next step."""
    code = dc.main(["--root", "/proc/definitely-not-writable"])
    assert code == 1
    out = capsys.readouterr().out
    assert "FAILED [environment]" in out
    assert "--root" in out, "must suggest a way forward"
    assert "Traceback" not in out


def test_receipt_writer_failure_does_not_mask_the_real_error(dc, tmp_path, monkeypatch, capsys) -> None:
    def boom(*_a, **_k):
        raise dc.StepFailed("compose", "the real problem")

    monkeypatch.setattr(dc, "deploy", boom)

    def bad_write(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(dc, "write_receipt", bad_write)
    code = dc.main(["--root", str(tmp_path)])
    assert code == 1
    out = capsys.readouterr().out
    assert "the real problem" in out
    assert "could not write a receipt" in out


def test_skipped_video_is_not_reported_as_success(dc, tmp_path, monkeypatch) -> None:
    """A missing ffmpeg must not look green in the receipt."""
    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        text = " ".join(str(c) for c in cmd)
        if "clone" in text:
            target = Path(str(cmd[-1]))
            (target / ".git").mkdir(parents=True, exist_ok=True)
            (target / "healing-comic" / "scripts").mkdir(parents=True, exist_ok=True)
            (target / "healing-comic" / "examples").mkdir(parents=True, exist_ok=True)
            (target / "healing-comic" / "scripts" / "compose.py").write_text("", encoding="utf-8")
            (target / "healing-comic" / "examples" / "spec-xhs8.json").write_text("[]", encoding="utf-8")
            return 0, ""
        if "compose.py" in text:
            out = Path(str(cmd[cmd.index("--outdir") + 1]))
            out.mkdir(parents=True, exist_ok=True)
            for i in range(3):
                (out / f"p{i}.png").write_bytes(b"x")
            return 0, ""
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    monkeypatch.setattr(dc, "git_cmd", lambda: ["git"])
    monkeypatch.setattr(dc, "which", lambda _n: None)          # no ffmpeg
    monkeypatch.setattr(dc, "free_bytes", lambda _p: 50 * 1024 ** 3)

    receipt = dc.deploy(tmp_path / "apps", "py", skip_toonflow=True, say=lambda *_a: None)
    video_step = next(s for s in receipt["steps"] if s["step"] == "video")
    assert video_step["ok"] is False
    assert "ffmpeg" in receipt["video_skipped_reason"]


# --------------------------------------------------------------- pillow wheel

def test_wheel_tag_comes_from_the_target_interpreter(dc, monkeypatch) -> None:
    """Resolving cp311 here while the desktop runs 3.12 shipped a dead wheel."""
    seen = {}

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        text = " ".join(str(c) for c in cmd)
        if "sys.version_info" in text:
            return 0, "cp312 cp312\n"
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    chosen = dc._wheel_for("whatever")
    if chosen is None:                                    # offline sandbox
        return
    assert "cp312" in chosen["filename"], chosen["filename"]
    assert "win_amd64" in chosen["filename"]


def test_older_python_falls_back_to_an_older_pillow(dc, monkeypatch) -> None:
    """Pillow 13 requires >=3.11, so a 3.10 box needs an earlier release."""
    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        if "sys.version_info" in " ".join(str(c) for c in cmd):
            return 0, "cp310 cp310\n"
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    chosen = dc._wheel_for("whatever")
    if chosen is None:
        return
    assert "cp310" in chosen["filename"]
    assert chosen["release"] != "13.0.0"


def test_pillow_falls_back_to_an_offline_wheel_install(dc, tmp_path, monkeypatch) -> None:
    """The operator's pip cannot reach the index ('from versions: none')."""
    state = {"online_tried": False, "offline": False}

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        text = " ".join(str(c) for c in cmd)
        if "import PIL" in text:
            return (0 if state["offline"] else 1), ""
        if "pip" in text and "install" in text and "--no-index" not in text:
            state["online_tried"] = True
            return 1, "ERROR: (from versions: none)"
        if "pip" in text and "--no-index" in text:
            state["offline"] = True
            return 0, ""
        return 0, ""

    wheel = tmp_path / "_wheels" / "pillow-13.0.0-cp312-cp312-win_amd64.whl"
    wheel.parent.mkdir(parents=True)
    wheel.write_bytes(b"x" * 200_000)

    monkeypatch.setattr(dc, "run", fake_run)
    monkeypatch.setattr(dc, "_wheel_for", lambda *_a, **_k: {
        "url": "https://example.invalid/pillow.whl",
        "filename": wheel.name,
        "release": "13.0.0",
    })
    detail = dc.stage_pillow("py", tmp_path)
    assert state["online_tried"] and state["offline"]
    assert "offline" in detail


def test_pillow_failure_names_a_manual_command(dc, tmp_path, monkeypatch) -> None:
    """When every route fails the operator still needs a way out."""
    monkeypatch.setattr(dc, "run", lambda *a, **k: (1, "(from versions: none)"))
    monkeypatch.setattr(dc, "_wheel_for", lambda *_a, **_k: None)
    with pytest.raises(dc.StepFailed) as excinfo:
        dc.stage_pillow("py", tmp_path)
    assert "--no-index" in excinfo.value.hint
    assert "pip" in excinfo.value.hint


# Tests that assert on the git fallback must not let the primary curl transport
# reach the network - that turned a 0.4s suite into a 286 MB download.

@pytest.fixture
def no_network(dc, monkeypatch):
    real = dc.run

    def offline(cmd, cwd=None, timeout=1800, capture=True):
        if cmd[0] == "curl":
            return 1, "curl: (7) simulated offline"
        return real(cmd, cwd=cwd, timeout=timeout, capture=capture)

    monkeypatch.setattr(dc, "run", offline)
    return offline


# ------------------------------------------------- blocking paths on the box

def test_a_file_blocking_the_directory_is_parked_not_deleted(dc, tmp_path, monkeypatch, no_network) -> None:
    """F:\\apps\\healing-comic existed as a FILE; mkdir raised WinError 183.

    The operator's data must survive: move it aside, tell them the new name.
    """
    root = tmp_path / "apps"
    root.mkdir()
    blocker = root / "healing-comic"
    blocker.write_text("IMPORTANT", encoding="utf-8")

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        if "clone" in cmd:
            target = Path(str(cmd[-1]))
            (target / ".git").mkdir(parents=True, exist_ok=True)
            (target / "healing-comic").mkdir(parents=True, exist_ok=True)
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    notices = []
    hc = dc.stage_leanrea(root, ["git"], notice=notices.append)

    assert hc.is_dir()
    parked = list(root.glob("healing-comic.blocked-*"))
    assert len(parked) == 1, "the blocking file must be preserved"
    assert parked[0].read_text(encoding="utf-8") == "IMPORTANT"
    assert any("moved" in n for n in notices), "the operator must be told"


def test_parking_failure_explains_what_to_do(dc, tmp_path, monkeypatch, no_network) -> None:
    """If the file cannot be moved, say so instead of crashing."""
    root = tmp_path / "apps"
    root.mkdir()
    blocker = root / "healing-comic"
    blocker.write_text("x", encoding="utf-8")

    def no_rename(self, target):
        raise OSError("access denied")

    monkeypatch.setattr(dc.Path, "rename", no_rename)
    with pytest.raises(dc.StepFailed) as excinfo:
        dc.stage_leanrea(root, ["git"])
    assert "not a directory" in excinfo.value.message
    assert "Nothing was removed" in excinfo.value.hint


def test_filesystem_errors_render_without_a_traceback(dc, tmp_path, monkeypatch, capsys) -> None:
    def boom(*_a, **_k):
        raise OSError(13, "Permission denied", str(tmp_path / "x"))

    monkeypatch.setattr(dc, "deploy", boom)
    code = dc.main(["--root", str(tmp_path / "apps")])
    assert code == 1
    out = capsys.readouterr().out
    assert "FAILED [filesystem]" in out
    assert "Traceback" not in out
    assert "Nothing was deleted" in out


# ------------------------------------------------ sparse clone / font download

def test_full_clone_is_used_not_sparse(dc, monkeypatch) -> None:
    """`--sparse` left only README+LICENSE because sparse-checkout silently
    failed and its exit code was never checked."""
    seen = []

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        seen.append(" ".join(str(c) for c in cmd))
        if "clone" in cmd:
            target = Path(str(cmd[-1]))
            (target / ".git").mkdir(parents=True, exist_ok=True)
            (target / "healing-comic").mkdir(parents=True, exist_ok=True)
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        hc = dc.stage_leanrea(Path(tmp) / "apps", ["git"])
        assert hc.is_dir()
        clone_cmd = next(c for c in seen if "clone" in c)
        assert "--sparse" not in clone_cmd
        assert "sparse-checkout" not in " ".join(seen)


def test_missing_directory_lists_what_is_there(dc, tmp_path, monkeypatch, no_network) -> None:
    """'healing-comic is missing' alone cost a round trip; show the contents."""
    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        if "clone" in cmd:
            target = Path(str(cmd[-1]))
            (target / ".git").mkdir(parents=True, exist_ok=True)
            (target / "README.md").write_text("x", encoding="utf-8")
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    with pytest.raises(dc.StepFailed) as excinfo:
        dc.stage_leanrea(tmp_path / "apps", ["git"])
    assert "README.md" in excinfo.value.hint


def test_font_detection_rejects_a_tarball(dc, tmp_path) -> None:
    """A 90 MB tarball saved as cjk.ttc made Pillow say 'unknown file format'."""
    fake = tmp_path / "cjk.ttc"
    fake.write_bytes(b"\x1f\x8b\x08\x00" + b"0" * 100_000)   # gzip magic
    assert dc._looks_like_font(fake) is False


def test_font_detection_accepts_a_real_collection(dc, tmp_path) -> None:
    real = tmp_path / "cjk.ttc"
    real.write_bytes(b"ttcf" + b"\x00" * 100_000)
    assert dc._looks_like_font(real) is True


def test_font_detection_accepts_truetype_and_opentype(dc, tmp_path) -> None:
    for magic in (b"\x00\x01\x00\x00", b"OTTO"):
        candidate = tmp_path / f"{magic.hex()}.ttf"
        candidate.write_bytes(magic + b"\x00" * 100_000)
        assert dc._looks_like_font(candidate) is True


def test_stage_font_prefers_a_windows_font_when_present(dc, tmp_path, monkeypatch) -> None:
    existing = tmp_path / "msyh.ttc"
    existing.write_bytes(b"ttcf" + b"\x00" * 100_000)
    monkeypatch.setattr(dc, "CJK_FONT_CANDIDATES", (str(existing),))
    assert dc.stage_font(tmp_path / "apps") == str(existing)


def test_stage_font_returns_none_when_every_route_fails(dc, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(dc, "CJK_FONT_CANDIDATES", ())
    monkeypatch.setattr(dc, "run", lambda *a, **k: (1, "nope"))
    assert dc.stage_font(tmp_path / "apps") is None


# ------------------------------------------------ stale clone from earlier run

# --------------------------------------------- half-deleted tree (the g7 crash)

def test_force_remove_deletes_read_only_trees(dc, tmp_path) -> None:
    """Windows keeps .git objects read-only; ignore_errors left a corpse."""
    import os as _os
    import stat as _stat
    victim = tmp_path / "repo"
    (victim / ".git" / "objects").mkdir(parents=True)
    payload = victim / ".git" / "objects" / "pack"
    payload.write_bytes(b"x")
    _os.chmod(payload, _stat.S_IREAD)
    _os.chmod(victim / ".git" / "objects", _stat.S_IREAD | _stat.S_IEXEC)

    dc._force_remove(victim)
    assert not victim.exists(), "a read-only tree must actually be gone"


def test_force_remove_says_so_when_it_cannot_delete(dc, tmp_path, monkeypatch) -> None:
    """Silently continuing is what produced 'not a git repository'."""
    victim = tmp_path / "repo"
    victim.mkdir()
    (victim / "f").write_bytes(b"x")

    real_rmtree = dc.shutil.rmtree
    monkeypatch.setattr(dc.shutil, "rmtree", lambda *a, **k: None)   # never deletes
    with pytest.raises(dc.StepFailed) as excinfo:
        dc._force_remove(victim)
    assert "could not remove" in excinfo.value.message
    assert "holding this directory open" in excinfo.value.hint


# ------------------------------------------ curl + tar transport (the g8 fix)

def test_leanrea_comes_down_without_git(dc, tmp_path, monkeypatch) -> None:
    """git failed twice on this network; curl has never failed once.

    The whole point is that git is not invoked at all when curl succeeds.
    """
    import io
    import tarfile as _tarfile

    # A tarball shaped like GitHub's: one top-level dir, healing-comic inside.
    buffer = io.BytesIO()
    with _tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        # Must exceed 1 MB after gzip, because a small body means an error page
        # rather than a tarball.  Incompressible bytes, or repetition defeats it.
        import os as _os
        payload = _os.urandom(1_200_000)
        info = _tarfile.TarInfo("leanrea-main/healing-comic/scripts/compose.py")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    blob = buffer.getvalue()

    git_calls = []

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        text = " ".join(str(c) for c in cmd)
        if cmd[0] == "curl":
            Path(str(cmd[cmd.index("-o") + 1])).write_bytes(blob)
            return 0, ""
        if cmd[0] == "tar":
            import subprocess as _sp
            return _sp.run(cmd, capture_output=True, text=True).returncode, ""
        if "git" in cmd[0]:
            git_calls.append(text)
            return 1, "curl 56 schannel: server closed abruptly"
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    hc = dc.stage_leanrea(tmp_path, ["git"])

    assert hc.is_dir()
    assert (hc / "scripts" / "compose.py").is_file()
    assert git_calls == [], f"git must not be used when curl works: {git_calls}"
    assert hc == tmp_path / "healing-comic" / "leanrea" / "healing-comic", \
        "path must match the git layout"


def test_a_complete_copy_is_reused_without_any_download(dc, tmp_path, monkeypatch) -> None:
    already = tmp_path / "healing-comic" / "leanrea" / "healing-comic" / "scripts"
    already.mkdir(parents=True)
    (already / "compose.py").write_text("x", encoding="utf-8")

    calls = []
    monkeypatch.setattr(dc, "run", lambda cmd, **k: (calls.append(cmd), (0, ""))[1])
    hc = dc.stage_leanrea(tmp_path, ["git"])

    assert hc == tmp_path / "healing-comic" / "leanrea" / "healing-comic"
    assert calls == [], "a complete copy must not be downloaded again"


def test_a_leftover_broken_clone_is_cleared_before_fetching(dc, tmp_path, monkeypatch) -> None:
    """g5-g8 all fought the same corpse; it must not survive another run."""
    import io
    import tarfile as _tarfile

    stale = tmp_path / "healing-comic" / "leanrea"
    (stale / ".git").mkdir(parents=True)
    (stale / ".git" / "HEAD").write_text("half deleted", encoding="utf-8")

    buffer = io.BytesIO()
    with _tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        import os as _os
        payload = _os.urandom(1_200_000)
        info = _tarfile.TarInfo("leanrea-main/healing-comic/scripts/compose.py")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    blob = buffer.getvalue()

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        if cmd[0] == "curl":
            Path(str(cmd[cmd.index("-o") + 1])).write_bytes(blob)
            return 0, ""
        if cmd[0] == "tar":
            import subprocess as _sp
            return _sp.run(cmd, capture_output=True, text=True).returncode, ""
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    notices = []
    hc = dc.stage_leanrea(tmp_path, ["git"], notice=notices.append)

    assert hc.is_dir()
    assert (hc / "scripts" / "compose.py").is_file()
    assert any("leftover clone" in n for n in notices)


# ------------------------------------------------ architecture after the move
#
# curl is now the transport and git the fallback.  These replace the tests that
# assumed the opposite, so what is asserted matches what actually runs.

def test_git_is_only_a_fallback(dc, tmp_path, monkeypatch) -> None:
    """When curl fails the run must still try git rather than give up."""
    monkeypatch.setattr(dc, "_fetch_leanrea_tarball", lambda *a, **k: None)

    seen = []

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        text = " ".join(str(c) for c in cmd)
        seen.append(text)
        if "clone" in cmd:
            target = Path(str(cmd[-1]))
            (target / ".git").mkdir(parents=True, exist_ok=True)
            (target / "healing-comic").mkdir(parents=True, exist_ok=True)
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    notices = []
    hc = dc.stage_leanrea(tmp_path, ["git"], notice=notices.append)

    assert hc.is_dir()
    assert any("falling back to git" in n for n in notices)
    assert any(" clone " in f" {s} " for s in seen)


def test_a_broken_earlier_clone_never_reaches_git(dc, tmp_path, monkeypatch) -> None:
    """g5-g8 all tripped over the same corpse; it must be cleared first."""
    import io
    import os as _os
    import tarfile as _tarfile

    stale = tmp_path / "healing-comic" / "leanrea"
    (stale / ".git").mkdir(parents=True)
    (stale / ".git" / "HEAD").write_text("half deleted", encoding="utf-8")

    buffer = io.BytesIO()
    with _tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        payload = _os.urandom(1_200_000)
        info = _tarfile.TarInfo("leanrea-main/healing-comic/scripts/compose.py")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    blob = buffer.getvalue()

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        text = " ".join(str(c) for c in cmd)
        if cmd[0] == "curl":
            Path(str(cmd[cmd.index("-o") + 1])).write_bytes(blob)
            return 0, ""
        if cmd[0] == "tar":
            import subprocess as _sp
            return _sp.run(cmd, capture_output=True, text=True).returncode, ""
        raise AssertionError(f"git must not run, got: {text}")

    monkeypatch.setattr(dc, "run", fake_run)
    notices = []
    hc = dc.stage_leanrea(tmp_path, ["git"], notice=notices.append)

    assert hc.is_dir()
    assert any("leftover clone" in n for n in notices)


def test_a_corrupt_download_is_rejected(dc, tmp_path, monkeypatch) -> None:
    """A 200 response that is an error page must not be unpacked as the app."""
    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        if cmd[0] == "curl":
            Path(str(cmd[cmd.index("-o") + 1])).write_bytes(b"<html>404</html>" * 1000)
            return 0, ""
        if cmd[0] == "tar":
            import subprocess as _sp
            return _sp.run(cmd, capture_output=True, text=True).returncode, ""
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    work = tmp_path / "healing-comic"
    work.mkdir()
    assert dc._fetch_leanrea_tarball(tmp_path, work, None) is None
    assert not (work / "healing-comic").exists()


# ---------------------------------------- truncated download (the g9 traceback)

def test_a_truncated_archive_is_detected(dc, tmp_path) -> None:
    """EOFError is not an OSError, which is how g9 leaked a traceback."""
    import gzip
    good = tmp_path / "good.tgz"
    with gzip.open(good, "wb") as handle:
        handle.write(b"payload" * 10_000)
    assert dc._archive_is_complete(good) == (True, "ok")

    # Cut in half: a real dropped connection loses far more than the trailing
    # padding, and 500 bytes can still leave a readable stream.
    truncated = tmp_path / "cut.tgz"
    truncated.write_bytes(good.read_bytes()[: len(good.read_bytes()) // 2])
    healthy, why = dc._archive_is_complete(truncated)
    assert healthy is False
    assert "EOFError" in why


def test_a_truncated_download_is_retried_and_recovers(dc, tmp_path, monkeypatch) -> None:
    """The operator's exact failure: 286 MB ending mid-stream."""
    import gzip
    import io
    import os as _os
    import tarfile as _tarfile

    buffer = io.BytesIO()
    with _tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        payload = _os.urandom(3_000_000)
        info = _tarfile.TarInfo("leanrea-main/healing-comic/scripts/compose.py")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    good = buffer.getvalue()
    # Still above the 1 MB sanity floor, so the truncation check is what
    # rejects it - not the "this looks like an error page" guard.
    cut = good[: max(1_200_000, len(good) // 2)]

    state = {"n": 0}

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        if cmd[0] == "curl":
            state["n"] += 1
            dest = Path(str(cmd[cmd.index("-o") + 1]))
            dest.write_bytes(cut if state["n"] == 1 else good)
            return 0, ""
        if cmd[0] == "tar":
            import subprocess as _sp
            return _sp.run(cmd, capture_output=True, text=True).returncode, ""
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    notices = []
    work = tmp_path / "healing-comic"
    work.mkdir()
    result = dc._fetch_leanrea_tarball(tmp_path, work, notices.append)

    assert result is not None, "the retry must recover"
    assert (result / "scripts" / "compose.py").is_file()
    assert state["n"] == 2, "exactly one retry should have been needed"
    assert any("incomplete" in n for n in notices)


def test_an_unexpected_exception_is_not_a_traceback(dc, tmp_path, monkeypatch, capsys) -> None:
    """Whatever goes wrong, the operator sees a result, not a stack trace."""
    def boom(*_a, **_k):
        raise EOFError("Compressed file ended before the end-of-stream marker")

    monkeypatch.setattr(dc, "deploy", boom)
    code = dc.main(["--root", str(tmp_path / "apps")])

    assert code == 1
    out = capsys.readouterr().out
    assert "Traceback (most recent call last)" not in out
    assert "FAILED [internal]" in out
    assert "not your machine" in out


# -------------------------------- contents API transport (the 286 MB blocker)

def test_spec_preference_is_shared_by_downloader_and_chooser(dc, tmp_path) -> None:
    """They disagreed once: the downloader fetched spec-3-7, find_spec wanted
    spec-xhs8, and the render died with 'no usable spec file'."""
    import json as _json
    (tmp_path / "examples").mkdir(parents=True)
    for name in dc.SPEC_PREFERENCE:
        (tmp_path / "examples" / name).write_text(_json.dumps([]), encoding="utf-8")
    assert dc.find_spec(tmp_path).name == dc.SPEC_PREFERENCE[0]


def test_find_spec_lists_what_it_found(dc, tmp_path) -> None:
    (tmp_path / "examples").mkdir(parents=True)
    (tmp_path / "examples" / "something-else.json").write_text("[]", encoding="utf-8")
    with pytest.raises(dc.StepFailed) as excinfo:
        dc.find_spec(tmp_path)
    assert "something-else.json" in excinfo.value.hint


def test_api_transport_uses_api_urls_not_raw(dc, tmp_path, monkeypatch) -> None:
    """raw.githubusercontent.com is unreachable here; its URLs must never be used."""
    import json as _json

    requested = []

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        if cmd[0] == "curl":
            url = cmd[-1]
            requested.append(url)
            has_o = "-o" in cmd
            dest = Path(str(cmd[cmd.index("-o") + 1])) if has_o else None
            if "contents/healing-comic/scripts" in url and not url.endswith(".py"):
                payload = [{"type": "file", "name": "compose.py",
                            "url": f"{dc.API_ROOT}/healing-comic/scripts/compose.py"}]
            elif url.endswith("compose.py"):
                payload = b"print('hi')\n"
            elif "contents/healing-comic/references" in url:
                payload = []
            elif "contents/healing-comic/examples" in url and not url.endswith(".json"):
                payload = [{"type": "file", "name": dc.SPEC_PREFERENCE[0],
                            "url": f"{dc.API_ROOT}/healing-comic/examples/{dc.SPEC_PREFERENCE[0]}"}]
            elif url.endswith(".json"):
                payload = b"[]"
            else:
                payload = []
            body = payload if isinstance(payload, bytes) else _json.dumps(payload).encode()
            if dest is None:
                return 0, body.decode("utf-8", "replace")   # _api_list reads stdout
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
            return 0, ""
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    work = tmp_path / "healing-comic"
    work.mkdir()
    result = dc._fetch_leanrea_api(work, None)

    assert result is not None
    assert (result / "scripts" / "compose.py").is_file()
    assert not any("raw.githubusercontent.com" in u for u in requested), requested


def test_api_transport_lands_in_the_same_place_as_the_others(dc, tmp_path, monkeypatch) -> None:
    """Whichever transport wins, the paths in the logs must not change."""
    import json as _json

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        if cmd[0] == "curl":
            url = cmd[-1]
            has_o = "-o" in cmd
            dest = Path(str(cmd[cmd.index("-o") + 1])) if has_o else None
            if "scripts" in url and not url.endswith(".py"):
                payload = [{"type": "file", "name": "compose.py",
                            "url": f"{dc.API_ROOT}/healing-comic/scripts/compose.py"}]
            elif url.endswith("compose.py"):
                payload = b"x"
            elif "examples" in url and not url.endswith(".json"):
                payload = [{"type": "file", "name": dc.SPEC_PREFERENCE[0],
                            "url": f"{dc.API_ROOT}/healing-comic/examples/spec.json"}]
            elif url.endswith(".json"):
                payload = b"[]"
            else:
                payload = []
            body = payload if isinstance(payload, bytes) else _json.dumps(payload).encode()
            if dest is None:
                return 0, body.decode("utf-8", "replace")   # _api_list reads stdout
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
            return 0, ""
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    work = tmp_path / "healing-comic"
    work.mkdir()
    result = dc._fetch_leanrea_api(work, None)
    assert result == work / "leanrea" / "healing-comic"


def test_api_failure_falls_through_to_git(dc, tmp_path, monkeypatch, no_network) -> None:
    monkeypatch.setattr(dc, "_fetch_leanrea_tarball", lambda *a, **k: None)
    monkeypatch.setattr(dc, "_fetch_leanrea_api", lambda *a, **k: None)

    seen = []

    def fake_run(cmd, cwd=None, timeout=1800, capture=True):
        seen.append(" ".join(str(c) for c in cmd))
        if "clone" in cmd:
            target = Path(str(cmd[-1]))
            (target / ".git").mkdir(parents=True, exist_ok=True)
            (target / "healing-comic").mkdir(parents=True, exist_ok=True)
        return 0, ""

    monkeypatch.setattr(dc, "run", fake_run)
    notices = []
    hc = dc.stage_leanrea(tmp_path, ["git"], notice=notices.append)

    assert hc.is_dir()
    assert any("falling back to git" in n for n in notices)
