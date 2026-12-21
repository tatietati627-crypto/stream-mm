#!/usr/bin/env python3
"""Generate Android launcher icons (adaptive + round + monochrome) and light/dark splash screens."""

from __future__ import annotations

import argparse
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "assets"
ANDROID_RES = ROOT / "android" / "app" / "src" / "main" / "res"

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


def load_square_icon(path: Path, size: int = 1024) -> Image.Image:
    img = Image.open(path).convert("RGBA")
    w, h = img.size
    side = max(w, h)
    canvas = Image.new("RGBA", (side, side), img.getpixel((0, 0)))
    canvas.paste(img, ((side - w) // 2, (side - h) // 2))
    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def make_adaptive_foreground(src_icon: Image.Image, out_size: int, dark: bool) -> Image.Image:
    """Keep the Kino+ wordmark comfortably inside the 66% adaptive icon safe zone."""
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
    resized = solid.resize((inner, inner), Image.Resampling.LANCZOS)
    offset = (out_size - inner) // 2
    fg.alpha_composite(resized, (offset, offset))
    return fg


def make_monochrome_foreground(src_icon: Image.Image, out_size: int, dark: bool) -> Image.Image:
    fg = Image.new("RGBA", (out_size, out_size), (0, 0, 0, 0))
    gray = src_icon.convert("L")
    if dark:
        alpha = gray.point(lambda p: 0 if p < 28 else min(255, int((p - 28) * 1.25)))
    else:
        alpha = gray.point(lambda p: 0 if p > 228 else min(255, int((228 - p) * 1.25)))
    solid = Image.new("RGBA", src_icon.size, (255, 255, 255, 255))
    solid.putalpha(alpha)
    inner = int(out_size * 0.68)
    resized = solid.resize((inner, inner), Image.Resampling.LANCZOS)
    offset = (out_size - inner) // 2
    fg.alpha_composite(resized, (offset, offset))
    return fg


def make_round_icon(square_icon: Image.Image, out_size: int) -> Image.Image:
    resized = square_icon.resize((out_size, out_size), Image.Resampling.LANCZOS)
    mask = Image.new("L", (out_size, out_size), 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((0, 0, out_size - 1, out_size - 1), fill=255)
    out = Image.new("RGBA", (out_size, out_size), (0, 0, 0, 0))
    out.paste(resized, (0, 0), mask)
    return out


def make_splash(src_icon: Image.Image, width: int, height: int, bg_rgb: tuple[int, int, int]) -> Image.Image:
    canvas = Image.new("RGB", (width, height), bg_rgb)
    logo_size = int(min(width, height) * 0.56)
    logo = src_icon.convert("RGB").resize((logo_size, logo_size), Image.Resampling.LANCZOS)
    canvas.paste(logo, ((width - logo_size) // 2, (height - logo_size) // 2))
    return canvas


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--theme", choices=["dark", "light"], default="dark")
    args = parser.parse_args()

    dark_path = ASSETS_DIR / "icon-dark.jpg"
    light_path = ASSETS_DIR / "icon-light.jpg"
    if not dark_path.exists() or not light_path.exists():
        raise FileNotFoundError("Missing android-app/assets/icon-dark.jpg or icon-light.jpg")

    dark_icon = load_square_icon(dark_path)
    light_icon = load_square_icon(light_path)

    use_dark = args.theme == "dark"
    active_icon = dark_icon if use_dark else light_icon
    bg_hex = "#000000" if use_dark else "#FFFFFF"

    for folder, size in MIPMAP_SIZES.items():
        out_dir = ANDROID_RES / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        active_icon.resize((size, size), Image.Resampling.LANCZOS).save(out_dir / "ic_launcher.png")
        make_round_icon(active_icon, size).save(out_dir / "ic_launcher_round.png")

    for folder, size in ADAPTIVE_SIZES.items():
        out_dir = ANDROID_RES / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        make_adaptive_foreground(active_icon, size, dark=use_dark).save(out_dir / "ic_launcher_foreground.png")
        make_monochrome_foreground(active_icon, size, dark=use_dark).save(out_dir / "ic_launcher_monochrome.png")

    drawable_dir = ANDROID_RES / "drawable"
    drawable_dir.mkdir(parents=True, exist_ok=True)
    make_monochrome_foreground(active_icon, 96, dark=use_dark).save(drawable_dir / "ic_stat_kino.png")

    anydpi = ANDROID_RES / "mipmap-anydpi-v26"
    anydpi.mkdir(parents=True, exist_ok=True)
    adaptive_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '    <background android:drawable="@color/ic_launcher_background" />\n'
        '    <foreground android:drawable="@mipmap/ic_launcher_foreground" />\n'
        '    <monochrome android:drawable="@mipmap/ic_launcher_monochrome" />\n'
        '</adaptive-icon>\n'
    )
    (anydpi / "ic_launcher.xml").write_text(adaptive_xml, encoding="utf-8")
    (anydpi / "ic_launcher_round.xml").write_text(adaptive_xml, encoding="utf-8")

    values_dir = ANDROID_RES / "values"
    values_dir.mkdir(parents=True, exist_ok=True)
    (values_dir / "ic_launcher_background.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<resources>\n'
        f'    <color name="ic_launcher_background">{bg_hex}</color>\n'
        '</resources>\n',
        encoding="utf-8",
    )

    splash_specs = [
        ("drawable", 1080, 1920, light_icon, (255, 255, 255)),
        ("drawable-night", 1080, 1920, dark_icon, (0, 0, 0)),
        ("drawable-land", 1920, 1080, light_icon, (255, 255, 255)),
        ("drawable-land-night", 1920, 1080, dark_icon, (0, 0, 0)),
        ("drawable-port-mdpi", 320, 480, light_icon, (255, 255, 255)),
        ("drawable-port-hdpi", 480, 800, light_icon, (255, 255, 255)),
        ("drawable-port-xhdpi", 720, 1280, light_icon, (255, 255, 255)),
        ("drawable-port-xxhdpi", 960, 1600, light_icon, (255, 255, 255)),
        ("drawable-port-xxxhdpi", 1280, 1920, light_icon, (255, 255, 255)),
        ("drawable-port-night-xxxhdpi", 1280, 1920, dark_icon, (0, 0, 0)),
    ]
    for folder, w, h, icon, bg in splash_specs:
        out_dir = ANDROID_RES / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        make_splash(icon, w, h, bg).save(out_dir / "splash.png")

    print(f"Generated Android icons (theme={args.theme}) and light/dark splash screens.")


if __name__ == "__main__":
    main()
