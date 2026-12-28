# -*- coding: utf-8 -*-
"""校验 V2「投递入位」全套图标产物是否真的落盘、尺寸是否对、小尺寸是否可读。

用法：python -X utf8 tools/verify_icon_assets.py
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_icons as B  # noqa: E402

ASSETS = ROOT / "assets" / "icon"
RES = ROOT / "android" / "res"
LEGACY = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
ADAPTIVE = {"mdpi": 108, "hdpi": 162, "xhdpi": 216, "xxhdpi": 324, "xxxhdpi": 432}
ICO_FRAMES = [16, 24, 32, 48, 64, 128, 256]
fails, checks = [], []


def ck(name: str, ok: bool, detail: str = ""):
    checks.append((name, ok, detail))
    if not ok:
        fails.append(f"{name} :: {detail}")


def main():
    # 1. SVG 产物
    for f in ("linkdrop_icon.svg", "linkdrop_foreground.svg", "linkdrop_monochrome.svg"):
        p = ASSETS / f
        ck(f"SVG 存在 {f}", p.exists(), str(p))
    svg = (ASSETS / "linkdrop_icon.svg").read_text(encoding="utf-8")
    wants_mask = any(bool(e.get("holes")) for e in B.v2())
    has_mask = "<mask" in svg and 'fill="#000"' in svg
    ck("主 SVG 挖缝与几何一致", has_mask == wants_mask, f"几何需要={wants_mask} 实有={has_mask}")
    ck("主 SVG 三色系齐", all(c in svg for c in (B.INK, B.MINT, B.PAPER)),
       f"{B.INK}/{B.MINT}/{B.PAPER}")
    ck("主 SVG 无渐变/阴影", "gradient" not in svg.lower() and "filter" not in svg.lower()
       and "feGaussian" not in svg, "")
    ck("主 SVG 外圆角 228", f'rx="{B.RADIUS}"' in svg, f'rx="{B.RADIUS}"')
    mono = (ASSETS / "linkdrop_monochrome.svg").read_text(encoding="utf-8")
    ck("单色 SVG 只有白", mono.count("#FFFFFF") >= 1 and B.MINT not in mono and B.INK not in mono,
       f"{mono.count('#FFFFFF')} 处白")
    # SVG 应与 V2 几何一致（不是残留的 V1/V3）
    want = B.full_svg(B.v2())
    ck("主 SVG == V2 几何", svg.strip() == want.strip(),
       f"len {len(svg)} vs {len(want)}")

    # 2. Android legacy / adaptive PNG
    for dpi, size in LEGACY.items():
        p = RES / f"mipmap-{dpi}" / "ic_launcher.png"
        if not p.exists():
            ck(f"legacy {dpi} 存在", False, str(p))
            continue
        im = Image.open(p)
        ck(f"legacy {dpi} = {size}px", im.size == (size, size), f"{im.size}")
    for dpi, size in ADAPTIVE.items():
        for stem in ("ic_launcher_foreground", "ic_launcher_monochrome"):
            p = RES / f"mipmap-{dpi}" / f"{stem}.png"
            if not p.exists():
                ck(f"adaptive {dpi}/{stem} 存在", False, str(p))
                continue
            im = Image.open(p)
            ck(f"adaptive {dpi}/{stem} = {size}px", im.size == (size, size), f"{im.size}")
    xml = (RES / "mipmap-anydpi-v26" / "ic_launcher.xml").read_text(encoding="utf-8")
    ck("adaptive xml 三层齐", all(s in xml for s in ("background", "foreground", "monochrome")), "")
    bg = (RES / "drawable" / "ic_launcher_bg.xml").read_text(encoding="utf-8")
    ck("衬底色 = 竹青", B.INK in bg, bg.strip().splitlines()[-1])

    # 3. ICO / apple-touch
    ico = ROOT / "app_icon.ico"
    ck("app_icon.ico 存在", ico.exists(), str(ico))
    ico_sizes = set()
    if ico.exists():
        with Image.open(ico) as im:
            ico_sizes = {int(w) for w, _ in im.ico.sizes()}
        ck("ICO 帧齐全", set(ICO_FRAMES) <= ico_sizes, f"got {sorted(ico_sizes)}")
    ati = ROOT / "web" / "apple-touch-icon.png"
    ck("apple-touch = 180px", Image.open(ati).size == (180, 180) if ati.exists() else False, str(ati))

    # 4. 产物与 V2 光栅一致（防止写盘用了旧几何）
    ref = B.raster_all()["V2"]
    for size, p in ((192, RES / "mipmap-xxxhdpi" / "ic_launcher.png"),
                    (48, RES / "mipmap-mdpi" / "ic_launcher.png"),
                    (180, ati)):
        if not p.exists():
            continue
        a = np.asarray(Image.open(p).convert("RGB"), dtype=int)
        b = np.asarray(ref.resize((size, size), Image.LANCZOS).convert("RGB"), dtype=int)
        diff = np.abs(a - b).max(axis=2).mean()
        ck(f"{p.name}@{size} 与 V2 一致", diff < 6.0, f"平均色差 {diff:.2f}")

    # 5. 16px 真实帧可读性（分类像素统计）
    with Image.open(ico) as im:
        im.size = (16, 16)
        im.load()
        small = im.convert("RGBA")
    arr = np.asarray(small)
    alpha = arr[..., 3]
    rgb = arr[..., :3].astype(int)
    n_paper = int(((np.abs(rgb - np.array(B.RGB["PAPER"])).max(axis=2) <= 40) & (alpha > 128)).sum())
    n_mint = int(((np.abs(rgb - np.array(B.RGB["MINT"])).max(axis=2) <= 40) & (alpha > 128)).sum())
    n_ink = int(((np.abs(rgb - np.array(B.RGB["INK"])).max(axis=2) <= 45) & (alpha > 128)).sum())
    fg = n_paper + n_mint
    ck("16px 前景像素 >= 40/256", fg >= 40, f"纸白{n_paper} 薄荷{n_mint} 底{n_ink} 共{fg}")
    ck("16px 两色系都在（不是单块）", n_paper >= 8 and n_mint >= 8, f"纸白{n_paper} 薄荷{n_mint}")
    print("16px 帧分类点阵（# 纸白 / + 薄荷 / . 竹青 / o 其他）:")
    for y in range(16):
        line = ""
        for x in range(16):
            r, g, bl, al = arr[y, x]
            if al < 128:
                line += " "
                continue
            d = {k: int(np.abs(np.array([r, g, bl]) - np.array(v)).max()) for k, v in B.RGB.items()}
            best = min(d, key=d.get)
            line += {"PAPER": "#", "MINT": "+", "INK": "."}[best] if d[best] <= 60 else "o"
        print("   " + line)

    # 16px 专用像素对齐简化版（Windows 托盘 / 浏览器标签页 / ICO 的 16 帧）
    tiny = B.tiny_raster(16)
    ta = B.tiny_audit(tiny)
    ck("16px 简化版无抗锯齿（颜色 ≤4）", ta["colors"] <= 4, str(ta["colors"]))
    ck("16px 简化版纸白格数 ≥15", ta["paper"] >= 15, str(ta["paper"]))
    ck("16px 简化版薄荷格数 ≥40", ta["mint"] >= 40, str(ta["mint"]))
    ck("16px 简化版纸白↔薄荷间隙 ≥1 格", ta["gap"] >= 1, str(ta["gap"]))
    ck("16px 简化版四角透明", set(ta["corner_alpha"]) == {0}, str(ta["corner_alpha"]))
    with Image.open(ROOT / "app_icon.ico") as ic:
        fr16 = ic.ico.getimage((16, 16)).convert("RGBA")
        fr24 = ic.ico.getimage((24, 24)).convert("RGBA")
    same = sum(1 for p, q in zip(list(fr16.getdata()), list(tiny.getdata())) if p == q)
    ck("app_icon.ico 的 16 帧就是简化版原样", same == 256, f"{same}/256")
    c24 = len(fr24.getcolors(maxcolors=99999))
    ck("app_icon.ico 的 24 帧仍是定稿大图（审稿：24px 不换简化版）", c24 > 20, str(c24))
    for nm, px in (("favicon-16.png", 16), ("favicon-16@2x.png", 32)):
        p = ROOT / "web" / nm
        okp = p.is_file()
        dim = Image.open(p).size if okp else (0, 0)
        cols = len(Image.open(p).convert("RGBA").getcolors(maxcolors=99999)) if okp else 0
        ck(f"web/{nm} 存在且 {px}x{px} 且 ≤4 色", okp and dim == (px, px) and cols <= 4,
           f"{dim} {cols}色")
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    ck("首页挂了 16/32 favicon link", 'sizes="16x16" href="/favicon-16.png"' in html
       and 'sizes="32x32" href="/favicon-16@2x.png"' in html)
    apppy = (ROOT / "app.py").read_text(encoding="utf-8")
    ck("PC 端有 favicon 路由且免群组密钥", '@app.get("/favicon-16.png")' in apppy
       and '"/favicon-16.png", "/favicon-16@2x.png", "/favicon.ico",' in apppy)
    java = (ROOT / "android" / "src" / "com" / "filetransfer" / "node" /
            "PeerHttpServer.java").read_text(encoding="utf-8")
    ck("手机端有 favicon 路由且免密钥", 'path.equals("/favicon-16.png")' in java
       and 'if (path.equals("/favicon-16.png") || path.equals("/favicon-16@2x.png")) return true;' in java)
    rt = (ROOT / "android" / "src" / "com" / "filetransfer" / "app" /
          "AndroidNodeRuntime.java").read_text(encoding="utf-8")
    ck("Android openWebAsset 白名单放行 favicon",
       '!"favicon-16.png".equals(name)' in rt and '!"favicon-16@2x.png".equals(name)' in rt)
    print("\n16px 简化版点阵（W=纸白 M=薄荷 .=竹青 空格=透明）:")
    for r in B.tiny_matrix(tiny):
        print("   |" + r + "|")

    print("\n" + "=" * 70)
    for name, ok, detail in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if (detail and not ok) else ""))
    print("=" * 70)
    print(f"共 {len(checks)} 项，失败 {len(fails)} 项")
    for f in fails:
        print("  !", f)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
