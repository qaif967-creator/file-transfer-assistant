# LinkDrop — 项目状态

局域网「微信文件传输助手」。电脑端是单文件 FastAPI + pywebview 原生窗口，手机/平板端是手写 Android WebView 壳。免登录、不自动删除、支持文字 / 图片 / 任意大文件互传。

## 目录结构

```
app.py                     电脑端全部代码：FastAPI 后端 + 内嵌前端页面（HTML_CONTENT）
文件传输助手.spec           PyInstaller onefile 打包配置
build_apk.sh               手工 APK 构建（aapt2 → javac → d8 → zipalign → apksigner）
app_icon.ico               EXE 图标
android/
  AndroidManifest.xml      权限、Provider、enableOnBackInvokedCallback
  keystore.jks             固定签名密钥（alias=filetransfer；口令不入库，只存环境变量 KS_PASS/KEY_PASS 与 GitHub Secrets）
  src/com/filetransfer/app/
    MainActivity.java      WebView 壳、UDP 发现、分享入口、公共目录直存、桥接口
    DownloadProvider.java  把本地/公共目录文件以 content:// 交给系统
  res/                     图标与字符串
dist/                      构建产物与运行时数据
  文件传输助手.exe
  文件传输助手.apk
  ReceivedFiles/           收到即原名直存
  uploads/                 旧版遗留文件（仍可下载/打开）
  history.json             消息历史
  启动日志.txt
```

## 构建

```bash
# APK（无 Gradle，手工工具链）
bash build_apk.sh

# EXE（先关闭正在运行的旧 EXE，再删除 dist/文件传输助手.exe）
python -m PyInstaller 文件传输助手.spec --noconfirm
```

工具链路径可用环境变量覆盖，未设置时使用以下本机默认值：
- SDK `/c/Users/25802/.workbuddy/binaries/android/sdk`（只有 `platforms/android-34`、`build-tools/34.0.0`）
- JDK `/c/Users/25802/.workbuddy/binaries/android/jdk-17.0.21.1+2`
- minSdk 24 / targetSdk 34

**没有 AndroidX 依赖**，也没有 Gradle。全部用平台 API 实现，所以 `MainActivity` 继承的是 `android.app.Activity`。

## 电脑端（app.py）

### 服务端
- 收到文件按**原始文件名**直存 `ReceivedFiles/`，同名自动 `文件名 (1).后缀` 递增。
- `history.json` 每条消息带 `seq`（全局递增）和 `rel_path`（真实相对路径）。
- WebSocket `/ws`：连接后发注册包 `{type:"register", device_id, device_name, device_type, last_seq}`，
  服务端维护在线设备并向全员广播 `online_devices`。
- UDP 广播 `FILETRANSFER|8000` 供手机自动发现；单实例 + 端口占用重试。
- `DesktopApi`（pywebview）：打开文件夹、复制文件到剪贴板（CF_HDROP）、另存为、原生 OLE 拖出。

### 路由
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 前端页面 |
| GET | `/api/history` | 全量；`?after_seq=N` 只取 N 之后的新消息 |
| GET | `/api/info` | 本机局域网地址 |
| GET | `/api/qrcode` | 连接二维码 |
| POST | `/api/upload` | 上传文件（流式写盘） |
| POST | `/api/text` | 发送文字 |
| GET | `/files/{saved_name}` | 下载 / `?inline=1` 内联 |
| DELETE | `/api/clear` | 清空记录（不删文件） |
| DELETE | `/api/message/{msg_id}` | 删除单条，`?with_file=1` 同时删文件 |
| POST | `/api/delete_batch` | 批量删除 |
| POST | `/api/star/{msg_id}` | 收藏 / 取消收藏 |
| WS | `/ws` | 实时同步 + 设备在线列表 |

**注意**：`/api/preview` 已彻底移除，只有图片走应用内全屏预览，其他文件一律点击用系统程序打开。

### 前端要点
- 上传乐观更新：先插 `_pending` 临时气泡，接口返回后 `finalizePending()` 替换；WS 按 `msgMap.has(msg.id)` 去重。
- 所有消息统一靠右，来源和时间显示为灰色小字。
- 设备身份：`localStorage['transfer_sender_id']`（即 `device_id`）、`device_name` 存本地。
- 顶部左上角显示「N台在线」，点击弹设备列表并可改本机名。

## 手机端（Android）

### 存储策略
- 图片 / 视频 → MediaStore 写入 `Pictures/文件传输助手/`（系统相册和微信发图立刻可见）。
- 其他文件 → `Download/文件传输助手/`，原文件名。
- **200MB 以内**自动静默直存；超过 200MB 不后台拉取，卡片显示「文件较大 · 点击接收」。
- 本机自己发出的消息（`msg.sender_id === senderId`）**不触发自动下载**。

### 原生桥接口（`window.Android.*`）
| 方法 | 说明 |
|---|---|
| `receiveFile(msgId, savedName, fileName, kind, thenOpen)` | 下载到公共目录，`thenOpen=true` 下完自动打开 |
| `hasPublic(fileName, kind)` | 公共目录里是否已有，返回 `content://` URI |
| `openPublic(msgId, uriStr, fileName)` | 用给定 URI 拉起系统程序 |
| `openFile(msgId, savedName, fileName, kind)` | **三级打开优先级**，返回 `"local"` / `"public"` / `"download"` |
| `bindLocalFile(msgId, fileName, size)` | 上传完成后把 `msg_id` 绑到用户选中的原始 Uri |
| `saveFile(savedName, fileName, kind)` | 兜底重新保存 |
| `saveToAlbum(savedName, fileName)` | 看图长按菜单的「保存到相册」 |
| `share(json)` | 系统原生分享面板（微信 / QQ） |
| `setDeviceName(name)` | 同步设备名 |
| `setViewerMode(on)` | 看图开关：同一帧触发状态栏 240ms 淡出 / 淡入 |
| `haptic()` | 轻微震动 |

### 三级打开优先级
1. **本机原文件**：`SharedPreferences` 里 `msg_id → original_uri` 映射，用 `openAssetFileDescriptor` 校验可读（`SecurityException` 视为失效并清映射）。
2. **公共目录已接收文件**：`findPublicUri()` 命中即用 `content://` 秒开。
3. **兜底拉取**：前两级都不行才走进度条从电脑下载，下完自动打开。

前两级直接秒开，**绝不出进度条**。

### 文件选择
`onShowFileChooser` 用 `Intent.ACTION_OPEN_DOCUMENT`（带 `FLAG_GRANT_PERSISTABLE_URI_PERMISSION`），
在 `onActivityResult` 里 `try-catch` 调 `takePersistableUriPermission`，不支持的第三方选择器静默跳过。
选中的 Uri 先记进 `local_pending`，上传完成后由 `bindLocalFile` 按文件名 + 大小绑定到 `msg_id`。

### 状态栏
- `statusBarColor` **写死 `Color.TRANSPARENT`**，全工程不再动态修改。
- Edge-to-Edge（`setDecorFitsSystemWindows(false)`）+ 挖孔区 `SHORT_EDGES` + 清单 `hardwareAccelerated="true"`。
- `animateStatusBar(show, 240ms)`：API 30+ 走 `controlWindowInsetsAnimation` + `ValueAnimator` 插值
  `setInsetsAndAlpha(insets, alpha, fraction)`，结束调 `controller.finish(show)`；
  用 `barGen` 代数 + 超时 Runnable 防卡死；低版本回退直接 show/hide。
- `pushInsets()` 注入 `--safe-top` / `--safe-bottom`，**必须除以 density** 再 `coerceIn(24, 56)`。
  前端只在 `.header` 一处用 `var(--safe-top, env(safe-area-inset-top, 0px))`。

### 预测式返回（侧滑跟手）
- 清单 `android:enableOnBackInvokedCallback="true"`。
- API 34+ 注册 `android.window.OnBackAnimationCallback`（平台 API，非 AndroidX），
  API 33 注册普通 `OnBackInvokedCallback`，更低版本走 `onBackPressed()`。
- 预览打开时把 `onBackStarted` / `onBackProgressed(progress, swipeEdge)` / `onBackCancelled` / `onBackInvoked`
  透传给前端 `window.onNativeBackStarted` / `onNativeBackProgress` / `onNativeBackCancelled` / `onNativeBackPressed`。
- 前端在 `requestAnimationFrame` 里按进度实时缩小（`1.0 → 0.72`）+ 向滑动方向偏移，黑底同步变浅。

### 看图动画
- 预览层与 `<img>` **常驻挂载**（平时 `visibility: hidden`），不创建任何临时飞行层。
- 只动画 `transform` 和 `opacity`，严禁动 `top/left/width/height/border-radius`。
- 缩放与位移按 `naturalWidth / naturalHeight` 算出 `object-fit: contain` 下的**真实内容矩形**，
  再与气泡 `getBoundingClientRect()` 对齐。
- 进入 260ms `cubic-bezier(0.28, 0.84, 0.42, 1)`；退出 300ms `cubic-bezier(0.22, 1, 0.36, 1)`，
  最后 20%（约 60ms）提前恢复缩略图并让预览图淡出交接。
- `touchmove` 只记录坐标，样式写在 rAF 里，每帧最多一次。

### 液态玻璃菜单
- 看图长按浮层（深色）：`rgba(32,32,36,0.72)` + `blur(28px) saturate(180%)` + 22px 圆角，
  左右 14px 边距、底部 `calc(12px + env(safe-area-inset-bottom))`，52px 行高、0.5px 分割线，
  下方 10px 独立「取消」胶囊；遮罩 `rgba(0,0,0,0.32)`。
- 聊天气泡长按菜单（浅色）：`rgba(255,255,255,0.82)` + `blur(24px) saturate(180%)` + 18px 圆角，
  18px 线性 SVG（`stroke-width: 1.75`），文字 `#1C1C1E`，删除用 `#FF3B30`；
  按气泡上下位置智能定位、留 12px 安全边距，`transform-origin` 跟着触发点走。

## 已知注意点

- **打包 EXE 前必须结束正在运行的旧 `文件传输助手.exe`**（它占着 `dist/` 里的 exe 和 8000 端口）。
- `android/keystore.jks` 是固定签名密钥，不要换，否则手机端无法覆盖安装。
- MediaStore 的 APK URI 少数机型装不上时，`launchInstaller` 会兜底复制到缓存再走 Provider。
- Android 10 及以下没有渐进控制，看图时不隐藏状态栏，只切图标深浅（不使用被禁的 `FLAG_FULLSCREEN`）。
- 平台 API 34 的 `OnBackAnimationCallback` 只在 Android 14+ 有效；更早版本侧滑返回没有实时进度。
- `WindowInsetsAnimationControlListener` 的真实签名是 `onReady(controller, int types)` / `onFinished` / `onCancelled`，
  `setInsetsAndAlpha(Insets, float alpha, float fraction)` 是三参数。

## 验证方式

无头 Chrome + CDP 脚本跑真实页面（`build/viewer_test.html` + `build/cdp_test.js`），
确认动画关键帧只有 `transform` / `opacity`、无临时层、关闭后 `<img>` 仍挂载、缩略图可见性正确恢复、
侧滑进度驱动缩放与背景透明度、液态玻璃材质与图标数量。

## 第四轮改动（顶栏 / 多选 / 收藏夹 / 背景 / 看图切图）

### 长按震动
- `haptic()` 加 `lastHapticTime` 500ms 防抖锁，JS 是**唯一震动源**。
- `chatBox` / 收藏夹 / 看图 `stage` 的 `contextmenu` 一律 `e.stopPropagation()`，防止子元素与父气泡各触发一次。
- Android `configureWeb()` 里 `web.setHapticFeedbackEnabled(false)`——关掉 WebView 自带的长按触感。
  `setLongClickable(true)` 保留，输入框长按粘贴不受影响。

### 顶栏与窗口
- 电脑端窗口 `460 x 740`，`min_size=(420, 560)`。
- `.brand-title` / `.online-count` 都是 `white-space: nowrap; flex-shrink: 0`。
- 顶栏只剩 4 个 18px 线性 SVG（`stroke-width: 1.75`）：收藏 / 多选 / 扫码 / 更多。
- 「更多」弹出同款浅色液态玻璃菜单：更换聊天背景、（已设背景时才有的）恢复默认背景、清空全部记录（`#FF3B30` + 二次确认）。

### 多选
- 进入多选：`app.selecting` 让输入胶囊 `opacity:0 + translateY(10px) + pointer-events:none` 淡出，
  `.sel-bar.show` 在**同一位置**顶替（`display:flex`）。
