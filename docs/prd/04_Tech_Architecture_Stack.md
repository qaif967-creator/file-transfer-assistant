---
prd_version: "3.0.0"
book: "04"
title: "技术架构与技术选型"
status: "Frozen"
---

# 04 技术架构与技术选型

## 负向不变量

- 不引入任何需要联网拉取的新 Python pip 依赖（Python 端只用标准库 + 现有 `requirements.txt` 中的包）。
- 安卓节点核心 Java 类不得 import 任何 `android.*` 类，保证可用桌面 JDK 17 直接 `javac` 编译并在 JVM 跑真实测试；安卓框架调用只放在适配层与 `MainActivity` 中。
- 保留 PyInstaller 单文件 EXE 与手工 `build_apk.sh`（javac + d8 无 Gradle）两条构建链。

## 1. 技术栈总表

| 技术名称 | 版本 / 约束 | 用途 | 选择理由 | 当前是否已采用 |
| :--- | :--- | :--- | :--- | :--- |
| Python | 3.13（打包与后端测试环境） | Windows 节点运行时 | 现有环境，FastAPI 依赖成熟 | 已采用 |
| FastAPI + uvicorn | `fastapi==0.168.0`、`uvicorn==0.56.0` | Windows 节点 HTTP 与 WebSocket 服务 | 已验证可打单文件 EXE；`FileResponse` 原生支持 Range | 已采用 |
| websockets（uvicorn 后端） | `websockets==17.4` | WebSocket 协议实现 | 现有依赖 | 已采用 |
| pywebview | `pywebview==6.2.1` | Windows 桌面小窗口壳 | 现有依赖 | 已采用 |
| pythonnet / clr_loader | `pythonnet==3.2.1` | Windows 原生窗口桥 | 现有依赖 | 已采用 |
| qrcode | `qrcode==8.2` | 生成邀请二维码 SVG | 现有依赖，接口函数内 import | 已采用 |
| python-multipart | `python-multipart==0.0.34` | `POST /api/upload` multipart 解析 | 现有依赖，PyInstaller 显式收集 | 已采用 |
| 纯 Java HTTP + WebSocket 服务（自研 `PeerHttpServer`） | 纯 JDK `java.net.ServerSocket` + RFC6455 文本帧实现（无第三方 jar） | 安卓内置节点 HTTP + WebSocket 服务 | 零外部 jar 下载（内网/离线环境可构建）；同一套 Java 源码可在电脑 JDK 17 编译测试 | 本次新增 |
| 自研 `LdJson` | 纯 Java 无依赖 JSON 解析/序列化 | 安卓节点 JSON 编解码 | Android 的 `org.json` 桌面 JDK 没有；自研极简实现两端一致 | 本次新增 |

## 2. 运行时进程拓扑

```text
┌──────────────────────────────┐    HTTP /api/sync/push,pull  （带 X-Group-Key）    ┌──────────────────────────────┐
│ Windows 节点 (peer)           │ ◄───────────────────────────────────────────────► │ Android 节点 A (peer)          │
│ FastAPI (0.0.0.0:PORT)        │                                                 │ Java PeerHttpServer (本机端口) │
│ pywebview → 127.0.0.1:PORT    │                                                 │ Android WebView → 127.0.0.1:端口│
│ history.json / .bak / tombstone│ ◄──────────────────────────────────────────────► │ p2p_history.json / .bak         │
└──────────────┬───────────────┘      UDP 广播发现（独立对等端口）                    └──────────────┬───────────────┘
               │                                                                            │
               │            HTTP /files/{saved_name}（Range 206 / 原子落盘 / 多源回退）         │
               └────────────────────────────────────────────────────────────────────────────┘
                                                                                            ▼
                                                                       Android 节点 B (peer)（手机/平板同理自托管）
```

- **节点自托管原则**：前端只访问本机节点（`127.0.0.1`），它发的每条消息/上传文件由本机节点负责持久化，再通过同步层扩散给其它节点；其它节点同步来的消息也由接收方节点负责下载文件本体到本机。
- **无单点**：任意一个节点退出只影响它自身的实时在线能力，不影响其它节点之间继续互相同步。

## 3. 模块映射与文件职责

### 3.1 新增目录与文件

| 路径 | 归属 | 职责 |
| :--- | :--- | :--- |
| `web/index.html` | 前端 | 页面 DOM 骨架（从原 `HTML_CONTENT` 中 `<body>` 结构原样抽出，去掉内联 `<style>`/`<script>`，改为外链引用） |
| `web/app.css` | 前端 | 原 `<style>` 内容原样抽出 |
| `web/app.js` | 前端 | 原 `<script>` 内容原样抽出，最小改动接入节点状态与邀请面板 |
| `peer_sync.py` | Windows 同步核心 | 纯 Python 逻辑模块：节点配置读写、LWW/墓碑/G-Set 合并算法、`Lamport` 时钟推进、同步批次构造、对端拉取/推送线程、多源文件下载队列（Range 断点续传、`.part` 原子写）、UDP 发现收发 |
| `android/src/com/filetransfer/node/LdJson.java` | 安卓节点核心（纯 Java） | JSON 解析（对象/数组/字符串含转义与 Unicode/数字/布尔/null）与序列化 |
| `android/src/com/filetransfer/node/PeerStore.java` | 安卓节点核心（纯 Java） | 线程安全消息与墓碑集合、LWW 收藏、确定性排序、`.bak` 原子写与回退读 |
| `android/src/com/filetransfer/node/NodeFileAdapter.java` | 安卓节点接口 | 纯 Java 接口：保存上传流、按名打开读取流、获取本地文件大小、持久记录文件映射 |
| `android/src/com/filetransfer/node/PeerHttpServer.java` | 安卓节点核心（纯 Java） | `ServerSocket` 多连接线程池 HTTP 服务 + WebSocket RFC6455 握手/帧收发 + multipart 流式解析 + Range 响应 |
| `android/src/com/filetransfer/node/PeerNodeEngine.java` | 安卓节点核心（纯 Java） | 组合 `PeerStore`、发现（UDP）、推送/拉取 HTTP 客户端、下载队列，对外暴露 `sendText`、`addUploadedFile`、`onPeerBatch` 等方法 |

