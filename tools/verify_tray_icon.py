# -*- coding: utf-8 -*-
r"""用托盘同款 .NET/GDI+ API 实测 app_icon.ico 取到的帧（PY313 + pythonnet 运行）。

背景：Pillow 默认把 ICO 每帧写成 PNG 压缩，GDI+ 解 PNG 帧会出乱码像素；
tools/build_icons.py 已改为 bitmap_format='bmp'（32 位 DIB 帧）。本脚本是这一修复的
真实运行端证据，不靠源码字符串推断。

用法：
  C:\Users\25802\.workbuddy\binaries\python\versions\3.13.12\python.exe -X utf8 tools/verify_tray_icon.py
"""
import json
import pathlib
import sys
import tempfile

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_icons as B  # noqa: E402

import clr  # noqa: F401
clr.AddReference("System.Drawing")
clr.AddReference("System.Windows.Forms")
from System.Drawing import Icon  # noqa: E402
from System.Windows.Forms import SystemInformation  # noqa: E402


def net_frame(ico: pathlib.Path, side: int) -> Image.Image:
    with Icon(str(ico), side, side) as ic:
        assert ic.Width == side and ic.Height == side, f"请求 {side} 取到 {ic.Width}x{ic.Height}"
        tmp = pathlib.Path(tempfile.mkdtemp()) / f"net_{side}.png"
        ic.ToBitmap().Save(str(tmp))
        return Image.open(tmp).convert("RGBA")


def main() -> int:
    ico = ROOT / "app_icon.ico"
    tiny = B.tiny_raster(16)
    side = int(SystemInformation.SmallIconSize.Width)
    f16 = net_frame(ico, 16)
    f24 = net_frame(ico, 24)
    f32 = net_frame(ico, 32)
    tp, gp = list(tiny.getdata()), list(f16.getdata())
    same = sum(1 for a, b in zip(tp, gp) if a == b)
    c16 = len(f16.getcolors(maxcolors=99999))
    c24 = len(f24.getcolors(maxcolors=99999))
    c32 = len(f32.getcolors(maxcolors=99999))
    res = {
        "small_icon_size": side,
        "frame_16_colors": c16,
        "frame_16_rgba_equal_to_tiny": same,
        "frame_16_total": 256,
        "frame_16_center_rgba": list(f16.getpixel((8, 8))),
        "frame_24_colors": c24,
        "frame_32_colors": c32,
        "expected_tiny_center_rgba": list(tiny.getpixel((8, 8))),
        "checks": {
            "system_small_icon_is_16": side == 16,
            "16_frame_equals_tiny_256_of_256": same == 256,
            "16_frame_flat_4_colors": c16 == 4,
            "24_32_stay_full_art": c24 > 20 and c32 > 20,
        },
    }
    out = ROOT / "docs" / "tasks" / "evidence" / "T-015" / "tray_icon_net_check.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if all(res["checks"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
