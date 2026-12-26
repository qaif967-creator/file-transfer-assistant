#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-007: Android native runtime, foreground service, manifest and self-host shell integration tests."""
import json
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _runner import (
    ANDROID_JAR, ANDROID_BT, JAVA, JDK, JAVAC, REPO, ZXING_JAR,
    compile_java, http_req, run_cases,
)

NS_A = "{http://schemas.android.com/apk/res/android}"
MANIFEST = REPO / "android" / "AndroidManifest.xml"
BUILD_CACHE = {}


def _full_build_compile_d8():
    """Run real aapt2 + javac(android.jar) + d8 into an isolated temp dir (never touches repo build dirs)."""
    if "result" in BUILD_CACHE:
        return BUILD_CACHE["result"]
    tmp = Path(tempfile.mkdtemp(prefix="ld_t007_build_"))
    bt = Path(ANDROID_BT)
    aapt2 = str(bt / "aapt2.exe")
    zxing_aar_dir = tmp / "zxing-aar"
    with zipfile.ZipFile(REPO / "android" / "libs" / "zxing-android-embedded.aar") as z:
        z.extractall(zxing_aar_dir)

    def run(cmd, timeout=180):
        p = subprocess.run([str(x) for x in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        if p.returncode != 0:
            raise AssertionError(f"command failed rc={p.returncode}: {cmd[:4]}\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    run([aapt2, "compile", "--dir", REPO / "android" / "res", "-o", tmp / "res.zip"])
    run([aapt2, "compile", "--dir", zxing_aar_dir / "res", "-o", tmp / "zxing-res.zip"])
    unsigned = tmp / "app-unsigned.apk"
    run([
        aapt2, "link", "-o", unsigned, "-I", ANDROID_JAR,
        "--manifest", MANIFEST, "--min-sdk-version", "24", "--target-sdk-version", "34",
        "--auto-add-overlay", "--java", tmp / "gen",
        "--extra-packages", "com.google.zxing.client.android",
        "--extra-packages", "com.journeyapps.barcodescanner",
        "-R", tmp / "res.zip", "-R", tmp / "zxing-res.zip",
    ])

    # Dump linked binary manifest to verify manifest merges properly into APK
    xml_dump = run([aapt2, "dump", "xmltree", "--file", "AndroidManifest.xml", unsigned])

    # javac all Java sources (node core + app shell + runtime + service + generated R)
    classes = tmp / "classes"
    classes.mkdir(parents=True, exist_ok=True)
    sources = sorted((REPO / "android" / "src").rglob("*.java")) + sorted((tmp / "gen").rglob("*.java"))
    cp = f"{zxing_aar_dir / 'classes.jar'};{ZXING_JAR}"
    cmd = [JAVAC, "-J-Duser.language=en", "-encoding", "UTF-8", "-source", "8", "-target", "8",
           "-bootclasspath", ANDROID_JAR, "-cp", cp, "-d", str(classes)] + [str(s) for s in sources]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
    if p.returncode != 0:
        raise AssertionError(f"Android javac failed:\n{p.stdout}\n{p.stderr}")

    # Package class files into jar and run d8
    classes_jar = tmp / "classes.jar"
    with zipfile.ZipFile(classes_jar, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(classes.rglob("*.class")):
            z.write(f, f.relative_to(classes).as_posix())
    dex_dir = tmp / "dex"
    dex_dir.mkdir()
    run([
        JAVA, "-cp", str(bt / "lib" / "d8.jar"), "com.android.tools.r8.D8",
        "--min-api", "24", "--lib", ANDROID_JAR, "--output", str(dex_dir),
        str(classes_jar), str(zxing_aar_dir / "classes.jar"), ZXING_JAR,
    ], timeout=240)
    dex_file = dex_dir / "classes.dex"
    assert dex_file.is_file() and dex_file.stat().st_size > 50000, "classes.dex missing or suspiciously small"
    dex_bytes = dex_file.read_bytes()
    assert b"com/filetransfer/node/PeerNodeEngine" in dex_bytes, "PeerNodeEngine missing from DEX!"
    assert b"com/filetransfer/node/PeerHttpServer" in dex_bytes, "PeerHttpServer missing from DEX!"
    assert b"com/filetransfer/app/NodeService" in dex_bytes, "NodeService missing from DEX!"
    assert b"com/filetransfer/app/AndroidNodeRuntime" in dex_bytes, "AndroidNodeRuntime missing from DEX!"

    # Also build APK with assets/web via the same zip merge logic build_apk.sh uses, then verify zip entry exists
    web_apk = tmp / "app-with-dex-web.apk"
    with zipfile.ZipFile(unsigned) as zin, zipfile.ZipFile(web_apk, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.write(dex_file, "classes.dex")
        for f in sorted((REPO / "web").iterdir()):
            if f.is_file():
                zout.write(f, f"assets/web/{f.name}")
    with zipfile.ZipFile(web_apk) as z:
        for entry in ("assets/web/index.html", "assets/web/app.css", "assets/web/app.js"):
            assert entry in z.namelist(), f"{entry} missing in assembled APK"

    info = {"xml_dump": xml_dump, "dex_size": dex_file.stat().st_size, "tmp": str(tmp)}
    BUILD_CACHE["result"] = info
    return info


def T007_manifest_version_41_and_permissions_and_service():
    tree = ET.parse(MANIFEST)
    root = tree.getroot()
    assert root.attrib.get(NS_A + "versionCode") == "41", f"versionCode={root.attrib.get(NS_A + 'versionCode')}"
    assert root.attrib.get(NS_A + "versionName") == "1.7.0"
    perms = {el.attrib.get(NS_A + "name") for el in root.findall("uses-permission")}
    for req in ("android.permission.FOREGROUND_SERVICE", "android.permission.FOREGROUND_SERVICE_DATA_SYNC", "android.permission.POST_NOTIFICATIONS"):
        assert req in perms, f"missing permission {req}"
    svcs = root.findall("./application/service")
    node_svc = [s for s in svcs if s.attrib.get(NS_A + "name") == ".NodeService"]
    assert len(node_svc) == 1, "NodeService not declared in <application>"
    assert node_svc[0].attrib.get(NS_A + "foregroundServiceType") == "dataSync"
    app_el = root.find("application")
    assert app_el is not None and app_el.attrib.get(NS_A + "usesCleartextTraffic") == "true"


def T007_manifest_service_not_exported_dataSync():
    root = ET.parse(MANIFEST).getroot()
    node_svc = [s for s in root.findall("./application/service") if s.attrib.get(NS_A + "name") == ".NodeService"][0]
    assert node_svc.attrib.get(NS_A + "exported") == "false", "NodeService must not be exported"
    assert node_svc.attrib.get(NS_A + "foregroundServiceType") == "dataSync"
    # Also verify manifest after aapt2 link contains the service component
    info = _full_build_compile_d8()
    assert "NodeService" in info["xml_dump"], f"linked binary manifest missing NodeService:\n{info['xml_dump'][-2000:]}"


def T007_bridge_new_methods_present_and_old_kept():
    src = (REPO / "android" / "src" / "com" / "filetransfer" / "app" / "MainActivity.java").read_text(encoding="utf-8")
    import re
    for name in ("getNodePort", "joinGroupByQr", "getGroupInfo", "rotateGroupKey"):
        assert re.search(r"@JavascriptInterface\s+public\s+String\s+" + name + r"\s*\(", src), f"missing @JavascriptInterface String {name}()"
    for old in ("receiveFile", "hasPublic", "openPublic", "openFileLocation", "saveFile", "setDeviceName", "setViewerMode", "saveToAlbum", "share", "scanQRCode", "bindLocalFile"):
        assert re.search(r"@JavascriptInterface\s+public\s+\w+(?:<[^>]+>)?\s+" + old + r"\s*\(", src), f"existing bridge method {old} lost!"
    # Keep Bridge class & WebView JS interface registered
    assert 'addJavascriptInterface' in src and "new Bridge()" in src


def T007_mainactivity_default_local_self_host_load():
    src = (REPO / "android" / "src" / "com" / "filetransfer" / "app" / "MainActivity.java").read_text(encoding="utf-8")
    on_create_start = src.index("protected void onCreate(")
    on_create_end = src.index("protected void onNewIntent", on_create_start)
    on_create = src[on_create_start:on_create_end]
    assert "AndroidNodeRuntime.get(this)" in on_create and "ensureStarted" in on_create
    assert "NodeService.start(this)" in on_create
    assert "loadServer(rt.getLocalBaseUrl())" in on_create
    assert "loadServer(saved)" not in on_create, "cold start must self-host local node rather than remote PC server"

    rt_src = (REPO / "android" / "src" / "com" / "filetransfer" / "app" / "AndroidNodeRuntime.java").read_text(encoding="utf-8")
    assert '"http://127.0.0.1:" + getPort()' in rt_src
    assert 'appCtx.getAssets().open("web/" + name)' in rt_src
    assert "appCtx.getFilesDir()" in rt_src
    # Default load URL in loadServer is local 127.0.0.1, offline works without PC


def T007_qr_invite_json_routed_to_pair_not_loadServer():
    src = (REPO / "android" / "src" / "com" / "filetransfer" / "app" / "MainActivity.java").read_text(encoding="utf-8")
    qs = src.index("private void handleQrResult(")
    qe = src.index("private boolean isLanHost(", qs)
    body = src[qs:qe]
    inv_idx = body.index("if (looksInvite)")
    legacy_load_idx = body.index("loadServer(addr)")
    assert inv_idx < legacy_load_idx, "invite branch must be checked before legacy loadServer(addr)"
    inv_block = body[inv_idx:legacy_load_idx]
    assert "joinByInviteText(addr)" in inv_block, "invite branch must call joinByInviteText"
    assert "loadServer(addr)" not in inv_block, "invite branch must NOT call loadServer(addr)"
    assert "return;" in inv_block

    # Bridge joinGroupByQr itself never calls loadServer
    bs = src.index("public String joinGroupByQr(")
    be = src.index("public String getGroupInfo(", bs)
    b_body = src[bs:be]
    assert "loadServer(" not in b_body


def T007_all_java_sources_compile_with_android_jar_and_d8():
    info = _full_build_compile_d8()
    assert info["dex_size"] > 50000


def T007_node_core_standalone_without_android_framework_on_jvm():
    """Compile & run pure Java node core on desktop JVM WITHOUT android.jar anywhere on classpath."""
    tmp = Path(tempfile.mkdtemp(prefix="ld_pure_jvm_no_android_"))
    try:
        classes = tmp / "classes"
        src_dir = REPO / "android" / "src" / "com" / "filetransfer" / "node"
        rc, out = compile_java(sorted(src_dir.glob("*.java")), classes, classpath=ZXING_JAR, source_level="8")
        assert rc == 0, f"pure Java compile failed: {out}"
        tcls = tmp / "test-classes"
        rc2, out2 = compile_java([REPO / "tests" / "java" / "NodeJoinMain.java"], tcls, classpath=classes, source_level="8")
        assert rc2 == 0, f"NodeJoinMain compile failed: {out2}"
        # Explicitly verify android.jar is NOT on runtime classpath
        cp = f"{classes};{tcls};{ZXING_JAR}"
        assert "android.jar" not in cp.lower()
        work = tmp / "work"
        p = subprocess.run([JAVA, "-Dfile.encoding=UTF-8", "-cp", cp, "NodeJoinMain", str(work), str(REPO / "web")],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
        assert p.returncode == 0 and "RESULT|PASS|" in p.stdout, f"pure JVM two-node self-host/join test failed:\n{p.stdout}\n{p.stderr}"

        # Also start standalone HTTP+WS server main without android.jar and verify WS text + exit cleanly
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from _runner import JavaNodeProc, compile_java_test_main, WsClient, free_port
        tc_server = compile_java_test_main(REPO / "tests" / "java" / "NodeServerTestMain.java", f"{classes};{ZXING_JAR}")
        data_dir = tmp / "standalone-node"
        cmd = [JAVA, "-Dfile.encoding=UTF-8", "-cp", f"{classes};{tc_server};{ZXING_JAR}", "NodeServerTestMain",
               str(data_dir), str(free_port()), "a" * 48, "纯JVM独立节点", "-1", str(REPO / "web")]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            line = proc.stdout.readline().decode("utf-8").strip()
            assert line.startswith("READY|"), f"no READY from pure JVM node: {line} {proc.stderr.read()[:500]!r}"
            port = int(line.split("|")[1])
            st, _, body = http_req("GET", "127.0.0.1", port, "/")
            assert st == 200 and b"chatBox" in body
            ws = WsClient().connect("127.0.0.1", port, "/ws")
            ws.send_json({"type": "text", "content": "无安卓框架纯JVM消息", "sender_id": "jvm"})
            m = ws.recv_until(lambda x: x.get("type") == "text" and x.get("content") == "无安卓框架纯JVM消息", timeout=8)
            assert m["lamport"] >= 1
            ws.close()
            proc.stdin.close()
            rc_exit = proc.wait(timeout=10)
            assert rc_exit == 0, f"JVM did not exit cleanly (rc={rc_exit})"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


CASES = {k: v for k, v in globals().items() if k.startswith("T007_")}

if __name__ == "__main__":
    run_cases(CASES)