- 已删除「完成」按钮。退出方式：再点顶栏高亮的多选图标 / 左上角 `×` / 手机返回键。
- 顶栏左侧 `.sel-head`（`已选 X 项` + `×`）在多选时替换 `.brand`。
- 底部胶囊 4 个等宽 `.sel-act`：全选 / 转发 / 收藏 / 删除，上 18px 图标 + 下 11px `white-space:nowrap` 文字。

### 独立收藏夹
- `#favPanel`：`position: fixed; inset: 0; z-index: 800`，280ms `cubic-bezier(0.22,1,0.36,1)` 从右侧推入。
- **主聊天列表 DOM 与 `scrollTop` 完全不动**——彻底废除原先「重新渲染主列表筛选收藏」的做法。
- 内含液态玻璃导航栏（`← 返回` + `我的收藏 (N)`）、时间倒序列表；可直接预览图片 / 系统打开文件 / 复制文字 /
  取消收藏（`.leaving` 淡出后移除，并同步主列表星星）。
- `showFav` / `toggleFavView` / `renderAll` 里的收藏筛选已全部删除。
- 返回键与 Escape 都会先关收藏夹。

### 聊天背景
- `#bgInput` 选图 → `compressImage()`（长边 ≤1920px，JPEG 0.85）→ IndexedDB（库 `ft_chat_bg`，store `kv`），
  避开 `localStorage` 5MB 上限，重启保留。
- `.chat-bg`：`background-size: cover; background-position: center`，`::after` 叠 `rgba(255,255,255,0.18)` 柔光遮罩。

### 看图左右切换
- 预览层常驻三张图：`#ivPrev` / `#ivImg` / `#ivNext`，全部 `position:absolute` 按各自 contain 尺寸定位，
  动画只动 `transform` / `opacity`。
- `ivCollect(scope, msg)` 从当前列表（主聊天或收藏夹）提取图片序列与 `ivIndex`。
- 手势：移动超过 `IV_AXIS_LOCK = 8px` 立刻锁定轴向。水平 → `ivTrack` 跟手，相邻图间隔 `IV_GAP = 16px`；
  超过屏宽 `IV_COMMIT = 25%` 或 flick（`> 0.45 px/ms`）触发 260ms 切换；首尾无图时 `dx * 0.32` 阻尼回弹。
  垂直 → 原有跟手下拉退出。放大态（`scale > 1.02`）优先平移，到边缘继续拖才切图。
- 电脑端：`←` / `→` 键切图，两侧 `.iv-arrow` 鼠标移动时显示、静止 1.6s 淡出（仅 `isDesktop`）。
- 切换后恢复上一张气泡原图、隐藏当前张气泡原图；退出时落点取**当前正在看的那张**气泡坐标，
  气泡滚出可视区会先 `scrollIntoView({block:'center', behavior:'instant'})` 再飞回。
- `#ivPager` 页码胶囊：切换时浮现，1.2s 无操作自动淡出。

## 第五轮改动（多角色工程审核与可靠性修复，2026-12-20）

### 电脑端
- history.json 所有读改写统一 `_history_lock`；`save_history` 临时文件 + `os.replace` 原子落盘。
- 上传先 `O_EXCL` 创建独立 `.part`，流式写完后原子发布；异常/断开清理临时文件并关闭 UploadFile。
- 上传消息新增 `client_id`，前端同名并发上传按临时 ID 精确归并，不再按文件名猜归属。
- 收藏、删除、批量收藏/删除均检查 HTTP 结果，失败不伪报成功。
- localStorage 读写安全降级；WS 使用 generation 防止旧连接干扰，重连主动 `pullMissed`。
- 历史快照与 WS 增量按 id 合并；中文 IME 组合输入 Enter 不发送；外链 `noopener noreferrer`。

### Android
- `fetchToPublic` 成功后才清除 IS_PENDING/发布文件，网络、写入、发布失败删除本次 pending 或 `.part`，流统一关闭。
- 新增 `msgId → received URI + size` 持久化映射；查找公共目录文件同时校验大小和 pending 状态，避免同名消息打开错内容。
- JS `hasPublic/openFile` 传 msgId 与 size；转发也携带 id/size。本机原文件绑定不再接受同名不同大小。
- Android 9 以下先写 `.part` 后改名，避免直接覆盖同名旧文件；兼容旧版三参数桥接口。

## 第六轮改动（原生扫码、收藏模式与 LinkDrop 品牌，2026-12-21）

- Android 集成 ZXing Android Embedded，连接页提供原生「扫码连接电脑」，支持相机权限和扫码结果自动连接。
- 文件打开保留旧桥接参数和实际接收 URI 回退，异常显示具体原因，不再笼统提示更新。
- 收藏改为主聊天内模式：顶栏原位返回/标题、输入区退出、共用主背景，不再有独立收藏页与独立背景。
- 产品品牌改为 LinkDrop；Android 包名、Provider、UDP 标识、仓库地址和旧数据键名保留。
- 当前候选版本 `v1.2.1_20261221`，Android `versionCode=4`、`versionName=1.2.1`。
- 新接收文件目录为 `Pictures/LinkDrop`、`Download/LinkDrop`；旧中文目录不迁移、不删除。

### 验证
- 隔离临时目录回归：同名并发上传两份内容均保留、无 `.part`；中断上传无正式文件/临时文件残留。
- 20 路并发历史追加无丢消息、seq 唯一；发送与收藏并发保留全部记录。
- Python AST、内嵌 JS `node --check` 通过；FastAPI `/` 与 `/api/info` TestClient 冒烟通过。
- Android 实际 javac/d8 构建成功，APK v2/v3 签名通过；PyInstaller EXE 构建成功。
- 未做 Android/iPhone 真机测试；UDP 伪造主机、取消系统分享上传、文字 ACK/重试、iOS Web Share 仍属后续改进。

## 第七轮改动（v1.3.0–v1.3.4 迭代，2026-12-21）

> 说明：v1.3.0–v1.3.4 在 dist 中留有构建产物，但没有单独的 git commit；以下内容依据 WorkBuddy 会话记录整理，细节以当前代码为准。

- v1.3.0：收藏与多选顶栏冲突修复（收藏标题缩为「收藏（N）」，多选时只显示退出与已选 N 项）；「更多」菜单曾新增文件管理入口（后续版本调整）；向上滚动后显示「↓ 回到底部」浮标。
- v1.3.1：修复收藏模式进入多选后标题被多选工具条挤掉的问题；收藏/聊天/文件三处多选统一顶栏，窄屏优先保留模式标题。
- v1.3.2：页签「传输 / 收藏 / 管理」移到顶栏下方单独一行，顶栏恢复原样；移除「更多」里的文件管理入口；管理分类新增「音乐」（mp3/wav/flac/aac/ogg/m4a/wma 等后缀）；多选时隐藏页签。
- v1.3.3：页签改到输入框上方；管理面板改为实色白底、两行分类。
- v1.3.4：聊天长按「回到底部」验证通过；新增轻量编辑菜单，粘贴可直接读剪贴板。

## 第八轮改动（v1.3.5，2026-12-21）

- 常驻三段页签：传输 / 收藏 / 管理，居中液态玻璃胶囊（`#viewTabs`），当前段高亮；多选时页签隐藏、退出后恢复。
- 管理面板打开时列表底部预留面板高度，面板/工具区改用 Q 弹弹簧动画。
- 删除重复的回底箭头；输入区增加按住反馈与消息定位闪烁动画。
- Android versionCode、`build_apk.sh`、`文件传输助手.spec` 版本号同步。

## 第九轮改动（v1.3.6，2026-12-21）

- 字体跟随系统：`font-family: system-ui, -apple-system, "Segoe UI", Roboto, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif`，Android WebView 同步系统字体。
- 页签按钮响应提速（`:active` 缩放反馈）。
- 弹窗动画统一为弹簧曲线。
- 自己发送的消息实时显示当前设备名（改名立即全局生效），对方消息仍显示报名时的设备名。
- 当前版本：Windows `LinkDrop_v1.3.6_20261221_Windows.exe`，Android `LinkDrop_v1.3.6_20261221_Android.apk`。

## 第十轮改动（v1.4.0，2026-12-22）

### 信息架构
- 删除底部「传输 / 收藏 / 管理」三段页签；打开即传输主界面，底部只保留输入胶囊。
- 顶栏恢复星标收藏按钮，并新增放大镜搜索按钮；两者进入同一个查找界面，分别默认开启 / 关闭「只看收藏」。
- 查找界面固定在顶栏下方：返回按钮、搜索框、独立的「★ 收藏」开关、细分隔线、横向类型胶囊（全部 / 图片 / 视频 / 音乐 / 文档 / 压缩包 / 安装包 / 文字 / 其他）。
- 关键词、收藏开关与类型可组合筛选；收藏结果内也能继续搜索或按类型筛选，关闭「收藏」开关即扩大到全部历史。
- 查找结果按时间倒序、最新在顶；每页 50 条，「加载更早内容」位于结果列表底部。
- 返回或再次点击当前入口回到主传输流并恢复原滚动位置；进入查找不自动弹键盘，隐藏输入胶囊；多选时隐藏查找工具并恢复常规顶部留白。
- 宽度 ≤340px 时隐藏在线数量徽标，避免顶栏新增图标后截断 LinkDrop 品牌名。

### 可靠性与性能
- 查找态隐藏输入区并主动 blur 焦点，避免软键盘残留或看不见的输入。
- 上传完成时若处于查找态，只通过统一筛选重新渲染，不再把不匹配的新消息硬插进结果列表。
- 定位到聊天只渲染一次；快速退出查找时滚动恢复带模式守卫；批量删除的重建合并到下一帧。
- 修复旧管理页分页按末尾切片导致只显示最旧记录的问题：改为最新优先取前 50 条。
- 收藏、删除、WS 增量、清空、返回键与多选均接入统一查找状态，移除 favMode / fileMode / panel-open 旧分支。

### 版本与产物
- 候选版本 `v1.4.0_20261222`；Android `versionCode=13`、`versionName=1.4.0`。
- Windows：`dist/LinkDrop_v1.4.0_20261222_Windows.exe`，19,788,625 字节，SHA-256 `0A419F4A5DB05046E361FED8A0502C572A6F7A556EB20A34775CD7E55181A215`。
- Android：`dist/LinkDrop_v1.4.0_20261222_Android.apk`，398,345 字节，SHA-256 `84A1CDC44D3336E032EB8ABBD8213E849FC2ADDDCD1FB4567B7999C06C6F2EB1`。
- v1.3.6 旧 EXE / APK 保留未覆盖；构建前快照在工作区 `.dsh-backups/linkdrop/20261222_033521_收藏搜索合并与顶栏入口/`。

### 验证
- Python `py_compile`、内嵌 JS `node --check`（Node 22.23.4）通过；`git diff --check` 无空白错误。
- Playwright + 本机 Chrome 真实页面回归通过：主界面无三段页签；收藏入口只显示收藏；收藏内搜索；关闭收藏开关扩到全量；类型组合；无匹配与重置；多选隐藏工具；返回键；65 条记录最新优先分页与滚动恢复；同入口再次点击返回。
- 360px 下 5 个顶栏图标不重叠、品牌不截断、无横向溢出；查找工具底部 161px、首条结果顶部约 219px，不遮挡结果；320px 下品牌不截断。
- `aapt2 dump badging` 确认包名 `com.filetransfer.app`、versionCode 13、versionName 1.4.0；`apksigner` 确认 v2 / v3 签名通过。
- PyInstaller 6.22.3 + Python 3.13.14 构建 EXE 成功；未在运行时替换旧 v1.3.5 进程。
- 未做 Android / iPhone 真机安装、软键盘与点击手感验收。

## 第十一轮改动（v1.5.1–v1.5.5，2026-12-23）

> 说明：v1.5.1–v1.5.5 在 WorkBuddy 中连续修改，2026-12-24 整理为基线提交 `e10d205`。

- 修复 v1.5.0 Windows 包漏打 `python-multipart` 导致双击打不开：spec 显式 `collect_all('python_multipart')`，CI 安装依赖并增加打包后包内模块自检。
- 手机扫码页 `QrScanActivity` 重做：微信式白色返回箭头、提示文字定位到取景框下方、状态栏/挖孔/导航栏沉浸适配、预测式返回跟手退出动画；`MainActivity` 扫码按钮文案改「扫一扫」并加转场动画（`android/res/anim/`）。
- 桌面端文字气泡放开左键拖选复制（`.is-desktop .text-bubble`）；长按菜单重排：文字加「转发」、图片加「转发」（桌面端另有复制文件/另存为）、文件加「转发」。
- 搜索页：头部加关闭 ×、有结果时常驻「清除筛选」、`exitSearchToCategory()` 一键回分类格子。
- 收藏：曾改为「右缘浮标 + 右滑抽屉 + 遮罩」（该方案在 v1.5.6 中已按真机反馈撤掉）。

