#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-012: v1.7.2 single native downloader -> public gallery/Download, zero UI noise, tray background mode."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _runner import NodeProc, REPO, multipart_body, run_cases
from test_ui_e2e import BrowserHarness, make_png


def _upload(n, name, data):
    body, ct = multipart_body({"sender_id": "u1", "device_name": "电脑"}, "file", name, data)
    st, _, up, _ = n.jreq("POST", "/api/upload", body=body, headers={"Content-Type": ct})
    assert st == 200
    return up["message"]


def T012_e2e_android_native_single_downloader_and_no_noise():
    with NodeProc() as n:
        _upload(n, "v172测试文件.txt", b"v172-native-single-downloader" * 500)
        b = BrowserHarness()
        try:
            b.page.add_init_script("""
              window.__recvCalls = 0;
              window.__requestCalls = [];
              window.Android = {
                receiveFile: function () { window.__recvCalls++; },
                openFile: function () { return 'download'; },
                requestFile: function (id, sn, fn, kind, size) {
                  window.__requestCalls.push([id, sn, fn, kind, size]);
                  return 'queued';
                },
                hasPublic: function () { return ''; },
                getGroupInfo: function () { return '{}'; }
              };
            """)
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.wait_for_function("document.querySelectorAll('#chatBox .file-card').length >= 1", timeout=10000)
            b.page.wait_for_timeout(800)
            # 网页不再自动调用重复下载器
            assert b.page.evaluate("window.__recvCalls") == 0, "web JS still auto-downloads on self-hosted Android"
            # 文件卡片没有任何“接收中 / 不在附近 / 已存本地”小字或进度条
            noise = b.page.evaluate("""() => {
              const w = document.querySelector('#chatBox .file-card').closest('.msg-wrap');
              return {
                tags: w.querySelectorAll('.file-state-tag').length,
                recvBars: w.querySelectorAll('.recv-bar').length,
                pendingBars: w.querySelectorAll('.pending-bar').length
              };
            }""")
            assert noise == {"tags": 0, "recvBars": 0, "pendingBars": 0}, noise

            # 点击未就绪文件 -> 调原生 requestFile，不出现网页进度条
            b.page.locator("#chatBox .file-card").first.click()
            b.page.wait_for_function("window.__requestCalls.length === 1", timeout=5000)
            call = b.page.evaluate("window.__requestCalls[0]")
            assert call[1] == "v172测试文件.txt" and call[3] == "file", call
            b.page.wait_for_function("document.getElementById('toast').textContent.indexOf('正在后台接收') >= 0", timeout=5000)
            noise2 = b.page.evaluate("""() => {
              const w = document.querySelector('#chatBox .file-card').closest('.msg-wrap');
              return w.querySelectorAll('.recv-bar, .pending-bar, .file-state-tag').length;
            }""")
            assert noise2 == 0, "native request path must not create web progress UI"
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T012_e2e_waiting_peer_stays_visually_clean():
    with NodeProc(extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"}) as n:
        msg = {"id": "v172-waiting", "type": "file", "file_id": "v172-fid-waiting",
               "saved_name": "等待中的文件.bin", "filename": "等待中的文件.bin", "size": 9999,
               "sender_id": "other", "device_name": "另一台", "origin_id": "offlineNode",
               "lamport": 10, "ts": int(time.time())}
        from _runner import free_port
        n.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": [msg],
               "from": {"id": "offlineNode", "port": free_port(), "platform": "android"}})
        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.wait_for_function("!!document.querySelector('.msg-wrap[data-id=\"v172-waiting\"]')", timeout=10000)
            b.page.wait_for_timeout(1200)
            tag = b.page.evaluate("""() => {
              const w = document.querySelector('.msg-wrap[data-id="v172-waiting"]');
              return w ? w.innerText : '';
            }""")
            assert "源设备不在附近" not in tag and "接收中" not in tag and "已存本地" not in tag, tag
            assert b.page.evaluate("!document.querySelector('.msg-wrap[data-id=\"v172-waiting\"] .file-state-tag')")
            # 真浏览器量几何：等待中的文件气泡必须真实渲染且不被挤出视口
            geo = b.page.evaluate("""() => {
              const w = document.querySelector('.msg-wrap[data-id="v172-waiting"]').getBoundingClientRect();
              return {w: w.width, h: w.height, left: w.left, right: w.right, vw: window.innerWidth};
            }""")
            assert geo["w"] > 0 and geo["h"] > 0, geo
            assert geo["left"] >= 0 and geo["right"] <= geo["vw"], geo
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T012_e2e_android_version_mismatch_does_not_reload_loop():
    """The v1.7.2 phone flicker: page 1.7.2 vs Java /api/info 1.7.0 caused endless reloads."""
    with NodeProc() as n:
        b = BrowserHarness()
        try:
            b.page.add_init_script("""
              window.Android = {
                receiveFile: function () {},
                openFile: function () { return 'download'; },
                hasPublic: function () { return ''; },
                getGroupInfo: function () { return '{}'; }
              };
            """)
            b.page.route("**/api/info*", lambda route: route.fulfill(
                status=200, content_type="application/json",
                body='{"url":"http://127.0.0.1","service":"file-transfer-assistant","version":"1.7.0","ip":"127.0.0.1","port":1,"node_id":"x","node_name":"x","platform":"android","role":"peer","proto":1}',
            ))
            navs = []
            b.page.on("framenavigated", lambda frame: navs.append(frame.url) if frame == b.page.main_frame else None)
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.wait_for_function("document.getElementById('chatBox') && document.getElementById('msgInput')", timeout=10000)
            b.page.wait_for_timeout(2600)
            assert len(navs) <= 1, f"Android page reload-loop still present: {navs}"
            assert b.page.evaluate("document.body.innerText.indexOf('LinkDrop') >= 0")
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()


