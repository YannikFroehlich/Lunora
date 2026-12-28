"""Builds the dev instance's app icons (app/static/img/dev/) from the production ones in
app/static/img/: a red "DEV" badge at the bottom of the large icons, a red dot on the favicons,
which are too small for text. Also the icon of the Android app "Lunora-Dev" (android/src/dev/). Rerun after changing the production icons:

    python scripts/make-dev-icons.py [path/to/bold-font.ttf]
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "app" / "static" / "img"
TARGET = SOURCE / "dev"
ANDROID_ICON = Path("res") / "drawable-nodpi" / "icon.png"
BADGE = (229, 72, 77, 255)
TEXT = (255, 255, 255, 255)
OUTLINE = (29, 25, 20, 255)
FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]


def bold_font(size):
    for path in sys.argv[1:] + FONTS:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    raise SystemExit("No bold font found; pass the path of a bold .ttf file.")


def with_badge(image, visible=1):
    """A pill reading DEV across the lower middle, inside the maskable safe zone. `visible` is the
    share of the icon's width that is shown at all: Android cuts the outer third off."""
    image = image.convert("RGBA")
    size = image.width * visible
    edge = (image.width - size) / 2
    draw = ImageDraw.Draw(image)
    width, height = size * 0.5, size * 0.19
    left, top = edge + (size - width) / 2, edge + size * 0.665
    box = (left, top, left + width, top + height)
    draw.rounded_rectangle(
        box, radius=height / 2, fill=BADGE, outline=OUTLINE, width=max(1, round(size * 0.016))
    )
    font = bold_font(round(height * 0.62))
    draw.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), "DEV", font=font, fill=TEXT, anchor="mm")
    return image


def with_dot(image):
    """A red dot in the lower right corner, for icons too small to read a word."""
    image = image.convert("RGBA")
    size = image.width
    draw = ImageDraw.Draw(image)
    radius = size * 0.24
    centre = size - radius - 0.5
    draw.ellipse(
        (centre - radius, centre - radius, centre + radius, centre + radius),
        fill=BADGE,
        outline=OUTLINE,
        width=max(1, round(size / 16)),
    )
    return image


def main():
    TARGET.mkdir(exist_ok=True)
    for name in ("icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png"):
        with_badge(Image.open(SOURCE / name)).save(TARGET / name, optimize=True)
    for name in ("favicon-16.png", "favicon-32.png"):
        with_dot(Image.open(SOURCE / name)).save(TARGET / name, optimize=True)
    with_dot(Image.open(SOURCE / "favicon-32.png").resize((48, 48), Image.LANCZOS)).save(
        TARGET / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)]
    )
    android = ROOT / "android" / "src"
    (android / "dev" / ANDROID_ICON).parent.mkdir(parents=True, exist_ok=True)
    with_badge(Image.open(android / "main" / ANDROID_ICON), visible=2 / 3).save(
        android / "dev" / ANDROID_ICON, optimize=True
    )


if __name__ == "__main__":
    main()
