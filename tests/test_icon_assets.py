#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-015: v1.7.4 图标定稿（V2「投递入位」）产物契约 + 小尺寸可读性自检。

全部走已落盘产物，不重新起浏览器，保证可重复、可离线跑。
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import REPO, run_cases  # noqa: E402

sys.path.insert(0, str(REPO / "tools"))
import build_icons as B  # noqa: E402

ASSETS = REPO / "assets" / "icon"
RES = REPO / "android" / "res"
EV13 = REPO / "docs" / "tasks" / "evidence" / "T-013"
EV15 = REPO / "docs" / "tasks" / "evidence" / "T-015"
SELECTED = "v2"          # 用户 2026-12-28 选定 B「投递入位」
ICO_FRAMES = {16, 24, 32, 48, 64, 128, 256}
LEGACY_SIZES = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
ADAPTIVE_SIZES = {"mdpi": 108, "hdpi": 162, "xhdpi": 216, "xxhdpi": 324, "xxxhdpi": 432}


def _preview_1024() -> Image.Image:
    p = EV13 / "icon_preview_1024.png"
    assert p.is_file(), f"缺少 1024 主图预览: {p}"
    return Image.open(p).convert("RGBA")


def _classes(img: Image.Image) -> np.ndarray:
    return B.classify(np.asarray(img))


def T015_icon_assets_match_selected_variant():
    """落盘 SVG 必须与定稿几何逐字一致，防止误用被否掉的旧稿。"""
    fn = getattr(B, SELECTED)
    want_full, want_fg, want_mono = (B.full_svg(fn()), B.scaled_svg(fn()),
                                     B.scaled_svg(fn(), mono=True))
    got_full = (ASSETS / "linkdrop_icon.svg").read_text(encoding="utf-8").strip()
    got_fg = (ASSETS / "linkdrop_foreground.svg").read_text(encoding="utf-8").strip()
    got_mono = (ASSETS / "linkdrop_monochrome.svg").read_text(encoding="utf-8").strip()
    assert got_full == want_full.strip(), "主 SVG 与定稿几何不一致"
    assert got_fg == want_fg.strip(), "前景 SVG 与定稿几何不一致"
    assert got_mono == want_mono.strip(), "单色 SVG 与定稿几何不一致"
    assert got_mono.count(f'fill="{B.PAPER}"') >= 1, "单色稿必须只有纸白"
    assert B.MINT not in got_mono and B.INK not in got_mono, "单色稿混进了品牌色"


def T015_icon_android_asset_contract():
    """安卓 legacy + adaptive + monochrome 三层尺寸与衬底必须齐。"""
    assert (RES / "mipmap-anydpi-v26" / "ic_launcher.xml").is_file()
    xml = (RES / "mipmap-anydpi-v26" / "ic_launcher.xml").read_text(encoding="utf-8")
    for layer in ("background", "foreground", "monochrome"):
        assert layer in xml, f"adaptive xml 缺 {layer} 层"
    bg = (RES / "drawable" / "ic_launcher_bg.xml").read_text(encoding="utf-8")
    assert B.INK in bg, f"衬底不是竹青 {B.INK}"
    for dpi, size in LEGACY_SIZES.items():
        p = RES / f"mipmap-{dpi}" / "ic_launcher.png"
        assert p.is_file() and Image.open(p).size == (size, size), f"legacy {dpi} 图标不对: {p}"
    for dpi, size in ADAPTIVE_SIZES.items():
        for stem in ("ic_launcher_foreground", "ic_launcher_monochrome"):
            p = RES / f"mipmap-{dpi}" / f"{stem}.png"
            assert p.is_file() and Image.open(p).size == (size, size), f"adaptive {dpi}/{stem} 不对: {p}"


def T015_icon_desktop_and_web_assets():
    ico_p = REPO / "app_icon.ico"
    assert ico_p.is_file(), "缺 app_icon.ico"
    with Image.open(ico_p) as im:
        frames = {int(w) for w, _ in im.ico.sizes()}
    assert ICO_FRAMES <= frames, f"ico 帧不全: {sorted(frames)}"
    ati = REPO / "web" / "apple-touch-icon.png"
    assert ati.is_file() and Image.open(ati).size == (180, 180), "apple-touch-icon 不是 180px"
    html = (REPO / "web" / "index.html").read_text(encoding="utf-8")
    assert "apple-touch-icon" in html and "icon" in html, "index.html 没挂上网页图标"


