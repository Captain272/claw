#!/usr/bin/env python3
"""Build Claw's icon set from the brand logo.

Claw shipped with `un` — the unmute-dictation logo it was refactored out of —
in the Dock, the privacy list and the drag card. This turns the real logo into
every icon macOS asks for.

Source: resources/claw-logo.png  (the puppy mark; wordmark optional — it gets
cropped away, because "Claw" is unreadable at the 16px the privacy list uses).

Outputs:
  resources/icon.iconset/ -> resources/icon.icns   (app / Dock / privacy list)
  resources/menubar-icon.png                       (tray: black+alpha template)

Run:  .venv/bin/python voice-app/scripts/make-icon.py [path-to-logo.png]
Needs: Pillow + macOS `iconutil`.
"""
from PIL import Image, ImageDraw, ImageOps
import pathlib, subprocess, sys

RES = pathlib.Path(__file__).resolve().parent.parent / 'resources'
DEFAULT_SRC = RES / 'claw-logo.png'

PLATE = 1024
INSET, RADIUS = 96, 196   # Apple's squircle grid
MARK_FILL = 0.80          # fraction of the plate the mark occupies


def _bg(img: Image.Image) -> tuple:
    """The logo's own field colour, sampled from a corner.

    Read, never assumed: the brand mark exists as navy-on-white AND as
    cream-on-black. Hardcoding either one puts the wrong colour in the icon's
    corners and inverts the menu-bar silhouette.
    """
    return img.convert('RGB').getpixel((2, 2))


def load_mark(src: pathlib.Path) -> tuple:
    """Tight-crop the puppy mark. Returns (square RGBA mark, field colour).

    The lockup stacks the mark over the "Claw" wordmark. An app icon is square
    and gets drawn at 16px in the privacy list, where text turns to mud and
    steals scale from the face — so the wordmark is cropped away and the mark
    is auto-bounded (no magic pixel offsets to re-tune when the art changes).
    """
    img = Image.open(src).convert('RGBA')
    w, h = img.size
    bg = _bg(img)

    # The mark ends ~59% down; the wordmark's ascenders start ~62%. Cut between
    # them — go a hair lower and the "C" of "Claw" gets swept into the bounding
    # box below, dragging a stray curve into the icon's corner.
    band = img.crop((0, 0, w, int(h * 0.60)))
    rgb = band.convert('RGB')
    # Everything that isn't the field is the mark.
    diff = Image.new('L', band.size, 0)
    diff.putdata([255 if sum(abs(c - b) for c, b in zip(px, bg)) > 40 else 0
                  for px in rgb.getdata()])
    box = diff.getbbox()
    if box is None:
        raise SystemExit('could not find the mark — is the logo blank?')

    mark = img.crop(box)
    # Pad to a square on the logo's own field so nothing is distorted.
    side = max(mark.size)
    square = Image.new('RGBA', (side, side), bg + (255,))
    square.alpha_composite(mark, ((side - mark.width) // 2, (side - mark.height) // 2))
    return square.resize((PLATE, PLATE), Image.LANCZOS), bg


def app_icon(mark: Image.Image, bg: tuple) -> Image.Image:
    """Squircle the mark onto the logo's OWN field, inset per Apple's grid."""
    plate = Image.new('RGBA', (PLATE, PLATE), (0, 0, 0, 0))
    ImageDraw.Draw(plate).rounded_rectangle(
        [INSET, INSET, PLATE - INSET, PLATE - INSET], radius=RADIUS, fill=bg + (255,))

    span = int((PLATE - 2 * INSET) * MARK_FILL)
    inner = mark.resize((span, span), Image.LANCZOS)
    off = (PLATE - span) // 2
    plate.alpha_composite(inner, (off, off))

    mask = Image.new('L', (PLATE, PLATE), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [INSET, INSET, PLATE - INSET, PLATE - INSET], radius=RADIUS, fill=255)
    out = Image.new('RGBA', (PLATE, PLATE), (0, 0, 0, 0))
    out.paste(plate, (0, 0), mask)
    return out


def tray_icon(mark: Image.Image, bg: tuple) -> Image.Image:
    """Menu-bar template: pure black + alpha, so macOS inverts it for dark mode.

    The silhouette is "every pixel that ISN'T the field" — which works whether the
    puppy is dark-on-light or light-on-dark. Keying off luminance alone would
    silhouette the BACKGROUND on one of the two brand variants.
    """
    small = mark.resize((512, 512), Image.LANCZOS)
    rgb = small.convert('RGB')
    alpha = Image.new('L', small.size, 0)
    alpha.putdata([255 if sum(abs(c - b) for c, b in zip(px, bg)) > 60 else 0
                   for px in rgb.getdata()])
    out = Image.new('RGBA', small.size, (0, 0, 0, 0))
    out.putalpha(alpha)
    return out


def main() -> int:
    src = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SRC
    if not src.exists():
        print(f'logo not found: {src}\n'
              f'Save the Claw logo there (or pass a path) and re-run.', file=sys.stderr)
        return 1

    mark, bg = load_mark(src)
    icon = app_icon(mark, bg)

    iconset = RES / 'icon.iconset'
    iconset.mkdir(exist_ok=True)
    for size in (16, 32, 64, 128, 256, 512, 1024):
        icon.resize((size, size), Image.LANCZOS).save(iconset / f'icon_{size}x{size}.png')
        if size <= 512:   # @2x retina variants
            icon.resize((size * 2, size * 2), Image.LANCZOS).save(
                iconset / f'icon_{size}x{size}@2x.png')

    r = subprocess.run(['iconutil', '-c', 'icns', str(iconset), '-o', str(RES / 'icon.icns')],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print('iconutil failed:', r.stderr, file=sys.stderr)
        return 1

    tray_icon(mark, bg).save(RES / 'menubar-icon.png')
    print(f'wrote {RES / "icon.icns"} and {RES / "menubar-icon.png"} from {src.name}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
