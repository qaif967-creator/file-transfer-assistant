---
prd_version: "3.2.0"
date: "2026-12-28"
r_ids: ["R-01", "R-09", "R-11"]
---

# LinkDrop v1.7.4 交接文档（唯一需求入口：`docs/prd/00_INDEX.md` 与 `00_manifest.json`）

## 1. 代码进度（T-013 已到「待验收」）

- **一次配对永久记住 + 自动重连**：
  - PC `app.py /api/pair` 成功后 `_remember_paired_peer()` 把手机 IP/端口存为 seed；任何认证过的 push/pull/beacon 也持久化对方地址（`peer_sync.py NodeConfig.add_seed` 过滤回环、`SyncEngine._register_peer` 自动写 seed）。
  - Java `joinByInvite`/`joinByCode` 请求体带 `node_id`/`port`/`name`/`platform`；`registerPeer` 对真实节点 `rememberSeed` 持久化；新增 `kickSync()`，`MainActivity.onResume` 立即重连；新增 `BootReceiver`（BOOT_COMPLETED / MY_PACKAGE_REPLACED）+ 清单权限。
  - 网页 `onResume` 非安卓端调 `/api/sync/reconcile`；「我的设备圈」面板新增 `#invitePaired` 行显示「已配对：设备名/地址」。
  - 首次配对仍需扫一次码/输一次 6 位码（防同 Wi-Fi 陌生人自动入圈），之后永久记住。
- **品牌视觉（T-015 定稿方案 B「投递入位」，取代此前的「双滴」）**：
  - `tools/build_icons.py` 生成全套：SVG 源、ICO 16–256、安卓 5 档 legacy + adaptive foreground + monochrome、`mipmap-anydpi-v26/ic_launcher.xml`、`drawable/ic_launcher_bg.xml`、`web/apple-touch-icon.png`（浏览器标签/iOS 主屏与启动器同图）。
  - T-015 第三轮重设计：方向改为「投递动作感」，出 A/B/C 三版候选做成定夺页（每版含 1024 主图 / 安卓自适应圆底 / 与微信同框桌面示意 / 16px+32px 放大像素网格 / 浅深底 128→16 阶梯），用户选定 **B「投递入位」**：左上纸白箭头斜 45° 射入右下薄荷 L 形端口。`tools/build_icons.py` 里 `VARIANT="V2"`，硬约束固化为自检（元素 ≤3、最小笔画 ≥90px、最小间隙 ≥40px、标记最远角 ≤460px、占画 14~46%）；全套产物重写：`assets/icon/*.svg`、mipmap legacy 48/72/96/144/192、adaptive foreground+monochrome 108/162/216/324/432、`drawable/ic_launcher_bg.xml`、`mipmap-anydpi-v26/ic_launcher.xml`、`app_icon.ico`（16/24/32/48/64/128/256）、`web/apple-touch-icon.png`。新增 `tests/test_icon_assets.py` 9 项 + `tools/verify_icon_assets.py` 34 项校验，账本 16 份报告全过。APK 内实测：新图与源图 16×16 灰度指纹差 0.00，与旧「双滴」差 24.30，确认真的换图。
  - 品牌色：`--green` `#07C160`→竹青 `#0B8F5A`，`--self` 气泡 `#95EC69`→薄荷 `#9EEBC9`；`.dev-save` 纯黑改品牌绿；Java 原生 `0xFF07C160` 同步。布局/间距/交互未动。
  - `app.py` apple-touch-icon 优先返回打包 PNG；Java `PeerHttpServer`/`AndroidNodeRuntime` 从 assets 提供同一 PNG。
