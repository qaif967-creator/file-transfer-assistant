#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-010: version alignment, build signed EXE + APK, verify bundled resources/certs/version, real data migration drill."""
import hashlib
import json
import os
import re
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
    ANDROID_BT, JDK, JAVA, REPO, WsClient, free_port, http_req, run_cases, PY313,
)

EXE_PATH = REPO / "dist" / "LinkDrop_v1.7.4_Windows.exe"
APK_PATH = REPO / "dist" / "LinkDrop_v1.7.4_Android.apk"
SPEC_PATH = REPO / "文件传输助手.spec"
MANIFEST = REPO / "android" / "AndroidManifest.xml"
EXPECTED_CERT = "b2dc7816858e6182a9a618aa83530f8f4f349cf7155f517fdb13db525a68efe0"
NS_A = "{http://schemas.android.com/apk/res/android}"
STAMP_FILE = Path(tempfile.gettempdir()) / "ld_v174_build_stamp.json"


def _sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _sha256_file(p: Path) -> str:
    return _sha256_bytes(p.read_bytes())


def _source_hash() -> str:
    h = hashlib.sha256()
    fixed = [
        REPO / "app.py", REPO / "peer_sync.py", SPEC_PATH, REPO / "build_apk.sh",
        REPO / "web" / "index.html", REPO / "web" / "app.css", REPO / "web" / "app.js",
        MANIFEST, REPO / "requirements.txt",
        REPO / "android" / "libs" / "zxing-core.jar",
        REPO / "android" / "libs" / "zxing-android-embedded.aar",
        # 图标改动必须触发重打：EXE 的 app_icon.ico 与 APK 的 mipmap-* 都在包里
        REPO / "app_icon.ico",
        REPO / "web" / "apple-touch-icon.png",
        REPO / "web" / "favicon-16.png",
        REPO / "web" / "favicon-16@2x.png",
    ] + sorted((REPO / "android" / "res").rglob("ic_launcher*.png")) \
      + sorted((REPO / "android" / "res").rglob("ic_launcher*.xml")) \
      + sorted((REPO / "assets" / "icon").rglob("*.svg")) \
      + sorted((REPO / "android" / "src").rglob("*.java"))
    for f in fixed:
        if not f.exists():
            continue
        h.update(str(f.relative_to(REPO)).encode("utf-8"))
        h.update(f.read_bytes())
    return h.hexdigest()


