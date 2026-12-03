#!/usr/bin/env python3
"""Render a thirty-second campus drama on this box: pictures, subtitles, voice.

Everything here is local: ComfyUI generates the frames with the checkpoint that
is already installed, piper speaks the lines with a downloaded Chinese voice,
and ffmpeg does the camera move, the burn-in and the mux.  No key, no account.

The storyboard lives in this file so it can be read and argued with.  One
character, eight shots, thirty seconds, one line of dialogue per shot - which is
what a 漫剧 test needs to be judged: does the girl stay the same girl, does the
text land, does the voice sound like the line.

Contract, same as the other deploy scripts:

* no shell: ffmpeg, piper and ComfyUI are started with argument lists built
  here; the shot text never reaches a command line except as a file's contents.
* nothing is claimed that did not happen: if piper cannot speak, the clip is
  rendered with subtitles only and the receipt says audio: "none" plus why.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import deploy_comfy as comfy                                  # noqa: E402
import deploy_models as models                                # noqa: E402

SCHEMA = "cgmd.drama.v1"
VOICE = "zh_CN-huayan-medium"
VOICE_URL = ("https://huggingface.co/rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/"
             "medium/zh_CN-huayan-medium%s")
SIZE = 512            # width; height is 1.5x (2:3 portrait)
HEIGHT = 768
OUT_W = 720
OUT_H = 1080
FPS = 25

# the same words in every shot: that is how one girl stays one girl
CHARACTER = ("masterpiece, best quality, anime style, cel shading, film still, "
             "1girl, long dark brown hair, hair ribbon, school uniform with white collar, "
             "navy sailor top, red neckerchief, soft cel light, detailed background")
NEGATIVE = ("lowres, bad anatomy, bad hands, text, watermark, signature, extra fingers, "
            "deformed face, blurry, multiple girls, realistic photo")

STORY: List[Dict[str, Any]] = [
    {"scene": "empty classroom at sunrise, dust in the light, desks in rows, "
              "window frame on the left",
     "line": "早上好……又是新的一天。", "seconds": 3.5},
    {"scene": "school corridor, lockers, morning sun through tall windows, "
              "slightly low angle",
     "line": "转学第一天，我连路都找不到。", "seconds": 4.0},
    {"scene": "school rooftop, chain-link fence, blue sky with small clouds, "
              "wind blowing her hair",
     "line": "这里的风，好像能把烦恼吹散。", "seconds": 4.0},
    {"scene": "classroom close-up at a desk, notebook open, pencil case, "
              "afternoon light, medium shot",
     "line": "你的笔记……可以借我看看吗？", "seconds": 3.5},
    {"scene": "corridor after class, long shadows, students far away, "
              "two girls talking, medium shot",
     "line": "原来你也喜欢这部漫画。", "seconds": 4.0},
    {"scene": "classroom at sunset, orange light across the desks, "
              "warm rim light on her hair",
     "line": "明天……也一起回家吧。", "seconds": 4.0},
    {"scene": "rooftop at dusk, first stars, city lights below the fence, "
              "wide shot from behind",
     "line": "说好了。", "seconds": 3.5},
    {"scene": "night sky full of stars above the school gate, "
              "her silhouette small in frame",
     "line": "故事，才刚刚开始。", "seconds": 3.5},
]

PIP_PACKAGES = ["piper-tts==1.8.0", "unicode-rbnf"]


class DramaError(Exception):
    """A stage failed in a way the next run cannot fix by itself."""


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _run(command: List[str], cwd: Optional[Path] = None, timeout: int = 1800,
         log=None, stdin_text: Optional[str] = None) -> Dict[str, Any]:
    if log:
        log("+ " + " ".join(str(part) for part in command)[:300])
    started = time.time()
    try:
        done = subprocess.run([str(part) for part in command], cwd=str(cwd) if cwd else None,
                              capture_output=True, text=True, timeout=timeout,
                              errors="replace", input=stdin_text)
        code, out, err = done.returncode, done.stdout or "", done.stderr or ""
    except (OSError, subprocess.SubprocessError) as exc:
        code, out, err = 1, "", str(exc)
    if log and code != 0:
        log("  exit %s: %s" % (code, (err.strip().splitlines() or [""])[-1][:220]))
    return {"exit_code": code, "seconds": round(time.time() - started, 1),
            "stdout_tail": (out.strip().splitlines() or [""])[-6:],
            "stderr_tail": (err.strip().splitlines() or [""])[-20:]}


def expired(deadline: Optional[float]) -> bool:
    return deadline is not None and time.time() >= deadline


def ffmpeg_path(work: Path) -> Optional[str]:
    found = shutil.which("ffmpeg")
    if found:
        return found
    local = work / "tools" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if local.exists():
        return str(local)
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        return exe if exe and Path(exe).exists() else None
    except Exception:                                    # noqa: BLE001 - optional
        return None


def voice_files(work: Path) -> Dict[str, Path]:
    folder = work / "voices"
    return {"model": folder / (VOICE + ".onnx"), "config": folder / (VOICE + ".onnx.json"),
            "folder": folder}


def piper_version() -> Optional[str]:
    done = _run([sys.executable, "-m", "piper", "--help"], timeout=120)
    text = " ".join(done["stdout_tail"] + done["stderr_tail"]).lower()
    if done["exit_code"] in (0, 2) and "model" in text:
        return "piper"
    return None


# ---------------------------------------------------------------------------
# install: piper, the voice, ffmpeg
# ---------------------------------------------------------------------------
def ensure_tts(work: Path, log=None, deadline: Optional[float] = None) -> Dict[str, Any]:
    files = voice_files(work)
    have_piper = piper_version()
    if have_piper and files["model"].exists() and files["config"].exists():
        return {"name": "tts", "status": "present", "voice": VOICE,
                "model_bytes": files["model"].stat().st_size}
    if expired(deadline):
        return {"name": "tts", "status": "deferred", "reason": "no budget left for TTS"}
    errors: List[str] = []
    if not have_piper:
        pin = comfy.torch_pins(work)
        for index in comfy.PIP_INDEXES:
            done = _run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                         "--no-input", "--prefer-binary", "--retries", "10", "--timeout", "60",
                         "-c", str(pin), "--index-url", index] + PIP_PACKAGES,
                        timeout=1800, log=log)
            if done["exit_code"] == 0:
                break
            errors.append("%s: %s" % (index, (done["stderr_tail"] or [""])[-1][:180]))
        have_piper = piper_version()
        if not have_piper:
            return {"name": "tts", "status": "failed", "errors": errors + ["piper will not run"]}
    files["folder"].mkdir(parents=True, exist_ok=True)
    if not (files["model"].exists() and files["config"].exists()):
        # the voice itself: two files, resumable, from the project's own release
        for suffix, key in ((".onnx", "model"), (".onnx.json", "config")):
            url = VOICE_URL % suffix
            head = models.probe(url)
            total = head.get("length") or 0
            if head.get("status") not in (200, 302) or not total:
                errors.append("%s -> HTTP %s" % (suffix, head.get("status")))
                continue
            if files[key].exists() and files[key].stat().st_size == total:
                continue
            if expired(deadline):
                return {"name": "tts", "status": "deferred", "missing": key}
            try:
                models.parallel_download(url, files[key], total, threads=4, log=log,
                                         deadline=deadline)
            except Exception as exc:                     # noqa: BLE001
                errors.append("%s: %s" % (suffix, exc))
    if not (files["model"].exists() and files["config"].exists()):
        return {"name": "tts", "status": "failed", "errors": errors or ["voice files missing"]}
    return {"name": "tts", "status": "downloaded", "voice": VOICE,
            "model_bytes": files["model"].stat().st_size}


def synthesise(text: str, work: Path, out_wav: Path, log=None) -> Dict[str, Any]:
    """One line, one wav.  The CLI reads the text on stdin, never from argv."""
    files = voice_files(work)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    done = _run([sys.executable, "-m", "piper", "-m", str(files["model"]),
                 "-c", str(files["config"]), "-f", str(out_wav)],
                timeout=300, log=log, stdin_text=text + "\n")
    ok = done["exit_code"] == 0 and out_wav.exists() and out_wav.stat().st_size > 1024
    return {"ok": ok, "path": str(out_wav), "bytes": out_wav.stat().st_size if out_wav.exists() else 0,
            "seconds": done["seconds"], "errors": [] if ok else (done["stderr_tail"] or [""])[-3:]}


def install(work: Path, deadline: Optional[float] = None, log=None) -> Dict[str, Any]:
    items = [ensure_tts(work, log=log, deadline=deadline)]
    ff = ffmpeg_path(work)
    items.append({"name": "ffmpeg", "status": "present" if ff else "failed",
                  "path": ff or "", "errors": [] if ff else ["no ffmpeg on this box"]})
    failed = [item["name"] for item in items if item["status"] == "failed"]
    waiting = [item["name"] for item in items if item["status"] == "deferred"]
    text = "install: %d/%d ready" % (len(items) - len(failed) - len(waiting), len(items))
    if waiting:
        text += "; waiting: " + ", ".join(waiting)
    if failed:
        text += "; failed: " + ", ".join(failed)
    return {"schema": SCHEMA, "action": "install", "items": items, "ok": not failed,
            "deferred": waiting, "summary": text}


# ---------------------------------------------------------------------------
# render: shots, lines, subtitles, composition
# ---------------------------------------------------------------------------
def shot_prompt(scene: str, seed: int) -> str:
    return "%s, %s, seed %d" % (CHARACTER, scene, seed)


def build_ass(story: List[Dict[str, Any]], path: Path) -> Path:
    """One dialogue line per shot, in the middle of that shot's time."""
    def stamp(seconds: float) -> str:
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = seconds % 60
        return "%d:%02d:%05.2f" % (hours, minutes, secs)

    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\n"
            "WrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Line,Microsoft YaHei,44,&H00FFFFFF,&H000000FF,&H00101010,&H80000000,"
            "-1,0,0,0,100,100,0,0,1,3,1,2,60,60,70,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            % (OUT_W, OUT_H))
    rows = []
    cursor = 0.0
    for shot in story:
        seconds = float(shot["seconds"])
        start = cursor + min(0.4, seconds * 0.1)
        end = cursor + seconds - min(0.4, seconds * 0.1)
        rows.append("Dialogue: 0,%s,%s,Line,,0,0,0,,%s"
                    % (stamp(start), stamp(end), shot["line"]))
        cursor += seconds
    path.write_text(head + "\n".join(rows) + "\n", encoding="utf-8")
    return path


