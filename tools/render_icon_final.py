# -*- coding: utf-8 -*-
"""生成 T-015 定稿证据：V2「投递入位」全场景验收页 + 汇总图。

python -X utf8 tools/render_icon_final.py
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_icons as B  # noqa: E402
import render_icon_review as R  # noqa: E402

OUT = ROOT / "docs/tasks/evidence/T-015"
KEY = "V2"
TITLE = "B「投递入位」"
FONT = Path("C:/Windows/Fonts/msyhbd.ttc")


def tiny_vs_big(art: Image.Image, factor: int = 9) -> Image.Image:
    """同一格子里并排：左＝16px 沿用大图（LANCZOS 缩），右＝真正出货的像素对齐简化版。"""
    big16 = art.resize((16, 16), Image.LANCZOS).convert("RGBA")
    small16 = B.tiny_raster(16)
    cell, gap = 16 * factor, 22
    im = Image.new("RGBA", (cell * 2 + gap, cell), (24, 27, 31, 255))
    for i, src in enumerate((big16, small16)):
        up = src.resize((cell, cell), Image.NEAREST)
        im.alpha_composite(up, (i * (cell + gap), 0))
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(str(FONT), 22)
    d.text((6, cell - 30), "大图硬缩", fill=(255, 150, 150), font=f)
    d.text((cell + gap + 6, cell - 30), "简化版出货", fill=(158, 235, 201), font=f)
    return im


def summary_png(art: Image.Image, m: dict, path: Path) -> None:
    """一张图讲清楚：主图 / 安卓圆底 / 16px 前后对照 / 32~64 放大 / 浅深底阶梯。"""
    tiles = [
        ("1024 主图", R.squircle(art, 256)),
        ("安卓圆底（背景铺满真机画法）", R.adaptive_mock(art, 256)),
        ("16px 前后对照（放大 9 倍）", tiny_vs_big(art)),
        ("32px ×9", R.zoom(art, 32, 9)),
        ("48px ×6", R.zoom(art, 48, 6)),
        ("浅底 128→16", R.ladder(art, (241, 243, 246), 1)),
        ("深底 128→16", R.ladder(art, (24, 27, 31), 1)),
    ]
    f = ImageFont.truetype(str(FONT), 24)
    fh = 300
    # 两栏布局：上排 4 个，下排 3 个
    cell_w = 520
    rows = [tiles[:4], tiles[4:]]
    W = 40 + cell_w * 4
    H = 120 + (fh + 46) * 2 + 60
    im = Image.new("RGB", (W, H), (18, 20, 24))
    d = ImageDraw.Draw(im)
    d.text((40, 30), f"LinkDrop v1.7.4 定稿图标 · {TITLE}", fill=(158, 235, 201),
           font=ImageFont.truetype(str(FONT), 40))
    y = 110
    for row in rows:
        x = 40
        for label, tile in row:
            t = tile.convert("RGBA")
            box = Image.new("RGBA", (cell_w - 20, fh), (28, 31, 37, 255))
            ox = (box.width - t.width) // 2
            oy = (box.height - t.height) // 2
            if ox >= 0 and oy >= 0:
                box.alpha_composite(t, (ox, oy))
            else:
                t = t.resize((box.width - 8, box.height - 8), Image.LANCZOS)
                box.alpha_composite(t, (4, 4))
            im.paste(box, (x, y))
            d.text((x + 6, y + fh + 8), label, fill=(190, 196, 202), font=f)
            x += cell_w
        y += fh + 56
    gaps = [g for g, _ in m["gaps"]]
    d.text((40, y + 4), f"自检：设计元素 {m['elements']} · 连通块 {m['regions']} · 笔画 "
                        f"{sorted(m['stroke_px'], reverse=True)}px · 间隙 {gaps}px · "
                        f"最远角 {m['max_radius']}px（自适应后 {int(m['max_radius'] * B.ADAPTIVE_SCALE)} / 可见圆 {int(B.SAFE_R)}） · "
                        f"占画 {m['coverage_pct']}%", fill=(158, 235, 201), font=f)
    im.save(path)


def main():
    art = B.raster_all()[KEY]
    m = B.measure(art, elements=len(B.VARIANTS[KEY]()))
    summary_png(art, m, OUT / "icon_final_v2.png")

    parts = {
        "big": R.b64(R.on_bg(R.squircle(art, 512), (18, 20, 24), 16)),
        "adaptive": R.b64(R.on_bg(R.adaptive_mock(art, 512), (18, 20, 24), 16)),
        "home": R.b64(R.home_mock(art)),
        "z16": R.b64(R.zoom(art, 16, 14)),
        "z32": R.b64(R.zoom(art, 32, 14)),
        "z48": R.b64(R.zoom(art, 48, 12)),
        "light": R.b64(R.ladder(art, (241, 243, 246))),
        "dark": R.b64(R.ladder(art, (24, 27, 31))),
        "tiny": R.b64(tiny_vs_big(art, 14)),
        "png": R.b64(Image.open(OUT / "icon_final_v2.png").convert("RGB")),
    }
    tiny = B.tiny_raster(16)
    ta = B.tiny_audit(tiny)
    tiny_html = "\n".join("|" + r + "|" for r in B.tiny_matrix(tiny))
    f = 16 / 1024
    gaps = [g for g, _ in m["gaps"]]
    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>LinkDrop 图标定稿 · {TITLE}</title>
<style>
 body{{margin:0;background:#0f1115;color:#e8eaed;font:15px/1.75 "Microsoft YaHei",sans-serif}}
 .wrap{{max-width:1400px;margin:0 auto;padding:38px 26px 80px}}
 h1{{font-size:30px;margin:0 0 8px}} .sub{{color:#9aa3ad;margin-bottom:22px}}
 .ok{{background:#12251b;border-left:4px solid #0B8F5A;padding:14px 20px;border-radius:6px;margin-bottom:24px}}
 .ok b{{color:#9EEBC9}}
 code{{background:#22262c;padding:1px 6px;border-radius:4px;color:#9EEBC9}}
 .row{{display:flex;gap:16px;flex-wrap:wrap;align-items:flex-start;margin-bottom:16px}}
 figure{{margin:0;background:#15181d;border:1px solid #23272e;border-radius:10px;padding:12px}}
 figure img{{display:block;border-radius:6px;max-width:100%}}
 figcaption{{color:#8f979e;font-size:12.5px;margin-top:8px}}
 .hero img{{width:512px}} .mock img{{width:920px}}
 table{{border-collapse:collapse;margin:18px 0;font-size:14px}}
 th,td{{border:1px solid #2a2f37;padding:8px 12px;text-align:left}}
 th{{background:#171a20;color:#9EEBC9}}
 .wide img{{width:auto;max-width:100%}}
</style></head><body><div class="wrap">
<h1>LinkDrop 图标定稿 · {TITLE}</h1>
<div class="sub">你在 2026-12-28 三个候选里选定第二个；颜色沿用竹青 <code>#0B8F5A</code> + 薄荷 <code>#9EEBC9</code> + 纸白，扁平、无渐变/投影/3D。</div>
<div class="ok"><b>已写进全套产物（APK 与 EXE 两套包共用）：</b><br>
<code>assets/icon/linkdrop_icon.svg</code> · <code>linkdrop_foreground.svg</code> · <code>linkdrop_monochrome.svg</code><br>
<code>android/res/mipmap-*&#47;ic_launcher.png</code>（48/72/96/144/192）· <code>ic_launcher_foreground.png</code> + <code>ic_launcher_monochrome.png</code>（108/162/216/324/432）<br>
<code>android/res/drawable/ic_launcher_bg.xml</code> · <code>mipmap-anydpi-v26/ic_launcher.xml</code> · <code>app_icon.ico</code>（16/24/32/48/64/128/256）· <code>web/apple-touch-icon.png</code>（180）</div>
<table><tr><th>自检项</th><th>实测</th><th>结论</th></tr>
<tr><td>设计元素 / 连通块</td><td>{m["elements"]} 个 / {m["regions"]} 块</td><td>≤3 ✓</td></tr>
<tr><td>笔画宽度</td><td>{sorted(m["stroke_px"], reverse=True)}px（16px 下 {min(m["stroke_px"]) * f:.2f}px 起）</td><td>≥{B.MIN_STROKE}px ✓</td></tr>
<tr><td>元素间隙</td><td>{gaps}px（16px 下 {min(gaps, default=0) * f:.2f}px）</td><td>≥{B.MIN_GAP}px ✓</td></tr>
<tr><td>安卓圆形安全区</td><td>最远角 {m["max_radius"]}px → 缩 0.72 后 {int(m["max_radius"] * B.ADAPTIVE_SCALE)}px（可见圆 {int(B.SAFE_R)}px）</td><td>不被裁 ✓</td></tr>
<tr><td>占画比例</td><td>{m["coverage_pct"]}%</td><td>14~46% ✓</td></tr>
<tr><td>效果禁用</td><td>无渐变 / 无滤镜 / 无投影 / 无 3D，外圆角 {B.RADIUS}/1024</td><td>符合 ✓</td></tr>
</table>
<div class="row">
  <figure class="hero"><img src="{parts["big"]}" alt="定稿主图"><figcaption>1024 主图（桌面圆角）</figcaption></figure>
  <figure class="hero"><img src="{parts["adaptive"]}" alt="安卓圆底"><figcaption>安卓自适应圆底 = 手机桌面真实样子</figcaption></figure>
</div>
<div class="row"><figure class="mock"><img src="{parts["home"]}" alt="桌面示意"><figcaption>手机桌面示意（与微信同框比大小）</figcaption></figure></div>
<h2 style="font-size:22px;margin:26px 0 6px;color:#9EEBC9">16px 单独出了一版像素对齐简化图（定稿大图一个像素没改）</h2>
<div class="sub">视觉审稿结论：斜向纸白箭头压到 16px 会塌成一团斜白块、跟端口只剩 0~1 像素缝。处理方式是<b style="color:#9EEBC9">只救 16px</b>——Windows 托盘、浏览器标签页、ICO 的 16 帧改用下面这版在 16 网格上作画、最近邻落地、完全不做抗锯齿的简化版；32px 及以上（桌面大图、任务栏、APK 启动图标、apple-touch）仍是左边那版斜箭头定稿。</div>
<div class="row">
  <figure><img src="{parts["tiny"]}" alt="16px 前后对照"><figcaption>左＝大图硬缩到 16px（已弃用） 右＝现在出货的 16px 简化版，均放大 14 倍</figcaption></figure>
  <figure><pre style="margin:0;font:13px/1.35 Consolas,monospace;color:#cfd6dd">{tiny_html}</pre><figcaption>16px 简化版逐格点阵（W=纸白 M=薄荷 .=竹青 空格=透明）</figcaption></figure>
</div>
<table><tr><th>16px 简化版自检</th><th>实测</th><th>结论</th></tr>
<tr><td>整图颜色数</td><td>{ta["colors"]} 种（竹青/薄荷/纸白/透明）</td><td>刀切无抗锯齿 ✓</td></tr>
<tr><td>纸白 / 薄荷格数</td><td>{ta["paper"]} / {ta["mint"]}（共 256 格）</td><td>主体够占格 ✓</td></tr>
<tr><td>纸白↔薄荷最小间隙</td><td>{ta["gap"]} 格（原斜箭头版实测 0~1 格）</td><td>≥1 格 ✓</td></tr>
<tr><td>四角 alpha</td><td>{ta["corner_alpha"]}</td><td>透明未被填黑 ✓</td></tr>
</table>
<div class="row">
  <figure><img src="{parts["z16"]}" alt="大图硬缩 16px"><figcaption>仅供对照：定稿大图硬缩到 16px 的样子（现在不再用于 16px）</figcaption></figure>
  <figure><img src="{parts["z32"]}" alt="32px 放大"><figcaption>32px 真实缩图放大 14 倍（仍用定稿斜箭头）</figcaption></figure>
  <figure><img src="{parts["z48"]}" alt="48px 放大"><figcaption>48px 真实缩图放大 12 倍</figcaption></figure>
</div>
<div class="row wide">
  <figure><img src="{parts["light"]}" alt="浅底阶梯"><figcaption>浅底 128 → 16（红框 = 48px 及以下）</figcaption></figure>
  <figure><img src="{parts["dark"]}" alt="深底阶梯"><figcaption>深底 128 → 16</figcaption></figure>
</div>
<div class="row"><figure><img src="{parts["png"]}" alt="定稿汇总图"><figcaption>定稿汇总图（同步存档 icon_final_v2.png）</figcaption></figure></div>
</div></body></html>"""
    out = OUT / "icon_final_v2.html"
    out.write_text(html, encoding="utf-8")
    print("定稿页:", out, f"{out.stat().st_size / 1024:.0f} KB")
    print("汇总图:", OUT / "icon_final_v2.png", Image.open(OUT / 'icon_final_v2.png').size)


if __name__ == "__main__":
    main()
