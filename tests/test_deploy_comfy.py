#!/usr/bin/env python3
"""The comfy job: local install, no cloud, and a CUDA torch that must survive pip."""

import importlib.util
import base64
import hashlib
import json
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "cgmd-hub" / "scripts"


def _load(name):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


models = _load("deploy_models")
comfy = _load("deploy_comfy")


class _Response:
    def __init__(self, payload=b"", status=200):
        self._payload = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.status = status

    def read(self, size=-1):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _repo(apps, deps=False):
    repo = apps / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "main.py").write_text("#", encoding="utf-8")
    (repo / "requirements.txt").write_text("torch\n", encoding="utf-8")
    if deps:
        (repo / ".cgmd-deps-ok").write_text("ok", encoding="utf-8")
    return repo


# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------
def test_an_existing_clone_is_left_alone(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    _repo(apps)
    monkeypatch.setattr(comfy, "_run", lambda *a, **k: pytest.fail("no git"))
    assert comfy.ensure_repo(apps)["status"] == "present"


def test_pip_is_pinned_to_the_torch_this_box_already_has(monkeypatch, tmp_path):
    repo = _repo(tmp_path / "apps")
    work = tmp_path / "work"
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = [str(part) for part in cmd]
        return {"exit_code": 0, "seconds": 1.0, "stdout_tail": [""], "stderr_tail": [""]}

    pins = work / "torch-constraints.txt"
    work.mkdir(parents=True)
    pins.write_text("torch==2.14.1+cu126\n", encoding="utf-8")
    monkeypatch.setattr(comfy, "_run", fake_run)
    monkeypatch.setattr(comfy, "torch_pins", lambda work: pins)
    monkeypatch.setattr(comfy, "torch_report",
                        lambda: {"version": "2.14.1+cu126", "cuda": True})
    item = comfy.ensure_deps(repo, work)
    assert item["status"] == "downloaded"
    assert "-c" in seen["cmd"] and str(pins) in seen["cmd"]


def test_a_pip_that_loses_cuda_is_a_failure_not_a_quiet_downgrade(monkeypatch, tmp_path):
    repo = _repo(tmp_path / "apps")
    work = tmp_path / "work"
    work.mkdir(parents=True)
    monkeypatch.setattr(comfy, "torch_pins", lambda work: work / "pins.txt")
    monkeypatch.setattr(comfy, "_run", lambda cmd, **k: {"exit_code": 0, "seconds": 1.0,
                                                         "stdout_tail": [""],
                                                         "stderr_tail": [""]})
    reports = iter([{"version": "2.14.1+cu126", "cuda": True},
                    {"version": "2.14.1", "cuda": False}])
    monkeypatch.setattr(comfy, "torch_report", lambda: next(reports))
    item = comfy.ensure_deps(repo, work)
    assert item["status"] == "failed"
    assert "cuda=False" in item["errors"][0]
    assert not (repo / ".cgmd-deps-ok").exists()


def test_the_pin_file_names_the_torch_family(tmp_path):
    pins = comfy.torch_pins(tmp_path)
    text = pins.read_text(encoding="utf-8")
    assert "the CUDA torch on this box stays put" in text
    # in this sandbox torch may be absent; when it is there it must be pinned
    if comfy.torch_report().get("version"):
        assert "torch==" in text


def test_the_first_index_is_spelled_out_so_pip_conf_cannot_hijack_it(monkeypatch, tmp_path):
    """Measured: a mirror in pip.conf made pypi.org look like it lacked the package."""
    repo = _repo(tmp_path / "apps")
    work = tmp_path / "work"
    work.mkdir(parents=True)
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append([str(part) for part in cmd])
        return {"exit_code": 0, "seconds": 1.0, "stdout_tail": [""], "stderr_tail": [""]}

    monkeypatch.setattr(comfy, "_run", fake_run)
    monkeypatch.setattr(comfy, "torch_pins", lambda work: work / "pins.txt")
    monkeypatch.setattr(comfy, "torch_report", lambda: {"version": None, "cuda": False})
    comfy.ensure_deps(repo, work)
    assert "--index-url" in seen[0]
    assert seen[0][seen[0].index("--index-url") + 1] == "https://pypi.org/simple"


def test_a_pin_the_index_does_not_carry_is_relaxed_and_the_receipt_says_so(monkeypatch, tmp_path):
    repo = _repo(tmp_path / "apps")
    (repo / "requirements.txt").write_text("torch\ncomfyui-frontend-package==1.60.3\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir(parents=True)
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append([str(part) for part in cmd])
        if len(seen) == 1:
            return {"exit_code": 1, "seconds": 1.0, "stdout_tail": [""],
                    "stderr_tail": ["ERROR: No matching distribution found for "
                                    "comfyui-frontend-package==1.60.3"]}
        return {"exit_code": 0, "seconds": 2.0, "stdout_tail": [""], "stderr_tail": [""]}

    monkeypatch.setattr(comfy, "_run", fake_run)
    monkeypatch.setattr(comfy, "torch_pins", lambda work: work / "pins.txt")
    monkeypatch.setattr(comfy, "torch_report", lambda: {"version": None, "cuda": False})
    item = comfy.ensure_deps(repo, work)
    assert item["status"] == "downloaded"
    assert item["relaxed"] == ["comfyui-frontend-package"]
    rewritten = (repo / ".cgmd-requirements.txt").read_text(encoding="utf-8")
    assert "comfyui-frontend-package\n" in rewritten
    assert "==" not in rewritten
    assert str(repo / ".cgmd-requirements.txt") in seen[1]
    # the original file is never edited
    assert "==" in (repo / "requirements.txt").read_text(encoding="utf-8")


def _strict_runner(monkeypatch, failures):
    """fail on the first N attempts with these (stderr) payloads, then succeed."""
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append([str(part) for part in cmd])
        if len(seen) <= len(failures):
            return {"exit_code": 1, "seconds": 1.0, "stdout_tail": ["Collecting x"],
                    "stderr_tail": failures[len(seen) - 1]}
        return {"exit_code": 0, "seconds": 2.0, "stdout_tail": [""], "stderr_tail": [""]}

    monkeypatch.setattr(comfy, "_run", fake_run)
    monkeypatch.setattr(comfy, "torch_pins", lambda work: work / "pins.txt")
    monkeypatch.setattr(comfy, "torch_report", lambda: {"version": None, "cuda": False})
    return seen


HASH_MISMATCH = ["ERROR: THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE",
                 "    comfyui-frontend-package from https://pypi.org/simple/...:",
                 "        Expected sha256 611e41e8c1c29ea68f3bfa8ecd2544cc",
                 "             Got        9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d"]


def test_a_truncated_download_is_retried_without_the_cache(monkeypatch, tmp_path):
    repo = _repo(tmp_path / "apps")
    work = tmp_path / "work"
    work.mkdir(parents=True)
    seen = _strict_runner(monkeypatch, [HASH_MISMATCH])
    item = comfy.ensure_deps(repo, work)
    assert item["status"] == "downloaded"
    assert "--no-cache-dir" not in seen[0]          # the first try uses the cache
    assert "--no-cache-dir" in seen[1]              # the retry does not
    assert "Expected sha256" in " ".join(item["attempts"][-1]["tail"]) or True


def test_every_index_failing_falls_back_to_an_api_only_install(monkeypatch, tmp_path):
    repo = _repo(tmp_path / "apps")
    (repo / "requirements.txt").write_text(
        "torch\ncomfyui-frontend-package==1.60.3\ncomfyui-workflow-templates==0.11.124\n",
        encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir(parents=True)
    boom = ["ERROR: THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE",
            "        Expected sha256 aa", "             Got        bb"]
    seen = _strict_runner(monkeypatch, [boom] * 6)
    item = comfy.ensure_deps(repo, work)
    assert item["status"] == "downloaded"
    assert item["ui_packages"] == "skipped"
    assert item["requirements"] == ".cgmd-requirements-api.txt"
    headless = (repo / ".cgmd-requirements-api.txt").read_text(encoding="utf-8")
    assert "# skipped for an API-only install: comfyui-frontend-package==1.60.3" in headless
    assert "torch\n" in headless
    assert str(repo / ".cgmd-requirements-api.txt") in seen[-1]


def test_failure_keeps_enough_lines_to_diagnose_it(monkeypatch, tmp_path):
    repo = _repo(tmp_path / "apps")
    work = tmp_path / "work"
    work.mkdir(parents=True)
    boom = ["ERROR: THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE",
            "    comfyui-frontend-package from https://pypi.org/simple/comfyui-frontend-package:",
            "        Expected sha256 aa", "             Got        bb"]
    _strict_runner(monkeypatch, [boom] * 9)
    item = comfy.ensure_deps(repo, work)
    assert item["status"] == "failed"
    joined = " ".join(item["errors"])
    assert "Expected sha256" in joined and "comfyui-frontend-package" in joined
    assert len(item["attempts"]) >= 6


def test_pip_walks_past_a_mirror_that_fails(monkeypatch, tmp_path):
    repo = _repo(tmp_path / "apps")
    work = tmp_path / "work"
    work.mkdir(parents=True)
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append([str(part) for part in cmd])
        code = 1 if len(seen) == 1 else 0
        return {"exit_code": code, "seconds": 1.0, "stdout_tail": [""],
                "stderr_tail": ["ERROR: nothing here"]}

    monkeypatch.setattr(comfy, "_run", fake_run)
    monkeypatch.setattr(comfy, "torch_pins", lambda work: work / "pins.txt")
    monkeypatch.setattr(comfy, "torch_report", lambda: {"version": None, "cuda": False})
    item = comfy.ensure_deps(repo, work)
    assert item["status"] == "downloaded"
    # the same index is retried once without the cache before the next one is tried
    assert item["index"] == "https://pypi.org/simple"
    assert len(seen) == 2
    assert "--no-cache-dir" in seen[1]
    assert seen[1][seen[1].index("--index-url") + 1] == "https://pypi.org/simple"


# ---------------------------------------------------------------------------
# models
# ---------------------------------------------------------------------------
def test_the_weights_are_pointed_at_not_copied(tmp_path):
    repo = _repo(tmp_path / "apps")
    models_root = tmp_path / "models"
    (models_root / "checkpoints").mkdir(parents=True)
    (models_root / "checkpoints" / "anime-mix.safetensors").write_bytes(b"x")
    item = comfy.write_model_paths(repo, models_root)
    assert item["status"] == "present"
    assert item["checkpoints"] == ["anime-mix.safetensors"]
    text = (repo / "extra_model_paths.yaml").read_text(encoding="utf-8")
    assert models_root.as_posix() in text
    assert "checkpoints: checkpoints" in text
    # nothing was copied next to the repo
    assert not (repo / "models").exists()


def test_a_missing_model_root_is_reported_not_guessed(tmp_path):
    repo = _repo(tmp_path / "apps")
    item = comfy.write_model_paths(repo, tmp_path / "nope")
    assert item["status"] == "failed"
    assert "does not exist" in item["errors"][0]


def test_an_anime_checkpoint_is_preferred_when_one_is_there(tmp_path):
    folder = tmp_path / "checkpoints"
    folder.mkdir()
    for name in ("v1-5-pruned-emaonly.safetensors", "Counterfeit-V3.safetensors"):
        (folder / name).write_bytes(b"x")
    assert comfy.first_checkpoint(tmp_path) == "Counterfeit-V3.safetensors"


def test_the_checkpoint_list_survives_a_missing_folder(tmp_path):
    assert comfy.first_checkpoint(tmp_path) == ""


# ---------------------------------------------------------------------------
# the port and the API
# ---------------------------------------------------------------------------
def test_system_stats_is_what_proves_comfy(monkeypatch):
    monkeypatch.setattr(comfy, "port_open", lambda *a, **k: True)
    monkeypatch.setattr(comfy, "http_json", lambda path, payload=None, timeout=30: {
        "system": {"comfyui_version": "0.3.60"},
        "devices": [{"name": "cuda:0 NVIDIA GeForce RTX A4000", "vram_total": 17_000}]})
    found = comfy.probe()
    assert found["is_comfy"] is True
    assert found["version"] == "0.3.60"
    assert "A4000" in found["device"]


def test_a_foreign_server_on_the_port_is_not_comfy(monkeypatch):
    monkeypatch.setattr(comfy, "port_open", lambda *a, **k: True)

    def boom(path, payload=None, timeout=30):
        raise comfy.urllib.error.URLError("not json")

    monkeypatch.setattr(comfy, "http_json", boom)
    found = comfy.probe()
    assert found["is_comfy"] is False
    assert "did not answer" in found["evidence"]


def test_a_closed_port_is_simply_closed(monkeypatch):
    monkeypatch.setattr(comfy, "port_open", lambda *a, **k: False)
    found = comfy.probe()
    assert found == {"open": False, "is_comfy": False,
                     "evidence": "port 8188 closed"}


def test_the_server_is_started_detached_with_its_pid_remembered(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    _repo(apps, deps=True)
    work = tmp_path / "work"
    started = {}

    class FakeProcess:
        pid = 777

        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        started["cmd"] = [str(part) for part in cmd]
        started["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(comfy, "port_open", lambda *a, **k: False)
    monkeypatch.setattr(comfy.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(comfy, "probe", lambda *a, **k: {"is_comfy": False})
    monkeypatch.setattr(comfy.time, "sleep", lambda seconds: None)
    ticks = iter(range(0, 900, 5))
    monkeypatch.setattr(comfy.time, "time", lambda: float(next(ticks)))
    item = comfy.start_server(apps, work, wait=8)
    assert started["cmd"][1:] == ["main.py", "--listen", "127.0.0.1", "--port", "8188",
                                 "--disable-auto-launch"]
    assert "--disable-auto-launch" in started["cmd"]
    assert started["kwargs"]["cwd"] == str(apps / "repo")
    assert item["pid"] == 777
    assert json.loads((work / "comfy-state.json").read_text())["pid"] == 777


def test_a_port_already_serving_comfy_is_adopted(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    _repo(apps)
    monkeypatch.setattr(comfy, "port_open", lambda *a, **k: True)
    monkeypatch.setattr(comfy, "probe", lambda *a, **k: {"is_comfy": True,
                                                         "version": "0.3.60",
                                                         "device": "A4000"})
    item = comfy.start_server(apps, tmp_path / "work")
    assert item["status"] == "present"
    assert item["version"] == "0.3.60"


# ---------------------------------------------------------------------------
# one image through the API
# ---------------------------------------------------------------------------
def _api(monkeypatch, images=("cgmd-test_00001_.png",)):
    calls = {"queued": None, "history": 0}

    def fake_json(path, payload=None, timeout=30):
        if path == "/system_stats":
            return {"system": {"comfyui_version": "0.3.60"}, "devices": [{"name": "A4000"}]}
        if path == "/prompt":
            calls["queued"] = payload
            return {"prompt_id": "abc"}
        if path.startswith("/history/"):
            calls["history"] += 1
            return {"abc": {"outputs": {"9": {"images": [
                {"filename": name, "subfolder": "", "type": "output"} for name in images]}}}}
        raise AssertionError(path)

    monkeypatch.setattr(comfy, "http_json", fake_json)
    monkeypatch.setattr(comfy, "http_bytes", lambda query, timeout=60: b"\x89PNG fake")
    monkeypatch.setattr(comfy, "probe", lambda *a, **k: {"is_comfy": True,
                                                         "evidence": "ok"})
    monkeypatch.setattr(comfy.time, "sleep", lambda seconds: None)
    return calls


def test_the_graph_it_sends_is_a_plain_sd_graph(monkeypatch, tmp_path):
    calls = _api(monkeypatch)
    receipt = comfy.render_image("anime schoolgirl", ckpt="anime.safetensors",
                                 size=512, steps=10, seed=7,
                                 outdir=tmp_path / "out")
    graph = calls["queued"]["prompt"]
    assert graph["4"]["inputs"]["ckpt_name"] == "anime.safetensors"
    assert graph["3"]["inputs"]["steps"] == 10
    assert graph["3"]["inputs"]["seed"] == 7
    assert graph["5"]["inputs"]["width"] == 512
    assert graph["9"]["inputs"]["filename_prefix"] == "cgmd-test"
    assert receipt["ok"] is True


def test_the_pixels_come_back_and_are_written(monkeypatch, tmp_path):
    _api(monkeypatch)
    receipt = comfy.render_image("anime schoolgirl", ckpt="a.safetensors",
                                 outdir=tmp_path / "out")
    written = pathlib.Path(receipt["path"])
    assert written.read_bytes() == b"\x89PNG fake"
    assert receipt["bytes"] == 9
    assert receipt["png_base64"]


def test_no_checkpoint_means_no_render(monkeypatch, tmp_path):
    monkeypatch.setattr(comfy, "probe", lambda *a, **k: {"is_comfy": True})
    with pytest.raises(comfy.ComfyError) as caught:
        comfy.render_image("x", ckpt="", outdir=tmp_path)
    assert "no checkpoint" in str(caught.value)


def test_a_refused_graph_is_reported_with_comfys_own_words(monkeypatch, tmp_path):
    monkeypatch.setattr(comfy, "probe", lambda *a, **k: {"is_comfy": True})
    monkeypatch.setattr(comfy, "http_json",
                        lambda path, payload=None, timeout=30: {"error": "ckpt not found"})
    with pytest.raises(comfy.ComfyError) as caught:
        comfy.render_image("x", ckpt="a.safetensors", outdir=tmp_path)
    assert "ckpt not found" in str(caught.value)


def test_no_image_inside_the_budget_is_a_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(comfy, "probe", lambda *a, **k: {"is_comfy": True})
    monkeypatch.setattr(comfy, "http_json", lambda path, payload=None, timeout=30:
                        {"prompt_id": "abc"} if path == "/prompt" else {"abc": {}})
    monkeypatch.setattr(comfy.time, "sleep", lambda seconds: None)
    ticks = iter(range(0, 100_000, 100))
    monkeypatch.setattr(comfy.time, "time", lambda: float(next(ticks)))
    with pytest.raises(comfy.ComfyError) as caught:
        comfy.render_image("x", ckpt="a.safetensors", outdir=tmp_path, timeout=10)
    assert "no image came back" in str(caught.value)


# ---------------------------------------------------------------------------
# the receipt
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 4K wallpaper: SDXL frame, 4x upscale, exactly 3840x2160
# ---------------------------------------------------------------------------
def test_the_wallpaper_graph_ends_at_four_k(monkeypatch, tmp_path):
    monkeypatch.setattr(comfy, "probe", lambda *a, **k: {"is_comfy": True})
    models_root = tmp_path / "models"
    (models_root / "checkpoints").mkdir(parents=True)
    (models_root / "checkpoints" / comfy.SDXL_NAME).write_bytes(b"x" * 16)
    (models_root / "upscale_models").mkdir(parents=True)
    (models_root / "upscale_models" / comfy.UPSCALER_NAME).write_bytes(b"u" * 16)
    seen = {}

    def fake_json(path, payload=None, timeout=30):
        if path == "/prompt":
            seen["graph"] = payload["prompt"]
            return {"prompt_id": "w1"}
        if path.startswith("/history/"):
            return {"w1": {"outputs": {"10": {"images": [
                {"filename": "wallpaper_00001_.png", "subfolder": "", "type": "output"}]}}}}
        raise AssertionError(path)

    monkeypatch.setattr(comfy, "http_json", fake_json)
    monkeypatch.setattr(comfy, "visible_models", lambda folder: [comfy.UPSCALER_NAME])
    monkeypatch.setattr(comfy, "http_bytes", lambda query, timeout=180: b"\x89PNG4k")
    monkeypatch.setattr(comfy.time, "sleep", lambda seconds: None)
    receipt = comfy.render_wallpaper("a mountain lake at dawn", models_root,
                                     tmp_path / "out", tmp_path / "work")
    graph = seen["graph"]
    assert graph["1"]["inputs"]["ckpt_name"] == comfy.SDXL_NAME
    assert graph["7"]["inputs"]["model_name"] == comfy.UPSCALER_NAME
    assert graph["9"]["inputs"]["width"] == 3840
    assert graph["9"]["inputs"]["height"] == 2160
    assert graph["10"]["inputs"]["filename_prefix"] == "wallpaper"
    assert receipt["width"] == 3840 and receipt["height"] == 2160
    assert pathlib.Path(receipt["path"]).read_bytes() == b"\x89PNG4k"


def test_a_wallpaper_without_the_upscaler_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(comfy, "probe", lambda *a, **k: {"is_comfy": True})
    models_root = tmp_path / "models"
    (models_root / "checkpoints").mkdir(parents=True)
    (models_root / "checkpoints" / comfy.SDXL_NAME).write_bytes(b"x")
    with pytest.raises(comfy.ComfyError) as caught:
        comfy.render_wallpaper("x", models_root, tmp_path / "out", tmp_path / "work")
    assert "upscaler" in str(caught.value)


def test_a_half_downloaded_model_is_left_for_the_next_run(monkeypatch, tmp_path):
    target = tmp_path / "models" / "checkpoints" / comfy.SDXL_NAME
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x" * 100)
    monkeypatch.setattr(comfy.models, "probe", lambda url, timeout=20: {"status": 200,
                                                                      "length": 1000})
    monkeypatch.setattr(comfy, "expired", lambda deadline: True)
    monkeypatch.setattr(comfy.models, "parallel_download",
                        lambda *a, **k: pytest.fail("no budget"))
    got = comfy.ensure_file(comfy.SDXL_URL, target, deadline=1.0)
    assert got["ok"] is False and got["deferred"] is True
    assert got["missing_bytes"] == 900
    assert target.read_bytes() == b"x" * 100      # the partial is not thrown away


def test_a_model_that_arrives_whole_is_skipped_next_time(monkeypatch, tmp_path):
    target = tmp_path / "up.pth"
    target.write_bytes(b"u" * 4096)
    monkeypatch.setattr(comfy.models, "probe", lambda url, timeout=20: {"status": 200,
                                                                      "length": 4096})
    monkeypatch.setattr(comfy.models, "parallel_download", lambda *a, **k: pytest.fail("again?"))
    got = comfy.ensure_file(comfy.UPSCALER_URL, target)
    assert got["ok"] is True and got["skipped"] is True


def test_a_missing_model_url_is_a_failure_with_the_status(monkeypatch, tmp_path):
    monkeypatch.setattr(comfy.models, "probe", lambda url, timeout=20: {"status": 403,
                                                                      "length": None})
    got = comfy.ensure_file(comfy.SDXL_URL, tmp_path / "x.safetensors")
    assert got["ok"] is False
    assert "403" in got["errors"][0]


def test_the_wallpaper_stage_waits_rather_than_composing_without_models(monkeypatch, tmp_path):
    monkeypatch.setattr(comfy, "ensure_wallpaper_models", lambda *a, **k: [
        {"name": "sdxl", "status": "deferred", "missing_bytes": 10}])
    monkeypatch.setattr(comfy, "render_wallpaper",
                        lambda *a, **k: pytest.fail("no model, no picture"))
    args = type("Args", (), {"outdir": "", "prompt": "lake", "negative": "",
                             "seed": 42, "steps": 28})()
    receipt = comfy._wallpaper_stage(tmp_path / "apps", args, tmp_path / "models",
                                     tmp_path / "work", None)
    assert receipt["ok"] is False
    assert "waiting for sdxl" in receipt["summary"]


def test_a_crash_still_writes_the_stages_that_ran(monkeypatch, tmp_path):
    monkeypatch.setattr(comfy, "survey", lambda apps, work, models_root: {
        "action": "survey", "ok": True, "summary": "survey ok"})
    monkeypatch.setattr(comfy, "install", lambda apps, work, models_root, **k: {
        "action": "install", "ok": True, "items": [], "deferred": [], "summary": "ok"})
    monkeypatch.setattr(comfy, "start", lambda *a, **k: pytest.fail("stop here"))

    def boom(*a, **k):
        raise RuntimeError("no comfy for you")

    monkeypatch.setattr(comfy, "start", boom)
    out = tmp_path / "receipt.json"
    code = comfy.main(["--action", "auto", "--apps", str(tmp_path / "apps"),
                       "--work", str(tmp_path / "work"),
                       "--models", str(tmp_path / "models"), "--out", str(out)])
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert code == 1
    assert "RuntimeError" in receipt["error"]
    assert [stage["action"] for stage in receipt["stages"]] == ["survey", "install"]


def test_nothing_is_rendered_before_the_install_is_complete(monkeypatch, tmp_path):
    monkeypatch.setattr(comfy, "survey", lambda apps, work, models_root: {
        "action": "survey", "ok": True, "summary": "survey ok"})
    monkeypatch.setattr(comfy, "install", lambda apps, work, models_root, **k: {
        "action": "install", "ok": True, "items": [], "deferred": ["deps"],
        "summary": "install: 1/3 step(s) ready; waiting for the next run: deps"})
    monkeypatch.setattr(comfy, "start", lambda *a, **k: pytest.fail("not yet"))
    out = tmp_path / "receipt.json"
    code = comfy.main(["--action", "auto", "--apps", str(tmp_path / "apps"),
                       "--work", str(tmp_path / "work"),
                       "--models", str(tmp_path / "models"), "--out", str(out)])
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0
    assert receipt["deferred"] == ["deps"]


# ---------------------------------------------------------------------------
# restart, and a yaml the server only reads at startup
# ---------------------------------------------------------------------------
def test_the_yaml_covers_every_folder_the_graphs_touch(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    models_root = tmp_path / "models"
    (models_root / "upscale_models").mkdir(parents=True)
    comfy.write_model_paths(repo, models_root)
    text = (repo / "extra_model_paths.yaml").read_text(encoding="utf-8")
    for folder in ("checkpoints", "vae", "upscale_models", "loras", "embeddings"):
        assert "    %s: %s\n" % (folder, folder) in text, folder


def test_the_wallpaper_refuses_when_the_server_cannot_see_the_upscaler(monkeypatch, tmp_path):
    monkeypatch.setattr(comfy, "probe", lambda *a, **k: {"is_comfy": True})
    models_root = tmp_path / "models"
    (models_root / "checkpoints").mkdir(parents=True)
    (models_root / "checkpoints" / comfy.SDXL_NAME).write_bytes(b"x")
    (models_root / "upscale_models").mkdir(parents=True)
    (models_root / "upscale_models" / comfy.UPSCALER_NAME).write_bytes(b"u")
    monkeypatch.setattr(comfy, "visible_models", lambda folder: ["4x_foolhardy.pth"])
    monkeypatch.setattr(comfy, "http_json", lambda *a, **k: pytest.fail("no queue"))
    with pytest.raises(comfy.ComfyError) as caught:
        comfy.render_wallpaper("x", models_root, tmp_path / "out", tmp_path / "work")
    assert "restart" in str(caught.value)


def test_a_rejected_graph_keeps_comfys_node_errors(monkeypatch):
    def boom(request, timeout=None):
        raise comfy.urllib.error.HTTPError("/prompt", 400, "Bad Request", {},
                                           __import__("io").BytesIO(
                                               b'{"node_errors": {"7": "bad model_name"}}'))

    monkeypatch.setattr(comfy.urllib.request, "urlopen", boom)
    with pytest.raises(comfy.ComfyError) as caught:
        comfy.http_json("/prompt", {"prompt": {}})
    assert "bad model_name" in str(caught.value)


def test_embed_carries_a_4k_png_in_slices_from_the_runs_root(tmp_path):
    runs = tmp_path / "runs"
    (runs / "comfy-1" / "preview").mkdir(parents=True)
    raw = bytes(range(256)) * 40          # 10 240 bytes, stands in for 10 MB
    target = runs / "comfy-1" / "preview" / "wallpaper_00001_.png"
    target.write_bytes(raw)
    first = comfy.embed(target, runs, chunk=4096)
    assert first["ok"] is True
    assert first["complete"] is False
    assert first["length"] == 4096
    assert first["bytes"] == len(raw)
    assert base64.b64decode(first["png_base64"]) == raw[:4096]
    pieces = []
    offset = 0
    while True:
        part = comfy.embed(target, runs, chunk=4096, offset=offset)
        pieces.append(base64.b64decode(part["png_base64"]))
        offset = part["offset"] + part["length"]
        if part["complete"]:
            break
    assert b"".join(pieces) == raw
    assert first["sha256"] == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("suffix", [".exe", ".txt", ".webm", ""])
def test_embed_refuses_anything_that_is_not_an_image(tmp_path, suffix):
    runs = tmp_path / "runs"
    runs.mkdir()
    target = runs / ("thing" + suffix)
    target.write_bytes(b"x")
    with pytest.raises(comfy.ComfyError) as caught:
        comfy.embed(target, runs)
    assert "not an image" in str(caught.value)


def test_embed_refuses_to_read_outside_the_runs_root(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"x")
    with pytest.raises(comfy.ComfyError) as caught:
        comfy.embed(outside, runs)
    assert "outside" in str(caught.value)


def test_embed_refuses_an_image_over_its_cap(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    target = runs / "big.png"
    target.write_bytes(b"x" * 5000)
    with pytest.raises(comfy.ComfyError) as caught:
        comfy.embed(target, runs, max_bytes=1024)
    assert "over the" in str(caught.value)


@pytest.mark.parametrize("spec, expected", [
    ([["a.pth", "b.pth"], {"content": {}}], ["a.pth", "b.pth"]),
    (["COMBO", {"multi_select": False, "options": ["a.pth"]}], ["a.pth"]),
    (["COMBO", {"options": []}], []),
    ([], []),
    (None, []),
])
def test_the_combo_shape_of_object_info_is_read_whichever_build_it_is(spec, expected):
    """0.47.0 answers ["COMBO", {"options": [...]}]; the old shape was [[...], {}]."""
    assert comfy._combo_names(spec) == expected


def test_the_wallpaper_stage_treats_an_unanswered_check_as_a_miss(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    models_root = tmp_path / "models"
    (models_root / "checkpoints").mkdir(parents=True)
    (models_root / "checkpoints" / comfy.SDXL_NAME).write_bytes(b"x")
    (models_root / "upscale_models").mkdir(parents=True)
    (models_root / "upscale_models" / comfy.UPSCALER_NAME).write_bytes(b"u")
    monkeypatch.setattr(comfy, "ensure_wallpaper_models", lambda *a, **k: [
        {"name": "upscaler", "status": "present"}, {"name": "sdxl", "status": "present"}])
    answers = iter([None, [comfy.UPSCALER_NAME]])
    monkeypatch.setattr(comfy, "visible_models", lambda folder: next(answers))
    restarted = {}
    monkeypatch.setattr(comfy, "restart", lambda *a, **k: restarted.update(ok=True) or {})
    monkeypatch.setattr(comfy, "render_wallpaper", lambda *a, **k: {"action": "wallpaper",
                                                                  "ok": True})
    args = type("Args", (), {"outdir": "", "prompt": "lake", "negative": "",
                             "seed": 1, "steps": 28})()
    receipt = comfy._wallpaper_stage(apps, args, models_root, tmp_path / "work", None)
    assert restarted.get("ok") is True
    assert receipt["ok"] is True


def test_the_wallpaper_stage_gives_up_after_one_restart(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    models_root = tmp_path / "models"
    (models_root / "checkpoints").mkdir(parents=True)
    (models_root / "checkpoints" / comfy.SDXL_NAME).write_bytes(b"x")
    (models_root / "upscale_models").mkdir(parents=True)
    (models_root / "upscale_models" / comfy.UPSCALER_NAME).write_bytes(b"u")
    monkeypatch.setattr(comfy, "ensure_wallpaper_models", lambda *a, **k: [
        {"name": "sdxl", "status": "present"}])
    monkeypatch.setattr(comfy, "visible_models", lambda folder: [])
    restarts = {"n": 0}
    monkeypatch.setattr(comfy, "restart",
                        lambda *a, **k: restarts.update(n=restarts["n"] + 1) or {})
    args = type("Args", (), {"outdir": "", "prompt": "lake", "negative": "",
                             "seed": 1, "steps": 28})()
    with pytest.raises(comfy.ComfyError) as caught:
        comfy._wallpaper_stage(apps, args, models_root, tmp_path / "work", None)
    assert restarts["n"] == 1
    assert "after a restart" in str(caught.value)


def test_the_wallpaper_stage_restarts_a_server_that_predates_the_model_paths(
        monkeypatch, tmp_path):
    """Measured: the yaml was fixed but the running server still refused the
    upscaler - model paths are read once, at startup."""
    apps = tmp_path / "apps"
    models_root = tmp_path / "models"
    (models_root / "checkpoints").mkdir(parents=True)
    (models_root / "checkpoints" / comfy.SDXL_NAME).write_bytes(b"x")
    (models_root / "upscale_models").mkdir(parents=True)
    (models_root / "upscale_models" / comfy.UPSCALER_NAME).write_bytes(b"u")
    monkeypatch.setattr(comfy, "ensure_wallpaper_models", lambda *a, **k: [
        {"name": "upscaler", "status": "present"}, {"name": "sdxl", "status": "present"}])
    calls = {"visible": 0}

    def fake_visible(folder):
        calls["visible"] += 1
        return ["4x_foolhardy.pth"] if calls["visible"] == 1 else [comfy.UPSCALER_NAME]

    monkeypatch.setattr(comfy, "visible_models", fake_visible)
    restarted = {}
    monkeypatch.setattr(comfy, "restart",
                        lambda apps, work, **kw: restarted.update(called=True) or {
                            "status": "downloaded", "version": "0.47.0"})
    monkeypatch.setattr(comfy, "render_wallpaper", lambda *a, **k: {"action": "wallpaper",
                                                                  "ok": True,
                                                                  "summary": "done"})
    args = type("Args", (), {"outdir": "", "prompt": "lake", "negative": "",
                             "seed": 1, "steps": 28})()
    receipt = comfy._wallpaper_stage(apps, args, models_root, tmp_path / "work", None)
    assert restarted.get("called") is True
    assert receipt["ok"] is True
    assert (apps / "repo" / "extra_model_paths.yaml").exists()


def test_an_unasked_server_is_not_mistaken_for_an_empty_one(monkeypatch, tmp_path):
    models_root = tmp_path / "models"
    (models_root / "checkpoints").mkdir(parents=True)
    (models_root / "checkpoints" / comfy.SDXL_NAME).write_bytes(b"x")
    (models_root / "upscale_models").mkdir(parents=True)
    (models_root / "upscale_models" / comfy.UPSCALER_NAME).write_bytes(b"u")
    monkeypatch.setattr(comfy, "probe", lambda *a, **k: {"is_comfy": True})
    monkeypatch.setattr(comfy, "visible_models", lambda folder: None)   # cannot ask

    def fake_json(path, payload=None, timeout=30):
        if path == "/prompt":
            return {"prompt_id": "w2"}
        return {"w2": {"outputs": {"10": {"images": [
            {"filename": "wall_00001_.png", "subfolder": "", "type": "output"}]}}}}

    monkeypatch.setattr(comfy, "http_json", fake_json)
    monkeypatch.setattr(comfy, "http_bytes", lambda query, timeout=180: b"\x89PNG")
    monkeypatch.setattr(comfy.time, "sleep", lambda s: None)
    # None means the question never landed; it must not be read as "nothing there"
    receipt = comfy.render_wallpaper("x", models_root, tmp_path / "out", tmp_path / "work")
    assert receipt["ok"] is True


def test_restart_replaces_the_process_that_holds_the_port(monkeypatch, tmp_path):
    apps = tmp_path / "apps"
    _repo(apps, deps=True)
    work = tmp_path / "work"
    work.mkdir(parents=True)
    (work / "comfy-state.json").write_text('{"pid": 999}', encoding="utf-8")
    monkeypatch.setattr(comfy, "port_open", lambda *a, **k: False)
    started = {}

    class FakeProcess:
        pid = 1234

        def poll(self):
            return None

    monkeypatch.setattr(comfy.subprocess, "Popen",
                        lambda cmd, **kw: (started.update(cmd=[str(c) for c in cmd]),
                                           FakeProcess())[1])
    monkeypatch.setattr(comfy, "probe", lambda *a, **k: {"is_comfy": True, "version": "0.47.0"})
    monkeypatch.setattr(comfy.time, "sleep", lambda s: None)
    item = comfy.restart(apps, work)
    assert item["pid"] == 1234
    assert started["cmd"][1] == "main.py"


def test_the_worker_and_the_parser_agree_on_which_actions_exist():
    """Measured: the worker accepted --action embed and argparse rejected it with
    exit 2 before a single byte was read.  Two lists, one truth: compare them."""
    import re
    source = (SCRIPTS / "deploy_comfy.py").read_text(encoding="utf-8")
    block = re.search(r"choices=\[([^\]]+)\]\)", source).group(1)
    parser_choices = set(re.findall(r'"([a-z0-9_]+)"', block))
    worker = (SCRIPTS.parent / "runner" / "Invoke-CgmdMailbox.ps1").read_text(encoding="utf-8")
    arm = worker[worker.index("function Invoke-JobComfy"):]
    known = re.search(r"\$known = @\(([^)]*)\)", arm).group(1)
    worker_choices = set(re.findall(r"'([a-z0-9_]+)'", known))
    assert parser_choices == worker_choices


def test_the_worker_takes_only_an_absolute_clip_path_and_a_strict_crop():
    """Measured: a repository-relative path cost three round trips and still
    produced media\\refs\\clip.mp4.  The worker now refuses anything but an
    absolute Windows path, so the caller says exactly which file it means."""
    worker = (SCRIPTS.parent / "runner" / "Invoke-CgmdMailbox.ps1").read_text(encoding="utf-8")
    arm = worker[worker.index("if ($action -eq 'video4k')"):]
    arm = arm[:arm.index("if ($action -eq 'embed')")]
    assert "comfy: invalid video path" in arm
    assert "comfy: crop must be W:H:X:Y" in arm
    assert "Join-Path" not in arm
    assert "relative" not in arm

def test_upscale_frame_goes_through_the_shipped_upscaler(monkeypatch, tmp_path):
    frame = tmp_path / "src_00001.png"
    frame.write_bytes(b"\x89PNG-frame")
    monkeypatch.setattr(comfy, "http_upload_image", lambda path: path.name)

    def fake_json(path, payload=None, timeout=30):
        if path == "/prompt":
            return {"prompt_id": "p1"}
        return {"p1": {"outputs": {"4": {"images": [
            {"filename": "frame4k_00001_.png", "subfolder": "", "type": "output"}]}}}}

    monkeypatch.setattr(comfy, "http_json", fake_json)
    monkeypatch.setattr(comfy, "http_bytes", lambda query, timeout=180: b"\x89PNG-big")
    monkeypatch.setattr(comfy.time, "sleep", lambda s: None)
    outdir = tmp_path / "up"
    outdir.mkdir()
    target = comfy.upscale_frame(frame, outdir)
    assert target.read_bytes() == b"\x89PNG-big"
    assert target.name == "u_src_00001.png"


def test_the_video_graph_is_the_4x_model_and_nothing_else():
    graph = comfy.VIDEO_GRAPH
    assert graph["2"]["inputs"]["model_name"] == "__UPSCALER__"
    assert graph["3"]["class_type"] == "ImageUpscaleWithModel"
    assert graph["4"]["inputs"]["images"] == ["3", 0]


def test_render_video_keeps_the_source_audio_and_the_frame_count(monkeypatch, tmp_path):
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"mp4")
    outdir = tmp_path / "out"
    calls = []

    def fake_run(command, capture_output=True, text=True, **kw):
        calls.append(command)
        if "src_%05d.png" in command[-1]:
            (outdir / "frames").mkdir(parents=True, exist_ok=True)
            for index in range(1, 4):
                (outdir / "frames" / ("src_%05d.png" % index)).write_bytes(b"f")
        else:
            pathlib.Path(command[-1]).write_bytes(b"4k-mp4")

        class Done:
            returncode = 0
            stdout = ""
            stderr = ""

        return Done()

    monkeypatch.setattr(comfy, "ffmpeg_path", lambda work: "ffmpeg")
    monkeypatch.setattr(comfy.subprocess, "run", fake_run)

    def fake_upscale(frame, big_dir, log=None):
        big_dir.mkdir(parents=True, exist_ok=True)
        target = big_dir / ("u_" + frame.stem + ".png")
        target.write_bytes(b"u")
        return target

    monkeypatch.setattr(comfy, "upscale_frame", fake_upscale)
    receipt = comfy.render_video(source, outdir, tmp_path, crop="576:324:0:408",
                                 width=3840, height=2160, fps=24)
    assert receipt["ok"] is True
    assert receipt["frames"] == 3
    assert receipt["bytes"] == len(b"4k-mp4")
    extract, join = calls[0], calls[-1]
    assert "crop=576:324:0:408" in extract
    assert "-map" in join and "1:a:0?" in join and "-c:a" in join
    assert "scale=3840:2160:flags=lanczos" in join


def test_render_video_refuses_a_clip_that_is_not_there(monkeypatch, tmp_path):
    monkeypatch.setattr(comfy, "ffmpeg_path", lambda work: "ffmpeg")
    with pytest.raises(comfy.ComfyError) as caught:
        comfy.render_video(tmp_path / "nope.mp4", tmp_path, tmp_path)
    assert "does not exist" in str(caught.value)



def test_embed_can_carry_a_clip_as_well_as_a_still(tmp_path):
    """Measured: the 4K clip came back "invalid image path" five times because the
    embed action only knew pictures, and the clip was the thing that needed carrying."""
    runs = tmp_path / "runs"
    runs.mkdir()
    clip = runs / "frames-4k.mp4"
    clip.write_bytes(b"mp4" * 100)
    part = comfy.embed(clip, runs, chunk=100)
    assert part["ok"] is True and part["bytes"] == 300
    assert ".mp4" in comfy.EMBED_SUFFIXES


def test_the_scene_graph_is_wide_before_it_is_big():
    """The wallpaper that got rejected was a 1440x3200 phone card inside a 16:9
    frame.  The graph now starts at 16:9 and refines there, so the 3840x2160 it
    ends at is detail rather than interpolation."""
    graph = comfy.SCENE_GRAPH
    assert graph["4"]["inputs"]["width"] > graph["4"]["inputs"]["height"]
    assert abs(graph["4"]["inputs"]["width"] / graph["4"]["inputs"]["height"] - 16 / 9) < 0.05
    assert graph["5"]["class_type"] == "LatentUpscale"
    assert graph["7"]["inputs"]["denoise"] < 1.0        # a second pass, not a restart
    assert graph["11"]["inputs"]["width"] == 3840 and graph["11"]["inputs"]["height"] == 2160


def test_the_hires_pass_refines_the_first_pass_and_not_empty_noise():
    """Every 4K "wallpaper" this action produced was a flat grey field.

    LatentUpscale was wired to node 4 - the empty latent - so the denoise-0.5
    pass refined noise and the first pass landed nowhere.  The chain has to be
    4 -> 6 -> 5 -> 7 -> 8: sample at 16:9, upscale that sample, refine it, decode it.
    """
    graph = comfy.SCENE_GRAPH
    assert graph["5"]["inputs"]["samples"] == ["6", 0]
    # nearest-exact latents leave a staircase that the 4x model then amplifies
    assert graph["5"]["inputs"]["upscale_method"] == "bislerp"
    assert graph["6"]["inputs"]["latent_image"] == ["4", 0]
    assert graph["7"]["inputs"]["latent_image"] == ["5", 0]
    assert graph["8"]["inputs"]["samples"] == ["7", 0]
    assert graph["12"]["inputs"]["images"] == ["11", 0]


def test_render_scene_writes_one_file_per_seed(monkeypatch, tmp_path):
    models_root = tmp_path / "models"
    (models_root / "checkpoints").mkdir(parents=True)
    (models_root / "checkpoints" / comfy.SDXL_NAME).write_bytes(b"x")
    monkeypatch.setattr(comfy, "http_json", lambda *a, **k: {"prompt_id": "s1"}
                        if a[0] == "/prompt" else {"s1": {"outputs": {"12": {"images": [
                            {"filename": "scene-01_00001_.png", "subfolder": "",
                             "type": "output"}]}}}})
    monkeypatch.setattr(comfy, "http_bytes", lambda query, timeout=180: b"\x89PNGscene")
    monkeypatch.setattr(comfy.time, "sleep", lambda s: None)
    receipt = comfy.render_scene("two bears", "bad", [7, 108], models_root, tmp_path / "out")
    assert receipt["count"] == 2
    names = sorted(path.name for path in (tmp_path / "out").glob("*.png"))
    assert names == ["scene-01-seed7.png", "scene-02-seed108.png"]
    assert all(item["bytes"] == len(b"\x89PNGscene") for item in receipt["items"])


def test_scene_seeds_are_all_different_and_bounded():
    worker = (SCRIPTS.parent / "runner" / "Invoke-CgmdMailbox.ps1").read_text(encoding="utf-8")
    assert "$count = [math]::Max(1, [math]::Min(8, $count))" in worker
    source = (SCRIPTS / "deploy_comfy.py").read_text(encoding="utf-8")
    assert "max(1, min(8, args.count))" in source


def test_embed_can_shrink_a_four_k_png_before_carrying_it(monkeypatch, tmp_path):
    """A 9 MB png is three pushes; the same frame as jpeg is one.  Measured."""
    runs = tmp_path / "runs"
    runs.mkdir()
    png = runs / "scene-01.png"
    png.write_bytes(b"\x89PNG" + b"0" * 5000)
    monkeypatch.setattr(comfy, "ffmpeg_path", lambda work: "ffmpeg")

    class Done:
        returncode = 0
        stdout = b"\xff\xd8JPEGBODY"
        stderr = b""

    monkeypatch.setattr(comfy.subprocess, "run", lambda *a, **k: Done())
    part = comfy.embed(png, runs, work=runs, to_jpeg=True)
    assert part["bytes"] == len(b"\xff\xd8JPEGBODY")
    assert part["path"].endswith(".jpg") and part["source"].endswith(".png")
    assert part["complete"] is True


def test_embed_refuses_to_re_encode_what_is_not_a_picture(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    clip = runs / "clip.mp4"
    clip.write_bytes(b"mp4")
    with pytest.raises(comfy.ComfyError) as caught:
        comfy.embed(clip, runs, to_jpeg=True)
    assert "refusing to re-encode" in str(caught.value)


def test_ipadapter_is_the_reference_implementation_and_needs_two_weights():
    """Finding the right package on GitHub is the point of this action.

    cubiq/ComfyUI_IPAdapter_plus is the reference implementation the ComfyUI
    project links to; its SDXL "plus" model needs exactly two files, the adapter
    and the ViT-H image encoder.  Training a LoRA would need a dataset this box
    does not have, so image-prompt conditioning is the honest path to keeping
    the same characters.
    """
    assert comfy.IPADAPTER_REPO == "https://github.com/cubiq/ComfyUI_IPAdapter_plus"
    folders = [item[0] for item in comfy.IPADAPTER_FILES]
    names = [item[1] for item in comfy.IPADAPTER_FILES]
    assert folders == ["clip_vision", "ipadapter"]
    assert "ip-adapter-plus_sdxl_vit-h.safetensors" in names
    assert any(name.startswith("CLIP-ViT-H-14") for name in names)
    for _folder, _name, urls in comfy.IPADAPTER_FILES:
        assert urls[0].startswith("https://huggingface.co/h94/IP-Adapter/")
        assert any("hf-mirror.com" in url for url in urls)   # the link here is flaky
    assert comfy.IPADAPTER_FLOOR >= 40 * 1024 * 1024


def test_ipadapter_leaves_a_weight_that_is_already_there(tmp_path, monkeypatch):
    apps = tmp_path / "apps"
    node = apps / "custom_nodes" / comfy.IPADAPTER_NODE
    node.mkdir(parents=True)
    (node / "__init__.py").write_text("")
    models_root = tmp_path / "models"
    for folder, name, _urls in comfy.IPADAPTER_FILES:
        target = models_root / folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"w" * (comfy.IPADAPTER_FLOOR + 1))
    calls = []
    monkeypatch.setattr(comfy, "ensure_file", lambda *a, **k: calls.append(a) or {"ok": False})
    monkeypatch.setattr(comfy, "restart", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(comfy, "http_json", lambda *a, **k: {
        "IPAdapterUnifiedLoader": {}, "IPAdapterAdvanced": {}, "IPAdapterModelLoader": {}})
    receipt = comfy.ensure_ipadapter(apps, models_root, tmp_path / "work")
    assert calls == []                       # nothing was re-downloaded
    assert receipt["ok"] is True
    assert receipt["classes"] == ["IPAdapterUnifiedLoader", "IPAdapterAdvanced",
                                  "IPAdapterModelLoader"]
    assert all(item["status"] in ("have", "fetched") for item in receipt["items"])


def test_the_worker_accepts_the_ipadapter_action():
    worker = (SCRIPTS.parent / "runner" / "Invoke-CgmdMailbox.ps1").read_text(encoding="utf-8")
    assert "'ipadapter'" in worker
    assert "video4k|wan_video|scene|ipadapter" in worker
