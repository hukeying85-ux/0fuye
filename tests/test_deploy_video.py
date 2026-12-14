#!/usr/bin/env python3
"""The video stack script: wheel choice, resumable torch, clip receipt."""

import ast
import importlib.util
import json
from pathlib import Path
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "cgmd-hub" / "scripts"


def _load(name):
    # register under its real name: deploy_video does "import deploy_models", and
    # a second copy of that module would have its own PartialDownload class
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


models = _load("deploy_models")
video = _load("deploy_video")


def _index_html(*rows):
    base = '<a href="/whl/cu121/%s">%s</a>\n'
    return "".join(base % (row, row) for row in rows)


# ---------------------------------------------------------------------------
# choosing the wheel
# ---------------------------------------------------------------------------
def test_pick_wheel_takes_the_newest_matching_cuda_build():
    html = _index_html(
        "torch-2.4.1%2Bcu121-cp312-cp312-win_amd64.whl",
        "torch-2.5.1%2Bcu121-cp312-cp312-win_amd64.whl",
        "torch-2.5.1%2Bcu121-cp311-cp311-win_amd64.whl",   # wrong interpreter
        "torch-2.5.1%2Bcu121-cp312-cp312-linux_x86_64.whl",  # wrong platform
        "torch-2.6.0%2Bcu124-cp312-cp312-win_amd64.whl",     # wrong cuda line
        "torch-2.7.0%2Bcu121-cp312-cp312-win_amd64.whl",
        "torch-2.8.0%2Bcu121-cp312-cp312-win_amd64.whl",
    )
    wheel = video.pick_wheel(html)
    assert wheel["version"] == "2.8.0"
    assert wheel["platform"] == "win_amd64"
    assert wheel["url"].endswith("torch-2.8.0%2Bcu121-cp312-cp312-win_amd64.whl")


def test_pick_wheel_reads_hrefs_that_carry_a_sha256_fragment():
    """PyPI-style pages end every link with #sha256=...; missing that was a bug."""
    html = ('<a href="/whl/cu121/torch-2.5.1%2Bcu121-cp312-cp312-win_amd64.whl'
            '#sha256=deadbeef">torch</a>')
    wheel = video.pick_wheel(html)
    assert wheel is not None
    assert wheel["version"] == "2.5.1"
    assert wheel["url"].endswith("torch-2.5.1%2Bcu121-cp312-cp312-win_amd64.whl")


def test_a_wheel_url_is_built_from_the_page_it_came_from():
    """Measured: a cu126 wheel was requested under the cu121 prefix -> HTTP 403."""
    html = '<a href="/whl/cu126/torch-2.14.1%2Bcu126-cp312-cp312-win_amd64.whl#sha256=aa">t</a>'
    wheel = video.pick_wheel(html, cuda_tag="", base="https://download.pytorch.org/whl/cu126")
    assert wheel["url"] == ("https://download.pytorch.org/whl/cu126/"
                            "torch-2.14.1%2Bcu126-cp312-cp312-win_amd64.whl")


def _old_torch_versions(name):
    return OLD_TORCH_SET.get(name)


def test_a_wheel_that_403s_is_a_failure_not_a_zero_byte_file(monkeypatch, tmp_path):
    monkeypatch.setattr(video, "module_version", _old_torch_versions)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    monkeypatch.setattr(video, "find_torch_wheel", lambda log=None: MODERN_TORCH_WHEEL)
    monkeypatch.setattr(video.models, "probe", lambda url, timeout=20: {"status": 403,
                                                                        "length": None})
    monkeypatch.setattr(video, "_run", lambda *a, **k: pytest.fail("pip must not run"))
    receipt = video.install(tmp_path / "work")
    item = _item(receipt, "torch-cuda")
    assert item["status"] == "failed"
    assert "403" in item["errors"][0]
    assert receipt["ok"] is False


def test_a_half_downloaded_wheel_is_deferred_not_installed(monkeypatch, tmp_path):
    monkeypatch.setattr(video, "module_version", _old_torch_versions)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    monkeypatch.setattr(video, "find_torch_wheel", lambda log=None: MODERN_TORCH_WHEEL)
    monkeypatch.setattr(video.models, "probe", lambda url, timeout=20: {"status": 200,
                                                                       "length": 10_000})

    def fake_parallel(url, dest, total, threads=6, chunk=8 * 1024 * 1024, attempts=8,
                      log=None, deadline=None):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"0" * 4096)      # a run that stopped early
        return {"url": url, "bytes": 4096}

    monkeypatch.setattr(video.models, "parallel_download", fake_parallel)
    monkeypatch.setattr(video, "_run", lambda *a, **k: pytest.fail("pip must not run"))
    receipt = video.install(tmp_path / "work")
    item = _item(receipt, "torch-cuda")
    assert item["status"] == "deferred"
    assert item["missing_bytes"] == 10_000 - 4096
    assert receipt["ok"] is True               # waiting is not failing


