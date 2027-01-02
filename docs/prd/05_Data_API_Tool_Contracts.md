---
prd_version: "3.2.0"
book: "05"
title: "存储、接口与协议契约"
status: "Frozen"
---

# 05 存储、接口与协议契约

## 负向不变量

- 所有节点（Windows FastAPI 与安卓 Java）对本分本列出的接口路径、方法、字段名、枚举值必须完全一致。
- 枚举值只允许使用本节登记的值；接口不得返回中文状态枚举字符串给机器逻辑判断（中文仅用于 UI 文案）。
- 文件内容不内嵌 Base64 进 JSON 同步消息（缩略图可选小 base64 字段 `thumb` 除外，上限 16KB），文件字节一律走 HTTP `/files/{saved_name}`。

## 1. 需求与契约模块对照表

| 需求编号 | 关联契约章节 | 需求编号 | 关联契约章节 |
| :--- | :--- | :--- | :--- |
| R-01 | 静态资源路由 `/`、`/static/*` | R-07 | `/files/{saved_name}` 与本机文件映射 `node_files.json` |
| R-02 | `/api/info` 节点自托管字段 | R-08 | `Range` 请求与 206 响应契约 |
| R-03 | 消息结构 `/api/sync/push` | R-09 | `/api/pair` 与鉴权错误码 |
| R-04 | `/api/sync/pull` 对账接口 | R-10 | `tombstones.json` 与 `star_ts` LWW 字段 |
| R-05 | `lamport` / `origin_seq` 字段 | R-11 | 前台服务桥接口 `/api/node/status` 与原生守护 |
| R-06 | `history.json` 迁移字段与 `.bak` | R-12 | `/api/background` 与 `bg_v` 字段 |

## 2. 枚举登记表（全部字符串值在这里出现）

| 枚举类别 | 允许值（代码字符串） | 含义 |
| :--- | :--- | :--- |
| `platforms` | `windows`、`android` | 节点运行平台（安卓手机与安卓平板统一为 `android`） |
| `node_roles` | `peer` | 节点角色恒为对等节点，无中心或主节点值 |
| `file_states` | `local_ready`、`queued`、`downloading`、`waiting_peer`、`failed` | 单设备文件落盘状态（仅本地状态，不强制全节点一致） |
| `sync_kinds` | `"text"`、`"image"`、`"file"`、`"tombstone"`、`"star"`、`"background"` | 同步对象类型；前三者同时是消息 `type` 值 |
| `http_auth_codes` | `UNAUTHORIZED`、`PAIR_REQUIRED`、`PAIR_INVALID`、`INVALID_TICKET` | 鉴权失败返回 JSON 的 `code` 字段 |
| `error_codes` | `INVALID_MESSAGE`、`FILE_TOO_LARGE`、`PEER_UNREACHABLE`、`RANGE_NOT_SATISFIABLE` | 业务校验失败 `code` 字段 |

## 3. 本地文件与存储契约

所有 Windows 存储文件位于节点数据目录 `BASE_DIR`（打包后为 EXE 同级目录）；安卓存储在应用私有目录 `context.getFilesDir()/node/`。

### 3.1 `peer_config.json`（节点身份与圈密钥，权限私有）

| 字段 | 类型 | 必填 | 默认/说明 |
| :--- | :--- | :--- | :--- |
| `node_id` | string | 是 | 本机节点唯一 ID，生成后永不改变（32 位 hex） |
| `group_key` | string | 是 | 设备圈共享密钥（48 位 hex） |
| `node_name` | string | 是 | 本机显示名（沿用设备名，如电脑名/手机名） |
| `lamport` | int | 是 | 本地逻辑时钟（初始 0，单调递增） |
| `origin_seq` | int | 是 | 本机作为来源已发出消息计数（初始 0） |
| `tickets` | object | 否 | `{ "<ticket>": expiresAtMs }` 当前有效一次性邀请票据 |

