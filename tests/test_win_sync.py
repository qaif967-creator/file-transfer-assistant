#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-005: Windows real-time sync engine, UDP HMAC discovery, pairing auth and background sharing tests."""
import json
import os
import secrets
import socket
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import peer_sync
from _runner import NodeProc, http_json, http_req, multipart_body, run_cases


def get_lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.255.255", 9))
        return s.getsockname()[0]
    finally:
        s.close()


def wait_until(desc, pred, timeout=15, interval=0.2):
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
    raise AssertionError(f"timeout waiting for: {desc}; last={last}")


def post_text(node, content, sender="u"):
    body = urllib.parse.urlencode({"sender_id": sender, "device_name": "测试设备", "content": content}).encode("utf-8")
    st, _, res, raw = node.jreq("POST", "/api/text", body=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert st == 200 and res and res.get("status") == "ok", f"post text failed on {node.port}: {st} {raw[:200]}"
    return res["message"]


def link_nodes(nodes):
    """Join all nodes into first node's circle using real local /api/pair action=join."""
    inv = dict(nodes[0].jreq("GET", "/api/node/status")[2]["invite"])
    inv["ip"] = "127.0.0.1"
    for n in nodes[1:]:
        st, _, res, raw = n.jreq("POST", "/api/pair", body={"action": "join", "invite": inv})
        assert st == 200 and res.get("ok"), f"join failed on {n.port}: {st} {raw}"
        assert res["group_key"] == inv["gk"]
    for n in nodes:
        n.jreq("POST", "/api/sync/reconcile")


def hist(node):
    st, _, h, _ = node.jreq("GET", "/api/history")
    assert st == 200
    return h


def T005_three_node_push_pull_converge():
    with NodeProc(group_key=secrets.token_hex(24), node_name="A") as a, \
         NodeProc(node_name="B") as b, NodeProc(node_name="C") as c:
        link_nodes([a, b, c])
        wsa, wsb, wsc = a.ws(), b.ws(), c.ws()
        try:
            ma = post_text(a, "来自A的实时消息", "uA")
            mb = post_text(b, "来自B的实时消息", "uB")
            mc = post_text(c, "来自C的实时消息", "uC")
            # Real-time local WS push to peers' browsers (no polling needed)
            for w in (wsb, wsc):
                w.recv_until(lambda m: m.get("id") == ma["id"], timeout=10)
            for w in (wsa, wsc):
                w.recv_until(lambda m: m.get("id") == mb["id"], timeout=10)

            expected = None
            def converged():
                nonlocal expected
                ha, hb, hc = hist(a), hist(b), hist(c)
                if not (len(ha) == len(hb) == len(hc) == 3):
                    return False
                ia = [(m["id"], m["lamport"]) for m in ha]
                ib = [(m["id"], m["lamport"]) for m in hb]
                ic = [(m["id"], m["lamport"]) for m in hc]
                if ia != ib or ib != ic:
                    return False
                # Verify (lamport, id) ordering invariant
                lkeys = [(int(m["lamport"]), m["id"]) for m in ha]
                if lkeys != sorted(lkeys):
                    return False
                expected = [m["id"] for m in ha]
                return expected
            ids = wait_until("3 nodes converge to 3 msgs in identical order", converged, timeout=15)
            assert set(ids) == {ma["id"], mb["id"], mc["id"]}
        finally:
            wsa.close(); wsb.close(); wsc.close()


def T005_node_down_remaining_two_keep_syncing():
    a = NodeProc(group_key=secrets.token_hex(24), node_name="A")
    b = NodeProc(node_name="B")
    c = NodeProc(node_name="C")
    try:
        a.start(); b.start(); c.start()
        link_nodes([a, b, c])
        post_text(a, "关机前的消息", "uA")
        wait_until("pre-shutdown msg on B and C", lambda: any(m["content"] == "关机前的消息" for m in hist(b)) and any(m["content"] == "关机前的消息" for m in hist(c)), timeout=15)

        a.stop(clean=False)  # Kill node A completely; remaining B and C must keep working
        t0 = time.monotonic()
        sent = [post_text(b, f"B继续发{i}", "uB") for i in range(3)] + [post_text(c, f"C继续发{i}", "uC") for i in range(3)]
        send_elapsed = time.monotonic() - t0
        assert send_elapsed < 10, f"sending with offline node blocked too long: {send_elapsed:.2f}s"

        def bc_synced():
            hb, hc = hist(b), hist(c)
            ids_b = {m["id"] for m in hb}
            ids_c = {m["id"] for m in hc}
            need = {m["id"] for m in sent} | ids_b
            return len(hb) == len(hc) == 7 and need <= ids_b and ids_b == ids_c
        wait_until("B and C continue syncing 5+ messages after A dies", bc_synced, timeout=20)
    finally:
        for n in (a, b, c):
            n.stop()


def T005_offline_30_msgs_2_deleted_catchup_exact():
    gk = secrets.token_hex(24)
    a = NodeProc(group_key=gk, node_name="A", extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"})
    b = NodeProc(extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"})
    c = NodeProc(extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"})
    cdir, cport = None, None
    try:
        a.start(); b.start(); c.start()
        link_nodes([a, b, c])
        post_text(a, "基线消息", "uA")
        wait_until("baseline on all 3", lambda: len(hist(a)) == 1 and len(hist(b)) == 1 and len(hist(c)) == 1, timeout=15)

        cdir, cport = c.dir, c.port
        c.stop(clean=False)  # C offline; keep data on disk

        created = []
        for i in range(30):
            target = a if i % 2 == 0 else b
            created.append(post_text(target, f"离线期间消息{i:02d}", "uOff"))
        to_delete = [created[3]["id"], created[17]["id"]]
        for mid in to_delete:
            assert a.req("DELETE", f"/api/message/{mid}")[0] == 200

        def ab_converged():
            ha, hb = hist(a), hist(b)
            return len(ha) == len(hb) == 29 and {m["id"] for m in ha} == {m["id"] for m in hb} and all(x not in {m["id"] for m in ha} for x in to_delete)
        wait_until("A and B converge to 29 msgs (1 baseline + 30 - 2 deleted)", ab_converged, timeout=20)
        ha_before = hist(a)

        # Restart C with its preserved data dir
        c2 = NodeProc(data_dir=cdir, port=cport, extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"})
        try:
            c2.start()
            c2.jreq("POST", "/api/sync/reconcile")

            def c_caught_up():
                hc = hist(c2)
                return len(hc) == 29 and [m["id"] for m in hc] == [m["id"] for m in ha_before]
            wait_until("restarted C pulls exact 29 messages (not deleted ones)", c_caught_up, timeout=25)
            hc = hist(c2)
            assert all(x not in {m["id"] for m in hc} for x in to_delete)
            ctombs = json.loads((cdir / "tombstones.json").read_text(encoding="utf-8"))
            assert all(x in ctombs for x in to_delete), "C did not record tombstones from pull"
            assert [m["id"] for m in hc] == [m["id"] for m in hist(b)]
        finally:
            c2.stop()
    finally:
        for n in (a, b):
            n.stop()
        if cdir:
            import shutil
            shutil.rmtree(cdir, ignore_errors=True)


def T005_duplicate_and_ring_push_no_loop_no_dup():
    with NodeProc(group_key="e" * 48) as a, NodeProc(group_key="e" * 48) as b, NodeProc(group_key="e" * 48) as c:
        link_nodes([a, b, c])
        m = {"id": "ring-msg-001", "type": "text", "content": "环形去重测试", "sender_id": "s", "origin_id": a.jreq("GET", "/api/info")[2]["node_id"], "lamport": 10}
        # Push same message 3 times directly + via peers (ring A->B->C->A)
        for _ in range(3):
            assert a.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": [m], "from": {"id": "other", "port": b.port, "platform": "windows"}})[0] == 200
        b.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": [m], "from": {"id": "fromB", "port": b.port}})
        c.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": [m], "from": {"id": "fromC", "port": c.port}})
        time.sleep(2)
        for n in (a, b, c):
            ms = [x for x in hist(n) if x["id"] == "ring-msg-001"]
            assert len(ms) == 1, f"duplicate id on node {n.port}: {len(ms)}"

        # Tombstone late resurrection prevention across network
        assert a.req("DELETE", "/api/message/ring-msg-001")[0] == 200
        time.sleep(1.5)
        # Late old message pushed directly after tombstone
        for n in (a, b, c):
            n.jreq("POST", "/api/sync/push", body={"proto": 1, "msgs": [m]})
        time.sleep(2)
        for n in (a, b, c):
            assert all(x["id"] != "ring-msg-001" for x in hist(n)), f"deleted message resurrected on {n.port}"


def T005_pair_by_ticket_and_6digit_code_and_cookie():
    with NodeProc(node_name="配对目标") as a:
        inv = a.jreq("GET", "/api/node/status")[2]["invite"]
        lan = get_lan_ip()
        src = (lan, 0)

        # Ticket pairing from non-loopback
        st, hd, obj, _ = http_json("POST", lan, a.port, "/api/pair", {"ticket": inv["ticket"]}, source_address=src)
        assert st == 200 and obj["ok"] is True and obj["group_key"] == inv["gk"]
        sc = hd.get("set-cookie", "")
        assert f"ld_gk={inv['gk']}" in sc and "HttpOnly" in sc

        # Use cookie from pairing to access /api/history from non-loopback -> 200 (AC-17)
        sth, _, h, _ = http_json("GET", lan, a.port, "/api/history", headers={"Cookie": f"ld_gk={obj['group_key']}"}, source_address=src)
        assert sth == 200 and isinstance(h, list)

        # 6-digit code pairing
        code = a.jreq("GET", "/api/node/status")[2]["pair_code"]
        stc, _, objc, _ = http_json("POST", lan, a.port, "/api/pair", {"code": code}, source_address=src)
        assert stc == 200 and objc["group_key"] == inv["gk"]


def T005_non_loopback_unauthorized_401_all_endpoints():
    from _runner import WsClient
    with NodeProc() as a:
        lan = get_lan_ip()
        src = (lan, 0)
        # Seed a file to test /files auth
        b, ct = multipart_body({"sender_id": "u"}, "file", "s.txt", b"secret")
        saved = a.jreq("POST", "/api/upload", body=b, headers={"Content-Type": ct})[2]["message"]["saved_name"]

        cases = [
            ("GET", "/api/history", None),
            ("GET", "/api/node/status", None),
            ("GET", f"/files/{urllib.parse.quote(saved)}", None),
            ("GET", "/api/background", None),
            ("POST", "/api/upload", None),
            ("POST", "/api/star/abc", None),
            ("POST", "/api/sync/push", {"proto": 1, "msgs": []}),
            ("POST", "/api/sync/pull", {"proto": 1, "ids": [], "tombs": []}),
            ("DELETE", "/api/clear", None),
            ("POST", "/api/delete_batch", {"ids": ["x"]}),
            ("POST", "/api/pair", {"action": "join", "invite": {"gk": "x" * 48, "ip": "1.2.3.4", "port": 1}}),
        ]
        for method, path, body in cases:
            for hdrs in ({}, {"X-Group-Key": "wrong"}, {"X-Forwarded-For": "127.0.0.1"}):
                st, _, obj, raw = http_json(method, lan, a.port, path, body, headers=hdrs, source_address=src)
                assert st == 401, f"expected 401 for {method} {path} hdrs={hdrs}, got {st} {raw[:120]}"
                assert obj and obj.get("code") in peer_sync.HTTP_AUTH_CODES, f"bad auth code {obj}"

        st_info, _, info_obj, _ = http_json("GET", lan, a.port, "/api/info", source_address=src)
        assert st_info == 401 and info_obj.get("code") == "PAIR_REQUIRED"

        # With correct key via header or cookie non-loopback works
        assert http_req("GET", lan, a.port, "/api/history", headers={"X-Group-Key": a.group_key}, source_address=src)[0] == 200
        assert http_req("GET", lan, a.port, f"/files/{urllib.parse.quote(saved)}", headers={"Cookie": f"ld_gk={a.group_key}"}, source_address=src)[0] == 200

        # WebSocket non-loopback without key: rejected (either 401/403 handshake or immediate close, never receives data)
        got_msg = False
        try:
            w = WsClient().connect(lan, a.port, "/ws", source_ip=lan, timeout=5)
            try:
                w.recv_msg(timeout=2)
                got_msg = True
            except Exception:
                pass
            w.close()
        except RuntimeError as e:
            assert ("401" in str(e) or "403" in str(e)), f"unexpected WS rejection: {e}"
        assert not got_msg, "unauthorized non-loopback WS received messages"


def T005_pair_wrong_code_cooldown_after_limit():
    with NodeProc() as a:
        st_obj = a.jreq("GET", "/api/node/status")[2]
        right_code = st_obj["pair_code"]
        inv = st_obj["invite"]
        wrong_code = "000000" if right_code != "000000" else "111111"
        lan = get_lan_ip()
        src = (lan, 0)

        for i in range(peer_sync.PAIR_FAIL_MAX_ATTEMPTS):
            st, _, obj, _ = http_json("POST", lan, a.port, "/api/pair", {"code": wrong_code}, source_address=src)
            assert st == 401 and obj["code"] == "PAIR_INVALID", f"attempt {i} got {st} {obj}"
        # Cooldown now active: even correct code or valid ticket gets 401 PAIR_INVALID cooling response
        stc, _, objc, _ = http_json("POST", lan, a.port, "/api/pair", {"code": right_code}, source_address=src)
        assert stc == 401 and objc["code"] == "PAIR_INVALID" and "稍后再试" in objc["detail"]
        stt, _, objt, _ = http_json("POST", lan, a.port, "/api/pair", {"ticket": inv["ticket"]}, source_address=src)
        assert stt == 401

        # Loopback is never locked out from cooldown
        stl, _, objl, _ = a.jreq("POST", "/api/pair", body={"ticket": inv["ticket"]})
        assert stl == 200 and objl["ok"] is True


def T005_pair_expired_ticket_401():
    n = NodeProc()
    expired_t = "1" * 32
    expired_c = "135790"
    (n.dir / "peer_config.json").write_text(json.dumps({
        "node_id": "f" * 32, "group_key": "9" * 48, "node_name": "过期票据测试",
        "lamport": 0, "origin_seq": 0,
        "tickets": {expired_t: 1}, "codes": {expired_c: 1},
    }, ensure_ascii=False), encoding="utf-8")
    try:
        n.start()
        st1, _, obj1, _ = n.jreq("POST", "/api/pair", body={"ticket": expired_t})
        assert st1 == 401 and obj1["code"] == "INVALID_TICKET", f"expired ticket got {st1} {obj1}"
        st2, _, obj2, _ = n.jreq("POST", "/api/pair", body={"code": expired_c})
        assert st2 == 401 and obj2["code"] == "PAIR_INVALID", f"expired code got {st2} {obj2}"
    finally:
        n.stop()


def T005_udp_beacon_no_group_key_and_hmac_filter():
    gk = secrets.token_hex(24)
    b = peer_sync.build_beacon("node-xyz", 18765, "windows", gk)
    assert gk not in b and gk[:12] not in b, "group_key leaked in UDP beacon!"
    parsed = peer_sync.parse_beacon(b, gk)
    assert parsed == {"node_id": "node-xyz", "port": 18765, "platform": "windows"}
    assert peer_sync.parse_beacon(b, "0" * 48) is None, "beacon accepted with wrong group_key"
    # Tamper port -> HMAC proof unchanged but note: proof doesn't bind port, still key-gated (group_key secret proof)
    assert peer_sync.parse_beacon("LDPEER1|node-xyz|18765|windows|badproof00", gk) is None
    assert peer_sync.parse_beacon(f"LDPEER1|n|1|ios|{peer_sync.beacon_proof(gk)}", gk) is None, "non-allowed platform accepted"

    # Real UDP socket on a running Windows node: valid vs invalid HMAC packet handling
    udp_port = 0
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    udp_port = s.getsockname()[1]
    s.close()
    with NodeProc(group_key=gk, extra_env={"LINKDROP_DISABLE_PEER_UDP": "0", "LINKDROP_PEER_UDP_PORT": str(udp_port)}) as n:
        time.sleep(0.5)
        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        bad_pkt = f"LDPEER1|evil-peer|19999|android|0000000000000000".encode("utf-8")
        sender.sendto(bad_pkt, ("127.0.0.1", udp_port))
        time.sleep(0.5)
        st_bad = n.jreq("GET", "/api/node/status")[2]
        assert all(p.get("id") != "evil-peer" for p in st_bad["peers"]), "invalid HMAC peer appeared in node status"

        good_pkt = build_peer_packet("good-peer", 19998, "android", gk).encode("utf-8")
        assert gk not in good_pkt.decode("utf-8")
        sender.sendto(good_pkt, ("127.0.0.1", udp_port))
        time.sleep(0.8)
        sender.close()
        st_good = n.jreq("GET", "/api/node/status")[2]
        # Note: peer port 19998 is not a real HTTP server; peer registration still records discovery address
        # Cross-check internal peers via online_devices on WS (which lists online peers with valid discovery)
        ws = n.ws()
        try:
            ws.send_json({"type": "register", "device_id": "ui1", "device_name": "UI", "device_type": "desktop"})
            od = ws.recv_until(lambda m: m.get("type") == "online_devices", timeout=5)
            names_or_ids = json.dumps(od, ensure_ascii=False)
            # node_id good-peer is in peer list (online_devices device_id = node:good-peer)
            assert "node:good-peer" in names_or_ids or "good-peer" in json.dumps(st_good["peers"], ensure_ascii=False), f"valid beacon peer not registered: {od}"
        finally:
            ws.close()


def build_peer_packet(nid, port, platform, gk):
    return f"{peer_sync.PEER_BEACON_PREFIX}|{nid}|{port}|{platform}|{peer_sync.beacon_proof(gk)}"


def T005_background_sync_between_nodes_and_oversize_rejected():
    with NodeProc(node_name="BgA") as a, NodeProc(node_name="BgB") as b:
        assert a.req("GET", "/api/background")[0] == 404, "fresh node background should be 404 (AC-24)"
        link_nodes([a, b])
        jpeg = b"\xff\xd8\xff\xe0" + b"JFIF-MOCK-PIXELS" * 200 + b"\xff\xd9"
        body, ct = multipart_body({"sender_id": "uA"}, "file", "bg.jpg", jpeg, content_type="image/jpeg")
        st, _, res, raw = a.jreq("POST", "/api/background", body=body, headers={"Content-Type": ct})
        assert st == 200 and res.get("status") == "ok" and res.get("bg_v"), f"bg upload failed: {raw[:200]}"
        bg_v = res["bg_v"]

        def b_got_bg():
            stb, hdb, bb = b.req("GET", "/api/background")
            return stb == 200 and bb == jpeg
        wait_until("node B auto-pulls new chat background from A", b_got_bg, timeout=15)
        stb, hdb, _ = b.req("GET", "/api/background")
        assert hdb.get("x-bg-version") == bg_v

        # Oversize >20MB rejected with 400 FILE_TOO_LARGE and old background preserved on A
        big = b"x" * (peer_sync.BG_MAX_BYTES + 1024)
        bbody, bct = multipart_body({"sender_id": "uA"}, "file", "huge.jpg", big, content_type="image/jpeg")
        st_big, _, res_big, _ = a.jreq("POST", "/api/background", body=bbody, headers={"Content-Type": bct}, timeout=30)
        assert st_big == 400 and res_big.get("code") == "FILE_TOO_LARGE", f"oversize bg got {st_big}"
        assert a.req("GET", "/api/background")[2] == jpeg, "old background was overwritten by rejected upload!"


CASES = {k: v for k, v in globals().items() if k.startswith("T005_")}

if __name__ == "__main__":
    run_cases(CASES)