def _weights_on_disk(monkeypatch, tmp_path):
    paths = {}
    for name, rel in (("sd15-base", "checkpoints/base.safetensors"),
                      ("animatediff-v2", "animatediff/mm.ckpt"),
                      ("vae-840000", "vae/vae.safetensors")):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"w")
        paths[name] = path
    monkeypatch.setattr(video, "model_paths", lambda root: paths)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.7.1+cu126",
                                                              "cuda": True}})
    return paths


def test_render_uses_the_adapter_that_is_already_on_disk(monkeypatch, tmp_path):
    """Measured: render() raised UnboundLocalError here, because the fallback
    branch assigned a local named adapter_dir over the helper of that name."""
    _weights_on_disk(monkeypatch, tmp_path)
    adapter = tmp_path / "adapter"
    adapter.mkdir()
    monkeypatch.setattr(video, "adapter_ready", lambda root: True)
    monkeypatch.setattr(video, "adapter_dir", lambda root: adapter)
    monkeypatch.setattr(video, "ensure_adapter_dir",
                        lambda *a, **k: pytest.fail("nothing to fetch"))
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["payload"] = json.loads(cmd[3])
        out = Path(seen["payload"]["mp4"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")
        return {"exit_code": 0, "stderr_tail": [], "stdout_tail": []}

    monkeypatch.setattr(video, "_run", fake_run)
    receipt = video.render(tmp_path / "root", tmp_path / "out", "a courier")
    assert seen["payload"]["adapter_dir"] == str(adapter)
    assert receipt["bytes"] == 3


def test_render_fetches_the_adapter_only_after_the_ckpt_fails(monkeypatch, tmp_path):
    _weights_on_disk(monkeypatch, tmp_path)
    monkeypatch.setattr(video, "adapter_ready", lambda root: False)
    fetched = tmp_path / "adapter-fetched"
    fetched.mkdir()
    calls = []

    def fake_ensure(root, **kwargs):
        calls.append("ensure")
        return fetched

    monkeypatch.setattr(video, "ensure_adapter_dir", fake_ensure)
    labels = []

    def fake_run(cmd, **kwargs):
        payload = json.loads(cmd[3])
        labels.append("fetched" if payload["adapter_dir"] else "single-file")
        if not payload["adapter_dir"]:
            return {"exit_code": 1, "stdout_tail": [],
                    "stderr_tail": ["OSError: Unable to load weights from checkpoint file "
                                    "for mm_sd_v15_v2.ckpt"]}
        out = Path(payload["mp4"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")
        return {"exit_code": 0, "stderr_tail": [], "stdout_tail": []}

    monkeypatch.setattr(video, "_run", fake_run)
    receipt = video.render(tmp_path / "root", tmp_path / "out", "a courier")
    assert labels == ["single-file", "fetched"]
    assert calls == ["ensure"]
    assert receipt["attempts"][-1]["adapter"] == "diffusers-format"


def test_a_crash_in_the_renderer_still_writes_the_earlier_stages(monkeypatch, tmp_path):
    """Measured: an UnboundLocalError in render() escaped main(), so the receipt
    was never written and the survey and install results were lost with it."""
    monkeypatch.setattr(video, "survey", lambda root, work: {"action": "survey", "ok": True,
                                                             "summary": "survey ok"})

    def fake_install(work, **kwargs):
        return {"action": "install", "ok": True, "items": [], "summary": "install ok"}

    monkeypatch.setattr(video, "install", fake_install)

    def boom(*a, **k):
        raise RuntimeError("cannot access local variable")

    monkeypatch.setattr(video, "render_with_repair", boom)
    out = tmp_path / "receipt.json"
    code = video.main(["--action", "auto", "--root", str(tmp_path / "r"),
                       "--work", str(tmp_path / "w"), "--out", str(out)])
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert code == 1
    assert receipt["ok"] is False
    assert "RuntimeError" in receipt["error"]
    assert [stage["action"] for stage in receipt["stages"]] == ["survey", "install"]


def test_pip_walks_past_a_mirror_that_answers_with_nothing(monkeypatch, tmp_path):
    """Measured: pip.conf pointed at a mirror, which replied "versions: none"."""
    monkeypatch.setattr(video, "module_version", lambda name: None)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.6.0+cu124",
                                                              "cuda": True}})
    seen = []

    def fake_run(command, timeout=1800, log=None):
        index = command[command.index("--index-url") + 1] if "--index-url" in command else "(none)"
        seen.append(index)
        if index == video.PIP_INDEXES[0]:
            return {"command": command, "exit_code": 1, "seconds": 1.0, "stdout_tail": [],
                    "stderr_tail": ["ERROR: No matching distribution found for diffusers>=0.27"]}
        return {"command": command, "exit_code": 0, "seconds": 9.0,
                "stdout_tail": ["Successfully installed diffusers-0.33.0"], "stderr_tail": []}

    monkeypatch.setattr(video, "_run", fake_run)
    receipt = video.install(tmp_path / "work")
    item = _item(receipt, "runtime-packages")
    assert item["status"] == "downloaded"
    assert item["index"] == video.PIP_INDEXES[1]
    assert [attempt["exit_code"] for attempt in item["attempts"]] == [1, 0]
    assert seen[0] == "https://pypi.org/simple"
    assert receipt["ok"] is True


def test_pip_says_which_indexes_it_tried_when_all_of_them_fail(monkeypatch, tmp_path):
    monkeypatch.setattr(video, "module_version", lambda name: None)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    monkeypatch.setattr(video, "_run", lambda *a, **k: {
        "command": a[0], "exit_code": 1, "seconds": 1.0, "stdout_tail": [],
        "stderr_tail": ["ERROR: no network"]})
    receipt = video.install(tmp_path / "work")
    item = _item(receipt, "runtime-packages")
    assert item["status"] == "failed"
    assert len(item["attempts"]) == len(video.PIP_INDEXES) + 1
    assert receipt["ok"] is False


def test_pick_wheel_ignores_release_candidates_and_says_nothing_when_empty():
    html = _index_html("torch-2.9.0rc1%2Bcu121-cp312-cp312-win_amd64.whl",
                       "torch-2.5.1%2Bcu121-cp312-cp312-win_amd64.whl")
    assert video.pick_wheel(html)["version"] == "2.5.1"
    assert video.pick_wheel("") is None
    assert video.pick_wheel(_index_html("torch-2.5.1%2Bcu121-cp311-cp311-win_amd64.whl")) is None


# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------
def _item(receipt, name):
    for entry in receipt["items"]:
        if entry["name"] == name:
            return entry
    raise AssertionError("no %s in %s" % (name, [e["name"] for e in receipt["items"]]))


OLD_TORCH_WHEEL = {"url": "https://download.pytorch.org/whl/cu121/torch-2.5.1%2Bcu121-cp312-cp312-win_amd64.whl",
                   "version": "2.5.1", "cuda": "cu121", "platform": "win_amd64",
                   "python_tag": "312"}
MODERN_TORCH_WHEEL = {"url": "https://download.pytorch.org/whl/cu126/torch-2.7.1%2Bcu126-cp312-cp312-win_amd64.whl",
                      "version": "2.7.1", "cuda": "cu126", "platform": "win_amd64",
                      "python_tag": "312"}


EVERYTHING_OK = {"torch": "2.6.0+cu124", "diffusers": "0.35.0", "transformers": "4.46.0",
                 "accelerate": "1.0.0", "imageio": "2.36.0", "imageio-ffmpeg": "0.5.1",
                 "safetensors": "0.4.5"}


# a box that is consistent on the old line: nothing needs pinning, so pip is not
# expected to run at all in the two tests that use it
OLD_TORCH_SET = dict(EVERYTHING_OK, torch="2.5.1+cu121", diffusers="0.32.2",
                     transformers="4.49.0")


def test_install_is_a_no_op_when_torch_has_cuda_and_packages_are_there(monkeypatch, tmp_path):
    monkeypatch.setattr(video, "module_version", lambda name: EVERYTHING_OK.get(name))
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.6.0+cu124",
                                                              "cuda": True}})
    monkeypatch.setattr(video, "_run", lambda *a, **k: pytest.fail("nothing to install"))
    receipt = video.install(tmp_path / "work")
    assert receipt["ok"] is True
    assert receipt["deferred"] == []
    assert [item["status"] for item in receipt["items"]] == ["present", "present"]


