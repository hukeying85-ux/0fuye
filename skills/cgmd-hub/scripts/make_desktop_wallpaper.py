#!/usr/bin/env python3
"""Turn a portrait phone wallpaper into a 3840x2160 desktop one.

The reference set is 1440x3200 (9:20).  Stretched to 16:9 it would be a smear,
cropped to 16:9 it would lose the top of the picture, and redrawn by a diffusion
model it would stop being the same picture.  So nothing is invented and nothing
is thrown away: the artwork is placed at full height in the middle of the frame,
and the sides are filled with a blurred, dimmed copy of the same artwork - the
standard treatment for moving a phone wallpaper onto a monitor, and one that
keeps every pixel of the original in view.

Pure Pillow, no GPU, deterministic: the same input gives the same output byte
for byte, which is what "复刻" has to mean for an image.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

SCHEMA = "cgmd.wallpaper.desktop.v1"
TARGET = (3840, 2160)


def _cover(image: Image.Image, size: Tuple[int, int]) -> Image.Image:
    """Scale so the image covers `size`, then crop the middle - no letterboxing."""
    width, height = size
    scale = max(width / image.width, height / image.height)
    resized = image.resize((max(1, round(image.width * scale)),
                            max(1, round(image.height * scale))), Image.LANCZOS)
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))


def _mirror_backdrop(art: Image.Image, size: Tuple[int, int],
                     blur: int = 60) -> Image.Image:
    """Extend the artwork sideways by reflection, then blur it.

    A mirror seam is continuous - the pixel either side of it is the same pixel -
    so the sides look like the picture carries on rather than like a copy of some
    other part of it pasted behind, which is what a cover-crop gives.
    """
    width, height = size
    art_h = height
    art_w = max(1, round(art.width * art_h / art.height))
    scaled = art.resize((art_w, art_h), Image.LANCZOS)
    flipped = scaled.transpose(Image.FLIP_LEFT_RIGHT)
    canvas = Image.new("RGB", size, tuple(scaled.getpixel((0, 0))))
    left = (width - art_w) // 2
    canvas.paste(scaled, (left, 0))
    x = left
    while x > 0:
        canvas.paste(flipped, (x - art_w, 0))
        x -= art_w
    x = left + art_w
    while x < width:
        canvas.paste(flipped, (x, 0))
        x += art_w
    return canvas.filter(ImageFilter.GaussianBlur(blur))


def _stretch_backdrop(art: Image.Image, size: Tuple[int, int],
                      blur: int = 120) -> Image.Image:
    """The whole picture stretched to the frame and blurred hard.

    The stretch is invisible once it is this blurred, and because it keeps the
    whole picture the background carries the picture's own palette top to bottom
    instead of zooming into whatever happened to sit in the middle.
    """
    return art.resize(size, Image.LANCZOS).filter(ImageFilter.GaussianBlur(blur))


def _vignette(size: Tuple[int, int], strength: float = 0.35) -> Image.Image:
    """A soft L mask that is bright in the middle - used to darken the corners."""
    width, height = size
    small = Image.new("L", (128, 128), 255)
    draw = ImageDraw.Draw(small)
    steps = 64
    for index in range(steps):
        shade = int(255 * (1 - strength * (index / steps) ** 2))
        inset = int(index * 128 / steps / 2)
        draw.ellipse((inset, inset, 127 - inset, 127 - inset), fill=shade)
    return small.resize(size, Image.BICUBIC)


def compose(portrait: Path, out: Path, size: Tuple[int, int] = TARGET,
            margin: int = 44, radius: int = 18, blur: int = 48,
            dim: float = 0.72, quality: int = 95,
            backdrop_style: str = "stretch") -> Dict[str, object]:
    """Build one desktop wallpaper; returns what it did, for the receipt."""
    with Image.open(portrait) as opened:
        art = opened.convert("RGB")
    width, height = size

    # --- the backdrop: the same picture, reflected sideways, blurred and dimmed
    if backdrop_style == "cover":
        backdrop = _cover(art, size).filter(ImageFilter.GaussianBlur(blur))
    elif backdrop_style == "mirror":
        backdrop = _mirror_backdrop(art, size, blur=max(blur, 60))
    else:
        backdrop = _stretch_backdrop(art, size, blur=120)
    backdrop = ImageEnhance.Brightness(backdrop).enhance(dim)
    backdrop = ImageEnhance.Color(backdrop).enhance(0.9)
    backdrop = Image.composite(ImageEnhance.Brightness(backdrop).enhance(0.80),
                               backdrop, _vignette(size))

    # --- the artwork: whole, at full height, centred
    art_h = height - 2 * margin
    art_w = max(1, round(art.width * art_h / art.height))
    foreground = art.resize((art_w, art_h), Image.LANCZOS)
    left = (width - art_w) // 2
    top = margin

    # a soft shadow so the artwork sits on the backdrop instead of floating on it
    shadow = Image.new("L", (width, height), 0)
    ImageDraw.Draw(shadow).rounded_rectangle(
        (left - 6, top - 6, left + art_w + 6, top + art_h + 6),
        radius=radius + 6, fill=110)
    shadow = shadow.filter(ImageFilter.GaussianBlur(28))
    backdrop = Image.composite(Image.new("RGB", size, (0, 0, 0)), backdrop, shadow)

    mask = Image.new("L", (art_w, art_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, art_w - 1, art_h - 1),
                                           radius=radius, fill=255)
    canvas = backdrop.copy()
    canvas.paste(foreground, (left, top), mask)

    out.parent.mkdir(parents=True, exist_ok=True)
    suffix = out.suffix.lower()
    if suffix in (".jpg", ".jpeg"):
        canvas.save(out, "JPEG", quality=quality, subsampling=0, optimize=True)
    else:
        canvas.save(out, "PNG")
    return {"source": portrait.name, "path": str(out), "bytes": out.stat().st_size,
            "width": canvas.width, "height": canvas.height,
            "art": [art_w, art_h], "margin": margin}


def build(source_dir: Path, out_dir: Path, size: Tuple[int, int] = TARGET,
          log=None, margin: int = 44, backdrop_style: str = "stretch") -> Dict[str, object]:
    """Every image in `source_dir` becomes one wallpaper; nothing is skipped."""
    patterns = ("*.jpg", "*.jpeg", "*.png")
    sources: List[Path] = []
    for pattern in patterns:
        sources.extend(sorted(source_dir.glob(pattern)))
    sources = [path for path in sorted(sources) if not path.name.startswith(".")]
    if not sources:
        raise SystemExit("no images in %s" % source_dir)
    items: List[Dict[str, object]] = []
    for index, source in enumerate(sources, start=1):
        target = out_dir / ("catmouse-%02d-3840x2160.jpg" % index)
        item = compose(source, target, size=size, margin=margin,
                       backdrop_style=backdrop_style)
        items.append(item)
        if log:
            log("%d/%d %s -> %dx%d, %d bytes" % (index, len(sources), item["source"],
                                                 item["width"], item["height"],
                                                 item["bytes"]))
    total = sum(int(item["bytes"]) for item in items)
    return {"schema": SCHEMA, "ok": True, "count": len(items), "size": list(size),
            "items": items, "total_bytes": total,
            "summary": "wallpapers: %d at %dx%d, %d bytes total"
                       % (len(items), size[0], size[1], total)}


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="portrait art -> 4K desktop wallpaper")
    parser.add_argument("--source", required=True, help="folder of portrait images")
    parser.add_argument("--outdir", required=True)
    parser.add_argument("--width", type=int, default=TARGET[0])
    parser.add_argument("--height", type=int, default=TARGET[1])
    parser.add_argument("--margin", type=int, default=44)
    parser.add_argument("--backdrop", default="stretch",
                        choices=["stretch", "mirror", "cover"])
    parser.add_argument("--quality", type=int, default=95)
    parser.add_argument("--out", default="")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    def log(text: str) -> None:
        if not args.quiet:
            sys.stdout.write(text + "\n")

    receipt = build(Path(args.source), Path(args.outdir),
                    size=(args.width, args.height), log=log,
                    margin=args.margin, backdrop_style=args.backdrop)
    text = json.dumps(receipt, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