def T015_icon_flat_brand_palette_only():
    """只准竹青底 + 薄荷 + 纸白，禁渐变/投影/3D/玻璃。"""
    for f in ("linkdrop_icon.svg", "linkdrop_foreground.svg", "linkdrop_monochrome.svg"):
        t = (ASSETS / f).read_text(encoding="utf-8").lower()
        for banned in ("gradient", "filter", "fegaussian", "shadow", "blur", "matrix3d"):
            assert banned not in t, f"{f} 含禁用效果 {banned}"
    img = _preview_1024()
    colors = {tuple(int(v) for v in px) for px in np.asarray(img.convert("RGB")).reshape(-1, 3)[::37]}
    core = {B.RGB["INK"], B.RGB["PAPER"], B.RGB["MINT"]}
    exact = sum(1 for px in np.asarray(img.convert("RGB")).reshape(-1, 3) if tuple(int(v) for v in px) in core)
    total = img.width * img.height
    assert exact / total > 0.93, f"纯色占比仅 {exact / total:.3f}，疑似混入额外颜色"
    near = sum(1 for c in colors if any(max(abs(a - b) for a, b in zip(c, k)) <= 6 for k in core))
    assert near >= 3, f"三色系不齐: 采样到 {len(colors)} 色"


def T015_icon_designed_for_corner_radius():
    svg = (ASSETS / "linkdrop_icon.svg").read_text(encoding="utf-8")
    assert f'rx="{B.RADIUS}"' in svg, f"外圆角不是 {B.RADIUS}/1024"


def T015_icon_mark_fits_android_adaptive_safe_circle():
    """自适应前景缩 0.72 后必须落在 launcher 圆形可见区内，否则手机上被裁。"""
    img = _preview_1024()
    m = B.measure(img, elements=len(getattr(B, SELECTED)()))
    scaled = m["max_radius"] * B.ADAPTIVE_SCALE
    assert scaled <= B.SAFE_R, (f"前景最远角 {m['max_radius']}px 缩到 {scaled:.0f}px，"
                                f"超出圆形可见区 {B.SAFE_R:.0f}px")
    assert m["max_radius"] <= B.MAX_MARK_R, f"标记最远角 {m['max_radius']}px > {B.MAX_MARK_R}px"


def T015_icon_strokes_and_gaps_survive_16px():
    """粗到 16px 还能分开：笔画 >=90px、间隙 >=40px（16px 下约 0.6px 以上）。"""
    img = _preview_1024()
    m = B.measure(img, elements=len(getattr(B, SELECTED)()))
    assert m["elements"] <= 3, f"设计元素 {m['elements']} 个，超过 3 个（小尺寸必糊）"
    assert m["stroke_px"] and min(m["stroke_px"]) >= B.MIN_STROKE, \
        f"最小笔画 {min(m['stroke_px'], default=0)}px < {B.MIN_STROKE}px"
    gaps = [g for g, _ in m["gaps"]]
    assert not gaps or min(gaps) >= B.MIN_GAP, f"最小间隙 {min(gaps, default=0)}px < {B.MIN_GAP}px"
    assert 14 <= m["coverage_pct"] <= 46, f"占画 {m['coverage_pct']}% 偏离 14~46"


def T015_icon_rendered_16px_frame_stays_legible():
    """直接量 app_icon.ico 里的 16px 真帧：前景像素够、两色都还在、没并成一坨。"""
    with Image.open(REPO / "app_icon.ico") as im:
        im.size = (16, 16)
        im.load()
        frame = im.convert("RGBA")
    arr = np.asarray(frame)
    alpha = arr[..., 3] > 128
    rgb = arr[..., :3].astype(int)

    def near(name, tol):
        d = np.abs(rgb - np.array(B.RGB[name])).max(axis=2)
        return int(((d <= tol) & alpha).sum())

    paper, mint, ink = near("PAPER", 40), near("MINT", 40), near("INK", 45)
    assert paper + mint >= 40, f"16px 前景只有 {paper + mint}/256 像素（纸白{paper} 薄荷{mint}）"
    assert paper >= 8, f"16px 纸白只剩 {paper} 像素"
    assert mint >= 8, f"16px 薄荷只剩 {mint} 像素"
    assert ink >= 30, f"16px 竹青衬底只剩 {ink} 像素，主体可能铺满"


