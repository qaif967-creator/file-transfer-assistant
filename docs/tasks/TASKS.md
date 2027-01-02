# LinkDrop 开发任务看板（PRD v3.2.0）

- 状态机：`待开发 → 开发中 → 待测试 → 待验收`（测试失败回开发中；`已完成` 只能用户点头后标记）。
- 同一时刻最多 1 个 `开发中`；AI 最高只推进到 `待验收`（`user_approved=false`）。
- 本文件由账本自动生成；机器真账以 `task_state.json` 为准。

| 任务 | 标题 | 里程碑 | 优先级 | 需求 | 状态 | 依赖 | 变更文件 | 测试证据 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| T-001 | 前端静态资源抽取到 web 目录并接入 FastAPI 与双端打包 | M1 | P0 | R-01 | 待验收 | — | 8 个 | task:9/9(exit=0)；related:9/9(exit=0)；full_regression:9/9(exit=0) |
| T-002 | 纯 Java 节点数据核心 LdJson 与 PeerStore（去重合并、墓碑、LWW、Lamport、原子备份） | M2 | P0 | R-05, R-10 | 待验收 | T-001 | 6 个 | task:10/10(exit=0)；related:19/19(exit=0)；full_regression:19/19(exit=0) |
| T-003 | Windows 本地存储升级 peer_sync 合并核心、旧 history.json 迁移与契约接口对齐 | M2 | P0 | R-05, R-06, R-10 | 待验收 | T-002 | 4 个 | task:11/11(exit=0)；related:30/30(exit=0)；full_regression:30/30(exit=0) |
| T-004 | 纯 Java HTTP+WebSocket 节点服务器 PeerHttpServer 与 PeerNodeEngine 接口骨架 | M2 | P0 | R-02, R-03, R-09 | 待验收 | T-002, T-003 | 8 个 | task:9/9(exit=0)；related:39/39(exit=0)；full_regression:39/39(exit=0) |
| T-005 | Windows 实时同步引擎、UDP 安全发现、设备圈配对鉴权与背景共享 | M3 | P0 | R-02, R-03, R-04, R-09, R-12 | 待验收 | T-003, T-004 | 4 个 | task:10/10(exit=0)；related:49/49(exit=0)；full_regression:49/49(exit=0) |
| T-006 | 文件多源拉取、Range 断点续传、原子落盘与单设备去重优先队列（Windows 与 Java 双实现） | M3 | P0 | R-07, R-08 | 待验收 | T-004, T-005 | 6 个 | task:9/9(exit=0)；related:58/58(exit=0)；full_regression:58/58(exit=0) |
| T-007 | 安卓原生运行时 AndroidNodeRuntime、前台服务 NodeService 与 MainActivity 自托管集成 | M3 | P1 | R-02, R-08, R-11 | 待验收 | T-006 | 6 个 | task:7/7(exit=0)；related:65/65(exit=0)；full_regression:65/65(exit=0) |
| T-008 | 前端我的设备圈邀请面板、配对流程、节点在线状态与文件状态展示 + Playwright E2E | M3 | P1 | R-03, R-07, R-09 | 待验收 | T-007 | 5 个 | task:7/7(exit=0)；related:72/72(exit=0)；full_regression:72/72(exit=0) |
| T-009 | 跨语言三节点（1 Windows + 2 JVM Java 节点）无主机集群真实端到端集成测试 | M4 | P0 | R-02, R-03, R-04, R-07, R-09, R-10 | 待验收 | T-008 | 3 个 | task:8/8(exit=0)；related:80/80(exit=0)；full_regression:80/80(exit=0) |
| T-010 | 版本号统一 1.7.0、打包签名 EXE 与 APK、核验包内 web 资源与证书并跑全量回归 | M4 | P0 | R-01, R-11 | 待验收 | T-009 | 4 个 | task:5/5(exit=0)；related:85/85(exit=0)；full_regression:85/85(exit=0) |

| T-001 | 前端静态资源抽取到 web 目录并接入 FastAPI 与双端打包 | M1 | P0 | R-01 | 待验收 | — | 8 个 | task:9/9(exit=0)；related:9/9(exit=0)；full_regression:9/9(exit=0) |
| T-002 | 纯 Java 节点数据核心 LdJson 与 PeerStore（去重合并、墓碑、LWW、Lamport、原子备份） | M2 | P0 | R-05, R-10 | 待验收 | T-001 | 6 个 | task:10/10(exit=0)；related:19/19(exit=0)；full_regression:19/19(exit=0) |
| T-003 | Windows 本地存储升级 peer_sync 合并核心、旧 history.json 迁移与契约接口对齐 | M2 | P0 | R-05, R-06, R-10 | 待验收 | T-002 | 4 个 | task:11/11(exit=0)；related:30/30(exit=0)；full_regression:30/30(exit=0) |
| T-004 | 纯 Java HTTP+WebSocket 节点服务器 PeerHttpServer 与 PeerNodeEngine 接口骨架 | M2 | P0 | R-02, R-03, R-09 | 待验收 | T-002, T-003 | 8 个 | task:9/9(exit=0)；related:39/39(exit=0)；full_regression:39/39(exit=0) |
| T-005 | Windows 实时同步引擎、UDP 安全发现、设备圈配对鉴权与背景共享 | M3 | P0 | R-02, R-03, R-04, R-09, R-12 | 待验收 | T-003, T-004 | 4 个 | task:10/10(exit=0)；related:49/49(exit=0)；full_regression:49/49(exit=0) |
| T-006 | 文件多源拉取、Range 断点续传、原子落盘与单设备去重优先队列（Windows 与 Java 双实现） | M3 | P0 | R-07, R-08 | 待验收 | T-004, T-005 | 6 个 | task:9/9(exit=0)；related:58/58(exit=0)；full_regression:58/58(exit=0) |
| T-007 | 安卓原生运行时 AndroidNodeRuntime、前台服务 NodeService 与 MainActivity 自托管集成 | M3 | P1 | R-02, R-08, R-11 | 待验收 | T-006 | 6 个 | task:7/7(exit=0)；related:65/65(exit=0)；full_regression:65/65(exit=0) |
| T-008 | 前端我的设备圈邀请面板、配对流程、节点在线状态与文件状态展示 + Playwright E2E | M3 | P1 | R-03, R-07, R-09 | 待验收 | T-007 | 5 个 | task:7/7(exit=0)；related:72/72(exit=0)；full_regression:72/72(exit=0) |
| T-009 | 跨语言三节点（1 Windows + 2 JVM Java 节点）无主机集群真实端到端集成测试 | M4 | P0 | R-02, R-03, R-04, R-07, R-09, R-10 | 待验收 | T-008 | 3 个 | task:8/8(exit=0)；related:80/80(exit=0)；full_regression:80/80(exit=0) |
| T-010 | 版本号统一 1.7.0、打包签名 EXE 与 APK、核验包内 web 资源与证书并跑全量回归 | M4 | P0 | R-01, R-11 | 待验收 | T-009 | 4 个 | task:5/5(exit=0)；related:85/85(exit=0)；full_regression:85/85(exit=0) |
| T-011 | v1.7.1 体验整改：看图 chrome 过渡、设备圈面板重排、搜索收藏单时间、复制粘贴闭环、设备弹窗精简与 1.7.1 打包 | M4 | P0 | R-01, R-03, R-09 | 待验收 | T-010 | 20 个 | task:27/27(exit=0)；related:85/85(exit=0)；full_regression:93/93(exit=0) |
| T-012 | v1.7.3 文件传输回归秒到直存 + 手机版本自检无限刷新修复（原生单一下载器写公共目录、去状态噪音、401/404 误判、上线即补、电脑托盘常驻） | M4 | P0 | R-07, R-08, R-11 | 待验收 | T-011 | 26 个 | task:44/44(exit=0)；related:100/100(exit=0)；full_regression:100/100(exit=0) |

## 任务详情（验收标准与绑定用例）

