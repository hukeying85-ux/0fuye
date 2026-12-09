#!/usr/bin/env python3
"""Run a single local Krea 2 img2img sample against a supplied reference.

This starts a separate loopback-only ComfyUI on port 8197. It never modifies
existing installation, torch or models. A successful receipt requires an
actual generated PNG, not just a listening socket.
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

PORT = 8197
BASE = 'http://127.0.0.1:%d' % PORT
MODEL_ROOT = Path('F:/cgmd/models/ComfyUI/models')
REPO = Path('F:/apps/ComfyUI/repo')
RUNS = Path('F:/cgmd/runs/krea2')
SOURCE = Path('C:/cgmd/0fuye/results/cgmd/douyin')
PROMPT = ("Anime illustration of Hu Tao in a snowy street at night, holding a warm drink beside a lit vending machine. "
          "Preserve the original character, face, hat, coat, pose, composition, lighting and colors.")


def request(path, data=None, content_type='application/json', timeout=30):
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={'Content-Type': content_type},
                                 method='POST' if data is not None else 'GET')
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf8'))


def graph(image_name, seed, width, height, denoise, prompt, steps=8, sampler="euler", shift=None):
    nodes = {
        '1': {'class_type': 'UNETLoader', 'inputs': {'unet_name': 'krea2_turbo_fp8_scaled.safetensors', 'weight_dtype': 'default'}},
        '2': {'class_type': 'CLIPLoader', 'inputs': {'clip_name': 'qwen3vl_4b_fp8_scaled.safetensors', 'type': 'krea2', 'device': 'default'}},
        '3': {'class_type': 'VAELoader', 'inputs': {'vae_name': 'qwen_image_vae.safetensors'}},
        '4': {'class_type': 'LoadImage', 'inputs': {'image': image_name}},
        '5': {'class_type': 'ImageScale', 'inputs': {'image': ['4', 0], 'upscale_method': 'lanczos', 'width': width, 'height': height, 'crop': 'disabled'}},
        '6': {'class_type': 'VAEEncode', 'inputs': {'pixels': ['5', 0], 'vae': ['3', 0]}},
        '7': {'class_type': 'CLIPTextEncode', 'inputs': {'clip': ['2', 0], 'text': prompt}},
        '8': {'class_type': 'ConditioningZeroOut', 'inputs': {'conditioning': ['7', 0]}},
        '9': {'class_type': 'KSampler', 'inputs': {'model': ['1', 0], 'positive': ['7', 0], 'negative': ['8', 0],
              'latent_image': ['6', 0], 'seed': seed, 'steps': steps, 'cfg': 1.0, 'sampler_name': sampler, 'scheduler': 'simple', 'denoise': denoise}},
        '10': {'class_type': 'VAEDecode', 'inputs': {'samples': ['9', 0], 'vae': ['3', 0]}},
        '11': {'class_type': 'SaveImage', 'inputs': {'images': ['10', 0], 'filename_prefix': 'krea2_hutao_sample'}},
    }
    if shift is not None:
        nodes['12'] = {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['1', 0], 'shift': shift}}
        nodes['9']['inputs']['model'] = ['12', 0]
    return nodes


def upload(path):
    boundary = 'cgmd' + uuid.uuid4().hex
    body = (('--' + boundary + '\r\nContent-Disposition: form-data; name="image"; filename="krea2_source.jpg"\r\nContent-Type: image/jpeg\r\n\r\n').encode('ascii') + path.read_bytes() +
            ('\r\n--' + boundary + '\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n--' + boundary + '--\r\n').encode('ascii'))
    return request('/upload/image', body, 'multipart/form-data; boundary=' + boundary)['name']


def run(outdir, timeout, src, width, height, denoise, seed, prompt, steps, sampler, shift):
    result = {'schema': 'cgmd.krea2.sample.v1', 'ok': False, 'steps': steps, 'sampler': sampler, 'scheduler': 'simple', 'aura_shift_override': shift, 'cfg': 1.0,
              'denoise': denoise, 'seed': seed, 'native_size': [width, height], 'prompt': prompt}
    proc = None
    log_handle = None
    outdir.mkdir(parents=True, exist_ok=True)
    try:
        files = [MODEL_ROOT / 'diffusion_models/krea2_turbo_fp8_scaled.safetensors',
                 MODEL_ROOT / 'text_encoders/qwen3vl_4b_fp8_scaled.safetensors',
                 MODEL_ROOT / 'vae/qwen_image_vae.safetensors']
        if not all(p.is_file() for p in files):
            raise RuntimeError('Krea model components are incomplete; no sample generated')
        if not src.is_file():
            raise RuntimeError('source image not found')
        result['source'] = str(src)
        RUNS.mkdir(parents=True, exist_ok=True)
        outdir.mkdir(parents=True, exist_ok=True)
        config = RUNS / 'extra_model_paths.yaml'
        config.write_text('cgmd_krea2:\n    base_path: F:/cgmd/models/ComfyUI/models\n    diffusion_models: diffusion_models\n    text_encoders: text_encoders\n    vae: vae\n', encoding='utf8')
        import socket
        with socket.socket() as sock:
            sock.settimeout(2)
            if sock.connect_ex(('127.0.0.1', PORT)) == 0:
                raise RuntimeError('port 8197 already in use; stop the other service before running')
        if not proc:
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
                    raise RuntimeError('ComfyUI exited during startup; inspect F:/cgmd/runs/krea2/server.log')
                try:
                    request('/system_stats', timeout=3)
                    break
                except (OSError, ValueError):
                    time.sleep(3)
            else:
                raise RuntimeError('ComfyUI did not start within 180 seconds')
        info = request('/object_info/CLIPLoader')
        if 'krea2' not in json.dumps(info):
            raise RuntimeError('ComfyUI does not advertise Krea2 support')
        image_name = upload(src)
        job = request('/prompt', json.dumps({'prompt': graph(image_name, seed, width, height, denoise, prompt, steps, sampler, shift), 'client_id': uuid.uuid4().hex}).encode('utf8'))
        prompt_id = job['prompt_id']
        result['prompt_id'] = prompt_id
        end = time.time() + timeout
        while time.time() < end:
            history = request('/history/' + prompt_id)
            if prompt_id in history:
                item = history[prompt_id]
                if item.get('status', {}).get('status_str') == 'error':
                    raise RuntimeError('ComfyUI execution error: ' + json.dumps(item.get('status'), ensure_ascii=False)[:1200])
                images = item.get('outputs', {}).get('11', {}).get('images', [])
                if images:
                    source = RUNS / 'output' / images[0].get('subfolder', '') / images[0]['filename']
                    target = outdir / ('krea2_seed%d_%dx%d_denoise%s.png' % (seed, width, height, str(denoise).replace('.', '_')))
                    if target.exists():
                        raise RuntimeError('output already exists; use a new outdir or seed')
                    shutil.copyfile(source, target)
                    result.update(ok=True, sample=str(target), summary='one Krea2 native sample generated')
                    return result
            time.sleep(4)
        raise RuntimeError('generation timed out; inspect server log and prompt history')
    except Exception as exc:
        result['error'] = type(exc).__name__ + ': ' + str(exc)
        result['summary'] = 'Krea2 sample failed'
        return result
    finally:
        if proc is not None:
            proc.terminate()
        if log_handle:
            log_handle.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--outdir', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--timeout', type=int, default=1800)
    p.add_argument('--source', required=True, help='Path to a local JPEG reference')
    p.add_argument('--width', type=int, default=1760)
    p.add_argument('--height', type=int, default=992)
    p.add_argument('--denoise', type=float, default=0.15)
    p.add_argument('--seed', type=int, default=77094284)
    p.add_argument('--prompt', default=PROMPT)
    p.add_argument('--steps', type=int, default=8)
    p.add_argument('--sampler', choices=['euler', 'res_multistep'], default='euler')
    p.add_argument('--aura-shift', type=float, default=None, help='Experimental model sampling override; omitted keeps the model default')
    args = p.parse_args()
    if not (0 < args.denoise <= 1 and 256 <= args.width <= 2048 and 256 <= args.height <= 2048 and args.width % 16 == 0 and args.height % 16 == 0 and 0 <= args.seed < 2**64 and 1 <= args.steps <= 30 and (args.aura_shift is None or 0 < args.aura_shift <= 10)):
        p.error('invalid denoise, dimensions, seed, steps, or aura shift')
    r = run(Path(args.outdir), args.timeout, Path(args.source), args.width, args.height, args.denoise, args.seed, args.prompt, args.steps, args.sampler, args.aura_shift)
    receipt_path = Path(args.out)
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding='utf8')
    return 0 if r['ok'] else 1

if __name__ == '__main__':
    sys.exit(main())
