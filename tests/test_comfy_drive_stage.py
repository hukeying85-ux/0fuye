#!/usr/bin/env python3
"""Google Drive sync staging: bounded, verified, no false cloud claim."""
import hashlib
import importlib.util
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'skills/cgmd-hub/scripts/comfy_drive_stage.py'
spec = importlib.util.spec_from_file_location('comfy_drive_stage', SCRIPT)
module = importlib.util.module_from_spec(spec)
sys.modules['comfy_drive_stage'] = module
spec.loader.exec_module(module)


def test_stage_copies_and_verifies_without_claiming_cloud_sync(tmp_path):
    source = tmp_path / 'source.mp4'
    source.write_bytes(b'video-data')
    drive = tmp_path / 'drive'
    drive.mkdir()
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    item = module.stage(source, filename='original.mp4', expected_sha256=digest,
                        expected_bytes=10, drive_root=drive, run_root=tmp_path)
    assert item['ok'] and item['state'] == 'staged' and item['cloud_verified'] is False
    assert pathlib.Path(item['target']).read_bytes() == b'video-data'
    assert item['sha256'] == digest
    again = module.stage(source, filename='original.mp4', drive_root=drive, run_root=tmp_path)
    assert again['state'] == 'already_present'


def test_stage_refuses_mismatched_hash_and_existing_different_file(tmp_path):
    source = tmp_path / 'source.mp4'
    source.write_bytes(b'video-data')
    drive = tmp_path / 'drive'
    drive.mkdir()
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        module.stage(source, expected_sha256='0' * 64, drive_root=drive, run_root=tmp_path)
    folder = drive / module.DRIVE_DELIVERY
    folder.mkdir()
    (folder / source.name).write_bytes(b'other')
    with pytest.raises(ValueError, match='destination exists'):
        module.stage(source, drive_root=drive, run_root=tmp_path)


def test_stage_rejects_missing_mount_and_bad_filename(tmp_path):
    source = tmp_path / 'source.mp4'
    source.write_bytes(b'video-data')
    with pytest.raises(ValueError, match='mount is unavailable'):
        module.stage(source, drive_root=tmp_path / 'missing', run_root=tmp_path)
    with pytest.raises(ValueError, match='invalid delivery filename'):
        module.stage(source, filename='../unsafe.mp4', drive_root=tmp_path, run_root=tmp_path)


def test_latest_selectors_choose_only_new_west_outputs(tmp_path):
    run = tmp_path / 'runs' / 'comfy-test'
    run.mkdir(parents=True)
    native = run / 'wan-native.mp4'
    delivery = run / 'frames-4k.mp4'
    native.write_bytes(b'native')
    delivery.write_bytes(b'4k')
    receipt = {'schema': 'cgmd.comfy.wan22.v1', 'ok': True,
               'source_image': 'latest:west_new08,west_new04', 'delivery4k_ok': True,
               'native_path': str(native), 'delivery4k_path': str(delivery)}
    (run / 'comfy-receipt.json').write_text(json.dumps(receipt))
    assert module.resolve_source('latest:west_wan4k', run_root=tmp_path / 'runs') == delivery
    assert module.resolve_source('latest:west_wan_native', run_root=tmp_path / 'runs') == native
    krea = tmp_path / 'krea'
    (krea / 'stamp' / 'samples').mkdir(parents=True)
    low = krea / 'stamp' / 'samples' / 'krea2_west_new08_1792.png'
    native_image = krea / 'stamp' / 'samples' / 'krea2_west_new08_native4k.png'
    low.write_bytes(b'low'); native_image.write_bytes(b'native')
    assert module.resolve_source('latest:west_krea08', krea_roots=(krea,)) == native_image