### 3.2 `history.json`（JSON 数组，元素为消息对象）

每条消息对象字段契约：

| 字段 | 类型 | 必填 | 默认/说明 |
| :--- | :--- | :--- | :--- |
| `id` | string | 是 | 全局唯一 UUID hex（32 位） |
| `type` | string | 是 | `"text"` / `"image"` / `"file"` |
| `sender_id` | string | 是 | 发送者身份 ID（用于前端区分自己的气泡；保持原字段名） |
| `origin_id` | string | 是 | 首次创建该消息的节点 `node_id`（旧数据迁移填 `legacy`） |
| `origin_seq` | int | 是 | 原节点发出序号（旧数据按原顺序 1..N） |
| `lamport` | int | 是 | 逻辑时钟，排序主键（旧数据迁移填 1..N） |
| `ts` | int | 是 | Unix 秒时间戳（UI 时间显示沿用） |
| `date` | string | 否 | `YYYY-MM-DD`（UI 沿用） |
| `timestamp` | string | 否 | `HH:MM`（UI 沿用） |
| `device_name` | string | 是 | 发送设备展示名（UI 沿用） |
| `content` | string | type=`text` 必填 | 文本内容 |
| `filename` | string | type≠`text` 必填 | 原始文件名（UI 展示） |
| `saved_name` | string | type≠`text` 必填 | 全局唯一存储名（跨节点合并后不撞名；上传原名冲突时加序号或短后缀） |
| `file_id` | string | type≠`text` 必填 | 文件内容全局 ID（新消息默认取独立 UUID hex；迁移旧记录取 `saved_name`） |
| `size` | int | type≠`text` 必填 | 文件字节数（≥0） |
| `starred` | bool | 否 | 默认 `false`；收藏标记 |
| `star_ts` | int | 否 | 收藏状态最后修改毫秒时间戳，默认 `0`（LWW 比较依据） |
| `nw` / `nh` | int | 否 | 图片宽高（图片类型由服务端补齐） |
| `seq` | int | 否 | 兼容旧前端增量接口的本地序号（写盘时按排序后位置或单调值刷新，仅供兼容，不参与同步判重） |

### 3.3 `tombstones.json` 与 `node_files.json` / `node_state.json`

- `tombstones.json`：JSON 字符串数组，存放被删除消息的 `id`（只增集合，排序后写盘）。
- `node_files.json`：JSON 对象，键为 `file_id`（同时索引 `saved_name`），值为 `{ "path": "<本地绝对路径>", "size": 123, "state": "local_ready" }`。安卓端 `path` 可存 `content://` URI 字符串。
- `node_state.json`：JSON 对象，键为 `bg_v`（聊天背景版本字符串，初始为空字符串），以及 `file_retries`（`{ "<file_id>": 连续失败次数 }`）。

## 4. HTTP API 契约

### 4.1 本机前端与兼容接口

