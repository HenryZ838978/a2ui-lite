# FINAL · 清灶 Kitchen Pass —— 总报告

> 2026-12-02 UTC。voxlab 无人值守执行者产出。协议真相 `proto/`，探针 `probes/`，
> 全部数字可由 `probes/regression.py` 复现。

## 一、系统

```
mlx_lm.server (localhost:8800, Qwen3-4B-4bit, MLX, 关思考)
   ↓ OpenAI-compatible /v1/chat/completions
host server (server/, ws://localhost:8900/a2ui)
   session 管理 + A2UI 组件流 + 增量 patch 生产（diff 在服务端）
   4 模板剧本：dir_inventory / text_summary / model_qa / clean_sweep(审批)
   ↓ WebSocket
清灶 App (app/, SwiftUI 原生渲染 20 组件, 390×844 手机形态, 双 tab)
```

- 20 组件词汇表 + patch 语义（add/remove/replace/move，按 id 定位）以
  `proto/a2ui.py` 为唯一真相；Swift 端 `A2UICore.swift` 为同语义镜像（25 单测）。
- 模型输出校验→修复→降级（`server/intent.py`），坏 JSON 装进 text 节点永不断流。
- 服务端不被模型阻塞：骨架先行（initial 帧同步发），模型调用走 asyncio 任务。

## 二、验收门（GOAL.md 表格逐行，全部通过）

| 维度 | 门 | 实测 | 证据 |
|---|---|---|---|
| 增量 | 初始帧后整树替换帧占比 0 | 单 initial、无 root 重发、无批发换血帧（worst churn 0.25 < 0.5） | probe_incremental PASS |
| 稳定 | late 注入重排帧 0 | 骨架先行：只许 replace(skel)/add 进初始声明槽位 | probe_reflow PASS |
| 交互 | 流式进行中交互 20/20 | 20 发 22 响、0 error、停止键真实生效 | run_gates G4 |
| 丝滑 | 长列表 ≥58fps | 3 轮 59.99-60 avg / p50 60 / p05 60.1-60.7（1000 行 3004 节点，CVDisplayLink） | fps_scroll.json ×3 |
| 丝滑 | patch 应用 p95 <8ms | 2.366ms（1000 行树 1007 ops 逐帧计时） | run_gates G3 |
| 账本 | A2UI vs chat token 比 ≤50% | **0.37**（192 vs 71 中位，同等信息需求公平口径） | token_ledger |
| 自部署 | 非 localhost 连接 0 | 静态代码断言 + 会话中 lsof 双进程快照，0 外连 | probe_cloud_audit |
| 页/签 | tab=session 生命周期 + 杀 App 恢复 | session.open/resume/close ↔ tab；kill -9 重启自动恢复锅卡（server TTL 600s 注册表 + UserDefaults） | resume_probe + 截图 07 |
| 像 App | ≥5 截图 + 自评 | 9 张（见下）+ 自评（见下） | results/snapshots/ |

附加门（GOAL「M3 审批组件 + 双向 function call」）：审批 L0-L3 全链路 + move
交互重排（id 全程稳定、move 是唯一迁移手段）probe PASS，App 视觉证据 08/09。

## 三、「像 App」自评

- 不是聊天窗口：全部内容为组件流（heading/status/progress/badge/row/button/
  toggle/approval…），无对话气泡、无输入框常驻。
- 不是终端镜像：无等宽滚动日志；进度用 progress+status 原生控件表达。
- 不是网页：零 WebView/HTML/JS/CSS，纯 SwiftUI（铁律 2）。
- 手机形态：390×844 逻辑尺寸、aspectRatio 锁定、禁自由 resize；底部双 tab
  （灶台/我的）+ NavigationStack 页栈 + 新建任务 sheet。
- 视觉证据（results/snapshots/，cacheDisplay 自渲染，非模拟）：
  01 空灶台 · 02 目录清单详情（原生树） · 03 文本摘要（真实模型输出，骨架→内容）
  · 04 问答压测（5/5 OK badge） · 05 我的 tab · 06 长列表滚动（帧率门）
  · 07 杀 App 重启恢复锅卡 · 08 L2 审批卡 · 09 确认后 move 进已清区。
