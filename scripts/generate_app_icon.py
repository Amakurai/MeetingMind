"""Generate a clean Windows 11 Fluent Graphite & Slate-Teal desktop icon for MeetingMind."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "assets"


def build_icon(size: int = 512) -> Image.Image:
    """Render an anti-aliased supersampled Fluent squircle with precision waveform bars."""
    scale = 2
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    margin = int(s * 0.06)
    radius = int(s * 0.22)
    box = [margin, margin, s - margin, s - margin]

    # Deep matte graphite squircle base (zero AI neon purple)
    draw.rounded_rectangle(box, radius=radius, fill=(24, 24, 27, 255))

    # Subtle 1px inner bevel highlight
    inner = [margin + 4, margin + 4, s - margin - 4, s - margin - 4]
    draw.rounded_rectangle(inner, radius=max(8, radius - 4), outline=(63, 63, 70, 175), width=4)

    # Diagonal subtle teal accent band in lower-right quadrant
    accent_bar_heights = [0.22, 0.44, 0.62, 0.36, 0.50]
    accent_bar_colors = [
        (228, 228, 231, 255),
        (244, 244, 245, 255),
        (20, 184, 166, 255),  # Slate-teal highlight centerpiece
        (244, 244, 245, 255),
        (212, 212, 216, 255),
    ]

    bar_w = int(s * 0.088)
    gap = int(s * 0.046)
    total_w = len(accent_bar_heights) * bar_w + (len(accent_bar_heights) - 1) * gap
    start_x = (s - total_w) // 2
    center_y = s // 2

    for idx, (ratio, color) in enumerate(zip(accent_bar_heights, accent_bar_colors)):
        bh = int(s * ratio)
        x0 = start_x + idx * (bar_w + gap)
        y0 = center_y - bh // 2
        x1 = x0 + bar_w
        y1 = y0 + bh
        draw.rounded_rectangle([x0, y0, x1, y1], radius=bar_w // 2, fill=color)

    # Tiny crisp live-indicator dot at top-right of the squircle
    dot_r = int(s * 0.042)
    dot_cx = int(s * 0.78)
    dot_cy = int(s * 0.22)
    draw.ellipse(
        [dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r],
        fill=(16, 185, 129, 255),
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    png_path = ASSETS_DIR / "app_icon.png"
    ico_path = ASSETS_DIR / "app_icon.ico"

    icon_256 = build_icon(256)
    icon_256.save(png_path, format="PNG")
    icon_256.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Generated {png_path} and {ico_path}")


if __name__ == "__main__":
    main()
