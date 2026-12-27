#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-004: Pure Java HTTP + WebSocket server and node engine integration tests on real sockets."""
import hashlib
import hmac
import json
import os
import socket
import struct
import sys
import tempfile
import time
import urllib.parse
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import (
    REPO, ANDROID_JAR, JavaNodeProc, WsClient, compile_java,
    http_json, http_req, multipart_body, run_cases, ZXING_JAR,
)


def make_png(w=64, h=48):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x22\x88\xcc" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


def get_lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.255.255", 9))
        ip = s.getsockname()[0]
        return ip
    finally:
        s.close()


def T004_java_server_binds_and_serves_index_and_static():
    with JavaNodeProc(node_name="Java自托管") as n:
        st, hd, body = n.req("GET", "/")
        assert st == 200 and "text/html" in hd.get("content-type", "")
        txt = body.decode("utf-8")
        assert 'id="chatBox"' in txt and "/static/app.js" in txt and "/static/app.css" in txt
        st1, hd1, b1 = n.req("GET", "/static/app.css")
        st2, hd2, b2 = n.req("GET", "/static/app.js")
        assert st1 == 200 and "text/css" in hd1.get("content-type", "") and b"--self" in b1
        assert st2 == 200 and "javascript" in hd2.get("content-type", "") and b"function connectWS()" in b2
        for bad in ("/static/missing.js", "/static/..%2fapp.py", "/static/sub/x.css"):
            assert n.req("GET", bad)[0] == 404, f"{bad} should be 404"


def T004_java_api_info_peer_platform_android():
    with JavaNodeProc(node_name="平板Java") as n:
        st, _, info, _ = n.jreq("GET", "/api/info")
        assert st == 200 and info["role"] == "peer" and info["platform"] == "android"
        assert info["node_id"] == n.node_id and info["node_name"] == "平板Java"
        assert info["port"] == n.port and info["proto"] == 1 and info["service"] == "file-transfer-assistant"
        # Android page assets and the local Java node ship in the same APK; a version mismatch
        # makes the web page reload in a loop. Keep /api/info in sync with PAGE_VERSION.
        import re as _re
        js = (REPO / "web" / "app.js").read_text(encoding="utf-8")
        page_ver = _re.search(r"const PAGE_VERSION = '([^']+)'", js).group(1)
        py = (REPO / "app.py").read_text(encoding="utf-8")
        app_ver = _re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', py, _re.M).group(1)
        assert info["version"] == page_ver == app_ver, (info["version"], page_ver, app_ver)
        _verify_udp_beacon_security()


def T004_java_ws_text_save_and_broadcast():
    with JavaNodeProc() as n:
        ws1 = n.ws()
        ws2 = n.ws()
        try:
            ws1.send_json({"type": "register", "device_id": "senderA", "device_name": "手机A", "device_type": "phone"})
            ws1.recv_until(lambda m: m.get("type") == "online_devices", timeout=8)
            ws1.send_json({"type": "text", "content": "Java节点实时同步测试", "sender_id": "senderA", "device_name": "手机A"})
            m1 = ws1.recv_until(lambda m: m.get("type") == "text" and m.get("content") == "Java节点实时同步测试", timeout=8)
            m2 = ws2.recv_until(lambda m: m.get("type") == "text" and m.get("id") == m1["id"], timeout=8)
            assert m1["origin_id"] == n.node_id and m1.get("lamport", 0) >= 1
            assert m2["id"] == m1["id"]
            hist = n.jreq("GET", "/api/history")[2]
            assert len(hist) == 1 and hist[0]["id"] == m1["id"] and hist[0]["lamport"] == m1["lamport"]
            disk = json.loads((n.dir / "history.json").read_text(encoding="utf-8"))
            assert len(disk) == 1 and disk[0]["id"] == m1["id"]
        finally:
            ws1.close()
            ws2.close()


