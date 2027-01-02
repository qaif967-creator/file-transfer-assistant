import ctypes
import hashlib
import io
import ipaddress
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import asyncio
import uuid
import webbrowser
import zlib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List
from urllib.parse import quote, unquote

import uvicorn
from fastapi import Body, FastAPI, File, Form, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

import peer_sync

# ================= 配置区域 =================
APP_VERSION = "1.7.4"
PORT = int(os.environ.get("LINKDROP_PORT", "8000"))
DISCOVERY_PORT = 53317  # 手机 App 自动发现电脑端用的 UDP 广播端口


def get_app_dir() -> Path:
    """获取数据文件存放目录：打包后为 exe 同级目录，源码运行时为脚本所在目录"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


BASE_DIR = Path(os.environ["LINKDROP_DATA_DIR"]).resolve() if os.environ.get("LINKDROP_DATA_DIR") else get_app_dir()
BASE_DIR.mkdir(parents=True, exist_ok=True)
# 收到即原名直存：用户能直接看到、拖进微信也不会变成乱码
RECEIVED_DIR = BASE_DIR / "ReceivedFiles"
# 旧版本遗留目录（时间戳+UUID 命名），只为兼容历史记录里的老文件
UPLOAD_DIR = BASE_DIR / "uploads"
HISTORY_FILE = BASE_DIR / "history.json"
BG_FILE = BASE_DIR / "chat_bg.jpg"      # 全设备同步的聊天背景（手机换背景电脑跟着变）
RECEIVED_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = BASE_DIR / "启动日志.txt"

# 关键修复：PyInstaller 无控制台模式（--noconsole）下 sys.stdout / sys.stderr 为 None，
# 会让 uvicorn 初始化日志时抛出 "Unable to configure formatter 'default'"，导致端口无法监听。
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")


def log(msg):
    """把启动过程写到 exe 同级目录的日志文件，便于排查问题"""
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg) + "\n")
    except Exception:
        pass


SERVER_READY = threading.Event()
SERVER_FAILED = threading.Event()   # 服务起不来（端口被占等）时置位，界面线程不必干等超时
SERVER_ERROR = []


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """服务就绪信号：启动时拉起对等同步引擎，停止时清理守护线程与 socket。"""
    global _LOOP
    _LOOP = asyncio.get_running_loop()
    ensure_sync_engine()
    SERVER_READY.set()
    log("服务已就绪")
    try:
        yield
    finally:
        global SYNC_ENGINE
        if SYNC_ENGINE is not None:
            try:
                if getattr(SYNC_ENGINE, "download_mgr", None) is not None:
                    SYNC_ENGINE.download_mgr.stop()
            except Exception:
                pass
            try:
                SYNC_ENGINE.stop()
            except Exception:
                pass


app = FastAPI(lifespan=lifespan)


# ================= 工具函数 =================
def _interface_ipv4():
    """列出真实网卡 IPv4，优先 Windows ipconfig；失败时回退主机名解析。"""
    found = []
    if os.name == "nt":
        try:
            output = subprocess.check_output(
                ["ipconfig"], text=True, encoding="gbk", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            section = ""
            for line in output.splitlines():
                if line and not line[0].isspace():
                    section = line.strip().lower()
                match = re.search(r"IPv4[^\d]*(\d+(?:\.\d+){3})", line)
                if match:
                    found.append((section, match.group(1)))
        except Exception:
            pass
    if not found:
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                found.append(("", info[4][0]))
        except Exception:
            pass
    # 保持网卡顺序，去重。
    return list(dict.fromkeys(found))


def _ip_score(section: str, ip: str) -> int:
    """真实局域网优先，代理/VPN/热点/自动配置地址降权。"""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return -10000
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified:
        return -10000
    # Mihomo/Clash 等 fake-ip 网段，绝不是手机可访问的家庭 LAN 地址。
    if addr in ipaddress.ip_network("198.18.0.0/15"):
        return -9000
    if not addr.is_private:
        return -8000
    text = (section or "").lower()
    score = 100
    if any(k in text for k in ("mihomo", "clash", "tap", "tun", "vpn", "wintun", "loopback")):
        score -= 500
    if any(k in text for k in ("wlan", "wi-fi", "wifi", "无线", "以太网", "ethernet")):
        score += 80
    if any(k in text for k in ("本地连接*", "local area connection*", "热点", "hotspot")):
        score -= 40
    # Windows 移动热点常见地址，仅在无正常 LAN 时作为候选。
    if ip == "192.168.137.1":
        score -= 80
    return score


_LAN_IP_TTL = 10.0          # 缓存时长（秒）：发现线程每秒都要 IP，不能每次都起 ipconfig 子进程
_lan_ip_cache = {"ip": None, "ts": 0.0}
_lan_ip_lock = threading.Lock()


def _get_lan_ip_uncached() -> str:
    candidates = _interface_ipv4()
    if candidates:
        section, ip = max(candidates, key=lambda item: _ip_score(*item))
        if _ip_score(section, ip) > -1000:
            return ip
    # 跨平台兜底：只接受正常私网地址，不能接受 fake-ip 回环。
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.255.255", 9))
        ip = s.getsockname()[0]
        s.close()
        if _ip_score("", ip) > -1000:
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def get_lan_ip(force_refresh: bool = False) -> str:
    """选择手机能访问的真实局域网地址，不再被代理 fake-ip 网卡误导。

    结果缓存 _LAN_IP_TTL 秒：实测 Windows 上一次 ipconfig 子进程约 70ms，
    发现线程每秒轮询一次太浪费。换 Wi-Fi 后广播最多延迟一个 TTL 自动跟上；
    二维码、/api/info 这类用户主动触发的调用传 force_refresh=True 拿实时值。
    """
    now = time.monotonic()
    if not force_refresh:
        with _lan_ip_lock:
            if _lan_ip_cache["ip"] and now - _lan_ip_cache["ts"] < _LAN_IP_TTL:
                return _lan_ip_cache["ip"]
    ip = _get_lan_ip_uncached()
    with _lan_ip_lock:
        _lan_ip_cache["ip"] = ip
        _lan_ip_cache["ts"] = time.monotonic()
    return ip


def _broadcast_targets(ip: str):
    """同时发全局广播和真实网段定向广播，兼容手机/路由器过滤全局广播。"""
    targets = {"255.255.255.255"}
    try:
        addr = ipaddress.ip_address(ip)
        if addr.is_private and not addr.is_loopback and not addr.is_link_local:
            targets.add(str(ipaddress.ip_network(f"{ip}/24", strict=False).broadcast_address))
    except ValueError:
        pass
    return sorted(targets)


def discovery_beacon():
    """向真实局域网广播本服务地址，供手机 App 自动发现电脑端。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    payload = f"FILETRANSFER|{PORT}".encode("utf-8")
    while True:
        ip = get_lan_ip()
        for target in _broadcast_targets(ip):
            try:
                sock.sendto(payload, (target, DISCOVERY_PORT))
            except Exception:
                pass
        time.sleep(1.0)


CONFIG = peer_sync.NodeConfig(
    BASE_DIR,
    group_key=os.environ.get("LINKDROP_GROUP_KEY") or None,
    node_name=os.environ.get("LINKDROP_NODE_NAME") or None,
)
STORE = peer_sync.HistoryStore(BASE_DIR, CONFIG, platform="windows")
STORE.load()
_history_lock = STORE._lock

# 实时同步引擎由 peer_sync.SyncEngine 在 T-005 启动时挂载；未启动时本地功能完全独立可用。
SYNC_ENGINE = None
PAIR_GUARD = peer_sync.PairGuard()
_LOOP = None
SHOW_WINDOW_HOOK = None


def _threadsafe_broadcast(msg: dict) -> None:
    loop = _LOOP
    if loop is None or loop.is_closed():
        return

    def _do():
        try:
            asyncio.ensure_future(manager.broadcast(msg))
        except Exception:
            pass

    try:
        loop.call_soon_threadsafe(_do)
    except RuntimeError:
        pass


def _threadsafe_devices_changed() -> None:
    loop = _LOOP
    if loop is None or loop.is_closed():
        return

    def _do():
        try:
            asyncio.ensure_future(manager.broadcast_devices())
        except Exception:
            pass

    try:
        loop.call_soon_threadsafe(_do)
    except RuntimeError:
        pass


_ENGINE_INIT_LOCK = threading.Lock()


def ensure_sync_engine():
    global SYNC_ENGINE
    if SYNC_ENGINE is None:
        with _ENGINE_INIT_LOCK:
            if SYNC_ENGINE is None:
                eng = peer_sync.SyncEngine(
                    store=STORE,
                    config=CONFIG,
                    port=PORT,
                    data_dir=BASE_DIR,
                    broadcast_fn=_threadsafe_broadcast,
                    devices_changed_fn=_threadsafe_devices_changed,
                    lan_ip_fn=lambda: get_lan_ip(force_refresh=False),
                    resolve_file_fn=lambda sn: resolve_saved(sn),
                    log_fn=log,
                    udp_enabled=(os.environ.get("LINKDROP_DISABLE_PEER_UDP") != "1"),
                    udp_port=int(os.environ.get("LINKDROP_PEER_UDP_PORT", str(peer_sync.PEER_DISCOVERY_PORT))),
                )
                mgr = peer_sync.FileDownloadManager(STORE, eng, RECEIVED_DIR, log_fn=log)
                eng.download_mgr = mgr
                eng.on_new_files = mgr.on_new_files
                eng.file_states_provider = mgr.get_states_map
                SYNC_ENGINE = eng
    return SYNC_ENGINE


def notify_peers_msg(msg: dict) -> None:
    if SYNC_ENGINE is not None:
        SYNC_ENGINE.enqueue_local_message(dict(msg))


def notify_peers_tombs(ids) -> None:
    if SYNC_ENGINE is not None:
        SYNC_ENGINE.enqueue_tombstones(list(ids))


def notify_peers_stars(stars) -> None:
    if SYNC_ENGINE is not None:
        SYNC_ENGINE.enqueue_stars(list(stars))


def notify_peers_bg(bg_v: str) -> None:
    if SYNC_ENGINE is not None:
        SYNC_ENGINE.enqueue_background(str(bg_v or ""))


def load_history() -> List[dict]:
    """读取合并排序后的完整历史（保留三段保护：主文件 → .bak → 抛错拒写）。"""
    return STORE.list_messages()


def save_history(messages: List[dict]):
    STORE.replace_all_legacy(messages)