def test_install_defers_the_wheel_instead_of_failing_when_the_budget_ends(monkeypatch, tmp_path):
    monkeypatch.setattr(video, "module_version", lambda name: EVERYTHING_OK.get(name))
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {}})
    monkeypatch.setattr(video, "find_torch_wheel", lambda log=None: {
        "url": "https://download.pytorch.org/whl/cu121/torch-2.5.1%2Bcu121-cp312-cp312-win_amd64.whl",
        "version": "2.5.1", "cuda": "cu121", "platform": "win_amd64", "python_tag": "312"})
    monkeypatch.setattr(models, "probe", lambda url, timeout=20: {"status": 200,
                                                                 "length": 2_470_000_000})

    def stop(url, dest, total, threads=6, chunk=8 * 1024 * 1024, attempts=8, log=None,
             deadline=None):
        raise models.PartialDownload("torch: 1.9 GB still missing", written=500_000_000,
                                     missing=1_970_000_000)

    monkeypatch.setattr(models, "parallel_download", stop)
    receipt = video.install(tmp_path / "work", deadline_seconds=600)
    assert receipt["ok"] is True                     # waiting is not failing
    assert receipt["deferred"] == ["torch-cuda"]
    item = [entry for entry in receipt["items"] if entry["name"] == "torch-cuda"][0]
    assert item["missing_bytes"] == 1_970_000_000
    assert "waiting for the next run" in video.summarise(receipt)


