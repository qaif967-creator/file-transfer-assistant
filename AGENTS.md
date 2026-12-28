# LinkDrop 仓库协作规则

## 产品需求唯一入口（铁律）
1. 唯一产品需求依据为 `docs/prd/00_INDEX.md` 与 `docs/prd/00_manifest.json`；`docs/archive/` 与任何旧对话简报仅作历史记录，严禁作为需求定义来源。
2. 禁止新建平行 UI/需求简报；对话中用户新拍板的需求必须先按 `prd-writer` 增量模式落盘到 `docs/prd/` 并统一升 `version`（`00`~`07` 全部 `prd_version` 同步一致）且通过 `verify_prd.py`。
3. 交接文档只写「代码进度、测试结果、未解 Bug、下一步」，写入 `docs/handoff/LATEST.md`，头部标注 `prd_version` 与引用的 `R-xx` 编号。
4. 改默认首页（`/` 聊天时间线）、隐藏/移动已跑通老入口（搜索、收藏、看图预览）必须先停下给用户清单并经用户同意。

## 构建与账本的已知坑（本轮实测，别再踩）

- 状态机不许跳级：`待开发 → 开发中 → 待测试 → 待验收 → 已完成`。直接写 `开发中→待验收` 会被 `verify_tasks.py` 判 FAIL（非法状态流 + history 不连续）。
- 测试报告 JSON 顶层是 `{"tests": [{name,status,duration_s}], "passed", "failed", "total}`——**没有** `exit_code`。登记 `test_runs` 时 `exit_code` 由「failed==0 且 passed==total 且 total>0」推出，别去读不存在的键（读不到会静默记成 0 用例）。
- `docs/tasks/reports/<T-id>/full_regression.json` 是汇总，**不能**当单条 test_run 登记；全量回归要一份文件一份报告（`reg_*.json`）再拼汇总。
- EXE 只能用 Python 3.13 打（`tests/_runner.py` 的 `PY313`）：系统 `python` 是 3.12，**没有 PyInstaller**。最省事是直接跑 `tests/test_release_artifacts.py`，它自带 `_ensure_built()` 会重打 EXE+APK 并校验证书/版本/内嵌资源，源文件变了就自动重建（`%TEMP%\ld_v174_build_stamp.json` 记哈希）。
- 交付前必须验包新鲜度：比对 `dist/*` 与 `web/app.js` 的 mtime，并确认包内 `assets/web/app.js` 与仓库**逐字节一致**（APK 用 zipfile 读，EXE 用 `PyInstaller.archive.readers.CArchiveReader` 取 `web\app.js`）。
- PowerShell 的 `>` 重定向写出 UTF-16，后续 Python 读不到中文段；捕获输出统一走 `subprocess` 再以 UTF-8 落文件。多行中文 commit message 用 `git commit -F <文件>`，内联 `-m` 会被 PowerShell 的反斜杠转义炸掉。
- 与 Gemini 的分工口径见全局技能 `双代理协作`（聊天式分块派单 + zip 附件交付 + 命中率比对 + 单独审稿轮）；本仓库把它的交付物与比对结论存 `docs/tasks/evidence/<T-id>/`。

## 任务状态与验收
- 改代码前在 `docs/tasks/task_state.json` 建立/领取任务，同一时刻最多 1 个 `开发中`。
- 标 `待验收` 前必须有真实自动化测试报告（`task`、`related`、`full_regression` 三类，`exit_code=0`、失败数 0、报告 SHA-256 匹配、包含登记用例名）。
- `已完成` 只能由用户在对话明确验收后标记（`user_approved=true`，`history` 的 `by="user"`）。
- 校验命令：`python "C:\Users\25802\.config\opencode\skills\prd-writer\scripts\verify_prd.py" docs/prd --repo-root .` 与 `python "C:\Users\25802\.config\opencode\skills\task-runner\scripts\verify_tasks.py" docs/tasks --repo-root .`。
- 本地 git 存档不执行 `git push`（除非用户在对话明确要求）。