def append_message(msg: dict):
    return STORE.create_local_message(msg)


# ================= 文件名处理：原名直存 =================
_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_filename(name: str) -> str:
    """去掉路径和 Windows 非法字符，保留原始文件名（中文、表情都不动）"""
    name = (name or "").replace("\\", "/").split("/")[-1]
    name = _ILLEGAL.sub("_", name).strip().rstrip(".")
    if not name:
        name = "未命名文件"
    if len(name) > 180:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:150] + dot + ext[:30]) if dot else name[:180]
    return name


def unique_path(directory: Path, filename: str) -> Path:
    """同名文件不覆盖：依次尝试 文件名 (1).后缀、文件名 (2).后缀 …"""
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem, dot, ext = filename.rpartition(".")
    if not dot:
        stem, ext = filename, ""
    index = 1
    while True:
        candidate = directory / f"{stem} ({index}){dot}{ext}"
        if not candidate.exists():
            return candidate
        index += 1


def reserve_upload_path(filename: str):
    """原子创建 .part 临时文件，防止并发同名上传互相截断。"""
    stem, dot, ext = filename.rpartition(".")
    if not dot:
        stem, ext = filename, ""
    for index in range(10000):
        suffix = "" if index == 0 else f" ({index})"
        final_name = f"{stem}{suffix}{dot}{ext}" if index else filename
        final_path = RECEIVED_DIR / final_name
        # 最终文件已存在（同名重复上传）就继续找下一个序号，绝不覆盖旧文件
        if final_path.exists():
            continue
        part = RECEIVED_DIR / (final_name + ".part")
        try:
            fd = os.open(str(part), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            return os.fdopen(fd, "wb"), part, final_path
        except FileExistsError:
            # 另一个上传正在使用这个临时文件
            continue
    raise RuntimeError("无法分配文件名，请稍后重试")


def resolve_saved(saved_name: str):
    """按 saved_name 找磁盘上的真实文件：新文件在 ReceivedFiles，老文件在 uploads"""
    name = Path(saved_name or "").name
    if not name:
        return None
    for directory in (RECEIVED_DIR, UPLOAD_DIR):
        candidate = directory / name
        if candidate.exists():
            return candidate
    return None


def rel_path_of(path: Path) -> str:
    """history.json 里记录的真实相对路径，如 ReceivedFiles/照片.jpg"""
    try:
        return path.relative_to(BASE_DIR).as_posix()
    except Exception:
        return path.name


# ================= 图片宽高（纯标准库读文件头，供前端首屏直接按最终尺寸占位，避免图片加载时列表高度跳变） =================
_DIM_CACHE: dict = {}


def _jpeg_dims(f):
    """读 JPEG 的 SOF 宽高与 EXIF 方向；失败返回 (0, 0, 1)"""
    w = h = 0
    orientation = 1
    f.seek(2)
    while True:
        b = f.read(1)
        if not b:
            break
        if b != b"\xff":
            continue
        m = f.read(1)
        while m == b"\xff":
            m = f.read(1)
        if not m:
            break
        code = m[0]
        if code in (0xd8, 0x01) or 0xd0 <= code <= 0xd7:
            continue
        if code in (0xd9, 0xda):
            break
        seg = f.read(2)
        if len(seg) < 2:
            break
        ln = struct.unpack(">H", seg)[0]
        if ln < 2:
            break
        if code in (0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf):
            data = f.read(5)
            if len(data) == 5:
                h, w = struct.unpack(">HH", data[1:5])
            break
        if code == 0xe1 and ln - 2 <= 65533:
            data = f.read(ln - 2)
            idx = data.find(b"Exif\x00\x00")
            if idx >= 0:
                tiff = data[idx + 6:]
                try:
                    endian = "<" if tiff[:2] == b"II" else ">"
                    off = struct.unpack(endian + "I", tiff[4:8])[0]
                    cnt = struct.unpack(endian + "H", tiff[off:off + 2])[0]
                    for k in range(min(cnt, 64)):
                        e = off + 2 + k * 12
                        tag = struct.unpack(endian + "H", tiff[e:e + 2])[0]
                        if tag == 0x0112:
                            orientation = struct.unpack(endian + "H", tiff[e + 8:e + 10])[0]
                            break
                except Exception:
                    pass
        else:
            f.seek(ln - 2, 1)
    return w, h, orientation


def image_dimensions(path):
    """读取图片文件头拿显示宽高（已考虑 EXIF 旋转）；不支持或损坏返回 (0, 0)"""
    try:
        with open(path, "rb") as f:
            head = f.read(32)
            if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n":
                w, h = struct.unpack(">II", head[16:24])
                return int(w), int(h)
            if head[:6] in (b"GIF87a", b"GIF89a"):
                w, h = struct.unpack("<HH", head[6:10])
                return int(w), int(h)
            if head[:2] == b"BM" and len(head) >= 26:
                w, h = struct.unpack("<ii", head[18:26])
                return abs(int(w)), abs(int(h))
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                f.seek(12)
                chunk = f.read(18)
                if len(chunk) >= 18:
                    fourcc = chunk[:4]
                    if fourcc == b"VP8 ":
                        if chunk[11:14] == b"\x9d\x01\x2a":
                            w, h = struct.unpack("<HH", chunk[14:18])
                            return int(w & 0x3FFF), int(h & 0x3FFF)
                    elif fourcc == b"VP8L" and chunk[8] == 0x2F:
                        b0, b1, b2, b3 = chunk[9:13]
                        w = 1 + (((b1 & 0x3F) << 8) | b0)
                        h = 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
                        return int(w), int(h)
                    elif fourcc == b"VP8X":
                        w = 1 + int.from_bytes(chunk[12:15], "little")
                        h = 1 + int.from_bytes(chunk[15:18], "little")
                        return w, h
                return 0, 0
            if head[:2] == b"\xff\xd8":
                w, h, ori = _jpeg_dims(f)
                if w > 0 and h > 0 and ori in (5, 6, 7, 8):
                    w, h = h, w
                return int(w), int(h)
    except Exception:
        pass
    return 0, 0


def enrich_image_dims(messages):
    """给缺少 nw/nh 的图片消息补上宽高（按文件缓存，历史接口和上传返回共用）"""
    if not isinstance(messages, list):
        return messages
    for m in messages:
        if not isinstance(m, dict) or m.get("type") != "image":
            continue
        if int(m.get("nw") or 0) > 0 and int(m.get("nh") or 0) > 0:
            continue
        sn = m.get("saved_name")
        if not sn:
            continue
        path = resolve_saved(sn)
        if path is None:
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        key = (str(path), st.st_size, st.st_mtime_ns)
        wh = _DIM_CACHE.get(key)
        if wh is None:
            wh = image_dimensions(path)
            if len(_DIM_CACHE) > 4000:
                _DIM_CACHE.clear()
            _DIM_CACHE[key] = wh
        if wh[0] > 0 and wh[1] > 0:
            m["nw"], m["nh"] = wh[0], wh[1]
    return messages


# ================= WebSocket 连接管理（多设备在线） =================
class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []
        # id(websocket) -> {"device_id", "device_name", "device_type"}
        self.devices = {}

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        self.devices[id(websocket)] = {
            "device_id": "",
            "device_name": "未知设备",
            "device_type": "unknown",
        }

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        self.devices.pop(id(websocket), None)

    def register(self, websocket: WebSocket, data: dict):
        self.devices[id(websocket)] = {
            "device_id": str(data.get("device_id") or ""),
            "device_name": str(data.get("device_name") or "未知设备")[:24],
            "device_type": str(data.get("device_type") or "unknown"),
        }

    def device_list(self):
        """本机 UI 连接 + 同圈在线对等节点（无主机设备圈视角）"""
        seen = {}
        for info in self.devices.values():
            key = info["device_id"]
            if not key:
                continue
            seen[key] = info
        if SYNC_ENGINE is not None:
            for pd in SYNC_ENGINE.online_peer_devices():
                seen.setdefault(pd["device_id"], pd)
        return list(seen.values())

    async def broadcast(self, message: dict):
        dead = []
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception:
                dead.append(connection)
        for conn in dead:
            self.disconnect(conn)

    async def broadcast_devices(self):
        await self.broadcast({"type": "online_devices", "devices": self.device_list()})


manager = ConnectionManager()


# ================= API 路由 =================
_APPLE_ICON_CACHE = None


def _build_apple_icon_png(size: int = 180) -> bytes:
    """生成 180x180 极简绿白双向传输图标 PNG（纯标准库，供 iOS 添加到主屏幕）"""
    rows = []
    half = size / 2.0
    for y in range(size):
        row = bytearray([0])
        t = y / (size - 1)
        bg_r = int(20 * (1 - t) + 7 * t)
        bg_g = int(212 * (1 - t) + 193 * t)
        bg_b = int(108 * (1 - t) + 96 * t)
        for x in range(size):
            nx = (x - half) / half
            ny = (y - half) / half
            on_white = (
                (-0.46 <= nx <= 0.24 and abs(ny + 0.22) <= 0.068)
                or (0.20 <= nx <= 0.48 and abs(ny + 0.22) <= (0.48 - nx) * 0.92)
                or (-0.24 <= nx <= 0.46 and abs(ny - 0.22) <= 0.068)
                or (-0.48 <= nx <= -0.20 and abs(ny - 0.22) <= (nx + 0.48) * 0.92)
            )
            if on_white:
                row.extend((255, 255, 255))
            else:
                row.extend((bg_r, bg_g, bg_b))
        rows.append(bytes(row))

    raw = b"".join(rows)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw, 9))
        + _chunk(b"IEND", b"")
    )