def test_install_reports_a_failure_when_no_cuda_wheel_exists(monkeypatch, tmp_path):
    monkeypatch.setattr(video, "module_version", lambda name: EVERYTHING_OK.get(name))
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {}})

    def none(log=None):
        raise video.VideoError("no CUDA torch wheel found: 403")

    monkeypatch.setattr(video, "find_torch_wheel", none)
    receipt = video.install(tmp_path / "work")
    assert receipt["ok"] is False
    item = [entry for entry in receipt["items"] if entry["name"] == "torch-cuda"][0]
    assert item["status"] == "failed"
    assert "no CUDA torch wheel" in item["errors"][0]


# ---------------------------------------------------------------------------
# torch <-> diffusers versions
# ---------------------------------------------------------------------------
def test_the_pin_follows_the_torch_that_is_actually_installed():
    assert video.wanted_diffusers("2.5.1+cu121") == video.DIFFUSERS_PINNED
    assert video.wanted_diffusers("2.4.1") == video.DIFFUSERS_PINNED
    assert video.wanted_diffusers("2.6.0+cu124") == video.DIFFUSERS_FLOOR
    assert video.wanted_diffusers("2.7.1") == video.DIFFUSERS_FLOOR
    assert video.wanted_diffusers(None) == video.DIFFUSERS_FLOOR


def test_transformers_is_pinned_with_diffusers_because_the_pair_must_fit():
    """transformers 5.25 dropped FLAX_WEIGHTS_NAME, which diffusers 0.32 imports."""
    assert video.wanted_transformers("2.5.1+cu121") == video.TRANSFORMERS_PINNED
    assert video.wanted_transformers("2.6.0") == video.TRANSFORMERS_FLOOR
    assert video.repair_specs("2.5.1+cu121") == [video.DIFFUSERS_PINNED,
                                                 video.TRANSFORMERS_PINNED]
    assert video.needs_repair("cannot import name 'FLAX_WEIGHTS_NAME' from "
                              "'transformers.utils'") is True
    assert video.needs_repair("CUDA out of memory") is False


def test_version_tuple_reads_what_metadata_gives():
    assert video.version_tuple("2.5.1+cu121") == (2, 5, 1)
    assert video.version_tuple("0.35.0.dev0") == (0, 35, 0)
    assert video.version_tuple("") == ()
    assert video.version_tuple(None) == ()


def test_install_downgrades_diffusers_when_torch_is_older_than_it_wants(monkeypatch, tmp_path):
    """Measured: torch 2.5.1 + diffusers 0.35 -> "MotionAdapter requires torch>=2.6"."""
    versions = {"torch": "2.5.1+cu121", "diffusers": "0.35.0", "transformers": "5.25.0",
                "accelerate": "1.0.0", "imageio": "2.36.0", "imageio-ffmpeg": "0.5.1",
                "safetensors": "0.4.5"}
    monkeypatch.setattr(video, "module_version", lambda name: versions.get(name))
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    seen = {}

    def fake_run(command, timeout=1800, log=None):
        seen["command"] = command
        return {"command": command, "exit_code": 0, "seconds": 3.0,
                "stdout_tail": ["Successfully installed diffusers-0.32.2"], "stderr_tail": []}

    monkeypatch.setattr(video, "find_torch_wheel", lambda log=None: OLD_TORCH_WHEEL)
    monkeypatch.setattr(video, "_run", fake_run)
    receipt = video.install(tmp_path / "work")
    assert video.DIFFUSERS_PINNED in seen["command"]
    assert video.TRANSFORMERS_PINNED in seen["command"]
    assert _item(receipt, "runtime-packages")["status"] == "downloaded"
    assert _item(receipt, "torch-cuda").get("upgrade_skipped")
    assert receipt["ok"] is True


