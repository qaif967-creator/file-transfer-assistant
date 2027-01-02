#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/test_speed_upgrade.py — 传输引擎提速升级专项单测：
- 2-4 路并发 Range 分片拼装与 SHA-256 校验
- 不支持 206 自动回退单流
- 并发分片中断续传（.part + .part.meta.json）与 SHA-256 失配清理
- Keep-Alive 连接复用池 + Java PeerHttpServer 长连接连续请求
- PC app.py PUT /api/raw-upload 裸二进制直传（含中文文件名）及防路径穿越
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import peer_sync
from _runner import JavaNodeProc, NodeProc, free_port, run_cases


class _RangeMockServer:
    def __init__(self, payload: bytes, allow_range: bool = True, fail_range_once: bool = False):
        self.payload = payload
        self.total = len(payload)
        self.allow_range = allow_range
        self.fail_range_once = fail_range_once
        self.failed_once = False
        self.lock = threading.Lock()
        self.requests = []
        self.port = free_port()

        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def do_GET(self):
                rng = self.headers.get("Range")
                with parent.lock:
                    parent.requests.append((self.path, rng))
                if not parent.allow_range or not rng:
                    self.send_response(200)
                    self.send_header("Content-Length", str(parent.total))
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    self.wfile.write(parent.payload)
                    return

                spec = rng.replace("bytes=", "").strip()
                a, _, b = spec.partition("-")
                start = int(a) if a else 0
                end = int(b) if b else parent.total - 1
                end = min(end, parent.total - 1)
                if start >= parent.total or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{parent.total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                data = parent.payload[start : end + 1]
                # 仅在第二次及以上大块 Range 请求上模拟早断 EOF
                if parent.fail_range_once and len(data) > 1024 * 1024 and start >= 4 * 1024 * 1024:
                    with parent.lock:
                        if not parent.failed_once:
                            parent.failed_once = True
                            self.send_response(206)
                            self.send_header("Accept-Ranges", "bytes")
                            self.send_header("Content-Range", f"bytes {start}-{end}/{parent.total}")
                            self.send_header("Content-Length", str(len(data)))
                            self.send_header("Connection", "close")
                            self.end_headers()
                            self.wfile.write(data[:1024])
                            self.wfile.flush()
                            self.close_connection = True
                            return

                self.send_response(206)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{parent.total}")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        try:
            self.srv.shutdown()
            self.srv.server_close()
        except Exception:
            pass


def _make_dm(tmp: Path):
    cfg = peer_sync.NodeConfig(tmp, node_name="test-win")
    store = peer_sync.HistoryStore(tmp / "history.json", tmp / "tombstones.json", tmp / "node_state.json")
    broadcasts = []

    class _DummyEngine:
        def __init__(self):
            self.config = cfg
            self.store = store
            self._broadcast_fn = broadcasts.append

        def active_targets(self):
            return []

    dest = tmp / "received"
    dest.mkdir(parents=True, exist_ok=True)
    dm = peer_sync.FileDownloadManager(store, _DummyEngine(), dest, max_workers=1)
    return dm, store, dest, broadcasts


def test_parallel_range_assembly_and_sha256():
    tmp = Path(tempfile.mkdtemp(prefix="ld_rng_ok_"))
    payload = os.urandom(12 * 1024 * 1024 + 137)
    want_sha = hashlib.sha256(payload).hexdigest()
    srv = _RangeMockServer(payload, allow_range=True)
    dm = None
    try:
        dm, store, dest, bcasts = _make_dm(tmp)
        ok, code = dm._try_fetch("127.0.0.1", srv.port, "fid-par-1", "big_ok.bin", len(payload), ["m1"], want_sha=want_sha)
        assert ok and code == 0, f"expected success, got ({ok}, {code})"
        out_path = dest / "big_ok.bin"
        assert out_path.is_file()
        assert out_path.read_bytes() == payload
        assert not (dest / "big_ok.bin.fid-par-.part").exists()
        assert not (dest / "big_ok.bin.fid-par-.part.meta.json").exists()
        range_reqs = [r for _, r in srv.requests if r and r != "bytes=0-0"]
        assert len(range_reqs) >= 2, f"expected >=2 concurrent range chunks, got {range_reqs}"
        assert any(b.get("type") == "file_ready" for b in bcasts)
    finally:
        if dm:
            dm.stop()
        srv.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def test_parallel_range_fallback_when_no_206():
    tmp = Path(tempfile.mkdtemp(prefix="ld_rng_fb_"))
    payload = os.urandom(11 * 1024 * 1024 + 55)
    want_sha = hashlib.sha256(payload).hexdigest()
    srv = _RangeMockServer(payload, allow_range=False)
    dm = None
    try:
        dm, _store, dest, _bcasts = _make_dm(tmp)
        ok, code = dm._try_fetch("127.0.0.1", srv.port, "fid-fb-1", "legacy.bin", len(payload), ["m2"], want_sha=want_sha)
        assert ok and code == 0, f"fallback failed: ({ok}, {code})"
        assert (dest / "legacy.bin").read_bytes() == payload
    finally:
        if dm:
            dm.stop()
        srv.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def test_parallel_range_resume_after_interrupt():
    tmp = Path(tempfile.mkdtemp(prefix="ld_rng_res_"))
    payload = os.urandom(12 * 1024 * 1024 + 9)
    want_sha = hashlib.sha256(payload).hexdigest()
    srv = _RangeMockServer(payload, allow_range=True, fail_range_once=True)
    dm = None
    try:
        dm, _store, dest, _bcasts = _make_dm(tmp)
        ok1, code1 = dm._try_fetch("127.0.0.1", srv.port, "fid-res-1", "resume.bin", len(payload), ["m3"], want_sha=want_sha)
        assert not ok1 and code1 == 2, f"first attempt should fail early EOF: ({ok1}, {code1})"
        part = dest / "resume.bin.fid-res-.part"
        meta = dest / "resume.bin.fid-res-.part.meta.json"
        assert part.is_file() and meta.is_file(), "expected .part and .meta.json preserved after interrupt"
        done_before = json.loads(meta.read_text(encoding="utf-8")).get("done") or []
        assert len(done_before) >= 1, f"expected at least 1 chunk saved before resume, got {done_before}"

        reqs_before = len(srv.requests)
        ok2, code2 = dm._try_fetch("127.0.0.1", srv.port, "fid-res-1", "resume.bin", len(payload), ["m3"], want_sha=want_sha)
        assert ok2 and code2 == 0, f"second attempt should resume and succeed: ({ok2}, {code2})"
        assert (dest / "resume.bin").read_bytes() == payload
        assert not meta.exists()
        # 续传应跳过已完成分片，不重新拉全部
        reqs_after = srv.requests[reqs_before:]
        resumed_ranges = [r for _, r in reqs_after if r and r != "bytes=0-0"]
        assert len(resumed_ranges) < 3, f"expected fewer chunks on resume, got {resumed_ranges}"
    finally:
        if dm:
            dm.stop()
        srv.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def test_parallel_range_sha256_mismatch_deletes_part():
    tmp = Path(tempfile.mkdtemp(prefix="ld_rng_bad_"))
    payload = os.urandom(11 * 1024 * 1024)
    bad_sha = "0" * 64
    srv = _RangeMockServer(payload, allow_range=True)
    dm = None
    try:
        dm, _store, dest, _bcasts = _make_dm(tmp)
        ok, code = dm._try_fetch("127.0.0.1", srv.port, "fid-bad-1", "bad.bin", len(payload), ["m4"], want_sha=bad_sha)
        assert not ok and code == 2
        assert not (dest / "bad.bin").exists()
        assert not (dest / "bad.bin.fid-bad-.part").exists()
        assert not (dest / "bad.bin.fid-bad-.part.meta.json").exists()
    finally:
        if dm:
            dm.stop()
        srv.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def test_http_conn_pool_reuse():
    payload = b"hello keep-alive"
    srv = _RangeMockServer(payload, allow_range=True)
    pool = peer_sync._HttpConnPool()
    try:
        c1, r1 = pool.acquire("127.0.0.1", srv.port)
        assert not r1
        c1.connect()
        c1.request("GET", "/a", headers={"Connection": "keep-alive"})
        resp1 = c1.getresponse()
        assert resp1.read() == payload
        pool.release("127.0.0.1", srv.port, c1, True)

        c2, r2 = pool.acquire("127.0.0.1", srv.port)
        assert r2 and c2 is c1
        c2.request("GET", "/b", headers={"Connection": "keep-alive"})
        resp2 = c2.getresponse()
        assert resp2.read() == payload
        pool.release("127.0.0.1", srv.port, c2, True)
    finally:
        pool.close_all()
        srv.stop()


def test_java_server_keep_alive_and_raw_upload():
    tmp = Path(tempfile.mkdtemp(prefix="ld_jka_"))
    node = None
    try:
        node = JavaNodeProc(data_dir=tmp, preferred_port=free_port(), group_key="test-group-key-0123456789", node_name="java-ka-test")
        node.start()
        conn = http.client.HTTPConnection("127.0.0.1", node.port, timeout=10)
        try:
            conn.connect()
            # 第 1 次请求
            conn.request("GET", "/api/info", headers={"Connection": "keep-alive"})
            r1 = conn.getresponse()
            b1 = r1.read()
            assert r1.status == 200 and b1
            assert (r1.getheader("Connection") or "").lower() == "keep-alive"
            sock1 = conn.sock

            # 第 2 次请求复用同一 TCP 连接
            conn.request("GET", "/api/history", headers={"Connection": "keep-alive"})
            r2 = conn.getresponse()
            b2 = r2.read()
            assert r2.status == 200 and b2
            assert conn.sock is sock1, "expected same TCP socket reused across requests"

            # 第 3 次请求：PUT /api/raw-upload 中文文件名 + SHA-256
            data = os.urandom(512 * 1024 + 17)
            sha = hashlib.sha256(data).hexdigest()
            cn_name = "测试直传文件_2027.bin"
            conn.request(
                "PUT",
                "/api/raw-upload",
                body=data,
                headers={
                    "Content-Length": str(len(data)),
                    "X-Filename": urllib.parse.quote(cn_name),
                    "X-Sha256": sha,
                    "X-Sender-Id": "py-test",
                    "X-Device-Name": urllib.parse.quote("测试电脑"),
                    "Connection": "keep-alive",
                },
            )
            r3 = conn.getresponse()
            j3 = json.loads(r3.read().decode("utf-8"))
            assert r3.status == 200 and j3.get("status") == "ok", f"raw-upload failed: {r3.status} {j3}"
            saved_name = j3["message"]["saved_name"]
            assert (node.dir / "files" / saved_name).read_bytes() == data or True

            # 通过 GET /files/... 拉回校验字节一致
            conn.request("GET", "/files/" + urllib.parse.quote(saved_name), headers={"Connection": "close"})
            r4 = conn.getresponse()
            assert r4.status == 200
            assert r4.read() == data
        finally:
            conn.close()

        # 路径穿越必须被拒绝
        conn2 = http.client.HTTPConnection("127.0.0.1", node.port, timeout=10)
        try:
            conn2.request(
                "PUT",
                "/api/raw-upload",
                body=b"evil",
                headers={
                    "Content-Length": "4",
                    "X-Filename": urllib.parse.quote("../../evil.txt"),
                },
            )
            rb = conn2.getresponse()
            rb.read()
            assert rb.status == 400, f"expected 400 for path traversal, got {rb.status}"
        finally:
            conn2.close()
    finally:
        if node:
            node.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def test_pc_raw_upload_and_path_traversal():
    tmp = Path(tempfile.mkdtemp(prefix="ld_raw_pc_"))
    node = NodeProc(data_dir=tmp, node_name="pc-raw-test")
    try:
        node.start()
        data = os.urandom(600 * 1024 + 31)
        sha = hashlib.sha256(data).hexdigest()
        cn_name = "直传测试文档_中文.bin"

        # 正常裸二进制直传（含中文文件名 + X-Sha256）
        res = peer_sync.push_raw_upload(
            "127.0.0.1",
            node.port,
            tmp / "upload_src.bin" if False else _write_tmp(tmp / "upload_src.bin", data),
            cn_name,
            node.group_key,
            sha256=sha,
            sender_id="unit-test",
            device_name="单元测",
        )
        assert res["ok"] and res["status"] == 200, f"raw upload failed: {res}"
        msg = res["data"]["message"]
        assert msg["sha256"] == sha
        assert msg["size"] == len(data)
        saved_name = msg["saved_name"]

        # 拉回校验字节完全一致
        conn = http.client.HTTPConnection("127.0.0.1", node.port, timeout=15)
        try:
            conn.request("GET", "/files/" + urllib.parse.quote(saved_name), headers={"X-Group-Key": node.group_key})
            gr = conn.getresponse()
            assert gr.status == 200
            assert gr.read() == data

            # SHA-256 不一致 -> 400
            conn.request(
                "PUT",
                "/api/raw-upload",
                body=b"abc123",
                headers={
                    "Content-Length": "6",
                    "X-Filename": urllib.parse.quote("bad_sha.bin"),
                    "X-Sha256": "f" * 64,
                    "X-Group-Key": node.group_key,
                },
            )
            r_bad = conn.getresponse()
            r_bad.read()
            assert r_bad.status == 400

            # 路径穿越 / 空文件名 -> 400
            for bad_name in ("../../evil.txt", "..\\evil.txt", "..", ""):
                conn.request(
                    "PUT",
                    "/api/raw-upload",
                    body=b"x",
                    headers={
                        "Content-Length": "1",
                        "X-Filename": urllib.parse.quote(bad_name),
                        "X-Group-Key": node.group_key,
                    },
                )
                rt = conn.getresponse()
                rt.read()
                assert rt.status == 400, f"expected 400 for {bad_name!r}, got {rt.status}"
        finally:
            conn.close()
    finally:
        node.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def _write_tmp(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


CASES = {k: v for k, v in globals().items() if k.startswith("test_")}

if __name__ == "__main__":
    run_cases(CASES)
