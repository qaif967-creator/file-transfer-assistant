---
prd_version: "3.2.0"
date: "2026-12-28"
r_ids: ["R-01", "R-09", "R-11"]
---

# LinkDrop v1.7.4 交接文档（唯一需求入口：`docs/prd/00_INDEX.md` 与 `00_manifest.json`）

## 1. 代码进度（T-013 / T-014 / T-015 / T-016 已由用户验收「已完成」）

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
  - **第四轮：16px 单独出像素对齐简化版（C 方案，只救 16px，定稿大图一个像素没改）**。视觉审稿（Gemini 看图 + 本地逐像素复核）判定斜向纸白箭头压到 16px 会塌成一团斜白块、与端口只剩 0~1 像素纯绿缝。做法：`tools/build_icons.py` 在 64 网格作画（1 设计格 = 4 像素）、斜箭头拉直成垂直下落箭头（箭杆 3 格、箭头三层阶梯）、薄荷端口竖/横臂各 3 格、最近邻缩到 16/32、**全程不做抗锯齿**；实测 4 种颜色、纸白↔薄荷纯绿缝 3 格、四角 alpha 全 0。`app_icon.ico` 改混帧写出（16 帧=简化版，24/32/48/64/128/256 仍是定稿；24px 经肉眼判决保留原版）。标签页链路打通：`web/favicon-16.png` + `favicon-16@2x.png`、`index.html` 三条 link、PC 与手机两端路由 + 免群组密钥白名单、spec `datas += [('app_icon.ico','web')]`；托盘改为优先读 ICO 并按 `SystemInformation.SmallIconSize` 点帧（`.NET Icon(path)` 不带尺寸永远给 32×32、再被 Windows 缩回糊图），且 `app_icon.ico` 用 `bitmap_format='bmp'` 写 32 位 DIB 帧（Pillow 默认 PNG 压缩帧会被 GDI+ 解成乱码像素，实测 .NET 取 16 帧 256 色/{简化版 0/256 格相同}，改 DIB 后 4 色/256/256 全等，证据 `tools/verify_tray_icon.py` + `tray_icon_net_check.json`），否则 `ExtractAssociatedIcon` 只出 32×32 再被 Windows 缩糊。`tests/test_release_artifacts.py` 实测包内 `web/favicon-16.png`、`favicon-16@2x.png`、`app_icon.ico`、`app.js`、`app.css`、`index.html` 与仓库**逐字节一致**，APK 内 `classes.dex` 含这两个文件名（证明手机端白名单改动真进了包）。
  - **顺带修掉两个「看着像图标坏了其实是我们自己画法/链路错」的坑**：①`tools/render_icon_review.py` 的安卓自适应预览拿带透明圆角的方图直接裁圆，圆内方外透出页面深色底，看着像图标自带一圈深炭灰厚轮廓——改为背景层铺满 + `putalpha` 再裁圆，假暗色占圆内 16.56% → **0.00%**，图标本体未改；②手机端 `AndroidNodeRuntime.openWebAsset()` 有一份文件名白名单，第一版没放 favicon 两项，路由会永远 404（页面正常、标签页只剩浏览器兜底字母），已补白名单并写成断言。
