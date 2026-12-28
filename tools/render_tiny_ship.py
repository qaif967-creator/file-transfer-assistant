# -*- coding: utf-8 -*-
"""出货版 16px 终检图（证据：docs/tasks/evidence/T-015/icon_tiny_16_ship.png）。

像素全部取自真正打包出货的文件（app_icon.ico 的 16 帧、web/favicon-16.png、
web/favicon-16@2x.png），不是另画一份，避免「图是好的、包里的坏了」。

覆盖视觉审稿（2026-12-28 Gemini 看图）点名的两件事：
  · 浅色 + 深色浏览器标签页实景眼验透明通道 —— 上一轮「四角纯黑三角」经复核是拼板时
    RGBA 转 RGB 丢 alpha 造成的假象，本图用真机场景证清；
  · 16px 像素对齐简化版与已弃用的「定稿大图硬缩」同框对照。
另外澄清一个容易误读的口径：favicon-16@2x.png 是「16px 标签页槽位的高分屏 2 倍图」，
所以它同样是简化版；桌面 / 任务栏 / APK 那种真正的 32px 及以上仍是定稿斜箭头。

用法：python -X utf8 tools/render_tiny_ship.py
"""
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "tasks" / "evidence" / "T-015"
sys.path.insert(0, str(ROOT / "tools"))
import build_icons as B  # noqa: E402

FONT = Path("C:/Windows/Fonts/msyhbd.ttc")
MONO = "consola.ttf"
BG = (15, 17, 21)
W, H = 1180, 1400
Z = 16                     # 上半放大倍数
Y0 = 104                   # 放大块起始行


def matrix(im: Image.Image) -> list[str]:
    """把 16px 图打成点阵（W 纸白 / M 薄荷 / . 竹青 / 空格 透明）。"""
    a = im.convert("RGBA").load()
    rows = []
    for y in range(im.size[1]):
        line = ""
        for x in range(im.size[0]):
            c = a[x, y]
            line += " " if c[3] < 40 else ("W" if min(c[:3]) > 200
                                           else ("M" if c[1] > 200 and c[0] < 200 else "."))
        rows.append(line)
    return rows


def tab_strip(img, d, y, bg_tab, bg_bar, title, names, dark, ship, big, f_h, f_s):
    """真实 16px 原尺寸的浏览器标签页条：最左＝出货简化版，中/右＝旧的大图硬缩。"""
    strip = Image.new("RGB", (W - 80, 132), bg_bar)
    sd = ImageDraw.Draw(strip)
    tc = (226, 230, 236) if dark else (30, 34, 40)
    dim = (150, 158, 168) if dark else (120, 126, 134)
    x = 18
    for j, name in enumerate(names):
        tw = 250
        sd.rounded_rectangle((x, 24, x + tw, 116), radius=12, fill=bg_tab)
        src = ship if j == 0 else big
        strip.paste(src.convert("RGB"), (x + 16, 52), src)
        sd.text((x + 44, 54), name, fill=tc if j == 0 else dim, font=f_h)
        x += tw + 12
    img.paste(strip, (40, y))
    d.text((40, y + 138), title, fill=(150, 158, 168), font=f_s)


