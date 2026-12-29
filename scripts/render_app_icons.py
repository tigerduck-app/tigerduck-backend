#!/usr/bin/env python3
"""Draw the pictures `/v4/app-icons` serves from the app's Icon Composer documents, on a Mac with
Xcode 26 or later:

    uv run --no-project --with pillow python scripts/render_app_icons.py <tigerduck-app checkout>

Each document in the app's `swift/AppIcons/` gives `server/app_home/app_icons/<name>/`:

- `rounded.png`: the icon in the shape iOS cuts it to.
- `full.png`: the artwork the icon is cut from, without its background.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageChops, ImageCms, ImageDraw, ImageFilter

OUTPUT = Path(__file__).resolve().parents[1] / "server" / "app_home" / "app_icons"
SIZE = 1024
BLACK = 24
WHITE = 245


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


def cut_out(image: Image.Image) -> Image.Image:
    """Artwork drawn on black, on a clear background. Its edge pixels are blends with that black."""
    red, green, blue = image.split()
    light = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    black = light.point(lambda v: 255 if v <= BLACK else 0)
    edge = black.filter(ImageFilter.MaxFilter(7))
    solid = light.filter(ImageFilter.MaxFilter(9))
    result = image.convert("RGBA")
    pixels, clear, near, own, full = (i.load() for i in (result, black, edge, light, solid))
    for y in range(image.height):
        for x in range(image.width):
            if not near[x, y]:
                continue
            share = 0 if clear[x, y] or not own[x, y] else own[x, y] / full[x, y]
            if share == 0:
                pixels[x, y] = (0, 0, 0, 0)
            elif share < 1:
                pixels[x, y] = (*(min(255, round(c / share)) for c in pixels[x, y][:3]), round(255 * share))
    return result


def without_rim(layer: Image.Image) -> Image.Image:
    """The lowest of several layers fills the canvas, up to a thin rim of the white it was drawn on."""
    red, green, blue, alpha = layer.split()
    white = ImageChops.darker(ImageChops.darker(red, green), blue).point(lambda v: 255 if v > WHITE else 0)
    outside = Image.new("L", (layer.width + 2, layer.height + 2), 255)
    outside.paste(ImageChops.lighter(white, alpha.point(lambda v: 0 if v else 255)), (1, 1))
    ImageDraw.floodfill(outside, (0, 0), 128)
    rim = outside.crop((1, 1, layer.width + 1, layer.height + 1)).point(lambda v: 255 if v == 128 else 0)
    cut = layer.copy()
    cut.putalpha(ImageChops.subtract(alpha, rim))
    return cut


def full(document: Path) -> Image.Image:
    """The icon enlarges a document's only layer, so that one is taken as it was drawn. Several layers
    are one drawing in parts, stacked as the icon stacks them."""
    layers = [
        layer
        for group in json.loads((document / "icon.json").read_text(encoding="utf-8"))["groups"]
        for layer in group["layers"]
        if not layer.get("hidden") and not layer["name"].endswith("_background")
    ]
    images = [Image.open(document / "Assets" / layer["image-name"]) for layer in layers]
    if len(layers) == 1:
        image = images[0].convert("RGBA") if "A" in images[0].getbands() else cut_out(images[0])
        return image.resize((SIZE, SIZE), Image.Resampling.LANCZOS)
    images[-1] = without_rim(images[-1])
    drawn = Image.new("RGBA", (SIZE, SIZE))
    for layer, image in reversed(list(zip(layers, images, strict=True))):
        moved = layer.get("position", {}).get("translation-in-points", [0, 0])
        placed = Image.new("RGBA", drawn.size)
        placed.paste(image, tuple(map(round, moved)))
        drawn.alpha_composite(placed)
    return drawn


def main() -> None:
    for document in sorted((Path(sys.argv[1]) / "swift" / "AppIcons").glob("*.icon")):
        folder = OUTPUT / document.stem
        folder.mkdir(parents=True, exist_ok=True)
        rounded(document).save(folder / "rounded.png", optimize=True, icc_profile=None)
        full(document).save(folder / "full.png", optimize=True, icc_profile=None)
        print(f"rendered {document.stem}")


if __name__ == "__main__":
    main()
