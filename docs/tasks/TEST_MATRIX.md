# LinkDrop 全模块自动化测试覆盖矩阵（16 域 + P0/P1 需求）

状态说明：`covered` 表示对应该域/需求的全部绑定任务已推进到待验收且自动化测试文件齐全并通过；`partial` 表示仍有绑定任务在开发或未开始（已挂 task_ids）。

## 一、16 个模块域覆盖现状

| 域编号 | 模块域 | 状态 | 已有自动化测试 | 补齐/负责 任务 |
| :--- | :--- | :--- | :--- | :--- |
| D-01 | 聊天主界面与导航入口（默认首页、搜索/收藏/更多/二维码入口、草稿与滚动保持） | covered | tests/test_ui_e2e.py, tests/test_web_assets.py, tests/test_ui_polish.py | T-001, T-008, T-011 |
| D-02 | 本地存储、迁移与备份恢复（字段迁移、原子替换、.bak 回退、双坏拒写） | covered | tests/test_java_core.py, tests/test_win_store.py | T-002, T-003 |
| D-03 | 消息唯一编号与实时广播（UUID 去重、WS 收发、client_id 替换） | covered | tests/test_java_server.py, tests/test_ui_e2e.py | T-004, T-008 |
| D-04 | 逻辑时钟与确定性排序收敛（Lamport 推进、时钟偏移免疫） | covered | tests/test_java_core.py, tests/test_win_store.py | T-002, T-003 |
| D-05 | 无主机节点发现与存活管理（UDP HMAC 心跳、TTL 剔除、自托管在线） | covered | tests/test_java_server.py, tests/test_win_sync.py | T-004, T-005 |
| D-06 | 实时推送与幂等合并（push 去重、防循环、无主机互发） | covered | tests/test_cross_lang_cluster.py, tests/test_win_sync.py | T-005, T-009 |
| D-07 | 离线对账与增量补齐（pull 差集、分页 has_more、重连对账） | covered | tests/test_cross_lang_cluster.py, tests/test_win_sync.py | T-005, T-009 |
| D-08 | 文件上传与多源下载队列（原名防撞、多源回退、单设备去重） | covered | tests/test_cross_lang_cluster.py, tests/test_file_transfer.py, tests/test_java_server.py, tests/test_v172.py | T-004, T-006, T-009, T-012 |
| D-09 | 断点续传与原子落盘（Range 206/416、.part 续传、MediaStore IS_PENDING） | covered | tests/test_android_runtime.py, tests/test_file_transfer.py, tests/test_v172.py | T-006, T-007, T-012 |
| D-10 | 文件状态与进度反馈（五态枚举、recv_progress/file_ready、优先队列） | covered | tests/test_file_transfer.py, tests/test_ui_e2e.py, tests/test_v172.py | T-006, T-008, T-012 |
| D-11 | 设备圈配对与群组密钥鉴权（票据/配对码、Cookie/Header、回环豁免边界、冷却） | covered | tests/test_java_server.py, tests/test_ui_e2e.py, tests/test_win_sync.py, tests/test_ui_polish.py | T-004, T-005, T-008, T-011 |
| D-12 | 删除墓碑与收藏同步（墓碑防复活、星标 LWW、不删本地文件） | covered | tests/test_cross_lang_cluster.py, tests/test_win_store.py | T-003, T-009 |
| D-13 | 聊天背景同步与本地兜底（bg_v 比对、跨节点拉取、超限保护） | covered | tests/test_cross_lang_cluster.py, tests/test_win_sync.py | T-005, T-009 |
| D-14 | 安卓原生壳与前台服务（本机自托管加载、NodeService 保活、扫码入圈路由） | covered | tests/test_android_runtime.py, tests/test_v172.py | T-007, T-012 |
| D-15 | 看图预览、搜索与收藏体验（弹簧预览入口、气泡复刻、定位原文） | covered | tests/test_ui_e2e.py, tests/test_web_assets.py, tests/test_ui_polish.py | T-001, T-008, T-011 |
| D-16 | 安全隐私与横切构建检查（密钥不进 UDP/日志、401 覆盖、路径穿越、EXE/APK 签名与资源） | covered | tests/test_cross_lang_cluster.py, tests/test_release_artifacts.py, tests/test_win_sync.py | T-005, T-009, T-010 |

## 二、P0/P1 需求覆盖现状

| 需求 | 状态 | 自动化测试文件 | 负责 任务 |
| :--- | :--- | :--- | :--- |
| R-01 | covered | tests/test_release_artifacts.py, tests/test_web_assets.py | T-001, T-010 |
| R-02 | covered | tests/test_android_runtime.py, tests/test_cross_lang_cluster.py, tests/test_java_server.py | T-004, T-007, T-009 |
| R-03 | covered | tests/test_cross_lang_cluster.py, tests/test_java_server.py, tests/test_win_sync.py | T-004, T-005, T-009 |
| R-04 | covered | tests/test_cross_lang_cluster.py, tests/test_win_sync.py | T-005, T-009 |
| R-05 | covered | tests/test_java_core.py, tests/test_win_store.py | T-002, T-003 |
| R-06 | covered | tests/test_win_store.py | T-003 |
| R-07 | covered | tests/test_cross_lang_cluster.py, tests/test_file_transfer.py, tests/test_v172.py | T-006, T-009, T-012 |
| R-08 | covered | tests/test_android_runtime.py, tests/test_file_transfer.py, tests/test_v172.py | T-006, T-007, T-012 |
| R-09 | covered | tests/test_cross_lang_cluster.py, tests/test_ui_e2e.py, tests/test_win_sync.py | T-005, T-008, T-009 |
| R-10 | covered | tests/test_cross_lang_cluster.py, tests/test_java_core.py, tests/test_win_store.py | T-002, T-003, T-009 |
| R-11 | covered | tests/test_android_runtime.py, tests/test_release_artifacts.py, tests/test_v172.py | T-007, T-010, T-012 |
| R-12 | covered | tests/test_cross_lang_cluster.py, tests/test_win_sync.py | T-005, T-009 |