- 版本：Windows/Android 均 `1.7.4`，Android `versionCode=45`；PRD 维持 `3.2.0`（需求落在既有 R-09/R-11/R-01，无新业务规则）。
- **验收前补修（用户反馈：长按文本没有震动）**：根因是手机端长按文字走 `enterTextSelect`（直接进选字态），这条路径漏了震动；图片/文件走 `showCtxBar` 有震。修复：`enterTextSelect` 入口补 `if (!isDesktop) haptic();`，一处覆盖主界面/搜索/收藏三处长按文字，复用原生震动桥与 500ms 防抖。新增真浏览器 E2E `T008_e2e_longpress_text_vibrates_once_on_mobile`（安卓 UA+触摸+假原生桥数震动次数：长按文字恰好 1 次、选字态内不重复、防抖内不连震、图片长按对照 1 次），截图 `longpress_text_vibrate.png`。EXE/APK 已用修复后代码重打（证书不变），桌面已换新包并重启，历史逐 ID 核对零丢失。
- **T-014 真机接收失败修复（待验收）**：用户真机反馈电脑→手机发安装包全部「接收失败」。根因三条：①`NodeUtil.urlEncode` 是表单编码把空格变 `+`，电脑按字面 `+` 找文件 404→手机标 failed（实测 `+` 编码 404、`%20` 编码 200，失败文件全含空格）；②旧版残留「在库但无下载状态」文件从不被补下载；③已 failed 文件按 RISK-03 等手动点，升级也不自救。修复：路径安全百分号编码、重试逻辑增 `statelessMissingFiles` 补调度、`start()` 增版本门控一次性抢救 failed（同版本 RISK-03 不变）。新增 `tests/java/NodeFileFixMain.java` 与两个 T014 用例；T-014 目录 14 份报告全过（0 失败）。修复版 APK 已重签（证书不变）并复制到桌面。
- **T-016 后台下载前台可见（细进度条 + 实时速度，待验收）**：用户反馈手机后台收文件时前台「什么都没有，只能干等」。根因是 v1.7.2 在 `web/app.js` 加了 `AUTO_LIMIT=200MB` 闸门，普通文件的 `recv_progress` 被直接 return，且广播里只有 pct 没有速度。本轮与网页版 Gemini 分四段协作（Java 下载循环 / Python 下载循环 / 前端渲染 / 测试），本地审核改写落盘：
  - Java `PeerNodeEngine` 与 Python `peer_sync` 同一套测速：只累计本次连接新写字节的 250ms 瞬时采样 + 时间感知 EWMA（τ=0.8s，采样间隔 ≥2s 直接覆盖重置，避免断流恢复显示假高速）；广播新增 `bytesPerSec`（0 表示样本不足）；节流四规则——首帧必发、100% 只发一次、5% 跳变最快 100ms、心跳兜底 300ms。
  - 前端拆掉闸门：任意大小都显示 `.recv-progress > .recv-bar(.recv-fill) + .recv-meta`，小字「48% · 3.2 MB/s」（≥1MB/s 一位小数，≥1KB/s 取整 KB/s，再小取整 B/s）；`bytesPerSec` 缺失或为 0 只显示百分比；大小未知走 `.is-indeterminate` 滑动态，不假装停在 0%；条宽跟随卡片（去掉写死的 238px），小字锁 16px 行高 + `tabular-nums` 防气泡抖动与数字跳动。
  - 审稿修掉三个真问题：`file_state` 非 downloading（failed/queued/waiting_peer/local_ready）必须先 `recvClear`——否则**下载失败的卡片会冻着一条永不动的进度条**；`startReceive` 改走 `recvBarStart`（先不确定态，已有真实进度不打回 0%）；`recvHasKnownSize` 只接受数字与非空十进制串，防 `[123]`/`"0x10"` 隐式转型造成假 0%。按 Gemini 建议 `AndroidNodeRuntime.onProgress` 维持空实现（引擎已单通路广播，接上会变成缺速度字段的双路覆盖）。
  - 明确**没有**恢复 v1.7.2 删掉的常驻状态文案：`.file-state-tag` 仍为 0，传完/失败节点全部清除。