- 版本：Windows/Android 均 `1.7.4`，Android `versionCode=45`；PRD 维持 `3.2.0`（需求落在既有 R-09/R-11/R-01，无新业务规则）。
- **验收前补修（用户反馈：长按文本没有震动）**：根因是手机端长按文字走 `enterTextSelect`（直接进选字态），这条路径漏了震动；图片/文件走 `showCtxBar` 有震。修复：`enterTextSelect` 入口补 `if (!isDesktop) haptic();`，一处覆盖主界面/搜索/收藏三处长按文字，复用原生震动桥与 500ms 防抖。新增真浏览器 E2E `T008_e2e_longpress_text_vibrates_once_on_mobile`（安卓 UA+触摸+假原生桥数震动次数：长按文字恰好 1 次、选字态内不重复、防抖内不连震、图片长按对照 1 次），截图 `longpress_text_vibrate.png`。EXE/APK 已用修复后代码重打（证书不变），桌面已换新包并重启，历史逐 ID 核对零丢失。
- **T-014 真机接收失败修复（待验收）**：用户真机反馈电脑→手机发安装包全部「接收失败」。根因三条：①`NodeUtil.urlEncode` 是表单编码把空格变 `+`，电脑按字面 `+` 找文件 404→手机标 failed（实测 `+` 编码 404、`%20` 编码 200，失败文件全含空格）；②旧版残留「在库但无下载状态」文件从不被补下载；③已 failed 文件按 RISK-03 等手动点，升级也不自救。修复：路径安全百分号编码、重试逻辑增 `statelessMissingFiles` 补调度、`start()` 增版本门控一次性抢救 failed（同版本 RISK-03 不变）。新增 `tests/java/NodeFileFixMain.java` 与两个 T014 用例；T-014 目录 14 份报告全过（0 失败）。修复版 APK 已重签（证书不变）并复制到桌面。
- **T-016 后台下载前台可见（细进度条 + 实时速度，待验收）**：用户反馈手机后台收文件时前台「什么都没有，只能干等」。根因是 v1.7.2 在 `web/app.js` 加了 `AUTO_LIMIT=200MB` 闸门，普通文件的 `recv_progress` 被直接 return，且广播里只有 pct 没有速度。本轮与网页版 Gemini 分四段协作（Java 下载循环 / Python 下载循环 / 前端渲染 / 测试），本地审核改写落盘：
  - Java `PeerNodeEngine` 与 Python `peer_sync` 同一套测速：只累计本次连接新写字节的 250ms 瞬时采样 + 时间感知 EWMA（τ=0.8s，采样间隔 ≥2s 直接覆盖重置，避免断流恢复显示假高速）；广播新增 `bytesPerSec`（0 表示样本不足）；节流四规则——首帧必发、100% 只发一次、5% 跳变最快 100ms、心跳兜底 300ms。
  - 前端拆掉闸门：任意大小都显示 `.recv-progress > .recv-bar(.recv-fill) + .recv-meta`，小字「48% · 3.2 MB/s」（≥1MB/s 一位小数，≥1KB/s 取整 KB/s，再小取整 B/s）；`bytesPerSec` 缺失或为 0 只显示百分比；大小未知走 `.is-indeterminate` 滑动态，不假装停在 0%；条宽跟随卡片（去掉写死的 238px），小字锁 16px 行高 + `tabular-nums` 防气泡抖动与数字跳动。
  - 审稿修掉三个真问题：`file_state` 非 downloading（failed/queued/waiting_peer/local_ready）必须先 `recvClear`——否则**下载失败的卡片会冻着一条永不动的进度条**；`startReceive` 改走 `recvBarStart`（先不确定态，已有真实进度不打回 0%）；`recvHasKnownSize` 只接受数字与非空十进制串，防 `[123]`/`"0x10"` 隐式转型造成假 0%。按 Gemini 建议 `AndroidNodeRuntime.onProgress` 维持空实现（引擎已单通路广播，接上会变成缺速度字段的双路覆盖）。
  - 明确**没有**恢复 v1.7.2 删掉的常驻状态文案：`.file-state-tag` 仍为 0，传完/失败节点全部清除。
  - **第二轮按视觉审稿返工**：进度条从「贴在卡片外面」改为**长在文件卡片内部**（宿主 `.file-card .file-info` + `in-card` 类 + 点击 `stopPropagation` 不触发卡片动作）；轨道色从 `rgba(0,0,0,.08)` 提到 `rgba(17,26,40,.14)`（白卡片上原来几乎看不见）；小字仍 12px 与 `.file-size` 同级。返工后真浏览器量到：条 162×3px 且在卡内（`inCard=true`）、与 `.file-name` 左边差 0px、与 `.file-size` 右边差 0px、卡片 238×87px、55% 时已填 89px、375px 无横向溢出、JS 报错 0；裁片像素扫描绿条 20→71→131px、灰轨道 137→88→28px（两者之和恒 ≈159px）、传完后卡片内扫不到条。卡片本身固定 238px，所以条宽验证必须用 `inCard`/左右差，不能拿 1280 与 375 两视口对比。
