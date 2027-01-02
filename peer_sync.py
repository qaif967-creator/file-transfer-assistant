#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""peer_sync.py — LinkDrop 去中心对等同步核心（Windows 端）。

本模块只用 Python 标准库（不 import FastAPI/uvicorn），包含：
- 设备圈配置、群组密钥、邀请票据与 6 位配对码（NodeConfig）
- 冲突无关消息存储：G-Set 并集、墓碑集合、星标 LWW、Lamport 逻辑钟（HistoryStore）
- 旧 history.json 自动迁移与 .bak 三段保护（绝不把读失败当空历史覆盖）
- 文件映射 / 重试计数 / 聊天背景版本持久化

网络同步、UDP 发现与下载队列也在本模块中（T-005 / T-006 扩展）。
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import queue
import secrets
import socket
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

# ================= 风控与协议常量（唯一对应 PRD 06 RISK 表） =================
PROTO = 1
APP_VERSION_PEER = "1.7.0"
SYNC_HTTP_TIMEOUT = 5.0            # RISK-01 sync_http_timeout_ms = 5000
PEER_HEARTBEAT_TTL = 10.0          # RISK-02 peer_heartbeat_ttl_ms = 10000
PEER_BEACON_INTERVAL = 2.0         # 心跳广播间隔（秒）
FILE_DOWNLOAD_MAX_RETRIES = 3      # RISK-03 file_download_max_retries
WAITING_PEER_RETRY_SEC = 20.0      # RISK-04 waiting_peer_retry_ms = 20000
SYNC_PULL_BATCH_MAX = 500          # RISK-05 sync_pull_batch_max
PAIR_FAIL_COOLDOWN_SEC = 30.0      # RISK-06 pair_fail_cooldown_ms = 30000
PAIR_FAIL_MAX_ATTEMPTS = 5         # RISK-07 pair_fail_max_attempts
PAIR_TICKET_TTL_MS = 300000        # RISK-08 pair_ticket_ttl_ms = 300000

PEER_DISCOVERY_PORT = 53318        # 独立对等发现端口（与旧 53317 区分）
PEER_BEACON_PREFIX = "LDPEER1"
DEFAULT_LAN_GROUP_KEY = "linkdrop-open-lan-default-v1-shared"
BG_MAX_BYTES = 20 * 1024 * 1024
AUTO_FILE_LIMIT = 200 * 1024 * 1024
RANGE_CONCURRENT_MIN_BYTES = 10 * 1024 * 1024  # >= 10MB 启用多路并发 Range 拉取
RANGE_CONCURRENT_MAX_WORKERS = 4
RANGE_CHUNK_SIZE = 4 * 1024 * 1024             # 4MB 分片元数据粒度
RAW_UPLOAD_CHUNK_SIZE = 262144                 # 256KB 流式直传缓冲

PLATFORMS = ("windows", "android")
NODE_ROLES = ("peer",)
FILE_STATES = ("local_ready", "queued", "downloading", "waiting_peer", "failed")
SYNC_KINDS = ("text", "image", "file", "tombstone", "star", "background")
HTTP_AUTH_CODES = ("UNAUTHORIZED", "PAIR_REQUIRED", "PAIR_INVALID", "INVALID_TICKET")
ERROR_CODES = ("INVALID_MESSAGE", "FILE_TOO_LARGE", "PEER_UNREACHABLE", "RANGE_NOT_SATISFIABLE")
MSG_TYPES = ("text", "image", "file")


def now_ms() -> int:
    return int(time.time() * 1000)


def _read_json(path: Path):
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _read_json_list_file(path: Path) -> Optional[List[Any]]:
    if not path.exists():
        return None
    try:
        obj = _read_json(path)
        if not isinstance(obj, list):
            return None
        return obj
    except Exception:
        return None


def write_json_atomic(path: Path, obj: Any, keep_bak: bool = True) -> None:
    """临时文件 + 校验备份 + os.replace 原子替换。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    bak = path.with_name(path.name + ".bak")
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    try:
        tmp.write_text(text, encoding="utf-8")
        if keep_bak and path.exists() and _read_json_list_file(path) is not None:
            try:
                bak.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def safe_name(name: str) -> str:
    """与 app.safe_filename 一致的文件名清理（纯标准库，防路径穿越）。"""
    import re
    n = (name or "").replace("\\", "/").split("/")[-1]
    n = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", n).strip().rstrip(".")
    if not n:
        n = "未命名文件"
    if len(n) > 180:
        stem, dot, ext = n.rpartition(".")
        n = (stem[:150] + dot + ext[:30]) if dot else n[:180]
    return n


def unique_dest(directory: Path, filename: str) -> Path:
    name = safe_name(filename)
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    for i in range(100000):
        suffix = "" if i == 0 else f" ({i})"
        cand = directory / f"{stem}{suffix}{dot}{ext}"
        if not cand.exists():
            return cand
    return directory / f"{stem}_{uuid.uuid4().hex[:8]}{dot}{ext}"


def hmac_hex(key: str, msg: str) -> str:
    return hmac.new(key.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def sha256_file(path: Path, chunk_size: int = 262144) -> str:
    """分块流式计算文件 SHA-256（小写十六进制），内存占用恒定，适合大文件。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _normalize_sha256(val: Any) -> str:
    """仅接受 64 位十六进制字符串并转小写，其余一律返回空串。"""
    if not isinstance(val, str):
        return ""
    s = val.strip().lower()
    if len(s) != 64:
        return ""
    for ch in s:
        if ch not in "0123456789abcdef":
            return ""
    return s


def _platform_to_device_type(platform: str) -> str:
    p = str(platform or "").strip().lower()
    if p in {"windows", "macos", "darwin", "linux", "desktop"}:
        return "desktop"
    if p in {"android", "ios", "phone"}:
        return "phone"
    if p in {"ipad", "tablet"}:
        return "tablet"
    return "unknown"


# ================= 节点配置与群组密钥 =================
class NodeConfig:
    def __init__(self, data_dir: Path, group_key: Optional[str] = None, node_name: Optional[str] = None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "peer_config.json"
        self._lock = threading.RLock()
        self._init_group_key = group_key
        self._init_node_name = node_name
        self.load()

    def load(self) -> None:
        with self._lock:
            raw: Dict[str, Any] = {}
            if self.path.exists():
                try:
                    obj = _read_json(self.path)
                    if isinstance(obj, dict):
                        raw = obj
                    else:
                        raise ValueError("config root not object")
                except Exception:
                    # 配置损坏：备份后重建，不静默丢弃证据
                    try:
                        os.replace(self.path, self.path.with_name(f"peer_config.json.bad_{now_ms()}"))
                    except OSError:
                        pass
                    raw = {}
            gk = raw.get("group_key")
            if not (isinstance(gk, str) and 16 <= len(gk) <= 128):
                gk = self._init_group_key if (self._init_group_key and len(self._init_group_key) >= 16) else DEFAULT_LAN_GROUP_KEY
            nid = raw.get("node_id")
            if not (isinstance(nid, str) and len(nid) >= 16):
                nid = uuid.uuid4().hex
            nn = raw.get("node_name")
            if not (isinstance(nn, str) and nn.strip()):
                nn = self._init_node_name or socket.gethostname() or "电脑"
            self.node_id = nid
            self.group_key = gk
            self.node_name = nn[:32]
            self.lamport = int(raw.get("lamport") or 0)
            self.origin_seq = int(raw.get("origin_seq") or 0)
            self.tickets: Dict[str, int] = {str(k): int(v) for k, v in (raw.get("tickets") or {}).items() if isinstance(v, (int, float))}
            self.codes: Dict[str, int] = {str(k): int(v) for k, v in (raw.get("codes") or {}).items() if isinstance(v, (int, float))}
            self.seeds: List[str] = []
            for s in (raw.get("seeds") or []):
                if not isinstance(s, str):
                    continue
                item = s.strip()
                if ":" not in item:
                    continue
                h, _, ps = item.rpartition(":")
                try:
                    pt = int(ps)
                except ValueError:
                    continue
                if not h or pt <= 0 or pt > 65535:
                    continue
                if is_invalid_seed_host(h, allow_loopback=True):
                    continue
                self.seeds.append(item)
            self.save()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "node_id": self.node_id,
            "group_key": self.group_key,
            "node_name": self.node_name,
            "lamport": self.lamport,
            "origin_seq": self.origin_seq,
            "tickets": self.tickets,
            "codes": self.codes,
            "seeds": self.seeds,
        }

    def save(self) -> None:
        with self._lock:
            path = self.path
            tmp = path.with_name(f"peer_config.json.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
            tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)

    def matches_key(self, key: Optional[str]) -> bool:
        if not key:
            return False
        k = str(key).encode("utf-8")
        return hmac.compare_digest(self.group_key.encode("utf-8"), k) or hmac.compare_digest(DEFAULT_LAN_GROUP_KEY.encode("utf-8"), k)

    def _prune_expired(self) -> None:
        now = now_ms()
        self.tickets = {k: v for k, v in self.tickets.items() if v > now}
        self.codes = {k: v for k, v in self.codes.items() if v > now}

    def new_invite(self, ip: str, port: int) -> Dict[str, Any]:
        with self._lock:
            self._prune_expired()
            exp = now_ms() + PAIR_TICKET_TTL_MS
            ticket = secrets.token_hex(16)
            code = f"{secrets.randbelow(1000000):06d}"
            for _ in range(50):
                if code not in self.codes:
                    break
                code = f"{secrets.randbelow(1000000):06d}"
            self.tickets[ticket] = exp
            self.codes[code] = exp
            self.save()
            return {
                "v": 1,
                "app": "linkdrop",
                "type": "invite",
                "gk": self.group_key,
                "ip": ip,
                "port": int(port),
                "ticket": ticket,
                "code": code,
                "node": self.node_name,
            }

    def add_ticket_pair(self, ticket: str, code: str) -> None:
        """恢复已生成的票据（如重启后恢复或测试注入）。"""
        with self._lock:
            exp = now_ms() + PAIR_TICKET_TTL_MS
            self.tickets[ticket] = exp
            self.codes[code] = exp
            self.save()

    def verify_ticket(self, ticket: str) -> bool:
        if not ticket or not isinstance(ticket, str):
            return False
        with self._lock:
            before = len(self.tickets)
            self._prune_expired()
            if len(self.tickets) != before:
                self.save()
            for t, exp in self.tickets.items():
                if exp > now_ms() and hmac.compare_digest(t.encode("utf-8"), ticket.encode("utf-8")):
                    return True
            return False

    def verify_code(self, code: str) -> bool:
        if not code or not isinstance(code, str) or not code.isdigit() or len(code) != 6:
            return False
        with self._lock:
            self._prune_expired()
            for c, exp in self.codes.items():
                if exp > now_ms() and hmac.compare_digest(c.encode("utf-8"), code.encode("utf-8")):
                    return True
            return False

    def rotate_group_key(self) -> str:
        with self._lock:
            self.group_key = secrets.token_hex(24)
            self.tickets = {}
            self.codes = {}
            self.save()
            return self.group_key

    def tick_lamport(self) -> int:
        with self._lock:
            self.lamport += 1
            self.save()
            return self.lamport

    def observe_lamport(self, remote_lamport: int) -> int:
        with self._lock:
            if remote_lamport > self.lamport:
                self.lamport = remote_lamport
                self.save()
            return self.lamport

    def next_origin_seq(self) -> int:
        with self._lock:
            self.origin_seq += 1
            self.save()
            return self.origin_seq

    def add_seed(self, host: str, port: int) -> None:
        h = str(host or "").strip().strip("[]")
        if not h or h in ("localhost", "::1") or h.startswith("127.") or h.startswith("::1"):
            return
        if is_invalid_seed_host(h, allow_loopback=False):
            return
        item = f"{h}:{int(port)}"
        with self._lock:
            if item not in self.seeds:
                self.seeds.append(item)
                self.save()