def test_a_transformers_that_is_too_new_is_downgraded_on_its_own(monkeypatch, tmp_path):
    versions = dict(EVERYTHING_OK, torch="2.5.1+cu121", diffusers="0.32.2",
                    transformers="5.25.0")
    monkeypatch.setattr(video, "module_version", lambda name: versions.get(name))
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    seen = {}

    def fake_run(command, timeout=1800, log=None):
        seen["command"] = command
        return {"command": command, "exit_code": 0, "seconds": 2.0,
                "stdout_tail": ["Successfully installed transformers-4.49.0"], "stderr_tail": []}

    monkeypatch.setattr(video, "find_torch_wheel", lambda log=None: OLD_TORCH_WHEEL)
    monkeypatch.setattr(video, "_run", fake_run)
    receipt = video.install(tmp_path / "work")
    assert video.TRANSFORMERS_PINNED in seen["command"]
    assert video.DIFFUSERS_PINNED not in seen["command"]   # 0.32.2 already fits
    assert receipt["ok"] is True


def test_an_old_torch_is_upgraded_when_a_newer_cuda_wheel_exists(monkeypatch, tmp_path):
    """torch 2.5.1 cannot satisfy the modern pair; 2.7.1+cu126 can."""
    versions = dict(EVERYTHING_OK, torch="2.5.1+cu121")
    monkeypatch.setattr(video, "module_version", lambda name: versions.get(name))
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    monkeypatch.setattr(video, "find_torch_wheel", lambda log=None: MODERN_TORCH_WHEEL)
    monkeypatch.setattr(video.models, "probe", lambda url, timeout=20: {"status": 200,
                                                                       "length": 2048})
    downloaded = {}

    def fake_parallel(url, dest, total, threads=6, chunk=8 * 1024 * 1024, attempts=8,
                      log=None, deadline=None):
        downloaded["url"] = url
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"0" * total)
        return {"url": url, "bytes": total, "written_bytes": total, "seconds": 1.0}

    monkeypatch.setattr(video.models, "parallel_download", fake_parallel)
    commands = []

    def fake_run(command, timeout=1800, log=None):
        commands.append(command)
        return {"command": command, "exit_code": 0, "seconds": 5.0,
                "stdout_tail": ["Successfully installed torch-2.7.1+cu126"], "stderr_tail": []}

    monkeypatch.setattr(video, "_run", fake_run)
    receipt = video.install(tmp_path / "work")
    torch_item = _item(receipt, "torch-cuda")
    assert torch_item["status"] == "downloaded"
    assert torch_item["upgrade_from"] == "2.5.1+cu121"
    assert torch_item["version"] == "2.7.1+cu126"
    assert "cu126" in downloaded["url"]
    assert receipt["ok"] is True


def test_a_render_that_says_torch_is_too_old_is_repaired_once(monkeypatch, tmp_path):
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "module_version", lambda name: (
        "2.5.1+cu121" if name == "torch" else None))
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    calls = {"render": 0, "install": 0}

    def flaky_render(*args, **options):
        calls["render"] += 1
        if calls["render"] == 1:
            raise video.VideoError("render failed (exit 1): MotionAdapter requires "
                                   "`torch>=2.6` but a compatible version was not found")
        return {"action": "render", "ok": True, "summary": "render: 400 KB, 16 frames"}

    def fake_install(work, deadline_seconds=0, threads=6, log=None, extra_specs=None):
        calls["install"] += 1
        assert video.DIFFUSERS_PINNED in extra_specs
        return {"action": "install", "ok": True, "items": [], "deferred": []}

    monkeypatch.setattr(video, "render", flaky_render)
    monkeypatch.setattr(video, "install", fake_install)
    result = video.render_with_repair(root, tmp_path / "out", tmp_path / "work", "a boat")
    assert result["ok"] is True
    assert calls == {"render": 2, "install": 1}


def test_the_repair_path_hands_render_only_render_arguments(monkeypatch, tmp_path):
    """Measured: TypeError: render() got an unexpected keyword argument 'threads'."""
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    seen = {}

    def strict_render(root_, outdir, prompt, log=None, frames=16, steps=12, size=512,
                      fps=8, seed=42, guidance=7.5, embed_max_bytes=1200000, timeout=1800,
                      threads=6, deadline=None):
        seen["kwargs"] = sorted(k for k in locals() if k not in ("root_", "outdir", "prompt"))
        return {"action": "render", "ok": True, "summary": "render: fine"}

    monkeypatch.setattr(video, "render", strict_render)
    result = video.render_with_repair(root, tmp_path / "out", tmp_path / "work", "a boat",
                                      threads=6, frames=16)
    assert result["ok"] is True
    assert "threads" in seen["kwargs"]          # render takes it for its own downloads
    assert "extra_specs" not in seen["kwargs"]  # install's knob does not leak


