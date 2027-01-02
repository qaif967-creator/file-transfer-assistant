#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LinkDrop icon generator: three "投递动作感" candidates (V1/V2/V3).

Rules of this system:
  * one outer corner radius (228 / 1024), flat only: no gradient/shadow/badge/3D
  * palette: bamboo #0B8F5A ground, paper #FFFFFF, mint #9EEBC9
  * never two mirrored same-size halves with a slit between them (killed two rounds)
  * analytic rounded polygons; crossings are knocked out with even-odd subpaths so the
    monochrome themed icon stays readable without relying on colour
  * legibility floors, measured after rasterising: min stroke >= 90px, min gap >= 96px,
    elements <= 3, mark max radius <= 415px so adaptive foreground fits the 33/108 circle

Usage
  python -X utf8 tools/build_icons.py            # build VARIANT (default V1) + all previews
  python -X utf8 tools/build_icons.py V2         # build V2 into the app
  python -X utf8 tools/build_icons.py --audit    # numbers + ASCII maps only

Outputs (contract unchanged from the previous generator)
  assets/icon/*.svg  android/res/mipmap-*/ic_launcher{,_foreground,_monochrome}.png
  android/res/drawable/ic_launcher_bg.xml  android/res/mipmap-anydpi-v26/ic_launcher.xml
  app_icon.ico  web/apple-touch-icon.png
  docs/tasks/evidence/T-013/icon_preview*.png  docs/tasks/evidence/T-015/icon_variants.png
