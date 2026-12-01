r"""Render the Methyl Wallet icon with Python + Pillow.

Run with .venv\Scripts\python.exe -B make_icon.py from this directory.
All outputs are confined to the directory containing this script.
Pillow is the only dependency. No network access is used.
"""

from __future__ import annotations

import io
import math
from pathlib import Path
import struct

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont


ROOT = Path(__file__).resolve().parent
SIZE = 1024
SS = 4
ANGLE = 35.0
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


def output(name: str) -> Path:
    path = (ROOT / name).resolve()
    if path.parent != ROOT:
        raise ValueError("Output must stay alongside make_icon.py")
    return path


def background() -> Image.Image:
    """Quiet graphite tile; gradients are smooth and deliberately low contrast."""
    data = bytearray(SIZE * SIZE * 4)
    for y in range(SIZE):
        for x in range(SIZE):
            glow = math.exp(-(((x - 340) / 650) ** 2 + ((y - 240) / 700) ** 2))
            k = (y * SIZE + x) * 4
            data[k:k + 4] = bytes((round(9 + 9 * glow), round(9 + 9 * glow),
                                   round(14 + 12 * glow), 255))
    tile = Image.frombytes("RGBA", (SIZE, SIZE), bytes(data))
    tile = tile.resize((SIZE * SS, SIZE * SS), Image.Resampling.BICUBIC)
    mask = Image.new("L", tile.size)
    d = ImageDraw.Draw(mask)
    d.rounded_rectangle((1 * SS, 1 * SS, 1023 * SS - 1, 1023 * SS - 1),
                        radius=222 * SS, fill=255)
    tile.putalpha(mask)
    return tile