## 第十二轮改动（v1.5.6，2026-12-24）

### 手机端界面崩坏 / 看图放大裁切 / 右滑收藏失效（同一根因）
- 根因：`#favPage` 关闭态 `transform: translateX(100%)` 向右溢出视口，而 `html` 没有 `overflow: hidden`，手机 WebView 把布局视口撑成 820×1774（真实 460×995）：页面可整体滚走（主界面只剩上截 + 灰底滚动条）、`window.innerWidth/innerHeight` 变大导致看图 `ivContentRect` 把图放大 1.78 倍裁切、右滑判断 `clientX >= innerWidth - 26` 永不成立。
- 修复：`html { overflow: hidden; overscroll-behavior: none; }`；看图尺寸改用 `ivViewport()`（`#ivStage` 实测矩形）；收藏按方案 A 恢复手机端**全屏页**（从右滑入），删除右缘浮标 `.fav-grip`、遮罩 `.fav-scrim` 与 `favSwipe` 边滑手势（与安卓系统侧滑返回冲突且顶栏已有星标入口）。

### 搜索日期与占位字
- `handleBack()`：日期筛选结果页按返回 → 回到日期面板并保留已选日期高亮（日历不消失，直接可改选另一天）；再按返回才清日期收起日历；最后才退出搜索。
- 有筛选胶囊时隐藏输入框的「搜索」placeholder，擦掉胶囊后恢复。

### 手机端文字局部选择复制
- 长按文字气泡 →「选择文字」：手机端把气泡内容换成同款样式 `readonly` textarea（`.text-select-area`，不弹键盘），交给 WebView 原生选区手柄拖动，支持只选其中一段；悬浮胶囊「复制选中」读取 `selectionStart/selectionEnd` 复制选区，退出后原气泡内容与宽度还原。桌面端保持原生选区。

### 电脑端粘贴图片
- 后端新增 Win32 剪贴板读图：优先 `PNG` 注册格式，其次 `CF_DIBV5` / `CF_DIB`，纯 Python 转 PNG（不引入 Pillow）；`DesktopApi.read_clipboard_image()` 写临时 PNG 并返回一次性 URL `/api/clipboard_image/{token}`。
- 前端：输入框 Ctrl+V 走确定性路径（先图片后文本）；`paste` 事件拿不到 `clipboardData.files` 时回退后端读图；右键「粘贴」无文本时也回退读图；无内容提示「剪贴板里没有可粘贴的内容」。

### 上传与构建修复
- `reserve_upload_path()`：先判断最终文件是否存在再分配 ` (1)` 后缀，修复同名再次上传覆盖旧文件 / 目标被占用时 `os.replace` 失败（v1.5.5 日志 16:19 的上传失败）；上传异常日志补异常类型与详情。
- `build_apk.sh`：`ROOT` 默认改为脚本所在目录，Python 清理块改用 `cygpath -w` 转换的 `ROOT_WIN`（修复旧路径写死导致清理失效/失败）。

### 版本与产物
- 候选版本 `v1.5.6`；Android `versionCode=29`、`versionName=1.5.6`。
- Windows：`dist/LinkDrop_v1.5.6_Windows.exe`，19,844,664 字节，SHA-256 `56F3507C8E3D16AF52AED6F2E19EAD7CFE39C8448FEA6E13A9E7AE9C08A056D6`。
- Android：`dist/LinkDrop_v1.5.6_Android.apk`，419,445 字节，SHA-256 `99129C29B94CE18303502B742C3838E6DC91F565A8E02C095B2234A72BF25EC4`。
- 桌面已替换为 `LinkDrop_v1.5.6_Windows.exe` 并启动（8000 端口）；`LinkDrop_v1.5.6_Android.apk` 已复制到桌面。

### 验证
- Python `py_compile`、内嵌 JS `node --check`（Node 22.23.4）通过。
- Playwright + 本机 Chrome 460×995 手机视口回归：`innerWidth/innerHeight/scrollWidth/scrollHeight` 均为 460×995、无横向溢出、无浮标/遮罩；看图第 6 张完整 contain（459.7×995）；收藏整页 460×995 从右滑入；搜索选 12月23日 → 胶囊出现且 placeholder 为空 → 返回日历保留 23 日高亮（`.is-selected`，状态「2026年12月23日」）→ 直接改选 22 日生效 → 再返回清日期收日历；文字选择态 readonly textarea 选区「partial」→ 复制选中 → 退出后气泡内容恢复。
- 剪贴板读图单测（Python 3.13.14）：`SetImage` 320×200 → 读回 PNG 颜色正确；1920×1080 DIB → PNG 0.85s；`PNG` 注册格式直读成功。
- 前端粘贴流程（pywebview API 桩）：输入框 Ctrl+V → 调 `read_clipboard_image` → fetch → 上传成图片消息（测试用临时数据目录，未污染桌面数据）。
- `aapt2 dump badging`：包名 `com.filetransfer.app`、versionCode 29、versionName 1.5.6；`apksigner` v2/v3 签名通过。
- PyInstaller 6.22.3 + Python 3.13.14 构建 EXE 成功；桌面 v1.5.6 实例启动后 `/api/info` 正常，页面含新特性标记（`text-select-area`、`ivViewport`、无 `fav-grip`）。
- 未做真机复测：需把桌面 `LinkDrop_v1.5.6_Android.apk` 装到荣耀 400 上验证手机端界面、右滑/收藏全屏、看图、搜索日期、文字局部选择复制、电脑端 Ctrl+V 贴图。

## 第十三轮改动（v1.5.7，2026-12-24）

### 发消息后自动滚到底 / 回底箭头放宽
- `sendText()` 发完立即滚底并置 `forceFollowNext`，WS 回显自己消息或刚点过发送时强制跟随（`renderMessage` 新增 `force` 参数），不再因软键盘压矮聊天区导致 `isNearBottom()` 变 false 而看不到新消息。
- 窗口/可视视口 resize 与 `ResizeObserver(chatBox)`：输入框聚焦或原本在底部时保持贴底；输入框 focus 后延迟补滚一次。
- 回底箭头触发阈值从「离底超过一整屏」改为「离底 > 80px」，新消息渲染与滚底后都刷新。

### 收藏界面
- 点击收藏条目直接打开：图片 → 全屏看图（以收藏图片列表左右切图，无缩略图时原地淡入/淡出，`openImageViewer` 支持 `presetList` 与空 `thumb`）；文件 → `openWithSystem` 直接打开；文字 → 直接复制。
- 删除收藏页顶栏数字胶囊（`favCount` / `.fav-count`）。

### 搜索界面
- 筛选胶囊改为只读标签（去掉小 ×，不可点）。
- 分类筛选栏移出 `#searchIntro` 成为 `.search-body` 直接子元素并 `position: sticky; top: -8px` 吸顶（悬浮搜索栏正下方），选中分类/日期后筛选栏与日历面板常驻、结果接在下方，可直接切换筛选；`renderSearchResults()` 不再隐藏筛选区。
- 删除「清除筛选」条（`.search-clear-bar`）和空态里的「清除筛选」按钮。
- 右侧 × 与返回键统一：有筛选/日历展开时先清空关键词+分类+日期并留在搜索页，已无任何条件时再关闭搜索页。

### 手机端文字自绘浮标选择
- 真机上 readonly textarea 原生手柄不可用，改为自绘选区：不替换气泡内容，按文本节点累计字符偏移；`window.getSelection()` Range 高亮（绿色 `::selection`）；首尾各一个 44px 可拖动浮标（`.tsel-layer` / `.tsel-handle` / `.tsel-knob`）。
- 浮标使用 Pointer Events + `caretRangeFromPoint` 把手指位置换算为字符偏移，实时更新选区/浮标/复制按钮；胶囊为「复制选中 / 全选 / 完成」；选择态下拦截系统右键菜单；点外部退出，滚动/缩放重算浮标位置。

### 文件卡片与顶栏图标
- 手机端文件卡片的「打开文件地址」按钮、桌面端文件卡片的「复制文件 / 打开所在文件夹」按钮全部移除，统一收进长按/右键菜单（桌面端：复制文件/打开所在文件夹/另存为；手机端：打开文件地址）；卡片点击仍是打开文件。
- 顶栏连接按钮区分图标：电脑端二维码图标（title 手机扫码连接），手机端扫一扫图标（title 扫一扫），由 `body.is-desktop` + CSS 切换。

### 聊天背景全设备同步
- 服务端新增 `GET/POST/DELETE /api/background`（文件 `BASE_DIR/chat_bg.jpg`，原子写盘），上传/清除后 WS 广播 `{type:"background", action, sender_id}`；`/api/info` 新增 `version`。
- 前端：IndexedDB 缓存先秒显，再 `syncBackgroundFromServer()` 以服务器为准；首次升级时若服务器无背景而本地有旧缓存 → 自动上传播种（`localStorage.ft_bg_synced` 标记），之后 404 视为被其他设备清空；WS 收到 background 事件（跳过自己）立即同步；WS 重连 / 回前台都重新对齐；手机选图压缩后 POST 上传、恢复默认则 DELETE。

### 扫码页仿微信
- `QrScanActivity` 重做：移除黑色顶栏（标题/返回箭头），相机预览全屏铺满并延伸到状态栏背后（沉浸状态栏白色图标）；隐藏 ZXing 自带取景框与红线；左上角半透明圆形 × 关闭，右上角半透明圆形手电筒开关（`setTorchOn/Off`，关闭白色闪电、开启黄色闪电，pause 时自动关灯）；底部保留提示胶囊并避让导航栏；保留预测式返回跟手退出动画。

### 页面版本自检
- 页面常量 `PAGE_VERSION='1.5.7'`，WS 连上 / 回到前台 / `visibilitychange` 时请求 `/api/info?page=...`，与服务器 `APP_VERSION` 不一致则 `location.reload()`（解决电脑端更新 EXE 后手机 WebView 仍跑旧页面的问题；版本不一致会写入启动日志）。

### 版本与产物
- 版本 `v1.5.7`；Android `versionCode=30`、`versionName=1.5.7`。
- Windows：`dist/LinkDrop_v1.5.7_Windows.exe`，19,849,188 字节，SHA-256 `79AB17F782C2AC77C3BA26F27B59D6F6AAE8DCE86F3710D09A0D2BAB41D2B47F`。
- Android：`dist/LinkDrop_v1.5.7_Android.apk`，423,541 字节，SHA-256 `08C4ABF90BA17045A087A653B7DBCB8333A76C73BBF5643E2D826DA116D1443D`。

### 验证
- `py_compile`、内嵌 JS `node --check` 通过；APK javac/d8 编译、v2/v3 签名通过，`aapt2` 确认 versionCode 30 / 1.5.7；PyInstaller 构建 EXE 成功。
- Playwright 460×995 手机视口回归：顶栏图标手机端只显示扫一扫、桌面端只显示二维码；输入框聚焦后视口压矮模拟软键盘，发送文本后 `distFromBottom=0` 且最后气泡在可视区；离底 150px 回底箭头显示、回底后隐藏；收藏页无数字标，点图片收藏直接开看图（收藏页保持打开，关闭看图回收藏页），点文字收藏直接复制（toast 已复制）；搜索选「文字」后筛选栏吸顶（top=56）、结果在下方、无清除筛选、胶囊无 × 且 placeholder 为空；再选日期 23 日后面板保持可见、结果接在下方、滚动结果时筛选栏吸在 top=56；右侧 × 第一次清空并留在搜索页、第二次关闭；手机文字选择态无 textarea、有首尾浮标，拖动尾浮标后选区变为局部 `Hello world partial `，「全选」恢复全文，退出后浮标层移除；Android 桥桩下长按文件菜单含「打开文件地址」且卡片下方无按钮；桌面端长按文件菜单含复制文件/打开所在文件夹/另存为；双客户端背景同步：POST 后手机端和桌面端均出现 `has-bg`，DELETE 后两端同时恢复默认。
- 未做真机复测：需安装桌面 `LinkDrop_v1.5.7_Android.apk` 后检查扫码页沉浸样式与手电筒、发消息滚底、收藏直开、搜索筛选栏、文字浮标拖选、手机换背景电脑同步、退出顶栏页面是否仍有遮罩残留。

## 第十四轮改动（v1.5.8，2026-12-24）