def main() -> None:
    art = B.raster_all()[B.VARIANT]
    OUT.mkdir(parents=True, exist_ok=True)
    with Image.open(ROOT / "app_icon.ico") as ic:
        SHIP = ic.ico.getimage((16, 16)).convert("RGBA")
    BIG = art.resize((16, 16), Image.LANCZOS)
    WEB16 = Image.open(ROOT / "web" / "favicon-16.png").convert("RGBA")
    WEB32 = Image.open(ROOT / "web" / "favicon-16@2x.png").convert("RGBA")
    BIG32 = art.resize((32, 32), Image.LANCZOS)

    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    f_title = ImageFont.truetype(str(FONT), 30)
    f_h = ImageFont.truetype(str(FONT), 21)
    f_s = ImageFont.truetype(str(FONT), 17)
    f_m = ImageFont.truetype(MONO, 18)

    d.text((40, 24), "16px 出货终检（像素都取自真正打包的文件，不是重画的）", fill=(232, 234, 237), font=f_title)
    d.text((40, 64), "只改 16px 这一格：32px 及以上（桌面大图 / 任务栏 / APK 启动图标 / apple-touch）仍是定稿斜箭头，一个像素没动",
           fill=(150, 158, 168), font=f_s)

    cell = 16 * Z
    for i, (src, tag, colr) in enumerate(((BIG, "大图硬缩到 16px（已弃用）", (255, 150, 150)),
                                          (SHIP, "简化版（现在出货）", (158, 235, 201)))):
        x0 = 40 + i * (cell + 56)
        box = Image.new("RGB", (cell, cell), (24, 27, 31))
        up = src.resize((cell, cell), Image.NEAREST)
        box.paste(up.convert("RGB"), (0, 0), up)
        img.paste(box, (x0, Y0))
        d.text((x0, Y0 + cell + 8), tag, fill=colr, font=f_h)

    rows = matrix(SHIP)
    px = 40 + 2 * (cell + 56)
    d.text((px, Y0), "出货 16px 逐格点阵", fill=(232, 234, 237), font=f_h)
    d.text((px, Y0 + 28), "W 纸白 M 薄荷 . 竹青 空格 透明", fill=(150, 158, 168), font=f_s)
    for i, r in enumerate(rows):
        d.text((px, Y0 + 58 + i * 20), "|" + r + "|", fill=(207, 214, 221), font=f_m)
    matrix_bottom = Y0 + 58 + 16 * 20

    y1 = max(matrix_bottom, Y0 + cell + 44) + 26
    tab_strip(img, d, y1, (255, 255, 255), (222, 226, 232),
              "浅色标签页条 · 16px 原尺寸 · 最左＝出货简化版，中/右＝旧的大图硬缩 —— 圆角外必须是干净白底，出现黑三角就是透明通道丢了",
              ("LinkDrop 出货", "LinkDrop 旧版", "其它网站"), False, SHIP, BIG, f_h, f_s)
    y2 = y1 + 176
    tab_strip(img, d, y2, (48, 52, 60), (28, 31, 37),
              "深色标签页条 · 同素材同排布", ("LinkDrop 出货", "LinkDrop 旧版", "其它网站"), True,
              SHIP, BIG, f_h, f_s)

    y3 = y2 + 176
    for i, (src, cap, factor) in enumerate((
            (WEB16, "web/favicon-16.png\n16px 槽位 1 倍图", 8),
            (WEB32, "web/favicon-16@2x.png\n16px 槽位的高分屏 2 倍图\n（所以也是简化版，刀切边）", 4),
            (BIG32, "桌面 / 任务栏 / APK\n真·32px 及以上\n（仍是定稿斜箭头）", 4))):
        x0 = 40 + i * 250
        up = src.resize((src.size[0] * factor, src.size[1] * factor), Image.NEAREST)
        img.paste(up.convert("RGB"), (x0, y3), up)
        d.text((x0, y3 + 132), cap, fill=(150, 158, 168), font=f_s)

    path = OUT / "icon_tiny_16_ship.png"
    img.crop((0, 0, W, min(H, y3 + 235))).save(path)
    print(f"已生成 {path}")

    # ---- 数值自检：本代理没有图像输入，靠这些数字代替「我看过」----
    lst = list(SHIP.getdata())
    paper = {i for i, c in enumerate(lst) if c[3] > 40 and min(c[:3]) > 200}
    mint = {i for i, c in enumerate(lst) if c[3] > 40 and c[1] > 200 and c[0] < 200}
    gap = min(max(abs(p // 16 - m // 16), abs(p % 16 - m % 16)) for p in paper for m in mint)
    print(f"自检 颜色 {len(SHIP.getcolors(maxcolors=99999))} · 四角 alpha "
          f"{[SHIP.getpixel(p)[3] for p in ((0, 0), (15, 0), (0, 15), (15, 15))]} · "
          f"纸白 {len(paper)} · 薄荷 {len(mint)} · 纸白↔薄荷间隙 {gap} 格")
    same = sum(1 for p, q in zip(lst, list(WEB16.getdata())) if p == q)
    print(f"自检 app_icon.ico 16 帧 == web/favicon-16.png：{same}/256 格")
    same2 = sum(1 for p, q in zip(list(WEB32.resize((16, 16), Image.NEAREST).getdata()), lst) if p == q)
    print(f"自检 favicon-16@2x 是 16 版整 2 倍最近邻：{same2}/256 格 · 颜色 "
          f"{len(WEB32.getcolors(maxcolors=99999))}")

    arr = np.asarray(Image.open(path).convert("RGB")).astype(int)
    dirty = np.abs(arr - np.array(BG)).max(axis=2) > 6
    rr = np.where(dirty.any(axis=1))[0]
    cc = np.where(dirty.any(axis=0))[0]
    print(f"版式 内容行 {rr.min()}..{rr.max()} / {arr.shape[0]} · 内容列 {cc.min()}..{cc.max()} / "
          f"{arr.shape[1]} · 底部余量 {arr.shape[0] - 1 - rr.max()}px · 右侧余量 {arr.shape[1] - 1 - cc.max()}px")
    assert arr.shape[0] - 1 - rr.max() >= 20, "终检图底部说明被裁切"
    assert arr.shape[1] - 1 - cc.max() >= 20, "终检图右侧被裁切"
    print("版式自检 PASS：说明文字与点阵均未被裁切")


if __name__ == "__main__":
    main()
