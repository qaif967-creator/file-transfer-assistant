# LinkDrop (`file-transfer-assistant`) 开发规范
1. **入口**：改前读 `docs/SPEC_CORE.md` 与 `docs/BACKLOG.md`（缺少则先建）。
2. **保护**：默认首页（`/` 聊天时间线）及既有入口（搜索、收藏、看图预览）未经确认禁隐藏/移动；禁未授权 `git push`。
3. **构建与包体校验**：EXE 须用 Python 3.13（含 PyInstaller），直接跑 `tests/test_release_artifacts.py` 重建并校验 EXE+APK；交付前比对 `dist/*` 与 `web/app.js` 的 mtime，确认 APK（zipfile）与 EXE（`CArchiveReader`）内嵌 `web/app.js` 与源码逐字节一致。
4. **安卓与环境**：手机端改动直接通过 ADB 连真机安装、截图并验日志；PowerShell 捕获中文输出走 Python `subprocess` 以 UTF-8 落盘，多行中文 commit 用 `git commit -F <文件>`。
