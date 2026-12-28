#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-008: Playwright real Chrome E2E for node invite panel, pairing, chat sync and protected features."""
import atexit
import re
import socket
import struct
import sys
import threading
import time
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _runner import NodeProc, REPO, multipart_body, run_cases
from playwright.sync_api import sync_playwright, expect


def get_lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.255.255", 9))
        return s.getsockname()[0]
    finally:
        s.close()


def make_png(w=40, h=30):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x3a\x86\xe8" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


def post_text(node, content, sender="u"):
    body = urllib.parse.urlencode({"sender_id": sender, "device_name": "对端设备", "content": content}).encode("utf-8")
    st, _, res, _ = node.jreq("POST", "/api/text", body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert st == 200 and res.get("status") == "ok"
    return res["message"]


_PW_STATE = {}


def _ensure_shared_browser():
    if "browser" not in _PW_STATE:
        p = sync_playwright().start()
        browser = p.chromium.launch(channel="chrome", headless=True, args=["--no-proxy-server", "--disable-dev-shm-usage"])
        _PW_STATE["p"] = p
        _PW_STATE["browser"] = browser
    return _PW_STATE["browser"]


def _shutdown_shared_browser():
    b = _PW_STATE.pop("browser", None)
    p = _PW_STATE.pop("p", None)
    try:
        if b:
            b.close()
    except Exception:
        pass
    try:
        if p:
            p.stop()
    except Exception:
        pass


atexit.register(_shutdown_shared_browser)


class BrowserHarness:
    def __init__(self):
        browser = _ensure_shared_browser()
        self.context = browser.new_context(viewport={"width": 1280, "height": 800}, locale="zh-CN")
        self.page_errors = []
        self.responses = []
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda e: self.page_errors.append(str(e)))
        self.page.on("response", lambda r: self.responses.append((r.url, r.status)))

    def goto(self, url):
        self.page.goto(url, wait_until="domcontentloaded", timeout=20000)

    def close(self):
        try:
            self.context.close()
        except Exception:
            pass


