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

import hashlib
import hmac
import json
import os
import secrets
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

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
BG_MAX_BYTES = 20 * 1024 * 1024
AUTO_FILE_LIMIT = 200 * 1024 * 1024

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
                gk = self._init_group_key if (self._init_group_key and len(self._init_group_key) >= 16) else secrets.token_hex(24)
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
            self.seeds: List[str] = [str(s) for s in (raw.get("seeds") or []) if isinstance(s, str)]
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
        return hmac.compare_digest(self.group_key.encode("utf-8"), str(key).encode("utf-8"))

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
        item = f"{host}:{int(port)}"
        with self._lock:
            if item not in self.seeds and not item.startswith("127."):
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
    def put_file_record(self, file_id: str, path: str, size: int, state: str) -> None:
        if not file_id:
            return
        assert state in FILE_STATES, f"invalid file state {state}"
        with self._lock:
            self._file_map[file_id] = {"path": str(path or ""), "size": int(size or 0), "state": state}
            self._save_file_map_locked()

    def get_file_record(self, file_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            r = self._file_map.get(file_id)
            return dict(r) if r else None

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
