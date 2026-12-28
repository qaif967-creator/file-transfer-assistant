# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = []
binaries = []
hiddenimports = []
# python-multipart 必须显式收集：FastAPI 的 File / Form 参数是按需导入它的，打包工具静态扫描扫不到。
# v1.5.0 的安装包就是漏了它，双击后直接打不开。
tmp_ret = collect_all('python_multipart')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('uvicorn')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('websockets')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('webview')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('clr_loader')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('pythonnet')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]

# 前端页面与静态资源目录（index.html / app.css / app.js / 图标），打包后位于 _MEIPASS/web
datas += [('web', 'web')]
# app_icon.ico 必须随包：浏览器默认抢 /favicon.ico 时，托盘与标签页才能拿到 7 帧完整版
# （否则 app.py 只能拿 16px PNG 现拼单帧兜底）。EXE 自身图标走 icon=，与此无关。
datas += [('app_icon.ico', 'web')]
hiddenimports += ['peer_sync']


a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 这些库与本软件无关，避免本机安装的额外依赖被打进 onefile 安装包。
    excludes=[
        'numpy', 'pandas', 'scipy', 'matplotlib', 'PIL',
        'playwright', 'selenium', 'pyppeteer',
        'PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'tkinter',
        'pytest', 'IPython', 'notebook',
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='LinkDrop_v1.7.4_Windows',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app_icon.ico'],
)