- 已知差距（继续打磨项，不阻塞门）：模型输出快照天然随推理变化，视觉回归用
  结构不变量判据（M14）而非像素全等；scrollStress 滚动位置在快照间有亚像素
  抖动。

## 三·五、M7（GOAL REACHED 后的继续提门槛）

| 项 | 实测 | 证据 |
|---|---|---|
| 断线自动重连 | 收帧失败→2s 退避→重连+resume 全量；杀 server 重启 App 自愈 | server 日志 |
| patch 过渡动画 | withAnimation(.easeOut 0.18) 包 apply | 08/09 截图 |
| Token 账本进 UI | ledger 模板：17 次调用/1352 tok/TTFT 中位 999ms 实时刷新，纯 replace 更新 | 截图 10 |
| 后台 tab 暂停 | session.pause/unpause：剧本 emit 点挂起、seq 冻结、原序续流；pause 期间 0 patch | pause_probe + 单测 |
| 页栈保活 | 双 tab 常驻 opacity 切换（切走再回详情不丢） | 04 截图 |
| 离线队列 | 断线中开锅入 outbox，重连重放；垂死连接 send 失败也回队 | o1/o2 实测 |
| 5000 行更重列表 | fps avg 60/p05 60.08（422 采样）+ apply p95 1.99ms（15004 节点） | fps_5000 探针 |
| apply 索引化 | proto O(N×ops)→O(N+ops)：5000 行单帧 36.9ms→1.99ms，27/27 单测 | proto/a2ui.py |
| 通知红点 | 没被盯着看的锅来帧→tab 图标+锅卡红点，进详情即清 | 截图 11/12 |
| WS 分批 | 5000 行单帧超 1MB 上限→800 行/帧分批（且修 App 端假 PASS 风险） | fps_5000 |

## 三·六、M8/M9（继续提门槛）