def test_a_render_failure_that_is_not_a_version_clash_is_not_retried(monkeypatch, tmp_path):
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    calls = {"install": 0}

    def boom(*args, **options):
        raise video.VideoError("render failed (exit 1): CUDA out of memory")

    monkeypatch.setattr(video, "render", boom)
    monkeypatch.setattr(video, "install", lambda *a, **k: calls.__setitem__("install", 1))
    with pytest.raises(video.VideoError):
        video.render_with_repair(root, tmp_path / "out", tmp_path / "work", "a boat")
    assert calls["install"] == 0


# ---------------------------------------------------------------------------
# render
# ---------------------------------------------------------------------------
def _fake_weights(tmp_path):
    root = tmp_path / "models"
    for path in video.model_paths(root).values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"0" * 16)
    return root


def test_render_refuses_without_the_weights_the_box_already_downloaded(tmp_path):
    with pytest.raises(video.VideoError) as exc:
        video.render(tmp_path / "models", tmp_path / "out", "a boat")
    assert "missing weights" in str(exc.value)
    assert "sd15-base" in str(exc.value)


def test_render_refuses_when_torch_has_no_cuda(monkeypatch, tmp_path):
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1", "cuda": False}})
    with pytest.raises(video.VideoError) as exc:
        video.render(root, tmp_path / "out", "a boat")
    assert "not installed with CUDA" in str(exc.value)


def test_render_embeds_a_small_clip_so_it_can_ride_in_the_receipt(monkeypatch, tmp_path):
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})

    def fake_run(command, timeout=1800, log=None):
        mp4 = pathlib.Path(json.loads(command[-1])["mp4"])
        mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 400)
        return {"command": command, "exit_code": 0, "seconds": 1.0,
                "stdout_tail": [json.dumps({"frames": 16, "seconds": 41.3,
                                            "peak_vram_gb": 7.8,
                                            "device": "NVIDIA RTX A4000"})],
                "stderr_tail": [""]}

    monkeypatch.setattr(video, "_run", fake_run)
    receipt = video.render(root, tmp_path / "out", "a paper boat", frames=16, steps=12)
    assert receipt["ok"] is True
    assert receipt["embedded"] is True
    assert receipt["frames"] == 16
    assert receipt["peak_vram_gb"] == 7.8
    assert receipt["device"] == "NVIDIA RTX A4000"
    assert len(receipt["mp4_base64"]) > 100
    import base64
    assert base64.b64decode(receipt["mp4_base64"]).startswith(b"\x00\x00\x00\x18ftypmp42")
    assert "render:" in receipt["summary"]


def test_render_leaves_a_big_clip_on_disk_and_does_not_pretend(monkeypatch, tmp_path):
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})

    def fake_run(command, timeout=1800, log=None):
        mp4 = pathlib.Path(json.loads(command[-1])["mp4"])
        mp4.write_bytes(b"y" * 5000)
        return {"command": command, "exit_code": 0, "seconds": 2.0,
                "stdout_tail": [json.dumps({"frames": 24, "seconds": 99.0,
                                            "peak_vram_gb": 9.1, "device": "A4000"})],
                "stderr_tail": [""]}

    monkeypatch.setattr(video, "_run", fake_run)
    receipt = video.render(root, tmp_path / "out", "a boat", embed_max_bytes=1000)
    assert receipt["embedded"] is False
    assert "mp4_base64" not in receipt
    assert "larger than" in receipt["embed_note"]
    assert "(not embedded)" in receipt["summary"]


