#!/usr/bin/env python3
"""Collect the unattended West-Trail Krea2 batch into one reviewable delivery.

The desktop mailbox runs this after the generation jobs.  It deliberately keeps
native generation dimensions separate from delivery dimensions: a 3840x2160
file produced from a 1792x1008 latent is an upscale, not a native 4K test.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

FINAL_NAMES = tuple('west8_ref%02d' % index for index in range(1, 9))
TUNE_NAMES = {
    'res10_d30', 'res10_d45', 'res10_d60', 'euler8_d45', 'lora2_d45',
    'res10_d45_4k',
}
MAX_FILES = 160
MAX_BYTES = 256 * 1024 * 1024


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def image_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as image:
        return image.size


def _label(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str) -> None:
    draw.rectangle((xy[0], xy[1], xy[0] + 460, xy[1] + 26), fill=(12, 16, 24))
    draw.text((xy[0] + 8, xy[1] + 6), text, fill=(245, 245, 245))


def contact_sheet(records: list[dict], target: Path, repo: Path) -> None:
    cell_w, cell_h = 480, 300
    sheet = Image.new('RGB', (cell_w * 2, cell_h * 4), (12, 16, 24))
    draw = ImageDraw.Draw(sheet)
    for index, record in enumerate(records):
        with Image.open(repo / record['delivery_path']) as image:
            thumb = ImageOps.contain(image.convert('RGB'), (cell_w, cell_h - 30))
        x = (index % 2) * cell_w
        y = (index // 2) * cell_h
        sheet.paste(thumb, (x + (cell_w - thumb.width) // 2, y + 30))
        _label(draw, (x, y), '%s | %.2fs | %dx%d' % (
            record['name'], record['seconds'], record['native_width'], record['native_height']))
    sheet.save(target, quality=92)


def comparison_sheet(records: list[dict], target: Path, repo: Path) -> list[str]:
    wanted = [
        ('west8_ref01', '1792x1008 native'),
        ('west8_ref01_4k_native', '3840x2160 native attempt'),
        ('west8_ref01_4k_delivery', '3840x2160 delivery upscale'),
    ]
    chosen = []
    for name, label in wanted:
        record = next((item for item in records if item['name'] == name), None)
        if record:
            chosen.append((record, label))
    if not chosen:
        return []
    cell_w, cell_h = 640, 400
    sheet = Image.new('RGB', (cell_w * len(chosen), cell_h), (12, 16, 24))
    draw = ImageDraw.Draw(sheet)
    for index, (record, label) in enumerate(chosen):
        with Image.open(repo / record['delivery_path']) as image:
            thumb = ImageOps.contain(image.convert('RGB'), (cell_w, cell_h - 34))
        x = index * cell_w
        sheet.paste(thumb, (x + (cell_w - thumb.width) // 2, 34))
        _label(draw, (x, 0), label)
    sheet.save(target, quality=92)
    return [label for _, label in chosen]


def collect(repo: Path) -> dict:
    results_root = repo / 'results' / 'cgmd' / 'krea2'
    media_delivery = repo / 'media' / 'krea2' / 'west8_delivery'
    result_delivery = results_root / 'west8_delivery'
    media_delivery.mkdir(parents=True, exist_ok=True)
    result_delivery.mkdir(parents=True, exist_ok=True)
    records: list[dict] = []
    copied: list[Path] = []

    for receipt_path in sorted(results_root.glob('*/receipt.json')):
        if receipt_path.parent.name == 'west8_delivery':
            continue
        try:
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        batch = receipt_path.parent.name
        for experiment in receipt.get('experiments', []):
            name = experiment.get('name', '')
            if (name not in FINAL_NAMES and name not in TUNE_NAMES
                    and name not in ('west8_ref01_4k_native', 'west8_ref01_4k_delivery')):
                continue
            if not experiment.get('ok') or not experiment.get('sample'):
                continue
            sample = Path(experiment['sample'])
            if not sample.is_absolute():
                sample = repo / sample
            if not sample.is_file():
                continue
            delivery_name = batch + '__' + sample.name
            destination = media_delivery / delivery_name
            shutil.copy2(sample, destination)
            copied.append(destination)
            width, height = image_size(destination)
            native_width = int(experiment['width'])
            native_height = int(experiment['height'])
            delivery_width = int(experiment.get('delivery_width', width))
            delivery_height = int(experiment.get('delivery_height', height))
            category = 'final'
            if name == 'west8_ref01_4k_native':
                category = 'native_4k_attempt'
            elif name in ('res10_d45_4k', 'west8_ref01_4k_delivery'):
                category = 'delivery_4k_upscale'
            elif name in TUNE_NAMES:
                category = 'tune'
            records.append({
                'name': name,
                'category': category,
                'batch': batch,
                'seconds': float(experiment.get('seconds', 0.0)),
                'batch_seconds': float(receipt.get('seconds', 0.0)),
                'native_width': native_width,
                'native_height': native_height,
                'delivery_width': delivery_width,
                'delivery_height': delivery_height,
                'actual_width': width,
                'actual_height': height,
                'is_upscaled': delivery_width > native_width or delivery_height > native_height,
                'delivery_path': destination.relative_to(repo).as_posix(),
                'bytes': destination.stat().st_size,
                'sha256': sha256(destination),
                'source_sha256': receipt.get('source_sha256'),
                'experiment': experiment,
            })
        for source_name in ('receipt.json', 'spec.json'):
            source = receipt_path.parent / source_name
            if source.is_file():
                destination = result_delivery / (batch + '__' + source_name)
                shutil.copy2(source, destination)
                copied.append(destination)

    records.sort(key=lambda item: (item['category'], item['name'], item['batch']))
    final_records = []
    for name in FINAL_NAMES:
        final_records.append(next((item for item in records if item['name'] == name), None))
    complete = all(record is not None for record in final_records)
    if complete:
        contact_sheet(final_records, media_delivery / 'west8_final_contact.jpg', repo)
        copied.append(media_delivery / 'west8_final_contact.jpg')
    comparison_labels = comparison_sheet(records, media_delivery / 'west8_4k_comparison.jpg', repo)
    if comparison_labels:
        copied.append(media_delivery / 'west8_4k_comparison.jpg')

    missing = [name for name, record in zip(FINAL_NAMES, final_records) if record is None]
    lines = [
        '# West-Trail Krea2 八图交付', '',
        '本目录由桌面 mailbox 在生成任务之后自动打包。', '',
        '## 验收状态', '',
        '- 八张最终图：%s' % ('齐全' if complete else '缺少 ' + '、'.join(missing)),
        '- 4K 原生测试：%s' % ('已执行' if any(r['name'] == 'west8_ref01_4k_native' for r in records) else '未执行或失败'),
        '- 4K 交付放大：%s' % ('已执行' if any(r['name'] in ('res10_d45_4k', 'west8_ref01_4k_delivery') for r in records) else '未执行或失败'),
        '- 原生 4K 与放大 4K 分开记录，不能把 1792×1008 放大到 3840×2160 称为原生 4K。', '',
        '## 逐图耗时', '',
        '| 图 | 原生尺寸 | 交付尺寸 | 秒 | 类型 |',
        '|---|---:|---:|---:|---|',
    ]
    for record in records:
        lines.append('| %s | %d×%d | %d×%d | %.2f | %s |' % (
            record['name'], record['native_width'], record['native_height'],
            record['actual_width'], record['actual_height'], record['seconds'], record['category']))
    lines += ['', '## 文件', '']
    for record in records:
        lines.append('- `%s`' % record['delivery_path'])
    if comparison_labels:
        lines += ['', '4K 对照图包含：' + '；'.join(comparison_labels) + '。']
    readme = result_delivery / 'README_zh.md'
    readme.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    copied.append(readme)

    unique = []
    seen = set()
    for path in copied:
        key = path.relative_to(repo).as_posix()
        if key not in seen:
            seen.add(key)
            unique.append(path)
    total_bytes = sum(path.stat().st_size for path in unique)
    if len(unique) > MAX_FILES or total_bytes > MAX_BYTES:
        raise RuntimeError('delivery exceeds bounds: %d files, %d bytes' % (len(unique), total_bytes))
    manifest = {
        'schema': 'cgmd.krea2.west8.delivery.v1',
        'ok': complete,
        'final_count': sum(record is not None for record in final_records),
        'missing_final': missing,
        'records': records,
        'files': [path.relative_to(repo).as_posix() for path in unique],
        'bytes': total_bytes,
    }
    manifest_path = result_delivery / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    unique.append(manifest_path)
    receipt = {
        'schema': 'cgmd.krea2.west8.package.v1',
        'ok': complete,
        'summary': 'West-Trail delivery: %d/8 final images, %d files, %d bytes' % (
            manifest['final_count'], len(unique), total_bytes + manifest_path.stat().st_size),
        'manifest': manifest_path.relative_to(repo).as_posix(),
        'files': [path.relative_to(repo).as_posix() for path in unique],
        'bytes': total_bytes + manifest_path.stat().st_size,
        'final_count': manifest['final_count'],
        'missing_final': missing,
    }
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--repo', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    repo = Path(args.repo).resolve()
    receipt = collect(repo)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    raise SystemExit(0 if receipt['ok'] else 2)


if __name__ == '__main__':
    main()
