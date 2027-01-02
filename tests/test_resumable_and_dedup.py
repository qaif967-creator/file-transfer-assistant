#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Resumable download, SHA-256 verification and local dedup unit tests.

Run with pytest or directly: python tests/test_resumable_and_dedup.py
Uses only temp directories and a local mock HTTP server (never touches real data dirs).
"""
import hashlib
import http.server
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import peer_sync
from _runner import run_cases


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class MockFileServer:
    """Local mock peer HTTP server supporting Range, 416 and early EOF."""

    def __init__(self, files):
        self.files = dict(files or {})
        self.modes = {}
        self.lock = threading.Lock()
        self.log = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                path = urllib.parse.unquote(self.path.split("?", 1)[0])
                if not path.startswith("/files/"):
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                name = path[len("/files/"):]
                rng = self.headers.get("Range")
                with outer.lock:
                    outer.log.append({"name": name, "range": rng})
                    data = outer.files.get(name)
                    mode = outer.modes.get(name, "normal")
                if data is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                status = 200
                body = data
                cr = None
                if rng and rng.startswith("bytes="):
                    try:
                        start = int(rng[6:].split("-", 1)[0] or 0)
                    except ValueError:
                        start = -1
                    if start < 0 or start >= len(data):
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{len(data)}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    status = 206
                    body = data[start:]
                    cr = f"bytes {start}-{len(data) - 1}/{len(data)}"

                self.send_response(status)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Accept-Ranges", "bytes")
                if cr:
                    self.send_header("Content-Range", cr)
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    if mode == "early_eof":
                        cut = max(1, len(body) // 2)
                        if cut >= len(body):
                            cut = len(body) - 1
                        self.wfile.write(body[:cut])
                        self.wfile.flush()
                        try:
                            self.connection.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                        self.close_connection = True
                        return
                    self.wfile.write(body)
                    self.wfile.flush()
                except OSError:
                    pass

        class QuietHTTPServer(http.server.ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass

        self.httpd = QuietHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass

    def requests_for(self, name):
        with self.lock:
            return [dict(x) for x in self.log if x["name"] == name]


class FakeEngine:
    def __init__(self, targets):
        self.config = SimpleNamespace(group_key="unit-test-group-key-0123456789")
        self._targets = list(targets)
        self.events = []

    def active_targets(self):
        return list(self._targets)

    def _broadcast_fn(self, ev):
        self.events.append(dict(ev))


def _make_manager(root: Path, server_port: int):
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg = peer_sync.NodeConfig(data_dir, group_key="unit-test-group-key-0123456789", node_name="unit")
    store = peer_sync.HistoryStore(data_dir, cfg, platform="windows")
    store.load()
    engine = FakeEngine([{
        "node_id": "mock-peer", "host": "127.0.0.1", "port": int(server_port),
        "name": "mock", "platform": "windows",
    }])
    dest_dir = root / "dest"
    mgr = peer_sync.FileDownloadManager(store, engine, dest_dir, max_workers=1, log_fn=lambda _m: None)
    return mgr, store, engine, dest_dir


def _wait_until(desc, pred, timeout=8.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = pred()
            if last:
                return last
        except Exception as e:
            last = repr(e)
        time.sleep(0.05)
    raise AssertionError(f"timeout waiting for {desc}; last={last}")


def _cleanup(root, server, mgr):
    if mgr is not None:
        try:
            mgr.stop()
        except Exception:
            pass
    if server is not None:
        server.stop()
    shutil.rmtree(root, ignore_errors=True)


def test_normalize_and_stream_hash():
    data = b"stream-hash-check" * 1000
    with tempfile.TemporaryDirectory(prefix="ld_hash_") as td:
        p = Path(td) / "a.bin"
        p.write_bytes(data)
        assert peer_sync.sha256_file(p) == _sha(data)
        assert peer_sync.sha256_file(p, chunk_size=7) == _sha(data)
    assert peer_sync._normalize_sha256(_sha(data).upper()) == _sha(data)
    assert peer_sync._normalize_sha256("abc") == ""
    assert peer_sync._normalize_sha256(None) == ""
    assert peer_sync._normalize_sha256("g" * 64) == ""


def test_full_part_precheck_commits_without_network():
    data = bytes((i * 11) % 251 for i in range(65536))
    sha = _sha(data)
    sn = "full_part_precheck.bin"
    fid = "fidpre0000000001"
    root = Path(tempfile.mkdtemp(prefix="ld_rd_pre_"))
    server = MockFileServer({sn: data}).start()
    mgr = None
    try:
        mgr, store, engine, dest = _make_manager(root, server.port)
        part = dest / f"{sn}.{fid[:8]}.part"
        part.write_bytes(data)
        ok, kind = mgr._try_fetch("127.0.0.1", server.port, fid, sn, len(data), ["m-pre"], want_sha=sha)
        assert (ok, kind) == (True, 0), (ok, kind)
        final = dest / sn
        assert final.is_file() and final.read_bytes() == data
        assert not part.exists()
        rec = store.get_file_record(fid)
        assert rec and rec.get("state") == "local_ready" and rec.get("sha256") == sha
        assert server.requests_for(sn) == []
        assert any(e.get("type") == "file_ready" and e.get("file_id") == fid for e in engine.events)
        assert any(e.get("type") == "recv_progress" and e.get("pct") == 100 for e in engine.events)
    finally:
        _cleanup(root, server, mgr)


def test_416_full_part_commits_atomically():
    data = bytes((i * 13) % 251 for i in range(65536))
    sha = _sha(data)
    sn = "resume_416.bin"
    fid = "fid4160000000001"
    root = Path(tempfile.mkdtemp(prefix="ld_rd_416_"))
    server = MockFileServer({sn: data}).start()
    mgr = None
    try:
        mgr, store, engine, dest = _make_manager(root, server.port)
        part = dest / f"{sn}.{fid[:8]}.part"
        part.write_bytes(data)
        # Simulate the boundary where the pre-request full-part shortcut does not fire,
        # so the real HTTP 416 full-part commit branch is exercised.
        orig_is_file = Path.is_file
        seen = {"n": 0}

        def flaky_is_file(self):
            if self == part:
                seen["n"] += 1
                if seen["n"] == 2:
                    return False
            return orig_is_file(self)

        with mock.patch.object(Path, "is_file", flaky_is_file):
            ok, kind = mgr._try_fetch("127.0.0.1", server.port, fid, sn, len(data), ["m-416"], want_sha=sha)
        assert (ok, kind) == (True, 0), (ok, kind)
        reqs = server.requests_for(sn)
        assert len(reqs) == 1 and reqs[0]["range"] == f"bytes={len(data)}-", reqs
        final = dest / sn
        assert final.is_file() and final.read_bytes() == data
        assert not part.exists()
        rec = store.get_file_record(fid)
        assert rec and rec.get("state") == "local_ready" and rec.get("sha256") == sha
        assert any(e.get("type") == "file_ready" and e.get("file_id") == fid for e in engine.events)
    finally:
        _cleanup(root, server, mgr)


def test_200_early_eof_keeps_part_for_resume():
    data = bytes((i * 17) % 251 for i in range(102400))
    sn = "early_eof_200.bin"
    fid = "fideof2000000001"
    root = Path(tempfile.mkdtemp(prefix="ld_rd_eof200_"))
    server = MockFileServer({sn: data}).start()
    server.modes[sn] = "early_eof"
    mgr = None
    try:
        mgr, store, engine, dest = _make_manager(root, server.port)
        ok, kind = mgr._try_fetch("127.0.0.1", server.port, fid, sn, len(data), ["m-eof200"])
        assert (ok, kind) == (False, 2), (ok, kind)
        part = dest / f"{sn}.{fid[:8]}.part"
        assert part.is_file() and 0 < part.stat().st_size < len(data)
        assert not (dest / sn).exists()
        assert store.get_file_record(fid) is None
    finally:
        _cleanup(root, server, mgr)


def test_206_early_eof_keeps_part_for_resume():
    data = bytes((i * 19) % 251 for i in range(100000))
    sn = "early_eof_206.bin"
    fid = "fideof2060000001"
    root = Path(tempfile.mkdtemp(prefix="ld_rd_eof206_"))
    server = MockFileServer({sn: data}).start()
    server.modes[sn] = "early_eof"
    mgr = None
    try:
        mgr, store, engine, dest = _make_manager(root, server.port)
        part = dest / f"{sn}.{fid[:8]}.part"
        part.write_bytes(data[:40000])
        ok, kind = mgr._try_fetch("127.0.0.1", server.port, fid, sn, len(data), ["m-eof206"])
        assert (ok, kind) == (False, 2), (ok, kind)
        reqs = server.requests_for(sn)
        assert reqs and reqs[0]["range"] == "bytes=40000-", reqs
        assert part.is_file() and 40000 < part.stat().st_size < len(data)
        assert not (dest / sn).exists()
        assert store.get_file_record(fid) is None
    finally:
        _cleanup(root, server, mgr)


def test_no_sha256_backward_compatible_by_size():
    data = bytes((i * 23) % 251 for i in range(81920))
    sn = "no_sha_legacy.bin"
    fid = "fidlegacy0000001"
    root = Path(tempfile.mkdtemp(prefix="ld_rd_legacy_"))
    server = MockFileServer({sn: data}).start()
    mgr = None
    try:
        mgr, store, engine, dest = _make_manager(root, server.port)
        ok, kind = mgr._try_fetch("127.0.0.1", server.port, fid, sn, len(data), ["m-legacy"])
        assert (ok, kind) == (True, 0), (ok, kind)
        final = dest / sn
        assert final.is_file() and final.read_bytes() == data
        rec = store.get_file_record(fid)
        assert rec and rec.get("state") == "local_ready" and rec.get("size") == len(data)
        assert "sha256" not in rec
    finally:
        _cleanup(root, server, mgr)


def test_sha256_match_local_dedup_skips_network():
    data = bytes((i * 29) % 251 for i in range(131072))
    sha = _sha(data)
    sn = "dedup_target.bin"
    fid = "fiddedup00000001"
    old_fid = "fidold0000000001"
    root = Path(tempfile.mkdtemp(prefix="ld_rd_dedup_"))
    server = MockFileServer({sn: data}).start()
    mgr = None
    try:
        mgr, store, engine, dest = _make_manager(root, server.port)
        src = root / "existing" / "source.bin"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(data)
        store.put_file_record(old_fid, str(src), len(data), "local_ready", sha256=sha)

        msg = {
            "id": "msg-dedup", "type": "file", "file_id": fid, "saved_name": sn,
            "filename": sn, "size": len(data), "sha256": sha.upper(),
        }
        state = mgr.enqueue_message(msg)
        assert state in ("queued", "local_ready"), state
        final = dest / sn
        _wait_until("local dedup reaches local_ready",
                    lambda: mgr.get_states_map().get(fid) == "local_ready" and final.is_file(),
                    timeout=8.0)
        assert final.read_bytes() == data
        assert server.requests_for(sn) == [], "dedup must skip all network file requests"
        rec = store.get_file_record(fid)
        assert rec and rec.get("state") == "local_ready" and rec.get("sha256") == sha
        assert any(e.get("type") == "file_ready" and e.get("id") == "msg-dedup" for e in engine.events)
        assert any(e.get("type") == "recv_progress" and e.get("pct") == 100 for e in engine.events)
    finally:
        _cleanup(root, server, mgr)


def test_sha256_mismatch_deletes_corrupt_and_refuses_publish():
    good = bytes((i * 31) % 251 for i in range(70000))
    bad = bytes((i * 37) % 251 for i in range(70000))
    want_sha = _sha(good)
    sn = "corrupt_payload.bin"
    fid = "fidcorrupt000001"
    root = Path(tempfile.mkdtemp(prefix="ld_rd_badsha_"))
    server = MockFileServer({sn: bad}).start()
    mgr = None
    try:
        mgr, store, engine, dest = _make_manager(root, server.port)
        ok, kind = mgr._try_fetch("127.0.0.1", server.port, fid, sn, len(bad), ["m-badsha"], want_sha=want_sha)
        assert (ok, kind) == (False, 2), (ok, kind)
        assert not (dest / sn).exists(), "corrupt download must not become final file"
        assert not (dest / f"{sn}.{fid[:8]}.part").exists(), "corrupt .part must be deleted"
        assert store.get_file_record(fid) is None, "corrupt download must not be marked local_ready"
        assert not any(e.get("type") == "file_ready" and e.get("file_id") == fid for e in engine.events)
    finally:
        _cleanup(root, server, mgr)


CASES = {k: v for k, v in globals().items() if k.startswith("test_")}

if __name__ == "__main__":
    run_cases(CASES)