### 滚底逻辑与动画
- 移除「点输入框聚焦 / 视口 resize / ResizeObserver 就自动贴底」的逻辑：现在点输入框、弹软键盘都不会跳底。
- 发送文本后仅置 `forceFollowNext`，等 WS 回显新消息时平滑（`behavior: smooth`）滚到底部，带滚动动画；发文件仍平滑滚到底；离底 > 80px 才显示回底箭头。

### 搜索页与收藏页顶栏
- `.search-head` 提升 `z-index: 20` 盖在吸顶分类栏之上，阴影平滑过渡、消除分割线；分类栏 `padding-top: 12px` 留出与搜索框的间距，标签 `line-height: 1` + `inline-flex` 居中（选中「安装包」实测图标、文字与按钮中心偏差 0px）。
- 收藏页顶栏改为与搜索页完全一致的搜索框：左放大镜 + `搜索` 输入框 + 右 ×（无星标）；输入关键词实时筛选收藏（文件名/内容/设备名），× 先清空搜索词、无词时关闭收藏页；返回键同样先清词再关页。

### 顶栏图标残留灰圆（「遮罩」根因）
- 真机触屏点击后 `:hover` 粘在 `.ibtn` 等元素上，留下灰色圆形背景。把所有 `:hover` 规则收进 `@media (hover: hover) and (pointer: fine)`，触屏不再出现粘滞高亮。

### 手机端长按横栏与文字直接选区
- 新增 `#ctxBar` / `.ctx-bar`（浅色液态玻璃、图标在上文字在下的一排横栏）：手机端长按图片弹「转发/收藏/删除/多选」，长按文件弹「打开文件地址/转发/收藏/删除/多选」；手机端长按文字**不再弹菜单**，直接进入带蓝色水滴浮标的选区，同时上方出现「复制 / 全选 / 转发 / 收藏 / 删除」横栏（参考系统/微信样式）。
- 选区浮标改为系统蓝色 `#2F7CF6` 水滴造型（圆头 + 三角尖尾）、蓝色选区高亮；选区横栏优先浮在气泡上方，拖动浮标实时更新选区与「复制」按钮，点「复制」只复制选中片段，点外部退出。
- 桌面端右键仍用竖排菜单。

### 闪屏修复
- `.viewer:not(.open) #ivImg, .viewer:not(.open) .iv-side { visibility: hidden !important; }`：防止关闭态下子元素穿透父级 `visibility:hidden` 提前显形，消除开图闪烁。
- `finalizePending()` 改为**原地升级**临时消息对象与 DOM（复用已解码的 `<img>` / 卡片节点，只移除 pending 进度条、补 `data-drag` 与正式 ID），不再整颗替换消息节点并重播入场动画；本机图片 `loading` 用 `eager`。测试确认 `sameWrap/sameImg` 均为 true、无重新解码。

### 电脑端图片复制 / 打开文件地址 / 看图全屏
- 桌面右键菜单：图片增加「复制图片」（`DesktopApi.copy_image` 通过 WinForms `Clipboard.SetImage` 在 GUI 线程把位图写进系统剪贴板，可直接粘进微信/Word）与「打开文件地址」「复制文件」「另存为…」；文件菜单的「打开所在文件夹」统一改为「打开文件地址」。
- 桌面端 `DesktopApi.set_fullscreen(on)`：点开图片时 `webview.windows[0].toggle_fullscreen()` 把窗口切全屏，关闭看图恢复原窗口；`setViewerMode()` 统一调手机状态栏与电脑全屏，动画结束后按最新舞台尺寸重新对齐。

### 看图长按浮层
- `.iv-sheet` / `.iv-glass` / `.iv-sheet-cancel` 由深色改为浅色液态玻璃（与全局菜单同款：白色圆角卡片、深色文字、独立取消胶囊），保留「转发 / 保存到相册 / 取消」微信式分组布局。

### 版本与产物
- 版本 `v1.5.8`；Android `versionCode=31`、`versionName=1.5.8`。
- Windows：`dist/LinkDrop_v1.5.8_Windows.exe`，19,852,475 字节，SHA-256 `027614FAD97D11D1651BD779600C74300F99FE8C88800780183D6FA063CB3EBC`。
- Android：`dist/LinkDrop_v1.5.8_Android.apk`，423,541 字节，SHA-256 `C702C8A68C30F29A50A311E90E84FA3BC01C3FB8BC9DDD7F7D0DFE59F1EF0C43`。

### 验证
- `py_compile`、内嵌 JS `node --check` 通过；APK javac/d8 编译、v2/v3 签名通过，`aapt2` 确认 versionCode 31 / 1.5.8；PyInstaller EXE 构建成功。
- Playwright 460×995 手机视口回归：触屏 `(hover: hover)` 为 false、顶栏图标背景透明；搜索页无硬分割线、选中「安装包」胶囊文字与按钮中心偏差 0px；聚焦输入框不跳底（`focusJump=0`）、发文本后 `dist=0` 且最后气泡可见；收藏页顶栏放大镜+搜索框+×、关键词筛选 3→1 条、× 先清词再关页；长按文字直接出现蓝色水滴浮标与横栏（复制/全选/转发/取消收藏/删除），拖尾浮标选区变为局部 `Hello world long `，点复制 toast「已复制选中文字」并退出；长按图片出现横栏（转发/收藏/删除/多选）浮在气泡上方；看图关闭态 `#ivImg` 为 `hidden`、iv-sheet 为浅色；桌面右键图片菜单含「复制图片/复制文件/打开文件地址/另存为…」且 `copy_image` 被调用、文件菜单含「打开文件地址」；桌面开图 `set_fullscreen(true)`、关图 `set_fullscreen(false)`；发送图片原地升级 `sameWrap/sameImg=true`、无 pending 残留。
- Python 3.13 + pythonnet `Clipboard.SetImage` 单测通过（写入 JPEG 后由 `read_clipboard_image_png` 读回 PNG 2233854 字节）。
- 未做真机复测：需安装桌面 `LinkDrop_v1.5.8_Android.apk` 验证长按横栏、文字直接蓝浮标、收藏搜索框、顶栏灰圆消失、发消息动画、图片闪屏、电脑复制图片与看图全屏。

## 第十五轮改动（v1.5.9，2026-12-24）

### 电脑端看图回到小窗口
- 不再切换系统全屏：`setViewerMode()` 只保留手机端状态栏控制，桌面端 `.viewer` 仍铺满整个应用小窗口（460×740）。
- 桌面端新增右上角圆形关闭 ×（`#ivCloseBtn` / `.iv-close`，仅 `body.is-desktop` 显示，`@media` 写法因桌面窗口宽度 460 不适用）；手机端维持返回 / 下拉 / 轻点退出。
- 移除开图动画 `finally` 里的二次重排（之前全屏切窗口导致动画中途尺寸变化 + 收尾重排，造成进入预览割裂）。

### 手机端文字浮标拖选稳定化
- `enterMobile()` 进入选择态时预计算每个字符的屏幕矩形（`tselCharRects`），拖动浮标时按「最近字符 + 行权重 2.5」换算偏移，不再依赖 `caretRangeFromPoint`（浮标圆形位于文字上方/下方时会被判到气泡外而回弹到全文）。
- 浮标同时绑定 Pointer Events 与 Touch Events（`touchstart/touchmove` + `preventDefault` + `setPointerCapture` 双保险），部分 WebView 丢 pointer capture 也能继续拖。
- 选择横栏上移 56px 给上方水滴浮标让位，不再互相遮挡；实测连续 4 次拖动（尾浮标 65%→45%→30%、首浮标 15%）选区依次为 `Hello world stable selection ` → `Hello world stable s` → `Hello world ` → ` world `，不再失败回全文。

### 搜索栏胶囊居中
- `.search-chip` 改为 `display: inline-flex; align-items: center; line-height: 1;`（之前改成 `<span>` 后 height/padding 对内联元素不生效导致垂直不居中）；实测搜索栏中心与胶囊中心偏差 0px。

### 看图页码胶囊不闪烁
- `ivShowPager` 增加代数 `ivPagerGen`：连续快速切图只更新文字并续期隐藏计时，已显示时不再重复重播淡入动画；淡出回调校验代数，避免旧定时器把新页码提前隐藏。
- `closeImageViewer` 的 `finally` 里补 `ivHidePager()` 收尾保险，页码胶囊绝不再残留在主界面顶栏。

### 发送图片不闪烁
- `uploadFiles` 对图片先 `measureImageDims(localUrl)` 解出宽高再渲染，`tempMsg._nw/_nh` 带入 `createMessageNode`，本机图片按最终展示尺寸（≤210×250）提前 `width/height` 占位，渲染到完成高度不变（测试 107px → 107px）。
- 图片上传进度条改为绝对定位叠在图片底部（`.img-bubble .pending-bar`），不占额外高度，移除时不引起列表跳动；临时消息不播放入场动画（`renderMessage` 对 `_pending` 跳过 `.anim`），未完成图片不触发 `img.onload` 的二次滚底。

### 版本与产物
- 版本 `v1.5.9`；Android `versionCode=32`、`versionName=1.5.9`。
- Windows：`dist/LinkDrop_v1.5.9_Windows.exe`，19,853,670 字节，SHA-256 `2068BD46CEBF0ED35FCC90C2C6E663C2EDADB9C77258714690D3EE981B2B1643`。
- Android：`dist/LinkDrop_v1.5.9_Android.apk`，423,541 字节，SHA-256 `37D0FCDC09A9B0F36DBFDAE08B2F13D9CFB66F6281A7E6AA3B3D400CA0D57783`。

### 验证
- `py_compile`、内嵌 JS `node --check` 通过；APK javac/d8 编译、v2/v3 签名通过，`aapt2` 确认 versionCode 32 / 1.5.9；PyInstaller EXE 构建成功。
- Playwright 回归：搜索栏胶囊中心与搜索栏中心偏差 0px；文字选择态连续 4 次拖动浮标均稳定得到对应局部选区、横栏底边 964 < 首浮标顶边 984 不重叠；快速连续 `ivStep` 5 次页码从 `2 / 28` 递增到 `6 / 28`、期间 opacity 恒为 1 且无重复动画，关闭看图后页码 `visibility:hidden`；桌面开图不调用 `set_fullscreen`、右上角 × 显示且点击可关闭；发送图片 `sameWrap/sameImg=true`、无 `.anim`、进度条在图片气泡内、高度 107px→107px 稳定、完成后无 pending 残留。
- 未做真机复测：需安装桌面 `LinkDrop_v1.5.9_Android.apk` 验证浮标拖选稳定性、图片发送闪屏、搜索胶囊居中和页码不闪烁；电脑端替换 `LinkDrop_v1.5.9_Windows.exe` 后验证小窗口看图与 × 关闭、开图动画。

## 第十六轮改动（v1.6.0，2026-12-24）

### 手机端进入不闪烁
- 关闭整页入场动画（`.app` 的 `appEnter` 缩放缓入、`.chat.content-in` 的淡入上浮），打开/切回 App 时页面直接完整显示，不再"闪一下"。
- 聊天背景同步加版本号：`GET /api/background` 返回 `X-BG-Version`（文件 mtime_ns），`POST/DELETE` 返回并广播 `v`；前端把版本记在 `localStorage.ft_bg_ver`，版本一致时 `syncBackgroundFromServer()` 直接跳过，不再重复拉取/重建 blob 导致切回前台背景闪动。首次启动应用本地缓存时用 `instant` 模式禁用 `.chat-bg` 的 0.32s 淡入。

### 收藏列表长按逻辑
- 收藏行 `data-msg-id` + `favListEl` 委托 `contextmenu`：手机端长按弹横向菜单，桌面端右键弹竖排菜单。
- 手机端横栏：非文字「转发 / 定位原文位置 / 取消收藏 / 删除 / 多选」，文字「复制 / 转发 / 定位原文位置 / 取消收藏 / 删除」；桌面右键菜单含「复制文字（文字消息）/ 转发 / 定位原文位置 / 取消收藏 / 删除 / 多选」。
- 「定位原文位置」关闭收藏页并定位到主聊天原消息（`locate-flash`）；「取消收藏」调 `toggleStar` 后收藏页即时移除该行；`removeMessage` 在收藏页打开时同步刷新收藏列表。新增 `MENU_ICONS.locate` 定位图标。

