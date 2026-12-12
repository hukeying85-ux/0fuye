import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
SCRIPTS = ROOT / 'skills' / 'cgmd-hub' / 'scripts'


def _load(name):
    # register under its real name: krea2_loras does "import deploy_comfy", and
    # a second copy of that module would defeat monkeypatching
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_load('deploy_comfy')
m = _load('krea2_loras')


def test_catalog_pins_the_four_tutorial_loras_with_ascii_names():
    ids = [entry['id'] for entry in m.CATALOG]
    assert ids == ['anime_in_real', 'nijisis', 'kazutake', 'masterpiece']
    for entry in m.CATALOG:
        assert entry['id'].isascii()
        assert entry['trigger_hint'].isascii()
        assert isinstance(entry['civitai_model'], int) and entry['civitai_model'] > 0
        assert isinstance(entry['civitai_version'], int) and entry['civitai_version'] > 0
        assert entry['note']


def test_handler_exposes_the_bounded_loras_action():
    source = (ROOT / 'skills/cgmd-hub/runner/Invoke-CgmdMailbox.ps1').read_text(encoding='utf-8')
    assert "'krea2'     { return Invoke-JobKrea2" in source
    assert 'krea2_loras.py' in source
    assert "Get-Property $JobArgs 'download'" in source


def test_receipt_schema_survives_a_failed_resolution(monkeypatch, tmp_path):
    def boom(model_id, version_id):
        raise RuntimeError('offline')

    monkeypatch.setattr(m, 'version_info', boom)
    monkeypatch.setattr(m, 'LORAS_ROOT', tmp_path / 'loras')
    receipt = m.run('download', 120)
    assert receipt['schema'] == 'cgmd.krea2.loras.v1'
    assert receipt['ok'] is False
    assert len(receipt['items']) == 4
    assert all(item['status'] == 'error' for item in receipt['items'])
    json.dumps(receipt)


def test_present_file_short_circuits_without_download(monkeypatch, tmp_path):
    root = tmp_path / 'loras'
    root.mkdir()
    payload = b'fake-safetensors'
    (root / 'demo.safetensors').write_bytes(payload)

    def fake_info(model_id, version_id):
        import hashlib
        return {
            'version_name': 'v1', 'trained_words': ['trig'], 'base_model': 'Krea 2',
            'file_name': 'demo.safetensors', 'bytes': len(payload),
            'sha256': hashlib.sha256(payload).hexdigest().upper(),
            'download_url': 'https://civitai.com/api/download/models/0',
        }

    monkeypatch.setattr(m, 'version_info', fake_info)
    monkeypatch.setattr(m, 'LORAS_ROOT', root)
    monkeypatch.setattr(m, 'CATALOG', [{'id': 'demo', 'civitai_model': 1, 'civitai_version': 2,
                                        'trigger_hint': 'trig', 'note': 'n'}])
    called = []
    monkeypatch.setattr(m, 'download', lambda *a, **k: called.append(a) or {'ok': False})
    receipt = m.run('download', 120)
    assert called == []
    assert receipt['ok'] is True
    assert receipt['items'][0]['status'] == 'present'
    assert receipt['items'][0]['verified'] is True
