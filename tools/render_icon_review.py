# -*- coding: utf-8 -*-
"""生成 v1.7.4 图标第三轮（投递动作感）定夺页：单文件 HTML，图片内嵌 base64。

用 python -X utf8 tools/render_icon_review.py 生成
docs/tasks/evidence/T-015/icon_review_decision.html
"""
import base64
import io
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_icons as B  # noqa: E402

OUT = ROOT / "docs/tasks/evidence/T-015"
FONT = Path("C:/Windows/Fonts/msyh.ttc")
LABEL = {"V1": "A · 箭入端口", "V2": "B · 投递入位", "V3": "C · 落点"}
DESC = {
    "V1": "纸白粗箭头略向下倾，穿过一条薄荷端口条，箭尖从条下沿钻出——「递过去了」",
    "V2": "纸白箭头从左上斜射进右下的薄荷直角端口，箭尖卡进端口里——「投递入位」",
    "V3": "薄荷文件块倾斜着落向右下的接收设备（纸白），主体偏置、有方向",
}


def b64(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def on_bg(img: Image.Image, bg: tuple, pad: int = 26) -> Image.Image:
    w, h = img.size
    out = Image.new("RGB", (w + pad * 2, h + pad * 2), bg)
    out.paste(img, (pad, pad), img if img.mode == "RGBA" else None)
    return out


def adaptive_mock(img1024: Image.Image, size: int = 430) -> Image.Image:
    """安卓自适应图标真机样子：背景层铺满整块 + 前景缩 0.72 + 圆形遮罩。

    坑（2026-12-28 Gemini 肉眼抓到、本地像素复核）：不能拿带透明圆角的方图直接裁圆，
    圆内方外的角落会透出页面深色底，看着像图标自带一圈深炭灰厚轮廓
    （旧画法实测假暗色像素占圆内 16.56%，改成背景铺满后为 0.00%）。
    安卓真实行为是背景层（ic_launcher_bg.xml 纯色）铺满 108dp，所以这里先把背景补实心。
    """
    arr = np.asarray(img1024.resize((1024, 1024), Image.LANCZOS).convert("RGBA"))
    rgb = arr[..., :3].astype(int)
    is_bg = (np.abs(rgb - np.array(B.RGB["INK"])).max(axis=2) <= 12)
    bg = np.zeros_like(arr)
    bg[..., :3] = np.array(B.RGB["INK"], dtype=np.uint8)
    bg[..., 3] = 255
    fg = np.where(is_bg[..., None], 0, arr).astype(np.uint8)
    canvas = Image.fromarray(bg, "RGBA")
    sh = int(round(1024 * B.ADAPTIVE_SCALE))
    small = Image.fromarray(fg, "RGBA").resize((sh, sh), Image.LANCZOS)
    layer = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    layer.paste(small, ((1024 - sh) // 2, (1024 - sh) // 2), small)
    canvas.alpha_composite(layer)
    mask = Image.new("L", (1024, 1024), 0)
    ImageDraw.Draw(mask).ellipse((24, 24, 1000, 1000), fill=255)
    out = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    out.paste(canvas, (0, 0), mask)
    out.putalpha(mask)
    return out.resize((size, size), Image.LANCZOS)


def squircle(img1024: Image.Image, size: int = 430, r: int = B.RADIUS) -> Image.Image:
    src = img1024.resize((1024, 1024), Image.LANCZOS).convert("RGBA")
    mask = Image.new("L", (1024, 1024), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, 1023, 1023), r, fill=255)
    out = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    out.paste(src, (0, 0), mask)
    return out.resize((size, size), Image.LANCZOS)


def zoom(img1024: Image.Image, px: int, factor: int, bg=(24, 27, 31)) -> Image.Image:
    """真实缩到 px 再最近邻放大——这就是系统里 16px 图标的像素真相。"""
    small = img1024.resize((px, px), Image.LANCZOS).convert("RGBA")
    big = small.resize((px * factor, px * factor), Image.NEAREST)
    out = Image.new("RGB", big.size, bg)
    out.paste(big, (0, 0), big)
    d = ImageDraw.Draw(out)
    for i in range(px + 1):
        p = i * factor
        d.line((p, 0, p, big.height), fill=(70, 76, 84), width=1)
        d.line((0, p, big.width, p), fill=(70, 76, 84), width=1)
    return out


def home_mock(img1024: Image.Image) -> Image.Image:
    """手机桌面示意：圆底图标 + 名字，旁边微信绿做参照。"""
    w, h = 920, 340
    im = Image.new("RGB", (w, h), (236, 238, 241))
    d = ImageDraw.Draw(im)
    big_f = ImageFont.truetype(str(FONT), 30)
    for i in range(2):
        cx = 175 + i * 285
        if i == 0:
            ic = adaptive_mock(img1024, 176)
            im.paste(ic, (cx - 88, 52), ic)
            name = "LinkDrop"
        else:
            d.ellipse((cx - 88, 52, cx + 88, 228), fill=(7, 193, 96))
            f2 = ImageFont.truetype(str(FONT), 74)
            d.text((cx - d.textlength("微", font=f2) / 2, 92), "微", fill=(255, 255, 255), font=f2)
            name = "微信"
        d.text((cx - d.textlength(name, font=big_f) / 2, 248), name, fill=(28, 32, 36), font=big_f)
    f3 = ImageFont.truetype(str(FONT), 27)
    d.multiline_text((760, 96), "圆形 = 安卓\n桌面真实\n可见范围", fill=(112, 118, 125), font=f3,
                     spacing=8)
    return im


def ladder(img1024: Image.Image, bg_rgb: tuple, scale: int = 2) -> Image.Image:
    """1024 → 真实缩图阶梯；按 scale 倍超采样绘制，避免网页里被拉伸变糊。"""
    pad, gap = 24 * scale, 20 * scale
    sizes = [s * scale for s in (128, 96, 72, 48, 32, 24, 16)]
    h = max(sizes) + pad * 2 + 26 * scale
    w = pad * 2 + sum(sizes) + gap * (len(sizes) - 1)
    im = Image.new("RGB", (w, h), bg_rgb)
    d = ImageDraw.Draw(im)
    x = pad
    for s in sizes:
        real = s // scale
        ic = img1024.resize((s, s), Image.LANCZOS).convert("RGBA")
        im.paste(ic, (x, pad), ic)
        if real <= 48:
            d.rectangle((x - 4 * scale, pad - 4 * scale, x + s + 3 * scale, pad + s + 3 * scale),
                        outline=(255, 96, 96), width=2 * scale)
        lab = str(real)
        fnt = ImageFont.truetype(str(FONT), 20 * scale)
        d.text((x + s // 2 - d.textlength(lab, font=fnt) / 2, pad + max(sizes) + 6 * scale),
               lab, fill=(150, 156, 163), font=fnt)
        x += s + gap
    return im


def main():
    shots = B.raster_all()
    parts, stats = {}, {}
    for key in ("V1", "V2", "V3"):
        art = shots[key]
        m = B.measure(art, elements=len(B.VARIANTS[key]()))
        stats[key] = m
        parts[key] = {
            "big": b64(on_bg(squircle(art, 430), (18, 20, 24), 14)),
            "adaptive": b64(on_bg(adaptive_mock(art, 430), (18, 20, 24), 14)),
            "home": b64(home_mock(art)),
            "z16": b64(zoom(art, 16, 14)),
            "z32": b64(zoom(art, 32, 14)),
            "light": b64(ladder(art, (241, 243, 246))),
            "dark": b64(ladder(art, (24, 27, 31))),
        }

    sheet = OUT / "icon_variants.png"
    sheet_b64 = b64(Image.open(sheet).convert("RGB")) if sheet.exists() else ""

    def card(key):
        p, m = parts[key], stats[key]
        f = 16 / 1024
        gaps = [g for g, _ in m["gaps"]]
        return f"""
<section class="opt">
  <div class="opt-head"><span class="badge">{LABEL[key]}</span>
    <span class="metrics">设计元素 {m["elements"]} 个 · 连通块 {m["regions"]} · 最粗笔画 {max(m["stroke_px"])}px
      （16px 下 {max(m["stroke_px"]) * f:.1f}px）· 最小间隙 {min(gaps, default=0)}px
      （16px 下 {min(gaps, default=0) * f:.2f}px）· 占画 {m["coverage_pct"]}% · 最远角 {m["max_radius"]}px
      （自适应后 {int(m["max_radius"] * B.ADAPTIVE_SCALE)}，圆形可见区 {int(B.SAFE_R)}）</span></div>
  <p class="say">{DESC[key]}</p>
  <div class="row">
    <figure class="hero"><img src="{p["big"]}" alt="{key} 主图"><figcaption>1024 主图（桌面圆角 228）</figcaption></figure>
    <figure class="hero"><img src="{p["adaptive"]}" alt="{key} 安卓圆底"><figcaption>安卓自适应圆底 = 手机桌面真实样子</figcaption></figure>
    <figure class="mock"><img src="{p["home"]}" alt="{key} 桌面示意"><figcaption>手机桌面示意（与微信同框比大小、比 recognisability）</figcaption></figure>
  </div>
  <div class="row">
    <figure><img src="{p["z16"]}" alt="{key} 16px 像素网格"><figcaption>16px 真实缩图 + 放大 14 倍（每格 = 1 物理像素）</figcaption></figure>
    <figure><img src="{p["z32"]}" alt="{key} 32px 像素网格"><figcaption>32px 真实缩图 + 放大 14 倍</figcaption></figure>
    <figure class="wide"><img src="{p["light"]}" alt="{key} 浅底阶梯"><figcaption>浅底：128 → 16（红框 = 48px 及以下）</figcaption></figure>
    <figure class="wide"><img src="{p["dark"]}" alt="{key} 深底阶梯"><figcaption>深底：128 → 16</figcaption></figure>
  </div>
</section>"""

    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>LinkDrop 图标定夺 · 第三轮（投递动作感）</title>
<style>
 body{{margin:0;background:#0f1115;color:#e8eaed;font:15px/1.75 "Microsoft YaHei",sans-serif}}
 .wrap{{max-width:1400px;margin:0 auto;padding:40px 26px 90px}}
 h1{{font-size:29px;margin:0 0 6px}} .sub{{color:#9aa3ad;margin-bottom:24px}}
 code{{background:#22262c;padding:1px 6px;border-radius:4px;color:#9EEBC9}}
 .note{{background:#171a20;border-left:4px solid #0B8F5A;padding:16px 20px;border-radius:6px;margin-bottom:10px}}
 .note b{{color:#9EEBC9}}
 .opt{{background:#15181d;border:1px solid #23272e;border-radius:14px;padding:22px 24px;margin:28px 0}}
 .badge{{font-size:24px;font-weight:700;color:#9EEBC9}}
 .metrics{{display:block;color:#7f888f;font-size:12.5px;margin-top:6px}}
 .say{{margin:10px 0 16px;font-size:16.5px}}
 .row{{display:flex;gap:16px;flex-wrap:wrap;align-items:flex-start;margin-bottom:14px}}
 figure{{margin:0;background:#0b0d10;border:1px solid #23272e;border-radius:10px;padding:12px}}
 figure img{{display:block;border-radius:6px;max-width:100%}}
 figcaption{{color:#8f979e;font-size:12.5px;margin-top:8px}}
 .hero img{{width:458px}} .mock img{{width:920px}}
 .wide{{flex:1 1 1200px}} .wide img{{width:auto;max-width:100%}}
 .pick{{background:#0b0d10;border:1px solid #23272e;padding:12px 18px;border-radius:8px;margin:6px 0;display:flex;gap:12px;align-items:center}}
 .k{{flex:none;width:34px;height:34px;border-radius:50%;background:#1B7A50;color:#fff;font-weight:700;
    display:grid;place-items:center;font-size:15px}}
 .full img{{width:auto;max-width:100%;display:block;margin:0 auto;border:1px solid #23272e;border-radius:10px}}
 @media(max-width:1000px){{.hero img,.mock img{{width:100%}}}}
</style></head><body><div class="wrap">
<h1>LinkDrop 图标定夺 · 第三轮「投递动作感」</h1>
<div class="sub">前两版被否的原因我记着：两个对称同尺寸块夹一条缝，读起来像标点符号、不像投递。这轮三版都是非对称、有方向、有大块面，全部用同一套硬指标自检过。</div>
<div class="note"><b>看的时候只盯三件事就够：</b><br>
① <b>1 米外一眼</b>：能不能看出「有个东西正在往对面走 / 落进去」；<br>
② <b>16px 像素网格那张</b>：糊不糊、认不认得出（这是搜索框、任务栏、浏览器标签的尺寸）；<br>
③ <b>安卓圆底那张</b>：被裁成圆之后主体还剩多少——这才是手机上真实的样子。<br>
颜色按你的要求没动：竹青底 <code>#0B8F5A</code> + 薄荷 <code>#9EEBC9</code> + 纸白，扁平、无渐变/投影/3D/玻璃。</div>
{card("V1")}
{card("V2")}
{card("V3")}
<section class="opt">
  <div class="opt-head"><span class="badge">三版并排总览（自检数值 + 像素级放大）</span></div>
  <div class="full"><img src="{sheet_b64}" alt="三版并排对比"></div>
</section>
<h2 style="font-size:24px;margin:36px 0 10px">回我一个字母就行</h2>
<div class="pick"><span class="k">A</span><span>V1 箭入端口 —— 粗箭头穿过端口条、箭尖钻出，最直白的「递过去了」</span></div>
<div class="pick"><span class="k">B</span><span>V2 投递入位 —— 斜射进直角端口、箭尖卡进缺口，动势最强</span></div>
<div class="pick"><span class="k">C</span><span>V3 落点 —— 薄荷文件块落向接收设备，最像「文件」但动作感最弱</span></div>
<div class="pick"><span class="k">D</span><span>都不行 —— 我换别的投递语言再来一轮（信封入匣 / 钩爪交接 / 抛物落点）</span></div>
<div class="sub">选定后我把它写进全套图标产物，重打 APK + EXE（两套包都用新图标），再把 T-015 推到待验收。</div>
</div></body></html>"""
    out = OUT / "icon_review_decision.html"
    out.write_text(html, encoding="utf-8")
    print("定夺页:", out, f"{out.stat().st_size / 1024:.0f} KB")
    for key in ("V1", "V2", "V3"):
        m = stats[key]
        print(f"  {key}: 元素{m['elements']} 块{m['regions']} 笔画{sorted(m['stroke_px'], reverse=True)} "
              f"间隙{[g for g, _ in m['gaps']]} 角{m['max_radius']} 覆{m['coverage_pct']}%")


if __name__ == "__main__":
    main()
