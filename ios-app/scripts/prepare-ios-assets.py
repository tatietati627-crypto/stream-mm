#!/usr/bin/env python3
"""Prepares Kino+ iOS AppIcon (1024x1024 RGB PNG, no alpha) from existing app assets."""
import argparse
import os
import sys

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--theme", choices=["dark", "light"], default="dark")
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    ios_root = os.path.dirname(script_dir)
    repo_root = os.path.dirname(ios_root)

    src_name = "icon-dark.jpg" if args.theme == "dark" else "icon-light.jpg"
    src_path = os.path.join(repo_root, "android-app", "assets", src_name)
    out_dir = os.path.join(ios_root, "KinoPlus", "Assets.xcassets", "AppIcon.appiconset")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "icon-1024.png")

    if not os.path.isfile(src_path):
        print(f"ERROR: Icon source not found: {src_path}", file=sys.stderr)
        sys.exit(1)

    from PIL import Image
    img = Image.open(src_path).convert("RGB")
    if img.size != (1024, 1024):
        w, h = img.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        img = img.crop((left, top, left + side, top + side))
        img = img.resize((1024, 1024), Image.LANCZOS)
    img.save(out_path, "PNG")
    print(f"Generated {out_path} ({img.size[0]}x{img.size[1]}, RGB)")

if __name__ == "__main__":
    main()
