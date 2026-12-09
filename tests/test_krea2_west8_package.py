import importlib.util
import json
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    'package_krea2_west8', ROOT / 'skills/cgmd-hub/scripts/package_krea2_west8.py')
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)


def _batch(repo: Path, stamp: str, rows: list[dict]) -> None:
    result = repo / 'results' / 'cgmd' / 'krea2' / stamp
    media = repo / 'media' / 'krea2' / stamp
    result.mkdir(parents=True)
    media.mkdir(parents=True)
    experiments = []
    for row in rows:
        sample = media / (row['name'] + '.png')
        Image.new('RGB', (32, 18), (30, 60, 90)).save(sample)
        experiments.append(dict(row, ok=True, sample=str(sample), seconds=12.5))
    receipt = {
        'schema': 'cgmd.krea2.experiments.v1',
        'ok': True,
        'seconds': 100.0,
        'source_sha256': 'a' * 64,
        'experiments': experiments,
    }
    (result / 'receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
    (result / 'spec.json').write_text('{}', encoding='utf-8')


def test_collects_eight_final_images_and_separates_native_from_upscale(tmp_path):
    rows = [dict(name=name, width=1792, height=1008) for name in m.FINAL_NAMES]
    rows += [
        dict(name='west8_ref01_4k_native', width=3840, height=2160),
        dict(name='res10_d45_4k', width=1792, height=1008,
             delivery_width=3840, delivery_height=2160, delivery_method='lanczos'),
        dict(name='west8_ref01_4k_delivery', width=1792, height=1008,
             delivery_width=3840, delivery_height=2160, delivery_method='lanczos'),
    ]
    _batch(tmp_path, '20261209-200000', rows)
    receipt = m.collect(tmp_path)
    assert receipt['ok'] is True
    assert receipt['final_count'] == 8
    manifest = json.loads((tmp_path / receipt['manifest']).read_text(encoding='utf-8'))
    native = next(row for row in manifest['records'] if row['name'] == 'west8_ref01_4k_native')
    upscale = next(row for row in manifest['records'] if row['name'] == 'west8_ref01_4k_delivery')
    assert native['category'] == 'native_4k_attempt'
    assert native['is_upscaled'] is False
    assert upscale['category'] == 'delivery_4k_upscale'
    assert upscale['is_upscaled'] is True
    assert any(row['name'] == 'res10_d45_4k' for row in manifest['records'])
    assert (tmp_path / 'media/krea2/west8_delivery/west8_final_contact.jpg').is_file()
    assert (tmp_path / 'media/krea2/west8_delivery/west8_4k_comparison.jpg').is_file()
    readme = (tmp_path / 'results/cgmd/krea2/west8_delivery/README_zh.md').read_text(encoding='utf-8')
    assert '12.50' in readme
    assert '不能把 1792×1008 放大到 3840×2160 称为原生 4K' in readme


def test_partial_batch_is_packaged_but_not_reported_complete(tmp_path):
    _batch(tmp_path, '20261209-200001', [dict(name='west8_ref01', width=1792, height=1008)])
    receipt = m.collect(tmp_path)
    assert receipt['ok'] is False
    assert receipt['final_count'] == 1
    assert receipt['missing_final'] == list(m.FINAL_NAMES[1:])
    assert not (tmp_path / 'media/krea2/west8_delivery/west8_final_contact.jpg').exists()
