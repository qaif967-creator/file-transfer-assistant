---
prd_version: "3.2.0"
book: "01"
title: "产品总纲与需求全景"
status: "Frozen"
---

# 01 产品总纲与需求全景

## 1. 现状资产与代码盘点（2026-12-27 只读核实）

- 仓库路径：`D:\Projects\tools\file-transfer-assistant`，git 基线提交 `be56f2e`，工作区在盘点时干净。
- 主程序：`app.py`（约 8660 行，其中 `HTML_CONTENT` 内嵌字符串约 256KB）。Python 后端为 FastAPI + uvicorn，窗口为 pywebview；Windows 打包脚本 `文件传输助手.spec`。
- 现有 HTTP 路由（核实存在）：
  - 页面与资源：`GET /`、`GET /apple-touch-icon.png`、`GET /files/{saved_name}`
  - 信息与背景：`GET /api/info`、`GET/POST/DELETE /api/background`、`GET /api/qrcode`、`GET /api/clipboard_image/{token}`
  - 聊天与历史：`GET /api/history`（支持 `after_seq`）、`POST /api/text`、`POST /api/upload`、`POST /api/star/{msg_id}`、`DELETE /api/message/{msg_id}`、`DELETE /api/clear`、`POST /api/delete_batch`
  - WebSocket：`/ws`（文字消息通过 WS 发送，消息经 `manager.broadcast` 广播）
- 现有存储与常量：`BASE_DIR`（打包后取 EXE 所在目录）、`HISTORY_FILE`（`history.json`，带 `history.json.bak` 备份与读失败拒绝覆盖保护）、`RECEIVED_DIR`（`ReceivedFiles/`）、`UPLOAD_DIR`（`uploads/`）、`BG_FILE`（`chat_bg.jpg`）、`APP_VERSION`（盘点时 `1.6.7`）、`PORT`（默认 8000）、`DISCOVERY_PORT`（现有电脑发现端口 53317，报文 `FILETRANSFER|<port>`）。
- 安卓端（纯 Java，无 Gradle/AndroidX，手工 `javac` + d8 编译）：
  - `android/src/com/filetransfer/app/MainActivity.java`（WebView 壳、`Bridge` JS 接口、`loadServer` 加载远端页面、原生 `receiveFile`/`openFile`/`hasPublic`/`share`/`setViewerMode`、前台线程池与原生下载落盘）
  - `android/src/com/filetransfer/app/QrScanActivity.java`（扫码 Activity）、`DownloadProvider.java`（本地 `content://` 文件提供器）
  - `android/AndroidManifest.xml`：`versionCode=40`、`versionName=1.6.7`，当前未声明前台服务权限与服务组件；已声明 `REQUEST_INSTALL_PACKAGES`、`INTERNET`、`CAMERA` 等权限
  - `build_apk.sh`：步骤 `aapt2` 编译链接 → `javac`（classpath 含 ZXing jar）→ d8 → Python zip 合并 dex → `zipalign` → `apksigner`（口令从环境变量 `KS_PASS`/`KEY_PASS` 读取，别名 `filetransfer`）
- 现有测试基线：仓库中尚无 `tests/` 目录，也没有纳入 git 的自动化测试脚本（历次会话临时测试脚本放在仓库外临时目录）。CI `.github/workflows/release.yml` 在 push main 或 tag `v*` 时构建 EXE 与 APK 并做 EXE 包内模块自检。
- 桌面运行现状：桌面 `LinkDrop_v1.6.7_Windows.exe` 为用户当前数据目录（桌面）运行实例，本 PRD 开发过程绝不向桌面真实 `history.json`、`ReceivedFiles/` 写入测试数据，所有测试使用独立临时目录。

## 2. 产品定位与目标

- **定位**：只面向个人自己的设备（Windows 电脑、安卓手机、安卓平板），在局域网内组成免登录、无中心的「同一聊天时间线实时同步圈」。
- **核心体验**：所有文字、图片、文件统一进同一个聊天记录界面实时同步（用户拍板：“全部都塞进聊天记录里面，就是实时同步，无论是谁发的”）；谁发的其它在线设备立刻看到气泡；文件后台自动落到各端本地（手机相册/下载目录，电脑 `ReceivedFiles/`），之后点开秒开。
- **无主机**：任何一台设备（包括发起邀请的那台）都只是普通节点 `role="peer"`，不设立固定或自动选举的特殊中心；任意一台关机都不影响其余节点继续收发与同步。

## 3. 需求总表

