#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-009: Real cross-language cluster tests (1 Windows FastAPI node + 2 JVM Java PeerNodeEngine nodes)."""
import hashlib
import json
import secrets
import shutil
import socket
import struct
import sys
import threading
import time
import urllib.parse
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _runner import (
    REPO, JavaNodeProc, NodeProc, WsClient, free_port, http_json, http_req, multipart_body, run_cases,
)
from test_file_transfer import MockPeer

CLUSTER_JAVA = REPO / "tests" / "cluster" / "ClusterNodeMain.java"


def get_lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.255.255", 9))
        return s.getsockname()[0]
    finally:
        s.close()


def make_png(w=32, h=24):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x44\x88\xbb" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def make_java_peer(port=None, group_key=None, name="Java节点", seeds=(), data_dir=None, udp_port=-1):
    opts = ["fastRetry"] + [f"seed={h}:{p}" for (h, p) in seeds]
    j = JavaNodeProc(
        data_dir=data_dir, preferred_port=port, group_key=group_key, node_name=name,
        udp_port=udp_port, main_class="ClusterNodeMain", main_java=CLUSTER_JAVA,
        extra_args=[",".join(opts)] if opts else [""],
    )
    j.start()
    return j


def make_py_node(group_key=None, name="Windows节点", seeds=(), port=None, udp_port=None):
    env = {"LINKDROP_DISABLE_PEER_UDP": "1"}
    if udp_port is not None:
        env["LINKDROP_DISABLE_PEER_UDP"] = "0"
        env["LINKDROP_PEER_UDP_PORT"] = str(udp_port)
    n = NodeProc(port=port, group_key=group_key, node_name=name, extra_env=env)
    cfg = {
        "node_id": n.node_id if getattr(n, "node_id", None) else secrets.token_hex(16),
        "group_key": group_key or n.group_key or secrets.token_hex(24),
        "node_name": name, "lamport": 0, "origin_seq": 0, "tickets": {}, "codes": {},
        "seeds": [f"{h}:{int(p)}" for (h, p) in seeds],
    }
    (n.dir / "peer_config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    if group_key is None:
        n.group_key = cfg["group_key"]
    n.start()
    return n


def send_java_text_http(j, content, sender="ju"):
    body = urllib.parse.urlencode({"sender_id": sender, "device_name": "安卓机", "content": content}).encode("utf-8")
    st, _, res, raw = j.jreq("POST", "/api/text", body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert st == 200 and res and res.get("status") == "ok", f"java text failed {st}: {raw[:200]}"
    return res["message"]


def send_py_text_http(w, content, sender="wu"):
    body = urllib.parse.urlencode({"sender_id": sender, "device_name": "电脑", "content": content}).encode("utf-8")
    st, _, res, raw = w.jreq("POST", "/api/text", body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert st == 200 and res and res.get("status") == "ok", f"win text failed {st}: {raw[:200]}"
    return res["message"]


def hist(node):
    st, _, h, _ = node.jreq("GET", "/api/history")
    assert st == 200 and isinstance(h, list), f"history failed on {node.port}: {st}"
    return h


def id_lamport_seq(node):
    return [(m["id"], int(m.get("lamport") or 0)) for m in hist(node)]


def wait_until(desc, pred, timeout=25, interval=0.25):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            v = pred()
            if v:
                return v
            last = v
        except Exception as e:
            last = repr(e)
        time.sleep(interval)
    raise AssertionError(f"timeout: {desc}; last={last}")


def T009_cluster_1py_2java_all_converge_ids_and_order():
    gk = secrets.token_hex(24)
    # Pre-allocate ports so seeds can reference each other before start
    pw, pj1, pj2 = free_port(), free_port(), free_port()
    nodes = []
    try:
        w = make_py_node(group_key=gk, name="Win甲", seeds=[("127.0.0.1", pj1), ("127.0.0.1", pj2)], port=pw)
        nodes.append(w)
        j1 = make_java_peer(port=pj1, group_key=gk, name="Java乙", seeds=[("127.0.0.1", pw), ("127.0.0.1", pj2)])
        nodes.append(j1)
        j2 = make_java_peer(port=pj2, group_key=gk, name="Java丙", seeds=[("127.0.0.1", pw), ("127.0.0.1", pj1)])
        nodes.append(j2)

        # Verify peer roles & platforms in /api/info
        assert w.jreq("GET", "/api/info")[2]["role"] == "peer" and w.jreq("GET", "/api/info")[2]["platform"] == "windows"
        for j in (j1, j2):
            info = j.jreq("GET", "/api/info")[2]
            assert info["role"] == "peer" and info["platform"] == "android"

        # Concurrent interleaved messages from all 3 nodes (10 each = 30 total)
        errors = []

        def send_w():
            try:
                for i in range(10):
                    send_py_text_http(w, f"W消息{i}", "w")
            except Exception as e:
                errors.append(e)

        def send_j1():
            try:
                for i in range(10):
                    send_java_text_http(j1, f"J1消息{i}", "j1")
            except Exception as e:
                errors.append(e)

        ws2 = j2.ws()
        nodes_ws = [ws2]

        def send_j2():
            try:
                for i in range(10):
                    ws2.send_json({"type": "text", "content": f"J2_WS消息{i}", "sender_id": "j2", "device_name": "Java丙"})
                    time.sleep(0.01)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=fn) for fn in (send_w, send_j1, send_j2)]
        for t in threads: t.start()
        for t in threads: t.join(timeout=30)
        try:
            assert not errors, f"concurrent send errors: {errors}"

            def all_converged():
                sw, s1, s2 = id_lamport_seq(w), id_lamport_seq(j1), id_lamport_seq(j2)
                return len(sw) == len(s1) == len(s2) == 30 and sw == s1 == s2 and sw
            seq = wait_until("1 Windows + 2 Java converge to same 30 messages and identical order", all_converged, timeout=30)
            assert len({x[0] for x in seq}) == 30, "duplicate message ids in converged history"
            for n in nodes:
                ms = hist(n)
                keys = [(int(m["lamport"]), m["id"]) for m in ms]
                assert keys == sorted(keys), "history not sorted by (lamport, id)"
                assert all(m.get("origin_id") for m in ms), "origin_id missing after cross-language merge"
        finally:
            for x in nodes_ws: x.close()
    finally:
        for n in nodes:
            try: n.stop()
            except Exception: pass


def T009_cluster_kill_origin_remaining_py_and_java_keep_sync():
    gk = secrets.token_hex(24)
    pw, pj1, pj2 = free_port(), free_port(), free_port()
    w = j1 = j2 = None
    try:
        w = make_py_node(group_key=gk, name="Win存活", seeds=[("127.0.0.1", pj1), ("127.0.0.1", pj2)], port=pw)
        j1 = make_java_peer(port=pj1, group_key=gk, name="Java将下线", seeds=[("127.0.0.1", pw), ("127.0.0.1", pj2)])
        j2 = make_java_peer(port=pj2, group_key=gk, name="Java存活", seeds=[("127.0.0.1", pw), ("127.0.0.1", pj1)])

        m0 = send_java_text_http(j1, "即将下线节点发的原始消息", "j1")
        wait_until("origin msg on w and j2", lambda: any(x["id"] == m0["id"] for x in hist(w)) and any(x["id"] == m0["id"] for x in hist(j2)), timeout=15)

        # Kill origin Java node completely
        j1.stop(clean=False)

        w_ws = w.ws()
        j2_ws = j2.ws()
        try:
            sent_ids = set()
            for i in range(5):
                mw = send_py_text_http(w, f"无主机-W继续{i}", "w")
                mj = send_java_text_http(j2, f"无主机-J继续{i}", "j2")
                sent_ids.update((mw["id"], mj["id"]))
            # Verify real-time WS delivery between remaining two without origin
            for i in range(5):
                w_ws.recv_until(lambda m: m.get("content") == f"无主机-J继续{i}", timeout=8)
                j2_ws.recv_until(lambda m: m.get("content") == f"无主机-W继续{i}", timeout=8)

            def remain_converged():
                sw, sj = [m["id"] for m in hist(w)], [m["id"] for m in hist(j2)]
                return len(sw) == len(sj) == 11 and sent_ids <= set(sw) and m0["id"] in sw and sw == sj
            wait_until("remaining Windows and Java keep syncing with origin dead", remain_converged, timeout=20)
        finally:
            w_ws.close(); j2_ws.close()
    finally:
        for n in (w, j1, j2):
            if n:
                try: n.stop(clean=True)
                except Exception:
                    try: n.stop()
                    except Exception: pass


def T009_cluster_java_offline_catchup_messages_and_tombstones():
    gk = secrets.token_hex(24)
    pw, pj1, pj2 = free_port(), free_port(), free_port()
    w = j1 = j2 = j2_re = None
    try:
        w = make_py_node(group_key=gk, name="Win在线", seeds=[("127.0.0.1", pj1), ("127.0.0.1", pj2)], port=pw)
        j1 = make_java_peer(port=pj1, group_key=gk, name="Java在线", seeds=[("127.0.0.1", pw), ("127.0.0.1", pj2)])
        j2 = make_java_peer(port=pj2, group_key=gk, name="Java离线再回", seeds=[("127.0.0.1", pw), ("127.0.0.1", pj1)])
        post = send_py_text_http(w, "离线前的基线", "w")
        wait_until("baseline on all", lambda: len(hist(w)) == 1 and len(hist(j1)) == 1 and len(hist(j2)) == 1, timeout=15)

        j2_data = j2.dir
        j2.stop(clean=False)  # Java node j2 goes offline, data retained on disk

        # During offline: W and J1 send 30 messages total, delete 3 (2 via W HTTP, 1 via J1 Java HTTP)
        made = []
        for i in range(30):
            if i % 2 == 0:
                made.append(send_py_text_http(w, f"离线补账W{i:02d}", "w"))
            else:
                made.append(send_java_text_http(j1, f"离线补账J{i:02d}", "j1"))
        deleted = [made[2]["id"], made[11]["id"]]
        assert w.req("DELETE", f"/api/message/{deleted[0]}")[0] == 200
        assert j1.req("DELETE", f"/api/message/{deleted[1]}")[0] == 200
        del3 = made[25]["id"]
        assert w.req("DELETE", f"/api/message/{del3}")[0] == 200
        deleted.append(del3)

        def online_two_synced():
            hw, hj = hist(w), hist(j1)
            return len(hw) == len(hj) == 28 and [m["id"] for m in hw] == [m["id"] for m in hj]
        wait_until("online W and J1 converge to 28 remaining msgs", online_two_synced, timeout=25)

        # Restart j2 on its preserved data directory with original seeds; it auto-reconciles via periodic/sync loop
        j2_re = make_java_peer(port=pj2, group_key=gk, name="Java离线再回",
                               seeds=[("127.0.0.1", pw), ("127.0.0.1", pj1)], data_dir=j2_data)

        def j2_caught_up():
            hj2 = hist(j2_re)
            hw = hist(w)
            return len(hj2) == 28 and [m["id"] for m in hj2] == [m["id"] for m in hw] and all(d not in {m["id"] for m in hj2} for d in deleted)
        wait_until("restarted Java node auto-catches-up 28 msgs and excludes 3 tombstoned", j2_caught_up, timeout=35)
        tombs_j2 = j2_re.jreq("POST", "/api/sync/pull", body={"proto": 1, "ids": [m["id"] for m in hist(w)], "tombs": []})[2]
        # Tombs of deleted ids must be known to j2 (pull from j2 for empty tombs returns tombstones j2 knows)
        j2_tomb_out = j2_re.jreq("POST", "/api/sync/pull", body={"proto": 1, "ids": [m["id"] for m in hist(w)], "tombs": []})[2]
        assert set(j2_tomb_out.get("tombstones", [])) >= set(deleted), f"j2 missing tombstones: {j2_tomb_out.get('tombstones')}"
    finally:
        for n in (w, j1, j2_re):
            if n:
                try: n.stop()
                except Exception: pass
        # Also ensure original j2 dir cleaned if j2_re never created
        if j2 is not None:
            shutil.rmtree(j2.dir, ignore_errors=True)


def T009_cluster_java_sends_text_and_file_py_receives_and_downloads():
    gk = secrets.token_hex(24)
    pw, pj = free_port(), free_port()
    w = j = None
    try:
        w = make_py_node(group_key=gk, name="Win接收", seeds=[("127.0.0.1", pj)], port=pw)
        j = make_java_peer(port=pj, group_key=gk, name="Java发送", seeds=[("127.0.0.1", pw)])
        w_ws = w.ws()
        try:
            mt = send_java_text_http(j, "Java节点发来的实时文字", "juser")
            got_ws = w_ws.recv_until(lambda m: m.get("id") == mt["id"], timeout=12)
            assert got_ws["content"] == "Java节点发来的实时文字"
        finally:
            w_ws.close()

        # Upload real PNG from Java node itself
        png = make_png(32, 24)
        body, ct = multipart_body({"sender_id": "juser", "device_name": "Java手机"}, "file", "Java发送图片.png", png)
        st, _, up, raw = j.jreq("POST", "/api/upload", body=body, headers={"Content-Type": ct})
        assert st == 200 and up.get("status") == "ok", f"java upload failed {st}: {raw[:200]}"
        msg = up["message"]
        sn = msg["saved_name"]

        # Python Windows should receive message and auto-download bytes into ReceivedFiles
        def py_has_file():
            f = w.dir / "ReceivedFiles" / sn
            return f.is_file() and f.read_bytes() == png and w.jreq("GET", "/api/file_states")[2].get(msg["file_id"]) == "local_ready"
        wait_until("Windows auto-downloads file sent by Java", py_has_file, timeout=25)
        wh = hist(w)
        assert any(m["id"] == msg["id"] and m.get("file_id") == msg["file_id"] for m in wh)
        assert w.req("GET", "/files/" + urllib.parse.quote(sn))[2] == png
    finally:
        for n in (w, j):
            if n:
                try: n.stop()
                except Exception: pass


def T009_cluster_py_sends_file_java_downloads_bytes_exact():
    gk = secrets.token_hex(24)
    pw, pj = free_port(), free_port()
    w = j = None
    try:
        w = make_py_node(group_key=gk, name="Win发送", seeds=[("127.0.0.1", pj)], port=pw)
        j = make_java_peer(port=pj, group_key=gk, name="Java接收", seeds=[("127.0.0.1", pw)])

        data = bytes((i * 29 + 3) % 256 for i in range(300000))  # 300KB binary
        body, ct = multipart_body({"sender_id": "winU", "device_name": "Windows电脑"}, "file", "电脑发文件.dat", data)
        st, _, up, raw = w.jreq("POST", "/api/upload", body=body, headers={"Content-Type": ct})
        assert st == 200 and up.get("status") == "ok", f"win upload failed: {raw[:200]}"
        msg = up["message"]
        sn = msg["saved_name"]

        jf = j.dir / "files" / sn
        wait_until("Java node downloads file sent by Windows and saves exact bytes",
                   lambda: jf.is_file() and jf.read_bytes() == data and j.jreq("GET", "/api/file_states")[2].get(msg["file_id"]) == "local_ready",
                   timeout=25)
        assert j.req("GET", "/files/" + urllib.parse.quote(sn))[2] == data
        rec = json.loads((j.dir / "node_files.json").read_text(encoding="utf-8"))
        assert rec[msg["file_id"]]["size"] == len(data) and rec[msg["file_id"]]["state"] == "local_ready"
        # Only one copy of message in Java store
        assert len([m for m in hist(j) if m["id"] == msg["id"]]) == 1
    finally:
        for n in (w, j):
            if n:
                try: n.stop()
                except Exception: pass


def T009_cluster_multi_source_after_origin_leaves():
    gk = secrets.token_hex(24)
    pw, pj1, pj2 = free_port(), free_port(), free_port()
    w = j1 = j2 = j2_re = None
    try:
        w = make_py_node(group_key=gk, name="Win副本持有者", seeds=[("127.0.0.1", pj1), ("127.0.0.1", pj2)], port=pw)
        j1 = make_java_peer(port=pj1, group_key=gk, name="Java源将离线", seeds=[("127.0.0.1", pw), ("127.0.0.1", pj2)])
        j2 = make_java_peer(port=pj2, group_key=gk, name="Java后上线拉文件", seeds=[("127.0.0.1", pw), ("127.0.0.1", pj1)])

        # j2 goes offline BEFORE file is sent (so j2 has neither file message nor file bytes yet)
        j2_data = j2.dir
        j2.stop(clean=False)

        # Origin Java node j1 uploads file; Windows w receives message and downloads into its ReceivedFiles
        data = b"MULTI-SOURCE-REPLICA-CLUSTER" * 15000  # ~450KB
        body, ct = multipart_body({"sender_id": "j1", "device_name": "源手机"}, "file", "离线源共享文件.bin", data)
        st, _, up, raw = j1.jreq("POST", "/api/upload", body=body, headers={"Content-Type": ct})
        assert st == 200 and up.get("status") == "ok"
        msg = up["message"]
        sn = msg["saved_name"]

        w_file = w.dir / "ReceivedFiles" / sn
        wait_until("holder Windows downloads and holds replica before origin leaves",
                   lambda: w_file.is_file() and w_file.read_bytes() == data, timeout=20)
        assert w.jreq("GET", "/api/file_states")[2].get(msg["file_id"]) == "local_ready"

        # Now origin j1 goes offline permanently; its port is dead
        j1.stop(clean=False)

        # Bring j2 back online: it pulls file message from W; origin_id points to DEAD j1, so j2 must pull bytes from W!
        j2_re = make_java_peer(port=pj2, group_key=gk, name="Java后上线拉文件",
                               seeds=[("127.0.0.1", pw), ("127.0.0.1", pj1)], data_dir=j2_data)
        jf = j2_re.dir / "files" / sn
        wait_until("j2 learns msg from W and downloads bytes from W after origin offline (multi-source)",
                   lambda: jf.is_file() and jf.read_bytes() == data and j2_re.jreq("GET", "/api/file_states")[2].get(msg["file_id"]) == "local_ready",
                   timeout=35)
        # Verify message's origin_id still j1 (didn't change provenance even though bytes came from replica W)
        origin_j1_id = json.loads((Path(j1.dir) / "node_config.json").read_text(encoding="utf-8")).get("node_id") if Path(j1.dir).exists() else None
        m_on_j2 = [m for m in hist(j2_re) if m["id"] == msg["id"]][0]
        assert m_on_j2.get("origin_id"), "origin_id lost"
        assert m_on_j2["origin_id"] != w.jreq("GET", "/api/info")[2]["node_id"], "origin_id should remain original j1, not replica W"
    finally:
        for n in (w, j1, j2_re):
            if n:
                try: n.stop()
                except Exception: pass
        if j2 is not None:
            shutil.rmtree(j2.dir, ignore_errors=True)


def T009_cluster_cross_key_isolation_and_nonloopback_401():
    gk_py = secrets.token_hex(24)
    gk_java = secrets.token_hex(24)
    lan = get_lan_ip()
    src = (lan, 0)
    w = j = None
    try:
        w = make_py_node(group_key=gk_py, name="Win圈甲")
        j = make_java_peer(group_key=gk_java, name="Java圈乙")

        # Cross-key non-loopback push/pull/file attempts rejected with 401 and nothing merged
        m = {"id": "cross-key-evil", "type": "text", "content": "圈外消息", "sender_id": "x", "lamport": 1}
        for target_port in (w.port, j.port):
            st1, _, r1, _ = http_json("POST", lan, target_port, "/api/sync/push", {"proto": 1, "msgs": [m]},
                                      headers={"X-Group-Key": ("A" * 48) if target_port == j.port else ("B" * 48)}, source_address=src)
            assert st1 == 401 and r1.get("code") in ("UNAUTHORIZED", "PAIR_REQUIRED"), f"cross key push got {st1} {r1}"
            st2, _, r2, _ = http_json("POST", lan, target_port, "/api/sync/pull", {"proto": 1, "ids": [], "tombs": []},
                                      headers={"X-Group-Key": "wrong"}, source_address=src)
            assert st2 == 401, f"cross key pull got {st2}"
            st3, _, _, _ = http_json("GET", lan, target_port, "/api/history", source_address=src)
            assert st3 == 401, f"cross key history got {st3}"

        time.sleep(1)
        assert all(x["id"] != "cross-key-evil" for x in hist(w)), "cross-key message entered Windows history!"
        assert all(x["id"] != "cross-key-evil" for x in hist(j)), "cross-key message entered Java history!"

        # UDP cross-key beacon isolation (different group_key proof rejected)
        assert not __import__("peer_sync").parse_beacon(__import__("peer_sync").build_beacon("other", 1234, "windows", gk_py), gk_java)
    finally:
        for n in (w, j):
            if n:
                try: n.stop()
                except Exception: pass


def T009_cluster_star_lww_and_background_converge():
    gk = secrets.token_hex(24)
    pw, pj = free_port(), free_port()
    w = j = None
    try:
        w = make_py_node(group_key=gk, name="Win星标背景", seeds=[("127.0.0.1", pj)], port=pw)
        j = make_java_peer(port=pj, group_key=gk, name="Java星标背景", seeds=[("127.0.0.1", pw)])

        m = send_py_text_http(w, "星标LWW跨语言消息", "w")
        wait_until("msg on Java", lambda: any(x["id"] == m["id"] for x in hist(j)), timeout=15)

        # 1) Windows stars -> Java sees starred=True
        st, _, sr, _ = w.jreq("POST", f"/api/star/{m['id']}")
        assert st == 200 and sr["starred"] is True
        def j_star_true():
            mj = [x for x in hist(j) if x["id"] == m["id"]][0]
            return bool(mj.get("starred")) and int(mj.get("star_ts") or 0) == int(sr["star_ts"])
        wait_until("Java receives Windows star=True with same star_ts", j_star_true, timeout=15)

        # 2) Java toggles star off (newer star_ts) -> Windows converges to starred=False
        stj, _, srj, _ = j.jreq("POST", f"/api/star/{m['id']}")
        assert stj == 200 and srj.get("starred") is False, f"java star toggle failed: {srj}"
        def w_star_false():
            mw = [x for x in hist(w) if x["id"] == m["id"]][0]
            return (not bool(mw.get("starred"))) and int(mw.get("star_ts") or 0) == int(srj["star_ts"])
        wait_until("Windows receives Java LWW star=False with newer star_ts", w_star_false, timeout=15)

        # 3) Background Win -> Java
        jpg1 = b"\xff\xd8\xff\xe0" + b"WIN-BG-JPEG-BYTES" * 150 + b"\xff\xd9"
        b1, c1 = multipart_body({"sender_id": "w"}, "file", "bg1.jpg", jpg1, content_type="image/jpeg")
        st_bg1, _, rbg1, _ = w.jreq("POST", "/api/background", body=b1, headers={"Content-Type": c1})
        assert st_bg1 == 200 and rbg1.get("bg_v")

        def j_bg_matches():
            stb, hdb, bb = j.req("GET", "/api/background")
            return stb == 200 and bb == jpg1 and hdb.get("x-bg-version") == rbg1["bg_v"]
        wait_until("Java pulls Windows chat background automatically", j_bg_matches, timeout=20)

        # 4) Background Java -> Win
        jpg2 = b"\xff\xd8\xff\xe0" + b"JAVA-NEW-BG-PIXELS" * 180 + b"\xff\xd9"
        b2, c2 = multipart_body({"sender_id": "j"}, "file", "bg2.jpg", jpg2, content_type="image/jpeg")
        st_bg2, _, rbg2, _ = j.jreq("POST", "/api/background", body=b2, headers={"Content-Type": c2})
        assert st_bg2 == 200 and rbg2.get("bg_v")
        jbg_ver = j.jreq("GET", "/api/background")[1].get("x-bg-version") or rbg2.get("bg_v")

        def w_bg_matches():
            stb, hdb, bb = w.req("GET", "/api/background")
            return stb == 200 and bb == jpg2
        wait_until("Windows pulls Java chat background automatically", w_bg_matches, timeout=20)
    finally:
        for n in (w, j):
            if n:
                try: n.stop()
                except Exception: pass


CASES = {k: v for k, v in globals().items() if k.startswith("T009_")}

if __name__ == "__main__":
    run_cases(CASES)
