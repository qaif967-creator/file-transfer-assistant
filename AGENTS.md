# LinkDrop 仓库协作规则

## 产品需求唯一入口（铁律）
1. 唯一产品需求依据为 `docs/prd/00_INDEX.md` 与 `docs/prd/00_manifest.json`；`docs/archive/` 与任何旧对话简报仅作历史记录，严禁作为需求定义来源。
2. 禁止新建平行 UI/需求简报；对话中用户新拍板的需求必须先按 `prd-writer` 增量模式落盘到 `docs/prd/` 并统一升 `version`（`00`~`07` 全部 `prd_version` 同步一致）且通过 `verify_prd.py`。
3. 交接文档只写「代码进度、测试结果、未解 Bug、下一步」，写入 `docs/handoff/LATEST.md`，头部标注 `prd_version` 与引用的 `R-xx` 编号。
4. 改默认首页（`/` 聊天时间线）、隐藏/移动已跑通老入口（搜索、收藏、看图预览）必须先停下给用户清单并经用户同意。

## 任务状态与验收
- 改代码前在 `docs/tasks/task_state.json` 建立/领取任务，同一时刻最多 1 个 `开发中`。
- 标 `待验收` 前必须有真实自动化测试报告（`task`、`related`、`full_regression` 三类，`exit_code=0`、失败数 0、报告 SHA-256 匹配、包含登记用例名）。
- `已完成` 只能由用户在对话明确验收后标记（`user_approved=true`，`history` 的 `by="user"`）。
- 校验命令：`python "C:\Users\25802\.config\opencode\skills\prd-writer\scripts\verify_prd.py" docs/prd --repo-root .` 与 `python "C:\Users\25802\.config\opencode\skills\task-runner\scripts\verify_tasks.py" docs/tasks --repo-root .`。
- 本地 git 存档不执行 `git push`（除非用户在对话明确要求）。