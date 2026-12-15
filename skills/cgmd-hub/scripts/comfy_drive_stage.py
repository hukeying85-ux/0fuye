#!/usr/bin/env python3
"""Stage a verified Comfy artifact into the workstation's Google Drive mount.

This is a local copy, not a claim that the cloud sync completed.  The caller
must verify the resulting file through Google Drive before calling it uploaded.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, Optional

DRIVE_ROOT = Path('I:/我的云端硬盘')
DRIVE_DELIVERY = 'CGMD_交付'
RUN_ROOT = Path('F:/cgmd/runs')
KREA_ROOTS = (Path('C:/cgmd/0fuye/results/cgmd/krea2'), Path('C:/cgmd/0fuye/media/krea2'))
SUFFIXES = ('.mp4', '.png', '.jpg', '.jpeg', '.webp')


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def resolve_source(value, run_root: Optional[Path] = None, krea_roots=KREA_ROOTS) -> Path:
    text = str(value)
    if not text.startswith('latest:'):
        return Path(value).resolve()
    selector = text[7:]
    if selector in ('west_wan4k', 'west_wan_native'):
        runs = (run_root or RUN_ROOT).resolve()
        candidates = []
        for receipt in runs.glob('comfy-*/comfy-receipt.json'):
            try:
                data = json.loads(receipt.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if (data.get('schema') != 'cgmd.comfy.wan22.v1' or not data.get('ok') or
                    'west_new' not in str(data.get('source_image', ''))):
                continue
            field = 'delivery4k_path' if selector == 'west_wan4k' else 'native_path'
            if selector == 'west_wan4k' and not data.get('delivery4k_ok'):
                continue
            path = Path(data.get(field) or '')
            if path.is_file():
                candidates.append(path)
        if candidates:
            candidates.sort(key=lambda item: item.stat().st_mtime, reverse=True)
            return candidates[0].resolve()
        raise ValueError('no completed West Trail Wan output found for %s' % selector)
    if selector == 'west_krea08':
        candidates = []
        for root in krea_roots:
            candidates.extend(root.glob('*/samples/krea2_west_new08*.png'))
            candidates.extend(root.glob('*/krea2_west_new08*.png'))
        candidates = [item for item in candidates if item.is_file()]
        if candidates:
            candidates.sort(key=lambda item: ('native4k' in item.name.lower(), item.stat().st_mtime), reverse=True)
            return candidates[0].resolve()
        raise ValueError('no new West Trail ref08 Krea image found')
    raise ValueError('invalid latest Drive selector')


def stage(source, filename: str = '', expected_sha256: str = '', expected_bytes: int = 0,
          drive_root: Optional[Path] = None, run_root: Optional[Path] = None,
          krea_roots=KREA_ROOTS) -> Dict[str, Any]:
    selector = str(source) if str(source).startswith('latest:') else ''
    source = resolve_source(source, run_root=run_root, krea_roots=krea_roots)
    runs = (run_root or RUN_ROOT).resolve()
    allowed = (runs,) + tuple(root.resolve() for root in krea_roots)
    if os.name == 'nt' and not any(root in source.parents for root in allowed):
        raise ValueError('source must stay under F:/cgmd/runs or the Krea2 output roots')
    if source.suffix.lower() not in SUFFIXES or not source.is_file():
        raise ValueError('source is missing or not an allowed media file')
    size = source.stat().st_size
    if not 1 <= size <= 200_000_000:
        raise ValueError('source must be between 1 byte and 200 MB')
    digest = sha256(source)
    if expected_bytes and size != expected_bytes:
        raise ValueError('source size mismatch: %d != %d' % (size, expected_bytes))
    if expected_sha256 and digest != expected_sha256.lower():
        raise ValueError('source SHA-256 mismatch: %s != %s' % (digest, expected_sha256.lower()))
    name = filename or source.name
    if (not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', name) or name in ('.', '..') or
            Path(name).suffix.lower() not in SUFFIXES):
        raise ValueError('invalid delivery filename')
    root = (drive_root or DRIVE_ROOT).resolve()
    if not root.is_dir():
        raise ValueError('Google Drive mount is unavailable: %s' % root)
    folder = root / DRIVE_DELIVERY
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    existed = target.exists()
    if existed:
        if target.stat().st_size != size or sha256(target) != digest:
            raise ValueError('destination exists with different bytes: %s' % target)
        state = 'already_present'
    else:
        temp = folder / (name + '.part')
        if temp.exists():
            temp.unlink()
        shutil.copyfile(source, temp)
        if temp.stat().st_size != size or sha256(temp) != digest:
            temp.unlink()
            raise ValueError('copy verification failed')
        temp.replace(target)
        state = 'staged'
    return {'schema': 'cgmd.comfy.drive_stage.v1', 'action': 'drive_stage', 'ok': True,
            'source': str(source), 'target': str(target), 'bytes': size, 'sha256': digest,
            'selector': selector, 'state': state, 'cloud_verified': False,
            'summary': 'Drive sync stage %s: %s (%d bytes); cloud verification still required' % (
                state, name, size)}
