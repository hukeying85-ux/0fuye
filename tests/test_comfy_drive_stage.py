#!/usr/bin/env python3
"""Google Drive sync staging: bounded, verified, no false cloud claim."""
import hashlib
import importlib.util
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
