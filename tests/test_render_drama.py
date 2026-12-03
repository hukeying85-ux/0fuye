#!/usr/bin/env python3
"""The drama pipeline: thirty seconds, one girl, eight lines, no cloud."""

import importlib.util
import json
import pathlib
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
drama = _load("render_drama")


def test_the_storyboard_is_thirty_seconds_of_campus():
    total = sum(float(shot["seconds"]) for shot in drama.STORY)
    assert abs(total - 30.0) < 0.01
    assert len(drama.STORY) == 8
    assert all(shot["line"].strip() for shot in drama.STORY)
    # every shot describes a place, and none of them repeats the character sheet
    assert all("anime style" not in shot["scene"] for shot in drama.STORY)


def test_every_shot_is_asked_for_the_same_girl():
    prompts = [drama.shot_prompt(shot["scene"], 42 + index)
               for index, shot in enumerate(drama.STORY)]
    for prompt in prompts:
        assert prompt.startswith(drama.CHARACTER)
        assert "1girl" in prompt
    assert len({prompt.split(", ")[-1] for prompt in prompts}) > 1


def test_the_subtitles_cover_every_line_inside_its_own_shot(tmp_path):
    path = drama.build_ass(drama.STORY, tmp_path / "lines.ass")
    text = path.read_text(encoding="utf-8")
    assert text.count("Dialogue:") == len(drama.STORY)
    assert "Microsoft YaHei" in text
    assert "PlayResX: 720" in text and "PlayResY: 1080" in text
    for shot in drama.STORY:
        assert shot["line"] in text


def test_a_line_never_starts_before_its_shot_and_never_runs_past_it(tmp_path):
    text = drama.build_ass(drama.STORY, tmp_path / "lines.ass").read_text(encoding="utf-8")
    rows = [row for row in text.splitlines() if row.startswith("Dialogue:")]

    def seconds(stamp):
        hours, minutes, secs = stamp.split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(secs)

    cursor = 0.0
    for row, shot in zip(rows, drama.STORY):
        parts = row.split(",")
        start, end = seconds(parts[1]), seconds(parts[2])
        assert start >= cursor - 0.01
        assert end <= cursor + float(shot["seconds"]) + 0.01
        cursor += float(shot["seconds"])
    assert abs(cursor - 30.0) < 0.01


# ---------------------------------------------------------------------------
# the voice
# ---------------------------------------------------------------------------
def test_a_voice_already_on_disk_is_not_downloaded_again(monkeypatch, tmp_path):
    files = drama.voice_files(tmp_path)
    files["folder"].mkdir(parents=True)
    files["model"].write_bytes(b"m" * 4096)
    files["config"].write_text("{}", encoding="utf-8")
    monkeypatch.setattr(drama, "piper_version", lambda: "piper")
    monkeypatch.setattr(drama.models, "probe", lambda url, timeout=20: pytest.fail("no fetch"))
    item = drama.ensure_tts(tmp_path)
    assert item["status"] == "present"
    assert item["voice"] == "zh_CN-huayan-medium"


def test_without_a_budget_the_voice_is_deferred_not_half_built(monkeypatch, tmp_path):
    monkeypatch.setattr(drama, "piper_version", lambda: "piper")
    monkeypatch.setattr(drama, "expired", lambda deadline: True)
    item = drama.ensure_tts(tmp_path, deadline=1.0)
    assert item["status"] == "deferred"


def test_a_missing_voice_file_is_reported_with_its_status(monkeypatch, tmp_path):
    monkeypatch.setattr(drama, "piper_version", lambda: "piper")
    monkeypatch.setattr(drama.models, "probe",
                        lambda url, timeout=20: {"status": 404, "length": None})
    item = drama.ensure_tts(tmp_path)
    assert item["status"] == "failed"
    assert "404" in item["errors"][0]