def T004_java_upload_multipart_and_serve_file():
    with JavaNodeProc() as n:
        png = make_png(64, 48)
        body, ctype = multipart_body({"sender_id": "u1", "device_name": "安卓机", "client_id": "cid-1"}, "file", "测试图片.png", png)
        st, _, res, raw = n.jreq("POST", "/api/upload", body=body, headers={"Content-Type": ctype})
        assert st == 200 and res.get("status") == "ok", f"upload failed {st}: {raw[:300]}"
        msg = res["message"]
        assert msg["type"] == "image" and msg["nw"] == 64 and msg["nh"] == 48, f"dims/type wrong: {msg}"
        assert msg["filename"] == "测试图片.png", f"filename encoding wrong: {msg['filename']}"
        assert msg["file_id"] and msg["origin_id"] == n.node_id and msg["lamport"] >= 1
        sn = msg["saved_name"]
        st2, hd2, got = n.req("GET", "/files/" + urllib.parse.quote(sn))
        assert st2 == 200 and got == png and "image/png" in hd2.get("content-type", "")
        # Same filename twice -> distinct saved_name, first file not overwritten
        body2, ctype2 = multipart_body({"sender_id": "u1"}, "file", "测试图片.png", png + b"more")
        st3, _, res3, _ = n.jreq("POST", "/api/upload", body=body2, headers={"Content-Type": ctype2})
        assert st3 == 200 and res3["message"]["saved_name"] != sn
        assert n.req("GET", "/files/" + urllib.parse.quote(sn))[2] == png
        # Filename traversal sanitized
        body3, ctype3 = multipart_body({"sender_id": "u1"}, "file", "../../evil.bin", b"xyz")
        st4, _, res4, _ = n.jreq("POST", "/api/upload", body=body3, headers={"Content-Type": ctype3})
        assert st4 == 200 and "/" not in res4["message"]["saved_name"] and "\\" not in res4["message"]["saved_name"]
        assert n.req("GET", "/files/..%2f..%2fevil.bin")[0] == 404