# ================= 冲突无关聊天历史存储 =================
def _cmp_key(m: Dict[str, Any]) -> Tuple[int, str]:
    return (int(m.get("lamport") or 0), str(m.get("id") or ""))


def _merge_star_fields(target: Dict[str, Any], new_star: bool, new_ts: int) -> bool:
    old_ts = int(target.get("star_ts") or 0)
    old_star = bool(target.get("starred"))
    if new_ts > old_ts or (new_ts == old_ts and new_star and not old_star):
        target["starred"] = bool(new_star)
        target["star_ts"] = int(new_ts)
        return True
    return False


class HistoryStore:
    """线程安全的聊天历史 + 墓碑 + 文件映射存储。所有变更原子写盘，墓碑/删除绝不删本地文件。"""

    def __init__(self, data_dir: Path, config: NodeConfig, platform: str = "windows"):
        self.data_dir = Path(data_dir)
        self.config = config
        self.platform = platform
        self.history_file = self.data_dir / "history.json"
        self.tomb_file = self.data_dir / "tombstones.json"
        self.state_file = self.data_dir / "node_state.json"
        self.file_map_file = self.data_dir / "node_files.json"
        self._lock = threading.RLock()
        self._messages: Dict[str, Dict[str, Any]] = {}
        self._tombs: set = set()
        self._seq_counter = 0
        self._file_retries: Dict[str, int] = {}
        self._file_map: Dict[str, Dict[str, Any]] = {}
        self.bg_v = ""
        self._load_failed = False

    def _ensure_writable(self) -> None:
        if self._load_failed:
            raise RuntimeError("历史记录加载失败状态未恢复，拒绝写入以防覆盖用户数据")

    def load(self) -> None:
        with self._lock:
            self._messages = {}
            self._tombs = set()
            self._seq_counter = 0
            self._load_failed = False
            try:
                if self.state_file.exists():
                    st = _read_json(self.state_file)
                    if isinstance(st, dict):
                        self.bg_v = str(st.get("bg_v") or "")
                        self._file_retries = {str(k): int(v) for k, v in (st.get("file_retries") or {}).items()}
            except Exception:
                pass
            try:
                if self.file_map_file.exists():
                    fm = _read_json(self.file_map_file)
                    if isinstance(fm, dict):
                        self._file_map = {str(k): dict(v) for k, v in fm.items() if isinstance(v, dict)}
            except Exception:
                pass
            try:
                tl = _read_json_list_file(self.tomb_file)
                if tl is not None:
                    self._tombs = {str(x) for x in tl if isinstance(x, str) and x}
            except Exception:
                pass

            bak = self.history_file.with_name(self.history_file.name + ".bak")
            main_exists = self.history_file.exists()
            bak_exists = bak.exists()
            raw = _read_json_list_file(self.history_file) if main_exists else None
            used_bak = False
            if raw is None and bak_exists:
                raw = _read_json_list_file(bak)
                used_bak = raw is not None
            if raw is None and (main_exists or bak_exists):
                self._load_failed = True
                raise RuntimeError("history.json 与备份均无法读取，拒绝继续写历史以免覆盖数据")
            if raw is None:
                raw = []

            max_l = 0
            dirty = used_bak
            used_seqs = set()
            now_s = int(time.time())
            for index, item in enumerate(raw, start=1):
                if not isinstance(item, dict):
                    dirty = True
                    continue
                m = dict(item)
                mid = m.get("id")
                if not isinstance(mid, str) or not mid:
                    mid = uuid.uuid4().hex
                    m["id"] = mid
                    dirty = True
                if mid in self._tombs:
                    dirty = True
                    continue
                if mid in self._messages:
                    dirty = True
                    continue
                if "origin_id" not in m:
                    m["origin_id"] = "legacy"
                    dirty = True
                if not isinstance(m.get("origin_seq"), (int, float)):
                    m["origin_seq"] = index
                    dirty = True
                lmp = m.get("lamport")
                if not isinstance(lmp, (int, float)) or int(lmp) <= 0:
                    lmp = index
                    m["lamport"] = lmp
                    dirty = True
                m["lamport"] = int(lmp)
                if "star_ts" not in m:
                    m["star_ts"] = 0
                    dirty = True
                if "starred" not in m:
                    m["starred"] = bool(m.get("starred", False))
                    dirty = True
                else:
                    m["starred"] = bool(m["starred"])
                if "ts" not in m:
                    m["ts"] = now_s
                    dirty = True
                mtype = m.get("type") or "text"
                m["type"] = mtype
                if mtype != "text":
                    if not m.get("file_id"):
                        m["file_id"] = m.get("saved_name") or mid
                        dirty = True
                    if "size" not in m:
                        m["size"] = 0
                        dirty = True
                sq = m.get("seq")
                if not isinstance(sq, int) or sq <= 0 or sq in used_seqs:
                    sq = max(self._seq_counter + 1, index)
                    while sq in used_seqs:
                        sq += 1
                    m["seq"] = sq
                    dirty = True
                used_seqs.add(sq)
                self._seq_counter = max(self._seq_counter, sq)
                self._messages[mid] = m
                max_l = max(max_l, int(m["lamport"]))

            self.config.observe_lamport(max_l)
            self.config.save()
            try:
                self._save_history_locked()
                self._save_tombs_locked()
                self._save_state_locked()
            except Exception:
                self._load_failed = True
                raise

    # ---- 磁盘持久化 ----
    def _save_history_locked(self) -> None:
        write_json_atomic(self.history_file, self.list_messages(), keep_bak=True)

    def _save_tombs_locked(self) -> None:
        write_json_atomic(self.tomb_file, sorted(self._tombs), keep_bak=False)

    def _save_state_locked(self) -> None:
        write_json_atomic(self.state_file, {"bg_v": self.bg_v, "file_retries": self._file_retries}, keep_bak=False)

    def _save_file_map_locked(self) -> None:
        write_json_atomic(self.file_map_file, self._file_map, keep_bak=False)

    # ---- 查询 ----
    def list_messages(self) -> List[Dict[str, Any]]:
        with self._lock:
            ordered = sorted(self._messages.values(), key=_cmp_key)
            return [dict(m) for m in ordered]

    def get_message(self, msg_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            m = self._messages.get(msg_id)
            return dict(m) if m is not None else None

    def has_message(self, msg_id: str) -> bool:
        with self._lock:
            return msg_id in self._messages

    def tombstone_ids(self) -> List[str]:
        with self._lock:
            return sorted(self._tombs)

    # ---- 写入 / 合并 ----
    def create_local_message(self, fields: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            self._ensure_writable()
            m = dict(fields)
            mid = str(m.get("id") or uuid.uuid4().hex)
            m["id"] = mid
            mtype = str(m.get("type") or "text")
            m["type"] = mtype
            m["origin_id"] = str(m.get("origin_id") or self.config.node_id)
            m["lamport"] = self.config.tick_lamport()
            m["origin_seq"] = self.config.next_origin_seq()
            m["ts"] = int(m.get("ts") or int(time.time()))
            m.setdefault("date", time.strftime("%Y-%m-%d", time.localtime(m["ts"])))
            m.setdefault("timestamp", time.strftime("%H:%M", time.localtime(m["ts"])))
            m["starred"] = bool(m.get("starred", False))
            m["star_ts"] = int(m.get("star_ts") or 0)
            m["seq"] = self._next_seq_locked()
            if mtype != "text":
                if not m.get("file_id"):
                    m["file_id"] = m.get("saved_name") or mid
                m["size"] = int(m.get("size") or 0)
            if mid not in self._tombs:
                self._messages[mid] = m
            self._save_history_locked()
            return dict(m)

    def _next_seq_locked(self) -> int:
        self._seq_counter += 1
        return self._seq_counter

    @staticmethod
    def validate_messages(msgs: Optional[Iterable[Dict[str, Any]]]) -> None:
        if msgs is None:
            return
        for m in msgs:
            if not isinstance(m, dict):
                raise ValueError("INVALID_MESSAGE")
            mid = m.get("id")
            mtype = m.get("type")
            if not isinstance(mid, str) or not mid or len(mid) > 128:
                raise ValueError("INVALID_MESSAGE")
            if mtype not in MSG_TYPES:
                raise ValueError("INVALID_MESSAGE")

    def merge_batch(
        self,
        msgs: Optional[Iterable[Dict[str, Any]]] = None,
        tombstones: Optional[Iterable[str]] = None,
        stars: Optional[Iterable[Dict[str, Any]]] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        msg_list = list(msgs or [])
        self.validate_messages(msg_list)
        with self._lock:
            self._ensure_writable()
            added: List[Dict[str, Any]] = []
            updated: List[Dict[str, Any]] = []
            new_tombs: List[str] = []
            dirty_tombs = False

            for tid in (tombstones or []):
                if not isinstance(tid, str) or not tid:
                    continue
                if tid not in self._tombs:
                    self._tombs.add(tid)
                    new_tombs.append(tid)
                    dirty_tombs = True
                if self._messages.pop(tid, None) is not None:
                    dirty_tombs = True

            for raw in msg_list:
                mid = str(raw["id"])
                if mid in self._tombs:
                    continue
                m = dict(raw)
                lmp = int(m.get("lamport") or 0)
                if lmp <= 0:
                    lmp = self.config.tick_lamport()
                self.config.observe_lamport(lmp)
                m["lamport"] = lmp
                m.setdefault("origin_id", "unknown")
                m.setdefault("origin_seq", 0)
                m["star_ts"] = int(m.get("star_ts") or 0)
                m["starred"] = bool(m.get("starred", False))
                m["ts"] = int(m.get("ts") or int(time.time()))
                m.setdefault("date", time.strftime("%Y-%m-%d", time.localtime(m["ts"])))
                m.setdefault("timestamp", time.strftime("%H:%M", time.localtime(m["ts"])))
                if m["type"] != "text" and not m.get("file_id"):
                    m["file_id"] = m.get("saved_name") or mid

                existing = self._messages.get(mid)
                if existing is None:
                    m["seq"] = self._next_seq_locked()
                    self._messages[mid] = m
                    added.append(dict(m))
                else:
                    changed = _merge_star_fields(existing, bool(m["starred"]), int(m["star_ts"]))
                    for k in ("nw", "nh"):
                        if not existing.get(k) and m.get(k):
                            existing[k] = m[k]
                            changed = True
                    if changed:
                        updated.append(dict(existing))

            for s in (stars or []):
                if not isinstance(s, dict):
                    continue
                existing = self._messages.get(str(s.get("id") or ""))
                if existing is None:
                    continue
                if _merge_star_fields(existing, bool(s.get("starred")), int(s.get("star_ts") or 0)):
                    updated.append(dict(existing))

            self._save_history_locked()
            if dirty_tombs:
                self._save_tombs_locked()
            return {"added": added, "updated": updated, "new_tombs": new_tombs}

    def set_star(self, msg_id: str, starred: bool) -> Tuple[bool, int]:
        with self._lock:
            self._ensure_writable()
            m = self._messages.get(msg_id)
            if m is None:
                return False, 0
            ts = max(now_ms(), int(m.get("star_ts") or 0) + 1)
            m["starred"] = bool(starred)
            m["star_ts"] = ts
            self._save_history_locked()
            return True, ts

    def apply_star_state(self, msg_id: str, starred: bool, star_ts: int) -> bool:
        with self._lock:
            self._ensure_writable()
            m = self._messages.get(msg_id)
            if m is None:
                return False
            if _merge_star_fields(m, bool(starred), int(star_ts)):
                self._save_history_locked()
                return True
            return False

    def delete_messages(self, ids: Iterable[str]) -> int:
        with self._lock:
            self._ensure_writable()
            removed = 0
            changed = False
            for mid in ids or []:
                if not isinstance(mid, str) or not mid:
                    continue
                if mid not in self._tombs:
                    self._tombs.add(mid)
                    changed = True
                if self._messages.pop(mid, None) is not None:
                    removed += 1
                    changed = True
            if changed:
                self._save_history_locked()
                self._save_tombs_locked()
            return removed

    def clear(self) -> int:
        """清空聊天记录并把当前消息全部写入墓碑（防对端同步复活），绝不删除本地文件。"""
        with self._lock:
            self._ensure_writable()
            n = len(self._messages)
            for mid in list(self._messages.keys()):
                self._tombs.add(mid)
            self._messages.clear()
            self._save_history_locked()
            self._save_tombs_locked()
            return n

    def pull_missing(self, known_ids: Iterable[str], known_tombs: Iterable[str], limit: int = SYNC_PULL_BATCH_MAX) -> Dict[str, Any]:
        known = set(known_ids or [])
        known_t = set(known_tombs or [])
        cap = max(1, min(int(limit or SYNC_PULL_BATCH_MAX), SYNC_PULL_BATCH_MAX))
        with self._lock:
            missing = [dict(m) for m in sorted(self._messages.values(), key=_cmp_key) if m["id"] not in known and m["id"] not in self._tombs]
            page = missing[:cap]
            tombs = sorted(t for t in self._tombs if t not in known_t)
            return {"msgs": page, "tombstones": tombs, "has_more": len(missing) > cap}

    # ---- 文件映射 / 重试 / 背景版本 ----
    def put_file_record(self, file_id: str, path: str, size: int, state: str = "local_ready", sha256: str = "") -> None:
        if not file_id:
            return
        assert state in FILE_STATES, f"invalid file state {state}"
        rec = {"path": str(path or ""), "size": int(size or 0), "state": state}
        norm_sha = _normalize_sha256(sha256)
        if norm_sha:
            rec["sha256"] = norm_sha
        with self._lock:
            self._file_map[file_id] = rec
            self._save_file_map_locked()

    def get_file_record(self, file_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            r = self._file_map.get(file_id)
            return dict(r) if r else None

    def find_file_by_sha256(self, sha256: str, size: int = 0) -> Optional[Dict[str, Any]]:
        want = _normalize_sha256(sha256)
        if not want:
            return None
        want_size = int(size or 0)
        with self._lock:
            candidates = [(k, dict(v)) for k, v in self._file_map.items() if isinstance(v, dict)]
        for _fid, rec in candidates:
            if rec.get("state") != "local_ready":
                continue
            if _normalize_sha256(rec.get("sha256")) != want:
                continue
            p = str(rec.get("path") or "")
            if not p:
                continue
            try:
                fp = Path(p)
                if not fp.is_file():
                    continue
                disk_size = fp.stat().st_size
                rec_size = int(rec.get("size") or 0)
                if disk_size != rec_size:
                    continue
                if want_size > 0 and disk_size != want_size:
                    continue
            except OSError:
                continue
            return rec
        return None

    def all_file_records(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in self._file_map.items()}

    def get_file_retry(self, file_id: str) -> int:
        with self._lock:
            return int(self._file_retries.get(file_id, 0))

    def set_file_retry(self, file_id: str, n: int) -> None:
        with self._lock:
            self._file_retries[file_id] = int(n)
            self._save_state_locked()

    def set_bg_v(self, v: str) -> None:
        with self._lock:
            self.bg_v = str(v or "")
            self._save_state_locked()

    def replace_all_legacy(self, messages: List[Dict[str, Any]]) -> None:
        """兼容外部直接整体写列表的旧调用（仍走原子写 + 合并保护字段）。"""
        with self._lock:
            self._ensure_writable()
            self._messages = {}
            for m in messages:
                if isinstance(m, dict) and m.get("id"):
                    self._messages[str(m["id"])] = dict(m)
            self._save_history_locked()


def is_loopback_host(host: Optional[str]) -> bool:
    if not host:
        return False
    h = str(host).strip().strip("[]")
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


_VIRTUAL_PROXY_NETS = (ipaddress.ip_network("198.18.0.0/15"),)
_LOCAL_IP_CACHE = {"ts": 0.0, "ips": frozenset()}


def is_virtual_proxy_ip(host: Optional[str]) -> bool:
    if not host:
        return False
    h = str(host).strip().strip("[]")
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    for net in _VIRTUAL_PROXY_NETS:
        if ip.version == net.version and ip in net:
            return True
    return False


def _local_ipv4_addrs() -> set:
    now = time.monotonic()
    cached_ts = float(_LOCAL_IP_CACHE.get("ts") or 0.0)
    if cached_ts > 0 and now - cached_ts < 5.0:
        return set(_LOCAL_IP_CACHE.get("ips") or ())
    ips = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            addr = info[4][0]
            if addr:
                ips.add(str(addr))
    except Exception:
        pass
    try:
        for addr in socket.gethostbyname_ex(socket.gethostname())[2]:
            if addr:
                ips.add(str(addr))
    except Exception:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("8.8.8.8", 80))
            addr = probe.getsockname()[0]
            if addr:
                ips.add(str(addr))
        finally:
            probe.close()
    except Exception:
        pass
    out = set()
    for ip in ips:
        if not ip:
            continue
        try:
            if ipaddress.ip_address(ip).is_loopback:
                continue
        except ValueError:
            continue
        out.add(ip)
    _LOCAL_IP_CACHE["ts"] = now
    _LOCAL_IP_CACHE["ips"] = frozenset(out)
    return out


def is_self_ip(host: Optional[str], include_loopback: bool = True) -> bool:
    if is_loopback_host(host):
        return include_loopback
    h = str(host or "").strip().strip("[]")
    if not h:
        return False
    return h in _local_ipv4_addrs()


def is_invalid_seed_host(host: Optional[str], allow_loopback: bool = False) -> bool:
    h = str(host or "").strip().strip("[]")
    if not h:
        return True
    if is_virtual_proxy_ip(h):
        return True
    if is_self_ip(h, include_loopback=not allow_loopback):
        return True
    return False


class PairGuard:
    """配对失败风控：非回环 IP 连续失败 RISK-07 次触发 RISK-06 冷却（本机回环不锁定）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._fails: Dict[str, List[float]] = {}  # ip -> [count, cooldown_until_ts]

    def is_allowed(self, ip: str, loopback: bool) -> bool:
        if loopback:
            return True
        with self._lock:
            st = self._fails.get(ip)
            if not st:
                return True
            now = time.time()
            if st[1] > now:
                return False
            return True

    def record_fail(self, ip: str, loopback: bool) -> None:
        if loopback:
            return
        now = time.time()
        with self._lock:
            st = self._fails.setdefault(ip, [0.0, 0.0])
            if st[1] > now:
                return
            st[0] += 1
            if st[0] >= PAIR_FAIL_MAX_ATTEMPTS:
                st[1] = now + PAIR_FAIL_COOLDOWN_SEC
                st[0] = 0.0

    def record_success(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)


# ================= UDP HMAC 心跳（绝不携带明文 group_key） =================
def beacon_proof(group_key: str, now_ms_val: Optional[int] = None) -> str:
    bucket = (now_ms_val if now_ms_val is not None else now_ms()) // 30000
    return hmac_hex(group_key, f"ld-beacon-v1:{bucket}")[:16]


def verify_beacon_proof(group_key: str, proof: str, now_ms_val: Optional[int] = None) -> bool:
    if not proof or not isinstance(proof, str):
        return False
    base = (now_ms_val if now_ms_val is not None else now_ms()) // 30000
    for d in (-1, 0, 1):
        expected = hmac_hex(group_key, f"ld-beacon-v1:{base + d}")[:16]
        if hmac.compare_digest(expected, proof):
            return True
    return False


def build_beacon(node_id: str, port: int, platform: str, group_key: str) -> str:
    return f"{PEER_BEACON_PREFIX}|{node_id}|{int(port)}|{platform}|{beacon_proof(group_key)}"


def parse_beacon(text: str, group_key: str) -> Optional[Dict[str, Any]]:
    if not text or not text.startswith(PEER_BEACON_PREFIX + "|"):
        return None
    if group_key and group_key in text:
        return None
    parts = text.strip().split("|")
    if len(parts) != 5:
        return None
    _, nid, port_s, platform, proof = parts
    if platform not in PLATFORMS:
        return None
    try:
        port = int(port_s)
    except ValueError:
        return None
    if port < 1 or port > 65535 or not nid or not (verify_beacon_proof(group_key, proof) or verify_beacon_proof(DEFAULT_LAN_GROUP_KEY, proof)):
        return None
    return {"node_id": nid, "port": port, "platform": platform}


# ================= Windows 实时同步引擎 =================
class SyncEngine:
    """运行在 Windows 节点进程内的纯标准库同步引擎（守护线程 + 队列，绝不阻塞 FastAPI 事件循环）。"""

    def __init__(
        self,
        store: HistoryStore,
        config: NodeConfig,
        port: int,
        data_dir: Path,
        broadcast_fn: Callable[[Dict[str, Any]], None],
        devices_changed_fn: Optional[Callable[[], None]],
        lan_ip_fn: Callable[[], str],
        resolve_file_fn: Optional[Callable[[str], Optional[Path]]],
        log_fn: Optional[Callable[[str], None]] = None,
        udp_enabled: bool = True,
        udp_port: int = PEER_DISCOVERY_PORT,
    ):
        self.store = store
        self.config = config
        self.port = int(port)
        self.data_dir = Path(data_dir)
        self.bg_file = self.data_dir / "chat_bg.jpg"
        self._broadcast_fn = broadcast_fn
        self._devices_changed_fn = devices_changed_fn
        self._lan_ip_fn = lan_ip_fn
        self._resolve_file_fn = resolve_file_fn
        self._log_fn = log_fn or (lambda _m: None)
        self.udp_enabled = bool(udp_enabled)
        self.udp_port = int(udp_port)

        self._stop = threading.Event()
        self._peers_lock = threading.RLock()
        self._peers: Dict[str, Dict[str, Any]] = {}  # key -> {node_id, host, port, name, platform, last_seen}
        self._known_peer_addrs: set = set()
        self._pull_inflight: set = set()
        self._pull_lock = threading.Lock()
        self._fail_counts: Dict[str, int] = {}
        self._backoff_until: Dict[str, float] = {}

        self._jobs: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._workers: List[threading.Thread] = []
        self._bg_thread: Optional[threading.Thread] = None
        self._udp_sock: Optional[socket.socket] = None
        self._udp_thread: Optional[threading.Thread] = None
        self.on_new_files: Optional[Callable[[List[Dict[str, Any]]], None]] = None  # T-006 下载调度器挂载点
        self.file_states_provider: Optional[Callable[[], Dict[str, Any]]] = None

        for i in range(4):
            t = threading.Thread(target=self._worker_loop, name=f"ld-sync-worker-{i}", daemon=True)
            t.start()
            self._workers.append(t)
        # Startup immediate reconcile pass (e.g. after offline restart) without waiting full 15s tick
        self.submit("custom", self._initial_reconcile)
        self._bg_thread = threading.Thread(target=self._periodic_loop, name="ld-sync-periodic", daemon=True)
        self._bg_thread.start()
        if self.udp_enabled:
            self._start_udp()

    # ---- 生命周期 ----
    def stop(self) -> None:
        self._stop.set()
        try:
            if self._udp_sock is not None:
                self._udp_sock.close()
        except OSError:
            pass
        for _ in self._workers:
            try:
                self._jobs.put_nowait(("noop", None))
            except Exception:
                pass

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                kind, payload = self._jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            if kind == "noop" or self._stop.is_set():
                continue
            try:
                if kind == "push_delta":
                    self._do_push_delta(payload)
                elif kind == "pull":
                    host, port = payload
                    self.pull_from(f"http://{host}:{int(port)}")
                elif kind == "push_local_diff":
                    peer, ids_set, tombs_set = payload
                    self._push_local_diff(peer["host"], int(peer["port"]), ids_set, tombs_set)
                elif kind == "sync_bg":
                    base_url, bg_v = payload
                    self.sync_background_from(base_url, bg_v)
                elif kind == "custom":
                    payload()
            except Exception as e:
                self._log_fn(f"sync job {kind} failed: {type(e).__name__}: {e}")

    def submit(self, kind: str, payload: Any = None) -> None:
        if not self._stop.is_set():
            try:
                self._jobs.put_nowait((kind, payload))
            except Exception:
                pass

    def _initial_reconcile(self) -> None:
        time.sleep(0.5)
        for p in self.active_targets():
            self.pull_from(f"http://{p['host']}:{int(p['port'])}")

    def reconcile_now(self) -> int:
        targets = self.active_targets()
        for p in targets:
            self.submit("pull", (p["host"], int(p["port"])))
        return len(targets)

    def _periodic_loop(self) -> None:
        last_beacon = 0.0
        last_pull = time.time()
        while not self._stop.is_set():
            time.sleep(0.5)
            now = time.time()
            if self.udp_enabled and now - last_beacon >= PEER_BEACON_INTERVAL:
                last_beacon = now
                self._send_beacon()
            if now - last_pull >= 15.0:
                last_pull = now
                for p in self.active_targets():
                    self.submit("pull", (p["host"], int(p["port"])))
            self._prune_stale_peers()

    # ---- UDP 发现 ----
    def _start_udp(self) -> None:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            except OSError:
                pass
            s.bind(("0.0.0.0", self.udp_port))
            s.settimeout(1.0)
            self._udp_sock = s
            self._udp_thread = threading.Thread(target=self._udp_recv_loop, name="ld-sync-udp", daemon=True)
            self._udp_thread.start()
        except OSError as e:
            self._log_fn(f"UDP 发现端口 {self.udp_port} 绑定失败（不影响扫码/手动加入同步）: {e}")
            self.udp_enabled = False

    def _send_beacon(self) -> None:
        s = self._udp_sock
        if s is None or self._stop.is_set():
            return
        payload = build_beacon(self.config.node_id, self.port, "windows", self.config.group_key).encode("utf-8")
        ip = self._lan_ip_fn() or "127.0.0.1"
        targets = {"255.255.255.255", "127.255.255.255"}
        if ip.count(".") == 3:
            targets.add(ip.rsplit(".", 1)[0] + ".255")
        for t in targets:
            try:
                s.sendto(payload, (t, self.udp_port))
            except OSError:
                pass

    def _udp_recv_loop(self) -> None:
        while not self._stop.is_set():
            s = self._udp_sock
            if s is None:
                return
            try:
                data, addr = s.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            text = data.decode("utf-8", "replace")
            parsed = parse_beacon(text, self.config.group_key)
            if not parsed or parsed["node_id"] == self.config.node_id:
                continue
            self._register_peer(parsed["node_id"], addr[0], parsed["port"], addr[0], parsed["platform"])

    # ---- 对等节点管理 ----
    def _is_self_addr(self, host: str, port: int) -> bool:
        if int(port) == self.port and is_loopback_host(host):
            return True
        if is_virtual_proxy_ip(host):
            return True
        if is_self_ip(host, include_loopback=False):
            return True
        return False

    def _register_peer(self, node_id: Optional[str], host: str, port: int, name: str, platform: str) -> bool:
        port = int(port or 0)
        if port <= 0 or not host or self._is_self_addr(host, port):
            return False
        if node_id and node_id == self.config.node_id:
            return False
        with self._peers_lock:
            is_new = False
            if node_id:
                key = f"id:{node_id}"
                old = self._peers.get(key)
                is_new = old is None
                eff_platform = platform or ((old or {}).get("platform") or "") or "unknown"
                self._peers[key] = {
                    "node_id": node_id, "host": host, "port": port,
                    "name": name or host, "platform": eff_platform, "last_seen": time.time(),
                }
            else:
                key = f"addr:{host}:{port}"
                old = self._peers.get(key)
                is_new = old is None
                if old:
                    old["last_seen"] = time.time()
                    old["host"] = host
                    old["port"] = port
                    if name:
                        old["name"] = name
                    if platform:
                        old["platform"] = platform
                else:
                    self._peers[key] = {
                        "node_id": None, "host": host, "port": port,
                        "name": name or host, "platform": platform or "unknown", "last_seen": time.time(),
                    }
            first_addr = f"{host}:{port}" not in self._known_peer_addrs
            self._known_peer_addrs.add(f"{host}:{port}")
        # Authenticated peers (beacon/push/pull) are remembered across restarts so a later
        # UDP-blocked LAN still auto-reconnects by saved address without re-pairing.
        if not is_loopback_host(host):
            self.config.add_seed(host, port)
        if is_new or first_addr:
            if self._devices_changed_fn:
                self._safe_devices_changed()
            self.submit("pull", (host, port))
            mgr = getattr(self, "download_mgr", None)
            if mgr is not None:
                try:
                    mgr.notify_peer_online()
                except Exception:
                    pass
        return is_new

    def _safe_devices_changed(self) -> None:
        try:
            if self._devices_changed_fn:
                self._devices_changed_fn()
        except Exception:
            pass

    def _prune_stale_peers(self) -> None:
        cutoff = time.time() - PEER_HEARTBEAT_TTL
        removed = False
        with self._peers_lock:
            for key in list(self._peers.keys()):
                p = self._peers[key]
                if key.startswith("addr:") and key[5:] in self.config.seeds:
                    continue  # seeds remain retryable in background list
                if p.get("last_seen", 0) < cutoff and p.get("last_seen", 0) > 0:
                    # Keep entries slightly for pull tracking but remove from online view via last_seen check
                    pass
            # Determine online signature
            online_ids = tuple(sorted(p["node_id"] or p["host"] for p in self._peers.values() if now_alive(p, cutoff)))
        sig = tuple(x for x in online_ids if x != self.config.node_id)
        if sig != getattr(self, "_last_online_sig", None):
            self._last_online_sig = sig
            self._safe_devices_changed()

    def online_peers(self) -> List[Dict[str, Any]]:
        cutoff = time.time() - PEER_HEARTBEAT_TTL
        with self._peers_lock:
            out = []
            seen_addr = set()
            for p in self._peers.values():
                if p.get("node_id") == self.config.node_id or self._is_self_addr(p["host"], p["port"]):
                    continue
                addr = f"{p['host']}:{p['port']}"
                if p.get("last_seen", 0) >= cutoff and addr not in seen_addr:
                    seen_addr.add(addr)
                    out.append(dict(p))
            return out

    def online_peer_devices(self) -> List[Dict[str, Any]]:
        return [
            {
                "device_id": "node:" + (p.get("node_id") or f"{p['host']}:{p['port']}"),
                "device_name": p.get("name") or p["host"],
                "device_type": _platform_to_device_type(str(p.get("platform") or "")),
                "ip": p["host"],
            }
            for p in self.online_peers()
        ]

    def online_count(self) -> int:
        return 1 + len(self.online_peers())

    def active_targets(self) -> List[Dict[str, Any]]:
        with self._peers_lock:
            by_addr: Dict[str, Dict[str, Any]] = {}
            for p in self._peers.values():
                if p.get("node_id") == self.config.node_id or self._is_self_addr(p["host"], p["port"]):
                    continue
                by_addr[f"{p['host']}:{p['port']}"] = dict(p)
            for seed in self.config.seeds:
                if ":" not in seed:
                    continue
                h, _, ps = seed.rpartition(":")
                try:
                    pt = int(ps)
                except ValueError:
                    continue
                if self._is_self_addr(h, pt) or is_invalid_seed_host(h, allow_loopback=True) or f"{h}:{pt}" in by_addr:
                    continue
                by_addr[f"{h}:{pt}"] = {"node_id": None, "host": h, "port": pt, "name": h, "platform": "unknown", "last_seen": 0.0}
            return list(by_addr.values())

    # ---- 出向 HTTP（http.client 直连绕过系统代理） ----
    def _request(self, method: str, url: str, payload: Optional[Dict[str, Any]] = None,
                 timeout: float = SYNC_HTTP_TIMEOUT, extra_headers: Optional[Dict[str, str]] = None,
                 raw_bytes: Optional[bytes] = None) -> Tuple[int, Dict[str, str], bytes]:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        headers = {"Connection": "close", "X-Group-Key": self.config.group_key}
        body = raw_bytes
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if extra_headers:
            headers.update(extra_headers)
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            hmap = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hmap, data
        except Exception as e:
            return 0, {}, str(e).encode("utf-8", "replace")
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _self_from(self) -> Dict[str, Any]:
        return {"id": self.config.node_id, "name": self.config.node_name, "port": self.port, "platform": "windows"}

    def _note_target_ok(self, base_url: str) -> None:
        with self._pull_lock:
            self._fail_counts[base_url] = 0

    def _note_target_fail(self, base_url: str) -> None:
        with self._pull_lock:
            self._fail_counts[base_url] = self._fail_counts.get(base_url, 0) + 1
            if self._fail_counts[base_url] >= 3:
                self._backoff_until[base_url] = time.time() + 15.0

    def _in_backoff(self, base_url: str) -> bool:
        with self._pull_lock:
            return self._backoff_until.get(base_url, 0) > time.time()

    # ---- 推送与对账 ----
    def enqueue_local_message(self, msg: Dict[str, Any]) -> None:
        self.submit("push_delta", {"msgs": [msg], "tombstones": [], "stars": []})

    def enqueue_tombstones(self, ids: List[str]) -> None:
        if ids:
            self.submit("push_delta", {"msgs": [], "tombstones": list(ids), "stars": []})

    def enqueue_stars(self, stars: List[Dict[str, Any]]) -> None:
        if stars:
            self.submit("push_delta", {"msgs": [], "tombstones": [], "stars": list(stars)})

    def enqueue_background(self, bg_v: str) -> None:
        self.submit("push_delta", {"msgs": [], "tombstones": [], "stars": [], "bg_v": bg_v})

    def _do_push_delta(self, payload: Dict[str, Any]) -> None:
        body = {
            "proto": PROTO,
            "msgs": payload.get("msgs") or [],
            "tombstones": payload.get("tombstones") or [],
            "stars": payload.get("stars") or [],
            "bg_v": payload.get("bg_v") if payload.get("bg_v") is not None else self.store.bg_v,
            "from": self._self_from(),
        }
        targets = payload.get("targets")
        if targets is None:
            targets = [(p["host"], int(p["port"])) for p in self.active_targets()]
        for host, port in targets:
            url = f"http://{host}:{int(port)}"
            if self._in_backoff(url):
                continue
            st, _, _ = self._request("POST", url + "/api/sync/push", body)
            if st == 200:
                self._note_target_ok(url)
                with self._peers_lock:
                    for k, p in self._peers.items():
                        if p["host"] == host and int(p["port"]) == int(port):
                            p["last_seen"] = time.time()
            else:
                self._note_target_fail(url)

    def push_local_diff_to(self, host: str, port: int, exclude_ids: set, exclude_tombs: set) -> None:
        self.submit("push_local_diff", ({"host": host, "port": int(port)}, set(exclude_ids), set(exclude_tombs)))

    def _push_local_diff(self, host: str, port: int, exclude_ids: set, exclude_tombs: set) -> None:
        url = f"http://{host}:{int(port)}"
        all_msgs = self.store.list_messages()
        missing = [m for m in all_msgs if m["id"] not in exclude_ids and m["id"] not in self.store.tombstone_ids()]
        for i in range(0, len(missing), 200):
            chunk = missing[i:i + 200]
            self._do_push_delta_to_single(url, chunk, [])
        tdiff = [t for t in self.store.tombstone_ids() if t not in exclude_tombs]
        for i in range(0, len(tdiff), 500):
            chunk = tdiff[i:i + 500]
            self._do_push_delta_to_single(url, [], chunk)

    def _do_push_delta_to_single(self, url: str, msgs: list, tombs: list, stars: Optional[list] = None, bg_v: Optional[str] = None) -> bool:
        body = {
            "proto": PROTO, "msgs": msgs, "tombstones": tombs, "stars": stars or [],
            "bg_v": bg_v if bg_v is not None else self.store.bg_v, "from": self._self_from(),
        }
        st, _, _ = self._request("POST", url + "/api/sync/push", body)
        return st == 200

    def pull_from(self, base_url: str) -> bool:
        parsed = urllib.parse.urlsplit(base_url)
        key = base_url.rstrip("/")
        with self._pull_lock:
            if key in self._pull_inflight:
                return True
            self._pull_inflight.add(key)
        ok_any = False
        try:
            for _round in range(200):
                if self._stop.is_set():
                    return False
                ids = [m["id"] for m in self.store.list_messages()]
                tombs = self.store.tombstone_ids()
                body = {"proto": PROTO, "ids": ids, "tombs": tombs, "from": self._self_from()}
                st, _, rb = self._request("POST", base_url.rstrip("/") + "/api/sync/pull", body)
                if st != 200:
                    self._note_target_fail(base_url)
                    return ok_any
                self._note_target_ok(base_url)
                ok_any = True
                try:
                    data = json.loads(rb.decode("utf-8"))
                except Exception:
                    return False
                node = data.get("node") or {}
                if isinstance(node, dict) and node.get("id"):
                    self._register_peer(str(node["id"]), parsed.hostname or "127.0.0.1", parsed.port or self.port,
                                        str(node.get("name") or ""), str(node.get("platform") or "android"))
                msgs = data.get("msgs") or []
                tlist = data.get("tombstones") or []
                if msgs or tlist:
                    res = self.store.merge_batch(msgs, tlist, None)
                    self._emit_merge_events(res)
                remote_bg = str(data.get("bg_v") or "")
                if remote_bg and remote_bg != self.store.bg_v:
                    self.sync_background_from(base_url, remote_bg)
                if not data.get("has_more"):
                    break
            return ok_any
        finally:
            with self._pull_lock:
                self._pull_inflight.discard(key)

    def _emit_merge_events(self, res: Dict[str, List[Dict[str, Any]]]) -> None:
        try:
            for m in res.get("added") or []:
                self._broadcast_fn(dict(m))
            tombs = res.get("new_tombs") or []
            # merge_batch returns added/updated/new_tombs keys; check new_tombs
            if tombs:
                self._broadcast_fn({"type": "delete_batch", "ids": list(tombs)})
            if not tombs:
                # handle key alias just in case
                alt = res.get("tombs") or []
                if alt:
                    self._broadcast_fn({"type": "delete_batch", "ids": list(alt)})
            stars_sent = set()
            for u in res.get("updated") or []:
                mid = u.get("id")
                if mid and mid not in stars_sent:
                    stars_sent.add(mid)
                    self._broadcast_fn({"type": "star", "id": mid, "starred": bool(u.get("starred")), "star_ts": int(u.get("star_ts") or 0)})
            added_files = [m for m in (res.get("added") or []) if m.get("type") in ("image", "file") and m.get("saved_name")]
            if added_files and self.on_new_files is not None:
                try:
                    self.on_new_files(added_files)
                except Exception as e:
                    self._log_fn(f"on_new_files hook error: {e}")
        except Exception as e:
            self._log_fn(f"emit merge events error: {type(e).__name__}: {e}")

    def handle_push(self, payload: Dict[str, Any], client_ip: str) -> Dict[str, Any]:
        if not isinstance(payload, dict) or int(payload.get("proto", PROTO)) != PROTO:
            raise ValueError("INVALID_MESSAGE")
        msgs = payload.get("msgs") or []
        tombs = payload.get("tombstones") or []
        stars = payload.get("stars") or []
        if not isinstance(msgs, list) or not isinstance(tombs, list) or not isinstance(stars, list):
            raise ValueError("INVALID_MESSAGE")
        res = self.store.merge_batch(msgs, tombs, stars)
        self._emit_merge_events(res)

        from_info = payload.get("from") or {}
        if isinstance(from_info, dict):
            fport = int(from_info.get("port") or 0)
            fid = str(from_info.get("id") or "") or None
            fname = str(from_info.get("name") or client_ip)
            fplat = str(from_info.get("platform") or "unknown")
            if fport > 0:
                is_new = True
                with self._peers_lock:
                    if fid and f"id:{fid}" in self._peers:
                        is_new = False
                self._register_peer(fid, client_ip, fport, fname, fplat)
                if is_new and fid:
                    # New peer pushing to us: pull from them too for symmetry
                    self.submit("pull", (client_ip, fport))
        remote_bg = str(payload.get("bg_v") or "")
        if remote_bg and remote_bg != self.store.bg_v and isinstance(from_info, dict) and int(from_info.get("port") or 0) > 0:
            base_url = f"http://{client_ip}:{int(from_info['port'])}"
            self.submit("sync_bg", (base_url, remote_bg))
        return {"ok": True, "added": len(res["added"])}

    def handle_pull(self, payload: Dict[str, Any], client_ip: str) -> Dict[str, Any]:
        if not isinstance(payload, dict) or int(payload.get("proto", PROTO)) != PROTO:
            raise ValueError("INVALID_MESSAGE")
        ids = [str(x) for x in (payload.get("ids") or []) if isinstance(x, str)]
        tombs = [str(x) for x in (payload.get("tombs") or []) if isinstance(x, str)]
        missing = self.store.pull_missing(ids, tombs, SYNC_PULL_BATCH_MAX)
        from_info = payload.get("from") or {}
        if isinstance(from_info, dict):
            fport = int(from_info.get("port") or 0)
            fid = str(from_info.get("id") or "") or None
            if fport > 0 and client_ip and fid != self.config.node_id:
                self._register_peer(fid, client_ip, fport, str(from_info.get("name") or client_ip), str(from_info.get("platform") or "unknown"))
                # Reverse push what caller lacks so one round of pull converges both directions
                self.push_local_diff_to(client_ip, fport, set(ids), set(tombs))
        out = dict(missing)
        out.update({
            "ok": True,
            "bg_v": self.store.bg_v,
            "node": {"id": self.config.node_id, "name": self.config.node_name, "platform": "windows"},
        })
        return out

    # ---- 入圈 / 换密钥 ----
    def join_circle(self, invite: Optional[Dict[str, Any]] = None, host: Optional[str] = None,
                    port: Optional[int] = None, code: Optional[str] = None, ticket: Optional[str] = None) -> Dict[str, Any]:
        inv = invite if isinstance(invite, dict) else {}
        h = str(host or inv.get("ip") or "").strip()
        p = int(port or inv.get("port") or 0)
        tkt = str(ticket or inv.get("ticket") or "").strip()
        cde = str(code or "").strip()
        if cde and (not h or not p):
            raise ValueError("请输入对方设备的配对码所在的 IP 和端口（或直接粘贴邀请内容）")

        new_gk = ""
        base_url = f"http://{h}:{p}" if h and p else ""
        if tkt and base_url:
            st, _, rb = self._request("POST", base_url + "/api/pair", {"ticket": tkt})
            data = {}
            try:
                data = json.loads(rb.decode("utf-8"))
            except Exception:
                pass
            if st != 200 or not data.get("group_key"):
                raise ValueError("邀请票据无效或已过期，请重新扫码")
            new_gk = str(data["group_key"])
        elif cde and base_url:
            st, _, rb = self._request("POST", base_url + "/api/pair", {"code": cde})
            try:
                data = json.loads(rb.decode("utf-8"))
            except Exception:
                data = {}
            if st != 200 or not data.get("group_key"):
                detail = str(data.get("detail") or "配对失败，请核对配对码")
                raise ValueError(detail)
            new_gk = str(data["group_key"])
        elif inv.get("gk"):
            new_gk = str(inv.get("gk"))
        else:
            raise ValueError("邀请内容不完整，请重新扫码")

        if len(new_gk) < 16:
            raise ValueError("获取的群组密钥无效")

        with self.config._lock:
            self.config.group_key = new_gk
            self.config.tickets = {}
            self.config.codes = {}
            self.config.seeds = []
            self.config.save()
        with self._peers_lock:
            self._peers.clear()
            self._known_peer_addrs.clear()
        if h and p:
            self.config.add_seed(h, p)
            self.pull_from(base_url)
            # Also push our existing local messages to inviter so merge is two-way
            self._push_local_diff(h, p, set(), set())
            self._register_peer(None, h, p, h, "unknown")
        if self._devices_changed_fn:
            self._safe_devices_changed()
        return {"ok": True, "group_key": new_gk}

    def rotate_group_key(self) -> str:
        gk = self.config.rotate_group_key()
        with self._peers_lock:
            self._peers.clear()
            self._known_peer_addrs.clear()
        self._safe_devices_changed()
        return gk

    # ---- 聊天背景同步 ----
    def sync_background_from(self, base_url: str, expected_bg_v: str) -> None:
        st, hd, rb = self._request("GET", base_url.rstrip("/") + "/api/background", timeout=15.0)
        if st == 404:
            try:
                self.bg_file.unlink(missing_ok=True)
            except OSError:
                pass
            self.store.set_bg_v(expected_bg_v)
            self._broadcast_fn({"type": "background", "action": "clear", "v": expected_bg_v})
            return
        if st != 200 or not rb or len(rb) > BG_MAX_BYTES:
            return
        tmp = self.bg_file.with_suffix(".tmp")
        try:
            tmp.write_bytes(rb)
            os.replace(tmp, self.bg_file)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        self.store.set_bg_v(expected_bg_v)
        self._broadcast_fn({"type": "background", "action": "set", "v": expected_bg_v})

    def invite_payload(self) -> Dict[str, Any]:
        ip = self._lan_ip_fn() or "127.0.0.1"
        inv = self.config.new_invite(ip, self.port)
        return inv


def now_alive(p: Dict[str, Any], cutoff: float) -> bool:
    return p.get("last_seen", 0.0) >= cutoff


# ================= HTTP/1.1 Keep-Alive 连接复用池 =================
class _HttpConnPool:
    """按 (host, port) 维护轻量线程安全的 HTTPConnection 复用池。"""

    def __init__(self, max_per_peer: int = 8, idle_ttl_sec: float = 30.0):
        self._max_per_peer = max(1, int(max_per_peer))
        self._idle_ttl_sec = float(idle_ttl_sec)
        self._lock = threading.Lock()
        self._pools: Dict[Tuple[str, int], List[Tuple[http.client.HTTPConnection, float]]] = {}

    def acquire(self, host: str, port: int, timeout: float = SYNC_HTTP_TIMEOUT) -> Tuple[http.client.HTTPConnection, bool]:
        key = (str(host), int(port))
        now = time.monotonic()
        with self._lock:
            bucket = self._pools.get(key)
            while bucket:
                conn, last_used = bucket.pop()
                if now - last_used <= self._idle_ttl_sec and conn.sock is not None:
                    try:
                        conn.sock.settimeout(timeout)
                    except Exception:
                        pass
                    return conn, True
                try:
                    conn.close()
                except Exception:
                    pass
        conn = http.client.HTTPConnection(key[0], key[1], timeout=timeout)
        return conn, False

    def release(self, host: str, port: int, conn: Optional[http.client.HTTPConnection], keep_alive: bool) -> None:
        if conn is None:
            return
        if not keep_alive or conn.sock is None:
            try:
                conn.close()
            except Exception:
                pass
            return
        key = (str(host), int(port))
        now = time.monotonic()
        discard = False
        with self._lock:
            bucket = self._pools.setdefault(key, [])
            if len(bucket) >= self._max_per_peer:
                discard = True
            else:
                bucket.append((conn, now))
        if discard:
            try:
                conn.close()
            except Exception:
                pass

    def close_all(self) -> None:
        with self._lock:
            all_conns = [c for bucket in self._pools.values() for c, _ in bucket]
            self._pools.clear()
        for c in all_conns:
            try:
                c.close()
            except Exception:
                pass


def push_raw_upload(
    host: str,
    port: int,
    file_path: Path,
    original_name: str,
    group_key: str,
    sha256: str = "",
    sender_id: str = "",
    device_name: str = "",
    client_id: str = "",
    timeout: float = 60.0,
) -> Dict[str, Any]:
    """通过 PUT /api/raw-upload 裸二进制 256KB 分块流式直传文件到对端。"""
    p = Path(file_path)
    total = p.stat().st_size
    headers = {
        "Content-Type": "application/octet-stream",
        "Content-Length": str(total),
        "X-Filename": urllib.parse.quote(original_name or p.name),
        "X-Group-Key": group_key or "",
        "Connection": "keep-alive",
    }
    norm_sha = _normalize_sha256(sha256)
    if norm_sha:
        headers["X-Sha256"] = norm_sha
    if sender_id:
        headers["X-Sender-Id"] = urllib.parse.quote(sender_id)
    if device_name:
        headers["X-Device-Name"] = urllib.parse.quote(device_name)
    if client_id:
        headers["X-Client-Id"] = urllib.parse.quote(client_id)

    conn = http.client.HTTPConnection(str(host), int(port), timeout=timeout)
    try:
        conn.connect()
        try:
            conn.sock.settimeout(timeout)
        except Exception:
            pass
        conn.putrequest("PUT", "/api/raw-upload", skip_accept_encoding=True)
        for k, v in headers.items():
            conn.putheader(k, v)
        conn.endheaders()
        with p.open("rb") as f:
            while True:
                chunk = f.read(RAW_UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                conn.send(chunk)
        resp = conn.getresponse()
        body = resp.read()
        data = {}
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except Exception:
            data = {"raw": body.decode("utf-8", errors="replace")}
        return {"ok": 200 <= resp.status < 300, "status": resp.status, "data": data}
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ================= 文件多源下载队列（Windows 节点） =================
class FileDownloadManager:
    """每台设备对同一 file_id 只下载一次：优先级队列 + 多源回退 + Range 断点续传 + .part 原子发布。

    五态严格使用 FILE_STATES = local_ready / queued / downloading / waiting_peer / failed。
    """

    def __init__(self, store: HistoryStore, engine: SyncEngine, dest_dir: Path,
                 max_workers: int = 2, auto_limit: int = AUTO_FILE_LIMIT,
                 log_fn: Optional[Callable[[str], None]] = None):
        self.store = store
        self.engine = engine
        self.dest_dir = Path(dest_dir)
        self.dest_dir.mkdir(parents=True, exist_ok=True)
        self.auto_limit = int(auto_limit)
        self.attempt_backoff_sec = 0.8
        self.waiting_retry_sec = WAITING_PEER_RETRY_SEC
        self._log_fn = log_fn or (lambda _m: None)

        self._lock = threading.RLock()
        self._q: "queue.PriorityQueue" = queue.PriorityQueue()
        self._urgent_q: "queue.Queue" = queue.Queue()
        self._meta: Dict[str, Dict[str, Any]] = {}
        self._gen: Dict[str, int] = {}
        self._inflight: set = set()
        self._seq = 0
        self._flocks: Dict[str, threading.Lock] = {}
        self._events: Dict[str, threading.Event] = {}
        self._last_bcast_state: Dict[str, str] = {}
        self._conn_pool = _HttpConnPool()
        self._force_single_stream = False  # True 时禁用并发 Range，仅走单流（兼容/诊断开关）
        self._stop = threading.Event()

        self._workers = []
        for i in range(max(1, max_workers)):
            t = threading.Thread(target=self._worker_loop, name=f"ld-dl-worker-{i}", daemon=True)
            t.start()
            self._workers.append(t)
        # Dedicated priority lane for user taps (never blocked behind slow background downloads)
        ut = threading.Thread(target=self._urgent_worker_loop, name="ld-dl-urgent", daemon=True)
        ut.start()
        self._workers.append(ut)
        self._wt = threading.Thread(target=self._waiting_loop, name="ld-dl-waiting", daemon=True)
        self._wt.start()

    def stop(self) -> None:
        self._stop.set()
        self._conn_pool.close_all()
        for _ in self._workers:
            try:
                self._q.put_nowait((99, 0, 0, ""))
                self._urgent_q.put_nowait(("", 0))
            except Exception:
                pass

    def _set_state(self, fid: str, state: str, pct: Optional[int] = None, broadcast: bool = True) -> None:
        assert state in FILE_STATES, f"invalid file_state enum: {state}"
        with self._lock:
            m = self._meta.setdefault(fid, {"msg_ids": []})
            m["state"] = state
            if pct is not None:
                m["pct"] = int(pct)
            elif "pct" not in m:
                m["pct"] = 100 if state == "local_ready" else 0
            msg_ids = list(m.get("msg_ids") or [])
        if broadcast and self._last_bcast_state.get(fid) != state:
            self._last_bcast_state[fid] = state
            mid = msg_ids[0] if msg_ids else ""
            self.engine._broadcast_fn({"type": "file_state", "id": mid, "file_id": fid, "state": state})

    def get_states_map(self) -> Dict[str, str]:
        with self._lock:
            return {fid: str(m.get("state") or "queued") for fid, m in self._meta.items() if m.get("state")}

    def _local_ready_path(self, fid: str, sn: str, expected: int) -> Optional[Path]:
        rec = self.store.get_file_record(fid)
        candidates = []
        if rec and rec.get("path"):
            candidates.append(Path(rec["path"]))
        candidates.append(self.dest_dir / sn)
        for p in candidates:
            try:
                if p.is_file() and (expected <= 0 or p.stat().st_size == expected):
                    return p
            except OSError:
                pass
        return None

    def on_new_files(self, msgs: List[Dict[str, Any]]) -> None:
        for m in msgs or []:
            try:
                self.enqueue_message(m, urgent=False)
            except Exception as e:
                self._log_fn(f"enqueue_message failed: {type(e).__name__}: {e}")

    def enqueue_message(self, msg: Dict[str, Any], urgent: bool = False, force: bool = False) -> str:
        if not msg or msg.get("type") == "text" or not msg.get("saved_name"):
            return "local_ready"
        fid = str(msg.get("file_id") or msg["saved_name"])
        sn = safe_name(str(msg["saved_name"]))
        expected = int(msg.get("size") or 0)
        mid = str(msg.get("id") or "")
        want_sha = _normalize_sha256(msg.get("sha256"))

        lp = self._local_ready_path(fid, sn, expected)
        if lp is not None:
            self.store.put_file_record(fid, str(lp), lp.stat().st_size, "local_ready", sha256=want_sha)
            with self._lock:
                m = self._meta.setdefault(fid, {"msg_ids": []})
                if mid and mid not in m["msg_ids"]:
                    m["msg_ids"].append(mid)
                if want_sha:
                    m["sha256"] = want_sha
                else:
                    m.setdefault("sha256", "")
            self._set_state(fid, "local_ready", 100)
            return "local_ready"

        with self._lock:
            m = self._meta.setdefault(fid, {"msg_ids": [], "retries": 0, "pct": 0})
            if mid and mid not in m["msg_ids"]:
                m["msg_ids"].append(mid)
            if want_sha:
                m["sha256"] = want_sha
            else:
                m.setdefault("sha256", "")
            m["saved_name"] = sn
            m["size"] = expected
            active = fid in self._inflight or bool(m.get("active_job"))
            cur_state = m.get("state")

            if active:
                if urgent and cur_state == "queued" and fid not in self._inflight:
                    # User tap promotes queued task to dedicated priority lane
                    m["force"] = True
                    self._urgent_q.put_nowait((fid, None))  # dedup via _inflight check on run
                return str(cur_state if cur_state in FILE_STATES else "queued")

            # Not currently running/queued as an active job
            if not (urgent or force):
                if cur_state == "failed":
                    # RISK-03: stop auto-retrying after threshold until user clicks or peer returns after cooldown
                    if time.time() - float(m.get("failed_at") or 0) < 60.0:
                        return "failed"
                if expected > self.auto_limit and cur_state != "waiting_peer":
                    m["state"] = "queued"
                    return "queued"

            # Start a new job (user click clears failed counter immediately)
            m["retries"] = 0 if (urgent or force) else int(m.get("retries") or 0)
            m["force"] = bool(force or urgent)
            m["active_job"] = True
            self._gen[fid] = self._gen.get(fid, 0) + 1
            self._seq += 1
            m["state"] = "queued"
            if urgent:
                self._urgent_q.put_nowait((fid, self._gen[fid]))
            else:
                self._q.put_nowait((10, self._seq, self._gen[fid], fid))
            return "queued"

    def _requeue_waiting(self, fid: str) -> None:
        with self._lock:
            m = self._meta.get(fid)
            if not m or fid in self._inflight or m.get("active_job") or m.get("state") != "waiting_peer":
                return
            m["active_job"] = True
            self._gen[fid] = self._gen.get(fid, 0) + 1
            self._seq += 1
            self._q.put_nowait((10, self._seq, self._gen[fid], fid))

    def _waiting_loop(self) -> None:
        while not self._stop.is_set():
            time.sleep(0.25)
            now = time.time()
            with self._lock:
                due = [fid for fid, m in self._meta.items()
                       if m.get("state") == "waiting_peer" and float(m.get("next_retry_ts") or 0) <= now and fid not in self._inflight and not m.get("active_job")]
            for fid in due:
                self._requeue_waiting(fid)

    def notify_peer_online(self) -> None:
        now = time.time()
        with self._lock:
            for m in self._meta.values():
                if m.get("state") == "waiting_peer":
                    m["next_retry_ts"] = now
                elif m.get("state") == "failed" and now - float(m.get("failed_at") or 0) > 60.0:
                    m["failed_at"] = 0.0

    def request_manual(self, msg_id: str = "", file_id: str = "") -> Dict[str, Any]:
        target = None
        for m in self.store.list_messages():
            if msg_id and m.get("id") == msg_id:
                target = m
                break
            if file_id and str(m.get("file_id")) == file_id:
                target = m
                break
        if target is None:
            return {"ok": False, "detail": "消息不存在"}
        st = self.enqueue_message(target, urgent=True, force=True)
        return {"ok": True, "state": st}

    def fetch_on_demand(self, saved_name: str, timeout: float = 20.0) -> Optional[Path]:
        """当用户点击打开或 <img> 加载尚未落盘的文件时：触发高优先级拉取并最多等待 timeout 秒。"""
        target = None
        for m in self.store.list_messages():
            if m.get("saved_name") == saved_name and m.get("type") != "text":
                target = m
                break
        if target is None:
            return None
        fid = str(target.get("file_id") or saved_name)
        ev = threading.Event()
        with self._lock:
            self._events[fid] = ev
        try:
            self.enqueue_message(target, urgent=True, force=True)
            ev.wait(timeout=timeout)
            lp = self._local_ready_path(fid, saved_name, int(target.get("size") or 0))
            return lp
        finally:
            with self._lock:
                self._events.pop(fid, None)

    def _urgent_worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                fid, gen = self._urgent_q.get(timeout=0.5)
            except queue.Empty:
                continue
            if not fid:
                continue
            with self._lock:
                m = self._meta.get(fid)
                if m is None or fid in self._inflight or m.get("state") == "local_ready":
                    continue
                if gen is not None and gen != self._gen.get(fid):
                    continue
                m["active_job"] = False
                self._inflight.add(fid)
            try:
                self._run_download(fid, m)
            except Exception as e:
                self._log_fn(f"urgent download {fid} error: {type(e).__name__}: {e}")
            finally:
                with self._lock:
                    self._inflight.discard(fid)
                    ev = self._events.get(fid)
                if ev is not None:
                    ev.set()

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                _prio, _seq, gen, fid = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if not fid:
                continue
            with self._lock:
                m = self._meta.get(fid)
                if m is None or gen != self._gen.get(fid) or not m.get("active_job") or fid in self._inflight:
                    continue
                m["active_job"] = False
                self._inflight.add(fid)
            try:
                self._run_download(fid, m)
            except Exception as e:
                self._log_fn(f"download {fid} error: {type(e).__name__}: {e}")
            finally:
                with self._lock:
                    self._inflight.discard(fid)
                    ev = self._events.get(fid)
                if ev is not None:
                    ev.set()

    def _ordered_sources(self, fid: str, msg_ids: List[str]) -> List[Dict[str, Any]]:
        origin_id = ""
        for mid in msg_ids:
            m = self.store.get_message(mid)
            if m and m.get("origin_id"):
                origin_id = str(m["origin_id"])
                break
        targets = self.engine.active_targets()
        ordered = []
        for p in targets:
            if origin_id and p.get("node_id") == origin_id:
                ordered.append(p)
        for p in targets:
            if p not in ordered:
                ordered.append(p)
        return ordered

    def _flock(self, fid: str) -> threading.Lock:
        with self._lock:
            l = self._flocks.get(fid)
            if l is None:
                l = threading.Lock()
                self._flocks[fid] = l
            return l

    def _publish_local_ready(self, fid: str, final_path: Path, msg_ids: List[str], sha256: str = "") -> None:
        actual = final_path.stat().st_size
        self.store.put_file_record(fid, str(final_path), actual, "local_ready", sha256=sha256)
        self._set_state(fid, "local_ready", 100)
        for mid in (msg_ids or [""]):
            self.engine._broadcast_fn({"type": "file_ready", "id": mid, "file_id": fid, "size": actual})
            self.engine._broadcast_fn({"type": "recv_progress", "id": mid, "pct": 100})

    def _try_dedup_local(self, fid: str, sn: str, expected: int, want_sha: str, msg_ids: List[str]) -> bool:
        """本地已有同 SHA-256 完整文件时秒传复用（硬链接优先，失败回退分块原子复制），不发网络请求。"""
        want_sha = _normalize_sha256(want_sha)
        if not want_sha:
            return False
        rec = self.store.find_file_by_sha256(want_sha, expected)
        if not rec:
            return False
        src = Path(str(rec.get("path") or ""))
        try:
            if not src.is_file():
                return False
            if sha256_file(src) != want_sha:
                return False
        except OSError:
            return False

        final_path = self.dest_dir / sn
        if final_path.exists():
            same = False
            try:
                same = final_path.is_file() and sha256_file(final_path) == want_sha
            except OSError:
                same = False
            if not same:
                final_path = unique_dest(self.dest_dir, sn)
        if not final_path.exists():
            try:
                os.link(src, final_path)
            except OSError:
                part_path = self.dest_dir / f"{sn}.{fid[:8]}.part"
                try:
                    with open(src, "rb") as rf, open(part_path, "wb") as wf:
                        while True:
                            chunk = rf.read(262144)
                            if not chunk:
                                break
                            wf.write(chunk)
                    os.replace(part_path, final_path)
                except OSError:
                    try:
                        part_path.unlink()
                    except OSError:
                        pass
                    return False
        try:
            self._publish_local_ready(fid, final_path, msg_ids, want_sha)
        except OSError:
            return False
        return True

    def _run_download(self, fid: str, meta: Dict[str, Any]) -> None:
        with self._flock(fid):
            # Recheck inside per-file lock: another lane may have already finished this file_id.
            with self._lock:
                sn_c = meta.get("saved_name") or ""
                exp_c = int(meta.get("size") or 0)
                want_sha_c = _normalize_sha256(meta.get("sha256") or "")
                msg_ids_c = list(meta.get("msg_ids") or [])
            if sn_c and self._local_ready_path(fid, sn_c, exp_c) is not None:
                self._set_state(fid, "local_ready", 100)
                return
            if sn_c and self._try_dedup_local(fid, sn_c, exp_c, want_sha_c, msg_ids_c):
                return
            self._run_download_inner(fid, meta)

    def _run_download_inner(self, fid: str, meta: Dict[str, Any]) -> None:
        with self._lock:
            sn = meta["saved_name"]
            expected = int(meta.get("size") or 0)
            msg_ids = list(meta.get("msg_ids") or [])
            want_sha = _normalize_sha256(meta.get("sha256") or "")
        for attempt in range(FILE_DOWNLOAD_MAX_RETRIES):
            if self._stop.is_set():
                return
            self._set_state(fid, "downloading")
            sources = self._ordered_sources(fid, msg_ids)
            any_transfer_err = False
            for src in sources:
                ok, kind = self._try_fetch(src["host"], int(src["port"]), fid, sn, expected, msg_ids, want_sha=want_sha)
                if ok:
                    return
                if kind == 2:
                    any_transfer_err = True
            if not any_transfer_err:
                # All sources offline / 404 (nobody nearby holds the bytes yet) -> wait for peer
                with self._lock:
                    meta["next_retry_ts"] = time.time() + self.waiting_retry_sec
                self._set_state(fid, "waiting_peer")
                return
            if attempt + 1 < FILE_DOWNLOAD_MAX_RETRIES:
                time.sleep(self.attempt_backoff_sec)

        # Exhausted retries on a reachable-but-failing source
        with self._lock:
            meta["retries"] = int(meta.get("retries") or 0) + 1
            meta["failed_at"] = time.time()
            cnt = meta["retries"]
        self.store.set_file_retry(fid, cnt)
        self._set_state(fid, "failed")

    @staticmethod
    def _range_worker_count(total_size: int) -> int:
        if total_size >= 32 * 1024 * 1024:
            return RANGE_CONCURRENT_MAX_WORKERS
        if total_size >= 20 * 1024 * 1024:
            return 3
        return 2

    @staticmethod
    def _plan_chunks(total_size: int, workers: int) -> List[Tuple[int, int]]:
        if total_size <= 0:
            return []
        chunk_sz = max(RANGE_CHUNK_SIZE, (total_size + workers - 1) // workers) if total_size < RANGE_CHUNK_SIZE * workers else RANGE_CHUNK_SIZE
        chunks: List[Tuple[int, int]] = []
        pos = 0
        while pos < total_size:
            end = min(total_size - 1, pos + chunk_sz - 1)
            chunks.append((pos, end))
            pos = end + 1
        return chunks

    @staticmethod
    def _can_keep_alive(resp: http.client.HTTPResponse) -> bool:
        conn_hdr = (resp.getheader("Connection") or "").lower()
        if "close" in conn_hdr:
            return False
        cl = resp.getheader("Content-Length")
        if cl is None:
            return False
        try:
            return int(cl.strip()) >= 0
        except ValueError:
            return False

    def _probe_range(self, host: str, port: int, sn: str, expected: int) -> Tuple[str, int]:
        """探测对端是否支持 206 Partial Content Range 拉取。

        返回 ("ok", 0) / ("fallback", 0) / ("offline", 1) / ("error", 2)。
        """
        for attempt in range(2):
            conn, reused = self._conn_pool.acquire(host, port, timeout=SYNC_HTTP_TIMEOUT)
            keep_alive = False
            try:
                if not reused:
                    try:
                        conn.connect()
                    except OSError:
                        return "offline", 1
                conn.request(
                    "GET",
                    "/files/" + urllib.parse.quote(sn),
                    headers={
                        "X-Group-Key": self.engine.config.group_key,
                        "Range": "bytes=0-0",
                        "Connection": "keep-alive",
                    },
                )
                resp = conn.getresponse()
                status = resp.status
                accept_ranges = (resp.getheader("Accept-Ranges") or "").lower()
                content_range = resp.getheader("Content-Range") or ""
                try:
                    resp.read()
                except Exception:
                    keep_alive = False
                else:
                    keep_alive = self._can_keep_alive(resp)
                self._conn_pool.release(host, port, conn, keep_alive)
                if status in (404, 401, 403):
                    return "offline", 1
                if status != 206:
                    return "fallback", 0
                if "bytes" not in accept_ranges and not content_range.lower().startswith("bytes "):
                    return "fallback", 0
                try:
                    total_part = content_range.split()[1].rsplit("/", 1)[1]
                    if total_part != "*" and int(total_part) != expected:
                        return "fallback", 0
                except Exception:
                    return "fallback", 0
                return "ok", 0
            except (OSError, http.client.HTTPException):
                self._conn_pool.release(host, port, conn, False)
                if reused and attempt == 0:
                    continue
                return "error", 2
        return "fallback", 0

    def _try_fetch_parallel(
        self,
        host: str,
        port: int,
        fid: str,
        sn: str,
        expected: int,
        msg_ids: List[str],
        want_sha: str,
        part_path: Path,
        final_path: Path,
    ) -> Optional[Tuple[bool, int]]:
        """对 >= RANGE_CONCURRENT_MIN_BYTES 且支持 206 的文件执行 2–4 路并发 Range 分片拉取。

        返回 None 表示服务端不支持 Range/206，调用方应回退单流拉取。
        """
        probe_state, probe_code = self._probe_range(host, port, sn, expected)
        if probe_state == "fallback":
            return None
        if probe_state == "offline":
            return False, probe_code or 1
        if probe_state != "ok":
            return False, 2

        workers = self._range_worker_count(expected)
        meta_path = part_path.with_name(part_path.name + ".meta.json")
        done_set: set = set()
        if meta_path.is_file() and part_path.is_file() and part_path.stat().st_size == expected:
            try:
                m = json.loads(meta_path.read_text(encoding="utf-8"))
                if int(m.get("size") or 0) == expected and _normalize_sha256(m.get("sha256") or "") == want_sha:
                    for pair in m.get("done") or []:
                        if isinstance(pair, (list, tuple)) and len(pair) == 2:
                            done_set.add((int(pair[0]), int(pair[1])))
            except Exception:
                done_set.clear()

        chunks = self._plan_chunks(expected, workers)
        pending = [c for c in chunks if c not in done_set]

        # 预分配 .part 文件到精确大小
        try:
            need_alloc = (not part_path.is_file()) or (part_path.stat().st_size != expected)
            if need_alloc:
                done_set.clear()
                pending = list(chunks)
                with open(part_path, "wb") as f:
                    if expected > 0:
                        f.seek(expected - 1)
                        f.write(b"\0")
        except OSError:
            return False, 2

        meta_lock = threading.Lock()
        prog_lock = threading.Lock()
        use_pwrite = hasattr(os, "pwrite")
        pwrite_fd: Optional[int] = None
        if use_pwrite:
            try:
                pwrite_fd = os.open(str(part_path), os.O_RDWR)
            except OSError:
                pwrite_fd = None
                use_pwrite = False

        already_bytes = sum(e - s + 1 for s, e in done_set)
        written_box = [already_bytes]
        session_box = [0]
        start_ts = time.monotonic()
        last_emit_box = [start_ts]
        last_pct_box = [int(already_bytes * 100 / expected) if expected > 0 else 0]

        def save_meta() -> None:
            tmp_meta = meta_path.with_name(meta_path.name + ".tmp")
            payload = {"size": expected, "sha256": want_sha, "done": [[s, e] for s, e in sorted(done_set)]}
            tmp_meta.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp_meta, meta_path)

        def emit_progress(delta: int) -> None:
            now = time.monotonic()
            with prog_lock:
                written_box[0] += delta
                session_box[0] += delta
                pct = min(100, int(written_box[0] * 100 / expected)) if expected > 0 else 0
                if pct >= 100:
                    return
                since = now - last_emit_box[0]
                if pct - last_pct_box[0] >= 5 or since >= 0.3:
                    dt = max(0.001, now - start_ts)
                    bps = max(0, round(session_box[0] / dt))
                    last_pct_box[0] = pct
                    last_emit_box[0] = now
                    for mid in (msg_ids or [""]):
                        self.engine._broadcast_fn({
                            "type": "recv_progress",
                            "id": mid,
                            "pct": pct,
                            "bytesPerSec": bps,
                        })

        def fetch_chunk(rng: Tuple[int, int]) -> bool:
            s, e = rng
            want_len = e - s + 1
            for attempt in range(2):
                if self._stop.is_set():
                    return False
                conn, reused = self._conn_pool.acquire(host, port, timeout=60.0)
                fh = None
                keep_alive = False
                try:
                    if not reused:
                        conn.connect()
                        try:
                            conn.sock.settimeout(60)
                        except Exception:
                            pass
                    conn.request(
                        "GET",
                        "/files/" + urllib.parse.quote(sn),
                        headers={
                            "X-Group-Key": self.engine.config.group_key,
                            "Range": f"bytes={s}-{e}",
                            "Connection": "keep-alive",
                        },
                    )
                    resp = conn.getresponse()
                    if resp.status != 206:
                        try:
                            resp.read()
                        except Exception:
                            pass
                        self._conn_pool.release(host, port, conn, False)
                        if reused and attempt == 0:
                            continue
                        return False
                    got = 0
                    pos = s
                    if not use_pwrite:
                        fh = open(part_path, "r+b")
                        fh.seek(pos)
                    while got < want_len:
                        if self._stop.is_set():
                            return False
                        chunk = resp.read1(min(262144, want_len - got))
                        if not chunk:
                            break
                        if use_pwrite and pwrite_fd is not None:
                            os.pwrite(pwrite_fd, chunk, pos)
                        else:
                            fh.write(chunk)
                        n = len(chunk)
                        pos += n
                        got += n
                        emit_progress(n)
                    if fh is not None:
                        fh.close()
                        fh = None
                    if got != want_len:
                        self._conn_pool.release(host, port, conn, False)
                        return False
                    keep_alive = self._can_keep_alive(resp)
                    self._conn_pool.release(host, port, conn, keep_alive)
                    with meta_lock:
                        done_set.add((s, e))
                        try:
                            save_meta()
                        except OSError:
                            pass
                    return True
                except (OSError, http.client.HTTPException):
                    if fh is not None:
                        try:
                            fh.close()
                        except OSError:
                            pass
                    self._conn_pool.release(host, port, conn, False)
                    if reused and attempt == 0:
                        continue
                    return False
            return False

        try:
            if pending:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(pending))) as ex:
                    results = list(ex.map(fetch_chunk, pending))
                if not all(results):
                    return False, 2
        finally:
            if pwrite_fd is not None:
                try:
                    os.close(pwrite_fd)
                except OSError:
                    pass

        try:
            actual = part_path.stat().st_size
        except OSError:
            return False, 2
        if actual != expected:
            return False, 2
        if want_sha:
            try:
                actual_sha = sha256_file(part_path)
            except OSError:
                return False, 2
            if actual_sha != want_sha:
                for p in (part_path, meta_path):
                    try:
                        p.unlink()
                    except OSError:
                        pass
                return False, 2
        try:
            os.replace(part_path, final_path)
        except OSError:
            return False, 2
        try:
            meta_path.unlink()
        except OSError:
            pass
        self._publish_local_ready(fid, final_path, msg_ids, want_sha)
        return True, 0

    def _try_fetch(self, host: str, port: int, fid: str, sn: str, expected: int, msg_ids: List[str], want_sha: str = ""):
        want_sha = _normalize_sha256(want_sha)
        final_path = self.dest_dir / sn
        if final_path.exists() and expected > 0 and final_path.stat().st_size != expected:
            final_path = unique_dest(self.dest_dir, sn)
        part_path = self.dest_dir / f"{sn}.{fid[:8]}.part"
        meta_path = part_path.with_name(part_path.name + ".meta.json")
        offset = part_path.stat().st_size if part_path.is_file() else 0
        if expected > 0 and offset > expected:
            # Leftover corrupt/oversized part -> restart clean
            try:
                part_path.unlink()
            except OSError:
                pass
            offset = 0

        # 满额 .part 先校验再原子提交，避免对服务端发多余请求（排除尚有未完成分片 meta 的预分配文件）
        if part_path.is_file() and expected > 0 and offset == expected and not meta_path.is_file():
            ok_hash = True
            if want_sha:
                try:
                    ok_hash = sha256_file(part_path) == want_sha
                except OSError:
                    ok_hash = False
            if not ok_hash:
                try:
                    part_path.unlink()
                except OSError:
                    pass
                offset = 0
            else:
                try:
                    os.replace(part_path, final_path)
                    self._publish_local_ready(fid, final_path, msg_ids, want_sha)
                except OSError:
                    return False, 2
                return True, 0

        # 大文件优先尝试 2–4 路并发 Range 分片拉取；不支持 206 自动回退单流
        # 若显式强制单流（_force_single_stream=True，例如旧版兼容/诊断），跳过并发路径
        if expected >= RANGE_CONCURRENT_MIN_BYTES and not getattr(self, "_force_single_stream", False):
            par_res = self._try_fetch_parallel(host, port, fid, sn, expected, msg_ids, want_sha, part_path, final_path)
            if par_res is not None:
                return par_res

        # 若此前是并发预分配但回退了单流，重新从头拉取以避免把零字节占位当成真实进度
        if meta_path.is_file():
            for p in (meta_path, part_path):
                try:
                    p.unlink()
                except OSError:
                    pass
            offset = 0

        conn, reused = self._conn_pool.acquire(host, port, timeout=SYNC_HTTP_TIMEOUT)
        out = None
        keep_alive = False
        try:
            if not reused:
                try:
                    conn.connect()
                except OSError:
                    return False, 1  # peer offline / unreachable
            try:
                if conn.sock is not None:
                    conn.sock.settimeout(60)
            except Exception:
                pass
            headers = {"X-Group-Key": self.engine.config.group_key, "Connection": "keep-alive"}
            if offset > 0:
                headers["Range"] = f"bytes={offset}-"
            conn.request("GET", "/files/" + urllib.parse.quote(sn), headers=headers)
            resp = conn.getresponse()
            status = resp.status
            if status == 416:
                try:
                    resp.read()
                except Exception:
                    pass
                if expected > 0 and offset == expected and part_path.is_file():
                    if want_sha:
                        ok_hash = False
                        try:
                            ok_hash = sha256_file(part_path) == want_sha
                        except OSError:
                            ok_hash = False
                        if not ok_hash:
                            try:
                                part_path.unlink()
                            except OSError:
                                pass
                            return False, 2
                    try:
                        os.replace(part_path, final_path)
                        self._publish_local_ready(fid, final_path, msg_ids, want_sha)
                    except OSError:
                        return False, 2
                    return True, 0
                return False, 2
            if status in (404, 401, 403):
                resp.read()
                return False, 1
            if status not in (200, 206):
                resp.read()
                return False, 2

            append = False
            cr_total = 0
            expected_body = None
            if status == 206:
                cr = resp.getheader("Content-Range") or ""
                # bytes start-end/total
                try:
                    rng = cr.split()[1]
                    range_part, total_part = rng.rsplit("/", 1)
                    start_part, end_part = range_part.split("-", 1)
                    cr_start = int(start_part)
                    cr_end = int(end_part)
                    cr_total = int(total_part)
                    expected_body = cr_end - cr_start + 1
                except Exception:
                    cr_start = 0
                    cr_total = 0
                    expected_body = None
                if cr_start == offset and offset > 0:
                    append = True
                elif cr_start == 0:
                    offset = 0
                    append = False
                else:
                    return False, 2
            else:
                cl = resp.getheader("Content-Length")
                if cl is not None:
                    try:
                        expected_body = int(cl.strip())
                        if expected_body < 0:
                            expected_body = None
                    except ValueError:
                        expected_body = None

            mode = "ab" if append else "wb"
            out = open(part_path, mode)
            written = offset
            last_pct = int(written * 100 / expected) if expected > 0 else 0

            # 速度估算：只累计本次连接新写入字节，隔离断点续传 offset
            start_ts = time.monotonic()
            sample_start = start_ts
            sample_bytes = 0
            session_bytes = 0
            ema_bps = -1.0  # 字节/秒，负值表示尚无完整采样窗口

            # 广播节流状态
            last_emit_ts = start_ts
            has_emitted = False

            SAMPLE_MIN_SEC = 0.25       # 250ms 采样一次瞬时速度
            FIRST_SPEED_MIN_SEC = 0.1   # 首个兜底速度至少累计 100ms
            EMIT_HEARTBEAT_SEC = 0.3    # 慢速/大文件心跳间隔 300ms
            EMIT_MIN_SEC = 0.1          # 快速跳变最小间隔 100ms，防刷屏
            STALL_RESET_SEC = 2.0       # 卡顿达到 2s 后重置旧速度
            TAU_SEC = 0.8               # 时间常数 0.8s（等效近 1~2s 窗口）

            while True:
                try:
                    chunk = resp.read1(262144)
                except (http.client.HTTPException, OSError):
                    return False, 2
                if not chunk:
                    break
                out.write(chunk)
                chunk_len = len(chunk)
                written += chunk_len
                session_bytes += chunk_len
                sample_bytes += chunk_len

                now = time.monotonic()

                # 1) 更新近 1~2 秒平滑速度（独立于广播节流）
                sample_dt = now - sample_start
                if sample_dt >= SAMPLE_MIN_SEC:
                    if sample_bytes > 0:
                        inst_bps = sample_bytes / sample_dt
                        if ema_bps < 0.0 or sample_dt >= STALL_RESET_SEC:
                            ema_bps = inst_bps
                        else:
                            alpha = 1.0 - math.exp(-sample_dt / TAU_SEC)
                            ema_bps = alpha * inst_bps + (1.0 - alpha) * ema_bps
                    sample_start = now
                    sample_bytes = 0

                # 2) 广播节流（pct == 100 留给循环后的既有广播收尾，不重复发）
                total_ref = expected if expected > 0 else cr_total
                if total_ref > 0:
                    pct = min(100, int(written * 100 / total_ref))
                    if pct < 100:
                        since_emit = now - last_emit_ts
                        should_emit = (
                            not has_emitted
                            or (pct - last_pct >= 5 and since_emit >= EMIT_MIN_SEC)
                            or (since_emit >= EMIT_HEARTBEAT_SEC)
                        )
                        if should_emit:
                            if ema_bps >= 0.0:
                                bytes_per_sec = max(0, round(ema_bps))
                            else:
                                total_dt = now - start_ts
                                if session_bytes > 0 and total_dt >= FIRST_SPEED_MIN_SEC:
                                    bytes_per_sec = max(0, round(session_bytes / total_dt))
                                else:
                                    bytes_per_sec = 0

                            last_pct = pct
                            last_emit_ts = now
                            has_emitted = True
                            for mid in (msg_ids or [""]):
                                self.engine._broadcast_fn({
                                    "type": "recv_progress",
                                    "id": mid,
                                    "pct": pct,
                                    "bytesPerSec": bytes_per_sec,
                                })
            out.close()
            out = None
            keep_alive = self._can_keep_alive(resp) and (expected_body is None or session_bytes == expected_body)
            self._conn_pool.release(host, port, conn, keep_alive)
            conn = None

            if expected_body is not None and session_bytes < expected_body:
                return False, 2  # early EOF: keep .part for next resume

            actual = part_path.stat().st_size
            if expected > 0 and actual != expected:
                return False, 2  # keep .part for next resume
            if want_sha:
                try:
                    actual_sha = sha256_file(part_path)
                except OSError:
                    return False, 2
                if actual_sha != want_sha:
                    try:
                        part_path.unlink()
                    except OSError:
                        pass
                    return False, 2  # corrupted bytes: delete .part and refuse success
            try:
                os.replace(part_path, final_path)
            except OSError:
                return False, 2
            self._publish_local_ready(fid, final_path, msg_ids, want_sha)
            return True, 0
        except (OSError, http.client.HTTPException):
            return False, 2
        finally:
            if out is not None:
                try:
                    out.close()
                except OSError:
                    pass
            if conn is not None:
                try:
                    self._conn_pool.release(host, port, conn, False)
                except Exception:
                    pass
