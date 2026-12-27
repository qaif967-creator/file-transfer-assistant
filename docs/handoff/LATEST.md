---
prd_version: "3.1.0"
date: "2026-12-27"
r_ids: ["R-01", "R-03", "R-09"]
---

# LinkDrop v1.7.1 交接文档（当前唯一需求入口：`docs/prd/00_INDEX.md` 与 `00_manifest.json`）

## 1. 代码进度（v1.7.1 体验整改已到「待验收」，等待用户点头）

- 任务 `T-011`（PRD 3.1.0）已完成开发与测试，状态 `待验收`，`user_approved=false`；`T-001`～`T-010` 仍为 `待验收`。
- 看图 chrome 过渡：`web/app.css` 去掉 `transition: none` 瞬切；打开时顶栏上移 8px、输入栏下移 10px 并在 200ms 淡出；关闭时 `scheduleViewerChromeRestore` 在飞行结束前 180ms 开始淡入，落地即完成。系统状态栏仍瞬时切换，图片弹簧飞行参数未改。
- 我的设备圈：面板重排为 `标题+× / 居中 196px 二维码 / 设备名·IP:端口 / 配对码大号 / 复制邀请 + 次按钮（手机扫一扫加入、电脑加入设备圈）/ 刷新二维码·更换密钥` 两个小文字链接；`moreMenu` 去掉重复的邀请/加入；`qrBtn` 图标保持手机扫一扫、电脑二维码。
- 搜索/收藏：分隔条仅 `日期 + 星期`，气泡 meta 改为 `设备名 · HH:MM`（新增 `formatClock`），日期不再重复；主聊天不变。
- 复制/粘贴与菜单：`app.py` 新增 `copy_files_with_image_to_clipboard`（WinForms GUI 线程 `DataObject` 同时 `SetFileDropList` + `SetImage`），`DesktopApi.copy_files` 对图片自动带位图；菜单合并为一个 `复制`，去掉 `复制图片`/`复制文件` 分立与各处菜单的 `多选`（顶栏多选保留）。新增 `read_clipboard_files`（CF_HDROP）与 `POST /api/import_local`，前端 `Ctrl+V`/右键粘贴优先导入剪贴板文件。
- 在线设备与设备弹窗：`onlineCount` 统一显示 `N台`（1 台为 `1台`）；弹窗标题 `设备`，无副标题，每行图标+名称，仅本机显示 `本机` 小标，底部一行改名。
- 版本：`APP_VERSION`/`PAGE_VERSION` = `1.7.1`，Android `versionCode=42` / `versionName=1.7.1`，spec 输出 `LinkDrop_v1.7.1_Windows`，APK 输出 `LinkDrop_v1.7.1_Android.apk`。
- PRD 已按用户拍板增量升 `3.1.0`（00_INDEX、03、05 内容与变更记录更新，00～07 frontmatter 与 manifest 版本一致）。

## 2. 测试结果（真实报告在 `docs/tasks/reports/T-011/`）

- 专项用例：`tests/test_ui_polish.py` 8 项（5 项 Playwright Chrome E2E + 2 项导入接口集成 + 1 项静态结构）；`tests/test_ui_e2e.py` 已按新入口与新文案更新并 7/7 通过。
- `task`：27/27 通过；`related`：85/85 通过；`full_regression`：93/93 通过（11 个测试文件实跑合并），三类报告均 `exit_code=0`、`failed=0` 且 SHA-256 登记一致。
  - 备注：关联阶段 `T005_background_sync_between_nodes_and_oversize_rejected` 首次出现 15s 等待超时，未改任何代码重跑 `test_win_sync.py` 10/10 通过，随后全量回归也通过，判为时序抖动。
- 打包核验：`T010_exe_built_contains_web_and_starts_serves_chat`、`T010_apk_built_signed_cert_match_version_41_contains_assets_web` 通过；APK 证书 SHA-256 仍为 `b2dc7816…`，`versionCode=42`，可覆盖安装；桌面真实 `history.json` 只读副本迁移测试通过、原文件哈希未变。
- 校验器：`verify_prd.py`、`verify_tasks.py`（含 `--task T-011 --diff-check` 与全量）全部 `RESULT: PASS`。
- 产物：`dist/LinkDrop_v1.7.1_Windows.exe`（19,940,885 B）与 `dist/LinkDrop_v1.7.1_Android.apk`（554,807 B），已复制到 `C:\Users\25802\Desktop\`。
- 运行实例：桌面旧 v1.7.0（PID 20316/24312）已退出，v1.7.1 已通过 WMI 独立启动并监听 8000 端口，`/api/info` 返回 `1.7.1`；切换前后桌面历史均为 126 条、原 ID 零丢失。另在本机 8765 端口开了只含 APK 的临时下载目录，供手机同 Wi-Fi 直接下载。

## 3. 未解 Bug 与限制

- 合并剪贴板「文件+位图」的双格式 DataObject 在自动化里做了代码结构断言，但真实「粘进微信出图片 / 粘进资源管理器出文件 / 本机聊天框 Ctrl+V 粘贴」需要用户在桌面正在运行的 v1.7.1 窗口里实测确认。
- 手机端必须安装 v1.7.1 APK（或先装 ≥1.7.0 的新版）并扫码/配对加入电脑设备圈后才能验证真机自托管同步；旧版手机 App 下载不带 `group_key` 导致的 `HTTP 401` 在旧包上无法修复。
- 安卓真机的 ROM 后台省电策略、锁屏接收仍属真机手测项。
- 8765 临时 APK 下载服务若被 Windows 防火墙拦截，可直接用微信/数据线把桌面 APK 发到手机。

## 4. 下一步

1. 用户在桌面 v1.7.1 窗口逐项验收本版交互（退出看图、设备圈、搜索/收藏时间、复制粘贴、在线设备弹窗），并在手机安装 APK 配对实测。
2. 用户明确验收后，再将对应任务标记 `已完成`（`user_approved=true`、`by="user"`）。
3. 是否 `git push` 或发布 Release 由用户明确决定（当前全部提交仅在本地）。