def get_web_dir() -> Path:
    """前端静态资源目录：PyInstaller onefile 在 sys._MEIPASS/web，源码运行在 app.py 同级 web/。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "web"
    return Path(__file__).resolve().parent / "web"


WEB_DIR = get_web_dir()


@app.get("/", response_class=HTMLResponse)
async def index():
    try:
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    except OSError as exc:
        log(f"读取 web/index.html 失败: {type(exc).__name__}: {exc}")
        return HTMLResponse(content="<h1>LinkDrop 页面资源缺失</h1>", status_code=500)
    return HTMLResponse(content=html, headers={"Cache-Control": "no-cache"})


@app.get("/static/{filename}")
async def static_asset(filename: str):
    """只放行白名单内的前端静态文件，任何含 .. / 路径分隔符的请求一律 404。"""
    if filename not in ("app.css", "app.js"):
        return Response(status_code=404)
    p = (WEB_DIR / filename).resolve()
    if p.parent != WEB_DIR.resolve() or not p.is_file():
        return Response(status_code=404)
    media = "text/css; charset=utf-8" if filename.endswith(".css") else "application/javascript; charset=utf-8"
    return FileResponse(p, media_type=media, headers={"Cache-Control": "no-cache"})


@app.get("/apple-touch-icon.png")
async def apple_touch_icon():
    global _APPLE_ICON_CACHE
    bundled = WEB_DIR / "apple-touch-icon.png"
    if bundled.is_file():
        return FileResponse(bundled, media_type="image/png",
                            headers={"Cache-Control": "public, max-age=86400"})
    if _APPLE_ICON_CACHE is None:
        _APPLE_ICON_CACHE = _build_apple_icon_png(180)
    return Response(
        content=_APPLE_ICON_CACHE,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/favicon-16.png")
async def favicon_16():
    """标签页 16px：像素对齐简化版原图直出，绝不再让浏览器二次缩放（v1.7.4 视觉审稿 C 方案）。"""
    return _serve_web_png("favicon-16.png")


@app.get("/favicon-16@2x.png")
async def favicon_16_2x():
    return _serve_web_png("favicon-16@2x.png")


def _app_icon_candidates():
    """app_icon.ico 可能出现的三个位置（打包后随 web 资源进 _MEIPASS/web，源码运行在仓库根）。"""
    return (WEB_DIR / "app_icon.ico", BASE_DIR / "app_icon.ico",
            Path(__file__).resolve().parent / "app_icon.ico")


@app.get("/favicon.ico")
async def favicon_ico():
    """浏览器默认会抢这一条：有 app_icon.ico 就直接给（含 16 帧简化版），没有就用 16px PNG 现拼单帧 ICO。"""
    for cand in _app_icon_candidates():
        if cand.is_file():
            return FileResponse(cand, media_type="image/x-icon",
                                headers={"Cache-Control": "public, max-age=86400"})
    png = _web_png_bytes("favicon-16.png")
    if png:
        return Response(content=_ico_from_png(png, 16), media_type="image/x-icon",
                        headers={"Cache-Control": "public, max-age=86400"})
    return Response(status_code=404)


def _serve_web_png(name: str):
    p = WEB_DIR / name
    if not p.is_file():
        return Response(status_code=404)
    return FileResponse(p, media_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})


def _web_png_bytes(name: str) -> bytes:
    p = WEB_DIR / name
    return p.read_bytes() if p.is_file() else b""


def _ico_from_png(png: bytes, size: int) -> bytes:
    """单帧 PNG-in-ICO（Vista+ 支持），只为兜住浏览器默认的 /favicon.ico 抢请求。"""
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), 6 + 16)
    return header + entry + png


@app.get("/api/clipboard_image/{token}")
async def clipboard_image(token: str):
    """一次性取走电脑端剪贴板图片（DesktopApi.read_clipboard_image 生成的临时 PNG）"""
    with _CLIPBOARD_TMP_LOCK:
        path = _CLIPBOARD_TMP.pop(token, None)
    if not path:
        return Response(status_code=404)
    try:
        data = Path(path).read_bytes()
    except OSError:
        return Response(status_code=404)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return Response(content=data, media_type="image/png")


@app.post("/api/show_window")
async def show_window():
    """只供本机第二次启动时唤醒托盘里的主窗口（回环访问，不含任何用户数据）"""
    hook = SHOW_WINDOW_HOOK
    if hook is None:
        return {"ok": False}
    try:
        hook()
        return {"ok": True}
    except Exception as e:
        log(f"唤醒窗口失败: {e}")
        return {"ok": False}


@app.get("/api/history")
async def get_history(after_seq: int = 0):
    """after_seq>0 时只返回离线期间新增的消息，供断线重连 / 熄屏回来补拉"""
    messages = load_history()
    enrich_image_dims(messages)   # 图片消息带上 nw/nh，手机首屏按最终尺寸占位，滚动不会跑偏
    if after_seq > 0:
        return [m for m in messages if int(m.get("seq") or 0) > after_seq]
    return messages


@app.get("/api/info")
async def get_info(page: str = ""):
    ip = get_lan_ip(force_refresh=True)  # 手机连的是这里的地址，必须拿实时 IP，不能吃缓存
    if page and page != APP_VERSION:
        log(f"页面版本不一致：手机页面={page}，电脑端={APP_VERSION}（将自动刷新）")
    return {
        "url": f"http://{ip}:{PORT}",
        "service": "file-transfer-assistant",
        "version": APP_VERSION,
        "ip": ip,
        "port": PORT,
        "node_id": CONFIG.node_id,
        "node_name": CONFIG.node_name,
        "platform": "windows",
        "role": "peer",
        "proto": peer_sync.PROTO,
    }


@app.get("/api/background")
async def get_background():
    """全设备共享的聊天背景；没有设置过返回 404（X-BG-Version 用于客户端判断是否真的变了）"""
    if not BG_FILE.exists():
        return Response(status_code=404)
    ver = STORE.bg_v
    if not ver:
        try:
            ver = str(BG_FILE.stat().st_mtime_ns)
        except OSError:
            ver = ""
    return FileResponse(BG_FILE, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store", "X-BG-Version": ver})


@app.post("/api/background")
async def set_background(file: UploadFile = File(...), sender_id: str = Form("")):
    """任一端更换聊天背景：保存并推送给设备圈其它节点同步"""
    data = await file.read()
    await file.close()
    if not data or len(data) > peer_sync.BG_MAX_BYTES:
        return JSONResponse(status_code=400, content={"detail": "背景图片无效或超过 20MB", "code": "FILE_TOO_LARGE"})
    tmp = BG_FILE.with_name(f"chat_bg.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, BG_FILE)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    ver = str(int(time.time() * 1000))
    STORE.set_bg_v(ver)
    await manager.broadcast({
        "type": "background",
        "action": "set",
        "sender_id": sender_id,
        "v": ver,
        "bg_v": ver,
    })
    notify_peers_bg(ver)
    return {"status": "ok", "size": len(data), "v": ver, "bg_v": ver}


@app.delete("/api/background")
async def clear_background(sender_id: str = ""):
    """恢复默认背景：删除本机共享背景并广播给所有在线设备与对等节点"""
    try:
        BG_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    ver = str(int(time.time() * 1000))
    STORE.set_bg_v(ver)
    await manager.broadcast({"type": "background", "action": "clear", "sender_id": sender_id, "v": ver, "bg_v": ver})
    notify_peers_bg(ver)
    return {"status": "ok", "v": ver, "bg_v": ver}


@app.get("/api/qrcode")
async def get_qrcode(data: str = ""):
    """生成二维码 SVG；默认内容为当前设备圈邀请 JSON（含一次性票据、6位码与局域网地址），也可传 data 指定文本。"""
    text = data
    if not text:
        ensure_sync_engine()
        inv = CONFIG.new_invite(get_lan_ip(force_refresh=True), PORT)
        text = json.dumps(inv, ensure_ascii=False, separators=(",", ":"))
    try:
        import qrcode
        import qrcode.image.svg

        img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage)
        buf = io.BytesIO()
        img.save(buf)
        return Response(content=buf.getvalue(), media_type="image/svg+xml")
    except ImportError:
        return Response(content="", status_code=404)


@app.get("/api/node/status")
async def node_status():
    ensure_sync_engine()
    ip = get_lan_ip(force_refresh=False)
    inv = CONFIG.new_invite(ip, PORT)
    peers = []
    for p in SYNC_ENGINE.active_targets():
        peers.append({"ip": p["host"], "port": int(p["port"]), "id": p.get("node_id") or "", "name": p.get("name") or ""})
    return {
        "port": PORT,
        "node_id": CONFIG.node_id,
        "node_name": CONFIG.node_name,
        "platform": "windows",
        "role": "peer",
        "online_count": SYNC_ENGINE.online_count(),
        "pair_code": inv["code"],
        "invite": inv,
        "invite_json": json.dumps(inv, ensure_ascii=False, separators=(",", ":")),
        "peers": peers,
        "file_states": SYNC_ENGINE.file_states_provider() if SYNC_ENGINE.file_states_provider else {},
    }


@app.post("/api/pair")
async def pair_device(request: Request):
    """设备圈配对：外部设备凭票据/6位码换取 group_key 与 HttpOnly Cookie；本机回环可执行加入其它圈（action=join）。"""
    client_ip = request.client.host if request.client else ""
    loopback = peer_sync.is_loopback_host(client_ip)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    def _remember_paired_peer():
        """Persist the newly paired device's LAN endpoint so future launches auto-reconnect."""
        try:
            node_port = int(payload.get("port") or 0)
        except Exception:
            node_port = 0
        host = client_ip if (client_ip and not peer_sync.is_loopback_host(client_ip)) else str(payload.get("ip") or "").strip()
        if not host or peer_sync.is_loopback_host(host) or not (1 <= node_port <= 65535):
            return
        try:
            CONFIG.add_seed(host, node_port)
        except Exception:
            pass

    action = str(payload.get("action") or "")
    if action == "join":
        if not loopback:
            return JSONResponse(status_code=401, content={"detail": "只有本机可以更换加入的设备圈", "code": "UNAUTHORIZED"})
        ensure_sync_engine()
        invite = payload.get("invite") if isinstance(payload.get("invite"), dict) else None
        host = str(payload.get("host") or "")
        port = payload.get("port")
        code = str(payload.get("code") or "")
        ticket = str(payload.get("ticket") or "")
        try:
            res = await run_in_threadpool(
                SYNC_ENGINE.join_circle, invite=invite, host=host or None,
                port=int(port) if port else None, code=code or None, ticket=ticket or None,
            )
        except ValueError as e:
            msg = str(e)
            code_str = "INVALID_TICKET" if ("票据" in msg or "扫码" in msg) else "PAIR_INVALID"
            return JSONResponse(status_code=401 if code_str in peer_sync.HTTP_AUTH_CODES else 400,
                                content={"ok": False, "detail": msg, "code": code_str})
        gk = res["group_key"]
        resp = JSONResponse(status_code=200, content={"ok": True, "group_key": gk})
        resp.set_cookie("ld_gk", gk, path="/", httponly=True, samesite="lax")
        return resp

    if not PAIR_GUARD.is_allowed(client_ip, loopback):
        return JSONResponse(status_code=401, content={"detail": "尝试次数过多，请稍后再试", "code": "PAIR_INVALID"})

    ticket = str(payload.get("ticket") or "").strip()
    code = str(payload.get("code") or "").strip()
    if ticket:
        if CONFIG.verify_ticket(ticket):
            PAIR_GUARD.record_success(client_ip)
            _remember_paired_peer()
            resp = JSONResponse(status_code=200, content={"ok": True, "group_key": CONFIG.group_key})
            resp.set_cookie("ld_gk", CONFIG.group_key, path="/", httponly=True, samesite="lax")
            return resp
        PAIR_GUARD.record_fail(client_ip, loopback)
        return JSONResponse(status_code=401, content={"detail": "邀请票据无效或已过期", "code": "INVALID_TICKET"})

    if code:
        if CONFIG.verify_code(code):
            PAIR_GUARD.record_success(client_ip)
            _remember_paired_peer()
            resp = JSONResponse(status_code=200, content={"ok": True, "group_key": CONFIG.group_key})
            resp.set_cookie("ld_gk", CONFIG.group_key, path="/", httponly=True, samesite="lax")
            return resp
        PAIR_GUARD.record_fail(client_ip, loopback)
        return JSONResponse(status_code=401, content={"detail": "配对码错误", "code": "PAIR_INVALID"})

    return JSONResponse(status_code=401, content={"detail": "缺少配对票据或配对码", "code": "INVALID_TICKET"})