def T008_e2e_chat_page_loads_static_and_history():
    n = NodeProc()
    try:
        import json
        legacy = [
            {"id": "hist001", "type": "text", "sender_id": "old", "content": "历史第一条记录", "ts": 1700000001, "date": "2026-12-20", "timestamp": "10:00"},
            {"id": "hist002", "type": "text", "sender_id": "old", "content": "历史第二条记录", "ts": 1700000002, "date": "2026-12-20", "timestamp": "10:01"},
        ]
        (n.dir / "history.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        n.start()
        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            expect(b.page.locator("#chatBox")).to_be_visible()
            expect(b.page.locator("#msgInput")).to_be_visible()
            for sel in ("#searchBtn", "#favBtn", "#qrBtn", "#moreBtn"):
                expect(b.page.locator(sel)).to_be_visible()
            b.page.wait_for_function("typeof showQR === 'function' && typeof openImageViewer === 'function'", timeout=10000)
            b.page.wait_for_function(
                "document.querySelectorAll('#chatBox .msg-wrap').length >= 2",
                timeout=10000,
            )
            txt = b.page.inner_text("#chatBox")
            assert "历史第一条记录" in txt and "历史第二条记录" in txt
            # CSS applied and version endpoints working
            sheets = b.page.evaluate("Array.from(document.styleSheets).map(s => s.href)")
            assert any(h and h.endswith("/static/app.css") for h in sheets), f"external app.css not loaded: {sheets}"
            b.page.wait_for_function("document.getElementById('onlineCount').textContent === '1台'", timeout=10000)
            assert b.page_errors == [], f"JS page errors: {b.page_errors}"
        finally:
            b.close()
    finally:
        n.stop()


def T008_e2e_ws_send_text_renders_bubble_and_input_draft_kept():
    with NodeProc() as n:
        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.wait_for_function("document.getElementById('onlineCount').textContent === '1台'", timeout=10000)
            b.page.locator("#msgInput").fill("来自浏览器的实时消息")
            b.page.locator("#sendBtn").click()
            b.page.wait_for_function("Array.from(document.querySelectorAll('#chatBox .bubble.text-bubble')).some(e => e.textContent.includes('来自浏览器的实时消息'))", timeout=10000)
            # Backend persisted it
            hist = n.jreq("GET", "/api/history")[2]
            assert any(m.get("content") == "来自浏览器的实时消息" for m in hist)

            # Type an unsent draft, then a message from another device arrives via server broadcast
            b.page.locator("#msgInput").fill("未发送草稿必须保留")
            post_text(n, "另一台设备发来的同步文字", sender="peerUser")
            b.page.wait_for_function("Array.from(document.querySelectorAll('#chatBox .bubble.text-bubble')).some(e => e.textContent.includes('另一台设备发来的同步文字'))", timeout=10000)
            assert b.page.locator("#msgInput").input_value() == "未发送草稿必须保留", "draft input lost on incoming message!"
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T008_e2e_invite_modal_shows_qr_and_6digit_code():
    with NodeProc(node_name="邀请测试电脑") as n:
        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.locator("#qrBtn").click()
            b.page.wait_for_function("document.getElementById('qrModal').classList.contains('open')", timeout=5000)
            assert b.page.locator("#qrModal .modal-title").inner_text() == "我的设备圈"
            b.page.wait_for_function("/^[0-9]{6}$/.test(document.getElementById('invitePairCode').textContent.trim())", timeout=10000)
            code = b.page.locator("#invitePairCode").inner_text().strip()
            assert len(code) == 6 and code.isdigit()
            b.page.wait_for_function("const i = document.getElementById('qrImg'); i && i.complete && i.naturalWidth > 0", timeout=10000)
            assert ":" in b.page.locator("#lanUrl").inner_text()
            # 真浏览器量几何：二维码与配对码必须真实可见、尺寸达标、完整在视口内
            geo = b.page.evaluate("""() => {
              const img = document.getElementById('qrImg').getBoundingClientRect();
              const code = document.getElementById('invitePairCode').getBoundingClientRect();
              return {img: {w: img.width, h: img.height, top: img.top, bottom: img.bottom, left: img.left, right: img.right},
                      code: {w: code.width, h: code.height},
                      vh: window.innerHeight, vw: window.innerWidth};
            }""")
            assert geo["img"]["w"] >= 120 and geo["img"]["h"] >= 120, geo
            assert geo["img"]["top"] >= 0 and geo["img"]["bottom"] <= geo["vh"], geo
            assert geo["img"]["left"] >= 0 and geo["img"]["right"] <= geo["vw"], geo
            assert geo["code"]["w"] > 0 and geo["code"]["h"] > 0, geo

            # Close invite modal via back handler before opening more menu
            b.page.evaluate("window.__handleBack()")
            b.page.wait_for_function("!document.getElementById('qrModal').classList.contains('open')", timeout=5000)

            # More menu no longer duplicates invite/join entries; original entries preserved
            b.page.locator("#moreBtn").click()
            b.page.wait_for_function("document.getElementById('moreMenu').style.display === 'block'", timeout=5000)
            menu_text = b.page.inner_text("#moreMenu")
            assert "邀请我的设备" not in menu_text and "加入设备圈" not in menu_text
            assert "更换聊天背景" in menu_text and "清空全部记录" in menu_text
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T008_e2e_join_group_success_and_invalid_code_toast():
    a = NodeProc(node_name="电脑A")
    bnode = NodeProc(node_name="电脑B")
    try:
        a.start(); bnode.start()
        post_text(a, "A圈里的历史消息", "ua")
        post_text(bnode, "B本机原有的消息", "ub")
        a_gk = a.group_key
        b_gk_before = bnode.jreq("GET", "/api/info")[2]["node_id"] and __import__("json").loads((bnode.dir / "peer_config.json").read_text(encoding="utf-8"))["group_key"]

        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{bnode.port}/")
            b.page.wait_for_function("document.getElementById('chatBox').innerText.includes('B本机原有的消息')", timeout=10000)
            assert "A圈里的历史消息" not in b.page.inner_text("#chatBox")

            # Open 加入设备圈 via the device-circle panel's secondary button (single entry point)
            b.page.locator("#qrBtn").click()
            b.page.wait_for_function("document.getElementById('qrModal').classList.contains('open')", timeout=5000)
            assert b.page.locator("#scanJoinBtn").inner_text() == "加入设备圈"
            b.page.locator("#scanJoinBtn").click()
            b.page.wait_for_function("document.getElementById('joinGroupModal').classList.contains('open')", timeout=5000)
            b.page.wait_for_function("!document.getElementById('qrModal').classList.contains('open')", timeout=5000)
            assert b.page.locator("#joinCodeInput").get_attribute("placeholder") == "输入 6 位配对码或粘贴邀请内容"

            # Invalid wrong code path -> exact PRD toast
            a_status = a.jreq("GET", "/api/node/status")[2]
            right_code = a_status["pair_code"]
            wrong_code = "000000" if right_code != "000000" else "999999"
            b.page.locator("#joinCodeInput").fill(f"127.0.0.1:{a.port} {wrong_code}")
            b.page.locator("#joinSubmitBtn").click()
            b.page.wait_for_function("document.getElementById('toast').textContent === '配对失败，请核对配对码'", timeout=10000)
            assert b.page.locator("#joinGroupModal").evaluate("el => el.classList.contains('open')")

            # Success path: paste copied invite info from A -> joins circle and merges chat
            b.page.locator("#joinCodeInput").fill(a_status["invite_json"])
            b.page.locator("#joinSubmitBtn").click()
            b.page.wait_for_function("document.getElementById('toast').textContent === '已加入设备圈'", timeout=15000)
            b.page.wait_for_function("!document.getElementById('joinGroupModal').classList.contains('open')", timeout=5000)
            b.page.wait_for_function("document.getElementById('chatBox').innerText.includes('A圈里的历史消息') && document.getElementById('chatBox').innerText.includes('B本机原有的消息')", timeout=15000)
            b_gk_after = __import__("json").loads((bnode.dir / "peer_config.json").read_text(encoding="utf-8"))["group_key"]
            assert b_gk_after == a_gk and b_gk_before != a_gk, "B did not adopt A's group key"

            # New message sent on B syncs into A in real time
            post_text(bnode, "入圈后B发给A的实时文字", "ub")
            t0 = time.time()
            while time.time() - t0 < 10:
                if any(m.get("content") == "入圈后B发给A的实时文字" for m in a.jreq("GET", "/api/history")[2]):
                    break
                time.sleep(0.2)
            assert any(m.get("content") == "入圈后B发给A的实时文字" for m in a.jreq("GET", "/api/history")[2]), "post-join sync failed"
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()
    finally:
        a.stop(); bnode.stop()


def T008_e2e_remote_unpaired_401_opens_pair_dialog_then_cookie_allows():
    with NodeProc(node_name="被配对电脑") as n:
        post_text(n, "配对后才可见的秘密消息", "owner")
        code = n.jreq("GET", "/api/node/status")[2]["pair_code"]
        lan = get_lan_ip()

        b = BrowserHarness()
        try:
            b.goto(f"http://{lan}:{n.port}/")
            # 1) /api/history got real 401 from server
            b.page.wait_for_function("true")
            t0 = time.time()
            while time.time() - t0 < 10:
                if any(u.endswith("/api/history") and st == 401 for u, st in b.responses):
                    break
                time.sleep(0.1)
            assert any(u.endswith("/api/history") and st == 401 for u, st in b.responses), f"no 401 /api/history seen: {[x for x in b.responses if '/api/' in x[0]]}"

            # 2) Pair dialog opens automatically and secret bubble is NOT shown
            b.page.wait_for_function("document.getElementById('joinGroupModal').classList.contains('open')", timeout=10000)
            assert b.page.locator("#joinGroupTitle").inner_text() == "加入设备圈"
            assert b.page.locator("#joinCodeInput").get_attribute("placeholder") == "输入 6 位配对码或粘贴邀请内容"
            assert "配对后才可见的秘密消息" not in b.page.inner_text("#chatBox")

            # 3) Enter 6-digit code -> pairs via cookie, loads chat
            b.page.locator("#joinCodeInput").fill(code)
            b.page.locator("#joinSubmitBtn").click()
            b.page.wait_for_function("document.getElementById('toast').textContent === '已加入设备圈'", timeout=10000)
            b.page.wait_for_function("!document.getElementById('joinGroupModal').classList.contains('open')", timeout=5000)
            b.page.wait_for_function("document.getElementById('chatBox').innerText.includes('配对后才可见的秘密消息')", timeout=15000)

            cookies = b.context.cookies()
            assert any(c["name"] == "ld_gk" and c.get("httpOnly") for c in cookies), f"ld_gk HttpOnly cookie not set: {cookies}"
            assert "ticket=" not in b.page.url and "pair=" not in b.page.url
            # Remote non-loopback history fetch now 200 via cookie
            with_bearer = b.page.evaluate("fetch('/api/history').then(r => r.status)")
            assert with_bearer == 200, f"paired fetch still non-200: {with_bearer}"
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T008_e2e_search_fav_and_image_viewer_entry_preserved():
    with NodeProc() as n:
        m1 = post_text(n, "季度报告关键词XYZ摘要", "u1")
        post_text(n, "普通闲聊消息不含关键词", "u1")
        png = make_png(40, 30)
        body, ct = multipart_body({"sender_id": "u1", "device_name": "电脑"}, "file", "预览测试图.png", png)
        st, _, up, _ = n.jreq("POST", "/api/upload", body=body, headers={"Content-Type": ct})
        assert st == 200
        img_msg = up["message"]
        # Star m1 via backend -> WS star broadcast updates UI star mark
        n.jreq("POST", f"/api/star/{m1['id']}")

        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.wait_for_function("document.querySelectorAll('#chatBox .msg-wrap').length >= 3", timeout=10000)
            b.page.wait_for_function(f"!!document.querySelector('.msg-wrap[data-id=\"{m1['id']}\"] .star-mark')", timeout=10000)

            # Favorites entry: star icon visible in fav page
            b.page.locator("#favBtn").click()
            b.page.wait_for_function("document.getElementById('favPage').classList.contains('open') || document.getElementById('favPage').getAttribute('aria-hidden') === 'false'", timeout=5000)
            b.page.wait_for_function("document.getElementById('favPage').innerText.includes('季度报告关键词XYZ摘要')", timeout=5000)
            b.page.evaluate("window.__handleBack()")
            b.page.wait_for_function("!document.getElementById('favPage').classList.contains('open') && document.getElementById('favPage').getAttribute('aria-hidden') !== 'false'", timeout=5000)

            # Search entry: keyword filter finds exact message
            b.page.locator("#searchBtn").click()
            b.page.wait_for_function("!!document.getElementById('searchInput') && document.getElementById('searchInput').offsetParent !== null", timeout=5000)
            b.page.locator("#searchInput").fill("季度报告关键词XYZ")
            b.page.wait_for_function("document.getElementById('searchPage').innerText.includes('季度报告关键词XYZ摘要') && !document.getElementById('searchPage').innerText.includes('普通闲聊消息不含关键词')", timeout=8000)
            # handleBack clears keyword first then closes search page; back until search layer closed
            for _ in range(3):
                open_now = b.page.evaluate("document.getElementById('searchPage').classList.contains('open')")
                if not open_now:
                    break
                b.page.evaluate("window.__handleBack()")
                b.page.wait_for_timeout(350)
            b.page.wait_for_function("!document.getElementById('searchPage').classList.contains('open')", timeout=8000)

            # Image viewer entry: click image bubble -> viewer opens; handleBack closes
            b.page.locator("#chatBox .bubble.img-bubble").first.click()
            b.page.wait_for_function("document.getElementById('imgViewer').classList.contains('open')", timeout=8000)
            iv_src = b.page.locator("#ivImg").get_attribute("src") or ""
            assert "/files/" in iv_src, f"viewer img src unexpected: {iv_src}"
            # Wait for spring entrance animation to settle (closeImageViewer ignores calls while animating)
            b.page.wait_for_timeout(1300)
            for _ in range(4):
                if not b.page.evaluate("document.getElementById('imgViewer').classList.contains('open')"):
                    break
                b.page.evaluate("window.__handleBack()")
                b.page.wait_for_timeout(700)
            b.page.wait_for_function("!document.getElementById('imgViewer').classList.contains('open')", timeout=8000)
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T008_e2e_file_status_hints_render_and_no_console_errors():
    # Mock file source with controllable delay for real file download -> file_ready WS push
    file_bytes = b"REAL-UI-DOWNLOAD-BYTES" * 30000  # ~660KB
    delays = {"first": 1.2}

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"
        def log_message(self, *a): pass
        def do_GET(self):
            if self.path.startswith("/files/"):
                if delays.get("first", 0) > 0:
                    time.sleep(delays["first"])
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(file_bytes)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(file_bytes)
            else:
                self.send_response(404); self.end_headers()
        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or 0)
            if ln: self.rfile.read(ln)
            body = b'{"ok":true,"msgs":[],"tombstones":[],"has_more":false,"added":0}'
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    mock_port = srv.server_address[1]
    dead_port = __import__("socket").socket()
    # pick a closed free port for waiting_peer test
    from _runner import free_port
    closed_port = free_port()
    try:
        with NodeProc(extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"}) as n:
            b = BrowserHarness()
            try:
                b.goto(f"http://127.0.0.1:{n.port}/")
                b.page.wait_for_function("document.getElementById('onlineCount').textContent === '1台'", timeout=10000)

                # 1) Offline source -> node waits quietly; v1.7.2 不再显示“源设备不在附近”噪音
                msg_wp = {"id": "ui-msg-wp", "type": "file", "file_id": "ui-fid-wp", "saved_name": "不在附近的文件.bin",
                          "filename": "不在附近的文件.bin", "size": 8888, "sender_id": "otherDev", "device_name": "另一台手机",
                          "origin_id": "offlineOriginNode", "lamport": 50, "ts": int(time.time())}
                n.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": [], "from": {"id": "offlineOriginNode", "port": closed_port, "platform": "windows"}})
                n.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": [msg_wp], "from": {"id": "offlineOriginNode", "port": closed_port, "platform": "windows"}})
                b.page.wait_for_function("!!document.querySelector('.msg-wrap[data-id=\"ui-msg-wp\"]')", timeout=15000)
                b.page.wait_for_timeout(500)
                assert b.page.evaluate("!document.querySelector('.msg-wrap[data-id=\"ui-msg-wp\"] .file-state-tag')"), "waiting_peer tag should stay hidden"

                # 2) Online slow source -> bubble arrives over WS, downloads to ReceivedFiles, card stays clean
                msg_ok = {"id": "ui-msg-ok", "type": "file", "file_id": "ui-fid-ok", "saved_name": "自动落盘测试.dat",
                          "filename": "自动落盘测试.dat", "size": len(file_bytes), "sender_id": "otherDev", "device_name": "平板",
                          "origin_id": "onlineMockPeer", "lamport": 60, "ts": int(time.time())}
                n.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": [msg_ok], "from": {"id": "onlineMockPeer", "port": mock_port, "platform": "windows"}})
                # Bubble appears without page reload via WS message frame
                b.page.wait_for_function("!!document.querySelector('.msg-wrap[data-id=\"ui-msg-ok\"]')", timeout=10000)
                b.page.wait_for_function("true")
                deadline = time.time() + 15
                target_file = n.dir / "ReceivedFiles" / "自动落盘测试.dat"
                while time.time() < deadline and not target_file.is_file():
                    b.page.wait_for_timeout(200)
                assert target_file.is_file(), "auto download did not land in ReceivedFiles"
                b.page.wait_for_timeout(500)
                assert b.page.evaluate("!document.querySelector('.msg-wrap[data-id=\"ui-msg-ok\"] .file-state-tag')"), "local_ready tag should stay hidden"

                # Protected DOM entries still present
                for sel in ("#searchBtn", "#favBtn", "#qrBtn", "#moreBtn", "#chatBox", "#msgInput"):
                    expect(b.page.locator(sel)).to_be_attached()
                # No JS runtime errors (network 401/offline resource messages are console network logs, not pageerror)
                assert b.page_errors == [], f"uncaught JS errors: {b.page_errors}"
            finally:
                b.close()
    finally:
        srv.shutdown()
        srv.server_close()


def T016_e2e_download_progress_bar_and_speed_visible():
    """后台下载前台必须看得见：真浏览器量 .recv-bar 实际尺寸 / 是否在视口 / 是否被祖先
    overflow 裁掉、.recv-fill 宽度真的在往上涨、.recv-meta 文案格式合法（含实时速度），
    并且下载完成后进度节点必须从 DOM 里彻底消失，不留常驻文案。"""
    piece = 32 * 1024
    sleep_s = 0.05
    blob = b"T016SPEED-BYTES-" * 65536          # ~1MB
    sn = "t016_进度文件.bin"

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *a):
            pass

        def do_GET(self):
            if not self.path.startswith("/files/"):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if "失败" in urllib.parse.unquote(self.path):
                body = b'{"detail":"mock 500"}'
                self.send_response(500)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(blob)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                off = 0
                while off < len(blob):
                    self.wfile.write(blob[off:off + piece])
                    self.wfile.flush()
                    off += piece
                    if off < len(blob):
                        time.sleep(sleep_s)
            except OSError:
                pass

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or 0)
            if ln:
                self.rfile.read(ln)
            body = b'{"ok":true,"msgs":[],"tombstones":[],"has_more":false,"added":0}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    mock_port = srv.server_address[1]

    probe = r"""
    (msgId) => {
      const esc = (window.CSS && CSS.escape) ? CSS.escape(msgId) : String(msgId).replace(/["\\]/g, '\\$&');
      const wrap = document.querySelector('.msg-wrap[data-id="' + esc + '"]');
      if (!wrap) return { hasWrap: false };
      wrap.scrollIntoView({ block: 'nearest' });
      const bar = wrap.querySelector('.recv-bar');
      const metaEl = wrap.querySelector('.recv-meta');
      if (!bar) {
        return { hasWrap: true, hasBar: false,
                 leftover: wrap.querySelectorAll('.recv-bar, .recv-meta, .recv-progress').length,
                 stateTags: wrap.querySelectorAll('.file-state-tag').length };
      }
      const fill = bar.querySelector('.recv-fill');
      const br = bar.getBoundingClientRect();
      const fr = fill ? fill.getBoundingClientRect() : null;
      let clipped = false;
      let cur = bar.parentElement;
      const clipVals = ['hidden', 'auto', 'scroll', 'clip'];
      while (cur && cur !== document.documentElement) {
        const cs = getComputedStyle(cur);
        const cy = clipVals.indexOf(cs.overflowY) >= 0;
        const cx = clipVals.indexOf(cs.overflowX) >= 0;
        if ((cy && (br.top < cur.getBoundingClientRect().top - 1 || br.bottom > cur.getBoundingClientRect().bottom + 1)) ||
            (cx && (br.left < cur.getBoundingClientRect().left - 1 || br.right > cur.getBoundingClientRect().right + 1))) {
          clipped = true;
        }
        cur = cur.parentElement;
      }
      return {
        hasWrap: true, hasBar: true, hasFill: !!fill, hasMeta: !!metaEl,
        barW: br.width, barH: br.height, barTop: br.top, barBottom: br.bottom,
        vw: window.innerWidth, vh: window.innerHeight, clipped: clipped,
        fillW: fr ? fr.width : 0,
        metaText: metaEl ? (metaEl.textContent || '').trim() : '',
        metaFont: metaEl ? parseFloat(getComputedStyle(metaEl).fontSize) : 0,
        stateTags: wrap.querySelectorAll('.file-state-tag').length,
      };
    }
    """
    meta_re = re.compile(r"^\d{1,3}%( · \d+(?:\.\d+)? (?:MB|KB|B)/s)?$")
    meta_speed_re = re.compile(r"^\d{1,3}% · \d+(?:\.\d+)? (?:MB|KB|B)/s$")

    msg = {"id": "t016-ui-msg", "type": "file", "file_id": "t016-ui-fid", "saved_name": sn,
           "filename": sn, "size": len(blob), "sender_id": "otherDev", "device_name": "平板",
           "origin_id": "t016MockPeer", "lamport": 70, "ts": int(time.time())}
    target = None
    try:
        with NodeProc(extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"}) as n:
            target = n.dir / "ReceivedFiles" / sn
            b = BrowserHarness()
            try:
                b.goto(f"http://127.0.0.1:{n.port}/")
                b.page.wait_for_function(
                    "document.getElementById('onlineCount').textContent === '1台'", timeout=10000)
                n.jreq("POST", "/api/sync/push", body={
                    "proto": 1, "msgs": [msg],
                    "from": {"id": "t016MockPeer", "port": mock_port, "platform": "windows"}})
                b.page.wait_for_function(
                    "!!document.querySelector('.msg-wrap[data-id=\"t016-ui-msg\"]')", timeout=15000)

                fill_widths, meta_texts, font_sizes = [], [], []
                saw_bar = False
                deadline = time.time() + 25
                while time.time() < deadline and not (target and target.is_file()):
                    snap = b.page.evaluate(probe, "t016-ui-msg")
                    if snap.get("hasBar"):
                        saw_bar = True
                        assert snap["hasFill"], f"有 .recv-bar 却没有 .recv-fill: {snap!r}"
                        assert snap["hasMeta"], f"有 .recv-bar 却没有 .recv-meta: {snap!r}"
                        assert snap["barW"] > 0 and snap["barH"] > 0, f"进度条尺寸为 0: {snap!r}"
                        assert snap["barTop"] >= -1 and snap["barBottom"] <= snap["vh"] + 1, \
                            f"进度条不在视口内: {snap!r}"
                        assert snap["barW"] <= snap["vw"] + 1, f"进度条横向溢出视口: {snap!r}"
                        assert not snap["clipped"], f"进度条被祖先 overflow 裁掉: {snap!r}"
                        assert snap["metaFont"] >= 11.0, f"速度小字太小（{snap['metaFont']}px < 11px）"
                        assert snap["stateTags"] == 0, f"又冒出常驻状态标签: {snap!r}"
                        if snap["fillW"] > 0:
                            fill_widths.append(round(float(snap["fillW"]), 1))
                        txt = (snap["metaText"] or "").strip()
                        if txt:
                            for bad in ("NaN", "undefined", "null", "Infinity", "0 B/s"):
                                assert bad not in txt, f".recv-meta 出现非法文案 {bad}: {txt!r}"
                            assert meta_re.match(txt), f".recv-meta 文案格式不符: {txt!r}"
                            meta_texts.append(txt)
                    time.sleep(0.05)

                assert target and target.is_file(), "文件没有真的落盘"
                assert saw_bar, "下载期间前端从未出现 .recv-bar（进度条没显示出来）"
                assert len(set(fill_widths)) >= 2 and max(fill_widths) > min(fill_widths), \
                    f".recv-fill 宽度没有增长: {fill_widths}"
                assert any(meta_speed_re.match(t) for t in meta_texts), \
                    f"从未出现「百分比 · 速度」文案: {meta_texts}"

                # 收尾：等 file_ready 广播与清理，进度节点必须全部消失
                gone = False
                endline = time.time() + 8
                while time.time() < endline:
                    after = b.page.evaluate(
                        "(id) => { const esc = (window.CSS && CSS.escape) ? CSS.escape(id) : id;"
                        " const w = document.querySelector('.msg-wrap[data-id=\"' + esc + '\"]');"
                        " return w ? w.querySelectorAll('.recv-bar, .recv-meta, .recv-progress').length : -1; }",
                        "t016-ui-msg")
                    if after == 0:
                        gone = True
                        break
                    time.sleep(0.2)
                assert gone, "下载完成后 .recv-bar / .recv-meta / .recv-progress 仍残留在 DOM 里"

                # 失败路径：下载中途失败的卡片不能冻着一条永远不动的进度条
                fail_sn = "t016_失败文件.bin"
                fail_msg = {"id": "t016-ui-fail", "type": "file", "file_id": "t016-ui-fid-2",
                            "saved_name": fail_sn, "filename": fail_sn, "size": 4096,
                            "sender_id": "otherDev", "device_name": "平板",
                            "origin_id": "t016MockPeer", "lamport": 71, "ts": int(time.time())}
                n.jreq("POST", "/api/sync/push", body={
                    "proto": 1, "msgs": [fail_msg],
                    "from": {"id": "t016MockPeer", "port": mock_port, "platform": "windows"}})

                def state_of(fid):
                    return n.jreq("GET", "/api/file_states")[2].get(fid)

                hit = time.time() + 25
                while time.time() < hit and state_of("t016-ui-fid-2") != "failed":
                    time.sleep(0.3)
                assert state_of("t016-ui-fid-2") == "failed", "持续 500 的源没有把文件推到 failed"

                # 模拟「用户又点了一次重试、页面已经画出一条进度条」，再让源持续 500 失败
                n.jreq("POST", "/api/file_fetch", body={"msg_id": "t016-ui-fail"})
                time.sleep(0.4)
                seeded = b.page.evaluate(
                    "id => { window.__onRecvProgress(id, 35, 512000);"
                    " return document.querySelectorAll('.msg-wrap[data-id=\"' + CSS.escape(id) + '\"] .recv-bar').length; }",
                    "t016-ui-fail")
                assert seeded == 1, f"失败用例没能种出进度条: {seeded}"

                def leftover():
                    return b.page.evaluate(
                        "id => { const w = document.querySelector('.msg-wrap[data-id=\"' + CSS.escape(id) + '\"]');"
                        " return w ? w.querySelectorAll('.recv-bar, .recv-meta, .recv-progress').length : -1; }",
                        "t016-ui-fail")

                cleared = False
                endline2 = time.time() + 30
                while time.time() < endline2:
                    if leftover() == 0:
                        cleared = True
                        break
                    time.sleep(0.3)
                assert cleared, "下载失败后进度条残留在卡片上（会永远冻在那儿）"

                tag = b.page.evaluate(
                    "id => { const w = document.querySelector('.msg-wrap[data-id=\"' + CSS.escape(id) + '\"]');"
                    " const t = w && w.querySelector('.file-state-tag.err');"
                    " return t ? (t.textContent || '').trim() : ''; }", "t016-ui-fail")
                assert "接收失败" in tag, f"失败卡片没有可点击重试提示: {tag!r}"

                # 进度条必须是“长在卡片里”：在 .file-card 内部、与文件名左边缘对齐、宽度随容器收缩
                seed_measure = (
                    "id => { window.__onRecvProgress(id, 55, 900000);"
                    " const w = document.querySelector('.msg-wrap[data-id=\"' + CSS.escape(id) + '\"]');"
                    " const el = w && w.querySelector('.recv-bar');"
                    " if (!el) return {bar: -1};"
                    " el.scrollIntoView({block: 'nearest'});"
                    " const c = w.querySelector('.file-card');"
                    " const n = w.querySelector('.file-name');"
                    " const z = w.querySelector('.file-size');"
                    " const br = el.getBoundingClientRect();"
                    " const cr = c ? c.getBoundingClientRect() : null;"
                    " const nr = n ? n.getBoundingClientRect() : null;"
                    " const zr = z ? z.getBoundingClientRect() : null;"
                    " return {bar: Math.round(br.width),"
                    "         card: cr ? Math.round(cr.width) : -1,"
                    "         inCard: !!(c && c.contains(el)),"
                    "         leftDiff: nr ? Math.round(br.left - nr.left) : 999,"
                    "         rightDiff: zr ? Math.round(zr.right - br.right) : 999}; }")
                b.page.set_viewport_size({"width": 1280, "height": 800})
                time.sleep(0.25)
                wide = b.page.evaluate(seed_measure, "t016-ui-msg")
                assert wide["bar"] > 0, f"宽屏下没能种出进度条: {wide}"
                assert wide["inCard"], f"进度条没有嵌在文件卡片内部（仍挂在卡片外沿）: {wide}"
                assert abs(wide["leftDiff"]) <= 1, f"进度条与文件名左边缘不对齐: {wide}"
                assert abs(wide["rightDiff"]) <= 1, f"进度条右端没贴住文件名那一列: {wide}"
                assert wide["bar"] < wide["card"], f"进度条横跨了卡片整宽: {wide}"

                b.page.set_viewport_size({"width": 375, "height": 667})
                time.sleep(0.25)
                narrow = b.page.evaluate(seed_measure, "t016-ui-msg")
                overflow = b.page.evaluate(
                    "Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
                assert overflow <= 0, f"375px 视口出现横向溢出 {overflow}px"
                assert narrow["bar"] > 0, f"手机视口下进度条消失: {narrow}"
                assert narrow["inCard"] and abs(narrow["leftDiff"]) <= 1 and abs(narrow["rightDiff"]) <= 1, \
                    f"手机视口下进度条脱离卡片或未与文字列对齐: {narrow}"

                squeezed = b.page.evaluate(
                    "id => { const w = document.querySelector('.msg-wrap[data-id=\"' + CSS.escape(id) + '\"]');"
                    " const c = w.querySelector('.file-card');"
                    " c.style.width = '150px';"
                    " const el = w.querySelector('.recv-bar');"
                    " el.scrollIntoView({block: 'nearest'});"
                    " return {bar: Math.round(el.getBoundingClientRect().width),"
                    "         card: Math.round(c.getBoundingClientRect().width)}; }", "t016-ui-msg")
                assert squeezed["bar"] > 0 and squeezed["bar"] < squeezed["card"], \
                    f"卡片压到 150px 后条宽不跟随: {squeezed}"
                assert squeezed["bar"] < wide["bar"], f"条宽不随容器收缩: {squeezed} vs {wide}"
                b.page.evaluate(
                    "id => { const w = document.querySelector('.msg-wrap[data-id=\"' + CSS.escape(id) + '\"]');"
                    " const c = w.querySelector('.file-card'); if (c) c.style.width = ''; }", "t016-ui-msg")
                b.page.set_viewport_size({"width": 1280, "height": 800})
                assert b.page_errors == [], f"页面 JS 报错: {b.page_errors}"
            finally:
                b.close()
    finally:
        srv.shutdown()
        srv.server_close()


def T015_e2e_favicon_16px_serves_pixel_aligned_art():
    """真浏览器验 16px 标签页图标真的按「像素对齐简化版」出货：
    首页 link 声明齐全 → 服务端原图直出 → 浏览器解码仍是 16×16 且只有 ≤4 种颜色
    （出现第 5 种颜色就说明被抗锯齿/二次缩放污染）→ /favicon.ico 首帧也是 16。"""
    import json
    n = NodeProc()
    try:
        n.start()
        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            links = b.page.evaluate(
                "() => [...document.querySelectorAll('link[rel*=icon]')].map(l => ({"
                " rel: l.rel, sizes: l.sizes ? String(l.sizes) : '',"
                " href: l.getAttribute('href'), type: l.type}))")
            want = {("/favicon-16.png", "16x16"), ("/favicon-16@2x.png", "32x32")}
            got = {(l["href"], l["sizes"]) for l in links if "icon" in (l["rel"] or "")}
            assert want <= got, f"首页 16/32 favicon link 不全: {links}"
            assert any(l["href"] == "/favicon.ico" for l in links), f"首页缺 /favicon.ico 声明: {links}"

            probe = b.page.evaluate("""async () => {
                const out = {};
                for (const u of ['/favicon-16.png', '/favicon-16@2x.png']) {
                    const r = await fetch(u);
                    const blob = await r.blob();
                    let dim = null, colors = null, corner = null;
                    if (blob.type === 'image/png') {
                        const bm = await createImageBitmap(blob);
                        dim = [bm.width, bm.height];
                        const cv = new OffscreenCanvas(bm.width, bm.height);
                        const cx = cv.getContext('2d');
                        cx.drawImage(bm, 0, 0);
                        const d = cx.getImageData(0, 0, bm.width, bm.height).data;
                        const set = new Set();
                        for (let i = 0; i < d.length; i += 4) {
                            set.add(d[i + 3] < 40 ? 'T' : `${d[i]},${d[i + 1]},${d[i + 2]}`);
                        }
                        colors = set.size;
                        const W = bm.width, Hh = bm.height;
                        const A = (x, y) => d[(y * W + x) * 4 + 3];   // 该像素的 alpha
                        corner = [A(0, 0), A(W - 1, 0), A(0, Hh - 1), A(W - 1, Hh - 1)];
                    }
                    out[u] = {status: r.status, type: blob.type, bytes: blob.size, dim, colors, corner};
                }
                const r = await fetch('/favicon.ico');
                const buf = await r.arrayBuffer();
                const u16 = new Uint8Array(buf);
                const dv = new DataView(buf);
                out['/favicon.ico'] = {status: r.status, bytes: buf.byteLength,
                                       magic: [u16[0], u16[1], u16[2], u16[3]],
                                       count: dv.getUint16(4, true),
                                       first: [u16[6] || 256, u16[7] || 256]};
                return out;
            }""")
            f16, f32, fico = probe["/favicon-16.png"], probe["/favicon-16@2x.png"], probe["/favicon.ico"]
            assert f16["status"] == 200 and f16["type"] == "image/png", f"16px favicon 没原图直出: {f16}"
            assert f16["dim"] == [16, 16], f"浏览器解码尺寸不是 16×16（被二次缩放）: {f16}"
            assert f16["colors"] is not None and f16["colors"] <= 4, \
                f"16px favicon 有 {f16['colors']} 种颜色，抗锯齿没关掉: {f16}"
            assert f32["dim"] == [32, 32] and f32["colors"] <= 4, f"2 倍图不符合像素对齐口径: {f32}"
            assert max(f16["corner"]) < 40, f"16px 四角没保持透明（会出现黑角）: {f16}"
            assert fico["status"] == 200 and fico["magic"] == [0, 0, 1, 0], f"/favicon.ico 不是合法 ICO: {fico}"
            assert fico["count"] >= 7 and fico["first"] == [16, 16], \
                f"/favicon.ico 帧数或首帧尺寸不对（应为 7 帧且首帧 16）: {fico}"
            assert not b.page_errors, f"页面 JS 报错: {b.page_errors}"
            print("  favicon e2e:", json.dumps(probe, ensure_ascii=False))
        finally:
            b.close()
    finally:
        n.stop()


def T008_e2e_longpress_text_vibrates_once_on_mobile():
    """手机端长按文字必须和图片/文件一样震一次：真浏览器派发 WebView 长按事件，数原生桥 haptic 调用。"""
    with NodeProc() as n:
        tm = post_text(n, "长按震动测试文本", "u")
        body, ct = multipart_body({"sender_id": "u", "device_name": "手机"}, "file", "vib.png", make_png())
        st, _, up, _ = n.jreq("POST", "/api/upload", body=body, headers={"Content-Type": ct})
        assert st == 200
        im = up["message"]
        browser = _ensure_shared_browser()
        ctx = browser.new_context(
            viewport={"width": 375, "height": 812}, locale="zh-CN", has_touch=True, is_mobile=True,
            user_agent="Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36")
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            page.add_init_script("""
              window.__hapticCalls = 0;
              window.Android = {
                receiveFile: function () {},
                openFile: function () { return 'download'; },
                requestFile: function () { return 'queued'; },
                hasPublic: function () { return ''; },
                getGroupInfo: function () { return '{}'; },
                haptic: function () { window.__hapticCalls++; }
              };
            """)
            page.goto(f"http://127.0.0.1:{n.port}/", wait_until="domcontentloaded", timeout=20000)
            page.wait_for_selector(f'.msg-wrap[data-id="{tm["id"]}"] .text-bubble', timeout=10000)
            page.wait_for_selector(f'.msg-wrap[data-id="{im["id"]}"] img', timeout=10000)
            page.wait_for_timeout(600)

            def longpress(sel):
                # WebView 长按落到网页就是一个落在气泡中心的 contextmenu 事件
                page.evaluate("""(sel) => {
                  const el = document.querySelector(sel);
                  const r = el.getBoundingClientRect();
                  el.dispatchEvent(new MouseEvent('contextmenu', {
                    bubbles: true, cancelable: true, view: window,
                    clientX: r.left + r.width / 2, clientY: r.top + r.height / 2
                  }));
                }""", sel)

            text_sel = f'.msg-wrap[data-id="{tm["id"]}"] .text-bubble'
            # 1) 长按文字：恰好震 1 次，且真实进入选字态
            page.evaluate("window.__hapticCalls = 0")
            longpress(text_sel)
            page.wait_for_timeout(300)
            assert page.evaluate("window.__hapticCalls") == 1, "长按文字必须震一次"
            assert page.evaluate(f"document.querySelector('{text_sel}').classList.contains('selectable')"), "应进入选字态"
            ev = REPO / "docs" / "tasks" / "evidence" / "T-013"
            ev.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ev / "longpress_text_vibrate.png"))
            # 2) 选字态里再长按：不重复震
            longpress(text_sel)
            page.wait_for_timeout(200)
            assert page.evaluate("window.__hapticCalls") == 1, "选字态内长按不得重复震"
            # 3) 点空白退出选字态（真实退出方式）；防抖过后再长按震第 2 次
            def tap_blank():
                page.evaluate("""() => {
                  const el = document.getElementById('chatBox');
                  const r = el.getBoundingClientRect();
                  el.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, cancelable: true, view: window,
                    clientX: r.left + 5, clientY: r.top + 5}));
                }""")
            tap_blank()
            page.wait_for_function(f"!document.querySelector('{text_sel}').classList.contains('selectable')", timeout=5000)
            page.wait_for_timeout(600)
            longpress(text_sel)
            page.wait_for_timeout(300)
            assert page.evaluate("window.__hapticCalls") == 2, "防抖过后再次长按应再震一次"
            # 4) 同一帧内退出并立刻再长按：落在 500ms 防抖窗口内，不得连震
            page.evaluate("""(sel) => {
              const box = document.getElementById('chatBox');
              const br = box.getBoundingClientRect();
              box.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, cancelable: true, view: window,
                clientX: br.left + 5, clientY: br.top + 5}));
              const el = document.querySelector(sel);
              const r = el.getBoundingClientRect();
              el.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true, view: window,
                clientX: r.left + r.width / 2, clientY: r.top + r.height / 2}));
            }""", text_sel)
            page.wait_for_timeout(200)
            assert page.evaluate("window.__hapticCalls") == 2, "500ms 防抖内不得连震"
            tap_blank()
            page.wait_for_function(f"!document.querySelector('{text_sel}').classList.contains('selectable')", timeout=5000)
            # 5) 长按图片：横栏出现且同样只震 1 次（对照组，确认没把图片震成 2 次）
            page.wait_for_timeout(600)
            page.evaluate("window.__hapticCalls = 0")
            longpress(f'.msg-wrap[data-id="{im["id"]}"] .bubble')
            page.wait_for_timeout(300)
            assert page.evaluate("window.__hapticCalls") == 1, "长按图片只震一次"
            assert page.evaluate("document.getElementById('ctxBar').classList.contains('show')"), "图片长按横栏应出现"
            assert errors == [], f"uncaught JS errors: {errors}"
        finally:
            ctx.close()


CASES = {k: v for k, v in globals().items() if k.startswith(("T008_", "T015_", "T016_"))}

if __name__ == "__main__":
    run_cases(CASES)