### 电脑端看图：铺满小窗口 + 点一下退出 + 退出动画
- 去掉右上角 × 按钮（HTML/CSS 均移除），保留点一下窗口任意处退出。
- 电脑端 `ivContentRect()` 改用 **cover** 计算：图片等比放大到铺满整个应用小窗口（居中裁剪，舞台 `overflow:hidden` 裁掉超出部分，没有左右黑边）；手机端仍为 contain 完整显示。
- 退出动画精调：`IV_CLOSE_EASE = cubic-bezier(0.32, 0.72, 0, 1)`；图片全程保持不透明、只做等比缩放 + 平移（`scale` 单值，宽高比恒定），并同步把圆角从 0 过渡到 10px 对齐气泡缩略图；去掉原先提前 80% 显示缩略图和末尾 60ms 淡出的叠影交接，改为动画结束同一帧显示缩略图并收起预览层。
- 修复收藏夹等无缩略图入口打开图片时宽高未知先按 1x1 显示成正方形再跳变的问题：打开前若 `_nw/_nh` 未知先预加载出真实宽高，`ivLayout` 宽高未知时保持隐藏直到 `onload`。

### 版本与产物
- 版本 `v1.6.0`；Android `versionCode=33`、`versionName=1.6.0`。
- Windows：`dist/LinkDrop_v1.6.0_Windows.exe`，19,854,537 字节，SHA-256 `E1BF57010A5C4AD582CA3289625280835299554E373BE0ED2CA32F7281A475D9`。
- Android：`dist/LinkDrop_v1.6.0_Android.apk`，423,541 字节，SHA-256 `3368DE19BA610A1F145BDC97121E56B329BF8ADE2DDDDE0BFF2F8859BE673DDF`。

### 验证
- `py_compile`、内嵌 JS `node --check` 通过；APK javac/d8 编译、v2/v3 签名通过，`aapt2` 确认 versionCode 33 / 1.6.0；PyInstaller EXE 构建成功。
- Playwright 回归：手机端 `.app` / `.chat` 动画均为 `none`；背景版本号写入 `ft_bg_ver`，重复同步后 `chatBg._url` 不变；手机看图仍为 contain（460×995 不超出）；收藏长按横栏图片「转发/定位原文位置/取消收藏/删除/多选」、文字「复制/转发/定位原文位置/取消收藏/删除」，点定位关闭收藏并给原消息加 `locate-flash`，点取消收藏后列表 3→2 条且 `starred=false`；桌面右键收藏行菜单同样含定位原文位置/取消收藏；桌面看图图片按 cover 铺满 460×740 窗口（460×996、比例 0.462 与自然比例一致）、无 × 按钮、点一下关闭，退出关键帧 `borderRadius 0→10px`、期间宽高比采样恒为 0.462。
- 未做真机复测：需安装 `LinkDrop_v1.6.0_Android.apk` 验证进入不闪、收藏长按横栏；替换桌面 `LinkDrop_v1.6.0_Windows.exe` 后验证小窗口铺满看图、点一下退出与退出动画。

## 第十七轮改动（v1.6.1，2026-12-24）

### 看图：统一 contain 贴合 + 微信式共享元素过渡
- **电脑端改回 contain**：`ivContentRect()` 电脑/手机统一 `Math.min` 等比完整贴合窗口/屏幕（电脑黑底铺满小窗口、多余方向留黑），不再 cover 裁剪；图片元素框始终 = 原图比例，不存在可见轮廓在飞行中「变形」。电脑彻底移除 × 按钮，保留点一下窗口退出 / Esc 退出。
- **新过渡引擎 `ivFly()`**（rAF 手写，替代 WAAPI 多段动画叠加）：
  - 只插值「中心 x / 中心 y / 宽度」，元素固定 contain 基准框 + 写 `translate3d + 单值 scale`，任何时刻宽高比 = 原图比例；
  - JS 解析 `cubic-bezier(0.2, 0, 0, 1)`（`ivMakeEase`/`ivCurve`）做微信式 ease-out，图片与黑底共用同一进度函数（黑底 180/200ms 更快到位）；
  - 目标矩形**每帧实时读取**（退出时缩略图若因布局微动移位，飞行图跟着走并精确落点）；到达终点后多停一帧再交接；
  - 过渡期间 `scrollToBottom()` 直接忽略（锁住聊天滚动）；退出时若缩略图不在可视区/无缩略图（收藏夹），原地等比缩小淡出，**不再 `scrollIntoView` 把聊天列表滚走**。
- **开图流程**：先拿真实宽高（无缩略图预加载）+ `ivLayout` 加载主图 + 轮询 `img.complete && naturalWidth>0` 并 `await img.decode()`（上限约 800ms）；就绪前缩略图继续显示、预览层不出现；就绪后同一帧显示预览层并隐藏缩略图（起始帧精确在缩略图矩形），250ms 放大到 contain 框，黑底 180ms 淡入；**页码胶囊与电脑左右箭头等放大动画结束后才浮现**（手机端开场不再出现圆钮压图）。
- **退出流程**：第一帧隐藏页码/箭头；起点取当前实际显示矩形（含下拉/侧滑位移），终点每帧读实时缩略图；240ms 飞回 + 黑底 200ms 淡出；`finally` 同帧恢复缩略图并收起预览层；收尾仍清理相邻图纹理与页码。
- 电脑端左右箭头改为纯深色半透明圆底 `rgba(28,28,30,0.72)`、去掉 backdrop-filter（不再透出底下图片的蓝/绿色）。

### 版本与产物
- 版本 `v1.6.1`；Android `versionCode=34`、`versionName=1.6.1`。
- Windows：`dist/LinkDrop_v1.6.1_Windows.exe`，19,855,713 字节，SHA-256 `D2992EC65C7765F19E720BC267F1D2B69B720D247C8223D297F6C27BB439FC6A`。
- Android：`dist/LinkDrop_v1.6.1_Android.apk`，423,541 字节，SHA-256 `8B472A39D8DB59579B6E7BBACC4C80B719CEE178DC73A8CC808273039B18232F`。

### 验证
- `py_compile`、内嵌 JS `node --check` 通过；APK javac/d8 编译、v2/v3 签名通过，`aapt2` 确认 versionCode 34 / 1.6.1；PyInstaller EXE 构建成功。
- Playwright 逐帧采样回归：
  - 电脑端（460×740）：开图最终 contain 框 341.9×740；首帧矩形与缩略图中心/宽度一致；26 帧宽高比恒为 0.462（= 原图比例）；黑底 opacity 单调 0→1；页码与箭头在放大期间保持隐藏、结束后才显示；关图 30 帧宽高比恒定，最后一帧中心 (388.3, 378.2)、宽 115.5 与缩略图矩形完全一致，关后 viewer 关闭、缩略图可见、页码隐藏。
  - 关闭途中人为滚动聊天 30px：最后一帧落在移动后的缩略图 (388.3, 408.2)，与实时缩略图完全重合（不再飞旧坐标）。
  - 手机端（460×995）：开图首帧即缩略图矩形、全程比例 0.462、页码动画后才显示；关图同样精确落回缩略图；收藏夹无缩略图打开全程比例恒 0.462（不再出现 1x1 正方形帧）。
- 未做真机复测：手机装 `LinkDrop_v1.6.1_Android.apk` 看开/关预览是否微信式顺滑、电脑换 `LinkDrop_v1.6.1_Windows.exe` 看小窗口贴合与进出动画。

## 第十八轮改动（v1.6.2，2026-12-24）

### 真机录屏（SVID_20261224_211011_1.mp4，45.4fps，逐帧抽帧分析）定位到的问题
- 进入 App（6.4s→7.4s）：先贴底显示，随后 28 张懒加载图片高度从 0 陆续撑开，`scrollToBottom` 只滚一次且 `img.onload` 只在 `isNearBottom()` 时滚，滚动位置一路漂到聊天中间，回底箭头出现。
- 打开预览（f381→f392）：缩略图是 1264×2736 长截图（比例 0.462），录屏里点开后第一帧飞行图已经到约 65% 屏宽——`ivFly` 在首帧绘制前就 `performance.now()` 计时，真机首帧隐藏顶栏/大图纹理上传卡顿几十毫秒后，首个 rAF 已到 20%+ 进度，视觉上一闪就到半路；随后 (0.2,0,0,1) 曲线 50% 时间已走 88%，尾巴 12% 磨 120ms。
- 退出预览（f612→f627，约 330ms）：同一曲线导致前段急缩、后段长时间悬在聊天页上方缓慢挪动；黑底 200ms 先淡完，聊天页很早就全亮而飞行图还很大，显得"浮"在聊天上；落点本身精确（f627 与缩略图逐像素匹配，f628 的变化只是输入栏/回底按钮重新盖回缩略图下沿）。

### 进入 / 重载默认贴底（不再停在中间）
- 后端 `image_dimensions()`（纯标准库读 PNG/JPEG/GIF/WebP/BMP 文件头，JPEG 含 EXIF 方向 5-8 宽高互换）+ `enrich_image_dims()`（按 path+size+mtime 缓存）：`GET /api/history`（含 `after_seq`）所有图片消息带 `nw/nh`；`POST /api/upload` 新图片落盘后立即写入 `nw/nh`。桌面现有 28 张图实测 28/28 识别成功（1264×2736、2560×1600 等），与 Pillow 结果逐一比对 0 误差。
- 前端 `applyMsgDims()` 把 `nw/nh` 同步为 `_nw/_nh`（历史、WebSocket 推送、增量补拉、渲染入口统一调用）；`createMessageNode` 图片气泡对所有已知宽高的图片（不只是本机发送）首屏就按 `max 210×250` 算出最终宽高写入 `img.width/height` 与内联样式，懒加载/解码前后高度完全一致，聊天列表总高度从第一帧起就等于最终值。
- 新增启动贴底保护：`startBottomPin(1800)`（`loadHistory` 非 silent 进入时；silent 且原本在底部时 900ms），rAF 每帧 `pinBottomNow()` 无动画精确贴底（临时压 `scroll-behavior:auto`，避免 `.chat` 的 smooth 让 `scrollTop` 赋值变慢速动画）；`updateJumpBottom()` 贴底期间不显示回底箭头；`touchstart/mousedown/wheel` 立即结束贴底把控制权交还用户；`scrollToBottom()` 在贴底期间直接 instant 贴底；`img.onload` 在贴底期间贴底、之后保持原有 `isNearBottom()` 逻辑。
- 脚本开头 `history.scrollRestoration = 'manual'`，页面因版本自检 `location.reload()` 重载时也不恢复旧滚动位置。
- 兜底：即使服务端拿不到宽高（老图/损坏图），启动贴底仍能在图片陆续撑开时每帧把视图钉回底部。

### 看图开 / 关过渡重调（微信式手感）
- `ivFly()` 时钟改为"起始帧真正画出来后才计时"：先同步写入起点状态，下一次 rAF（绘制前）只记录 `t0` 并重写起点，再下一帧才开始推进。首帧即便解码/纹理上传/顶栏隐藏卡顿几十毫秒，第一帧画面也精确在缩略图原位，不再从半路跳出来。
- 两套缓动（`ivMakeEase` 采样：x=时间比例→y=进度比例）：
  - 打开 `ivOpenCurve = cubic-bezier(0.25,0.46,0.45,0.94)`（类 easeOutQuad）：0.1→0.19、0.2→0.37、0.5→0.77、0.7→0.91、0.9→0.98，`IV_OPEN_MS=280`、黑底 `IV_OPEN_BG_MS=200` 同曲线。
  - 关闭 `ivCloseCurve = cubic-bezier(0.4,0.05,0.3,1)`：0.1→0.04、0.2→0.14、0.3→0.32、0.4→0.55、0.5→0.73、0.7→0.92、0.9→0.99，`IV_EXIT_MS=260`、黑底 `IV_EXIT_BG_MS=240` 同曲线同步淡出——聊天页随飞行图缩回逐步露出，不再提前全亮、飞行图悬空挪尾。
- 其余保持：统一 contain、无 × 按钮、每帧实时读缩略图矩形、过渡期间锁滚动、无缩略图原地缩退、终点帧停一帧后同帧交接、页码/箭头动画结束才浮现。

### 版本与产物
- 版本 `v1.6.2`；Android `versionCode=35`、`versionName=1.6.2`。
- Windows：`dist/LinkDrop_v1.6.2_Windows.exe`，19,861,114 字节，SHA-256 `15C89185134F11C811B98FD0C1954E5B0FBA3A73713CCE013FE0E6A99F5FA631`。
- Android：`dist/LinkDrop_v1.6.2_Android.apk`，423,541 字节，SHA-256 `A7FC17783192C1303983276B0167B53B9F75A519B3245B48F6AE2BA63AEF408F`。

