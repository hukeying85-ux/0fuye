#!/usr/bin/env python3
"""The video stack script: wheel choice, resumable torch, clip receipt."""

import importlib.util
import json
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


def test_pip_walks_past_a_mirror_that_answers_with_nothing(monkeypatch, tmp_path):
    """Measured: pip.conf pointed at a mirror, which replied "versions: none"."""
    monkeypatch.setattr(video, "module_version", lambda name: None)
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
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
    item = receipt["items"][0]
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
    item = receipt["items"][0]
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
def test_install_is_a_no_op_when_torch_has_cuda_and_packages_are_there(monkeypatch, tmp_path):
    monkeypatch.setattr(video, "module_version", lambda name: "1.0")
    monkeypatch.setattr(video, "gpu_info", lambda: {"torch": {"version": "2.5.1+cu121",
                                                              "cuda": True}})
    monkeypatch.setattr(video, "_run", lambda *a, **k: pytest.fail("nothing to install"))
    receipt = video.install(tmp_path / "work")
    assert receipt["ok"] is True
    assert receipt["deferred"] == []
    assert [item["status"] for item in receipt["items"]] == ["present", "present"]


def test_install_defers_the_wheel_instead_of_failing_when_the_budget_ends(monkeypatch, tmp_path):
    monkeypatch.setattr(video, "module_version", lambda name: "1.0")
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
    monkeypatch.setattr(video, "module_version", lambda name: "1.0")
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
