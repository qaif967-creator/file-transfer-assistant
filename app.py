import ctypes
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
import uuid
import webbrowser
import zlib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List
from urllib.parse import quote

import uvicorn
from fastapi import Body, FastAPI, File, Form, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, Response

# ================= 配置区域 =================
APP_VERSION = "1.6.7"
PORT = 8000
DISCOVERY_PORT = 53317  # 手机 App 自动发现电脑端用的 UDP 广播端口


def get_app_dir() -> Path:
    """获取数据文件存放目录：打包后为 exe 同级目录，源码运行时为脚本所在目录"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


BASE_DIR = get_app_dir()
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
    """服务就绪信号：不用轮询连接端口来判断启动，避免产生大量 TIME_WAIT 连接"""
    SERVER_READY.set()
    log("服务已就绪")
    yield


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


_history_lock = threading.Lock()


def _load_history_file(path: Path):
    """读单个历史文件并校验；不存在或损坏返回 None，原因写日志。"""
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        log(f"历史文件读取失败 ({path.name}): {type(e).__name__}: {e}")
        return None
    try:
        messages = json.loads(text)
        if not isinstance(messages, list):
            raise ValueError("顶层不是数组")
        return messages
    except Exception as e:
        log(f"历史文件解析失败 ({path.name}): {type(e).__name__}: {e}")
        return None


def load_history() -> List[dict]:
    """读取历史：主文件读不了时自动回退 .bak 备份。

    绝不把"读不了"当成空历史返回——调用方拿到空列表会写回，一次文件占用
    （杀毒/同步盘/编辑器）就能把全部消息清掉，此前实测复现过。主文件和
    备份都读不了时抛异常，让接口返回错误，等占用解除后自动恢复。
    """
    messages = _load_history_file(HISTORY_FILE)
    if messages is not None:
        return messages
    bak = HISTORY_FILE.with_name(HISTORY_FILE.name + ".bak")
    messages = _load_history_file(bak)
    if messages is not None:
        if HISTORY_FILE.exists():
            log("主历史文件读取失败，本次改从 history.json.bak 备份读取")
        return messages
    if HISTORY_FILE.exists() or bak.exists():
        raise RuntimeError("history.json 与备份均无法读取，拒绝继续写历史以免覆盖数据")
    return []


def save_history(messages: List[dict]):
    """临时文件 + 原子替换，避免进程中断留下半截 JSON。调用方须持锁。

    替换前先把主文件留成 .bak，但仅当它当前能正常解析——坏文件不许毁掉好备份。
    任何一步失败都抛异常，让接口层把错误返回给设备，而不是悄悄丢掉这条消息。
    """
    tmp = HISTORY_FILE.with_name(HISTORY_FILE.name + ".tmp")
    bak = HISTORY_FILE.with_name(HISTORY_FILE.name + ".bak")
    try:
        tmp.write_text(
            json.dumps(messages, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        try:
            if HISTORY_FILE.exists():
                text = HISTORY_FILE.read_text(encoding="utf-8")
                json.loads(text)  # 校验是完整 JSON 才配当备份
                bak.write_text(text, encoding="utf-8")
        except OSError as e:
            log(f"历史备份写入失败（继续本次保存）: {type(e).__name__}: {e}")
        except Exception:
            pass  # 主文件本身损坏：保留现有备份不动
        os.replace(tmp, HISTORY_FILE)
    finally:
        if tmp.exists():
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def append_message(msg: dict):
    """追加消息，并分配一个全局递增的 seq，供多设备增量补拉离线消息"""
    with _history_lock:
        messages = load_history()
        seq = max((int(m.get("seq") or 0) for m in messages), default=0) + 1
        msg["seq"] = seq
        messages.append(msg)
        save_history(messages)
    return msg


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
        """同一台设备可能开多个连接，按 device_id 去重；还没发注册包的连接不算"""
        seen = {}
        for info in self.devices.values():
            key = info["device_id"]
            if not key:
                continue
            seen[key] = info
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


@app.get("/", response_class=HTMLResponse)
async def index():
    return HTML_CONTENT


@app.get("/apple-touch-icon.png")
async def apple_touch_icon():
    global _APPLE_ICON_CACHE
    if _APPLE_ICON_CACHE is None:
        _APPLE_ICON_CACHE = _build_apple_icon_png(180)
    return Response(
        content=_APPLE_ICON_CACHE,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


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
    }


@app.get("/api/background")
async def get_background():
    """全设备共享的聊天背景；没有设置过返回 404（X-BG-Version 用于客户端判断是否真的变了）"""
    if not BG_FILE.exists():
        return Response(status_code=404)
    try:
        ver = str(BG_FILE.stat().st_mtime_ns)
    except OSError:
        ver = ""
    return FileResponse(BG_FILE, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store", "X-BG-Version": ver})


@app.post("/api/background")
async def set_background(file: UploadFile = File(...), sender_id: str = Form("")):
    """手机/电脑任一端更换聊天背景：保存并广播给所有在线设备同步"""
    data = await file.read()
    await file.close()
    if not data or len(data) > 20 * 1024 * 1024:
        return Response(content="invalid image", status_code=400)
    tmp = BG_FILE.with_suffix(".tmp")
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
    try:
        ver = str(BG_FILE.stat().st_mtime_ns)
    except OSError:
        ver = ""
    await manager.broadcast({
        "type": "background",
        "action": "set",
        "sender_id": sender_id,
        "v": ver or int(time.time() * 1000),
    })
    return {"status": "ok", "size": len(data), "v": ver or int(time.time() * 1000)}


@app.delete("/api/background")
async def clear_background(sender_id: str = ""):
    """恢复默认背景：删除共享背景并广播给所有在线设备"""
    try:
        BG_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    await manager.broadcast({"type": "background", "action": "clear", "sender_id": sender_id, "v": ""})
    return {"status": "ok", "v": ""}


@app.get("/api/qrcode")
async def get_qrcode():
    url = f"http://{get_lan_ip(force_refresh=True)}:{PORT}"
    try:
        import qrcode
        import qrcode.image.svg

        img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage)
        buf = io.BytesIO()
        img.save(buf)
        return Response(content=buf.getvalue(), media_type="image/svg+xml")
    except ImportError:
        return Response(content="", status_code=404)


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
    stream, part_path, save_path = reserve_upload_path(original_name)
    saved_name = save_path.name
    try:
        with stream:
            while chunk := await file.read(1024 * 1024):  # 每次读 1MB，防止大文件爆内存
                stream.write(chunk)
                total_size += len(chunk)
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

    is_image = ext in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
    msg = {
        "id": uuid.uuid4().hex,
        "type": "image" if is_image else "file",
        "sender_id": sender_id,
        "client_id": client_id[:80],
        "device_name": device_name,
        "filename": original_name,
        "saved_name": saved_name,
        "rel_path": rel_path_of(save_path),
        "size": total_size,
        "date": time.strftime("%Y-%m-%d"),
        "ts": int(time.time()),
        "timestamp": time.strftime("%H:%M"),
    }
    if is_image:
        dw, dh = image_dimensions(save_path)
        if dw > 0 and dh > 0:
            msg["nw"], msg["nh"] = dw, dh
    append_message(msg)
    await manager.broadcast(msg)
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
    msg = {
        "id": uuid.uuid4().hex,
        "type": "text",
        "sender_id": sender_id,
        "device_name": device_name,
        "content": content,
        "date": time.strftime("%Y-%m-%d"),
        "ts": int(time.time()),
        "timestamp": time.strftime("%H:%M"),
    }
    append_message(msg)
    await manager.broadcast(msg)
    return {"status": "ok", "message": msg}


@app.get("/files/{saved_name}")
async def download_file(saved_name: str, name: str = None, inline: int = 0):
    file_path = resolve_saved(saved_name)
    if file_path is None:
        return Response(content="文件不存在", status_code=404)

    download_name = name or saved_name
    # mimetypes 不认识 .apk，不显式指定会让手机下载到 text/plain/octet-stream，
    # 点开就找不到安装程序
    media_type = "application/vnd.android.package-archive" if file_path.suffix.lower() == ".apk" else None
    if inline:
        return FileResponse(file_path, media_type=media_type)

    # 兼容中文文件名下载：同时给 ASCII filename 供老安卓下载管理器识别
    encoded_name = quote(download_name)
    ascii_name = "".join(ch if ch.isascii() and ch not in '"\\' else "_" for ch in download_name)
    headers = {
        "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded_name}"
    }
    return FileResponse(file_path, media_type=media_type, headers=headers)


# ================= 文件类型（只用于前端判断图片 / 视频） =================
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".ico", ".svg"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}


@app.delete("/api/clear")
async def clear_history():
    with _history_lock:
        save_history([])
    await manager.broadcast({"type": "clear"})
    return {"status": "ok"}


@app.delete("/api/message/{msg_id}")
async def delete_message(msg_id: str, with_file: int = 0):
    """删除单条消息；with_file=1 时同时删除本地文件"""
    with _history_lock:
        messages = load_history()
        target = next((m for m in messages if m.get("id") == msg_id), None)
        if target is None:
            return {"status": "not_found"}
        save_history([m for m in messages if m.get("id") != msg_id])
    if with_file and target.get("saved_name"):
        f = resolve_saved(target["saved_name"])
        if f is not None:
            try:
                f.unlink()
            except Exception as e:
                log(f"删除文件失败: {e}")
    await manager.broadcast({"type": "delete", "id": msg_id})
    return {"status": "ok"}


@app.post("/api/delete_batch")
async def delete_batch(payload: dict = Body(...)):
    """批量删除消息（仅删记录，保留本地文件）"""
    ids = set(payload.get("ids") or [])
    if not ids:
        return {"status": "ok", "deleted": 0}
    with _history_lock:
        messages = load_history()
        kept = [m for m in messages if m.get("id") not in ids]
        save_history(kept)
    await manager.broadcast({"type": "delete_batch", "ids": list(ids)})
    return {"status": "ok", "deleted": len(messages) - len(kept)}


@app.post("/api/star/{msg_id}")
async def toggle_star(msg_id: str):
    """收藏 / 取消收藏"""
    with _history_lock:
        messages = load_history()
        starred = False
        for m in messages:
            if m.get("id") == msg_id:
                starred = not bool(m.get("starred"))
                if starred:
                    m["starred"] = True
                else:
                    m.pop("starred", None)
                break
        save_history(messages)
    await manager.broadcast({"type": "star", "id": msg_id, "starred": starred})
    return {"status": "ok", "starred": starred}


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_json()
            kind = data.get("type")
            if kind == "register":
                # 客户端连上后立刻注册自己，服务端据此维护在线设备表并全员广播
                manager.register(websocket, data)
                await manager.broadcast_devices()
            elif kind == "text" and data.get("content", "").strip():
                msg = {
                    "id": uuid.uuid4().hex,
                    "type": "text",
                    "sender_id": data.get("sender_id", ""),
                    "device_name": data.get("device_name", "未知设备"),
                    "content": data["content"],
                    "date": time.strftime("%Y-%m-%d"),
                    "ts": int(time.time()),
                    "timestamp": time.strftime("%H:%M"),
                }
                append_message(msg)
                await manager.broadcast(msg)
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
HTML_CONTENT = r"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<meta name="theme-color" content="#F5F5F5">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="LinkDrop">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<title>LinkDrop</title>
<style>
  :root {
    --bg: #F2F3F5;
    --bar: #F5F5F5;
    --line: rgba(0, 0, 0, 0.06);
    --green: #07C160;
    --self: #95EC69;
    --other: #FFFFFF;
    --text: #191919;
    --sub: #62676D;
    --link: #36558B;
    --danger: #FA5151;
    --favorite: #B96A00;
    --glass-bg: rgba(255, 255, 255, 0.78);
    --glass-border: rgba(255, 255, 255, 0.76);
    --glass-shadow: 0 6px 24px rgba(0, 0, 0, 0.07);
    --shadow: 0 1px 3px rgba(0, 0, 0, 0.06);
    /* 安全区不在这里给默认值：Android WebView 由原生层注入已经除以 density 的 CSS 逻辑像素，
       普通手机浏览器则回退到 env(safe-area-inset-*)。 */
  }
  * { box-sizing: border-box; margin: 0; padding: 0; -webkit-tap-highlight-color: transparent; }
  button:focus-visible, a:focus-visible, [tabindex]:focus-visible {
    outline: 2px solid rgba(0, 0, 0, 0.18);
    outline-offset: 2px;
  }
  button:disabled { cursor: default; opacity: .38; transform: none !important; }
  html, body { height: 100%; }
  /* 锁死文档滚动：离屏的滑入页（搜索 / 收藏）绝不能把布局视口撑大，
     否则手机 WebView 的 innerWidth / innerHeight 会被撑成整页宽高，看图、手势、滚动全部错位 */
  html { overflow: hidden; overscroll-behavior: none; }
  body {
    font-family: system-ui, -apple-system, "Segoe UI", Roboto, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    background: #E4E6EA;
    color: var(--text);
    overflow: hidden;
    display: flex;
    justify-content: center;
    -webkit-font-smoothing: antialiased;
  }
  /* 电脑端宽屏：聊天主容器居中限宽，做成一张卡片 */
  .app {
  width: 100%;
  max-width: 820px;
  height: 100dvh;
  display: flex;
  flex-direction: column;
  background: var(--bg);
  position: relative;
  }
  /* 外壳首帧即刻可见（绝不藏成白屏，也不对模糊顶栏做重光栅动画）；仅首次历史就绪后对消息流播一次轻入场 */
  .app { animation: none; }
  .chat.content-in { animation: none; }
  @keyframes chatIntroIn {
  from { opacity: 0; transform: translate3d(0, 12px, 0); }
  to   { opacity: 1; transform: none; }
  }
  body.app-entering .chat {
  will-change: opacity, transform;
  animation: chatIntroIn 280ms cubic-bezier(0.22, 1, 0.36, 1) both;
  }
  @media (min-width: 860px) {
    .app {
      height: calc(100dvh - 40px);
      margin: 20px 0;
      border-radius: 14px;
      box-shadow: 0 12px 40px rgba(0, 0, 0, 0.10), 0 1px 0 rgba(0, 0, 0, 0.04);
      border: 1px solid rgba(0, 0, 0, 0.06);
      overflow: hidden;
    }
  }

  /* ===== 顶部防穿帮柔光渐隐（状态栏下方无硬边过渡） ===== */
  .top-fade {
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: calc(74px + var(--safe-top, env(safe-area-inset-top, 0px)));
    z-index: 10;
    pointer-events: none;
    background: linear-gradient(
      to bottom,
      rgba(242, 243, 245, 0.94) 0%,
      rgba(242, 243, 245, 0.72) 52%,
      rgba(242, 243, 245, 0) 100%
    );
    transition: background .25s ease;
  }
  .app.has-bg .top-fade {
    background: linear-gradient(
      to bottom,
      rgba(255, 255, 255, 0.42) 0%,
      rgba(255, 255, 255, 0.16) 54%,
      rgba(255, 255, 255, 0) 100%
    );
  }
  @supports ((-webkit-mask-image: linear-gradient(#000, transparent)) or (mask-image: linear-gradient(#000, transparent))) {
    .app.has-bg .top-fade {
      -webkit-backdrop-filter: blur(14px);
      backdrop-filter: blur(14px);
      -webkit-mask-image: linear-gradient(to bottom, #000 0%, #000 44%, transparent 100%);
      mask-image: linear-gradient(to bottom, #000 0%, #000 44%, transparent 100%);
    }
  }

  /* ===== 顶部栏：悬浮液态玻璃胶囊，与底部输入胶囊上下完全对称 ===== */
  /* 状态栏安全区留白只作用于此处，body 不再重复叠加 */
  .header {
    position: absolute;
    top: calc(8px + var(--safe-top, env(safe-area-inset-top, 0px)));
    left: 12px;
    right: 12px;
    height: 48px;
    padding: 0 6px 0 14px;
    background: var(--glass-bg);
    -webkit-backdrop-filter: blur(22px) saturate(160%);
    backdrop-filter: blur(22px) saturate(160%);
    border: 1px solid var(--glass-border);
    box-shadow: var(--glass-shadow), inset 0 1px 1px rgba(255, 255, 255, 0.82);
    border-radius: 26px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    flex-shrink: 0;
    z-index: 15;
    transition: background .25s ease, border-color .25s ease, box-shadow .25s ease;
  }
  .app.has-bg .header {
    background: rgba(255, 255, 255, 0.66);
    border: 1px solid rgba(255, 255, 255, 0.75);
    box-shadow: 0 8px 32px rgba(0, 0, 0, 0.08), inset 0 1px 1px rgba(255, 255, 255, 0.9);
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 7px;
    font-size: 15.5px;
    font-weight: 600;
    letter-spacing: 0.1px;
    cursor: pointer;
    user-select: none;
    /* 标题任何宽度下都不许折行 */
    white-space: nowrap;
    flex: 1 1 auto;
    min-width: 0;
  }
  .brand-title {
    white-space: nowrap;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .online-count {
    font-size: 11.5px;
    font-weight: 500;
    color: var(--sub);
    letter-spacing: 0;
    padding: 2px 7px;
    border-radius: 9px;
    background: rgba(0, 0, 0, 0.05);
    white-space: nowrap;
    flex-shrink: 0;
  }
  .app.has-bg .input-area, .app.has-bg .sel-bar {
    background: rgba(255, 255, 255, 0.66);
  }
  .app.has-bg .online-count {
    background: rgba(0, 0, 0, 0.08);
    color: #3C4450;
  }
  /* 主界面只保留传输流；收藏与搜索是顶栏入口，不再占用底部输入区。 */
  .app.selecting .online-count { display: none; }
  /* 多选时品牌名位置临时换成「已选 X 项」+ × 退出 */
  .sel-head {
    display: none;
    align-items: center;
    gap: 5px;
    white-space: nowrap;
    flex-shrink: 0;
  }
  .app.selecting .sel-head { display: flex; }
  .app.selecting .brand { display: none; }
  .sel-head-x {
    width: 30px;
    height: 30px;
    border: none;
    background: transparent;
    border-radius: 50%;
    color: #1F2329;
    display: flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    -webkit-tap-highlight-color: transparent;
    transition: background .15s, transform .22s cubic-bezier(.34, 1.56, .64, 1);
  }
  .sel-head-x svg { width: 18px; height: 18px; stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; }
  .sel-head-x:active { transform: scale(0.92); background: rgba(0, 0, 0, 0.08); }
  .sel-head-count { font-size: 15px; font-weight: 600; color: var(--text); white-space: nowrap; }
  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--green);
    box-shadow: 0 0 0 3px rgba(7, 193, 96, 0.16);
    transition: background .2s, box-shadow .2s;
    flex-shrink: 0;
  }
  .dot.offline { background: #FA5151; box-shadow: 0 0 0 3px rgba(250, 81, 81, 0.16); }
  .actions { display: flex; align-items: center; gap: 0; flex-shrink: 0; }
  .ibtn {
    width: 44px;
    height: 44px;
    border: none;
    background: transparent;
    border-radius: 50%;
    color: #1F2329;
    display: flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    transition: background .15s, transform .22s cubic-bezier(.34, 1.56, .64, 1), color .15s;
  }
  .ibtn svg { width: 17.5px; height: 17.5px; stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; }
  /* 顶栏连接按钮：电脑端显示二维码图标，手机端显示扫一扫图标 */
  .ibtn .qr-ico-code { display: none; }
  .is-desktop .ibtn .qr-ico-code { display: inline; }
  .is-desktop .ibtn .qr-ico-scan { display: none; }
  @media (hover: hover) and (pointer: fine) {
    .ibtn:hover { background: rgba(0, 0, 0, 0.06); }
  }
  .ibtn:active { transform: scale(0.92); background: rgba(0, 0, 0, 0.09); }
  .ibtn.on { color: var(--green); }
  @media (max-width: 600px) {
    .header { left: 8px; right: 8px; padding-left: 10px; padding-right: 2px; }
    .brand { gap: 5px; font-size: 14px; }
    .ibtn { width: 40px; height: 44px; }
  }
  @media (max-width: 360px) {
    .sel-head-count { font-size: 13px; }
    .ibtn { width: 38px; }
  }
  @media (max-width: 340px) {
    .online-count { display: none; }
  }
  @media (min-width: 861px) {
    .ibtn { width: 36px; height: 36px; }
  }

  /* ===== 聊天区 ===== */
  .chat {
    flex: 1;
    overflow-y: auto;
    overflow-x: hidden;
    padding: calc(70px + var(--safe-top, env(safe-area-inset-top, 0px))) 14px calc(96px + var(--safe-bottom, env(safe-area-inset-bottom, 0px)));
    display: flex;
    flex-direction: column;
    gap: 14px;
    scroll-behavior: smooth;
    -webkit-overflow-scrolling: touch;
  }
  .chat::-webkit-scrollbar { width: 6px; }
  .chat::-webkit-scrollbar-thumb { background: rgba(0,0,0,.14); border-radius: 3px; }
  .chat-state {
    margin: auto;
    max-width: 280px;
    padding: 28px 20px;
    text-align: center;
    color: var(--sub);
    font-size: 13px;
    line-height: 1.7;
  }
  .chat-state button {
    margin-top: 10px;
    border: 1px solid rgba(0,0,0,.08);
    border-radius: 16px;
    padding: 6px 16px;
    background: rgba(255,255,255,.8);
    color: #191919;
    cursor: pointer;
  }

  /* 居中时间分隔胶囊（日期 + 星期 + 具体时间，5 分钟自动聚合） */
  .date-sep {
    display: flex;
    justify-content: center;
    margin: 6px 0 2px;
    user-select: none;
    -webkit-user-select: none;
  }
  .date-sep span {
    font-size: 11px;
    line-height: 1.35;
    letter-spacing: 0.2px;
    color: #666A70;
    background: rgba(0, 0, 0, 0.05);
    padding: 3px 11px;
    border-radius: 11px;
    white-space: nowrap;
  }
  .app.has-bg .date-sep span {
    color: rgba(255, 255, 255, 0.95);
    background: rgba(0, 0, 0, 0.28);
    -webkit-backdrop-filter: blur(10px);
    backdrop-filter: blur(10px);
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.18);
  }

  /* 微信LinkDrop的习惯：不分左右，全部靠右，来源和时间用灰色小字标在气泡上方 */
  .msg-wrap { display: flex; align-items: flex-start; width: 100%; justify-content: flex-end; }
  .msg-wrap.self, .msg-wrap.other { justify-content: flex-end; }
  /* 新消息：轻量上浮 + 缩放淡入 */
  @keyframes msgIn {
    from { opacity: 0; transform: translateY(12px) scale(.96); }
    to { opacity: 1; transform: none; }
  }
  .msg-wrap.anim { animation: msgIn 260ms cubic-bezier(0.22, 1, 0.36, 1) both; }
  .msg-row { display: flex; flex-direction: column; max-width: 76%; min-width: 0; align-items: flex-end; }
  .msg-row.self, .msg-row.other { align-items: flex-end; }
  .msg-meta {
    font-size: 11px;
    color: #666A70;
    margin: 0 2px 4px;
    display: flex;
    align-items: center;
    gap: 4px;
    line-height: 1.2;
  }
  .app.has-bg .chat .msg-meta {
    color: rgba(255, 255, 255, 0.94);
    background: rgba(0, 0, 0, 0.26);
    -webkit-backdrop-filter: blur(8px);
    backdrop-filter: blur(8px);
    padding: 2px 8px;
    border-radius: 9px;
    margin: 0 0 5px;
    text-shadow: 0 1px 2px rgba(0, 0, 0, 0.16);
  }
  .star-mark { color: var(--favorite); font-size: 11px; }

  .bubble {
    position: relative;
    padding: 9px 12px;
    border-radius: 12px;
    font-size: 15px;
    line-height: 1.5;
    word-break: break-word;
    box-shadow: var(--shadow);
    white-space: pre-wrap;
  }
  .msg-row .bubble { background: var(--self); border-bottom-right-radius: 4px; }
  .bubble a { color: var(--link); text-decoration: underline; word-break: break-all; }
  .text-bubble { cursor: pointer; }
  .text-bubble::after {
    content: '';
    position: absolute;
    inset: 0;
    border-radius: inherit;
    background: rgba(0, 0, 0, 0);
    transition: background .15s;
    pointer-events: none;
  }
  @media (hover: hover) and (pointer: fine) {
    .text-bubble:hover::after { background: rgba(0, 0, 0, 0.03); }
  }
  .text-bubble:active::after { background: rgba(0, 0, 0, 0.07); }

  /* 图片消息：不要白边，直接圆角展示图片本身 */
  .img-bubble {
    padding: 0;
    background: transparent !important;
    box-shadow: 0 2px 10px rgba(0, 0, 0, 0.08);
    outline: 0.5px solid rgba(0, 0, 0, 0.08);
    border-radius: 10px !important;
    overflow: hidden;
    cursor: pointer;
    line-height: 0;
  }
  .img-bubble img {
    display: block;
    max-width: 210px;
    max-height: 250px;
    width: auto;
    height: auto;
    object-fit: cover;
    border-radius: 10px;
    background: #E8E9EC;
  }

  /* 文件卡片：微信那种长条形 */
  .file-card {
    display: flex;
    align-items: center;
    gap: 12px;
    width: 238px;
    max-width: 100%;
    padding: 10px 12px;
    background: #FFFFFF !important;
    border-radius: 10px;
    white-space: normal;
    cursor: pointer;
    transition: background .15s;
  }
  .file-card:active { background: #F3F4F6 !important; }
  .app.has-bg .file-card {
    background: rgba(255, 255, 255, 0.90) !important;
    -webkit-backdrop-filter: blur(18px) saturate(160%);
    backdrop-filter: blur(18px) saturate(160%);
    border: 1px solid rgba(255, 255, 255, 0.85);
    box-shadow: 0 4px 16px rgba(0, 0, 0, 0.08);
  }
  .app.has-bg .file-card:active { background: rgba(243, 244, 246, 0.96) !important; }
  .file-info { flex: 1; min-width: 0; }
  .file-name {
    font-size: 14px;
    font-weight: 500;
    line-height: 1.35;
    color: var(--text);
    overflow: hidden;
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    overflow-wrap: anywhere;
  }
  .file-size { font-size: 12px; color: var(--sub); margin-top: 3px; line-height: 1.3; }
  .file-ico { width: 40px; height: 40px; flex-shrink: 0; }
  .file-ico svg { display: block; width: 40px; height: 40px; }

  /* 临时气泡（乐观更新）里的上传进度 */
  .bubble.pending { opacity: .85; }
  .pending-bar { height: 4px; width: 100%; background: rgba(0,0,0,.08); border-radius: 2px; margin-top: 8px; overflow: hidden; }
  /* 图片上传进度条叠在图片底部，不占额外高度，避免完成后移除导致列表跳动/闪烁 */
  .img-bubble .pending-bar {
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    margin-top: 0;
    border-radius: 0 0 10px 10px;
  }
  .img-bubble .pending-text { display: none; }
  .pending-fill { height: 100%; width: 0%; background: var(--green); border-radius: 2px; transition: width .16s ease; }
  .pending-text { font-size: 12px; color: var(--sub); margin-top: 5px; line-height: 1.3; }
  .pending-text.err { color: #FA5151; cursor: pointer; }

  /* 文件卡片下方：电脑端「复制文件 / 打开所在文件夹」 */
  .card-actions { display: flex; gap: 8px; margin-top: 7px; flex-wrap: wrap; }
  .card-btn {
    border: 1px solid rgba(0,0,0,.08);
    background: rgba(255,255,255,.94);
    color: #1F2329;
    font-size: 12px;
    padding: 5px 11px;
    border-radius: 14px;
    cursor: pointer;
    transition: transform .22s cubic-bezier(.34, 1.56, .64, 1), background .15s;
  }
  @media (hover: hover) and (pointer: fine) {
    .card-btn:hover { background: #F3F4F6; }
  }
  .card-btn:active { transform: scale(0.92); background: #E9EBEE; }

  /* 禁止选中文字，避免和原生拖拽抢鼠标 */
  .file-card, .img-bubble, .text-bubble { user-select: none; -webkit-user-select: none; }

  /* 桌面端文字气泡放开选择：左键直接拖选 + Ctrl+C 复制，右键仍走自定义菜单 */
  .is-desktop .text-bubble {
    user-select: text;
    -webkit-user-select: text;
    cursor: text;
  }

  /* 输入框必须能选中、能长按：优先级压过上面任何禁选规则，
     否则电脑端右键 / 手机端长按都弹不出系统的「粘贴 / 复制 / 全选」 */
  textarea, input {
    user-select: text;
    -webkit-user-select: text;
    -webkit-touch-callout: default;
  }

  /* ===== 多选 ===== */
  .msg-check {
    display: none;
    width: 20px;
    height: 20px;
    border: 1.5px solid #C9CDD4;
    border-radius: 50%;
    margin: 26px 10px 0 2px;
    flex-shrink: 0;
    position: relative;
    background: #fff;
  }
  .select-mode .msg-check { display: block; margin-right: auto; }
  .msg-check.checked { background: var(--green); border-color: var(--green); }
  .msg-check.checked::after {
    content: '';
    position: absolute;
    left: 6px; top: 2.5px;
    width: 4px; height: 9px;
    border: solid #fff;
    border-width: 0 2px 2px 0;
    transform: rotate(45deg);
  }
  .select-mode .msg-wrap { cursor: pointer; }
  .select-mode .bubble { pointer-events: none; }
  /* 多选操作栏：与输入胶囊同一位置、同一材质，进入多选时原位顶替 */
  .sel-bar {
    display: none;
    position: fixed;
    left: 12px;
    right: 12px;
    bottom: calc(12px + var(--safe-bottom, env(safe-area-inset-bottom, 0px)));
    z-index: 21;
    padding: 6px 4px;
    background: var(--glass-bg);
    -webkit-backdrop-filter: blur(22px) saturate(160%);
    backdrop-filter: blur(22px) saturate(160%);
    border: 1px solid var(--glass-border);
    box-shadow: var(--glass-shadow), inset 0 1px 1px rgba(255, 255, 255, 0.82);
    border-radius: 28px;
    align-items: stretch;
    justify-content: space-between;
    gap: 2px;
  }
  @media (min-width: 860px) {
    .sel-bar { position: absolute; }
  }
  .sel-bar.show { display: flex; }
  /* 4 个等宽项：上 18px 线性图标 + 下 11px 单行文字 */
  .sel-act {
    flex: 1 1 0;
    min-width: 0;
    border: none;
    background: transparent;
    color: #1C1C1E;
    padding: 6px 2px 5px;
    border-radius: 20px;
    cursor: pointer;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 3px;
    -webkit-tap-highlight-color: transparent;
    transition: background .14s, transform .22s cubic-bezier(.34, 1.56, .64, 1);
  }
  .sel-act svg {
    width: 18px; height: 18px;
    stroke: currentColor; fill: none;
    stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round;
    flex-shrink: 0;
  }
  .sel-act span {
    font-size: 11px;
    font-weight: 500;
    line-height: 1.2;
    white-space: nowrap;      /* 单行，绝不折成两竖行 */
    flex-shrink: 0;
  }
  .sel-act:active { transform: scale(0.92); background: rgba(0, 0, 0, 0.06); }
  .sel-act.danger { color: var(--danger); }
  .chip {
    border: none;
    background: #F2F3F5;
    color: #1F2329;
    font-size: 13px;
    padding: 7px 14px;
    border-radius: 16px;
    cursor: pointer;
    transition: transform .22s cubic-bezier(.34, 1.56, .64, 1), background .15s;
  }
  .chip:active { transform: scale(0.92); background: #E6E8EB; }
  .chip.danger { color: #FA5151; }
  .chip.primary { background: var(--green); color: #fff; }

  /* ===== 上传进度 ===== */
  .upload-bar {
    display: none;
    position: absolute;
    left: 12px;
    right: 12px;
    bottom: calc(78px + var(--safe-bottom, env(safe-area-inset-bottom, 0px)));
    z-index: 18;
    background: rgba(255, 255, 255, 0.86);
    -webkit-backdrop-filter: blur(20px) saturate(180%);
    backdrop-filter: blur(20px) saturate(180%);
    border: 1px solid rgba(255, 255, 255, 0.75);
    box-shadow: 0 8px 32px rgba(0, 0, 0, 0.08);
    border-radius: 18px;
    padding: 10px 16px 12px;
    font-size: 12px;
    color: #555;
  }
  .progress-track { height: 4px; background: #ECEEF1; border-radius: 2px; margin-top: 6px; overflow: hidden; }
  .progress-fill { height: 100%; width: 0%; background: var(--green); border-radius: 2px; transition: width .12s linear; }

  /* ===== 底部输入区：液态玻璃悬浮胶囊 ===== */
  .input-area {
    position: fixed;
    left: 12px;
    right: 12px;
    bottom: calc(12px + var(--kb-offset, 0px) + var(--safe-bottom, env(safe-area-inset-bottom, 0px)));
    z-index: 20;
    padding: 7px 7px 7px 8px;
    display: flex;
    align-items: flex-end;
    gap: 8px;
    background: var(--glass-bg);
    -webkit-backdrop-filter: blur(22px) saturate(160%);
    backdrop-filter: blur(22px) saturate(160%);
    border: 1px solid var(--glass-border);
    box-shadow: var(--glass-shadow), inset 0 1px 1px rgba(255, 255, 255, 0.82);
    border-radius: 28px;
  }
  /* 电脑端宽屏：聊天是一张居中的卡片，玻璃条要跟着卡片走，所以回到绝对定位 */
  @media (min-width: 860px) {
    .input-area { position: absolute; }
  }
  /* 进入多选：输入胶囊平滑淡出，由多选栏在原位顶替 */
  .input-area {
    transition: opacity .2s cubic-bezier(0.22, 1, 0.36, 1), transform .2s cubic-bezier(0.22, 1, 0.36, 1);
  }
  .app.selecting .input-area, .app.lookup-mode .input-area {
    opacity: 0;
    transform: translateY(10px);
    pointer-events: none;
  }
  .app.lookup-mode .input-area { visibility: hidden; }
  body.viewer-lock .input-area {
    pointer-events: none !important;
  }
  .attach-btn {
    width: 40px;
    height: 40px;
    border-radius: 50%;
    border: 1px solid rgba(255, 255, 255, 0.7);
    background: rgba(255, 255, 255, 0.55);
    color: #1F2329;
    display: flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    flex-shrink: 0;
    transition: transform .22s cubic-bezier(.34, 1.56, .64, 1), background .15s;
  }
  .attach-btn svg { width: 20px; height: 20px; stroke: currentColor; fill: none; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
  .attach-btn:active { transform: scale(0.92); background: rgba(255, 255, 255, .85); }
  #msgInput {
    flex: 1;
    min-width: 0;
    height: 40px;
    min-height: 40px;
    max-height: 112px;
    padding: 9px 14px;
    border: none;
    border-radius: 20px;
    background: transparent;
    font-size: 16px;
    line-height: 22px;
    resize: none;
    outline: none;
    font-family: inherit;
    color: var(--text);
    overflow-y: auto;
    display: block;
  }
  #msgInput::placeholder { color: #848B94; }
  .app.has-bg #msgInput::placeholder { color: rgba(28, 28, 30, 0.52); }
  .send-btn {
    width: 40px;
    height: 40px;
    padding: 0;
    border: none;
    border-radius: 50%;
    background: rgba(60, 60, 67, 0.28);
    color: #fff;
    display: flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    flex-shrink: 0;
    transform: scale(0.84);
    opacity: .88;
    transition: transform .28s cubic-bezier(.34, 1.56, .64, 1), background .2s, opacity .2s, box-shadow .2s;
  }
  .send-btn svg { width: 20px; height: 20px; stroke: currentColor; fill: none; stroke-width: 2.2; stroke-linecap: round; stroke-linejoin: round; }
  .send-btn.ready { background: var(--green); transform: scale(1); opacity: 1; box-shadow: 0 4px 14px rgba(7, 193, 96, 0.35); }
  .send-btn:active, .send-btn.ready:active { transform: scale(0.92); }

  /* ===== 弹窗 ===== */
  /* 弹窗：进出场动画全部交给 Web Animations API，这里只负责显示与底色 */
  .modal {
    display: none;
    position: fixed;
    inset: 0;
    z-index: 100;
    background: rgba(0, 0, 0, 0.42);
    -webkit-backdrop-filter: blur(4px);
    backdrop-filter: blur(4px);
    align-items: center;
    justify-content: center;
    padding: 20px;
  }
  .modal.open { display: flex; }
  @keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } }
  @keyframes popIn { from { opacity: 0; transform: scale(.94) translateY(6px); } to { opacity: 1; transform: none; } }

  .modal-card {
    background: #fff;
    padding: 22px 22px 20px;
    border-radius: 16px;
    text-align: center;
    max-width: 320px;
    width: 100%;
    box-shadow: 0 18px 48px rgba(0, 0, 0, 0.22);
  }
  .modal-title { font-size: 16px; font-weight: 600; margin-bottom: 4px; }
  .modal-sub { font-size: 12px; color: var(--sub); }
  .modal-card img { width: 190px; height: 190px; margin: 14px auto 10px; display: block; border-radius: 8px; }
  .url-text {
    font-size: 13px;
    color: #1F2329;
    background: #F5F6F8;
    padding: 9px 10px;
    border-radius: 8px;
    word-break: break-all;
    user-select: text;
    -webkit-user-select: text;
  }
  .modal-btns { display: flex; gap: 10px; margin-top: 18px; }
  .modal-btns > * { flex: 1; }

  /* 在线设备列表 */
  .dev-list { margin: 14px 0 4px; max-height: 230px; overflow-y: auto; text-align: left; }
  .dev-item {
    display: flex; align-items: center; gap: 10px;
    padding: 9px 10px; border-radius: 10px;
  }
  .dev-item + .dev-item { margin-top: 2px; }
  .dev-item.me { background: rgba(7, 193, 96, 0.08); }
  .dev-ico {
    width: 32px; height: 32px; border-radius: 9px;
    background: #F2F3F5;
    display: flex; align-items: center; justify-content: center; flex-shrink: 0;
  }
  .dev-ico svg { width: 18px; height: 18px; stroke: #555; fill: none; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
  .dev-name { flex: 1; font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .dev-tag { font-size: 11px; color: var(--sub); flex-shrink: 0; }
  .dev-empty { font-size: 13px; color: var(--sub); text-align: center; padding: 18px 0; }
  .dev-edit { display: flex; gap: 8px; margin-top: 12px; }
  .dev-input {
    flex: 1; min-width: 0; height: 38px;
    padding: 0 12px;
    border: 1px solid rgba(0, 0, 0, 0.1);
    border-radius: 10px;
    background: #F7F8FA;
    font-size: 14px; outline: none;
    user-select: text; -webkit-user-select: text;
  }
  .dev-input:focus { border-color: rgba(0, 0, 0, 0.18); background: #fff; }

  /* ===== 全屏看图：常驻预览层，只允许 transform / opacity 动画 ===== */
  .viewer {
    position: fixed;
    inset: 0;
    z-index: 320;
    visibility: hidden;      /* 常驻挂载，不用 display:none 反复重建 */
    pointer-events: none;
  }
  .viewer.open { visibility: visible; pointer-events: auto; }
  /* 关闭状态绝不让内部图片“穿透”父级 visibility:hidden 提前显形，否则开图会闪一下 */
  .viewer:not(.open) #ivImg,
  .viewer:not(.open) .iv-side { visibility: hidden !important; }
  .viewer-bg {
    position: absolute;
    inset: 0;
    background: #000000;
    /* 锁定 GPU 合成层，动画全程不触发重排 */
    transform: translateZ(0);
    backface-visibility: hidden;
    will-change: transform, opacity;
  }
  .viewer-stage {
    position: absolute;
    inset: 0;
    overflow: hidden;
    touch-action: none;
  }
  /* 三张图都按各自的全屏居中尺寸绝对定位，动画只动 transform；
     仅在预览打开时启用 will-change，避免常驻 GPU 纹理层在安卓 WebView 内存吃紧时黑屏 */
  #ivImg, .iv-side {
    position: absolute;
    display: block;
    transform-origin: center center;
    -webkit-user-drag: none;
    /* 只对预览层关掉长按菜单，绝不影响聊天输入框的长按粘贴 */
    -webkit-touch-callout: none;
    -webkit-user-select: none;
    user-select: none;
  }
  .viewer.open #ivImg, .viewer.open .iv-side {
    will-change: transform;
  }
  /* iOS Safari 局域网 HTTP 环境保留系统长按菜单，方便直接「存储到照片」 */
  body.ios #ivImg {
    -webkit-touch-callout: default;
  }
  .iv-side { visibility: hidden; }
  .iv-spin {
  position: absolute;
  left: 50%;
  top: 50%;
  width: 28px;
  height: 28px;
  margin: -14px 0 0 -14px;
  border: 2.5px solid rgba(255, 255, 255, 0.22);
  border-top-color: rgba(255, 255, 255, 0.9);
  border-radius: 50%;
  pointer-events: none;
  display: none;
  animation: ivSpin .75s linear infinite;
  }
  .iv-spin.show { display: block; }
  @keyframes ivSpin { to { transform: rotate(360deg); } }
  /* 看图期间平滑隐藏高对比度悬浮顶栏/输入栏/回底按钮/搜索收藏顶栏，消除开图双层 UI 透出与退图末帧 Z-order 硬压盖 */
  body.viewer-chrome-hidden .header,
  body.viewer-chrome-hidden .top-fade,
  body.viewer-chrome-hidden .input-area,
  body.viewer-chrome-hidden .jump-bottom.show,
  body.viewer-chrome-hidden .search-head {
  opacity: 0 !important;
  pointer-events: none !important;
  transition: none !important;   /* 开图同帧立刻收掉顶栏，绝不参与飞行/缩放动画 */
  }
  body.viewer-chrome-restoring .header,
  body.viewer-chrome-restoring .top-fade,
  body.viewer-chrome-restoring .input-area,
  body.viewer-chrome-restoring .jump-bottom.show,
  body.viewer-chrome-restoring .search-head {
  transition: opacity 85ms ease-out !important;
  }

  /* ===== 看图长按浮层：浅色液态玻璃（与全局菜单同款，布局仿微信：功能组 + 独立取消） ===== */
  .iv-scrim {
    position: fixed;
    inset: 0;
    z-index: 335;
    background: rgba(0, 0, 0, 0.28);
    visibility: hidden;
    pointer-events: none;
  }
  .iv-scrim.open { visibility: visible; pointer-events: auto; }
  .iv-sheet {
    position: fixed;
    left: 12px;
    right: 12px;
    bottom: calc(12px + env(safe-area-inset-bottom, 0px));
    z-index: 340;
    visibility: hidden;
    pointer-events: none;
  }
  .iv-sheet.open { visibility: visible; pointer-events: auto; }
  .iv-glass {
    background: rgba(255, 255, 255, 0.94);
    -webkit-backdrop-filter: blur(24px) saturate(180%);
    backdrop-filter: blur(24px) saturate(180%);
    border: 1px solid rgba(255, 255, 255, 0.7);
    box-shadow: 0 12px 36px rgba(0, 0, 0, 0.18);
    border-radius: 18px;
    overflow: hidden;
    will-change: transform, opacity;
  }
  .iv-sheet-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 10px;
    width: 100%;
    height: 54px;
    border: none;
    background: transparent;
    color: #1C1C1E;
    font-size: 16px;
    font-weight: 500;
    cursor: pointer;
    -webkit-tap-highlight-color: transparent;
    transition: background .14s;
  }
  .iv-sheet-btn:active { background: rgba(0, 0, 0, 0.05); }
  .iv-sheet-btn + .iv-sheet-btn { border-top: 0.5px solid rgba(0, 0, 0, 0.07); }
  .iv-sheet-btn svg {
    width: 19px; height: 19px;
    stroke: currentColor; fill: none;
    stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round;
    flex-shrink: 0;
  }
  .iv-sheet-cancel {
    display: block;
    width: 100%;
    height: 54px;
    margin-top: 10px;
    border: none;
    background: rgba(255, 255, 255, 0.94);
    color: #1C1C1E;
    font-size: 16px;
    font-weight: 600;
    cursor: pointer;
    -webkit-tap-highlight-color: transparent;
    transition: background .14s;
  }
  .iv-sheet-cancel:active { background: rgba(0, 0, 0, 0.05); }

  /* 接收进度：只在传输过程中出现，传完自动消失，不留任何常驻文案 */
  .recv-bar {
    height: 4px;
    width: 238px;
    max-width: 100%;
    background: rgba(0, 0, 0, 0.08);
    border-radius: 2px;
    margin-top: 8px;
    overflow: hidden;
  }
  .recv-fill { height: 100%; width: 0%; background: var(--green); border-radius: 2px; transition: width .16s ease; }
  .recv-hint { font-size: 12px; color: var(--sub); margin-top: 6px; line-height: 1.3; cursor: pointer; }
  .recv-hint.err { color: #FA5151; }

  /* 消息长按 / 右键菜单：实色悬浮菜单（与其他面板统一，去毛玻璃） */
  .ctx-menu {
    display: none;
    position: fixed;
    z-index: 300;
    background: #FFFFFF;
    border: 1px solid rgba(0, 0, 0, 0.07);
    box-shadow: 0 10px 32px rgba(0, 0, 0, 0.14);
    border-radius: 18px;
    padding: 6px;
    min-width: 176px;
    font-size: 15px;
    color: #1C1C1E;
    will-change: transform, opacity;
  }
  .ctx-item {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px 14px;
    cursor: pointer;
    white-space: nowrap;
    border-radius: 12px;
    color: #1C1C1E;
    -webkit-tap-highlight-color: transparent;
    transition: background .14s;
  }
  @media (hover: hover) and (pointer: fine) {
    .ctx-item:hover { background: rgba(0, 0, 0, 0.05); }
  }
  .ctx-item:active { background: rgba(0, 0, 0, 0.08); }
  .ctx-item svg {
    width: 18px; height: 18px;
    stroke: currentColor; fill: none;
    stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round;
    flex-shrink: 0;
  }
  .ctx-item.danger { color: var(--danger); }
  .ctx-sep { height: 0.5px; background: rgba(0, 0, 0, 0.09); margin: 4px 8px; }

  /* 手机端长按横栏：与浅色液态玻璃菜单同款材质，图标在上、文字在下，更省纵向空间 */
  .ctx-bar {
    display: none;
    position: fixed;
    z-index: 310;
    align-items: stretch;
    gap: 2px;
    padding: 6px;
    background: #FFFFFF;
    border: 1px solid rgba(0, 0, 0, 0.07);
    box-shadow: 0 10px 32px rgba(0, 0, 0, 0.14);
    border-radius: 18px;
    color: #1C1C1E;
    will-change: transform, opacity;
  }
  .ctx-bar.show { display: flex; animation: ctxBarIn .16s cubic-bezier(.22, 1, .36, 1); }
  @keyframes ctxBarIn {
    from { opacity: 0; transform: scale(.9); }
    to { opacity: 1; transform: none; }
  }
  .ctx-bar-item {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 4px;
    min-width: 56px;
    padding: 6px 4px 5px;
    border: none;
    background: transparent;
    border-radius: 12px;
    color: #1C1C1E;
    font: inherit;
    font-size: 11px;
    line-height: 1.1;
    white-space: nowrap;
    cursor: pointer;
    -webkit-tap-highlight-color: transparent;
    transition: background .14s;
  }
  .ctx-bar-item:active { background: rgba(0, 0, 0, 0.06); }
  .ctx-bar-item:disabled { opacity: .38; }
  .ctx-bar-item.danger { color: var(--danger); }
  .ctx-bar-ico { display: flex; align-items: center; justify-content: center; width: 22px; height: 22px; }
  .ctx-bar-ico svg {
    width: 19px; height: 19px;
    stroke: currentColor; fill: none;
    stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round;
  }

  /* ===== 自定义聊天背景：固定铺底 + 极轻柔光遮罩 ===== */
  .chat-bg {
    position: absolute;
    inset: 0;
    z-index: 0;
    pointer-events: none;
    background-size: cover;
    background-position: center;
    background-repeat: no-repeat;
    opacity: 0;
    transition: opacity .32s cubic-bezier(0.22, 1, 0.36, 1);
  }
  .chat-bg.on { opacity: 1; }
  /* 柔光遮罩：保证时间戳与气泡文字清晰，同时衬托顶栏 / 输入胶囊的玻璃折射 */
  .chat-bg::after {
    content: '';
    position: absolute;
    inset: 0;
    background: rgba(255, 255, 255, 0.18);
  }
  .chat { position: relative; z-index: 1; background: transparent; }

  /* ===== 独立搜索页 / 收藏页：手机上就是一整页，不再浮起来当卡片 ===== */
  .search-page {
    position: fixed;
    top: 0;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: 260;
    display: flex;
    flex-direction: column;
    background: #F5F6F8;
    border: none;
    border-radius: 0;
    box-shadow: none;
    overflow: hidden;
    opacity: 0;
    transform: translateY(10px);
    transform-origin: center top;
    pointer-events: none;
    visibility: hidden;
    transition: opacity .22s ease, transform .22s ease, visibility .22s;
  }
  @media (min-width: 860px) {
    .search-page {
      position: absolute;
      top: 0;
      left: 0;
      right: 0;
      bottom: 0;
      border: none;
      border-radius: 14px;
      box-shadow: none;
    }
  }
  /* 输入类一律不吃焦点环：WebView 触摸聚焦会被判成 focus-visible，画出一圈灰绿描边 */
  input:focus, input:focus-visible, textarea:focus, textarea:focus-visible, select:focus {
    outline: none !important;
    box-shadow: none;
  }
  .search-page.open {
    opacity: 1;
    transform: none;
    pointer-events: auto;
    visibility: visible;
  }
  /* 点结果跳转时：先淡出，再让主页滚动定位 */
  .search-page.leaving {
    opacity: 0;
    transform: translateY(6px);
    pointer-events: none;
  }
  /* ===== 收藏夹与搜索页统一：手机端与桌面端均采用同款纵向淡入过渡 ===== */
  #favPage {
  transform: translateY(10px);
  transition: opacity .22s ease, transform .22s ease, visibility .22s;
  }
  #favPage.open { transform: none; }
  /* 搜索/收藏页顶部安全区柔光遮罩：防止下滑气泡穿到状态栏上方，同时保持下方筛选栏完全悬浮无灰块 */
  .search-page::before {
  content: '';
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  height: calc(56px + var(--safe-top, env(safe-area-inset-top, 0px)));
  background: linear-gradient(to bottom, #F5F6F8 0%, #F5F6F8 68%, rgba(245, 246, 248, 0) 100%);
  z-index: 15;
  pointer-events: none;
  }
  /* 搜索/收藏页保持浅底日期胶囊，不受主聊天自定义壁纸 .app.has-bg 反白样式影响 */
  .search-page .date-sep span {
  color: #666A70;
  background: rgba(0, 0, 0, 0.05);
  -webkit-backdrop-filter: none;
  backdrop-filter: none;
  text-shadow: none;
  }
  .search-page .msg-check { display: none !important; }
  /* 搜索/收藏顶栏胶囊：高不透明度白底，避免底下滚动文字或气泡透出造成杂乱 */
  .search-head {
  position: absolute;
  top: calc(8px + var(--safe-top, env(safe-area-inset-top, 0px)));
  left: 8px;
  right: 8px;
  height: 48px;
  padding: 0 14px;
  background: rgba(255, 255, 255, 0.98);
  border: 1px solid rgba(0, 0, 0, 0.06);
  box-shadow: 0 3px 12px rgba(0, 0, 0, 0.06);
  border-radius: 26px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  z-index: 20;
  transition: background .2s ease, border-color .2s ease, box-shadow .2s ease;
  }
  /* 桌面宽屏跟主页一样留 12px */
  @media (min-width: 601px) {
  .search-head { left: 12px; right: 12px; }
  }
  /* 放大镜直接坐在玻璃胶囊最左侧，不再另起一层框 */
  .search-lead {
    flex-shrink: 0;
    width: 20px;
    height: 20px;
    fill: none;
    stroke: #57616B;
    stroke-width: 1.9;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  /* 单层框：内层不再有边框和底色，条件胶囊和输入框直接排在玻璃胶囊里 */
  .search-input-wrap {
    flex: 1 1 auto;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 6px;
    min-height: 0;
    padding: 0;
    border: none;
    border-radius: 0;
    background: transparent;
    transition: none;
  }
  /* 收藏夹标题：只留一颗星，不配文字与数字标 */
  .fav-head-title {
    flex: 1 1 auto;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 8px;
    padding-left: 2px;
  }
  .fav-head-title svg {
    width: 22px;
    height: 22px;
    flex-shrink: 0;
    fill: #F5A623;
    stroke: none;
  }
  /* 抓头上的文字一律收成符号：× 关闭 */
  .search-icon-btn {
    flex-shrink: 0;
    width: 32px;
    height: 32px;
    display: flex;
    align-items: center;
    justify-content: center;
    border: none;
    border-radius: 50%;
    background: transparent;
    color: #57616B;
    cursor: pointer;
    -webkit-tap-highlight-color: transparent;
  }
  .search-icon-btn:active { background: rgba(0, 0, 0, 0.05); }
  .search-icon-btn svg {
    width: 19px;
    height: 19px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.9;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .search-chips { display: flex; gap: 4px; flex-shrink: 0; }
  .search-chip {
    display: inline-flex;
    align-items: center;
    height: 24px;
    padding: 0 9px;
    border: none;
    border-radius: 12px;
    background: rgba(0, 0, 0, 0.06);
    color: #555B63;
    font: inherit;
    font-size: 12px;
    line-height: 1;
    white-space: nowrap;
    cursor: default;
  }
  .search-chips { align-items: center; }
  .search-input {
    flex: 1 1 auto;
    min-width: 0;
    height: 30px;
    border: none;
    outline: none;
    background: transparent;
    color: #1C1C1E;
    font: inherit;
    font-size: 15px;
  }
  .search-cancel {
    flex-shrink: 0;
    border: none;
    background: transparent;
    color: #576B95;
    font: inherit;
    font-size: 15px;
    cursor: pointer;
    padding: 6px 2px;
  }
  .search-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  background: #F5F6F8;
  /* 顶部 64px = 悬浮胶囊 48 + 上间距 8 + 留白 8；再加状态栏安全区 */
  padding: calc(64px + var(--safe-top, env(safe-area-inset-top, 0px))) 14px calc(24px + var(--kb-offset, 0px) + var(--safe-bottom, env(safe-area-inset-bottom, 0px)));
  }
  /* 搜索页顶部留出悬浮下拉筛选栏高度（收藏页无筛选栏，沿用 64px） */
  #searchBody {
  padding-top: calc(108px + var(--safe-top, env(safe-area-inset-top, 0px)));
  }
  .search-hint {
  margin: 6px 2px 14px;
  color: #8A9098;
  font-size: 13px;
  }
  /* 悬浮下拉筛选栏：透明无底块，下滑自动收进搜索胶囊后方，上滑或停滚即刻滑出 */
  .search-grid {
  position: absolute;
  top: calc(62px + var(--safe-top, env(safe-area-inset-top, 0px)));
  left: 0;
  right: 0;
  z-index: 12;
  display: flex;
  gap: 8px;
  padding: 4px 14px 6px;
  margin: 0;
  overflow-x: auto;
  overflow-y: hidden;
  background: transparent;
  border-radius: 0;
  box-shadow: none;
  scrollbar-width: none;
  -webkit-overflow-scrolling: touch;
  opacity: 1;
  transform: translate3d(0, 0, 0);
  transition: transform 180ms cubic-bezier(0.22, 1, 0.36, 1), opacity 150ms ease-out;
  will-change: transform, opacity;
  }
  .search-grid.retracted {
  transform: translate3d(0, -56px, 0);
  opacity: 0;
  pointer-events: none;
  }
  .search-grid::-webkit-scrollbar { display: none; }
  .search-grid-item {
  flex: 0 0 auto;
  height: 34px;
  padding: 0 13px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border: 1px solid rgba(0, 0, 0, 0.06);
  border-radius: 17px;
  background: rgba(255, 255, 255, 0.96);
  color: #4C5661;
  font: inherit;
  font-size: 13.5px;
  white-space: nowrap;
  cursor: pointer;
  position: relative;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.06);
  transition: background .16s ease, color .16s ease, border-color .16s ease;
  -webkit-tap-highlight-color: transparent;
  }
  .search-grid-item > span {
  display: inline-flex;
  align-items: center;
  line-height: 1;
  position: relative;
  top: 0;
  }
  .search-grid-item svg {
  display: block;
  width: 15px;
  height: 15px;
  flex-shrink: 0;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.7;
  stroke-linecap: round;
  stroke-linejoin: round;
  }
  .search-grid-item:active { background: #E9EBEF; }
  .search-grid-item.on {
  background: #1F2329;
  border-color: #1F2329;
  color: #FFFFFF;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.16);
  }
  .search-date-panel {
    background: #FFFFFF;
    border-radius: 16px;
    padding: 12px 14px 14px;
    margin-top: 10px;
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.045);
  }
  .search-date-title { font-size: 13px; color: #8A9098; margin-bottom: 10px; }
  .search-date-quick { display: flex; flex-wrap: wrap; gap: 8px; }
  .search-date-quick button {
    border: none;
    border-radius: 15px;
    background: #F2F3F5;
    color: #1F2329;
    font: inherit;
    font-size: 13px;
    padding: 7px 14px;
    cursor: pointer;
  }
  .search-date-quick button.on { background: #E6E8EB; color: #1F2329; font-weight: 600; }
  /* 月历筛选面板 */
  .cal-panel {
    width: 100%;
    max-width: none;
    background: transparent;
    color: #1C1C1E;
    border-radius: 0;
    box-shadow: none;
    border: none;
    padding: 6px 0 0;
    box-sizing: border-box;
    user-select: none;
    -webkit-user-select: none;
    touch-action: manipulation;
  }

  .cal-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 8px;
  }

  .cal-title {
    font-size: 14px;
    font-weight: 600;
    color: #1C1C1E;
  }

  .cal-nav-btn {
    width: 36px;
    height: 36px;
    border: none;
    border-radius: 10px;
    background: transparent;
    color: #1C1C1E;
    font-size: 20px;
    line-height: 1;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    outline: none;
    touch-action: manipulation;
  }

  .cal-nav-btn:active {
    background: #F2F3F5;
  }
  @media (hover: hover) and (pointer: fine) {
    .cal-nav-btn:hover { background: #F2F3F5; }
  }

  .cal-weekdays,
  .cal-grid {
    display: grid;
    grid-template-columns: repeat(7, 1fr);
    gap: 2px 0;
  }

  .cal-weekdays {
    margin-bottom: 4px;
  }

  .cal-weekday {
    height: 24px;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 11px;
    color: #8A9099;
  }

  .cal-cell-empty {
    height: 36px;
  }

  .cal-day {
    position: relative;
    width: 36px;
    height: 36px;
    margin: 0 auto;
    padding: 0;
    border: none;
    border-radius: 50%;
    background: transparent;
    color: #1C1C1E;
    font-size: 13px;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    outline: none;
    touch-action: manipulation;
  }

  @media (hover: hover) and (pointer: fine) {
    .cal-day:hover { background: #F2F3F5; }
    .cal-day.is-selected:hover { background: #1C1C1E; }
  }

  /* 今天：中性灰描边 */
  .cal-day.is-today {
    box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.18);
    font-weight: 600;
  }

  /* 选中态：深色实心圆底 + 白字 */
  .cal-day.is-selected {
    background: #1C1C1E;
    color: #FFFFFF;
    box-shadow: none;
    font-weight: 600;
  }

  .cal-footer {
    display: flex;
    align-items: center;
    justify-content: flex-start;
    gap: 8px;
    margin-top: 8px;
    padding-top: 8px;
    padding-bottom: 2px;
    border-top: 1px solid rgba(0, 0, 0, 0.06);
  }

  /* 已选日期文字自己顶到最右，左边按钮组自然靠左并排 */
  .cal-footer .cal-status {
    margin-left: auto;
    text-align: right;
  }

  .cal-clear-btn {
    height: 32px;
    padding: 0 10px;
    border: none;
    border-radius: 10px;
    background: #F2F3F5;
    color: #1C1C1E;
    font-size: 12px;
    cursor: pointer;
    outline: none;
    touch-action: manipulation;
  }

  .cal-clear-btn:disabled {
    color: #8A9099;
    opacity: 0.6;
    cursor: default;
  }

  .cal-status {
    font-size: 12px;
    color: #8A9099;
  }
  /* 文字气泡进入局部选择态 */
  .text-bubble.selectable {
    -webkit-user-select: text;
    user-select: text;
    -webkit-touch-callout: none;
    cursor: text;
    box-shadow: none;
  }
  .text-bubble.selectable::selection,
  .text-bubble.selectable *::selection {
    background: rgba(47, 124, 246, 0.32);
  }
  /* 手机端自绘选区浮标：模仿系统蓝色水滴手柄（上方的尖端朝下、下方的尖端朝上） */
  .tsel-layer {
    position: fixed;
    inset: 0;
    z-index: 9998;
    pointer-events: none;
  }
  .tsel-handle {
    position: fixed;
    width: 44px;
    height: 44px;
    display: flex;
    align-items: center;
    justify-content: center;
    pointer-events: auto;
    touch-action: none;
    -webkit-tap-highlight-color: transparent;
  }
  .tsel-knob {
    position: relative;
    width: 20px;
    height: 20px;
    border-radius: 50%;
    background: #2F7CF6;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.30);
  }
  .tsel-handle.start .tsel-knob::after {
    content: '';
    position: absolute;
    left: 50%;
    top: 82%;
    width: 13px;
    height: 13px;
    margin-left: -6.5px;
    background: #2F7CF6;
    border-radius: 0 0 3px 0;
    transform: rotate(45deg);
    z-index: -1;
  }
  .tsel-handle.end .tsel-knob::after {
    content: '';
    position: absolute;
    left: 50%;
    bottom: 82%;
    width: 13px;
    height: 13px;
    margin-left: -6.5px;
    background: #2F7CF6;
    border-radius: 3px 0 0 0;
    transform: rotate(45deg);
    z-index: -1;
  }

  /* 气泡下方浮动操作胶囊 */
  .select-pill {
    position: fixed;
    z-index: 9999;
    display: none;
    align-items: center;
    gap: 6px;
    padding: 5px;
    background: #FFFFFF;
    border: 1px solid rgba(0, 0, 0, 0.06);
    border-radius: 20px;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.12);
    user-select: none;
    -webkit-user-select: none;
  }

  .select-pill-btn {
    height: 30px;
    padding: 0 12px;
    border: none;
    border-radius: 16px;
    background: #F2F3F5;
    color: #1C1C1E;
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    outline: none;
    touch-action: manipulation;
  }

  .select-pill-btn.is-primary {
    background: #1C1C1E;
    color: #FFFFFF;
  }

  .select-pill-btn:disabled {
    opacity: 0.45;
    cursor: default;
  }
  /* 分类格子区与结果列表互相切换：淡入 + 轻微上浮，看起来是同一页在换内容，而不是跳走 */
  #searchIntro { transition: opacity .18s ease-out, transform .18s ease-out; }
  .search-result-list { display: none; flex-direction: column; gap: 14px; margin-top: 6px; }
  .search-result-list.show { display: flex; animation: searchFadeUp .18s ease-out; }
  @keyframes searchFadeUp {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: none; }
  }
  /* 日期面板展开时淡入，收起时直接消失（高度过渡在 WebView 里容易抖） */
  .search-date-panel.opening { animation: searchFadeUp .18s ease-out; }
  .search-result-row {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 11px 12px;
    border: none;
    border-radius: 14px;
    background: #FFFFFF;
    text-align: left;
    cursor: pointer;
    -webkit-tap-highlight-color: transparent;
  }
  .search-result-row:active { background: #EDEEF0; }
  .search-result-ico {
  flex-shrink: 0;
  width: 38px;
  height: 38px;
  display: flex;
  align-items: center;
  justify-content: center;
  }
  .search-result-ico svg { width: 38px; height: 38px; }
  .search-result-ico img.search-result-thumb {
  display: block;
  border-radius: 8px;
  object-fit: cover;
  background: rgba(0, 0, 0, 0.04);
  -webkit-user-drag: none;
  -webkit-touch-callout: none;
  -webkit-user-select: none;
  user-select: none;
  }
  .search-result-text-tag {
    flex-shrink: 0;
    min-width: 38px;
    text-align: center;
    color: #8A9098;
    font-size: 12px;
  }
  .search-result-main { flex: 1 1 auto; min-width: 0; }
  .search-result-title {
    font-size: 14px;
    color: #1C1C1E;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .search-result-title em { color: #07C160; font-style: normal; }
  .search-result-sub { font-size: 12px; color: #8A9098; margin-top: 3px; }
  .search-date-sep {
    align-self: center;
    padding: 4px 10px;
    border-radius: 12px;
    background: rgba(0, 0, 0, 0.05);
    color: #8A9098;
    font-size: 12px;
  }
  /* 搜索页空态：只占位置不抢戏 */
  .search-idle {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 10px;
    padding: 68px 24px 0;
    color: #A8AEB6;
    font-size: 13px;
    text-align: center;
    user-select: none;
    -webkit-user-select: none;
  }
  .search-idle svg {
    width: 26px;
    height: 26px;
    fill: none;
    stroke: #C4C9CF;
    stroke-width: 1.6;
    stroke-linecap: round;
  }
  .search-empty { text-align: center; color: #8A9098; font-size: 14px; padding: 48px 0; }
  /* 收藏空态：只有一颗灰星，居中，不配文字 */
  .fav-empty { padding: 72px 0; }
  .fav-empty svg {
    width: 54px;
    height: 54px;
    fill: none;
    stroke: #C5CAD1;
    stroke-width: 1.5;
    stroke-linejoin: round;
  }
  .search-empty button {
    margin-top: 12px;
    border: none;
    background: transparent;
    color: #576B95;
    font: inherit;
    font-size: 14px;
    cursor: pointer;
  }
  .search-load-more {
    align-self: center;
    margin: 6px auto 12px;
    border: none;
    border-radius: 15px;
    background: #FFFFFF;
    color: #576B95;
    font: inherit;
    font-size: 13px;
    padding: 8px 18px;
    cursor: pointer;
  }
  /* 回到底部小箭头：不在底部时自动出现在输入框上方一点点 */
  .jump-bottom {
    position: absolute;
    right: 16px;
    bottom: calc(92px + var(--kb-offset, 0px) + var(--safe-bottom, env(safe-area-inset-bottom, 0px)));
    z-index: 19;
    width: 36px;
    height: 36px;
    padding: 0;
    border: 1px solid rgba(0, 0, 0, 0.07);
    border-radius: 50%;
    background: #FFFFFF;
    color: #1F2329;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.14);
    display: flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    opacity: 0;
    transform: translateY(8px) scale(.9);
    pointer-events: none;
    visibility: hidden;
    transition: opacity .2s ease, transform .22s cubic-bezier(.34, 1.56, .64, 1), visibility .2s;
  }
  .jump-bottom.show {
    opacity: 1;
    transform: none;
    pointer-events: auto;
    visibility: visible;
  }
  .jump-bottom svg {
    width: 18px; height: 18px;
    stroke: currentColor; fill: none;
    stroke-width: 2; stroke-linecap: round; stroke-linejoin: round;
  }
  .app.selecting .jump-bottom, body.viewer-lock .jump-bottom { display: none; }
  .file-categories { display: flex; flex-wrap: nowrap; flex: 0 0 auto; gap: 6px; }
  .file-category, .fav-filter {
    flex: 0 0 auto;
    height: 30px;
    padding: 0 12px;
    border: 0;
    border-radius: 15px;
    background: #F2F3F5;
    color: #555B63;
    font: inherit;
    font-size: 12px;
    cursor: pointer;
    white-space: nowrap;
    touch-action: manipulation;
  }
  .file-category.on, .fav-filter.on { background: #07C160; color: #fff; }
  .file-load-more { align-self: center; margin: 4px auto 12px; }
  .msg-wrap.locate-flash .bubble, .msg-wrap.locate-flash .msg-row { animation: locateFlash 1.8s ease-out; }
  @keyframes locateFlash { 0%, 38% { filter: drop-shadow(0 0 8px rgba(7,193,96,.75)); } 100% { filter: none; } }
  /* ===== 看图：页码胶囊 + 电脑端左右箭头 ===== */
  .iv-pager {
    position: fixed;
    left: 50%;
    top: calc(14px + var(--safe-top, env(safe-area-inset-top, 0px)));
    transform: translateX(-50%);
    z-index: 330;
    padding: 4px 11px;
    border-radius: 12px;
    font-size: 12px;
    font-weight: 500;
    color: rgba(255, 255, 255, 0.92);
    background: rgba(32, 32, 36, 0.58);
    -webkit-backdrop-filter: blur(20px) saturate(180%);
    backdrop-filter: blur(20px) saturate(180%);
    border: 1px solid rgba(255, 255, 255, 0.14);
    white-space: nowrap;
    pointer-events: none;
    opacity: 0;
    visibility: hidden;
    will-change: opacity;
  }
  .iv-arrow {
    position: fixed;
    top: 50%;
    z-index: 330;
    width: 42px;
    height: 42px;
    margin-top: -21px;
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 50%;
    background: rgba(28, 28, 30, 0.72);
    color: rgba(255, 255, 255, 0.94);
    display: none;              /* 只有电脑端显示 */
    align-items: center;
    justify-content: center;
    cursor: pointer;
    opacity: 0;
    pointer-events: none;
    transition: opacity .2s ease, background .15s, transform .22s cubic-bezier(.34, 1.56, .64, 1);
    -webkit-tap-highlight-color: transparent;
  }
  .iv-arrow svg { width: 20px; height: 20px; stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; }
  .iv-arrow.prev { left: 14px; }
  .iv-arrow.next { right: 14px; }
  .iv-arrow.show { opacity: 1; pointer-events: auto; }
  .iv-arrow:active { transform: scale(0.92); background: rgba(32, 32, 36, 0.68); }
  .iv-arrow[hidden] { display: none !important; }

  /* 顶部轻提示 */
  .toast {
    display: none;
    position: fixed;
    left: 50%;
    top: calc(68px + var(--safe-top, env(safe-area-inset-top, 0px)));
    transform: translateX(-50%);
    background: rgba(0, 0, 0, 0.72);
    color: #fff;
    font-size: 13px;
    padding: 8px 18px;
    border-radius: 18px;
    z-index: 400;
    max-width: min(88vw, 520px);
    white-space: pre-line;
    -webkit-backdrop-filter: blur(6px);
    backdrop-filter: blur(6px);
    box-shadow: 0 6px 20px rgba(0, 0, 0, 0.18);
  }
  .toast.show { display: block; animation: toastIn .2s cubic-bezier(.2, .8, .3, 1) both; }
  @keyframes toastIn { from { opacity: 0; transform: translate(-50%, -8px); } to { opacity: 1; transform: translate(-50%, 0); } }
</style>
</head>
<body>

<div class="app">
  <!-- 顶部柔光渐隐：让滚动到状态栏背后的消息自然淡出，无生硬切线 -->
  <div class="top-fade"></div>

  <!-- 顶部栏：悬浮液态玻璃胶囊 -->
  <div class="header">
    <div class="brand" onclick="showDevices(this)" title="查看在线设备 / 修改本机名称">
      <span class="dot" id="statusDot"></span>
      <span class="brand-title">LinkDrop</span>
      <span class="online-count" id="onlineCount">连接中</span>
    </div>
    <!-- 多选模式：品牌名位置临时换成 × 退出 +「已选 X 项」 -->
    <div class="sel-head" id="selHead">
      <button class="sel-head-x" onclick="toggleSelectMode(false)" title="退出多选" aria-label="退出多选">
        <svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg>
      </button>
      <span class="sel-head-count" id="selCount">已选0项</span>
    </div>
    <div class="actions">
      <button class="ibtn" id="searchBtn" title="搜索记录与文件" aria-label="搜索记录与文件" onclick="openSearchPage()">
        <svg viewBox="0 0 24 24"><circle cx="10.8" cy="10.8" r="6.3"/><path d="M15.5 15.5L20 20"/></svg>
      </button>
      <button class="ibtn" id="selBtn" title="多选" onclick="toggleSelectMode()">
        <svg viewBox="0 0 24 24"><path d="M4 7l2 2 3.5-3.5"/><path d="M4 16l2 2 3.5-3.5"/><path d="M13 7h7"/><path d="M13 17h7"/></svg>
      </button>
      <button class="ibtn" id="favBtn" title="收藏" aria-label="收藏" onclick="openFavPage()">
        <svg viewBox="0 0 24 24"><path d="M12 4.3l2.42 4.9 5.41.79-3.92 3.82.93 5.39L12 16.66l-4.84 2.54.93-5.39L4.17 9.99l5.41-.79z"/></svg>
      </button>
      <button class="ibtn" id="qrBtn" title="连接地址" aria-label="连接地址" onclick="showQR(this)">
        <svg class="qr-ico-scan" viewBox="0 0 24 24"><path d="M4 9V5.6a1.6 1.6 0 0 1 1.6-1.6H9"/><path d="M15 4h3.4A1.6 1.6 0 0 1 20 5.6V9"/><path d="M4 15v3.4A1.6 1.6 0 0 0 5.6 20H9"/><path d="M15 20h3.4a1.6 1.6 0 0 0 1.6-1.6V15"/><path d="M4 12h16"/></svg>
        <svg class="qr-ico-code" viewBox="0 0 24 24"><rect x="4" y="4" width="6" height="6" rx="1"/><rect x="14" y="4" width="6" height="6" rx="1"/><rect x="4" y="14" width="6" height="6" rx="1"/><path d="M14 14h2.2v2.2H14z"/><path d="M17.8 14H20v2.2h-2.2z"/><path d="M14 17.8h2.2V20H14z"/><path d="M17.8 17.8H20V20h-2.2z"/></svg>
      </button>
      <button class="ibtn" id="moreBtn" title="更多" onclick="event.stopPropagation(); showMoreMenu(this)">
        <svg viewBox="0 0 24 24"><circle cx="5.5" cy="12" r="1.3"/><circle cx="12" cy="12" r="1.3"/><circle cx="18.5" cy="12" r="1.3"/></svg>
      </button>
    </div>
  </div>

  <!-- 自定义聊天背景：固定铺底 + 极轻柔光遮罩，衬托顶栏与输入胶囊的液态玻璃折射 -->
  <div class="chat-bg" id="chatBg"></div>

  <div class="chat" id="chatBox"></div>
  <!-- 独立全屏搜索页：微信式（搜索框+取消、搜索指定内容、3列网格、日期面板、结果列表） -->
  <div class="search-page" id="searchPage" aria-hidden="true">
    <div class="search-head">
      <svg class="search-lead" viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.8" cy="10.8" r="6.3"/><path d="M15.5 15.5L20 20"/></svg>
      <div class="search-input-wrap">
        <div class="search-chips" id="searchChips"></div>
        <input class="search-input" id="searchInput" type="search" maxlength="200" placeholder="搜索" aria-label="搜索">
      </div>
      <button class="search-icon-btn" id="searchCloseBtn" type="button" onclick="exitSearchToCategory()" title="关闭" aria-label="关闭">
        <svg viewBox="0 0 24 24"><path d="M6 6l12 12"/><path d="M18 6L6 18"/></svg>
      </button>
    </div>
    <div class="search-body" id="searchBody">
      <!-- 分类筛选栏独立成 .search-body 的直接子元素：滚动结果时吸顶常驻，随时切换筛选 -->
      <div class="search-grid" id="searchGrid"></div>
      <div id="searchIntro">
        <div class="search-date-panel" id="searchDatePanel" style="display:none">
          <div class="search-date-title">按日期筛选</div>
          <div class="search-date-quick" id="searchDateQuick"></div>
          <div id="searchCalMount"></div>
        </div>
        <!-- 空态：没关键词也没筛选时给一句极轻的引导，免得整页空白像没加载出来 -->
        <div class="search-idle" id="searchIdle">
          <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6.4"/><path d="M15.8 15.8L20 20"/></svg>
          <span>搜索文字、文件名或日期</span>
        </div>
      </div>
      <div class="search-result-list" id="searchResultList"></div>
    </div>
  </div>

  <!-- 收藏夹：顶栏与搜索页同款液态玻璃搜索框（左放大镜 + 右 ×），支持在本机收藏里搜索 -->
  <div class="search-page" id="favPage" aria-hidden="true">
    <div class="search-head">
      <svg class="search-lead" viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.8" cy="10.8" r="6.3"/><path d="M15.5 15.5L20 20"/></svg>
      <div class="search-input-wrap">
        <input class="search-input" id="favSearchInput" type="search" maxlength="200" placeholder="搜索" aria-label="搜索收藏">
      </div>
      <button class="search-icon-btn" type="button" onclick="onFavHeaderClose()" title="关闭" aria-label="关闭">
        <svg viewBox="0 0 24 24"><path d="M6 6l12 12"/><path d="M18 6L6 18"/></svg>
      </button>
    </div>
    <div class="search-body" id="favBody">
      <div class="search-result-list show" id="favList"></div>
    </div>
  </div>

  <button class="jump-bottom" id="jumpBottom" type="button" aria-label="回到底部" title="回到底部">
    <svg viewBox="0 0 24 24"><path d="M6 9.5l6 6 6-6"/></svg>
  </button>

  <div class="upload-bar" id="uploadBar">
    <div id="uploadText">正在上传...</div>
    <div class="progress-track"><div class="progress-fill" id="progressFill"></div></div>
  </div>

  <!-- 多选操作栏：进入多选时原位顶替输入框，4 个等宽项 -->
  <div class="sel-bar" id="selBar">
    <button class="sel-act" id="selAllBtn" onclick="toggleSelectAll()">
      <svg viewBox="0 0 24 24"><path d="M4 7l2 2 3.5-3.5"/><path d="M4 16l2 2 3.5-3.5"/><path d="M13 7h7"/><path d="M13 17h7"/></svg>
      <span id="selAllTxt">全选</span>
    </button>
    <button class="sel-act" data-selection-action onclick="forwardSelected()">
      <svg viewBox="0 0 24 24"><path d="M14 5h5v5"/><path d="M19 5l-8 8"/><path d="M19 14v4a1.6 1.6 0 0 1-1.6 1.6H6.6A1.6 1.6 0 0 1 5 18V6.6A1.6 1.6 0 0 1 6.6 5h4"/></svg>
      <span>转发</span>
    </button>
    <button class="sel-act danger" data-selection-action onclick="deleteSelected()">
      <svg viewBox="0 0 24 24"><path d="M4 7h16"/><path d="M9.5 7V4.8a1.3 1.3 0 0 1 1.3-1.3h2.4a1.3 1.3 0 0 1 1.3 1.3V7"/><path d="M6.5 7l.8 11.4a1.6 1.6 0 0 0 1.6 1.6h6.2a1.6 1.6 0 0 0 1.6-1.6L17.5 7"/><path d="M10.5 11v5M13.5 11v5"/></svg>
      <span>删除</span>
    </button>
  </div>

  <div class="input-area">
    <input type="file" id="fileInput" multiple style="display:none">
    <input type="file" id="bgInput" accept="image/*" style="display:none">
    <button class="attach-btn" title="发送图片或文件" onclick="document.getElementById('fileInput').click()">
      <svg viewBox="0 0 24 24"><path d="M20 11.5l-8.2 8.2a5 5 0 0 1-7.1-7.1l8.6-8.6a3.4 3.4 0 0 1 4.8 4.8l-8.4 8.4a1.7 1.7 0 0 1-2.4-2.4l7.6-7.6"/></svg>
    </button>
    <textarea id="msgInput" rows="1" placeholder="发消息、传文件…"></textarea>
    <button class="send-btn" id="sendBtn" onclick="sendText()" title="发送" aria-label="发送">
      <svg viewBox="0 0 24 24"><path d="M12 19V5"/><path d="M5.5 11.5L12 5l6.5 6.5"/></svg>
    </button>
  </div>
</div>

<!-- 连接 / 二维码弹窗 -->
<div class="modal" id="qrModal" onclick="closeModal(this)">
  <div class="modal-card" onclick="event.stopPropagation()">
    <div class="modal-title">手机扫码连接</div>
    <div class="modal-sub">手机与电脑需在同一个 Wi-Fi</div>
    <img id="qrImg" src="/api/qrcode" alt="手机连接二维码">
    <div class="url-text" id="lanUrl">加载中...</div>
    <button class="chip" id="qrRetry" type="button" style="display:none;margin-top:10px;" onclick="loadQrCode()">二维码加载失败，点击重试</button>
  </div>
</div>

<!-- 在线设备弹窗：查看当前在线设备，并修改本机名称 -->
<div class="modal" id="devModal" onclick="closeModal(this)">
  <div class="modal-card" onclick="event.stopPropagation()">
    <div class="modal-title">在线设备</div>
    <div class="modal-sub" id="devSub">—</div>
    <div class="dev-list" id="devList"></div>
    <div class="dev-edit">
      <input id="devNameInput" class="dev-input" maxlength="20" placeholder="本机名称">
      <button class="chip primary" onclick="saveDeviceName()">保存</button>
    </div>
    <div class="modal-btns">
      <button class="chip" style="padding:10px;" onclick="closeModal(document.getElementById('devModal'))">关闭</button>
    </div>
  </div>
</div>

<!-- 确认弹窗 -->
<div class="modal" id="confirmModal">
  <div class="modal-card">
    <div id="confirmText" style="font-size:15px;line-height:1.6;text-align:left;"></div>
    <div class="modal-btns">
      <button class="chip" style="padding:10px;" onclick="closeConfirm(false)">取消</button>
      <button class="chip primary" style="padding:10px;" onclick="closeConfirm(true)">确定</button>
    </div>
  </div>
</div>

<!-- 全屏看图：只有纯黑背景和图片本身，没有任何文字或图标遮挡 -->
<div class="viewer" id="imgViewer">
  <div class="viewer-bg" id="ivBg"></div>
  <div class="viewer-stage" id="ivStage">
    <div class="iv-spin" id="ivSpin"></div>
    <img id="ivPrev" class="iv-side" alt="">
    <img id="ivImg" alt="">
    <img id="ivNext" class="iv-side" alt="">
  </div>
</div>
<!-- 页码胶囊：切换时浮现，1.2 秒无操作自动淡出 -->
<div class="iv-pager" id="ivPager"></div>
<!-- 电脑端左右切换箭头：鼠标移入显示，静止自动淡出 -->
<button class="iv-arrow prev" id="ivArrowPrev" onclick="ivStep(-1)" title="上一张（←）" aria-label="上一张">
  <svg viewBox="0 0 24 24"><path d="M15 5l-7 7 7 7"/></svg>
</button>
<button class="iv-arrow next" id="ivArrowNext" onclick="ivStep(1)" title="下一张（→）" aria-label="下一张">
  <svg viewBox="0 0 24 24"><path d="M9 5l7 7-7 7"/></svg>
</button>

<!-- 长按预览图才出现的底部操作菜单：深色液态玻璃悬空分组面板 -->
<div class="iv-scrim" id="ivScrim" onclick="closeIvSheet()"></div>
<div class="iv-sheet" id="ivSheet">
  <div class="iv-glass" id="ivSheetCard">
    <button class="iv-sheet-btn" onclick="ivSheetForward()">
      <svg viewBox="0 0 24 24"><path d="M14 5h5v5"/><path d="M19 5l-8 8"/><path d="M19 14v4a1.6 1.6 0 0 1-1.6 1.6H6.6A1.6 1.6 0 0 1 5 18V6.6A1.6 1.6 0 0 1 6.6 5h4"/></svg>
      <span>转发</span>
    </button>
    <button class="iv-sheet-btn" onclick="ivSheetSave()">
      <svg viewBox="0 0 24 24"><path d="M12 4v10"/><path d="M7.5 10.5L12 15l4.5-4.5"/><path d="M5 19h14"/></svg>
      <span>保存到相册</span>
    </button>
  </div>
  <button class="iv-glass iv-sheet-cancel" id="ivSheetCancel" onclick="closeIvSheet()">取消</button>
</div>

<!-- 顶栏「⋯ 更多」菜单：与长按菜单同款浅色液态玻璃 -->
<div class="ctx-menu" id="moreMenu"></div>

<!-- 消息右键菜单 -->
<div class="ctx-menu" id="ctxMenu"></div>
<!-- 输入框右键编辑菜单（电脑端） -->
<div class="ctx-menu" id="editMenu"></div>
<!-- 手机端长按横栏 -->
<div class="ctx-bar" id="ctxBar"></div>

<!-- 轻提示 -->
<div class="toast" id="toast" role="status" aria-live="polite"></div>

<script>
  // 刷新/重载时不要让浏览器恢复旧滚动位置：聊天首屏统一由 loadHistory 贴到底部
  try { if ('scrollRestoration' in history) history.scrollRestoration = 'manual'; } catch (err) {}
  // ===== 设备身份：ID / 名称 / 类型（多设备在线同步用）=====
  const urlParams = new URLSearchParams(location.search);
  // Safari 隐私限制或 WebView 禁用存储时退回内存，不能让整个脚本中止初始化。
  function safeGet(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
  function safeSet(key, value) { try { localStorage.setItem(key, value); } catch (e) {} }
  let senderId = urlParams.get('sid') || safeGet('transfer_sender_id');
  if (!senderId) senderId = Math.random().toString(36).slice(2, 10);
  safeSet('transfer_sender_id', senderId);

  function detectDeviceType() {
    const ua = navigator.userAgent || '';
    if (/iPad|Tablet|Android(?!.*Mobile)/i.test(ua) || (/Macintosh/i.test(ua) && navigator.maxTouchPoints > 1)) return 'tablet';
    if (/Android|iPhone|iPod|Mobile/i.test(ua)) return 'phone';
    return 'desktop';
  }
  const deviceType = detectDeviceType();
  const DEFAULT_NAMES = { desktop: '电脑', phone: '手机', tablet: '平板' };
  const dnameFromUrl = urlParams.get('dname');
  let deviceName = safeGet('ft_device_name') || dnameFromUrl || DEFAULT_NAMES[deviceType];
  if (dnameFromUrl) safeSet('ft_device_name', dnameFromUrl);
  const isMobile = deviceType !== 'desktop';
  const isIOS = /iPhone|iPad|iPod/i.test(navigator.userAgent || '')
             || (/Macintosh/i.test(navigator.userAgent || '') && navigator.maxTouchPoints > 1);
  if (isIOS) document.body.classList.add('ios');
  // 桌面端（含 Windows 打包版与桌面浏览器）单独打标：文字气泡放开左键拖选复制、鼠标右键走自定义菜单
  if (deviceType === 'desktop') document.body.classList.add('is-desktop');
  const PAGE_VERSION = '1.6.7';
  (function initQrBtnLabel() {
    const qb = document.getElementById('qrBtn');
    if (!qb) return;
    const label = deviceType === 'desktop' ? '手机扫码连接' : '扫一扫';
    qb.title = label;
    qb.setAttribute('aria-label', label);
  })();

  // 页面版本自检：电脑端 EXE 更新后，旧页面（手机 WebView 常驻）自动刷新到新版本
  let pageVersionChecking = false;
  async function checkPageVersion() {
    if (pageVersionChecking) return;
    pageVersionChecking = true;
    try {
      const res = await fetch('/api/info?page=' + encodeURIComponent(PAGE_VERSION), { cache: 'no-store' });
      if (res.ok) {
        const data = await res.json();
        if (data && data.version && data.version !== PAGE_VERSION) {
          location.reload();
          return;
        }
      }
    } catch (err) {
    } finally {
      pageVersionChecking = false;
    }
  }

  // iOS Safari 弹出软键盘时动态贴紧键盘顶部，防止底部输入胶囊错位
  if (isIOS && window.visualViewport) {
    const syncIOSKeyboard = () => {
      const vv = window.visualViewport;
      const kb = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop));
      document.documentElement.style.setProperty('--kb-offset', kb > 40 ? kb + 'px' : '0px');
    };
    window.visualViewport.addEventListener('resize', syncIOSKeyboard);
    window.visualViewport.addEventListener('scroll', syncIOSKeyboard);
  }

  // 软键盘开关监听：键盘收起时把搜索框/输入框自动失焦，避免聚焦高亮残留
  (function watchSoftKeyboard() {
    let baseH = 0;
    let kbOpen = false;
    const curH = () => Math.round((window.visualViewport && window.visualViewport.height) || window.innerHeight);
    const check = () => {
      const h = curH();
      if (!baseH || h > baseH) baseH = h;
      const open = baseH - h > 120;
      if (open === kbOpen) return;
      kbOpen = open;
      if (!open) {
        const ae = document.activeElement;
        if (ae && (ae.id === 'searchInput' || ae.id === 'msgInput')) {
          try { ae.blur(); } catch (err) {}
        }
      }
    };
    window.addEventListener('resize', check);
    if (window.visualViewport) window.visualViewport.addEventListener('resize', check);
    baseH = curH();
  })();

  const chatBox = document.getElementById('chatBox');
  const msgInput = document.getElementById('msgInput');
  const statusDot = document.getElementById('statusDot');
  const onlineCount = document.getElementById('onlineCount');
  const sendBtn = document.getElementById('sendBtn');
  let ws;

  // ===== 全局状态 =====
  let allMessages = [];
  let selectMode = false;
  let onlineDevices = [];
  const selected = new Set();
  const msgMap = new Map();               // 当前可见视图；历史去重始终以 allMessages 为准
  function hasMessage(id) { return knownMessageIds.has(id) || allMessages.some(m => m.id === id); }

  // 连接 WebSocket（带断线自动重连 + 心跳保活）
  let wsRetry = 0;
  let wsTimer = null;
  let wsPing = null;
  let wsGeneration = 0;
  let wsPulling = false;
  let wsPullAgain = false;
  const knownMessageIds = new Set();  // 消息全量 ID，不以当前筛选视图的 msgMap 判断去重

  function lastSeq() {
    let max = 0;
    allMessages.forEach(m => { const s = Number(m.seq || 0); if (s > max) max = s; });
    return max;
  }

  function sendRegister() {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    try {
      ws.send(JSON.stringify({
        type: 'register',
        device_id: senderId,
        device_name: deviceName,
        device_type: deviceType,
        last_seq: lastSeq()
      }));
    } catch (e) {}
  }

  function connectWS() {
    clearTimeout(wsTimer);
    wsTimer = null;
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    const generation = ++wsGeneration;
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    let socket;
    try {
      socket = new WebSocket(`${proto}//${location.host}/ws`);
      ws = socket;
    } catch (err) {
      wsTimer = setTimeout(connectWS, 2000);
      return;
    }
    socket.onopen = () => {
      if (generation !== wsGeneration || socket !== ws) return;
      statusDot.classList.remove('offline');
      onlineCount.textContent = '连接中';
      wsRetry = 0;
      sendRegister();          // 连上立刻注册，服务端据此广播在线设备表
      pullMissed();            // 前台断网恢复也主动补齐离线消息，不等下次切后台
      checkPageVersion();      // 电脑端更新过 EXE 时自动刷新旧页面
      syncBackgroundFromServer();   // 断线期间背景可能被其他设备改过，重连后对齐
      clearInterval(wsPing);
      wsPing = setInterval(() => {
        if (socket === ws && socket.readyState === WebSocket.OPEN) {
          try { socket.send(JSON.stringify({ type: 'ping' })); } catch (err) {}
        }
      }, 20000);
    };
    socket.onclose = () => {
      if (generation !== wsGeneration || socket !== ws) return;
      ws = null;
      statusDot.classList.add('offline');
      onlineDevices = [];
      onlineCount.textContent = '连接已断开';
      onlineCount.setAttribute('aria-label', '连接已断开，正在重连');
      clearInterval(wsPing);
      if (wsTimer) return;
      wsRetry = Math.min(wsRetry + 1, 5);
      wsTimer = setTimeout(connectWS, 800 * wsRetry);
    };
    socket.onerror = () => { try { socket.close(); } catch (err) {} };
    socket.onmessage = (e) => {
      if (generation !== wsGeneration || socket !== ws) return;
      let msg;
      try { msg = JSON.parse(e.data); } catch (err) { return; }
      applyMsgDims(msg);
      if (msg.type === 'online_devices') { renderDevices(msg.devices || []); return; }
      if (msg.type === 'background') {
        if (msg.sender_id && msg.sender_id === senderId) return;   // 自己刚改过，本地已应用
        syncBackgroundFromServer();
        return;
      }
      chatBox.querySelectorAll('.chat-state').forEach(el => el.remove());
      if (msg.type === 'clear') {
        allMessages = [];
        knownMessageIds.clear();
        msgMap.clear();
        renderCurrentView();
        return;
      }
      if (msg.type === 'ping') return;
      if (msg.type === 'delete') { removeMessage(msg.id); return; }
      if (msg.type === 'delete_batch') { (msg.ids || []).forEach(removeMessage); return; }
      if (msg.type === 'star') { setStarred(msg.id, !!msg.starred); return; }
      if (!msg.id) return;
      chatBox.querySelectorAll('.chat-state').forEach(el => el.remove());
      if (hasMessage(msg.id)) return;                       // 当前筛选视图也会清空 msgMap，不能只按 DOM 去重
      const tmp = msg.client_id
        ? allMessages.find(m => m._pending && m.client_id === msg.client_id)
        : null;
      if (tmp) { finalizePending(tmp.id, msg); return; }    // 替换临时气泡，不重复渲染
      allMessages.push(msg);
      knownMessageIds.add(msg.id);
      allMessages.forEach(m => { if (m._pending) knownMessageIds.add(m.id); });
      // 不管手机当前停在聊天、搜索还是收藏页，新文件都立刻后台接收，保持“拖进来就能点”的无感体验
      maybeAutoReceive(msg);
      if (searchState.open) scheduleRenderSearchResults();
      else {
        // 自己发出的消息 / 刚点过发送：无论软键盘是否把聊天区压矮，都必须滚到底让人看到
        const ownMsg = !!(msg.sender_id && msg.sender_id === senderId);
        const forced = ownMsg || forceFollowNext;
        if (forced) forceFollowNext = false;
        renderMessage(msg, true, ownMsg || isNearBottom(), true, forced);
      }
    };
  }

  function showChatState(text, retry) {
    chatBox.querySelectorAll('.chat-state').forEach(el => el.remove());
    if (!text || chatBox.querySelector('.msg-wrap')) return;
    const state = document.createElement('div');
    state.className = 'chat-state';
    const label = document.createElement('div');
    label.textContent = text;
    state.appendChild(label);
    if (retry) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = '重新加载';
      button.onclick = () => { button.disabled = true; loadHistory(false); };
      state.appendChild(button);
    }
    chatBox.appendChild(state);
  }

  // 服务端算好的图片宽高（历史 / 新消息都带）：同步到本地字段，供气泡首屏占位和看图使用
  function applyMsgDims(m) {
    if (!m || m.type !== 'image') return;
    if (!(m._nw > 0) && m.nw > 0) m._nw = m.nw;
    if (!(m._nh > 0) && m.nh > 0) m._nh = m.nh;
  }

  // 全量加载历史（启动时）
  // 首次冷启动微信式自上而下入场：布尔锁确保整个会话严格只播放一次，切回前台/静默刷新绝不重播
  // 首次冷启动消息流轻入场：只对 .chat 播放一次（280ms），外壳零隐藏零白屏，切回前台/静默刷新绝不重播
  let appIntroPlayed = false;
  let appIntroTimer = null;
  function playAppIntro() {
  if (appIntroPlayed) return;
  appIntroPlayed = true;
  document.body.classList.add('app-entering');
  clearTimeout(appIntroTimer);
  appIntroTimer = setTimeout(() => {
  appIntroTimer = null;
  document.body.classList.remove('app-entering');
  }, 300);
  }

  async function loadHistory(silent) {
  let list = [];
  try {
  const res = await fetch('/api/history');
  if (!res.ok) throw new Error('HTTP ' + res.status);
  list = await res.json();
  if (!Array.isArray(list)) throw new Error('invalid history');
  } catch (err) {
  // 拉取失败时保留现有内容，不要把界面清空。
  if (!allMessages.length) showChatState('消息加载失败，请检查电脑连接', true);
  if (!silent) appIntroPlayed = true;
  return;
  }
  // 请求途中可能已收到 WS 新消息，合并去重，不能被旧快照覆盖。
  const pending = allMessages.filter(m => m._pending);
  const merged = new Map();
  list.concat(allMessages.filter(m => !m._pending)).forEach(m => {
  if (m && m.id) merged.set(m.id, m);
  });
  allMessages = Array.from(merged.values()).concat(pending);
  allMessages.forEach(m => { applyMsgDims(m); if (m && m.id) knownMessageIds.add(m.id); });
  renderCurrentView();
  if (!chatBox.classList.contains('content-in')) chatBox.classList.add('content-in');
  if (!searchState.open) {
  if (!silent) {
  // 首屏进入：强制贴底到布局稳定（懒加载图片/解码期间也不允许滚动位置漂到中间）
  startBottomPin(1800);
  scrollToBottom(false);
  } else if (isNearBottom()) {
  startBottomPin(900);
  scrollToBottom(false);
  }
  }
  // 历史不全量下载：只自动接收最近几条，避免几十张历史截图/文件把新文件带宽抢光
  autoReceiveRecent(AUTO_RECENT_COUNT);
  if (!silent) playAppIntro();
  }

  // 增量补拉：熄屏 / 断线回来，只取最后一条消息之后的新内容，按 msg.id 去重
  async function pullMissed() {
    if (wsPulling) { wsPullAgain = true; return; }
    wsPulling = true;
    try {
      const res = await fetch('/api/history?after_seq=' + lastSeq());
      if (!res.ok) return;
      const list = await res.json();
      if (!Array.isArray(list)) return;
      let added = 0;
      const follow = !searchState.open && isNearBottom();
      list.forEach(m => {
        if (!m || !m.id) return;
        applyMsgDims(m);
        knownMessageIds.add(m.id);
        if (allMessages.some(item => item.id === m.id)) return;
        allMessages.push(m);
        // 搜索/收藏页打开时也要自动接收新文件（否则要等回到聊天才下载）
        if (searchState.open) maybeAutoReceive(m);
        if (!searchState.open) renderMessage(m, false, follow, true);
        added++;
      });
      if (added) {
        chatBox.querySelectorAll('.chat-state').forEach(el => el.remove());
        if (searchState.open) scheduleRenderSearchResults();
        else if (follow) scrollToBottom(false);
      }
    } catch (err) {
    } finally {
      wsPulling = false;
      if (wsPullAgain) { wsPullAgain = false; pullMissed(); }
    }
  }

  // 手机 App 分享上传后调用，确保新消息立刻出现
  window.__reloadHistory = function () { return loadHistory(true); };

  function renderAll() {
    renderCurrentView();
  }

  function isNearBottom() {
    return chatBox.scrollHeight - chatBox.scrollTop - chatBox.clientHeight < 140;
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
  }

  function linkify(text) {
    const safe = escapeHtml(text);
    return safe.replace(/(https?:\/\/[^\s]+)/g, '<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>');
  }

  function formatSize(bytes) {
    if (!bytes || bytes < 1024) return (bytes || 0) + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    if (bytes < 1024 * 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + ' MB';
    return (bytes / 1024 / 1024 / 1024).toFixed(2) + ' GB';
  }

  // ===== 桌面端增强：原生拖拽、剪贴板、打开文件夹 =====
  const isDesktop = /Windows NT/.test(navigator.userAgent);

  function hasDesktopApi() {
    return !!(window.pywebview && window.pywebview.api);
  }

  function hasAndroidBridge() {
    return !!(window.Android && typeof window.Android.receiveFile === 'function');
  }

  function toast(text) {
    const el = document.getElementById('toast');
    el.textContent = text;
    el.classList.remove('show');
    void el.offsetWidth;              // 重新触发入场动画
    el.classList.add('show');
    clearTimeout(el._timer);
    el._timer = setTimeout(() => { el.classList.remove('show'); }, 1600);
  }

  // ===== 弹窗：Web Animations API，「从哪来、回哪去」=====
  const MODAL_EASE = 'cubic-bezier(0.34, 1.56, 0.64, 1)';

  // 等动画结束：正常等 anim.finished；万一动画被系统禁用或回调丢失，超时后也照常往下走，
  // 保证界面绝不会卡在半路。
  function waitAnim(anim, ms) {
    if (!anim || !anim.finished) return Promise.resolve();
    return Promise.race([
      anim.finished.catch(() => {}),
      new Promise(r => setTimeout(r, (ms || 300) + 120))
    ]);
  }

  // 根据被点击按钮的坐标，动态决定弹窗从哪个方向长出来
  function setOriginFromTrigger(card, trigger) {
    if (!card || !trigger || !trigger.getBoundingClientRect) return;
    const r = trigger.getBoundingClientRect();
    const c = card.getBoundingClientRect();
    if (!c.width || !c.height) return;
    const ox = Math.max(0, Math.min(100, ((r.left + r.width / 2) - c.left) / c.width * 100));
    const oy = Math.max(0, Math.min(100, ((r.top + r.height / 2) - c.top) / c.height * 100));
    card.style.transformOrigin = `${ox}% ${oy}%`;
  }

  function openModal(modal, trigger) {
    if (!modal || modal._busy) return;
    modal.classList.add('open');
    const card = modal.querySelector('.modal-card');
    setOriginFromTrigger(card, trigger);
    modal.style.opacity = '1';
    modal.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200, easing: MODAL_EASE });
    if (card) {
      card.animate([{ transform: 'scale(0.86)', opacity: 0 }, { transform: 'scale(1)', opacity: 1 }],
                   { duration: 320, easing: MODAL_EASE });
    }
  }

  // 关闭：反向缩小淡出回触发点，动画播完才隐藏 DOM
  function closeModal(modal) {
    if (!modal || !modal.classList.contains('open') || modal._busy) return Promise.resolve();
    modal._busy = true;
    const card = modal.querySelector('.modal-card');
    modal.style.opacity = '0';
    const a1 = modal.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 200, easing: MODAL_EASE });
    const a2 = card
      ? card.animate([{ transform: 'scale(1)', opacity: 1 }, { transform: 'scale(0.86)', opacity: 0 }],
                     { duration: 200, easing: MODAL_EASE })
      : null;
    return Promise.all([waitAnim(a1, 200), waitAnim(a2, 200)])
      .then(() => {
        modal.classList.remove('open');
        modal.style.opacity = '';
        modal._busy = false;
      });
  }

  // 自定义确认弹窗
  let confirmCb = null;
  function askConfirm(text, trigger) {
    return new Promise(resolve => {
      document.getElementById('confirmText').textContent = text;
      openModal(document.getElementById('confirmModal'), trigger);
      confirmCb = resolve;
    });
  }
  function closeConfirm(ok) {
    closeModal(document.getElementById('confirmModal'));
    if (confirmCb) { const cb = confirmCb; confirmCb = null; cb(ok); }
  }

  // ===== 在线设备：左上角台数 + 列表 + 改名 =====
  const TYPE_LABEL = { desktop: '电脑', phone: '手机', tablet: '平板', unknown: '设备' };

  function deviceIcon(type) {
    if (type === 'phone') {
      return '<svg viewBox="0 0 24 24"><rect x="7" y="2.5" width="10" height="19" rx="2.4"/><path d="M11 18.5h2"/></svg>';
    }
    if (type === 'tablet') {
      return '<svg viewBox="0 0 24 24"><rect x="4" y="2.5" width="16" height="19" rx="2.4"/><path d="M11 18.5h2"/></svg>';
    }
    return '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8"/><path d="M12 16v4"/></svg>';
  }

  function renderDevices(list) {
    onlineDevices = Array.isArray(list) ? list : [];
    onlineCount.textContent = onlineDevices.length ? `${onlineDevices.length}台` : '未连接';

    const box = document.getElementById('devList');
    const sub = document.getElementById('devSub');
    if (sub) sub.textContent = onlineDevices.length ? `当前共 ${onlineDevices.length} 台设备在线` : '—';
    if (!box) return;
    box.innerHTML = '';
    if (!onlineDevices.length) {
      const empty = document.createElement('div');
      empty.className = 'dev-empty';
      empty.textContent = '暂时没有设备在线';
      box.appendChild(empty);
      return;
    }
    onlineCount.setAttribute('aria-label', onlineDevices.length ? `${onlineDevices.length} 台设备在线` : '未连接');
    onlineDevices.forEach(d => {
      const me = d.device_id === senderId;
      const item = document.createElement('div');
      item.className = 'dev-item' + (me ? ' me' : '');
      const ico = document.createElement('div');
      ico.className = 'dev-ico';
      ico.innerHTML = deviceIcon(d.device_type);
      const name = document.createElement('div');
      name.className = 'dev-name';
      name.textContent = d.device_name || '未知设备';
      const tag = document.createElement('div');
      tag.className = 'dev-tag';
      tag.textContent = (me ? '本机 · ' : '') + (TYPE_LABEL[d.device_type] || '设备');
      item.appendChild(ico);
      item.appendChild(name);
      item.appendChild(tag);
      box.appendChild(item);
    });
  }

  function showDevices(trigger) {
    const input = document.getElementById('devNameInput');
    if (input) input.value = deviceName;
    renderDevices(onlineDevices);
    openModal(document.getElementById('devModal'), trigger);
  }

  function saveDeviceName() {
    const input = document.getElementById('devNameInput');
    const v = (input ? input.value : '').trim();
    if (!v) { toast('名称不能为空'); return; }
    deviceName = v.slice(0, 20);
    try { localStorage.setItem('ft_device_name', deviceName); } catch (e) {}
    if (hasAndroidBridge() && typeof window.Android.setDeviceName === 'function') {
      try { window.Android.setDeviceName(deviceName); } catch (e) {}
    }
    sendRegister();
    renderCurrentView();
    toast('已修改设备名');
  }

  // ===== 电脑端：复制文件到剪贴板 / 打开文件夹 / 另存为 =====
  function copyFiles(names) {
    if (!hasDesktopApi()) { toast('手机端请用「转发」'); return; }
    window.pywebview.api.copy_files(names).then(r => {
      toast(r && r.ok ? '已复制文件，切到微信按 Ctrl+V 即可发送' : '复制失败');
    });
  }

  // 电脑端：把图片内容（位图）复制到系统剪贴板，可直接粘进微信/Word/画图
  function copyImage(msg) {
    if (!msg || !msg.saved_name) return;
    if (!hasDesktopApi() || !window.pywebview.api.copy_image) { toast('当前环境不支持复制图片'); return; }
    window.pywebview.api.copy_image(msg.saved_name).then(r => {
      toast(r && r.ok ? '已复制图片' : '复制图片失败');
    }).catch(() => toast('复制图片失败'));
  }

  function openFolder(savedName) {
    if (!hasDesktopApi()) { toast('文件保存在电脑端 ReceivedFiles 文件夹'); return; }
    window.pywebview.api.open_folder(savedName);
  }

  // 手机端：打开系统文件管理器，定位到 LinkDrop 保存目录
  function openFileLocation(msg) {
    if (hasAndroidBridge() && typeof window.Android.openFileLocation === 'function') {
      try { window.Android.openFileLocation(msg.saved_name || '', msg.filename || '', mediaKind(msg)); return; } catch (err) {}
    }
    toast('当前环境不支持打开文件地址');
  }

  // 另存为：手机端走原生保存，电脑端走浏览器下载
  function saveAs(msg) {
    if (hasAndroidBridge() && typeof window.Android.saveFile === 'function') {
      try {
        window.Android.saveFile(msg.saved_name, msg.filename || '', mediaKind(msg));
        return;
      } catch (err) {}
    }
    const a = document.createElement('a');
    a.href = `/files/${encodeURIComponent(msg.saved_name)}?name=${encodeURIComponent(msg.filename)}`;
    a.download = msg.filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  // ===== 手机端：收到即原名直存到系统公共目录 =====
  // 图片/视频 → 相册 Pictures/LinkDrop；其他 → Download/LinkDrop
  const AUTO_LIMIT = 200 * 1024 * 1024;   // 超过 200MB 不后台自动拉取
  const AUTO_RECENT_COUNT = 5;            // 打开 App 时只自动接收最近几条，避免历史文件把带宽和下载通道占满
  const recvInFlight = new Set();
  const recvWantOpen = new Set();         // 自动接收途中用户点了它：下完立刻打开
  const autoRecvTried = new Set();        // 本次会话已尝试过自动接收的消息，防止重绘反复排队

  function mediaKind(msg) {
    if (msg.type === 'image') return 'image';
    const ext = (String(msg.filename || '').split('.').pop() || '').toLowerCase();
    if (['mp4', 'webm', 'mov', 'mkv', 'avi', 'm4v'].includes(ext)) return 'video';
    return 'file';
  }

  // 同步问原生层：公共目录里这份文件是否已经存在（存在即视为已就绪）
  function publicUri(msg) {
    if (!hasAndroidBridge() || typeof window.Android.hasPublic !== 'function') return '';
    try { return window.Android.hasPublic(msg.id || '', msg.filename || '', mediaKind(msg), msg.size || 0) || ''; } catch (e) { return ''; }
  }

  function recvBar(id) {
    const wrap = chatBox.querySelector(`.msg-wrap[data-id="${id}"]`);
    if (!wrap) return null;
    let box = wrap.querySelector('.recv-bar');
    if (!box) {
      const row = wrap.querySelector('.msg-row') || wrap;
      box = document.createElement('div');
      box.className = 'recv-bar';
      const fill = document.createElement('div');
      fill.className = 'recv-fill';
      box.appendChild(fill);
      row.appendChild(box);
    }
    return box;
  }

  function recvBarSet(id, pct) {
    const box = recvBar(id);
    if (box) box.querySelector('.recv-fill').style.width = Math.max(0, Math.min(100, pct)) + '%';
  }

  // 传输结束：进度条和提示一起消失，气泡上不留任何常驻文案
  function recvClear(id) {
    const wrap = chatBox.querySelector(`.msg-wrap[data-id="${id}"]`);
    if (!wrap) return;
    wrap.querySelectorAll('.recv-bar, .recv-hint').forEach(el => el.remove());
  }

  function recvHint(id, text, isErr) {
    const wrap = chatBox.querySelector(`.msg-wrap[data-id="${id}"]`);
    if (!wrap) return;
    let h = wrap.querySelector('.recv-hint');
    if (!h) {
      h = document.createElement('div');
      h.className = 'recv-hint' + (isErr ? ' err' : '');
      (wrap.querySelector('.msg-row') || wrap).appendChild(h);
    }
    h.textContent = text;
    h.onclick = (e) => {
      e.stopPropagation();
      const m = msgMap.get(id);
      if (!m) return;
      h.remove();
      startReceive(m, false);
    };
  }

  function startReceive(msg, thenOpen) {
    if (!hasAndroidBridge() || typeof window.Android.receiveFile !== 'function') return;
    if (!msg || !msg.saved_name || msg._pending) return;
    if (recvInFlight.has(msg.id)) {
      // 已经在自动接收：用户这时点了它，就记下来，下完立即打开，不再重复下载
      if (thenOpen) recvWantOpen.add(msg.id);
      return;
    }
    recvInFlight.add(msg.id);
    recvBarSet(msg.id, 0);
    try {
      window.Android.receiveFile(msg.id, msg.saved_name, msg.filename || '',
                                 mediaKind(msg), !!thenOpen);
    } catch (err) {
      recvInFlight.delete(msg.id);
      recvWantOpen.delete(msg.id);
      recvClear(msg.id);
      recvHint(msg.id, '接收失败 · 点击重试', true);
    }
  }

  // 历史记录加载 / 新消息到达时：公共目录已有就跳过，否则按体积决定自动拉还是等点击
  function maybeAutoReceive(msg) {
    if (!hasAndroidBridge()) return;
    if (!msg || !msg.saved_name || msg._pending) return;
    if (msg.type === 'text') return;
    if (msg.sender_id === senderId) return;             // 本机自己发的不用再存一遍
    if (autoRecvTried.has(msg.id)) return;              // 本次会话只自动尝试一次，重绘不再重复排队
    autoRecvTried.add(msg.id);
    if (publicUri(msg)) return;                         // 公共目录里已经有了
    if ((msg.size || 0) > AUTO_LIMIT) {
      recvHint(msg.id, '文件较大 · 点击接收', false);
      return;
    }
    startReceive(msg, false);
  }

  // 首次/重新加载历史时：只自动拉最近几条消息，历史里更早的文件按需点击下载，避免下载风暴
  function autoReceiveRecent(limit) {
    if (!hasAndroidBridge()) return;
    const n = limit || AUTO_RECENT_COUNT;
    const incoming = allMessages.filter(m =>
      m && !m._pending && m.saved_name && m.type !== 'text' && m.sender_id !== senderId);
    incoming.slice(-n).forEach(m => maybeAutoReceive(m));
  }

  window.__onRecvProgress = function (id, pct) { recvBarSet(id, pct); };

  window.__onRecvDone = function (id, ok, uri) {
    recvInFlight.delete(id);
    recvClear(id);
    const msg = msgMap.get(id) || allMessages.find(m => m && String(m.id) === String(id));
    if (ok) {
      if (msg) msg._localUri = uri;
      if (recvWantOpen.delete(id) && msg) {
        // 点它时还在自动接收 → 下完直接拉起系统打开，用户无感
        setTimeout(() => { try { openWithSystem(msg); } catch (err) {} }, 40);
      }
    } else {
      recvWantOpen.delete(id);
      const reason = String(uri || '').trim();
      recvHint(id, (reason || '打开失败') + ' · 点击重试', true);
    }
  };

  // ===== 点击即用系统程序打开（只有图片走应用内全屏预览）=====
  function openWithSystem(msg) {
    if (!msg || !msg.saved_name) return;
    if (hasDesktopApi()) {
      window.pywebview.api.open_file(msg.saved_name).then(ok => {
        if (ok === false) toast('文件不存在或无法打开');
      }).catch(() => toast('打开失败'));
      return;
    }
    if (hasAndroidBridge()) {
      // 三级优先级：第一级本机原文件 / 第二级公共目录已接收 → 直接秒开，绝不出进度条
      if (typeof window.Android.openFile === 'function') {
        let level = '';
        try {
          level = window.Android.openFile(msg.id, msg.saved_name,
                                          msg.filename || '', mediaKind(msg), msg.size || 0) || '';
        } catch (err) {
          toast('打开手机文件失败，请更新 App 后重试');
          return;
        }
        if (level === 'local' || level === 'public') return;
      }
      // 第三级兜底：原文件没了 / 权限失效 / 超 200MB 大文件，卡片内走进度条，下完自动打开
      startReceive(msg, true);
      return;
    }
    saveAs(msg);   // 普通浏览器里直接下载
  }

  // ===== 全屏看图：常驻预览层 + 纯 transform / opacity 动画 + 左右切图 =====
  // 预览层和三张 <img> 一直挂在 DOM 里（平时 visibility:hidden），不创建任何临时飞行层，
  // 所以不会出现"飞完再替换"那一瞬间的闪烁割裂。
  const IV_EASE = 'cubic-bezier(0.28, 0.84, 0.42, 1)';      // 切图 / 浮层辅动画
  const IV_EXIT_EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';     // 切图 / 浮层：自然减速拖尾
  const IV_OPEN_MS = 250;        // 打开预览：临界阻尼弹簧（提速 ~17%，保持 c(0.5)=0.792 严格无超调）
  const IV_OPEN_BG_MS = 150;     // 打开预览：快入黑底（75ms 压暗 83.5%，杜绝双层 UI 透出）
  const IV_EXIT_MS = 220;        // 关闭预览：临界阻尼弹簧（提速 ~18.5%，零延迟利落起飞 + 精准吸附气泡）
  const IV_EXIT_BG_MS = 220;     // 关闭预览：Cosine S 曲线与回缩同步收净，绝不提前露底悬空
  const IV_SWIPE_MS = 260;
  const IV_GAP = 16;              // 相邻图片之间的黑色间隔
  const IV_AXIS_LOCK = 8;         // 移动超过 8px 立刻锁定本次手势轴向
  const IV_COMMIT = 0.25;         // 滑动超过屏宽 25% 切图
  const IV_FLICK_V = 0.45;        // 快速轻扫：px/ms

  let ivMsg = null;
  let ivSource = null;        // 当前正在看的那张图对应的气泡缩略图
  let ivBase = null;          // 预览图 object-fit:contain 下的真实内容矩形
  let ivAnimating = false;    // 防连点锁
  let ivClosing = false;      // 正在退出：立即锁死箭头与页码，绝不再弹出
  let ivScale = 1, ivTx = 0, ivTy = 0;
  let ivPull = 0;
  let ivSwiping = false;      // 系统侧滑返回进行中
  let ivRaf = 0;
  let ivGesture = null;       // touchmove 只记录坐标，rAF 里再统一写样式
  let ivList = [];            // 当前列表里所有图片消息
  let ivIndex = 0;
  let ivTrack = 0;            // 左右切图的跟手位移
  let ivPagerTimer = null;
  let ivPagerGen = 0;
  let ivArrowTimer = null;
  let ivFlyAbort = null;      // 当前飞行动画中止句柄（用于单击零延迟启动后的双击无缝接管）
  let ivCloseAbortFn = null;  // 当前可中止退出会话的取消回调
  let ivPreCloseScale = 1;    // 触发退出前的缩放倍率，用于双击中止后决定放大 2x 还是还原 1x
  let ivChromeTimer = null;   // 悬浮顶栏/输入栏恢复过渡收尾计时器

  const ivViewer = () => document.getElementById('imgViewer');
  const ivImgEl = () => document.getElementById('ivImg');
  const ivPrevEl = () => document.getElementById('ivPrev');
  const ivNextEl = () => document.getElementById('ivNext');
  const ivBgEl = () => document.getElementById('ivBg');
  const ivPagerEl = () => document.getElementById('ivPager');

  // 通知原生层：状态栏 240ms 淡出 / 淡入。必须和开图、关图在同一帧触发。
  function setViewerMode(on) {
    if (hasAndroidBridge() && typeof window.Android.setViewerMode === 'function') {
      try { window.Android.setViewerMode(on); } catch (err) {}
    }
  }

  // 单源震动：500ms 防抖锁，保证从按下到弹出菜单全程只震 1 次
  let lastHapticTime = 0;
  function haptic() {
    const now = Date.now();
    if (now - lastHapticTime < 500) return;
    lastHapticTime = now;
    if (hasAndroidBridge() && typeof window.Android.haptic === 'function') {
      try { window.Android.haptic(); return; } catch (err) {}
    }
    if (navigator.vibrate) { try { navigator.vibrate(10); } catch (err) {} }
  }

  // 按 naturalWidth / naturalHeight 算出 object-fit: contain 下图片真实渲染的内容矩形。
  // 注意不是整个容器矩形——否则落回气泡时最后一帧会有肉眼可见的"咔哒"跳变。
  // 取看图舞台的真实尺寸：比 window.innerWidth/innerHeight 可靠，避免视口被撑大时把图算大
  function ivViewport() {
    const stage = document.getElementById('ivStage');
    const r = stage && stage.getBoundingClientRect();
    return {
      w: (r && r.width) || window.innerWidth,
      h: (r && r.height) || window.innerHeight
    };
  }

  function ivContentRect(nw, nh) {
    const vp = ivViewport();
    const vw = vp.w, vh = vp.h;
    // 电脑端与手机端统一 contain：按原比例完整贴合窗口/屏幕，绝不裁剪、绝不变形（电脑黑底铺满小窗口，多余方向留黑）
    const k = Math.min(vw / nw, vh / nh);
    const w = nw * k, h = nh * k;
    return { left: (vw - w) / 2, top: (vh - h) / 2, width: w, height: h };
  }

  function ivTransform(tx, ty, s) {
    return `translate3d(${tx}px, ${ty}px, 0) scale(${s})`;
  }

  // 解析 cubic-bezier 生成 JS 缓动函数（rAF 手写共享元素过渡用，微信式 ease-out）
  function ivMakeEase(x1, y1, x2, y2) {
    const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
    const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
    const sx = (t) => ((ax * t + bx) * t + cx) * t;
    const sy = (t) => ((ay * t + by) * t + cy) * t;
    const dx = (t) => (3 * ax * t + 2 * bx) * t + cx;
    return function(x) {
      if (x <= 0) return 0;
      if (x >= 1) return 1;
      let t = x;
      for (let i = 0; i < 8; i++) {
        const err = sx(t) - x;
        if (Math.abs(err) < 1e-5) break;
        const d = dx(t);
        if (Math.abs(d) < 1e-6) break;
        const nt = t - err / d;
        if (nt < 0 || nt > 1) break;
        t = nt;
      }
      if (sx(t) < x - 1e-4 || sx(t) > x + 1e-4) {
        let lo = 0, hi = 1;
        t = x;
        for (let i = 0; i < 20; i++) {
          const v = sx(t);
          if (Math.abs(v - x) < 1e-5) break;
          if (v < x) lo = t; else hi = t;
          t = (lo + hi) / 2;
        }
      }
      return sy(t);
    };
  }
  // 归一化无超调临界阻尼弹簧（damping ratio ≈ 1，带初始响应冲量 v0）：
  // f(0)=0、f(1)=1、导数恒正无超调，兼具原生看图的快响应起势与阻尼贴合手感
  function ivMakeSpring(omega, v0) {
  const a = omega - v0;
  const denom = 1 - (1 + a) * Math.exp(-omega);
  return function(t) {
  if (t <= 0) return 0;
  if (t >= 1) return 1;
  return (1 - (1 + a * t) * Math.exp(-omega * t)) / denom;
  };
  }
  const ivOpenCurve = ivMakeSpring(4.8, 1.6);
  const ivCloseCurve = ivMakeSpring(4.5, 2.0);
  const ivOpenBgCurve = (p) => (p <= 0 ? 0 : p >= 1 ? 1 : 1 - Math.pow(1 - p, 2.6));
  const ivCloseBgCurve = (p) => (p <= 0 ? 0 : p >= 1 ? 1 : 0.5 - 0.5 * Math.cos(Math.PI * p));

  // 读取气泡缩略图的真实视觉圆角，供飞行起止帧按 1/scale 等效映射消除末帧直角→圆角跳变
  function ivThumbRadius(el) {
  if (!el) return 0;
  let r = 0;
  try {
  const r1 = parseFloat(getComputedStyle(el).borderTopLeftRadius) || 0;
  const box = el.closest && el.closest('.img-bubble');
  const r2 = box ? (parseFloat(getComputedStyle(box).borderTopLeftRadius) || 0) : 0;
  r = Math.max(r1, r2);
  } catch (err) {}
  return Math.min(24, Math.max(0, r));
  }

  // 控制聊天页悬浮顶栏/输入栏/回底按钮在看图期间隐退，退出落地同帧 105ms 轻盈恢复
  function setViewerChromeHidden(hidden) {
  clearTimeout(ivChromeTimer);
  ivChromeTimer = null;
  if (hidden) {
  document.body.classList.remove('viewer-chrome-restoring');
  document.body.classList.add('viewer-chrome-hidden');
  return;
  }
  document.body.classList.add('viewer-chrome-restoring');
  document.body.classList.remove('viewer-chrome-hidden');
  ivChromeTimer = setTimeout(() => {
  ivChromeTimer = null;
  document.body.classList.remove('viewer-chrome-restoring');
  }, 115);
  }

  // 共享元素过渡引擎（微信式临界阻尼弹簧）：
  // 主图固定在 contain 基准框，全程仅写 translate3d + 单一等比 scale（宽高比恒等于原图），
  // 协同插值黑底透明度与小尺寸端等效圆角；支持实时追踪目标矩形与中途无缝中止（双击接管）。
  function ivFly(el, base, from, targetFn, opts) {
  return new Promise(resolve => {
  const duration = opts.duration || IV_OPEN_MS;
  const bgDuration = opts.bgDuration || duration;
  const curve = opts.curve || ivOpenCurve;
  const bgCurve = opts.bgCurve || curve;
  const bgFrom = opts.bgFrom != null ? opts.bgFrom : 1;
  const bgTo = opts.bgTo != null ? opts.bgTo : 1;
  const rFrom = opts.radiusFrom || 0;
  const rTo = opts.radiusTo || 0;
  const radiusMode = opts.radiusMode || 'close';
  const imgOpFrom = opts.imgOpacityFrom != null ? opts.imgOpacityFrom : 1;
  const imgOpTo = opts.imgOpacityTo != null ? opts.imgOpacityTo : 1;
  const bg = ivBgEl();
  const baseCx = base.left + base.width / 2;
  const baseCy = base.top + base.height / 2;
  let t0 = 0;
  let done = false;
  let raf = 0;
  let timeoutId = 0;
  const abortSelf = () => {
  if (done) return;
  done = true;
  if (raf) { cancelAnimationFrame(raf); raf = 0; }
  clearTimeout(timeoutId);
  if (ivFlyAbort === abortSelf) ivFlyAbort = null;
  resolve({ aborted: true });
  };
  ivFlyAbort = abortSelf;
  const finish = () => {
  if (done) return;
  done = true;
  if (raf) { cancelAnimationFrame(raf); raf = 0; }
  clearTimeout(timeoutId);
  if (ivFlyAbort === abortSelf) ivFlyAbort = null;
  resolve({ aborted: false });
  };
  const write = (e, eb) => {
  let tgt;
  try { tgt = targetFn(); } catch (err) { tgt = { cx: from.cx, cy: from.cy, w: from.w }; }
  const cx = from.cx + (tgt.cx - from.cx) * e;
  const cy = from.cy + (tgt.cy - from.cy) * e;
  const w = from.w + (tgt.w - from.w) * e;
  const s = base.width > 0 ? w / base.width : 1;
  el.style.transform = ivTransform(cx - baseCx, cy - baseCy, s);
  if (rFrom > 0 || rTo > 0) {
  let vr = 0;
  if (radiusMode === 'open') {
  vr = rFrom * Math.max(0, 1 - Math.min(1, e * 1.65));
  } else {
  const rp = e > 0.35 ? (e - 0.35) / 0.65 : 0;
  vr = rFrom + (rTo - rFrom) * rp;
  }
  el.style.borderRadius = vr > 0.25 ? (vr / Math.max(0.05, s)).toFixed(2) + 'px' : '0px';
  }
  if (imgOpFrom !== imgOpTo) {
  el.style.opacity = String(imgOpFrom + (imgOpTo - imgOpFrom) * e);
  }
  if (bg) bg.style.opacity = String(bgFrom + (bgTo - bgFrom) * eb);
  };
  const step = (now) => {
  if (done) return;
  const elapsed = Math.max(0, now - t0);
  const p = Math.min(1, elapsed / duration);
  const pb = Math.min(1, elapsed / bgDuration);
  write(curve(p), bgCurve(pb));
  if (p >= 1 && pb >= 1) {
  // 终点帧先上屏，下一帧再交接缩略图/收起预览层，确保末帧 0 错位
  raf = requestAnimationFrame(finish);
  return;
  }
  raf = requestAnimationFrame(step);
  };
  // 同步写入起始状态，首个 rAF 记录精确起点时钟并确保首帧严格落在起飞位置
  write(0, 0);
  raf = requestAnimationFrame((now) => {
  if (done) return;
  t0 = now;
  write(0, 0);
  raf = requestAnimationFrame(step);
  });
  timeoutId = setTimeout(() => { write(1, 1); finish(); }, duration + bgDuration + 700);
  });
  }

  // 两个矩形之间换算成纯 transform：中心点差值 + 等比缩放
  function ivDelta(fromRect, toRect) {
    return {
      dx: (fromRect.left + fromRect.width / 2) - (toRect.left + toRect.width / 2),
      dy: (fromRect.top + fromRect.height / 2) - (toRect.top + toRect.height / 2),
      s: toRect.width ? fromRect.width / toRect.width : 1
    };
  }

  // 当前消息在它所属列表里的气泡缩略图（可能已被删 / 还没渲染）
  function ivThumbOf(msg) {
  if (!msg) return null;
  const scope = ivScope || document;
  const id = String(msg.id);
  const wrap = scope.querySelector(`.msg-wrap[data-id="${id}"]`);
  if (wrap) {
  const im = wrap.querySelector('.img-bubble img');
  if (im && im.getBoundingClientRect().width > 0) return im;
  }
  // 收藏夹 / 搜索结果列表：查找同源行缩略图，使切图与退出均可精准落回对应行
  const row = scope.querySelector(`.search-result-row[data-msg-id="${id}"]`);
  if (row) {
  const im = row.querySelector('.search-result-ico img');
  if (im && im.getBoundingClientRect().width > 0) return im;
  }
  return null;
  }

  // 收集当前所在列表（主聊天 / 收藏夹 / 搜索结果）里所有图片消息
  let ivScope = null;
  function ivCollect(scope, msg) {
  ivScope = scope || chatBox;
  const wraps = Array.from(ivScope.querySelectorAll('.msg-wrap'));
  const list = [];
  if (wraps.length) {
  wraps.forEach(w => {
  if (!w.querySelector('.img-bubble img')) return;
  const m = msgMap.get(w.dataset.id) || allMessages.find(x => x && String(x.id) === String(w.dataset.id));
  if (m && m.type === 'image' && !m._pending) list.push(m);
  });
  } else {
  Array.from(ivScope.querySelectorAll('.search-result-row[data-msg-id]')).forEach(r => {
  if (!r.querySelector('.search-result-ico img')) return;
  const m = msgMap.get(r.dataset.msgId) || allMessages.find(x => x && String(x.id) === String(r.dataset.msgId));
  if (m && m.type === 'image' && !m._pending) list.push(m);
  });
  }
  ivList = list;
  const i = list.findIndex(m => m.id === (msg && msg.id));
  ivIndex = i >= 0 ? i : 0;
  }

  let ivSpinTimer = null;
  function ivSetSpin(on) {
    clearTimeout(ivSpinTimer);
    ivSpinTimer = null;
    const sp = document.getElementById('ivSpin');
    if (!sp) return;
    if (!on) { sp.classList.remove('show'); return; }
    ivSpinTimer = setTimeout(() => {
      if (ivViewer().classList.contains('open')) sp.classList.add('show');
    }, 180);
  }

  // 取消预览层所有残留动画（含黑底与左右预备图），防止旧动画把新图盖成透明/黑屏
  function ivCancelAllAnims() {
    [ivImgEl(), ivPrevEl(), ivNextEl(), ivBgEl()].forEach(el => {
      if (el && el.getAnimations) {
        el.getAnimations().forEach(x => { try { x.cancel(); } catch (err) {} });
      }
    });
  }

  function ivServerUrl(msg) {
    return (msg && msg.saved_name) ? `/files/${encodeURIComponent(msg.saved_name)}?inline=1` : '';
  }

  function ivResolveSrc(msg, thumb) {
    if (!msg) return '';
    return (thumb && thumb.naturalWidth > 0 && (thumb.currentSrc || thumb.src))
        || msg._localUrl
        || (thumb && (thumb.currentSrc || thumb.src))
        || ivServerUrl(msg);
  }

  function ivApplyRect(el, nw, nh, isMain) {
    const r = ivContentRect(nw || 1, nh || 1);
    el.style.left = r.left + 'px';
    el.style.top = r.top + 'px';
    el.style.width = r.width + 'px';
    el.style.height = r.height + 'px';
    el._rect = r;
    if (isMain) ivBase = r;
    return r;
  }

  // 轻微等待图片解码上传到 GPU 纹理（有短超时兜底，避免 Android WebView 动画中出现黑屏纹理）
  function ivWaitDecode(el, maxMs) {
    if (!el || !el.getAttribute('src')) return Promise.resolve();
    if (el.complete && el.naturalWidth > 0) {
      if (typeof el.decode === 'function') {
        return Promise.race([
          el.decode().catch(() => {}),
          new Promise(r => setTimeout(r, maxMs || 60))
        ]);
      }
      return Promise.resolve();
    }
    return new Promise(resolve => {
      let done = false;
      const fin = () => { if (!done) { done = true; clearTimeout(t); resolve(); } };
      const t = setTimeout(fin, maxMs || 80);
      el.addEventListener('load', () => {
        if (typeof el.decode === 'function') {
          Promise.race([el.decode().catch(() => {}), new Promise(r => setTimeout(r, 40))]).then(fin);
        } else {
          fin();
        }
      }, { once: true });
      el.addEventListener('error', fin, { once: true });
    });
  }

  // 把一张图按 contain 尺寸摆进指定槽位（先绑 onload/onerror 再赋值 src，绝不漏回调）
  function ivLayout(el, msg, isMain) {
    if (!el) return;
    if (!msg) {
      el.onload = null;
      el.onerror = null;
      el._msgId = '';
      el.style.visibility = 'hidden';
      el.removeAttribute('src');
      return;
    }
    const thumb = ivThumbOf(msg);
    const src = ivResolveSrc(msg, thumb);
    const fallbackUrl = ivServerUrl(msg);
    const sameSrc = el.getAttribute('src') === src;
    const knownW = (thumb && thumb.naturalWidth) || msg._nw || (sameSrc && el.complete ? el.naturalWidth : 0);
    const knownH = (thumb && thumb.naturalHeight) || msg._nh || (sameSrc && el.complete ? el.naturalHeight : 0);

    el._msgId = msg.id;
    el._retry = 0;
    el.style.opacity = '1';
    // 宽高未知时先别显示（避免先按 1x1 正方形闪一下），等 onload 拿到真实尺寸再摆正显示
    const dimsKnown = knownW > 0 && knownH > 0;
    if (isMain) el.style.visibility = dimsKnown ? 'visible' : 'hidden';
    ivApplyRect(el, knownW || 1, knownH || 1, isMain);

    el.onload = () => {
      if (el._msgId !== msg.id) return;
      if (el.naturalWidth > 0 && el.naturalHeight > 0) {
        msg._nw = el.naturalWidth;
        msg._nh = el.naturalHeight;
        ivApplyRect(el, el.naturalWidth, el.naturalHeight, isMain);
      }
      if (isMain) {
        ivSetSpin(false);
        el.style.opacity = '1';
        el.style.visibility = 'visible';
      }
    };
    el.onerror = () => {
      if (el._msgId !== msg.id) return;
      if (el._retry === 0 && fallbackUrl && el.getAttribute('src') !== fallbackUrl) {
        el._retry = 1;
        el.src = fallbackUrl;
      } else if (el._retry < 2 && fallbackUrl) {
        el._retry = 2;
        el.src = fallbackUrl + '&_r=' + Date.now();
      } else if (isMain) {
        ivSetSpin(false);
      }
    };

    if (!sameSrc) {
      if (isMain) ivSetSpin(true);
      el.src = src;
    }
    if (el.complete && el.naturalWidth > 0) {
      msg._nw = el.naturalWidth;
      msg._nh = el.naturalHeight;
      ivApplyRect(el, el.naturalWidth, el.naturalHeight, isMain);
      if (isMain) ivSetSpin(false);
    }
  }

  // 三个槽位：上一张 / 当前 / 下一张
  function ivLayoutSlots() {
    ivLayout(ivPrevEl(), ivList[ivIndex - 1] || null, false);
    ivLayout(ivNextEl(), ivList[ivIndex + 1] || null, false);
    const cur = ivList[ivIndex] || ivMsg;
    const img = ivImgEl();
    ivLayout(img, cur, true);
    ivBase = img._rect;
    ivMsg = cur;
    ivSource = ivThumbOf(cur);
    if (ivSource) ivSource.style.visibility = 'hidden';
  }

  // 侧边两张图跟着轨道走；主图还要叠加自己的缩放 / 平移
  function ivApplyTrack() {
    const vw = ivViewport().w;
    const step = vw + IV_GAP;
    const prev = ivPrevEl(), next = ivNextEl(), img = ivImgEl();
    if (prev) {
      prev.style.visibility = ivList[ivIndex - 1] ? 'visible' : 'hidden';
      prev.style.transform = ivTransform(ivTrack - step, 0, 1);
    }
    if (next) {
      next.style.visibility = ivList[ivIndex + 1] ? 'visible' : 'hidden';
      next.style.transform = ivTransform(ivTrack + step, 0, 1);
    }
    img.style.transform = ivTransform(ivTx + ivTrack, ivTy, ivScale);
  }

  function ivHidePager() {
    ivPagerGen++;
    clearTimeout(ivPagerTimer);
    ivPagerTimer = null;
    const el = ivPagerEl();
    if (!el) return;
    if (el.getAnimations) el.getAnimations().forEach(x => { try { x.cancel(); } catch (err) {} });
    el.style.opacity = '0';
    el.style.visibility = 'hidden';
  }

  function ivShowPager() {
    const el = ivPagerEl();
    if (!el || ivClosing || !ivViewer().classList.contains('open')) { ivHidePager(); return; }
    if (ivList.length < 2) { ivHidePager(); return; }
    el.textContent = `${ivIndex + 1} / ${ivList.length}`;
    // 快速连续切图时只刷新页码与续期计时，不反复重播淡入动画（否则会闪）
    const wasVisible = el.style.visibility === 'visible' && parseFloat(el.style.opacity || '0') > 0.5;
    const gen = ++ivPagerGen;
    clearTimeout(ivPagerTimer);
    ivPagerTimer = null;
    if (!wasVisible) {
      if (el.getAnimations) el.getAnimations().forEach(x => { try { x.cancel(); } catch (err) {} });
      el.style.visibility = 'visible';
      el.style.opacity = '1';
      el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 160, easing: IV_EXIT_EASE });
    }
    ivPagerTimer = setTimeout(() => {
      ivPagerTimer = null;
      if (gen !== ivPagerGen || ivClosing || !ivViewer().classList.contains('open')) return;
      const a = el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 320, easing: IV_EASE });
      waitAnim(a, 320).then(() => {
        if (gen !== ivPagerGen) return;
        el.style.opacity = '0';
        el.style.visibility = 'hidden';
      });
    }, 1200);
  }

  // 立即收起电脑端左右切换箭头（退出看图第一帧调用，绝不在聊天页残留）
  function ivHideArrows() {
    clearTimeout(ivArrowTimer);
    ivArrowTimer = null;
    const a = document.getElementById('ivArrowPrev'), b = document.getElementById('ivArrowNext');
    if (!a || !b) return;
    a.classList.remove('show');
    b.classList.remove('show');
    a.style.display = 'none';
    b.style.display = 'none';
  }

  // 电脑端箭头：鼠标一动就亮，静止 1.6 秒后自动淡出；退出看图时立刻消失
  function ivShowArrows() {
    const a = document.getElementById('ivArrowPrev'), b = document.getElementById('ivArrowNext');
    if (!a || !b || !isDesktop) return;
    if (ivClosing || !ivViewer().classList.contains('open')) { ivHideArrows(); return; }
    a.style.display = b.style.display = 'flex';
    a.hidden = !ivList[ivIndex - 1];
    b.hidden = !ivList[ivIndex + 1];
    a.classList.add('show');
    b.classList.add('show');
    clearTimeout(ivArrowTimer);
    ivArrowTimer = setTimeout(() => {
      ivArrowTimer = null;
      a.classList.remove('show');
      b.classList.remove('show');
    }, 1600);
  }

  // 手势 / 侧滑：只记录坐标，每帧最多写一次 transform 与背景 opacity
  function ivFlush() {
  ivRaf = 0;
  const g = ivGesture;
  if (!g) return;
  if (g.raw) {
  // 系统侧滑返回：缩放 / 偏移 / 背景透明度全部由原生进度直接决定
  ivTx = g.startTx; ivTy = g.startTy; ivScale = g.scale;
  ivBgEl().style.opacity = String(g.bg);
  } else if (g.pinch) {
  ivScale = Math.min(4, Math.max(1, g.startScale * (g.dist / g.startDist)));
  } else if (g.pull) {
  ivTx = g.dx;
  ivTy = Math.max(0, g.dy);
  ivPull = ivTy;
  ivScale = Math.max(0.55, 1 - ivTy / 880);
  ivBgEl().style.opacity = String(Math.max(0.15, 1 - ivTy / 460));
  } else if (g.isTrack) {
  ivTrack = g.track;
  } else {
  ivTx = g.startTx + g.dx;
  ivTy = g.startTy + g.dy;
  }
  ivApplyTrack();
  }

  function ivSchedule(g) {
    ivGesture = g;
    if (ivRaf) return;
    ivRaf = requestAnimationFrame(ivFlush);
  }

  function ivCancelRaf() {
    if (ivRaf) { cancelAnimationFrame(ivRaf); ivRaf = 0; }
    ivGesture = null;
  }

  // 彻底收起输入法并锁定输入框，防止手机端看图 / 切全屏状态栏 / 退出点穿时误弹键盘
  let ivInputUnlockTimer = null;
  function dismissKeyboard() {
    try {
      const ae = document.activeElement;
      if (ae && ae !== document.body && typeof ae.blur === 'function') ae.blur();
      if (msgInput && typeof msgInput.blur === 'function') msgInput.blur();
    } catch (err) {}
  }

  function setInputLockedForViewer(locked) {
    clearTimeout(ivInputUnlockTimer);
    ivInputUnlockTimer = null;
    if (locked) {
      dismissKeyboard();
      document.body.classList.add('viewer-lock');
      if (msgInput) {
        msgInput.readOnly = true;
        msgInput.setAttribute('inputmode', 'none');
      }
      return;
    }
    // 退出后延迟 380ms 解锁，彻底拦截 Android WebView 的 300ms 幽灵点击点穿到输入框
    ivInputUnlockTimer = setTimeout(() => {
      ivInputUnlockTimer = null;
      if (ivViewer().classList.contains('open')) return;
      document.body.classList.remove('viewer-lock');
      if (msgInput) {
        msgInput.readOnly = false;
        msgInput.removeAttribute('inputmode');
      }
    }, 380);
  }

  // 手机端点击聊天区空白 / 气泡时主动释放残留输入框焦点，避免系统状态栏变化时重新拉起输入法
  chatBox.addEventListener('touchstart', () => {
    if (document.activeElement === msgInput) dismissKeyboard();
  }, { passive: true });

  async function openImageViewer(msg, thumb, scope, presetList) {
  if (ivAnimating) return;
  const viewer = ivViewer(), img = ivImgEl(), bg = ivBgEl();
  if (viewer.classList.contains('open')) return;

  ivAnimating = true;
  ivClosing = false;
  ivCloseAbortFn = null;
  ivCancelAllAnims();
  ivCancelRaf();
  ivHidePager();
  ivHideArrows();

  if (Array.isArray(presetList) && presetList.length) {
  // 收藏夹等没有气泡缩略图的列表：直接用传入的图片消息列表左右切图
  ivList = presetList.slice();
  ivScope = scope || null;
  const idx = ivList.findIndex(x => x.id === (msg && msg.id));
  ivIndex = idx >= 0 ? idx : 0;
  } else {
  ivCollect(scope || (thumb && thumb.closest && thumb.closest('.fav-list')) || chatBox, msg);
  }
  if (!ivList.length) { ivList = [msg]; ivIndex = 0; }

  ivScale = 1; ivTx = 0; ivTy = 0; ivPull = 0; ivSwiping = false; ivTrack = 0;
  ivMsg = ivList[ivIndex];
  ivSource = thumb || null;

  const thumbReady = !!(thumb && thumb.complete && thumb.naturalWidth > 0 && thumb.naturalHeight > 0);
  if (thumbReady) {
  ivMsg._nw = thumb.naturalWidth;
  ivMsg._nh = thumb.naturalHeight;
  }

  // 仅当无已加载缩略图（如收藏夹）且宽高未知时才异步探查真实尺寸，绝不出现 1x1 方形帧；
  // 聊天页已加载缩略图直接走零等待同步起播，手指点下即刻开飞！
  if (!thumbReady) {
  if (!(ivMsg._nw > 0 && ivMsg._nh > 0)) {
  const preUrl = ivResolveSrc(ivMsg, thumb) || ivServerUrl(ivMsg);
  if (preUrl) {
  await new Promise(function(resolve) {
  const pre = new Image();
  let done = false;
  const fin = () => { if (!done) { done = true; resolve(); } };
  pre.onload = () => {
  if (pre.naturalWidth > 0 && pre.naturalHeight > 0) {
  ivMsg._nw = pre.naturalWidth;
  ivMsg._nh = pre.naturalHeight;
  }
  fin();
  };
  pre.onerror = fin;
  setTimeout(fin, 1200);
  pre.src = preUrl;
  });
  }
  }
  ivLayout(img, ivMsg, true);
  if (!(img.complete && img.naturalWidth > 0)) {
  await ivWaitDecode(img, 360);
  }
  if (img.naturalWidth > 0 && img.naturalHeight > 0) {
  ivMsg._nw = img.naturalWidth;
  ivMsg._nh = img.naturalHeight;
  }
  } else {
  ivLayout(img, ivMsg, true);
  }

  const nw = (thumbReady ? thumb.naturalWidth : 0) || img.naturalWidth || ivMsg._nw || 0;
  const nh = (thumbReady ? thumb.naturalHeight : 0) || img.naturalHeight || ivMsg._nh || 0;
  const haveDims = nw > 0 && nh > 0;
  const toRect = ivApplyRect(img, nw || 1, nh || 1, true);
  const baseCx = toRect.left + toRect.width / 2;
  const baseCy = toRect.top + toRect.height / 2;

  // 动画期间暂隐藏左右槽位，把 GPU 纹理带宽全部留给主图；动画结束后再预加载相邻图
  const prevEl = ivPrevEl(), nextEl = ivNextEl();
  if (prevEl) prevEl.style.visibility = 'hidden';
  if (nextEl) nextEl.style.visibility = 'hidden';

  const fromRect = thumb ? thumb.getBoundingClientRect() : null;
  const validFrom = haveDims && !!(fromRect && fromRect.width > 4 && fromRect.height > 4);
  const rThumb = validFrom ? ivThumbRadius(thumb) : 0;
  const from = validFrom
  ? { cx: fromRect.left + fromRect.width / 2, cy: fromRect.top + fromRect.height / 2, w: fromRect.width }
  : { cx: baseCx, cy: baseCy, w: toRect.width * 0.90 };
  const startScale = toRect.width > 0 ? from.w / toRect.width : 1;

  setViewerMode(true);          // 同帧淡出系统状态栏
  setViewerChromeHidden(true);  // 同帧隐去高对比度悬浮顶栏/输入栏，杜绝双层 UI 透出
  // 注意：系统状态栏在 openImageViewer 里已经瞬时隐藏；关闭时等图片落回气泡后再恢复，
  // 避免状态栏/灵动胶囊在飞行途中做“从上到小”的动画，看起来割裂。

  // 同一同步任务内将飞行图摆到缩略图精确位置 → 打开预览层 → 藏起原缩略图（零空窗帧、首帧严格重合）
  img.style.opacity = validFrom ? '1' : '0';
  img.style.visibility = haveDims ? 'visible' : 'hidden';
  img.style.transform = ivTransform(from.cx - baseCx, from.cy - baseCy, startScale);
  img.style.borderRadius = rThumb > 0.25 ? (rThumb / Math.max(0.05, startScale)).toFixed(2) + 'px' : '0px';
  bg.style.opacity = '0';
  viewer.classList.add('open');
  if (thumb) thumb.style.visibility = 'hidden';

  try {
  if (haveDims) {
  const target = { cx: baseCx, cy: baseCy, w: toRect.width };
  await ivFly(img, toRect, from, () => target, {
  duration: IV_OPEN_MS,
  bgFrom: 0,
  bgTo: 1,
  bgDuration: IV_OPEN_BG_MS,
  curve: ivOpenCurve,
  bgCurve: ivOpenBgCurve,
  radiusFrom: rThumb,
  radiusTo: 0,
  radiusMode: 'open',
  imgOpacityFrom: validFrom ? 1 : 0,
  imgOpacityTo: 1
  });
  } else {
  bg.style.opacity = '1';
  await new Promise(r => setTimeout(r, 120));
  }
  } finally {
  img.style.transform = ivTransform(0, 0, 1);
  img.style.borderRadius = '';
  img.style.opacity = '1';
  if (haveDims) img.style.visibility = 'visible';
  bg.style.opacity = '1';
  // 放大落定后再预加载左右相邻图，开图过程零抢占解码线程
  ivLayout(ivPrevEl(), ivList[ivIndex - 1] || null, false);
  ivLayout(ivNextEl(), ivList[ivIndex + 1] || null, false);
  ivApplyTrack();
  ivAnimating = false;
  ivShowPager();
  ivShowArrows();
  }
  }

  // 切到相邻图片：先把旧气泡原图放回来、藏起新气泡原图，退出时才能落回正确位置
  async function ivStep(dir) {
    const viewer = ivViewer();
    if (!viewer.classList.contains('open') || ivAnimating || ivSwiping) return;
    const target = ivIndex + dir;
    if (target < 0 || target >= ivList.length) return;

    const img = ivImgEl();
    const old = ivSource;
    ivAnimating = true;
    ivCancelRaf();
    ivScale = 1; ivTx = 0; ivTy = 0; ivPull = 0;

    const step = ivViewport().w + IV_GAP;
    const from = ivTrack;
    const to = -dir * step;
    if (old && document.body.contains(old)) old.style.visibility = '';

    try {
      const a = img.animate([
        { transform: ivTransform(ivTx + from, ivTy, 1) },
        { transform: ivTransform(ivTx + to, ivTy, 1) }
      ], { duration: IV_SWIPE_MS, easing: IV_EXIT_EASE });
      const pa = ivPrevEl(), na = ivNextEl();
      if (pa && ivList[ivIndex - 1]) {
        pa.style.visibility = 'visible';
        pa.animate([{ transform: ivTransform(from - step, 0, 1) },
                    { transform: ivTransform(to - step, 0, 1) }],
                   { duration: IV_SWIPE_MS, easing: IV_EXIT_EASE });
      }
      if (na && ivList[ivIndex + 1]) {
        na.style.visibility = 'visible';
        na.animate([{ transform: ivTransform(from + step, 0, 1) },
                    { transform: ivTransform(to + step, 0, 1) }],
                   { duration: IV_SWIPE_MS, easing: IV_EXIT_EASE });
      }
      await waitAnim(a, IV_SWIPE_MS);
    } finally {
      // 把已解码好的相邻图真实尺寸先缓存到 msg 上，防止切过去后落回 1x1 或闪黑
      const incomingEl = dir > 0 ? ivNextEl() : ivPrevEl();
      const targetMsg = ivList[target];
      if (incomingEl && targetMsg && incomingEl.naturalWidth > 0) {
        targetMsg._nw = incomingEl.naturalWidth;
        targetMsg._nh = incomingEl.naturalHeight;
      }
      ivCancelAllAnims();
      ivIndex = target;
      ivTrack = 0;
      ivLayoutSlots();
      ivApplyTrack();
      ivAnimating = false;
    }
    ivShowPager();
    ivShowArrows();
  }

  // 退出：重新读一次气泡坐标，以临界阻尼弹簧精准收回；支持手机单击零延迟启动与双击中途无缝中止
  async function closeImageViewer(opts) {
  const viewer = ivViewer();
  if (!viewer.classList.contains('open') || ivAnimating) return;
  const abortable = !!(opts && opts.abortable);
  ivAnimating = true;
  ivClosing = true;
  ivSwiping = false;
  ivPreCloseScale = ivScale;
  ivCancelRaf();
  closeIvSheet(true);
  ivHideArrows();             // 退出第一帧立刻隐藏左右箭头，绝不多停留
  ivHidePager();              // 同步隐藏页码胶囊

  const img = ivImgEl(), bg = ivBgEl();
  // 先采样真实视觉矩形与黑底透明度，再取消残留 Web Animations，确保缩放/回弹中途退出无缝衔接
  const curRect = img.getBoundingClientRect();
  const bgNow = parseFloat(getComputedStyle(bg).opacity);
  const bgFrom = isNaN(bgNow) ? 1 : bgNow;
  ivCancelAllAnims();
  // 状态栏不跟着飞行做动画：等图片落回气泡后再瞬时恢复（见 finally）

  let srcEl = (ivSource && document.body.contains(ivSource)) ? ivSource : null;
  if (!srcEl) srcEl = ivThumbOf(ivMsg);

  const base = ivBase || curRect;
  const baseCx = base.left + base.width / 2;
  const baseCy = base.top + base.height / 2;
  const from = {
  cx: curRect.left + curRect.width / 2,
  cy: curRect.top + curRect.height / 2,
  w: curRect.width
  };

  let aborted = false;
  let abortWindowTimer = null;
  const myAbort = () => {
  aborted = true;
  clearTimeout(abortWindowTimer);
  abortWindowTimer = null;
  if (ivCloseAbortFn === myAbort) ivCloseAbortFn = null;
  if (ivFlyAbort) { const f = ivFlyAbort; ivFlyAbort = null; f(); }
  };
  if (abortable) {
  ivCloseAbortFn = myAbort;
  abortWindowTimer = setTimeout(() => {
  abortWindowTimer = null;
  if (ivCloseAbortFn === myAbort) ivCloseAbortFn = null;
  }, 190);
  }

  // 只有缩略图当前就在可视区内才飞回去；不在屏幕里就原地等比缩小淡出，绝不滚动聊天列表
  const thumbVisible = () => {
  if (!srcEl || !document.body.contains(srcEl)) return false;
  const r = srcEl.getBoundingClientRect();
  return r.width > 4 && r.height > 4 &&
  r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth;
  };

  try {
  if (thumbVisible()) {
  const rThumb = ivThumbRadius(srcEl);
  const ratio = base.width > 0 ? Math.min(1, from.w / base.width) : 1;
  const dur = (bgFrom < 0.92 || ratio < 0.92)
  ? Math.round(Math.max(210, IV_EXIT_MS * (0.78 + 0.22 * ratio)))
  : IV_EXIT_MS;
  const targetFn = () => {
  const r = srcEl.getBoundingClientRect();
  return { cx: r.left + r.width / 2, cy: r.top + r.height / 2, w: r.width };
  };
  await ivFly(img, base, from, targetFn, {
  duration: dur,
  bgFrom: bgFrom,
  bgTo: 0,
  bgDuration: dur,
  curve: ivCloseCurve,
  bgCurve: ivCloseBgCurve,
  radiusFrom: 0,
  radiusTo: rThumb,
  radiusMode: 'close'
  });
  } else {
  const targetFn = () => ({ cx: baseCx, cy: baseCy, w: from.w * 0.84 });
  await ivFly(img, base, from, targetFn, {
  duration: 220,
  bgFrom: bgFrom,
  bgTo: 0,
  bgDuration: 220,
  curve: ivCloseCurve,
  bgCurve: ivCloseBgCurve,
  imgOpacityFrom: 1,
  imgOpacityTo: 0
  });
  }
  } finally {
  clearTimeout(abortWindowTimer);
  if (ivCloseAbortFn === myAbort) ivCloseAbortFn = null;
  if (aborted) return;
  ivSetSpin(false);
  ivCancelAllAnims();
  img.onload = null;
  img.onerror = null;
  img._msgId = '';
  img.style.transform = ivTransform(0, 0, 1);
  img.style.borderRadius = '';
  img.style.opacity = '1';
  img.style.visibility = '';
  bg.style.opacity = '';
  // 同一帧：恢复缩略图 → 收起预览层 → 悬浮顶栏/输入栏 105ms 轻盈浮现（圆角与位置 0 跳变）
  if (srcEl) srcEl.style.visibility = '';
  viewer.classList.remove('open');
  setViewerMode(false);       // 图片已落回气泡，再瞬时恢复系统状态栏，避免飞行中顶栏“缩一下”
  setViewerChromeHidden(false);
  ivHidePager();   // 收尾保险：页码胶囊绝不留在主界面
  // 释放左右预备图纹理内存，避免安卓 WebView 连续看大图后 GPU 显存不足黑屏
  ivLayout(ivPrevEl(), null, false);
  ivLayout(ivNextEl(), null, false);
  ivMsg = null; ivSource = null; ivBase = null;
  ivList = []; ivIndex = 0; ivTrack = 0; ivScope = null;
  ivScale = 1; ivTx = 0; ivTy = 0; ivPull = 0;
  ivHideArrows();
  setInputLockedForViewer(false);
  ivClosing = false;
  ivAnimating = false;
  }
  }

  // ===== 系统侧滑返回（Android 预测式返回）：实时跟手 =====
  window.onNativeBackStarted = function () {
    if (!ivViewer().classList.contains('open') || ivAnimating) return;
    ivSwiping = true;
    closeIvSheet(true);
    ivCancelRaf();
    ivScale = 1; ivTx = 0; ivTy = 0; ivPull = 0;
  };

  window.onNativeBackProgress = function (progress, edge) {
    if (!ivSwiping) return;
    const p = Math.max(0, Math.min(1, Number(progress) || 0));
    const dir = edge === 1 ? 1 : -1;         // EDGE_LEFT = 0，EDGE_RIGHT = 1
    // 实时跟手缩小到 0.72，并向滑动方向轻微偏移，黑底同步变浅透出聊天页
    ivSchedule({
      pull: false,
      startTx: dir * p * 46,
      startTy: 0,
      dx: 0,
      dy: 0,
      raw: true,
      scale: 1 - 0.28 * p,
      bg: 1 - 0.85 * p
    });
  };

  window.onNativeBackCancelled = function () {
  if (!ivSwiping) return;
  ivSwiping = false;
  ivCancelRaf();
  ivCancelAllAnims();
  const img = ivImgEl(), bg = ivBgEl();
  const fromT = ivTransform(ivTx, ivTy, ivScale);
  const fromBg = bg.style.opacity || '1';
  ivScale = 1; ivTx = 0; ivTy = 0; ivPull = 0;
  ivApplyTrack();
  bg.style.opacity = '1';
  img.animate([{ transform: fromT }, { transform: ivTransform(0, 0, 1) }],
  { duration: 220, easing: IV_EASE });
  bg.animate([{ opacity: fromBg }, { opacity: 1 }], { duration: 220, easing: IV_EASE });
  };

  window.onNativeBackPressed = function () {
    ivSwiping = false;
    // 从当前侧滑停留的缩放 / 偏移位置直接飞回原气泡，绝不先跳回全屏
    closeImageViewer();
  };

  // ===== 长按预览图：深色液态玻璃底部浮层 =====
  function ivSheetOpen() {
    const s = document.getElementById('ivSheet');
    return !!(s && s.classList.contains('open'));
  }

  function openIvSheet() {
    const sheet = document.getElementById('ivSheet');
    const scrim = document.getElementById('ivScrim');
    const card = document.getElementById('ivSheetCard');
    const cancel = document.getElementById('ivSheetCancel');
    if (!sheet || sheet.classList.contains('open')) return;
    sheet.classList.add('open');
    if (scrim) scrim.classList.add('open');
    const frames = [
      { transform: 'translate3d(0, 24px, 0) scale(0.96)', opacity: 0 },
      { transform: 'translate3d(0, 0, 0) scale(1)', opacity: 1 }
    ];
    const opt = { duration: 240, easing: IV_EXIT_EASE };
    card.animate(frames, opt);
    if (cancel) cancel.animate(frames, opt);
    if (scrim) scrim.animate([{ opacity: 0 }, { opacity: 1 }], opt);
  }

  function closeIvSheet(instant) {
    const sheet = document.getElementById('ivSheet');
    const scrim = document.getElementById('ivScrim');
    const card = document.getElementById('ivSheetCard');
    const cancel = document.getElementById('ivSheetCancel');
    if (!sheet || !sheet.classList.contains('open')) return;
    if (instant) {
      sheet.classList.remove('open');
      if (scrim) scrim.classList.remove('open');
      return;
    }
    const frames = [
      { transform: 'translate3d(0, 0, 0) scale(1)', opacity: 1 },
      { transform: 'translate3d(0, 24px, 0) scale(0.96)', opacity: 0 }
    ];
    const opt = { duration: 200, easing: IV_EASE };
    const a = card.animate(frames, opt);
    if (cancel) cancel.animate(frames, opt);
    if (scrim) scrim.animate([{ opacity: 1 }, { opacity: 0 }], opt);
    waitAnim(a, 200).then(() => {
      sheet.classList.remove('open');
      if (scrim) scrim.classList.remove('open');
    });
  }

  function ivSheetForward() {
    const msg = ivMsg;
    closeIvSheet();
    if (msg) forwardMsg(msg);
  }

  function ivSheetSave() {
    const msg = ivMsg;
    closeIvSheet();
    if (!msg) return;
    if (hasAndroidBridge() && typeof window.Android.saveToAlbum === 'function') {
      try { window.Android.saveToAlbum(msg.saved_name, msg.filename || ''); return; } catch (err) {}
    }
    saveAs(msg);
  }

  // ===== 手势：轴向锁定 / 左右切图 / 零延迟轻点关闭 + 可中止双击 2x / 双指捏合 / 跟手下拉 =====
  (function setupViewerGestures() {
  const stage = document.getElementById('ivStage');
  if (!stage) return;
  let startDist = 0, startScale = 1;
  let startX = 0, startY = 0, startTx = 0, startTy = 0;
  let pulling = false, moved = false;
  let axis = null;              // null | 'x' | 'y'
  let lastX = 0, lastT = 0, vel = 0;
  let lastTapAt = 0, lastTapX = 0, lastTapY = 0;
  let lpTimer = null;
  let lastTouchAt = 0;

  const dist = (t) => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY);
  const clearLp = () => { if (lpTimer) { clearTimeout(lpTimer); lpTimer = null; } };

  function toggleZoom(tapX, tapY, fromBgOpacity, refScale) {
  const img = ivImgEl(), bg = ivBgEl();
  ivCancelAllAnims();
  const fromT = ivTransform(ivTx, ivTy, ivScale);
  const baseScale = refScale != null ? refScale : ivScale;
  if (baseScale > 1.05) {
  ivScale = 1; ivTx = 0; ivTy = 0;
  } else {
  ivScale = 2;
  if (ivBase && tapX != null && tapY != null) {
  const vp = ivViewport();
  const baseCx = ivBase.left + ivBase.width / 2;
  const baseCy = ivBase.top + ivBase.height / 2;
  const maxTx = Math.max(0, (ivBase.width * ivScale - vp.w) / 2);
  const maxTy = Math.max(0, (ivBase.height * ivScale - vp.h) / 2);
  ivTx = Math.max(-maxTx, Math.min(maxTx, (baseCx - tapX) * (ivScale - 1)));
  ivTy = Math.max(-maxTy, Math.min(maxTy, (baseCy - tapY) * (ivScale - 1)));
  } else {
  ivTx = 0; ivTy = 0;
  }
  }
  const toT = ivTransform(ivTx, ivTy, ivScale);
  ivApplyTrack();
  bg.style.opacity = '1';
  img.animate([{ transform: fromT }, { transform: toT }], { duration: 240, easing: IV_EASE });
  if (fromBgOpacity != null && fromBgOpacity < 0.99) {
  bg.animate([{ opacity: fromBgOpacity }, { opacity: 1 }], { duration: 200, easing: IV_EASE });
  }
  }

  stage.addEventListener('touchstart', (e) => {
  // 手机端单点已零延迟启动关闭：若 190ms 内在原位收到第二击，立即中止关闭并无缝切入 2x 放大/还原
  if (ivCloseAbortFn && ivClosing && e.touches.length === 1) {
  const t0 = e.touches[0];
  if (Date.now() - lastTapAt < 200 && Math.hypot(t0.clientX - lastTapX, t0.clientY - lastTapY) < 52) {
  const img = ivImgEl(), bg = ivBgEl();
  const curRect = img.getBoundingClientRect();
  const base = ivBase || curRect;
  const bgNow = parseFloat(getComputedStyle(bg).opacity);
  ivCloseAbortFn();
  ivClosing = false;
  ivAnimating = false;
  setViewerMode(true);
  setViewerChromeHidden(true);
  img.style.borderRadius = '';
  ivTx = (curRect.left + curRect.width / 2) - (base.left + base.width / 2);
  ivTy = (curRect.top + curRect.height / 2) - (base.top + base.height / 2);
  ivScale = base.width > 0 ? curRect.width / base.width : 1;
  ivApplyTrack();
  lastTapAt = 0;
  moved = true;
  pulling = false;
  axis = null;
  clearLp();
  toggleZoom(t0.clientX, t0.clientY, isNaN(bgNow) ? 1 : bgNow, ivPreCloseScale);
  return;
  }
  }
  if (ivAnimating || ivSwiping || ivSheetOpen()) return;
  if (e.touches.length === 2) {
  clearLp();
  startDist = dist(e.touches);
  startScale = ivScale;
  pulling = false;
  axis = null;
  moved = true;      // 捏合过就别把松手当成"轻点关闭"
  } else if (e.touches.length === 1) {
  startX = lastX = e.touches[0].clientX;
  startY = e.touches[0].clientY;
  startTx = ivTx; startTy = ivTy;
  pulling = ivScale <= 1.02;
  moved = false;
  axis = null;
  vel = 0;
  lastT = Date.now();
  // 单指按住 450ms 且移动 < 10px → 轻微震动 + 底部浮层（iOS 交给系统原生菜单以便直接存相册）
  clearLp();
  if (!isIOS) {
  lpTimer = setTimeout(() => {
  lpTimer = null;
  if (!moved && ivScale <= 1.02) {
  moved = true;
  haptic();
  openIvSheet();
  }
  }, 450);
  }
  }
  }, { passive: true });

  // touchmove 只记录坐标，真正的 transform / opacity 写在 rAF 里，每帧最多一次
  stage.addEventListener('touchmove', (e) => {
  if (ivAnimating || ivSwiping || ivSheetOpen()) return;
  if (e.touches.length === 2 && startDist > 0) {
  e.preventDefault();
  clearLp();
  ivSchedule({ pinch: true, startScale, startDist, dist: dist(e.touches) });
  return;
  }
  if (e.touches.length !== 1) return;
  e.preventDefault();
  const x = e.touches[0].clientX;
  const dx = x - startX;
  const dy = e.touches[0].clientY - startY;
  if (Math.hypot(dx, dy) > 10) { moved = true; clearLp(); }

  // 移动超过 8px 立刻锁定本次手势的轴向，之后互不干扰
  if (!axis && Math.hypot(dx, dy) > IV_AXIS_LOCK) {
    axis = Math.abs(dx) > Math.abs(dy) ? 'x' : 'y';
  }

  const now = Date.now();
  if (now > lastT) { vel = (x - lastX) / (now - lastT); lastX = x; lastT = now; }

  if (axis === 'x') {
    if (ivScale > 1.02) {
      // 放大态：优先平移看细节，滑到图片边缘继续拖才切下一张
      const maxTx = Math.max(0, (ivBase.width * ivScale - ivViewport().w) / 2);
      let nx = startTx + dx;
      let over = 0;
      if (nx > maxTx) { over = nx - maxTx; nx = maxTx; }
      else if (nx < -maxTx) { over = nx + maxTx; nx = -maxTx; }
      ivTx = nx;
      ivSchedule({ isTrack: true, track: over });
    } else {
      // 首尾没有相邻图时加阻尼
      const canGo = (dx < 0 && ivList[ivIndex + 1]) || (dx > 0 && ivList[ivIndex - 1]);
      ivSchedule({ isTrack: true, track: canGo ? dx : dx * 0.32 });
    }
  } else if (axis === 'y') {
    ivSchedule({ pull: pulling, startTx, startTy, dx, dy });
  }

  }, { passive: false });

  const end = () => {
  clearLp();
  lastTouchAt = Date.now();
  if (ivAnimating || ivSwiping || ivSheetOpen()) { pulling = false; startDist = 0; axis = null; return; }
  ivCancelRaf();
  const img = ivImgEl(), bg = ivBgEl();
  const vw = ivViewport().w;

  // —— 水平手势：切图或回弹 ——
  if (axis === 'x') {
    const flick = Math.abs(vel) > IV_FLICK_V;
    let dir = 0;
    if (Math.abs(ivTrack) > vw * IV_COMMIT || (flick && Math.abs(ivTrack) > 12)) {
      dir = ivTrack < 0 ? 1 : -1;
    }
    const has = dir !== 0 && ivList[ivIndex + dir];
    if (has) {
      axis = null; startDist = 0; pulling = false;
      ivStep(dir);
      return;
    }
    // 首尾阻尼 / 没滑够：弹回当前图
    const fromT = ivTrack;
    ivTrack = 0;
    ivApplyTrack();
    const step = vw + IV_GAP;
    const a = img.animate([{ transform: ivTransform(ivTx + fromT, ivTy, ivScale) },
                           { transform: ivTransform(ivTx, ivTy, ivScale) }],
                          { duration: 220, easing: IV_EASE });
    [ivPrevEl(), ivNextEl()].forEach((el, i) => {
      if (!el || el.style.visibility === 'hidden') return;
      const base = i === 0 ? -step : step;
      el.animate([{ transform: ivTransform(fromT + base, 0, 1) },
                  { transform: ivTransform(base, 0, 1) }],
                 { duration: 220, easing: IV_EASE });
    });
    waitAnim(a, 220);
    axis = null; startDist = 0; pulling = false;
    return;
  }

  if (pulling && ivPull >= 80) {
    pulling = false; startDist = 0; axis = null;
    closeImageViewer();      // 从手指当前的 transform 位置无缝飞回原气泡
    return;
  }
  if (pulling) {
    // 下拉不够：220ms 弹性回弹回全屏居中
    const fromT = ivTransform(ivTx, ivTy, ivScale);
    const fromBg = bg.style.opacity || '1';
    ivScale = 1; ivTx = 0; ivTy = 0; ivPull = 0;
    ivApplyTrack();
    bg.style.opacity = '1';
    img.animate([{ transform: fromT }, { transform: ivTransform(0, 0, 1) }],
                { duration: 220, easing: IV_EASE });
    bg.animate([{ opacity: fromBg }, { opacity: 1 }], { duration: 220, easing: IV_EASE });
  } else if (ivScale < 1.02) {
    ivScale = 1; ivTx = 0; ivTy = 0;
    ivApplyTrack();
  }
  pulling = false;
  startDist = 0;
  axis = null;

  // 轻点零延迟立即启动关闭；若 190ms 内再次轻点原位则由 touchstart 中止关闭并无缝切换 2x 放大/还原
  if (!moved) {
    lastTapAt = Date.now();
    lastTapX = startX;
    lastTapY = startY;
    closeImageViewer({ abortable: true });
  }

  };
  stage.addEventListener('touchend', end);
  stage.addEventListener('touchcancel', end);

  // 电脑端鼠标：点一下关闭，右键弹浮层，移动鼠标亮一下箭头
  let mouseDownAt = 0, mouseMoved = false;
  stage.addEventListener('mousedown', () => { mouseDownAt = Date.now(); mouseMoved = false; });
  stage.addEventListener('mousemove', () => {
  mouseMoved = true;
  if (!ivClosing && !ivAnimating && ivViewer().classList.contains('open')) ivShowArrows();
  });
  // 鼠标停在左右箭头上时保持可见，避免正要点的时候淡出
  ['ivArrowPrev', 'ivArrowNext'].forEach(id => {
  const btn = document.getElementById(id);
  if (!btn) return;
  btn.addEventListener('mouseenter', () => {
  if (!ivClosing && ivViewer().classList.contains('open')) clearTimeout(ivArrowTimer);
  });
  btn.addEventListener('mouseleave', () => {
  if (!ivClosing && ivViewer().classList.contains('open')) ivShowArrows();
  });
  });
  stage.addEventListener('mouseup', () => {
  if (Date.now() - lastTouchAt < 800) return;   // 触屏合成出来的鼠标事件不算
  if (mouseMoved || Date.now() - mouseDownAt > 400) return;
  if (ivAnimating || ivSwiping || ivSheetOpen()) return;
  closeImageViewer();
  });
  stage.addEventListener('contextmenu', (e) => {
  e.preventDefault();
  e.stopPropagation();
  if (ivAnimating || ivSwiping || ivSheetOpen()) return;
  openIvSheet();
  });
  })();

  // 电脑端键盘 ← / → 切图
  document.addEventListener('keydown', (e) => {
    if (!ivViewer().classList.contains('open')) return;
    if (e.key === 'ArrowLeft') { e.preventDefault(); ivStep(-1); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); ivStep(1); }
  });

  // 平板旋屏 / 窗口缩放时重新居中图片，防止画面偏出视口导致黑屏
  window.addEventListener('resize', () => {
    if (!ivViewer().classList.contains('open') || ivAnimating) return;
    ivScale = 1; ivTx = 0; ivTy = 0; ivTrack = 0;
    ivLayoutSlots();
    ivApplyTrack();
  });

  // 原生拖拽：按住文件移动超过阈值后，交给电脑端发起 OLE 文件拖拽
  let dragCtx = null;
  let suppressClickUntil = 0;
  document.addEventListener('mousedown', (e) => {
    // 仅桌面端启用原生文件拖拽；手机端若对 mousedown 调 preventDefault 会阻止输入框失焦，导致点图片时误弹输入法
    if (!hasDesktopApi()) { dragCtx = null; return; }
    // 输入框里的鼠标事件一律放行，否则右键菜单 / 选中文本会被吃掉
    if (e.target.closest && e.target.closest('textarea, input')) { dragCtx = null; return; }
    if (e.button !== 0 || selectMode) { dragCtx = null; return; }
    const el = e.target.closest('[data-drag]');
    if (!el) { dragCtx = null; return; }
    // 阻止 WebView 自己开始选中/拖拽，把鼠标完全交给原生拖拽
    e.preventDefault();
    let names = [];
    try { names = JSON.parse(el.dataset.drag); } catch (err) { names = []; }
    dragCtx = { x: e.clientX, y: e.clientY, names, fired: false };
  });
  document.addEventListener('mousemove', (e) => {
    if (!dragCtx || dragCtx.fired) return;
    if (Math.abs(e.clientX - dragCtx.x) + Math.abs(e.clientY - dragCtx.y) < 6) return;
    dragCtx.fired = true;
    suppressClickUntil = Date.now() + 400;   // 拖过之后不要触发"点击"
    if (hasDesktopApi() && dragCtx.names.length) {
      window.pywebview.api.start_drag(dragCtx.names).then(r => {
        if (r && r.ok === false) toast('拖拽未成功，可改用「复制文件」再 Ctrl+V');
      }).catch(() => {});
    } else if (!hasDesktopApi()) {
      toast('手机端不支持拖出文件，请用「转发」');
    }
  });
  document.addEventListener('mouseup', () => { dragCtx = null; });
  // 禁用浏览器自带的拖拽，避免和原生拖拽抢鼠标
  document.addEventListener('dragstart', (e) => {
    if (e.target.closest && e.target.closest('[data-drag]')) e.preventDefault();
  });

  // ===== 收藏 / 删除 / 多选 =====
  async function toggleStar(id) {
    try {
      const res = await fetch(`/api/star/${id}`, { method: 'POST' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      setStarred(id, !!data.starred);
      return true;
    } catch (err) {
      toast('收藏失败，请检查连接后重试');
      return false;
    }
  }

  // 只改 DOM，不重渲染列表（重渲染会让主列表跳动），同步覆盖主聊天/搜索/收藏气泡
  function applyStarMark(id, starred) {
  const msg = msgMap.get(id) || allMessages.find(m => m && String(m.id) === String(id));
  if (msg) msg.starred = starred;
  [chatBox, searchResultListEl, favListEl].forEach(scope => {
  if (!scope) return;
  const wrap = scope.querySelector(`.msg-wrap[data-id="${id}"]`);
  if (!wrap) return;
  const meta = wrap.querySelector('.msg-meta');
  if (!meta) return;
  let star = meta.querySelector('.star-mark');
  if (starred && !star) {
  star = document.createElement('span');
  star.className = 'star-mark';
  star.textContent = '★';
  meta.appendChild(star);
  } else if (!starred && star) {
  star.remove();
  }
  });
  }

  function setStarred(id, starred) {
    applyStarMark(id, starred);
    if (searchState.open) scheduleRenderSearchResults();
    if (favState.open) renderFavList();
    toast(starred ? '已收藏' : '已取消收藏');
  }

  async function deleteMsg(msg, withFile) {
    const tip = withFile
      ? '确定删除这条消息，并从电脑硬盘彻底删除该文件吗？'
      : '确定删除这条消息吗？（仅删除记录，本地文件保留）';
    if (!(await askConfirm(tip))) return;
    try {
      const res = await fetch(`/api/message/${msg.id}?with_file=${withFile ? 1 : 0}`, { method: 'DELETE' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      removeMessage(msg.id);
      toast('已删除');
    } catch (err) { toast('删除失败，请检查连接后重试'); }
  }

  function removeMessage(id) {
    msgMap.delete(id);
    knownMessageIds.delete(id);
    allMessages = allMessages.filter(m => m.id !== id);
    selected.delete(id);
    recvInFlight.delete(id);
    const wrap = chatBox.querySelector(`.msg-wrap[data-id="${id}"]`);
    if (wrap) wrap.remove();
    cleanupDateSeps();
    if (searchState.open) scheduleRenderSearchResults();
    if (favState.open) renderFavList();
    refreshSelectUI();
  }

  // ===== 独立搜索页（微信式全屏层，主聊天 DOM 与滚动位置不动） =====
  const searchState = {
    open: false, kw: '', cat: '', dateStart: '', dateEnd: '', dateLabel: '', batch: 50
  };
  // 搜索页「离开动画」的批次编号，用来让过期的收尾定时器作废
  let searchLeaveSeq = 0;
  const SEARCH_GRID = [
    ['all', '全部'], ['text', '文字'], ['media', '图片与视频'], ['document', '文档'],
    ['audio', '音乐与音频'], ['archive', '压缩包'], ['installer', '安装包'],
    ['other', '其他'], ['date', '日期']
  ];
  // 分类小图标：统一 1.7px 描边、圆头圆角，跟着文字颜色走
  const SEARCH_ICONS = {
    all: '<svg viewBox="0 0 24 24"><rect x="4" y="4" width="6.6" height="6.6" rx="1.8"/><rect x="13.4" y="4" width="6.6" height="6.6" rx="1.8"/><rect x="4" y="13.4" width="6.6" height="6.6" rx="1.8"/><rect x="13.4" y="13.4" width="6.6" height="6.6" rx="1.8"/></svg>',
    text: '<svg viewBox="0 0 24 24"><path d="M7 7.5h10"/><path d="M7 12h10"/><path d="M7 16.5h6"/></svg>',
    media: '<svg viewBox="0 0 24 24"><rect x="3.4" y="5" width="17.2" height="14" rx="2.6"/><circle cx="8.4" cy="9.8" r="1.3"/><path d="M4.6 16.6l4.5-4 3.2 2.8 2.6-2.2 4.5 4.2"/></svg>',
    document: '<svg viewBox="0 0 24 24"><path d="M7 3.8h6.1L18 8.6v11.6H7z"/><path d="M13 3.8v5h5"/></svg>',
    audio: '<svg viewBox="0 0 24 24"><path d="M9.6 17.2V7.6l7.8-2v9"/><circle cx="7.4" cy="17.6" r="2.1"/><circle cx="15.2" cy="15.2" r="2.1"/></svg>',
    archive: '<svg viewBox="0 0 24 24"><rect x="4" y="4.6" width="16" height="14.8" rx="2.6"/><path d="M4 9.4h16"/><path d="M10.4 13h3.2"/></svg>',
    installer: '<svg viewBox="0 0 24 24"><path d="M12 4.4v9.4"/><path d="M8.2 10.4l3.8 3.8 3.8-3.8"/><path d="M5 19.2h14"/></svg>',
    other: '<svg viewBox="0 0 24 24"><circle cx="6.4" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="17.6" cy="12" r="1.5"/></svg>',
    date: '<svg viewBox="0 0 24 24"><rect x="4" y="5.6" width="16" height="14" rx="2.6"/><path d="M4 10.2h16"/><path d="M8.6 3.8v3.2"/><path d="M15.4 3.8v3.2"/></svg>'
  };
  const SEARCH_DATE_QUICK = [
    ['today', '今天'], ['yesterday', '昨天']
  ];
  const SEARCH_PAGE_SIZE = 50;
  let searchCalendar = null;
  const searchPageEl = document.getElementById('searchPage');
  const searchInputEl = document.getElementById('searchInput');
  const searchBodyEl = document.getElementById('searchBody');
  const searchIntroEl = document.getElementById('searchIntro');
  const searchGridEl = document.getElementById('searchGrid');
  const searchDatePanelEl = document.getElementById('searchDatePanel');
  const searchDateQuickEl = document.getElementById('searchDateQuick');
  const searchChipsEl = document.getElementById('searchChips');
  const searchResultListEl = document.getElementById('searchResultList');
  let chatSavedScroll = 0;
  const FILE_EXTENSIONS = {
    audio: ['mp3', 'wav', 'flac', 'aac', 'ogg', 'm4a', 'wma', 'ape', 'opus', 'mid'],
    video: ['mp4', 'webm', 'mov', 'mkv', 'avi', 'm4v'],
    archive: ['zip', 'rar', '7z', 'tar', 'gz', 'bz2', 'xz'],
    installer: ['apk', 'exe', 'msi', 'msix', 'appx', 'dmg', 'pkg'],
    document: ['pdf', 'doc', 'docx', 'xls', 'xlsx', 'csv', 'ppt', 'pptx', 'odt', 'ods', 'odp', 'rtf', 'epub', 'txt', 'md']
  };

  function messageCategory(msg) {
    if (!msg) return 'other';
    if (msg.type === 'image') return 'image';
    if (msg.type === 'text') return 'text';
    if (msg.type === 'audio') return 'audio';
    const name = String(msg.filename || msg.saved_name || '');
    const dot = name.lastIndexOf('.');
    const ext = dot >= 0 ? name.slice(dot + 1).toLowerCase() : '';
    for (const kind of ['audio', 'video', 'archive', 'installer', 'document']) {
      if (FILE_EXTENSIONS[kind].includes(ext)) return kind;
    }
    return 'other';
  }

  function dateStr(d) {
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  }

  function searchFiltered() {
    const kw = searchState.kw.trim().toLocaleLowerCase();
    return allMessages.filter(m => {
      if (m._pending) return false;
      const cat = searchState.cat;
      if (cat && cat !== 'all' && cat !== 'date') {
        const mc = messageCategory(m);
        if (cat === 'media') {
          if (mc !== 'image' && mc !== 'video') return false;
        } else if (mc !== cat) return false;
      }
      const d = m.date || (m.ts ? dateStr(new Date(Number(m.ts) * 1000)) : '');
      if (searchState.dateStart && d < searchState.dateStart) return false;
      if (searchState.dateEnd && d > searchState.dateEnd) return false;
      if (kw) {
        return [m.filename, m.content, m.device_name].some(value =>
          String(value || '').toLocaleLowerCase().includes(kw));
      }
      return true;
    }).sort((a, b) => {
      const timeDiff = Number(b.ts || 0) - Number(a.ts || 0);
      return timeDiff || String(b.id || '').localeCompare(String(a.id || ''));
    });
  }

  function syncSearchChrome() {
    if (!searchPageEl) return;
    searchPageEl.classList.toggle('open', searchState.open);
    searchPageEl.setAttribute('aria-hidden', searchState.open ? 'false' : 'true');
  }

  // 视图重建调度器：同一帧内连续切换只渲染一次，避免重复全量重建。
  let viewRenderScheduled = false;
  function scheduleRenderCurrentView() {
    if (viewRenderScheduled) return;
    viewRenderScheduled = true;
    requestAnimationFrame(() => {
      viewRenderScheduled = false;
      renderCurrentView();
    });
  }

  function renderCurrentView(preserveReading) {
    const beforeHeight = chatBox.scrollHeight;
    const beforeTop = chatBox.scrollTop;
    chatBox.innerHTML = '';
    msgMap.clear();
    allMessages.forEach(m => renderMessage(m, false, false, false));
    if (preserveReading === true) requestAnimationFrame(() => { chatBox.scrollTop = beforeTop + chatBox.scrollHeight - beforeHeight; });
    if (!allMessages.length) showChatState('暂无消息，发个文字或文件试试', false);
    refreshSelectUI();
  }

  function searchHighlight(text, kw) {
    const safe = escapeHtml(String(text || ''));
    if (!kw) return safe;
    const i = safe.toLocaleLowerCase().indexOf(kw.toLocaleLowerCase());
    if (i < 0) return safe;
    return safe.slice(0, i) + '<em>' + safe.slice(i, i + kw.length) + '</em>' + safe.slice(i + kw.length);
  }

  function searchCatLabel(cat) {
    const hit = SEARCH_GRID.find(g => g[0] === cat);
    return hit ? hit[1] : '';
  }

  // 2026-12-20 -> 12月20日，给筛选胶囊用
  function cnDayLabel(s) {
    const p = String(s || '').split('-');
    if (p.length !== 3 || !p[0]) return String(s || '');
    return `${Number(p[1])}月${Number(p[2])}日`;
  }

  function clearSearchDate() {
    searchState.dateStart = '';
    searchState.dateEnd = '';
    searchState.dateLabel = '';
    if (searchCalendar) searchCalendar.setValue('');
  }

  function searchActive() {
    return !!(searchState.kw.trim() || (searchState.cat && searchState.cat !== 'all') || searchState.dateStart || searchState.dateEnd);
  }

  function renderSearchChips() {
    if (!searchChipsEl) return;
    searchChipsEl.innerHTML = '';
    // 只读标签：不再带小 ×（右侧已有统一的 × 负责清空）
    const add = (text) => {
      const s = document.createElement('span');
      s.className = 'search-chip';
      s.textContent = text;
      searchChipsEl.appendChild(s);
    };
    if (searchState.cat && searchState.cat !== 'all' && searchState.cat !== 'date') {
      add(searchCatLabel(searchState.cat));
    }
    if (searchState.dateLabel) {
      add(searchState.dateLabel);
    }
    // 有筛选胶囊时隐藏输入框的「搜索」占位字，避免和胶囊并排重复；没有胶囊时恢复
    if (searchInputEl) {
      searchInputEl.placeholder = searchChipsEl.children.length ? '' : '搜索';
    }
  }

  // 日期面板展开/收起统一走这里：带高度过渡，不再硬切 display
  function setDatePanelOpen(open) {
    if (!searchDatePanelEl) return;
    if (open) {
      searchDatePanelEl.style.display = 'block';
      searchDatePanelEl.classList.remove('closing');
      searchDatePanelEl.classList.add('opening');
    } else {
      if (searchDatePanelEl.style.display !== 'block') return;
      searchDatePanelEl.style.display = 'none';
      searchDatePanelEl.classList.remove('opening');
    }
  }

  // 搜索与收藏列表 1:1 复刻主界面气泡渲染（直接复用 createMessageNode，保留原函数名兼容）
  function buildResultRow(m, kw, scope) {
    const host = scope || searchResultListEl;
    // 只返回主界面同款气泡节点：点击打开大图/复制/打开文件全由气泡本体 createMessageNode 处理，
    // 行内左侧空白不绑定任何点击动作，滑动浏览时不会误触进大图
    return createMessageNode(m, host);
  }

  function renderSearchResults() {
  if (!searchState.open || !searchResultListEl) return;
  renderSearchChips();
  const active = searchActive();
  // 分类筛选栏（和日期面板）常驻在结果上方，可随时切换；不再整块隐藏成「结果页」
  refreshSearchGridActive();
  searchResultListEl.classList.toggle('show', active);
  searchResultListEl.innerHTML = '';
  if (!active) return;
  const kw = searchState.kw.trim();
  const filtered = searchFiltered();
  if (!filtered.length) {
  const empty = document.createElement('div');
  empty.className = 'search-empty';
  empty.textContent = '未找到相关内容';
  searchResultListEl.appendChild(empty);
  return;
  }
  const items = filtered.slice(0, searchState.batch);
  let lastDate = '';
  items.forEach(m => {
  const d = m.date || (m.ts ? dateStr(new Date(Number(m.ts) * 1000)) : '未知日期');
  if (d !== lastDate) {
  const sep = document.createElement('div');
  sep.className = 'date-sep';
  const sp = document.createElement('span');
  sp.textContent = formatCenterTime({ date: d }) || d;
  sep.appendChild(sp);
  searchResultListEl.appendChild(sep);
  lastDate = d;
  }
  // 节点与点击行为全部来自主界面 createMessageNode：点图看大图、点文字复制、点文件打开（1:1 复刻）
  const row = buildResultRow(m, kw, searchResultListEl);
  searchResultListEl.appendChild(row);
  });
  if (filtered.length > items.length) {
  const more = document.createElement('button');
  more.type = 'button';
  more.className = 'search-load-more';
  more.textContent = '加载更早内容';
  more.addEventListener('click', () => {
  searchState.batch += SEARCH_PAGE_SIZE;
  renderSearchResults();
  });
  searchResultListEl.appendChild(more);
  }
  }

  let searchRenderScheduled = false;
  function scheduleRenderSearchResults() {
    if (!searchState.open || searchRenderScheduled) return;
    searchRenderScheduled = true;
    requestAnimationFrame(() => {
      searchRenderScheduled = false;
      renderSearchResults();
    });
  }

  function createCalendarPanel(opts) {
    const config = opts || {};
    const mount = config.mount;
    if (!mount) {
      throw new Error('createCalendarPanel: 缺少 mount 容器');
    }

    const onPick = typeof config.onPick === 'function' ? config.onPick : function() {};
    const onClear = typeof config.onClear === 'function' ? config.onClear : function() {};

    // 补零格式化
    function pad2(n) {
      return n < 10 ? '0' + n : '' + n;
    }

    // 生成 YYYY-MM-DD（month 为 1~12）
    function formatDateStr(y, m, d) {
      return `${y}-${pad2(m)}-${pad2(d)}`;
    }

    // 生成中文完整日期
    function formatCnDate(y, m, d) {
      return `${y}年${m}月${d}日`;
    }

    // 严格按本地时间解析 YYYY-MM-DD，避免 new Date(str) 的 UTC 偏移
    function parseDateStr(str) {
      if (typeof str !== 'string') return null;
      const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(str.trim());
      if (!match) return null;
      const y = parseInt(match[1], 10);
      const m = parseInt(match[2], 10);
      const d = parseInt(match[3], 10);
      const dt = new Date(y, m - 1, d);
      if (dt.getFullYear() !== y || dt.getMonth() !== m - 1 || dt.getDate() !== d) {
        return null;
      }
      return { y: y, m: m, d: d };
    }

    // 计算指定年月天数（month 为 1~12）
    function getDaysInMonth(y, m) {
      return new Date(y, m, 0).getDate();
    }

    // 获取当天本地 YYYY-MM-DD
    function getTodayStr() {
      const now = new Date();
      return formatDateStr(now.getFullYear(), now.getMonth() + 1, now.getDate());
    }

    // 初始化状态
    const initParsed = parseDateStr(config.value);
    const nowInit = new Date();
    let selectedStr = initParsed ? formatDateStr(initParsed.y, initParsed.m, initParsed.d) : '';
    let viewYear = initParsed ? initParsed.y : nowInit.getFullYear();
    let viewMonth = initParsed ? initParsed.m : nowInit.getMonth() + 1; // 1~12

    // 构建静态骨架
    const root = document.createElement('div');
    root.className = 'cal-panel';
    root.setAttribute('role', 'region');
    root.setAttribute('aria-label', '日期筛选月历');

    // 顶部栏
    const header = document.createElement('div');
    header.className = 'cal-header';

    const prevBtn = document.createElement('button');
    prevBtn.type = 'button';
    prevBtn.className = 'cal-nav-btn';
    prevBtn.setAttribute('data-action', 'prev');
    prevBtn.setAttribute('aria-label', '上个月');
    prevBtn.textContent = '‹';

    const titleEl = document.createElement('div');
    titleEl.className = 'cal-title';
    titleEl.setAttribute('aria-live', 'polite');

    const nextBtn = document.createElement('button');
    nextBtn.type = 'button';
    nextBtn.className = 'cal-nav-btn';
    nextBtn.setAttribute('data-action', 'next');
    nextBtn.setAttribute('aria-label', '下个月');
    nextBtn.textContent = '›';

    header.appendChild(prevBtn);
    header.appendChild(titleEl);
    header.appendChild(nextBtn);

    // 星期表头
    const weekdaysEl = document.createElement('div');
    weekdaysEl.className = 'cal-weekdays';
    const weekLabels = ['日', '一', '二', '三', '四', '五', '六'];
    for (let i = 0; i < weekLabels.length; i++) {
      const wd = document.createElement('div');
      wd.className = 'cal-weekday';
      wd.textContent = weekLabels[i];
      weekdaysEl.appendChild(wd);
    }

    // 日期网格（固定 6 行 42 格）
    const gridEl = document.createElement('div');
    gridEl.className = 'cal-grid';

    // 底部栏
    const footer = document.createElement('div');
    footer.className = 'cal-footer';

    const clearBtn = document.createElement('button');
    clearBtn.type = 'button';
    clearBtn.className = 'cal-clear-btn';
    clearBtn.setAttribute('data-action', 'clear');
    clearBtn.textContent = '全部日期';

    const statusEl = document.createElement('div');
    statusEl.className = 'cal-status';

    footer.appendChild(clearBtn);
    footer.appendChild(statusEl);

    root.appendChild(header);
    root.appendChild(weekdaysEl);
    root.appendChild(gridEl);
    root.appendChild(footer);
    mount.appendChild(root);

    // 渲染网格与状态文字
    function render() {
      titleEl.textContent = `${viewYear}年${viewMonth}月`;

      const todayStr = getTodayStr();
      const firstWeekday = new Date(viewYear, viewMonth - 1, 1).getDay(); // 0=日
      const totalDays = getDaysInMonth(viewYear, viewMonth);

      // 清空旧节点
      while (gridEl.firstChild) {
        gridEl.removeChild(gridEl.firstChild);
      }

      const frag = document.createDocumentFragment();

      // 末尾整行全空就不占位，免得日历和底栏之间空出一条整行的缝
      const totalCells = Math.ceil((firstWeekday + totalDays) / 7) * 7;
      for (let cellIdx = 0; cellIdx < totalCells; cellIdx++) {
        const dayNum = cellIdx - firstWeekday + 1;
        if (dayNum < 1 || dayNum > totalDays) {
          const blank = document.createElement('div');
          blank.className = 'cal-cell-empty';
          blank.setAttribute('aria-hidden', 'true');
          frag.appendChild(blank);
        } else {
          const dateStr = formatDateStr(viewYear, viewMonth, dayNum);
          const isSelected = dateStr === selectedStr;
          const isToday = dateStr === todayStr;

          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'cal-day' + (isToday ? ' is-today' : '') + (isSelected ? ' is-selected' : '');
          btn.setAttribute('data-date', dateStr);
          btn.setAttribute('aria-label', formatCnDate(viewYear, viewMonth, dayNum));
          btn.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
          btn.textContent = '' + dayNum;
          frag.appendChild(btn);
        }
      }

      gridEl.appendChild(frag);

      // 更新底部选中日期显示
      const parsedSel = parseDateStr(selectedStr);
      statusEl.textContent = parsedSel ? formatCnDate(parsedSel.y, parsedSel.m, parsedSel.d) : '未限定日期';
      clearBtn.disabled = !selectedStr;
    }

    // 统一事件委托（使用 click + CSS touch-action: manipulation，避免 300ms 延迟与误触）
    function handleClick(e) {
      const target = e.target;
      const btn = target && target.closest ? target.closest('button') : null;
      if (!btn || !root.contains(btn)) return;

      const action = btn.getAttribute('data-action');
      if (action === 'prev') {
        if (viewMonth === 1) {
          viewYear -= 1;
          viewMonth = 12;
        } else {
          viewMonth -= 1;
        }
        render();
        return;
      }

      if (action === 'next') {
        if (viewMonth === 12) {
          viewYear += 1;
          viewMonth = 1;
        } else {
          viewMonth += 1;
        }
        render();
        return;
      }

      if (action === 'clear') {
        selectedStr = '';
        render();
        onClear();
        return;
      }

      const picked = btn.getAttribute('data-date');
      if (picked) {
        selectedStr = picked;
        render();
        onPick(picked);
      }
    }

    root.addEventListener('click', handleClick);
    render();

    return {
      setValue: function(dateStr) {
        const parsed = parseDateStr(dateStr);
        if (parsed) {
          selectedStr = formatDateStr(parsed.y, parsed.m, parsed.d);
          viewYear = parsed.y;
          viewMonth = parsed.m;
        } else {
          selectedStr = '';
        }
        render();
      },
      destroy: function() {
        root.removeEventListener('click', handleClick);
        if (root.parentNode) {
          root.parentNode.removeChild(root);
        }
      }
    };
  }

  function renderDateQuick() {
    if (!searchDateQuickEl) return;
    searchDateQuickEl.innerHTML = '';
    SEARCH_DATE_QUICK.forEach(([key, label]) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = label;
      b.className = searchState.dateLabel === label ? 'on' : '';
      b.addEventListener('click', () => applyQuickDate(key, label));
      searchDateQuickEl.appendChild(b);
    });
  }

  function applyQuickDate(key, label) {
    // 再点一次同一个快捷项 = 撤销；日历留在原地，方便接着挑
    if (searchState.dateLabel === label && searchState.dateStart) {
      clearSearchDate();
      searchState.batch = SEARCH_PAGE_SIZE;
      renderDateQuick();
      refreshSearchGridActive();
      renderSearchResults();
      return;
    }
    const now = new Date();
    let end = dateStr(now);
    let start = end;
    if (key === 'yesterday') {
      const y = new Date(now.getTime() - 86400000);
      start = dateStr(y);
      end = start;
    } else if (key === '7d') start = dateStr(new Date(now.getTime() - 6 * 86400000));
    else if (key === '30d') start = dateStr(new Date(now.getTime() - 29 * 86400000));
    else if (key === 'month') start = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-01`;
    searchState.dateStart = start;
    searchState.dateEnd = end;
    searchState.dateLabel = label;
    searchState.batch = SEARCH_PAGE_SIZE;
    if (searchCalendar) searchCalendar.setValue(start === end ? start : '');
    renderDateQuick();
    refreshSearchGridActive();
    renderSearchResults();
  }

  // 清空关键词 + 分类 + 日期，收起日历；搜索页本身留着（右侧 × / 返回键共用）
  function clearSearchFilters() {
    searchState.kw = '';
    searchState.cat = '';
    clearSearchDate();
    searchState.batch = SEARCH_PAGE_SIZE;
    if (searchInputEl) {
      searchInputEl.value = '';
      try { searchInputEl.blur(); } catch (err) {}
    }
    setDatePanelOpen(false);
    renderDateQuick();
    refreshSearchGridActive();
    renderSearchResults();
  }

  // 头部右侧 × / 手机返回：有筛选或日历展开时先清空并留在搜索页；已经干干净净再关闭搜索页
  function exitSearchToCategory() {
    const hasFilter = !!(searchState.kw.trim() || searchState.cat || searchState.dateStart
      || searchState.dateEnd || searchState.dateLabel || isDatePanelOpen());
    if (!hasFilter) { closeSearchPage(); return; }
    clearSearchFilters();
  }

  function refreshSearchGridActive() {
    if (!searchGridEl) return;
    const dateOpen = isDatePanelOpen();
    Array.prototype.forEach.call(searchGridEl.children, (b) => {
      const val = b.getAttribute('data-cat');
      let on = false;
      if (val === 'date') on = dateOpen;
      else if (val === 'all') on = !searchState.cat && !dateOpen;
      else on = searchState.cat === val;
      b.classList.toggle('on', on);
    });
    // 空态跟着状态走：一有筛选或关键词就收起来
    const idle = document.getElementById('searchIdle');
    if (idle) idle.style.display = (dateOpen || searchActive()) ? 'none' : '';
  }

  let searchGridStopTimer = null;
  let searchLastScrollTop = 0;

  function setSearchGridRetracted(retracted) {
  if (!searchGridEl) return;
  if (retracted && isDatePanelOpen()) retracted = false;
  searchGridEl.classList.toggle('retracted', !!retracted);
  }

  function resetSearchGridBar() {
  clearTimeout(searchGridStopTimer);
  searchGridStopTimer = null;
  searchLastScrollTop = searchBodyEl ? searchBodyEl.scrollTop : 0;
  setSearchGridRetracted(false);
  }

  function renderSearchGrid() {
  if (!searchGridEl) return;
  searchGridEl.innerHTML = '';
  SEARCH_GRID.forEach(([val, label]) => {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'search-grid-item';
  b.setAttribute('data-cat', val);
  b.innerHTML = (SEARCH_ICONS[val] || '') + '<span>' + label + '</span>';
  b.addEventListener('click', () => {
  setSearchGridRetracted(false);
  if (val === 'date') {
  setDatePanelOpen(!isDatePanelOpen());
  renderDateQuick();
  refreshSearchGridActive();
  return;
  }
  searchState.cat = val === 'all' ? '' : val;
  searchState.batch = SEARCH_PAGE_SIZE;
  setDatePanelOpen(false);
  refreshSearchGridActive();
  renderSearchResults();
  });
  searchGridEl.appendChild(b);
  });
  refreshSearchGridActive();
  }

  function isDatePanelOpen() {
  return !!(searchDatePanelEl && searchDatePanelEl.style.display === 'block');
  }

  function openSearchPage() {
  if (searchState.open) return;
  // 重新打开搜索页：让上一次离开动画还没跑完的收尾定时器全部作废，免得它们把新页面又藏起来
  searchLeaveSeq++;
  if (searchPageEl) searchPageEl.classList.remove('leaving');
  searchState.open = true;
  searchState.kw = '';
  searchState.cat = '';
  clearSearchDate();
  searchState.batch = SEARCH_PAGE_SIZE;
  if (searchInputEl) searchInputEl.value = '';
  if (searchBodyEl) searchBodyEl.scrollTop = 0;
  setDatePanelOpen(false);
  resetSearchGridBar();
  renderSearchGrid();
  renderDateQuick();
  syncSearchChrome();
  renderSearchResults();
  setTimeout(() => { try { searchInputEl.focus(); } catch (err) {} }, 120);
  }

  function closeSearchPage() {
  if (!searchState.open) return;
  searchLeaveSeq++;
  resetSearchGridBar();
  if (searchPageEl) searchPageEl.classList.remove('leaving');
  searchState.open = false;
  if (searchInputEl) searchInputEl.blur();
  syncSearchChrome();
  }

  // 点结果跳转：搜索页先淡出，再滚动定位到那条消息，衔接最顺
  // searchLeaveSeq 是「这是第几次离开」的编号：定时器到点时发现编号变了，说明期间用户又开了搜索页，就什么都不做
  function leaveSearchPageTo(after) {
    if (!searchState.open) { after(); return; }
    if (!searchPageEl) { closeSearchPage(); after(); return; }
    const seq = ++searchLeaveSeq;
    searchState.open = false;
    if (searchInputEl) searchInputEl.blur();
    searchPageEl.classList.add('leaving');
    // .22s 的淡出过渡：过渡到一半时主页开始滚动，两边叠在一起最自然
    setTimeout(() => { if (seq === searchLeaveSeq) after(); }, 110);
    setTimeout(() => {
      if (seq !== searchLeaveSeq) return;
      searchPageEl.classList.remove('leaving');
      syncSearchChrome();
    }, 240);
  }

  (function setupSearchPage() {
  if (!searchInputEl || !searchBodyEl) return;
  // 月历面板：选到具体某一天，dayStart=dayEnd=那天
  const calMountEl = document.getElementById('searchCalMount');
  if (calMountEl && !searchCalendar) {
  searchCalendar = createCalendarPanel({
  mount: calMountEl,
  value: '',
  onPick(picked) {
  // 再点一次同一天就是擦掉：只取消这一天，日历面板留着让人接着挑
  const same = searchState.dateStart === picked && searchState.dateEnd === picked;
  if (same) {
  searchState.dateStart = '';
  searchState.dateEnd = '';
  searchState.dateLabel = '';
  if (searchCalendar) searchCalendar.setValue('');
  } else {
  searchState.dateStart = picked;
  searchState.dateEnd = picked;
  searchState.dateLabel = cnDayLabel(picked);
  }
  searchState.batch = SEARCH_PAGE_SIZE;
  if (searchInputEl) { try { searchInputEl.blur(); } catch (err) {} }
  setDatePanelOpen(true);
  setSearchGridRetracted(false);
  refreshSearchGridActive();
  renderDateQuick();
  renderSearchResults();
  },
  onClear() {
  searchState.dateStart = '';
  searchState.dateEnd = '';
  searchState.dateLabel = '';
  searchState.batch = SEARCH_PAGE_SIZE;
  setSearchGridRetracted(false);
  refreshSearchGridActive();
  renderDateQuick();
  renderSearchResults();
  }
  });
  }
  let debounceTimer = null;
  searchInputEl.addEventListener('input', () => {
  searchState.kw = searchInputEl.value;
  searchState.batch = SEARCH_PAGE_SIZE;
  setSearchGridRetracted(false);
  if (debounceTimer) clearTimeout(debounceTimer);
  debounceTimer = setTimeout(renderSearchResults, 120);
  });
  searchInputEl.addEventListener('keydown', (e) => {
  // 电脑端：Esc 关闭搜索页（叉按钮已经去掉，这是键盘上的关闭方式）
  if (e.key === 'Escape') { closeSearchPage(); e.preventDefault(); return; }
  if (e.key === 'Backspace' && !searchInputEl.value) {
  if (searchState.dateLabel) {
  clearSearchDate();
  searchState.batch = SEARCH_PAGE_SIZE;
  renderDateQuick();
  setDatePanelOpen(true);
  setSearchGridRetracted(false);
  refreshSearchGridActive();
  renderSearchResults();
  } else if (searchState.cat) {
  searchState.cat = '';
  searchState.batch = SEARCH_PAGE_SIZE;
  setSearchGridRetracted(false);
  refreshSearchGridActive();
  renderSearchResults();
  }
  }
  });
  searchBodyEl.addEventListener('scroll', () => {
  if (document.activeElement === searchInputEl) searchInputEl.blur();
  const st = searchBodyEl.scrollTop;
  const dy = st - searchLastScrollTop;
  searchLastScrollTop = st;
  clearTimeout(searchGridStopTimer);
  searchGridStopTimer = null;
  if (isDatePanelOpen() || st <= 8) {
  setSearchGridRetracted(false);
  return;
  }
  if (dy > 4 && st > 12) {
  setSearchGridRetracted(true);
  } else if (dy < -4) {
  setSearchGridRetracted(false);
  }
  // 停止滚动 180ms 后下拉栏平滑滑出供选择分类/日期
  searchGridStopTimer = setTimeout(() => {
  searchGridStopTimer = null;
  setSearchGridRetracted(false);
  }, 180);
  }, { passive: true });
  })();

  // ===== 收藏夹（两端与搜索页同款纵向淡入过渡；顶栏与搜索页同款搜索框）=====
  const favState = { open: false };
  const favPageEl = document.getElementById('favPage');
  const favListEl = document.getElementById('favList');
  const favSearchInputEl = document.getElementById('favSearchInput');
  let favKeyword = '';

  function favItems() {
  const kw = favKeyword.trim().toLocaleLowerCase();
  return allMessages
  .filter(m => m && m.starred)
  .filter(m => {
  if (!kw) return true;
  return [m.filename, m.saved_name, m.content, m.device_name].some(v =>
  String(v || '').toLocaleLowerCase().includes(kw));
  })
  .sort((a, b) => (Number(b.ts) || 0) - (Number(a.ts) || 0));
  }

  // 收藏条目打开兼容函数：图片直接定位大图气泡并走主界面同款共享元素看图，文字复制、文件调系统打开
  function openFavItem(m, thumbEl) {
  if (!m) return;
  if (m.type === 'image') {
  const imgs = favItems().filter(x => x && x.type === 'image' && !x._pending);
  let thumb = thumbEl || null;
  if (!thumb && favListEl) {
  const wrap = favListEl.querySelector(`.msg-wrap[data-id="${String(m.id)}"]`);
  if (wrap) thumb = wrap.querySelector('.img-bubble img');
  }
  if (thumb && !thumb.getAttribute('src') && thumb.dataset.src) {
  thumb.src = thumb.dataset.src;
  delete thumb.dataset.src;
  }
  if (thumb && !(thumb.getBoundingClientRect().width > 0)) thumb = null;
  openImageViewer(m, thumb, favListEl, imgs);
  return;
  }
  if (m.type === 'text') {
  copyText(m.content || '');
  return;
  }
  openWithSystem(m);
  }

  function renderFavList() {
  if (!favListEl) return;
  favListEl.innerHTML = '';
  const items = favItems();
  if (!items.length) {
  const empty = document.createElement('div');
  if (favKeyword.trim()) {
  empty.className = 'search-empty';
  empty.textContent = '未找到相关内容';
  } else {
  // 空态只给一颗灰星，不配任何文字说明
  empty.className = 'search-empty fav-empty';
  empty.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.6l2.62 5.31 5.86.85-4.24 4.13 1 5.84L12 16.98l-5.24 2.75 1-5.84L3.52 9.76l5.86-.85z"/></svg>';
  }
  favListEl.appendChild(empty);
  return;
  }
  let lastDate = '';
  items.forEach(m => {
  const d = m.date || (m.ts ? dateStr(new Date(Number(m.ts) * 1000)) : '未知日期');
  if (d !== lastDate) {
  const sep = document.createElement('div');
  sep.className = 'date-sep';
  const sp = document.createElement('span');
  sp.textContent = formatCenterTime({ date: d }) || d;
  sep.appendChild(sp);
  favListEl.appendChild(sep);
  lastDate = d;
  }
  const node = createMessageNode(m, favListEl);
  favListEl.appendChild(node);
  });
  }

  function openFavPage() {
  if (favState.open) return;
  if (searchState.open) closeSearchPage();
  favState.open = true;
  favKeyword = '';
  if (favSearchInputEl) favSearchInputEl.value = '';
  renderFavList();
  if (favPageEl) {
  favPageEl.classList.add('open');
  favPageEl.setAttribute('aria-hidden', 'false');
  }
  }

  function closeFavPage() {
  if (!favState.open) return;
  favState.open = false;
  favKeyword = '';
  if (favSearchInputEl) {
  favSearchInputEl.value = '';
  try { favSearchInputEl.blur(); } catch (err) {}
  }
  if (favPageEl) {
  favPageEl.classList.remove('open');
  favPageEl.setAttribute('aria-hidden', 'true');
  }
  }

  // 收藏页右上角 ×：有搜索词先清空搜索，没有就关闭收藏页
  function onFavHeaderClose() {
  if (favKeyword.trim()) {
  favKeyword = '';
  if (favSearchInputEl) {
  favSearchInputEl.value = '';
  try { favSearchInputEl.blur(); } catch (err) {}
  }
  renderFavList();
  return;
  }
  closeFavPage();
  }

  if (favSearchInputEl) {
  favSearchInputEl.addEventListener('input', () => {
  favKeyword = favSearchInputEl.value;
  renderFavList();
  });
  favSearchInputEl.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { onFavHeaderClose(); e.preventDefault(); }
  });
  }

  // 搜索 / 收藏气泡长按横栏：1:1 复刻主界面 mobileBarItems 并附加「定位原文位置」
  function listBarItems(msg, mode, onLocate, onSelect) {
  const items = [];
  const locateAct = onLocate || (mode === 'search'
  ? () => leaveSearchPageTo(() => locateMessage(msg.id))
  : () => { closeFavPage(); locateMessage(msg.id); });
  const selectAct = onSelect || (() => {
  if (mode === 'search') closeSearchPage(); else closeFavPage();
  toggleSelectMode(true);
  selected.add(msg.id);
  refreshSelectUI();
  });
  if (msg.type === 'text') {
  items.push({ label: '复制', icon: 'copy', act: () => copyText(msg.content || '') });
  items.push({ label: '转发', icon: 'forward', act: () => forwardMsg(msg) });
  items.push({ label: '定位原文位置', icon: 'locate', act: locateAct });
  items.push({ label: msg.starred ? '取消收藏' : '收藏', icon: msg.starred ? 'starOff' : 'star', act: () => toggleStar(msg.id) });
  items.push({ label: '删除', icon: 'trash', danger: true, act: () => deleteMsg(msg, false) });
  return items;
  }
  if (msg.type !== 'image') {
  items.push({ label: '打开文件地址', icon: 'folder', act: () => openFileLocation(msg) });
  }
  items.push({ label: '转发', icon: 'forward', act: () => forwardMsg(msg) });
  items.push({ label: '定位原文位置', icon: 'locate', act: locateAct });
  items.push({ label: msg.starred ? '取消收藏' : '收藏', icon: msg.starred ? 'starOff' : 'star', act: () => toggleStar(msg.id) });
  items.push({ label: '删除', icon: 'trash', danger: true, act: () => deleteMsg(msg, false) });
  items.push({ label: '多选', icon: 'select', act: selectAct });
  return items;
  }

  function favBarItems(msg) {
  return listBarItems(msg, 'fav');
  }

  function favMenuItems(msg) {
  const items = [];
  if (msg.type === 'text') items.push({ label: '复制文字', icon: 'copy', act: () => copyText(msg.content || '') });
  items.push({ label: '转发', icon: 'forward', act: () => forwardMsg(msg) });
  items.push({ label: '定位原文位置', icon: 'locate', act: () => { closeFavPage(); locateMessage(msg.id); } });
  items.push({ label: msg.starred ? '取消收藏' : '收藏', icon: msg.starred ? 'starOff' : 'star', act: () => toggleStar(msg.id) });
  items.push({ sep: true });
  items.push({ label: '删除', icon: 'trash', danger: true, act: () => deleteMsg(msg, false) });
  items.push({ sep: true });
  items.push({ label: '多选', icon: 'select', act: () => { closeFavPage(); toggleSelectMode(true); selected.add(msg.id); refreshSelectUI(); } });
  return items;
  }

  // 搜索结果与收藏列表统一气泡长按 / 右键委托（1:1 复刻主界面交互）
  function bindListBubbleContextMenu(listEl, mode) {
  if (!listEl) return;
  listEl.addEventListener('contextmenu', (e) => {
  if (e.target.closest && e.target.closest('textarea, input')) return;
  if (e.target.closest && e.target.closest('.text-bubble.selectable')) {
  if (!isDesktop) { e.preventDefault(); e.stopPropagation(); }
  return;
  }
  const wrap = e.target.closest && e.target.closest('.msg-wrap');
  const bubble = e.target.closest && e.target.closest('.bubble');
  if (!wrap || !bubble || !wrap.contains(bubble)) return;
  const id = wrap.dataset.id;
  const msg = msgMap.get(id) || allMessages.find(m => m && String(m.id) === String(id));
  if (!msg) return;
  e.preventDefault();
  e.stopPropagation();
  const onLocate = mode === 'search'
  ? () => leaveSearchPageTo(() => locateMessage(msg.id))
  : () => { closeFavPage(); locateMessage(msg.id); };
  const onSelect = () => {
  if (mode === 'search') closeSearchPage(); else closeFavPage();
  toggleSelectMode(true);
  selected.add(msg.id);
  refreshSelectUI();
  };
  if (!isDesktop) {
  if (msg.type === 'text') { enterTextSelect(msg, bubble); return; }
  showCtxBar(listBarItems(msg, mode, onLocate, onSelect), bubble.getBoundingClientRect());
  return;
  }
  showCtx(e.clientX, e.clientY, msg, bubble.getBoundingClientRect(), {
  bubble,
  onLocate,
  onSelect
  });
  });
  }
  bindListBubbleContextMenu(favListEl, 'fav');
  bindListBubbleContextMenu(searchResultListEl, 'search');

  function locateMessage(id) {
    const msg = allMessages.find(m => m.id === id);
    if (!msg) { toast('该消息已删除'); return; }
    if (selectMode) toggleSelectMode(false);
    closeCtx();
    renderAll();
    requestAnimationFrame(() => {
      const target = chatBox.querySelector(`.msg-wrap[data-id="${id}"]`);
      if (!target) { toast('该消息已删除'); return; }
      target.tabIndex = -1;
      target.scrollIntoView({ block: 'center', behavior: 'smooth' });
      target.classList.add('locate-flash');
      setTimeout(() => target.classList.remove('locate-flash'), 1900);
    });
  }

  // ===== 多选：输入胶囊淡出，多选栏原位顶替 =====
  function toggleSelectMode(on) {
    selectMode = on === undefined ? !selectMode : on;
    selected.clear();
    chatBox.classList.toggle('select-mode', selectMode);
    const app = document.querySelector('.app');
    if (app) app.classList.toggle('selecting', selectMode);
    const bar = document.getElementById('selBar');
    if (bar) bar.classList.toggle('show', selectMode);
    document.getElementById('selBtn').classList.toggle('on', selectMode);
    refreshSelectUI();
  }

  function visibleIds() {
    return Array.from(chatBox.querySelectorAll('.msg-wrap')).map(w => w.dataset.id);
  }

  function refreshSelectUI() {
    const cnt = document.getElementById('selCount');
    if (cnt) cnt.textContent = `已选${selected.size}项`;
    document.querySelectorAll('[data-selection-action]').forEach(btn => {
      btn.disabled = selected.size === 0;
    });
    const selBtn = document.getElementById('selBtn');
    if (selBtn) selBtn.setAttribute('aria-pressed', selectMode ? 'true' : 'false');
    chatBox.querySelectorAll('.msg-wrap').forEach(w => {
      const c = w.querySelector('.msg-check');
      if (c) {
        c.classList.toggle('checked', selected.has(w.dataset.id));
        c.setAttribute('aria-checked', selected.has(w.dataset.id) ? 'true' : 'false');
      }
    });
    const txt = document.getElementById('selAllTxt');
    if (txt) {
      const ids = visibleIds();
      const all = ids.length > 0 && ids.every(id => selected.has(id));
      txt.textContent = all ? '取消全选' : '全选';
    }
    updateJumpBottom();
  }

  function toggleSelectAll() {
    const ids = visibleIds();
    if (!ids.length) { toast('没有可选择的消息'); return; }
    const all = ids.every(id => selected.has(id));
    if (all) selected.clear();
    else ids.forEach(id => selected.add(id));
    refreshSelectUI();
  }

  // ===== 转发：手机端走原生分享面板（微信/QQ 等），电脑端退回复制文件 =====
  function forwardMsg(msg) {
    if (!msg) return;
    if (hasAndroidBridge() && typeof window.Android.share === 'function') {
      try {
        window.Android.share(JSON.stringify([{
          id: msg.id, type: msg.type, saved_name: msg.saved_name || '',
          filename: msg.filename || '', content: msg.content || '', size: msg.size || 0
        }]));
        return;
      } catch (err) {}
    }
    if (msg.type === 'text') { copyText(msg.content || ''); return; }
    if (hasDesktopApi() && msg.saved_name) { copyFiles([msg.saved_name]); return; }
    toast('当前环境不支持转发');
  }

  function forwardSelected() {
    const ids = Array.from(selected);
    if (!ids.length) { toast('请先选择消息'); return; }
    const list = ids.map(id => msgMap.get(id)).filter(Boolean).map(m => ({
      id: m.id, type: m.type, saved_name: m.saved_name || '',
      filename: m.filename || '', content: m.content || '', size: m.size || 0
    }));
    if (hasAndroidBridge() && typeof window.Android.share === 'function') {
      try { window.Android.share(JSON.stringify(list)); return; } catch (err) {}
    }
    const files = list.filter(x => x.saved_name).map(x => x.saved_name);
    if (files.length && hasDesktopApi()) { copyFiles(files); return; }
    const texts = list.filter(x => x.type === 'text').map(x => x.content);
    if (texts.length) { copyText(texts.join('\n')); return; }
    toast('当前环境不支持转发');
  }

  async function starSelected() {
    const ids = Array.from(selected);
    if (!ids.length) { toast('请先选择消息'); return; }
    let succeeded = 0;
    for (const id of ids) {
      const m = msgMap.get(id);
      if (m && m.starred) continue;
      try {
        const res = await fetch(`/api/star/${id}`, { method: 'POST' });
        if (!res.ok) continue;
        const data = await res.json();
        applyStarMark(id, !!data.starred);
        succeeded++;
      } catch (err) {}
    }
    toast(succeeded ? `已收藏 ${succeeded} 项${succeeded < ids.length ? '，部分失败请重试' : ''}` : '收藏失败，请检查连接');
    if (succeeded === ids.length) toggleSelectMode(false);
  }

  function toggleSelect(id) {
    if (selected.has(id)) selected.delete(id); else selected.add(id);
    refreshSelectUI();
  }

  function selectedFiles() {
    return Array.from(selected)
      .map(id => msgMap.get(id))
      .filter(m => m && m.saved_name)
      .map(m => m.saved_name);
  }

  function copySelectedFiles() {
    const names = selectedFiles();
    if (!names.length) { toast('所选内容里没有文件'); return; }
    copyFiles(names);
  }

  async function deleteSelected() {
    const ids = Array.from(selected);
    if (!ids.length) { toast('请先选择消息'); return; }
    if (!(await askConfirm(`确定删除选中的 ${ids.length} 条消息吗？（仅删除记录，本地文件保留）`))) return;
    try {
      const res = await fetch('/api/delete_batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ids })
      });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      ids.forEach(removeMessage);
      toggleSelectMode(false);
      toast('已删除');
    } catch (err) { toast('删除失败，请检查连接后重试'); }
  }

  // ===== 弹出菜单：浅色液态玻璃 + 18px 极简线性 SVG =====
  const ctxMenu = document.getElementById('ctxMenu');
  const editMenu = document.getElementById('editMenu');
  const moreMenu = document.getElementById('moreMenu');
  const ctxBar = document.getElementById('ctxBar');
  const GLASS_EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';

  // 与顶栏同一套线性图标：18px、stroke-width 1.75
  const MENU_ICONS = {
    star: '<path d="M12 4.3l2.42 4.9 5.41.79-3.92 3.82.93 5.39L12 16.66l-4.84 2.54.93-5.39L4.17 9.99l5.41-.79z"/>',
    copy: '<rect x="8.6" y="8.6" width="11.8" height="11.8" rx="2.2"/><path d="M5.4 15.4V5.6A2.2 2.2 0 0 1 7.6 3.4h9.8"/>',
    forward: '<path d="M14 5h5v5"/><path d="M19 5l-8 8"/><path d="M19 14v4a1.6 1.6 0 0 1-1.6 1.6H6.6A1.6 1.6 0 0 1 5 18V6.6A1.6 1.6 0 0 1 6.6 5h4"/>',
    star: '<path d="M12 3.6l2.5 5.1 5.6.8-4 3.9.95 5.6L12 16.4 6.95 19l.95-5.6-4-3.9 5.6-.8z"/>',
    starOff: '<path d="M12 3.6l2.5 5.1 5.6.8-4 3.9.95 5.6L12 16.4 6.95 19l.95-5.6-4-3.9 5.6-.8z"/><path d="M4 4l16 16"/>',
    trash: '<path d="M4 7h16"/><path d="M9.5 7V4.8a1.3 1.3 0 0 1 1.3-1.3h2.4a1.3 1.3 0 0 1 1.3 1.3V7"/><path d="M6.5 7l.8 11.4a1.6 1.6 0 0 0 1.6 1.6h6.2a1.6 1.6 0 0 0 1.6-1.6L17.5 7"/><path d="M10.5 11v5M13.5 11v5"/>',
    select: '<path d="M4 7l2 2 3.5-3.5"/><path d="M4 16l2 2 3.5-3.5"/><path d="M13 7h7"/><path d="M13 17h7"/>',
    folder: '<path d="M3.5 7.2A1.7 1.7 0 0 1 5.2 5.5h3.9l2 2.3h7.7a1.7 1.7 0 0 1 1.7 1.7v7.3a1.7 1.7 0 0 1-1.7 1.7H5.2a1.7 1.7 0 0 1-1.7-1.7z"/>',
    save: '<path d="M12 4v10"/><path d="M7.5 10.5L12 15l4.5-4.5"/><path d="M5 19h14"/>',
    paste: '<rect x="5" y="5.6" width="14" height="15.4" rx="2.2"/><path d="M9 5.6V4.4a1.4 1.4 0 0 1 1.4-1.4h3.2A1.4 1.4 0 0 1 15 4.4v1.2"/>',
    cut: '<circle cx="6.5" cy="6.5" r="2.5"/><circle cx="6.5" cy="17.5" r="2.5"/><path d="M8.6 8.4L19 18M8.6 15.6L19 6"/>',
    all: '<path d="M4 6h16M4 12h16M4 18h10"/>',
    image: '<rect x="3.5" y="5" width="17" height="14" rx="2.4"/><circle cx="8.6" cy="10" r="1.5"/><path d="M20.5 15.5l-4.6-4.6L7 19.6"/>',
    locate: '<path d="M12 21s6.4-5.4 6.4-10.6a6.4 6.4 0 1 0-12.8 0C5.6 15.6 12 21 12 21z"/><circle cx="12" cy="10.2" r="2.2"/>',
    reset: '<path d="M4 12a8 8 0 1 0 2.6-5.9"/><path d="M4 4.5v4.2h4.2"/>'
  };

  function closeCtx() {
    [ctxMenu, editMenu, moreMenu].forEach(menu => {
      if (!menu || menu.style.display !== 'block' || menu._busy) return;
      menu._busy = true;
      waitAnim(menu.animate([{ transform: 'scale(1)', opacity: 1 },
                             { transform: 'scale(0.88)', opacity: 0 }],
                            { duration: 150, easing: GLASS_EASE }), 150)
        .then(() => { menu.style.display = 'none'; menu._busy = false; });
    });
    if (ctxBar && ctxBar.classList.contains('show')) {
      ctxBar.classList.remove('show');
      ctxBar.innerHTML = '';
    }
  }

  // ===== 手机端长按横栏：图标在上、文字在下，一排搞定更省空间 =====
  function showCtxBar(items, anchorRect) {
    if (!ctxBar) return;
    const list = (items || []).filter(it => it && !it.sep);
    if (!list.length) return;
    closeCtx();
    ctxBar.innerHTML = '';
    list.forEach(it => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'ctx-bar-item' + (it.danger ? ' danger' : '');
      const ico = document.createElement('span');
      ico.className = 'ctx-bar-ico';
      ico.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true">' + (MENU_ICONS[it.icon] || '') + '</svg>';
      const lb = document.createElement('span');
      lb.textContent = it.label;
      b.appendChild(ico);
      b.appendChild(lb);
      b.addEventListener('click', (e) => {
        e.stopPropagation();
        closeCtx();
        try { if (it.act) it.act(); } catch (err) {}
      });
      ctxBar.appendChild(b);
    });
    ctxBar.classList.add('show');
    const M = 10;
    const vw = window.innerWidth, vh = window.innerHeight;
    const w = ctxBar.offsetWidth, h = ctxBar.offsetHeight;
    const ar = anchorRect || { top: vh / 2, bottom: vh / 2, left: 0, width: vw };
    let top = ar.top - h - 10;
    if (top < 8) top = Math.min(vh - h - 8, ar.bottom + 10);
    let left = ar.left + (ar.width - w) / 2;
    left = Math.max(M, Math.min(left, vw - w - M));
    ctxBar.style.top = Math.round(top) + 'px';
    ctxBar.style.left = Math.round(left) + 'px';
    haptic();
  }

  // 手机端长按图片 / 文件时的横栏按钮
  function mobileBarItems(msg) {
    const items = [];
    if (msg.type === 'image') {
      items.push({ label: '转发', icon: 'forward', act: () => forwardMsg(msg) });
      items.push({ label: msg.starred ? '取消收藏' : '收藏', icon: 'star', act: () => toggleStar(msg.id) });
      items.push({ label: '删除', icon: 'trash', danger: true, act: () => deleteMsg(msg, false) });
      items.push({ label: '多选', icon: 'select', act: () => { toggleSelectMode(true); selected.add(msg.id); refreshSelectUI(); } });
      return items;
    }
    items.push({ label: '打开文件地址', icon: 'folder', act: () => openFileLocation(msg) });
    items.push({ label: '转发', icon: 'forward', act: () => forwardMsg(msg) });
    items.push({ label: msg.starred ? '取消收藏' : '收藏', icon: 'star', act: () => toggleStar(msg.id) });
    items.push({ label: '删除', icon: 'trash', danger: true, act: () => deleteMsg(msg, false) });
    items.push({ label: '多选', icon: 'select', act: () => { toggleSelectMode(true); selected.add(msg.id); refreshSelectUI(); } });
    return items;
  }

  function fillMenu(menu, items, x, y, anchorRect) {
    menu.innerHTML = '';
    items.forEach(it => {
      const el = document.createElement('div');
      if (it.sep) {
        el.className = 'ctx-sep';
      } else {
        el.className = 'ctx-item' + (it.danger ? ' danger' : '');
        if (it.icon && MENU_ICONS[it.icon]) {
          const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
          svg.setAttribute('viewBox', '0 0 24 24');
          svg.setAttribute('aria-hidden', 'true');
          svg.innerHTML = MENU_ICONS[it.icon];
          el.appendChild(svg);
        }
        const span = document.createElement('span');
        span.textContent = it.label;
        el.appendChild(span);
        el.onclick = () => { closeCtx(); it.act(); };
      }
      menu.appendChild(el);
    });
    menu.style.display = 'block';

    const M = 12;                       // 左右 / 上下安全边距
    const vw = window.innerWidth, vh = window.innerHeight;
    const w = menu.offsetWidth, h = menu.offsetHeight;

    // 智能定位：气泡在屏幕上半部就悬浮在下方，否则悬浮在上方
    let top = y;
    let left = x;
    if (anchorRect && anchorRect.width) {
      const below = anchorRect.bottom + 8;
      const above = anchorRect.top - h - 8;
      const centerY = anchorRect.top + anchorRect.height / 2;
      if (centerY < vh / 2) {
        top = (below + h <= vh - M) ? below : above;
      } else {
        top = (above >= M) ? above : below;
      }
      left = anchorRect.left + anchorRect.width / 2 - w / 2;
    }
    menu.style.left = Math.max(M, Math.min(left, vw - w - M)) + 'px';
    menu.style.top = Math.max(M, Math.min(top, vh - h - M)) + 'px';

    // transform-origin 跟着触发位置走，从按下的地方长出来
    const r = menu.getBoundingClientRect();
    const ox = r.width ? Math.max(0, Math.min(100, ((x - r.left) / r.width) * 100)) : 50;
    const oy = r.height ? Math.max(0, Math.min(100, ((y - r.top) / r.height) * 100)) : 50;
    menu.style.transformOrigin = `${ox}% ${oy}%`;
    menu.animate([{ transform: 'scale(0.88)', opacity: 0 },
                  { transform: 'scale(1)', opacity: 1 }],
                 { duration: 200, easing: GLASS_EASE });
  }

  // 文本局部选择控制器（长按菜单「选择文字」调用 textSelector.enter(bubbleEl, toast)）
  // 桌面端：原生选区 + 悬浮胶囊；手机端：自绘可拖动浮标（不依赖 WebView 原生选区手柄）
  const textSelector = (function() {
    let activeBubble = null;
    let pillEl = null;
    let copyBtnEl = null;
    let copyItemEl = null;
    let allBtnEl = null;
    let barActions = null;
    let cachedText = '';
    let onToastCb = function() {};

    // 手机端自绘选区状态
    let mobileMode = false;
    let tselLayer = null;
    let tselHandleStart = null;
    let tselHandleEnd = null;
    let tselNodes = [];
    let tselFullText = '';
    let tselStart = 0;
    let tselEnd = 0;
    let tselDrag = '';      // '' | 'start' | 'end'
    let tselTouchActive = false;
    let tselCharRects = []; // 气泡内每个字符的屏幕矩形，拖动浮标时精确定位

    // 兼容局域网非 HTTPS 环境的剪贴板写入
    async function copyText(text) {
      if (!text) return false;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        try {
          await navigator.clipboard.writeText(text);
          return true;
        } catch (err) {
          // 回落到 execCommand
        }
      }
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', 'readonly');
      ta.style.position = 'fixed';
      ta.style.top = '-9999px';
      ta.style.left = '-9999px';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      ta.setSelectionRange(0, text.length);
      let ok = false;
      try {
        ok = document.execCommand('copy');
      } catch (err) {
        ok = false;
      }
      document.body.removeChild(ta);
      return ok;
    }

    // 按绝对字符偏移建立 DOM Range（跨多个文本节点、链接节点也支持）
    function rangeFromOffsets(start, end) {
      if (!tselNodes.length) return null;
      const range = document.createRange();
      const s = Math.max(0, Math.min(start, tselFullText.length));
      const e = Math.max(s, Math.min(end, tselFullText.length));
      let acc = 0, setS = false, setE = false;
      for (let i = 0; i < tselNodes.length; i++) {
        const node = tselNodes[i];
        const len = node.nodeValue.length;
        if (!setS && s <= acc + len) {
          range.setStart(node, Math.max(0, s - acc));
          setS = true;
        }
        if (!setE && e <= acc + len) {
          range.setEnd(node, Math.max(0, e - acc));
          setE = true;
          break;
        }
        acc += len;
      }
      const last = tselNodes[tselNodes.length - 1];
      if (!setS) range.setStart(last, last.nodeValue.length);
      if (!setE) range.setEnd(last, last.nodeValue.length);
      return range;
    }

    // 把 DOM 节点 + 偏移换算成气泡内的绝对字符偏移
    function absOffsetAt(node, offset) {
      let acc = 0;
      for (let i = 0; i < tselNodes.length; i++) {
        const n = tselNodes[i];
        if (n === node) return acc + Math.max(0, Math.min(offset, n.nodeValue.length));
        acc += n.nodeValue.length;
      }
      if (node && node.nodeType === 1) {
        try {
          const r = document.createRange();
          r.setStart(node, Math.min(offset, node.childNodes.length));
          r.collapse(true);
          const before = document.createRange();
          before.selectNodeContents(activeBubble);
          before.setEnd(r.startContainer, r.startOffset);
          return before.toString().length;
        } catch (err) {}
      }
      return -1;
    }

    // 手机端：把当前 [tselStart, tselEnd) 同步到 DOM 选区高亮、浮标位置和复制按钮
    function updateMobileSelection() {
      if (!mobileMode || !activeBubble) return;
      const range = rangeFromOffsets(tselStart, tselEnd);
      if (!range) return;
      const sel = window.getSelection();
      try {
        sel.removeAllRanges();
        sel.addRange(range);
      } catch (err) {}
      cachedText = tselFullText.slice(tselStart, tselEnd);
      if (!cachedText.trim()) cachedText = '';
      syncCopyBtn();
      positionHandles(range);
    }

    function positionHandles(range) {
      if (!tselLayer) return;
      let rects = [];
      try { rects = Array.from(range.getClientRects()).filter(r => r.width > 0 && r.height > 0); } catch (err) {}
      if (!rects.length && activeBubble) {
        const br = activeBubble.getBoundingClientRect();
        rects = [{ left: br.left, top: br.top, right: br.left, bottom: br.top }];
      }
      if (!rects.length) return;
      const first = rects[0];
      const last = rects[rects.length - 1];
      if (tselHandleStart) {
        tselHandleStart.style.left = Math.round(first.left - 22) + 'px';
        tselHandleStart.style.top = Math.round(first.top - 46) + 'px';
      }
      if (tselHandleEnd) {
        tselHandleEnd.style.left = Math.round(last.right - 22) + 'px';
        tselHandleEnd.style.top = Math.round(last.bottom + 2) + 'px';
      }
    }

    // 手指位置 → 气泡内绝对字符偏移（优先用已缓存的字符矩形，稳定不回弹）
    function caretPointToOffset(x, y, which) {
      if (!activeBubble) return -1;
      const br = activeBubble.getBoundingClientRect();
      const cx = Math.max(br.left + 6, Math.min(br.right - 6, x));
      const cy = Math.max(br.top + 13, Math.min(br.bottom - 13, y));
      if (tselCharRects.length) {
        let best = -1, bestD = Infinity;
        for (let i = 0; i < tselCharRects.length; i++) {
          const c = tselCharRects[i];
          const dx = c.x - cx;
          const dy = (c.y - cy) * 2.5;   // 纵向权重更高：优先锁在同一行
          const d = dx * dx + dy * dy;
          if (d < bestD) { bestD = d; best = i; }
        }
        if (best >= 0) {
          const c = tselCharRects[best];
          return Math.max(0, Math.min(tselFullText.length, c.offset + (which === 'end' ? 1 : 0)));
        }
      }
      let node = null, offset = 0;
      try {
        if (document.caretRangeFromPoint) {
          const r = document.caretRangeFromPoint(cx, cy);
          if (r) { node = r.startContainer; offset = r.startOffset; }
        } else if (document.caretPositionFromPoint) {
          const p = document.caretPositionFromPoint(cx, cy);
          if (p) { node = p.offsetNode; offset = p.offset; }
        }
      } catch (err) {}
      if (node && activeBubble.contains(node)) {
        const off = absOffsetAt(node, offset);
        if (off >= 0) return off;
      }
      return y < br.top + br.height / 2 ? 0 : tselFullText.length;
    }

    function dragHandle(which, clientX, clientY) {
      const off = caretPointToOffset(clientX, clientY, which);
      if (off < 0) return;
      if (which === 'start') tselStart = Math.min(off, tselEnd);
      else tselEnd = Math.max(off, tselStart);
      updateMobileSelection();
    }

    function bindHandle(handle, which) {
      handle.addEventListener('pointerdown', (e) => {
        if (!mobileMode || tselTouchActive) return;
        e.preventDefault();
        e.stopPropagation();
        tselDrag = which;
        try { handle.setPointerCapture(e.pointerId); } catch (err) {}
        dragHandle(which, e.clientX, e.clientY);
      });
      handle.addEventListener('pointermove', (e) => {
        if (tselDrag !== which || tselTouchActive) return;
        e.preventDefault();
        dragHandle(which, e.clientX, e.clientY);
      });
      const stopPointer = () => { tselDrag = ''; };
      handle.addEventListener('pointerup', stopPointer);
      handle.addEventListener('pointercancel', stopPointer);
      // 触屏双保险：部分 WebView 在手指拖出浮标时会丢 pointer capture
      handle.addEventListener('touchstart', (e) => {
        if (!mobileMode || !e.touches.length) return;
        tselTouchActive = true;
        e.preventDefault();
        e.stopPropagation();
        tselDrag = which;
        dragHandle(which, e.touches[0].clientX, e.touches[0].clientY);
      }, { passive: false });
      handle.addEventListener('touchmove', (e) => {
        if (!tselTouchActive || tselDrag !== which || !e.touches.length) return;
        e.preventDefault();
        dragHandle(which, e.touches[0].clientX, e.touches[0].clientY);
      }, { passive: false });
      const endTouch = (e) => {
        if (!tselTouchActive) return;
        e.preventDefault();
        tselTouchActive = false;
        tselDrag = '';
        setTimeout(() => { tselTouchActive = false; }, 120);
      };
      handle.addEventListener('touchend', endTouch, { passive: false });
      handle.addEventListener('touchcancel', endTouch, { passive: false });
    }

    function ensureMobileLayer() {
      if (tselLayer) return;
      tselLayer = document.createElement('div');
      tselLayer.className = 'tsel-layer';
      tselHandleStart = document.createElement('div');
      tselHandleStart.className = 'tsel-handle start';
      tselHandleStart.innerHTML = '<span class="tsel-knob"></span>';
      tselHandleEnd = document.createElement('div');
      tselHandleEnd.className = 'tsel-handle end';
      tselHandleEnd.innerHTML = '<span class="tsel-knob"></span>';
      bindHandle(tselHandleStart, 'start');
      bindHandle(tselHandleEnd, 'end');
      tselLayer.appendChild(tselHandleStart);
      tselLayer.appendChild(tselHandleEnd);
      document.body.appendChild(tselLayer);
    }

    function removeMobileLayer() {
      tselDrag = '';
      if (tselLayer && tselLayer.parentNode) tselLayer.parentNode.removeChild(tselLayer);
      tselLayer = null;
      tselHandleStart = null;
      tselHandleEnd = null;
      tselNodes = [];
      tselFullText = '';
      tselStart = 0;
      tselEnd = 0;
      tselTouchActive = false;
      tselCharRects = [];
      mobileMode = false;
    }

    function enterMobile(bubbleEl) {
      mobileMode = true;
      // 收集气泡里的全部文本节点（linkify 生成的 <a> 也能跨节点选）
      const walker = document.createTreeWalker(bubbleEl, NodeFilter.SHOW_TEXT, null);
      tselNodes = [];
      let full = '';
      let n;
      while ((n = walker.nextNode())) {
        if (!n.nodeValue) continue;
        tselNodes.push(n);
        full += n.nodeValue;
      }
      tselFullText = full;
      tselStart = 0;
      tselEnd = full.length;
      // 预计算每个字符的矩形：拖浮标时按最近字符定位，不依赖 caretRangeFromPoint（浮标偏离文字行时容易判错）
      tselCharRects = [];
      let acc = 0;
      try {
        const rng = document.createRange();
        for (let i = 0; i < tselNodes.length; i++) {
          const node = tselNodes[i];
          const text = node.nodeValue;
          for (let j = 0; j < text.length; j++) {
            rng.setStart(node, j);
            rng.setEnd(node, j + 1);
            const r = rng.getBoundingClientRect();
            if (r.width > 0 || r.height > 0) {
              tselCharRects.push({
                offset: acc + j,
                x: (r.left + r.right) / 2,
                y: (r.top + r.bottom) / 2,
                right: r.right
              });
            }
          }
          acc += text.length;
        }
        if (tselCharRects.length) {
          const last = tselCharRects[tselCharRects.length - 1];
          tselCharRects.push({ offset: full.length, x: last.right + 6, y: last.y, right: last.right + 12 });
        }
      } catch (err) {
        tselCharRects = [];
      }
      ensureMobileLayer();
      updateMobileSelection();
      // 等自定义菜单关闭、布局稳定后再落一次选区与浮标
      requestAnimationFrame(function() {
        if (mobileMode && activeBubble) {
          updateMobileSelection();
          positionPill();
        }
      });
    }

    // 安全读取当前气泡内实际选中的文字
    function getSelectedText(bubbleEl) {
      if (!bubbleEl) return '';
      if (mobileMode && bubbleEl === activeBubble) {
        const txt = tselFullText.slice(tselStart, tselEnd);
        return txt && txt.trim() ? txt : '';
      }
      const sel = window.getSelection();
      if (!sel || sel.rangeCount === 0 || sel.isCollapsed) return '';
      const inBubble = (sel.anchorNode && bubbleEl.contains(sel.anchorNode)) ||
                       (sel.focusNode && bubbleEl.contains(sel.focusNode));
      if (!inBubble) return '';
      const txt = sel.toString();
      return txt && txt.trim() ? txt : '';
    }

    // 桌面端进入时给一个初始全文选区
    function selectAllInside(el) {
      const sel = window.getSelection();
      if (!sel) return;
      try {
        const range = document.createRange();
        range.selectNodeContents(el);
        sel.removeAllRanges();
        sel.addRange(range);
        cachedText = getSelectedText(el);
      } catch (err) {
        cachedText = '';
      }
    }

    // 计算并更新浮动胶囊位置（默认贴在气泡下方，底部不够则翻到上方）
    function positionPill() {
      if (!activeBubble || !pillEl) return;
      const rect = activeBubble.getBoundingClientRect();
      const pillRect = pillEl.getBoundingClientRect();
      const margin = 10;
      const vw = window.innerWidth;
      const vh = window.innerHeight;

      let top;
      if (mobileMode) {
        // 手机端横栏浮在气泡上方，额外留出 56px 给上方蓝色水滴浮标，避免两者重叠挡住手柄
        top = rect.top - pillRect.height - 56;
        if (top < 8) top = Math.min(vh - pillRect.height - 8, rect.bottom + 40);
      } else {
        top = rect.bottom + margin;
        if (top + pillRect.height + margin > vh) {
          top = Math.max(margin, rect.top - pillRect.height - margin);
        }
      }
      let left = rect.left + (rect.width - pillRect.width) / 2;
      left = Math.max(margin, Math.min(left, vw - pillRect.width - margin));

      pillEl.style.top = `${Math.round(top)}px`;
      pillEl.style.left = `${Math.round(left)}px`;
    }

    // 手机端选择态横栏：复制 / 全选 / 转发 / 收藏 / 删除（图标在上、文字在下）
    function buildMobileBar(actions) {
      if (!pillEl) {
        pillEl = document.createElement('div');
        document.body.appendChild(pillEl);
      }
      pillEl.className = 'ctx-bar select-bar';
      pillEl.innerHTML = '';
      copyBtnEl = null;
      copyItemEl = null;
      const mk = (label, icon, fn, danger) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'ctx-bar-item' + (danger ? ' danger' : '');
        const ico = document.createElement('span');
        ico.className = 'ctx-bar-ico';
        ico.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true">' + (MENU_ICONS[icon] || '') + '</svg>';
        const lb = document.createElement('span');
        lb.textContent = label;
        b.appendChild(ico);
        b.appendChild(lb);
        b.addEventListener('click', function(e) {
          e.stopPropagation();
          try { fn(); } catch (err) {}
        });
        pillEl.appendChild(b);
        return b;
      };
      copyItemEl = mk('复制', 'copy', () => copySelected());
      mk('全选', 'all', () => {
        tselStart = 0;
        tselEnd = tselFullText.length;
        updateMobileSelection();
      });
      mk('转发', 'forward', () => { const a = barActions || {}; exit(); if (a.forward) a.forward(); });
      mk((actions && actions.starred) ? '取消收藏' : '收藏', 'star', () => { const a = barActions || {}; exit(); if (a.star) a.star(); });
      mk('删除', 'trash', () => { const a = barActions || {}; exit(); if (a.del) a.del(); }, true);
      pillEl.style.display = 'flex';
    }

    // 创建气泡下方浮动胶囊
    function ensurePill() {
      if (pillEl) return;
      pillEl = document.createElement('div');
      pillEl.className = 'select-pill';

      copyBtnEl = document.createElement('button');
      copyBtnEl.type = 'button';
      copyBtnEl.className = 'select-pill-btn is-primary';
      copyBtnEl.textContent = '复制选中';

      allBtnEl = document.createElement('button');
      allBtnEl.type = 'button';
      allBtnEl.className = 'select-pill-btn';
      allBtnEl.textContent = '全选';
      allBtnEl.addEventListener('click', function(e) {
        e.stopPropagation();
        if (mobileMode) {
          tselStart = 0;
          tselEnd = tselFullText.length;
          updateMobileSelection();
        } else if (activeBubble) {
          selectAllInside(activeBubble);
          syncCopyBtn();
        }
      });

      const doneBtn = document.createElement('button');
      doneBtn.type = 'button';
      doneBtn.className = 'select-pill-btn';
      doneBtn.textContent = '完成';

      // 桌面端：阻止按下时失焦导致系统选区被清空（触屏不拦，避免影响点击派发）
      function keepSelection(e) {
        if (e.type === 'mousedown') { e.preventDefault(); e.stopPropagation(); }
      }
      pillEl.addEventListener('mousedown', keepSelection);

      copyBtnEl.addEventListener('click', function(e) {
        e.stopPropagation();
        copySelected();
      });

      doneBtn.addEventListener('click', function(e) {
        e.stopPropagation();
        exit();
      });

      pillEl.appendChild(copyBtnEl);
      pillEl.appendChild(allBtnEl);
      pillEl.appendChild(doneBtn);
      document.body.appendChild(pillEl);
    }

    function syncCopyBtn() {
      const btn = mobileMode ? copyItemEl : copyBtnEl;
      if (!btn) return;
      const txt = getSelectedText(activeBubble) || cachedText;
      btn.disabled = !txt;
    }

    function handleSelectionChange() {
      if (!activeBubble || mobileMode) return;
      const txt = getSelectedText(activeBubble);
      if (txt) {
        cachedText = txt;
      } else {
        const sel = window.getSelection();
        if (!sel || sel.isCollapsed) {
          cachedText = '';
        }
      }
      syncCopyBtn();
    }

    // 点气泡外部空白处时退出选择模式（胶囊与自绘浮标不算外部）
    function handleDocPointerDown(e) {
      if (!activeBubble) return;
      const t = e.target;
      if (activeBubble.contains(t)) return;
      if (pillEl && pillEl.contains(t)) return;
      if (tselLayer && tselLayer.contains(t)) return;
      exit();
    }

    // 桌面端：再次轻点气泡本身且当前没有拖出选区时退出
    function handleBubbleClick(e) {
      if (!activeBubble) return;
      e.stopPropagation(); // 阻止冒泡触发原本的“点击气泡整条复制”
      if (mobileMode) return;   // 手机端自绘选区：点气泡不退出，避免误触
      const sel = window.getSelection();
      if (!sel || sel.isCollapsed) {
        exit();
      }
    }

    function handleScrollOrResize() {
      if (!activeBubble) return;
      if (mobileMode) {
        const range = rangeFromOffsets(tselStart, tselEnd);
        if (range) positionHandles(range);
      }
      positionPill();
    }

    async function copySelected() {
      if (!activeBubble) return false;
      const text = getSelectedText(activeBubble) || cachedText;
      if (!text) {
        onToastCb('请先拖选要复制的文字');
        return false;
      }
      const ok = await copyText(text);
      onToastCb(ok ? '已复制选中文字' : '复制失败');
      if (ok) exit();
      return ok;
    }

    function enter(bubbleEl, toastFn, actions) {
      if (!bubbleEl) return;
      if (activeBubble && activeBubble !== bubbleEl) {
        exit();
      }
      if (typeof toastFn === 'function') {
        onToastCb = toastFn;
      }
      barActions = actions || null;

      activeBubble = bubbleEl;
      cachedText = '';
      activeBubble.classList.add('selectable');
      activeBubble.addEventListener('click', handleBubbleClick);

      if (!isDesktop) {
        // 手机端：不替换气泡内容，自绘首尾蓝色水滴浮标 + 横栏（复制/全选/转发/收藏/删除）
        buildMobileBar(barActions);
        positionPill();
        enterMobile(bubbleEl);
        requestAnimationFrame(function() {
          if (mobileMode && activeBubble) positionPill();
        });
      } else {
        ensurePill();
        pillEl.style.display = 'flex';
        positionPill();
        // 下一帧落初始选区，避免刚关掉自定义菜单时焦点冲突
        requestAnimationFrame(function() {
          if (!activeBubble) return;
          selectAllInside(activeBubble);
          syncCopyBtn();
          positionPill();
        });
      }

      document.addEventListener('selectionchange', handleSelectionChange);
      document.addEventListener('pointerdown', handleDocPointerDown, true);
      window.addEventListener('resize', handleScrollOrResize);
      window.addEventListener('scroll', handleScrollOrResize, true);
    }

    function exit() {
      if (!activeBubble) return;
      activeBubble.removeEventListener('click', handleBubbleClick);
      activeBubble.classList.remove('selectable');
      if (mobileMode) removeMobileLayer();
      activeBubble = null;
      cachedText = '';

      const sel = window.getSelection();
      if (sel) {
        try { sel.removeAllRanges(); } catch (err) {}
      }

      if (pillEl) {
        pillEl.style.display = 'none';
      }

      document.removeEventListener('selectionchange', handleSelectionChange);
      document.removeEventListener('pointerdown', handleDocPointerDown, true);
      window.removeEventListener('resize', handleScrollOrResize);
      window.removeEventListener('scroll', handleScrollOrResize, true);
    }

    return {
      enter: enter,
      exit: exit,
      copySelected: copySelected,
      getSelectedText: function() { return getSelectedText(activeBubble) || cachedText; },
      isActive: function(el) { return el ? activeBubble === el : !!activeBubble; }
    };
  })();

  // 进入某条文字气泡的局部选择态（手机端长按文字直接进入；桌面端从右键菜单「选择文字」进入）
  function enterTextSelect(msg, bubbleEl) {
  let target = bubbleEl || null;
  if (!target) {
  const wrapEl = chatBox.querySelector(`.msg-wrap[data-id="${msg.id}"]`);
  target = wrapEl ? wrapEl.querySelector('.text-bubble') : null;
  }
  if (!target) { toast('这条消息已不在当前视图'); return; }
  textSelector.enter(target, toast, {
  forward: () => forwardMsg(msg),
  star: () => toggleStar(msg.id),
  del: () => deleteMsg(msg, false),
  starred: !!msg.starred
  });
  }

  function showCtx(x, y, msg, anchorRect, opts) {
  const items = [];
  const opt = opts || {};
  if (msg.type === 'text') {
  // 文字：像微信一样突出「复制」，桌面端再补局部选择
  items.push({ label: '复制文字', icon: 'copy', act: () => copyText(msg.content) });
  items.push({ label: '选择文字', icon: 'select', act: () => enterTextSelect(msg, opt.bubble) });
  items.push({ label: '转发', icon: 'forward', act: () => forwardMsg(msg) });
  } else if (msg.type === 'image') {
  // 图片：像微信一样突出「转发」，桌面端再补复制图片 / 复制文件 / 打开文件地址 / 另存为
  items.push({ label: '转发', icon: 'forward', act: () => forwardMsg(msg) });
  if (isDesktop) {
  items.push({ label: '复制图片', icon: 'copy', act: () => copyImage(msg) });
  items.push({ label: '复制文件', icon: 'copy', act: () => copyFiles([msg.saved_name]) });
  items.push({ label: '打开文件地址', icon: 'folder', act: () => openFolder(msg.saved_name) });
  items.push({ label: '另存为…', icon: 'save', act: () => saveAs(msg) });
  }
  } else {
  // 非图片文件：所有文件操作都收进长按/右键菜单（卡片下方不再挂小按钮）
  if (isDesktop) {
  items.push({ label: '复制文件', icon: 'copy', act: () => copyFiles([msg.saved_name]) });
  items.push({ label: '打开文件地址', icon: 'folder', act: () => openFolder(msg.saved_name) });
  items.push({ label: '另存为…', icon: 'save', act: () => saveAs(msg) });
  } else if (hasAndroidBridge()) {
  items.push({ label: '打开文件地址', icon: 'folder', act: () => openFileLocation(msg) });
  }
  items.push({ label: '转发', icon: 'forward', act: () => forwardMsg(msg) });
  }
  if (typeof opt.onLocate === 'function') {
  items.push({ label: '定位原文位置', icon: 'locate', act: opt.onLocate });
  }
  items.push({
  label: msg.starred ? '取消收藏' : '收藏',
  icon: msg.starred ? 'starOff' : 'star',
  act: () => toggleStar(msg.id)
  });
  items.push({ sep: true });
  items.push({ label: '删除', icon: 'trash', danger: true, act: () => deleteMsg(msg, false) });
  if (msg.saved_name && isDesktop) {
  items.push({ label: '删除并移除本地文件', icon: 'trash', danger: true, act: () => deleteMsg(msg, true) });
  }
  items.push({ sep: true });
  items.push({
  label: '多选',
  icon: 'select',
  act: typeof opt.onSelect === 'function'
  ? opt.onSelect
  : () => { toggleSelectMode(true); selected.add(msg.id); refreshSelectUI(); }
  });
  haptic();          // 极轻震动反馈
  fillMenu(ctxMenu, items, x, y, anchorRect);
  }

  chatBox.addEventListener('contextmenu', (e) => {
    // 输入框里的右键一律放行，绝不 preventDefault
    if (e.target.closest && e.target.closest('textarea, input')) return;
    // 局部选择态：桌面端放行交给系统原生选区菜单；手机端是自绘浮标选区，拦掉系统菜单避免打架
    if (e.target.closest && e.target.closest('.text-bubble.selectable')) {
      if (!isDesktop) { e.preventDefault(); e.stopPropagation(); }
      return;
    }
    const wrap = e.target.closest('.msg-wrap');
    e.preventDefault();
    // 阻止继续向上冒泡，避免子元素（<img>）和父气泡各触发一次
    e.stopPropagation();
    if (!wrap) return;
    const msg = msgMap.get(wrap.dataset.id);
    if (!msg) return;
    const bubble = wrap.querySelector('.bubble') || wrap;
    if (!isDesktop) {
      if (selectMode) return;
      // 手机端长按文字：直接进入带蓝色水滴浮标的选区（复制/全选/转发/收藏/删除都在横栏里）
      if (msg.type === 'text') { enterTextSelect(msg); return; }
      // 图片 / 文件：长按横栏，比竖排菜单更省空间
      showCtxBar(mobileBarItems(msg), bubble.getBoundingClientRect());
      return;
    }
    showCtx(e.clientX, e.clientY, msg, bubble.getBoundingClientRect());
  });

  document.addEventListener('click', (e) => {
    if (!ctxMenu.contains(e.target) && !editMenu.contains(e.target)
        && !moreMenu.contains(e.target) && !(ctxBar && ctxBar.contains(e.target))) closeCtx();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') handleBack();
  });
  let stickBottom = true;          // 用户是否停在底部：软键盘/尺寸变化时据此保持贴底
  let forceFollowNext = false;     // 自己刚发出消息：回显时强制滚到底
  let bottomPinUntil = 0;          // >0：启动/加载历史期间强制贴底（等图片、字体布局稳定），用户一碰就停
  let bottomPinRaf = 0;
  chatBox.addEventListener('scroll', () => { closeCtx(); stickBottom = isNearBottom(); updateJumpBottom(); });

  // ===== 输入框长按：完全交给系统原生菜单（复制/粘贴/全选），只补一下震动 =====
  msgInput.addEventListener('contextmenu', (e) => {
    // 不拦截：系统原生长按菜单直接弹出（像微信）
    if (hasAndroidBridge() || !isDesktop) haptic();
  }, true);

  // ===== 回到底部小箭头：只要不在底部就出现，新消息看不到时随时能一键回底 =====
  const jumpBottom = document.getElementById('jumpBottom');
  function updateJumpBottom() {
    if (!jumpBottom) return;
    const away = chatBox.scrollHeight - chatBox.scrollTop - chatBox.clientHeight > 80;
    const uploadShowing = document.getElementById('uploadBar').style.display === 'block';
    const show = away && !bottomPinUntil && !selectMode && !document.body.classList.contains('viewer-lock') && !uploadShowing;
    jumpBottom.classList.toggle('show', show);
  }
  if (jumpBottom) {
    jumpBottom.addEventListener('click', () => {
      jumpBottom.classList.remove('show');
      scrollToBottom(true);
    });
  }

  // ===== 输入框右键（电脑端）：轻量编辑菜单，粘贴能直接读剪贴板 =====
  function insertAtCursor(text) {
    const s = msgInput.selectionStart || 0;
    const e = msgInput.selectionEnd || 0;
    const v = msgInput.value;
    msgInput.value = v.slice(0, s) + text + v.slice(e);
    msgInput.selectionStart = msgInput.selectionEnd = s + text.length;
    autoGrow();
  }

  // 电脑端 EXE：通过后端直接读系统剪贴板图片（WebView2 拿不到 clipboardData.files 时兜底）
  async function pasteClipboardImageFromDesktop() {
    try {
      const api = window.pywebview && window.pywebview.api;
      if (!api || typeof api.read_clipboard_image !== 'function') return false;
      const res = await api.read_clipboard_image();
      if (!res || !res.ok || !res.url) return false;
      const resp = await fetch(res.url, { cache: 'no-store' });
      if (!resp.ok) return false;
      const blob = await resp.blob();
      if (!blob.size) return false;
      const name = res.name || ('剪贴板图片_' + Date.now() + '.png');
      const file = new File([blob], name, { type: 'image/png' });
      uploadFiles([file]);
      return true;
    } catch (err) {
      return false;
    }
  }

  async function pasteFromClipboard() {
    msgInput.focus();
    // ① EXE 窗口（pywebview）：直接走后端读系统剪贴板，零权限申请，点了就粘
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api.read_clipboard_text) {
        const res = await window.pywebview.api.read_clipboard_text();
        if (res && res.ok && res.text) { insertAtCursor(res.text); return true; }
        // 没有文本：再试剪贴板里的图片（截图 / 复制的图片直接发出去）
        if (await pasteClipboardImageFromDesktop()) return true;
        toast('剪贴板里没有可粘贴的内容');
        return false;
      }
    } catch (err) {}
    // ② 浏览器模式：标准剪贴板 API（需安全上下文/授权）
    try {
      if (navigator.clipboard && navigator.clipboard.readText) {
        const text = await navigator.clipboard.readText();
        if (text) { insertAtCursor(text); return true; }
      }
    } catch (err) {}
    toast('剪贴板里没有可粘贴的内容');
    return false;
  }

  msgInput.addEventListener('contextmenu', (e) => {
    // 手机端：完全交给系统原生的「粘贴 / 全选 / 复制」浮条
    if (hasAndroidBridge() || !isDesktop) return;
    e.preventDefault();
    e.stopPropagation();
    fillMenu(editMenu, [
      { label: '粘贴', icon: 'paste', act: pasteFromClipboard },
      { label: '复制', icon: 'copy', act: () => { msgInput.focus(); document.execCommand('copy'); } },
      { label: '剪切', icon: 'cut', act: () => { msgInput.focus(); document.execCommand('cut'); autoGrow(); } },
      { label: '全选', icon: 'all', act: () => { msgInput.focus(); msgInput.select(); } }
    ], e.clientX, e.clientY);
  });

  // ===== 文件类型图标（按扩展名上色）=====
  function fileTypeInfo(name) {
    const ext = (String(name || '').split('.').pop() || '').toLowerCase();
    const map = {
      pdf: ['#E5484D', 'PDF'],
      zip: ['#F5A623', 'ZIP'], rar: ['#F5A623', 'RAR'], '7z': ['#F5A623', '7Z'], tar: ['#F5A623', 'TAR'], gz: ['#F5A623', 'GZ'],
      doc: ['#3B82F6', 'DOC'], docx: ['#3B82F6', 'DOC'], txt: ['#64748B', 'TXT'], md: ['#64748B', 'MD'], rtf: ['#3B82F6', 'RTF'],
      xls: ['#16A34A', 'XLS'], xlsx: ['#16A34A', 'XLS'], csv: ['#16A34A', 'CSV'],
      ppt: ['#F97316', 'PPT'], pptx: ['#F97316', 'PPT'],
      apk: ['#07C160', 'APK'], exe: ['#64748B', 'EXE'], msi: ['#64748B', 'MSI'],
      mp3: ['#EC4899', 'MP3'], wav: ['#EC4899', 'WAV'], flac: ['#EC4899', 'FLAC'], m4a: ['#EC4899', 'M4A'], aac: ['#EC4899', 'AAC'],
      mp4: ['#6366F1', 'MP4'], mkv: ['#6366F1', 'MKV'], mov: ['#6366F1', 'MOV'], avi: ['#6366F1', 'AVI'],
      jpg: ['#8B5CF6', 'JPG'], jpeg: ['#8B5CF6', 'JPG'], png: ['#8B5CF6', 'PNG'], gif: ['#8B5CF6', 'GIF'], webp: ['#8B5CF6', 'WEBP'],
      json: ['#0EA5E9', 'JSON'], xml: ['#0EA5E9', 'XML'], html: ['#0EA5E9', 'HTML']
    };
    if (map[ext]) return map[ext];
    if (!ext || ext === String(name || '').toLowerCase()) return ['#94A3B8', 'FILE'];
    return ['#94A3B8', ext.toUpperCase().slice(0, 4)];
  }

  function fileIconSvg(name) {
    const ext = (String(name || '').split('.').pop() || '').toLowerCase();
    // .txt / .md 统一走三条横线的文本文档图标，跟纯文字消息保持同款
    if (ext === 'txt' || ext === 'md') return textDocIconSvg({ kind: 'file' });
    const [color, label] = fileTypeInfo(name);
    const fs = label.length >= 4 ? 6.2 : 7.2;
    return `<svg viewBox="0 0 40 40" aria-hidden="true">
      <rect x="1" y="1" width="38" height="38" rx="10" fill="${color}" opacity="0.12"/>
      <path d="M12.5 8.5h10l6.5 6.5v14.5a2 2 0 0 1-2 2h-14.5a2 2 0 0 1-2-2V10.5a2 2 0 0 1 2-2z" fill="${color}"/>
      <path d="M22.5 8.5v6.5h6.5" fill="none" stroke="#fff" stroke-width="1.3" stroke-linejoin="round" opacity="0.85"/>
      <text x="19.5" y="28.5" text-anchor="middle" font-size="${fs}" font-weight="700" fill="#fff"
            font-family="system-ui, -apple-system, Segoe UI, Roboto, sans-serif">${escapeHtml(label)}</text>
    </svg>`;
  }

  // 三条横线的文本文档图标：纯文字消息与 .txt/.md 文件共用
  // 40x40 标准版，沿用 fileIconSvg 的圆角方底 + 折角文件轮廓，中间换成三行文字
  function textDocIconSvg(opts) {
    const cfg = opts || {};
    const color = cfg.color || '#64748B';
    return `<svg viewBox="0 0 40 40" aria-hidden="true">
      <rect x="1" y="1" width="38" height="38" rx="10" fill="${color}" opacity="0.12"/>
      <path d="M12.5 8.5h10l6.5 6.5v14.5a2 2 0 0 1-2 2h-14.5a2 2 0 0 1-2-2V10.5a2 2 0 0 1 2-2z" fill="${color}"/>
      <path d="M22.5 8.5v6.5h6.5" fill="none" stroke="#fff" stroke-width="1.3" stroke-linejoin="round" opacity="0.85"/>
      <line x1="14" y1="16.4" x2="25.5" y2="16.4" stroke="#fff" stroke-width="1.7" stroke-linecap="round" opacity="0.92"/>
      <line x1="14" y1="19.9" x2="25.5" y2="19.9" stroke="#fff" stroke-width="1.7" stroke-linecap="round" opacity="0.92"/>
      <text x="20.4" y="28.4" text-anchor="middle" font-size="6.4" font-weight="700" fill="#fff"
            font-family="system-ui, -apple-system, Segoe UI, Roboto, sans-serif">TXT</text>
    </svg>`;
  }

  // 24x24 紧凑版，用于小尺寸图标位
  function textDocMiniIconSvg(opts) {
    const cfg = opts || {};
    const color = cfg.color || (cfg.kind === 'file' ? '#64748B' : '#94A3B8');
    return `<svg viewBox="0 0 24 24" aria-hidden="true">
      <rect x="1" y="1" width="22" height="22" rx="6" fill="${color}" opacity="0.12"/>
      <path d="M7 4h7l4.5 4.5V18.5a1.5 1.5 0 0 1-1.5 1.5H7a1.5 1.5 0 0 1-1.5-1.5v-13A1.5 1.5 0 0 1 7 4z" fill="${color}"/>
      <path d="M14 4v4.5h4.5" fill="none" stroke="#fff" stroke-width="1.2" stroke-linejoin="round" opacity="0.85"/>
      <line x1="8" y1="11" x2="16" y2="11" stroke="#fff" stroke-width="1.5" stroke-linecap="round"/>
      <line x1="8" y1="14" x2="16" y2="14" stroke="#fff" stroke-width="1.5" stroke-linecap="round"/>
      <line x1="8" y1="17" x2="13.5" y2="17" stroke="#fff" stroke-width="1.5" stroke-linecap="round"/>
    </svg>`;
  }

  // ===== 渲染单条消息 =====
// 按滚动容器缓存 IntersectionObserver：仅当图片进入可视区 ±500px 才赋 src，消除首屏并发解码风暴
const imgLazyObservers = new WeakMap();
let imgLazyViewportObserver = null;

function getImgLazyObserver(rootEl) {
if (typeof IntersectionObserver !== 'function') return null;
if (!rootEl) {
if (!imgLazyViewportObserver) {
imgLazyViewportObserver = new IntersectionObserver((entries, obs) => {
entries.forEach(entry => {
if (!entry.isIntersecting) return;
const el = entry.target;
if (el.dataset.src) {
el.src = el.dataset.src;
delete el.dataset.src;
}
obs.unobserve(el);
});
}, { root: null, rootMargin: '500px 0px' });
}
return imgLazyViewportObserver;
}
let obs = imgLazyObservers.get(rootEl);
if (!obs) {
obs = new IntersectionObserver((entries, o) => {
entries.forEach(entry => {
if (!entry.isIntersecting) return;
const el = entry.target;
if (el.dataset.src) {
el.src = el.dataset.src;
delete el.dataset.src;
}
o.unobserve(el);
});
}, { root: rootEl, rootMargin: '500px 0px' });
imgLazyObservers.set(rootEl, obs);
}
return obs;
}

function observeLazyImage(img, host) {
if (!img || !img.dataset.src) return;
const rootEl = host === chatBox
? chatBox
: (host && host.closest ? (host.closest('.search-body') || null) : null);
const obs = getImgLazyObserver(rootEl);
if (!obs) {
img.src = img.dataset.src;
delete img.dataset.src;
return;
}
obs.observe(img);
}

function createMessageNode(msg, scope) {
const host = scope || chatBox;
msgMap.set(msg.id, msg);
const isSelf = msg.sender_id === senderId;

const wrap = document.createElement('div');
wrap.className = `msg-wrap ${isSelf ? 'self' : 'other'}`;
wrap.dataset.id = msg.id;
if (msg.date) wrap.dataset.date = msg.date;
if (msg.ts) wrap.dataset.ts = String(msg.ts);
if (msg.timestamp) wrap.dataset.time = msg.timestamp;

const check = document.createElement('div');
check.className = 'msg-check';
check.setAttribute('role', 'checkbox');
check.setAttribute('aria-checked', selected.has(msg.id) ? 'true' : 'false');
check.setAttribute('aria-label', '选择消息：' + (msg.filename || msg.content || '文字消息').slice(0, 80));
check.tabIndex = 0;
check.addEventListener('click', e => { e.stopPropagation(); toggleSelect(msg.id); });
check.addEventListener('keydown', e => {
  if (e.key === 'Enter' || e.key === ' ') {
    e.preventDefault();
    e.stopPropagation();
    if (!selectMode) toggleSelectMode(true);
    toggleSelect(msg.id);
  }
});
wrap.appendChild(check);

const row = document.createElement('div');
row.className = `msg-row ${isSelf ? 'self' : 'other'}`;

const meta = document.createElement('div');
meta.className = 'msg-meta';
// 主聊天流时间已居中聚合展示，气泡上方仅保留极简设备来源（搜索/收藏保留设备名与时间）
// 自己发的消息始终显示当前设备名（改名立即全局生效），对方消息显示其报名时的设备名
const metaName = (msg.sender_id === senderId) ? deviceName : (msg.device_name || '');
meta.textContent = host === chatBox
  ? metaName.trim()
  : `${metaName} ${formatCenterTime(msg) || msg.timestamp || ''}`.trim();
if (msg.starred) {
  const star = document.createElement('span');
  star.className = 'star-mark';
  star.textContent = '★';
  meta.appendChild(star);
}
row.appendChild(meta);

if (msg.type === 'text') {
  // 文字气泡：点击直接复制
  const bubble = document.createElement('div');
  bubble.className = 'bubble text-bubble';
  bubble.title = '点击复制';
  bubble.innerHTML = linkify(msg.content || '');
  bubble.addEventListener('click', (e) => {
    if (selectMode || Date.now() < suppressClickUntil) return;
    if (bubble.classList.contains('selectable')) return;   // 选择态：只挑字，不整条复制
    e.stopPropagation();
    copyText(msg.content || '');
  });
  row.appendChild(bubble);
} else if (msg.type === 'image') {
  // 图片：无白边、10px 圆角，点击全屏大图（唯一保留的应用内预览）
  const bubble = document.createElement('div');
  bubble.className = 'bubble img-bubble' + (msg._pending ? ' pending' : '');
  bubble.title = '点击查看大图，按住可拖到微信/桌面';
  const img = document.createElement('img');
  img.alt = '';
  img.decoding = 'async';
  // 宽高已知（本机发送，或服务端历史带回的 nw/nh）时首屏就按最终展示尺寸占位：
  // 懒加载图片解码前后气泡高度完全一致，加载时不会高度跳变把滚动位置顶跑
  const dimW = msg._nw || msg.nw || 0;
  const dimH = msg._nh || msg.nh || 0;
  if (dimW > 0 && dimH > 0) {
    const k = Math.min(1, 210 / dimW, 250 / dimH);
    const dw = Math.max(1, Math.round(dimW * k));
    const dh = Math.max(1, Math.round(dimH * k));
    img.width = dw;
    img.height = dh;
    img.style.width = dw + 'px';
    img.style.height = dh + 'px';
  }
  // 本机本地 Blob 立即加载；服务端图片统一 lazy + IntersectionObserver 按可视区按需拉取
  if (msg._localUrl || msg._pending) {
    img.loading = 'eager';
    img.src = msg._localUrl || URL.createObjectURL(msg._file);
  } else {
    const url = `/files/${encodeURIComponent(msg.saved_name)}?inline=1`;
    img.loading = 'lazy';
    if (dimW > 0 && dimH > 0) {
      img.dataset.src = url;
      observeLazyImage(img, host);
    } else {
      img.src = url;
    }
  }
  // 图片加载完高度才确定（宽高未知的老图片），必须再贴底一次，否则会停在旧位置
  img.addEventListener('load', () => {
    if (img.naturalWidth > 0 && img.naturalHeight > 0) {
      msg._nw = img.naturalWidth;
      msg._nh = img.naturalHeight;
    }
    if (host !== chatBox) return; // 主聊天流之外的渲染不改变阅读位置
    if (msg._pending) return;
    if (bottomPinUntil) { pinBottomNow(); return; }
    if (isNearBottom()) scrollToBottom(true);
  });
  bubble.appendChild(img);
  if (!msg._pending) bubble.dataset.drag = JSON.stringify([msg.saved_name]);
  bubble.addEventListener('click', (e) => {
    if (selectMode || Date.now() < suppressClickUntil) return;
    e.stopPropagation();
    if (msg._pending) return;
    if (!img.getAttribute('src') && img.dataset.src) {
      img.src = img.dataset.src;
      delete img.dataset.src;
    }
    openImageViewer(msg, img, host);
  });
  row.appendChild(bubble);
} else {
  // 文件卡片：微信式长条，点击即用系统程序打开
  const card = document.createElement('div');
  card.className = 'bubble file-card' + (msg._pending ? ' pending' : '');
  card.title = '点击用系统程序打开，按住可拖到微信/桌面';
  if (!msg._pending) card.dataset.drag = JSON.stringify([msg.saved_name]);

  const info = document.createElement('div');
  info.className = 'file-info';
  const nameEl = document.createElement('div');
  nameEl.className = 'file-name';
  nameEl.title = msg.filename || '';
  nameEl.textContent = msg.filename || '未命名文件';
  const sizeEl = document.createElement('div');
  sizeEl.className = 'file-size';
  sizeEl.textContent = formatSize(msg.size);
  info.appendChild(nameEl);
  info.appendChild(sizeEl);

  const ico = document.createElement('div');
  ico.className = 'file-ico';
  ico.innerHTML = fileIconSvg(msg.filename);

  card.appendChild(info);
  card.appendChild(ico);
  card.addEventListener('click', (e) => {
    if (selectMode || Date.now() < suppressClickUntil) return;
    e.stopPropagation();
    if (msg._pending) return;
    openWithSystem(msg);
  });
  row.appendChild(card);
}

if (msg._pending) {
  // 临时气泡：内嵌实时上传进度；图片进度条叠在图上不占高度，避免上传完成移除时跳动/闪烁
  const bar = document.createElement('div');
  bar.className = 'pending-bar';
  const fill = document.createElement('div');
  fill.className = 'pending-fill';
  bar.appendChild(fill);
  const txt = document.createElement('div');
  txt.className = 'pending-text';
  txt.textContent = '准备上传… 0%';
  if (msg.type === 'image') {
    const ib = row.querySelector('.img-bubble');
    if (ib) ib.appendChild(bar); else row.appendChild(bar);
  } else {
    row.appendChild(bar);
    row.appendChild(txt);
  }
  wrap._fill = fill;
  wrap._txt = txt;
}

wrap.appendChild(row);
wrap.addEventListener('click', () => { if (selectMode) toggleSelect(msg.id); });
return wrap;

}

  const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
  const TIME_GROUP_SEC = 5 * 60;      // 5 分钟聚合阈值

  function todayDateStr(offsetDays) {
    const d = new Date();
    if (offsetDays) d.setDate(d.getDate() + offsetDays);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  }

  // 居中时间文案：当年显示「12月14日 周一 16:53」，跨年补年份「2025年12月31日 周三 23:50」
  function formatCenterTime(msg) {
    if (!msg) return '';
    const hhmm = msg.timestamp || '';
    if (msg.date) {
      const parts = String(msg.date).split('-').map(Number);
      if (parts.length === 3 && !parts.some(isNaN)) {
        const dt = new Date(parts[0], parts[1] - 1, parts[2]);
        const wk = WEEKDAYS[dt.getDay()] || '';
        const nowYear = new Date().getFullYear();
        const datePart = parts[0] === nowYear
          ? `${parts[1]}月${parts[2]}日`
          : `${parts[0]}年${parts[1]}月${parts[2]}日`;
        return `${datePart} ${wk}${hhmm ? ' ' + hhmm : ''}`.trim();
      }
    }
    if (msg.ts) {
      const dt = new Date(Number(msg.ts) * 1000);
      if (!isNaN(dt.getTime())) {
        const y = dt.getFullYear(), m = dt.getMonth() + 1, d = dt.getDate();
        const wk = WEEKDAYS[dt.getDay()] || '';
        const t = hhmm || `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
        const datePart = y === new Date().getFullYear() ? `${m}月${d}日` : `${y}年${m}月${d}日`;
        return `${datePart} ${wk} ${t}`;
      }
    }
    return hhmm;
  }

  function msgEpochSec(msg) {
    if (!msg) return null;
    if (msg.ts && !isNaN(Number(msg.ts))) return Number(msg.ts);
    if (msg.date && msg.timestamp) {
      const dp = String(msg.date).split('-').map(Number);
      const tp = String(msg.timestamp).split(':').map(Number);
      if (dp.length === 3 && tp.length >= 2 && !dp.some(isNaN) && !tp.some(isNaN)) {
        return Math.floor(new Date(dp[0], dp[1] - 1, dp[2], tp[0], tp[1]).getTime() / 1000);
      }
    }
    return null;
  }

  function parseHHMM(str) {
    const tp = String(str || '').split(':').map(Number);
    if (tp.length >= 2 && !isNaN(tp[0]) && !isNaN(tp[1])) return tp[0] * 60 + tp[1];
    return null;
  }

  function shouldInsertTimeSep(prevMsg, curMsg) {
    if (!curMsg) return false;
    if (!prevMsg) return true;
    if ((prevMsg.date || '') !== (curMsg.date || '')) return true;
    const prevSec = msgEpochSec(prevMsg);
    const curSec = msgEpochSec(curMsg);
    if (prevSec !== null && curSec !== null) {
      return Math.abs(curSec - prevSec) >= TIME_GROUP_SEC;
    }
    const prevMin = parseHHMM(prevMsg.timestamp);
    const curMin = parseHHMM(curMsg.timestamp);
    if (prevMin !== null && curMin !== null) {
      return curMin < prevMin || Math.abs(curMin - prevMin) >= 5;
    }
    return (prevMsg.timestamp || '') !== (curMsg.timestamp || '');
  }

  function insertDateSepIfNeeded(msg) {
    if (!msg) return;
    const label = formatCenterTime(msg);
    if (!label) return;
    const wraps = chatBox.querySelectorAll('.msg-wrap');
    const lastWrap = wraps.length ? wraps[wraps.length - 1] : null;
    const prevMsg = lastWrap
      ? (msgMap.get(lastWrap.dataset.id) || {
          date: lastWrap.dataset.date || '',
          ts: lastWrap.dataset.ts ? Number(lastWrap.dataset.ts) : null,
          timestamp: lastWrap.dataset.time || ''
        })
      : null;
    if (!shouldInsertTimeSep(prevMsg, msg)) return;
    const lastEl = chatBox.lastElementChild;
    if (lastEl && lastEl.classList.contains('date-sep') && lastEl.dataset.label === label) return;
    const sep = document.createElement('div');
    sep.className = 'date-sep';
    if (msg.date) sep.dataset.date = msg.date;
    sep.dataset.label = label;
    const span = document.createElement('span');
    span.textContent = label;
    sep.appendChild(span);
    chatBox.appendChild(sep);
  }

  function cleanupDateSeps() {
    const seps = Array.from(chatBox.querySelectorAll('.date-sep'));
    seps.forEach(sep => {
      const next = sep.nextElementSibling;
      if (!next || !next.classList.contains('msg-wrap')) sep.remove();
    });
  }

  function renderMessage(msg, animate, follow, receive, force) {
    // 默认是历史 / 筛选渲染：绝不自动接收，也不强制滚动。
    applyMsgDims(msg);
    follow = follow === true;
    receive = receive === true;
    force = force === true;
    if (follow && !isNearBottom() && !force) follow = false;
    insertDateSepIfNeeded(msg);
    const node = createMessageNode(msg, chatBox);
    if (animate && !msg._pending) node.classList.add('anim');
    chatBox.appendChild(node);
    if (receive && !msg._pending) maybeAutoReceive(msg);
    if (follow) scrollToBottom(true);
    updateJumpBottom();
    return node;
  }

  function pinBottomNow() {
    // 注意 .chat 配了 scroll-behavior:smooth，直接赋 scrollTop 会变成慢速动画；
    // 临时把行内 scroll-behavior 压成 auto，保证每一帧都是无动画的精确贴底
    const prevBehavior = chatBox.style.scrollBehavior;
    chatBox.style.scrollBehavior = 'auto';
    chatBox.scrollTop = chatBox.scrollHeight;
    chatBox.style.scrollBehavior = prevBehavior;
    updateJumpBottom();
  }

  function stopBottomPin() {
    bottomPinUntil = 0;
    if (bottomPinRaf) { cancelAnimationFrame(bottomPinRaf); bottomPinRaf = 0; }
    updateJumpBottom();
  }

  // 启动 / 重新载入历史时贴底：每帧钉在底部直到布局稳定（或超时）；用户一触摸/滚轮就立刻交还控制权
  function startBottomPin(ms) {
    bottomPinUntil = performance.now() + (ms || 1500);
    pinBottomNow();
    if (bottomPinRaf) return;
    const tick = () => {
      bottomPinRaf = 0;
      if (!bottomPinUntil) return;
      pinBottomNow();
      if (performance.now() < bottomPinUntil) bottomPinRaf = requestAnimationFrame(tick);
      else bottomPinUntil = 0;
    };
    bottomPinRaf = requestAnimationFrame(tick);
  }
  ['touchstart', 'mousedown', 'wheel'].forEach(ev => {
    chatBox.addEventListener(ev, () => { if (bottomPinUntil) stopBottomPin(); }, { passive: true });
  });

  function scrollToBottom(smooth) {
    // 看图开/关过渡期间锁死聊天滚动：目标缩略图一旦被滚走，飞行落点就会错位割裂
    if (ivAnimating || ivClosing) return;
    // 首屏贴底期间一律用无动画的精确贴底（scroll-behavior:smooth 下平滑滚动会被后续布局变化甩开）
    if (bottomPinUntil) { pinBottomNow(); return; }
    // 等 DOM 真正布局完再滚，否则新气泡/图片高度还没算进去
    requestAnimationFrame(() => {
      try {
        chatBox.scrollTo({ top: chatBox.scrollHeight, behavior: smooth ? 'smooth' : 'instant' });
      } catch (err) {
        chatBox.scrollTop = chatBox.scrollHeight;
      }
      requestAnimationFrame(updateJumpBottom);
    });
  }

  // 优先使用桌面原生复制；仅原生失败且处于安全上下文时尝试现代剪贴板 API。
  async function copyText(text) {
    const active = document.activeElement;
    let start = null, end = null;
    if (active && typeof active.selectionStart === 'number') {
      start = active.selectionStart;
      end = active.selectionEnd;
    }
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.readOnly = true;
    ta.setAttribute('inputmode', 'none');
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    ta.style.top = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    let copied = false;
    try { copied = document.execCommand('copy') === true; } catch (err) {}
    ta.remove();
    if (active && active.focus) {
      try {
        active.focus();
        if (start !== null && active.setSelectionRange) active.setSelectionRange(start, end);
      } catch (err) {}
    }
    if (!copied && window.pywebview && window.pywebview.api && window.pywebview.api.copy_text) {
      try { const r = await window.pywebview.api.copy_text(text); copied = !!(r && r.ok); } catch (err) {}
    }
    if (!copied && navigator.clipboard && window.isSecureContext) {
      try { await navigator.clipboard.writeText(text); copied = true; } catch (err) {}
    }
    toast(copied ? '已复制' : '复制失败，可使用 Ctrl+C');
    return copied;
  }

  // 发送文本
  function sendText() {
    const text = msgInput.value.trim();
    if (!text) return;
    if (!ws || ws.readyState !== WebSocket.OPEN) { toast('正在连接电脑，稍后再试'); return; }
    ws.send(JSON.stringify({
      type: 'text',
      sender_id: senderId,
      device_name: deviceName,
      content: text
    }));
    msgInput.value = '';
    autoGrow();
    // 发送后等消息回显再平滑滚到底；点输入框/弹键盘时不再自动跳底
    forceFollowNext = true;
    stickBottom = true;
  }

  // 输入框：随内容自动增高（最多 4 行），并切换发送按钮亮度
  function autoGrow() {
    msgInput.style.height = 'auto';
    msgInput.style.height = Math.min(msgInput.scrollHeight, 112) + 'px';
    sendBtn.classList.toggle('ready', msgInput.value.trim().length > 0);
  }

  // 上传文件：乐观更新 —— 立刻插入带进度条的临时气泡
  function isImageName(name) {
    return /\.(jpe?g|png|gif|webp|bmp)$/i.test(name || '');
  }

  function nowTime() {
    const d = new Date();
    return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  }

  function measureImageDims(url) {
    return new Promise(resolve => {
      const im = new Image();
      im.onload = () => resolve({ w: im.naturalWidth || 0, h: im.naturalHeight || 0 });
      im.onerror = () => resolve({ w: 0, h: 0 });
      im.src = url;
    });
  }

  function uploadFiles(files) {
    Array.from(files).forEach(async file => {
      const tempId = 'tmp_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8);
      const localUrl = URL.createObjectURL(file);
      let dims = null;
      if (isImageName(file.name)) {
        // 本地图片先解出宽高再渲染：气泡一次按最终尺寸占位，不再出现高度跳动 / 闪一下
        dims = await measureImageDims(localUrl);
      }
      const tempMsg = {
        id: tempId,
        type: isImageName(file.name) ? 'image' : 'file',
        sender_id: senderId,
        device_name: deviceName,
        filename: file.name,
        saved_name: '',
        size: file.size,
        date: todayDateStr(0),
        ts: Math.floor(Date.now() / 1000),
        timestamp: nowTime(),
        _pending: true,
        client_id: tempId,
        _file: file,
        _localUrl: localUrl,   // 本机发送的图片之后一直复用这份本地资源
        _nw: dims && dims.w ? dims.w : 0,
        _nh: dims && dims.h ? dims.h : 0
      };
      allMessages.push(tempMsg);
      const node = renderMessage(tempMsg, true, true, false, true);

      const formData = new FormData();
      formData.append('file', file);
      formData.append('sender_id', senderId);
      formData.append('device_name', deviceName);
      formData.append('client_id', tempId);

      const xhr = new XMLHttpRequest();
      xhr.timeout = 30 * 60 * 1000;
      xhr.upload.onprogress = (e) => {
        if (!e.lengthComputable || !node._fill) return;
        const pct = Math.round((e.loaded / e.total) * 100);
        node._fill.style.width = pct + '%';
        node._txt.textContent = `上传中 ${pct}% · ${formatSize(e.loaded)} / ${formatSize(e.total)}`;
      };
      xhr.onload = () => {
        if (xhr.status === 200) {
          let data = null;
          try { data = JSON.parse(xhr.responseText); } catch (err) {}
          // 双保险：不等 WebSocket，直接用接口返回的 message 替换临时气泡
          if (data && data.message) {
            // 把 msg_id 绑到用户选中的原始文件上，之后点击直接秒开，不再从电脑下载
            if (hasAndroidBridge() && typeof window.Android.bindLocalFile === 'function') {
              try { window.Android.bindLocalFile(data.message.id, file.name, file.size); } catch (err) {}
            }
            finalizePending(tempId, data.message);
          } else {
            failPending(tempId, file, node, '服务器未返回消息');
          }
        } else {
          failPending(tempId, file, node, 'HTTP ' + xhr.status);
        }
      };
      xhr.onerror = () => failPending(tempId, file, node, '网络中断');
      xhr.ontimeout = () => failPending(tempId, file, node, '上传超时');
      xhr.onabort = () => failPending(tempId, file, node, '上传已取消');
      xhr.open('POST', '/api/upload');
      xhr.send(formData);
    });
  }

  function finalizePending(tempId, msg) {
    const wrap = chatBox.querySelector(`.msg-wrap[data-id="${tempId}"]`);
    const tmp = allMessages.find(m => m.id === tempId);
    const localUrl = tmp && tmp._localUrl ? tmp._localUrl : '';
    if (localUrl) msg._localUrl = localUrl;
    if (hasMessage(msg.id)) {            // WebSocket 已经先记录过，去重
      const existing = msgMap.get(msg.id);
      if (existing && msg._localUrl && !existing._localUrl) {
        existing._localUrl = msg._localUrl;
        const im = chatBox.querySelector(`.msg-wrap[data-id="${msg.id}"] img`);
        if (im) im.src = msg._localUrl;
      }
      if (wrap) wrap.remove();
      msgMap.delete(tempId);
      knownMessageIds.delete(tempId);
      allMessages = allMessages.filter(m => m.id !== tempId);
      return;
    }
    // 原地升级临时消息：复用已经在页面里解码好的图片 / 卡片 DOM，不再整颗替换，避免发送图片时闪一下
    let liveMsg = msg;
    const idx = allMessages.findIndex(m => m.id === tempId);
    if (tmp) {
      Object.assign(tmp, msg);
      if (localUrl) tmp._localUrl = localUrl;
      delete tmp._pending;
      liveMsg = tmp;
    } else if (idx >= 0) {
      allMessages[idx] = msg;
    } else {
      allMessages.push(msg);
    }
    msgMap.delete(tempId);
    knownMessageIds.delete(tempId);
    knownMessageIds.add(msg.id);
    if (searchState.open) scheduleRenderSearchResults();
    if (wrap) {
      wrap.dataset.id = msg.id;
      if (msg.date) wrap.dataset.date = msg.date;
      if (msg.ts) wrap.dataset.ts = String(msg.ts);
      if (msg.timestamp) wrap.dataset.time = msg.timestamp;
      msgMap.set(msg.id, liveMsg);
      const bubble = wrap.querySelector('.bubble');
      if (bubble) {
        bubble.classList.remove('pending');
        if (msg.saved_name && (bubble.classList.contains('img-bubble') || bubble.classList.contains('file-card'))) {
          bubble.dataset.drag = JSON.stringify([msg.saved_name]);
        }
      }
      const bar = wrap.querySelector('.pending-bar');
      if (bar) bar.remove();
      const ptext = wrap.querySelector('.pending-text');
      if (ptext) ptext.remove();
      wrap._fill = null;
      wrap._txt = null;
    } else {
      const node = createMessageNode(liveMsg, chatBox);
      chatBox.appendChild(node);
    }
    maybeAutoReceive(liveMsg);
    if (stickBottom) scrollToBottom(true);
  }

  function failPending(tempId, file, node, reason) {
    if (!node || !node._txt) { toast('发送失败：' + file.name); return; }
    node._txt.classList.add('err');
    node._txt.textContent = `发送失败（${reason}）· 点击重试`;
    node._fill.style.background = '#FA5151';
    node.onclick = (e) => {
      if (selectMode) return;
      e.stopPropagation();
      allMessages = allMessages.filter(m => m.id !== tempId);
      msgMap.delete(tempId);
      node.remove();
      uploadFiles([file]);
    };
  }

  // 事件监听
  document.getElementById('fileInput').addEventListener('change', (e) => {
    uploadFiles(e.target.files);
    e.target.value = '';
  });

  msgInput.addEventListener('input', autoGrow);

  // 电脑端 Enter 发送，Shift+Enter 换行
  msgInput.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (!isMobile && e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendText();
    }
  });

  // 支持 Ctrl+V 直接粘贴截图或文件
  window.addEventListener('paste', (e) => {
    const cd = e.clipboardData;
    let files = cd && cd.files ? Array.from(cd.files) : [];
    if (!files.length && cd && cd.items) {
      files = Array.from(cd.items)
        .filter(it => it.kind === 'file')
        .map(it => { try { return it.getAsFile(); } catch (err) { return null; } })
        .filter(Boolean);
    }
    if (files.length > 0) {
      e.preventDefault();
      uploadFiles(files);
      return;
    }
    // 桌面 EXE：WebView2 拿不到图片文件时，回退到后端直接读系统剪贴板图片
    const hasText = cd && Array.from(cd.types || []).includes('text/plain');
    if (!hasText && hasDesktopApi()) {
      e.preventDefault();
      pasteClipboardImageFromDesktop().then(ok => {
        if (!ok) toast('剪贴板里没有可粘贴的内容');
      });
    }
  });

  // 电脑端 EXE：输入框里按 Ctrl+V 走确定性路径（先看剪贴板图片，再读文本），
  // 不依赖 WebView2 对剪贴板图片的 paste 事件支持
  document.addEventListener('keydown', (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
    if (String(e.key || '').toLowerCase() !== 'v') return;
    if (!hasDesktopApi() || !window.pywebview.api.read_clipboard_image) return;
    if (document.activeElement !== msgInput) return;
    e.preventDefault();
    (async () => {
      if (await pasteClipboardImageFromDesktop()) return;
      try {
        const res = await window.pywebview.api.read_clipboard_text();
        if (res && res.ok && res.text) { insertAtCursor(res.text); return; }
      } catch (err) {}
      toast('剪贴板里没有可粘贴的内容');
    })();
  });

  // 支持把系统里的文件拖进来发送（不显示任何提示浮层，避免拖出文件后残留）
  function isFileDrag(e) {
    return e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files');
  }
  window.addEventListener('dragover', (e) => {
    if (isFileDrag(e)) e.preventDefault();   // 必须 preventDefault，否则 drop 不触发
  });
  window.addEventListener('drop', (e) => {
    if (!isFileDrag(e)) return;
    e.preventDefault();
    if (e.dataTransfer.files.length > 0) uploadFiles(e.dataTransfer.files);
  });

  function loadQrCode() {
    const img = document.getElementById('qrImg');
    const retry = document.getElementById('qrRetry');
    img.style.display = 'block';
    retry.style.display = 'none';
    img.alt = '二维码加载中';
    img.onload = () => { img.alt = '手机连接二维码'; retry.style.display = 'none'; };
    img.onerror = () => {
      img.style.display = 'none';
      retry.style.display = 'inline-block';
    };
    img.src = '/api/qrcode?_=' + Date.now();
  }

  async function showQR(trigger) {
    // 手机壳里：这个按钮就是「扫一扫」，直接调起摄像头，不弹地址窗口
    if (hasAndroidBridge()) {
      if (typeof window.Android.scanQRCode === 'function') {
        try { window.Android.scanQRCode(); } catch (err) { toast('这台手机不支持扫码'); }
      } else {
        toast('当前版本不支持扫码，请更新手机端后再试');
      }
      return;
    }
    const qm = document.getElementById('qrModal');
    const phoneView = !isDesktop;
    const qt = qm.querySelector('.modal-title');
    const qs = qm.querySelector('.modal-sub');
    // 电脑端：显示二维码 + 地址，等手机来扫
    if (qt) qt.textContent = phoneView ? '电脑连接地址' : '手机扫码连接';
    if (qs) qs.textContent = phoneView ? '把这个地址填到连接页即可' : '手机与电脑需在同一个 Wi-Fi';
    openModal(qm, trigger);
    document.getElementById('lanUrl').textContent = '加载中...';
    loadQrCode();
    try {
      const res = await fetch('/api/info');
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      document.getElementById('lanUrl').textContent = data.url;
    } catch (err) {
      document.getElementById('lanUrl').textContent = '未检测到局域网地址，请检查电脑网络';
    }
  }

  // 安卓壳扫码成功后回调：壳已经拿着扫到的地址去连接并加载页面，这里只留个钩子
  window.onQrScanned = function (text) {};

  // 安卓壳扫码失败 / 取消 / 权限被拒时回调：弹轻提示，不打断使用
  window.onQrScanError = function (msg) { if (msg) toast(msg); };

  async function clearAll(trigger) {
    if (await askConfirm('确定清空对话记录吗？（ReceivedFiles 文件夹里的文件不会被删除）', trigger)) {
      await fetch('/api/clear', { method: 'DELETE' });
    }
  }

  // ===== 顶栏「⋯ 更多」：把低频操作收进同款液态玻璃菜单 =====
  function showMoreMenu(trigger) {
    if (moreMenu.style.display === 'block') { closeCtx(); return; }
    const items = [
      { label: '更换聊天背景', icon: 'image', act: () => pickChatBg() }
    ];
    if (hasCustomBg) {
      items.push({ label: '恢复默认背景', icon: 'reset', act: () => resetChatBg() });
    }
    items.push({ sep: true });
    items.push({
      label: '清空全部记录',
      icon: 'trash',
      danger: true,
      act: () => clearAll(trigger)
    });
    const r = trigger ? trigger.getBoundingClientRect() : null;
    const x = r ? r.right : window.innerWidth - 20;
    const y = r ? r.bottom + 12 : 64;
    fillMenu(moreMenu, items, x, y);
  }

  // ===== 聊天背景：压缩后存 IndexedDB（避开 localStorage 5MB 上限）=====
  const BG_DB = 'ft_chat_bg';
  const BG_STORE = 'kv';
  const BG_KEY = 'image';
  const BG_MAX_EDGE = 1920;
  const BG_JPEG_Q = 0.85;
  let hasCustomBg = false;

  function bgOpen() {
    return new Promise((resolve, reject) => {
      let req;
      try { req = indexedDB.open(BG_DB, 1); } catch (e) { reject(e); return; }
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(BG_STORE)) db.createObjectStore(BG_STORE);
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  function bgGet() {
    return bgOpen().then(db => new Promise((resolve, reject) => {
      const tx = db.transaction(BG_STORE, 'readonly');
      const q = tx.objectStore(BG_STORE).get(BG_KEY);
      q.onsuccess = () => resolve(q.result || null);
      q.onerror = () => reject(q.error);
    }));
  }

  function bgSet(blob) {
    return bgOpen().then(db => new Promise((resolve, reject) => {
      const tx = db.transaction(BG_STORE, 'readwrite');
      tx.objectStore(BG_STORE).put(blob, BG_KEY);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    }));
  }

  function bgDel() {
    return bgOpen().then(db => new Promise((resolve, reject) => {
      const tx = db.transaction(BG_STORE, 'readwrite');
      tx.objectStore(BG_STORE).delete(BG_KEY);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    }));
  }

  let currentChatBg = null;

  function applyChatBg(blob, instant) {
    const el = document.getElementById('chatBg');
    const appEl = document.querySelector('.app');
    if (!el) return;
    // 同一张背景重复应用会闪一下：尺寸与类型都没变就直接跳过
    if (blob && currentChatBg && blob.size === currentChatBg.size && blob.type === currentChatBg.type
        && el.classList.contains('on')) {
      currentChatBg = blob;
      return;
    }
    currentChatBg = blob || null;
    if (instant) el.style.transition = 'none';
    if (el._url) { try { URL.revokeObjectURL(el._url); } catch (e) {} el._url = ''; }
    if (!blob) {
      el.style.backgroundImage = '';
      el.classList.remove('on');
      if (appEl) appEl.classList.remove('has-bg');
      hasCustomBg = false;
    } else {
      el._url = URL.createObjectURL(blob);
      el.style.backgroundImage = `url("${el._url}")`;
      el.classList.add('on');
      if (appEl) appEl.classList.add('has-bg');
      hasCustomBg = true;
    }
    if (instant) requestAnimationFrame(() => { el.style.transition = ''; });
  }

  // 把压缩后的背景上传到电脑端，并广播给所有设备同步
  async function uploadChatBgToServer(blob) {
    try {
      const fd = new FormData();
      fd.append('file', blob, 'chat_bg.jpg');
      fd.append('sender_id', senderId);
      const res = await fetch('/api/background', { method: 'POST', body: fd });
      if (!res.ok) return false;
      try {
        const data = await res.json();
        if (data && data.v) localStorage.setItem('ft_bg_ver', String(data.v));
      } catch (e) {}
      return true;
    } catch (err) { return false; }
  }

  // 以电脑端共享背景为准做一次同步：版本号没变就不重新拉取/应用，避免切回前台时闪一下
  async function syncBackgroundFromServer() {
    try {
      const res = await fetch('/api/background?t=' + Date.now(), { cache: 'no-store' });
      if (res.ok) {
        const ver = res.headers.get('X-BG-Version') || '';
        let stored = '';
        try { stored = localStorage.getItem('ft_bg_ver') || ''; } catch (e) {}
        if (ver && ver === stored && currentChatBg) return;
        const blob = await res.blob();
        if (blob && blob.size) {
          applyChatBg(blob);
          try { await bgSet(blob); } catch (e) {}
          try {
            localStorage.setItem('ft_bg_synced', '1');
            if (ver) localStorage.setItem('ft_bg_ver', ver);
          } catch (e) {}
        }
        return;
      }
      if (res.status === 404) {
        let synced = false;
        try { synced = localStorage.getItem('ft_bg_synced') === '1'; } catch (e) {}
        if (!synced) {
          let local = null;
          try { local = await bgGet(); } catch (e) {}
          try { localStorage.setItem('ft_bg_synced', '1'); } catch (e) {}
          if (local && local.size) {
            applyChatBg(local);
            await uploadChatBgToServer(local);
            return;
          }
        }
        if (!currentChatBg) return;   // 本来就是默认背景，不重复清空
        applyChatBg(null);
        try {
          await bgDel();
          localStorage.setItem('ft_bg_ver', '');
        } catch (e) {}
      }
    } catch (err) {}
  }

  // 长边压到 1920px 以内，JPEG 质量 0.85
  function compressImage(file) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const im = new Image();
      im.onload = () => {
        try {
          let w = im.naturalWidth || im.width, h = im.naturalHeight || im.height;
          const long = Math.max(w, h);
          if (long > BG_MAX_EDGE) {
            const k = BG_MAX_EDGE / long;
            w = Math.round(w * k);
            h = Math.round(h * k);
          }
          const cv = document.createElement('canvas');
          cv.width = w; cv.height = h;
          const ctx = cv.getContext('2d');
          ctx.drawImage(im, 0, 0, w, h);
          URL.revokeObjectURL(url);
          cv.toBlob(b => {
            if (b) resolve(b); else reject(new Error('压缩失败'));
          }, 'image/jpeg', BG_JPEG_Q);
        } catch (err) {
          URL.revokeObjectURL(url);
          reject(err);
        }
      };
      im.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片读取失败')); };
      im.src = url;
    });
  }

  function pickChatBg() {
    const inp = document.getElementById('bgInput');
    if (inp) inp.click();
  }

  async function resetChatBg() {
    try { localStorage.setItem('ft_bg_synced', '1'); localStorage.setItem('ft_bg_ver', ''); } catch (e) {}
    try { await bgDel(); } catch (e) {}
    applyChatBg(null);
    try {
      await fetch('/api/background?sender_id=' + encodeURIComponent(senderId), { method: 'DELETE' });
    } catch (err) {}
    toast('已恢复默认背景');
  }

  document.getElementById('bgInput').addEventListener('change', async (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = '';
    if (!file) return;
    if (!/^image\//i.test(file.type)) { toast('请选择图片文件'); return; }
    toast('正在处理背景…');
    try {
      const blob = await compressImage(file);
      await bgSet(blob);
      applyChatBg(blob);
      try { localStorage.setItem('ft_bg_synced', '1'); } catch (e) {}
      const ok = await uploadChatBgToServer(blob);
      toast(ok ? '已更换聊天背景' : '已换本机背景，但同步到电脑失败');
    } catch (err) {
      toast('背景设置失败：' + (err && err.message ? err.message : '未知错误'));
    }
  });

  // 启动时先用本地缓存秒显，再以电脑端共享背景为准同步（旧版本地背景会自动上传播种）。
  bgGet().then(blob => {
    applyChatBg(blob || null, true);
    return syncBackgroundFromServer();
  }).catch(() => {
    applyChatBg(null, true);
    syncBackgroundFromServer();
  });

  // ===== 系统返回键：先关浮层，主界面要连滑两次才退出 =====
  function handleBack() {
    if ((ctxMenu.style.display === 'block') || (editMenu.style.display === 'block')
        || (moreMenu.style.display === 'block') || (ctxBar && ctxBar.classList.contains('show'))) { closeCtx(); return true; }
    if (ivSheetOpen()) { closeIvSheet(); return true; }
    if (document.getElementById('imgViewer').classList.contains('open')) { closeImageViewer(); return true; }
    if (document.getElementById('confirmModal').classList.contains('open')) { closeConfirm(false); return true; }
    const dev = document.getElementById('devModal');
    if (dev.classList.contains('open')) { closeModal(dev); return true; }
    const qr = document.getElementById('qrModal');
    if (qr.classList.contains('open')) { closeModal(qr); return true; }
    if (selectMode) { toggleSelectMode(false); return true; }
    if (favState.open) {
      // 收藏搜索有内容时返回先清空搜索词，再按一次才关闭收藏页
      if (favKeyword.trim()) { onFavHeaderClose(); return true; }
      closeFavPage();
      return true;
    }
    if (searchState.open) {
      // 返回键与右侧 × 一致：先清空关键词/筛选并收起日历，已经干干净净再关闭搜索页
      exitSearchToCategory();
      return true;
    }
    return false;
  }
  window.__handleBack = handleBack;

  // 历史栈防误退守卫：防止平板 / 浏览器 / WebView 单次侧滑直接跳回连接页
  const useBackGuard = isMobile || navigator.maxTouchPoints > 1;
  let backGuardTimer = null;
  function armBackGuard() {
    clearTimeout(backGuardTimer);
    backGuardTimer = null;
    try {
      if (!(history.state && history.state.ftGuard)) {
        history.pushState({ ftGuard: 1 }, '', location.href);
      }
    } catch (err) {}
  }
  if (useBackGuard) armBackGuard();

  window.addEventListener('popstate', () => {
    if (handleBack()) {
      if (useBackGuard) armBackGuard();
      return;
    }
    if (useBackGuard) {
      toast('再滑一次返回');
      clearTimeout(backGuardTimer);
      backGuardTimer = setTimeout(() => {
        backGuardTimer = null;
        armBackGuard();
      }, 2000);
    }
  });

  // 切回前台：重连 WebSocket，并带上最后一条消息 ID 补拉离线期间的新消息
  function onResume() {
    if (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) {
      connectWS();
    } else if (ws.readyState === WebSocket.OPEN) {
      sendRegister();
    }
    pullMissed();
    checkPageVersion();
    syncBackgroundFromServer();
  }
  window.__onResume = onResume;
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') onResume();
  });
  window.addEventListener('pageshow', (e) => { if (e.persisted) onResume(); });

  renderSearchGrid();
  renderDateQuick();
  syncSearchChrome();
  loadHistory();
  connectWS();
  autoGrow();
</script>
</body>
</html>
"""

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
        """把文件放进系统剪贴板，之后可在微信输入框、桌面直接粘贴"""
        try:
            paths = self._resolve(saved_names)
            if not paths:
                return {"ok": False, "error": "文件不存在"}
            ok = copy_files_to_clipboard(paths)
            log(f"复制文件到剪贴板: {len(paths)} 个，结果={ok}")
            return {"ok": ok, "count": len(paths)}
        except Exception as e:
            log(f"复制文件失败: {e}")
            return {"ok": False, "error": str(e)}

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