def T004_java_sync_push_pull_and_dedup():
    with JavaNodeProc(group_key="c" * 48, node_name="Java一号") as j1, \
         JavaNodeProc(group_key="c" * 48, node_name="Java二号") as j2:
        # 1) Direct push idempotence on j1
        msgs = [
            {"id": "m0001", "type": "text", "content": "同步一", "sender_id": "s", "lamport": 1},
            {"id": "m0002", "type": "text", "content": "同步二", "sender_id": "s", "lamport": 2},
        ]
        r1 = j1.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": msgs, "tombstones": [], "stars": []})
        r2 = j1.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": msgs, "tombstones": [], "stars": []})
        assert r1[0] == 200 and r1[2]["added"] == 2 and r2[2]["added"] == 0
        assert len(j1.jreq("GET", "/api/history")[2]) == 2

        # 2) Pull diff and pagination limit 500
        p1 = j1.jreq("POST", "/api/sync/pull", body={"proto": 1, "ids": ["m0001"], "tombs": []})[2]
        assert [m["id"] for m in p1["msgs"]] == ["m0002"] and p1["has_more"] is False
        many = [{"id": f"batch{i:04d}", "type": "text", "content": f"c{i}", "lamport": 100 + i} for i in range(510)]
        rp = j1.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": many})
        assert rp[0] == 200 and rp[2]["added"] == 510
        pbig = j1.jreq("POST", "/api/sync/pull", body={"proto": 1, "ids": [], "tombs": []})[2]
        assert len(pbig["msgs"]) == 500 and pbig["has_more"] is True, f"expected 500 cap, got {len(pbig['msgs'])}"

        # 3) Invalid msg / bad proto rejected with 400 and nothing persisted
        before = len(j1.jreq("GET", "/api/history")[2])
        bad = j1.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": [{"type": "text", "content": "no id"}]})
        assert bad[0] == 400 and bad[2].get("code") == "INVALID_MESSAGE"
        badp = j1.jreq("POST", "/api/sync/push", body={"proto": 2, "msgs": []})
        assert badp[0] == 400 and badp[2].get("code") == "INVALID_MESSAGE"
        assert len(j1.jreq("GET", "/api/history")[2]) == before

        # 4) Real Java -> Java sync: J1 has unique local message, learns J2 via pull(from=J2) and pushes to J2,
        #    then J1 sends via WS and J2 receives in real time without any further Python action.
        m_local = j1.jreq("POST", "/api/text", body=urllib.parse.urlencode({"sender_id": "u1", "content": "J1离线前本地消息"}).encode(),
                          headers={"Content-Type": "application/x-www-form-urlencoded"})[2]["message"]
        # J1 pulls from J2 (registers J2 as peer from `from` and reverse-pushes J1's msgs to J2)
        j1.jreq("POST", "/api/sync/pull", body={"proto": 1, "ids": [], "tombs": [],
                                              "from": {"id": j2.node_id, "name": "Java二号", "port": j2.port, "platform": "android"}})
        deadline = time.time() + 10
        while time.time() < deadline:
            ids2 = [m["id"] for m in j2.jreq("GET", "/api/history")[2]]
            if m_local["id"] in ids2:
                break
            time.sleep(0.2)
        ids2 = [m["id"] for m in j2.jreq("GET", "/api/history")[2]]
        assert m_local["id"] in ids2, "J1 -> J2 initial push did not deliver local message"

        j1_ws = j1.ws()
        j2_ws = j2.ws()
        try:
            j1_ws.send_json({"type": "text", "content": "J1实时发给J2的消息", "sender_id": "u1"})
            got = j2_ws.recv_until(lambda m: m.get("type") == "text" and m.get("content") == "J1实时发给J2的消息", timeout=10)
            assert got["origin_id"] == j1.node_id, "message pushed should retain origin nodeId"
            hist2 = j2.jreq("GET", "/api/history")[2]
            assert len([m for m in hist2 if m["content"] == "J1实时发给J2的消息"]) == 1
        finally:
            j1_ws.close()
            j2_ws.close()


def T004_java_pair_ticket_and_code_flow():
    with JavaNodeProc() as n:
        # Get invite ticket & code from local status endpoint
        st, _, status, _ = n.jreq("GET", "/api/node/status")
        assert st == 200 and status["pair_code"].isdigit() and len(status["pair_code"]) == 6
        inv = status["invite"]
        assert inv["gk"] == n.group_key and inv["port"] == n.port
        # QR SVG generation via zxing works
        stq, hdq, svg = n.req("GET", "/api/qrcode")
        assert stq == 200 and b"<svg" in svg and "svg" in hdq.get("content-type", "")

        # Pair by ticket
        stp, hdp, pres, _ = n.jreq("POST", "/api/pair", body={"ticket": inv["ticket"]})
        assert stp == 200 and pres["ok"] is True and pres["group_key"] == n.group_key
        assert "ld_gk=" in hdp.get("set-cookie", "") and "HttpOnly" in hdp.get("set-cookie", "")

        # Pair by 6-digit code
        stc, _, cres, _ = n.jreq("POST", "/api/pair", body={"code": status["pair_code"]})
        assert stc == 200 and cres["group_key"] == n.group_key

        # Invalid ticket -> 401 INVALID_TICKET; bad code -> 401 PAIR_INVALID
        st_bad, _, bad_res, _ = n.jreq("POST", "/api/pair", body={"ticket": "0" * 32})
        assert st_bad == 401 and bad_res["code"] == "INVALID_TICKET"
        wrong_code = "999999" if status["pair_code"] != "999999" else "888888"
        st_wc, _, wc_res, _ = n.jreq("POST", "/api/pair", body={"code": wrong_code})
        assert st_wc == 401 and wc_res["code"] == "PAIR_INVALID"


