// A2UIClient.swift —— WebSocket 连接 + session 生命周期 + 帧应用。
// tab = 锅 = harness session：开 tab 即 session.open，切前台后台即 tab 生命周期，关 tab 即 session.close。
import Foundation
import Combine
import SwiftUI

// MARK: - 单个 session 的状态

final class A2Session: ObservableObject, Identifiable {
    let id: String
    let template: String
    let title: String
    @Published var tree: A2Node?
    @Published var lastSeq = 0
    @Published var closed = false
    @Published var hasNew = false   // 不在看它时来了新帧（通知红点）

    init(id: String, template: String, title: String) {
        self.id = id
        self.template = template
        self.title = title
    }
}

// MARK: - host 连接

let A2UI_DEBUG_ON = ProcessInfo.processInfo.environment["A2UI_DEBUG"] == "1"

final class A2Host: ObservableObject {
    @Published var sessions: [A2Session] = []
    /// 收到过任何帧（=「曾经连上过」——冷启动首帧前不算掉线，横幅不闪）
    @Published var connected = false
    @Published var everConnected = false
    @Published var lastError: String?
    /// 断线横幅判定：曾连上过（首帧到过）但现在收不到帧。
    var offline: Bool { everConnected && !connected }
    /// M55 开锅失败等一次性提示（toast，3s 自动消失）
    @Published var notice: String?
    private var noticeTask: Task<Void, Never>?

    private var task: URLSessionWebSocketTask?
    private var session = URLSession.shared
    private var pendingInitial: [String: A2Node] = [:]   // initial 先于 ready 到达时缓存
    /// 离线队列条目（M47：带提交序）。send 失败的回调是**异步**的——多条
    /// 失败回队的完成顺序与提交顺序无关，append 回队会把队列打乱，cap 丢
    /// 队头丢的就不再是提交最早的（M40 判据首见：60 条 tap 断连重放，
    /// 中段 value 40 被挤掉——回归 1/3 轮间歇）。seq 让 FIFO 回到
    /// 「按提交顺序丢最旧」，与回队时序无关。
    struct OutboxItem {
        let seq: Int
        let msg: [String: Any]
    }
    var outbox: [OutboxItem] = []                 // 按 seq 升序（测试可读 .msg）
    private var sendSeq = 0                       // 提交序（含直发路径）
    private let outboxCap = 50                            // 上限防涨爆（FIFO 丢最旧）
    static let shared = A2Host()
    // 故障演练用隔离实例时可配（默认 8900）
    let url = URL(string: ProcessInfo.processInfo.environment["A2UI_HOST_URL"]
                    ?? "ws://localhost:8900/a2ui")!
    private let persistKey = "a2ui.session_ids"

    var onReady: ((A2Session) -> Void)?
    /// 冷启动计时用：第一个 frame.initial 到达（网络回调线程触发，恰一次，
    /// 带 session id——冷启动门要验证首帧就是新开的那口锅）。返回 false
    /// = 不消费（残留 sid 的 resume 回放帧抢首帧，M86 实录），继续等下一个
    var onFirstInitial: ((String) -> Bool)?
    /// M86：逐帧「应用完成」回调（main queue，排在 apply 之后）——冷启动 ×
    /// 重矩阵门要量内容就绪时刻（骨架 initial 之后首个大 patch 落地）。
    var onFrameApplied: ((A2Frame) -> Void)?

    /// 「这个 session 正被用户盯着看吗」（通知红点的判定源，main.swift 注入：
    /// tab 在灶台 && 当前详情就是它）。看着的锅来帧不打扰，没看的来帧亮红点。
    var isWatched: ((String) -> Bool)?

    // ------------------------------------------------ session id 持久化（跨 App 重启）

    private func persistSessions() {
        // 只记最近 12 个（≈3 轮 autotest 的量）：自测反复跑会无限累积 id，
        // 启动时全部 resume 会拖慢 server 也拖慢自己（server 重启后会被
        // unknown_session 批量清掉，本来就是暂态）。
        let ids = sessions.map(\.id)
        UserDefaults.standard.set(ids.count > 12 ? Array(ids.suffix(12)) : ids,
                                   forKey: persistKey)
    }

    /// 已知的 session id（本连接内存 + 上次退出时的存量）。
    private func knownIds() -> [String] {
        let stored = UserDefaults.standard.stringArray(forKey: persistKey) ?? []
        let current = sessions.map(\.id)
        var seen = Set<String>()
        return (stored + current).filter { seen.insert($0).inserted }
    }