### 验证
- `py_compile`、内嵌 JS `node --check` 通过；APK javac/d8 编译、v2/v3 签名通过，`aapt2` 确认 versionCode 35 / 1.6.2；PyInstaller EXE 构建成功。
- 后端：`/api/history?after_seq` 所有图片带 nw/nh（测试服 28/28）；上传 320×200 测试 PNG 返回消息、历史接口、增量接口均带 `nw=320, nh=200`。
- Playwright 手机端（430-460 宽，dpr 2.75）用桌面真实 66 条 / 28 图历史 + 复制文件：`entry_normal` 从第一帧有消息到 3.2 秒后，`scrollHeight - scrollTop - clientHeight` 恒为 0、scrollHeight 恒 32919 不变、回底箭头从未出现；剥离 nw/nh 并对 `/files/**` 每请求延迟 30ms 的兜底场景，高度从 26164 陆续长到 30045 期间贴底保护每帧拉回、最终 gap=0、回底箭头始终未出现。
- 打开动画（4× CPU 节流 + 图片延迟，1264×2736 截图）：首帧即缩略图矩形（cx 358.5、w 115、比例 0.462），9ms 时进度仍 0，随后 39ms 0.06 → 83ms 0.48 → 157ms 0.80 → 225ms 0.95 → 291ms 1.0，全程比例 0.462 不变、无半路跳变；页码动画期间隐藏、黑底单调淡入。
- 退出动画：33 帧，w 430→115 平滑回缩，t=66ms w=357 bg=0.73、t=99ms w=269 bg=0.42、t=133ms w=196 bg=0.20；末帧 w=115/cx=358.5 与缩略图完全一致，预览层收起、缩略图恢复可见、页码隐藏、比例恒定。桌面 460×740 回归同样首帧匹配缩略图、末帧精确落回、无 × 按钮、contain 完整显示。
- 未做真机复测：安装 `LinkDrop_v1.6.2_Android.apk` 后彻底重开 LinkDrop，验证重新进入聊天默认就在最底部且不跳动、打开/退出预览是否顺滑；电脑端直接使用已运行的 `LinkDrop_v1.6.2_Windows.exe`。

## 第十九轮改动（v1.6.3，2026-12-24，网页版 Gemini 主导重做看图动画）

### 委派方式
- 用户反馈「动画还是不太行，交给 gemini 试试」；通过 `bridge_cli.py ask` 将 `app.py` 的 11 段**连续原文切片CSS/HTML/JS（58.8KB）** + 真机录屏 4 张关键帧（开图飞行、黑底透出顶栏、退出悬空、落地输入栏压盖）发给网页版 Gemini（新对话 `https://gemini.google.com/app/9faf31978950d1df`，耗时 356s，模型输出 8 段替换补丁）。
- Gemini 网页输出剥掉了行首缩进、把 NEW 结束标记误写成 `OLD_END`、手势片段混入 ``` 围栏、两处 `${...}px` 丢了模板反引号；本地用 `repair_patch.py` 按去空白行精确对齐 `app.py` 恢复 OLD 原文（8/8 逐字唯一命中）、恢复基础缩进、剔除围栏并改成字符串拼接，再通过 `parse_and_apply.py` 校验 `count(old)==1`、区间不重叠、无 `"""`、py_compile、内嵌 JS `node --check`、必需全局函数与版本串保留，全部通过后落盘。

### Gemini 诊断（在既有真实反馈之外新增的关键根因）
- 开图静默等待：`openImageViewer` 对已解码的缩略图仍走 25ms 轮询 + `img.decode()`，且在开图前同步加载 `#ivPrev/#ivNext` 抢占解码与纹理上传带宽。
- 退出 220ms 死等：`setupViewerGestures` 的 `end()` 为区分双击硬编码 `setTimeout(closeImageViewer, 220)`，手指抬起后画面先静止 220ms，叠加慢起曲线，主观是"先卡住再飘走"。
- 黑底与底层 UI 冲突：开图黑底升得慢，`.header`/`.input-area` 透过半透明黑底形成双层 UI；退图黑底比主图更早淡完导致图片悬在明亮聊天页上。
- 末帧换层跳变：飞行图直角、z-index 320，落回缩略图（10px 圆角、被 z-index 20 输入栏 / 19 回底按钮压住）瞬间 Z-order 与圆角突变。

### 新方案（Gemini 设计，本地验收）
- **临界阻尼弹簧曲线 `ivMakeSpring(omega, v0)`**：归一化无超调 `f(t)=(1-(1+(ω-v0)t)e^(-ωt))/(1-(1+ω-v0)e^(-ω))`；开图 `IV_OPEN_MS=300, ω=4.8, v0=1.6`（10%→0.190、50%→0.791、90%→0.982）；退图 `IV_EXIT_MS=270, ω=4.5, v0=2.0`（10%→0.211、50%→0.794、80%→0.955），下拉/侧滑中途退出按 `bgFrom/ratio` 自适应 210~270ms。
- **黑底解耦**：开图 `IV_OPEN_BG_MS=180` 走 `1-(1-p)^2.6`（90ms 已达 83.5% 黑，快速压暗底层 UI）；退图与回缩同长 270ms 走 Cosine S `0.5-0.5cos(πp)`（20% 时仍保留 0.90 黑度防悬空、50% 0.50、85% 0.05 落地归零）。
- **零延迟开图**：`thumbReady`（缩略图已解码）时同步跳过 decode 轮询与相邻图加载，同帧把飞行图摆在缩略图原位并起播，相邻图延后到开图 `finally` 再预加载；无缩略图入口仍先探尺寸 + 短解码，绝不出现 1×1 方形帧。
- **单击零延迟 + 双击无缝中止**：`setupViewerGestures` 去掉 220ms 延时，轻点立刻 `closeImageViewer({abortable:true})`；190ms 窗口内原位第二击调用 `ivCloseAbortFn()` → `ivFlyAbort()` 中止飞行，从当前 `getBoundingClientRect()` 与 `ivBg` 不透明度无缝切入 2x 放大/还原（以点击点为中心）。实测单击响应 **17ms**（原来 220ms）。
- **悬浮 UI 隐退与圆角交接**：新增 `body.viewer-chrome-hidden` / `viewer-chrome-restoring`（`setViewerChromeHidden()`），开图同帧 100ms 淡出 `.header`/`.top-fade`/`.input-area`/`.jump-bottom.show`，退出落地同帧恢复缩略图后 105ms 柔和浮现；`ivFly` 按 `vr / scale` 插值飞行圆角，入图 10px→0、退图 0→10px，消除直角↔圆角突变；`#ivPrev/#ivNext` 在动画期间隐藏以让出 GPU 带宽。
- 手势细节：下拉 `ivFlush` 背景透明度下限改为 `max(0.15, 1-dy/460)`，回弹分支显式 `bg.style.opacity='1'`，`onNativeBackCancelled` 显式恢复 `bg.style.opacity='1'` + `ivCancelAllAnims()`，避免下拉/侧滑取消后黑底淡灰残留。

### 版本与产物
- 版本 `v1.6.3`；Android `versionCode=36`、`versionName=1.6.3`。
- Windows：`dist/LinkDrop_v1.6.3_Windows.exe`，19,864,088 字节，SHA-256 `60509A671734BFEB867B71FFD11404BC431751096432FBD7A2E8E019D83328AB`。
- Android：`dist/LinkDrop_v1.6.3_Android.apk`，423,541 字节，SHA-256 `65F2E7D7B805F31171656D458DA8A6E7FABD84F209C2626203780D231C550C22`。

### 验证
- 8 段 OLD 全部逐字唯一匹配、无重叠、无 `"""`；`py_compile` 与内嵌 JS `node --check` 通过；APK javac/d8 编译、v2/v3 签名通过，`aapt2` 确认 versionCode 36 / 1.6.3；PyInstaller EXE 构建成功。
- Playwright 逐帧回归（手机 430×932 + 桌面 460×740，真实 66 条 / 28 图历史）：
  - 进入贴底：底部间距全程 0、回底箭头未出现、scrollHeight 恒定。
  - 手机单击开图：首帧宽 210/中心与缩略图重合（`firstMatchesThumb=true`），全程比例 1.6 恒定，动画期间页码隐藏，黑底 0→1 单调；桌面首帧同样重合、结束 contain 460×287.5。
  - 手机单击退出：**首帧响应 17ms**（旧 220ms），35 帧弹簧回缩至 w=210/cx=311 与缩略图重合（`lastMatchThumb=true`），全程比例恒定，动画期间黑底 1→0 单调，关闭后缩略图可见、页码隐藏、预览层收起；桌面同样末帧精确落回。
  - 双击放大：90ms 内第二击成功中止关闭并切到 `ivScale=2`、预览保持打开、黑底恢复 1。
  - 收藏夹无缩略图打开：46 帧比例恒 0.462 无方形帧；缩略图离屏退出：`scrollTop` 0→0 不变、预览正常关闭；`pageerror` 均为空、无 × 按钮。
- 未做真机复测：安装 `LinkDrop_v1.6.3_Android.apk` 后彻底重开 LinkDrop，验证开图零延迟、单击退出零延迟、双击放大与微信式手感；电脑端使用已运行的 `LinkDrop_v1.6.3_Windows.exe`。

## 第二十轮改动（v1.6.4，2026-12-24，Gemini 第二轮微调）

### 需求与委派
- 用户认可 v1.6.3 看图动画（「还可以，比之前好多了」），提出 4 点微调：① 动画再快一点点；② 搜索结果里图片显示真实缩略图而非纯文件名/图标；③ 进入应用不再一次性硬丢出来，模仿微信「从上到下界面出现」；④ 收藏里的图片逻辑与动画与主界面一致。
- 继续同一 Gemini 对话（chatUrl `https://gemini.google.com/app/9faf31978950d1df`，耗时 247s），发送 `app.py` 16 段连续原文切片（33KB，覆盖 CSS/HTML/搜索/收藏/入场/看图常量）；与上一轮一样，网页输出剥掉了缩进、模板字符串反引号、CSS 注释 `/*` 与空态 SVG 字符串，本地用通用 `repair_patch.py`（comment/backtick 归一化对齐 + 9 处字符串补回）修复 10 段补丁，逐条 `count(old)==1`、无重叠、`py_compile` 与内嵌 JS `node --check` 全通过后落盘。

### 改动内容
1. **看图再提速 ~17%~18.5%**：`IV_OPEN_MS 300→250`、`IV_OPEN_BG_MS 180→150`、`IV_EXIT_MS/IV_EXIT_BG_MS 270→220`，悬浮栏隐退/恢复 100/105ms→80/85ms，并把 `.search-head` 也纳入 `body.viewer-chrome-hidden/restoring`（从搜索/收藏页打开看图时顶栏同样隐退）。临界阻尼弹簧曲线 `(4.8,1.6)` / `(4.5,2.0)` 保持不变，等比缩短时长后全程速率提升约 20%，首尾零误差、单击零延迟、双击 190ms 中止接管不变。
2. **搜索/收藏显示真实等比缩略图**：`buildResultRow(m, kw)` 对图片消息在 38×38 `.search-result-ico` 中按 `k=min(1,38/nw,38/nh)` 计算 `dw×dh` 渲染 `<img class="search-result-thumb">`（8px 圆角、`loading="lazy"`、服务端 `nw/nh` 首屏占位、`onload` 修正、`onerror` 回退文件图标、写入 `data-msg-id`）；矩形宽高比恒等于原图比例，起飞共享元素零变形。搜索图片行点击直接携带行缩略图打开看图（`presetList` 为当前筛选出的图片），非图片行仍定位原文。
3. **首次冷启动微信式自上而下入场**：新增一次性 `body.app-pre-intro`（隐藏顶栏/柔光/聊天区/输入栏）→ `body.app-entering`（`.header` 0ms 下移 12px 淡入 220ms、`.top-fade` 200ms、`.chat` 延迟 40ms 上浮 8px 淡入 240ms、`.input-area` 延迟 65ms 上浮 10px 淡入 235ms，总 300ms，320ms 后移除 class），无整页 scale、无背景淡入。`appIntroPlayed` 布尔锁 + `playAppIntro()` 保证整个会话只播一次；`onResume` / `loadHistory(true)` / `renderCurrentView` / 背景同步 / 增量补拉绝不重播。**本地时序小修**：将 Gemini 的 180ms 兜底改为「等 `allMessages.length > 0`（首屏消息真正渲染）再播，40ms 轮询 + 1500ms 硬兜底」，解决慢加载时入场在空列表上提前播完、消息出现时看不到动画的问题。
4. **收藏图片逻辑与动画对齐主界面**：`openFavItem(m, thumbEl)` 传入收藏行真实缩略图给 `openImageViewer`，收藏图片点击与主界面同款弹簧共享元素飞行（不再是居中缩放）；扩展 `ivThumbOf(msg)` 与 `ivCollect(scope,msg)` 支持 `.search-result-row[data-msg-id] .search-result-ico img`，收藏夹内左右切图后关闭也能落回对应行缩略图；`#favPage` 移动端从右滑入改为与搜索页一致的纵向淡入过渡。收藏搜索、空态、长按横栏/右键菜单（定位原文位置/取消收藏/删除/多选）、返回键逻辑全部保留。