def T004_java_non_loopback_401_without_key_and_200_with_key():
    lan_ip = get_lan_ip()
    assert not lan_ip.startswith("127."), f"expected non-loopback LAN IP, got {lan_ip}"
    with JavaNodeProc() as n:
        png = make_png(8, 8)
        b, ct = multipart_body({"sender_id": "u"}, "file", "sec.png", png)
        saved = urllib.parse.quote(n.jreq("POST", "/api/upload", body=b, headers={"Content-Type": ct})[2]["message"]["saved_name"])
        src = (lan_ip, 0)

        def rq(method, path, body=None, headers=None):
            return http_json(method, lan_ip, n.port, path, body, headers, timeout=10, source_address=src)

        for method, path, body in [
            ("GET", "/api/history", None),
            ("GET", "/files/" + saved, None),
            ("POST", "/api/sync/pull", {"proto": 1, "ids": [], "tombs": []}),
            ("POST", "/api/sync/push", {"proto": 1, "msgs": []}),
            ("POST", "/api/text", {"sender_id": "x", "content": "hack"}),
            ("POST", "/api/upload", None),
        ]:
            st, _, obj, _ = rq(method, path, body)
            assert st == 401, f"non-loopback {method} {path} expected 401, got {st}: {obj}"
            assert obj and obj.get("code") in ("UNAUTHORIZED", "PAIR_REQUIRED", "PAIR_INVALID", "INVALID_TICKET"), f"bad code: {obj}"

        # Spoofed X-Forwarded-For must not bypass
        st_xff, _, _, _ = rq("GET", "/api/history", headers={"X-Forwarded-For": "127.0.0.1"})
        assert st_xff == 401, "X-Forwarded-For spoof bypassed auth!"

        # Wrong key rejected
        assert rq("GET", "/api/history", headers={"X-Group-Key": "wrong-key"})[0] == 401
        # Correct key via header or cookie succeeds
        st_ok, _, hist, _ = rq("GET", "/api/history", headers={"X-Group-Key": n.group_key})
        assert st_ok == 200 and isinstance(hist, list)
        assert rq("GET", "/api/history", headers={"Cookie": f"ld_gk={n.group_key}"})[0] == 200
        # /api/info unauthorized -> PAIR_REQUIRED
        st_info, _, info_err, _ = rq("GET", "/api/info")
        assert st_info == 401 and info_err["code"] == "PAIR_REQUIRED"
        # Static shell and / exempt so pairing UI loads
        assert rq("GET", "/")[0] == 200 and rq("GET", "/static/app.js")[0] == 200

        # WebSocket from non-loopback without key -> handshake 401; with X-Group-Key -> 101
        try:
            badws = WsClient().connect(lan_ip, n.port, "/ws", source_ip=lan_ip)
            badws.close()
            raise AssertionError("non-loopback WS without key was accepted!")
        except RuntimeError as e:
            assert "401" in str(e), f"expected 401 handshake failure, got {e}"
        okws = WsClient().connect(lan_ip, n.port, "/ws", headers={"X-Group-Key": n.group_key}, source_ip=lan_ip)
        okws.close()


def T004_java_range_206_and_416():
    with JavaNodeProc() as n:
        data = bytes(i % 251 for i in range(20000))
        b, ct = multipart_body({"sender_id": "u"}, "file", "range_test.bin", data)
        saved = n.jreq("POST", "/api/upload", body=b, headers={"Content-Type": ct})[2]["message"]["saved_name"]

        st, hd, body = n.req("GET", "/files/" + urllib.parse.quote(saved), headers={"Range": "bytes=5000-5999"})
        assert st == 206 and body == data[5000:6000], f"range slice mismatch: st={st} len={len(body)}"
        assert hd.get("content-range") == "bytes 5000-5999/20000" and "bytes" in hd.get("accept-ranges", "")

        st2, hd2, body2 = n.req("GET", "/files/" + urllib.parse.quote(saved), headers={"Range": "bytes=19900-"})
        assert st2 == 206 and body2 == data[19900:] and len(body2) == 100

        for bad in ("bytes=999999-", "bytes=100-50", "bytes=abc-"):
            st3, hd3, body3 = n.req("GET", "/files/" + urllib.parse.quote(saved), headers={"Range": bad})
            assert st3 == 416, f"expected 416 for {bad}, got {st3}"
            assert "bytes */20000" in hd3.get("content-range", "")
            assert json.loads(body3.decode("utf-8"))["code"] == "RANGE_NOT_SATISFIABLE"