def test_an_unreadable_ckpt_falls_back_to_the_diffusers_format_adapter(monkeypatch, tmp_path):
    """Measured: OSError: Unable to load weights from checkpoint file for mm_sd_v15_v2.ckpt."""
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    calls = []

    def fake_run(command, timeout=1800, log=None):
        payload = json.loads(command[-1])
        calls.append(payload.get("adapter_dir") or "(ckpt)")
        if not payload.get("adapter_dir"):
            return {"command": command, "exit_code": 1, "seconds": 2.0, "stdout_tail": [],
                    "stderr_tail": ["OSError: Unable to load weights from checkpoint file "
                                    "for mm_sd_v15_v2.ckpt"]}
        mp4 = pathlib.Path(payload["mp4"])
        mp4.write_bytes(b"\0\0\0\x18ftypmp42" + b"z" * 200)
        return {"command": command, "exit_code": 0, "seconds": 30.0,
                "stdout_tail": [json.dumps({"frames": 16, "seconds": 28.0,
                                            "peak_vram_gb": 7.2, "device": "NVIDIA RTX A4000"})],
                "stderr_tail": []}

    monkeypatch.setattr(video, "_run", fake_run)
    monkeypatch.setattr(video, "ensure_adapter_dir",
                        lambda root_, threads=6, deadline=None, log=None: tmp_path / "adapter")
    receipt = video.render(root, tmp_path / "out", "a boat", frames=16)
    assert receipt["adapter"] == "diffusers-format"
    assert [attempt["adapter"] for attempt in receipt["attempts"]] == ["single-file",
                                                                      "diffusers-format"]
    assert calls[1] == str(tmp_path / "adapter")
    assert receipt["embedded"] is True


def test_a_render_that_fails_for_another_reason_does_not_download_an_adapter(monkeypatch, tmp_path):
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    monkeypatch.setattr(video, "_run", lambda *a, **k: {
        "command": a[0], "exit_code": 1, "seconds": 2.0, "stdout_tail": [],
        "stderr_tail": ["torch.OutOfMemoryError: CUDA out of memory"]})
    monkeypatch.setattr(video, "ensure_adapter_dir",
                        lambda *a, **k: pytest.fail("no adapter download for an OOM"))
    with pytest.raises(video.VideoError) as exc:
        video.render(root, tmp_path / "out", "a boat")
    assert "render failed" in str(exc.value)
    assert "CUDA out of memory" in str(exc.value)


def test_the_adapter_fetch_resumes_and_skips_what_is_already_there(monkeypatch, tmp_path):
    monkeypatch.setattr(video.models, "probe", lambda url, timeout=20: {"status": 200,
                                                                        "length": 900})
    fetched = []

    def fake_download(url, dest, min_bytes=1, log=None, expected=None):
        fetched.append(url.rsplit("/", 1)[-1])
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"{}")
        return {"url": url, "bytes": 2}

    monkeypatch.setattr(video.models, "download", fake_download)
    (tmp_path / "AnimateDiff" / "motion-adapter-v1-5-2").mkdir(parents=True)
    (tmp_path / "AnimateDiff" / "motion-adapter-v1-5-2" / "config.json").write_text("{}",
                                                                                   encoding="utf-8")
    target = video.ensure_adapter_dir(tmp_path)
    assert target.name == "motion-adapter-v1-5-2"
    assert fetched == ["diffusion_pytorch_model.safetensors"]   # config was already there


def test_render_fails_loudly_when_the_pipeline_errors(monkeypatch, tmp_path):
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    monkeypatch.setattr(video, "_run", lambda *a, **k: {
        "command": a[0], "exit_code": 1, "seconds": 3.0, "stdout_tail": [""],
        "stderr_tail": ["OSError: CUDA out of memory"]})
    with pytest.raises(video.VideoError) as exc:
        video.render(root, tmp_path / "out", "a boat")
    assert "render failed" in str(exc.value)
    assert "CUDA out of memory" in str(exc.value)


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# animate (image-to-video from the same weights)


def test_image_render_repeats_cfg_embeddings_for_each_motion_frame():
    """The 16-frame A4000 run failed when two embeddings met 32 frame inputs."""
    tree = ast.parse(video.IMAGE_RENDER_SCRIPT)
    assignment = next(node for node in ast.walk(tree)
                      if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == 'prompt_embeds'
                              for target in node.targets))

    class Embeddings(list):
        def repeat_interleave(self, repeats, dim):
            assert dim == 0
            return [value for value in self for _ in range(repeats)]

    class Torch:
        @staticmethod
        def cat(values):
            return Embeddings(values)

    context = {'torch': Torch(), 'enc': ['positive', 'negative'], 'frames_n': 16}
    exec(compile(ast.Module(body=[assignment], type_ignores=[]), '<image-render>', 'exec'), context)
    assert context['prompt_embeds'] == ['negative'] * 16 + ['positive'] * 16


def test_animate_refuses_a_still_that_is_not_on_disk(monkeypatch, tmp_path):
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    with pytest.raises(video.VideoError) as exc:
        video.render(root, tmp_path / "out", "a sticker", image="stickers/nope.png")
    assert "image not found" in str(exc.value)


def test_render_refuses_an_unknown_format(monkeypatch, tmp_path):
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    with pytest.raises(video.VideoError) as exc:
        video.render(root, tmp_path / "out", "a boat", formats="avi")
    assert "mp4, gif or both" in str(exc.value)