def test_one_line_is_synthesised_from_stdin_not_from_the_command_line(monkeypatch, tmp_path):
    files = drama.voice_files(tmp_path)
    files["folder"].mkdir(parents=True)
    files["model"].write_bytes(b"m")
    files["config"].write_text("{}", encoding="utf-8")
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = [str(part) for part in cmd]
        seen["stdin"] = kwargs.get("stdin_text")
        out = pathlib.Path(seen["cmd"][seen["cmd"].index("-f") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"RIFF" + b"0" * 4096)
        return {"exit_code": 0, "seconds": 1.0, "stdout_tail": [""], "stderr_tail": [""]}

    monkeypatch.setattr(drama, "_run", fake_run)
    said = drama.synthesise("早上好，又是新的一天。", tmp_path, tmp_path / "line.wav")
    assert said["ok"] is True
    assert seen["stdin"].startswith("早上好")
    assert all("早上好" not in part for part in seen["cmd"])


def test_a_silent_wav_is_not_counted_as_speech(monkeypatch, tmp_path):
    files = drama.voice_files(tmp_path)
    files["folder"].mkdir(parents=True)
    files["model"].write_bytes(b"m")
    files["config"].write_text("{}", encoding="utf-8")

    def fake_run(cmd, **kwargs):
        out = pathlib.Path([str(part) for part in cmd][[str(part) for part in cmd].index("-f") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"")
        return {"exit_code": 0, "seconds": 1.0, "stdout_tail": [""], "stderr_tail": [""]}

    monkeypatch.setattr(drama, "_run", fake_run)
    said = drama.synthesise("x", tmp_path, tmp_path / "line.wav")
    assert said["ok"] is False


# ---------------------------------------------------------------------------
# composition
# ---------------------------------------------------------------------------
def _fake_ffmpeg(monkeypatch, fail_on=()):
    calls = []

    def fake_run(cmd, **kwargs):
        argv = [str(part) for part in cmd]
        calls.append(argv)
        joined = " ".join(argv)
        for needle in fail_on:
            if needle in joined:
                return {"exit_code": 1, "seconds": 1.0, "stdout_tail": [""],
                        "stderr_tail": ["Error: " + needle]}
        target = pathlib.Path(argv[-1])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 2048)
        return {"exit_code": 0, "seconds": 1.0, "stdout_tail": [""], "stderr_tail": [""]}

    monkeypatch.setattr(drama, "_run", fake_run)
    return calls


def _stills(tmp_path):
    folder = tmp_path / "shots"
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for index in range(len(drama.STORY)):
        path = folder / ("s%02d.png" % index)
        path.write_bytes(b"\x89PNG")
        out.append(path)
    return out


def test_each_shot_gets_a_slow_push_in(monkeypatch, tmp_path):
    calls = _fake_ffmpeg(monkeypatch)
    clip = drama.compose(drama.STORY, _stills(tmp_path), [None] * 8, tmp_path,
                         "ffmpeg", with_audio=False)
    zoom = [call for call in calls if "zoompan" in " ".join(call)]
    assert len(zoom) == len(drama.STORY)
    assert all("min(zoom+0.0009,1.14)" in " ".join(call) for call in zoom)
    assert clip["with_audio"] is False


def test_the_lines_are_burned_and_the_voice_is_muxed(monkeypatch, tmp_path):
    calls = _fake_ffmpeg(monkeypatch)
    lines = []
    for index in range(len(drama.STORY)):
        path = tmp_path / ("l%02d.wav" % index)
        path.write_bytes(b"RIFF")
        lines.append(path)
    drama.compose(drama.STORY, _stills(tmp_path), lines, tmp_path, "ffmpeg", with_audio=True)
    burn = [call for call in calls if any("ass=lines.ass" in part for part in call)]
    assert len(burn) == 1                    # by name, from the folder that holds it
    joined = " ".join(burn[0])
    assert "-c:a aac" in joined
    assert "campus-drama.mp4" in joined


def test_ffmpeg_failing_on_a_shot_is_an_error_not_a_short_video(monkeypatch, tmp_path):
    _fake_ffmpeg(monkeypatch, fail_on=("zoompan",))
    with pytest.raises(drama.DramaError) as caught:
        drama.compose(drama.STORY, _stills(tmp_path), [None] * 8, tmp_path,
                      "ffmpeg", with_audio=False)
    assert "shot 1" in str(caught.value)


def test_a_missing_libass_falls_back_to_a_plain_clip_plus_the_ass_file(monkeypatch, tmp_path):
    """Measured: ass= with an escaped windows path made ffmpeg open the wrong
    thing ("Invalid argument").  The name-based call fixes that; if libass is
    genuinely absent the clip still ships, with the .ass beside it and a receipt
    that says "sidecar only"."""
    _fake_ffmpeg(monkeypatch, fail_on=("ass=lines.ass",))
    clip = drama.compose(drama.STORY, _stills(tmp_path), [None] * 8, tmp_path,
                         "ffmpeg", with_audio=False)
    assert clip["path"].endswith("campus-drama-plain.mp4")
    assert clip["subtitles"].startswith("sidecar only")
    assert (tmp_path / "lines.ass").exists()


# ---------------------------------------------------------------------------
# render, end to end with stubs
# ---------------------------------------------------------------------------
def _render_env(monkeypatch, tmp_path, voice=True):
    monkeypatch.setattr(drama.comfy, "probe", lambda *a, **k: {"is_comfy": True,
                                                              "evidence": "ok"})
    monkeypatch.setattr(drama.comfy, "first_checkpoint", lambda root: "v1-5.safetensors")

    def fake_image(prompt, **kwargs):
        outdir = pathlib.Path(kwargs["outdir"])
        outdir.mkdir(parents=True, exist_ok=True)
        target = outdir / ("%s_%04d_.png" % (kwargs.get("prefix", "x"), 1))
        target.write_bytes(b"\x89PNG")
        return {"path": str(target), "bytes": 4, "seconds": 1.0}

    monkeypatch.setattr(drama.comfy, "render_image", fake_image)
    monkeypatch.setattr(drama, "ffmpeg_path", lambda work: "ffmpeg")
    _fake_ffmpeg(monkeypatch)
    files = drama.voice_files(tmp_path / "work")
    if voice:
        files["folder"].mkdir(parents=True, exist_ok=True)
        files["model"].write_bytes(b"m")
        files["config"].write_text("{}", encoding="utf-8")
        def fake_synth(text, work, out, log=None):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"RIFF")
            return {"ok": True, "path": str(out), "bytes": 4}

        monkeypatch.setattr(drama, "synthesise", fake_synth)


