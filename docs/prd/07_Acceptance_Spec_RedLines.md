---
prd_version: "3.2.0"
book: "07"
title: "验收标准与红线"
status: "Frozen"
---

# 07 验收标准与红线

## 负向不变量

- 禁止把未真实运行的测试或手工改写的 JSON 报告当作测试证据；所有 `test_runs` 必须来自真实进程退出与可解析 JSON 报告，SHA-256 匹配。
- AI 严禁把任何任务标记为 `已完成`（`user_approved` 必须为 `false` 直到用户明确验收），最多推进到 `待验收`。
- 禁止因测试失败而删除测试、跳过断言或改弱断言通过；测试失败必须记录 `测试失败` 回 `开发中` 修复。

## 1. 五道验收门禁

1. **门禁一：接线与启动器自检**：`app.py` 可通过 `py_compile`；提取/独立 `web/app.js` 通过 `node --check`；安卓全部 Java（含新增节点核心与桥接）通过 `build_apk.sh` 的 `javac` + d8 编译。
2. **门禁二：隔离沙盒**：全部 Python 与 Java 测试在独立临时目录运行（Windows 测试节点数据目录指向 `%TEMP%` 下随机目录），绝不写桌面真实 `history.json`、`ReceivedFiles/`、`peer_config.json`。
3. **门禁三：跨语言与真浏览器 E2E**：Python FastAPI 节点 + 桌面 JVM 运行的 Java 节点核心（与安卓同源码）真实互相 HTTP/WS 对账与传文件；Playwright Chrome 真浏览器操作页面发文字、上传文件、打开搜索/收藏、打开看图预览、打开邀请面板与配对流程。
4. **门禁四：真机手测清单（交付给用户的手测项）**：用户醒来后装新 APK、换桌面新 EXE，在两台安卓与一台 Windows 同一网络下验证实时聊天同步、无电脑两台安卓互传、断网补齐、锁屏下载、扫码入圈。机器仿真全过不等于真机已验收，任务停 `待验收`。
5. **门禁五：证据包核对**：每个任务 `docs/tasks/reports/<T-id>/` 下有真实 `task` / `related` / `full_regression` 报告，`verify_tasks.py` 全量与 `--diff-check` 均输出 `RESULT: PASS`。

## 2. AC 验收对照表

