#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-013: persistent pairing / auto-reconnect across restarts, paired-device panel, new icon assets."""
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _runner import (
    REPO, ZXING_JAR, NodeProc, compile_java_test_main, compile_node_java,
    free_port, run_cases, run_java_main,
)
from test_ui_e2e import BrowserHarness


def T013_java_restart_keeps_pairing_and_auto_syncs():
    tmp = Path(tempfile.mkdtemp(prefix="ld_pair_restart_"))
    try:
        core = compile_node_java()
        test_cls = compile_java_test_main(REPO / "tests" / "java" / "NodePairRestartMain.java", f"{core};{ZXING_JAR}")
        cp = f"{core};{test_cls};{ZXING_JAR}"
        rc, out, err = run_java_main(
            "NodePairRestartMain", cp,
            [str(tmp), str(REPO / "web"), str(free_port()), str(free_port())],
            timeout=90,
        )
        assert rc == 0 and "OK restarted node auto-synced without re-pairing" in out, f"rc={rc}\nout={out}\nerr={err}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _pair_fake_phone(n):
    status = n.jreq("GET", "/api/node/status")[2]
    code = status["pair_code"]
    body = {
        "code": code, "node_id": "phone-test-1234567890", "port": 19999,
        "name": "测试手机", "ip": "192.168.50.77", "platform": "android",
    }
    st, _, res, _ = n.jreq("POST", "/api/pair", body=body)
    assert st == 200 and res.get("ok") is True, (st, res)


def T013_pc_pair_remembers_phone_seed_across_restart():
    data_dir = Path(tempfile.mkdtemp(prefix="ld_pc_pair_seed_"))
    port = free_port()
    n = NodeProc(port=port, data_dir=data_dir)
    try:
        n.start()
        gk_before = n.group_key
        _pair_fake_phone(n)
        cfg = json.loads((data_dir / "peer_config.json").read_text(encoding="utf-8"))
        assert "192.168.50.77:19999" in cfg.get("seeds", []), f"phone seed not persisted: {cfg.get('seeds')}"
        n.stop(clean=False)
        n2 = NodeProc(port=port, data_dir=data_dir)
        n2.start()
        try:
            info = n2.jreq("GET", "/api/info")[2]
            assert info["version"] == "1.7.4"
            cfg2 = json.loads((data_dir / "peer_config.json").read_text(encoding="utf-8"))
            assert cfg2["group_key"] == gk_before, "group key changed across restart"
            peers = n2.jreq("GET", "/api/node/status")[2]["peers"]
            assert any(p.get("ip") == "192.168.50.77" and int(p.get("port", 0)) == 19999 for p in peers), peers
        finally:
            n2.stop(clean=False)
    finally:
        shutil.rmtree(data_dir, ignore_errors=True)


