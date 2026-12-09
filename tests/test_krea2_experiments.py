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


def test_source_dir_aliases_to_the_other_root_when_images_moved(tmp_path):
    # results/cgmd/douyin/<dir> keeps receipts while the images live under
    # media/refs/douyin/<dir>; either spelling of the spec must resolve.
    results_root = tmp_path / 'results' / 'cgmd' / 'douyin'
    media_root = tmp_path / 'media' / 'refs' / 'douyin'
    (results_root / '20261208-164315').mkdir(parents=True)
    (media_root / '20261208-164315').mkdir(parents=True)
    (media_root / '20261208-164315' / '原片_03_2541x1440.jpg').write_bytes(b'three')
    (media_root / '20261208-164315' / '原片_01_1440x1632.jpg').write_bytes(b'one')
    monkey = m.SOURCE_ROOTS
    try:
        m.SOURCE_ROOTS = (results_root, media_root)
        spec = _spec('unused.jpg')
        spec.pop('source')
        spec['source_dir'] = str(results_root / '20261208-164315')
        spec['source_index'] = 2
        src, _, _ = m.validate_spec(spec, source_root=None)
        assert src.name == '原片_03_2541x1440.jpg'
        spec['source_dir'] = str(media_root / '20261208-164315')
        src, _, _ = m.validate_spec(spec, source_root=None)
        assert src.name == '原片_03_2541x1440.jpg'
    finally:
        m.SOURCE_ROOTS = monkey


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
    assert "action must be survey, weights, sample, experiments, loras or package" in source
    assert 'krea2_experiments.py' in source
    assert 'experiments needs args.spec' in source
    assert 'krea2_loras.py' in source
    assert "package_dir must be a yyyymmdd-HHMMSS directory name" in source
    assert "media') 'krea2" in source


def test_default_source_roots_cover_both_reference_trees():
    assert m.validate_spec.__defaults__ == (None,)
    assert [path.name for path in m.SOURCE_ROOTS] == ['douyin', 'douyin']
    assert any('results' in str(path) for path in m.SOURCE_ROOTS)
    assert any('media' in str(path) for path in m.SOURCE_ROOTS)


def test_graph_chains_the_requested_loras_on_model_and_clip():
    params = {'name': 'x', 'width': 1024, 'height': 1024, 'denoise': 0.2,
              'seed': 1, 'steps': 8, 'cfg': 1.0, 'sampler': 'euler',
              'scheduler': 'simple', 'prompt': 'snow', 'shift': 1.15,
              'loras': [
                  {'name': 'Krea_2_in_real_krea2_3320272_epoch_20.safetensors',
                   'strength_model': 0.9, 'strength_clip': 0.9},
                  {'name': 'NIJISIS_krea2_V_2.safetensors',
                   'strength_model': 1.0, 'strength_clip': 1.0},
              ]}
    g = m.graph('input.jpg', params)
    assert g['20']['class_type'] == 'LoraLoader'
    assert g['20']['inputs']['model'] == ['1', 0]
    assert g['20']['inputs']['clip'] == ['2', 0]
    assert g['20']['inputs']['lora_name'] == 'Krea_2_in_real_krea2_3320272_epoch_20.safetensors'
    assert g['20']['inputs']['strength_model'] == 0.9
    assert g['21']['inputs']['model'] == ['20', 0]
    assert g['21']['inputs']['clip'] == ['20', 1]
    assert g['12']['inputs']['model'] == ['21', 0]
    assert g['9']['inputs']['model'] == ['12', 0]
    assert g['7']['inputs']['clip'] == ['21', 1]


def test_lora_validation_defaults_clip_strength_and_bounds_names(tmp_path):
    source = tmp_path / 'source.jpg'
    source.write_bytes(b'jpeg')
    spec = _spec(source)
    spec['loras'] = [{'name': 'NIJISIS_krea2_V_2.safetensors', 'strength_model': 0.8}]
    _, _, experiments = m.validate_spec(spec, source_root=tmp_path)
    assert experiments[0]['loras'] == [
        {'name': 'NIJISIS_krea2_V_2.safetensors', 'strength_model': 0.8, 'strength_clip': 0.8}]
    spec = _spec(source)
    spec['loras'] = [{'name': 'bad name.safetensors', 'strength_model': 1.0}]
    with pytest.raises(ValueError, match='safetensors'):
        m.validate_spec(spec, source_root=tmp_path)
    spec = _spec(source)
    spec['loras'] = [{'name': 'a.safetensors', 'strength_model': 3.0}]
    with pytest.raises(ValueError, match='strength_model'):
        m.validate_spec(spec, source_root=tmp_path)
    spec = _spec(source)
    spec['loras'] = [{'name': 'a.safetensors', 'strength_model': 1.0}] * 5
    with pytest.raises(ValueError, match='at most 4'):
        m.validate_spec(spec, source_root=tmp_path)


def test_per_experiment_prompt_and_loras_override_the_batch_values(tmp_path):
    source = tmp_path / 'source.jpg'
    source.write_bytes(b'jpeg')
    spec = _spec(source)
    spec['loras'] = [{'name': 'batch.safetensors', 'strength_model': 1.0}]
    spec['experiments'][0]['prompt'] = 'Kani2reR anime girl, blurry background'
    spec['experiments'][0]['loras'] = [
        {'name': 'Krea_2_in_real_krea2_3320272_epoch_20.safetensors',
         'strength_model': 0.9, 'strength_clip': 0.5}]
    _, _, experiments = m.validate_spec(spec, source_root=tmp_path)
    assert experiments[0]['prompt'] == 'Kani2reR anime girl, blurry background'
    assert experiments[0]['loras'][0]['strength_clip'] == 0.5
    assert experiments[1]['prompt'] == 'Anime illustration, snow at night, no text.'
    assert experiments[1]['loras'][0]['name'] == 'batch.safetensors'


