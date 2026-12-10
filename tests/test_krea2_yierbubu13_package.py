import importlib.util
import json
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    'package_yierbubu', ROOT / 'skills/cgmd-hub/scripts/package_krea2_yierbubu13.py')
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)


def _write_specs(repo: Path, count: int = 10) -> None:
    folder = repo / 'results/cgmd/krea2/specs'
    folder.mkdir(parents=True)
    refs = repo / 'media/refs/yierbubu/round13'
    refs.mkdir(parents=True)
    for number in range(121, 131):
        width, height = (768, 1376) if number in (121, 122, 127) else (848, 1264)
        Image.new('RGB', (width, height), (180, 160, 140)).save(refs / ('ref%d.png' % number))
    for index, number in enumerate(range(121, 121 + count)):
        width, height = (768, 1376) if number in (121, 122, 127) else (848, 1264)
        names = ['ref%d_variant_a' % number, 'ref%d_variant_b' % number]
        spec = {
            'source_dir': 'C:/cgmd/0fuye/media/refs/yierbubu/round13',
            'source_index': index + 1,
            'prompt': 'common',
            'experiments': [
                {'name': names[0], 'width': width, 'height': height, 'denoise': 0.58,
                 'seed': 1, 'steps': 10, 'cfg': 1.0, 'sampler': 'res_multistep',
                 'scheduler': 'simple', 'shift': 3.1, 'prompt': 'prompt a'},
                {'name': names[1], 'width': width, 'height': height, 'denoise': 0.58,
                 'seed': 2, 'steps': 10, 'cfg': 1.0, 'sampler': 'res_multistep',
                 'scheduler': 'simple', 'shift': 3.1, 'prompt': 'prompt b'},
            ],
            'notes_zh': {'source_number': number, 'variants': [
                {'scene_zh': '场景A'}, {'scene_zh': '场景B'}]},
        }
        (folder / ('yierbubu13_ref%d.json' % number)).write_text(
            json.dumps(spec, ensure_ascii=False), encoding='utf-8')


def _make_batch(repo: Path, batch: str, count: int = 10) -> None:
    result = repo / 'results/cgmd/krea2' / batch
    media = repo / 'media/krea2' / batch
    result.mkdir(parents=True)
    media.mkdir(parents=True)
    experiments = []
    for index, number in enumerate(range(121, 121 + count)):
        width, height = (768, 1376) if number in (121, 122, 127) else (848, 1264)
        for variant, suffix in enumerate(('a', 'b')):
            name = 'ref%d_variant_%s' % (number, suffix)
            sample = media / (name + '.png')
            Image.new('RGB', (width, height), (120 + index * 5, 150, 190)).save(sample)
            experiments.append({
                'name': name, 'width': width, 'height': height, 'denoise': 0.58,
                'seed': 100 + index * 2 + variant, 'steps': 10, 'cfg': 1.0,
                'sampler': 'res_multistep', 'scheduler': 'simple', 'shift': 3.1,
                'prompt': 'prompt %s' % suffix, 'ok': True,
                'sample': str(sample), 'seconds': 10.0 + index + variant / 10,
                'sha256': '0' * 64,
            })
    receipt = {
        'schema': 'cgmd.krea2.experiments.v1', 'ok': True,
        'source': 'C:/cgmd/0fuye/media/refs/yierbubu/round13/ref.png',
        'source_sha256': '1' * 64, 'seconds': 250.0, 'experiments': experiments,
    }
    (result / 'receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
    (result / 'spec.json').write_text('{}', encoding='utf-8')


def test_complete_package_cleans_twenty_images(tmp_path):
    _write_specs(tmp_path)
    _make_batch(tmp_path, '20261210-100000')
    receipt = m.collect(tmp_path)
    assert receipt['ok'] is True
    assert receipt['final_count'] == 20
    assert receipt['missing_final'] == []
    manifest = json.loads((tmp_path / receipt['manifest']).read_text(encoding='utf-8'))
    assert len(manifest['records']) == 20
    first = manifest['records'][0]
    assert first['delivery_path'].endswith('121A_variant_a.png')
    assert first['seconds'] == 10.0
    assert first['delivery_crop'] == [80, 288, 688, 1376]
    with Image.open(tmp_path / first['delivery_path']) as image:
        assert image.size == (768, 1376)
    assert (tmp_path / 'media/krea2/yierbubu13_delivery/yierbubu13_contact.jpg').is_file()
    assert (tmp_path / 'media/krea2/yierbubu13_delivery/yierbubu13_source_vs_variants.jpg').is_file()
    readme = (tmp_path / 'results/cgmd/krea2/yierbubu13_delivery/README_zh.md').read_text(encoding='utf-8')
    assert '121A_variant_a.png' in readme
    assert '场景A' in readme


def test_partial_package_reports_missing(tmp_path):
    _write_specs(tmp_path)
    _make_batch(tmp_path, '20261210-100000', count=1)
    receipt = m.collect(tmp_path)
    assert receipt['ok'] is False
    assert receipt['final_count'] == 2
    assert len(receipt['missing_final']) == 18