def _verify_udp_beacon_security():
    udp_port = 0
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    udp_port = s.getsockname()[1]
    s.close()
    gk = "d" * 48
    with JavaNodeProc(group_key=gk, udp_port=udp_port) as n:
        # Listen for Java node's outbound UDP beacon and verify group_key never appears in it
        lsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            lsock.bind(("0.0.0.0", udp_port))
        except OSError:
            lsock.bind(("127.0.0.1", udp_port))
        lsock.settimeout(8)
        found_java_beacon = None
        try:
            # Java beacon is sent to 255.255.255.255 / 127.255.255.255 / 127.0.0.1
            deadline = time.time() + 8
            while time.time() < deadline:
                try:
                    pkt, _ = lsock.recvfrom(2048)
                except socket.timeout:
                    break
                if pkt.startswith(b"LDPEER1|"):
                    found_java_beacon = pkt.decode("utf-8", "replace")
                    break
        finally:
            lsock.close()
        assert found_java_beacon is not None, "Java node did not emit UDP discovery beacon"
        assert gk not in found_java_beacon, "group_key leaked inside UDP beacon!"

        # Send beacon with WRONG proof -> ignored
        wrong_beacon = f"LDPEER1|peerWrongId|18888|android|deadbeefdeadbeef"
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u.sendto(wrong_beacon.encode("utf-8"), ("127.0.0.1", udp_port))
        time.sleep(0.4)
        u.close()
        stt = n.jreq("GET", "/api/node/status")[2]
        peer_ids = [p.get("id") for p in stt.get("peers", [])]
        assert "peerWrongId" not in peer_ids, "beacon with invalid HMAC proof was accepted!"

        # Send beacon with VALID HMAC proof -> accepted as peer (without leaking key)
        bucket = int(time.time() * 1000 // 30000)
        proof = hmac.new(gk.encode("utf-8"), f"ld-beacon-v1:{bucket}".encode("utf-8"), hashlib.sha256).hexdigest()[:16]
        good_beacon = f"LDPEER1|peerGoodId|18889|android|{proof}"
        u2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u2.sendto(good_beacon.encode("utf-8"), ("127.0.0.1", udp_port))
        time.sleep(0.6)
        u2.close()
        stt2 = n.jreq("GET", "/api/node/status")[2]
        peer_ids2 = [p.get("id") for p in stt2.get("peers", [])]
        assert "peerGoodId" in peer_ids2, f"valid HMAC beacon not recognized as peer: {peer_ids2}"


def T004_java_android_bootclasspath_compile_clean():
    tmp = Path(tempfile.mkdtemp(prefix="ld_t004_android_cp_"))
    try:
        src_dir = REPO / "android" / "src" / "com" / "filetransfer" / "node"
        sources = sorted(src_dir.glob("*.java"))
        rc, out = compile_java(sources, tmp, bootclasspath=ANDROID_JAR, classpath=ZXING_JAR, source_level="8")
        assert rc == 0, f"node HTTP/WS/server code must compile against android.jar with zxing:\n{out}"
        for s in sources:
            txt = s.read_text(encoding="utf-8")
            assert "import android." not in txt and "import androidx." not in txt, f"{s.name} imports android.*"
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


CASES = {k: v for k, v in globals().items() if k.startswith("T004_")}

if __name__ == "__main__":
    run_cases(CASES)