### 版本与产物
- 版本 `v1.6.4`；Android `versionCode=37`、`versionName=1.6.4`。
- Windows：`dist/LinkDrop_v1.6.4_Windows.exe`，19,863,185 字节，SHA-256 `09C6DE3D517AD7291D642C84B0B213F8ED373976CEAD68D09F23C2E1B260D612`。
- Android：`dist/LinkDrop_v1.6.4_Android.apk`，423,541 字节，SHA-256 `22583DDF9E0FA14BDDECD5D56462A880E5F907630D30B580446696F6F190A951`。

### 验证
- 10 段 OLD 全部逐字唯一匹配、无重叠、无 `"""`；`py_compile`、内嵌 JS `node --check`、APK v2/v3 签名（`aapt2` 确认 versionCode 37 / 1.6.4）、PyInstaller EXE 构建全部通过。
- Playwright 逐帧回归（手机 430×932 + 桌面 460×740，真实 66 条 / 28 图历史）：
  - 入场：首屏消息渲染的同一帧（t=210ms）`app-entering` 生效，顶栏 opacity 0 / translateY -12px、聊天 opacity 0 / +8px、输入栏 opacity 0 / +10px，12 帧（约 320ms）内依次淡入归位到 1 / 0px，无残留；`onResume` / `loadHistory(true)` / `renderCurrentView` / `syncBackgroundFromServer` 后不重播；底部间距全程 0。
  - 搜索：`Screenshot` 关键词命中 26 行全部显示真实等比 `<img>`（18×38，比例 0.474 ≈ 原图 0.462），非图片行仍为 SVG 图标。
  - 收藏：图片行真实缩略图，点击后首帧 `#ivImg` 与行缩略图中心/宽度差 < 8px（cx 45 / w 18 / 比例 0.462 恒定），页码动画期间隐藏；关闭末帧与行缩略图差 < 3px，缩略图恢复可见、页码隐藏；桌面端同样通过。
  - 看图速度：开图 256ms、关闭 242ms、单击退出首帧响应 16ms；无 × 按钮、无 `pageerror`。
- 未做真机复测：安装 `LinkDrop_v1.6.4_Android.apk` 后彻底重开 LinkDrop，验证进入自上而下入场、搜索/收藏真实缩略图与收藏看图动画、以及更快的开/退节奏；电脑端使用已运行的 `LinkDrop_v1.6.4_Windows.exe`。

## 第二十一轮改动（v1.6.5，2026-12-25，Gemini 第三轮整改）

### 用户反馈与录屏逐帧诊断
- 用户原话：「我希望的图片不是缩略图而是直接的大图，直接按照主界面来，主界面支持搜索收藏界面也应该支持，一比一复刻即可。还有搜索界面下滑上方的根本就不是完全悬浮带了好大一片阴影，看怎么修比较好，我给建议是做成下拉栏，滑动的时候收上去，停下来的时候出现可以选择。进主界面的动画还是有点小问题，所有问题都在视频里记录」
- 视频 `SVID_20261225_000113_1.mp4`（48fps，1080×2336，24.7s）读取真实帧时间戳（`CAP_PROP_POS_MSEC`）：入场在 `1.816s → 2.031s → 2.331s → 2.580s` 之间跳了 3 帧、近 **1 秒纯白屏**（截图实证），随后 UI 直接全部就位。
  - 根因①：`body.app-pre-intro` 把 `.header`/`.top-fade`/`.chat`/`.input-area` 全部藏成 `opacity:0`，等 `loadHistory` 拉完 + 渲染完 + 图片解码后才显示 → 启动期间整页白屏。
  - 根因②：v1.6.2 起图片按 `nw/nh` 写入固定宽高占位后，Chromium 在局域网快网下懒加载阈值覆盖几乎全部图片，首屏一次性请求解码 **28 张 1264×2736 截图**（每张约 13.8MB 位图），主线程忙约 1 秒；加上对带 `backdrop-filter: blur(22px)` 的顶栏/输入栏播透明度动画，光栅化重导致入场动画帧全掉。
  - 根因③（搜索筛选栏）：`.search-head` 半透明玻璃胶囊（`rgba(255,255,255,0.78)` + blur）透出底下滚动文件名；`.search-grid` sticky 栏 `background:#F5F6F8` 实心灰底 + `margin:-8px -14px 0` 形成一大片灰块/阴影（截图实证）。
- 继续同一 Gemini 对话（chatUrl `https://gemini.google.com/app/9faf31978950d1df`，耗时 655s），发送 `app.py` 22 段连续原文切片（59KB）+ 4 张视频关键截图，收到 15 段替换补丁；本地 `repair_patch.py`（comment/backtick 归一化对齐、HTML `<span>` 通配规则、自动恢复缩进）+ 13 处 NEW 字符串补回后，逐条 `count(old)==1`、无重叠、`py_compile` 与 `node --check` 通过落盘。
- 本地审查额外修掉一处 Gemini 遗留 bug：`renderSearchResults` 仍保留旧版行点击监听（文字气泡点击复制后还会触发 `leaveSearchPageTo(locateMessage)` 跳页），已删除该冗余监听并传入 `buildResultRow(m, kw, searchResultListEl)`。

### 改动内容
1. **搜索与收藏 1:1 复刻主界面大图气泡与交互**：
   - `buildResultRow(m, kw, scope)` 改为直接调用主界面渲染器 `createMessageNode(m, host)`；`#searchResultList` 与 `#favList` 渲染主界面同款 `.msg-wrap` 大图气泡（`max 210×250`，截图 115×250）、微信文件卡、文字气泡与 `.date-sep` 日期胶囊；新增 `.search-page .date-sep span` 样式防止自定义壁纸导致日期胶囊反白，隐藏 `.msg-check` 复选框。
   - 点图气泡调用 `openImageViewer(msg, img, listEl)`：从该大图气泡共享元素飞出、遍历本列表图片、关闭精确飞回；`buildResultRow` 兼容点击气泡外侧留白也触发大图点击。
   - 新增统一 `bindListBubbleContextMenu(listEl, mode)` 委托 `.msg-wrap`（消息用 `msgMap.get || allMessages.find` 双兜底，不受 `renderCurrentView` 清空 `msgMap` 影响）：手机端长按图片/文件弹 `showCtxBar`（保留主界面 转发/收藏切换/删除/多选，文件含打开文件地址，并附「定位原文位置」），长按文字用扩展了可选参数的 `enterTextSelect(msg, bubbleEl)` 直接在当前气泡唤醒蓝色水滴浮标；桌面端右键复用扩展后的 `showCtx(x, y, msg, rect, opts)`（含复制图片/复制文件/打开文件地址/另存为、选择文字等）+「定位原文位置」，多选回主聊天执行。
   - `applyStarMark` 同步覆盖 `chatBox/searchResultListEl/favListEl` 的 `.msg-meta` 星标；`ivCollect` 补 `allMessages` 兜底。
2. **搜索悬浮下拉筛选栏**：
   - `.search-head` 改为高不透明白底 `rgba(255,255,255,0.98)` + 轻边框小柔影，加 `.search-page::before` 顶部安全区渐隐遮罩防文字穿到状态栏。
   - `.search-grid` 去掉实心 `#F5F6F8` 背景与阴影，改 `position:absolute; top:calc(62px+safe)` 透明悬浮胶囊条（胶囊自身 0.96 白底圆角），`#searchBody` `padding-top` 调至 108px 避让；新增 `.search-grid.retracted`（`translate3d(0,-56px,0); opacity:0; pointer-events:none`，180ms 缓动）。
   - 滚动逻辑：下滑 `dy>4 && st>12` 收起，上滑 `dy<-4` 展开；每次滚动清旧定时器并重排 **180ms 停滚后自动拉出**；日期面板展开（`isDatePanelOpen()`）时锁定常显不抖动；`openSearchPage`/`closeSearchPage` 通过 `resetSearchGridBar()` 重置为展开态并清理定时器。
3. **入场零白屏 + 消除解码风暴**：
   - 彻底移除 `app-pre-intro` 整页隐藏与 1500ms 轮询兜底，顶栏/输入栏/背景首帧即 `opacity:1` 可见；只在首次非 silent `loadHistory` 渲染完成后由 `playAppIntro()`（`appIntroPlayed` 锁死一次性）对 `.chat` 播一次 `chatIntroIn`（280ms `opacity 0→1` + `translateY(12px)→0`），300ms 清 class，不重播。
   - `createMessageNode` 图片统一 `loading="lazy"` + `decoding="async"`（修正原来 `host !== chatBox` 用 `eager` 的问题），服务端图片先写 `dataset.src` 交由按滚动容器缓存的 `IntersectionObserver`（`root` 为 `chatBox` 或最近 `.search-body`，`rootMargin: 500px`）进入可视区附近才赋 `src`，宽高由 `nw/nh` 锁死占位不跳动；本地 Blob/pending 立即加载；点击尚未赋 `src` 的气泡会先补 `src` 再开看图。

### 版本与产物
- 版本 `v1.6.5`；Android `versionCode=38`、`versionName=1.6.5`。
- Windows：`dist/LinkDrop_v1.6.5_Windows.exe`，19,865,620 字节，SHA-256 `3B2F66FFA4A46D8B3FCBD374804E68D22F555B75B0A63AA14CD16CEDF64F791E`。
- Android：`dist/LinkDrop_v1.6.5_Android.apk`，423,541 字节，SHA-256 `0E8BB08205CE6ED9B6D8ED81EAF5EA6A0CDC19A2F934A24880DA13B35C0D3E92`。

### 验证
- 15 段 OLD 全部逐字唯一匹配、无重叠、无 `"""`；`py_compile`、内嵌 JS `node --check`、APK v2/v3 签名（`aapt2` 确认 versionCode 38 / 1.6.5）、PyInstaller EXE 构建全部通过。
- Playwright 回归（手机带 Android UA `isDesktop=false` + 桌面 460×740，真实历史）：
  - 入场：顶栏与输入栏 opacity 从 t=0 起恒为 1（`minChromeOpacity=1`，零白屏），消息渲染帧 `.chat` 从 `opacity 0 / translateY 12px` 淡入到 1，期间底部间距全程 0，结束后无 class/位移残留；`onResume`/`loadHistory(true)`/`renderCurrentView` 后不重播。
  - 搜索图片：30 条结果为 `.msg-wrap`，28 条 `.img-bubble`（115×250 截图大图与 210×131 横图），点击打开预览首帧与气泡重合（比例 0.462）、关闭正常且缩略图恢复；手机长按横栏含「定位原文位置」；桌面右键含「复制图片/定位原文位置/收藏」；文字气泡点击仅复制留在搜索页，长按文字进入蓝色浮标选区（`selectable=true`）。
  - 搜索下拉栏：初始展开 `opacity:1`、背景透明无底块；连续下滑时进入 `retracted`（opacity 0、上移 -56px、pointer-events none）；停手后自动拉回展开且可点击；日期面板打开时筛选栏保持 `opacity:1` 不抖动；`.search-head` 背景 `rgba(255,255,255,0.98)` 不透字。
  - 收藏：显示主界面同款大图气泡（115×250），长按含「定位原文位置 / 取消收藏」，取消收藏后列表立即移除该条。
  - 全程无 `pageerror`、无 `ivCloseBtn`。
- 未做真机复测：安装 `LinkDrop_v1.6.5_Android.apk` 后彻底重开 LinkDrop，验证进入无白屏卡顿、搜索/收藏大图复刻、搜索筛选下拉栏滑收停出；电脑端使用已运行的 `LinkDrop_v1.6.5_Windows.exe`。

## 第二十二轮改动（v1.6.6，2026-12-25，误触修复 + GitHub 发布）

### 问题与修复
- 用户反馈：「搜索界面点左边也能进去图片，无法下滑非常容易误触」，截图显示图片气泡靠右但左侧大片空白处点击也会进大图。
- 根因：v1.6.5 的 `buildResultRow` 给整行 `.msg-wrap`（`width:100%`）额外绑了 `click` 监听：只要点击目标不在 `.bubble` 内（即气泡左侧的大片空白区域）就手动触发 `ib.click()` 打开看图；同时 `bindListBubbleContextMenu` 的 `contextmenu` 也按整行 `.msg-wrap` 匹配，长按左侧空白同样弹菜单。手指在左侧空白滑动浏览时松手触发 click，极易误触打开大图。
- 本地精确修复（不再走 Gemini）：
  - `buildResultRow` 去掉行级 `click` 转发监听，直接返回 `createMessageNode(m, host)`（点击只绑定在 `.bubble` 气泡本体上）。
  - `bindListBubbleContextMenu` 的 `contextmenu` 要求 `e.target.closest('.bubble')` 存在且在所属 `.msg-wrap` 内，左侧空白不再弹横栏/右键菜单。
