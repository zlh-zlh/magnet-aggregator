"""生成「磁力聚合搜索」的应用图标：马蹄磁铁 + 多站汇聚光点。

运行：python tools/make_icon.py
产出：assets/app_icon.png（1024）、assets/app_icon.ico（多尺寸）、assets/icon_preview.png
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets"
OUT.mkdir(parents=True, exist_ok=True)

S = 1024          # 逻辑尺寸
SS = 2            # 超采样倍数
W = S * SS


def px(v: float) -> int:
    return int(round(v * SS))


def rounded_mask(size: int, radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=px(radius), fill=255)
    return mask


def vertical_gradient(size: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    img = Image.new("RGBA", (size, size))
    draw = ImageDraw.Draw(img)
    for y in range(size):
        t = y / max(1, size - 1)
        # 轻微非线性，让顶部更亮
        t = t ** 0.85
        c = tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3)) + (255,)
        draw.line((0, y, size, y), fill=c)
    return img


def draw_icon() -> Image.Image:
    canvas = Image.new("RGBA", (W, W), (0, 0, 0, 0))

    # 1) 背景：深蓝靛青渐变圆角方块
    bg = vertical_gradient(W, (30, 82, 165), (10, 24, 56))
    glow = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((px(-120), px(-180), px(700), px(520)), fill=(80, 180, 255, 95))
    gd.ellipse((px(400), px(560), px(1200), px(1200)), fill=(0, 210, 255, 45))
    glow = glow.filter(ImageFilter.GaussianBlur(px(110)))
    bg = Image.alpha_composite(bg, glow)
    canvas.paste(bg, (0, 0), rounded_mask(W, 220))

    d = ImageDraw.Draw(canvas, "RGBA")
    # 圆角外描边，增加精致感
    d.rounded_rectangle((px(8), px(8), W - px(8), W - px(8)), radius=px(214),
                        outline=(120, 205, 255, 95), width=px(5))

    cx, cy = 512, 610
    r = 210          # 弧半径
    arm_w = 116      # 磁铁臂宽
    arm_top = 350    # 臂顶 y

    # 2) 磁力线：围绕汇聚点的三条淡青弧（收在圆角内，不贴边裁切）
    for i, rr in enumerate((285, 330, 375)):
        alpha = 170 - i * 32
        d.arc((px(cx - rr), px(455 - rr), px(cx + rr), px(455 + rr)),
              start=205, end=335, fill=(140, 232, 255, alpha), width=px(7))

    # 3) 马蹄磁铁主体（银灰金属 U 形，开口朝上）
    metal = (224, 235, 248, 255)
    metal_dark = (142, 168, 200, 255)
    bbox = (px(cx - r), px(cy - r), px(cx + r), px(cy + r))
    # 轻微阴影，让磁铁从背景里浮起来
    d.arc((bbox[0] + px(4), bbox[1] + px(8), bbox[2] + px(4), bbox[3] + px(8)),
          start=0, end=180, fill=(0, 0, 0, 45), width=px(arm_w))
    # U 形弧
    d.arc(bbox, start=0, end=180, fill=metal, width=px(arm_w))
    # 左右竖臂
    left_x, right_x = cx - r, cx + r
    half = arm_w // 2
    d.rectangle((px(left_x - half), px(arm_top), px(left_x + half), px(cy + 4)), fill=metal)
    d.rectangle((px(right_x - half), px(arm_top), px(right_x + half), px(cy + 4)), fill=metal)
    # 内侧暗边，显出金属厚度
    d.line((px(left_x + half - 8), px(arm_top + 100), px(left_x + half - 8), px(cy)),
           fill=metal_dark, width=px(8))
    d.line((px(right_x - half + 8), px(arm_top + 100), px(right_x - half + 8), px(cy)),
           fill=metal_dark, width=px(8))

    # 4) 两极色块：左红 N 极、右青 S 极
    pole_h = 128
    d.rounded_rectangle((px(left_x - half), px(arm_top), px(left_x + half), px(arm_top + pole_h)),
                        radius=px(18), fill=(255, 82, 92, 255))
    d.rounded_rectangle((px(right_x - half), px(arm_top), px(right_x + half), px(arm_top + pole_h)),
                        radius=px(18), fill=(56, 220, 255, 255))
    # 极头高光
    d.line((px(left_x - half + 22), px(arm_top + 16), px(left_x + half - 22), px(arm_top + 16)),
           fill=(255, 170, 175, 220), width=px(7))
    d.line((px(right_x - half + 22), px(arm_top + 16), px(right_x + half - 22), px(arm_top + 16)),
           fill=(195, 250, 255, 230), width=px(7))

    # 5) 多站汇聚：三条轨迹汇向中心光点
    hub = (cx, 455)
    sources = [(cx - 165, 270), (cx, 215), (cx + 165, 270)]
    for sx, sy in sources:
        d.line((px(sx), px(sy), px(hub[0]), px(hub[1])), fill=(120, 228, 255, 165), width=px(8))
        d.ellipse((px(sx - 13), px(sy - 13), px(sx + 13), px(sy + 13)), fill=(180, 242, 255, 230))
    # 光晕
    halo = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(halo).ellipse(
        (px(hub[0] - 92), px(hub[1] - 92), px(hub[0] + 92), px(hub[1] + 92)),
        fill=(80, 230, 255, 150),
    )
    halo = halo.filter(ImageFilter.GaussianBlur(px(34)))
    canvas = Image.alpha_composite(canvas, halo)
    d = ImageDraw.Draw(canvas, "RGBA")
    d.ellipse((px(hub[0] - 42), px(hub[1] - 42), px(hub[0] + 42), px(hub[1] + 42)),
              fill=(240, 253, 255, 255))
    d.ellipse((px(hub[0] - 22), px(hub[1] - 22), px(hub[0] + 22), px(hub[1] + 22)),
              fill=(64, 214, 255, 255))

    return canvas.resize((S, S), Image.Resampling.LANCZOS)


def make_preview(icon: Image.Image) -> None:
    """生成浅/深底的多尺寸展示图，方便确认小尺寸下的辨识度。"""
    panel = Image.new("RGB", (1040, 480), (242, 246, 252))
    pd = ImageDraw.Draw(panel)
    pd.rectangle((520, 0, 1040, 480), fill=(22, 30, 46))
    sizes = (256, 96, 48, 32, 16)
    for bg_offset in (0, 520):
        x = bg_offset + 44
        for sz in sizes:
            thumb = icon.resize((sz, sz), Image.Resampling.LANCZOS)
            panel.paste(thumb, (x, 60 + (256 - sz) // 2), thumb)
            x += sz + 26
    panel.save(OUT / "icon_preview.png")


def main() -> None:
    icon = draw_icon()
    icon.save(OUT / "app_icon.png")
    sizes = [16, 24, 32, 48, 64, 128, 256]
    icon.save(OUT / "app_icon.ico", format="ICO", sizes=[(s, s) for s in sizes])
    make_preview(icon)
    print("图标已生成：", OUT / "app_icon.png", OUT / "app_icon.ico", OUT / "icon_preview.png")


if __name__ == "__main__":
    main()
