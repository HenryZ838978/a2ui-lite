# PITFALLS（每条都重要）

1. **假丝滑**：缓冲后整树替换看起来也"流畅"，但违反增量语义。必须抓流统计 patch 粒度，不能只凭肉眼。
2. **late token 重排**：组件流后半段插入会推挤已渲染内容。服务端先发 `skeleton` 占位声明骨架；客户端对未知槽位保持稳定尺寸。验收用截图差分，不是肉眼。
3. **小模型 JSON 不稳**：1.7B-4B 会吐坏 JSON。server 校验 + 修复 + 降级，永远不断流。
4. **服务端阻塞**：模型首 token 可能 >1s。骨架先行，模型结果后到后 patch 进去，UI 不许白屏等待。
5. **上下文税**：A2UI 的意义之一是 token 便宜。别往 schema 塞自由文本大杂烩字段；任何 schema 变更后重跑 token 账本。
6. **窗口形态**：自由 resize 会破坏"手机"形态。固定逻辑尺寸（390×844 或同级），等比缩放。
7. **后验不轻信**（dsh 精神）：所有 claim 用 probe 验证进 `results/`，叙事不进 STATE.md 的门值表。
8. **别动别人的东西**：这台机器上还有 si-goal / dsh-audit 等常驻任务；模型文件放 `~/models/`；新端口先查占用（建议 8800 模型 / 8900 A2UI）。
9. **下载慢**：HuggingFace 直连慢就换 `HF_ENDPOINT=https://hf-mirror.com`。
10. **mlx_lm.server 路径 id**：请求 `model` 填 repo id 会触发 HF 按需下载（挂死）。必须填本地路径 id（`/Users/voxlab/models/Qwen3-4B-4bit`）。
11. **无 Xcode 编译**：本机 CLT 拼接安装（版本戳不匹配 + 2023 残留 modulemap）。用 `~/tchain`（克隆工具链）+ `~/sdk152patched`（版本戳补丁 SDK），`app/build.sh` 已写死。
12. **无录屏/无障碍权限**：screencapture 只拍得到壁纸。App 用 `NSView.cacheDisplay` 自渲染自截。
13. **截图竞态（M5 实测踩坑）**：patch 应用（`DispatchQueue.main.async` + @Published）与 SwiftUI commit 之间有窗口；交互后立刻 `cacheDisplay` 会拍到未 commit 的旧树。自测截图必须在交互后 ≥2s。
14. **对照实验公平口径**：token 账本首测 ratio 2.17「失败」是口径不公（chat 只要 150 字 vs A2UI 要全结构）。对照必须同等信息需求。
15. **venv 解释器路径**：`Path(".venv/bin/python").resolve()` 会穿透 venv 符号链接变成系统 python（丢失 site-packages）。编排脚本里用 `.absolute()`。
16. **后台 App timer 合并（M7 实测踩坑，05_pantry 连环回归的根因）**：无人值守跑的 App 没有用户焦点，macOS 把它降级（STAT=SN、NI=5）并把主队列 timer 合并到秒级激活窗口——68.5/70.5/72.5s 的三个闭包在 73.05s 背靠背连跑，tab 赋值和截图只隔 1ms，SwiftUI 没机会 commit，`cacheDisplay` 画了旧树（表象=「状态已变但 UI 不刷新」假象）。`ProcessInfo.beginActivity` 只立 power assertion、**挡不住这个**。修法在 snapshot() 里：先 `RunLoop.main.run(until: +0.05s)` 让 runloop 转一圈完成 SwiftUI commit 再画。另外排障脚本里 `cmd | head &` 的 `$!` 是 head 的 pid，kill 不到 App——后台起进程不要接管道。

17. **基线数字跨改动对比先核场景**：g3 apply p50 从 2.37ms「涨」到 4.4ms 不是
    性能退化——M7 分批后 1007 ops 从单帧变成 800+207 两帧，2 样本的 p95=最大帧
    + 单次计时无 GC 控制，一次 GC 抖动即 8.5ms 打爆门。修正：与 fps_5000 同纪律
    （gc.disable + 计时外 deepcopy 重放 3 遍取 min）→ p95 1.43-1.64ms 稳定。
    对比两个数字前先确认：帧构成、样本数、计时纪律是否一致。

18. **pkill 模式失配 = 假重启**：server 起法是 `python -m server`（模块名不带
    .server 后缀），`pkill -f "server.server"` 匹配不上——老进程一直占着 8900，
    新实例绑端口失败即死，nohup 日志还被下一次启动覆盖，什么都看不到。修法：
    pkill 模式与实际命令行一致；每次重启后 `lsof -tiTCP:8900` 查 PID + 进程
    启动时间；对比「生效中代码」前先确认进程是新的。