- 版本 `v1.6.6`；Android `versionCode=39`、`versionName=1.6.6`。

### 验证与产物
- `py_compile`、内嵌 JS `node --check`、APK v2/v3 签名、PyInstaller EXE 构建通过。
- Playwright 回归（手机带 Android UA + 桌面）：左侧空白点击 `openedByLeft=false`、左侧长按/右键均不弹菜单、滑动滚动正常（`scrolled=true`）；点击气泡本体正常打开看图且首帧与气泡重合（`firstMatch=true`）、关闭干净、气泡本体长按/右键正常；无 `pageerror`。
- Windows：`dist/LinkDrop_v1.6.6_Windows.exe`，19,864,976 字节，SHA-256 `27FF74D9EBCEE6373D8563B6E5B09447E05F994D6B531CBCAC66D08A49FF6097`。
- Android：`dist/LinkDrop_v1.6.6_Android.apk`，423,541 字节，SHA-256 `FB41CAB5457FC9D1D79D8CCADC4A031E696480D3C58C91EA2EBF6CA439F6C9FD`。

### 发布
- 用户授权「修完这个可以打包上传 GitHub」：本地提交后推送到 `origin/main`（github.com/qaif967-creator/file-transfer-assistant），并通过 `gh` 创建 GitHub Release `v1.6.6`，上传 Windows EXE 与 Android APK 安装包作为 Release Assets（二进制不进 git 仓库，避免仓库膨胀）。

## 第二十三轮改动（v1.6.7，2026-12-25，传输无感修复 + 看图顶栏割裂修复）

### 问题与根因
- 用户反馈：「传输速度太慢，根本就不是无感传输，之前都是电脑拖进去手机就能点，现在还需要手机进行下载」「点进图片预览，最上面的悬浮栏会从上到小出现一个动画非常割裂」。
- **传输慢**（只读排查结论）：
  1. `renderCurrentView()` 每渲染一条消息都以 `receive=true` 调用 `renderMessage`，导致**每次打开/重绘聊天都把全量历史里未在手机公共目录找到的图片和文件全部自动排队下载**；聊天里已有 28 张截图和几十个文件，下载通道又只有 2 个并发，新文件只能排在历史下载后面。
  2. 手机停在**搜索页/收藏页**时，WebSocket 新消息分支只 `scheduleRenderSearchResults()`，不进入 `renderMessage`，因此不会触发 `maybeAutoReceive`；`pullMissed()` 同样只在 `!searchState.open` 时渲染并自动接收——必须回到聊天或手动点才会下载。
  3. 同一文件在自动接收途中被用户点击会重复排一次下载；图片还同时被 WebView 显示下载和原生保存到相册下载，双倍流量。
- **顶栏割裂**：`MainActivity.setViewerMode()` 打开/关闭大图时调用 `animateStatusBar(..., 240L)`，用 `WindowInsetsController.controlWindowInsetsAnimation` + `DecelerateInterpolator` 做 240ms 状态栏淡出/淡入；荣耀顶部状态栏/灵动胶囊在这段系统动画里会呈现「从上到小」的缩放，与图片飞行叠加非常割裂；App 自身 `.header`/`.search-head` 还有 80ms 透明度过渡。

### 修复内容
1. **自动接收调度重做（app.py）**：
   - 新增会话级 `autoRecvTried`：同一条消息每次会话只自动尝试一次，`renderCurrentView`/收藏/定位等重绘不再反复排队。
   - `renderCurrentView()` 改为 `renderMessage(..., receive=false)`；历史加载完成后由 `autoReceiveRecent(AUTO_RECENT_COUNT=5)` 只自动接收**最近 5 条**非文字消息，更早历史按需点击下载。
   - WebSocket 新消息：在分支前统一 `maybeAutoReceive(msg)`，无论手机停在聊天、搜索还是收藏页都立即后台接收；`pullMissed()` 在 `searchState.open` 时也显式 `maybeAutoReceive(m)`。
   - `startReceive()` 遇到已在接收中的消息不再重复下载，只记录 `recvWantOpen`；`__onRecvDone` 成功后若用户中途点过它，延时 40ms 自动 `openWithSystem`，实现「点一下就去忙别的，下完自己打开」。
   - `maybeAutoReceive` 跳过文字消息，并继续保留 200MB 以上手动接收提示。
2. **Android 原生接收优先级与去重（MainActivity.java）**：
   - 新增 `autoRecvExec`（单线程，历史/新消息后台自动接收串行，最多 1 个，不再占满带宽）与 `saveHighExec`（用户点击触发的接收优先通道）；`saveExec`（2 线程）继续用于手动保存/分享。
   - 新增 `recvActive`/`recvWantOpen`：同一 `msgId` 不会重复排队；接收中用户点击会标记「下完自动打开」，任务完成在 `finally` 里统一清理并 `openPublic`。
3. **看图顶栏不再做动画**：
   - `MainActivity.setViewerMode()` 改用新增的 `setStatusBarInstant()`：取消进行中的 Insets 动画/兜底，直接 `show/hide(statusBars)`，系统状态栏/灵动胶囊瞬时切换，不再 240ms 缩放。
   - `app.py` 中 `body.viewer-chrome-hidden` 的顶栏/搜索胶囊改为 `transition: none !important`（开图同帧立即消失，不参与图片飞行）；`closeImageViewer()` 不再在开头恢复状态栏，改为图片落回气泡、预览层收起后再 `setViewerMode(false)`，飞行全程状态栏保持隐藏。
4. 版本 `v1.6.7`；Android `versionCode=40`、`versionName=1.6.7`。

### 验证与产物
- `py_compile`、内嵌 JS `node --check`、APK javac/d8 + v2/v3 签名（`aapt2` 确认 `versionCode 40` / `1.6.7`）、PyInstaller EXE 构建全部通过。
- Playwright + 假 Android 桥接回归（真实历史）：
  - 首屏自动接收只触发最近 5 条（另加一条测试补拉消息），`renderCurrentView()` / `renderAll()` 重绘后接收调用数不变。
  - 搜索页打开时 `pullMissed()` 拉到新文件：`receiveFile` 立即新增 1 次调用（旧版为 0）。
  - 点击正在自动接收中的文件：不重复下载（`tapAdded=0`），`__onRecvDone` 后自动再调 `openFile` 打开（`openCalls` 两次：点按时一次、下完自动打开一次）。
  - 看图：`.header` 打开后 `opacity=0` 且 `transition-duration=0s`；`setViewerMode` 调用序列为打开 `[true]`、关闭过程中仍 `[true]`、关闭完成后 `[true,false]`；无 `pageerror`。
  - 上一轮搜索/收藏大图与入场回归仍通过：入场外壳 `minChromeOpacity=1`、贴底 gap=0、搜索/收藏图片大图气泡与取消收藏正常。
- Windows：`dist/LinkDrop_v1.6.7_Windows.exe`，19,866,493 字节，SHA-256 `CCE70D8710F3173443C10667F955935C88AEE5AAA4DBE3F914FB8B282E0D03E3`。
- Android：`dist/LinkDrop_v1.6.7_Android.apk`，423,541 字节，SHA-256 `17E3AACA06B12EAFF849CB7D5C6DC8FACE19A702A59BC456EE482ACB2819CD79`。
- 发布：本地提交后推送 `origin/main`，`gh release create v1.6.7` 上传 EXE/APK Assets。
- 未做真机复测：安装 `LinkDrop_v1.6.7_Android.apk` 后重点验证电脑拖文件、手机停在搜索/收藏页也能几秒内自动接收并点击秒开，以及开图时顶部胶囊不再缩放。

## 第二十四轮改动（第一步加固：可靠性与安全止血，2026-12-26，未发版）

### 背景
- 全面代码评审后按"第一步：止血"执行；定位为家用场景，设备配对等第二步安全项暂不做。
- 评审实测发现：历史记录读取失败一次（如文件被杀毒/同步盘占用抛 PermissionError）后，`append_message` 会把"空列表"写回，全部消息被清成 1 条——已用原函数复现。

### 修复内容
1. **历史记录保护（app.py）**：`load_history` 主文件读不了自动回退 `history.json.bak`；两者都读不了抛异常拒绝写入，绝不把"读不了"当空历史返回；`save_history` 替换前把可解析的主文件留成 `.bak`（坏文件不许毁掉好备份），写失败抛异常而不是静默丢消息；主文件损坏时下一次写入自动用备份内容自愈。
2. **CI 修复（release.yml）**：v1.6.6 起 4 次运行全红，根因是自检脚本在 cp1252 控制台打印中文触发 `UnicodeEncodeError`（EXE 其实已打好，但 APK/上传/Release 全没跑）。作业级加 `PYTHONIOENCODING=utf-8`、`PYTHONUTF8=1`；依赖安装改用 `requirements.txt`（此前 CI 从未装过 `qrcode`/`pythonnet`，云端打的 EXE 二维码和拖拽功能一直是坏的）；自检必需模块清单补 `qrcode`/`pythonnet`/`clr`。
3. **签名口令不再入库**：`build_apk.sh` 删除默认口令（缺环境变量 `KS_PASS`/`KEY_PASS` 直接报错退出）；`release.yml` 删除 `'android'` 兜底并在 Restore keystore 步骤校验 Secrets；PROJECT_STATE 中的口令记录删除。keystore 口令已用 keytool 更换（PKCS12，密钥与证书不变，已装 APK 可覆盖升级），新口令写入 GitHub Secrets `ANDROID_KS_PASS`/`ANDROID_KEY_PASS`，本机备份在 `D:\Files\00_收件箱\LinkDrop_签名密钥口令_2026-12-26.txt`；旧口令随 git 历史已公开视为作废，旧口令密钥备份在 `D:\Files\90_归档\LinkDrop_keystore_旧口令备份_20261226\`。
4. **get_lan_ip 缓存 10 秒（app.py）**：发现线程不再每秒起一个 ipconfig 子进程（实测单次约 50-70ms）；`/api/info`、`/api/qrcode` 传 `force_refresh=True` 拿实时值，换 Wi-Fi 后广播最多延迟一个 TTL 自动跟上。
5. **端口被占快速失败（app.py）**：先关掉 TCP 探测连接再发 HTTP 探测（否则单线程占用者会被空连接卡死）；`_describe_port_occupier` 探测 `127.0.0.1:PORT/api/info` 区分"另一个 LinkDrop"与"其他程序"，均立即置 `SERVER_FAILED` 弹窗，不再干等 20 秒；探测失败写日志不静默。
6. **杂项**：`.gitignore` 补 `history.json.bak/.tmp`、`chat_bg.jpg`、`ReceivedFiles/`、`*.part`；README 构建/签名说明同步。

### 验证
- `py_compile` 通过；release.yml YAML 解析通过；`bash -n build_apk.sh` 通过。
- 验证脚本 33 项全部通过（Playwright 未用，直接 import app + 真实 uvicorn + WebSocket 客户端）：
  - 历史保护 9 项：正常追加/备份滚动/损坏且无备份拒绝写入且文件未动/损坏有备份自动回退/下一次写入自愈/目录模拟占用回退/备份也没了抛异常。
  - IP 缓存 5 项：冷启动 53-68ms 走探测、热路径 <0.01ms、force_refresh 与 TTL 过期重算。
  - 端口占用 4 项：非 LinkDrop 占用 <3s 失败且提示"被其他程序占用"、LinkDrop 占用提示"已有实例在运行"。
  - 真实服务端到端 15 项：GET /、/api/info、/api/qrcode（SVG）、/api/text→/api/history、multipart 上传原名保存→/files 原样下载→删除含文件、after_seq 增量、/api/clear、WebSocket 注册收设备表/文字广播/入历史。
- requirements.txt 的 dry-run 解析因本时段代理与直连均不可达 PyPI 未跑成；锁定版本全部取自上次成功打包环境的 dist-info（即"已共存在 3.13 并打出可用 EXE"的实证），网络恢复后可补跑，CI 安装步骤兜底。
- 新口令试签 `android/build_out/app-aligned.apk` 成功，`apksigner verify` 证书 SHA-256 与原密钥一致（b2dc7816…）。

