#!/usr/bin/env python3
"""Collect the 20 Yier Bubu round-13 Krea2 images into a reviewable delivery.

The source illustrations contain Chinese dialogue bubbles.  Krea2 occasionally
turns those bubbles into pseudo-text even when the prompt asks for a wordless
image, so the delivery step removes the top bubble band and restores the orig-
inal canvas size with Lanczos.  Raw generated files and receipts remain in
their batch directories; this package contains only the cleaned delivery PNGs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

SCHEMA = 'cgmd.krea2.yierbubu13.delivery.v1'
MAX_FILES = 120
MAX_BYTES = 256 * 1024 * 1024


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def expected_from_specs(repo: Path) -> list[dict]:
    rows: list[dict] = []
    for number in range(121, 131):
        path = repo / 'results/cgmd/krea2/specs' / ('yierbubu13_ref%d.json' % number)
        spec = json.loads(path.read_text(encoding='utf-8'))
        for index, experiment in enumerate(spec['experiments']):
            rows.append({
                'source_number': number,
                'variant': 'AB'[index],
                'name': experiment['name'],
                'slug': experiment['name'].split('_', 1)[-1],
                'scene_zh': spec['notes_zh']['variants'][index]['scene_zh'],
                'prompt': experiment['prompt'],
                'width': int(experiment['width']),
                'height': int(experiment['height']),
            })
    return rows


def clean_image(source: Path, destination: Path, width: int, height: int,
                source_number: int) -> list[int]:
    """Remove the generated dialogue band while preserving the source aspect."""
    if (width, height) == (768, 1376):
        box = [121, 440, 647, 1376] if source_number == 122 else [87, 320, 681, 1376]
    elif (width, height) == (848, 1264):
        if source_number == 123:
            box = [142, 420, 705, 1264]
        elif source_number == 124:
            box = [176, 520, 672, 1264]
        else:
            box = [120, 352, 728, 1264]
    else:
        raise ValueError('unsupported Yier Bubu canvas %dx%d' % (width, height))
    with Image.open(source) as image:
        cleaned = image.convert('RGB').crop(tuple(box)).resize((width, height), Image.Resampling.LANCZOS)
        destination.parent.mkdir(parents=True, exist_ok=True)
        cleaned.save(destination, format='PNG', optimize=True)
    return box


def label(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, width: int) -> None:
    draw.rectangle((xy[0], xy[1], xy[0] + width, xy[1] + 28), fill=(12, 16, 24))
    draw.text((xy[0] + 8, xy[1] + 7), text, fill=(245, 245, 245))


def contact_sheet(records: list[dict], target: Path, repo: Path) -> None:
    cell_w, cell_h = 260, 360
    sheet = Image.new('RGB', (cell_w * 5, cell_h * 4), (12, 16, 24))
    draw = ImageDraw.Draw(sheet)
    for index, record in enumerate(records):
        with Image.open(repo / record['delivery_path']) as image:
            thumb = ImageOps.contain(image.convert('RGB'), (cell_w - 12, cell_h - 40))
        x = (index % 5) * cell_w
        y = (index // 5) * cell_h
        sheet.paste(thumb, (x + (cell_w - thumb.width) // 2, y + 28))
        label(draw, (x, y), '%d%s | %.2fs' % (record['source_number'], record['variant'], record['seconds']), cell_w)
    target.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(target, quality=92)


def comparison_sheet(records: list[dict], target: Path, repo: Path) -> None:
    cell_w, cell_h = 240, 330
    sheet = Image.new('RGB', (cell_w * 3, cell_h * 10), (12, 16, 24))
    draw = ImageDraw.Draw(sheet)
    for row, number in enumerate(range(121, 131)):
        source = repo / 'media/refs/yierbubu/round13' / ('ref%d.png' % number)
        with Image.open(source) as image:
            thumb = ImageOps.contain(image.convert('RGB'), (cell_w - 12, cell_h - 40))
        x, y = 0, row * cell_h
        sheet.paste(thumb, (x + (cell_w - thumb.width) // 2, y + 28))
        label(draw, (x, y), '%d source' % number, cell_w)
        for col, variant in enumerate(('A', 'B'), start=1):
            record = next((item for item in records
                           if item['source_number'] == number and item['variant'] == variant), None)
            x = col * cell_w
            if record:
                with Image.open(repo / record['delivery_path']) as image:
                    thumb = ImageOps.contain(image.convert('RGB'), (cell_w - 12, cell_h - 40))
                sheet.paste(thumb, (x + (cell_w - thumb.width) // 2, y + 28))
                label(draw, (x, y), '%d%s | %.2fs' % (number, variant, record['seconds']), cell_w)
            else:
                label(draw, (x, y), '%d%s missing' % (number, variant), cell_w)
    target.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(target, quality=92)


def collect(repo: Path) -> dict:
    repo = repo.resolve()
    results_root = repo / 'results/cgmd/krea2'
    media_delivery = repo / 'media/krea2/yierbubu13_delivery'
    result_delivery = results_root / 'yierbubu13_delivery'
    media_delivery.mkdir(parents=True, exist_ok=True)
    result_delivery.mkdir(parents=True, exist_ok=True)
    expected = expected_from_specs(repo)
    wanted = {row['name']: row for row in expected}
    selected: dict[str, dict] = {}

    for receipt_path in sorted(results_root.glob('*/receipt.json')):
        if receipt_path.parent.name == 'yierbubu13_delivery':
            continue
        try:
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        source = str(receipt.get('source', ''))
        if 'yierbubu' not in source.lower():
            continue
        batch = receipt_path.parent.name
        for experiment in receipt.get('experiments', []):
            name = experiment.get('name', '')
            if name not in wanted or not experiment.get('ok') or not experiment.get('sample'):
                continue
            sample = Path(experiment['sample'])
            if not sample.is_file():
                sample_name = str(experiment['sample']).replace('\\', '/').rsplit('/', 1)[-1]
                sample = repo / 'media/krea2' / batch / sample_name
            if not sample.is_file():
                continue
            selected[name] = {
                'batch': batch,
                'receipt_path': receipt_path,
                'receipt': receipt,
                'experiment': experiment,
                'sample': sample,
            }

    records: list[dict] = []
    copied: list[Path] = []
    for row in expected:
        choice = selected.get(row['name'])
        if not choice:
            continue
        experiment = choice['experiment']
        batch = choice['batch']
        delivery_name = '%d%s_%s.png' % (row['source_number'], row['variant'], row['slug'])
        destination = media_delivery / delivery_name
        crop = clean_image(choice['sample'], destination, row['width'], row['height'],
                           row['source_number'])
        copied.append(destination)
        for source_name in ('receipt.json', 'spec.json'):
            source = choice['receipt_path'].parent / source_name
            if source.is_file():
                target = result_delivery / ('%s__%s' % (batch, source_name))
                shutil.copy2(source, target)
                copied.append(target)
        records.append({
            **row,
            'batch': batch,
            'seconds': float(experiment.get('seconds', 0.0)),
            'batch_seconds': float(choice['receipt'].get('seconds', 0.0)),
            'seed': int(experiment.get('seed', 0)),
            'denoise': float(experiment.get('denoise', 0.0)),
            'generated_path': choice['sample'].relative_to(repo).as_posix()
                if choice['sample'].is_relative_to(repo) else str(choice['sample']),
            'generated_sha256': experiment.get('sha256'),
            'delivery_path': destination.relative_to(repo).as_posix(),
            'delivery_crop': crop,
            'bytes': destination.stat().st_size,
            'sha256': sha256(destination),
            'source_sha256': choice['receipt'].get('source_sha256'),
            'receipt_path': choice['receipt_path'].relative_to(repo).as_posix(),
        })

    records.sort(key=lambda item: (item['source_number'], item['variant']))
    missing = [row['name'] for row in expected if row['name'] not in selected]
    complete = not missing
    if records:
        contact_sheet(records, media_delivery / 'yierbubu13_contact.jpg', repo)
        copied.append(media_delivery / 'yierbubu13_contact.jpg')
        comparison_sheet(records, media_delivery / 'yierbubu13_source_vs_variants.jpg', repo)
        copied.append(media_delivery / 'yierbubu13_source_vs_variants.jpg')

    lines = [
        '# 一二布布第13轮 · Krea2 二十图复刻交付', '',
        '每张原图生成 A/B 两个新场景版本，共 20 张。角色与画风以原图为准，场景和动作重新设计。', '',
        '## 验收状态', '',
        '- 完成：%d/20' % len(records),
        '- 缺少：%s' % ('无' if complete else '、'.join(missing)),
        '- 生成方式：台式机 Krea2 img2img，10 steps，res_multistep，simple，CFG 1.0，shift 3.1，denoise 0.58。',
        '- 交付清理：移除模型偶尔生成的顶部伪对白气泡，再按原尺寸 Lanczos 还原；原始生成图和回执保留在批次目录。', '',
        '## 二十图耗时与提示词', '',
        '| 图 | 版本 | 新场景 | 尺寸 | 秒 | 文件 |',
        '|---|---|---|---:|---:|---|',
    ]
    record_by_name = {record['name']: record for record in records}
    for row in expected:
        record = record_by_name.get(row['name'])
        if record:
            lines.append('| %d | %s | %s | %d×%d | %.2f | `%s` |' % (
                row['source_number'], row['variant'], row['scene_zh'], row['width'],
                row['height'], record['seconds'], record['delivery_path']))
        else:
            lines.append('| %d | %s | %s | %d×%d | 待生成 | — |' % (
                row['source_number'], row['variant'], row['scene_zh'], row['width'], row['height']))
    for row in expected:
        record = record_by_name.get(row['name'])
        status = '已完成 %.2fs' % record['seconds'] if record else '待生成'
        lines += ['', '### %d%s · %s（%s）' % (
            row['source_number'], row['variant'], row['scene_zh'], status), '',
            '```text', row['prompt'], '```']
    readme = result_delivery / 'README_zh.md'
    readme.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    copied.append(readme)

    unique: list[Path] = []
    seen: set[str] = set()
    for path in copied:
        key = path.relative_to(repo).as_posix()
        if key not in seen:
            seen.add(key)
            unique.append(path)
    total_bytes = sum(path.stat().st_size for path in unique)
    if len(unique) > MAX_FILES or total_bytes > MAX_BYTES:
        raise RuntimeError('delivery exceeds bounds: %d files, %d bytes' % (len(unique), total_bytes))
    manifest = {
        'schema': SCHEMA,
        'ok': complete,
        'final_count': len(records),
        'missing_final': missing,
        'records': records,
        'files': [path.relative_to(repo).as_posix() for path in unique],
        'bytes': total_bytes,
    }
    manifest_path = result_delivery / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    unique.append(manifest_path)
    receipt = {
        'schema': 'cgmd.krea2.yierbubu13.package.v1',
        'ok': complete,
        'summary': 'Yier Bubu round13 delivery: %d/20 images, %d files, %d bytes' % (
            len(records), len(unique), total_bytes + manifest_path.stat().st_size),
        'manifest': manifest_path.relative_to(repo).as_posix(),
        'files': [path.relative_to(repo).as_posix() for path in unique],
        'bytes': total_bytes + manifest_path.stat().st_size,
        'final_count': len(records),
        'missing_final': missing,
    }
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--repo', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    receipt = collect(Path(args.repo))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    raise SystemExit(0 if receipt['ok'] else 2)


if __name__ == '__main__':
    main()
