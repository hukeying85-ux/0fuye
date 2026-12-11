import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    'krea2_experiments', ROOT / 'skills/cgmd-hub/scripts/krea2_experiments.py')
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)


def _spec(source):
    return {
        'source': str(source),
        'prompt': 'Anime illustration, snow at night, no text.',
        'experiments': [
            {'name': 'd015', 'width': 1792, 'height': 1008, 'denoise': 0.15,
             'seed': 77094284, 'steps': 8, 'cfg': 1.0, 'sampler': 'euler', 'scheduler': 'simple'},
            {'name': 'd020', 'width': 1792, 'height': 1008, 'denoise': 0.20,
             'seed': 77094284, 'steps': 8, 'cfg': 1.0, 'sampler': 'euler', 'scheduler': 'simple'},
            {'name': 'd025', 'width': 1792, 'height': 1008, 'denoise': 0.25,
             'seed': 77094284, 'steps': 8, 'cfg': 1.0, 'sampler': 'euler', 'scheduler': 'simple'},
        ],
    }


def test_graph_carries_each_experiment_parameter():
    params = {'name': 'x', 'width': 1792, 'height': 1008, 'denoise': 0.15,
              'seed': 42, 'steps': 10, 'cfg': 1.0, 'sampler': 'res_multistep',
              'scheduler': 'simple', 'prompt': 'snow', 'shift': 3.1}
    g = m.graph('input.jpg', params)
    assert g['5']['inputs']['width'] == 1792
    assert g['5']['inputs']['height'] == 1008
    assert g['9']['inputs']['denoise'] == 0.15
    assert g['9']['inputs']['seed'] == 42
    assert g['9']['inputs']['steps'] == 10
    assert g['9']['inputs']['sampler_name'] == 'res_multistep'
    assert g['9']['inputs']['model'] == ['12', 0]
    assert g['12']['inputs']['shift'] == 3.1


def test_validation_accepts_a_bounded_three_way_denoise_sweep(tmp_path):
    source = tmp_path / 'source.jpg'
    source.write_bytes(b'jpeg')
    src, prompt, experiments = m.validate_spec(_spec(source), source_root=tmp_path)
    assert src == source.resolve()
    assert prompt == 'Anime illustration, snow at night, no text.'
    assert [item['denoise'] for item in experiments] == [0.15, 0.20, 0.25]


def test_ascii_directory_and_index_resolve_the_unicode_filename(tmp_path):
    (tmp_path / '原片_01.jpg').write_bytes(b'one')
    (tmp_path / '原片_02.jpg').write_bytes(b'two')
    spec = _spec(tmp_path / 'unused.jpg')
    spec.pop('source')
    spec['source_dir'] = str(tmp_path)
    spec['source_index'] = 2
    src, _, _ = m.validate_spec(spec, source_root=tmp_path)
    assert src.name == '原片_02.jpg'


def test_ascii_index_skips_the_reference_contact_sheet(tmp_path):
    (tmp_path / 'contact_sheet.jpg').write_bytes(b'sheet')
    (tmp_path / '原片_01.jpg').write_bytes(b'one')
    (tmp_path / '原片_02.jpg').write_bytes(b'two')
    spec = _spec(tmp_path / 'unused.jpg')
    spec.pop('source')
    spec['source_dir'] = str(tmp_path)
    spec['source_index'] = 1
    src, _, _ = m.validate_spec(spec, source_root=tmp_path)
    assert src.name == '原片_01.jpg'
    spec['source_index'] = 2
    src, _, _ = m.validate_spec(spec, source_root=tmp_path)
    assert src.name == '原片_02.jpg'


def test_validation_rejects_paths_outside_the_source_root(tmp_path):
    root = tmp_path / 'allowed'
    root.mkdir()
    outside = tmp_path / 'outside.jpg'
    outside.write_bytes(b'jpeg')
    with pytest.raises(ValueError, match='Douyin results root'):
        m.validate_spec(_spec(outside), source_root=root)


def test_validation_rejects_too_many_experiments_and_bad_dimensions(tmp_path):
    source = tmp_path / 'source.jpg'
    source.write_bytes(b'jpeg')
    spec = _spec(source)
    spec['experiments'] = spec['experiments'] * 3
    with pytest.raises(ValueError, match='1..6'):
        m.validate_spec(spec, source_root=tmp_path)
    spec = _spec(source)
    spec['experiments'][0]['width'] = 1793
    with pytest.raises(ValueError, match='multiples of 16'):
        m.validate_spec(spec, source_root=tmp_path)