19. **双回归并发互踩 = 系统性假 FAIL**：两份 regression.py 同时跑（上会话
    遗留未记录 + 本会话盲起），cold_launch 步「杀残留 KitchenPass」会杀掉
    另一份回归 soak 中的 App（RSS 归 0、WS EOF 无 close frame、detach 日志
    一片）；visual autotest 快照写同一目录互相污染基准。起回归前必须
    `pgrep -fl "probes/regression.py"` 查遗留；会话收尾必须把仍在跑的后台
    任务（PID + 日志路径）记进 AUDIT_LOG。判定「新代码引入回归」前先排除
    环境互踩：单独复跑涉事探针，健康则是编排污染。

20. **pkill -f "server" 一条杀俩**：`mlx_lm.server`（模型 8800）和 `python -m server`
    （host 8900）的命令行都含 "server"——清理隔离调试进程用宽模式会把 live
    全链路连坐杀掉（M25 踩过：模型+host 双双误杀）。清理只能用 PID 或
    `lsof -tiTCP:<端口>` 精确指定；杀完必查 8800/8900 双活。

21. **树跑在 send 前面（M43 踩坑）**：`_safe_emit` 是先 `patch_frame`
    （改权威树 + 出帧）再 fanout 发送——客户端挂死时树照样长完。
    所以「resume 快照内容齐全」**不能**证明发送没堵；反过来「快照缺内容」
    也测不出 fanout 饿死（快照永远拿到树当前最新版）。要测 fanout 存活，
    必须让被观察 session 在观察者 join 之后还有 emit（如 model_qa
    持续出题），看它能否继续收到 patch。

22. **内核缓冲自动调优会吞掉洪水（M43 踩坑）**：macOS loopback 上正常
    读得快的客户端，收缓冲会自动调优涨到 ~8MB（maxsockbuf）+ server
    发送缓冲 ~4MB（autosndbufmax）≈ 12.5MB 的 sink——单锅 9MB 流量
    全被吞掉，server 侧 send 从未 jam、判据全部落空还不自知（表象：
    「探针过了」但根本没测到东西）。构造背压场景的流量必须 2 倍于
    硬上限；裸 TCP 探缓冲（客户端读一次就睡）会得到 ~500KB 的假小值，
    因为自动调优取决于持续读速率——测量方法本身会改变被测对象。

23. **多实例共享 UserDefaults 域 + 3 位随机 sid（M44 踩坑）**：两个
    KitchenPass 实例共用 voxlab.kitchenpass 域，`persistSessions()` 是
    「本进程 sessions 全量覆盖」语义（last-writer-wins），closeSession
    是「读-滤-写」RMW——两个进程交错写时各自的缓存视图不同步，最终
    内容取决于最后一次写。叠加 openSession 的 sid 随机空间只有
    100...999（900 个值）：双实例同模板开锅 1/900 撞号，第二个 App 的
    open 被 session_exists 静默拒绝（.failure 只处理 unknown_session），
    锅少一口后 autotest 44.2s 的 prefix(6) 清理把仅剩的 6 口活锅全关，
    最后一次 close 写出**空数组**——multi_app 的 persist 判据 FAIL
    （回归 round 2 实测，1.2%/轮 的概率）。修法三件套：sid 随机空间
    扩到 90 万、session_exists 换号重发（开锅不静默丢失）、清理步骤加
    count > 6 护栏。教训：(a) 「概率性 FAIL」先算碰撞概率再定性 flake；
    (b) server 日志是进程级取证金矿（pause 行数 = 各 App 存活锅数的
    直接证据）；(c) 探针注入 sid 改写时必须把 server 错误回包的 detail
    改回原始 sid——App 的重试簿记靠它自己发出去的 sid 查表。

24. **握手帧直发同样会挂死 drain（M45）**：给 fanout 的 host.send 包了
    超时（M43）不等于整个出向路径安全——on_open/on_resume/on_close 的
    握手帧（initial/ready/snapshot/ack）在 drain 消息循环里裸 await，
    撞上背压暂停的 transport 同样无限期挂死，且后果更隐蔽：on_open
    挂在 ready 上时剧本任务根本没创建（session 注册成僵死骨架，
    resume 只拿到 initial 树、0 patch）。教训：(a) 「消息循环里的每个
    await send 都要背压保护」，修一处别只盯那一处；(b) 探针重构会改
    变被测时间线（staggered 建树/断开时刻后移），依赖固定采样序号的
    判据（如 `rss_samples[4:]`）会口径漂移——判据窗口要锚事件
    （server 日志 cut 时刻）而非锚序号；(c) 锚 "connection closed"
    做窗口起点的坑：探针自己的中途连接也会产生这行，把锚点拖出采样
    窗口，触发 fallback 后看似还能跑但判据已失真。
