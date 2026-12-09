#!/usr/bin/env python3
"""Bounded acquisition of the tutorial's Krea 2 LoRA chain from Civitai.

The Douyin deployment tutorial (note 7702027727570855346) chains four LoRAs on
Krea 2 Turbo: anime in real, NIJISIS, kazutake and masterpiece.  This script
resolves each pinned Civitai version through the public API, downloads it
resumably into the shared loras folder and verifies size + SHA-256 against the
publisher metadata.  It never touches ComfyUI, torch or the base weights.

Catalog entries pin model+version ids so a later upstream edit cannot silently
change what gets installed; trainedWords from the API land in the receipt so the
caller can put the exact trigger words into experiment prompts.
"""
import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import deploy_comfy as comfy

LORAS_ROOT = Path('F:/cgmd/models/ComfyUI/models/loras')
API = 'https://civitai.com/api/v1/models/'

# Pinned from the tutorial description (bilibili BV1mMxY6TEnH) and the Civitai
# pages, 2026-12-09.  Trigger hints are only fallbacks; the receipt records the
# authoritative trainedWords.
CATALOG = [
    {
        'id': 'anime_in_real',
        'civitai_model': 1979448,
        'civitai_version': 3341474,
        'trigger_hint': 'Kani2reR',
        'note': 'anime character in realistic background (solo, DoF, blurry bg)',
        # Anonymous HuggingFace copy; LFS oid == the Civitai card SHA256.
        'mirrors': ['https://huggingface.co/Bakanayatsu/noobai-loras/resolve/main/'
                    'Krea_2_in_real_krea2_3320272_epoch_20.safetensors'],
    },
    {
        'id': 'nijisis',
        'civitai_model': 2863875,
        'civitai_version': 3375347,
        'trigger_hint': 'NijiSIS',
        'note': 'NijiJourney V7 style, strength 1.0',
    },
    {
        'id': 'kazutake',
        'civitai_model': 2210902,
        'civitai_version': 3145974,
        'trigger_hint': '4x0style',
        'note': 'style kazutake / hazano / newbie / anima; trainedWords is "4x0style" per the API',
        'mirrors': ['https://huggingface.co/k2loras/krea2-lora-archive/resolve/main/'
                    '2026-07-19/Krea-2/2210902_Style---Kazutake-Hazano--Newbie---Anima---Krea2/'
                    '3145974/kazutake-hazano_k2_v1.safetensors'],
    },
    {
        'id': 'masterpiece',
        'civitai_model': 929497,
        'civitai_version': 3077110,
        'trigger_hint': 'masterpiece very aesthetic',
        'note': 'aesthetic quality modifiers v5.1; recommended strength 1.5 on Turbo',
        # Anonymous mirror inside the k2loras daily crawl; LFS oid == card SHA256.
        'mirrors': ['https://huggingface.co/k2loras/krea2-lora-archive/resolve/main/'
                    '2026-06-28/Krea-2/929497_Aesthetic-Quality-Modifiers---Masterpiece/'
                    '3077110/krea2-masterpieces-v51.safetensors'],
    },
]