| 项 | 实测 | 证据 |
|---|---|---|
| Swift apply 索引化 | class Box+原位修改+一次展平：5000 行 7 帧主线程 200ms→19ms（单帧 0.85-4.3ms）；flatten 空 kids 覆盖 bug 由 09 截图视觉证据抓出 | A2UICore.swift |
| REGISTRY 护栏 | CAP 300 + sweeper 30s `registry size=` 日志 + 超限按 detach 最早回收（无人值守长跑防累积） | server 日志 |
| 混合丝滑门 | 5000 行滚动进行中 unpause 收 6×800 行 patch：fps avg 60/p05 60.06（423 采样），滚动中单帧 apply 0.86-4.32ms（debug 复跑防假 PASS） | fps_mixed 探针 |
| seq 防护 | 过期/重复 patch 丢弃；缺帧冻结+自动 resume 拉权威树自愈；回放后续流正常 | seq_guard 探针（5/5 断言） |
| 长跑内存门 | soak 反复开/用/关锅 300s/900s：App Δ+2.4/+3.5MB，server 释放不涨 | soak 探针 |
| pause 消息校验 | valid_session_msg：缺/空 session_id → bad_session_msg | 28 单测 |
| 分批双门+超大帧观测 | DirInventory 800 ops + 600KB 字节门；>900KB 帧 send 打 warning | 29 单测 |
| 视觉回归 | 12 项结构不变量像素判据（tab 切换/审批卡消失/红点/tone），入回归第 15 步 | visual 探针 |
| 模型端点故障演练 | 隔离实例+不通的模型端口：骨架先行、降级 error 状态（_degrade_ops 模板无关找 status/progress 节点，修复硬编码 st 对 text_summary pg 失效的降级 bug）、0 error 帧、App 不断流（截图 13）；server/App 端点 env 可配（A2UI_PORT/A2UI_MODEL_URL/A2UI_HOST_URL） | model_outage 探针（7/7） |
| App 冷启动指标 | 进程启动（内核 exec 时刻）→ 首帧 initial 应用：5 轮中位 254-269ms（门 <1200ms）；探针校验首帧 sid 是新开的锅 | cold_launch 探针 |
| 冷 server 冷启动 | 全新隔离 host（冷 REGISTRY/冷事件循环/首连接）下同一口径：中位 202ms vs 热 264ms（冷无可测开销）；门升级 warm/cold 双口径 | cold_launch 探针 |
| 重并发 4×2 | 4 连接 × 2 session（2000 行目录 + model_qa）共 8 并发 session：路由隔离、seq 连续、12/12 完成、server RSS Δ+24MB；server 冷启动 0.2s | heavy_concurrency 探针（5/5） |
| pause 下交互语义 | 修复死锁：pause 期间交互曾把 drain 消息循环挂死（连 unpause 也到不了）；现交互穿透 pause 即时反馈（「暂停的是剧本，不是用户」） | 单测（红测先证后修） |
| 流式中途挂模型 | model_qa 跑到一半模型开始 500：前 2 题答案原文进树、挂掉的 3 题 ERR badge、5 题全部问完、seq 连续、0 error 帧（挂一题不倒一锅） | midstream_outage 探针（7/7） |
| 慢/挂死模型 | TTFT 5s 骨架 0.0s 先行、迟到内容后到；挂死端点 A2UI_MODEL_TIMEOUT=3 窗口内全部降级 ERR（17s 总时长，非默认 120s 挂死）；超时 env 可配 | slow_model 探针（A 6/6 + B 5/5） |
| 多客户端并发 | 双连接路由隔离、各恰 1 initial、seq 连续、A close 不伤 B；修复 sid 重复 open 覆盖 REGISTRY 的静默污染隐患（session_exists 拒绝，多连接合法路径仍是 resume fanout） | concurrent_clients 探针（7/7） |
| App 双实例并发 | 两个 KitchenPass autotest 同连一个 host：双进程存活、双方 11 张快照齐全、server 恰见 2 新连接、persist 期末合法数组 ≤12（双实例 UserDefaults 交错写不损坏） | multi_app 探针（4/4） |
| 10000 行规模门 | 10000 行目录（13 帧分批、30004 节点）：fps avg 60 / p05 60.03（423 采样）、apply p95 4.98ms（树翻倍常数线性增长，仍在 <8ms 门内）；探针按行数参数化 | fps_10000 探针 |
| 断连风暴 resume | 3 session × 6 轮换连接交接：每轮恰 1 initial 回放、新 seq 空间从 1 连续、树单调、终态树 30/30 完成（全程只传 18/30 帧——断连期间帧丢失但内容在 resume 权威树里恢复，帧丢失 ≠ 内容丢失）、0 error | reconnect_storm 探针（5/5） |
| 畸形消息容错 | 13 项输入矩阵：非 dict JSON 只丢自己不断连接（红测抓到 .get 崩连接杀全部 session 的真 bug，已修）；错误响应码 4 类正确；50KB sid 开关正常；风暴后 session 未污染；2MB 大包 server 存活 | malformed_input 探针（6/6） |
| intent fuzz | 属性级 177 例随机畸形输入解析永不抛异常（红测抓到 degrade_to_text 非 str 崩 .strip()，已修）；端到端 8 场景（截断/垃圾注入/围栏/思考段/包装/散文/空串/100KB）text_summary 不断流全完成 | intent_fuzz 探针（6/6） |
| App 坏帧容错 | MITM 代理注入 5 类坏帧（7 坏帧/39 真帧）：App 存活、autotest 11 张快照齐全（树未被坏帧搞乱）；Swift 端 parse 层防御（失败丢弃）+ apply 层防御（guard+continue）首次注入式实测 | app_bad_frames 探针（5/5） |
| App 坏 ops 容错 | MITM 改写保 seq 换坏 ops（9/18 条 patch，7 类：空 ops/坏 parent/id 撞树/坏 target/未知 op/越界 index/未知 type）：App 存活、快照齐全——apply 层 guard+continue + Renderer default EmptyView 实测；与坏帧门合起来出向全链路 | app_bad_patches 探针（5/5） |
| ledger 真模型漂移 | 8 轮真模型 text_summary 后账本 calls 每轮精确 +1（1020→1028）、tokens 恒定增量单调、errors 零增长、ttft_med 1434ms——账本与真实调用零偏差 | ledger_drift 探针（5/5） |
| REGISTRY CAP 300 | 310 session 超 300：sweeper 踢 11 个 detach 最早（恰 310+1-300）、期末 registry 恰 300、活跃锚点（有 hosts）幸存可 resume——M9 CAP 强制回收路径首次真实触发 | registry_cap 探针（6/6） |
| 双实例长 soak | 两个 App SOAK 同连真模型 600s：App0 Δ+6.6MB / App1 Δ+5.9MB / server Δ+0.0MB——双倍负载约 150 口锅交错全有界，server 零增长 | dual_soak 探针 |
| 混合压力 | App 10000 行滚动（fps 60）+ 同时 4×2 协议混合负载（12/12 badge、seq 全对）：同一 server 上叠加双过门——独享口径的余量坐实 | mixed_stress 探针（8/8） |
| DETACH TTL 过期 | TTL 可配（A2UI_DETACH_TTL env）；短 TTL 实测：TTL 内 resume 活、过期后 unknown_session 不复活僵尸、从未 resume 的也过期——M4 正常过期回收路径（区别于 CAP 强制踢）首次触发 | detach_ttl 探针（5/5） |
| server 重启自愈 | server 进程整个消失 20s 再同端口回来：App 存活、重连成功、恢复开锅（registry 回到 3）、RSS +3MB 有界——「唯一端点死了又活」路径（区别于 M7 网络断连、M16/M18/M19 模型端故障）首次实测 | app_server_restart 探针（5/5） |
| App 重启恢复 | App 进程被 kill -9 后重启（MITM 观察代理验证）：persist 的 sid 跨进程传递正确（conn2 resume ⊆ conn1 open）、server 对每个 resume 回放权威树 initial + resumed ready、SOAK 继续开新锅、RSS 有界——「客户端整个进程消失，defaults 是唯一幸存记忆」路径首次实测 | app_kill_restart 探针（8/8） |
| 模型重启自愈 | 第二个真模型实例 kill 再同端口回来（host 不重启）：死前的锅完成、死窗口内的锅骨架+降级+0 error 帧、回来后的锅直接恢复完成——ModelClient 无状态恢复，模型一回来下一次调用就成功。与 M35（host 死）、M36（App 死）构成三方进程各自死而复生的完整对偶 | model_restart 探针（7/7） |
| 交互风暴 | 单连接 200 个 tap 连发（不等响应纯灌入）：221/221 patch 全到、seq 全程连续无 gap、账本 200 次刷新零漂移、0 error；pause 下 20 个 tap 在 unpause 前到齐（respect_pause=False 穿透路径实测）、unpause 后静默无凭空 patch——drain 内联路径 + pause 穿透此前只有单测，风暴灌入首次实测 | interaction_storm 探针（7/7） |
| 三方齐死重生 | App + host + 真模型三方同时 kill（机器重启/断电场景）→ 20s 黑暗期 → 逆序重启（模型→host→App）：App 重连、persist 旧 sid resume 全被 unknown_session 拒且优雅清理（不僵死重试）、SOAK 新开 6 锅、真模型「完成」label 到达（全链端到端恢复硬证据）、三方 RSS 有界——进程消亡矩阵齐全（M35/M36/M37 各自单独死 + 全体齐死） | total_blackout 探针（9/9） |
| outbox 溢出 | 断连窗口 60 条 tap 排队（MITM 可拔线代理制造断连，server 全程活）：cap 50 FIFO 丢最旧——重放 interaction 为连续后缀（17..60，重试期排队的 resume 也正确挤占 cap）、锚点锅 resume 后 server 回放 initial、App 不死 RSS 有界——M7 离线队列的溢出/保序路径首次实测 | outbox_overflow 探针（8/8） |
| 双 App 混合压力 | App A 10000 行 + App B 5000 行同时 PERF 滚动（同机双实例，server 同时分批两棵树）+ 2×2 协议混合负载：fps 60/60、badges 6/6、seq 连续、0 error、server Δ+44MB——M33 单 App 口径升级到双 App 重叠，性能余量进一步坐实；App 固有内存实测（10000 行 ~2.4-2.7GB / 5000 行 ~1.1-1.2GB，此前 fps 探针未量的空白） | dual_app_stress 探针（10/10） |
| 混沌 soak | 5 分钟长跑内按确定性时间表轮流注入 10 次故障（拔线×2、App kill -9 重启、host kill 重启、模型 kill 重启），App SOAK 全程不停：连接 10 代更替、稳定窗口新锅 7 口全完整（initial+ready+patch）、registry 峰值 16、App RSS 94MB——单类故障（M35-M41）到故障交错连续发生的「无人值守长跑真实形状」首次实测 | chaos_soak 探针（9/9） |
| 慢消费者背压 | 客户端连着不读（27MB 洪水，2 倍于内核缓冲自动调优上限）：红测抓到 fanout 串行 await 挂死 host 永久饿死同 session 其他 viewer（F 30s 窗口 0 patch）；修为 host.send 包 wait_for（A2UI_SEND_TIMEOUT 默认 5s）超时断开慢消费者 + fire-and-forget close——剧本继续、权威树已在 patch_frame 推进、恢复走 session.resume 自愈；F 首帧 8.1-19.3s 内 qa 30/30 到手、S 路径 B resume 快照 30000 行、正常客户端/新连接不受影响、稳态 RSS 平 | slow_consumer 探针（9/9） |
| sid 撞号自愈 | 回归 round 2 概率性 FAIL（~1.2%/轮）取证定性真 bug：sid 随机空间仅 900 → 双 App 同模板撞号静默丢锅 → persist 期末空数组；修三件套（sid 扩到 90 万 + session_exists 换号重发 + 清理护栏）；MITM 把撞号变 100% 确定性（server 错误回包 detail 改回原始 sid），旧二进制红测 FAIL / 新二进制 7/7 | sid_collision 探针（7/7） |
| 握手帧背压 | 回归 round 2 slow_consumer FAIL（F 0 帧）取证：on_open/on_resume/on_close 的握手帧直发同样无限期挂死 drain——M43 只保护了 fanout；且 on_open 挂在 ready 上时剧本任务根本没起（session 僵死骨架，resume 只拿 initial 树）。修 `_handshake_send` 同款超时断开 + 剧本任务照常起；探针重构使红形状确定性（jam 中段在挂死连接上开锅），红测精准 FAIL / 绿 10/10 | slow_consumer 探针（10/10） |
| REGISTRY 准入门 | 满 cap（A2UI_REGISTRY_CAP，默认 300）后新 open 拒 error `server_busy`（detail=占用数 + session_id）——此前活跃不计入 sweeper 踢除，单连接可无限开锅（registry 无界）；拒绝不踢活跃锅（踢了丢真实工作），sweeper 降级为并发竞态兜底；协议补 FrameError.session_id（客户端簿记对号），App 失败清簿记防泄漏；探针小 cap=12 确定性验证满载拒绝/resume 不受影响/腾位回填，红测精准 FAIL / 绿 6/6 | registry_cap 探针（6/6） |
| outbox 保序 | 回归 round 1 间歇 FAIL（1/3，20+ 轮首见）取证：send 失败回队回调异步乱序到达，append 回队打乱队列，cap 丢队头丢的是中段条目（60 条 tap 重放缺 value 40）；修 OutboxItem 提交 seq 归位（含直发路径领号、重放带原 seq），FIFO 语义与回队时序解耦；新二进制探针 ×5 全过 + seqtest 5/5 | outbox_overflow 探针（8/8，红证据=回归存档） |
| 模型流式渐进 patch | text_summary 从「憋完整 JSON 一次性出」改流式：ModelClient.chat_stream（SSE 解析 + include_usage 记账）+ extract_stream_slots（截断 JSON 元素完成边界渐进提取，任意输入不抛）+ 模板渐进 diff emit（要点逐条出现、结论打字机生长、pg 渐进）+ 流尽后一次性解析终局纠偏（非 JSON 降级路径不变）；真模型实测首内容 patch 0.89-1.2s vs 旧 5.3s 憋尾、25 条内容 patch/4.6s、终态与一次性语义一致；App 端零改动；ledger_drift 8 轮零漂移（流式 usage 记账坐实） | stream_progressive 探针（5/5） |
| 多慢消费者 fanout + 活锁 + seq 污染 | 3 个不读的 co-viewer × 3 锅（66MB/viewer）：F 114 patch 全到、最大间隔 10.2s ≤ N×SEND_TIMEOUT+余量（jam 锚点形状）、cut 9 条、稳态 RSS 平；附修两真 bug：①剧本同步段+连续 emit 不真 yield（await 无 I/O 等待）独占循环且 `pause_writing` 不触发、send 永不挂、数据无界堆 transport 缓冲（红测 RSS ~296MB/cut 0）——`_safe_emit` 每 emit 前 sleep(0)，单测证明 probe 协程在相邻两 emit 间被调度；②resume 归零 per-session seq 在 fanout 下倒退在线 viewer 的帧号（回卷重放被客户端 seq 防护丢弃）——快照 initial 带当前权威 seq、续流从该值连续（reconnect_storm/SEQTEST 口径同步升级） | multi_slow_consumer 探针（6/6） |
| qa 流式打字机 + delta 粒度停止 | model_qa 从「每题憋完整答案一次性出 + 停止只在题间检查」改 chat_stream delta 循环：atxt 渐进 replace（打字机）、循环体首行检查 _stopped 即 break（delta 粒度打断，不再吃后续 token）、终态统一 badge 已停/OK/ERR；真模型实测停止延迟 0.03s（旧题级打断等整题 2-5s）、停前部分答案已上屏、第 1 题 OK/被打断题已停/后续题未开；+2 单测共 61（consumed<5/10 块证明 delta 粒度）；随此门修 12 个探针假模型（不解析请求体 → stream:true 下静默空答案，probes/_fakes.py 统一分流）+ badge 判据树重建（PITFALLS#27） | qa_stream_stop 探针（8/8） |
| 多模型端点故障切换 | A2UI_MODEL_URL 逗号多端点（单值兼容、逐个 localhost 校验）；ModelClient 从 active 顺序尝试一圈、失败切下一个全挂才抛；备用连续成功 fallback_after 次（env 可配）试探回切主；chat_stream 只在未 yield chunk 时切换（半截流失败走 ERR 降级防重复 emit）；7 锅剧情：正常→主挂 BACKUP 接管→备稳→复活回切 MAIN→全挂 ERR 降级 0 error 帧→自愈；真模型双实例烟测（kill 8801 → 8800 接管完成）；+3 单测共 64 | model_failover 探针（8/8） |
| 模型端点后台健康探针 | M51 回切靠真实流量试探，主复活后没新流量就永远停在备用；M52 加 A2UI_HEALTH_INTERVAL（默认 0=禁用零影响）daemon 线程只探主端点 GET /v1/models（active!=0 时；探活唯一目的是加速回切），探活成功视同主一次成功证据与流量共用 fallback_after 计数攒满回切；探针硬证据：主复活后静默 4s 不开锅（chat POST 零增量、主 GET ≥2 次、备 0 被探）→ 静默后第一锅 MAIN；真模型双实例烟测：静默 25s 后锅 C 直接落 8801（8801 日志 GET 恰 3 次、chat 0）——无流量介入回切端到端；+3 单测共 67 | model_health 探针（8/8） |
| WS Origin 信任边界 | 浏览器恶意页面可直连 ws://localhost 开锅/交互（CSWSH），此前握手层零校验；websockets 原生 origins：本机页面 Origin 与无 Origin（App/探针形状）放行，其余 403；监听范围不动（铁律 1 无涉）；multi_app 双真实 App 实例对带校验的 live host 4/4——既有客户端零影响；+1 单测共 68 | origin_gate 探针（7/7） |
| App 断线重连横幅 | M7 静默重连对用户不可见——盯着冻结界面不知道系统在自愈；connected 精确化（首条成功 receive 才 true，everConnected 记曾连上——冷启动首帧前不误报）+ PhoneShell 顶部红胶囊「连接中断 · 正在重连…」收帧即隐；MITM 拔线窗口内断线红像素 3928 vs 连着/恢复各 52、恢复后新连接计数 2>1（横幅消失是真重连非超时）、断线往返后锅卡内容 b3==b1 | banner_gate 探针（7/7） |
| 开锅被拒反馈 toast | registry 满被拒（server_busy，M46）时 App 曾静默清簿记——用户点「起新锅」却什么都没发生；showNotice（3s 自动清除）+ 底部红胶囊 toast；隔离 host A2UI_REGISTRY_CAP=1 第 2 锅必拒：toast 红像素 6059→0、server 日志 busy 拒绝记录、第 1 锅锅卡内容存活 | reject_gate 探针（6/6） |

