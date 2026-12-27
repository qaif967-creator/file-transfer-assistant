#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LinkDrop icon generator (design D "双滴": one file, one copy on the other device).

Fixed rules of this mark:
  * one corner radius for the whole system (228 / 1024)
  * two colours only on the field: paper + mint, plus the pine ground
  * no gradient, no drop shadow, no badge, no outline stack
  * every gap >= 24 at 1024 so 32px still separates the two drops

Outputs
  assets/icon/*.svg                      design sources
  android/res/mipmap-*/ic_launcher.png    legacy launcher (5 densities)
  android/res/mipmap-*/ic_launcher_foreground.png   adaptive foreground
  android/res/mipmap-*/ic_launcher_monochrome.png   Android 13 themed icon
  android/res/drawable/ic_launcher_bg.xml           adaptive background
  android/res/mipmap-anydpi-v26/ic_launcher.xml     adaptive descriptor
  app_icon.ico                            Windows 16..256
  docs/tasks/evidence/T-013/*.png         self-check previews

Run:  python -X utf8 tools/build_icons.py
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets" / "icon"
ANDROID_RES = ROOT / "android" / "res"
EVIDENCE = ROOT / "docs" / "tasks" / "evidence" / "T-013"

INK = "#0B2A22"
PAPER = "#F6F7F3"
MINT = "#45E3A4"

RADIUS = 228
# teardrop: tip (0,-420), bulb r=240 centred on the origin
DROP = "M0 -420 C0 -420 240 -150 240 6 A240 240 0 1 1 -240 6 C-240 -150 0 -420 0 -420 Z"

BIG = (450.0, 545.0, 0.86)
SMALL = (636.0, 701.0, 0.58)
GAP = 96.0  # stroke width in the small drop's local units -> 96*0.58 = 56 at 1024


def drops(gap_color: str = INK, big_fill: str = PAPER, small_fill: str = MINT, gap: bool = True) -> str:
    bx, by, bs = BIG
    sx, sy, ss = SMALL
    halo = (
        f'<path d="{DROP}" fill="{gap_color}" stroke="{gap_color}" stroke-width="{GAP}" '
        f'stroke-linejoin="round"/>' if gap else ""
    )
    return (
        f'<g transform="translate({bx} {by}) scale({bs})"><path d="{DROP}" fill="{big_fill}"/></g>'
        f'<g transform="translate({sx} {sy}) scale({ss})">{halo}<path d="{DROP}" fill="{small_fill}"/></g>'
    )


def svg(inner: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" '
        f'width="1024" height="1024">{inner}</svg>'
    )


FULL_SVG = svg(f'<rect x="0" y="0" width="1024" height="1024" rx="{RADIUS}" fill="{INK}"/>' + drops())
# adaptive foreground: the mask only guarantees a 66/108 circle, so shrink the mark to ~66%
FOREGROUND_SVG = svg(
    '<g transform="translate(512 512) scale(0.665) translate(-512 -512)">'
    + drops(gap_color=INK)
    + "</g>"
)
MONO_SVG = svg(
    '<g transform="translate(512 512) scale(0.665) translate(-512 -512)">'
    f'<g transform="translate({BIG[0]} {BIG[1]}) scale({BIG[2]})"><path d="{DROP}" fill="#FFFFFF"/></g>'
    "</g>"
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
    page.screenshot(path=str(path), omit_background=True,
                    clip={"x": 0, "y": 0, "width": 1024, "height": 1024})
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
    draw = ImageDraw.Draw(img)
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
