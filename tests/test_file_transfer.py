#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-006: File multi-source fetch, Range resume, atomic publish, priority queue & dedup tests (Windows + Java)."""
import http.server
import json
import socket
import sys
import threading
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import peer_sync
from _runner import (JavaNodeProc, NodeProc, REPO, ZXING_JAR, compile_java_test_main,
                     compile_node_java, free_port, multipart_body, run_cases, run_java_main)


class MockPeer:
    """Configurable real HTTP peer for observing Range headers, download counts and failure modes."""

    def __init__(self, files=None, port=0):
        self.files = dict(files or {})
        self.modes = {}          # name -> "ok" | "abort_first_half" | "always_500" | "always_401" | "always_404" | "hang_partial"
        self.delays = {}         # name -> seconds before sending response headers
        self.abort_pct = 0.5
        self.hang_sec = 2.0
        self.throttle_chunk = 64 * 1024   # mode="throttle": 每块字节数
        self.throttle_sleep = 0.05        # mode="throttle": 块间停顿秒数
        self.lock = threading.Lock()
        self.log = []            # list of dict {name, range, gk, at}
        self.served_full = {}    # name -> full-success response count
        self.finished_at = {}    # name -> timestamp of last full response completion

        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                ln = int(self.headers.get("Content-Length") or 0)
                if ln:
                    self.rfile.read(min(ln, 1024 * 1024))
                body = b'{"ok":true,"msgs":[],"tombstones":[],"has_more":false,"added":0}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urllib.parse.unquote(self.path.split("?")[0])
                if not path.startswith("/files/"):
                    self.send_response(404)
                    self.end_headers()
                    return
                name = path[len("/files/"):]
                rng = self.headers.get("Range")
                gk = self.headers.get("X-Group-Key")
                with outer.lock:
                    outer.log.append({"name": name, "range": rng, "gk": gk, "at": time.time()})
                    attempt = sum(1 for x in outer.log if x["name"] == name)
                    data = outer.files.get(name)
                    mode = outer.modes.get(name, "ok")
                    delay = outer.delays.get(name, 0.0)
                    pct = outer.abort_pct
                    hang = outer.hang_sec
                    tchunk = outer.throttle_chunk
                    tsleep = outer.throttle_sleep
                if data is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if mode == "always_401":
                    payload = b'{"detail":"mock unauthorized","code":"UNAUTHORIZED"}'
                    self.send_response(401)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if mode == "always_404":
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if mode == "always_500":
                    payload = b'{"detail":"mock server failure"}'
                    self.send_response(500)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if delay > 0:
                    time.sleep(delay)

                status = 200
                slice_b = data
                cr = None
                if rng and rng.startswith("bytes="):
                    try:
                        start = int(rng[6:].split("-")[0] or 0)
                    except ValueError:
                        start = -1
                    if start < 0 or start >= len(data):
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{len(data)}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    status = 206
                    slice_b = data[start:]
                    cr = f"bytes {start}-{len(data)-1}/{len(data)}"

                self.send_response(status)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(slice_b)))
                self.send_header("Accept-Ranges", "bytes")
                if cr:
                    self.send_header("Content-Range", cr)
                self.send_header("Connection", "close")
                self.end_headers()

                try:
                    if mode == "abort_first_half" and attempt == 1:
                        cut = max(1, int(len(slice_b) * pct))
                        self.wfile.write(slice_b[:cut])
                        self.wfile.flush()
                        try:
                            self.connection.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                        self.close_connection = True
                        return
                    if mode == "hang_partial":
                        cut = max(1, int(len(slice_b) * 0.3))
                        self.wfile.write(slice_b[:cut])
                        self.wfile.flush()
                        time.sleep(hang)
                        self.wfile.write(slice_b[cut:])
                        self.wfile.flush()
                    if mode == "throttle":
                        off = 0
                        while off < len(slice_b):
                            piece = slice_b[off:off + tchunk]
                            self.wfile.write(piece)
                            self.wfile.flush()
                            off += len(piece)
                            if off < len(slice_b):
                                time.sleep(tsleep)
                    else:
                        self.wfile.write(slice_b)
                        self.wfile.flush()
                    with outer.lock:
                        outer.served_full[name] = outer.served_full.get(name, 0) + 1
                        outer.finished_at[name] = time.time()
                except OSError:
                    pass

        class QuietHTTPServer(http.server.ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass  # intentional abort tests close sockets mid-transfer

        self.httpd = QuietHTTPServer(("127.0.0.1", port), Handler)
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

    def count_get(self, name):
        return len(self.requests_for(name))


def wait_until(desc, pred, timeout=15, interval=0.1):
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
    raise AssertionError(f"timeout waiting for {desc}; last={last}")


def fmsg(mid, fid, sn, size, origin_id="originPeer"):
    return {
        "id": mid, "type": "file", "file_id": fid, "saved_name": sn,
        "filename": sn, "size": size, "content": "", "sender_id": "src",
        "origin_id": origin_id, "lamport": 1, "ts": int(time.time()),
    }


def register_peer_and_push(node, peer_id, peer_port, msgs, platform="windows"):
    body = {
        "proto": 1, "msgs": msgs, "tombstones": [], "stars": [],
        "from": {"id": peer_id, "name": peer_id, "port": peer_port, "platform": platform},
    }
    st, _, res, raw = node.jreq("POST", "/api/sync/push", body=body)
    assert st == 200, f"push to node failed {st}: {raw[:200]}"
    return res


# ================= Windows tests =================

def T006_win_multi_source_fallback_when_origin_offline():
    data = b"W-MULTI-SOURCE-BYTES" * 5000
    sn = "w_multi_src.bin"
    m2 = MockPeer({sn: data}).start()
    dead_origin_port = free_port()  # nothing listening -> origin node offline
    try:
        with NodeProc(extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"}) as w:
            # Register origin (offline) first, then peer B (online, has file)
            register_peer_and_push(w, "winOriginDead", dead_origin_port, [], "windows")
            m = fmsg("wmsg-multi", "wfid-multi", sn, len(data), origin_id="winOriginDead")
            register_peer_and_push(w, "winPeerB", m2.port, [m], "windows")

            def arrived():
                p = w.dir / "ReceivedFiles" / sn
                return p.is_file() and p.read_bytes() == data
            wait_until("Windows receiver downloads from peer B when origin offline", arrived, timeout=20)
            assert m2.count_get(sn) >= 1, "fallback source M2 never received GET"
            reqs = m2.requests_for(sn)
            assert all(r["gk"] == w.group_key for r in reqs), f"missing/wrong group key on file fetch: {reqs[:2]}"
            st, _, fs, _ = w.jreq("GET", "/api/file_states")
            assert st == 200 and fs.get("wfid-multi") == "local_ready", f"file state not local_ready: {fs}"
            # Serving via /files works too
            assert w.req("GET", f"/files/{sn}")[2] == data
    finally:
        m2.stop()


def T006_win_download_dedup_same_file_id_5_times():
    data = bytes((i * 3) % 251 for i in range(120000))
    sn = "w_dedup_once.bin"
    m = MockPeer({sn: data})
    m.delays[sn] = 0.5  # slow stream so 5 pushes overlap in-flight
    m.start()
    try:
        with NodeProc(extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"}) as w:
            msg = fmsg("wmsg-dedup", "wfid-dedup-1", sn, len(data))
            for _ in range(5):
                register_peer_and_push(w, "peerDedup", m.port, [msg], "windows")
            p = w.dir / "ReceivedFiles" / sn
            wait_until("file downloaded to local_ready", lambda: p.is_file() and p.stat().st_size == len(data)
                       and w.jreq("GET", "/api/file_states")[2].get("wfid-dedup-1") == "local_ready", timeout=20)
            time.sleep(1.5)
            # Also push again after completion
            register_peer_and_push(w, "peerDedup", m.port, [msg], "windows")
            time.sleep(0.8)
            assert m.count_get(sn) == 1, f"file_id downloaded more than once ({m.count_get(sn)} times): {m.requests_for(sn)}"
            rec = json.loads((w.dir / "node_files.json").read_text(encoding="utf-8"))
            assert "wfid-dedup-1" in rec and rec["wfid-dedup-1"]["state"] == "local_ready" and rec["wfid-dedup-1"]["size"] == len(data)
    finally:
        m.stop()


def T006_win_range_resume_from_half_part():
    data = bytes((i * 13 + 7) % 251 for i in range(160000))
    sn = "w_resume_half.bin"
    m = MockPeer({sn: data})
    m.modes[sn] = "abort_first_half"  # first GET sends 50% then closes socket cleanly
    m.start()
    try:
        with NodeProc(extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"}) as w:
            msg = fmsg("wmsg-resume", "wfid-resume-1", sn, len(data))
            register_peer_and_push(w, "peerResume", m.port, [msg], "windows")
            p = w.dir / "ReceivedFiles" / sn
            wait_until("resumed download completes with exact bytes", lambda: p.is_file() and p.read_bytes() == data, timeout=25)
            reqs = m.requests_for(sn)
            assert len(reqs) >= 2, f"expected at least 2 GETs for resume, got {len(reqs)}"
            assert reqs[0]["range"] is None, f"first request unexpectedly had Range {reqs[0]['range']}"
            ranged = [r["range"] for r in reqs[1:] if r["range"]]
            assert ranged and ranged[0].startswith("bytes="), f"no Range header sent on retry: {reqs}"
            offset = int(ranged[0][6:].split("-")[0])
            assert 0 < offset < len(data), f"resume offset should be within (0, size), got {offset}"
            # After successful atomic rename no leftover .part for this file
            assert not list((w.dir / "ReceivedFiles").glob(f"{sn}*.part")), "leftover .part after successful publish"
    finally:
        m.stop()


def T006_win_atomic_part_no_partial_final_file():
    data = bytes((i % 251) for i in range(200000))
    sn = "w_atomic_partial.bin"
    m = MockPeer({sn: data})
    m.modes[sn] = "hang_partial"  # writes 30%, sleeps hang_sec, then sends remainder
    m.hang_sec = 2.5
    m.start()
    try:
        with NodeProc(extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"}) as w:
            msg = fmsg("wmsg-atomic", "wfid-atomic-1", sn, len(data))
            register_peer_and_push(w, "peerAtomic", m.port, [msg], "windows")
            recv_dir = w.dir / "ReceivedFiles"
            part_glob = f"{sn}*.part"
            # Wait until .part has >0 bytes while still in hang phase
            wait_until("part file receiving bytes mid-transfer", lambda: any(f.stat().st_size > 0 for f in recv_dir.glob(part_glob)), timeout=10)
            final_path = recv_dir / sn
            assert not final_path.exists(), f"official final file exposed before complete! {final_path}"
            # Wait until complete -> atomic rename appears with full exact bytes and .part removed
            wait_until("final file atomically published", lambda: final_path.is_file() and final_path.read_bytes() == data, timeout=15)
            assert not list(recv_dir.glob(part_glob)), ".part not cleaned after atomic publish"
    finally:
        m.stop()


def T006_win_priority_user_tap_first():
    sn_a, sn_b, sn_u = "w_prio_slow_a.bin", "w_prio_slow_b.bin", "w_prio_urgent.bin"
    m = MockPeer({sn_a: b"A" * 50000, sn_b: b"B" * 50000, sn_u: b"U" * 20000})
    m.delays[sn_a] = 3.5
    m.delays[sn_b] = 3.5
    m.delays[sn_u] = 0.1
    m.start()
    try:
        with NodeProc(extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"}) as w:
            ma = fmsg("wmsg-pa", "wfid-pa", sn_a, 50000)
            mb = fmsg("wmsg-pb", "wfid-pb", sn_b, 50000)
            mu = fmsg("wmsg-pu", "wfid-pu", sn_u, 20000)
            register_peer_and_push(w, "peerPrio", m.port, [ma], "windows")
            register_peer_and_push(w, "peerPrio", m.port, [mb], "windows")
            register_peer_and_push(w, "peerPrio", m.port, [mu], "windows")
            # Ensure slow A and slow B are occupying background workers
            wait_until("background slow A downloading", lambda: w.jreq("GET", "/api/file_states")[2].get("wfid-pa") == "downloading", timeout=10)
            # Push U into background queue by tapping? U was already auto-enqueued behind A/B; user now taps U explicitly.
            res = w.jreq("POST", "/api/file_fetch", body={"msg_id": "wmsg-pu"})
            assert res[0] == 200 and res[2].get("ok"), f"file_fetch failed: {res}"

            recv_dir = w.dir / "ReceivedFiles"
            t0 = time.monotonic()
            wait_until("urgent tapped file finishes ahead of slow background files",
                       lambda: (recv_dir / sn_u).is_file() and (recv_dir / sn_u).read_bytes() == b"U" * 20000, timeout=2.5)
            u_done_in = time.monotonic() - t0
            fs = w.jreq("GET", "/api/file_states")[2]
            assert fs.get("wfid-pb") != "local_ready", f"queued background file B should NOT have finished before urgent U: {fs}"
            assert u_done_in < 2.5, f"urgent file took too long: {u_done_in:.2f}s"
    finally:
        m.stop()


# ================= Java tests =================

def _j_local_file(n, sn):
    return n.dir / "files" / sn


def T006_java_range_resume_from_half_part():
    data = bytes((i * 17) % 251 for i in range(90000))
    sn = "j_resume_half.bin"
    m = MockPeer({sn: data})
    m.modes[sn] = "abort_first_half"
    m.abort_pct = 0.5
    m.start()
    try:
        with JavaNodeProc(group_key="7" * 48, extra_args=["fastRetry"]) as j:
            msg = fmsg("jmsg-resume", "jfid-resume-1", sn, len(data), origin_id="jPeerResume")
            register_peer_and_push(j, "jPeerResume", m.port, [msg], "android")
            p = _j_local_file(j, sn)
            wait_until("Java file resumes and completes exact bytes", lambda: p.is_file() and p.read_bytes() == data, timeout=20)
            reqs = m.requests_for(sn)
            assert len(reqs) >= 2, f"expected resume retry GETs, got {len(reqs)}"
            assert reqs[0]["range"] is None
            ranged = [r["range"] for r in reqs[1:] if r["range"] and r["range"].startswith("bytes=")]
            assert ranged, f"Java retry did not send Range header: {reqs}"
            off = int(ranged[0][6:].split("-")[0])
            assert 0 < off < len(data), f"Java resume offset invalid: {off}"
            fs = j.jreq("GET", "/api/file_states")[2]
            assert fs.get("jfid-resume-1") == "local_ready"
    finally:
        m.stop()


def T006_java_multi_source_fallback():
    data = b"JAVA-MULTI-SOURCE-PAYLOAD-" * 3000
    sn = "j_multi_fallback.bin"
    m2 = MockPeer({sn: data}).start()
    dead_origin = free_port()  # origin offline
    try:
        with JavaNodeProc(group_key="8" * 48, extra_args=["fastRetry"]) as j:
            register_peer_and_push(j, "jOriginOffline", dead_origin, [], "android")
            msg = fmsg("jmsg-mf", "jfid-mf", sn, len(data), origin_id="jOriginOffline")
            register_peer_and_push(j, "jPeerHolderB", m2.port, [msg], "android")
            p = _j_local_file(j, sn)
            wait_until("Java falls back to holder B when origin offline", lambda: p.is_file() and p.read_bytes() == data, timeout=20)
            assert m2.count_get(sn) >= 1
            assert all(r["gk"] == j.group_key for r in m2.requests_for(sn)), "Java file fetch missing X-Group-Key header"
            assert j.jreq("GET", "/api/file_states")[2].get("jfid-mf") == "local_ready"
            # Also served via Java node /files after cached locally
            assert j.req("GET", "/files/" + sn)[2] == data
    finally:
        m2.stop()


def T006_java_download_dedup_and_priority():
    dedup_data = bytes((i * 5) % 251 for i in range(100000))
    m = MockPeer({"j_dedup.bin": dedup_data, "j_s1.bin": b"S1" * 25000, "j_s2.bin": b"S2" * 25000, "j_u.bin": b"UU" * 10000})
    m.delays["j_dedup.bin"] = 0.6
    m.delays["j_s1.bin"] = 3.0
    m.delays["j_s2.bin"] = 3.0
    m.delays["j_u.bin"] = 0.1
    m.start()
    try:
        with JavaNodeProc(group_key="6" * 48, extra_args=["fastRetry"]) as j:
            # 1) Dedup: same file_id pushed 5 times while in flight
            md = fmsg("jmsg-dedup", "jfid-dedup", "j_dedup.bin", len(dedup_data))
            for _ in range(5):
                register_peer_and_push(j, "jDedupPeer", m.port, [md], "android")
            pd = _j_local_file(j, "j_dedup.bin")
            wait_until("Java dedup download completes", lambda: pd.is_file() and pd.read_bytes() == dedup_data, timeout=20)
            time.sleep(1.0)
            assert m.count_get("j_dedup.bin") == 1, f"Java downloaded same file_id {m.count_get('j_dedup.bin')} times"

            # 2) Priority: slow1 occupies Java background thread, slow2 queued behind it; user taps u
            ms1 = fmsg("jmsg-s1", "jfid-s1", "j_s1.bin", len(m.files["j_s1.bin"]))
            ms2 = fmsg("jmsg-s2", "jfid-s2", "j_s2.bin", len(m.files["j_s2.bin"]))
            register_peer_and_push(j, "jSlowPeer", m.port, [ms1], "android")
            register_peer_and_push(j, "jSlowPeer", m.port, [ms2], "android")
            # Put u message into store (it auto-queues behind s1/s2 on background queue)
            mu = fmsg("jmsg-u", "jfid-u", "j_u.bin", len(m.files["j_u.bin"]))
            register_peer_and_push(j, "jSlowPeer", m.port, [mu], "android")
            wait_until("Java slow1 downloading on background lane",
                       lambda: j.jreq("GET", "/api/file_states")[2].get("jfid-s1") == "downloading", timeout=10)
            st, _, rres, _ = j.jreq("POST", "/api/file_fetch", body={"msg_id": "jmsg-u"})
            assert st == 200 and rres.get("ok"), f"Java manual fetch failed: {st} {rres}"

            pu = _j_local_file(j, "j_u.bin")
            t0 = time.monotonic()
            wait_until("Java urgent user-tapped file downloads immediately on priority lane",
                       lambda: pu.is_file() and pu.read_bytes() == m.files["j_u.bin"], timeout=2.5)
            el = time.monotonic() - t0
            fs = j.jreq("GET", "/api/file_states")[2]
            assert fs.get("jfid-s2") != "local_ready", f"s2 queued behind slow1 should not be local_ready yet: {fs}"
            assert el < 2.5
            time.sleep(4.0)  # let background queue drain to verify promoted task not re-downloaded
            assert m.count_get("j_u.bin") == 1, f"promoted file re-downloaded by background lane: {m.requests_for('j_u.bin')}"
    finally:
        m.stop()


def T006_state_enum_all_valid_and_failed_after_retries():
    valid = set(peer_sync.FILE_STATES)
    assert valid == {"local_ready", "queued", "downloading", "waiting_peer", "failed"}
    sn = "j_fail_500.bin"
    m = MockPeer({sn: b"should-fail-until-fixed"})
    m.modes[sn] = "always_500"  # reachable HTTP server returning 500 -> retries exhaust -> failed
    m.start()
    try:
        with JavaNodeProc(group_key="5" * 48, extra_args=["fastRetry"]) as j:
            msg = fmsg("jmsg-fail", "jfid-fail", sn, len(m.files[sn]))
            register_peer_and_push(j, "jFailPeer", m.port, [msg], "android")
            seen_states = set()

            def reached_failed():
                fs = j.jreq("GET", "/api/file_states")[2]
                st = fs.get("jfid-fail")
                if st:
                    seen_states.add(st)
                return st == "failed"
            wait_until("Java reachable-but-500 source reaches failed after retries", reached_failed, timeout=20)
            assert seen_states <= valid, f"illegal state enum emitted by Java: {seen_states - valid}"
            # Must not create a partial official file on failure
            assert not _j_local_file(j, sn).exists(), "failed download exposed partial official file"

            # Manual retry click resets failed -> queued -> downloads once server fixed
            m.modes[sn] = "ok"
            st, _, rres, _ = j.jreq("POST", "/api/file_fetch", body={"msg_id": "jmsg-fail"})
            assert st == 200 and rres.get("ok"), f"manual retry click failed: {st} {rres}"
            p = _j_local_file(j, sn)
            wait_until("manual retry after failed succeeds once server healthy",
                       lambda: p.is_file() and p.read_bytes() == m.files[sn] and j.jreq("GET", "/api/file_states")[2].get("jfid-fail") == "local_ready",
                       timeout=15)
            fs_all = set(j.jreq("GET", "/api/file_states")[2].values())
            assert fs_all <= valid, f"non-enum state present: {fs_all - valid}"
    finally:
        m.stop()

    # Also verify Windows state enum values and failed transition on 500
    m2 = MockPeer({"w_fail_500.bin": b"fail-data"})
    m2.modes["w_fail_500.bin"] = "always_500"
    m2.start()
    try:
        with NodeProc(extra_env={"LINKDROP_DISABLE_PEER_UDP": "1"}) as w:
            mmsg = fmsg("wmsg-fail", "wfid-fail", "w_fail_500.bin", len(m2.files["w_fail_500.bin"]))
            register_peer_and_push(w, "wFailPeer", m2.port, [mmsg], "windows")
            seen_w = set()

            def w_failed():
                fs = w.jreq("GET", "/api/file_states")[2]
                st = fs.get("wfid-fail")
                if st:
                    seen_w.add(st)
                return st == "failed"
            wait_until("Windows reachable 500 source enters failed state", w_failed, timeout=20)
            assert seen_w <= valid, f"illegal Windows file state: {seen_w}"
            assert not (w.dir / "ReceivedFiles" / "w_fail_500.bin").exists()
            # User click resets failed and fetches once healthy
            m2.modes["w_fail_500.bin"] = "ok"
            w.jreq("POST", "/api/file_fetch", body={"msg_id": "wmsg-fail"})
            p = w.dir / "ReceivedFiles" / "w_fail_500.bin"
            wait_until("Windows manual retry succeeds after failed",
                       lambda: p.is_file() and p.read_bytes() == m2.files["w_fail_500.bin"], timeout=15)
    finally:
        m2.stop()


def T012_java_401_404_never_reports_waiting_peer():
    """401/403/404 must be treated as "file unavailable", never as "device not nearby"."""
    for mode in ("always_401", "always_404"):
        data = b"auth-or-missing" * 4000
        sn = "j_" + mode + ".bin"
        m = MockPeer({sn: data})
        m.modes[sn] = mode
        m.start()
        try:
            with JavaNodeProc(group_key="9" * 48, extra_args=["fastRetry"]) as j:
                fid = "jfid-" + mode
                msg = fmsg("jmsg-" + mode, fid, sn, len(data), origin_id="jAuthPeer")
                register_peer_and_push(j, "jAuthPeer", m.port, [msg], "android")
                wait_until(
                    mode + " classified as failed, not waiting_peer",
                    lambda: j.jreq("GET", "/api/file_states")[2].get(fid) == "failed",
                    timeout=15,
                )
                assert not _j_local_file(j, sn).is_file()
        finally:
            m.stop()


def T012_java_retries_waiting_file_when_peer_comes_online():
    """A file left in waiting_peer must resume as soon as the same peer is seen online again."""
    data = b"PEER-COMES-ONLINE-LATER" * 5000
    sn = "j_online_later.bin"
    dead_port = free_port()
    with JavaNodeProc(group_key="a" * 48, extra_args=["fastRetry"]) as j:
        fid = "jfid-online-later"
        msg = fmsg("jmsg-online-later", fid, sn, len(data), origin_id="jLatePeer")
        register_peer_and_push(j, "jLatePeer", dead_port, [msg], "android")
        wait_until(
            "file enters waiting_peer while peer is offline",
            lambda: j.jreq("GET", "/api/file_states")[2].get(fid) == "waiting_peer",
            timeout=10,
        )
        m = MockPeer({sn: data}, port=dead_port).start()
        try:
            # Same peer pushes a text message -> engine registers it as online and retries waiting files.
            dummy = {
                "id": "jmsg-late-peer-online", "type": "text", "content": "peer online",
                "sender_id": "src", "origin_id": "jLatePeer", "lamport": 2, "ts": int(time.time()),
            }
            register_peer_and_push(j, "jLatePeer", dead_port, [dummy], "android")
            p = _j_local_file(j, sn)
            wait_until(
                "waiting file fetched immediately after peer online",
                lambda: p.is_file() and p.read_bytes() == data,
                timeout=15,
            )
            assert j.jreq("GET", "/api/file_states")[2].get(fid) == "local_ready"
        finally:
            m.stop()


def T012_java_single_native_downloader_static():
    src = (Path(__file__).resolve().parent.parent / "android" / "src" / "com" / "filetransfer" / "node" / "PeerNodeEngine.java").read_text(encoding="utf-8")
    assert "newFixedThreadPool(2" in src, "background download queue is still single-threaded"
    seg = src[src.index("private int downloadFromPeerCode"):src.index("private static String readCrLfLine")]
    assert "status == 401 || status == 403 || status == 404) return 3" in seg
    assert "sock.setSoTimeout(45000)" in src
    assert "retryWaitingFilesNow" in src and "scheduleRecentMissingFiles" in src
    runtime = (Path(__file__).resolve().parent.parent / "android" / "src" / "com" / "filetransfer" / "app" / "AndroidNodeRuntime.java").read_text(encoding="utf-8")
    assert "PublicStore.export" in runtime and "onFileReady" in runtime


def T014_java_orphan_and_space_plus_filename_auto_fetch():
    """手机接收失败根因回归：①空格/加号/中文文件名必须能下载（旧版 URLEncoder 空格变+致404）；
    ②旧版残留的无状态文件必须被重试逻辑补下载。真 Java 引擎 + 真 Python 源节点。"""
    import tempfile
    with NodeProc() as n:
        name = "测试 文件+plus.apk"
        data = b"t014-orphan-space-plus-bytes" * 512
        body, ct = multipart_body({"sender_id": "pc", "device_name": "电脑"}, "file", name, data)
        st, _, up, _ = n.jreq("POST", "/api/upload", body=body, headers={"Content-Type": ct})
        assert st == 200
        m = up["message"]
        sn, size = m["saved_name"], m["size"]
        assert " " in sn and "+" in sn, sn
        info = n.jreq("GET", "/api/info")[2]

        # A+B) JVM 真引擎：编码断言 + 残留无状态文件经 retryWaitingFilesNow 补下载、字节一致
        core = compile_node_java()
        cls = compile_java_test_main(REPO / "tests" / "java" / "NodeFileFixMain.java", f"{core};{ZXING_JAR}")
        root = Path(tempfile.mkdtemp(prefix="ld_t014_"))
        try:
            rc, out, err = run_java_main(
                "NodeFileFixMain", f"{core};{cls};{ZXING_JAR}",
                [str(root), str(REPO / "web"), str(free_port()), str(n.port), info["node_id"], sn, str(size)],
                timeout=90)
            assert rc == 0, f"NodeFileFixMain rc={rc}\n{out}\n{err[-2000:]}"
            assert "OK urlEncode path-safe" in out, out
            assert "OK orphan file auto-fetched" in out, out
        finally:
            import shutil
            shutil.rmtree(root, ignore_errors=True)

        # C) 正常 push 路径：含空格文件名的新文件也必须自动下载成功（非残留路径）
        with JavaNodeProc(node_name="T014手机") as j:
            msg = {"id": "t014-push-msg", "type": "file", "file_id": "t014pushfid00001",
                   "saved_name": sn, "filename": sn, "size": size,
                   "sender_id": "pc", "device_name": "电脑", "origin_id": info["node_id"],
                   "lamport": 9, "ts": int(time.time())}
            st2, _, _, _ = j.jreq("POST", "/api/sync/push", body={
                "proto": 1, "msgs": [msg],
                "from": {"id": info["node_id"], "port": n.port, "platform": "windows"}})
            assert st2 == 200
            ok = False
            deadline = time.time() + 25
            while time.time() < deadline:
                fs = j.jreq("GET", "/api/file_states")[2]
                if fs.get("t014pushfid00001") == "local_ready":
                    ok = True
                    break
                time.sleep(0.4)
            assert ok, f"push-path file with spaces not downloaded: {j.jreq('GET', '/api/file_states')[2]}"


def T014_java_upgrade_rescues_failed_files_once():
    """升级一次性抢救：旧版标成 failed 的文件，升级到修复版后自动重试成功；
    同版本内 failed 仍等手动点（RISK-03 不破坏）。"""
    import shutil
    import tempfile
    sn = "升级抢救.bin"
    data = b"rescue-after-upgrade" * 300
    m = MockPeer({sn: data}).start()
    m.modes[sn] = "always_404"
    jdir = Path(tempfile.mkdtemp(prefix="ld_t014_up_"))
    try:
        j1 = JavaNodeProc(data_dir=jdir, node_name="T014升级前")
        j1.start()
        try:
            register_peer_and_push(j1, "mockSrc", m.port,
                                   [fmsg("t014-up-msg", "t014upfid000001", sn, len(data), "mockSrc")])
            wait_until("failed state", lambda: j1.jreq("GET", "/api/file_states")[2].get("t014upfid000001") == "failed", timeout=30)
        finally:
            j1.stop(clean=False)
        # 模拟旧版本写下的配置：版本号改回 1.7.3
        cfgp = jdir / "node_config.json"
        cfg = json.loads(cfgp.read_text(encoding="utf-8"))
        cfg["last_app_version"] = "1.7.3"
        cfgp.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        # 源恢复正常，新版引擎启动应一次性抢救 failed
        m.modes[sn] = "ok"
        j2 = JavaNodeProc(data_dir=jdir, node_name="T014升级后")
        j2.start()
        try:
            register_peer_and_push(j2, "mockSrc", m.port, [])  # 重新发现对端（真实场景由心跳/push 完成）
            wait_until("rescued to local_ready",
                       lambda: j2.jreq("GET", "/api/file_states")[2].get("t014upfid000001") == "local_ready", timeout=30)
        finally:
            j2.stop(clean=False)
    finally:
        m.stop()
        shutil.rmtree(jdir, ignore_errors=True)


def T016_java_download_broadcasts_progress_and_speed():
    """手机在后台收文件时前台不能什么都没有：真 Java 节点下载期间，UI 广播必须
    带 pct + bytesPerSec，pct 真的在往上走、速度至少出现一次正数，最后真的 local_ready。"""
    data = bytes((i * 7) % 251 for i in range(32 * 1024)) * 64      # 2MB
    m = MockPeer({"t016_speed.bin": data})
    m.modes["t016_speed.bin"] = "throttle"
    m.throttle_chunk = 32 * 1024
    m.throttle_sleep = 0.05                                          # 64 块 ≈ 3.2s，够抓多帧
    m.start()
    try:
        with JavaNodeProc(group_key="b" * 48, extra_args=["fastRetry"]) as j:
            ws = j.ws(headers={"X-Group-Key": j.group_key})
            frames = []
            try:
                msg = fmsg("t016-msg", "t016fid-speed", "t016_speed.bin", len(data))
                register_peer_and_push(j, "t016Peer", m.port, [msg], "android")
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline:
                    try:
                        obj = ws.recv_json(timeout=1.0)
                    except (TimeoutError, EOFError):
                        if j.jreq("GET", "/api/file_states")[2].get("t016fid-speed") == "local_ready":
                            break
                        continue
                    if not isinstance(obj, dict) or obj.get("type") != "recv_progress":
                        continue
                    if obj.get("id") != "t016-msg":
                        continue
                    frames.append(obj)
                    if int(obj.get("pct") or 0) >= 100:
                        break
            finally:
                ws.close()

            assert frames, "手机节点下载期间一条 recv_progress 广播都没收到"
            pcts, speeds = [], []
            for f in frames:
                assert "bytesPerSec" in f, f"recv_progress 缺 bytesPerSec 键: {f!r}"
                bps = f["bytesPerSec"]
                assert isinstance(bps, int) and not isinstance(bps, bool) and bps >= 0, \
                    f"bytesPerSec 必须是非负整数: {f!r}"
                speeds.append(bps)
                pct = f.get("pct")
                assert isinstance(pct, (int, float)) and not isinstance(pct, bool), f"pct 非法: {f!r}"
                pcts.append(int(pct))

            assert pcts == sorted(pcts), f"pct 倒退了: {pcts}"
            assert len(set(pcts)) >= 2, f"pct 只有一个值，进度根本没在动: {pcts}"
            assert any(s > 0 for s in speeds), f"bytesPerSec 全是 0，速度算不出来: {speeds}"
            assert max(speeds) < 500 * 1024 * 1024, f"速度离谱（不可能超过 500MB/s）: {max(speeds)}"

            wait_until("Java throttled download reaches local_ready",
                       lambda: j.jreq("GET", "/api/file_states")[2].get("t016fid-speed") == "local_ready",
                       timeout=25)
            local = _j_local_file(j, "t016_speed.bin")
            wait_until("Java throttled file lands with exact bytes",
                       lambda: local.is_file() and local.read_bytes() == data, timeout=15)
    finally:
        m.stop()


CASES = {k: v for k, v in globals().items() if k.startswith(("T006_", "T012_", "T014_", "T016_"))}

if __name__ == "__main__":
    run_cases(CASES)