def compose(story: List[Dict[str, Any]], shots: List[Path], lines: List[Optional[Path]],
            outdir: Path, ffmpeg: str, with_audio: bool, log=None) -> Dict[str, Any]:
    """Still -> slow push-in -> cut together -> voice -> burn the lines."""
    clips: List[Path] = []
    audio_parts: List[Path] = []
    for index, (shot, still) in enumerate(zip(story, shots)):
        seconds = float(shot["seconds"])
        frames = int(round(seconds * FPS))
        clip = outdir / ("shot-%02d.mp4" % (index + 1))
        tall = "%d:%d" % (OUT_W * 3, OUT_H * 3)
        done = _run([ffmpeg, "-y", "-loop", "1", "-i", str(still),
                     "-vf", ("scale=%s,zoompan=z='min(zoom+0.0009,1.14)':d=%d:"
                             "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=%dx%d:fps=%d,"
                             "format=yuv420p" % (tall, frames, OUT_W, OUT_H, FPS)),
                     "-frames:v", str(frames), "-c:v", "libx264", "-preset", "medium",
                     "-crf", "20", str(clip)], timeout=900, log=log)
        if done["exit_code"] != 0 or not clip.exists():
            raise DramaError("ffmpeg could not build shot %d: %s"
                             % (index + 1, (done["stderr_tail"] or [""])[-1]))
        clips.append(clip)
        line = lines[index] if index < len(lines) else None
        if with_audio and line and Path(line).exists():
            part = outdir / ("audio-%02d.wav" % (index + 1))
            done = _run([ffmpeg, "-y", "-i", str(line), "-af", "aresample=44100,apad",
                         "-t", "%.2f" % seconds, "-ac", "2", "-ar", "44100", str(part)],
                        timeout=300, log=log)
            if done["exit_code"] != 0:
                raise DramaError("ffmpeg could not pad line %d" % (index + 1))
            audio_parts.append(part)
    listing = outdir / "shots.txt"
    listing.write_text("".join("file '%s'\n" % clip.name for clip in clips), encoding="utf-8")
    silent = outdir / "picture.mp4"
    done = _run([ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
                 "-c", "copy", str(silent)], cwd=outdir, timeout=900, log=log)
    if done["exit_code"] != 0:
        raise DramaError("ffmpeg could not join the shots")
    final = outdir / "campus-drama.mp4"
    ass = build_ass(story, outdir / "lines.ass")
    command = [ffmpeg, "-y", "-i", str(silent)]
    if audio_parts:
        audio_list = outdir / "audio.txt"
        audio_list.write_text("".join("file '%s'\n" % part.name for part in audio_parts),
                              encoding="utf-8")
        full_audio = outdir / "voice.wav"
        done = _run([ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(audio_list),
                     "-c", "copy", str(full_audio)], cwd=outdir, timeout=600, log=log)
        if done["exit_code"] != 0:
            raise DramaError("ffmpeg could not join the voice track")
        command += ["-i", str(full_audio)]
    # the filter takes the subtitle file by name, run from the folder that holds
    # it: a windows drive letter in an ass= argument is colon-escaped twice over
    # and ffmpeg ends up "opening" the wrong thing (measured: Invalid argument)
    command += ["-vf", "ass=%s" % ass.name, "-c:v", "libx264", "-preset", "medium",
                "-crf", "20", "-pix_fmt", "yuv420p"]
    if audio_parts:
        command += ["-c:a", "aac", "-b:a", "128k", "-shortest"]
    command.append(final.name)
    done = _run(command, cwd=outdir, timeout=1800, log=log)
    subtitles = "burned in"
    if done["exit_code"] != 0 or not final.exists():
        # no libass, or a font it cannot load: ship the picture plus the .ass file
        # and say exactly that, rather than failing the whole render
        plain = outdir / "campus-drama-plain.mp4"
        fallback = [ffmpeg, "-y", "-i", str(silent)]
        if audio_parts:
            fallback += ["-i", str(outdir / "voice.wav")]
        fallback += ["-c:v", "libx264", "-preset", "medium", "-crf", "20",
                     "-pix_fmt", "yuv420p"]
        if audio_parts:
            fallback += ["-c:a", "aac", "-b:a", "128k", "-shortest"]
        fallback.append(str(plain))
        again = _run(fallback, timeout=1800, log=log)
        if again["exit_code"] != 0 or not plain.exists():
            raise DramaError("ffmpeg could not build the final file: %s"
                             % (again["stderr_tail"] or [""])[-1])
        final = plain
        subtitles = ("sidecar only - libass refused: %s"
                     % (done["stderr_tail"] or [""])[-1][:160])
    return {"path": str(final), "bytes": final.stat().st_size,
            "sha256": hashlib.sha256(final.read_bytes()).hexdigest(),
            "seconds": sum(float(shot["seconds"]) for shot in story),
            "shots": len(shots), "with_audio": bool(audio_parts),
            "subtitles": subtitles, "ass": str(ass)}