def test_mailbox_handler_exposes_the_bounded_experiment_action():
    source = (ROOT / 'skills/cgmd-hub/runner/Invoke-CgmdMailbox.ps1').read_text(encoding='utf-8')
    assert "'krea2'     { return Invoke-JobKrea2" in source
    assert "action must be survey, weights, sample, experiments, loras, package or west8_package" in source
    assert "package_krea2_west8.py" in source
    assert "west8_package" in source
    assert 'krea2_experiments.py' in source
    assert 'experiments needs args.spec or args.spec_path' in source
    assert "Get-Property $JobArgs 'spec_path'" in source
    assert "^results/cgmd/krea2/specs/[A-Za-z0-9_.-]+\\.json$" in source
    assert "'media\\krea2'" in source or "('krea2\\' + $stamp)" in source
    poll = (ROOT / 'skills/cgmd-hub/runner/Invoke-CgmdPoll.ps1').read_text(encoding='utf-8')
    assert "'media\\krea2'" in poll


def test_graph_chains_loras_and_applies_shift_after_them():
    params = {'name': 'x', 'width': 1792, 'height': 1008, 'denoise': 0.45,
              'seed': 42, 'steps': 10, 'cfg': 1.0, 'sampler': 'res_multistep',
              'scheduler': 'simple', 'prompt': 'snow', 'shift': 3.1,
              'loras': [{'name': 'a.safetensors', 'strength_model': 0.9, 'strength_clip': 0.8},
                        {'name': 'b.safetensors', 'strength_model': 1.5, 'strength_clip': 1.5}]}
    g = m.graph('input.jpg', params)
    assert g['20']['inputs']['model'] == ['1', 0]
    assert g['21']['inputs']['model'] == ['20', 0]
    assert g['12']['inputs']['model'] == ['21', 0]
    assert g['9']['inputs']['model'] == ['12', 0]
    assert g['7']['inputs']['clip'] == ['21', 1]


def test_graph_crops_source_before_scaling():
    params = {'name': 'x', 'width': 1152, 'height': 1392, 'denoise': 0.45,
              'seed': 42, 'steps': 10, 'cfg': 1.0, 'sampler': 'res_multistep',
              'scheduler': 'simple', 'prompt': 'snow',
              'source_crop': [0, 0, 1200, 1440]}
    g = m.graph('input.jpg', params)
    assert g['13']['class_type'] == 'ImageCrop'
    assert g['5']['inputs']['image'] == ['13', 0]


def test_delivery_upscale_is_after_decode_and_named_as_non_native():
    params = {'name': 'x', 'width': 1792, 'height': 1008, 'denoise': 0.45,
              'seed': 42, 'steps': 10, 'cfg': 1.0, 'sampler': 'res_multistep',
              'scheduler': 'simple', 'prompt': 'snow',
              'delivery_width': 3840, 'delivery_height': 2160,
              'delivery_method': 'lanczos'}
    g = m.graph('input.jpg', params)
    assert g['30']['inputs']['image'] == ['10', 0]
    assert g['30']['inputs']['width'] == 3840
    assert g['11']['inputs']['images'] == ['30', 0]
    assert m.output_name(params).endswith('_delivery3840x2160.png')


def test_validation_accepts_delivery_upscale_and_rejects_partial_pair(tmp_path):
    source = tmp_path / 'source.jpg'
    source.write_bytes(b'jpeg')
    spec = _spec(source)
    spec['experiments'] = spec['experiments'][:1]
    spec['experiments'][0]['delivery_width'] = 3840
    spec['experiments'][0]['delivery_height'] = 2160
    _, _, experiments = m.validate_spec(spec, source_root=tmp_path)
    assert experiments[0]['delivery_width'] == 3840
    spec['experiments'][0].pop('delivery_height')
    with pytest.raises(ValueError, match='both delivery_width and delivery_height'):
        m.validate_spec(spec, source_root=tmp_path)


def test_resolve_loras_self_provisions_from_mirrors(tmp_path):
    root = tmp_path / 'loras'
    root.mkdir()
    monkey = m.MODEL_ROOT
    fetched = []

    def fake_download(name, folder):
        target = folder / 'kazutake-hazano_k2_v1.safetensors'
        target.write_bytes(b'x')
        fetched.append(name)
        return target

    orig = m._download_lora
    try:
        m.MODEL_ROOT = tmp_path
        m._download_lora = fake_download
        mapped = m.resolve_loras([{'loras': [
            {'name': 'kazutake', 'strength_model': 1.0, 'strength_clip': 1.0}]}])
        assert mapped == {'kazutake': 'kazutake-hazano_k2_v1.safetensors'}
        assert fetched == ['kazutake']
    finally:
        m.MODEL_ROOT = monkey
        m._download_lora = orig