def T015_icon_tiny16_is_pixel_aligned():
    """16px 专用简化版必须刀切无抗锯齿、形状齐、纸白与薄荷之间留得住缝。"""
    tiny = B.tiny_raster(16)
    assert tiny.size == (16, 16), f"16px 版尺寸不对: {tiny.size}"
    a = B.tiny_audit(tiny)
    assert a["colors"] <= 4, f"16px 版出现 {a['colors']} 种颜色，抗锯齿没关掉"
    assert a["paper"] >= 15, f"16px 纸白只剩 {a['paper']} 格"
    assert a["mint"] >= 40, f"16px 薄荷只剩 {a['mint']} 格"
    assert a["gap"] >= 1, f"16px 纸白与薄荷间隙只有 {a['gap']} 格（会粘成一坨）"
    assert set(a["corner_alpha"]) == {0}, f"16px 四角没保持透明: {a['corner_alpha']}"
    rows = B.tiny_matrix(tiny)
    assert any("WWW" in r for r in rows), f"16px 箭杆没成行: {rows}"
    assert sum(r.count("W") for r in rows) == a["paper"], "点阵与像素统计不一致"


def T015_icon_ico_16_frame_is_tiny_variant():
    """app_icon.ico 的 16 帧必须是简化版原样（托盘/标签页就吃这一帧），24 帧仍是定稿大图。"""
    tiny = B.tiny_raster(16)
    with Image.open(REPO / "app_icon.ico") as im:
        got16 = im.ico.getimage((16, 16)).convert("RGBA")
        got24 = im.ico.getimage((24, 24)).convert("RGBA")
    assert got16.size == (16, 16)
    same = sum(1 for p, q in zip(list(got16.getdata()), list(tiny.getdata())) if p == q)
    assert same == 256, f"ICO 16 帧与简化版不一致（{same}/256 格相同）"
    assert len(got24.getcolors(maxcolors=99999)) > 20, \
        "ICO 24 帧颜色太少，像是被换成了像素对齐版（审稿结论：24px 应保留定稿斜箭头）"


def T015_icon_ico_frames_are_dib_not_png():
    """ICO 每帧必须是 32 位 BMP/DIB，不能是 PNG 压缩帧 —— 托盘用的 GDI+ 解 PNG 帧会出乱码像素。

    实测（PY313 + pythonnet，2026-12-28）：Pillow 默认写出的全 PNG 帧 ICO，用
    `Icon(ico, 16, 16).ToBitmap()` 取到 256 种颜色、中心 (216,7,205,17)、与简化版相同 0/256；
    改成 bitmap_format="bmp" 后同样的取法得到 4 种颜色、中心 (11,143,90,255)、相同 256/256。
    体积 23KB → 361KB 是可接受代价（EXE 本身 19MB）。
    """
    import struct
    raw = (REPO / "app_icon.ico").read_bytes()
    count = struct.unpack("<H", raw[4:6])[0]
    assert count == 7, f"ICO 帧数 {count}，应为 16/24/32/48/64/128/256 七帧"
    png_frames, sizes = [], []
    for i in range(count):
        ent = raw[6 + 16 * i: 6 + 16 * i + 16]
        w, bit = ent[0] or 256, struct.unpack("<H", ent[6:8])[0]
        off = struct.unpack("<I", ent[12:16])[0]
        sizes.append(w)
        assert bit == 32, f"ICO {w}px 帧位深 {bit}，应为 32 位"
        if raw[off:off + 4] == b"\x89PNG":
            png_frames.append(w)
    assert sizes == [16, 24, 32, 48, 64, 128, 256], f"ICO 帧尺寸异常: {sizes}"
    assert not png_frames, (
        f"app_icon.ico 有 {len(png_frames)} 帧是 PNG 压缩（{png_frames}px），"
        "Windows 托盘会解码成乱码像素，tools/build_icons.py 必须用 bitmap_format='bmp' 重写")


def T015_icon_tray_picks_system_small_icon_frame():
    """托盘必须按系统小图标尺寸点帧，并有三级回退（否则 16px 简化版白做）。"""
    app = (REPO / "app.py").read_text(encoding="utf-8")
    start = app.index("def _app_icon_candidates(")
    seg = app[start:start + app[start + 10:].index("\ndef ") + 10]
    assert "WEB_DIR / \"app_icon.ico\"" in seg, "缺 PyInstaller 打包内图标回退（WEB_DIR = _MEIPASS/web）"
    assert 'BASE_DIR / "app_icon.ico"' in seg, "缺 EXE 数据目录图标回退（用户可能直接双击 dist 里的包）"
    tray = app[app.index("def _install_tray("):]
    assert "_app_icon_candidates()" in tray, "托盘没优先吃 app_icon.ico"
    assert "SystemInformation.SmallIconSize" in tray, "托盘没按系统小图标尺寸点帧"
    assert "Icon(str(cand), side, side)" in tray, "托盘缺按尺寸挑帧的调用"
    assert "Icon.ExtractAssociatedIcon" in tray, "托盘缺 EXE 资源兜底"
    assert "SystemIcons.Application" in tray, "托盘缺系统图标兜底"
    assert "ContextMenuStrip, NotifyIcon, SystemInformation," in tray, \
        "托盘没从 System.Windows.Forms 导入 SystemInformation（点帧会 NameError 走兜底）"