def render(apps: Path, work: Path, outdir: Path, models_root: Path, seed: int = 42,
           steps: int = 16, timeout: int = 1800, deadline: Optional[float] = None,
           log=None) -> Dict[str, Any]:
    found = comfy.probe()
    if not found.get("is_comfy"):
        raise DramaError("ComfyUI is not answering: " + str(found.get("evidence")))
    ckpt = comfy.first_checkpoint(models_root)
    if not ckpt:
        raise DramaError("no checkpoint is visible to ComfyUI")
    ffmpeg = ffmpeg_path(work)
    if not ffmpeg:
        raise DramaError("no ffmpeg on this box")
    outdir.mkdir(parents=True, exist_ok=True)
    shots_dir = outdir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    shots: List[Path] = []
    for index, shot in enumerate(STORY):
        if expired(deadline):
            raise DramaError("out of budget after %d of %d shots" % (index, len(STORY)))
        image = comfy.render_image(shot_prompt(shot["scene"], seed + index),
                                   negative=NEGATIVE, size=SIZE, steps=steps,
                                   seed=seed + index, ckpt=ckpt, outdir=shots_dir,
                                   prefix="drama-%02d" % (index + 1), timeout=timeout, log=log)
        shots.append(Path(image["path"]))
    lines: List[Optional[Path]] = []
    audio_note = "none"
    files = voice_files(work)
    if files["model"].exists() and files["config"].exists():
        spoken = []
        for index, shot in enumerate(STORY):
            wav = outdir / ("line-%02d.wav" % (index + 1))
            said = synthesise(shot["line"], work, wav, log=log)
            if said["ok"]:
                spoken.append(wav)
                lines.append(wav)
            else:
                lines.append(None)
                if log:
                    log("line %d did not synthesise: %s"
                        % (index + 1, (said["errors"] or [""])[-1][:160]))
        audio_note = "piper %s" % VOICE if len(spoken) == len(STORY) else (
            "piper %s on %d/%d lines" % (VOICE, len(spoken), len(STORY)))
    clip = compose(STORY, shots, lines, outdir, ffmpeg,
                   with_audio=all(line is not None for line in lines), log=log)
    raw = Path(clip["path"]).read_bytes()
    clip["mp4_base64"] = base64.b64encode(raw).decode("ascii") if len(raw) <= 3_500_000 else ""
    clip.update(action="render", ok=True, audio=audio_note, checkpoint=ckpt,
                subtitles=clip.get("subtitles", ""),
                shots_dir=str(shots_dir), story=[{"line": shot["line"],
                                                  "seconds": shot["seconds"]}
                                                 for shot in STORY],
                summary=("render: %.1f s, %d shots, %d bytes, audio %s"
                         % (clip["seconds"], clip["shots"], clip["bytes"], audio_note)))
    return clip


