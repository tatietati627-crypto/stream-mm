#!/usr/bin/env python3
"""Generate Android TV launcher icons and 320x180 Leanback banner from Kino+ assets."""

from __future__ import annotations

import argparse
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT.parent
RES_DIR = ROOT / "app" / "src" / "main" / "res"

MIPMAP_SIZES = {
    "mipmap-mdpi": 48,
    "mipmap-hdpi": 72,
    "mipmap-xhdpi": 96,
    "mipmap-xxhdpi": 144,
    "mipmap-xxxhdpi": 192,
}

ADAPTIVE_SIZES = {
    "mipmap-mdpi": 108,
    "mipmap-hdpi": 162,
    "mipmap-xhdpi": 216,
    "mipmap-xxhdpi": 324,
    "mipmap-xxxhdpi": 432,
}


def load_source_icon(theme: str) -> Image.Image:
    assets_dir = REPO_ROOT / "android-app" / "assets"
    icon_path = assets_dir / ("icon-dark.jpg" if theme == "dark" else "icon-light.jpg")
    if not icon_path.exists():
        # Clean programmatic fallback if assets folder was removed
        img = Image.new("RGBA", (512, 512), (0, 0, 0, 255))
        draw = ImageDraw.Draw(img)
        draw.ellipse((116, 116, 396, 396), fill=(238, 80, 135, 255))
        return img
    img = Image.open(icon_path).convert("RGBA")
    w, h = img.size
    side = max(w, h)
    canvas = Image.new("RGBA", (side, side), img.getpixel((0, 0)))
    canvas.paste(img, ((side - w) // 2, (side - h) // 2))
    return canvas.resize((1024, 1024), Image.Resampling.LANCZOS)


def make_adaptive_foreground(src_icon: Image.Image, out_size: int, dark: bool) -> Image.Image:
    fg = Image.new("RGBA", (out_size, out_size), (0, 0, 0, 0))
    gray = src_icon.convert("L")
    if dark:
        alpha = gray.point(lambda p: 0 if p < 24 else min(255, int((p - 24) * 1.18)))
        color = (255, 255, 255, 255)
    else:
        alpha = gray.point(lambda p: 0 if p > 232 else min(255, int((232 - p) * 1.18)))
        color = (17, 17, 20, 255)
    solid = Image.new("RGBA", src_icon.size, color)
    solid.putalpha(alpha)
    inner = int(out_size * 0.72)
    fg.alpha_composite(solid.resize((inner, inner), Image.Resampling.LANCZOS), ((out_size - inner) // 2, (out_size - inner) // 2))
    return fg


def make_round_icon(square_icon: Image.Image, out_size: int) -> Image.Image:
    resized = square_icon.resize((out_size, out_size), Image.Resampling.LANCZOS)
    mask = Image.new("L", (out_size, out_size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, out_size - 1, out_size - 1), fill=255)
    out = Image.new("RGBA", (out_size, out_size), (0, 0, 0, 0))
    out.paste(resized, (0, 0), mask)
    return out


def make_tv_banner(src_icon: Image.Image, width: int, height: int, dark: bool) -> Image.Image:
    bg_rgb = (8, 8, 12) if dark else (255, 255, 255)
    banner = Image.new("RGBA", (width, height), (*bg_rgb, 255))
    draw = ImageDraw.Draw(banner)

    # Subtle diagonal magenta glow accent on left/right bottom edge
    for x in range(width):
        t = x / max(1, width - 1)
        r = int(238 * (1 - t) + 139 * t)
        g = int(80 * (1 - t) + 92 * t)
        b = int(135 * (1 - t) + 246 * t)
        draw.line([(x, height - 6), (x, height)], fill=(r, g, b, 255))

    logo_size = int(height * 0.86)
    logo = src_icon.convert("RGB").resize((logo_size, logo_size), Image.Resampling.LANCZOS)
    banner.paste(logo, ((width - logo_size) // 2, (height - logo_size) // 2 - 2))
    return banner.convert("RGB")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--theme", choices=["dark", "light"], default="dark")
    args = parser.parse_args()

    use_dark = args.theme == "dark"
    src = load_source_icon(args.theme)
    bg_hex = "#000000" if use_dark else "#FFFFFF"

    for folder, size in MIPMAP_SIZES.items():
        out_dir = RES_DIR / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        src.resize((size, size), Image.Resampling.LANCZOS).save(out_dir / "ic_launcher.png")
        make_round_icon(src, size).save(out_dir / "ic_launcher_round.png")

    for folder, size in ADAPTIVE_SIZES.items():
        out_dir = RES_DIR / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        make_adaptive_foreground(src, size, dark=use_dark).save(out_dir / "ic_launcher_foreground.png")

    anydpi = RES_DIR / "mipmap-anydpi-v26"
    anydpi.mkdir(parents=True, exist_ok=True)
    adaptive_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '    <background android:drawable="@color/ic_launcher_background" />\n'
        '    <foreground android:drawable="@mipmap/ic_launcher_foreground" />\n'
        '</adaptive-icon>\n'
    )
    (anydpi / "ic_launcher.xml").write_text(adaptive_xml, encoding="utf-8")
    (anydpi / "ic_launcher_round.xml").write_text(adaptive_xml, encoding="utf-8")

    values_dir = RES_DIR / "values"
    values_dir.mkdir(parents=True, exist_ok=True)
    (values_dir / "ic_launcher_background.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<resources>\n'
        f'    <color name="ic_launcher_background">{bg_hex}</color>\n'
        '</resources>\n',
        encoding="utf-8",
    )

    for folder, (w, h) in {
        "drawable": (320, 180),
        "drawable-xhdpi": (640, 360),
    }.items():
        out_dir = RES_DIR / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        make_tv_banner(src, w, h, dark=use_dark).save(out_dir / "tv_banner.png")

    print(f"Generated Kino+ TV icons and Leanback banner (theme={args.theme}).")


if __name__ == "__main__":
    main()