def T013_e2e_device_circle_shows_paired_devices_and_no_pair_popup():
    data_dir = Path(tempfile.mkdtemp(prefix="ld_e2e_paired_"))
    n = NodeProc(data_dir=data_dir)
    try:
        n.start()
        _pair_fake_phone(n)
        b = BrowserHarness()
        try:
            b.goto(f"http://127.0.0.1:{n.port}/")
            b.page.wait_for_function("document.getElementById('onlineCount').textContent.endsWith('台')", timeout=10000)
            assert not b.page.locator("#joinGroupModal").evaluate("el => el.classList.contains('open')"), "pair dialog must not auto-open on paired launch"
            assert not b.page.locator("#qrBtn").is_visible(), "#qrBtn must stay hidden under zero-pairing minimal design"
            b.page.evaluate("() => showQR(document.getElementById('qrBtn'))")
            b.page.wait_for_function("document.getElementById('qrModal').classList.contains('open')", timeout=5000)
            b.page.wait_for_function("document.getElementById('invitePaired').style.display !== 'none' && document.getElementById('invitePaired').textContent.includes('已配对')", timeout=8000)
            txt = b.page.locator("#invitePaired").inner_text()
            assert "192.168.50.77" in txt, txt
            # 真浏览器量几何：已配对行与二维码必须真实渲染、非零尺寸、完整落在视口内
            geo = b.page.evaluate("""() => {
              const row = document.getElementById('invitePaired').getBoundingClientRect();
              const img = document.getElementById('qrImg').getBoundingClientRect();
              return {row: {w: row.width, h: row.height, top: row.top, bottom: row.bottom},
                      img: {w: img.width, h: img.height, top: img.top, bottom: img.bottom},
                      vh: window.innerHeight, vw: window.innerWidth};
            }""")
            assert geo["row"]["w"] > 0 and geo["row"]["h"] > 0, geo
            assert geo["row"]["top"] >= 0 and geo["row"]["bottom"] <= geo["vh"], geo
            assert geo["img"]["w"] >= 100 and geo["img"]["h"] >= 100, geo
            assert geo["img"]["top"] >= 0 and geo["img"]["bottom"] <= geo["vh"], geo
            ev = REPO / "docs" / "tasks" / "evidence" / "T-013"
            ev.mkdir(parents=True, exist_ok=True)
            b.page.screenshot(path=str(ev / "paired_device_panel.png"))
            assert b.page_errors == [], f"JS errors: {b.page_errors}"
        finally:
            b.close()
    finally:
        n.stop(clean=True)


def T013_static_boot_receiver_seed_persistence_and_icon_assets():
    manifest = (REPO / "android" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert "RECEIVE_BOOT_COMPLETED" in manifest
    assert 'android:name=".BootReceiver"' in manifest and "BOOT_COMPLETED" in manifest
    assert (REPO / "android/src/com/filetransfer/app/BootReceiver.java").is_file()
    app = (REPO / "app.py").read_text(encoding="utf-8")
    assert "_remember_paired_peer" in app and "CONFIG.add_seed(host, node_port)" in app
    ps = (REPO / "peer_sync.py").read_text(encoding="utf-8")
    assert "Authenticated peers (beacon/push/pull) are remembered across restarts" in ps
    engine = (REPO / "android/src/com/filetransfer/node/PeerNodeEngine.java").read_text(encoding="utf-8")
    assert "rememberSeed(p.host, p.port)" in engine and "public void kickSync()" in engine
    assert 'pairBody.put("node_id", nodeId)' in engine and 'pairBody.put("port", (long) getPort())' in engine
    js = (REPO / "web/app.js").read_text(encoding="utf-8")
    assert "已配对：" in js and "/api/sync/reconcile" in js

    from PIL import Image
    ico = Image.open(REPO / "app_icon.ico")
    sizes = set(ico.ico.sizes())
    for s in ((16, 16), (32, 32), (48, 48), (256, 256)):
        assert s in sizes, f"app_icon.ico missing size {s}: {sizes}"
    for dpi, size in (("mdpi", 48), ("hdpi", 72), ("xhdpi", 96), ("xxhdpi", 144), ("xxxhdpi", 192)):
        p = REPO / "android" / "res" / f"mipmap-{dpi}" / "ic_launcher.png"
        assert p.is_file() and Image.open(p).size == (size, size), f"legacy icon wrong: {p}"
    for dpi, size in (("mdpi", 108), ("xxxhdpi", 432)):
        p = REPO / "android" / "res" / f"mipmap-{dpi}" / "ic_launcher_foreground.png"
        assert p.is_file() and Image.open(p).size == (size, size), f"adaptive foreground wrong: {p}"
    assert (REPO / "android/res/mipmap-anydpi-v26/ic_launcher.xml").is_file()
    assert (REPO / "assets/icon/linkdrop_icon.svg").is_file()
    for name in ("icon_preview_1024.png", "icon_preview_sizes.png"):
        p = REPO / "docs" / "tasks" / "evidence" / "T-013" / name
        assert p.is_file() and p.stat().st_size > 1000, f"icon preview missing: {p}"


CASES = {k: v for k, v in globals().items() if k.startswith("T013_")}

if __name__ == "__main__":
    run_cases(CASES)
