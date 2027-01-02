#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-011: v1.7.1 UX polish — viewer chrome fade, clean device-circle panel, single-time search/fav,
single copy entry & clean menus, minimal device dialog; clipboard dual-format & local import backend."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _runner import NodeProc, REPO, multipart_body, run_cases
from test_ui_e2e import BrowserHarness, make_png, post_text
from playwright.sync_api import expect

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


def _upload(n, name, data, device="电脑", sender="u1"):
    body, ct = multipart_body({"sender_id": sender, "device_name": device}, "file", name, data)
    st, _, up, _ = n.jreq("POST", "/api/upload", body=body, headers={"Content-Type": ct})
    assert st == 200, f"upload failed {st}"
    return up["message"]


def _close_overlays(page):
    for _ in range(6):
        open_any = page.evaluate(
            "document.querySelector('.modal.open') || document.getElementById('searchPage').classList.contains('open') || document.getElementById('favPage').classList.contains('open')"
        )
        if not open_any:
            break
        page.evaluate("window.__handleBack()")
        page.wait_for_timeout(260)


def T011_e2e_viewer_chrome_fades_and_restores_smoothly():
    with NodeProc() as n:
        img = _upload(n, "过渡测试图.png", make_png(48, 32))
        assert img["type"] == "image"
        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.wait_for_function("document.querySelectorAll('#chatBox .img-bubble img').length >= 1", timeout=10000)
            b.page.wait_for_function("document.getElementById('onlineCount').textContent === '1台'", timeout=10000)

            b.page.locator("#chatBox .img-bubble").first.click()
            b.page.wait_for_function("document.getElementById('imgViewer').classList.contains('open') && document.body.classList.contains('viewer-chrome-hidden')", timeout=5000)
            dur = b.page.evaluate("getComputedStyle(document.querySelector('.header')).transitionDuration")
            assert "0.2s" in dur, f"header transitionDuration should be 0.2s, got {dur}"
            # 200ms 淡出后，顶栏与输入栏都不应还清晰可见
            b.page.wait_for_timeout(280)
            op_header = b.page.evaluate("parseFloat(getComputedStyle(document.querySelector('.header')).opacity)")
            op_input = b.page.evaluate("parseFloat(getComputedStyle(document.querySelector('.input-area')).opacity)")
            assert op_header < 0.05 and op_input < 0.05, f"chrome should be faded out, got {op_header}/{op_input}"
            # 等飞行落定
            b.page.wait_for_timeout(1300)

            # 关闭：chrome 应在图片仍飞回、预览层还 open 时就开始恢复（不再等落地后瞬现）
            st = b.page.evaluate("""() => new Promise(resolve => {
              const v = document.getElementById('imgViewer');
              const state = { seenRestoreWhileOpen: false, closed: false };
              function check() {
                if (!document.body.classList.contains('viewer-chrome-hidden') && v.classList.contains('open')) {
                  state.seenRestoreWhileOpen = true;
                }
                if (!v.classList.contains('open')) {
                  state.closed = true;
                  mo.disconnect();
                  clearTimeout(timer);
                  resolve(state);
                }
              }
              const mo = new MutationObserver(check);
              mo.observe(document.body, { attributes: true, attributeFilter: ['class'] });
              mo.observe(v, { attributes: true, attributeFilter: ['class'] });
              const timer = setTimeout(() => { mo.disconnect(); resolve(state); }, 5000);
              window.__handleBack();
            })""")
            assert st["seenRestoreWhileOpen"] and st["closed"], f"chrome did not restore during close flight: {st}"
            b.page.wait_for_timeout(260)
            op_after = b.page.evaluate("parseFloat(getComputedStyle(document.querySelector('.header')).opacity)")
            assert op_after > 0.99 and not b.page.evaluate("document.body.classList.contains('viewer-chrome-hidden')")
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T011_e2e_device_circle_panel_layout_and_more_menu_clean():
    with NodeProc(node_name="书房电脑") as n:
        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.wait_for_function("document.getElementById('onlineCount').textContent === '1台'", timeout=10000)
            # Desktop QR icon vs scan icon semantics
            qr_display = b.page.locator("#qrBtn .qr-ico-code").evaluate("e => getComputedStyle(e).display")
            scan_display = b.page.locator("#qrBtn .qr-ico-scan").evaluate("e => getComputedStyle(e).display")
            assert qr_display != "none" and scan_display == "none", "desktop should show QR code icon"

            b.page.locator("#qrBtn").click()
            b.page.wait_for_function("document.getElementById('qrModal').classList.contains('open')", timeout=5000)
            b.page.wait_for_function("/^[0-9]{6}$/.test(document.getElementById('invitePairCode').textContent.trim())", timeout=10000)
            b.page.wait_for_function("const i = document.getElementById('qrImg'); i && i.complete && i.naturalWidth > 0", timeout=10000)

            assert b.page.locator("#qrModal .invite-head .modal-title").inner_text() == "我的设备圈"
            assert b.page.locator("#qrModal .invite-head .invite-close").is_visible()
            assert b.page.locator("#qrModal .modal-sub").count() == 0
            assert b.page.locator("#qrModal .invite-btn").count() == 2
            assert b.page.locator("#qrModal .invite-btn.primary").inner_text() == "复制邀请"
            assert b.page.locator("#scanJoinBtn").inner_text() == "加入设备圈"
            assert b.page.locator("#qrModal .invite-link").count() == 2
            assert b.page.locator("#refreshInviteBtn").inner_text() == "刷新二维码"
            assert b.page.locator("#rotateGroupBtn").inner_text() == "更换设备圈密钥"
            dev_txt = b.page.locator("#lanUrl").inner_text()
            assert "·" in dev_txt and ":" in dev_txt and "书房电脑" in dev_txt
            # QR is centered inside its wrapper and no big close button at bottom
            centered = b.page.evaluate("""() => {
              const card = document.querySelector('#qrModal .invite-card').getBoundingClientRect();
              const qr = document.getElementById('qrImg').getBoundingClientRect();
              return Math.abs((card.left + card.width/2) - (qr.left + qr.width/2)) < 2 && qr.width >= 180;
            }""")
            assert centered, "QR code should be centered at >=180px"

            # Close via ×
            b.page.locator("#qrModal .invite-head .invite-close").click()
            b.page.wait_for_function("!document.getElementById('qrModal').classList.contains('open')", timeout=5000)

            # More menu only keeps background + clear entries
            b.page.locator("#moreBtn").click()
            b.page.wait_for_function("document.getElementById('moreMenu').style.display === 'block'", timeout=5000)
            labels = b.page.eval_on_selector_all("#moreMenu .ctx-item span", "els => els.map(e => e.textContent.trim())")
            assert "邀请我的设备" not in labels and not any("加入设备圈" in x for x in labels), labels
            assert "更换聊天背景" in labels and "清空全部记录" in labels
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T011_e2e_search_and_fav_show_time_once_minimal():
    with NodeProc() as n:
        m1 = post_text(n, "单时间校验关键词QWERTY", "u1")
        post_text(n, "另一条不含关键词的普通消息", "u1")
        st, _, _, _ = n.jreq("POST", f"/api/star/{m1['id']}")
        assert st == 200
        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.wait_for_function("document.querySelectorAll('#chatBox .msg-wrap').length >= 2", timeout=10000)

            b.page.locator("#searchBtn").click()
            b.page.locator("#searchInput").fill("QWERTY")
            b.page.wait_for_function("document.querySelectorAll('#searchResultList .msg-wrap').length === 1", timeout=8000)
            info = b.page.evaluate("""() => {
              const root = document.getElementById('searchResultList');
              return {
                seps: Array.from(root.querySelectorAll('.date-sep span')).map(e => e.textContent.trim()),
                metas: Array.from(root.querySelectorAll('.msg-wrap .msg-meta')).map(e => e.textContent.trim())
              };
            }""")
            assert len(info["seps"]) == 1 and len(info["metas"]) == 1, info
            sep, meta = info["seps"][0], info["metas"][0]
            assert "月" in sep and "日" in sep and ":" not in sep, f"separator should be date only: {sep}"
            assert " · " in meta and ":" not in meta.split(" · ")[0], f"meta should be name · HH:MM: {meta}"
            assert "月" not in meta and "周" not in meta and sep.split(" ")[0] not in meta, f"date repeated in meta: {meta} vs {sep}"
            import re as _re
            meta_clean = meta.rstrip("★").rstrip()
            assert _re.search(r"·\s*\d{2}:\d{2}$", meta_clean), f"meta missing HH:MM: {meta}"

            # Favorites page: same minimal rule
            b.page.evaluate("openFavPage()")
            b.page.wait_for_function("document.querySelectorAll('#favList .msg-wrap').length === 1", timeout=5000)
            finfo = b.page.evaluate("""() => {
              const root = document.getElementById('favList');
              return {
                seps: Array.from(root.querySelectorAll('.date-sep span')).map(e => e.textContent.trim()),
                metas: Array.from(root.querySelectorAll('.msg-wrap .msg-meta')).map(e => e.textContent.trim())
              };
            }""")
            assert len(finfo["seps"]) == 1 and ":" not in finfo["seps"][0], finfo
            assert " · " in finfo["metas"][0] and "月" not in finfo["metas"][0] and _re.search(r"\d{2}:\d{2}$", finfo["metas"][0].rstrip("★").rstrip()), finfo
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T011_e2e_copy_menu_merged_and_multiselect_removed():
    with NodeProc() as n:
        _upload(n, "右键图片.png", make_png(30, 20))
        _upload(n, "右键文档.txt", b"hello clipboard")
        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.wait_for_function("document.querySelectorAll('#chatBox .file-card').length >= 1", timeout=10000)

            # Image right-click: exactly one 复制, no 复制图片/复制文件/多选
            b.page.locator("#chatBox .img-bubble").first.click(button="right")
            b.page.wait_for_function("document.getElementById('ctxMenu').style.display === 'block'", timeout=5000)
            labels = b.page.eval_on_selector_all("#ctxMenu .ctx-item span", "els => els.map(e => e.textContent.trim())")
            assert labels.count("复制") == 1 and "复制图片" not in labels and "复制文件" not in labels, labels
            assert "多选" not in labels, labels

            # Close menu and right-click file card
            b.page.evaluate("closeCtx()")
            b.page.wait_for_timeout(250)
            b.page.locator("#chatBox .file-card").first.click(button="right")
            b.page.wait_for_function("document.getElementById('ctxMenu').style.display === 'block'", timeout=5000)
            flabels = b.page.eval_on_selector_all("#ctxMenu .ctx-item span", "els => els.map(e => e.textContent.trim())")
            assert flabels.count("复制") == 1 and "复制文件" not in flabels and "多选" not in flabels, flabels

            # Top bar still has the single 多选 entry
            expect(b.page.locator("#selBtn")).to_be_attached()
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T011_e2e_device_modal_minimal_and_count_1tai():
    with NodeProc() as n:
        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.wait_for_function("document.getElementById('onlineCount').textContent === '1台'", timeout=10000)
            assert b.page.locator("#onlineCount").inner_text() == "1台"
            b.page.locator(".brand").click()
            b.page.wait_for_function("document.getElementById('devModal').classList.contains('open')", timeout=5000)
            assert b.page.locator("#devModal .modal-title").inner_text() == "设备"
            assert b.page.locator("#devSub").count() == 0
            assert b.page.locator("#devModal .dev-item").count() == 1
            assert b.page.locator("#devModal .dev-item.me .dev-tag").inner_text() == "本机"
            assert b.page.locator("#devNameInput").is_visible()
            assert b.page.locator("#devModal .dev-save").inner_text() == "改名"
            # Rename works from the quiet bottom row
            b.page.locator("#devNameInput").fill("新名字电脑")
            b.page.locator("#devModal .dev-save").click()
            b.page.wait_for_function("document.getElementById('devNameInput').value === '新名字电脑'", timeout=5000)
            b.page.locator("#devModal .dev-head .invite-close").click()
            b.page.wait_for_function("!document.getElementById('devModal').classList.contains('open')", timeout=5000)
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T011_import_local_creates_messages_and_copies_bytes():
    src_dir = Path(tempfile.mkdtemp(prefix="ld_clip_src_"))
    try:
        txt_bytes = "剪贴板导入文本内容 ABC".encode("utf-8")
        png_bytes = make_png(20, 12)
        f1 = src_dir / "导入笔记.txt"
        f2 = src_dir / "导入图片.png"
        f1.write_bytes(txt_bytes)
        f2.write_bytes(png_bytes)
        with NodeProc() as n:
            st, _, res, _ = n.jreq("POST", "/api/import_local", body={
                "paths": [str(f1), str(f2)], "sender_id": "localme", "device_name": "本机电脑"
            })
            assert st == 200 and res["count"] == 2, (st, res)
            msgs = res["messages"]
            assert msgs[0]["type"] == "file" and msgs[1]["type"] == "image"
            assert msgs[0]["filename"] == "导入笔记.txt" and msgs[1]["filename"] == "导入图片.png"
            assert msgs[0]["device_name"] == "本机电脑"
            p1 = n.dir / "ReceivedFiles" / msgs[0]["saved_name"]
            p2 = n.dir / "ReceivedFiles" / msgs[1]["saved_name"]
            assert p1.read_bytes() == txt_bytes and p2.read_bytes() == png_bytes
            # Source files are copied, never moved/deleted
            assert f1.is_file() and f2.is_file()
            hist = n.jreq("GET", "/api/history")[2]
            ids = {m["id"] for m in hist}
            assert msgs[0]["id"] in ids and msgs[1]["id"] in ids

            # Same-name second import never overwrites existing file
            st2, _, res2, _ = n.jreq("POST", "/api/import_local", body={"paths": [str(f1)]})
            assert st2 == 200 and res2["messages"][0]["saved_name"] != msgs[0]["saved_name"]
            assert p1.read_bytes() == txt_bytes
    finally:
        import shutil
        shutil.rmtree(src_dir, ignore_errors=True)


