#!/usr/bin/env python3
"""Wan 2.2 TI2V-5B image-to-video through the local ComfyUI API.

The model supports a text motion prompt and an image condition.  This module
uses ComfyUI's built-in nodes only; it does not use AnimateDiff, a cloud API,
or a still-image pan/zoom.  It can inventory/download the three official
weights independently of rendering.  Delivery 4K is an explicitly separate
4x-UltraSharp post-process; it is never called native 4K.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

import deploy_comfy as comfy

SCHEMA = 'cgmd.comfy.wan22.v1'
BASE = 'https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/main/split_files/'
TEXT_BASE = 'https://huggingface.co/Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/main/split_files/'
MODELS = (
    {'id': 'diffusion', 'folder': 'diffusion_models', 'name': 'wan2.2_ti2v_5B_fp16.safetensors',
     'url': BASE + 'diffusion_models/wan2.2_ti2v_5B_fp16.safetensors', 'min_bytes': 8_000_000_000},
    {'id': 'text_encoder', 'folder': 'text_encoders', 'name': 'umt5_xxl_fp8_e4m3fn_scaled.safetensors',
     'url': TEXT_BASE + 'text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors', 'min_bytes': 4_000_000_000},
    {'id': 'vae', 'folder': 'vae', 'name': 'wan2.2_vae.safetensors',
     'url': BASE + 'vae/wan2.2_vae.safetensors', 'min_bytes': 100_000_000},
)
DEFAULT_NEGATIVE = ('blurry, low quality, flicker, frame jitter, face morphing, changing identity, '
                    'extra fingers, deformed hands, duplicate faces, warped eyes, distorted jewelry, '
                    'watermark, subtitle, text, logo, overexposure, flat lighting, static noise')
KREA_ROOTS = (Path('C:/cgmd/0fuye/results/cgmd/krea2'), Path('C:/cgmd/0fuye/media/krea2'))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def safe_header(path: Path) -> bool:
    """A nonempty safetensors header is a better present check than a filename."""
    try:
        with path.open('rb') as handle:
            prefix = handle.read(8)
            if len(prefix) != 8:
                return False
            length = struct.unpack('<Q', prefix)[0]
            if not 2 <= length <= 100_000_000:
                return False
            data = handle.read(length)
            if len(data) != length:
                return False
            return isinstance(json.loads(data), dict) and bool(json.loads(data))
    except (OSError, ValueError, struct.error):
        return False


def inventory(models_root: Path) -> list:
    rows = []
    for spec in MODELS:
        path = models_root / spec['folder'] / spec['name']
        size = path.stat().st_size if path.is_file() else 0
        present = size >= spec['min_bytes'] and safe_header(path)
        rows.append({'id': spec['id'], 'name': spec['name'], 'path': str(path),
                     'bytes': size, 'present': present,
                     'verified': 'safetensors_header' if present else False,
                     'url': spec['url']})
    return rows


def write_receipt(path: Optional[Path], data: Dict[str, Any]) -> None:
    if not path:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


def ensure_models(models_root: Path, deadline: Optional[float], log=None,
                  on_update=None) -> list:
    rows = inventory(models_root)
    for row, spec in zip(rows, MODELS):
        if row['present']:
            continue
        if deadline is not None and time.time() >= deadline:
            row.update(status='deferred', error='deadline reached before download')
            continue
        path = Path(row['path'])
        urls = [spec['url'], spec['url'].replace('https://huggingface.co/', 'https://hf-mirror.com/')]
        errors = []
        for url in urls:
            try:
                probe = comfy.models.probe(url)
                if probe.get('status') not in (200, 302) or not probe.get('length'):
                    errors.append('%s -> HTTP %s' % (url, probe.get('status')))
                    continue
                row['publisher_bytes'] = probe['length']
                row['selected_url'] = url
                got = comfy.ensure_file(url, path, log=log, deadline=deadline)
                row.update(got)
                if got.get('ok'):
                    row['present'] = safe_header(path)
                    row['verified'] = 'publisher_size_and_safetensors_header' if row['present'] else False
                    row['bytes'] = path.stat().st_size if path.is_file() else 0
                    if row['present']:
                        break
                    errors.append('safetensors header invalid after download')
                elif got.get('errors'):
                    errors.extend(got['errors'])
            except Exception as exc:  # noqa: BLE001 - record and try the mirror
                errors.append('%s: %s' % (type(exc).__name__, exc))
            if deadline is not None and time.time() >= deadline:
                break
        if not row['present']:
            row['status'] = 'deferred' if (deadline is not None and time.time() >= deadline) or any(
                'deadline' in str(error).lower() for error in errors) else 'failed'
            row['errors'] = errors
        else:
            row['status'] = 'present'
        if on_update:
            on_update(rows)
    return rows


def graph(image_name: str, prompt: str, negative: str, width: int, height: int,
          frames: int, fps: int, steps: int, cfg: float, shift: float, seed: int) -> Dict[str, Any]:
    return {
        '1': {'class_type': 'UNETLoader', 'inputs': {'unet_name': MODELS[0]['name'], 'weight_dtype': 'default'}},
        '2': {'class_type': 'CLIPLoader', 'inputs': {'clip_name': MODELS[1]['name'], 'type': 'wan', 'device': 'default'}},
        '3': {'class_type': 'VAELoader', 'inputs': {'vae_name': MODELS[2]['name']}},
        '4': {'class_type': 'LoadImage', 'inputs': {'image': image_name}},
        '5': {'class_type': 'CLIPTextEncode', 'inputs': {'clip': ['2', 0], 'text': prompt}},
        '6': {'class_type': 'CLIPTextEncode', 'inputs': {'clip': ['2', 0], 'text': negative}},
        '7': {'class_type': 'ModelSamplingSD3', 'inputs': {'model': ['1', 0], 'shift': shift}},
        '8': {'class_type': 'Wan22ImageToVideoLatent', 'inputs': {
            'vae': ['3', 0], 'width': width, 'height': height, 'length': frames,
            'batch_size': 1, 'start_image': ['4', 0]}},
        '9': {'class_type': 'KSampler', 'inputs': {
            'model': ['7', 0], 'positive': ['5', 0], 'negative': ['6', 0],
            'latent_image': ['8', 0], 'seed': seed, 'steps': steps, 'cfg': cfg,
            'sampler_name': 'uni_pc', 'scheduler': 'simple', 'denoise': 1.0}},
        '10': {'class_type': 'VAEDecode', 'inputs': {'samples': ['9', 0], 'vae': ['3', 0]}},
        '11': {'class_type': 'CreateVideo', 'inputs': {'images': ['10', 0], 'fps': fps}},
        '12': {'class_type': 'SaveVideo', 'inputs': {
            'video': ['11', 0], 'filename_prefix': 'wan22/wan22_west',
            'format': 'mp4'}},
    }


def _node(node: str) -> Dict[str, Any]:
    data = comfy.http_json('/object_info/' + node, timeout=30)
    return data.get(node) or {}


def _names(node: str, field: str) -> list:
    required = ((_node(node).get('input') or {}).get('required') or {})
    return comfy._combo_names(required.get(field))


def _ensure_server(apps: Path, work: Path, models_root: Path, log=None) -> Dict[str, Any]:
    config = comfy.write_model_paths(apps / 'repo', models_root, log=log)
    if config.get('status') != 'present':
        return config
    found = comfy.probe()
    if not found.get('is_comfy'):
        item = comfy.start_server(apps, work, log=log)
        if item.get('status') not in ('present', 'downloaded'):
            return item
    missing = [name for name in ('Wan22ImageToVideoLatent', 'CreateVideo', 'SaveVideo') if not _node(name)]
    if missing:
        return {'status': 'failed', 'errors': ['ComfyUI does not advertise: ' + ', '.join(missing)]}
    visible = {
        'diffusion': _names('UNETLoader', 'unet_name'),
        'text_encoder': _names('CLIPLoader', 'clip_name'),
        'vae': _names('VAELoader', 'vae_name'),
    }
    absent = [spec['name'] for spec in MODELS if spec['name'] not in visible.get(spec['id'], [])]
    if absent:
        restarted = comfy.restart(apps, work, log=log, models_root=models_root)
        if restarted.get('status') not in ('present', 'downloaded'):
            return restarted
        visible = {'diffusion': _names('UNETLoader', 'unet_name'),
                   'text_encoder': _names('CLIPLoader', 'clip_name'),
                   'vae': _names('VAELoader', 'vae_name')}
        absent = [spec['name'] for spec in MODELS if spec['name'] not in visible.get(spec['id'], [])]
    if absent:
        return {'status': 'failed', 'errors': ['ComfyUI cannot see model(s): ' + ', '.join(absent)]}
    return {'status': 'present', 'port': comfy.PORT, 'nodes': ['Wan22ImageToVideoLatent', 'CreateVideo', 'SaveVideo'],
            'models': visible}


def _source(path: Path) -> Path:
    if str(path).startswith('latest:'):
        tokens = str(path)[7:].split(',')
        if not tokens or any(not token or not token.replace('_', '').isalnum() for token in tokens):
            raise comfy.ComfyError('invalid latest Krea selector')
        for token in tokens:
            candidates = []
            for root in KREA_ROOTS:
                candidates.extend(root.glob('*/samples/krea2_%s*.png' % token))
                candidates.extend(root.glob('*/krea2_%s*.png' % token))
            candidates = [item for item in candidates if item.is_file()]
            if candidates:
                candidates.sort(key=lambda item: ('native4k' in item.name.lower(), item.stat().st_mtime), reverse=True)
                return candidates[0].resolve()
        raise comfy.ComfyError('no new Krea image found for selector %s' % path)
    resolved = path.resolve()
    allowed = KREA_ROOTS + (Path('F:/cgmd/runs'),)
    if os.name == 'nt':
        if not any(root.resolve() in resolved.parents for root in allowed):
            raise comfy.ComfyError('image must stay under the Krea2 results/media or F:/cgmd/runs')
    if resolved.suffix.lower() not in ('.png', '.jpg', '.jpeg', '.webp') or not resolved.is_file():
        raise comfy.ComfyError('image is missing or not a PNG/JPEG/WebP: %s' % resolved)
    return resolved


def _output(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    outputs = entry.get('outputs') or {}
    for key in ('12',):
        node = outputs.get(key) or {}
        for field in ('images', 'videos', 'gifs'):
            for item in node.get(field) or []:
                if isinstance(item, dict) and str(item.get('filename', '')).lower().endswith(('.mp4', '.webm', '.mov')):
                    return item
    return None


def run(apps: Path, work: Path, models_root: Path, outdir: Path, image: str = '',
        prompt: str = '', negative: str = '', width: int = 1024, height: int = 576,
        frames: int = 49, fps: int = 24, steps: int = 20, cfg: float = 5.0,
        shift: float = 8.0, seed: int = 88121508, survey_only: bool = False,
        install_only: bool = False, delivery4k: bool = False, deadline: Optional[float] = None,
        receipt_path: Optional[Path] = None, log=None) -> Dict[str, Any]:
    started = time.time()
    result = {'schema': SCHEMA, 'action': 'wan_video', 'ok': False, 'model': 'Wan 2.2 TI2V-5B',
              'native_width': width, 'native_height': height, 'frames': frames, 'fps': fps,
              'steps': steps, 'cfg': cfg, 'shift': shift, 'seed': seed,
              'delivery4k_requested': delivery4k, 'delivery4k_ok': False,
              'source_image': str(image), 'prompt': prompt, 'negative': negative or DEFAULT_NEGATIVE,
              'models': inventory(models_root)}
    def save() -> None:
        result['seconds'] = round(time.time() - started, 2)
        write_receipt(receipt_path, result)
    save()
    try:
        if width < 256 or height < 256 or width > 1280 or height > 720 or width % 32 or height % 32:
            raise comfy.ComfyError('width/height must be 256..1280/720 and multiples of 32')
        if frames < 5 or frames > 121 or (frames - 1) % 4:
            raise comfy.ComfyError('frames must be 5..121 and 1 mod 4')
        if not 1 <= fps <= 60 or not 1 <= steps <= 40 or not 0 <= cfg <= 15 or not 0.1 <= shift <= 15:
            raise comfy.ComfyError('invalid fps, steps, cfg or shift')
        if survey_only:
            result.update(ok=True, summary='Wan 2.2 inventory: %d/%d ready' % (
                sum(row['present'] for row in result['models']), len(MODELS)))
            save()
            return result
        def update(rows):
            result['models'] = rows
            save()
        rows = ensure_models(models_root, deadline, log=log, on_update=update)
        result['models'] = rows
        if not all(row['present'] for row in rows):
            result.update(ok=False, deferred=True, summary='Wan 2.2 weights incomplete; resumable download',
                          error=', '.join(row['id'] for row in rows if not row['present']))
            save()
            return result
        if install_only:
            result.update(ok=True, summary='Wan 2.2 weights ready (3/3); render not requested')
            save()
            return result
        if not image or not prompt.strip():
            raise comfy.ComfyError('wan_video render needs a Krea2 image and a motion prompt')
        source = _source(Path(image))
        result['resolved_source_image'] = str(source)
        result['source_sha256'] = sha256(source)
        server = _ensure_server(apps, work, models_root, log=log)
        result['server'] = server
        if server.get('status') != 'present':
            raise comfy.ComfyError('ComfyUI not ready: %s' % ', '.join(server.get('errors', [])))
        uploaded = comfy.http_upload_image(source)
        request = {'prompt': graph(uploaded, prompt, negative or DEFAULT_NEGATIVE, width, height,
                                   frames, fps, steps, cfg, shift, seed), 'client_id': uuid.uuid4().hex}
        queued = comfy.http_json('/prompt', request, timeout=120)
        prompt_id = queued.get('prompt_id')
        if not prompt_id:
            raise comfy.ComfyError('ComfyUI refused Wan graph: %s' % json.dumps(queued)[:500])
        result['prompt_id'] = prompt_id
        save()
        entry = {}
        while deadline is None or time.time() < deadline:
            entry = (comfy.http_json('/history/' + prompt_id, timeout=60) or {}).get(prompt_id) or {}
            status = entry.get('status') or {}
            if status.get('status_str') == 'error':
                raise comfy.ComfyError('ComfyUI Wan generation failed: %s' % json.dumps(status)[:1200])
            if _output(entry):
                break
            time.sleep(3)
        output = _output(entry)
        if not output:
            raise comfy.ComfyError('Wan generation timed out; prompt_id=%s' % prompt_id)
        query = '/view?' + urllib.parse.urlencode({'filename': output['filename'],
                  'subfolder': output.get('subfolder', ''), 'type': output.get('type', 'output')})
        raw = comfy.http_bytes(query, timeout=180)
        if len(raw) < 1024:
            raise comfy.ComfyError('Wan output is too small to be a video: %d bytes' % len(raw))
        outdir.mkdir(parents=True, exist_ok=True)
        native = outdir / 'wan-native.mp4'
        native.write_bytes(raw)
        result.update(ok=True, native_path=str(native), native_bytes=len(raw), native_sha256=sha256(native),
                      summary='Wan 2.2 generated %d frames at %dx%d' % (frames, width, height))
        save()
        if delivery4k:
            try:
                comfy._ensure_upscaler_visible(apps, work, models_root, log)
                up = comfy.render_video(native, outdir, work, width=3840, height=2160, fps=fps, log=log)
                result.update(delivery4k_ok=bool(up.get('ok')), delivery4k_path=up.get('path'),
                              delivery4k_bytes=up.get('bytes'), delivery4k_sha256=sha256(Path(up['path'])),
                              delivery4k_method='4x-UltraSharp per frame plus Lanczos to 3840x2160',
                              delivery4k_native=False)
                result['summary'] += '; 4K delivery upscale completed (non-native)'
            except Exception as exc:  # noqa: BLE001 - never lose a valid native video
                result['delivery4k_error'] = '%s: %s' % (type(exc).__name__, exc)
                result['summary'] += '; 4K upscale failed, native video retained'
        save()
        return result
    except Exception as exc:  # noqa: BLE001
        result.update(ok=False, error='%s: %s' % (type(exc).__name__, exc),
                      summary='Wan 2.2: %s' % exc)
        save()
        return result