| 方法路径 | 入参 | 出参 | 状态码与错误码 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `GET /` | 无（Query `sid`、`dname` 可选兼容） | `text/html; charset=utf-8` | 200 | 返回 `web/index.html`（引用 `/static/app.css`、`/static/app.js`） |
| `GET /static/{filename}` | `filename` 仅允许 `app.css`、`app.js` | CSS / JS | 200 / 404 | 禁止路径穿越（含 `..` 直接 404） |
| `GET /api/info` | Query `page` 可选 | `{url, service:"file-transfer-assistant", version, ip, port, node_id, node_name, platform, role:"peer", proto:1}` | 200 | 平台 `windows` 或 `android` |
| `GET /api/history` | `after_seq`（兼容用，默认 0） | 排序后的消息数组 | 200 | 返回前补齐图片 `nw/nh`（若可得） |
| `WS /ws` | 浏览器 WS 连接 | 服务端 JSON 文本帧（见第 6 节） | 握手 101 | 客户端发 `{type:"text", content, sender_id, device_name}` 发文字 |
| `POST /api/text` | Form/JSON `sender_id`、`device_name`、`content` | `{status:"ok", message}` | 200 / 400 | 兼容旧 HTTP 文字入口，走同一发消息函数 |
| `POST /api/upload` | `multipart/form-data`：`file`、`sender_id`、`device_name`、`client_id` 可选 | `{status:"ok", message}` | 200 / 400（`INVALID_MESSAGE` / `FILE_TOO_LARGE`） | 文件流式落盘，`saved_name` 冲突自动加序号或短后缀，分配 `file_id` 与消息 ID |
| `POST /api/import_local` | JSON `{paths:[绝对路径...], sender_id, device_name}` | `{status:"ok", count, messages:[...]}` | 200 / 400（`INVALID_MESSAGE`） | 本机剪贴板文件导入：校验真实文件存在后复制进 `ReceivedFiles`（同名加序号不覆盖），生成 image/file 消息并广播与同步；全失败返回 400 |
| `POST /api/star/{msg_id}` | Path `msg_id` | `{status:"ok", starred:bool}` | 200 | `star_ts = now_ms`，更新后入同步推送 |
| `DELETE /api/message/{msg_id}` | `with_file=0` | `{status:"ok"}` | 200 | 默认只加墓碑不删本地磁盘文件；`with_file=1` 为旧兼容保留但**同步只广播墓碑不广播文件删除** |
| `POST /api/delete_batch` | JSON `{ids:[...]}` | `{status:"ok", deleted:int}` | 200 | 批量加墓碑 |
| `DELETE /api/clear` | 本机操作 | `{status:"ok"}` | 200 | 清空本机并广播墓碑（不删本地文件） |
| `GET/POST/DELETE /api/background` | 沿用现有契约（POST multipart `file` ≤20MB，超限 400 `FILE_TOO_LARGE`） | 背景 JPEG 或 `{status:"ok", v}` | 200 / 404 / 400 | 响应头含 `X-BG-Version` 与 JSON `bg_v` |
| `POST /api/show_window` | 本机第二次启动时 POST 空 JSON | `{ok: true}` | 200 | 仅回环调用；把已最小化到托盘的窗口唤回前台 |

### 4.2 节点间同步与配对接口（跨机访问须带圈密钥凭证）

鉴权规则：
- 来源地址为 `127.0.0.1` 或 `::1` → 直接放行。
- 非回环请求：满足任一即放行——请求头 `X-Group-Key` 等于本机 `group_key`；或请求 Cookie `ld_gk` 等于本机 `group_key`。
- `/api/pair`、`GET /`、`GET /static/app.js`、`GET /static/app.css` 允许未携带密钥访问（静态壳不含用户数据，方便打开配对页）。

| 方法路径 | 请求 JSON | 成功响应 JSON | 错误码 / 说明 |
| :--- | :--- | :--- | :--- |
| `POST /api/pair` | `{ "ticket": "<hex>" }` 或 `{ "code": "123456" }` | `{ "ok": true, "group_key": "<48hex>" }` + `Set-Cookie: ld_gk=...` | 票据过期/不存在返回 401 `INVALID_TICKET`；配对码错返回 401 `PAIR_INVALID`（连错触发冷却规则见 06） |
| `POST /api/sync/push` | `{ "proto": 1, "msgs": [...消息数组...], "tombstones": [...id数组...], "stars": [...{id, starred, star_ts}...] }` | `{ "ok": true, "added": 3 }` | `proto != 1` 返回 400 `INVALID_MESSAGE`；未授权 401 `UNAUTHORIZED` |
| `POST /api/sync/pull` | `{ "proto": 1, "ids": [...请求方已有msg id...], "tombs": [...请求方已有墓碑id...] }` | `{ "ok": true, "msgs": [...], "tombstones": [...], "has_more": bool, "bg_v": "<背景版本>", "node": {id, name, platform} }` | 未授权 401 `UNAUTHORIZED`；`msgs` 为请求方缺失消息（单批上限见 06 RISK-05），已排除本机墓碑中的消息 |
| `GET /files/{saved_name}` | 请求头可选 `Range: bytes=<start>-` | 文件字节流；支持 200 / 206 | 206 带 `Content-Range: bytes start-end/total` 与 `Accept-Ranges: bytes`；越界 Range 返回 416 `RANGE_NOT_SATISFIABLE`；跨机无密钥 401（Cookie 或 `X-Group-Key` 满足其一） |