@app.post("/api/sync/push")
async def sync_push(request: Request, payload: dict = Body(...)):
    ensure_sync_engine()
    client_ip = request.client.host if request.client else ""
    try:
        return await run_in_threadpool(SYNC_ENGINE.handle_push, payload, client_ip)
    except ValueError:
        return JSONResponse(status_code=400, content={"detail": "消息格式或协议号错误", "code": "INVALID_MESSAGE"})


@app.post("/api/sync/pull")
async def sync_pull(request: Request, payload: dict = Body(...)):
    ensure_sync_engine()
    client_ip = request.client.host if request.client else ""
    try:
        return await run_in_threadpool(SYNC_ENGINE.handle_pull, payload, client_ip)
    except ValueError:
        return JSONResponse(status_code=400, content={"detail": "消息格式或协议号错误", "code": "INVALID_MESSAGE"})


@app.post("/api/node/rotate_key")
async def rotate_group_key_api():
    """本机或已配对节点更换设备圈群组密钥（旧密钥立即失效）。"""
    ensure_sync_engine()
    new_gk = SYNC_ENGINE.rotate_group_key()
    return {"ok": True, "group_key": new_gk}


@app.post("/api/sync/reconcile")
async def sync_reconcile_now():
    ensure_sync_engine()
    n = SYNC_ENGINE.reconcile_now()
    return {"ok": True, "targets": n}


@app.post("/api/file_fetch")
async def file_fetch_now(payload: dict = Body(...)):
    ensure_sync_engine()
    mgr = getattr(SYNC_ENGINE, "download_mgr", None)
    if mgr is None:
        return JSONResponse(status_code=400, content={"detail": "下载队列未就绪", "code": "INVALID_MESSAGE"})
    res = await run_in_threadpool(mgr.request_manual, str(payload.get("msg_id") or ""), str(payload.get("file_id") or ""))
    return res


@app.get("/api/file_states")
async def file_states_api():
    ensure_sync_engine()
    mgr = getattr(SYNC_ENGINE, "download_mgr", None)
    return mgr.get_states_map() if mgr is not None else {}


@app.middleware("http")
async def group_key_auth_middleware(request: Request, call_next):
    """非回环访问一律校验群组密钥（Header X-Group-Key / Cookie ld_gk / Bearer），本机回环豁免；不信 X-Forwarded-For。"""
    path = request.url.path
    method = request.method.upper()
    exempt = (
        (method == "POST" and path == "/api/pair")
        or (method == "GET" and path in ("/", "/index.html", "/apple-touch-icon.png",
                                          "/favicon-16.png", "/favicon-16@2x.png", "/favicon.ico",
                                          "/static/app.css", "/static/app.js"))
    )
    client_host = request.client.host if request.client else ""
    loopback = peer_sync.is_loopback_host(client_host)
    if loopback or exempt:
        return await call_next(request)

    ok = False
    xgk = request.headers.get("x-group-key")
    if xgk and CONFIG.matches_key(xgk):
        ok = True
    auth = request.headers.get("authorization") or ""
    if not ok and auth.startswith("Bearer ") and CONFIG.matches_key(auth[7:].strip()):
        ok = True
    if not ok:
        cookie_gk = request.cookies.get("ld_gk") or ""
        if cookie_gk and CONFIG.matches_key(cookie_gk):
            ok = True
    if ok:
        return await call_next(request)
    code = "PAIR_REQUIRED" if path == "/api/info" else "UNAUTHORIZED"
    return JSONResponse(status_code=401, content={"detail": "未授权：请先加入设备圈或携带有效群组密钥", "code": code})


def build_file_message(save_path: Path, original_name: str, total_size: int,
                       sender_id: str, device_name: str, client_id: str = "", sha256: str = ""):
    """文件字节已落盘后创建本机消息记录并登记本地文件映射（上传与剪贴板导入共用）。"""
    ext = Path(original_name).suffix.lower()
    is_image = ext in IMAGE_EXTS
    msg = {
        "id": uuid.uuid4().hex,
        "type": "image" if is_image else "file",
        "sender_id": sender_id,
        "client_id": (client_id or "")[:80],
        "device_name": device_name,
        "filename": original_name,
        "saved_name": save_path.name,
        "rel_path": rel_path_of(save_path),
        "size": total_size,
        "date": time.strftime("%Y-%m-%d"),
        "ts": int(time.time()),
        "timestamp": time.strftime("%H:%M"),
    }
    if sha256:
        msg["sha256"] = sha256
    if is_image:
        dw, dh = image_dimensions(save_path)
        if dw > 0 and dh > 0:
            msg["nw"], msg["nh"] = dw, dh
    msg["file_id"] = uuid.uuid4().hex
    msg = STORE.create_local_message(msg)
    STORE.put_file_record(msg["file_id"], str(save_path), total_size, "local_ready", sha256=sha256)
    return msg


def import_local_file(src: Path, sender_id: str, device_name: str, client_id: str = ""):
    """把磁盘上已有的文件复制进 ReceivedFiles 并生成消息（原子 .part → replace）。"""
    src = Path(src)
    original_name = safe_filename(src.name)
    stream, part_path, save_path = reserve_upload_path(original_name)
    total_size = 0
    hasher = hashlib.sha256()
    try:
        with stream, open(src, "rb") as rf:
            while True:
                chunk = rf.read(1024 * 1024)
                if not chunk:
                    break
                stream.write(chunk)
                total_size += len(chunk)
                hasher.update(chunk)
        os.replace(part_path, save_path)
    except Exception:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return build_file_message(save_path, original_name, total_size, sender_id, device_name, client_id, sha256=hasher.hexdigest())


@app.post("/api/import_local")
async def import_local_files(payload: dict = Body(...)):
    """本机聊天框粘贴文件：从剪贴板给出的绝对路径导入文件并生成消息。

    只处理真实存在的常规文件；路径不存在/是目录/超限时跳过，全部失败返回 400。
    """
    raw_paths = payload.get("paths") if isinstance(payload, dict) else None
    if not isinstance(raw_paths, list):
        return JSONResponse(status_code=400, content={"detail": "缺少文件路径列表", "code": "INVALID_MESSAGE"})
    sender_id = str(payload.get("sender_id") or "clipboard")[:80]
    device_name = str(payload.get("device_name") or "电脑")[:40]
    clean_paths = []
    seen = set()
    for p in raw_paths[:32]:
        s = str(p or "").strip()
        if not s or s in seen:
            continue
        seen.add(s)
        try:
            fp = Path(s)
            if not fp.is_absolute() or not fp.is_file():
                continue
            if fp.stat().st_size <= 0:
                continue
        except OSError:
            continue
        clean_paths.append(fp)
    if not clean_paths:
        return JSONResponse(status_code=400, content={"detail": "没有可导入的文件", "code": "INVALID_MESSAGE"})
    imported = []
    for fp in clean_paths:
        try:
            msg = await run_in_threadpool(import_local_file, fp, sender_id, device_name)
        except Exception as exc:
            log(f"本地导入失败 {fp}: {type(exc).__name__}: {exc}")
            continue
        imported.append(msg)
        await manager.broadcast(msg)
        notify_peers_msg(msg)
    if not imported:
        return JSONResponse(status_code=400, content={"detail": "文件导入失败", "code": "INVALID_MESSAGE"})
    return {"status": "ok", "count": len(imported), "messages": imported}


@app.post("/api/upload")
async def upload_file(
    file: UploadFile = File(...),
    sender_id: str = Form(...),
    device_name: str = Form("未知设备"),
    client_id: str = Form(""),
):
    original_name = safe_filename(file.filename or "未命名文件")
    ext = Path(original_name).suffix.lower()
    # 先写独立 .part，完整接收后才发布正式文件；中断绝不留下半截文件。
    total_size = 0
    hasher = hashlib.sha256()
    stream, part_path, save_path = reserve_upload_path(original_name)
    saved_name = save_path.name
    try:
        with stream:
            while chunk := await file.read(1024 * 1024):  # 每次读 1MB，防止大文件爆内存
                stream.write(chunk)
                total_size += len(chunk)
                hasher.update(chunk)
        os.replace(part_path, save_path)
    except Exception as exc:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        log(f"上传失败，已清理临时文件: {original_name}（{type(exc).__name__}: {exc}）")
        raise
    finally:
        await file.close()

    msg = build_file_message(save_path, original_name, total_size, sender_id, device_name, client_id, sha256=hasher.hexdigest())
    await manager.broadcast(msg)
    notify_peers_msg(msg)
    return {"status": "ok", "message": msg}


