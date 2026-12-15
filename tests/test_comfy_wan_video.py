#!/usr/bin/env python3
"""Wan 2.2 TI2V-5B ComfyUI graph and receipt tests (no GPU/network)."""
import importlib.util
import json
import pathlib
import struct
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'skills' / 'cgmd-hub' / 'scripts'


def _load(name):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


comfy = _load('deploy_comfy')
wan = _load('comfy_wan_video')


def test_graph_is_official_native_wan_i2v_with_text_and_no_custom_nodes():
    g = wan.graph('krea.png', 'hair sways gently', 'flicker', 1024, 576, 49, 24, 20, 5, 8, 123)
    assert g['1']['inputs']['unet_name'] == 'wan2.2_ti2v_5B_fp16.safetensors'
    assert g['2']['inputs'] == {'clip_name': 'umt5_xxl_fp8_e4m3fn_scaled.safetensors', 'type': 'wan', 'device': 'default'}
    assert g['3']['inputs']['vae_name'] == 'wan2.2_vae.safetensors'
    assert g['5']['inputs']['text'] == 'hair sways gently'
    assert g['6']['inputs']['text'] == 'flicker'
    assert g['7']['inputs'] == {'model': ['1', 0], 'shift': 8}
    assert g['8']['class_type'] == 'Wan22ImageToVideoLatent'
    assert g['8']['inputs']['start_image'] == ['4', 0]
    assert g['8']['inputs']['width'] == 1024 and g['8']['inputs']['height'] == 576
    assert g['9']['inputs']['sampler_name'] == 'uni_pc'
    assert g['11']['class_type'] == 'CreateVideo' and g['11']['inputs']['fps'] == 24
    assert g['12']['class_type'] == 'SaveVideo' and g['12']['inputs']['format'] == 'mp4'
    assert 'codec' not in g['12']['inputs']  # ComfyUI's default is auto/H.264 for MP4
    assert not any('AnimateDiff' in node['class_type'] or 'VHS' in node['class_type'] for node in g.values())


def test_inventory_distinguishes_missing_partial_and_valid_safetensors(tmp_path):
    assert not any(row['present'] for row in wan.inventory(tmp_path))
    spec = wan.MODELS[2]
    target = tmp_path / spec['folder'] / spec['name']
    target.parent.mkdir(parents=True)
    target.write_bytes(b'partial')
    assert not wan.inventory(tmp_path)[2]['present']
    header = json.dumps({'weight': {'dtype': 'F16', 'shape': [1]}}).encode()
    with target.open('wb') as handle:
        handle.write(struct.pack('<Q', len(header)))
        handle.write(header)
        handle.truncate(spec['min_bytes'])
    assert wan.safe_header(target)
    assert wan.inventory(tmp_path)[2]['present']


def test_survey_only_writes_receipt_without_network(tmp_path, monkeypatch):
    monkeypatch.setattr(wan, 'ensure_models', lambda *a, **k: pytest.fail('survey must not download'))
    receipt = tmp_path / 'receipt.json'
    result = wan.run(tmp_path, tmp_path, tmp_path, tmp_path, survey_only=True, receipt_path=receipt)
    assert result['ok'] and '0/3' in result['summary']
    assert json.loads(receipt.read_text())['schema'] == wan.SCHEMA


def test_missing_model_returns_deferred_not_success(tmp_path, monkeypatch):
    monkeypatch.setattr(wan, 'ensure_models', lambda *a, **k: [dict(id='diffusion', present=False)])
    result = wan.run(tmp_path, tmp_path, tmp_path, tmp_path, install_only=True)
    assert not result['ok'] and result['deferred'] and 'incomplete' in result['summary']


def test_output_supports_comfy_saved_video_ui_shape():
    item = {'filename': 'wan_00001_.mp4', 'subfolder': 'wan22', 'type': 'output'}
    assert wan._output({'outputs': {'12': {'images': [item], 'animated': [True]}}}) == item
    assert wan._output({'outputs': {'12': {'images': [{'filename': 'preview.png'}]}}}) is None


def test_validation_rejects_non_native_4k_as_generation_size(tmp_path):
    result = wan.run(tmp_path, tmp_path, tmp_path, tmp_path, width=3840, height=2160, survey_only=True)
    assert not result['ok'] and 'multiples of 32' in result['error']


def test_comfy_config_exposes_wan_model_folders(tmp_path):
    models = tmp_path / 'models'
    models.mkdir()
    repo = tmp_path / 'repo'
    repo.mkdir()
    comfy.write_model_paths(repo, models)
    text = (repo / 'extra_model_paths.yaml').read_text()
    assert 'diffusion_models: diffusion_models' in text
    assert 'text_encoders: text_encoders' in text


def test_latest_selector_prefers_native_4k_then_fallback_ref(tmp_path, monkeypatch):
    root = tmp_path / 'krea'
    (root / 'stamp' / 'samples').mkdir(parents=True)
    low = root / 'stamp' / 'samples' / 'krea2_west_new08_1792_seed1.png'
    native = root / 'stamp' / 'samples' / 'krea2_west_new08_native4k_seed1.png'
    fallback = root / 'stamp' / 'samples' / 'krea2_west_new04_1792_seed1.png'
    for path in (low, native, fallback):
        path.write_bytes(b'png')
    monkeypatch.setattr(wan, 'KREA_ROOTS', (root,))
    assert wan._source(pathlib.Path('latest:west_new08,west_new04')) == native
    native.unlink()
    assert wan._source(pathlib.Path('latest:west_new08,west_new04')) == low
    low.unlink()
    assert wan._source(pathlib.Path('latest:west_new08,west_new04')) == fallback