### T-001 前端静态资源抽取到 web 目录并接入 FastAPI 与双端打包
- 当前状态：待验收（user_approved=False）
- 关联需求：R-01；AC：AC-01, AC-02
- 改前必读：app.py, 文件传输助手.spec, build_apk.sh, docs/prd/04_Tech_Architecture_Stack.md
- 允许修改：web/index.html, web/app.css, web/app.js, app.py, 文件传输助手.spec, build_apk.sh, tests/_runner.py, tests/test_web_assets.py
- 修改说明：从 app.py 抽离 index.html/app.css/app.js 到 web/ 并外链引用；FastAPI 提供 / 与 /static/{filename} 白名单静态服务（防路径穿越）；支持 LINKDROP_DATA_DIR/LINKDROP_PORT/LINKDROP_SERVER_ONLY 环境隔离；spec 与 build_apk.sh 纳入 web 资源打包
- 关联影响检查：关联模块影响检查：默认首页仍返回完整聊天 DOM（chatBox/msgInput 等 id 保留）；原 CSS/JS 内容逐字抽出未改逻辑，node --check 通过；/api/history 与 WS 未改动；新增环境变量不设时默认值与原行为完全一致。
- 变更清单：web/index.html, web/app.css, web/app.js, app.py, 文件传输助手.spec, build_apk.sh, tests/_runner.py, tests/test_web_assets.py
  - [unit] `tests/test_web_assets.py`：T001_extract_files_exist_non_empty, T001_css_js_split_complete, T001_node_syntax_check_ok
  - [integration] `tests/test_web_assets.py`：T001_index_html_served_200, T001_static_css_js_200_mime, T001_static_traversal_404, T001_missing_static_404
  - [static] `tests/test_web_assets.py`：T001_spec_and_apk_script_pack_web, T001_index_no_inline_megabyte_script

### T-002 纯 Java 节点数据核心 LdJson 与 PeerStore（去重合并、墓碑、LWW、Lamport、原子备份）
- 当前状态：待验收（user_approved=False）
- 关联需求：R-05, R-10；AC：AC-09, AC-10, AC-19, AC-20
- 改前必读：docs/prd/05_Data_API_Tool_Contracts.md, docs/prd/02_Business_Flow_Functional_Spec.md, web/index.html, web/app.js, web/app.css
- 允许修改：android/src/com/filetransfer/node/LdJson.java, android/src/com/filetransfer/node/PeerStore.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java, tests/java/NodeCoreTestMain.java, tests/test_java_core.py, tests/_runner.py
- 修改说明：新增纯 Java 节点核心 LdJson(JSON 编解码)、NodeUtil(HMAC/SHA256/Base64/原子写入.bak/图片尺寸)、PeerStore(G-Set 去重、墓碑防复活、星标 LWW、Lamport 时钟与 (lamport,id) 排序、旧记录迁移、双坏拒写)、NodeFileAdapter 接口，并配 JVM 测试与 android.jar 兼容编译测试
- 关联影响检查：关联模块影响检查：全部位于新包 com.filetransfer.node 与 tests/ 下，不改动 app.py、web/、MainActivity 等现有运行路径；严格 Java 8 语法且通过 -bootclasspath android.jar 编译验证，可安全被 build_apk.sh 编译进 APK。
- 变更清单：android/src/com/filetransfer/node/LdJson.java, android/src/com/filetransfer/node/PeerStore.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java, tests/java/NodeCoreTestMain.java, tests/test_java_core.py
  - [unit] `tests/test_java_core.py`：T002_ldjson_roundtrip_unicode_escape, T002_ldjson_reject_truncated, T002_peerstore_dedup_idempotent, T002_tombstone_blocks_late_msg, T002_star_lww_by_star_ts, T002_lamport_order_deterministic_under_skew, T002_lamport_advances_after_remote_50, T002_bak_fallback_and_double_corrupt_refuse, T002_legacy_migration_fields_filled, T002_android_bootclasspath_compile_clean

### T-003 Windows 本地存储升级 peer_sync 合并核心、旧 history.json 迁移与契约接口对齐
- 当前状态：待验收（user_approved=False）
- 关联需求：R-05, R-06, R-10；AC：AC-11, AC-12, AC-19, AC-20
- 改前必读：app.py, .gitignore, docs/prd/05_Data_API_Tool_Contracts.md, web/index.html, web/app.js, web/app.css, android/src/com/filetransfer/node/LdJson.java, android/src/com/filetransfer/node/PeerStore.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java
- 允许修改：peer_sync.py, app.py, .gitignore, tests/test_win_store.py, tests/_runner.py
- 修改说明：新增 peer_sync.py（NodeConfig 设备圈密钥/票据/配对码/Lamport 持久化 + HistoryStore 去重并集/墓碑/星标LWW/旧history迁移/.bak回退/双坏拒写/文件映射），app.py 接入存储与 role=peer 信息接口及同步钩子，.gitignore 纳入节点私有文件
- 关联影响检查：关联模块影响检查：保留 load_history/save_history/append_message 兼容包装；上传、文字、星标、删除、清空、WS 全部改走 HistoryStore 且广播字段向后兼容并附带 lamport/origin_id/star_ts；默认 / 首页与看图/搜索/收藏逻辑未变；clear/delete 绝不删除 ReceivedFiles 文件。
- 变更清单：peer_sync.py, app.py, .gitignore, tests/test_win_store.py
  - [python_unit] `tests/test_win_store.py`：T003_config_generated_stable, T003_migrate_60_legacy_preserves_ids_and_fills_fields, T003_bak_fallback_on_corrupt_main, T003_double_corrupt_refuses_write, T003_lamport_order_and_clock_advance, T003_tombstone_no_resurrect_and_keeps_disk_file, T003_star_lww_sync_merge
  - [integration] `tests/test_win_store.py`：T003_api_info_peer_fields, T003_api_text_and_history_sorted, T003_api_star_and_delete_broadcast_tombstone, T003_delete_batch_and_clear_keep_files

### T-004 纯 Java HTTP+WebSocket 节点服务器 PeerHttpServer 与 PeerNodeEngine 接口骨架
- 当前状态：待验收（user_approved=False）
- 关联需求：R-02, R-03, R-09；AC：AC-03, AC-17, AC-18
- 改前必读：docs/prd/05_Data_API_Tool_Contracts.md, peer_sync.py, web/index.html, web/app.js, web/app.css, android/src/com/filetransfer/node/LdJson.java, android/src/com/filetransfer/node/PeerStore.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java, android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/node/PeerNodeEngine.java
- 允许修改：android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/node/PeerNodeEngine.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java, tests/java/NodeServerTestMain.java, tests/test_java_server.py, tests/_runner.py, tests/test_java_core.py
- 修改说明：实现纯 Java 节点 HTTP+WebSocket 服务器 PeerHttpServer（自定义非贪婪 RewindInputStream 流式 multipart、Range 206/416、RFC6455 WS、群组密钥/回环鉴权、配对限流冷却、zxing SVG 二维码、背景接口）与 PeerNodeEngine（节点配置、票据/6位码、push/pull 双向收敛、15s对账、UDP HMAC 心跳、多源文件拉取与续传、背景同步）；同步修正 test_java_core.py 编译类路径加入 zxing-core.jar
- 关联影响检查：关联模块影响检查：首次全量回归捕获到 node/ 新增 ZXing 依赖导致 T-002 编译失败（已如实记录测试失败后回开发中修复）；修正 test_java_core 类路径后重跑全套测试。代码均在 node 包与 tests/ 下，不影响 Windows 运行。
- 变更清单：android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/node/PeerNodeEngine.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java, tests/java/NodeServerTestMain.java, tests/test_java_server.py, tests/test_java_core.py, tests/_runner.py
  - [integration] `tests/test_java_server.py`：T004_java_server_binds_and_serves_index_and_static, T004_java_api_info_peer_platform_android, T004_java_ws_text_save_and_broadcast, T004_java_upload_multipart_and_serve_file, T004_java_sync_push_pull_and_dedup, T004_java_pair_ticket_and_code_flow, T004_java_non_loopback_401_without_key_and_200_with_key, T004_java_range_206_and_416, T004_java_android_bootclasspath_compile_clean