错误响应统一 JSON 结构：`{"detail": "<人类可读描述>", "code": "<错误码枚举值>"}`，鉴权错误码见 `http_auth_codes`，业务错误码见 `error_codes`。当需要让未登录访客感知可配对状态时 `/api/info` 未授权返回 401 `code=PAIR_REQUIRED`。

## 5. WebSocket 消息帧契约（`/ws` 服务端 → 本机浏览器）

| `type` 字段 | 附加字段 | 触发时机 | 前端处理规则 |
| :--- | :--- | :--- | :--- |
| `"text"` / `"image"` / `"file"`（单条消息对象） | 完整消息字段 | 本机发送或对端同步入库 | 按 `id` 去重后追加；若 `type` 为文件/图片且本机 `file_states` 非 `local_ready` 显示进度并触发本机自动拉取 |
| `online_devices` | `devices: [{device_id, device_name, device_type, ip}]` | 对等节点上线/离线变化时 | 更新顶栏在线台数与设备弹窗列表 |
| `sync_batch` | `msgs: [...], tombstones: [...]` | 批量对账补入多条时 | 批量合并去重并按 `(lamport, id)` 排序刷新，保持底部贴底（若原本在底部） |
| `file_ready` | `id: "<msg_id>", file_id: "<file_id>", size: n` | 后台文件下载落盘完成 | 清除进度条并刷新该气泡文件/图片引用；若用户点过未就绪文件则自动打开 |
| `recv_progress` | `id: "<msg_id>", pct: 0~100` | 后台文件下载每变化 5% 或完成时 | 普通文件忽略不显示；仅 >200MB 超大文件更新最小进度 |
| `background` | `bg_v: "<version>"` | 其它节点修改了聊天背景 | 调用 `syncBackgroundFromServer()` 拉取并应用 |
| `star` | `id`, `starred` | 收藏状态同步更新 | 更新本地星标显示 |
| `clear` | 无 | 收到清空墓碑同步 | 清空当前聊天列表 DOM |
| `ping` | 无 | 保活 | 前端忽略 |

## 6. 前端原生桥补充接口（安卓 Bridge 增量）

安卓内置节点模式下，网页与原生层通过 `window.Android` 交互（保留全部原有桥方法签名不删）：

| 桥方法 | 返回 | 用途 |
| :--- | :--- | :--- |
| `getNodePort(): String` | 本机节点 HTTP 端口数字字符串 | 兼容调试与展示 |
| `joinGroupByQr(jsonText): String` | `"ok"` 或错误说明 | 解析邀请 JSON/链接，保存 `group_key` 到原生配置并触发立即向邀请方 `pull` 对账 |
| `getGroupInfo(): String` | JSON `{group_key, invite_json, pair_code, node_id, online_count}` | 邀请面板与设置读取圈信息（仅本机 WebView 调用） |
| `rotateGroupKey(): String` | 新 `group_key` | 更换设备圈密钥（旧密钥立即失效） |

跨语言同步实现提示：安卓纯 Java 节点类（放在 `android/src/com/filetransfer/node/` 包）**不 import 任何 `android.*` 类**，文件读写通过接口 `NodeFileAdapter` 注入；Windows 测试可直接用 PC JDK `javac` 编译并在 JVM 运行与 Python FastAPI 的真实 HTTP 联调。