def capsule() -> Image.Image:
    """Analytically shade a capsule surface before rotating and supersampling."""
    length, diameter = 824.0, 330.0
    radius = diameter / 2
    straight = length / 2 - radius
    pad = 12
    w, h = round((length + 2 * pad) * SS), round((diameter + 2 * pad) * SS)
    pixels = bytearray(w * h * 4)
    xvalues = [(px + 0.5) / SS - w / (2 * SS) for px in range(w)]
    for py in range(h):
        y = (py + 0.5) / SS - h / (2 * SS)
        yn = y / radius
        yn2 = yn * yn
        if yn2 >= 1:
            continue
        for px, x in enumerate(xvalues):
            # The cap sits just over the white body, like two interlocking shells.
            seam = -8.0 + 5.0 * (1.0 - yn2)
            red = x >= seam
            shell_radius = radius if red else radius - 2.5
            end_x = max(-straight, min(straight, x))
            dx = x - end_x
            z2 = shell_radius * shell_radius - dx * dx - y * y
            if z2 <= 0:
                continue
            nx, ny = dx / shell_radius, y / shell_radius
            nz = math.sqrt(z2) / shell_radius
            diffuse = max(0.0, -0.24 * nx - 0.54 * ny + 0.806 * nz)
            shade = 0.64 + 0.36 * diffuse
            base = (244, 39, 57) if red else (250, 251, 255)
            color = [v * shade for v in base]

            # A broad softbox and a narrow, rounded specular reflection.
            broad = 0.115 * math.exp(-((ny + 0.38) / 0.41) ** 2
                                     - (nx / 0.80) ** 2)
            spec = 0.39 * math.exp(-((ny + 0.53) / 0.092) ** 2
                                   - (nx / 0.56) ** 2)
            end_fade = math.exp(-(abs(x + 24) / 365) ** 8)
            reflection = (broad + spec) * end_fade
            color = [v + (255 - v) * reflection for v in color]

            # Subtle lower bounce gives the dark red edge a clean silhouette.
            bounce = 0.05 * math.exp(-((ny - 0.78) / 0.12) ** 2)
            color = [v + (target - v) * bounce for v, target in
                     zip(color, (255, 170, 179) if red else (227, 233, 255))]

            # Very thin cap seam; it stays crisp without becoming a black stripe.
            distance = x - seam
            if -3.2 < distance < 0:
                shade_edge = 0.15 * math.exp(-((distance + 0.8) / 1.5) ** 2)
                color = [v * (1 - shade_edge) for v in color]
            elif 0 <= distance < 2.1:
                rim = 0.13 * (1 - distance / 2.1) * (0.4 + 0.6 * nz)
                color = [v + (255 - v) * rim for v in color]

            k = (py * w + px) * 4
            pixels[k:k + 4] = bytes((*[max(0, min(255, round(v))) for v in color], 255))

    pill = Image.frombytes("RGBA", (w, h), bytes(pixels))

    # Quiet embossed lettering on the white shell, aligned with its long axis.
    font_candidates = (
        Path("C:/Windows/Fonts/segoeuisb.ttf"),
        Path("C:/Windows/Fonts/segoeuib.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    )
    font_path = next((p for p in font_candidates if p.is_file()), None)
    font = (ImageFont.truetype(str(font_path), 48 * SS) if font_path
            else ImageFont.load_default(size=48 * SS))
    letters = Image.new("RGBA", pill.size)
    d = ImageDraw.Draw(letters)
    center = (w / 2 - 160 * SS, h / 2 + 11 * SS)
    d.text((center[0] + 0.6 * SS, center[1] + 1.0 * SS), "MPH", font=font,
           fill=(255, 255, 255, 130), anchor="mm", stroke_width=0)
    d.text(center, "MPH", font=font, fill=(93, 101, 116, 95), anchor="mm")
    pill = Image.alpha_composite(pill, letters)
    return pill.rotate(ANGLE, resample=Image.Resampling.BICUBIC, expand=True)


def render() -> Image.Image:
    tile = background()
    pill = capsule()
    xy = ((tile.width - pill.width) // 2, (tile.height - pill.height) // 2 - 7 * SS)
    silhouette = Image.new("L", tile.size)
    silhouette.paste(pill.getchannel("A"), xy)

    # Two short shadows establish depth without adding a halo or busy background.
    for blur, offset, opacity in ((24, 22, 105), (6, 8, 100)):
        shifted = Image.new("L", tile.size)
        shifted.paste(silhouette, (0, offset * SS))
        shadow_alpha = shifted.filter(ImageFilter.GaussianBlur(blur * SS))
        shadow_alpha = shadow_alpha.point(lambda a: round(a * opacity / 255))
        shadow_alpha = ImageChops.multiply(shadow_alpha, tile.getchannel("A"))
        shadow = Image.new("RGBA", tile.size, (0, 0, 0, 0))
        shadow.putalpha(shadow_alpha)
        tile = Image.alpha_composite(tile, shadow)
    tile.alpha_composite(pill, xy)
    return tile.resize((SIZE, SIZE), Image.Resampling.LANCZOS)


def write_ico(frames: dict[int, Image.Image]) -> None:
    """Keep the inspected PNG frames byte-for-byte identical inside the ICO."""
    blobs = []
    entries = []
    offset = 6 + 16 * len(ICO_SIZES)
    for size in ICO_SIZES:
        buffer = io.BytesIO()
        frames[size].save(buffer, format="PNG", optimize=True)
        blob = buffer.getvalue()
        side = 0 if size == 256 else size
        entries.append(struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(blob), offset))
        blobs.append(blob)
        offset += len(blob)
    output("icon.ico").write_bytes(struct.pack("<HHH", 0, 1, len(entries))
                                   + b"".join(entries) + b"".join(blobs))


def main() -> None:
    image = render()
    image.save(output("icon_1024.png"), optimize=True)
    frames = {size: image.resize((size, size), Image.Resampling.LANCZOS)
              for size in ICO_SIZES}
    for size in (16, 32):
        frames[size].save(output(f"icon_{size}.png"), optimize=True)
    write_ico(frames)
    print("Rendered:", output("icon_1024.png"))
    print("ICO frames:", ", ".join(str(s) for s in ICO_SIZES))


if __name__ == "__main__":
    main()
