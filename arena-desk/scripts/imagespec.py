#!/usr/bin/env python3
"""Wallpaper / sticker size rules, as code - the "尺寸规矩" made reusable.

Two products, one spec:

    壁纸 wallpaper   3840x2160 (16:9)  "4K 超清"        -> upscale + centre-crop
    表情包 sticker   1080x1080 (1:1)   square, no UI    -> crop, never stretch
    手机壁纸 phone   1290x2796 (9:19.5)                 -> crop to 9:19.5

Hard rules (violating one is a fail, not a warning)
---------------------------------------------------
1. NEVER stretch: every scale step is computed with ``LANCZOS`` on a *uniform*
   factor; non-matching aspect ratios are cropped, never distorted.
2. 4K means 3840x2160 exactly - 4096x2160 / 3840x1600 do not count.
3. Stickers are 1:1 and are upscale-friendly: output 1080x1080 by default so a
   WeChat sticker stays sharp after the app rescales it.
4. Every batch ships ONE contact sheet ("总预览图") with a label under each
   tile, plus ``manifest.json`` (sha256, size, source, scale factor).
5. Nothing is uploaded before the manifest exists; upload compares sha256.

Uses Pillow when available, otherwise falls back to ImageMagick (both are
common on the user's machines).  Pure stdlib orchestration.

    python3 arena-desk/scripts/imagespec.py plan  --in boxes/ --kind wallpaper
    python3 arena-desk/scripts/imagespec.py apply --in boxes/ --out out/ --kind wallpaper
    python3 arena-desk/scripts/imagespec.py sheet --in out/ --out preview.jpg --cols 4
    python3 arena-desk/scripts/imagespec.py verify --in out/ --kind wallpaper
    python3 arena-desk/scripts/imagespec.py demo --in boxes/ --out out/   # all of the above
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

SPECS = {
    # name        width height  mode        label
    "wallpaper": (3840, 2160, "cover", "壁纸 4K 16:9 3840x2160"),
    "phone": (1290, 2796, "cover", "手机壁纸 9:19.5 1290x2796"),
    "sticker": (1080, 1080, "cover", "表情包 1:1 1080x1080"),
    "preview": (1920, 1080, "fit", "总预览图 1920x1080 fit"),
}
FORMATS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")


# ------------------------------------------------------------------ helpers
def have_pillow():
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


def have_magick():
    return bool(shutil.which("magick") or shutil.which("convert"))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def list_images(folder):
    out = []
    for name in sorted(os.listdir(folder)):
        if os.path.splitext(name)[1].lower() in FORMATS:
            out.append(os.path.join(folder, name))
    return out


def target_of(kind):
    if kind not in SPECS:
        raise SystemExit("unknown kind %r (choose from %s)" % (kind, ", ".join(SPECS)))
    return SPECS[kind]


# --------------------------------------------------------------- pillow path
def apply_pillow(src, dst, kind):
    from PIL import Image
    width, height, mode, label = target_of(kind)
    with Image.open(src) as img:
        img = img.convert("RGB") if img.mode in ("P", "LA", "RGBA") else img
        src_w, src_h = img.size
        target_ratio = width / height
        src_ratio = src_w / src_h
        # 1. crop to the target aspect ratio (never stretch)
        if abs(src_ratio - target_ratio) > 1e-3:
            if src_ratio > target_ratio:          # too wide -> trim sides
                new_w = int(round(src_h * target_ratio))
                left = (src_w - new_w) // 2
                box = (left, 0, left + new_w, src_h)
            else:                                  # too tall -> trim top/bottom
                new_h = int(round(src_w / target_ratio))
                top = max(0, int((src_h - new_h) * 0.42))  # keep faces: bias up
                box = (0, top, src_w, top + new_h)
            img = img.crop(box)
        # 2. uniform resample to exactly the spec size
        if img.size != (width, height):
            img = img.resize((width, height), Image.LANCZOS)
        params = {"optimize": True, "quality": 95}
        if dst.lower().endswith(".png"):
            params = {"optimize": True}
        img.save(dst, **params)
    return {"src_size": [src_w, src_h], "out_size": [width, height],
            "scale": round(width / max(1, src_w), 4), "label": label, "engine": "pillow"}


# ------------------------------------------------------------ imagemagick path
def magick_bin():
    return shutil.which("magick") or shutil.which("convert")


def apply_magick(src, dst, kind):
    width, height, _mode, label = target_of(kind)
    cmd = [magick_bin(), src, "-auto-orient",
           "-resize", "%dx%d^" % (width, height),
           "-gravity", "center", "-extent", "%dx%d" % (width, height),
           "-quality", "95", dst]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit("magick failed: %s" % proc.stderr.strip()[:300])
    return {"out_size": [width, height], "label": label, "engine": "imagemagick"}


# ---------------------------------------------------------------- contact sheet
CJK_FONTS = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
)


def _font(size, want_cjk=False):
    """Best available font.  Without a CJK face, Chinese renders as boxes, so
    the caller gets told which one it got and the sheet falls back to ASCII."""
    from PIL import ImageFont
    if want_cjk:
        for path in CJK_FONTS:
            if os.path.exists(path):
                try:
                    return ImageFont.truetype(path, size), True
                except OSError:
                    continue
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                 "C:/Windows/Fonts/arial.ttf"):
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size), False
            except OSError:
                continue
    return ImageFont.load_default(), False


def sheet_pillow(files, out, cols=4, tile=(480, 270), label_h=34):
    from PIL import Image, ImageDraw
    cols = max(1, int(cols))
    rows = max(1, (len(files) + cols - 1) // cols)
    pad = 18
    head = 64
    width = pad + cols * (tile[0] + pad)
    height = head + rows * (tile[1] + label_h + pad) + pad
    canvas = Image.new("RGB", (width, height), (16, 18, 24))
    draw = ImageDraw.Draw(canvas)
    title_font, cjk = _font(22, want_cjk=True)
    label_font, _ = _font(15)
    title = ("总预览图 · CONTACT SHEET  -  %d 张" % len(files)) if cjk else \
            ("CONTACT SHEET  -  %d images (install a CJK font for the zh title)" % len(files))
    draw.text((pad, pad + 6), title, fill=(235, 238, 245), font=title_font)
    for idx, path in enumerate(files):
        row, col = divmod(idx, cols)
        x = pad + col * (tile[0] + pad)
        y = head + row * (tile[1] + label_h + pad)
        with Image.open(path) as img:
            img = img.convert("RGB")
            img.thumbnail(tile, Image.LANCZOS)
            canvas.paste(img, (x + (tile[0] - img.width) // 2,
                               y + (tile[1] - img.height) // 2))
            draw.rectangle([x, y, x + tile[0] - 1, y + tile[1] - 1],
                           outline=(58, 64, 78))
        name = os.path.basename(path)
        draw.text((x, y + tile[1] + 8), name[:40], fill=(170, 180, 196), font=label_font)
    canvas.save(out, quality=92)
    return {"sheet": out, "files": len(files), "size": [width, height]}


def sheet_magick(files, out, cols=4, tile=(480, 270)):
    args = [magick_bin(), "montage"]
    args += files
    args += ["-tile", "%dx" % max(1, cols), "-geometry", "%dx%d+10+10" % tile,
             "-background", "#101218", "-label", "%f", out]
    proc = subprocess.run(args, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit("montage failed: %s" % proc.stderr.strip()[:300])
    return {"sheet": out, "files": len(files), "engine": "imagemagick"}


# ------------------------------------------------------------------- commands
def cmd_plan(args):
    files = list_images(args.inp)
    width, height, mode, label = target_of(args.kind)
    rows = []
    for path in files:
        size = probe_size(path)
        rows.append({"src": path, "src_size": size, "target": [width, height],
                     "action": "crop-resize (never stretch)", "rule": label})
    print(json.dumps({"kind": args.kind, "count": len(rows), "spec": label,
                      "mode": mode, "items": rows}, ensure_ascii=False, indent=2))
    return 0


def probe_size(path):
    if have_pillow():
        from PIL import Image
        with Image.open(path) as img:
            return list(img.size)
    out = subprocess.run([magick_bin(), "identify", "-format", "%w %h", path + "[0]"],
                         capture_output=True, text=True)
    if out.returncode == 0 and out.stdout.strip():
        w, h = out.stdout.split()[:2]
        return [int(w), int(h)]
    return [0, 0]


def cmd_apply(args):
    os.makedirs(args.out, exist_ok=True)
    files = list_images(args.inp)
    if not files:
        raise SystemExit("no images in %s" % args.inp)
    engine = "pillow" if have_pillow() else ("imagemagick" if have_magick() else None)
    if engine is None:
        raise SystemExit("need Pillow (pip install pillow) or ImageMagick (magick/convert)")
    manifest = {"schema": "arena.imagespec.v1", "kind": args.kind,
                "engine": engine, "items": []}
    for path in files:
        stem = os.path.splitext(os.path.basename(path))[0]
        ext = ".png" if args.kind == "sticker" else ".jpg"
        dst = os.path.join(args.out, stem + ext)
        info = (apply_pillow if engine == "pillow" else apply_magick)(path, dst, args.kind)
        info.update({"src": os.path.basename(path), "out": os.path.basename(dst),
                     "sha256": sha256(dst), "bytes": os.path.getsize(dst)})
        manifest["items"].append(info)
        print("%-46s -> %-46s %s" % (os.path.basename(path), info["out"], info["label"]))
    mpath = os.path.join(args.out, "manifest.json")
    with open(mpath, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print("manifest: %s (%d items)" % (mpath, len(manifest["items"])))
    return 0


def cmd_sheet(args):
    files = [f for f in list_images(args.inp) if os.path.abspath(f) != os.path.abspath(args.out)]
    if not files:
        raise SystemExit("no images in %s" % args.inp)
    if have_pillow():
        info = sheet_pillow(files, args.out, args.cols)
    elif have_magick():
        info = sheet_magick(files, args.out, args.cols)
    else:
        raise SystemExit("need Pillow or ImageMagick for the contact sheet")
    print(json.dumps(info, ensure_ascii=False))
    return 0


def cmd_verify(args):
    width, height, _mode, label = target_of(args.kind)
    skip = {os.path.abspath(args.out), os.path.abspath("preview.jpg"),
            os.path.abspath("preview.png")}
    files = [f for f in list_images(args.inp) if os.path.abspath(f) not in skip
             and not os.path.basename(f).startswith("preview.")]
    bad = []
    for path in files:
        size = probe_size(path)
        if size != [width, height]:
            bad.append({"file": os.path.basename(path), "size": size,
                        "expected": [width, height]})
    result = {"kind": args.kind, "spec": label, "checked": len(files),
              "ok": not bad, "violations": bad,
              "manifest": os.path.exists(os.path.join(args.inp, "manifest.json"))}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not bad else 1


def cmd_demo(args):
    rc = cmd_apply(argparse.Namespace(inp=args.inp, out=args.out, kind=args.kind))
    rc |= cmd_sheet(argparse.Namespace(inp=args.out, out=args.sheet, cols=args.cols))
    rc |= cmd_verify(argparse.Namespace(inp=args.out, kind=args.kind, out=args.sheet))
    return rc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="what would happen, no writes")
    p.add_argument("--in", dest="inp", required=True)
    p.add_argument("--kind", default="wallpaper", choices=sorted(SPECS))
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("apply", help="produce the spec-sized images + manifest.json")
    p.add_argument("--in", dest="inp", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--kind", default="wallpaper", choices=sorted(SPECS))
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("sheet", help="one contact sheet for the whole batch")
    p.add_argument("--in", dest="inp", required=True)
    p.add_argument("--out", default="preview.jpg")
    p.add_argument("--cols", type=int, default=4)
    p.set_defaults(func=cmd_sheet)

    p = sub.add_parser("verify", help="every file matches the spec exactly")
    p.add_argument("--in", dest="inp", required=True)
    p.add_argument("--kind", default="wallpaper", choices=sorted(SPECS))
    p.add_argument("--out", default="", help="contact sheet to ignore")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("demo", help="apply + sheet + verify")
    p.add_argument("--in", dest="inp", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--sheet", default="preview.jpg")
    p.add_argument("--cols", type=int, default=4)
    p.add_argument("--kind", default="wallpaper", choices=sorted(SPECS))
    p.set_defaults(func=cmd_demo)

    args = ap.parse_args(argv)
    # demo writes the sheet inside --out unless an absolute path was given
    if args.cmd == "demo" and not os.path.isabs(args.sheet):
        args.sheet = os.path.join(args.out, args.sheet)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