- 桌面已切换：旧 v1.5.2 进程已停，31 个旧安装包收进 `桌面\LinkDrop_旧版本\`，`LinkDrop.lnk` 指向 `LinkDrop_v1.7.4_Windows.exe`；新实例 `/api/info` 返回 1.7.4，历史 157 条与磁盘逐 ID 核对零丢失，`group_key` 保留。

## 2. 测试结果（真实报告在 `docs/tasks/reports/T-013/`）

- 21 份报告全过：`task` 2 份、`related` 9 份、`full_regression` 9 份（另 1 份首轮），均 `exit_code=0, failed=0`，SHA-256 已登记账本。
- e2e 全部真浏览器（Chrome headless）：新增/补强 `getBoundingClientRect` 几何断言（已配对行/二维码/等待气泡真实渲染、尺寸达标、完整在视口内）；PC 1280 与移动 375 自检 `overflowX=0`，品牌色生效；截图 12 张在 `docs/tasks/evidence/T-013/`。
- `test_pairing_persist.py` 4 项：Java 配对后重启仍自动同步、PC 配对记住手机 seed 跨重启、已配对启动不弹配对框且面板显示已配对、BootReceiver/seed/图标静态核验。
- 打包核验 `test_release_artifacts.py` 5 项：EXE 真启动服务聊天、APK 签名证书 `b2dc7816…` 一致、versionCode 45、assets/web 齐全。
- 校验器：`verify_tasks.py --diff-check` `RESULT: PASS (0 errors)`；T-009 集群测试层级由误标 e2e 更正为 integration（纯节点测试，无浏览器）。
- T-015/T-016 报告：T-015 登记 16 份、T-016 登记 22 份（task 2 + related 6 + full_regression 14），T-016 累计 175 用例通过 / 0 失败；全量回归 14 文件 118 用例 0 失败，报告在 `docs/tasks/reports/T-015/` 与 `docs/tasks/reports/T-016/`；下载中途与完成后的截图/裁片证据在 `docs/tasks/evidence/T-016/`。
- 本地提交 `0c86d5c`（80 文件）、震动修复 `2d8e293`（20 文件）；T-014 接收失败修复 `20d39d9` + 账本衔接修正 `356679a`。全部回归重跑 0 失败（有一次节点启动时序抖动，未改代码全量重跑 8/8 通过），`verify_tasks.py --diff-check` `RESULT: PASS (0 errors)`。未手动 push（自动存档钩子按全局约定处理）。

## 3. 未解 Bug 与限制

- **手机必须安装 v1.7.4 APK**（桌面已交付）。手机目前离线（192.168.43.199:18765 拒绝连接），「退后台/重启不再重新配对」的真机验证待用户安装后连同一 Wi-Fi 确认；自动化已覆盖 Java 重启持久化与 PC seed 跨重启。
- 桌面 `peer_config.json` 的 `seeds` 当前为空：旧版从未存过 seed，新版会在手机下次认证接触（push/pull/beacon/配对）时自动写入，无需用户操作。
- `/api/background` 未设自定义背景时按设计返回 404（前端已处理），控制台可见但非缺陷。
- 图标重设计已闭环（T-015 定稿 V2「投递入位」）；后续若还要改，只需改 `tools/build_icons.py` 的几何再 `--variant` 重生成。
- **T-016 的真机观感未验证**：桌面 Chrome 已量过（条 238×3px、在视口内、fill 7→217px 递增、小字「25% · 764 KB/s」…「93% · 671 KB/s」、字号 12px、完成/失败后残留 0），但安卓 WebView 上的实际观感（条会不会太细看不见、小字在荣耀 400 上够不够清）必须等用户装新 APK 后确认。
- 断流期间的空窗是已知边界：切后台再回前台，只要数据在流动，最多等一个 300ms 心跳就恢复显示；若正好卡在阻塞 read 未超时，期间不会有新帧（不改）。

## 4. 下一步

1. 用户手机覆盖安装桌面新的 `LinkDrop_v1.7.4_Android.apk`（图标与进度条都在里面），连同一 Wi-Fi 后验证：
   - 桌面 `LinkDrop_v1.7.4_Windows.exe` 的新图标（含任务栏/窗口标题）；
   - 电脑→手机发一个几 MB 的文件，**手机把 App 放前台看卡片上有没有细进度条和「48% · 3.2 MB/s」这样的小字**；
   - 电脑→手机发带空格/中文文件名的安装包秒到并自动进 `Download/LinkDrop`；历史 failed 文件自动抢救；退后台/重启不再扫码；长按文字有震感。
2. 用户验收后把 T-001..T-016 标「已完成」（`user_approved=true`，`by="user"`）；用户明确要求时再 `git push`。
3. 与 Gemini 的协作口径（本轮验证有效，沿用）：分小块聊、先讲背景与卡点、只要一小步、只贴必要代码片段，
   单轮 45~110s 正常作答；不要写成长施工单，也不要一次性丢大文件（`gemini_delegate` 会把 `web/app.js`、
   `web/app.css`、`tests/test_file_transfer.py`、`tests/test_ui_e2e.py`、`docs/tasks/task_state.json`
   以 `max_context_bytes_exceeded` 跳过）。「让 Gemini 打包 zip 供点击下载」这条本轮走不通：它手上只有我们贴给它的
   片段，没有仓库，硬打包只能靠编造，故仍以小片段 + 本地改写为准。