def embed(file: Path, runs_root: Path, max_bytes: int = 12_000_000) -> Dict[str, Any]:
    """Hand a clip that is already on disk back through the receipt.

    A 3.8 MB mp4 is too big to carry inside the render receipt without making
    every mailbox commit heavy, so the render leaves it on F: and this action
    fetches one named file - and only from under the runs root, and only .mp4 -
    when the size justifies it.
    """
    resolved = file.resolve()
    root = runs_root.resolve()
    if root not in resolved.parents:
        raise DramaError("refusing %s: outside %s" % (resolved, root))
    if resolved.suffix.lower() != ".mp4":
        raise DramaError("refusing %s: not an mp4" % resolved.name)
    if not resolved.exists():
        raise DramaError("%s does not exist" % resolved)
    raw = resolved.read_bytes()
    if len(raw) > max_bytes:
        raise DramaError("the clip is %d bytes, over the %d byte cap"
                         % (len(raw), max_bytes))
    return {"action": "embed", "ok": True, "path": str(resolved), "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "mp4_base64": base64.b64encode(raw).decode("ascii"),
            "summary": "embed: %s, %d bytes" % (resolved.name, len(raw))}


# ---------------------------------------------------------------------------
# actions
# ---------------------------------------------------------------------------
def survey(apps: Path, work: Path, models_root: Path) -> Dict[str, Any]:
    found = comfy.probe()
    files = voice_files(work)
    ff = ffmpeg_path(work)
    facts = {"comfy": found.get("is_comfy"), "comfy_evidence": found.get("evidence"),
             "checkpoints": sorted(path.name for path in (models_root / "checkpoints").glob("*")
                                   if path.suffix.lower() in (".safetensors", ".ckpt"))
             if (models_root / "checkpoints").exists() else [],
             "piper": piper_version(), "voice": files["model"].exists(),
             "ffmpeg": ff, "shots": len(STORY),
             "seconds": sum(float(shot["seconds"]) for shot in STORY)}
    text = ("drama survey: comfy %s, checkpoint %s, piper %s, voice %s, ffmpeg %s, %.1f s story"
            % ("yes" if facts["comfy"] else "no",
               (facts["checkpoints"] or ["none"])[0],
               facts["piper"] or "missing",
               "yes" if facts["voice"] else "no",
               "yes" if facts["ffmpeg"] else "no",
               facts["seconds"]))
    return {"schema": SCHEMA, "action": "survey", "apps": str(apps), "work": str(work),
            "facts": facts, "ok": True, "summary": text}