| 需求编号 | 名称 | 优先级 | 来源 | 当前代码状态 | 目标里程碑 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| R-01 | 前端静态资源独立化并双端同源打包 | P0 | 用户拍板 + 工程底座 | 未实现（当前 HTML/CSS/JS 内嵌 `app.py`） | M1 |
| R-02 | 去中心平等节点自托管聊天（只做安卓与 Windows） | P0 | 用户拍板 | 部分实现（Windows 自托管已有，安卓当前加载远端电脑） | M2 |
| R-03 | 聊天记录实时推送与按唯一编号去重合并 | P0 | 用户拍板 | 未实现（当前只有中心广播） | M3 |
| R-04 | 离线断线增量对账补齐与防漏防循环 | P0 | 用户拍板 | 未实现（当前 `pullMissed` 依赖中心 `seq`） | M3 |
| R-05 | 确定性排序与逻辑时钟消除设备时钟偏差 | P1 | 方案补充 | 未实现（当前按追加顺序） | M2 |
| R-06 | Windows 旧历史记录自动迁移保留与备份保护 | P0 | 用户拍板 | 部分实现（`.bak` 已做，缺迁移字段） | M2 |
| R-07 | 文件本体多源拉取与本机映射单设备去重 | P0 | 用户拍板 | 未实现（当前只从中心服务器拉文件） | M3 |
| R-08 | HTTP Range 断点续传、原子落盘与进度反馈 | P0 | 方案补充 | 已实现 HTTP Range 断点续传、416 满额提交、提前 EOF 保护、可选 SHA-256 校验与本地秒传去重（原子写已有；Android 端改动待下次云端编包 APK 后生效） | M3 |
| R-09 | 设备圈群组密钥配对与圈外访问拒绝 | P0 | 用户拍板 | 未实现（当前局域网无鉴权） | M3 |
| R-10 | 删除墓碑与收藏星标同步且不删本地已落盘文件 | P1 | 方案补充 | 未实现（当前删除/收藏只作用于中心） | M3 |
| R-11 | 安卓前台服务保活与原生后台接收守护 | P1 | 方案补充 | 未实现（当前无线程级前台 Service） | M3 |
| R-12 | 聊天背景跨节点共享与本地兜底 | P1 | 代码资产延续 | 已实现中心版（需适配节点间共享） | M3 |

## 4. 范围边界

### In（本版纳入）
- Windows 电脑 EXE（Windows 11/10）与安卓手机/平板 APK（Android 7.0+，`minSdk 24`）。
- 局域网 UDP 子网广播发现、邀请二维码（含圈密钥与连接信息）/6 位配对码入圈、聊天记录实时同步与断线对账。
- 文件多源拉取、断点续传、原生自动落盘、前台服务保活、圈密钥鉴权、聊天背景同步。

### Out（本版明确排除，对应 P2 以后或不接入）
- iPhone、iPad、iPadOS Safari、macOS、macOS Safari、Linux 适配与专属分支（用户拍板“先不接苹果”）。
- 公网穿透、云端中转、账号注册登录、第三方网盘。
- 跨设备聊天历史自动覆盖手机系统相册里的原文件；任何清理记录操作删除用户相册原图。
- 品牌视觉换色大改版（保留现有界面配色与动画骨架）。

## 5. 受保护老资产清单（不可破坏）

`manifest.protected_assets.files` 列出的文件均在 2026-12-27 核实存在于磁盘。下列既有功能必须保留并可访问：

- 默认入口 `GET /` 仍返回聊天主界面（`chatBox`、`chatInput`/`msgInput`、顶栏、搜索、收藏、扫一扫入口）。
- 既有 HTTP 接口路径与字段兼容性保持：`/api/history`、`/api/info`、`/api/upload`、`/api/text`、`/api/star/{msg_id}`、`/api/background`、`/files/{saved_name}`。
- 原有看图预览（`openImageViewer`/`closeImageViewer`）、文字长按浮标、长按横栏与桌面右键菜单（含「定位原文位置」「取消收藏」）保留可用。
- Windows 既有 `history.json` 与 `ReceivedFiles/` 中的文件保持可读、可打开，迁移只追加字段不删除原消息。

## 6. 统一里程碑

见 `00_INDEX.md` 统一里程碑表：M1（R-01）→ M2（R-02、R-05、R-06）→ M3（R-03、R-04、R-07、R-08、R-09、R-10、R-11、R-12）→ M4（全模块测试矩阵、多节点跨语言仿真、EXE 与 APK 打包签名核验）。

## 7. 待拍板与开放问题

- 无未决拍板项：用户在对话中已明确批准无主机去中心实时同步进聊天、只做安卓与 Windows、历史自动迁移保留、由 AI 自主完成开发到待验收状态（用户原话：“我认同你这三个，你自己干嘛？自己干完。”）。