def test_render_refuses_to_start_without_comfy(monkeypatch, tmp_path):
    monkeypatch.setattr(drama.comfy, "probe", lambda *a, **k: {"is_comfy": False,
                                                              "evidence": "port closed"})
    with pytest.raises(drama.DramaError) as caught:
        drama.render(tmp_path / "apps", tmp_path / "work", tmp_path / "out",
                     tmp_path / "models")
    assert "not answering" in str(caught.value)


def test_render_refuses_to_start_without_a_checkpoint(monkeypatch, tmp_path):
    monkeypatch.setattr(drama.comfy, "probe", lambda *a, **k: {"is_comfy": True})
    monkeypatch.setattr(drama.comfy, "first_checkpoint", lambda root: "")
    with pytest.raises(drama.DramaError) as caught:
        drama.render(tmp_path / "apps", tmp_path / "work", tmp_path / "out",
                     tmp_path / "models")
    assert "no checkpoint" in str(caught.value)


def test_the_receipt_says_whether_there_is_a_voice(monkeypatch, tmp_path):  # noqa: D103
    _render_env(monkeypatch, tmp_path, voice=True)
    clip = drama.render(tmp_path / "apps", tmp_path / "work", tmp_path / "out",
                        tmp_path / "models")
    assert clip["ok"] is True
    assert clip["shots"] == 8
    assert clip["audio"].startswith("piper")
    assert clip["with_audio"] is True
    assert len(clip["mp4_base64"]) > 0
    assert len(clip["story"]) == 8


def test_without_a_voice_the_clip_still_renders_and_says_so(monkeypatch, tmp_path):
    _render_env(monkeypatch, tmp_path, voice=False)
    clip = drama.render(tmp_path / "apps", tmp_path / "work", tmp_path / "out",
                        tmp_path / "models")
    assert clip["ok"] is True
    assert clip["audio"] == "none"
    assert clip["with_audio"] is False


# ---------------------------------------------------------------------------
# fetching a clip that is already on disk
# ---------------------------------------------------------------------------
def test_embed_reads_one_mp4_from_under_the_runs_root(tmp_path):
    runs = tmp_path / "runs"
    clip = runs / "drama-1" / "campus-drama.mp4"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"1" * 5000)
    got = drama.embed(clip, runs)
    assert got["ok"] is True and got["bytes"] == 5012
    assert len(got["mp4_base64"]) > 100
    assert got["sha256"]


def test_embed_refuses_a_path_outside_the_runs_root(tmp_path):
    outside = tmp_path / "elsewhere.mp4"
    outside.write_bytes(b"x")
    runs = tmp_path / "runs"
    runs.mkdir()
    with pytest.raises(drama.DramaError) as caught:
        drama.embed(outside, runs)
    assert "outside" in str(caught.value)


def test_embed_refuses_anything_that_is_not_an_mp4(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    sneaky = runs / "notes.txt"
    sneaky.write_text("hello", encoding="utf-8")
    with pytest.raises(drama.DramaError) as caught:
        drama.embed(sneaky, runs)
    assert "not an mp4" in str(caught.value)


def test_embed_will_not_carry_a_file_past_the_cap(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    big = runs / "big.mp4"
    big.write_bytes(b"0" * 2048)
    with pytest.raises(drama.DramaError) as caught:
        drama.embed(big, runs, max_bytes=1024)
    assert "over the 1024 byte cap" in str(caught.value)


def test_a_crash_still_writes_the_stages_that_ran(monkeypatch, tmp_path):
    monkeypatch.setattr(drama, "survey", lambda apps, work, models_root: {
        "action": "survey", "ok": True, "summary": "survey ok"})
    monkeypatch.setattr(drama, "install", lambda work, **k: {
        "action": "install", "ok": True, "items": [], "deferred": [], "summary": "ok"})

    def boom(*a, **k):
        raise RuntimeError("ffmpeg vanished")

    monkeypatch.setattr(drama, "render", boom)
    out = tmp_path / "receipt.json"
    code = drama.main(["--action", "auto", "--apps", str(tmp_path / "apps"),
                       "--work", str(tmp_path / "work"), "--models", str(tmp_path / "models"),
                       "--outdir", str(tmp_path / "out"), "--out", str(out)])
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert code == 1
    assert "RuntimeError" in receipt["error"]
    assert [stage["action"] for stage in receipt["stages"]] == ["survey", "install"]