def open_window():
    """打开独立应用窗口：优先原生窗口，其次浏览器应用模式，最后普通浏览器"""
    url = f"http://127.0.0.1:{PORT}"
    try:
        import webview

        log("使用原生窗口（pywebview）")
        # 允许下载：右键"另存为"时弹出系统保存对话框
        webview.settings["ALLOW_DOWNLOADS"] = True
        webview.create_window(
            "LinkDrop",
            url,
            width=460,
            height=740,
            min_size=(420, 560),
            js_api=DesktopApi(),
        )
        webview.start()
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


if __name__ == "__main__":
    log("=" * 30)
    log(f"程序启动，frozen={getattr(sys, 'frozen', False)}，数据目录={BASE_DIR}")

    lan_ip = get_lan_ip()
    print("=" * 45)
    print("LinkDrop已启动！")
    print(f"本机访问: http://127.0.0.1:{PORT}")
    print(f"手机访问: http://{lan_ip}:{PORT}")
    print(f"数据目录: {BASE_DIR}")
    print("=" * 45)

    threading.Thread(target=run_server, daemon=True).start()
    threading.Thread(target=discovery_beacon, daemon=True).start()

    if not wait_for_server():
        detail = SERVER_ERROR[0] if SERVER_ERROR else "未知原因"
        if detail == "已有实例在运行":
            show_error(
                "LinkDrop已经在运行了。\n\n"
                "请直接使用已经打开的那个窗口；如果没看到窗口，请在任务栏或任务管理器里查找。"
            )
        else:
            show_error(
                f"服务启动失败，端口 {PORT} 无法监听。\n"
                f"原因：{detail}\n\n"
                f"详细日志：{LOG_FILE}"
            )
        sys.exit(1)

    open_window()
