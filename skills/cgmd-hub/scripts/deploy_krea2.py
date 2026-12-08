#!/usr/bin/env python3
"""Bounded Krea 2 Turbo inventory and resumable official weight acquisition.

Never changes the existing ComfyUI, torch or CUDA installation. Weights are
stored once in the shared model root; each must match the server's byte size.
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import deploy_comfy as comfy
import deploy_models as models

ROOT = Path('F:/cgmd/models/ComfyUI/models')
FILES = {
    'diffusion_models': 'krea2_turbo_fp8_scaled.safetensors',
    'text_encoders': 'qwen3vl_4b_fp8_scaled.safetensors',
    'vae': 'qwen_image_vae.safetensors',
}
BASE = 'https://huggingface.co/Comfy-Org/Krea-2/resolve/main/'


def run(action, budget):
    r = {'schema': 'cgmd.krea2.v1', 'action': action, 'files': [], 'ok': False}
    try:
        gpu = subprocess.run(['nvidia-smi', '--query-gpu=name,memory.total,memory.free,driver_version',
                              '--format=csv,noheader'], capture_output=True, text=True, timeout=20)
        r['gpu'] = gpu.stdout.strip()
        repo = Path('F:/apps/ComfyUI/repo')
        version = subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'],
                                 capture_output=True, text=True, timeout=20)
        r['comfy_commit'] = version.stdout.strip()
        r['free_bytes'] = shutil.disk_usage(str(ROOT if ROOT.exists() else Path('F:/'))).free
        r['torch'] = comfy.torch_report()
        deadline = time.time() + max(60, budget - 90)
        for folder, filename in FILES.items():
            path = ROOT / folder / filename
            url = BASE + folder + '/' + filename
            probe = models.probe(url, timeout=20)
            record = {'path': str(path), 'probe': probe, 'existing_bytes': path.stat().st_size if path.exists() else 0}
            r['files'].append(record)
            if action == 'weights':
                size = probe.get('length')
                if not size or probe.get('status') != 200:
                    record['error'] = 'publisher size or access unavailable; not downloading'
                    continue
                if path.exists() and path.stat().st_size != size:
                    record['error'] = 'existing file has different size; left untouched'
                    continue
                record['download'] = comfy.ensure_file(url, path, deadline=deadline)
        r['ok'] = (action == 'survey' or all(item.get('download', {}).get('ok') for item in r['files']))
        r['summary'] = ('Krea 2 ' + action + ': ' + ('ok' if r['ok'] else 'incomplete'))
    except Exception as exc:
        r['error'] = type(exc).__name__ + ': ' + str(exc)
        r['summary'] = 'Krea 2 ' + action + ': failed'
    return r


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--action', choices=['survey', 'weights'], required=True)
    p.add_argument('--budget', type=int, default=1800)
    p.add_argument('--out', required=True)
    a = p.parse_args()
    result = run(a.action, a.budget)
    Path(a.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if result['ok'] else 1

if __name__ == '__main__':
    sys.exit(main())