- 桌面已切换：旧 v1.5.2 进程已停，31 个旧安装包收进 `桌面\LinkDrop_旧版本\`，`LinkDrop.lnk` 指向 `LinkDrop_v1.7.4_Windows.exe`；新实例 `/api/info` 返回 1.7.4，历史 157 条与磁盘逐 ID 核对零丢失，`group_key` 保留。

## 2. 测试结果（真实报告在 `docs/tasks/reports/T-013/`）

- 21 份报告全过：`task` 2 份、`related` 9 份、`full_regression` 9 份（另 1 份首轮），均 `exit_code=0, failed=0`，SHA-256 已登记账本。
- e2e 全部真浏览器（Chrome headless）：新增/补强 `getBoundingClientRect` 几何断言（已配对行/二维码/等待气泡真实渲染、尺寸达标、完整在视口内）；PC 1280 与移动 375 自检 `overflowX=0`，品牌色生效；截图 12 张在 `docs/tasks/evidence/T-013/`。
- `test_pairing_persist.py` 4 项：Java 配对后重启仍自动同步、PC 配对记住手机 seed 跨重启、已配对启动不弹配对框且面板显示已配对、BootReceiver/seed/图标静态核验。
- 打包核验 `test_release_artifacts.py` 5 项：EXE 真启动服务聊天、APK 签名证书 `b2dc7816…` 一致、versionCode 45、assets/web 齐全。
- 校验器：`verify_tasks.py --diff-check` `RESULT: PASS (0 errors)`；T-009 集群测试层级由误标 e2e 更正为 integration（纯节点测试，无浏览器）。
- T-015/T-016 报告：本轮重跑并重新登记 SHA-256——全量回归 14 个测试文件 124 用例 0 失败（`tools/run_full_regression.py` 生成，一文件一份 `reg_*.json`，`full_regression.json` 只作汇总不登记）；T-015 登记 17 份（task 14/0 + favicon e2e 1/0 + related 1/0 + reg_* 14 份）、证据 13 份（新增 `.NET` 托盘取帧实测）；T-016 登记 22 份（task 2 + related 6 + full_regression 14）、证据 13 份（含卡片内进度条四态整屏图与放大裁片）。报告在 `docs/tasks/reports/T-015/` 与 `docs/tasks/reports/T-016/`。
- 图标专项：`tests/test_icon_assets.py` 9→14 项（新增 16px 像素对齐、ICO 16 帧逐格等于 `favicon-16.png` 且 24 帧仍是定稿、ICO 全帧必须 32 位 DIB 非 PNG、托盘按系统小图标尺寸点帧与三级回退、favicon 链路齐备含 Android 白名单）、`tools/verify_icon_assets.py` 34→47 项 0 失败、`tools/verify_tray_icon.py`（PY313 + pythonnet 走托盘同款 .NET API 实测 16 帧 4 色且 256/256 全等简化版，24/32 帧保留定稿）、`tests/test_ui_e2e.py` 8→10 项（新增真浏览器 favicon 解码用例）。
- 本地提交 `0c86d5c`（80 文件）、震动修复 `2d8e293`（20 文件）；T-014 接收失败修复 `20d39d9` + 账本衔接修正 `356679a`。全部回归重跑 0 失败（有一次节点启动时序抖动，未改代码全量重跑 8/8 通过），`verify_tasks.py --diff-check` `RESULT: PASS (0 errors)`。未手动 push（自动存档钩子按全局约定处理）。

## 3. 未解 Bug 与限制

- **手机必须安装 v1.7.4 APK**（桌面已交付）。手机目前离线（192.168.43.199:18765 拒绝连接），「退后台/重启不再重新配对」的真机验证待用户安装后连同一 Wi-Fi 确认；自动化已覆盖 Java 重启持久化与 PC seed 跨重启。
- 桌面 `peer_config.json` 的 `seeds` 当前为空：旧版从未存过 seed，新版会在手机下次认证接触（push/pull/beacon/配对）时自动写入，无需用户操作。
- `/api/background` 未设自定义背景时按设计返回 404（前端已处理），控制台可见但非缺陷。
- 图标重设计已闭环（T-015 定稿 V2「投递入位」+ 16px 专用简化版）；后续若还要改，大图只改 `tools/build_icons.py` 的几何再重生成，16px 只改 `TINY_SHAPES` 那 6 个矩形（48→64 网格，1 格 = 4 像素），改完必须重跑 `tests/test_icon_assets.py` + `tools/render_tiny_ship.py`。
- **本代理没有图像输入，观感结论全部来自 Gemini 看图 + 本地像素数值双轨**：16px 简化版的形状可辨识、24px 保留原版、黑角是拼板假象这三条都是它肉眼判的，本地只用「颜色数 / 间隙格数 / 四角 alpha / 圆内假暗占比 / 内容边界余量」这些可计算量复核。真机（荣耀 400 的 WebView、Windows 托盘、Chrome 标签页）最终观感仍待用户眼看。
- **测试环境已知抖动**：本机空闲内存一度只剩 0.4~0.9 GB，`test_ui_polish` 与 favicon e2e 各出现一次 Playwright「Target crashed / 卡死」，属环境资源不足而非代码回归——判据是同一条用例在释放内存后单跑即过（已实跑复验）。看到 e2e 单条偶发失败先查空闲内存再重跑，别急着改代码。
- **T-016 的真机观感未验证**：桌面 Chrome 已重量过（条 162×3px 长在卡片内、与卡片内容左右对齐、55% 已填 89px、小字「48% · 3.2 MB/s」12px、完成/失败后残留 0、375px 无横向溢出），但安卓 WebView 上的实际观感（条会不会太细看不见、卡片变高后会不会顶到图片/文件名、小字在荣耀 400 上够不够清）必须等用户装新 APK 后确认。
- 断流期间的空窗是已知边界：切后台再回前台，只要数据在流动，最多等一个 300ms 心跳就恢复显示；若正好卡在阻塞 read 未超时，期间不会有新帧（不改）。

## 4. 下一步

1. 用户手机覆盖安装桌面新的 `LinkDrop_v1.7.4_Android.apk`（图标、16px favicon 链路、卡片内进度条都在里面），连同一 Wi-Fi 后验证：
   - 桌面 `LinkDrop_v1.7.4_Windows.exe`：Windows 托盘小图标（16px 用的是像素对齐简化版，箭杆竖直、边是刀切的）、任务栏/窗口标题图标；
   - 浏览器打开本机页面看**标签页**图标（16px 槽位现在吃 `/favicon-16.png` 原图，不再让浏览器硬缩 180px 大图）；
   - 电脑→手机发一个几 MB 的文件，**手机把 App 放前台看文件卡片内有没有细进度条和「48% · 3.2 MB/s」这样的小字**；
   - 电脑→手机发带空格/中文文件名的安装包秒到并自动进 `Download/LinkDrop`；历史 failed 文件自动抢救；退后台/重启不再扫码；长按文字有震感。
2. 用户验收后把 T-001..T-016 标「已完成」（`user_approved=true`，`by="user"`）；用户明确要求时再 `git push`。
3. 与 Gemini 的协作口径（本轮验证有效，沿用）：分小块聊、先讲背景与卡点、只要一小步、只贴必要代码片段，
   单轮 45~110s 正常作答；不要写成长施工单，也不要一次性丢大文件（`gemini_delegate` 会把 `web/app.js`、
   `web/app.css`、`tests/test_file_transfer.py`、`tests/test_ui_e2e.py`、`docs/tasks/task_state.json`
   以 `max_context_bytes_exceeded` 跳过）。「让 Gemini 打包 zip 供点击下载」这条本轮走不通：它手上只有我们贴给它的
   片段，没有仓库，硬打包只能靠编造，故仍以小片段 + 本地改写为准。