def test_animate_reuses_the_same_stack_and_carries_mp4_plus_gif(monkeypatch, tmp_path):
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    still = tmp_path / "s17.png"
    still.write_bytes(b"PNG")
    seen = {}

    def fake_run(command, timeout=1800, log=None):
        seen["script"] = command[2]
        payload = json.loads(command[-1])
        seen["payload"] = payload
        pathlib.Path(payload["mp4"]).write_bytes(b"m" * 200)
        pathlib.Path(payload["gif"]).write_bytes(b"g" * 300)
        return {"command": command, "exit_code": 0, "seconds": 60.0,
                "stdout_tail": [json.dumps({"frames": 16, "seconds": 61.0,
                                            "peak_vram_gb": 8.0, "device": "A4000"})],
                "stderr_tail": [""]}

    monkeypatch.setattr(video, "_run", fake_run)
    receipt = video.render(root, tmp_path / "out", "gentle bounce", frames=16,
                           image=str(still), strength=0.6, formats="both")
    assert seen["script"] == video.IMAGE_RENDER_SCRIPT
    assert seen["payload"]["image"] == str(still)
    assert seen["payload"]["strength"] == 0.6
    assert receipt["action"] == "animate"
    assert receipt["ok"] is True
    assert receipt["embedded"] is True
    assert "animate:" in receipt["summary"]
    import base64
    assert base64.b64decode(receipt["mp4_base64"]) == b"m" * 200
    assert base64.b64decode(receipt["gif_base64"]) == b"g" * 300
    assert receipt["gif_bytes"] == 300


def test_main_animate_needs_an_image(tmp_path):
    out = tmp_path / "receipt.json"
    code = video.main(["--action", "animate", "--root", str(tmp_path / "r"),
                       "--work", str(tmp_path / "w"), "--out", str(out), "--quiet"])
    assert code == 1
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert "needs --image" in receipt["error"]


def test_main_animate_installs_the_runtime_before_the_first_render(monkeypatch, tmp_path):
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1",
                                                              "cuda": False}})
    monkeypatch.setattr(video, "render",
                        lambda *a, **k: pytest.fail("no render before install"))
    monkeypatch.setattr(video, "install",
                        lambda *a, **k: {"action": "install", "ok": True,
                                         "items": [], "summary": "install ok"})
    still = tmp_path / "s.png"
    still.write_bytes(b"x")
    out = tmp_path / "receipt.json"
    code = video.main(["--action", "animate", "--image", str(still),
                       "--root", str(tmp_path / "r"), "--work", str(tmp_path / "w"),
                       "--out", str(out), "--quiet"])
    assert code == 0
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert "re-run animate" in receipt["note"]


# survey / summary
# ---------------------------------------------------------------------------
def test_survey_says_what_is_missing_without_guessing(monkeypatch, tmp_path):
    monkeypatch.setattr(video, "gpu_info", lambda: {"devices": [], "torch": None, "gpu": ""})
    monkeypatch.setattr(video, "ffmpeg_path", lambda log=None: None)
    report = video.survey(tmp_path / "models", tmp_path / "work")
    assert report["can_render"] is False
    assert report["ffmpeg"] is None
    assert sum(1 for item in report["models"].values() if item["exists"]) == 0
    assert "models 0/3" in report["summary"]
    assert "torch absent" in report["summary"]


def test_survey_counts_the_three_weights_it_already_has(monkeypatch, tmp_path):
    root = _fake_weights(tmp_path)
    monkeypatch.setattr(video, "gpu_info", lambda: {
        "devices": [{"name": "NVIDIA RTX A4000", "driver": "596.71", "memory": "16376 MiB"}],
        "torch": {"version": "2.5.1+cu121", "cuda": True, "device": "NVIDIA RTX A4000"},
        "gpu": "NVIDIA RTX A4000"})
    monkeypatch.setattr(video, "ffmpeg_path", lambda log=None: "C:/x/ffmpeg.exe")
    report = video.survey(root, tmp_path / "work")
    assert report["can_render"] is True
    assert report["gpu"] == "NVIDIA RTX A4000"
    assert "models 3/3" in report["summary"]
    assert "cuda=True" in report["summary"]


def test_the_driver_names_the_files_the_comic_job_downloads():
    paths = video.model_paths(pathlib.Path("F:/cgmd/models"))
    names = set(paths)
    assert names == {"sd15-base", "animatediff-v2", "vae-840000"}
    assert paths["animatediff-v2"].name == "mm_sd_v15_v2.ckpt"
    assert "animatediff_models" in str(paths["animatediff-v2"])