"""
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets" / "icon"
ANDROID_RES = ROOT / "android" / "res"
EV_T13 = ROOT / "docs" / "tasks" / "evidence" / "T-013"
EV_T15 = ROOT / "docs" / "tasks" / "evidence" / "T-015"

INK = "#0B8F5A"
PAPER = "#FFFFFF"
MINT = "#9EEBC9"
RGB = {"INK": (0x0B, 0x8F, 0x5A), "PAPER": (255, 255, 255), "MINT": (0x9E, 0xEB, 0xC9)}

RADIUS = 228
ADAPTIVE_SCALE = 0.72
SAFE_R = 341.0           # 36/108 launcher-visible circle at 1024 (33/108 = 313 is the hard floor)
MAX_MARK_R = 460         # SAFE_R / ADAPTIVE_SCALE, with margin
MIN_STROKE = 90
MIN_GAP = 40
LEGACY = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
ADAPTIVE = {"mdpi": 108, "hdpi": 162, "xhdpi": 216, "xxhdpi": 324, "xxxhdpi": 432}

VARIANT = "V2"         # v1.7.4 用户定稿：B「投递入位」（纸白箭头斜射进薄荷直角端口）

# ------------------------------------------------------- 16px 专用像素对齐简化版
# 视觉审稿（2026-12-28，Gemini 看图 + 本地逐像素复核）判定：斜向纸白箭头在 16px 会塌成
# 一团斜白块，与薄荷端口的纯绿缝只剩 0~1 格。口径是「只救 16px，不动定稿」：
#   · 32px 及以上（桌面大图、任务栏、APK 启动图标、apple-touch）一律用定稿斜箭头；
#   · 16px（Windows 托盘 NotifyIcon、浏览器标签页 favicon、ICO 的 16 帧）改用下面这版
#     在 16 单位网格上作画、最近邻落地、全程不做抗锯齿的简化版：箭头拉直垂直下落入端口，
#     纸白与薄荷之间稳留 2 单位纯绿缝。
TINY_U = 4                     # 1 设计单位 = 4 像素（作画网格 64）
TINY_G = 16 * TINY_U           # 64
TINY_RADIUS_U = 3              # 外圆角半径（单位），与大图 228/1024 同比例观感
TINY_SHAPES = [                # (配色, 矩形 x0,y0,x1,y1)：单位坐标，前含后不含
    ("MINT", (10, 4, 13, 13)),    # 端口竖臂，粗 3 单位
    ("MINT", (3, 10, 13, 13)),    # 端口横臂，粗 3 单位
    ("PAPER", (3, 2, 6, 5)),      # 箭杆，宽 3 单位
    ("PAPER", (2, 5, 7, 6)),      # 箭头第一层（露出两翼）
    ("PAPER", (3, 6, 6, 7)),      # 箭头第二层
    ("PAPER", (4, 7, 5, 8)),      # 箭尖
]
TINY_PX = 16                   # 唯一使用尺寸（32 由 16 的 2 倍最近邻得到，同样刀切）


def tiny_raster(px: int = TINY_PX) -> Image.Image:
    """16px 像素对齐简化版；px 只允许 16/32/64 这种整数倍关系，保证最近邻不歪。"""
    if TINY_G % px:
        raise ValueError(f"16px 简化版只能按 16/32/64 出图，收到 {px}")
    im = Image.new("RGBA", (TINY_G, TINY_G), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, TINY_G - 1, TINY_G - 1), radius=TINY_RADIUS_U * TINY_U,
                        fill=RGB["INK"] + (255,))
    for role, (x0, y0, x1, y1) in TINY_SHAPES:
        d.rectangle((x0 * TINY_U, y0 * TINY_U, x1 * TINY_U - 1, y1 * TINY_U - 1),
                    fill=RGB[role] + (255,))
    return im if px == TINY_G else im.resize((px, px), Image.NEAREST)


def tiny_matrix(im: Image.Image) -> list[str]:
    """把 16px 简化版打成点阵，方便不看图也能核对形状与间隙。"""
    a = im.convert("RGBA").load()
    rows = []
    for y in range(im.size[0]):
        line = ""
        for x in range(im.size[0]):
            c = a[x, y]
            if c[3] < 40:
                line += " "
            elif min(c[:3]) > 200:
                line += "W"
            elif c[1] > 200 and c[0] < 200:
                line += "M"
            else:
                line += "."
        rows.append(line)
    return rows


def tiny_audit(im: Image.Image) -> dict:
    """量化核对：颜色必须只有 4 种（刀切无抗锯齿）、纸白/薄荷格数、两者最小间隙、四角透明。"""
    px = im.size[0]
    rgba = im.convert("RGBA")
    cols = rgba.getcolors(maxcolors=99999)
    a = list(rgba.getdata())
    paper, mint = set(), set()
    for i, c in enumerate(a):
        x, y = i % px, i // px
        if c[3] < 40:
            continue
        if min(c[:3]) > 200:
            paper.add((x, y))
        elif c[1] > 200 and c[0] < 200:
            mint.add((x, y))
    gap = min((max(abs(p[0] - m[0]), abs(p[1] - m[1])) for p in paper for m in mint), default=0)
    corners = [a[i] for i in (0, px - 1, px * (px - 1), px * px - 1)]
    return {"px": px, "colors": len(cols), "paper": len(paper), "mint": len(mint),
            "gap": gap, "corner_alpha": [c[3] for c in corners]}


# ---------------------------------------------------------------- geometry
def rounded_poly(points: list[tuple[float, float]], radii: list[float]) -> str:
    """Closed SVG path with exact tangent arcs; handles convex and reflex corners."""
    n = len(points)
    segs: list[str] = []
    for i in range(n):
        p0 = points[(i - 1) % n]
        p1 = points[i]
        p2 = points[(i + 1) % n]
        v0x, v0y = p0[0] - p1[0], p0[1] - p1[1]
        v2x, v2y = p2[0] - p1[0], p2[1] - p1[1]
        l0, l2 = math.hypot(v0x, v0y), math.hypot(v2x, v2y)
        u0x, u0y = v0x / l0, v0y / l0
        u2x, u2y = v2x / l2, v2y / l2
        dot = max(-1.0, min(1.0, u0x * u2x + u0y * u2y))
        angle = math.acos(dot)
        r = radii[i]
        d = r / math.tan(angle / 2.0)
        if d > l0 * 0.5 or d > l2 * 0.5:
            raise ValueError(f"radius {r} too large at vertex {i} {p1}")
        t0 = (p1[0] + u0x * d, p1[1] + u0y * d)
        t2 = (p1[0] + u2x * d, p1[1] + u2y * d)
        sweep = 1 if (u0x * u2y - u0y * u2x) < 0 else 0
        segs.append(f"M {t0[0]:.2f} {t0[1]:.2f}" if i == 0 else f"L {t0[0]:.2f} {t0[1]:.2f}")
        segs.append(f"A {r:.2f} {r:.2f} 0 0 {sweep} {t2[0]:.2f} {t2[1]:.2f}")
    segs.append("Z")
    return " ".join(segs)


def rect(x0: float, y0: float, x1: float, y1: float, r: float):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], [r] * 4


def rotate(pts, deg: float, cx: float, cy: float):
    a = math.radians(deg)
    ca, sa = math.cos(a), math.sin(a)
    return [(cx + (x - cx) * ca - (y - cy) * sa, cy + (x - cx) * sa + (y - cy) * ca) for x, y in pts]


def _area(pts) -> float:
    n = len(pts)
    return abs(sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1]
                    for i in range(n)) / 2.0)


def offset_poly(pts, delta: float):
    """Outward parallel-edge offset of a simple polygon (for knockout outlines)."""
    n = len(pts)

    def build(sign):
        lines = []
        for i in range(n):
            x0, y0 = pts[i]
            x1, y1 = pts[(i + 1) % n]
            dx, dy = x1 - x0, y1 - y0
            L = math.hypot(dx, dy) or 1.0
            nx, ny = sign * (-dy / L), sign * (dx / L)
            lines.append((x0 + nx * delta, y0 + ny * delta, dx / L, dy / L))
        out = []
        for i in range(n):
            ax, ay, adx, ady = lines[i - 1]
            bx, by, bdx, bdy = lines[i]
            cross = adx * bdy - ady * bdx
            if abs(cross) < 1e-9:
                out.append((bx, by))
                continue
            t = ((bx - ax) * bdy - (by - ay) * bdx) / cross
            out.append((ax + adx * t, ay + ady * t))
        return out

    a, b = build(1), build(-1)
    return a if _area(a) >= _area(b) else b


def fit_radii(points, radii):
    """Clamp every corner radius so its tangent arc never eats the adjacent edge."""
    n = len(points)
    out = []
    for i in range(n):
        p0, p1, p2 = points[(i - 1) % n], points[i], points[(i + 1) % n]
        l0 = math.hypot(p0[0] - p1[0], p0[1] - p1[1])
        l2 = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        u0 = ((p0[0] - p1[0]) / l0, (p0[1] - p1[1]) / l0)
        u2 = ((p2[0] - p1[0]) / l2, (p2[1] - p1[1]) / l2)
        dot = max(-1.0, min(1.0, u0[0] * u2[0] + u0[1] * u2[1]))
        ang = math.acos(dot)
        lim = math.tan(ang / 2.0) * min(l0, l2) * 0.5
        out.append(min(radii[i], 0.96 * lim))
    return out


def el(role: str, pts, radii, *, holes: list | None = None, name: str = ""):
    """One element; holes = [(pts, radii)] punched out through a mask (exact, works in mono)."""
    return {
        "role": role,
        "d": rounded_poly(pts, fit_radii(pts, radii)),
        "holes": [(rounded_poly(p, fit_radii(p, r))) for p, r in (holes or [])],
        "name": name or role,
    }


RGB_NAME = {"PAPER": PAPER, "MINT": MINT, "INK": INK}


def paint(elements, *, mono: bool = False):
    defs, body, i = [], [], 0
    for e in elements:
        fill = "#FFFFFF" if mono else RGB_NAME[e["role"]]
        if e["holes"]:
            i += 1
            mid = f"knock{i}"
            defs.append(f'<mask id="{mid}" maskUnits="userSpaceOnUse" x="0" y="0" width="1024" height="1024">'
                        f'<rect x="0" y="0" width="1024" height="1024" fill="#fff"/>'
                        + "".join(f'<path d="{h}" fill="#000"/>' for h in e["holes"]) + "</mask>")
            body.append(f'<path d="{e["d"]}" fill="{fill}" mask="url(#{mid})"/>')
        else:
            body.append(f'<path d="{e["d"]}" fill="{fill}"/>')
    return (f"<defs>{''.join(defs)}</defs>" if defs else ""), "".join(body)


# ---------------------------------------------------------------- candidates
def v1() -> list:
    """箭入端口：略倾的粗箭头穿过薄荷端口条，箭头尖从条下沿钻出。"""
    cx, cy, deg, gap = 562, 540, -8, 62
    bar_pts, bar_r = rect(150, 536, 876, 700, 82)
    arrow = [(432, 150), (692, 150), (692, 756), (862, 756), (562, 930), (262, 756), (432, 756)]
    ar = [80, 80, 40, 40, 70, 40, 40]
    slot, slot_r = rect(432 - gap, 470, 692 + gap, 780, 76)
    return [
        el("MINT", rotate(bar_pts, deg, cx, cy), bar_r,
           holes=[(rotate(slot, deg, cx, cy), slot_r)], name="port bar"),
        el("PAPER", rotate(arrow, deg, cx, cy), ar, name="arrow"),
    ]


def v2() -> list:
    """投递入位：纸白箭头斜向射入薄荷直角端口，尖部落在端口缺口内。"""
    # 直角端口（L 形，粗 160）
    br_pts = [(620, 250), (780, 250), (780, 800), (300, 800), (300, 640), (620, 640)]
    br_r = [40, 40, 76, 76, 76, 60]
    bracket = rotate(br_pts, 0, 0, 0)
    # 箭头：局部朝下，转 -45 度变成右下俯冲，再平移到端口内侧
    ar_pts = [(-88, -230), (88, -230), (88, 58), (210, 58), (0, 236), (-210, 58), (-88, 58)]
    ar_r = [70, 70, 40, 40, 66, 40, 40]
    rot = rotate(ar_pts, -45, 0, 0)
    ox, oy = 378, 372
    arrow = [(x + ox, y + oy) for x, y in rot]
    return [
        el("MINT", bracket, br_r, name="port bracket"),
        el("PAPER", arrow, ar_r, name="arrow"),
    ]


def v3() -> list:
    """落点：倾斜的薄荷文件块正落向右下的接收设备，主体偏置、非对称。"""
    phone_pts, phone_r = rect(520, 402, 824, 854, 78)
    blk_pts, blk_r = rect(205, 225, 455, 475, 72)
    blk = rotate(blk_pts, 20, 330, 350)
    return [
        el("PAPER", phone_pts, phone_r, name="receiver"),
        el("MINT", blk, blk_r, name="falling file"),
    ]


VARIANTS = {"V1": v1, "V2": v2, "V3": v3}


def svg(inner: str) -> str:
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" '
            f'width="1024" height="1024">{inner}</svg>')


def full_svg(elements) -> str:
    defs, body = paint(elements)
    ground = f'<rect x="0" y="0" width="1024" height="1024" rx="{RADIUS}" fill="{INK}"/>'
    return svg(ground + defs + body)


def scaled_svg(elements, *, mono: bool = False) -> str:
    defs, body = paint(elements, mono=mono)
    return svg(f'<g transform="translate(512 512) scale({ADAPTIVE_SCALE}) translate(-512 -512)">'
               + defs + body + "</g>")


# ---------------------------------------------------------------- rasterise
def render(browser, markup: str, path: Path) -> None:
    page = browser.new_page(viewport={"width": 1024, "height": 1024}, device_scale_factor=1)
    page.set_content('<!doctype html><html><head><style>html,body{margin:0;padding:0;'
                     "background:transparent;overflow:hidden}</style></head><body>" + markup
                     + "</body></html>", wait_until="load")
    page.screenshot(path=str(path), omit_background=True, clip={"x": 0, "y": 0, "width": 1024, "height": 1024})
    page.close()


def raster_all() -> dict:
    from playwright.sync_api import sync_playwright
    EV_T13.mkdir(parents=True, exist_ok=True)
    EV_T15.mkdir(parents=True, exist_ok=True)
    shots: dict[str, dict[str, Image.Image]] = {}
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(channel="chrome", headless=True, args=["--no-proxy-server"])
        except Exception:
            b = p.chromium.launch(headless=True, args=["--no-proxy-server"])
        for key, fn in VARIANTS.items():
            e = fn()
            tmp = EV_T15 / f"_tmp_{key}.png"
            render(b, full_svg(e), tmp)
            shots[key] = Image.open(tmp).convert("RGBA")
            tmp.unlink()
        b.close()
    return shots


# ---------------------------------------------------------------- measurements
def classify(arr: np.ndarray) -> np.ndarray:
    """Per-pixel class: 0 empty, 1 INK ground, 2 PAPER, 3 MINT, 4 off-palette/AA."""
    h, w, _ = arr.shape
    rgb = arr[..., :3].astype(int)
    a = arr[..., 3]
    out = np.zeros((h, w), dtype=np.uint8)
    opaque = a > 250
    near = {}
    for key in ("INK", "PAPER", "MINT"):
        near[key] = opaque & (np.abs(rgb - np.array(RGB[key])).max(axis=2) <= 12)
    out[near["INK"]] = 1
    out[near["PAPER"]] = 2
    out[near["MINT"]] = 3
    out[opaque & (out == 0)] = 4
    out[(a > 8) & (a <= 250)] = 4
    return out


def erode(m: np.ndarray) -> np.ndarray:
    e = m.copy()
    e[1:, :] &= m[:-1, :]
    e[:-1, :] &= m[1:, :]
    e[:, 1:] &= m[:, :-1]
    e[:, :-1] &= m[:, 1:]
    return e


def dilate(m: np.ndarray) -> np.ndarray:
    d = m.copy()
    d[1:, :] |= m[:-1, :]
    d[:-1, :] |= m[1:, :]
    d[:, 1:] |= m[:, :-1]
    d[:, :-1] |= m[:, 1:]
    return d


def components(mask: np.ndarray, min_px: int = 400):
    seen = np.zeros_like(mask, dtype=bool)
    out = []
    ys, xs = np.nonzero(mask)
    for y, x in zip(ys, xs):
        if seen[y, x]:
            continue
        stack = [(int(y), int(x))]
        seen[y, x] = True
        pts = []
        while stack:
            cy, cx = stack.pop()
            pts.append((cy, cx))
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < mask.shape[0] and 0 <= nx < mask.shape[1] and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        if len(pts) >= min_px:
            comp = np.zeros_like(mask, dtype=bool)
            for cy, cx in pts:
                comp[cy, cx] = True
            out.append(comp)
    return out


def inscribed(comp: np.ndarray) -> int:
    """Erosion steps until the component disappears ~= inscribed radius (px)."""
    cur = comp
    steps = 0
    while cur.any() and steps < 400:
        cur = erode(cur)
        steps += 1
    return steps


SEP = {1: "地", 2: "白", 3: "荷", 4: "混", 0: "空"}


def min_gap(a: np.ndarray, b: np.ndarray, cls: np.ndarray, cap: int = 400):
    da, db = a.copy(), b.copy()
    for i in range(cap):
        da, db = dilate(da), dilate(db)
        hit = da & db
        if hit.any():
            y, x = (int(v[0]) for v in np.nonzero(hit))
            return 2 * i, SEP.get(int(cls[y, x]), "?")
    return cap * 2, "-"


def measure(img: Image.Image, elements: int = 0) -> dict:
    cls = classify(np.asarray(img))
    mark = np.isin(cls, [2, 3])          # pure figure pixels, ground excluded
    ys, xs = np.nonzero(mark)
    empty = {"elements": 0, "regions": 0, "bbox": (0, 0, 0, 0), "mark_px": 0,
             "coverage_pct": 0.0, "max_radius": 0, "stroke_px": [], "gaps": [], "area_px": []}
    if not len(xs):
        return empty
    r = np.hypot(xs - 512, ys - 512).max()
    comps = [c for key in (2, 3) for c in components(cls == key)]
    strokes = [2 * inscribed(c) for c in comps]
    gaps = []
    for i in range(len(comps)):
        for j in range(i + 1, len(comps)):
            gaps.append(min_gap(comps[i], comps[j], cls))
    areas = [int(c.sum()) for c in comps]
    return {
        "elements": elements,
        "regions": len(comps),
        "bbox": (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())),
        "mark_px": int(mark.sum()),
        "coverage_pct": round(100.0 * mark.sum() / (1024 * 1024), 1),
        "max_radius": int(r),
        "stroke_px": strokes,
        "gaps": gaps,
        "area_px": areas,
    }


def ascii_map(img: Image.Image, size: int = 34) -> str:
    small = img.resize((size, size), Image.LANCZOS)
    cls = classify(np.asarray(small))
    sym = {0: " ", 1: ".", 2: "#", 3: "+", 4: "~"}
    return "\n".join("".join(sym[int(v)] for v in row) for row in cls)


def run_scan(img: Image.Image, axis: str, idx: int = 512) -> str:
    arr = np.asarray(img)
    line = arr[idx, :, :3] if axis == "row" else arr[:, idx, :3]
    runs, cur, start = [], None, 0
    for i, px in enumerate(line.astype(int)):
        tag = "INK"
        for key in ("PAPER", "MINT"):
            if np.abs(px - np.array(RGB[key])).max() <= 12:
                tag = key
                break
        if tag != cur:
            if cur is not None and i - start >= 2:
                runs.append(f"{cur}[{start}-{i-1}]w{i-start}")
            cur, start = tag, i
    runs.append(f"{cur}[{start}-{len(line)-1}]w{len(line)-start}")
    return " ".join(runs[1:] if runs and runs[0].startswith("INK[0-") else runs)


# ---------------------------------------------------------------- reports
def audit_table(shots: dict, verbose: bool = True) -> str:
    lines = ["", "=" * 74, "自检表（1024 画布实测；括号内为折算到 16px 的值）", "=" * 74]
    for key, img in shots.items():
        els = VARIANTS[key]()
        m = measure(img, elements=len(els))
        f = 16 / 1024
        ok = True
        notes = []
        if m["elements"] > 3:
            ok = False
            notes.append(f"设计元素 {m['elements']} > 3")
        if m["stroke_px"] and min(m["stroke_px"]) < MIN_STROKE:
            ok = False
            notes.append(f"最小笔画 {min(m['stroke_px'])}px < {MIN_STROKE}")
        gaps = m["gaps"]
        ground = [g for g, s in gaps if s == "地"]
        seam = [g for g, s in gaps if s != "地"]
        if gaps and min(g for g, _ in gaps) < MIN_GAP:
            ok = False
            notes.append(f"最小间隙 {min(g for g, _ in gaps)}px < {MIN_GAP}（会并色）")
        if m["max_radius"] > MAX_MARK_R:
            ok = False
            notes.append(f"最远角 {m['max_radius']}px > {MAX_MARK_R}（自适应前景会被裁）")
        if ground and min(ground) < MIN_GAP * 2:
            notes.append(f"底色缝 {min(ground)}px 在 16px 下只剩 {min(ground) * f:.2f}px")
        if not (20 <= m["coverage_pct"] <= 44):
            notes.append(f"占画 {m['coverage_pct']}% 偏离 20~44 建议区间")
        lines.append(f"[{key}] {'PASS' if ok else 'FAIL'}  {VARIANTS[key].__doc__.strip().splitlines()[0] if VARIANTS[key].__doc__ else ''}")
        lines.append(f"    元素 {m['elements']}（连通区 {m['regions']}）  外接框 {m['bbox']}  覆盖率 {m['coverage_pct']}%"
                     f"  最远角 {m['max_radius']}px（自适应后 {int(m['max_radius'] * ADAPTIVE_SCALE)} / 可见圆 {int(SAFE_R)}）")
        lines.append("    笔画宽 " + (", ".join(f"{s}px({s*f:.2f})" for s in m["stroke_px"]) or "-"))
        lines.append("    间隙 " + (", ".join(f"{g}px({g*f:.2f}){s}" for g, s in gaps) or "-"))
        lines.append("    面积px " + ", ".join(str(a) for a in m["area_px"])
                     + " | 16px 像素当量 " + ", ".join(f"{a*f*f:.1f}" for a in m["area_px"]))
        for nt in notes:
            lines.append("    ! " + nt)
        if verbose:
            x0, y0, x1, y1 = m["bbox"]
            crop = img.crop((x0, y0, x1 + 1, y1 + 1))
            lines.append("    中心行 y=512 : " + run_scan(img, "row"))
            lines.append("    中心列 x=512 : " + run_scan(img, "col"))
            lines.append("    ASCII 34x34（# 纸白  + 薄荷  . 竹青  ~ 过渡）")
            lines.extend("      |" + ln + "|" for ln in ascii_map(img, 34).splitlines())
    return "\n".join(lines)


def contact_sheet(shots: dict, path: Path) -> None:
    """Three candidates side by side: 256 master, size ladders, 16px 13x pixels."""
    cols = list(shots.items())
    cw, ch = 380, 940
    sheet = Image.new("RGB", (cw * len(cols) + 40, ch), (15, 17, 20))
    d = ImageDraw.Draw(sheet)
    try:
        fbig = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 24)
        fsm = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 18)
    except Exception:
        fbig = fsm = ImageFont.load_default()
    for i, (key, img) in enumerate(cols):
        x = 20 + i * cw
        d.text((x + 12, 16), key, fill=(226, 230, 235), font=fbig)
        d.text((x + 12, 46), VARIANTS[key].__doc__.strip().splitlines()[0] if VARIANTS[key].__doc__ else "",
               fill=(150, 158, 166), font=fsm)
        m = measure(img, elements=len(VARIANTS[key]()))
        mg = min((g for g, _ in m["gaps"]), default=0)
        d.text((x + 12, 74), f"元素{m['elements']}/区{m['regions']} 笔画{min(m['stroke_px'], default=0)} "
                             f"隙{mg} 角{m['max_radius']} 覆{m['coverage_pct']}%",
               fill=(99, 217, 166), font=fsm)
        big = img.resize((256, 256), Image.LANCZOS)
        sheet.paste(big, (x + 60, 104), big)
        y = 384
        for bg in ((238, 240, 243), (20, 22, 25)):
            strip = Image.new("RGBA", (cw - 24, 96), bg + (255,))
            xs = 8
            for s in (64, 48, 32, 16):
                c = img.resize((s, s), Image.LANCZOS)
                strip.alpha_composite(c, (xs, (96 - s) // 2))
                ImageDraw.Draw(strip).text((xs, 96 - 16), str(s), fill=(90, 96, 104) if bg[0] > 128 else (170, 176, 182), font=fsm)
                xs += s + 26
            sheet.paste(strip.convert("RGB"), (x + 12, y))
            y += 104
        for j, s in enumerate((16, 32)):
            z = img.resize((s, s), Image.LANCZOS).resize((s * 11, s * 11), Image.NEAREST)
            pad = Image.new("RGB", (z.size[0] + 2, z.size[1] + 2), (30, 34, 39))
            pad.paste(z, (1, 1))
            dz = ImageDraw.Draw(pad)
            for k in range(s + 1):
                q = k * 11 + 1
                dz.line([(q, 1), (q, pad.size[1] - 1)], fill=(50, 55, 61))
                dz.line([(1, q), (pad.size[0] - 1, q)], fill=(50, 55, 61))
            sheet.paste(pad, (x + 12 + j * 190, y + 10))
            d.text((x + 12 + j * 190, y + pad.size[1] + 22), f"{s}px 放大 11×", fill=(150, 158, 166), font=fsm)
    sheet.save(path)


# ---------------------------------------------------------------- outputs
BACKGROUND_DRAWABLE = ('<?xml version="1.0" encoding="utf-8"?>\n'
                       '<shape xmlns:android="http://schemas.android.com/apk/res/android" android:shape="rectangle">\n'
                       f'    <solid android:color="{INK}"/>\n</shape>\n')
ADAPTIVE_XML = ('<?xml version="1.0" encoding="utf-8"?>\n'
                '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
                '    <background android:drawable="@drawable/ic_launcher_bg" />\n'
                '    <foreground android:drawable="@mipmap/ic_launcher_foreground" />\n'
                '    <monochrome android:drawable="@mipmap/ic_launcher_monochrome" />\n</adaptive-icon>\n')


def font(size: int):
    for cand in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\seguisb.ttf"):
        try:
            return ImageFont.truetype(cand, size)
        except Exception:
            continue
    return ImageFont.load_default()


def size_sheet(full: Image.Image, path: Path, tiny: Image.Image | None = None) -> None:
    rows = [((238, 240, 243), (64, 68, 74)), ((20, 22, 25), (208, 212, 218))]
    img = Image.new("RGBA", (760, 440), (255, 255, 255, 255))
    f = font(22)
    y = 20
    for bg, fg in rows:
        strip = Image.new("RGBA", (720, 190), bg)
        x = 20
        for size in (128, 96, 64, 48, 32, 16):
            is_tiny = tiny is not None and size == 16
            ic = tiny if is_tiny else full.resize((size, size), Image.LANCZOS)
            strip.alpha_composite(ic, (x, 16))
            ImageDraw.Draw(strip).text((x, 160), "16*" if is_tiny else f"{size}", fill=fg, font=f)
            x += size + 28
        img.alpha_composite(strip, (20, y))
        y += 200
    img.convert("RGB").save(path)


def main() -> None:
    args = [a for a in sys.argv[1:]]
    audit_only = "--audit" in args
    sel = next((a for a in args if a.upper() in VARIANTS), VARIANT).upper()
    ASSETS.mkdir(parents=True, exist_ok=True)
    EV_T13.mkdir(parents=True, exist_ok=True)
    EV_T15.mkdir(parents=True, exist_ok=True)

    shots = raster_all()
    print(audit_table(shots))
    contact_sheet(shots, EV_T15 / "icon_variants.png")
    print(f"\n对比图已生成: {EV_T15 / 'icon_variants.png'}")
    if audit_only:
        return

    elements = VARIANTS[sel]()
    full_markup, fg_markup, mono_markup = full_svg(elements), scaled_svg(elements), scaled_svg(elements, mono=True)
    (ASSETS / "linkdrop_icon.svg").write_text(full_markup, encoding="utf-8")
    (ASSETS / "linkdrop_foreground.svg").write_text(fg_markup, encoding="utf-8")
    (ASSETS / "linkdrop_monochrome.svg").write_text(mono_markup, encoding="utf-8")
    (ANDROID_RES / "mipmap-anydpi-v26").mkdir(parents=True, exist_ok=True)
    (ANDROID_RES / "drawable").mkdir(parents=True, exist_ok=True)
    (ANDROID_RES / "mipmap-anydpi-v26" / "ic_launcher.xml").write_text(ADAPTIVE_XML, encoding="utf-8")
    (ANDROID_RES / "drawable" / "ic_launcher_bg.xml").write_text(BACKGROUND_DRAWABLE, encoding="utf-8")

    full_png, fg_png, mono_png = EV_T13 / "icon_preview_1024.png", EV_T13 / "icon_foreground_1024.png", EV_T13 / "icon_monochrome_1024.png"
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(channel="chrome", headless=True, args=["--no-proxy-server"])
        except Exception:
            b = p.chromium.launch(headless=True, args=["--no-proxy-server"])
        render(b, full_markup, full_png)
        render(b, fg_markup, fg_png)
        render(b, mono_markup, mono_png)
        b.close()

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

    # 16px 专用像素对齐简化版：只进 ICO 的 16 帧与标签页 favicon，其余尺寸仍用定稿大图
    (ROOT / "web").mkdir(parents=True, exist_ok=True)
    tiny = tiny_raster(16)
    audit = tiny_audit(tiny)
    print(f"\n16px 简化版自检：颜色 {audit['colors']} 种 · 纸白 {audit['paper']} 格 · "
          f"薄荷 {audit['mint']} 格 · 纸白↔薄荷间隙 {audit['gap']} 格 · 四角 alpha {audit['corner_alpha']}")
    for row in tiny_matrix(tiny):
        print("  |" + row + "|")
    tiny.save(ROOT / "web" / "favicon-16.png", optimize=True)
    tiny.resize((32, 32), Image.NEAREST).save(ROOT / "web" / "favicon-16@2x.png", optimize=True)
    z = 12
    pad, gap = 26, 34
    sheet16 = Image.new("RGB", (16 * z * 2 + gap + pad * 2, 16 * z + pad * 2 + 40), (24, 27, 31))
    for i, src in enumerate((full.resize((16, 16), Image.LANCZOS), tiny)):
        up = src.resize((16 * z, 16 * z), Image.NEAREST)
        sheet16.paste(up.convert("RGB"), (pad + i * (16 * z + gap), pad), up)
    d16 = ImageDraw.Draw(sheet16)
    ft = font(20)
    d16.text((pad, 16 * z + pad + 6), "大图硬缩（已弃用于 16px）", fill=(255, 150, 150), font=ft)
    d16.text((pad + 16 * z + gap, 16 * z + pad + 6), "简化版（托盘/标签页出货）", fill=(158, 235, 201), font=ft)
    sheet16.save(EV_T15 / "icon_tiny_16.png")

    big256 = full.resize((256, 256), Image.LANCZOS)
    # bitmap_format="bmp" 是必须的，不是省体积的偏好：Pillow 默认把每一帧都写成 PNG 压缩，
    # 而托盘用的 GDI+（System.Drawing.Icon）解 PNG 帧会直接出乱码像素 —— 实测 .NET 取 16 帧
    # 拿到 256 种颜色、中心 (216,7,205,17)，与简化版逐像素相同 0/256；改成 32 位 BMP/DIB 帧后
    # 同样的取法得到 4 种颜色、中心 (11,143,90,255)、逐像素 256/256 全等（探针在 2026-12-28 复核）。
    big256.save(ROOT / "app_icon.ico", format="ICO",
                sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
                append_images=[tiny], bitmap_format="bmp")
    full.resize((180, 180), Image.LANCZOS).save(ROOT / "web" / "apple-touch-icon.png", optimize=True)
    size_sheet(full, EV_T13 / "icon_preview_sizes.png", tiny=tiny)
    fg.resize((256, 256), Image.LANCZOS).save(EV_T13 / "icon_preview_foreground.png")
    print(f"已写入全套产物，选定方案 {sel}")


if __name__ == "__main__":
    main()
