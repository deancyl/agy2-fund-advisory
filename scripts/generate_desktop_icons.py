# -*- coding: utf-8 -*-
"""生成 AGY2 私人银行深海墨蓝 × 鎏金风格桌面端应用图标（PNG & 多分辨率 ICO）。"""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw


def _render_icon(size: int) -> Image.Image:
    # 4x 超采样抗锯齿绘制
    s = size * 4
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 圆角深海墨蓝底板 (#0A1628) + 细鎏金外框 (#D4AF37)
    pad = int(s * 0.05)
    radius = int(s * 0.22)
    draw.rounded_rectangle(
        [pad, pad, s - pad, s - pad],
        radius=radius,
        fill=(10, 22, 40, 255),
        outline=(212, 175, 55, 225),
        width=max(2, int(s * 0.025)),
    )

    # 内层微光渐变环
    inner = int(s * 0.12)
    draw.rounded_rectangle(
        [inner, inner, s - inner, s - inner],
        radius=int(s * 0.16),
        fill=(15, 32, 56, 255),
    )

    # 量化上升折线 + 稳健护城河弧线（鎏金 + 翠绿点睛）
    pts = [
        (int(s * 0.22), int(s * 0.68)),
        (int(s * 0.40), int(s * 0.50)),
        (int(s * 0.54), int(s * 0.58)),
        (int(s * 0.77), int(s * 0.30)),
    ]
    lw = max(4, int(s * 0.075))
    draw.line(pts, fill=(212, 175, 55, 255), width=lw, joint="curve")

    # 折线端点圆帽与顶点高亮
    r_dot = int(lw * 0.62)
    for idx, (x, y) in enumerate(pts):
        col = (16, 185, 129, 255) if idx == len(pts) - 1 else (234, 199, 88, 255)
        draw.ellipse([x - r_dot, y - r_dot, x + r_dot, y + r_dot], fill=col)

    # 底部三条稳健净值柱
    bar_w = int(s * 0.085)
    base_y = int(s * 0.80)
    bars = [
        (int(s * 0.24), int(s * 0.73), (59, 130, 246, 210)),
        (int(s * 0.46), int(s * 0.69), (96, 165, 250, 225)),
        (int(s * 0.68), int(s * 0.62), (212, 175, 55, 235)),
    ]
    for bx, top_y, col in bars:
        draw.rounded_rectangle(
            [bx, top_y, bx + bar_w, base_y],
            radius=max(2, bar_w // 4),
            fill=col,
        )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    icons_dir = root / "desktop" / "src-tauri" / "icons"
    icons_dir.mkdir(parents=True, exist_ok=True)

    _render_icon(32).save(icons_dir / "32x32.png")
    _render_icon(128).save(icons_dir / "128x128.png")
    _render_icon(256).save(icons_dir / "128x128@2x.png")
    _render_icon(256).save(icons_dir / "icon.png")

    base_256 = _render_icon(256)
    base_256.save(
        icons_dir / "icon.ico",
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"[OK] Generated desktop icons in {icons_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