def _read_keystore_password() -> str:
    """Read keystore password from local secret file and verify with keytool; never prints password."""
    pw_file = Path(r"D:\Files\00_收件箱\LinkDrop_签名密钥口令_2026-12-26.txt")
    txt = pw_file.read_text(encoding="utf-8", errors="replace")
    cands = []
    for ln in txt.splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.startswith("口令"):
            cands.append(re.split(r"[:：]", s, maxsplit=1)[1].strip())
        elif len(s) >= 8 and " " not in s and not s.startswith("-"):
            cands.append(s)
    ks = REPO / "android" / "keystore.jks"
    kt = JDK + r"\bin\keytool.exe"
    for c in dict.fromkeys(cands):
        p = subprocess.run([kt, "-list", "-keystore", str(ks), "-storepass", c, "-alias", "filetransfer"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode == 0:
            return c
    raise AssertionError("Could not unlock android/keystore.jks with passwords from secret file")


def _exe_extract(rel: str) -> bytes:
    """从 EXE 归档取原始字节。TOC 里的名字是反斜杠形式（'web\\app.js'），四种写法都试一遍。"""
    script = (
        "import os, sys\n"
        "from PyInstaller.archive.readers import CArchiveReader\n"
        "r = CArchiveReader(sys.argv[1])\n"
        "rel, out = sys.argv[2], sys.argv[3]\n"
        "last = None\n"
        "for cand in (rel, rel.replace('/', os.sep), './' + rel, './' + rel.replace('/', os.sep)):\n"
        "    try:\n"
        "        data = r.extract(cand)\n"
        "    except KeyError as ex:\n"
        "        last = ex\n"
        "        continue\n"
        "    open(out, 'wb').write(data)\n"
        "    print(cand, len(data))\n"
        "    break\n"
        "else:\n"
        "    raise SystemExit('no entry %r: %s' % (rel, last))\n"
    )
    out = Path(tempfile.mkdtemp(prefix="ld_exe_extract_")) / "blob.bin"
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    p = subprocess.run([PY313, "-c", script, str(EXE_PATH), rel, str(out)],
                       capture_output=True, text=True, env=env, timeout=180,
                       encoding="utf-8", errors="replace")
    assert p.returncode == 0 and out.is_file(), f"EXE 取 {rel} 失败: {p.stdout} {p.stderr[-300:]}"
    data = out.read_bytes()
    out.unlink(missing_ok=True)
    return data


def _inspect_exe_archive_web() -> list:
    script = (
        "import json, sys\n"
        "from PyInstaller.archive.readers import CArchiveReader\n"
        "r = CArchiveReader(sys.argv[1])\n"
        "names = [k for k in r.toc.keys() if 'web' in k.replace('\\\\', '/').lower()]\n"
        "open(sys.argv[2], 'w', encoding='utf-8').write(json.dumps(names))\n"
    )
    out_json = Path(tempfile.gettempdir()) / f"ld_exe_web_toc_{os.getpid()}.json"
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    p = subprocess.run([PY313, "-c", script, str(EXE_PATH), str(out_json)], capture_output=True, text=True, env=env, timeout=120)
    assert p.returncode == 0 and out_json.is_file(), f"CArchiveReader failed: {p.stderr[-500:]}"
    names = json.loads(out_json.read_text(encoding="utf-8"))
    out_json.unlink(missing_ok=True)
    norm = {n.replace("\\", "/").lstrip("./") for n in names}
    # PyInstaller datas ('web','web') produces TOC entries like 'web/index.html' (possibly with leading './')
    return sorted(norm)


def _build_exe_and_apk():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"

    # 1) Windows EXE via PyInstaller spec
    log_dir = Path(tempfile.mkdtemp(prefix="ld_release_build_logs_"))
    ex_log = log_dir / "pyinstaller.log"
    with ex_log.open("wb") as lf:
        p = subprocess.run([PY313, "-m", "PyInstaller", "--noconfirm", "--clean", str(SPEC_PATH.name)],
                           cwd=str(REPO), env=env, stdout=lf, stderr=subprocess.STDOUT, timeout=900)
    assert p.returncode == 0, f"PyInstaller build failed (log {ex_log}):\n{ex_log.read_text(encoding='utf-8', errors='replace')[-3000:]}"
    assert EXE_PATH.is_file() and EXE_PATH.stat().st_size > 10 * 1024 * 1024, f"EXE missing or too small: {EXE_PATH}"

    # 2) Android APK via build_apk.sh (signing pass via env only, never written to repo or printed)
    env["KS_PASS"] = _read_keystore_password()
    env["KEY_PASS"] = env["KS_PASS"]
    ap_log = log_dir / "apk_build.log"
    with ap_log.open("wb") as lf:
        p2 = subprocess.run([r"D:\Git\bin\bash.exe", "build_apk.sh"], cwd=str(REPO), env=env,
                            stdout=lf, stderr=subprocess.STDOUT, timeout=900)
    assert p2.returncode == 0, f"APK build failed (log {ap_log}):\n{ap_log.read_text(encoding='utf-8', errors='replace')[-3000:]}"
    assert APK_PATH.is_file() and APK_PATH.stat().st_size > 100000, f"APK missing: {APK_PATH}"

    STAMP_FILE.write_text(json.dumps({"hash": _source_hash(), "built_at": time.time()}), encoding="utf-8")


def _ensure_built():
    want = _source_hash()
    if EXE_PATH.is_file() and APK_PATH.is_file() and STAMP_FILE.is_file():
        try:
            st = json.loads(STAMP_FILE.read_text(encoding="utf-8"))
            if st.get("hash") == want:
                return
        except Exception:
            pass
    _build_exe_and_apk()


def _kill_tree(proc):
    try:
        if proc and proc.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=20)
            proc.wait(timeout=10)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _start_exe_server(data_dir: Path, port: int):
    env = dict(os.environ)
    env["LINKDROP_DATA_DIR"] = str(data_dir)
    env["LINKDROP_PORT"] = str(port)
    env["LINKDROP_SERVER_ONLY"] = "1"
    env["LINKDROP_DISABLE_DISCOVERY"] = "1"
    env["LINKDROP_DISABLE_PEER_UDP"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    logf = open(data_dir / "exe_run.log", "wb")
    proc = subprocess.Popen([str(EXE_PATH)], cwd=str(data_dir), env=env, stdout=logf, stderr=subprocess.STDOUT)
    proc._ld_logf = logf
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"packaged EXE exited early rc={proc.returncode}: {(data_dir/'启动日志.txt').read_text(encoding='utf-8', errors='replace')[-1500:] if (data_dir/'启动日志.txt').exists() else ''}")
        try:
            st, _, _ = http_req("GET", "127.0.0.1", port, "/api/info", timeout=2)
            if st == 200:
                return proc
        except Exception:
            pass
        time.sleep(0.3)
    _kill_tree(proc)
    raise RuntimeError("packaged EXE did not become ready in 45s")


def T010_versions_aligned_1_7_0():
    app_src = (REPO / "app.py").read_text(encoding="utf-8")
    assert re.search(r'^APP_VERSION\s*=\s*"1\.7\.4"', app_src, re.M), "app.py APP_VERSION not 1.7.3"
    js_src = (REPO / "web" / "app.js").read_text(encoding="utf-8")
    assert "const PAGE_VERSION = '1.7.4';" in js_src, "web/app.js PAGE_VERSION not 1.7.4"
    root = ET.parse(MANIFEST).getroot()
    assert root.attrib.get(NS_A + "versionCode") == "45" and root.attrib.get(NS_A + "versionName") == "1.7.4"
    sh = (REPO / "build_apk.sh").read_text(encoding="utf-8")
    assert "LinkDrop_v1.7.4_Android.apk" in sh
    assert "LinkDrop_v1.7.4_Windows" in SPEC_PATH.read_text(encoding="utf-8")

    # Runtime check: served /api/info version equals PAGE_VERSION so client auto-refresh never loops
    from _runner import NodeProc
    with NodeProc() as n:
        info = n.jreq("GET", "/api/info")[2]
        assert info["version"] == "1.7.4", f"/api/info version={info['version']}"


def T010_spec_hiddenimports_and_web_datas():
    spec = SPEC_PATH.read_text(encoding="utf-8")
    assert "('web', 'web')" in spec and "'peer_sync'" in spec and "name='LinkDrop_v1.7.4_Windows'" in spec
    # 图标必须随包：app_icon.ico 进 _MEIPASS/web 后，/favicon.ico 才能给浏览器 7 帧完整版，
    # 托盘也能按系统小图标尺寸直接取到 16px 像素对齐简化版。
    assert "datas += [('app_icon.ico', 'web')]" in spec, "spec 没把 app_icon.ico 打进 EXE web 资源"
    assert "icon=['app_icon.ico']" in spec, "spec 没设 EXE 自身图标"
    sh = (REPO / "build_apk.sh").read_text(encoding="utf-8")
    assert 'find "$ROOT/android/src"' in sh and "assets/web/" in sh and "LinkDrop_v1.7.4_Android.apk" in sh
    # CI release workflow uses wildcards -> compatible with new versioned names without edit
    wf = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "dist/LinkDrop_*_Windows.exe" in wf and "dist/LinkDrop_*_Android.apk" in wf


def T010_test_matrix_all_covered():
    tasks_dir = REPO / "docs" / "tasks"
    mx = json.loads((tasks_dir / "test_matrix.json").read_text(encoding="utf-8"))
    st = json.loads((tasks_dir / "task_state.json").read_text(encoding="utf-8"))
    task_ids = {t["id"] for t in st["tasks"]}
    domains = mx["domains"]
    assert len(domains) == 16, f"expected 16 module domains, got {len(domains)}"
    for d in domains:
        assert d["status"] == "covered", f"domain {d['id']} status {d['status']} != covered"
        assert d["existing_tests"], f"domain {d['id']} covered with no test files"
        for f in d["existing_tests"]:
            assert (REPO / f).is_file(), f"domain {d['id']} test file missing: {f}"
        assert all(t in task_ids for t in d["task_ids"])
    man = json.loads((REPO / "docs" / "prd" / "00_manifest.json").read_text(encoding="utf-8"))
    p01 = [r["id"] for r in man["requirements"] if r["priority"] in ("P0", "P1")]
    assert len(p01) == 12
    for rid in p01:
        e = mx["requirement_coverage"].get(rid)
        assert e and e["status"] == "covered", f"requirement {rid} not covered: {e}"
        assert e["automated_tests"] and all((REPO / f).is_file() for f in e["automated_tests"])


def T010_exe_built_contains_web_and_starts_serves_chat():
    _ensure_built()
    toc = _inspect_exe_archive_web()
    for req in ("web/index.html", "web/app.css", "web/app.js",
                "web/favicon-16.png", "web/favicon-16@2x.png", "web/apple-touch-icon.png",
                "web/app_icon.ico"):
        assert req in toc, f"{req} missing inside EXE archive! toc web entries={toc}"
    # 包内必须与仓库逐字节一致（16px 简化版一旦被 Windows/浏览器二次缩放就白做了）
    for req, src in (("web/favicon-16.png", REPO / "web" / "favicon-16.png"),
                     ("web/favicon-16@2x.png", REPO / "web" / "favicon-16@2x.png"),
                     ("web/app_icon.ico", REPO / "app_icon.ico"),
                     ("web/app.js", REPO / "web" / "app.js"),
                     ("web/app.css", REPO / "web" / "app.css"),
                     ("web/index.html", REPO / "web" / "index.html")):
        got = _exe_extract(req)
        assert got == src.read_bytes(), \
            f"EXE 包内 {req} 与仓库不一致（包 {len(got)}B / 仓库 {src.stat().st_size}B）"

    tmp_root = Path(tempfile.mkdtemp(prefix="ld_exe_verify_"))
    try:
        # 1) Fresh isolated dir (NO web/ folder on disk -> EXE must serve web from its own bundle)
        d1 = tmp_root / "fresh"
        d1.mkdir()
        port1 = free_port()
        p1 = _start_exe_server(d1, port1)
        try:
            st, hd, body = http_req("GET", "127.0.0.1", port1, "/")
            assert st == 200 and b'chatBox' in body and b"/static/app.js" in body, "EXE index not bundled HTML"
            assert b'sizes="16x16" href="/favicon-16.png"' in body, "EXE 首页没挂 16px favicon"
            stj, hdj, bj = http_req("GET", "127.0.0.1", port1, "/static/app.js")
            stc, hdc, bc = http_req("GET", "127.0.0.1", port1, "/static/app.css")
            assert stj == 200 and b"function connectWS()" in bj and b"1.7.4" in bj
            assert stc == 200 and b"--self" in bc
            # 16px 图标必须从包内直出，且与仓库里的简化版逐字节一致（托盘/标签页吃的就是它）
            stf, hdf, bf = http_req("GET", "127.0.0.1", port1, "/favicon-16.png")
            assert stf == 200 and bf == (REPO / "web" / "favicon-16.png").read_bytes(), \
                f"EXE /favicon-16.png 不对: status={stf} bytes={len(bf)}"
            assert bf[:4] == b"\x89PNG", "favicon 不是 PNG"
            sti, hdi, bi = http_req("GET", "127.0.0.1", port1, "/favicon.ico")
            assert sti == 200 and bi[:4] == b"\x00\x00\x01\x00", f"EXE /favicon.ico 不对: {sti} {len(bi)}B"
            info = __import__("json").loads(http_req("GET", "127.0.0.1", port1, "/api/info")[2])
            assert info["version"] == "1.7.4" and info["role"] == "peer" and info["platform"] == "windows"
            ws = WsClient().connect("127.0.0.1", port1, "/ws")
            ws.send_json({"type": "text", "content": "EXE内嵌服务自测文字", "sender_id": "exeTest"})
            ws.recv_until(lambda m: m.get("type") == "text" and m.get("content") == "EXE内嵌服务自测文字", timeout=10)
            ws.close()
        finally:
            _kill_tree(p1)
            try: p1._ld_logf.close()
            except Exception: pass

        # 2) REAL user desktop history.json migration drill (READ-ONLY source; write only into temp dir!)
        desk_hist = Path(r"C:\Users\25802\Desktop\history.json")
        if desk_hist.is_file():
            before_sha = _sha256_file(desk_hist)
            orig = json.loads(desk_hist.read_text(encoding="utf-8"))
            orig_ids = {m["id"] for m in orig if isinstance(m, dict) and m.get("id")}

            d2 = tmp_root / "migrated_real"
            (d2 / "ReceivedFiles").mkdir(parents=True)
            shutil.copy2(desk_hist, d2 / "history.json")
            # Copy up to 3 small referenced files (<2MB) into temp ReceivedFiles to verify file links still serve 200
            copied_small = {}
            for m in orig:
                if len(copied_small) >= 3:
                    break
                sn = m.get("saved_name") if isinstance(m, dict) else None
                if not sn or sn in copied_small:
                    continue
                for folder in ("ReceivedFiles", "uploads"):
                    src_f = Path(r"C:\Users\25802\Desktop") / folder / Path(str(sn)).name
                    try:
                        if src_f.is_file() and src_f.stat().st_size < 2 * 1024 * 1024:
                            dest_f = d2 / "ReceivedFiles" / Path(str(sn)).name
                            shutil.copy2(src_f, dest_f)
                            copied_small[dest_f.name] = dest_f.stat().st_size
                            break
                    except OSError:
                        pass

            port2 = free_port()
            p2 = _start_exe_server(d2, port2)
            try:
                st, _, _, = http_req("GET", "127.0.0.1", port2, "/api/history")
                hist = json.loads(http_req("GET", "127.0.0.1", port2, "/api/history")[2])
                assert st == 200 and len(hist) == len(orig), f"migrated count mismatch {len(hist)} vs {len(orig)}"
                new_ids = {m["id"] for m in hist}
                assert orig_ids <= new_ids and len(orig_ids) == len(new_ids), "original history message IDs lost in EXE migration!"
                assert all("lamport" in m and "origin_id" in m for m in hist), "migration fields missing on real history"
                assert (d2 / "history.json.bak").is_file(), "EXE migration did not produce .bak backup"
                for sn, sz in copied_small.items():
                    s = http_req("GET", "127.0.0.1", port2, "/files/" + __import__("urllib.parse", fromlist=["quote"]).quote(sn))[0]
                    assert s == 200, f"migrated file link broken ({s}): {sn}"
            finally:
                _kill_tree(p2)
                try: p2._ld_logf.close()
                except Exception: pass

            assert _sha256_file(desk_hist) == before_sha, "SAFETY VIOLATION: desktop history.json was modified!"
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def T010_apk_built_signed_cert_match_version_41_contains_assets_web():
    _ensure_built()
    bt = Path(ANDROID_BT)
    # 1) Signature verification via apksigner + exact cert SHA-256 match
    p = subprocess.run([JAVA, "-jar", str(bt / "lib" / "apksigner.jar"), "verify", "--verbose", "--print-certs", str(APK_PATH)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert p.returncode == 0, f"apksigner verify failed: {p.stdout}\n{p.stderr}"
    out = (p.stdout + "\n" + p.stderr)
    assert "Verified using v1 scheme (JAR signing): true" in out or "Verified using v2 scheme (APK Signature Scheme v2): true" in out, out
    compact = out.lower().replace(":", "").replace(" ", "")
    assert EXPECTED_CERT in compact, f"APK signer cert does not match published v1.6.7 cert!\n{out}"

    # 2) Badging versionCode=45 versionName=1.7.4 package
    b = subprocess.run([str(bt / "aapt2.exe"), "dump", "badging", str(APK_PATH)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert b.returncode == 0, b.stderr[-500:]
    assert "versionCode='45'" in b.stdout and "versionName='1.7.4'" in b.stdout, b.stdout[:600]
    assert "package: name='com.filetransfer.app'" in b.stdout

    # 3) Manifest linked includes NodeService
    x = subprocess.run([str(bt / "aapt2.exe"), "dump", "xmltree", "--file", "AndroidManifest.xml", str(APK_PATH)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert x.returncode == 0 and "NodeService" in x.stdout, "APK binary manifest missing NodeService"

    # 4) Assets web content and DEX classes
    with zipfile.ZipFile(APK_PATH) as z:
        for fn in ("index.html", "app.css", "app.js", "favicon-16.png", "favicon-16@2x.png",
                   "apple-touch-icon.png"):
            entry = f"assets/web/{fn}"
            assert entry in z.namelist(), f"APK missing {entry}"
            assert z.read(entry) == (REPO / "web" / fn).read_bytes(), f"APK {entry} content differs from source web/"
        names = z.namelist()
        launchers = [n for n in names if n.startswith("res/") and "ic_launcher" in n]
        assert any("ic_launcher.png" in n for n in launchers), f"APK 里没有启动图标: {launchers[:6]}"
        assert any("ic_launcher_foreground" in n for n in launchers), "APK 缺自适应前景层"
        assert any(n.endswith(".xml") and "ic_launcher" in n for n in launchers), "APK 缺 ic_launcher.xml"
        html = z.read("assets/web/index.html").decode("utf-8")
        assert 'sizes="16x16" href="/favicon-16.png"' in html, "APK 首页没挂 16px favicon"
        dex = z.read("classes.dex")
        for cls in (b"com/filetransfer/node/PeerNodeEngine", b"com/filetransfer/node/PeerHttpServer",
                    b"com/filetransfer/app/NodeService", b"com/filetransfer/app/AndroidNodeRuntime",
                    b"com/filetransfer/app/PublicStore"):
            assert cls in dex, f"{cls} missing from APK classes.dex"


CASES = {k: v for k, v in globals().items() if k.startswith("T010_")}

if __name__ == "__main__":
    run_cases(CASES)
