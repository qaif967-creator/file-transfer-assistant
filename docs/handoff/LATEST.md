---
prd_version: "3.2.0"
date: "2026-12-27"
r_ids: ["R-01", "R-07", "R-08", "R-11"]
---

# LinkDrop v1.7.3 交接文档（唯一需求入口：`docs/prd/00_INDEX.md` 与 `00_manifest.json`）

## 1. 代码进度（T-012 已到「待验收」）

- **v1.7.2 的文件传输整改**：安卓新增 `PublicStore`，Java 节点下载完成后立即通过 MediaStore `IS_PENDING` 原子写入 `Pictures/LinkDrop`（图片/视频）或 `Download/LinkDrop`（其它文件）；网页 `maybeAutoReceive` 停用，只保留 Java 原生单一下载器；`401/403/404` 归为 failed，不再误报“源设备不在附近”；后台下载 2 并发、15s 读超时、peer 上线立即补拉、启动补拉最近 10 个缺失文件；普通文件卡片不再显示任何接收中/已存/不在附近小字或进度条；Windows 关闭窗口最小化到系统托盘。
- **v1.7.3 修复手机无限闪烁（用户实际反馈）**：根因是 `PeerHttpServer /api/info` 还硬编码 `"version": "1.7.0"`，而 APK 页面是 `1.7.2`，`checkPageVersion()` 发现不一致后不停 `location.reload()`。
  - 新增 `NodeUtil.APP_VERSION = "1.7.3"`，`/api/info` 改为读取该常量；与 `web/app.js PAGE_VERSION`、`app.py APP_VERSION` 三处统一。
  - `checkPageVersion()`：安卓 WebView 内**绝不刷新**（页面与节点同属一个 APK，刷新只会循环）；桌面端每个目标版本最多刷新一次（sessionStorage 防循环）。
  - 新增回归用例 `T012_e2e_android_version_mismatch_does_not_reload_loop`（伪造 `/api/info` 返回 1.7.0，确认页面不再重载）和 `T004_java_api_info_peer_platform_android` 的 Java/页面/后端版本一致性断言。
- 版本：Windows/Android 均 `1.7.3`，Android `versionCode=44`；PRD 维持 `3.2.0`（产品规则未变，本次是 bugfix）。

## 2. 测试结果（真实报告在 `docs/tasks/reports/T-012/`）

- `task`：44/44；`related`：100/100；`full_regression`：100/100（12 个测试文件），三类均 `exit_code=0, failed=0`，SHA-256 已登记。
- 关联测试中 `T005_pair_expired_ticket_401` 首次遇到 Windows 端口监听时序抖动（`WinError 64`），未改代码重跑 `test_win_sync` 10/10 通过。
- 打包：`T010_exe_built...`、`T010_apk_built...` 通过；APK 证书仍为 `b2dc7816…`，`versionCode=44`，DEX 含 `PublicStore`，可覆盖安装。
- 校验器：`verify_prd.py`、`verify_tasks.py`（含 T-012 `--diff-check` 和全量）全部 `RESULT: PASS`。
- 产物：`dist/LinkDrop_v1.7.3_Windows.exe`、`dist/LinkDrop_v1.7.3_Android.apk`，已复制到桌面。
- 运行实例：桌面已切到 v1.7.3，`/api/info` 返回 1.7.3；切换前后历史 130 条、原 ID 零丢失；启动日志确认「系统托盘已启用」。

## 3. 未解 Bug 与限制

- 手机必须安装 v1.7.3 APK；v1.7.2 的无限刷新是致命问题，不能继续用。
- 真机 MediaStore 写相册、锁屏后台接收、荣耀 MagicOS 省电策略需要用户安装后实测；自动化覆盖了 Java 下载状态机、版本自检防循环、静态结构与真实 Chrome 页面行为。
- 8765 临时 APK 下载口在本机验证 200；从手机访问若被 Windows 防火墙拦截，直接用微信/数据线传桌面 APK。
- 旧 `waiting_peer` 文件在手机升级后会由 `scheduleRecentMissingFiles(10)` 自动补拉；重复的 `(1)` 记录保留，不自动删除用户文件。

## 4. 下一步

1. 手机安装 `LinkDrop_v1.7.3_Android.apk`（覆盖安装即可）。
2. 打开电脑「我的设备圈」，手机扫码/输入 6 位码配对。
3. 实测：电脑发图片/APK → 手机不打开 App、锁屏，几秒后相册/`Download/LinkDrop` 出现；卡片无状态小字；点击秒开；手机页面不再闪烁。
4. 用户明确验收后再标 `已完成`；`git push`/Release 由用户决定（当前全部提交仅本地）。