def T012_static_public_export_and_single_downloader():
    root = REPO
    store = (root / "android/src/com/filetransfer/app/PublicStore.java").read_text(encoding="utf-8")
    assert "MediaStore" in store and "IS_PENDING" in store
    assert "DIRECTORY_PICTURES + \"/\" + DIR_NAME" in store
    assert "DIRECTORY_DOWNLOADS + \"/\" + DIR_NAME" in store
    assert "KEY_RECEIVED_MAP" in store and "remember" in store
    runtime = (root / "android/src/com/filetransfer/app/AndroidNodeRuntime.java").read_text(encoding="utf-8")
    assert "PublicStore.export" in runtime and "onFileReady" in runtime
    assert "requestFile" in runtime and "localFileFor" in runtime
    engine = (root / "android/src/com/filetransfer/node/PeerNodeEngine.java").read_text(encoding="utf-8")
    assert "newFixedThreadPool(2" in engine
    assert "sock.setSoTimeout(45000)" in engine
    assert "retryWaitingFilesNow" in engine and "scheduleRecentMissingFiles" in engine
    assert "status == 401 || status == 403 || status == 404) return 3" in engine
    manifest = (root / "android/AndroidManifest.xml").read_text(encoding="utf-8")
    assert "REQUEST_IGNORE_BATTERY_OPTIMIZATIONS" in manifest
    assert 'android:versionCode="45"' in manifest and 'android:versionName="1.7.4"' in manifest

    js = (root / "web/app.js").read_text(encoding="utf-8")
    assert "if (!hasAndroidBridge()) return;\n    return;" in js  # maybeAutoReceive no-op
    assert "requestFile(msg.id" in js
    assert "源设备不在附近" not in js and "已存本地" not in js and "已存相册" not in js
    assert "接收中 0%" not in js
    py = (root / "app.py").read_text(encoding="utf-8")
    assert "NotifyIcon" in py and "window.events.closing" in py and "_ld_quitting" in py
    assert "/api/show_window" in py

    # Android page assets and local Java node share one APK: /api/info version must match PAGE_VERSION,
    # otherwise checkPageVersion reloads forever (the v1.7.2 phone flicker bug).
    import re as _re
    js_ver = _re.search(r"const PAGE_VERSION = '([^']+)'", js).group(1)
    py_ver = _re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', py, _re.M).group(1)
    node_util = (root / "android/src/com/filetransfer/node/NodeUtil.java").read_text(encoding="utf-8")
    assert 'APP_VERSION = "' + js_ver + '"' in node_util
    server = (root / "android/src/com/filetransfer/node/PeerHttpServer.java").read_text(encoding="utf-8")
    assert 'm.put("version", NodeUtil.APP_VERSION)' in server
    assert 'm.put("version", "1.7.0")' not in server
    assert js_ver == py_ver


CASES = {k: v for k, v in globals().items() if k.startswith("T012_")}

if __name__ == "__main__":
    run_cases(CASES)
