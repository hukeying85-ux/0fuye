#!/usr/bin/env python3
"""Package the ten Krea 2 1:1 reproductions of the Yier Bubu round-13 panels.

The desktop mailbox writes each generated PNG under ``media/krea2/<stamp>/`` and
its receipt under ``results/cgmd/krea2/<stamp>/receipt.json``.  This script
collects the ten low-denoise outputs, verifies them against the receipts and
the agent clean-recreation references, and builds a small delivery folder with
renamed PNGs, a source-vs-output contact sheet and a manifest.

It is deliberately stdlib-only; the contact sheet uses ImageMagick's ``montage``
when available and is skipped (with a note in the manifest) otherwise.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
REF_ROOT = ROOT / 'media/refs/yierbubu/round13_agent'
SPEC_ROOT = ROOT / 'results/cgmd/krea2/specs'
MEDIA_ROOT = ROOT / 'media/krea2'
RESULT_ROOT = ROOT / 'results/cgmd/krea2'
OUT_ROOT = MEDIA_ROOT / 'yierbubu13_1to1_delivery'
NAME_RE = re.compile(r'^krea2_agent_ref(1[23]\d)_seed\d+_\d+x\d+_denoise0_15_steps10_res_multistep\.png$')


def png_size(path: Path):
    with path.open('rb') as handle:
        head = handle.read(24)
    if head[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('not a PNG: %s' % path)
    return struct.unpack('>II', head[16:24])


def sha256(path: Path):
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def discover():
    rows = []
    for path in sorted(MEDIA_ROOT.glob('*/krea2_agent_ref*_denoise0_15_*.png')):
        match = NAME_RE.match(path.name)
        if not match:
            continue
        number = int(match.group(1))
        stamp = path.parent.name
        source = REF_ROOT / ('ref%d.png' % number)
        spec = SPEC_ROOT / ('yierbubu13_agent_ref%d.json' % number)
        receipt = RESULT_ROOT / stamp / 'receipt.json'
        if not (source.is_file() and spec.is_file() and receipt.is_file()):
            continue
        doc = json.loads(receipt.read_text(encoding='utf-8'))
        experiments = doc.get('experiments') or []
        if not doc.get('ok') or len(experiments) != 1 or not experiments[0].get('ok'):
            continue
        exp = experiments[0]
        if exp.get('name') != 'agent_ref%d' % number:
            continue
        if exp.get('sha256') != sha256(path) or doc.get('source_sha256') != sha256(source):
            raise ValueError('receipt hash mismatch for ref%d' % number)
        if exp.get('bytes') != path.stat().st_size or png_size(path) != png_size(source):
            raise ValueError('size mismatch for ref%d' % number)
        rows.append({
            'number': number,
            'stamp': stamp,
            'generated': path,
            'source': source,
            'spec': spec,
            'receipt': receipt,
            'receipt_doc': doc,
            'experiment': exp,
        })
    rows.sort(key=lambda item: item['number'])
    return rows


def write_manifest(rows, out_dir: Path):
    records = []
    for row in rows:
        number = row['number']
        generated = row['generated']
        source = row['source']
        target = out_dir / ('ref%d_1to1.png' % number)
        shutil.copyfile(generated, target)
        spec = json.loads(row['spec'].read_text(encoding='utf-8'))
        records.append({
            'number': number,
            'file': target.relative_to(ROOT).as_posix(),
            'width': png_size(target)[0],
            'height': png_size(target)[1],
            'bytes': target.stat().st_size,
            'sha256': sha256(target),
            'source_reference': source.relative_to(ROOT).as_posix(),
            'source_sha256': sha256(source),
            'krea2_spec': row['spec'].relative_to(ROOT).as_posix(),
            'desktop_receipt': row['receipt'].relative_to(ROOT).as_posix(),
            'stamp': row['stamp'],
            'seed': row['experiment']['seed'],
            'denoise': row['experiment']['denoise'],
            'steps': row['experiment']['steps'],
            'sampler': row['experiment']['sampler'],
            'scheduler': row['experiment']['scheduler'],
            'cfg': row['experiment']['cfg'],
            'shift': row['experiment'].get('shift'),
            'prompt': spec.get('prompt', ''),
            'dialogue': (spec.get('notes_zh') or {}).get('dialogue', ''),
            'seconds': row['experiment'].get('seconds'),
        })
    manifest = {
        'schema': 'cgmd.krea2.yierbubu13.1to1.v1',
        'ok': len(records) == 10,
        'count': len(records),
        'model': 'krea2_turbo_fp8_scaled.safetensors',
        'text_encoder': 'qwen3vl_4b_fp8_scaled.safetensors',
        'vae': 'qwen_image_vae.safetensors',
        'reference': 'agent-generated clean recreation of round-13 originals',
        'native_resolution': True,
        'upscale': 'none',
        'records': records,
    }
    (out_dir / 'manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return manifest


def write_readme(manifest, out_dir: Path):
    lines = [
        '# 一二布布第13轮 · Krea2 一比一复刻 10 张交付',
        '',
        '本目录由台式机 `DESKTOP-IEUDGS5` 的本地 Krea 2 Turbo 生成，'
        '参考图为 `media/refs/yierbubu/round13_agent/ref121.png` … `ref130.png`'
        '（同构图、同角色、同对白的清晰复刻）。',
        '',
        '## 参数',
        '',
        '- denoise **0.15**，steps **10**，`res_multistep` / `simple`，CFG **1.0**，shift **3.1**',
        '- 模型：`krea2_turbo_fp8_scaled.safetensors` + `qwen3vl_4b_fp8_scaled.safetensors` + `qwen_image_vae.safetensors`',
        '- 生成尺寸与参考图一致，**原生分辨率，无放大**：121/122/127 为 768×1376，其余为 848×1264',
        '- 提示词只要求精确复刻、保持构图/角色/道具/中文对白，轻微清晰化，不重新描述角色',
        '',
        '## 验收',
        '',
        '- 10/10 张生成成功，回执哈希已核对；这不代表像素完全一致，文字及细节仍需人工逐图验收。逐图信息见 `manifest.json`',
        '- 原始生成图与回执保留在 `media/krea2/<stamp>/`、`results/cgmd/krea2/<stamp>/`',
        '- `contact_sheet.jpg` 为「参考图 | Krea2 一比一」缩略对照；`compare/` 内有逐图对照',
        '',
        '| 图 | 尺寸 | 字节 | SHA-256 | 秒 |',
        '|---|---:|---:|---|---:|',
    ]
    for record in manifest['records']:
        lines.append('| ref%d | %d×%d | %d | `%s` | %.2f |' % (
            record['number'], record['width'], record['height'], record['bytes'],
            record['sha256'], record['seconds'] or 0))
    lines += ['', '## 文件', '']
    for record in manifest['records']:
        lines.append('- `%s`' % record['file'])
    lines.append('')
    (out_dir / 'README_zh.md').write_text('\n'.join(lines), encoding='utf-8')


def build_contact_sheet(rows, out_dir: Path):
    montage = shutil.which('montage')
    if not montage:
        return {'ok': False, 'reason': 'ImageMagick montage not available'}
    compare = out_dir / 'compare'
    compare.mkdir(parents=True, exist_ok=True)
    for row in rows:
        number = row['number']
        target = compare / ('ref%d.jpg' % number)
        # ImageMagick on the sandbox has no usable font, so the sheet is
        # unlabelled: README explains that each pair is source | Krea2 output.
        cmd = [montage, str(row['source']), str(row['generated']),
               '-tile', '2x1', '-geometry', '320x520+8+8',
               '-background', 'white', str(target)]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    sheet = out_dir / 'contact_sheet.jpg'
    cmd = [montage] + [str(compare / ('ref%d.jpg' % row['number'])) for row in rows] + [
        '-tile', '2x5', '-geometry', '+6+6', '-background', 'white', str(sheet)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    return {'ok': True, 'contact_sheet': sheet.relative_to(ROOT).as_posix(),
            'compare_dir': compare.relative_to(ROOT).as_posix()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', default=str(OUT_ROOT))
    args = parser.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = discover()
    if [row['number'] for row in rows] != list(range(121, 131)):
        print('expected one verified Krea2 image for each ref121–ref130, found %d' % len(rows),
              file=sys.stderr)
        return 1
    manifest = write_manifest(rows, out_dir)
    write_readme(manifest, out_dir)
    media = build_contact_sheet(rows, out_dir)
    manifest['contact_sheet'] = media
    (out_dir / 'manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'ok': True, 'count': manifest['count'],
                      'out': str(out_dir), 'contact_sheet': media},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