### T-005 Windows 实时同步引擎、UDP 安全发现、设备圈配对鉴权与背景共享
- 当前状态：待验收（user_approved=False）
- 关联需求：R-02, R-03, R-04, R-09, R-12；AC：AC-04, AC-05, AC-06, AC-07, AC-08, AC-17, AC-18, AC-23, AC-24
- 改前必读：app.py, docs/prd/06_Security_Risk_Control_Fallback.md, peer_sync.py, web/index.html, web/app.js, web/app.css, android/src/com/filetransfer/node/LdJson.java, android/src/com/filetransfer/node/PeerStore.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java, android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/node/PeerNodeEngine.java
- 允许修改：peer_sync.py, app.py, tests/test_win_sync.py, tests/_runner.py
- 修改说明：peer_sync.py 增加 PairGuard 配对限流冷却、UDP HMAC 心跳收发与过滤、SyncEngine（http.client 直连 push/pull 双向对账、15s定时与启动即时对账、墓碑与星标实时同步、入圈合并与换密钥、背景版本同步）；app.py 接入群组密钥 HTTP 中间件、WS 鉴权与同源检查、/api/pair、/api/sync/*、/api/node/status、背景与 qrcode 接口、显式 Range 206/416 与 WS/HTTP 在线设备合并
- 关联影响检查：关联模块影响检查：T-003 全部 11 项测试回归通过；回环请求不受鉴权拦截，pywebview 与安卓本机自托管加载不受影响；非回环静态壳放行以便配对页加载但 API/WS/文件均强制 401；密钥不进 UDP 包；删除/清空只同步墓碑不动 ReceivedFiles。
- 变更清单：peer_sync.py, app.py, tests/test_win_sync.py, tests/_runner.py
  - [integration] `tests/test_win_sync.py`：T005_three_node_push_pull_converge, T005_node_down_remaining_two_keep_syncing, T005_offline_30_msgs_2_deleted_catchup_exact, T005_duplicate_and_ring_push_no_loop_no_dup, T005_pair_by_ticket_and_6digit_code_and_cookie, T005_non_loopback_unauthorized_401_all_endpoints, T005_pair_wrong_code_cooldown_after_limit, T005_pair_expired_ticket_401, T005_udp_beacon_no_group_key_and_hmac_filter, T005_background_sync_between_nodes_and_oversize_rejected

### T-006 文件多源拉取、Range 断点续传、原子落盘与单设备去重优先队列（Windows 与 Java 双实现）
- 当前状态：待验收（user_approved=False）
- 关联需求：R-07, R-08；AC：AC-13, AC-14, AC-15, AC-16, AC-22
- 改前必读：app.py, peer_sync.py, web/index.html, web/app.js, web/app.css, android/src/com/filetransfer/node/LdJson.java, android/src/com/filetransfer/node/PeerStore.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java, android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/node/PeerNodeEngine.java
- 允许修改：peer_sync.py, app.py, android/src/com/filetransfer/node/PeerNodeEngine.java, android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/node/NodeFileAdapter.java, tests/java/NodeTransferTestMain.java, tests/test_file_transfer.py, tests/_runner.py, tests/java/NodeServerTestMain.java
- 修改说明：实现 Windows FileDownloadManager（独立手动优先通道+2后台线程、file_id 代次与执行锁去重、origin优先多源回退、.part Range 206续传与read1流式、大小校验后os.replace原子发布、五态强校验与waiting_peer/failed分流重试）并接入 app.py /api/file_fetch、/api/file_states 与按需拉取；Java PeerNodeEngine 同步升级为纯Socket精确Content-Length/Range下载与独立 fileHighExecutor 优先通道及file_id锁；MockPeer 测试覆盖双端真实网络行为
- 关联影响检查：关联模块影响检查：上传接口同名防撞与已落盘映射 node_files.json 保持兼容；删除/清理记录不删本地文件；Range 206/416 与既有非Range 200/附件下载头兼容；手动点击下载不清除旧文件；节点离线不阻塞本地发消息。
- 变更清单：peer_sync.py, app.py, android/src/com/filetransfer/node/PeerNodeEngine.java, android/src/com/filetransfer/node/PeerHttpServer.java, tests/java/NodeServerTestMain.java, tests/test_file_transfer.py
  - [integration] `tests/test_file_transfer.py`：T006_win_multi_source_fallback_when_origin_offline, T006_win_download_dedup_same_file_id_5_times, T006_win_range_resume_from_half_part, T006_win_atomic_part_no_partial_final_file, T006_win_priority_user_tap_first, T006_java_range_resume_from_half_part, T006_java_multi_source_fallback, T006_java_download_dedup_and_priority, T006_state_enum_all_valid_and_failed_after_retries

### T-007 安卓原生运行时 AndroidNodeRuntime、前台服务 NodeService 与 MainActivity 自托管集成
- 当前状态：待验收（user_approved=False）
- 关联需求：R-02, R-08, R-11；AC：AC-03, AC-16, AC-21, AC-22
- 改前必读：android/src/com/filetransfer/app/MainActivity.java, android/AndroidManifest.xml, build_apk.sh, peer_sync.py, web/index.html, web/app.js, web/app.css, android/src/com/filetransfer/node/LdJson.java, android/src/com/filetransfer/node/PeerStore.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java, android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/node/PeerNodeEngine.java
- 允许修改：android/src/com/filetransfer/app/AndroidNodeRuntime.java, android/src/com/filetransfer/app/NodeService.java, android/src/com/filetransfer/app/MainActivity.java, android/AndroidManifest.xml, build_apk.sh, tests/test_android_runtime.py, tests/_runner.py, tests/java/NodeJoinMain.java
- 修改说明：新增 AndroidNodeRuntime（实现 NodeFileAdapter 私有缓存/资产 assets/web 页面读取/file_id URI映射持久化/邀请JSON与LDGROUP与链接解析入圈/MulticastLock）与 NodeService 前台服务（dataSync 常驻低扰通知、START_STICKY、不对外导出）；AndroidManifest 升 versionCode=41/versionName=1.7.0 并补齐前台服务权限；MainActivity 默认启动本机节点加载127.0.0.1、Bridge新增4方法且保留全部旧方法、扫码邀请走加圈不调loadServer
- 关联影响检查：关联模块影响检查：全部原 Bridge 方法与下载落盘 MediaStore IS_PENDING 流程保留（默认 KEY_SERVER 指向本机 127.0.0.1 节点故 receiveFile/hasPublic 自动改从本机取）；旧 http 连接码扫码兼容逻辑保留；清单 allowBackup/cleartext/权限原有项未删；用真实 aapt2 link + javac(android.jar) + d8 验证所有源码编译与 DEX 打包通过；纯 JVM 无 android.jar 运行验证节点核心零安卓依赖。
- 变更清单：android/src/com/filetransfer/app/AndroidNodeRuntime.java, android/src/com/filetransfer/app/NodeService.java, android/src/com/filetransfer/app/MainActivity.java, android/AndroidManifest.xml, tests/test_android_runtime.py, tests/java/NodeJoinMain.java
  - [static] `tests/test_android_runtime.py`：T007_manifest_version_41_and_permissions_and_service, T007_manifest_service_not_exported_dataSync, T007_bridge_new_methods_present_and_old_kept, T007_mainactivity_default_local_self_host_load, T007_qr_invite_json_routed_to_pair_not_loadServer, T007_all_java_sources_compile_with_android_jar_and_d8
  - [python_unit] `tests/test_android_runtime.py`：T007_node_core_standalone_without_android_framework_on_jvm

### T-008 前端我的设备圈邀请面板、配对流程、节点在线状态与文件状态展示 + Playwright E2E
- 当前状态：待验收（user_approved=False）
- 关联需求：R-03, R-07, R-09；AC：AC-05, AC-17
- 改前必读：app.py, peer_sync.py, web/index.html, web/app.js, web/app.css, android/src/com/filetransfer/node/LdJson.java, android/src/com/filetransfer/node/PeerStore.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java, android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/node/PeerNodeEngine.java, android/src/com/filetransfer/app/AndroidNodeRuntime.java, android/src/com/filetransfer/app/NodeService.java
- 允许修改：web/index.html, web/app.js, web/app.css, app.py, tests/test_ui_e2e.py, tests/_runner.py
- 修改说明：web/index.html/app.css/app.js 增加我的设备圈邀请面板（二维码/6位配对码/复制/刷新/扫码加入/更换圈密钥二次确认）、加入设备圈弹窗与远程401自动配对换HttpOnly Cookie流程、URL票据清理、moreMenu 邀请/加入两项、handleBack 新弹窗分支、WS file_state/recv_progress/file_ready/sync_batch 处理与文件微文案、单机在线文案与Lamport顺序插入；app.py 增加本机换密钥接口；配套 7 项真实 Chrome E2E
- 关联影响检查：关联模块影响检查：保留 qrModal/qrImg/qrRetry/lanUrl id 与原 openModal/closeModal/copyText/askConfirm 机制；搜索、收藏、看图入口及弹簧动画保护未改（E2E 实点验证通过）；msgInput 在 chatBox 外后台同步不重建不丢草稿；非回环未配对访问 API 仍由中间件返回 401，静态壳放行仅供配对页；100% 进度帧不覆盖已存状态（真实 E2E 捕获并修复）；桌面/手机宽度截图人工自查通过。
- 变更清单：web/index.html, web/app.js, web/app.css, app.py, tests/test_ui_e2e.py
  - [e2e] `tests/test_ui_e2e.py`：T008_e2e_chat_page_loads_static_and_history, T008_e2e_ws_send_text_renders_bubble_and_input_draft_kept, T008_e2e_invite_modal_shows_qr_and_6digit_code, T008_e2e_join_group_success_and_invalid_code_toast, T008_e2e_remote_unpaired_401_opens_pair_dialog_then_cookie_allows, T008_e2e_search_fav_and_image_viewer_entry_preserved, T008_e2e_file_status_hints_render_and_no_console_errors

### T-009 跨语言三节点（1 Windows + 2 JVM Java 节点）无主机集群真实端到端集成测试
- 当前状态：待验收（user_approved=False）
- 关联需求：R-02, R-03, R-04, R-07, R-09, R-10；AC：AC-03, AC-04, AC-05, AC-06, AC-07, AC-08, AC-13, AC-18, AC-19, AC-20, AC-23
- 改前必读：app.py, peer_sync.py, web/index.html, web/app.js, web/app.css, android/src/com/filetransfer/node/LdJson.java, android/src/com/filetransfer/node/PeerStore.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java, android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/node/PeerNodeEngine.java, android/src/com/filetransfer/app/AndroidNodeRuntime.java, android/src/com/filetransfer/app/NodeService.java
- 允许修改：tests/cluster/ClusterNodeMain.java, tests/test_cross_lang_cluster.py, peer_sync.py, app.py, android/src/com/filetransfer/node/PeerNodeEngine.java, android/src/com/filetransfer/node/PeerHttpServer.java, tests/_runner.py
- 修改说明：编写 ClusterNodeMain 独立JVM集群启动器与 test_cross_lang_cluster.py 8项跨语言真实进程E2E：覆盖1Win+2Java并发30条收敛与顺序一致、杀源节点后剩余两端实时续传、Java离线30条删3条自动对账补齐与墓碑同步、双向跨语言文件上传自动落盘字节一致、源离线后从副本节点多源拉取、跨密钥非回环401与UDP隔离、星标LWW与聊天背景双向同步
- 关联影响检查：关联模块影响检查：未改动生产业务代码（仅复用并增加测试启动器及 _runner JavaNodeProc clean=False 选项），跨语言协议字段在 FastAPI 与 Java PeerHttpServer 间实跑互通；所有进程测试结束关闭 stdin 退出无孤儿进程，全部在独立临时目录执行不碰桌面真实数据。
- 变更清单：tests/cluster/ClusterNodeMain.java, tests/test_cross_lang_cluster.py, tests/_runner.py
  - [integration] `tests/test_cross_lang_cluster.py`：T009_cluster_1py_2java_all_converge_ids_and_order, T009_cluster_kill_origin_remaining_py_and_java_keep_sync, T009_cluster_java_offline_catchup_messages_and_tombstones, T009_cluster_java_sends_text_and_file_py_receives_and_downloads, T009_cluster_py_sends_file_java_downloads_bytes_exact, T009_cluster_multi_source_after_origin_leaves, T009_cluster_cross_key_isolation_and_nonloopback_401, T009_cluster_star_lww_and_background_converge

### T-010 版本号统一 1.7.0、打包签名 EXE 与 APK、核验包内 web 资源与证书并跑全量回归
- 当前状态：待验收（user_approved=False）
- 关联需求：R-01, R-11；AC：AC-02, AC-21
- 改前必读：app.py, 文件传输助手.spec, build_apk.sh, android/AndroidManifest.xml, peer_sync.py, web/index.html, web/app.js, web/app.css, android/src/com/filetransfer/node/LdJson.java, android/src/com/filetransfer/node/PeerStore.java, android/src/com/filetransfer/node/NodeFileAdapter.java, android/src/com/filetransfer/node/NodeUtil.java, android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/node/PeerNodeEngine.java, android/src/com/filetransfer/app/AndroidNodeRuntime.java, android/src/com/filetransfer/app/NodeService.java
- 允许修改：app.py, 文件传输助手.spec, build_apk.sh, web/app.js, web/index.html, tests/test_release_artifacts.py, tests/_runner.py
- 修改说明：版本号 APP_VERSION 与 PAGE_VERSION 统一 1.7.0（避免版本自检刷新循环），PyInstaller spec 输出 LinkDrop_v1.7.0_Windows 并打包 web/，build_apk.sh 默认输出 LinkDrop_v1.7.0_Android.apk；test_release_artifacts.py 真实 PyInstaller 打 EXE 与 bash 签名打 APK、核验 EXE 归档含 web 与隔离启动 HTTP/WS、桌面真实 history.json 只读副本迁移演练且原文件哈希不变、apksigner 证书指纹与线上 v1.6.7 一致、aapt2 版本号、APK 含 assets/web 且 DEX 含节点类，并校验16域与12需求全 covered（修正账本助手在每次保存时同步重算矩阵状态）
- 关联影响检查：关联模块影响检查：版本号前后端一致不触发刷新循环；release.yml 通配符兼容；签名口令仅从环境变量传入不入库；桌面真实 history.json 全程只读且 SHA-256 未变；手机签名证书与线上 v1.6.7 相同支持覆盖安装。
- 变更清单：app.py, 文件传输助手.spec, web/app.js, tests/test_release_artifacts.py
  - [static] `tests/test_release_artifacts.py`：T010_versions_aligned_1_7_0, T010_spec_hiddenimports_and_web_datas, T010_test_matrix_all_covered
  - [integration] `tests/test_release_artifacts.py`：T010_exe_built_contains_web_and_starts_serves_chat, T010_apk_built_signed_cert_match_version_41_contains_assets_web


## v1.7.1 任务详情

### T-011 v1.7.1 体验整改：看图 chrome 过渡、设备圈面板重排、搜索收藏单时间、复制粘贴闭环、设备弹窗精简与 1.7.1 打包
- 当前状态：待验收（user_approved=False）
- 关联需求：R-01, R-03, R-09；AC：AC-01, AC-05, AC-17
- 改前必读：web/app.js, web/app.css, web/index.html, app.py, tests/test_ui_e2e.py, tests/test_release_artifacts.py, docs/prd/03_Page_Interaction_DualPlatform_Spec.md
- 允许修改：web/app.js, web/app.css, web/index.html, app.py, 文件传输助手.spec, build_apk.sh, android/AndroidManifest.xml, tests/test_ui_polish.py, tests/test_ui_e2e.py, tests/test_release_artifacts.py, tests/test_android_runtime.py, tests/test_web_assets.py, tests/_runner.py, docs/prd/*.md, docs/prd/00_manifest.json, docs/tasks/**
- 修改说明：按用户确认的 v1.7.1 方案修改：①看图顶栏/输入栏改为 200ms 淡出+轻微位移，关闭在飞行结束前 180ms 淡入归位，不再瞬切；②设备圈面板重排为标题+×、居中二维码、设备名·IP:端口、大号配对码、双主按钮与两个小文字链接，手机图标=扫一扫、电脑=二维码，moreMenu 去掉重复邀请/加入；③搜索/收藏分隔条只显示日期星期、气泡 meta 只显示设备名·HH:MM；④图片与文件共用一个「复制」（后端一个 DataObject 同时写 CF_HDROP 与位图），去掉各菜单重复的「多选」；⑤新增 read_clipboard_files 与 POST /api/import_local，电脑聊天框 Ctrl+V/右键粘贴优先导入剪贴板文件；⑥在线数 1 台显示「1台」，设备弹窗改标题「设备」无副标题、仅本机标、底部改名一行；⑦版本统一 1.7.1（versionCode 42），spec/build_apk 输出 v1.7.1 包名；PRD 升 3.1.0。
- 关联影响检查：关联模块影响检查：/api/upload 抽出的 build_file_message 与原消息字段完全一致（id/type/saved_name/file_id/nw/nh/rel_path 均保留），test_win_store 上传/删除测试通过；原 /api/clipboard_image 与 read_clipboard_image/copy_image 方法保留未删，仅菜单不再调用 copy_image；moreMenu 仅去两项，背景与清空逻辑未变；top-fade/jump-bottom/search-head 的 opacity transition 单独配置，不破坏回到底部 transform 过渡；qrBtn 手机仍为扫一扫图标、电脑为二维码图标；桌面 v1.7.0 运行实例与桌面真实 history.json 未触碰，所有测试在隔离临时目录运行；APK versionCode=42 与旧证书一致可覆盖安装。
- 变更清单：android/AndroidManifest.xml, app.py, build_apk.sh, 文件传输助手.spec, web/app.js, web/app.css, web/index.html, tests/test_android_runtime.py, tests/test_release_artifacts.py, tests/test_ui_e2e.py, tests/test_ui_polish.py, docs/prd/00_INDEX.md, docs/prd/00_manifest.json, docs/prd/01_Product_Charter_PRD_Overview.md, docs/prd/02_Business_Flow_Functional_Spec.md, docs/prd/03_Page_Interaction_DualPlatform_Spec.md, docs/prd/04_Tech_Architecture_Stack.md, docs/prd/05_Data_API_Tool_Contracts.md, docs/prd/06_Security_Risk_Control_Fallback.md, docs/prd/07_Acceptance_Spec_RedLines.md
  - [e2e] `tests/test_ui_polish.py`：T011_e2e_viewer_chrome_fades_and_restores_smoothly, T011_e2e_device_circle_panel_layout_and_more_menu_clean, T011_e2e_search_and_fav_show_time_once_minimal, T011_e2e_copy_menu_merged_and_multiselect_removed, T011_e2e_device_modal_minimal_and_count_1tai
  - [integration] `tests/test_ui_polish.py`：T011_import_local_creates_messages_and_copies_bytes, T011_import_local_rejects_missing_dir_and_empty_paths
  - [static] `tests/test_ui_polish.py`：T011_copy_and_menu_static_structure
  - [e2e] `tests/test_ui_e2e.py`：T008_e2e_invite_modal_shows_qr_and_6digit_code, T008_e2e_join_group_success_and_invalid_code_toast, T008_e2e_search_fav_and_image_viewer_entry_preserved
  - [static] `tests/test_release_artifacts.py`：T010_versions_aligned_1_7_0, T010_spec_hiddenimports_and_web_datas, T010_test_matrix_all_covered
  - [integration] `tests/test_release_artifacts.py`：T010_exe_built_contains_web_and_starts_serves_chat, T010_apk_built_signed_cert_match_version_41_contains_assets_web
  - [static] `tests/test_android_runtime.py`：T007_manifest_version_41_and_permissions_and_service

## v1.7.2 任务详情

### T-012 v1.7.3 文件传输回归秒到直存 + 手机版本自检无限刷新修复：安卓原生单一下载器写公共目录、去状态噪音、401/404 误判修复、上线即补与电脑托盘常驻
- 当前状态：待验收（user_approved=False）
- 关联需求：R-07, R-08, R-11；AC：AC-13, AC-15, AC-16, AC-21
- 改前必读：android/src/com/filetransfer/node/PeerNodeEngine.java, android/src/com/filetransfer/app/AndroidNodeRuntime.java, android/src/com/filetransfer/app/MainActivity.java, android/src/com/filetransfer/app/PublicStore.java, web/app.js, app.py, tests/test_file_transfer.py
- 允许修改：android/AndroidManifest.xml, android/src/com/filetransfer/app/PublicStore.java, android/src/com/filetransfer/app/AndroidNodeRuntime.java, android/src/com/filetransfer/app/MainActivity.java, android/src/com/filetransfer/node/PeerNodeEngine.java, web/app.js, app.py, build_apk.sh, 文件传输助手.spec, tests/test_v172.py, tests/test_file_transfer.py, tests/test_ui_e2e.py, tests/test_android_runtime.py, tests/test_release_artifacts.py, tests/_runner.py, docs/prd/*.md, docs/prd/00_manifest.json, docs/tasks/**
- 修改说明：按用户确认方案修复“越改越难用/发不出去”：①新增 PublicStore，Java 节点下载完成后立即用 MediaStore 原子写入 Pictures/LinkDrop 或 Download/LinkDrop，onFileReady 不再空实现；②网页 maybeAutoReceive 在安卓上停用，只保留 Java 原生单一下载器，消除两套下载器抢进度导致的卡 97%；③401/403/404 改为 code=3 明确“文件不可用”，不再误报“源设备不在附近”；后台下载线程池改 2 并发、读超时 15s、补 416/已完整 .part 的原子收尾；④收到 peer push/心跳上线立即 retryWaitingFilesNow，App 启动自动补拉最近 10 个缺失文件；⑤UI 去掉接收中/不在附近/已存本地/已存相册全部小字与普通文件进度条，只有 failed 显示一条重试；⑥未就绪文件点击改走 Android.requestFile 原生队列，完成后 file_ready 自动打开；⑦Windows 关窗最小化到系统托盘（NotifyIcon），后台继续同步，二次启动唤起已隐藏窗口；⑧首启引导忽略电池优化；⑨版本统一 1.7.2 / versionCode 43，PRD 升 3.2.0。
- 关联影响检查：关联模块影响检查：/api/upload 与消息字段未变；Windows/Java 文件状态枚举与 /api/file_states 契约未变，仅错误归类和重试策略调整；test_file_transfer 全部 T006 12 项通过（含 Range 续传、多源回退、优先级、去重）；test_ui_e2e 7 项通过（含设备圈/看图/搜索）；PublicStore 复用 MainActivity 的 filetransfer/received_map 映射，旧版已下载的私有文件在点击时也能补导出；桌面真实 history.json 与用户文件未触碰；网页普通文件不再显示进度，>200MB 超大文件仍保留最小反馈，未删除任何用户数据。
- 变更清单：android/AndroidManifest.xml, android/src/com/filetransfer/app/PublicStore.java, android/src/com/filetransfer/app/AndroidNodeRuntime.java, android/src/com/filetransfer/app/MainActivity.java, android/src/com/filetransfer/node/PeerNodeEngine.java, web/app.js, app.py, build_apk.sh, 文件传输助手.spec, tests/test_v172.py, tests/test_file_transfer.py, tests/test_ui_e2e.py, tests/test_android_runtime.py, tests/test_release_artifacts.py, docs/prd/00_INDEX.md, docs/prd/00_manifest.json, docs/prd/01_Product_Charter_PRD_Overview.md, docs/prd/02_Business_Flow_Functional_Spec.md, docs/prd/03_Page_Interaction_DualPlatform_Spec.md, docs/prd/04_Tech_Architecture_Stack.md, docs/prd/05_Data_API_Tool_Contracts.md, docs/prd/06_Security_Risk_Control_Fallback.md, docs/prd/07_Acceptance_Spec_RedLines.md
  - [integration] `tests/test_file_transfer.py`：T012_java_401_404_never_reports_waiting_peer, T012_java_retries_waiting_file_when_peer_comes_online
  - [static] `tests/test_file_transfer.py`：T012_java_single_native_downloader_static
  - [e2e] `tests/test_v172.py`：T012_e2e_android_native_single_downloader_and_no_noise, T012_e2e_waiting_peer_stays_visually_clean
  - [static] `tests/test_v172.py`：T012_static_public_export_and_single_downloader
  - [e2e] `tests/test_ui_e2e.py`：T008_e2e_file_status_hints_render_and_no_console_errors
  - [static] `tests/test_android_runtime.py`：T007_manifest_version_41_and_permissions_and_service
  - [static] `tests/test_release_artifacts.py`：T010_versions_aligned_1_7_0, T010_spec_hiddenimports_and_web_datas, T010_test_matrix_all_covered
  - [integration] `tests/test_release_artifacts.py`：T010_exe_built_contains_web_and_starts_serves_chat, T010_apk_built_signed_cert_match_version_41_contains_assets_web

## v1.7.4 任务详情

### T-013 v1.7.4 一次配对永久记住自动重连 + 双滴品牌图标与品牌绿替换
- 当前状态：已完成（user_approved=True，用户回复「欧克」验收）
- 关联需求：R-09, R-11, R-01；AC：AC-17, AC-18, AC-21, AC-22, AC-01, AC-02
- 改前必读：web/app.css, web/app.js, web/index.html, app.py, android/AndroidManifest.xml, tools/build_icons.py
- 修改说明：v1.7.4：①一次配对永久记住——PC /api/pair 成功后把手机 IP/端口存为 seed，任何认证过的 push/pull/beacon 也持久化对方地址；Java joinByInvite/joinByCode 带 node_id/port/name/platform，registerPeer 对真实节点 rememberSeed；新增 kickSync + onResume 立即重连 + BootReceiver 开机自启；网页 onResume 非安卓端调 /api/sync/reconcile，设备圈面板新增「已配对」行。②品牌视觉：双滴图标全套（ICO 16-256、安卓 legacy/adaptive/monochrome、SVG 源、apple-touch-icon），--green #07C160→#0B8F5A、--self #95EC69→#9EEBC9，.dev-save 纯黑改品牌绿，apple-touch-icon 由打包 PNG 提供（PC FileResponse / Java openWebAsset）。③版本统一 1.7.4 / versionCode 45，重打 EXE/APK（证书与旧版一致）。
- 关联影响检查：关联模块影响检查：消息/文件契约字段未变；test_win_store 11 项、test_win_sync 10 项、test_java_core 10 项、test_java_server 9 项、test_file_transfer 12 项、test_cross_lang_cluster 8 项、test_v172 4 项全过，同步/下载/去重/续传行为不变；test_web_assets 9 项、test_ui_polish 8 项、test_ui_e2e 7 项、test_android_runtime 7 项全过，界面仅换色未动布局交互（PC1280/移动375 无横向溢出）；test_release_artifacts 5 项全过（EXE 真启动服务、APK 签名证书一致 versionCode 45）；桌面真实 history.json（130 条）与用户文件未触碰，测试均在隔离临时目录运行。遗留：/api/background 未设自定义背景时按设计返回 404（前端已处理，非缺陷）；手机真机「退后台/重启不再配对」待用户安装新 APK 后确认。
- 变更清单：android/AndroidManifest.xml, android/res/mipmap-hdpi/ic_launcher.png, android/res/mipmap-mdpi/ic_launcher.png, android/res/mipmap-xhdpi/ic_launcher.png, android/res/mipmap-xxhdpi/ic_launcher.png, android/res/mipmap-xxxhdpi/ic_launcher.png, android/src/com/filetransfer/app/AndroidNodeRuntime.java, android/src/com/filetransfer/app/MainActivity.java, android/src/com/filetransfer/node/NodeUtil.java, android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/node/PeerNodeEngine.java, app.py, app_icon.ico, build_apk.sh, docs/tasks/task_state.json, peer_sync.py, tests/test_android_runtime.py, tests/test_release_artifacts.py, tests/test_v172.py, tests/test_web_assets.py, web/app.css, web/app.js, web/index.html, 文件传输助手.spec, android/res/drawable/ic_launcher_bg.xml, android/res/mipmap-anydpi-v26/ic_launcher.xml, android/res/mipmap-hdpi/ic_launcher_foreground.png, android/res/mipmap-hdpi/ic_launcher_monochrome.png, android/res/mipmap-mdpi/ic_launcher_foreground.png, android/res/mipmap-mdpi/ic_launcher_monochrome.png, android/res/mipmap-xhdpi/ic_launcher_foreground.png, android/res/mipmap-xhdpi/ic_launcher_monochrome.png, android/res/mipmap-xxhdpi/ic_launcher_foreground.png, android/res/mipmap-xxhdpi/ic_launcher_monochrome.png, android/res/mipmap-xxxhdpi/ic_launcher_foreground.png, android/res/mipmap-xxxhdpi/ic_launcher_monochrome.png, android/src/com/filetransfer/app/BootReceiver.java, assets/icon/linkdrop_foreground.svg, assets/icon/linkdrop_icon.svg, assets/icon/linkdrop_monochrome.svg, docs/tasks/evidence/T-013/icon_foreground_1024.png, docs/tasks/evidence/T-013/icon_monochrome_1024.png, docs/tasks/evidence/T-013/icon_preview_1024.png, docs/tasks/evidence/T-013/icon_preview_foreground.png, docs/tasks/evidence/T-013/icon_preview_sizes.png, docs/tasks/evidence/T-013/paired_device_panel.png, docs/tasks/evidence/T-013/ui_m375_chat.png, docs/tasks/evidence/T-013/ui_m375_circle.png, docs/tasks/evidence/T-013/ui_m375_devices.png, docs/tasks/evidence/T-013/ui_pc1280_chat.png, docs/tasks/evidence/T-013/ui_pc1280_circle.png, docs/tasks/evidence/T-013/ui_pc1280_devices.png, docs/tasks/reports/T-013/after_android.json, docs/tasks/reports/T-013/after_pairing.json, docs/tasks/reports/T-013/after_ui_e2e.json, docs/tasks/reports/T-013/after_ui_polish.json, docs/tasks/reports/T-013/after_web_assets.json, docs/tasks/reports/T-013/reg_cross_lang.json, docs/tasks/reports/T-013/reg_file_transfer.json, docs/tasks/reports/T-013/reg_java_core.json, docs/tasks/reports/T-013/reg_java_server.json, docs/tasks/reports/T-013/reg_ui_polish.json, docs/tasks/reports/T-013/reg_v172.json, docs/tasks/reports/T-013/reg_web_assets.json, docs/tasks/reports/T-013/reg_win_store.json, docs/tasks/reports/T-013/reg_win_sync.json, docs/tasks/reports/T-013/release_artifacts_v174.json, docs/tasks/reports/T-013/t013_first.json, docs/tasks/reports/T-013/task_android.json, docs/tasks/reports/T-013/task_pairing.json, docs/tasks/reports/T-013/task_release.json, docs/tasks/reports/T-013/task_ui_e2e.json, docs/tasks/reports/T-013/task_v172.json, tests/java/NodePairRestartMain.java, tests/test_pairing_persist.py, tools/build_icons.py, web/apple-touch-icon.png
  - [integration] `tests/test_pairing_persist.py`：T013_java_restart_keeps_pairing_and_auto_syncs, T013_pc_pair_remembers_phone_seed_across_restart
  - [e2e] `tests/test_pairing_persist.py`：T013_e2e_device_circle_shows_paired_devices_and_no_pair_popup
  - [static] `tests/test_pairing_persist.py`：T013_static_boot_receiver_seed_persistence_and_icon_assets
  - [e2e] `tests/test_ui_polish.py`：T011_e2e_device_circle_panel_layout_and_more_menu_clean, T011_e2e_device_modal_minimal_and_count_1tai
  - [integration] `tests/test_web_assets.py`：T001_css_js_split_complete, T001_static_css_js_200_mime
  - [e2e] `tests/test_ui_e2e.py`：T008_e2e_longpress_text_vibrates_once_on_mobile
- 验收前补修（2026-12-28）：长按文字无震动——`enterTextSelect` 入口补 `haptic()`，覆盖主界面/搜索/收藏三处长按文字；真浏览器 E2E 数原生桥震动次数（长按文字恰好 1 次、选字态内不重复震、500ms 防抖内不连震、图片长按对照 1 次），截图 `longpress_text_vibrate.png`；EXE/APK 已重打并重过产物核验。


## v1.7.4 接收失败修复详情

### T-014 v1.7.4 修复手机接收失败：文件名空格编码 404 + 旧版残留无状态文件不补下载 + 升级一次性抢救 failed
- 当前状态：已完成（user_approved=True，用户回复「欧克」验收）
- 关联需求：R-07, R-08
- 改前必读：android/src/com/filetransfer/node/NodeUtil.java, android/src/com/filetransfer/node/PeerNodeEngine.java, app.py, tests/test_file_transfer.py
- 修改说明：真机排查定位三个根因并修复：①NodeUtil.urlEncode 用表单编码把空格变 +，服务端按字面 + 找文件 404→failed（所有含空格文件名必失败，实测 + 编码 404 / %20 编码 200）——改为百分号编码（空格→%20，+→%2B），下载路径与 Content-Disposition 两处共用均正确；②旧版残留"在库但无下载状态"的文件从不被补下载——retryWaitingFiles/retryWaitingFilesNow 增加 statelessMissingFiles 扫描（在库、无状态、本地不存在），调度后即有状态不会重复；③已标 failed 的文件按 RISK-03 等手动点，升级修复版也不自救——start() 增加版本门控一次性抢救：node_config.last_app_version 与当前版本不同时把 failed 重置为 queued 自动重试一次，同版本内 RISK-03 不变。
- 关联影响检查：urlEncode 另一处用于 Content-Disposition filename*（RFC5987 本就要求百分号编码），修正后更标准；Java 服务端 urlDecode 对 %20/+ 均还原为空格，Java↔Java 与 Java↔Python 互发不受影响；test_file_transfer 14 项（含 T006 续传/多源/去重/优先级、T012 错误归类）、test_java_core 10、test_java_server 9、test_android_runtime 7、test_cross_lang_cluster 8、test_v172 4、test_win_sync 10、test_win_store 11、test_pairing_persist 4 全过；新增 T014 两用例：真 Java 引擎+真 Python 源验证空格/加号/中文文件名下载字节一致、残留无状态文件经重试补下载、正常 push 路径同样成功；升级抢救用例验证 failed→升级后 local_ready。EXE 无 Python/网页改动不重打；APK 重签证书不变。
- 变更清单：android/src/com/filetransfer/node/NodeUtil.java, android/src/com/filetransfer/node/PeerNodeEngine.java, tests/java/NodeFileFixMain.java, tests/test_file_transfer.py, docs/tasks/**
  - [integration] `tests/test_file_transfer.py`：T014_java_orphan_and_space_plus_filename_auto_fetch, T014_java_upgrade_rescues_failed_files_once

### T-015 v1.7.4 品牌图标第三轮定稿：B「投递入位」（纸白箭头斜射进薄荷直角端口）
- 当前状态：已完成（user_approved=True，用户回复「欧克」验收）
- 关联需求：R-01
- 改前必读：tools/build_icons.py, web/app.css, web/index.html
- 修改说明：前两稿（双滴、榫卯直递）被用户整稿否决，根因是「两个对称同尺寸元素夹一条缝」读起来像标点不像投递。第三轮改做投递动作感，出三版非对称候选并做单文件定夺页，用户选定 B「投递入位」：左上纸白箭头斜 45° 射入右下薄荷 L 形端口。配色沿用竹青 #0B8F5A + 薄荷 #9EEBC9 + 纸白，扁平无渐变/投影/3D，外圆角 228/1024。第四轮按视觉审稿（Gemini 看图 + 本地逐像素复核）做 C 方案：32px 及以上保持定稿，只为 16px 另出像素对齐简化版——`tools/build_icons.py` 在 64 网格上作画（1 设计格 = 4 像素），斜箭头拉直成垂直下落的箭头（箭杆 3 格粗、箭头三层阶梯收口），薄荷端口竖臂/横臂各 3 格，最近邻缩到 16/32、全程不做抗锯齿；`app_icon.ico` 改为混帧写出（16 帧 = 简化版，24/32/48/64/128/256 仍是定稿大图）；打通标签页链路：`web/favicon-16.png`、`web/favicon-16@2x.png`、`index.html` 三条 link、PC 端 `/favicon-16.png` `/favicon-16@2x.png` `/favicon.ico` 路由 + 免群组密钥白名单、手机端 `PeerHttpServer` 同名路由与免密钥、`AndroidNodeRuntime.openWebAsset` 放行这两个文件名、spec `datas += [('app_icon.ico','web')]`。托盘改为优先读 `app_icon.ico` 并按 `SystemInformation.SmallIconSize` 点帧（.NET `Icon(path)` 不带尺寸会返回 32×32、交给 Windows 缩到 16 就又糊回老样子）；同时 `app_icon.ico` 必须写成 32 位 BMP/DIB 帧（`bitmap_format='bmp'`），Pillow 默认 PNG 压缩帧会被 GDI+ 解成乱码像素（实测 .NET 取 16 帧 256 色、与简化版相同 0/256，改 DIB 后 4 色、256/256 全等）；否则 `Icon.ExtractAssociatedIcon` 只给 32×32 再被 Windows 缩回糊图，C 方案等于白做。另修 `tools/render_icon_review.py` 的自适应图标预览画法（背景层铺满 + `putalpha` 再裁圆）：旧画法把带透明圆角的方图直接裁圆，圆内方外透出页面深色底，看着像图标自带一圈深炭灰厚轮廓，实测假暗色占圆内 16.56% → 修复后 0.00%，图标本体未改。
- 关联影响检查：只换图标资源、生成/校验脚本与三条只读图标路由，未动任何交互逻辑与业务代码；`favicon` 路径已加进 PC 与手机两端的免群组密钥白名单（否则非回环访问标签页会拿不到图标）；`openWebAsset` 白名单漏放会导致手机路由永远 404，已补并写成断言；安卓 `ic_launcher.xml` 三层结构与 T-013 一致，覆盖安装不换包名与签名（证书 b2dc7816）；EXE/APK 需重打才生效（`_source_hash` 已把 `app_icon.ico`、`web/favicon-*.png`、`apple-touch-icon.png`、`mipmap-*/ic_launcher*.png|xml`、`assets/icon/*.svg` 纳入，改图标必重打包）。本轮实测：`tests/test_icon_assets.py` 14 项（新增 16px 像素对齐、ICO 16 帧逐格等于 `favicon-16.png` 且 24 帧仍是定稿、ICO 全帧必须是 32 位 DIB 非 PNG、托盘按系统小图标尺寸点帧与三级回退、favicon 链路齐备）、`tools/verify_tray_icon.py`（PY313 + pythonnet 走托盘同款 .NET API 实测：16 帧 4 色且 256/256 逐像素全等简化版、24/32 帧保留定稿）、`tests/test_ui_e2e.py` 新增 `T015_e2e_favicon_16px_serves_pixel_aligned_art`（真浏览器 fetch + `createImageBitmap` 解码：16×16、恰好 4 色、四角 alpha [0,0,0,0]、`/favicon.ico` 7 帧首帧 16），`tools/verify_icon_assets.py` 47 项 0 失败，`tests/test_release_artifacts.py` 验包内 `web/favicon-16.png`、`web/favicon-16@2x.png`、`web/app_icon.ico`、`app.js`、`app.css`、`index.html` 与仓库逐字节一致，全量回归 14 文件 124 用例 0 失败。
- 变更清单：tools/build_icons.py, tools/verify_icon_assets.py, tools/render_icon_review.py, tools/render_icon_final.py, tools/render_tiny_ship.py, tools/verify_tray_icon.py, tests/test_icon_assets.py, tests/test_release_artifacts.py, tests/test_ui_e2e.py, app_icon.ico, app.py, 文件传输助手.spec, web/apple-touch-icon.png, web/favicon-16.png, web/favicon-16@2x.png, web/index.html, android/src/com/filetransfer/node/PeerHttpServer.java, android/src/com/filetransfer/app/AndroidNodeRuntime.java, assets/icon/*.svg, android/res/mipmap-*/{ic_launcher,ic_launcher_foreground,ic_launcher_monochrome}.png, android/res/drawable/ic_launcher_bg.xml, android/res/mipmap-anydpi-v26/ic_launcher.xml, docs/tasks/**
  - [static] `tests/test_icon_assets.py`：T015_icon_assets_match_selected_variant, T015_icon_android_asset_contract, T015_icon_desktop_and_web_assets, T015_icon_flat_brand_palette_only, T015_icon_designed_for_corner_radius, T015_icon_mark_fits_android_adaptive_safe_circle, T015_icon_strokes_and_gaps_survive_16px, T015_icon_rendered_16px_frame_stays_legible, T015_icon_tiny16_is_pixel_aligned, T015_icon_ico_16_frame_is_tiny_variant, T015_icon_ico_frames_are_dib_not_png, T015_icon_tray_picks_system_small_icon_frame, T015_icon_web_favicon_wired, T015_icon_evidence_files_present
  - [e2e] `tests/test_ui_e2e.py`：T015_e2e_favicon_16px_serves_pixel_aligned_art
  - [static] `tests/test_pairing_persist.py`：T013_static_boot_receiver_seed_persistence_and_icon_assets
- 测试报告：docs/tasks/reports/T-015/（task 14/0 + task 1/0、related 1/0、reg_* 14 份共 124/0）
- 证据：docs/tasks/evidence/T-015/icon_final_v2.html（定稿全场景）、icon_variants.png（三版并排自检）、icon_review_decision.html（定夺页）、review_page_check.json（真浏览器量图 22 张全渲染）、icon_tiny_16.png（16px 简化版放大）、icon_tiny_16_ship.png（出货终检：像素取自 app_icon.ico/favicon-16.png 真身 + 浅色/深色浏览器标签页实景 + 逐格点阵）、tray_icon_net_check.json（.NET/GDI+ 托盘同款 API 实测 16 帧 256/256 全等简化版）
### T-016 v1.7.4 后台下载前台可见：细进度条 + 实时传输速度
- 当前状态：已完成（user_approved=True，用户回复「欧克」验收）
- 关联需求：R-07
- 改前必读：android/src/com/filetransfer/node/PeerNodeEngine.java, android/src/com/filetransfer/app/AndroidNodeRuntime.java, web/app.js, web/app.css, peer_sync.py
- 修改说明：用户反馈手机后台收文件时前台「什么都没有只能等着」。根因不是没广播，而是 v1.7.2 在 web/app.js 里加了 AUTO_LIMIT=200MB 闸门，普通文件的 recv_progress 直接被 return 掉了，而且广播里只有 pct、没有速度。本轮：①Java 下载循环改为「只累计本次连接新写字节」的 250ms 瞬时采样 + 时间感知 EWMA（τ=0.8s，等效近 1~2s 窗口；采样间隔 ≥2s 直接覆盖，避免断流恢复残留假高速），广播新增 bytesPerSec；节流改四规则——首帧必发、100% 只发一次、5% 跳变最快 100ms、心跳兜底 300ms。②Python peer_sync 同一套算法（time.monotonic + math.exp，无线程无第三方库），100% 仍交给原有收尾帧，不重复发。③前端拆掉 200MB 闸门：不分大小都显示 .recv-progress > .recv-bar(.recv-fill) + .recv-meta，小字格式「48% · 3.2 MB/s」（≥1MB/s 一位小数 MB/s，≥1KB/s 取整 KB/s，再小取整 B/s），bytesPerSec 缺失/为 0/非法时只显示百分比；大小未知走 .is-indeterminate 滑动态不假装停在 0%；条宽跟卡片（去掉写死的 238px）、小字固定 16px 行高防气泡抖动、tabular-nums 防数字跳动；recvClear 一并清 .recv-progress/.recv-bar/.recv-meta/.recv-hint。④AndroidNodeRuntime.onProgress 按 Gemini 建议维持空实现（引擎已单通路广播，接上会变成缺速度字段的双路覆盖）。版本号保持 1.7.4 / versionCode 45。
- 第二轮返工（采纳视觉审稿的三条观感问题）：进度条从「贴在卡片外面」改为**长在文件卡片内部**——宿主换成 `.file-card .file-info`、加 `in-card` 类、点击 `stopPropagation` 不触发卡片动作；轨道色从 `rgba(0, 0, 0, .08)` 提到 `rgba(17, 26, 40, .14)`（原色在白卡片上几乎看不见）；小字保持 12px 与 `.file-size` 同级。明确**没有**恢复 v1.7.2 删掉的常驻状态文案（`.file-state-tag` 仍为 0）。新增 `tools/run_full_regression.py`：一个测试文件一份真实报告（`reg_*.json`）再拼汇总，汇总只作记录不当单条 test_run 登记。
- 关联影响检查：recv_progress 消息只增键不改 type/id/pct，旧前端与新后端、新前端与旧后端（缺 bytesPerSec）互相兼容；startReceive 里 recvBarSet(id, 0) 与 window.__onRecvProgress(id, pct) 两个老调用点在新签名下仍有效（knownSize 省略时回查消息）；T-014 修的续传/失败抢救/带空格文件名逻辑未动，续传时 pct 仍从已有字节起算。进度条移入卡片后只改宿主与样式，广播链路与清条时机不变；卡片固定 238px 宽，所以条宽验证靠 `inCard` + 与 `.file-name` 左边差 + 与 `.file-size` 右边差，不能拿 1280 与 375 两个视口对比。test_v172 4 项、test_ui_polish 8 项、test_web_assets 9 项、test_file_transfer 15 项、test_ui_e2e 10 项改动后全绿，确认「无广播时卡片仍然干净（recvBars=0）」这条 v1.7.2 约束没被破坏。真浏览器实测量到：条 162×3px 且在卡片内（inCard=true）、与 `.file-name` 左边差 0px、与 `.file-size` 右边差 0px、卡片 238×87px、55% 时已填 89px、375px 视口无横向溢出、JS 报错 0 条；裁片像素扫描绿条 20→71→131px、灰轨道 137→88→28px（两者之和恒 ≈159px）、传完后卡片内扫不到任何条。
- 变更清单：android/src/com/filetransfer/node/PeerNodeEngine.java, peer_sync.py, web/app.js, web/app.css, tools/run_full_regression.py, tests/test_file_transfer.py（MockPeer 新增 throttle 模式 + T016 用例）, tests/test_ui_e2e.py（T016 用例 + CASES 前缀 + in-card 几何断言）, docs/tasks/**
  - [integration] `tests/test_file_transfer.py`：T016_java_download_broadcasts_progress_and_speed
  - [e2e] `tests/test_ui_e2e.py`：T016_e2e_download_progress_bar_and_speed_visible
- 测试报告：docs/tasks/reports/T-016/（task 2 份 + related 6 份 + reg_* 14 份共 124 用例，全部 0 失败，SHA-256 已登记）
- 证据：docs/tasks/evidence/T-016/download_mid_*.png 与 download_done_clean.png（首版）、incard_full_{early,mid,late,done}.png（卡片内进度条整屏四态）、incard_crop_{early,mid,late,done}.png（卡片区域放大裁片）、linkdrop-t016-snippets.zip（Gemini 交付包 + 逐文件命中率比对结论）