| AC 编号 | R 编号 | 验收类型 | Given / When / Then 场景 | 量化通过阈值 | 证据形式 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| AC-01 | R-01 | 集成测试 | Given 已抽取 `web/` 的代码，When 请求 `GET /` 与 `/static/app.css`、`/static/app.js`，Then 返回 200 且 HTML 引用外链静态文件，缺文件 404 | 3 个路径 200/404 正确率 100% | 自动化报告 |
| AC-02 | R-01 | 静态/构建测试 | Given `文件传输助手.spec` 与 `build_apk.sh`，When 检查打包配置与构建产物，Then EXE 与 APK 均包含 `web/` 资源 | EXE 归档含 `web/index.html`、APK zip 含 `assets/web/index.html` | 构建与 zip 检查记录 |
| AC-03 | R-02 | 集成测试 | Given 本机无任何其它在线节点，When 安卓/Java 节点启动并由客户端访问本机 `127.0.0.1` 首页与 `/api/info`，Then 正常加载聊天页且 `role` 为 `peer` | 单节点首页 200、`role=="peer"` | 自动化报告 |
| AC-04 | R-02 | 多节点仿真 | Given 3 个在线节点 A、B、C，When 停掉其中任意一个节点，Then 剩余 2 个节点互发消息仍能实时同步 | 停掉 1 个后剩余互发 5 条 100% 到达 | 多节点报告 |
| AC-05 | R-03 | 实时同步测试 | Given 两个在线节点 A、B，When A 通过本机 WS/HTTP 发文字与文件消息，Then B 在时限内收到同 `id` 消息入本地历史并收到本机 WS 推送 | 20 条混合消息 100% 到达 | 自动化报告 |
| AC-06 | R-03 | 去重测试 | Given 同一消息被重复 `push` 3 次或环形推送 A→B→C→A，When 各节点合并完成，Then 每个节点该 `id` 只出现 1 次 | 3 次重复推送后计数恒为 1 | 自动化报告 |
| AC-07 | R-04 | 断线补齐测试 | Given 节点 C 断线期间 A、B 互发 30 条消息并删除其中 2 条，When C 重连触发对账，Then C 拉齐剩余 28 条消息与 2 个墓碑且不多收已删消息 | 重连对账后消息集合与墓碑集合完全一致 | 自动化报告 |
| AC-08 | R-04 | 无对端离线可用测试 | Given 节点处于 `waiting_peer` 或对端不可达，When 对端离线持续期间本机发消息，Then 本机本地历史正常保存不阻塞，对端上线后自动同步 | 本机写消息延迟 <500ms，恢复后补齐 | 自动化报告 |
| AC-09 | R-05 | 排序一致性测试 | Given 两台节点系统时钟人为偏移 120 秒并交错产生/接收消息，When 全部收敛后，Then 两端排序后的 `id` 列表逐位相等 | 100 条交错消息列表逐位一致 | 自动化报告 |
| AC-10 | R-05 | 逻辑钟推进测试 | Given 收到一条 `lamport=50` 的消息，When 本机再发新消息，Then 新消息 `lamport >= 51` | 新消息 lamport > 50 比例 100% | 自动化报告 |
| AC-11 | R-06 | 迁移保留测试 | Given 含 60 条旧格式消息（无 `lamport`/`origin_id`）的 `history.json`，When 节点启动迁移，Then 迁移后 60 条原 `id` 全部保留且字段补齐，原文件留有 `.bak` | 原 `id` 保留率 100%，字段补齐率 100% | 自动化报告 |
| AC-12 | R-06 | 备份兜底测试 | Given 主 `history.json` 被写坏且存在有效 `.bak`，When 调 `load_history` / `PeerStore.load`，Then 返回 `.bak` 中的完整历史；主与备份均坏时抛错拒绝覆盖 | 回退成功率 100%，双坏拒绝写入 | 自动化报告 |
| AC-13 | R-07 | 多源拉取测试 | Given 源节点 D 下线，但节点 B 已下载某 `file_id`，When 节点 C 收到该文件消息并拉文件，Then C 能从 B 拉取成功 | 换源下载成功率 100% | 自动化报告 |
| AC-14 | R-07 | 单设备去重测试 | Given 同一 `file_id` 的消息经重连/对账到达 N 次，When 队列调度完成，Then 本机只产生一次完整下载并持久化映射 | 重复到达 5 次下载次数 = 1 | 自动化报告 |
| AC-15 | R-08 | 断点续传测试 | Given 下载在 50% 处中断并保留 `.part`，When 恢复下载，Then 后续请求带 `Range: bytes=<offset>-` 且服务端回 206，最终大小与源一致 | 续传字节数精确、最终大小误差 0 | 自动化报告 |
| AC-16 | R-08 | 原子落盘测试 | Given 传输中强制中断，When 检查本机目标目录与相册映射，Then 未生成正式文件或完整文件，不暴露半个正式文件；`.part` 不影响正式读取 | 损坏正式文件数 = 0 | 自动化报告 |
| AC-17 | R-09 | 配对成功测试 | Given 已生成邀请票据，When 调 `POST /api/pair` 提交票据或 6 位码，Then 返回正确 `group_key` 与 Cookie，随后带凭证拉历史 200 | 配对后带凭证访问 200 | 自动化报告 |
| AC-18 | R-09 | 圈外拒绝测试 | Given 非回环来源请求未带密钥或带错误密钥，When 访问 `/api/history`、`/api/sync/pull`、`/files/*`、`/ws`，Then 返回 401，错误码属于鉴权枚举；UDP 广播内容不含 `group_key` | 未授权拦截率 100%，广播泄漏 0 次 | 自动化报告 |
| AC-19 | R-10 | 墓碑同步测试 | Given A、B 有同一批消息，When A 删除其中一条并同步，Then B 也删除该条，且迟到的旧消息重推不会复活它 | 迟到重推 3 次后仍保持删除 | 自动化报告 |
| AC-20 | R-10 | 星标 LWW 与文件保护测试 | Given 两端星标修改 `star_ts` 一旧一新，When 同步后，Then 采用 `star_ts` 较大值；删除消息后本地文件仍存在 | LWW 正确率 100%，本地文件保留率 100% | 自动化报告 |
| AC-21 | R-11 | Manifest 与打包检查 | Given `AndroidManifest.xml`，When 检查权限与服务声明，Then 声明 `FOREGROUND_SERVICE`、`FOREGROUND_SERVICE_DATA_SYNC`、`POST_NOTIFICATIONS` 与 `dataSync` 类型 `.NodeService`，APK 构建通过 | 声明齐全且 APK 编译签名通过 | 静态报告 + APK 产物 |
| AC-22 | R-11 | 队列状态机测试 | Given 下载队列有普通任务与用户点击任务，When 用户点击等待中/下载中的文件，Then 进入优先队列且状态枚举合法、超阈值转 `failed` | 优先级顺序正确、状态枚举 100% 合法 | 自动化报告 |
| AC-23 | R-12 | 背景共享测试 | Given 节点 A 上传新的背景 JPEG，When 触发背景版本同步，Then 节点 B 拉取并保存相同字节 | B 拉取字节与 A 完全一致 | 自动化报告 |
| AC-24 | R-12 | 背景兜底测试 | Given 背景大小超 20MB 或请求不存在背景，When 调用背景接口，Then 超限返回 400 且旧背景保留，无背景返回 404 | 旧背景保留率 100% | 自动化报告 |

## 3. 自动化测试命令与真实报告规范

- PRD 校验：`python "C:\Users\25802\.config\opencode\skills\prd-writer\scripts\verify_prd.py" docs/prd --repo-root .`
- 任务账本校验：`python "C:\Users\25802\.config\opencode\skills\task-runner\scripts\verify_tasks.py" docs/tasks --repo-root .`
- 测试报告格式：统一使用 `{ "tests": [{"name": "<用例名>", "status": "passed"|"failed"}], "passed": n, "failed": n, "total": n }`。
- 各任务 `task` 测试：直接运行该任务绑定的测试文件/入口生成对应 JSON 报告；`related` 测试：运行受影响相邻模块测试集合并生成对应 JSON 报告；`full_regression`：运行统一全量测试入口（Python 单元+集成、Java 核心测试、JS 语法检查与 Playwright E2E 汇总）生成全量 JSON 报告。
- 真实机器任务只做本地 `git` commit 存档（`git-autopilot` 规则），不执行 `git push`。

## 4. 回滚预案

- 所有任务在开发前基线提交（`be56f2e`）或每任务存档提交；若某版本真机验证失败，使用 `git revert` 生成反向提交回滚，禁止 `reset --hard`。
- 用户桌面数据目录的 `history.json` 有 `.bak` 保护，回滚代码不删除用户数据文件。

## 5. 长期红线汇总

- 不做 iOS / macOS / 苹果设备适配（本版范围外）。
- 不引入云服务器、注册登录账号体系、广告 SDK。
- 不删任何原有入口（搜索、收藏、扫一扫按钮 id、默认聊天首页）来解决同步问题。
- 不让 AI 自行把任务标记为 `已完成`，也不伪造 `user_approved=true`。
