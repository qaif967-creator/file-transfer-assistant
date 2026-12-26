#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-001: frontend static extraction into web/ and FastAPI / packaging wiring."""
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import REPO, NODE_EXE, NodeProc, run_cases


def T001_extract_files_exist_non_empty():
    for name, min_size in (("index.html", 8000), ("app.css", 30000), ("app.js", 100000)):
        p = REPO / "web" / name
        assert p.is_file(), f"missing {p}"
        assert p.stat().st_size >= min_size, f"{name} suspiciously small: {p.stat().st_size}"


def T001_css_js_split_complete():
    html = (REPO / "web" / "index.html").read_text(encoding="utf-8")
    css = (REPO / "web" / "app.css").read_text(encoding="utf-8")
    js = (REPO / "web" / "app.js").read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="/static/app.css">' in html
    assert '<script src="/static/app.js"></script>' in html
    assert "<style" not in html and "<script>" not in html
    assert "--self: #95EC69" in css and ".ctx-menu" in css
    for marker in ("function connectWS()", "function loadHistory(", "function openImageViewer(", "function showQR(", "PAGE_VERSION"):
        assert marker in js, f"missing core function {marker}"


def T001_node_syntax_check_ok():
    p = subprocess.run([NODE_EXE, "--check", str(REPO / "web" / "app.js")], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, f"node --check failed: {p.stderr}"


def _with_node(fn):
    with NodeProc() as n:
        return fn(n)


def T001_index_html_served_200():
    def check(n):
        st, hd, body = n.req("GET", "/")
        assert st == 200, f"GET / status {st}"
        assert "text/html" in hd.get("content-type", "")
        txt = body.decode("utf-8")
        assert 'id="chatBox"' in txt and 'id="msgInput"' in txt
        assert "/static/app.css" in txt and "/static/app.js" in txt
        assert "<script>" not in txt
    _with_node(check)


def T001_static_css_js_200_mime():
    def check(n):
        st, hd, body = n.req("GET", "/static/app.css")
        assert st == 200 and "text/css" in hd.get("content-type", "")
        assert b"--self" in body
        st2, hd2, body2 = n.req("GET", "/static/app.js")
        assert st2 == 200 and ("javascript" in hd2.get("content-type", ""))
        assert b"function connectWS()" in body2
    _with_node(check)


def T001_static_traversal_404():
    def check(n):
        for path in ("/static/..%2Fapp.py", "/static/%2e%2e%2fapp.py", "/static/app.py", "/static/sub/x.js"):
            st, _, _ = n.req("GET", path)
            assert st == 404, f"{path} expected 404 got {st}"
    _with_node(check)


def T001_missing_static_404():
    def check(n):
        assert n.req("GET", "/static/missing.js")[0] == 404
        assert n.req("GET", "/apple-touch-icon.png")[0] == 200
    _with_node(check)


def T001_spec_and_apk_script_pack_web():
    spec = (REPO / "文件传输助手.spec").read_text(encoding="utf-8")
    assert "('web', 'web')" in spec, "PyInstaller spec missing web datas"
    sh = (REPO / "build_apk.sh").read_text(encoding="utf-8")
    assert "assets/web/" in sh, "build_apk.sh must package web into assets/web/"


def T001_index_no_inline_megabyte_script():
    app_src = (REPO / "app.py").read_text(encoding="utf-8")
    assert 'HTML_CONTENT = r"""' not in app_src, "app.py still embeds giant HTML_CONTENT"
    assert len(app_src) < 200000, f"app.py still too large ({len(app_src)} chars)"
    idx = (REPO / "web" / "index.html").read_text(encoding="utf-8")
    assert len(idx) < 30000


CASES = {k: v for k, v in globals().items() if k.startswith("T001_")}

if __name__ == "__main__":
    run_cases(CASES)