def T015_icon_web_favicon_wired():
    """web 里要真有 16/32 favicon，且 PC 与手机两端都有路由、首页有 link。"""
    for name, size in (("favicon-16.png", 16), ("favicon-16@2x.png", 32)):
        p = REPO / "web" / name
        assert p.is_file(), f"缺 {p}"
        with Image.open(p) as im:
            assert im.size == (size, size), f"{name} 尺寸 {im.size}"
            cols = len(im.convert("RGBA").getcolors(maxcolors=99999))
        assert cols <= 4, f"{name} 有 {cols} 种颜色，不是像素对齐原图"
    html = (REPO / "web" / "index.html").read_text(encoding="utf-8")
    assert 'sizes="16x16" href="/favicon-16.png"' in html, "首页没挂 16px favicon"
    assert 'sizes="32x32" href="/favicon-16@2x.png"' in html, "首页没挂 32x favicon"
    app = (REPO / "app.py").read_text(encoding="utf-8")
    assert '@app.get("/favicon-16.png")' in app, "PC 端缺 /favicon-16.png 路由"
    assert '@app.get("/favicon.ico")' in app, "PC 端缺 /favicon.ico 路由"
    assert '"/favicon-16.png", "/favicon-16@2x.png", "/favicon.ico",' in app, \
        "favicon 没进免群组密钥白名单"
    java = (REPO / "android" / "src" / "com" / "filetransfer" / "node" /
            "PeerHttpServer.java").read_text(encoding="utf-8")
    assert 'path.equals("/favicon-16.png")' in java, "手机端缺 /favicon-16.png 处理"
    assert 'path.equals("/favicon-16@2x.png")' in java, "手机端缺 32x favicon 处理"
    # 关键：AssetManager 读取有个文件名白名单，漏了它路由永远 404（真机就是坏的）
    rt = (REPO / "android" / "src" / "com" / "filetransfer" / "app" /
          "AndroidNodeRuntime.java").read_text(encoding="utf-8")
    assert '!"favicon-16.png".equals(name)' in rt, "Android openWebAsset 白名单没放 favicon-16.png"
    assert '!"favicon-16@2x.png".equals(name)' in rt, "Android openWebAsset 白名单没放 favicon-16@2x.png"
    # 托盘必须优先读 app_icon.ico（能拿到真 16 帧），不能只靠 ExtractAssociatedIcon 的 32×32
    assert "for cand in _app_icon_candidates():" in app and "icon = Icon(str(cand))" in app, \
        "托盘没优先用 app_icon.ico，16px 简化版会被 Windows 二次缩放"
    assert "icon = Icon.ExtractAssociatedIcon" in app.split("_app_icon_candidates()")[-1], \
        "托盘缺 ExtractAssociatedIcon 兜底"
    spec = (REPO / "文件传输助手.spec").read_text(encoding="utf-8")
    assert "datas += [('app_icon.ico', 'web')]" in spec, "spec 没把 app_icon.ico 打进 EXE 的 web 资源"


def T015_icon_evidence_files_present():
    for name, lo in (("icon_variants.png", 20000), ("icon_review_decision.html", 40000),
                     ("icon_final_v2.html", 20000), ("icon_tiny_16.png", 4000),
                     ("icon_tiny_16_ship.png", 40000)):
        p = EV15 / name
        assert p.is_file() and p.stat().st_size > lo, f"证据缺失或过小: {p} ({p.stat().st_size if p.is_file() else 0}B)"
    for name in ("icon_preview_1024.png", "icon_preview_sizes.png", "icon_preview_foreground.png"):
        p = EV13 / name
        assert p.is_file() and p.stat().st_size > 1000, f"预览缺失: {p}"


CASES = {k: v for k, v in globals().items() if k.startswith("T015_")}

if __name__ == "__main__":
    run_cases(CASES)
