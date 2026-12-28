#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LinkDrop icon generator (design "榫卯直递": two endpoints interlocked by a direct channel).

Fixed rules of this mark:
  * one outer corner radius for the whole system (228 / 1024)
  * aligned with the real app UI: bamboo #0B8F5A, paper #FFFFFF, mint #9EEBC9
  * no gradient, no drop shadow, no badge, no outline stack, no blur/3D
  * exact analytic tangent-arc rounded polygons, pure closed <path> (no mask/halo hacks)
  * uniform 66px perpendicular channel at 1024 so 16px still separates both halves cleanly
  * monochrome themed icon keeps both halves and the transparent pass channel

Outputs
  assets/icon/*.svg                               design sources
  android/res/mipmap-*/ic_launcher.png            legacy launcher (5 densities)
  android/res/mipmap-*/ic_launcher_foreground.png adaptive foreground
  android/res/mipmap-*/ic_launcher_monochrome.png Android 13 themed icon
  android/res/drawable/ic_launcher_bg.xml         adaptive background
  android/res/mipmap-anydpi-v26/ic_launcher.xml   adaptive descriptor
  app_icon.ico                                    Windows 16..256
  web/apple-touch-icon.png                        iOS / web 180x180
  docs/tasks/evidence/T-013/*.png                 self-check previews

Run:  python -X utf8 tools/build_icons.py
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets" / "icon"
ANDROID_RES = ROOT / "android" / "res"
EVIDENCE = ROOT / "docs" / "tasks" / "evidence" / "T-013"

# Brand palette sampled directly from web/app.css
INK = "#0B8F5A"      # --green: bamboo green ground & pass channel
PAPER = "#FFFFFF"    # --other / .file-card: sender file half
MINT = "#9EEBC9"     # --self: receiver bubble half

RADIUS = 228
ADAPTIVE_SCALE = 0.72  # max outer bounding corner ~297px < 312.89px (33/108 circle)

# Geometry for "榫卯直递" on 1024x1024 (centered at 512, 512)
# Total mark span: x in [180, 844] (w=664), y in [268, 756] (h=488)
Y_TOP = 268.0
Y_MID = 512.0
Y_BOT = 756.0
HALF_H = Y_MID - Y_TOP  # 244.0

X_LEFT = 180.0
X_SHOULDER = 384.0
X_TIP = 552.0           # slope dx=168.0, dy=244.0 -> ~55.45 deg from horizontal
X_RIGHT = 844.0

GAP_PX = 66.0           # exact perpendicular channel width at 1024 (1.03px at 16px)
DIAG_DX = X_TIP - X_SHOULDER
SIN_SLOPE = HALF_H / math.hypot(DIAG_DX, HALF_H)  # 0.82365...
SHIFT_X = GAP_PX / SIN_SLOPE                      # 80.13px horizontal offset

R_OUTER = 84.0
R_SHOULDER = 56.0
R_TIP = 44.0
R_NOTCH = R_TIP + GAP_PX  # 110.0: concentric with left tip for uniform 66px gap
R_LEAD = 26.0

LEFT_PTS = [
    (X_LEFT, Y_TOP),
    (X_SHOULDER, Y_TOP),
    (X_TIP, Y_MID),
    (X_SHOULDER, Y_BOT),
    (X_LEFT, Y_BOT),
]
LEFT_RADII = [R_OUTER, R_SHOULDER, R_TIP, R_SHOULDER, R_OUTER]

RIGHT_PTS = [
    (X_SHOULDER + SHIFT_X, Y_TOP),
    (X_RIGHT, Y_TOP),
    (X_RIGHT, Y_BOT),
    (X_SHOULDER + SHIFT_X, Y_BOT),
    (X_TIP + SHIFT_X, Y_MID),
]
RIGHT_RADII = [R_LEAD, R_OUTER, R_OUTER, R_LEAD, R_NOTCH]

def rounded_poly(points: list[tuple[float, float]], radii: list[float]) -> str:
    """Build a closed SVG path with exact tangent circular arcs at every vertex."""
    n = len(points)
    segs: list[str] = []
    for i in range(n):
        p0 = points[(i - 1) % n]
        p1 = points[i]
        p2 = points[(i + 1) % n]
        v0x, v0y = p0[0] - p1[0], p0[1] - p1[1]
        v2x, v2y = p2[0] - p1[0], p2[1] - p1[1]
        l0 = math.hypot(v0x, v0y)
        l2 = math.hypot(v2x, v2y)
        u0x, u0y = v0x / l0, v0y / l0
        u2x, u2y = v2x / l2, v2y / l2
        dot = max(-1.0, min(1.0, u0x * u2x + u0y * u2y))
        angle = math.acos(dot)
        r = radii[i]
        d = r / math.tan(angle / 2.0)
        if d > l0 * 0.5 or d > l2 * 0.5:
            raise ValueError(f"Corner radius {r} too large at vertex {i} ({p1})")
        t0 = (p1[0] + u0x * d, p1[1] + u0y * d)
        t2 = (p1[0] + u2x * d, p1[1] + u2y * d)
        cross = u0x * u2y - u0y * u2x
        sweep = 1 if cross < 0 else 0
        if i == 0:
            segs.append(f"M {t0[0]:.2f} {t0[1]:.2f}")
        else:
            segs.append(f"L {t0[0]:.2f} {t0[1]:.2f}")
        segs.append(f"A {r:.2f} {r:.2f} 0 0 {sweep} {t2[0]:.2f} {t2[1]:.2f}")
    segs.append("Z")
    return " ".join(segs)

LEFT_PATH = rounded_poly(LEFT_PTS, LEFT_RADII)
RIGHT_PATH = rounded_poly(RIGHT_PTS, RIGHT_RADII)

def mark(left_fill: str = PAPER, right_fill: str = MINT) -> str:
    """Two interlocked rounded halves separated by a uniform negative-space channel."""
    return (
        f'<path d="{LEFT_PATH}" fill="{left_fill}"/>'
        f'<path d="{RIGHT_PATH}" fill="{right_fill}"/>'
    )

def svg(inner: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" '
        f'width="1024" height="1024">{inner}</svg>'
    )

FULL_SVG = svg(f'<rect x="0" y="0" width="1024" height="1024" rx="{RADIUS}" fill="{INK}"/>' + mark())
# adaptive foreground: 66/108 guaranteed circle has r=312.89; 0.72 keeps max corner at ~297px
FOREGROUND_SVG = svg(
    f'<g transform="translate(512 512) scale({ADAPTIVE_SCALE}) translate(-512 -512)">'
    + mark()
    + "</g>"
)
# Android 13 monochrome: keep both halves solid white; transparent channel preserves recognition
MONO_SVG = svg(
    f'<g transform="translate(512 512) scale({ADAPTIVE_SCALE}) translate(-512 -512)">'
    + mark(left_fill="#FFFFFF", right_fill="#FFFFFF")
    + "</g>"
)

BACKGROUND_DRAWABLE = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<shape xmlns:android="http://schemas.android.com/apk/res/android" android:shape="rectangle">\n'
    f'    <solid android:color="{INK}"/>\n'
    "</shape>\n"
)

ADAPTIVE_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
    '    <background android:drawable="@drawable/ic_launcher_bg" />\n'
    '    <foreground android:drawable="@mipmap/ic_launcher_foreground" />\n'
    '    <monochrome android:drawable="@mipmap/ic_launcher_monochrome" />\n'
    "</adaptive-icon>\n"
)

LEGACY = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
ADAPTIVE = {"mdpi": 108, "hdpi": 162, "xhdpi": 216, "xxhdpi": 324, "xxxhdpi": 432}

def render(browser, markup: str, path: Path) -> None:
    page = browser.new_page(viewport={"width": 1024, "height": 1024}, device_scale_factor=1)
    page.set_content(
        '<!doctype html><html><head><style>html,body{margin:0;padding:0;'
        "background:transparent;overflow:hidden}</style></head><body>"
        + markup
        + "</body></html>",
        wait_until="load",
    )
    page.screenshot(
        path=str(path),
        omit_background=True,
        clip={"x": 0, "y": 0, "width": 1024, "height": 1024},
    )
    page.close()

def font(size: int):
    for cand in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\seguisb.ttf"):
        try:
            return ImageFont.truetype(cand, size)
        except Exception:
            continue
    return ImageFont.load_default()

def size_sheet(full: Image.Image, path: Path) -> None:
    """Sizes on the two backgrounds the mark actually lives on."""
    rows = [((238, 240, 243), (64, 68, 74)), ((20, 22, 25), (208, 212, 218))]
    width, height = 760, 2 * 200 + 40
    img = Image.new("RGBA", (width, height), (255, 255, 255, 255))
    f = font(22)
    y = 20
    for bg, fg in rows:
        strip = Image.new("RGBA", (width - 40, 190), bg)
        x = 20
        for size in (128, 96, 64, 48, 32, 16):
            strip.alpha_composite(full.resize((size, size), Image.LANCZOS), (x, 16))
            ImageDraw.Draw(strip).text((x, 160), f"{size}", fill=fg, font=f)
            x += size + 28
        img.alpha_composite(strip, (20, y))
        y += 200
    img.convert("RGB").save(path)

def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (ANDROID_RES / "mipmap-anydpi-v26").mkdir(parents=True, exist_ok=True)
    (ANDROID_RES / "drawable").mkdir(parents=True, exist_ok=True)
    (ROOT / "web").mkdir(parents=True, exist_ok=True)

    (ASSETS / "linkdrop_icon.svg").write_text(FULL_SVG, encoding="utf-8")
    (ASSETS / "linkdrop_foreground.svg").write_text(FOREGROUND_SVG, encoding="utf-8")
    (ASSETS / "linkdrop_monochrome.svg").write_text(MONO_SVG, encoding="utf-8")
    (ANDROID_RES / "mipmap-anydpi-v26" / "ic_launcher.xml").write_text(ADAPTIVE_XML, encoding="utf-8")
    (ANDROID_RES / "drawable" / "ic_launcher_bg.xml").write_text(BACKGROUND_DRAWABLE, encoding="utf-8")

    full_png = EVIDENCE / "icon_preview_1024.png"
    fg_png = EVIDENCE / "icon_foreground_1024.png"
    mono_png = EVIDENCE / "icon_monochrome_1024.png"
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True, args=["--no-proxy-server"])
        except Exception:
            browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
        render(browser, FULL_SVG, full_png)
        render(browser, FOREGROUND_SVG, fg_png)
        render(browser, MONO_SVG, mono_png)
        browser.close()

    full = Image.open(full_png).convert("RGBA")
    fg = Image.open(fg_png).convert("RGBA")
    mono = Image.open(mono_png).convert("RGBA")

    for dpi, size in LEGACY.items():
        d = ANDROID_RES / f"mipmap-{dpi}"
        d.mkdir(parents=True, exist_ok=True)
        full.resize((size, size), Image.LANCZOS).save(d / "ic_launcher.png", optimize=True)
    for dpi, size in ADAPTIVE.items():
        d = ANDROID_RES / f"mipmap-{dpi}"
        fg.resize((size, size), Image.LANCZOS).save(d / "ic_launcher_foreground.png", optimize=True)
        mono.resize((size, size), Image.LANCZOS).save(d / "ic_launcher_monochrome.png", optimize=True)

    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    full.resize((256, 256), Image.LANCZOS).save(ROOT / "app_icon.ico", format="ICO", sizes=ico_sizes)

    # browser tab + iOS home screen use the same mark, so it never drifts from the launcher icon
    full.resize((180, 180), Image.LANCZOS).save(ROOT / "web" / "apple-touch-icon.png", optimize=True)

    size_sheet(full, EVIDENCE / "icon_preview_sizes.png")
    fg.resize((256, 256), Image.LANCZOS).save(EVIDENCE / "icon_preview_foreground.png")
    print("icons generated")

if __name__ == "__main__":
    main()
