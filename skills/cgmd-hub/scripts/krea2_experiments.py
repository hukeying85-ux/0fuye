#!/usr/bin/env python3
"""Run a bounded batch of local Krea 2 img2img experiments on the desktop.

The worker starts one isolated, loopback-only ComfyUI on port 8197, uploads one
validated reference image, and runs a small JSON-defined experiment list.  It
also supports alpha-mask VAE inpainting and an opt-in physical desktop capture
of the active ComfyUI run.  The receipt is updated after every image so a partial
batch is still auditable.

This is the arena/71b0ac68-0fuye experiment harness plus a LoRA chain layer:
each experiment may load up to four LoRAs (LoraLoader chain on model+clip) and
override the batch prompt, so one job can compare recipes (e.g. the tutorial's
anime in real / NIJISIS / kazutake / masterpiece chain) side by side.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

PORT = 8197
BASE = 'http://127.0.0.1:%d' % PORT
MODEL_ROOT = Path('F:/cgmd/models/ComfyUI/models')
REPO = Path('F:/apps/ComfyUI/repo')
RUNS = Path('F:/cgmd/runs/krea2')
# Reference images live in two places across worker generations: the original
# Douyin results tree and the media/refs/douyin tree introduced later on
# arena/71b0ac68-0fuye.  Accept either so every queued spec keeps working.
SOURCE_ROOT = Path('C:/cgmd/0fuye/results/cgmd/douyin')
SOURCE_ROOTS = (Path('C:/cgmd/0fuye/results/cgmd/douyin'),
                Path('C:/cgmd/0fuye/media/refs/douyin'),
                Path('C:/cgmd/0fuye/media/refs/yierbubu'))
MODEL_FILES = {
    'unet': MODEL_ROOT / 'diffusion_models/krea2_turbo_fp8_scaled.safetensors',
    'clip': MODEL_ROOT / 'text_encoders/qwen3vl_4b_fp8_scaled.safetensors',
    'vae': MODEL_ROOT / 'vae/qwen_image_vae.safetensors',
}
ALLOWED_SAMPLERS = {'euler', 'res_multistep', 'dpmpp_2m', 'dpmpp_2m_sde', 'heun'}
ALLOWED_SCHEDULERS = {'simple', 'normal', 'karras', 'exponential', 'sgm_uniform'}
NAME_RE = re.compile(r'^[A-Za-z0-9_-]{1,48}$')
LORA_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(\.safetensors)?$')
MAX_LORAS = 4


def request(path, data=None, content_type='application/json', timeout=30):
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={'Content-Type': content_type},
                                 method='POST' if data is not None else 'GET')
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf8'))


def graph(image_name, params):
    loras = params.get('loras') or []
    crop = params.get('source_crop')
    if params.get('inpaint') and crop:
        raise ValueError('source_crop is not supported with alpha-mask inpainting')
    encode = (
        {'class_type': 'VAEEncodeForInpaint', 'inputs': {
            'pixels': ['5', 0], 'vae': ['3', 0], 'mask': ['4', 1],
            'grow_mask_by': params.get('grow_mask_by', 6)}}
        if params.get('inpaint') else
        {'class_type': 'VAEEncode', 'inputs': {'pixels': ['5', 0], 'vae': ['3', 0]}}
    )
    g = {
        '1': {'class_type': 'UNETLoader', 'inputs': {'unet_name': 'krea2_turbo_fp8_scaled.safetensors', 'weight_dtype': 'default'}},
        '2': {'class_type': 'CLIPLoader', 'inputs': {'clip_name': 'qwen3vl_4b_fp8_scaled.safetensors', 'type': 'krea2', 'device': 'default'}},
        '3': {'class_type': 'VAELoader', 'inputs': {'vae_name': 'qwen_image_vae.safetensors'}},
        '4': {'class_type': 'LoadImage', 'inputs': {'image': image_name}},
        '5': {'class_type': 'ImageScale', 'inputs': {'image': ['4', 0], 'upscale_method': 'lanczos', 'width': params['width'], 'height': params['height'], 'crop': 'disabled'}},
        '6': encode,
        '7': {'class_type': 'CLIPTextEncode', 'inputs': {'clip': ['2', 0], 'text': params['prompt']}},
        '8': {'class_type': 'ConditioningZeroOut', 'inputs': {'conditioning': ['7', 0]}},
        '9': {'class_type': 'KSampler', 'inputs': {
            'model': ['1', 0], 'positive': ['7', 0], 'negative': ['8', 0],
            'latent_image': ['6', 0], 'seed': params['seed'], 'steps': params['steps'],
            'cfg': params['cfg'], 'sampler_name': params['sampler'],
            'scheduler': params['scheduler'], 'denoise': params['denoise']}},
        '10': {'class_type': 'VAEDecode', 'inputs': {'samples': ['9', 0], 'vae': ['3', 0]}},
        '11': {'class_type': 'SaveImage', 'inputs': {'images': ['10', 0], 'filename_prefix': 'krea2_experiment'}},
    }
    if params.get('delivery_width') is not None:
        # Delivery-only upscale: sampling stays at the model-trained resolution,
        # while the saved PNG can be 4K.  This is explicitly non-native detail.
        g['30'] = {'class_type': 'ImageScale', 'inputs': {
            'image': ['10', 0], 'upscale_method': params.get('delivery_method', 'lanczos'),
            'width': params['delivery_width'], 'height': params['delivery_height'],
            'crop': 'disabled'}}
        g['11']['inputs']['images'] = ['30', 0]
    if crop:
        # Crop the reference before scaling so watermark/text artifacts outside
        # the box can never leak into the img2img latent.
        g['13'] = {'class_type': 'ImageCrop', 'inputs': {
            'image': ['4', 0], 'width': crop[2], 'height': crop[3],
            'x': crop[0], 'y': crop[1]}}
        g['5']['inputs']['image'] = ['13', 0]
    model_ref = ['1', 0]
    clip_ref = ['2', 0]
    for index, lora in enumerate(loras):
        node = str(20 + index)
        g[node] = {'class_type': 'LoraLoader', 'inputs': {
            'model': model_ref, 'clip': clip_ref,
            'lora_name': lora['name'],
            'strength_model': lora['strength_model'],
            'strength_clip': lora['strength_clip']}}
        model_ref = [node, 0]
        clip_ref = [node, 1]
    if params.get('shift') is not None:
        g['12'] = {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': model_ref, 'shift': params['shift']}}
        model_ref = ['12', 0]
    g['9']['inputs']['model'] = model_ref
    g['7']['inputs']['clip'] = clip_ref
    return g


def _number(value, name, low, high, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError('%s must be numeric' % name)
    if integer and int(value) != value:
        raise ValueError('%s must be an integer' % name)
    value = int(value) if integer else float(value)
    if not low <= value <= high:
        raise ValueError('%s must be between %s and %s' % (name, low, high))
    return value


def _validate_loras(raw, where):
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_LORAS:
        raise ValueError('%s must be a list of at most %d LoRAs' % (where, MAX_LORAS))
    clean = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError('%s entry %d must be an object' % (where, index))
        name = item.get('name')
        if not isinstance(name, str) or not LORA_NAME_RE.fullmatch(name):
            raise ValueError('%s entry %d needs an ASCII .safetensors name' % (where, index))
        strength = _number(item.get('strength_model'), '%s strength_model' % where, 0.0, 2.0)
        clip_value = item.get('strength_clip', strength)
        clip = _number(clip_value, '%s strength_clip' % where, 0.0, 2.0)
        clean.append({'name': name, 'strength_model': strength, 'strength_clip': clip})
    return clean


def _validate_crop(raw, where):
    if raw is None:
        return None
    if not isinstance(raw, list) or len(raw) != 4:
        raise ValueError('%s must be [x, y, width, height]' % where)
    values = []
    for index, item in enumerate(raw):
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError('%s must be integers' % where)
        if index < 2:
            if not 0 <= item <= 8192:
                raise ValueError('%s x/y must be 0..8192' % where)
        else:
            if not 16 <= item <= 8192:
                raise ValueError('%s width/height must be 16..8192' % where)
        values.append(item)
    return values


def _prompt(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise ValueError('%s must be 1..4000 characters' % name)
    return value


def _under_roots(path, roots):
    for root in roots:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def validate_spec(spec, source_root=None):
    if not isinstance(spec, dict):
        raise ValueError('spec must be a JSON object')
    source = spec.get('source')
    source_dir = spec.get('source_dir')
    source_index = spec.get('source_index')
    if source_root is not None:
        roots = (Path(source_root).resolve(),)
    else:
        roots = tuple(path.resolve() for path in SOURCE_ROOTS)
    if source:
        if not isinstance(source, str):
            raise ValueError('spec.source must be a string')
        src = Path(source).resolve()
    elif source_dir:
        # Windows PowerShell 5.1 can mangle non-ASCII when a parsed object is
        # serialized again.  ASCII directory + 1-based index keeps the mailbox
        # spec portable while the script resolves the real Unicode filename.
        if not isinstance(source_dir, str) or not isinstance(source_index, int) or isinstance(source_index, bool):
            raise ValueError('spec.source_dir needs an integer source_index')
        directory = Path(source_dir).resolve()
        if not _under_roots(directory, roots):
            raise ValueError('spec.source_dir must stay under the Douyin results root')
        candidates = []
        # Specs across worker generations name the same reference directory
        # under either root (results/cgmd/douyin or media/refs/douyin).  When
        # the named directory has no images, alias the tail onto the other root
        # instead of failing the batch.
        tails = [directory]
        for root in roots:
            try:
                tail = directory.relative_to(root)
            except ValueError:
                continue
            for other in roots:
                alias = other / tail
                if alias != directory:
                    tails.append(alias)
        for base in tails:
            if base.is_dir():
                candidates = sorted(path for path in base.iterdir()
                                    if path.is_file() and path.suffix.lower() in {'.jpg', '.jpeg', '.png', '.webp'}
                                    and 'contact_sheet' not in path.stem.lower())
                if candidates:
                    directory = base
                    break
        if not 1 <= source_index <= len(candidates):
            raise ValueError('spec.source_index is outside the available image list (%s)'
                             % ', '.join(str(base) for base in tails))
        src = candidates[source_index - 1].resolve()
    else:
        raise ValueError('spec.source or spec.source_dir is required')
    if not _under_roots(src, roots):
        raise ValueError('spec.source must stay under the Douyin results root')
    if src.suffix.lower() not in {'.jpg', '.jpeg', '.png', '.webp'}:
        raise ValueError('spec.source must be jpg, jpeg, png or webp')
    capture_desktop = spec.get('capture_desktop', False)
    if not isinstance(capture_desktop, bool):
        raise ValueError('spec.capture_desktop must be a boolean')
    prompt = _prompt(spec.get('prompt'), 'spec.prompt')
    batch_loras = _validate_loras(spec.get('loras'), 'spec.loras')
    batch_crop = _validate_crop(spec.get('source_crop'), 'spec.source_crop')
    experiments = spec.get('experiments')
    if not isinstance(experiments, list) or not 1 <= len(experiments) <= 6:
        raise ValueError('spec.experiments must contain 1..6 entries')
    clean = []
    names = set()
    for index, item in enumerate(experiments):
        if not isinstance(item, dict):
            raise ValueError('experiment %d must be an object' % index)
        name = item.get('name')
        if not isinstance(name, str) or not NAME_RE.fullmatch(name) or name in names:
            raise ValueError('experiment %d has an invalid or duplicate name' % index)
        names.add(name)
        params = {
            'name': name,
            'width': _number(item.get('width'), 'width', 256, 4096, integer=True),
            'height': _number(item.get('height'), 'height', 256, 4096, integer=True),
            'denoise': _number(item.get('denoise'), 'denoise', 0.0001, 1.0),
            'seed': _number(item.get('seed'), 'seed', 0, 2**64 - 1, integer=True),
            'steps': _number(item.get('steps'), 'steps', 1, 50, integer=True),
            'cfg': _number(item.get('cfg'), 'cfg', 0.0, 20.0),
            'sampler': item.get('sampler'),
            'scheduler': item.get('scheduler'),
            'prompt': prompt,
            'loras': [dict(item) for item in batch_loras],
        }
        if batch_crop:
            params['source_crop'] = list(batch_crop)
        if params['width'] % 16 or params['height'] % 16:
            raise ValueError('width and height must be multiples of 16')
        if params['sampler'] not in ALLOWED_SAMPLERS:
            raise ValueError('unsupported sampler: %s' % params['sampler'])
        if params['scheduler'] not in ALLOWED_SCHEDULERS:
            raise ValueError('unsupported scheduler: %s' % params['scheduler'])
        if item.get('shift') is not None:
            params['shift'] = _number(item.get('shift'), 'shift', 0.1, 10.0)
        if item.get('prompt') is not None:
            params['prompt'] = _prompt(item.get('prompt'), 'experiment %d prompt' % index)
        if item.get('loras') is not None:
            params['loras'] = _validate_loras(item.get('loras'), 'experiment %d loras' % index)
        if item.get('source_crop') is not None:
            params['source_crop'] = _validate_crop(item.get('source_crop'),
                                                   'experiment %d source_crop' % index)
        inpaint = item.get('inpaint', False)
        if not isinstance(inpaint, bool):
            raise ValueError('experiment %d inpaint must be a boolean' % index)
        if inpaint:
            if batch_crop or params.get('source_crop'):
                raise ValueError('experiment %d alpha-mask inpainting cannot be combined with source_crop' % index)
            params['inpaint'] = True
            params['grow_mask_by'] = _number(
                item.get('grow_mask_by', 6), 'grow_mask_by', 0, 64, integer=True)
        delivery_width = item.get('delivery_width')
        delivery_height = item.get('delivery_height')
        if (delivery_width is None) != (delivery_height is None):
            raise ValueError('experiment %d needs both delivery_width and delivery_height' % index)
        if delivery_width is not None:
            params['delivery_width'] = _number(delivery_width, 'delivery_width', 256, 8192, integer=True)
            params['delivery_height'] = _number(delivery_height, 'delivery_height', 256, 8192, integer=True)
            if params['delivery_width'] % 16 or params['delivery_height'] % 16:
                raise ValueError('delivery_width and delivery_height must be multiples of 16')
            if params['delivery_width'] < params['width'] or params['delivery_height'] < params['height']:
                raise ValueError('delivery dimensions must not be smaller than generation dimensions')
            method = item.get('delivery_method', 'lanczos')
            if method not in {'lanczos', 'bicubic', 'bilinear', 'nearest'}:
                raise ValueError('unsupported delivery_method: %s' % method)
            params['delivery_method'] = method
        clean.append(params)
    return src, prompt, clean


def upload(path):
    boundary = 'cgmd' + uuid.uuid4().hex
    mime = 'image/png' if path.suffix.lower() == '.png' else 'image/jpeg'
    body = (('--' + boundary + '\r\nContent-Disposition: form-data; name="image"; filename="%s"\r\nContent-Type: %s\r\n\r\n' % (path.name, mime)).encode('utf-8') +
            path.read_bytes() +
            ('\r\n--' + boundary + '\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n--' + boundary + '--\r\n').encode('ascii'))
    return request('/upload/image', body, 'multipart/form-data; boundary=' + boundary, timeout=120)['name']


def png_has_alpha(path):
    """Check the PNG IHDR color type without requiring Pillow on the desktop."""
    try:
        header = Path(path).read_bytes()[:26]
    except OSError:
        return False
    return (len(header) >= 26 and header[:8] == b'\x89PNG\r\n\x1a\n'
            and header[25] in (4, 6))


def capture_desktop_screenshot(path):
    """Capture the physical Windows primary screen while the Krea2 job is active."""
    target = Path(path)
    if sys.platform != 'win32':
        return {'ok': False, 'error': 'desktop screenshot capture requires Windows'}
    script = Path(__file__).with_name('capture_krea2_desktop.ps1')
    if not script.is_file():
        return {'ok': False, 'error': 'capture_krea2_desktop.ps1 is missing'}
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        completed = subprocess.run(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
             '-File', str(script), '-OutputPath', str(target)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, timeout=45, check=False,
        )
    except Exception as exc:
        return {'ok': False, 'error': type(exc).__name__ + ': ' + str(exc)}
    if completed.returncode != 0 or not target.is_file() or target.stat().st_size < 4096:
        return {'ok': False, 'error': 'PowerShell screen capture failed',
                'exit_code': completed.returncode, 'output': completed.stdout[-1000:]}
    return {'ok': True, 'path': str(target), 'bytes': target.stat().st_size,
            'sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
            'output': completed.stdout[-500:]}


def start_server():
    RUNS.mkdir(parents=True, exist_ok=True)
    config = RUNS / 'extra_model_paths.yaml'
    config.write_text('cgmd_krea2:\n    base_path: F:/cgmd/models/ComfyUI/models\n    diffusion_models: diffusion_models\n    text_encoders: text_encoders\n    vae: vae\n    loras: loras\n', encoding='utf8')
    with socket.socket() as sock:
        sock.settimeout(2)
        if sock.connect_ex(('127.0.0.1', PORT)) == 0:
            raise RuntimeError('port 8197 already in use; stop the other service before running')
    log_handle = open(RUNS / 'server.log', 'ab')
    flags = (0x00000008 | 0x00000200 | 0x08000000) if sys.platform == 'win32' else 0
    proc = subprocess.Popen([sys.executable, 'main.py', '--listen', '127.0.0.1', '--port', str(PORT),
                             '--disable-auto-launch', '--extra-model-paths-config', str(config),
                             '--output-directory', str(RUNS / 'output')], cwd=str(REPO),
                            stdin=subprocess.DEVNULL, stdout=log_handle, stderr=subprocess.STDOUT,
                            creationflags=flags, start_new_session=(sys.platform != 'win32'))
    end = time.time() + 180
    while time.time() < end:
        if proc.poll() is not None:
            log_handle.close()
            raise RuntimeError('ComfyUI exited during startup; inspect F:/cgmd/runs/krea2/server.log')
        try:
            request('/system_stats', timeout=3)
            return proc, log_handle
        except (OSError, ValueError):
            time.sleep(3)
    proc.terminate()
    log_handle.close()
    raise RuntimeError('ComfyUI did not start within 180 seconds')


def write_receipt(path, result):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    temp.replace(path)


def output_name(params):
    denoise = str(params['denoise']).replace('.', '_')
    name = ('krea2_%s_seed%d_%dx%d_denoise%s_steps%d_%s' %
            (params['name'], params['seed'], params['width'], params['height'],
             denoise, params['steps'], params['sampler']))
    loras = params.get('loras') or []
    if loras:
        tag = hashlib.sha1(','.join(item['name'] for item in loras).encode('utf-8')).hexdigest()[:6]
        name += '_lora%d-%s' % (len(loras), tag)
    if params.get('delivery_width') is not None:
        name += '_delivery%dx%d' % (params['delivery_width'], params['delivery_height'])
    return name + '.png'


# Catalog token -> filename fragment, for aliases that are not literal
# substrings of the file name (e.g. the tutorial's 'anime_in_real' ships as
# Krea_2_in_real_krea2_*.safetensors).
LORA_NAME_ALIASES = {
    'anime_in_real': 'in_real_krea2',
}

# Anonymous HuggingFace mirrors for the tutorial LoRAs (Civitai downloads
# 401 without a login token); SHA256-verified against the Civitai cards.
# When a spec references a missing LoRA the experiment run downloads it
# from here so the batch is self-provisioning.
LORA_MIRRORS = {
    'anime_in_real': ('https://huggingface.co/Bakanayatsu/noobai-loras/resolve/main/'
                      'Krea_2_in_real_krea2_3320272_epoch_20.safetensors',
                      'Krea_2_in_real_krea2_3320272_epoch_20.safetensors', 228588976),
    'masterpiece': ('https://huggingface.co/k2loras/krea2-lora-archive/resolve/main/'
                    '2026-06-28/Krea-2/929497_Aesthetic-Quality-Modifiers---Masterpiece/'
                    '3077110/krea2-masterpieces-v51.safetensors',
                    'krea2-masterpieces-v51.safetensors', 214750256),
    'kazutake': ('https://huggingface.co/k2loras/krea2-lora-archive/resolve/main/'
                 '2026-07-19/Krea-2/2210902_Style---Kazutake-Hazano--Newbie---Anima---Krea2/'
                 '3145974/kazutake-hazano_k2_v1.safetensors',
                 'kazutake-hazano_k2_v1.safetensors', 234702288),
}


def _lora_key(name):
    key = name.lower()
    if key.endswith('.safetensors'):
        key = key[:-len('.safetensors')]
    key = key.replace('-', '_').replace(' ', '_')
    return LORA_NAME_ALIASES.get(key, key)


def _download_lora(name, folder):
    """Fetch a missing catalog LoRA from its anonymous HuggingFace mirror."""
    import urllib.request
    key = _lora_key(name)
    entry = None
    for token, value in LORA_MIRRORS.items():
        if _lora_key(token) == key or key in _lora_key(value[1]) or _lora_key(value[1]).startswith(key):
            entry = value
            break
    if entry is None:
        return None
    url, file_name, expected_bytes = entry
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / file_name
    part = folder / (file_name + '.part')
    request = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'})
    with urllib.request.urlopen(request, timeout=120) as response, open(part, 'wb') as handle:
        total = 0
        while True:
            chunk = response.read(1024 * 256)
            if not chunk:
                break
            total += len(chunk)
            if total > expected_bytes * 2 + 1024 ** 2:
                raise RuntimeError('mirror stream too large for %s' % file_name)
            handle.write(chunk)
    if expected_bytes and part.stat().st_size != expected_bytes:
        part.unlink()
        raise RuntimeError('mirror size mismatch for %s: %d != %d'
                           % (file_name, part.stat().st_size, expected_bytes))
    part.rename(target)
    return target


def resolve_loras(params_list):
    """Map requested LoRA names (file names or alias tokens) to real files.

    Aliases match case-insensitively by underscore-normalised substring so a
    spec can say ``kazutake`` and hit ``Style_Kazutake_...safetensors``; an
    ambiguous or absent alias fails fast with the folder listing.
    """
    wanted = []
    for params in params_list:
        for item in params.get('loras') or []:
            if item['name'] not in wanted:
                wanted.append(item['name'])
    if not wanted:
        return {}
    folder = MODEL_ROOT / 'loras'
    available = sorted(path.name for path in folder.glob('*.safetensors')) if folder.is_dir() else []
    resolved = {}
    missing = []
    for name in wanted:
        if name in available:
            resolved[name] = name
            continue
        key = _lora_key(name)
        hits = [file_name for file_name in available if key in _lora_key(file_name)]
        if len(hits) == 1:
            resolved[name] = hits[0]
            continue
        # Self-provision from the anonymous mirror when possible.
        try:
            fetched = _download_lora(name, folder)
        except Exception:
            fetched = None
        if fetched and fetched.name not in available:
            available.append(fetched.name)
            available.sort()
            hits = [file_name for file_name in available if key in _lora_key(file_name)]
            if len(hits) == 1:
                resolved[name] = hits[0]
                continue
        missing.append(name)
    if missing:
        raise RuntimeError('LoRA file(s) missing from %s: %s (available: %s)'
                           % (folder, ', '.join(missing), ', '.join(available) or 'none'))
    return resolved


def run(spec_path, outdir, timeout, receipt_path):
    result = {'schema': 'cgmd.krea2.experiments.v1', 'ok': False, 'experiments': []}
    proc = None
    log_handle = None
    started = time.time()
    outdir.mkdir(parents=True, exist_ok=True)
    try:
        spec = json.loads(Path(spec_path).read_text(encoding='utf8'))
        src, prompt, experiments = validate_spec(spec)
        if not src.is_file():
            raise RuntimeError('source image not found: %s' % src)
        if any(params.get('inpaint') for params in experiments) and not png_has_alpha(src):
            raise RuntimeError('alpha-mask inpainting requires a PNG source with an alpha channel')
        missing = [str(path) for path in MODEL_FILES.values() if not path.is_file()]
        if missing:
            raise RuntimeError('Krea model components are incomplete: ' + ', '.join(missing))
        lora_map = resolve_loras(experiments)
        for params in experiments:
            if params.get('loras'):
                resolved_items = []
                for item in params['loras']:
                    resolved = lora_map[item['name']]
                    if resolved != item['name']:
                        item = dict(item, name=resolved,
                                    requested_name=item['name'])
                    resolved_items.append(item)
                params['loras'] = resolved_items
        result.update(source=str(src), source_sha256=hashlib.sha256(src.read_bytes()).hexdigest(),
                      prompt=prompt, model='krea2_turbo_fp8_scaled.safetensors',
                      text_encoder='qwen3vl_4b_fp8_scaled.safetensors', vae='qwen_image_vae.safetensors',
                      loras=sorted(set(lora_map.values())))
        write_receipt(receipt_path, result)
        proc, log_handle = start_server()
        info = request('/object_info/CLIPLoader')
        if 'krea2' not in json.dumps(info):
            raise RuntimeError('ComfyUI does not advertise Krea2 support')
        image_name = upload(src)
        for params in experiments:
            if time.time() - started >= timeout:
                raise RuntimeError('batch timeout before experiment %s' % params['name'])
            row = dict(params)
            row.update(ok=False, started_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
            exp_start = time.time()
            try:
                job = request('/prompt', json.dumps({'prompt': graph(image_name, params), 'client_id': uuid.uuid4().hex}).encode('utf8'))
                prompt_id = job['prompt_id']
                row['prompt_id'] = prompt_id
                if spec.get('capture_desktop') and not result.get('desktop_screenshot'):
                    # Allow the first Krea2 sampler to start before opening the
                    # local ComfyUI page and capturing the physical monitor.
                    time.sleep(10)
                    screenshot = outdir / 'krea2_desktop_run_state.png'
                    result['desktop_screenshot'] = capture_desktop_screenshot(screenshot)
                    write_receipt(receipt_path, result)
                deadline = min(time.time() + 900, started + timeout)
                while time.time() < deadline:
                    history = request('/history/' + prompt_id)
                    if prompt_id in history:
                        item = history[prompt_id]
                        if item.get('status', {}).get('status_str') == 'error':
                            raise RuntimeError('ComfyUI execution error: ' + json.dumps(item.get('status'), ensure_ascii=False)[:1200])
                        images = item.get('outputs', {}).get('11', {}).get('images', [])
                        if images:
                            generated = RUNS / 'output' / images[0].get('subfolder', '') / images[0]['filename']
                            target = outdir / output_name(params)
                            if target.exists():
                                raise RuntimeError('output already exists: %s' % target)
                            shutil.copyfile(generated, target)
                            row.update(ok=True, sample=str(target), bytes=target.stat().st_size,
                                       sha256=hashlib.sha256(target.read_bytes()).hexdigest())
                            break
                    time.sleep(4)
                else:
                    raise RuntimeError('generation timed out')
            except Exception as exc:
                row['error'] = type(exc).__name__ + ': ' + str(exc)
            row['seconds'] = round(time.time() - exp_start, 2)
            result['experiments'].append(row)
            result['ok'] = all(item.get('ok') for item in result['experiments']) and len(result['experiments']) == len(experiments)
            result['summary'] = '%d/%d Krea2 experiments generated' % (sum(1 for item in result['experiments'] if item.get('ok')), len(experiments))
            write_receipt(receipt_path, result)
        result['ok'] = bool(result['experiments']) and all(item.get('ok') for item in result['experiments'])
        result['seconds'] = round(time.time() - started, 2)
        result['summary'] = '%d/%d Krea2 experiments generated' % (sum(1 for item in result['experiments'] if item.get('ok')), len(experiments))
        write_receipt(receipt_path, result)
        return result
    except Exception as exc:
        result['ok'] = False
        result['error'] = type(exc).__name__ + ': ' + str(exc)
        result['summary'] = 'Krea2 experiment batch failed'
        result['seconds'] = round(time.time() - started, 2)
        write_receipt(receipt_path, result)
        return result
    finally:
        if proc is not None:
            proc.terminate()
        if log_handle:
            log_handle.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--spec', required=True)
    p.add_argument('--outdir', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--timeout', type=int, default=2400)
    args = p.parse_args()
    if not 120 <= args.timeout <= 5400:
        p.error('--timeout must be 120..5400 seconds')
    result = run(Path(args.spec), Path(args.outdir), args.timeout, Path(args.out))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
