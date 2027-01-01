#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow", "resvg-py"]
# ///
"""Draw the pictures `/v4/app-icons` serves and the portal's previews from the app's icons, on a Mac
with Xcode 26 or later:

    uv run scripts/render_app_icons.py <tigerduck-app checkout>

Each icon in the app's `swift/AppIcons/` gives `server/app_home/app_icons/<name>/`:

- `rounded.png`: the icon in the shape iOS cuts it to.
- `full.png`: the square artwork the icon is cut from.

An icon that has its pictures keeps them: TigerDuck and TigerDuckChristmas show a whole figure in
`full.png`, which the app's layers no longer hold. Delete a folder to draw its icon again.
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import resvg_py
from PIL import Image, ImageCms

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "server" / "app_home" / "app_icons"
PREVIEWS = ROOT / "portal" / "web" / "src" / "assets" / "app-icons"
SIZE = 1024
PREVIEW_SIZE = 128
# The app draws every layer this far past each side of the canvas.
BLEED = 80


def rounded(document: Path) -> Image.Image:
    developer = subprocess.run(["xcode-select", "-p"], capture_output=True, text=True, check=True).stdout.strip()
    ictool = Path(developer).parent / "Applications/Icon Composer.app/Contents/Executables/ictool"
    with tempfile.TemporaryDirectory() as folder:
        export = Path(folder) / "icon.png"
        subprocess.run(
            [ictool, document, "--export-image", "--output-file", export, "--platform", "iOS",
             "--rendition", "Default", "--width", str(SIZE), "--height", str(SIZE), "--scale", "1"],
            check=True, stdout=subprocess.DEVNULL,
        )  # fmt: skip
        image = Image.open(export).convert("RGBA")
    display_p3 = ImageCms.ImageCmsProfile(io.BytesIO(image.info["icc_profile"]))
    return ImageCms.profileToProfile(image, display_p3, ImageCms.createProfile("sRGB"))


def filled(fill: dict, side: int) -> Image.Image:
    """The color, or the gradient from top to bottom, a document has behind its layers."""
    colors = fill.get("linear-gradient") or [fill["solid"]] * 2
    top, bottom = (
        Image.new("RGBA", (side, side), tuple(round(float(part) * 255) for part in color.split(":")[1].split(",")))
        for color in colors
    )
    return Image.composite(bottom, top, Image.linear_gradient("L").resize((side, side)))


def full(document: Path) -> Image.Image:
    icon = json.loads((document / "icon.json").read_text(encoding="utf-8"))
    drawn = filled(icon["fill"], SIZE + 2 * BLEED)
    for group in reversed(icon["groups"]):
        for layer in reversed(group["layers"]):
            svg = (document / "Assets" / layer["image-name"]).read_text(encoding="utf-8")
            image = Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg)))).convert("RGBA")
            drawn.alpha_composite(image)
    return drawn.crop((BLEED, BLEED, BLEED + SIZE, BLEED + SIZE))


def save(name: str, cut: Image.Image, artwork: Image.Image) -> None:
    folder = OUTPUT / name
    if (folder / "full.png").exists():
        return
    folder.mkdir(parents=True, exist_ok=True)
    cut.save(folder / "rounded.png", optimize=True, icc_profile=None)
    artwork.save(folder / "full.png", optimize=True, icc_profile=None)
    print(f"rendered {name}")


def main() -> None:
    icons = Path(sys.argv[1]) / "swift" / "AppIcons"
    if not (icons / "Previews.xcassets").is_dir():
        sys.exit(f"error: no {icons / 'Previews.xcassets'}")
    shape = None
    for document in sorted(icons.glob("*.icon")):
        cut = rounded(document)
        shape = cut.getchannel("A")
        save(document.stem, cut, full(document))
    for picture in sorted(icons.glob("Flat.xcassets/*.appiconset/*.png")):
        artwork = Image.open(picture).convert("RGB")
        cut = artwork.convert("RGBA")
        cut.putalpha(shape)
        save(picture.stem, cut, artwork)
    shutil.rmtree(PREVIEWS)
    PREVIEWS.mkdir()
    for path in icons.glob("Previews.xcassets/*.imageset/*.png"):
        preview = Image.open(path)
        small = preview.convert("RGBA").resize((PREVIEW_SIZE, PREVIEW_SIZE), Image.Resampling.LANCZOS)
        small.save(PREVIEWS / path.name, optimize=True, icc_profile=preview.info.get("icc_profile"))


if __name__ == "__main__":
    main()