def fetch_json(url, timeout=30):
    req = urllib.request.Request(url, headers={'User-Agent': 'cgmd-krea2-loras/1.0'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def version_info(model_id, version_id):
    """Publisher metadata for one pinned version: name, bytes, sha256, url."""
    payload = fetch_json(API + str(model_id))
    for version in payload.get('modelVersions') or []:
        if version.get('id') != version_id:
            continue
        files = version.get('files') or []
        primary = next((item for item in files if item.get('primary')), files[0] if files else None)
        if not primary:
            raise RuntimeError('version %d has no files' % version_id)
        hashes = primary.get('hashes') or {}
        return {
            'version_name': version.get('name'),
            'trained_words': version.get('trainedWords') or [],
            'base_model': version.get('baseModel'),
            'file_name': primary.get('name'),
            'bytes': int(float(primary.get('sizeKB') or 0) * 1024),
            'sha256': (hashes.get('SHA256') or '').upper(),
            'download_url': primary.get('downloadUrl') or ('https://civitai.com/api/download/models/%d' % version_id),
        }
    raise RuntimeError('version %d not found on model %d' % (version_id, model_id))


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest().upper()


def download(url, target, deadline):
    """Resumable fetch through deploy_comfy.ensure_file with hash verification."""
    return comfy.ensure_file(url, target, deadline=deadline)


def run(action, budget):
    started = time.time()
    receipt = {
        'schema': 'cgmd.krea2.loras.v1',
        'action': action,
        'loras_root': str(LORAS_ROOT),
        'items': [],
        'ok': False,
    }
    deadline = started + max(60, budget - 30)
    try:
        LORAS_ROOT.mkdir(parents=True, exist_ok=True)
        errors = []
        for entry in CATALOG:
            row = {'id': entry['id'], 'trigger_hint': entry['trigger_hint'],
                   'civitai_model': entry['civitai_model'], 'civitai_version': entry['civitai_version']}
            receipt['items'].append(row)
            try:
                info = version_info(entry['civitai_model'], entry['civitai_version'])
                row.update({
                    'file_name': info['file_name'],
                    'version_name': info['version_name'],
                    'trained_words': info['trained_words'],
                    'base_model': info['base_model'],
                    'expected_bytes': info['bytes'],
                    'expected_sha256': info['sha256'],
                })
                target = LORAS_ROOT / info['file_name']
                row['path'] = str(target)
                if target.is_file() and info['bytes'] and target.stat().st_size == info['bytes']:
                    if not info['sha256'] or sha256_file(target) == info['sha256']:
                        row.update(status='present', verified=bool(info['sha256']))
                        continue
                if action != 'download':
                    row.update(status='missing')
                    continue
                if time.time() >= deadline:
                    raise RuntimeError('budget exhausted before download')
                # Civitai downloads 401 without a login token; anonymous
                # HuggingFace mirrors are tried first, Civitai stays fallback.
                urls = list(entry.get('mirrors') or [])
                urls.append(info['download_url'])
                result = {'ok': False, 'errors': []}
                attempts = []
                for url in urls:
                    result = download(url, target, deadline)
                    attempts.append({'url': url, 'ok': bool(result.get('ok')),
                                     'error': (result.get('errors') or [None])[0]})
                    if result.get('ok'):
                        break
                row['download'] = dict(result, attempts=attempts)
                if not result.get('ok'):
                    raise RuntimeError('download failed: %s' % result.get('error', 'unknown'))
                size = target.stat().st_size
                row['bytes'] = size
                if info['bytes'] and size != info['bytes']:
                    raise RuntimeError('size mismatch: %d != %d' % (size, info['bytes']))
                if info['sha256']:
                    digest = sha256_file(target)
                    row['sha256'] = digest
                    if digest != info['sha256']:
                        raise RuntimeError('sha256 mismatch: %s != %s' % (digest, info['sha256']))
                    row['verified'] = True
                row['status'] = 'downloaded'
            except Exception as exc:
                row['status'] = 'error'
                row['error'] = '%s: %s' % (type(exc).__name__, exc)
                errors.append(entry['id'])
        done = sum(1 for item in receipt['items'] if item.get('status') in ('present', 'downloaded'))
        receipt['ok'] = (action == 'survey' and not errors) or (action == 'download' and not errors)
        if action == 'survey':
            receipt['ok'] = all(item.get('status') in ('present', 'missing') for item in receipt['items'])
        receipt['summary'] = ('%s: %d/%d ready (%s)'
                              % (action, done, len(CATALOG),
                                 ', '.join(item.get('status', '?') for item in receipt['items'])))
    except Exception as exc:
        receipt['error'] = '%s: %s' % (type(exc).__name__, exc)
        receipt['summary'] = 'krea2 loras %s: failed' % action
    receipt['seconds'] = round(time.time() - started, 2)
    return receipt


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--action', choices=['survey', 'download'], required=True)
    p.add_argument('--budget', type=int, default=1800)
    p.add_argument('--out', required=True)
    a = p.parse_args()
    receipt = run(a.action, a.budget)
    Path(a.out).write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return 0 if receipt['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
