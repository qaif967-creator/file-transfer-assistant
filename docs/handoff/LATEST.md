---
prd_version: "3.2.0"
date: "2026-12-27"
r_ids: ["R-01", "R-07", "R-08", "R-11"]
---

# LinkDrop v1.7.2 交接文档（唯一需求入口：`docs/prd/00_INDEX.md` 与 `00_manifest.json`）

## 1. 代码进度（T-012 已到「待验收」，等用户真机点头）

- 问题根因：v1.7.0/1.7.1 把文件落地改成“消息先同步、各节点再排队下载”，同时网页 JS 和 Java 节点各跑一套下载器；Java 下载只存 App 私有目录且 `onFileReady` 为空，网页那套又写公共目录，两套进度互相打架，出现卡 97%。此外 `401/403/404` 被统一当成“对方不在附近”，后台队列还是单线程，一个连接卡住就会堵死后续文件。
- v1.7.2 修复：
  - 新增 `PublicStore.java`：Java 节点下载完成后立即通过 MediaStore `IS_PENDING` 原子写入 `Pictures/LinkDrop`（图片/视频）或 `Download/LinkDrop`（其它文件），并写入与 `MainActivity` 相同的 `filetransfer/received_map`，点击秒开。
  - `maybeAutoReceive` 在安卓上停用，只保留 Java 原生单一下载器；`AndroidNodeRuntime.onFileReady` 调 `PublicStore.export`；旧版已下载的私有文件在点击时由 `MainActivity.openFile` 补导出。
  - `PeerNodeEngine`：401/403/404 返回 code=3（failed），不再误报 waiting_peer；后台下载线程池 2 并发、读超时 15s、补 416/完整 `.part` 收尾；peer push/心跳上线立即 `retryWaitingFilesNow`；App 启动自动补拉最近 10 个缺失文件。
  - UI：普通文件不再显示 `接收中/源设备不在附近/已存本地/已存相册` 小字和进度条，只有 `failed` 显示一条 `接收失败 · 点击重试`；未就绪文件点击走 `Android.requestFile` 原生高优先队列，完成后 `file_ready` 自动打开。
  - Windows：`NotifyIcon` 系统托盘常驻，关闭窗口只隐藏并 balloon 提示，后台继续同步；托盘双击恢复、右键退出；第二次启动 EXE 通过 `POST /api/show_window` 唤起已隐藏窗口。
  - Android：首次启动引导 `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`；版本 `1.7.2` / `versionCode 43`。
- PRD 升 `3.2.0`（02 文件落盘流程、03 文件状态与托盘、05 `/api/show_window` 与 WS 处理同步修订）。

## 2. 测试结果（真实报告在 `docs/tasks/reports/T-012/`）

- `task`：34/34；`related`：99/99；`full_regression`：99/99（12 个测试文件实跑合并），三类均 `exit_code=0, failed=0`，SHA-256 已登记。
- 新增：`test_v172.py` 3 项（安卓单一下载器不重复下载、卡片零状态噪音、公共落盘/托盘静态）、`test_file_transfer.py` 3 项（401/404 不误报、上线即补拉、单一下载器静态）；`test_ui_e2e` 文件状态用例已改为“等待中不显示任何小字”。
- 打包：`T010_exe_built...`、`T010_apk_built...` 通过；APK 证书 SHA-256 仍为 `b2dc7816…`，`versionCode=43`，DEX 含 `PublicStore`，可覆盖安装。
- 校验器：`verify_prd.py`、`verify_tasks.py`（含 T-012 `--diff-check` 与全量）全部 `RESULT: PASS`。
- 产物：`dist/LinkDrop_v1.7.2_Windows.exe`、`dist/LinkDrop_v1.7.2_Android.apk`，已复制到桌面。
- 运行实例：桌面 v1.7.1 已退出，v1.7.2 已通过 WMI 启动，`/api/info` 返回 `1.7.2`；切换前后历史均为 129 条、原 ID 零丢失；启动日志已确认「系统托盘已启用」。
- 隔离托盘测试：`LINKDROP_PORT=8124` 独立数据目录启动，日志出现 `系统托盘已启用，关闭窗口后仍在后台同步`，随后已清理测试进程。

## 3. 未解 Bug 与限制

- 手机当前仍是 v1.7.0，必须安装 v1.7.2 APK 才能获得“原生单一下载器 + 直接写相册/Download + 401/404 修复”。旧包上卡住的记录无法在旧代码里修复。
- MediaStore 真机写入、锁屏后台接收、荣耀 MagicOS 省电策略需用户真机实测；自动化只能覆盖纯 Java 下载/状态机和静态结构。
- 8765 临时 APK 下载口在部分 Windows 防火墙/网络配置下从手机访问会失败（本机 127.0.0.1 已验证 200）；失败时用微信/数据线把桌面 APK 发到手机。
- 桌面旧 `waiting_peer` 的 APK 记录在手机升级 v1.7.2 后会由 `scheduleRecentMissingFiles(10)` 自动补拉；重复的 `(1)` 记录保留，不自动删用户文件。

## 4. 下一步

1. 手机安装桌面 `LinkDrop_v1.7.2_Android.apk`，与电脑「我的设备圈」扫码配对。
2. 真机验证：电脑发图片/APK → 手机不打开 App、锁屏，几秒后相册/`Download/LinkDrop` 直接出现；文件卡片全程无状态小字；点击秒开。
3. 电脑点 × 应收进托盘，托盘双击恢复、右键退出；关窗期间手机仍能收电脑文件。
4. 用户明确验收后再把任务标 `已完成`；`git push`/Release 由用户决定（当前全部提交仅本地）。
