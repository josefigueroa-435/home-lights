"""Draws homelights.ico (a light bulb on the app's blue). Run once: python tools/make_icon.py"""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "homelights.ico"


def draw(size=256):
    s = size / 256
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([8 * s, 8 * s, 248 * s, 248 * s], radius=52 * s, fill=(26, 26, 25, 255))
    # glow
    d.ellipse([58 * s, 30 * s, 198 * s, 170 * s], fill=(250, 178, 25, 60))
    # bulb glass
    d.ellipse([74 * s, 44 * s, 182 * s, 152 * s], fill=(255, 214, 92, 255))
    d.polygon([(96 * s, 136 * s), (160 * s, 136 * s), (150 * s, 172 * s), (106 * s, 172 * s)],
              fill=(255, 214, 92, 255))
    # base
    for i, y in enumerate((176, 194, 212)):
        w = 22 if i < 2 else 14
        d.rounded_rectangle([(128 - w) * s, y * s, (128 + w) * s, (y + 12) * s], radius=5 * s,
                            fill=(198, 197, 190, 255))
    # filament
    d.line([(112 * s, 112 * s), (122 * s, 96 * s), (134 * s, 112 * s), (144 * s, 96 * s)],
           fill=(201, 120, 0, 255), width=max(1, int(6 * s)), joint="curve")
    return im


if __name__ == "__main__":
    big = draw(256)
    big.save(OUT, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote", OUT)
