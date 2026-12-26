---
prd_version: "3.0.0"
date: "2026-12-27"
r_ids: ["R-01", "R-02", "R-03", "R-04", "R-05", "R-06", "R-07", "R-08", "R-09", "R-10", "R-11", "R-12"]
---

# LinkDrop v1.7.0 交接文档（当前唯一需求入口：`docs/prd/00_INDEX.md` 与 `00_manifest.json`）

## 1. 代码进度（10/10 任务已到「待验收」，未标「已完成」，等待用户点头）

- 架构：无主机去中心对等节点（`role="peer"`），仅支持 Windows 与 Android（不做 iOS/macOS）。
  - Windows：FastAPI + uvicorn（`app.py`）+ `peer_sync.py`（`NodeConfig`、`HistoryStore`、`SyncEngine`、`FileDownloadManager`），pywebview 窗口加载 `http://127.0.0.1:<port>/`。
  - Android：纯 Java 内置节点核心 `android/src/com/filetransfer/node/`（`LdJson`、`NodeUtil`、`PeerStore`、`PeerHttpServer`、`PeerNodeEngine`，零 `android.*` 依赖，可在桌面 JVM 直接跑），原生桥接 `AndroidNodeRuntime.java` + 前台服务 `NodeService.java`；`MainActivity` 启动默认加载本机 `127.0.0.1`。
- 前端：`web/index.html`、`web/app.css`、`web/app.js` 同源分发，Windows 经 PyInstaller `datas` 打包进 EXE，Android 经 `build_apk.sh` 打包进 `assets/web/`。保留原聊天气泡、搜索、收藏、看图弹簧动画、长按菜单、改名、背景。
- 同步协议：`G-Set` 按 `id` 并集去重、墓碑只增防复活、星标 `star_ts` LWW、Lamport `(lamport, id)` 排序、15s 定时对账 + 重连/入圈即时 `push`/`pull` 双向收敛、UDP 独立端口 HMAC 心跳（不含明文 `group_key`）。
- 安全与配对：`peer_config.json` / `node_config.json` 存 `group_key` 与一次性票据、6 位配对码；非回环 HTTP/WS 强制校验 `X-Group-Key` 或 `ld_gk` HttpOnly Cookie，回环豁免（不信 `X-Forwarded-For`）；5 次错误 30s 冷却（仅非回环 IP）。
- 文件传输：多源拉取（origin 优先）、`file_id` 去重锁与持久映射、Range 206/416 与 `.part` 断点续传、原子发布、手动点击独立优先通道、`waiting_peer`/`failed` 五态文案；安卓经本机节点由既有 `fetchToPublic` 写入相册/`Download/LinkDrop`（`IS_PENDING` 原子发布），Windows 写入 `ReceivedFiles/`。

## 2. 测试结果（真实报告在 `docs/tasks/reports/T-001..T-010/`）

- 任务状态：`T-001` 至 `T-010` 全部 `status="待验收"`，`user_approved=false`，状态历史完整合法（含一次真实的 `测试失败→开发中→待测试→待验收` 修复记录）。
- 全量回归（85 项自动化测试：Python 单测/集成、Java JVM 测试、android.jar 编译检查、Playwright 真实 Chrome E2E、跨语言 1 Windows + 2 JVM 集群测试、EXE/APK 实物核验）：`task` / `related` / `full_regression` 全部 `exit_code=0, failed=0`，SHA-256 已登记。
- 构建产物：`dist/LinkDrop_v1.7.0_Windows.exe`（19.01MB）与 `dist/LinkDrop_v1.7.0_Android.apk`（签名证书 SHA-256 与线上 v1.6.7 一致 `b2dc7816…`，`versionCode=41`，`versionName=1.7.0`）。已复制到桌面供验收（未覆盖或停止正在运行的旧 1.6.7 EXE）。
- 校验器：
  - `verify_prd.py docs/prd --repo-root .` → `RESULT: PASS (0 errors, 0 warnings)`
  - `verify_tasks.py docs/tasks --repo-root .` → `RESULT: PASS`（仅“待验收堆叠/依赖未完成”提示 WARNING，无 ERROR）
  - `verify_tasks.py docs/tasks --repo-root . --diff-check` → `RESULT: PASS`

## 3. 未解 Bug 与限制

- 代码内无已知未解决测试失败项。所有任务停留在 `待验收` 是因为按铁律必须由用户真实设备验收后才能推进 `已完成`。
- 真机专属行为（安卓真机锁屏下 ROM 省电策略对前台服务/UDP 的实际影响、国产 ROM 后台自启动白名单提示）需在真机上由用户实测；机器 JVM 测试已覆盖纯 Java 核心与协议逻辑。
- 桌面当前仍有旧版 `LinkDrop_v1.6.7_Windows.exe` 在 8000 端口运行；1.7.0 EXE 默认也用 8000 端口，需先关旧版再启动新版（详见对话中的验收步骤）。

## 4. 下一步（用户醒来后）

1. 按对话中的验收步骤测试电脑与安卓互传、无电脑两台安卓互传、断线补齐与锁屏接收。
2. 用户确认后回复“验收通过”（或指出具体问题），再将对应任务标记 `已完成`（`user_approved=true`，`by="user"`）。
3. 是否 push 到 GitHub / 发布 GitHub Release 由用户明确决定后再做（当前所有提交仅在本地）。
