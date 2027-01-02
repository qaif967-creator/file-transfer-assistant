#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared stdlib-only test runner and protocol helpers for LinkDrop tests.

Every test module calls `run_cases(CASES)` which writes:
  {"tests":[{"name":"...","status":"passed"|"failed"}], "passed":n, "failed":m, "total":n}
and exits 0 iff failed == 0. Uses http.client / raw sockets directly (never system proxy).
"""
import argparse
import base64
import hashlib
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.parse
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PY313 = r"C:\Users\25802\.workbuddy\binaries\python\versions\3.13.12\python.exe"
JDK = r"C:\Users\25802\.workbuddy\binaries\android\jdk-17.0.21.1+2"
JAVA = JDK + r"\bin\java.exe"
JAVAC = JDK + r"\bin\javac.exe"
ANDROID_JAR = r"C:\Users\25802\.workbuddy\binaries\android\sdk\platforms\android-34\android.jar"
ANDROID_BT = r"C:\Users\25802\.workbuddy\binaries\android\sdk\build-tools\34.0.0"
NODE_EXE = r"C:\Users\25802\.workbuddy\binaries\node\versions\22.23.4-6\node.exe"


def run_cases(cases, report_path=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", default=report_path)
    parser.add_argument("--only", default="")
    args, _ = parser.parse_known_args()
    rp = Path(args.report) if args.report else None
    results = []
    for name, fn in cases.items():
        if args.only and args.only not in name:
            continue
        t0 = time.monotonic()
        try:
            fn()
            dt = time.monotonic() - t0
            results.append({"name": name, "status": "passed", "duration_s": round(dt, 3)})
            print(f"[PASS] {name} ({dt:.2f}s)", flush=True)
        except Exception as e:
            dt = time.monotonic() - t0
            tb = traceback.format_exc()
            results.append({"name": name, "status": "failed", "error": f"{type(e).__name__}: {e}"})
            print(f"[FAIL] {name} ({dt:.2f}s): {e}\n{tb}", flush=True)
    passed = sum(1 for r in results if r["status"] == "passed")
    failed = len(results) - passed
    payload = {"tests": results, "passed": passed, "failed": failed, "total": len(results)}
    if rp:
        rp.parent.mkdir(parents=True, exist_ok=True)
        tmp = rp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, rp)
    print(f"SUMMARY passed={passed} failed={failed} total={len(results)}", flush=True)
    sys.exit(0 if failed == 0 else 1)


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def http_req(method, host, port, path, body=None, headers=None, timeout=10, source_address=None):
    hdrs = dict(headers or {})
    data = body
    if isinstance(body, (dict, list)) and not any(k.lower() == "content-type" for k in hdrs):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection(host, port, timeout=timeout, source_address=source_address)
    try:
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        rb = resp.read()
        hdict = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdict, rb
    finally:
        conn.close()


def http_json(method, host, port, path, body=None, headers=None, timeout=10, source_address=None):
    st, hd, rb = http_req(method, host, port, path, body, headers, timeout, source_address)
    try:
        obj = json.loads(rb.decode("utf-8")) if rb else None
    except Exception:
        obj = None
    return st, hd, obj, rb


def multipart_body(fields, file_field=None, filename=None, content=b"", content_type="application/octet-stream"):
    boundary = "----LDTestBoundary" + hashlib.md5(os.urandom(8)).hexdigest()
    parts = []
    for k, v in (fields or {}).items():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{str(v)}\r\n".encode("utf-8"))
    if file_field is not None:
        head = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; "
            f"filename=\"{filename}\"\r\nContent-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        parts.append(head + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class WsClient:
    """Minimal RFC6455 WebSocket client (masked client frames, ping/pong, fragmentation)."""

    def __init__(self):
        self.sock = None
        self.seen = []

    def connect(self, host, port, path="/ws", headers=None, timeout=8, source_ip=None):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        if source_ip:
            s.bind((source_ip, 0))
        s.connect((host, port))
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host}:{port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        raw = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")
        s.sendall(raw)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                raise RuntimeError("WS handshake closed by peer")
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        status_line = head.decode("latin1").splitlines()[0]
        if " 101 " not in f" {status_line} " and not status_line.startswith("HTTP/1.1 101"):
            self.sock = s
            raise RuntimeError(f"WS handshake failed: {status_line}; body={rest[:200]!r}")
        self.sock = s
        self._buf = rest
        return self

    def _read_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("WS socket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send_frame(self, opcode, payload=b""):
        mask = os.urandom(4)
        b0 = 0x80 | (opcode & 0x0F)
        n = len(payload)
        hdr = bytearray([b0])
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack(">H", n))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack(">Q", n))
        hdr.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(hdr) + masked)

    def send_text(self, text):
        self.send_frame(0x1, text.encode("utf-8") if isinstance(text, str) else text)

    def send_json(self, obj):
        self.send_text(json.dumps(obj, ensure_ascii=False))

    def recv_msg(self, timeout=8):
        deadline = time.monotonic() + timeout
        frags = bytearray()
        frag_op = None
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("WS recv timed out")
            self.sock.settimeout(max(0.05, rem))
            b1, b2 = self._read_exact(2)
            fin = bool(b1 & 0x80)
            op = b1 & 0x0F
            masked = bool(b2 & 0x80)
            ln = b2 & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self._read_exact(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else None
            data = self._read_exact(ln)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if op == 0x8:
                raise EOFError("WS close frame received")
            if op == 0x9:
                self.send_frame(0xA, data)
                continue
            if op == 0xA:
                continue
            if op in (0x1, 0x2):
                frag_op = op
                frags.extend(data)
            elif op == 0x0 and frag_op is not None:
                frags.extend(data)
            else:
                continue
            if fin:
                return bytes(frags).decode("utf-8")

    def recv_json(self, timeout=8):
        while True:
            txt = self.recv_msg(timeout)
            try:
                obj = json.loads(txt)
            except Exception:
                continue
            self.seen.append(obj)
            return obj

    def recv_until(self, pred, timeout=10):
        deadline = time.monotonic() + timeout
        for obj in list(self.seen):
            if pred(obj):
                self.seen.remove(obj)
                return obj
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"WS condition not met within {timeout}s; seen_types={[x.get('type') for x in self.seen[-20:]]}")
            obj = self.recv_json(rem)
            if pred(obj):
                return obj

    def close(self):
        try:
            if self.sock:
                try:
                    self.send_frame(0x8, b"")
                except Exception:
                    pass
                self.sock.close()
        except Exception:
            pass
        self.sock = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class NodeProc:
    """Runs an isolated headless Python LinkDrop node in its own temp data directory."""

    def __init__(self, port=None, group_key=None, node_name=None, extra_env=None, script=None, data_dir=None):
        self.port = port or free_port()
        self.dir = Path(data_dir) if data_dir else Path(tempfile.mkdtemp(prefix=f"ld_node_{self.port}_"))
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.dir / "node_stdout.log"
        self.proc = None
        self.group_key = group_key
        self.node_name = node_name
        self.extra_env = dict(extra_env or {})
        self.script = script

    def start(self, timeout=25):
        env = dict(os.environ)
        env["LINKDROP_DATA_DIR"] = str(self.dir)
        env["LINKDROP_PORT"] = str(self.port)
        env["LINKDROP_SERVER_ONLY"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env.setdefault("LINKDROP_DISABLE_DISCOVERY", "1")
        if self.group_key:
            env["LINKDROP_GROUP_KEY"] = self.group_key
        if self.node_name:
            env["LINKDROP_NODE_NAME"] = self.node_name
        env.update(self.extra_env)
        lf = open(self.log_path, "wb")
        self._lf = lf
        cmd = [PY313, "-X", "utf8", self.script or str(REPO / "app.py")]
        self.proc = subprocess.Popen(cmd, cwd=str(self.dir), env=env, stdout=lf, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"node on port {self.port} exited early rc={self.proc.returncode}: {self.log_path.read_text(encoding='utf-8', errors='replace')[-2000:]}")
            try:
                st, _, _ = http_req("GET", "127.0.0.1", self.port, "/api/info", timeout=2)
                if st in (200, 401):
                    cfg_file = self.dir / "peer_config.json"
                    if cfg_file.is_file():
                        try:
                            import json as _json
                            cfg = _json.loads(cfg_file.read_text(encoding="utf-8"))
                            if not self.group_key:
                                self.group_key = cfg.get("group_key")
                            if not getattr(self, "node_id", None):
                                self.node_id = cfg.get("node_id")
                        except Exception:
                            pass
                    return self
            except Exception:
                pass
            time.sleep(0.2)
        raise RuntimeError(f"node on port {self.port} did not become ready: {self.log_path.read_text(encoding='utf-8', errors='replace')[-2000:]}")

    def req(self, method, path, body=None, headers=None, timeout=10):
        return http_req(method, "127.0.0.1", self.port, path, body, headers, timeout)

    def jreq(self, method, path, body=None, headers=None, timeout=10):
        return http_json(method, "127.0.0.1", self.port, path, body, headers, timeout)

    def ws(self, headers=None, timeout=8):
        return WsClient().connect("127.0.0.1", self.port, "/ws", headers=headers, timeout=timeout)

    def stop(self, clean=True):
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=8)
                except Exception:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
        except Exception:
            pass
        try:
            if self._lf:
                self._lf.close()
        except Exception:
            pass
        if clean:
            for _ in range(10):
                try:
                    shutil.rmtree(self.dir)
                    break
                except OSError:
                    time.sleep(0.2)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop(clean=True)


def compile_java(sources, out_dir, bootclasspath=None, classpath=None, source_level="8"):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cmd = [JAVAC, "-J-Duser.language=en", "-encoding", "UTF-8", "-source", source_level, "-target", source_level]
    if bootclasspath:
        cmd += ["-bootclasspath", str(bootclasspath)]
    if classpath:
        cmd += ["-cp", str(classpath)]
    cmd += ["-d", str(out)] + [str(s) for s in sources]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    return p.returncode, p.stdout + "\n" + p.stderr


def run_java_main(main_class, classpath, args=None, timeout=120, cwd=None):
    cmd = [JAVA, "-cp", str(classpath), main_class] + [str(a) for a in (args or [])]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=str(cwd) if cwd else None)
    return p.returncode, p.stdout, p.stderr


ZXING_JAR = str(REPO / "android" / "libs" / "zxing-core.jar")
_COMPILED_CACHE = {}


def compile_node_java(force=False):
    """Compile pure Java node package once per Python process into a temp classes dir."""
    if not force and "classes" in _COMPILED_CACHE and Path(_COMPILED_CACHE["classes"]).is_dir():
        return _COMPILED_CACHE["classes"]
    tmp = Path(tempfile.mkdtemp(prefix="ld_node_classes_"))
    classes = tmp / "classes"
    src_dir = REPO / "android" / "src" / "com" / "filetransfer" / "node"
    sources = sorted(src_dir.glob("*.java"))
    rc, out = compile_java(sources, classes, classpath=ZXING_JAR, source_level="8")
    assert rc == 0, f"javac node core failed:\n{out}"
    _COMPILED_CACHE["classes"] = str(classes)
    _COMPILED_CACHE["root"] = str(tmp)
    return str(classes)


def compile_java_test_main(java_file, classpath, force=False):
    key = "testcls:" + str(java_file)
    if not force and key in _COMPILED_CACHE:
        return _COMPILED_CACHE[key]
    tmp = Path(tempfile.mkdtemp(prefix="ld_testcls_"))
    rc, out = compile_java([java_file], tmp, classpath=classpath, source_level="8")
    assert rc == 0, f"javac test main failed ({java_file}):\n{out}"
    _COMPILED_CACHE[key] = str(tmp)
    return str(tmp)


import queue
import threading


class JavaNodeProc:
    """Long-running Java PeerNodeEngine process (tests/java/NodeServerTestMain.java)."""

    def __init__(self, data_dir=None, preferred_port=None, group_key=None, node_name="Java节点",
                 udp_port=-1, main_class="NodeServerTestMain", main_java=None, extra_args=None):
        self.dir = Path(data_dir) if data_dir else Path(tempfile.mkdtemp(prefix="ld_jnode_"))
        self.dir.mkdir(parents=True, exist_ok=True)
        self.port = preferred_port or free_port()
        self.group_key = group_key
        self.node_name = node_name
        self.udp_port = udp_port
        self.main_class = main_class
        self.main_java = main_java or (REPO / "tests" / "java" / "NodeServerTestMain.java")
        self.extra_args = list(extra_args or [])
        self.proc = None
        self.stderr_path = self.dir / "java_stderr.log"
        self._stderr_f = None
        self._q = queue.Queue()

    def start(self, timeout=30):
        core_classes = compile_node_java()
        test_classes = compile_java_test_main(self.main_java, f"{core_classes};{ZXING_JAR}")
        cp = f"{core_classes};{test_classes};{ZXING_JAR}"
        cmd = [JAVA, "-Dfile.encoding=UTF-8", "-cp", cp, self.main_class,
               str(self.dir), str(self.port), self.group_key or "-", self.node_name,
               str(self.udp_port), str(REPO / "web")] + [str(a) for a in self.extra_args]
        self._stderr_f = open(self.stderr_path, "wb")
        self.proc = subprocess.Popen(cmd, cwd=str(self.dir), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=self._stderr_f)

        def reader():
            try:
                for line in iter(self.proc.stdout.readline, b""):
                    self._q.put(line.decode("utf-8", "replace").rstrip("\r\n"))
            except Exception:
                pass
            self._q.put(None)

        threading.Thread(target=reader, daemon=True).start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                line = self._q.get(timeout=max(0.05, deadline - time.monotonic()))
            except queue.Empty:
                break
            if line is None:
                break
            if line.startswith("READY|"):
                _, p, nid, gk = line.split("|", 3)
                self.port = int(p)
                self.node_id = nid
                self.group_key = gk
                return self
        err = self.stderr_path.read_text(encoding="utf-8", errors="replace")[-3000:] if self.stderr_path.exists() else ""
        self.stop()
        raise RuntimeError(f"Java node failed to become READY: {err}")

    def req(self, method, path, body=None, headers=None, timeout=15):
        return http_req(method, "127.0.0.1", self.port, path, body, headers, timeout=timeout)

    def jreq(self, method, path, body=None, headers=None, timeout=15):
        return http_json(method, "127.0.0.1", self.port, path, body, headers, timeout=timeout)

    def ws(self, headers=None, timeout=8):
        return WsClient().connect("127.0.0.1", self.port, "/ws", headers=headers, timeout=timeout)

    def stop(self, clean=True):
        self._keep_dir = not clean
        try:
            if self.proc and self.proc.poll() is None:
                try:
                    self.proc.stdin.close()
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=8)
                except Exception:
                    self.proc.terminate()
                    try:
                        self.proc.wait(timeout=4)
                    except Exception:
                        self.proc.kill()
                        self.proc.wait(timeout=4)
        except Exception:
            pass
        try:
            if self.proc and self.proc.stdout:
                self.proc.stdout.close()
        except Exception:
            pass
        try:
            if self._stderr_f:
                self._stderr_f.close()
        except Exception:
            pass
        if getattr(self, "_keep_dir", False):
            return
        for _ in range(10):
            try:
                shutil.rmtree(self.dir)
                break
            except OSError:
                time.sleep(0.2)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