    // ------------------------------------------------ 连接

    func connect() {
        guard task == nil else { return }
        let t = session.webSocketTask(with: url)
        t.maximumMessageSize = 4 << 20   // 默认 1MB 装不下重列表 patch（server 已分批，双保险）
        task = t
        t.resume()
        receiveLoop()
        // M54：connected 不再在 connect() 乐观置位——首条成功 receive 才算
        // 真连上（断线横幅语义精确：不闪、不误报）
        // 离线队列先重放（断线期间排队的 openSession/interaction），
        // 再 resume —— 排队的新锅在重连后立刻开火。重放带原 seq：
        // 再失败回队仍归原位，保序不因重放轮次漂移。
        let queued = outbox
        outbox = []
        for item in queued {
            send(item.msg, seq: item.seq)
        }
        // M4/M7：把记得的 session 都 resume（server 回放权威树）。
        // 重连场景内存里的 session 也要 resume（server 树才是权威）。
        for sid in knownIds() {
            send(["type": "session.resume", "session_id": sid])
        }
    }

    private func scheduleReconnect() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.0) { [weak self] in
            guard let self, self.task == nil else { return }
            self.connect()
        }
    }

    private func receiveLoop() {
        task?.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .failure(let e):
                DispatchQueue.main.async {
                    self.connected = false
                    self.lastError = "连接断开: \(e.localizedDescription)"
                }
                self.task = nil
                self.scheduleReconnect()   // M7：断线 2s 后自动重连 + resume
            case .success(let msg):
                // M54：首条成功 receive = 真连上（供断线横幅判定）
                if !self.connected {
                    DispatchQueue.main.async {
                        self.connected = true
                        self.everConnected = true
                    }
                }
                switch msg {
                case .string(let s): self.handle(text: s)
                case .data(let d): self.handle(text: String(data: d, encoding: .utf8) ?? "")
                @unknown default: break
                }
                self.receiveLoop()
            }
        }
    }

    private func send(_ obj: [String: Any], seq: Int? = nil) {
        sendSeq += 1
        let s = seq ?? sendSeq
        guard let data = try? JSONSerialization.data(withJSONObject: obj),
              let text = String(data: data, encoding: .utf8) else { return }
        guard let t = task else {
            // 离线队列：断线期间的发送不丢，重连后重放（上限 50 FIFO）
            enqueue(obj, seq: s)
            return
        }
        t.send(.string(text)) { [weak self] err in
            // 发进垂死连接也算失败（重连尝试窗口内 task 短暂非 nil）——回队。
            // 带原提交序归位：失败回调异步乱序到达，append 会打乱队列，
            // cap 丢队头就丢了中段条目（OutboxItem 注释）
            if err != nil {
                DispatchQueue.main.async { self?.enqueue(obj, seq: s) }
            }
        }
    }

    private func enqueue(_ obj: [String: Any], seq: Int) {
        if let i = outbox.firstIndex(where: { $0.seq > seq }) {
            outbox.insert(OutboxItem(seq: seq, msg: obj), at: i)
        } else {
            outbox.append(OutboxItem(seq: seq, msg: obj))
        }
        if outbox.count > outboxCap {
            outbox.removeFirst()   // 队头 = seq 最小 = 提交最早
        }
    }

    // ------------------------------------------------ session 生命周期

    /// 一次性提示：显示 3s 自动消失（新提示会重置计时）。
    func showNotice(_ text: String) {
        DispatchQueue.main.async {
            self.notice = text
            self.noticeTask?.cancel()
            self.noticeTask = Task { [weak self] in
                try? await Task.sleep(nanoseconds: 3_000_000_000)
                guard !Task.isCancelled else { return }
                self?.notice = nil
            }
        }
    }

    /// 开锅簿记：sid → (模板, 参数, 已重试次数)。sid 撞号（session_exists，
    /// 双实例同模板随机撞号）时换新号重发——开锅请求不因撞号静默丢失。
    private var openAttempts: [String: (String, [String: Any], Int)] = [:]

    @discardableResult
    func openSession(template: String, params: [String: Any] = [:]) -> String {
        connect()
        let sid = "tab_\(template)_\(Int.random(in: 100000...999999))"
        openAttempts[sid] = (template, params, 0)
        send(["type": "session.open", "session_id": sid,
              "template": template, "params": params])
        return sid   // M86：调用方（launch 测试）用它守卫只量自己开的锅
    }

    /// 撞号重发（bookkeeping 内部用）。
    private func reopenSession(template: String, params: [String: Any], tries: Int) {
        let sid = "tab_\(template)_\(Int.random(in: 100000...999999))"
        openAttempts[sid] = (template, params, tries)
        send(["type": "session.open", "session_id": sid,
              "template": template, "params": params])
    }

    func closeSession(_ sid: String) {
        send(["type": "session.close", "session_id": sid])
        UserDefaults.standard.set(
            (UserDefaults.standard.stringArray(forKey: persistKey) ?? [])
                .filter { $0 != sid }, forKey: persistKey)
        DispatchQueue.main.async {
            self.sessions.removeAll { $0.id == sid }
        }
    }

    func interact(_ sid: String, nodeId: String, event: String, value: Any? = nil) {
        var msg: [String: Any] = ["type": "interaction", "session_id": sid,
                                   "node_id": nodeId, "event": event]
        if let v = value { msg["value"] = v }
        send(msg)
    }

    /// tab 生命周期：灶台切后台时剧本在 emit 点挂起（patch 停产、seq 冻结），
    /// 切回 unpause 原序续流——后台 tab 不烧模型、不产帧。
    func sendPause(_ sid: String) {
        send(["type": "session.pause", "session_id": sid])
    }

    func sendUnpause(_ sid: String) {
        send(["type": "session.unpause", "session_id": sid])
    }

    func pauseAll() {
        for s in sessions { sendPause(s.id) }
    }

    func unpauseAll() {
        for s in sessions { sendUnpause(s.id) }
    }

    // ------------------------------------------------ 帧处理

    private static func dbg(_ s: String) {
        guard ProcessInfo.processInfo.environment["A2UI_DEBUG"] == "1" else { return }
        FileHandle.standardError.write((s + "\n").data(using: .utf8)!)
    }

    /// internal：深帧防御自测（A2UI_DEEPTEST）直灌原始帧文本
    func handle(text: String) {
        guard let data = text.data(using: .utf8), let frame = A2Frame.parse(data) else {
            A2Host.dbg("[a2ui] UNPARSEABLE frame: \(text.prefix(300))")
            return
        }
        switch frame {
        case .patch(let f):
            A2Host.dbg("[a2ui] patch sid=\(f.session_id) seq=\(f.seq) ops="
                       + f.ops.map { op -> String in
                           op.op + (op.target.map { "(\($0))" } ?? "")
                               + (op.node.map { " node:\($0.type) id:\($0.id)" } ?? "")
                       }.joined(separator: ","))
        case .initial(let f):
            A2Host.dbg("[a2ui] initial sid=\(f.session_id) seq=\(f.seq)")
            if let cb = onFirstInitial, cb(f.session_id) {
                onFirstInitial = nil   // 恰一次（被接受的 initial 才算数）
            }
        default: break
        }
        DispatchQueue.main.async {
            self.apply(frame)
            if let cb = self.onFrameApplied { cb(frame) }   // M86：apply 之后
        }
    }

    // M70：树深度上限——server 侧（proto M69）限深 32 挡正常流，MITM
    // 旁路的超深帧是 App 自己的防线（1 万层树实测能过 JSONDecoder 进
    // 树，之后 A2Tree.find/NodeView 递归必炸栈）。App 档位放宽一档做纵深
    static let MAX_DEPTH = 64

    /// 迭代算节点深度（不能递归——超深树就是它要挡的东西）
    static func nodeDepth(_ n: A2Node) -> Int {
        var best = 0
        var stack = [(n, 0)]
        while let (cur, d) = stack.popLast() {
            best = max(best, d)
            for c in cur.kids { stack.append((c, d + 1)) }
        }
        return best
    }

    func apply(_ frame: A2Frame) {   // internal：seq 防护自测（A2UI_SEQTEST）直灌帧
        switch frame {
        case .initial(let f):
            if Self.nodeDepth(f.root) > Self.MAX_DEPTH {
                A2Host.dbg("[a2ui] drop deep initial sid=\(f.session_id) "
                           + "depth>\(Self.MAX_DEPTH)")
                return
            }
            if let s = sessions.first(where: { $0.id == f.session_id }) {
                s.tree = f.root
                s.lastSeq = f.seq
            } else {
                pendingInitial[f.session_id] = f.root
            }
        case .patch(let f):
            if let deep = f.ops.compactMap({ $0.node }).map(Self.nodeDepth).max(),
               deep > Self.MAX_DEPTH {
                A2Host.dbg("[a2ui] drop deep patch sid=\(f.session_id) "
                           + "seq=\(f.seq) depth=\(deep)>\(Self.MAX_DEPTH)")
                return
            }
            if let s = sessions.first(where: { $0.id == f.session_id }) {
                // M10 seq 防护：过期/重复（≤lastSeq）丢掉；缺帧（>lastSeq+1）
                // 说明树已落后，patch 错位应用会脏树——拉权威树自愈。
                if f.seq <= s.lastSeq {
                    A2Host.dbg("[a2ui] drop stale patch sid=\(f.session_id) "
                               + "seq=\(f.seq) lastSeq=\(s.lastSeq)")
                    return
                }
                if f.seq > s.lastSeq + 1 {
                    A2Host.dbg("[a2ui] patch gap sid=\(f.session_id) "
                               + "seq=\(f.seq) lastSeq=\(s.lastSeq) -> resume")
                    // 冻结：resume 回放的 initial（seq=0）会重置；期间所有
                    // patch 一律丢——树落后时任何 patch 都是错位应用。
                    s.lastSeq = .max
                    send(["type": "session.resume", "session_id": f.session_id])
                    return
                }
                guard let tree = s.tree else { return }
                // M7：patch 应用包动画——骨架→内容/挪行有过渡，不是硬切
                let _t0 = CFAbsoluteTimeGetCurrent()
                let _new = A2Tree.apply(tree, ops: f.ops)   // 客户端只 apply，diff 在服务端
                if A2UI_DEBUG_ON {
                    A2Host.dbg(String(format: "[a2ui] apply cost: %.2fms (ops=%d)",
                                       (CFAbsoluteTimeGetCurrent() - _t0) * 1000,
                                       f.ops.count))
                }
                withAnimation(.easeOut(duration: 0.18)) {
                    s.tree = _new
                }
                s.lastSeq = f.seq
                if let watched = isWatched, !watched(f.session_id) {
                    s.hasNew = true   // 没在看的锅来了新帧：红点（tab + 锅卡）
                }
                if A2UI_DEBUG_ON {
                    A2Host.dbg("[a2ui] applied seq=\(f.seq); ap in tree: "
                               + String(A2Tree.find("ap", in: s.tree!, parent: nil,
                                                    siblings: []) != nil)
                               + "; root kids: "
                               + (s.tree?.kids.map(\.id).joined(separator: ",") ?? ""))
                }
            }
        case .ready(let f):
            if let s = sessions.first(where: { $0.id == f.session_id }) {
                // resume 场景：session 已在（内存态），只补树
                if let root = pendingInitial.removeValue(forKey: f.session_id) {
                    s.tree = root
                    s.lastSeq = 0   // initial 已重放，续流从 1 重新数
                }
                return
            }
            let s = A2Session(id: f.session_id, template: f.template, title: f.title)
            if let root = pendingInitial.removeValue(forKey: f.session_id) {
                s.tree = root
            }
            sessions.append(s)
            openAttempts.removeValue(forKey: f.session_id)
            persistSessions()
            onReady?(s)
        case .failure(let e):
            // resume 了 server 已不认识的 session（TTL 过期等）：清掉记录
            if e.code == "unknown_session", let sid = e.detail {
                UserDefaults.standard.set(
                    (UserDefaults.standard.stringArray(forKey: persistKey) ?? [])
                        .filter { $0 != sid }, forKey: persistKey)
                sessions.removeAll { $0.id == sid }
            } else if e.code == "session_exists", let sid = e.detail,
                      let (tpl, params, tries) = openAttempts.removeValue(forKey: sid),
                      tries < 2 {
                // sid 撞号（双实例同模板）：换新号重发，开锅不静默丢失
                reopenSession(template: tpl, params: params, tries: tries + 1)
            }
            // 其余失败（server_busy：M46 registry 满被拒——不重试，server
            // 过载时客户端退避重试只会火上浇油）也要清簿记：openAttempts
            // 只在 .ready 清，失败不清的话每口被拒的锅漏一条字典项。
            // FrameError 的 session_id 是 server 侧补的字段（M46），
            // 旧 server 只有 detail
            if e.code != "session_exists",
               let sid = e.sessionId ?? e.detail {
                openAttempts.removeValue(forKey: sid)
            }
            // M55：开锅被拒（server_busy 等）不再静默——用户点了「起新锅」
            // 却什么都没发生是真实 App 不可接受的。toast 提示 3s。
            if e.code == "server_busy" {
                showNotice("开锅被拒：服务器忙，稍后再试（\(e.code)）")
            }
        case .other:
            break
        }
    }
}