def test_each_experiment_gets_its_own_lora_dicts(tmp_path):
    source = tmp_path / 'source.jpg'
    source.write_bytes(b'jpeg')
    spec = _spec(source)
    spec['loras'] = [{'name': 'a.safetensors', 'strength_model': 1.0,
                      'strength_clip': 1.0}]
    spec['experiments'][0]['loras'] = [{'name': 'b.safetensors',
                                        'strength_model': 0.5, 'strength_clip': 0.5}]
    _, _, experiments = m.validate_spec(spec, source_root=tmp_path)
    first, second = experiments[0], experiments[1]
    assert first['loras'][0]['name'] == 'b.safetensors'
    assert second['loras'][0]['name'] == 'a.safetensors'
    assert experiments[2]['loras'][0]['name'] == 'a.safetensors'
    second['loras'][0]['name'] = 'c.safetensors'
    assert experiments[2]['loras'][0]['name'] == 'a.safetensors'
    assert first['loras'][0]['name'] == 'b.safetensors'


def test_resolve_loras_maps_aliases_and_fails_fast(tmp_path):
    params = [{'loras': [{'name': 'missing.safetensors', 'strength_model': 1.0,
                          'strength_clip': 1.0}]}]
    with pytest.raises(RuntimeError, match='missing.safetensors'):
        m.resolve_loras(params)
    assert m.resolve_loras([{'loras': []}, {}]) == {}
    root = tmp_path / 'loras'
    root.mkdir()
    (root / 'Style_Kazutake_Hazano_krea2.safetensors').write_bytes(b'x')
    (root / 'masterpiece_v3077110.safetensors').write_bytes(b'y')
    (root / 'Krea_2_in_real_krea2_3320272_epoch_20.safetensors').write_bytes(b'z')
    monkey = m.MODEL_ROOT
    try:
        m.MODEL_ROOT = tmp_path
        mapped = m.resolve_loras([{'loras': [
            {'name': 'kazutake', 'strength_model': 1.0, 'strength_clip': 1.0},
            {'name': 'masterpiece.safetensors', 'strength_model': 1.0, 'strength_clip': 1.0},
            {'name': 'anime_in_real', 'strength_model': 1.0, 'strength_clip': 1.0},
        ]}])
        assert mapped == {'kazutake': 'Style_Kazutake_Hazano_krea2.safetensors',
                          'masterpiece.safetensors': 'masterpiece_v3077110.safetensors',
                          'anime_in_real': 'Krea_2_in_real_krea2_3320272_epoch_20.safetensors'}
    finally:
        m.MODEL_ROOT = monkey


def test_source_crop_wires_an_imagecrop_before_scaling():
    params = {'name': 'x', 'width': 1152, 'height': 1456, 'denoise': 0.45,
              'seed': 1, 'steps': 10, 'cfg': 1.0, 'sampler': 'res_multistep',
              'scheduler': 'simple', 'prompt': 'snow',
              'source_crop': [0, 0, 1180, 1440]}
    g = m.graph('input.jpg', params)
    assert g['13']['class_type'] == 'ImageCrop'
    assert g['13']['inputs'] == {'image': ['4', 0], 'width': 1180, 'height': 1440, 'x': 0, 'y': 0}
    assert g['5']['inputs']['image'] == ['13', 0]
    g = m.graph('input.jpg', dict(params, source_crop=None))
    assert '13' not in g and g['5']['inputs']['image'] == ['4', 0]


def test_source_crop_validation_and_per_experiment_override(tmp_path):
    source = tmp_path / 'source.jpg'
    source.write_bytes(b'jpeg')
    spec = _spec(source)
    spec['source_crop'] = [0, 0, 1180, 1440]
    spec['experiments'][0]['source_crop'] = [10, 20, 512, 512]
    _, _, experiments = m.validate_spec(spec, source_root=tmp_path)
    assert experiments[0]['source_crop'] == [10, 20, 512, 512]
    assert experiments[1]['source_crop'] == [0, 0, 1180, 1440]
    spec = _spec(source)
    spec['source_crop'] = [0, 0, 1180]
    with pytest.raises(ValueError, match='width, height'):
        m.validate_spec(spec, source_root=tmp_path)
    spec = _spec(source)
    spec['source_crop'] = [0, 0, 4, 1440]
    with pytest.raises(ValueError, match='16..8192'):
        m.validate_spec(spec, source_root=tmp_path)


def test_output_name_encodes_the_lora_recipe():
    params = {'name': 'base', 'seed': 5, 'width': 1024, 'height': 1024,
              'denoise': 0.2, 'steps': 8, 'sampler': 'euler',
              'loras': [{'name': 'a.safetensors', 'strength_model': 1.0, 'strength_clip': 1.0}]}
    name = m.output_name(params)
    assert name.startswith('krea2_base_seed5_1024x1024_denoise0_2_steps8_euler_lora1-')
    assert name.endswith('.png')
    params['loras'] = []
    assert m.output_name(params) == 'krea2_base_seed5_1024x1024_denoise0_2_steps8_euler.png'