def summarise(receipt: Dict[str, Any]) -> str:
    return str(receipt.get("summary") or "")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="render the campus drama test clip")
    parser.add_argument("--action", default="auto",
                        choices=["auto", "survey", "install", "render", "embed"])
    parser.add_argument("--file", default="", help="the mp4 an embed action fetches")
    parser.add_argument("--runs", default="F:/cgmd/runs")
    parser.add_argument("--max-bytes", type=int, default=12_000_000)
    parser.add_argument("--apps", default="F:/apps/ComfyUI")
    parser.add_argument("--work", default="F:/cgmd/comfy")
    parser.add_argument("--models", default="F:/cgmd/models/ComfyUI/models")
    parser.add_argument("--outdir", default="")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--steps", type=int, default=16)
    parser.add_argument("--out", default="")
    parser.add_argument("--deadline-seconds", type=float, default=0)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    def log(message: str) -> None:
        if not args.quiet:
            sys.stderr.write(message + "\n")

    apps = Path(args.apps)
    work = Path(args.work)
    models_root = Path(args.models)
    outdir = Path(args.outdir) if args.outdir else work / ("drama-" + time.strftime("%Y%m%d-%H%M%S"))
    deadline = (time.time() + args.deadline_seconds) if args.deadline_seconds else None
    receipt: Dict[str, Any] = {"schema": SCHEMA, "action": args.action, "stages": []}
    try:
        if args.action in ("auto", "survey"):
            receipt["stages"].append(survey(apps, work, models_root))
        if args.action in ("auto", "install"):
            receipt["stages"].append(install(work, deadline=deadline, log=log))
        if args.action == "auto":
            last = receipt["stages"][-1]
            receipt["ok"] = bool(last.get("ok"))
            receipt["deferred"] = last.get("deferred") or []
            if receipt["ok"] and not receipt["deferred"]:
                receipt["stages"].append(render(apps, work, outdir, models_root,
                                                seed=args.seed, steps=args.steps,
                                                deadline=deadline, log=log))
        elif args.action == "install":
            receipt = dict(receipt["stages"][-1], stages=receipt["stages"])
        elif args.action == "render":
            receipt = dict(render(apps, work, outdir, models_root, seed=args.seed,
                                  steps=args.steps, deadline=deadline, log=log),
                           stages=receipt["stages"])
        elif args.action == "embed":
            if not args.file:
                raise DramaError("embed needs --file")
            receipt = dict(embed(Path(args.file), Path(args.runs),
                                 max_bytes=max(1, min(12_000_000, args.max_bytes))),
                           stages=receipt["stages"])
    except Exception as exc:                            # noqa: BLE001 - any crash
        error = str(exc) if isinstance(exc, DramaError) \
            else "%s: %s" % (type(exc).__name__, exc)
        receipt = {"schema": SCHEMA, "action": args.action,
                   "stages": receipt.get("stages", []), "ok": False, "error": error,
                   "summary": "drama %s -> fail: %s" % (args.action, error)}
        if args.out:
            Path(args.out).write_text(json.dumps(receipt, indent=1), encoding="utf-8")
        log(receipt["summary"])
        return 1
    receipt.setdefault("ok", True)
    receipt.setdefault("summary", "drama %s -> ok" % args.action)
    text = json.dumps(receipt, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    log(receipt["summary"])
    return 0 if receipt.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
