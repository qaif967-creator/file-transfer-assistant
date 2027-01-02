# LinkDrop

一个**局域网内**的「微信文件传输助手」：电脑与手机连同一个 Wi-Fi 即可免登录互传文字、图片和任意大文件。

- **电脑端**：单文件 `app.py`（FastAPI 后端 + pywebview 原生窗口 + 内嵌网页前端），可打包成单个 Windows `exe`。
- **手机端**：手写 Android WebView 壳（`android/`，无 Gradle / 无 AndroidX，全部平台 API）。
- **iPhone 端**：用 Safari 打开电脑端的网页版，`添加到主屏幕` 即可当独立 App 使用。

免登录、不自动删除；收到即按原文件名保存。

---

## 功能一览

- 免登录 · 局域网直连（UDP 自动发现 + 二维码扫码）
- 文字、图片、任意大文件互传，上传带进度
- 收到即自动保存（电脑端按原名存 `ReceivedFiles/`）
- 多设备实时同步，顶部显示在线设备数
- 收藏与搜索分离且与主界面一比一复刻：图片/文件/文字均以主聊天同款大图气泡与卡片展示，点图共享元素看图、文字长按浮标选区、长按横栏/右键菜单（含定位原文位置/取消收藏）一应俱全；搜索顶栏与下拉筛选栏真正悬浮（去灰底阴影），下滑自动收起、停手约 180ms 重新出现，支持关键词、分类与日期筛选
- 自定义聊天背景（本地 IndexedDB 保存）
- 沉浸式看图：微信式临界阻尼弹簧缩放 / 精确飞回原气泡（点击零延迟、双击 2x 放大、退出不拖尾；开图时顶栏与系统状态栏瞬时隐藏，落地后再恢复，不再有顶栏缩放割裂）；手机全屏（左右滑切图、手势返回），电脑在应用小窗口内等比贴合显示（点一下退出）；长按存相册
- 进入 / 重载自动贴底且零白屏：顶栏/背景/输入栏首帧立即可见，消息流首载播一次 280ms 轻量入场（仅一次不重播）；图片按可视区 IntersectionObserver 懒加载并提前锁定宽高；新文件无论手机停在聊天/搜索/收藏都会立即后台接收，历史只自动拉最近 5 条、点击优先下载，避免历史文件抢带宽
- 多选批量转发 / 收藏 / 删除；消息长按复制、收藏、删除
- 手机端长按文字消息选「选择文字」可拖选局部复制；电脑端 Ctrl+V / 右键「粘贴」可直接发送剪贴板截图
- 手机端可原生分享到微信 / QQ，本机与已接收文件点击秒开
- 支持系统原生拖出、复制到剪贴板、另存为（桌面端）

---

## 目录结构

```
app.py                     电脑端全部代码：FastAPI 后端 + 内嵌前端页面
文件传输助手.spec           PyInstaller onefile 打包配置
app_icon.ico               EXE 图标
build_apk.sh               手工 APK 构建脚本（aapt2 → javac → d8 → zipalign → apksigner）
android/
  AndroidManifest.xml      权限、Provider、返回手势回调
  res/                     图标与字符串资源
  src/com/filetransfer/app/
    MainActivity.java      WebView 壳、UDP 发现、分享入口、公共目录直存、桥接口
    DownloadProvider.java  把本地/公共目录文件以 content:// 交给系统
PROJECT_STATE.md           详细项目状态与历次改动记录
requirements.txt           Python 依赖清单（CI 与本地构建共用，版本与验证过的打包环境一致）
```

> 签名密钥 `android/keystore.jks`、构建产物 `dist/`、运行数据 `uploads/`、`history.json`
> 及其备份（`.bak`/`.tmp`）、聊天背景 `chat_bg.jpg`、`ReceivedFiles/` 等已在 `.gitignore`
> 中排除，不进入仓库。签名口令只存环境变量（本机）与 GitHub Secrets（云端），不写入任何文件。

---

## 使用方法

### Windows 电脑端

1. 下载并解压 `.zip`，找到 `LinkDrop_v1.6.7_Windows.exe`，双击打开。
2. 若 Windows 弹拦截提示，点「更多信息 → 仍要运行」；弹防火墙提示时勾选允许访问（否则手机连不上）。
3. 程序打开后是独立窗口，右上角有二维码图标，手机扫码即可连接。
   收到文件按原名保存在 exe 同级的 `ReceivedFiles/` 文件夹。

### 苹果手机（iPhone）

1. 电脑端：解压 `.zip` 后双击打开 `.exe`（弹窗拦截点「更多信息 → 仍要运行」；防火墙提示勾选允许）。
2. 手机连接：确保 iPhone 和电脑连同一个 Wi-Fi，点电脑端右上角二维码图标，用 iPhone 自带相机扫码在 Safari 里打开（别在微信里直接扫）。
3. 做成桌面 App：在 Safari 打开后，点底部「分享图标（方框带向上箭头）」→ 下滑点「添加到主屏幕」→「添加」。以后从桌面图标点开，就是无地址栏的全屏独立 App，且自带应用图标。
4. 保存文件提醒：受苹果系统限制，收到图片不会自动静默进相册，点开大图长按图片选「存储到照片」即可；普通文件点击卡片直接存入系统自带的「文件」App。

### 安卓手机（Android）

1. 把 APK 传到安卓手机并安装（若提示「未知来源」，按系统提示允许安装）；建议用同一版本覆盖旧版。
2. 确保手机和电脑连同一个 Wi-Fi。打开 App 后会自动发现电脑，也可扫电脑端二维码连接。
3. 接收文件：200MB 以内的图片/文件会自动静默保存——图片进相册「LinkDrop」，其他文件进「下载/LinkDrop」；超过 200MB 的文件点卡片手动接收。
4. 发送文件：在 App 内选文件或系统分享到本 App；点底部输入框发文字，点加号发图片/文件。

---

## 构建

### Windows EXE（PyInstaller onefile）

```bash
pip install -r requirements.txt
python -m PyInstaller --noconfirm 文件传输助手.spec
# 产物：dist/LinkDrop_v1.6.7_Windows.exe
```

### Android APK（手工工具链）

```bash
bash build_apk.sh
# 需要 aapt2 / javac / d8 / zipalign / apksigner（Android SDK 34 + JDK 17）
# 扫码依赖已内置在 android/libs/，无需 Gradle
# 签名口令通过环境变量 KS_PASS / KEY_PASS 提供（GitHub Actions 用同名 Secrets），脚本不再内置默认口令
# 产物：dist/LinkDrop_v1.6.7_Android.apk
```

### 云端构建

推送到 GitHub 后，Actions 会在 `windows-latest` 上自动打包 EXE 并发布 Release，见 `.github/workflows/release.yml`。

---

## 技术栈

- 后端：Python / FastAPI / Uvicorn / WebSocket / UDP 广播
- 桌面：pywebview（WebView2）、PyInstaller
- 手机：Android WebView、MediaStore、FileProvider、平台 API
- 前端：原生 HTML / CSS / JS（无框架），WAAPI 动画、IndexedDB