### 3.2 修改的现有文件

| 路径 | 修改范围（最小改动） |
| :--- | :--- |
| `app.py` | 移除巨型 `HTML_CONTENT` 字符串改由 `WEB_DIR/index.html` 提供并挂 `StaticFiles`；接入 `peer_sync` 配置/合并/同步/文件映射/鉴权；`/api/info`、`/api/qrcode`、`/api/upload`、`/api/star`、删除、`/api/sync/*` 按契约输出；保留端口快速失败、IP 缓存、`.bak` 保护；`APP_VERSION` 升 `1.7.0` |
| `文件传输助手.spec` | `datas` 加 `('web', 'web')`，`hiddenimports` 加 `peer_sync`，输出名 `LinkDrop_v1.7.0_Windows` |
| `build_apk.sh` | 把 `web/` 拷入暂存 assets 并通过 `aapt2 link -A` 或 zip 合并打包进 `assets/web/`；输出名 `LinkDrop_v1.7.0_Android.apk` |
| `android/AndroidManifest.xml` | `versionCode=41`、`versionName="1.7.0"`；加 `FOREGROUND_SERVICE`、`FOREGROUND_SERVICE_DATA_SYNC`、`POST_NOTIFICATIONS` 权限；注册 `.NodeService`（`foregroundServiceType="dataSync"`、`exported="false"`） |
| `android/src/com/filetransfer/app/NodeService.java` | 前台服务壳：创建通知渠道与常驻通知，`startForeground` 调用，委托静态共享 `AndroidNodeRuntime` 保持节点服务运行 |
| `android/src/com/filetransfer/app/AndroidNodeRuntime.java` | 安卓适配层：实现 `NodeFileAdapter`（写 MediaStore / 读 ContentResolver / 私有文件），持有 `PeerStore`、`PeerHttpServer`、`PeerNodeEngine`，给 `Bridge` 提供调用方法 |
| `android/src/com/filetransfer/app/MainActivity.java` | `loadServer` 支持本机自托管模式（默认启动加载 `http://127.0.0.1:<本机端口>`，保留手动连接远端兼容入口）；扫码回调识别邀请 JSON 调 `joinGroupByQr`；`Bridge` 增加 `getNodePort`/`joinGroupByQr`/`getGroupInfo`/`rotateGroupKey`；原生下载 `fetchToPublic` 支持请求头带圈密钥；`onDestroy` 清理资源 |

### 3.3 禁改保护点

- `android/src/com/filetransfer/app/DownloadProvider.java` 与 `QrScanActivity.java` 内部实现不删功能；扫码结果通过现有接口回调主 Activity（若现有为 static 回调或 startActivityForResult 沿用原机制）。
- Windows 剪贴板 `ctypes` 函数仅增加必要的异常保护，不删功能。

## 4. 原生进程与同步队列模型

- **Windows**：FastAPI 事件循环只负责接收请求与 WS 发送；同步 HTTP 拉推、文件下载放在后台 `threading.Thread`（守护线程）+ `queue.Queue` 队列中执行，通过 `websockets`/`asyncio` 回调把本机广播投递到事件循环（用 `loop.call_soon_threadsafe` 保证跨线程安全）。
- **安卓 Java**：`PeerHttpServer` 用固定大小可伸缩 `ExecutorService`（缓存线程池，最大 64 连接，空闲回收）处理每个 HTTP 连接；同步推送/下载分别用单线程池（下载后台单线程 + 用户点击优先线程）执行，通过监听器接口 `NodeListener` 回调 UI 线程更新 `web.evaluateJavascript`（仅用于原生提示，正常 UI 更新走本机 `/ws` 广播，减少重复）。

## 5. 测试与构建工具链

- Python 后端测试：使用已装 FastAPI/uvicorn 的 Python 3.13（WorkBuddy Python `C:\Users\25802\.workbuddy\binaries\python\versions\3.13.12\python.exe`），`unittest` + 真实 uvicorn 子进程/线程。
- Java 节点测试：使用本机 JDK 17（`C:\Users\25802\.workbuddy\binaries\android\jdk-17.0.21.1+2`）`javac` 编译 `android/src/com/filetransfer/node/*.java` 与测试入口到临时目录，`java` 执行真实 HTTP/WS 测试并输出 JSON 报告。
- 浏览器 E2E：系统 Python 3.12 的 Playwright + 本地 Chrome（后端测试服务器用 Python 3.13 子进程启动在独立临时数据目录与独立端口 181xx）。
- APK 构建：`D:\Git\bin\bash.exe build_apk.sh`，环境变量 `KS_PASS`/`KEY_PASS` 从本地口令文件读取注入，不落盘进脚本与命令日志。