def T011_import_local_rejects_missing_dir_and_empty_paths():
    with NodeProc() as n:
        for body in (
            {"paths": [str(n.dir / "does_not_exist_12345.bin")]},
            {"paths": [str(n.dir)]},
            {"paths": []},
            {},
        ):
            st, _, _, _ = n.jreq("POST", "/api/import_local", body=body)
            assert st == 400, f"expected 400 for {body}, got {st}"
        assert n.jreq("GET", "/api/history")[2] == []


def T011_copy_and_menu_static_structure():
    py = (REPO / "app.py").read_text(encoding="utf-8")
    seg = py[py.index("def copy_files_with_image_to_clipboard"):py.index("def read_clipboard_files")]
    assert "SetFileDropList" in seg and "SetImage" in seg and "DataObject" in seg and "SetDataObject" in seg
    desktop_seg = py[py.index("class DesktopApi:"):py.index("def open_window():")]
    assert "copy_files_with_image_to_clipboard" in desktop_seg and "read_clipboard_files" in desktop_seg
    assert "/api/import_local" in py and "read_clipboard_files" in py

    js = (REPO / "web" / "app.js").read_text(encoding="utf-8")
    for dead in ("label: '复制图片'", "label: '复制文件'", "label: '多选'", "label: '邀请我的设备'", "label: '加入设备圈…'", "单机在线"):
        assert dead not in js, f"obsolete UI label still in app.js: {dead}"
    assert "pasteClipboardFilesFromDesktop" in js and "formatClock(msg)" in js
    css = (REPO / "web" / "app.css").read_text(encoding="utf-8")
    hidden_seg = css[css.index("body.viewer-chrome-hidden .header"):css.index("/* ===== 看图长按浮层")]
    assert "transition: none" not in hidden_seg, "viewer chrome still uses instant transition"
    html = (REPO / "web" / "index.html").read_text(encoding="utf-8")
    assert 'class="modal-card invite-card"' in html and 'id="devSub"' not in html


CASES = {k: v for k, v in globals().items() if k.startswith("T011_")}

if __name__ == "__main__":
    run_cases(CASES)