@app.put("/api/raw-upload")
async def raw_upload_file(request: Request):
    """P2P 裸二进制流式直传接口：跳过 multipart 边界扫描，256KB 分块直写 .part 并原子发布。"""
    raw_name_hdr = request.headers.get("x-filename", "")
    decoded_name = unquote(raw_name_hdr).strip() if raw_name_hdr else ""
    if not decoded_name or decoded_name in (".", "..") or "\x00" in decoded_name:
        return JSONResponse(status_code=400, content={"detail": "缺少或非法的文件名", "code": "INVALID_MESSAGE"})
    # 拒绝路径穿越片段（如 ../../evil.txt 或带路径分隔符的绝对路径）
    if ".." in decoded_name.replace("\\", "/").split("/"):
        return JSONResponse(status_code=400, content={"detail": "非法文件名（禁止路径穿越）", "code": "INVALID_MESSAGE"})
    original_name = safe_filename(decoded_name)
    if (not original_name or original_name in (".", "..")
            or "/" in original_name or "\\" in original_name
            or ".." in original_name or "\x00" in original_name):
        return JSONResponse(status_code=400, content={"detail": "非法文件名", "code": "INVALID_MESSAGE"})

    raw_sha = (request.headers.get("x-sha256") or "").strip().lower()
    want_sha = raw_sha if len(raw_sha) == 64 and all(c in "0123456789abcdef" for c in raw_sha) else ""
    if raw_sha and not want_sha:
        return JSONResponse(status_code=400, content={"detail": "X-Sha256 格式非法", "code": "INVALID_MESSAGE"})

    cl_hdr = (request.headers.get("content-length") or "").strip()
    expected_len = None
    if cl_hdr:
        try:
            expected_len = int(cl_hdr)
            if expected_len < 0:
                return JSONResponse(status_code=400, content={"detail": "Content-Length 非法", "code": "INVALID_MESSAGE"})
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Content-Length 非法", "code": "INVALID_MESSAGE"})

    sender_id = unquote(request.headers.get("x-sender-id") or "peer-raw").strip() or "peer-raw"
    device_name = unquote(request.headers.get("x-device-name") or "未知设备").strip() or "未知设备"
    client_id = unquote(request.headers.get("x-client-id") or "").strip()

    total_size = 0
    hasher = hashlib.sha256()
    buf = bytearray()
    BUF_LIMIT = 262144  # 256 KB
    stream, part_path, save_path = reserve_upload_path(original_name)
    try:
        with stream:
            async for chunk in request.stream():
                if not chunk:
                    continue
                hasher.update(chunk)
                total_size += len(chunk)
                buf.extend(chunk)
                if len(buf) >= BUF_LIMIT:
                    stream.write(buf)
                    buf.clear()
            if buf:
                stream.write(buf)
                buf.clear()
        if expected_len is not None and total_size != expected_len:
            part_path.unlink(missing_ok=True)
            return JSONResponse(
                status_code=400,
                content={"detail": f"接收字节数不完整: {total_size}/{expected_len}", "code": "INVALID_MESSAGE"},
            )
        actual_sha = hasher.hexdigest()
        if want_sha and actual_sha != want_sha:
            part_path.unlink(missing_ok=True)
            return JSONResponse(
                status_code=400,
                content={"detail": "SHA-256 校验失败", "code": "SHA256_MISMATCH"},
            )
        os.replace(part_path, save_path)
    except Exception as exc:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        log(f"裸二进制直传失败，已清理临时文件: {original_name}（{type(exc).__name__}: {exc}）")
        raise

    msg = build_file_message(save_path, original_name, total_size, sender_id, device_name, client_id, sha256=actual_sha)
    await manager.broadcast(msg)
    notify_peers_msg(msg)
    return {"status": "ok", "message": msg}


@app.post("/api/text")
async def send_text(
    sender_id: str = Form(...),
    device_name: str = Form("未知设备"),
    content: str = Form(...),
):
    """通过 HTTP 发送文字（供手机端"分享文字"等场景使用）"""
    content = content.strip()
    if not content:
        return {"status": "empty"}
    msg = STORE.create_local_message({
        "type": "text",
        "sender_id": sender_id,
        "device_name": device_name,
        "content": content,
    })
    await manager.broadcast(msg)
    notify_peers_msg(msg)
    return {"status": "ok", "message": msg}


def _iter_file_slice(path: Path, start: int, length: int):
    with open(path, "rb") as f:
        f.seek(start)
        remaining = length
        while remaining > 0:
            chunk = f.read(min(262144, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def _iter_file_with_log(path: Path, start: int, length: int, label: str, client_ip: str):
    t0 = time.monotonic()
    sent = 0
    try:
        for chunk in _iter_file_slice(path, start, length):
            sent += len(chunk)
            yield chunk
    finally:
        elapsed = max(0.0, time.monotonic() - t0)
        mb = sent / (1024 * 1024)
        speed = mb / elapsed if elapsed > 0 else 0.0
        status = "完成" if sent >= length else "中断"
        log(f"[下载] {status} {label} | {sent}B ({mb:.2f}MB) | {elapsed:.2f}s | {speed:.2f}MB/s | client={client_ip}")


def _parse_range_value(range_header: str, total: int):
    """返回 (start, end) 或 None（无Range）或 '416'（不合法/越界）。"""
    if not range_header or not range_header.startswith("bytes="):
        return None
    spec = range_header[6:].split(",")[0].strip()
    if "-" not in spec:
        return "416"
    a, _, b = spec.partition("-")
    try:
        if not a.strip():
            suffix = int(b.strip())
            if suffix <= 0 or total <= 0:
                return "416"
            start = max(0, total - suffix)
            end = total - 1
        else:
            start = int(a.strip())
            end = int(b.strip()) if b.strip() else total - 1
            if end >= total:
                end = total - 1
    except ValueError:
        return "416"
    if start < 0 or total <= 0 or start >= total or end < start:
        return "416"
    return start, end


@app.get("/files/{saved_name}")
async def download_file(saved_name: str, request: Request, name: str = None, inline: int = 0):
    file_path = resolve_saved(saved_name)
    if file_path is None and SYNC_ENGINE is not None and getattr(SYNC_ENGINE, "download_mgr", None) is not None:
        clean_sn = Path(saved_name).name
        file_path = await run_in_threadpool(SYNC_ENGINE.download_mgr.fetch_on_demand, clean_sn, 20.0)
    if file_path is None:
        return Response(content="文件不存在", status_code=404)

    download_name = name or saved_name
    media_type = "application/vnd.android.package-archive" if file_path.suffix.lower() == ".apk" else None
    encoded_name = quote(download_name)
    ascii_name = "".join(ch if ch.isascii() and ch not in '"\\' else "_" for ch in download_name)
    disp = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded_name}"

    range_header = request.headers.get("range")
    if range_header:
        total = file_path.stat().st_size
        pr = _parse_range_value(range_header, total)
        if pr == "416":
            return JSONResponse(
                status_code=416,
                content={"detail": "Range 超出文件大小", "code": "RANGE_NOT_SATISFIABLE"},
                headers={"Content-Range": f"bytes */{total}", "Accept-Ranges": "bytes"},
            )
        if pr is not None:
            start, end = pr
            length = end - start + 1
            h = {"Content-Range": f"bytes {start}-{end}/{total}", "Accept-Ranges": "bytes", "Content-Length": str(length)}
            if not inline:
                h["Content-Disposition"] = disp
            return StreamingResponse(_iter_file_slice(file_path, start, length), status_code=206, media_type=media_type, headers=h)

    client_ip = request.client.host if request.client else "unknown"
    total = file_path.stat().st_size
    h = {"Content-Length": str(total), "Accept-Ranges": "bytes"}
    if not inline:
        h["Content-Disposition"] = disp
    return StreamingResponse(_iter_file_with_log(file_path, 0, total, download_name, client_ip), media_type=media_type, headers=h)


# ================= 文件类型（只用于前端判断图片 / 视频） =================
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".ico", ".svg"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}


@app.delete("/api/clear")
async def clear_history():
    all_ids = [m["id"] for m in STORE.list_messages()]
    STORE.clear()
    await manager.broadcast({"type": "clear"})
    notify_peers_tombs(all_ids)
    return {"status": "ok"}


@app.delete("/api/message/{msg_id}")
async def delete_message(msg_id: str, with_file: int = 0):
    """删除单条消息：默认仅加墓碑保留本地文件；同步只传播墓碑绝不删远端文件。"""
    target = STORE.get_message(msg_id)
    if target is None:
        return {"status": "not_found"}
    STORE.delete_messages([msg_id])
    if with_file and target.get("saved_name"):
        f = resolve_saved(target["saved_name"])
        if f is not None:
            try:
                f.unlink()
            except Exception as e:
                log(f"删除文件失败: {e}")
    await manager.broadcast({"type": "delete", "id": msg_id})
    notify_peers_tombs([msg_id])
    return {"status": "ok"}


@app.post("/api/delete_batch")
async def delete_batch(payload: dict = Body(...)):
    """批量删除消息（仅删记录，保留本地文件）"""
    ids = sorted({str(x) for x in (payload.get("ids") or []) if x})
    if not ids:
        return {"status": "ok", "deleted": 0}
    deleted = STORE.delete_messages(ids)
    await manager.broadcast({"type": "delete_batch", "ids": ids})
    notify_peers_tombs(ids)
    return {"status": "ok", "deleted": deleted}


@app.post("/api/star/{msg_id}")
async def toggle_star(msg_id: str):
    """收藏 / 取消收藏（带 star_ts LWW 时间戳同步）"""
    cur = STORE.get_message(msg_id)
    if cur is None:
        return {"status": "not_found", "starred": False}
    starred = not bool(cur.get("starred"))
    found, star_ts = STORE.set_star(msg_id, starred)
    if not found:
        return {"status": "not_found", "starred": False}
    await manager.broadcast({"type": "star", "id": msg_id, "starred": starred, "star_ts": star_ts})
    notify_peers_stars([{"id": msg_id, "starred": starred, "star_ts": star_ts}])
    return {"status": "ok", "starred": starred, "star_ts": star_ts}


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    client_host = websocket.client.host if websocket.client else ""
    loopback = peer_sync.is_loopback_host(client_host)
    origin = websocket.headers.get("origin") or ""
    host_hdr = websocket.headers.get("host") or ""
    if origin and host_hdr:
        from urllib.parse import urlsplit
        onet = urlsplit(origin).netloc
        if onet and onet != host_hdr and not peer_sync.is_loopback_host(onet.split(":")[0]):
            await websocket.accept()
            await websocket.close(code=4403)
            return
    gk_ok = False
    xgk = websocket.headers.get("x-group-key") or ""
    if xgk and CONFIG.matches_key(xgk):
        gk_ok = True
    if not gk_ok:
        cgk = websocket.cookies.get("ld_gk") or ""
        if cgk and CONFIG.matches_key(cgk):
            gk_ok = True
    if not loopback and not gk_ok:
        await websocket.accept()
        await websocket.close(code=4401)
        return
    await manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_json()
            kind = data.get("type")
            if kind == "register":
                # 客户端连上后立刻注册自己，服务端据此维护在线设备表并全员广播
                manager.register(websocket, data)
                await manager.broadcast_devices()
            elif kind == "text" and str(data.get("content", "")).strip():
                msg = STORE.create_local_message({
                    "type": "text",
                    "sender_id": data.get("sender_id", ""),
                    "device_name": data.get("device_name", "未知设备"),
                    "content": str(data["content"]).strip(),
                })
                await manager.broadcast(msg)
                notify_peers_msg(msg)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        log(f"WebSocket 异常: {type(e).__name__}: {e}")
    finally:
        manager.disconnect(websocket)
        try:
            await manager.broadcast_devices()
        except Exception:
            pass


