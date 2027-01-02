#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-003: Windows store migration, .bak protection, merge semantics and API alignment tests."""
import json
import shutil
import sys
import tempfile
import urllib.parse
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import peer_sync
from _runner import NodeProc, run_cases


def tmpdir():
    return Path(tempfile.mkdtemp(prefix="ld_win_store_"))


def make_store(d):
    cfg = peer_sync.NodeConfig(d, node_name="测试电脑A")
    st = peer_sync.HistoryStore(d, cfg, platform="windows")
    st.load()
    return cfg, st


def T003_config_generated_stable():
    d = tmpdir()
    try:
        cfg1 = peer_sync.NodeConfig(d, group_key="a" * 48, node_name="PC甲")
        assert cfg1.group_key == "a" * 48 and len(cfg1.node_id) == 32
        cfg2 = peer_sync.NodeConfig(d)
        assert cfg2.group_key == cfg1.group_key and cfg2.node_id == cfg1.node_id, "config identity changed on reload"
        inv = cfg2.new_invite("192.168.1.10", 8000)
        assert len(inv["ticket"]) == 32 and len(inv["code"]) == 6 and inv["code"].isdigit()
        assert cfg2.verify_ticket(inv["ticket"]) and cfg2.verify_code(inv["code"])
        assert not cfg2.verify_ticket("f" * 32) and not cfg2.verify_code("000000") or inv["code"] == "000000"
        # Corrupt config -> backup renamed and rebuilt without crashing
        (d / "peer_config.json").write_text("{not json", encoding="utf-8")
        cfg3 = peer_sync.NodeConfig(d)
        assert len(cfg3.group_key) >= 16 and cfg3.path.exists()
        assert list(d.glob("peer_config.json.bad_*")), "corrupt config backup missing"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def T003_migrate_60_legacy_preserves_ids_and_fills_fields():
    d = tmpdir()
    try:
        legacy = []
        ids = []
        for i in range(60):
            mid = f"{i:032x}"
            ids.append(mid)
            m = {
                "id": mid, "type": "text" if i % 3 else "image", "sender_id": "old",
                "content": f"第{i}条消息", "ts": 1700000000 + i, "date": "2026-12-01", "timestamp": "10:00",
            }
            if i % 3 == 0:
                m["saved_name"] = f"img{i}.jpg"
                m["size"] = 500
            legacy.append(m)
        (d / "history.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        _, st = make_store(d)
        out = st.list_messages()
        assert len(out) == 60, f"expected 60 messages, got {len(out)}"
        assert {m["id"] for m in out} == set(ids), "original ids not all preserved"
        for i, m in enumerate(out):
            assert m["lamport"] == i + 1, f"lamport should be {i+1}, got {m['lamport']}"
            assert m["origin_id"] == "legacy" and m["origin_seq"] == i + 1
            assert "star_ts" in m and isinstance(m["starred"], bool)
            if m["type"] != "text":
                assert m["file_id"] == m["saved_name"]
        assert (d / "history.json.bak").exists(), ".bak missing after migration"
        # Idempotent reload
        _, st2 = make_store(d)
        assert len(st2.list_messages()) == 60 and [m["id"] for m in st2.list_messages()] == [m["id"] for m in out]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def T003_bak_fallback_on_corrupt_main():
    d = tmpdir()
    try:
        _, st = make_store(d)
        st.create_local_message({"type": "text", "content": "第一条"})
        st.create_local_message({"type": "text", "content": "第二条"})
        st.create_local_message({"type": "text", "content": "第三条"})
        bak = d / "history.json.bak"
        assert bak.exists()
        bak_data = json.loads(bak.read_text(encoding="utf-8"))
        assert len(bak_data) >= 2
        (d / "history.json").write_text("{broken json", encoding="utf-8")
        _, st2 = make_store(d)
        msgs = st2.list_messages()
        assert len(msgs) == len(bak_data), f"bak fallback count mismatch {len(msgs)} != {len(bak_data)}"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def T003_double_corrupt_refuses_write():
    d = tmpdir()
    try:
        _, st = make_store(d)
        st.create_local_message({"type": "text", "content": "重要记录"})
        main, bak = d / "history.json", d / "history.json.bak"
        main.write_text("CORRUPT_MAIN", encoding="utf-8")
        bak.write_text("CORRUPT_BAK", encoding="utf-8")
        cfg2 = peer_sync.NodeConfig(d)
        st2 = peer_sync.HistoryStore(d, cfg2)
        threw = False
        try:
            st2.load()
        except RuntimeError:
            threw = True
        assert threw, "load must raise RuntimeError when both main and bak corrupt"
        assert main.read_text(encoding="utf-8") == "CORRUPT_MAIN", "corrupt main overwritten!"
        assert bak.read_text(encoding="utf-8") == "CORRUPT_BAK", "corrupt bak overwritten!"
        # Further mutation must also be refused
        refused = False
        try:
            st2.create_local_message({"type": "text", "content": "x"})
        except RuntimeError:
            refused = True
        assert refused and main.read_text(encoding="utf-8") == "CORRUPT_MAIN"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def T003_lamport_order_and_clock_advance():
    d1, d2 = tmpdir(), tmpdir()
    try:
        cfg1, s1 = make_store(d1)
        cfg2, s2 = make_store(d2)
        batch = [
            {"id": "aaa", "type": "text", "content": "10", "lamport": 10},
            {"id": "bbb", "type": "text", "content": "5a", "lamport": 5},
            {"id": "ccc", "type": "text", "content": "5b", "lamport": 5},
        ]
        s1.merge_batch(batch)
        s2.merge_batch([batch[2], batch[0]])
        s2.merge_batch([batch[1]])
        ids1 = [m["id"] for m in s1.list_messages()]
        ids2 = [m["id"] for m in s2.list_messages()]
        assert ids1 == ids2 == ["bbb", "ccc", "aaa"], f"order mismatch: {ids1} vs {ids2}"
        local = s1.create_local_message({"type": "text", "content": "after 10"})
        assert local["lamport"] >= 11, f"expected lamport >= 11 after observing 10, got {local['lamport']}"
        assert local["origin_id"] == cfg1.node_id and local["origin_seq"] >= 1
    finally:
        shutil.rmtree(d1, ignore_errors=True)
        shutil.rmtree(d2, ignore_errors=True)


def T003_tombstone_no_resurrect_and_keeps_disk_file():
    d = tmpdir()
    try:
        _, st = make_store(d)
        recv = d / "ReceivedFiles"
        recv.mkdir()
        local_file = recv / "照片原图.jpg"
        local_file.write_bytes(b"\xff\xd8\xff\xd9")
        msg = st.create_local_message({
            "type": "image", "content": "", "saved_name": "照片原图.jpg",
            "filename": "照片原图.jpg", "size": 4, "file_id": "fid-keep",
        })
        mid = msg["id"]
        st.delete_messages([mid])
        assert st.get_message(mid) is None and mid in st.tombstone_ids()
        # Late push 3 times from peers
        for _ in range(3):
            st.merge_batch([msg])
        assert st.get_message(mid) is None, "deleted message resurrected via late push"
        assert local_file.exists() and local_file.read_bytes() == b"\xff\xd8\xff\xd9", "local file deleted or modified!"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def T003_star_lww_sync_merge():
    d = tmpdir()
    try:
        _, st = make_store(d)
        m = st.create_local_message({"type": "text", "content": "收藏我", "starred": False, "star_ts": 0})
        mid = m["id"]
        st.merge_batch(stars=[{"id": mid, "starred": True, "star_ts": 2000}])
        st.merge_batch(stars=[{"id": mid, "starred": False, "star_ts": 1500}])
        assert st.get_message(mid)["starred"] is True, "older star_ts=false must not overwrite newer true"
        st.merge_batch(stars=[{"id": mid, "starred": False, "star_ts": 3000}])
        assert st.get_message(mid)["starred"] is False, "newer star_ts=false must win"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def T003_api_info_peer_fields():
    with NodeProc(node_name="Windows节点") as n:
        st, _, info, _ = n.jreq("GET", "/api/info")
        assert st == 200 and info["service"] == "file-transfer-assistant"
        assert info["role"] == "peer" and info["platform"] == "windows" and info["proto"] == 1
        assert len(info["node_id"]) == 32 and info["node_name"] == "Windows节点"


def T003_api_text_and_history_sorted():
    n = NodeProc()
    try:
        legacy = [
            {"id": "zzzz", "type": "text", "sender_id": "old", "content": "老2", "ts": 100},
            {"id": "aaaa", "type": "text", "sender_id": "old", "content": "老1", "ts": 200},
        ]
        (n.dir / "history.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        n.start()
        st, _, hist, _ = n.jreq("GET", "/api/history")
        assert st == 200 and len(hist) == 2
        assert [m["id"] for m in hist] == ["zzzz", "aaaa"] or [m["lamport"] for m in hist] == [1, 2]
        for m in hist:
            assert "lamport" in m and "origin_id" in m and "file_id" not in m
        form = urllib.parse.urlencode({"sender_id": "u_win", "device_name": "电脑", "content": "HTTP发的实时消息"}).encode("utf-8")
        st2, _, res, _ = n.jreq("POST", "/api/text", body=form, headers={"Content-Type": "application/x-www-form-urlencoded"})
        assert st2 == 200 and res["status"] == "ok", f"text failed: {res}"
        msg = res["message"]
        assert msg["origin_id"] == n.jreq("GET", "/api/info")[2]["node_id"] and msg["lamport"] >= 3
        st3, _, hist2, _ = n.jreq("GET", "/api/history")
        assert len(hist2) == 3 and hist2[-1]["id"] == msg["id"]
        st4, _, after, _ = n.jreq("GET", f"/api/history?after_seq={hist[-1]['seq']}")
        assert any(m["id"] == msg["id"] for m in after), "after_seq incremental pull missed new message"
    finally:
        n.stop()


def T003_api_star_and_delete_broadcast_tombstone():
    with NodeProc() as n:
        ws = n.ws()
        try:
            ws.send_json({"type": "text", "content": "星标测试消息", "sender_id": "me", "device_name": "测试"})
            m = ws.recv_until(lambda x: x.get("type") == "text" and x.get("content") == "星标测试消息", timeout=10)
            mid = m["id"]
            assert "lamport" in m and "origin_id" in m
            st, _, star_res, _ = n.jreq("POST", f"/api/star/{mid}")
            assert st == 200 and star_res["starred"] is True and star_res["star_ts"] > 0
            ws.recv_until(lambda x: x.get("type") == "star" and x.get("id") == mid and x.get("starred") is True, timeout=10)
            st2, _, _ = n.req("DELETE", f"/api/message/{mid}")
            assert st2 == 200
            ws.recv_until(lambda x: x.get("type") == "delete" and x.get("id") == mid, timeout=10)
            tombs = json.loads((n.dir / "tombstones.json").read_text(encoding="utf-8"))
            assert mid in tombs, "deleted id not persisted to tombstones.json"
            hist = n.jreq("GET", "/api/history")[2]
            assert all(x["id"] != mid for x in hist)
        finally:
            ws.close()


def T003_delete_batch_and_clear_keep_files():
    with NodeProc() as n:
        recv = n.dir / "ReceivedFiles"
        payload = b"LINKDROP-BINARY-DATA" * 1000
        body, ctype = __import__("_runner").multipart_body(
            {"sender_id": "me", "device_name": "电脑"}, "file", "测试文件.bin", payload
        )
        st, _, up, _ = n.jreq("POST", "/api/upload", body=body, headers={"Content-Type": ctype})
        assert st == 200 and up["status"] == "ok"
        saved_name = up["message"]["saved_name"]
        file_on_disk = recv / saved_name
        assert file_on_disk.exists() and file_on_disk.read_bytes() == payload
        assert up["message"].get("file_id"), "upload message missing file_id"
        # two text messages
        m1 = n.jreq("POST", "/api/text", body=urllib.parse.urlencode({"sender_id": "me", "content": "1"}), headers={"Content-Type": "application/x-www-form-urlencoded"})[2]["message"]["id"]
        m2 = n.jreq("POST", "/api/text", body=urllib.parse.urlencode({"sender_id": "me", "content": "2"}), headers={"Content-Type": "application/x-www-form-urlencoded"})[2]["message"]["id"]
        stb, _, bres, _ = n.jreq("POST", "/api/delete_batch", body={"ids": [m1]})
        assert stb == 200 and bres["deleted"] == 1
        stc, _, cres, _ = n.jreq("DELETE", "/api/clear")
        assert stc == 200 and cres.get("status") == "ok"
        hist = n.jreq("GET", "/api/history")[2]
        assert hist == [], f"clear failed: {hist}"
        assert file_on_disk.exists(), "clear/delete deleted ReceivedFiles file!"
        tombs = json.loads((n.dir / "tombstones.json").read_text(encoding="utf-8"))
        assert {m1, m2} <= set(tombs), "cleared messages not tombstoned (would resurrect from peers)"


CASES = {k: v for k, v in globals().items() if k.startswith("T003_")}

if __name__ == "__main__":
    run_cases(CASES)