## 四、回归

`probes/regression.py 3`：**51 步 × 3 轮全过**（pytest + run_gates + incremental +
reflow + token_ledger + cloud_audit + approval + resume + pause + fps_5000 +
fps_mixed + seq_guard + soak + visual + model_outage + cold_launch +
midstream_outage + slow_model + concurrent_clients + heavy_concurrency +
multi_app + fps_10000 + reconnect_storm + malformed_input + intent_fuzz +
app_bad_frames + app_bad_patches + ledger_drift + registry_cap +
dual_soak + mixed_stress + detach_ttl + app_server_restart +
app_kill_restart + model_restart + interaction_storm +
total_blackout + outbox_overflow + dual_app_stress +
chaos_soak + slow_consumer + sid_collision + multi_slow_consumer +
stream_progressive + qa_stream_stop + model_failover + model_health +
origin_gate + banner_gate + reject_gate + App fps 实测，
reports/regression_20261205_051601.json；
M54 见 reports/regression_20261205_031027.json；
M53 见 reports/regression_20261205_010153.json；
M52 见 reports/regression_20261204_225755.json；
M51 见 reports/regression_20261204_205151.json；
M50 见 reports/regression_20261204_184545.json；
M49 见 reports/regression_20261204_135729.json；
M48 见 reports/regression_20261204_114810.json；
M47 见 reports/regression_20261204_091556.json；M45 见 reports/regression_20261204_051329.json；M42 见 reports/regression_20261203_234115.json；M41 见 reports/regression_20261203_213621.json；M40 见 reports/regression_20261203_200155.json；M39 见 reports/regression_20261203_182557.json；M38 见 reports/regression_20261203_164832.json；M37 见 reports/regression_20261203_151822.json；M36 见 reports/regression_20261203_122237.json；M35 见 reports/regression_20261203_105551.json；M34 见 reports/regression_20261203_093051.json；
M33 见 reports/regression_20261203_080656.json；M32 见 reports/regression_20261203_065415.json；M31 见 reports/regression_20261203_052425.json；M30 见 reports/regression_20261203_041608.json；M29 见 reports/regression_20261203_031851.json；M28 见 reports/regression_20261203_021857.json；M27 见 reports/regression_20261203_012723.json；M26 见 reports/regression_20261203_004208.json；M25 见 reports/regression_20261203_000138.json；M24 见 reports/regression_20261202_232129.json；
M22 见 reports/regression_20261202_215829.json；M21 见
reports/regression_20261202_212703.json；M20 见 reports/regression_20261202_205725.json；M19 见
reports/regression_20261202_200257.json）。M7-M13 收口（11-14 步 × 3 轮）与
GOAL REACHED 时（7 步 × 3 轮）同标准。

## 五、运行手册

见 STATE.md（模型/ host/ App/ 测试/ 探针命令，含本机编译工具链坑）。