# ================= 前端页面（仿微信交互） =================
# 前端 HTML/CSS/JS 已抽取到 web/ 目录，由上方 index() 与 static_asset() 同源提供。



def _describe_port_occupier() -> str:
    """端口被占时区分占用者：是另一个 LinkDrop 返回约定短语，否则给通用提示。

    用空 ProxyHandler 绕开系统代理，保证探测的一定是本机端口。
    """
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{PORT}/api/info", timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        if isinstance(data, dict) and data.get("service") == "file-transfer-assistant":
            return "已有实例在运行"
    except Exception as e:
        log(f"探测端口占用者失败: {type(e).__name__}: {e}")
    return f"端口 {PORT} 被其他程序占用，请关闭占用该端口的程序后重试"


def _notify_running_instance() -> bool:
    """Second launch: ask the already-running window to come back from the tray."""
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{PORT}/api/show_window",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            if resp.status != 200:
                return False
            try:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            except Exception:
                return False
            return isinstance(data, dict) and bool(data.get("ok"))
    except Exception:
        return False


def run_server():
    """在后台线程中启动 Web 服务"""
    # 先检查是否已有实例在运行，避免两个实例同时占用端口。
    # TCP 探测的连接要在 HTTP 探测之前关掉：单线程式的占用者（以及测试桩）
    # 会被这条不发数据的连接卡住，导致后面的 /api/info 探测超时。
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.5):
            pass
    except OSError:
        pass  # 端口没人监听，继续绑定
    else:
        detail = _describe_port_occupier()
        if _notify_running_instance():
            detail += "（已唤起窗口）"
        SERVER_ERROR.append(detail)
        log(f"端口 {PORT} 已被占用：{detail}")
        SERVER_FAILED.set()
        return

    sock = None
    # 绑定失败时重试几次（应对端口短暂残留的情况）
    for attempt in range(1, 11):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("0.0.0.0", PORT))
            sock.listen(128)
            sock.setblocking(False)
            log(f"已绑定 0.0.0.0:{PORT}（第 {attempt} 次尝试）")
            break
        except OSError as e:
            log(f"绑定端口失败（第 {attempt} 次）: {e}")
            if sock is not None:
                sock.close()
                sock = None
            if attempt == 10:
                SERVER_ERROR.append(f"端口 {PORT} 绑定失败：{e}")
                SERVER_FAILED.set()
                return
            time.sleep(1.5)

    try:
        config = uvicorn.Config(app, host="0.0.0.0", port=PORT, log_level="warning")
        server = uvicorn.Server(config)
        server.run(sockets=[sock])
        log("uvicorn 已退出")
    except Exception as e:
        log(f"服务运行异常: {type(e).__name__}: {e}")
        SERVER_ERROR.append(str(e))
        SERVER_FAILED.set()


