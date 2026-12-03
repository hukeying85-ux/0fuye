#!/usr/bin/env python3
"""Portrait phone art -> 3840x2160 desktop wallpaper, without inventing pixels."""

import importlib.util
import pathlib
import sys

import pytest
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "skills" / "cgmd-hub" / "scripts" / "make_desktop_wallpaper.py"


def _load():
    spec = importlib.util.spec_from_file_location("make_desktop_wallpaper", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


deskwall = _load()


def _portrait(path, size=(360, 800)):
    image = Image.new("RGB", size, (232, 196, 138))
    for y in range(size[1] // 2, size[1]):
        for x in range(0, size[0], 12):
            image.putpixel((x, y), (90, 96, 110))
    image.save(path)
    return path


def test_the_wallpaper_is_exactly_four_k(tmp_path):
    source = _portrait(tmp_path / "a.jpg")
    receipt = deskwall.compose(source, tmp_path / "out.jpg")
    with Image.open(tmp_path / "out.jpg") as made:
        assert made.size == (3840, 2160)
    assert receipt["width"] == 3840 and receipt["height"] == 2160


def test_the_artwork_keeps_its_own_aspect_ratio(tmp_path):
    """Nothing is stretched: the source is 9:20, the card it sits in must be too."""
    source = _portrait(tmp_path / "a.jpg")
    receipt = deskwall.compose(source, tmp_path / "out.jpg")
    art_w, art_h = receipt["art"]
    assert abs(art_w / art_h - 360 / 800) < 0.01
    assert art_h == 2160 - 2 * receipt["margin"]


def test_the_same_input_gives_the_same_file_twice(tmp_path):
    """复刻 means reproducible: no randomness anywhere in the composite."""
    source = _portrait(tmp_path / "a.jpg")
    deskwall.compose(source, tmp_path / "one.jpg")
    deskwall.compose(source, tmp_path / "two.jpg")
    assert (tmp_path / "one.jpg").read_bytes() == (tmp_path / "two.jpg").read_bytes()


def test_every_image_in_the_folder_becomes_one_wallpaper(tmp_path):
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    for index in range(3):
        _portrait(source_dir / ("%02d.jpg" % index))
    receipt = deskwall.build(source_dir, tmp_path / "out")
    assert receipt["count"] == 3
    assert [path.name for path in sorted((tmp_path / "out").glob("*.jpg"))] == [
        "catmouse-01-3840x2160.jpg",
        "catmouse-02-3840x2160.jpg",
        "catmouse-03-3840x2160.jpg"]
    assert all(item["bytes"] > 0 for item in receipt["items"])


def test_an_empty_folder_is_an_error_and_not_an_empty_receipt(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(SystemExit):
        deskwall.build(empty, tmp_path / "out")