25. **`await` 无 I/O 等待时不是真 yield，连背压检测都会失效（M48）**：
    asyncio 里 `await ws.send(x)` 在 transport 未满时同步走完（write
    进用户态缓冲直接返回）——不含 I/O 等待的协程连续 await 上百次
    也不会把控制权交回事件循环。两个后果：(a) 模板剧本的同步段
    （30000×isdir 建树 + 连续 emit）独占循环 ~5s，期间其他连接的
    握手/交互/心跳全冻结；(b) 更隐蔽的：**事件循环不跑，
    `pause_writing` 回调就没机会触发**，ws.send 永不挂起——数据无界
    堆进 transport 用户态写缓冲（实测 RSS 冲 ~296MB、cut 0 条、慢
    消费者表面「没 jam」，其实是背压信号灯坏了）。修法：emit 前加
    `await asyncio.sleep(0)`。教训：单测用「probe 协程必须在相邻两次
    emit 之间被调度」证明让出（`seen_at < 总帧数`），比探针端到端
    更确定——探针里红绿都可能因为时序随机而摇摆。
26. **resume 重置共享计数器前先想 fanout（M48）**：`snapshot_frame`
    里的 `self.seq = 0` 在「resume 的就是断连重连的自己」这一假设下
    无害，但 fanout（多 viewer）之后，一个 co-viewer 的 resume 会把
    整条 session 的 seq 空间倒退——一直在线的 viewer 看到回卷重放
    （1..k 后又来 1,2,…），客户端 seq 防护把后续帧全当过期丢掉。教训：
    (a) 任何「重置 per-session 状态」的操作在多连接共享时都是全局
    副作用；(b) 探针判据 `seq == list(range(1, n+1))` 只验证了「从 1
    连续」，验证不了「不倒退」——修后口径是「从快照 initial.seq+1
    连续」；(c) 客户端 initial 处理按帧值落 lastSeq（而不是假定 0）
    让这次协议修复零客户端改动。
27. **服务端行为演进后，探针假件有两类隐形过时（M50）**：(a) HTTP 假
    模型端点不解析请求体、统一回固定形状——当 server 改发
    `stream: true`，假端点回的普通 JSON 对 `_stream_sync` 是「无
    data: 行」→ 0 个 delta → 答案空：不炸、不 error、badge 还是
    「成功」路径——静默空答案是最隐蔽的失败形状，判据若不查内容就
    假 PASS（M50 首轮 4 探针 FAIL 恰恰是因为判据查了 badge 终态）。
    修法收敛：probes/_fakes.py 统一 wants_stream + send_openai，
    新假端点一律走它。(b) 组件从「add 即终态」改「add 初始 + replace
    终态」后，判据从 **add ops** 收集文本读到的是中间态（「生成中」）
    ——判据要么树重建（initial + apply_patch），要么查 replace。另：
    树重建函数若被重入，`f["root"]` 是帧列表里的持久对象，不 deepcopy
    的话 remove 已失效、add 再插一遍 → 一棵树重复叠加（badge 数随调用
    次数递增的诡异形状就是这么来的）。

28. **回归期间一个 App 实例都不能多起（M57 期间踩坑）**：验证二进制
    版本（这个 build 里有没有某个自测模式）想当然起了个 KitchenPass
    跑 15 秒——它与回归 multi_app 步骤的双实例共享
    `voxlab.kitchenpass` defaults 域，退出时把空 session 数组写进
    共享域，恰落在 multi_app 的 persist 检查窗口 → round 2 假 FAIL
    （round 1/3 同代码 PASS，唯一变量是外来 App 同窗存活）。教训：
    (a) 回归运行期间任何 KitchenPass 实例（哪怕非 autotest 普通模式）
    都是共享域写者；验证二进制版本用源码 git 状态 + 编译时间戳推断，
    红测/绿测等回归结束再做；(b) multi_app 类 FAIL 先查「同窗是否有
    外来 App」再定性代码回归（`ps -wwE` 能看每个实例的
    A2UI_SNAPSHOT_DIR，区分归属）。