def wait_for_server(timeout: float = 20.0) -> bool:
    """等服务就绪信号；收到失败信号立刻返回，不让用户干等满超时。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if SERVER_READY.is_set():
            return True
        if SERVER_FAILED.is_set():
            return False
        time.sleep(0.05)
    return SERVER_READY.is_set()


def show_error(text: str):
    """无控制台模式下用系统弹窗提示错误"""
    log(f"弹出错误提示: {text}")
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, text, "LinkDrop", 0x10)
    except Exception:
        print(text)


# ================= 桌面端原生能力 =================
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002


class _DropFiles(ctypes.Structure):
    _fields_ = [
        ("pFiles", ctypes.c_uint32),
        ("pt", ctypes.c_long * 2),
        ("fNC", ctypes.c_int),
        ("fWide", ctypes.c_int),
    ]


def copy_files_to_clipboard(paths) -> bool:
    """把文件列表写入 Windows 剪贴板（CF_HDROP），之后可在微信输入框、桌面等处直接粘贴"""
    paths = [str(p) for p in paths if p]
    if not paths:
        return False

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

    header = ctypes.sizeof(_DropFiles)
    payload = b"".join(p.encode("utf-16-le") + b"\x00\x00" for p in paths) + b"\x00\x00"
    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, header + len(payload))
    if not hmem:
        return False
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        return False

    df = _DropFiles()
    df.pFiles = header
    df.fWide = 1
    ctypes.memmove(ptr, ctypes.byref(df), header)
    ctypes.memmove(ptr + header, payload, len(payload))
    kernel32.GlobalUnlock(hmem)

    opened = False
    for _ in range(10):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.1)
    if not opened:
        return False

    try:
        user32.EmptyClipboard()
        ok = user32.SetClipboardData(CF_HDROP, hmem)
    finally:
        user32.CloseClipboard()
    return bool(ok)


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


def copy_files_with_image_to_clipboard(paths) -> dict:
    """一个 DataObject 同时写入 CF_HDROP + 位图：粘到微信是图片，粘到资源管理器是文件。

    必须切到 pywebview 的 GUI 线程执行（Windows Forms Clipboard 有线程亲和性）。
    """
    form = _get_window_form()
    if form is None:
        return {"ok": False, "error": "窗口未就绪", "image": False}
    state = {"ok": False, "error": "", "image": False}

    def do_copy():
        image = None
        try:
            import clr

            clr.AddReference("System.Drawing")
            clr.AddReference("System.Windows.Forms")
            from System.Collections.Specialized import StringCollection
            from System.Drawing import Image
            import System.Windows.Forms as WinForms

            sc = StringCollection()
            for p in paths:
                sc.Add(p)
            data = WinForms.DataObject()
            data.SetFileDropList(sc)
            image_path = next((p for p in paths if Path(p).suffix.lower() in IMAGE_EXTS), None)
            if image_path:
                image = Image.FromFile(image_path)
                data.SetImage(image)
                state["image"] = True
            WinForms.Clipboard.SetDataObject(data, True)
            state["ok"] = True
        except Exception as exc:
            state["error"] = str(exc)
        finally:
            if image is not None:
                try:
                    image.Dispose()
                except Exception:
                    pass

    try:
        from System import Action

        form.Invoke(Action(do_copy))
    except Exception as exc:
        return {"ok": False, "error": str(exc), "image": False}
    return state


def read_clipboard_text() -> str:
    """读取 Windows 剪贴板里的文本（CF_UNICODETEXT），失败或无文本返回空字符串"""
    CF_UNICODETEXT = 13
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [ctypes.c_uint]

    opened = False
    for _ in range(10):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.1)
    if not opened:
        return ""
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def read_clipboard_files():
    """读取 Windows 剪贴板里的文件路径（CF_HDROP）；没有文件返回空列表"""
    CF_HDROP = 15
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
    shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
    shell32.DragQueryFileW.restype = ctypes.c_uint

    opened = False
    for _ in range(10):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.1)
    if not opened:
        return []
    try:
        if not user32.IsClipboardFormatAvailable(CF_HDROP):
            return []
        hdrop = user32.GetClipboardData(CF_HDROP)
        if not hdrop:
            return []
        count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
        paths = []
        for i in range(min(int(count), 64)):
            ln = shell32.DragQueryFileW(hdrop, i, None, 0)
            if ln <= 0:
                continue
            buf = ctypes.create_unicode_buffer(ln + 1)
            shell32.DragQueryFileW(hdrop, i, buf, ln + 1)
            if buf.value:
                paths.append(buf.value)
        return paths
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text: str) -> bool:
    """把文本写入 Windows 剪贴板（CF_UNICODETEXT），供复制免浏览器权限申请使用"""
    CF_UNICODETEXT = 13
    data = (text or "").encode("utf-16-le") + b"\x00\x00"
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not hmem:
        return False
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        return False
    ctypes.memmove(ptr, data, len(data))
    kernel32.GlobalUnlock(hmem)

    opened = False
    for _ in range(10):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.1)
    if not opened:
        return False
    try:
        user32.EmptyClipboard()
        ok = user32.SetClipboardData(CF_UNICODETEXT, hmem)
    finally:
        user32.CloseClipboard()
    return bool(ok)


# ================= 剪贴板图片（电脑端 Ctrl+V / 右键粘贴图片） =================
_CLIPBOARD_TMP = {}
_CLIPBOARD_TMP_LOCK = threading.Lock()


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def _encode_png_rgba(width: int, height: int, rgba: bytes) -> bytes:
    """把逐行 RGBA 像素编码成 PNG，纯 Python 实现，不依赖 Pillow"""
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # 每行 filter type 0
        raw.extend(rgba[y * stride:(y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6))
            + _png_chunk(b"IEND", b""))


def _dib_to_png(dib: bytes) -> bytes:
    """把 Windows 剪贴板 CF_DIB / CF_DIBV5 字节转成 PNG（支持 24/32 位 BI_RGB、BI_BITFIELDS）"""
    if len(dib) < 40:
        return b""
    hdr_size = struct.unpack_from("<I", dib, 0)[0]
    width, height = struct.unpack_from("<ii", dib, 4)
    bpp = struct.unpack_from("<H", dib, 14)[0]
    compression = struct.unpack_from("<I", dib, 16)[0]
    if width <= 0 or height == 0 or hdr_size < 40 or hdr_size > len(dib):
        return b""
    if bpp not in (24, 32) or compression not in (0, 3):
        return b""
    top_down = height < 0
    w = width
    h = abs(height)

    # 颜色掩码：BI_BITFIELDS 的掩码紧跟在 40 字节头之后（V4/V5 头在偏移 40 处）
    if compression == 3:
        if len(dib) < 52:
            return b""
        masks = struct.unpack_from("<III", dib, 40)
        palette_off = hdr_size + (12 if hdr_size == 40 else 0)
    else:
        masks = (0x00FF0000, 0x0000FF00, 0x000000FF)
        palette_off = hdr_size

    row_bytes = ((w * bpp + 31) // 32) * 4
    if palette_off + row_bytes * h > len(dib):
        return b""

    def mask_val(mask, px):
        if not mask:
            return 0
        shift = (mask & -mask).bit_length() - 1
        bits = bin(mask >> shift).count("1")
        v = (px & mask) >> shift
        if bits < 8:
            return v * 255 // ((1 << bits) - 1) if bits else 0
        if bits > 8:
            return (v >> (bits - 8)) & 0xFF
        return v & 0xFF

    rm, gm, bm = masks
    fast_rgb = (rm == 0x00FF0000 and gm == 0x0000FF00 and bm == 0x000000FF)
    out = bytearray(w * h * 4)
    for y in range(h):
        src_y = y if top_down else (h - 1 - y)
        row = dib[palette_off + src_y * row_bytes: palette_off + (src_y + 1) * row_bytes]
        dst = y * w * 4
        if bpp == 24:
            for x in range(w):
                b, g, r = row[x * 3], row[x * 3 + 1], row[x * 3 + 2]
                i = dst + x * 4
                out[i] = r
                out[i + 1] = g
                out[i + 2] = b
                out[i + 3] = 255
        elif fast_rgb:
            for x in range(w):
                px = row[x * 4] | (row[x * 4 + 1] << 8) | (row[x * 4 + 2] << 16)
                i = dst + x * 4
                out[i] = (px >> 16) & 0xFF
                out[i + 1] = (px >> 8) & 0xFF
                out[i + 2] = px & 0xFF
                out[i + 3] = 255
        else:
            for x in range(w):
                px = struct.unpack_from("<I", row, x * 4)[0]
                i = dst + x * 4
                out[i] = mask_val(rm, px)
                out[i + 1] = mask_val(gm, px)
                out[i + 2] = mask_val(bm, px)
                out[i + 3] = 255  # 剪贴板 32 位 DIB 的 alpha 常为 0，统一按不透明处理
    return _encode_png_rgba(w, h, bytes(out))


def read_clipboard_image_png():
    """读取 Windows 剪贴板里的图片，返回 (png_bytes, 建议文件名)；没有图片返回 (None, '')"""
    CF_DIB = 8
    CF_DIBV5 = 17
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
    user32.RegisterClipboardFormatW.restype = ctypes.c_uint
    user32.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
    cf_png = user32.RegisterClipboardFormatW("PNG")

    opened = False
    for _ in range(10):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.1)
    if not opened:
        return None, ""

    def read_format(cf):
        h = user32.GetClipboardData(cf)
        if not h:
            return b""
        size = kernel32.GlobalSize(h)
        ptr = kernel32.GlobalLock(h)
        if not ptr or not size:
            if ptr:
                kernel32.GlobalUnlock(h)
            return b""
        try:
            return ctypes.string_at(ptr, size)
        finally:
            kernel32.GlobalUnlock(h)

    try:
        stamp = time.strftime("%Y%m%d_%H%M%S")
        # ① 浏览器 / 截图工具常放的 PNG 注册格式，直接可用
        if cf_png and user32.IsClipboardFormatAvailable(cf_png):
            raw = read_format(cf_png)
            if raw[:8] == b"\x89PNG\r\n\x1a\n":
                return raw, f"剪贴板图片_{stamp}.png"
        # ② CF_DIBV5 / CF_DIB：转成 PNG
        for cf in (CF_DIBV5, CF_DIB):
            if user32.IsClipboardFormatAvailable(cf):
                raw = read_format(cf)
                if raw:
                    png = _dib_to_png(raw)
                    if png:
                        return png, f"剪贴板图片_{stamp}.png"
        return None, ""
    finally:
        user32.CloseClipboard()


def _get_window_form():
    """取 pywebview 主窗口的 WinForms 表单（它跑在 GUI 线程上，且拥有鼠标捕获）"""
    try:
        import webview

        wins = getattr(webview, "windows", None) or []
        if not wins:
            return None
        return getattr(wins[0], "native", None)
    except Exception as e:
        log(f"获取窗口对象失败: {e}")
        return None


def start_native_drag(paths) -> dict:
    """发起原生 OLE 文件拖拽，让文件能直接拖进微信输入框、资源管理器等外部程序。

    关键点：DoDragDrop 必须在"拥有鼠标捕获的那个线程"上调用。之前的实现放在一个
    独立的隐藏窗口线程里跑，拿不到鼠标消息，拖拽循环会立刻返回，所以文件出不去。
    这里改为用 form.Invoke 切到 pywebview 窗口所在的 GUI 线程上执行。
    """
    paths = [str(p) for p in paths if p]
    if not paths:
        return {"ok": False, "error": "文件不存在"}

    form = _get_window_form()
    if form is None:
        return {"ok": False, "error": "窗口未就绪"}

    # 当前是 pywebview 的 JS 桥工作线程，碰 .NET 之前先进入 STA
    try:
        ctypes.windll.ole32.CoInitialize(None)
    except Exception:
        pass

    try:
        import clr

        clr.AddReference("System.Windows.Forms")
        from System import Action
        from System.Collections.Specialized import StringCollection
        from System.Windows.Forms import DataObject, DragDropEffects
    except Exception as e:
        log(f"加载拖拽组件失败: {e}")
        return {"ok": False, "error": str(e)}

    state = {"ok": False, "error": None}

    def do_drag():
        try:
            sc = StringCollection()
            for p in paths:
                sc.Add(p)
            data = DataObject()
            data.SetFileDropList(sc)
            form.DoDragDrop(data, DragDropEffects.Copy)
            state["ok"] = True
        except Exception as e:
            state["error"] = str(e)

    started = time.time()
    try:
        form.Invoke(Action(do_drag))
    except Exception as e:
        log(f"发起拖拽失败: {e}")
        return {"ok": False, "error": str(e)}

    elapsed = time.time() - started
    if state["error"]:
        log(f"拖拽异常: {state['error']}")
    else:
        log(f"拖拽结束: {len(paths)} 个文件，耗时 {elapsed:.2f}s")
    return {"ok": state["ok"], "count": len(paths), "error": state["error"]}


class DesktopApi:
    """供窗口内网页调用的本地能力"""

    def _resolve(self, saved_names):
        paths = []
        for name in saved_names or []:
            p = resolve_saved(name)
            if p is not None:
                paths.append(str(p))
        return paths

    def open_folder(self, saved_name: str) -> bool:
        """在资源管理器中定位并选中该文件"""
        try:
            paths = self._resolve([saved_name])
            if not paths:
                return False
            subprocess.Popen(["explorer", "/select,", paths[0]])
            return True
        except Exception as e:
            log(f"打开文件夹失败: {e}")
            return False

    def copy_files(self, saved_names):
        """把文件放进系统剪贴板；若含图片，同时写入位图，菜单只保留一个「复制」。"""
        try:
            paths = self._resolve(saved_names)
            if not paths:
                return {"ok": False, "error": "文件不存在"}
            has_img = any(Path(p).suffix.lower() in IMAGE_EXTS for p in paths)
            image_set = False
            ok = False
            if has_img:
                try:
                    res = copy_files_with_image_to_clipboard(paths)
                    ok = bool(res.get("ok"))
                    image_set = bool(res.get("image"))
                except Exception as exc:
                    log(f"合并复制图片+文件失败，回退纯文件: {exc}")
            if not ok:
                ok = copy_files_to_clipboard(paths)
            log(f"复制到剪贴板: {len(paths)} 个（含位图={image_set}），结果={ok}")
            return {"ok": ok, "count": len(paths), "image": image_set}
        except Exception as e:
            log(f"复制文件失败: {e}")
            return {"ok": False, "error": str(e)}

    def read_clipboard_files(self):
        """读取系统剪贴板里的文件路径，供自己的聊天框 Ctrl+V 导入发送"""
        try:
            return {"ok": True, "paths": read_clipboard_files()}
        except Exception as e:
            log(f"读取剪贴板文件失败: {e}")
            return {"ok": False, "paths": [], "error": str(e)}

    def read_clipboard_text(self):
        """读取系统剪贴板文本，供输入框右键「粘贴」直接插入（不再要求 Ctrl+V）"""
        try:
            return {"ok": True, "text": read_clipboard_text()}
        except Exception as e:
            log(f"读取剪贴板失败: {e}")
            return {"ok": False, "text": "", "error": str(e)}

    def read_clipboard_image(self):
        """读取系统剪贴板里的图片（截图/复制的图片），写成临时 PNG 供页面一次性取走发送"""
        try:
            png, name = read_clipboard_image_png()
            if not png:
                return {"ok": False}
            token = uuid.uuid4().hex
            path = os.path.join(tempfile.gettempdir(), f"linkdrop_clip_{token}.png")
            with open(path, "wb") as f:
                f.write(png)
            with _CLIPBOARD_TMP_LOCK:
                # 顺手清理更早遗留的临时文件，最多保留最近 6 个
                for old_token in list(_CLIPBOARD_TMP.keys())[:-5]:
                    old_path = _CLIPBOARD_TMP.pop(old_token, None)
                    if old_path:
                        try:
                            os.remove(old_path)
                        except OSError:
                            pass
                _CLIPBOARD_TMP[token] = path
            log(f"读取剪贴板图片: {name}，{len(png)} 字节")
            return {"ok": True, "url": f"/api/clipboard_image/{token}", "name": name, "size": len(png)}
        except Exception as e:
            log(f"读取剪贴板图片失败: {e}")
            return {"ok": False, "error": str(e)}

    def copy_image(self, saved_name: str):
        """把图片内容（位图）放进 Windows 剪贴板，可直接粘进微信 / Word / 画图"""
        try:
            paths = self._resolve([saved_name])
            if not paths:
                return {"ok": False, "error": "文件不存在"}
            path = paths[0]
            form = _get_window_form()
            if form is None:
                return {"ok": False, "error": "窗口未就绪"}
            state = {"ok": False, "error": ""}

            def do_copy():
                try:
                    import clr

                    clr.AddReference("System.Drawing")
                    clr.AddReference("System.Windows.Forms")
                    from System.Drawing import Image
                    import System.Windows.Forms as WinForms

                    img = Image.FromFile(path)
                    try:
                        WinForms.Clipboard.SetImage(img)
                    finally:
                        img.Dispose()
                    state["ok"] = True
                except Exception as exc:
                    state["error"] = str(exc)

            try:
                from System import Action

                form.Invoke(Action(do_copy))
            except Exception as exc:
                log(f"复制图片失败: {exc}")
                return {"ok": False, "error": str(exc)}
            if state["error"]:
                log(f"复制图片失败: {state['error']}")
            else:
                log(f"复制图片到剪贴板: {path}")
            return {"ok": state["ok"], "error": state["error"]}
        except Exception as e:
            log(f"复制图片失败: {e}")
            return {"ok": False, "error": str(e)}

    def set_fullscreen(self, on):
        """电脑端看图时切全屏窗口，退出看图恢复原来的窗口状态"""
        try:
            import webview

            wins = getattr(webview, "windows", None) or []
            if not wins:
                return {"ok": False}
            want = bool(on)
            cur = bool(getattr(self, "_fullscreen", False))
            if want != cur:
                wins[0].toggle_fullscreen()
                self._fullscreen = want
            return {"ok": True, "fullscreen": self._fullscreen}
        except Exception as e:
            log(f"切换全屏失败: {e}")
            return {"ok": False, "error": str(e)}

    def copy_text(self, text):
        """把文本写入系统剪贴板（免浏览器权限申请）"""
        try:
            return {"ok": set_clipboard_text(str(text or ""))}
        except Exception as e:
            log(f"写剪贴板失败: {e}")
            return {"ok": False, "error": str(e)}

    def start_drag(self, saved_names):
        """发起原生拖拽，把文件直接拖进外部程序"""
        try:
            paths = self._resolve(saved_names)
            if not paths:
                return {"ok": False, "error": "文件不存在"}
            return start_native_drag(paths)
        except Exception as e:
            log(f"发起拖拽失败: {e}")
            return {"ok": False, "error": str(e)}

    def open_file(self, saved_name: str) -> bool:
        """用系统默认程序打开文件（相当于双击）"""
        try:
            paths = self._resolve([saved_name])
            if not paths:
                return False
            os.startfile(paths[0])
            return True
        except Exception as e:
            log(f"打开文件失败: {e}")
            return False


def _install_tray(window):
    """Windows 托盘常驻：关闭窗口只隐藏，后台节点继续收发；托盘双击恢复，右键可真正退出。"""
    try:
        import clr

        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        from System.Drawing import Icon, SystemIcons
        from System.Windows.Forms import (
            ContextMenuStrip, NotifyIcon, SystemInformation, ToolStripMenuItem, ToolStripSeparator, ToolTipIcon,
        )

        def restore(sender=None, args=None):
            try:
                window.show()
            except Exception:
                try:
                    native = getattr(window, "native", None)
                    if native is not None:
                        native.Show()
                        native.Activate()
                except Exception:
                    pass

        tray = NotifyIcon()
        tray.Text = "LinkDrop 文件传输助手"
        icon = None
        try:
            # 必须按系统小图标尺寸点帧：实测 .NET 的 Icon(path) 不带尺寸时会返回 32×32，
            # 交给 Windows 缩到 16 就又糊回老样子（v1.7.4 视觉审稿的 16px 像素对齐版会白做）。
            # Icon(path, w, h) 实测能精确取到 16/24/32/48 帧；100% DPI 托盘是 16px，
            # 150%/200% 是 24/32px，ICO 里这几帧都备着（16 简化版、24+ 定稿）。
            for cand in _app_icon_candidates():
                if not cand.is_file():
                    continue
                try:
                    side = int(SystemInformation.SmallIconSize.Width) or 16
                except Exception:
                    side = 16
                try:
                    icon = Icon(str(cand), side, side)
                except Exception:
                    icon = Icon(str(cand))
                if icon is not None:
                    break
            if icon is None and getattr(sys, "frozen", False):
                icon = Icon.ExtractAssociatedIcon(sys.executable)
        except Exception:
            icon = None
        tray.Icon = icon if icon is not None else SystemIcons.Application

        menu = ContextMenuStrip()
        open_item = ToolStripMenuItem("打开 LinkDrop")
        quit_item = ToolStripMenuItem("退出")
        open_item.Click += restore

        def quit_app(sender=None, args=None):
            try:
                window._ld_quitting = True
            except Exception:
                pass
            try:
                tray.Visible = False
                tray.Dispose()
            except Exception:
                pass
            try:
                menu.Dispose()
            except Exception:
                pass
            try:
                window.destroy()
            except Exception:
                try:
                    getattr(window, "native", None).Close()
                except Exception:
                    pass

        quit_item.Click += quit_app
        menu.Items.Add(open_item)
        menu.Items.Add(ToolStripSeparator())
        menu.Items.Add(quit_item)
        tray.ContextMenuStrip = menu
        tray.DoubleClick += restore
        tray.Visible = True

        # Keep managed objects alive for the whole GUI lifetime.
        window._ld_tray = tray
        window._ld_tray_menu = menu
        window._ld_tray_icon = icon

        def on_closing():
            if getattr(window, "_ld_quitting", False):
                return True
            try:
                window.hide()
                tray.ShowBalloonTip(1500, "LinkDrop", "已最小化到托盘，后台继续同步", ToolTipIcon.Info)
            except Exception:
                try:
                    window.hide()
                except Exception:
                    pass
            return False

        window.events.closing += on_closing

        def show_from_second_launch():
            restore()

        global SHOW_WINDOW_HOOK
        SHOW_WINDOW_HOOK = show_from_second_launch
        log("系统托盘已启用：关闭窗口后仍在后台同步")
    except Exception as e:
        log(f"系统托盘不可用（{type(e).__name__}: {e}），关闭窗口将退出")


def open_window():
    """打开独立应用窗口：优先原生窗口，其次浏览器应用模式，最后普通浏览器"""
    url = f"http://127.0.0.1:{PORT}"
    try:
        import webview

        log("使用原生窗口（pywebview）")
        # 允许下载：右键"另存为"时弹出系统保存对话框
        webview.settings["ALLOW_DOWNLOADS"] = True
        window = webview.create_window(
            "LinkDrop",
            url,
            width=460,
            height=740,
            min_size=(420, 560),
            js_api=DesktopApi(),
        )
        window._ld_quitting = False
        webview.start(_install_tray, window)
        global SHOW_WINDOW_HOOK
        SHOW_WINDOW_HOOK = None
        log("窗口已关闭，程序退出")
        return
    except Exception as e:
        log(f"原生窗口不可用（{type(e).__name__}: {e}），改用浏览器应用模式")

    # 回退方案：用 Edge / Chrome 的应用窗口模式（无地址栏、无标签页）
    for exe in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ):
        if os.path.exists(exe):
            log(f"使用浏览器应用模式: {exe}")
            subprocess.Popen([exe, f"--app={url}", "--window-size=460,740"])
            keep_alive()
            return

    log("使用系统默认浏览器")
    webbrowser.open(url)
    keep_alive()


def keep_alive():
    """回退模式下保持进程存活，否则后台服务线程会随主线程结束而退出"""
    log("进入保活状态，关闭窗口请在任务管理器结束进程，或直接关闭本程序")
    while True:
        time.sleep(3600)


def warn_if_firewall_incomplete():
    """轻量检查 Windows 防火墙入站规则：仅提示不阻塞、不需管理员权限、异常静默。"""
    if os.name != "nt":
        return
    try:
        try:
            out = subprocess.run(
                ["netsh", "advfirewall", "firewall", "show", "rule", "name=all", "dir=in"],
                capture_output=True, timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout or b""
        except Exception:
            return
        text = out.decode("gbk", "replace") if isinstance(out, (bytes, bytearray)) else str(out)
        exe_name = Path(sys.executable).name.lower()
        for block in re.split(r"\r?\n\s*-{5,}\s*\r?\n", text):
            low = block.lower()
            if "linkdrop" not in low and exe_name not in low:
                continue
            enabled = re.search(r"(已启用|enabled)\s*[:：]\s*(是|yes)", block, re.I)
            allow = re.search(r"(操作|action)\s*[:：]\s*(允许|allow)", block, re.I)
            prof_match = re.search(r"(配置文件|profiles?)\s*[:：]\s*([^\r\n]+)", block, re.I)
            prof_val = prof_match.group(2) if prof_match else ""
            covers_all = re.search(r"(任何|所有|any)", prof_val, re.I)
            private = re.search(r"(专用|私人|private)", prof_val, re.I)
            public = re.search(r"(公用|public)", prof_val, re.I)
            if enabled and allow and (covers_all or (private and public)):
                return
        msg = "提示：未检测到同时放行专用/公用网络的 Windows 防火墙入站规则；手机连不上时请在防火墙弹窗点允许，或用管理员身份放行 LinkDrop。"
        log(msg)
        print(msg)
    except Exception:
        pass


if __name__ == "__main__":
    log("=" * 30)
    log(f"程序启动，frozen={getattr(sys, 'frozen', False)}，数据目录={BASE_DIR}")

    lan_ip = get_lan_ip()
    print("=" * 45)
    print("LinkDrop已启动！")
    print(f"本机访问: http://127.0.0.1:{PORT}")
    print(f"局域网访问: http://{lan_ip}:{PORT}（手机/电脑同 Wi-Fi 打开）")
    print(f"数据目录: {BASE_DIR}")
    print("=" * 45)

    threading.Thread(target=warn_if_firewall_incomplete, daemon=True).start()
    threading.Thread(target=run_server, daemon=True).start()
    if os.environ.get("LINKDROP_DISABLE_DISCOVERY") != "1":
        threading.Thread(target=discovery_beacon, daemon=True).start()

    if not wait_for_server():
        detail = SERVER_ERROR[0] if SERVER_ERROR else "未知原因"
        if detail == "已有实例在运行":
            show_error(
                "LinkDrop已经在运行了。\n\n"
                "请直接使用已经打开的那个窗口；如果没看到窗口，请在任务栏或任务管理器里查找。"
            )
        elif detail.startswith("已有实例在运行") and "已唤起" in detail:
            log("已唤起正在运行的 LinkDrop 窗口，本实例退出")
        else:
            show_error(
                f"服务启动失败，端口 {PORT} 无法监听。\n"
                f"原因：{detail}\n\n"
                f"详细日志：{LOG_FILE}"
            )
        sys.exit(1)

    if os.environ.get("LINKDROP_SERVER_ONLY") == "1":
        # 无窗口纯服务节点模式（供多节点仿真、自动化测试与后台常驻使用）
        keep_alive()
    else:
        open_window()
