"""Build the SalesTC USA->Nigeria campaign posters.

The background is drawn locally (no external image service needed) and the
exact contact details are rendered with a real font so they stay readable and
spelled correctly. Two compositions are produced:

  * 1080x1350 portrait  - stories / link previews
  * 1080x1080 square    - Instagram / Facebook feed
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BASE = Path(__file__).resolve().parent.parent
ASSETS = BASE / "static" / "assets"
OUT_PORTRAIT = ASSETS / "salesatintlogistics-campaign-poster.png"
OUT_SQUARE = ASSETS / "salesatintlogistics-campaign-poster-square.png"

AMBER = "#F4B740"
WHITE = "#F3F7FA"
MUTED = "#B9C6D8"

FONT_DIR = Path("/usr/share/fonts/truetype/inter-zorin-os")
FALLBACK_DIR = Path("/usr/share/fonts/truetype/dejavu")


def font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont:
    name = "Inter-Bold.ttf" if bold else "Inter-Regular.ttf"
    fallback = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for path in (FONT_DIR / name, FALLBACK_DIR / fallback):
        if path.exists():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


def rounded(draw: ImageDraw.ImageDraw, box, radius: int, fill, outline=None, width=1):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def make_base(w: int, h: int) -> Image.Image:
    """Text-free branded background sized for the given canvas."""
    image = Image.new("RGB", (w, h), "#0B1F2A")
    draw = ImageDraw.Draw(image, "RGBA")

    top, bottom = (11, 31, 42), (14, 45, 51)
    for y in range(h):
        t = y / h
        color = tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        draw.line([(0, y), (w, y)], fill=(*color, 255))

    step = round(w * 0.083)
    for x in range(0, w, step):
        draw.line([(x, 0), (x, h)], fill=(120, 180, 185, 12), width=1)
    for y in range(0, h, step):
        draw.line([(0, y), (w, y)], fill=(120, 180, 185, 12), width=1)

    glow_x, glow_y, glow_r = round(w * 0.78), round(h * 0.19), round(w * 0.24)
    for r in range(glow_r, 0, -20):
        alpha = int(9 * (1 - r / glow_r))
        draw.ellipse(
            (glow_x - r, glow_y - r, glow_x + r, glow_y + r),
            fill=(244, 183, 64, max(alpha, 1)),
        )

    def curve(p0, p1, p2, steps=60):
        pts = []
        for i in range(steps + 1):
            t = i / steps
            x = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t**2 * p2[0]
            y = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t**2 * p2[1]
            pts.append((round(x), round(y)))
        return pts

    arcs = [
        ((round(w * 0.10), round(h * 0.25)), (round(w * 0.48), round(h * 0.09)), (round(w * 0.91), round(h * 0.35))),
        ((round(w * 0.11), round(h * 0.30)), (round(w * 0.52), round(h * 0.17)), (round(w * 0.90), round(h * 0.41))),
    ]
    for p0, p1, p2 in arcs:
        pts = curve(p0, p1, p2)
        draw.line(pts, fill=(88, 179, 165, 110), width=3, joint="curve")
        for i in range(8, len(pts), 14):
            x, y = pts[i]
            d = round(w * 0.0037)
            draw.ellipse((x - d, y - d, x + d, y + d), fill=(244, 183, 64, 190))

    # Car-carrier ship silhouette in the upper part of the canvas.
    hull_y0, hull_y1 = round(h * 0.28), round(h * 0.42)
    hull = [
        (round(w * 0.52), hull_y0),
        (round(w * 0.93), hull_y0),
        (round(w * 0.89), hull_y1),
        (round(w * 0.57), hull_y1),
    ]
    draw.polygon(hull, fill=(18, 49, 59, 255), outline=(42, 90, 99, 255))
    deck_y = round(h * 0.22)
    for i in range(7):
        x = round(w * 0.55) + i * round(w * 0.05)
        draw.rectangle(
            (x, deck_y, x + round(w * 0.04), hull_y0 - 5),
            fill=(22, 58, 68, 255),
            outline=(45, 96, 105, 255),
        )
    car_y = round(h * 0.26)
    for i in range(4):
        x = round(w * 0.575) + i * round(w * 0.083)
        cw = round(w * 0.059)
        draw.rounded_rectangle(
            (x, car_y, x + cw, round(h * 0.355)), radius=round(w * 0.007), fill=(28, 72, 82, 255)
        )
        d = round(w * 0.013)
        draw.ellipse((x + round(cw * 0.16), round(h * 0.35) - d, x + round(cw * 0.16) + 2 * d, round(h * 0.35) + d), fill=(10, 24, 30, 255))
        draw.ellipse((x + round(cw * 0.66), round(h * 0.35) - d, x + round(cw * 0.66) + 2 * d, round(h * 0.35) + d), fill=(10, 24, 30, 255))
    return image


def shade_bottom(image: Image.Image, start: float = 0.28) -> Image.Image:
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for y in range(image.height):
        t = max(0.0, min(1.0, (y / image.height - start) / (1 - start)))
        alpha = int(205 * (t**1.4))
        draw.line([(0, y), (image.width, y)], fill=(8, 14, 20, alpha))
    return Image.alpha_composite(image.convert("RGBA"), overlay)


def render(path: Path, w: int, h: int, layout: dict) -> None:
    image = shade_bottom(make_base(w, h)).convert("RGB")
    draw = ImageDraw.Draw(image, "RGBA")
    m = layout["margin"]

    chip_font = font(layout["chip_font"], bold=True)
    chip_text = "salesatintlogistics"
    chip_w = draw.textbbox((0, 0), chip_text, font=chip_font)[2] + 44
    chip_y = layout["chip_y"]
    rounded(
        draw,
        (m, chip_y, m + chip_w, chip_y + 54),
        27,
        (14, 23, 32, 215),
    )
    draw.text((m + 22, chip_y + 12), chip_text, font=chip_font, fill=AMBER)

    big = font(layout["title_font"], bold=True)
    tx, ty = layout["title_y"]
    draw.text((tx, ty), "USA VEHICLES", font=big, fill=WHITE)
    draw.text((tx, ty + layout["title_gap"]), "→ NIGERIA", font=big, fill=AMBER)

    sub = font(layout["sub_font"])
    sy = layout["sub_y"]
    draw.text((m, sy), "Door-to-door vehicle shipping", font=sub, fill=MUTED)

    dx, dy, dw = layout["divider"]
    draw.rounded_rectangle((dx, dy, dx + dw, dy + layout["divider_h"]), radius=3, fill=AMBER)

    bullet = font(layout["bullet_font"])
    bx, by, gap = layout["bullets"]
    for i, line in enumerate(
        [
            "Cars • SUVs • Trucks • Buses",
            "RoRo & container options",
            "Pickup, loading & delivery updates",
        ]
    ):
        y = by + i * gap
        dot = layout["dot"]
        draw.ellipse((bx, y + dot, bx + 9, y + dot + 9), fill=AMBER)
        draw.text((bx + 24, y), line, font=bullet, fill=WHITE)

    panel = layout["panel"]
    rounded(draw, panel, 18, (10, 18, 26, 225), outline=(75, 95, 110, 180), width=2)

    label = font(layout["label_font"], bold=True)
    value = font(layout["value_font"], bold=True)
    rx, ry, step = layout["rows"]
    vx = layout["value_x"]
    for i, (lab, val) in enumerate(
        [
            ("EMAIL", "salesatintlogistics@mailhubz.com"),
            ("WEBSITE", "https://salestc-sales-os.onrender.com/"),
            ("WHATSAPP", "+234 707 089 4468"),
        ]
    ):
        y = ry + i * step
        draw.text((rx, y), lab, font=label, fill=AMBER)
        draw.text((vx, y - 3), val, font=value, fill=WHITE)

    fx, fy = layout["footer"]
    foot = font(layout["footer_font"])
    draw.text((fx, fy), "SalesTC Intl Logistics  •  salesatintlogistics", font=foot, fill=MUTED)

    image.save(path, quality=95)


PORTRAIT_LAYOUT = {
    "margin": 78,
    "chip_font": 26,
    "chip_y": 62,
    "title_y": (78, 690),
    "title_font": 86,
    "title_gap": 100,
    "sub_font": 38,
    "sub_y": 900,
    "divider": (78, 968, 120),
    "divider_h": 6,
    "bullets": (78, 1000, 46),
    "bullet_font": 31,
    "dot": 11,
    "panel": (78, 1158, 1002, 1292),
    "rows": (100, 1178, 37),
    "label_font": 21,
    "value_font": 30,
    "value_x": 226,
    "footer": (78, 1310),
    "footer_font": 20,
}

SQUARE_LAYOUT = {
    "margin": 72,
    "chip_font": 23,
    "chip_y": 48,
    "title_y": (72, 455),
    "title_font": 76,
    "title_gap": 88,
    "sub_font": 32,
    "sub_y": 630,
    "divider": (72, 688, 110),
    "divider_h": 5,
    "bullets": (72, 712, 39),
    "bullet_font": 27,
    "dot": 10,
    "panel": (72, 838, 1008, 1000),
    "rows": (94, 854, 45),
    "label_font": 19,
    "value_font": 27,
    "value_x": 214,
    "footer": (72, 1024),
    "footer_font": 18,
}


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    render(OUT_PORTRAIT, 1080, 1350, PORTRAIT_LAYOUT)
    render(OUT_SQUARE, 1080, 1080, SQUARE_LAYOUT)
    print(f"saved {OUT_PORTRAIT} and {OUT_SQUARE}")


if __name__ == "__main__":
    main()
