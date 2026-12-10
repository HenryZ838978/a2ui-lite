// Main.swift —— App 壳：手机形态窗口（390×844 逻辑尺寸、禁自由 resize）+ 底部 tab。
// 无 Xcode 工程：AppKit 手起 NSApplication，swiftc 直编 .app bundle。
import AppKit
import SwiftUI

// MARK: - 截图与自测（无障碍/录屏权限都没有，App 自己渲染自己截）

extension AppDelegate {
    /// M95：ScrollStress 尾滚到底锚稳住后的滚动末位置快照
    /// （M96：通知 object 传模板名 sv_<tpl> 按模板命名）
    @objc func onScrollSnapBottom(_ n: Notification) {
        snapshot((n.object as? String) ?? "nm_scroll_bottom")
    }

    /// 把窗口内容渲染成 PNG（cacheDisplay 不经 WindowServer，无需录屏权限）。
    func snapshot(_ name: String? = nil) {
        guard let view = window?.contentView else { return }
        // 状态变更与截图若在同一 tick（后台 App 被 timer 合并时会发生），
        // SwiftUI 的 body 重算 + layer commit 排在 main queue 上还没执行——
        // cacheDisplay 会直接画旧 layer 树。先让 runloop 转一圈完成 commit。
        RunLoop.main.run(until: Date().addingTimeInterval(0.05))
        view.needsDisplay = true
        let bounds = view.bounds
        guard bounds.width > 1, bounds.height > 1 else { return }
        let rep = NSBitmapImageRep(bitmapDataPlanes: nil,
                                   pixelsWide: Int(bounds.width),
                                   pixelsHigh: Int(bounds.height),
                                   bitsPerSample: 8, samplesPerPixel: 4,
                                   hasAlpha: true, isPlanar: false,
                                   colorSpaceName: .deviceRGB,
                                   bytesPerRow: 0, bitsPerPixel: 0)
        rep?.size = bounds.size
        NSGraphicsContext.saveGraphicsState()
        if let ctx = NSGraphicsContext(bitmapImageRep: rep!) {
            NSGraphicsContext.current = ctx
            view.cacheDisplay(in: bounds, to: rep!)
        }
        NSGraphicsContext.restoreGraphicsState()
        guard let data = rep?.representation(using: .png, properties: [:]) else { return }
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? NSTemporaryDirectory()
        let n = name ?? env["A2UI_SNAPSHOT_NAME"] ?? "snap"
        let url = URL(fileURLWithPath: dir).appendingPathComponent("\(n).png")
        try? data.write(to: url)
        lastSnapPath = url.path
    }

    /// 无人值守自测：定时开 session / 进详情 / 切 tab / 截图，产出验收素材。
    /// 截图竞态两重坑（都已在 snapshot() 里保底）：(1) patch 应用与 SwiftUI commit
    /// 有窗口，交互后需 ≥2s 再截；(2) 后台 App 被系统合并 timer，多个闭包可能
    /// 同 tick 背靠背执行——状态赋值后 SwiftUI 没机会 commit 就被 cacheDisplay
    /// 画了旧树（05_pantry 曾因此一直截到灶台），snapshot() 里先让 runloop 转一圈。
    func runAutotest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_snaps"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let q = DispatchQueue.main
        let t0 = CFAbsoluteTimeGetCurrent()
        func step(_ name: String) {
            if env["A2UI_DEBUG"] == "1" {
                FileHandle.standardError.write(
                    ("[autotest] \(name) at +\(String(format: "%.3f", CFAbsoluteTimeGetCurrent() - t0))s\n")
                        .data(using: .utf8)!)
            }
        }
        step("launched")
        q.asyncAfter(deadline: .now() + 70.5) {
            step("tab->pantry before=\(AppNav.shared.tab)")
            AppNav.shared.tab = .pantry
            step("tab->pantry after=\(AppNav.shared.tab)")
        }
        q.asyncAfter(deadline: .now() + 72.5) {
            step("snap05 tab=\(AppNav.shared.tab)")
            self.snapshot("05_pantry")
        }
        q.asyncAfter(deadline: .now() + 1.0) { step("snap01") ; self.snapshot("01_shell") }
        // M4：重启后第一批锅卡 = session.resume 恢复的存量（新锅 3.5s 才起）
        q.asyncAfter(deadline: .now() + 2.0) { self.snapshot("07_resumed_pots") }
        q.asyncAfter(deadline: .now() + 3.5) {
            A2Host.shared.openSession(template: "dir_inventory",
                                      params: ["path": "proto"])
        }
        q.asyncAfter(deadline: .now() + 4.8) {
            // 取刚开的这口 dir_inventory（resume 回来的历史锅也是这个模板，
            // 但排在前面——last 才是 3.5s 新开的；first 会随运行历史漂移）
            if let dir = A2Host.shared.sessions.last(where: { $0.template == "dir_inventory" }) {
                AppNav.shared.detail = dir.id
            }
        }
        q.asyncAfter(deadline: .now() + 5.3) { self.snapshot("02_dir_detail") }
        q.asyncAfter(deadline: .now() + 5.8) {
            A2Host.shared.openSession(template: "text_summary", params: [:])
        }
        q.asyncAfter(deadline: .now() + 7.3) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 14.3) { self.snapshot("03_text_detail") }
        // M5：审批 L2 全链路（出卡 → 确认 → move 进已清区）
        q.asyncAfter(deadline: .now() + 15.8) {
            A2Host.shared.openSession(template: "clean_sweep",
                                      params: ["path": "proto"])
        }
        q.asyncAfter(deadline: .now() + 17.8) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 19.5) {
            if let sid = A2Host.shared.sessions.last?.id {
                A2Host.shared.interact(sid, nodeId: "btn_00", event: "tap")
            }
        }
        // 注意：截图必须离交互 ≥2s——patch 应用与 SwiftUI commit 有竞态窗口
        q.asyncAfter(deadline: .now() + 22.0) { self.snapshot("08_approval_l2") }
        q.asyncAfter(deadline: .now() + 23.5) {
            if let sid = A2Host.shared.sessions.last?.id {
                A2Host.shared.interact(sid, nodeId: "ap", event: "confirm")
            }
        }
        q.asyncAfter(deadline: .now() + 25.5) { self.snapshot("09_after_confirm") }
        q.asyncAfter(deadline: .now() + 26.5) {
            A2Host.shared.openSession(template: "model_qa", params: ["n": 5])
        }
        q.asyncAfter(deadline: .now() + 28.5) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        // M7：通知红点——第二锅在用户看第一锅详情时来帧（没被盯着）→ 红点。
        // model_qa B 之外再开一口 dir_inventory：无模型、patch 秒到——红点场景
        // 不随模型响应时机漂移（视觉回归的确定性锚点）
        q.asyncAfter(deadline: .now() + 29.5) {
            A2Host.shared.openSession(template: "model_qa", params: ["n": 5])
        }
        q.asyncAfter(deadline: .now() + 31.0) {
            A2Host.shared.openSession(template: "dir_inventory",
                                      params: ["path": "proto"])
        }
        q.asyncAfter(deadline: .now() + 42.5) { self.snapshot("11_badge_tab") }
        q.asyncAfter(deadline: .now() + 44.0) { AppNav.shared.popRoot = true }
        // 截图前清掉前面几张 resume 回来的死锅（剧本早停、永不产帧）——
        // 带 hasNew 的锅（dir@31 等）沉在列表底部，不清就被顶出视口
        q.asyncAfter(deadline: .now() + 44.2) {
            // 锅总数 ≤6 时不清：域空（cold_launch 清过 persist）或某次开锅
            // 失败时 prefix(6) 会把全部活锅关掉，persist 期末被写成空数组
            // （multi_app 判据 FAIL，实测 round 2 撞号场景抓到过）
            guard A2Host.shared.sessions.count > 6 else { return }
            for s in A2Host.shared.sessions.prefix(6) {
                A2Host.shared.closeSession(s.id)
            }
        }
        q.asyncAfter(deadline: .now() + 45.5) { self.snapshot("12_badge_cards") }
        // M7：后台 tab 往返——model_qa 流期间切「我的」（pauseAll 剧本挂起），
        // 5s 后切回（unpauseAll 原序续流），04 截图证明 5/5 全到不丢
        q.asyncAfter(deadline: .now() + 52.0) { AppNav.shared.tab = .pantry }
        q.asyncAfter(deadline: .now() + 57.0) { AppNav.shared.tab = .kitchens }
        q.asyncAfter(deadline: .now() + 58.0) {
            if let s = A2Host.shared.sessions.first(where: { $0.template == "model_qa" }) {
                AppNav.shared.detail = s.id
            }
        }
        // M7：Token 账本（模型调用流水进 UI，纯 replace 更新）
        q.asyncAfter(deadline: .now() + 32.0) {
            A2Host.shared.openSession(template: "ledger", params: [:])
        }
        q.asyncAfter(deadline: .now() + 34.5) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 36.5) { self.snapshot("10_token_ledger") }
        q.asyncAfter(deadline: .now() + 38.0) { AppNav.shared.popRoot = true }
        q.asyncAfter(deadline: .now() + 40.0) {
            // 回到 model_qa 详情（04 的语义），此后验证后台 tab 往返
            if let s = A2Host.shared.sessions.first(where: { $0.template == "model_qa" }) {
                AppNav.shared.detail = s.id
            }
        }
        // M7：后台 tab 往返的时间线已上移到 52.0/57.0（给 badge 场景让窗口）
        q.asyncAfter(deadline: .now() + 68.5) {
            step("snap04 begin")
            self.snapshot("04_model_qa_detail")
            step("snap04 end")
        }
    }
}

extension Notification.Name {
    static let switchTab = Notification.Name("a2ui.switchTab")
}

/// M58 字号档位：缩放系数（macOS SwiftUI 的 dynamicTypeSize 环境对
/// text style 实测不缩放——.xxLarge/.accessibility5 都无效，最小实验
/// 见 AUDIT 2026-12-05 17:50Z——改手动基准×系数，见 kf()）。
/// UserDefaults 持久化。
enum TextSize: Int, CaseIterable {
    case small, regular, large, xlarge
    /// 基准 pt 的乘数：小 0.85 / 标准 1.0 / 大 1.15 / 特大 1.35。
    var scale: CGFloat { [0.85, 1.0, 1.15, 1.35][rawValue] }
    var label: String { ["小", "标准", "大", "特大"][rawValue] }
}

/// M58 全局字体入口：text style 基准 pt × 档位系数。所有内容文字
/// 经 kf() 走（图标 .system(size:) 固定不缩放）；各内容视图
/// @ObservedObject AppTheme.shared 保证切档即重渲染。
func kf(_ style: Font.TextStyle, _ weight: Font.Weight? = nil) -> Font {
    let base: CGFloat
    switch style {
    case .caption2, .caption: base = 10
    case .footnote, .subheadline: base = 11
    case .callout: base = 12
    case .body, .headline: base = 13
    case .title3: base = 15
    case .title2: base = 17
    case .title, .largeTitle: base = 20
    @unknown default: base = 13
    }
    var f = Font.system(size: base * AppTheme.shared.textSize.scale)
    // macOS 的 .headline 是 bold（系统 text style 语义）——kf() 保留该
    // 默认（否则标题笔画变细，浅色主题暗像素量掉 3 成，theme_gate 实测
    // 107→72 跌破 100 门——M58 回归 round 1 抓出）。
    if let weight { f = f.weight(weight) }
    else if style == .headline { f = f.weight(.bold) }
    return f
}

/// M57 外观 + M58 字号：用户设置。PhoneShell 观察它驱动
/// preferredColorScheme；内容视图观察它让 kf() 字体切档即重渲染。
final class AppTheme: ObservableObject {
    static let shared = AppTheme()
    @Published var light: Bool {
        didSet { UserDefaults.standard.set(light, forKey: "a2ui.appearance") }
    }
    @Published var textSize: TextSize {
        didSet { UserDefaults.standard.set(textSize.rawValue,
                                          forKey: "a2ui.textsize") }
    }
    init() {
        // M59：env 覆盖入口（探针确定性起浅色/特大档——init 赋值不触发
        // didSet，不写 defaults，共享域零污染）
        let env = ProcessInfo.processInfo.environment
        if let a = env["A2UI_APPEARANCE"], a == "dark" || a == "light" {
            light = a == "light"
        } else {
            light = UserDefaults.standard.bool(forKey: "a2ui.appearance")
        }
        // integer 缺省 0 = .small：未设置过的机器要落「标准」
        if let t = env["A2UI_TEXTSIZE"], let raw = Int(t),
           let ts = TextSize(rawValue: raw) {
            textSize = ts
        } else if UserDefaults.standard.object(forKey: "a2ui.textsize") == nil {
            textSize = .regular
        } else {
            textSize = TextSize(rawValue: UserDefaults.standard.integer(
                forKey: "a2ui.textsize")) ?? .regular
        }
    }
}

/// 程序化导航（自测与正常点击共用）。
final class AppNav: ObservableObject {
    static let shared = AppNav()
    @Published var tab: Tab = .kitchens
    @Published var detail: String? = nil   // 打开的锅（session id，进详情后清 nil）
    @Published var viewing: String? = nil  // 最近进过的详情（不清——红点判定用）
    @Published var popRoot = false          // 弹回锅卡列表（自测用）
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    var window: NSWindow?
    var lastSnapPath: String?
    /// 无人值守跑在后台时 App Nap 会把主队列 timer 节流到秒级并合并触发
    /// （曾把 68.5s 的截图闭包拖到 73s 才跑，tab 切换与截图背靠背同 tick 执行，
    /// SwiftUI 来不及 commit 就被 cacheDisplay 画了旧树）。锁住进程活动性。
    private var noNap: NSObjectProtocol?

    private func disableAppNap() {
        noNap = ProcessInfo.processInfo.beginActivity(
            options: [.userInitiated, .idleSystemSleepDisabled],
            reason: "A2UI autotest/perf 需要精确 timer")
    }

    func applicationDidFinishLaunching(_ note: Notification) {
        disableAppNap()
        // M95：ScrollStress 尾滚快照（锚点可见性）
        NotificationCenter.default.addObserver(
            self, selector: #selector(onScrollSnapBottom(_:)),
            name: .scrollSnapBottom, object: nil)
        // 通知红点判定：看着的锅（灶台 tab + 它的详情）来帧不打扰
        A2Host.shared.isWatched = { sid in
            AppNav.shared.tab == .kitchens && AppNav.shared.viewing == sid
        }
        let shell = PhoneShell()
            .environmentObject(A2Host.shared)
        let hosting = NSHostingView(rootView: shell)
        // 390×844 逻辑尺寸，等比；禁止自由 resize（GOAL 硬约束）
        let logical = CGSize(width: 390, height: 844)
        let frame = NSRect(x: 0, y: 0, width: logical.width, height: logical.height)
        let w = NSWindow(contentRect: frame,
                         styleMask: [.titled, .closable, .miniaturizable],
                         backing: .buffered, defer: false)
        w.contentView = hosting
        w.title = "清灶 Kitchen Pass"
        w.aspectRatio = NSSize(width: 390, height: 844)   // 保持手机比例
        w.center()
        w.makeKeyAndOrderFront(nil)
        window = w
        NSApp.activate(ignoringOtherApps: true)
        let env = ProcessInfo.processInfo.environment
        if env["A2UI_PERF"] == "1" {
            runPerftest()
        } else if env["A2UI_MIXPERF"] == "1" {
            runMixPerfTest()
        } else if env["A2UI_TABTEST"] != nil {
            runTabTest()
        } else if env["A2UI_OFFLINE"] == "1" {
            runOfflineTest()
        } else if env["A2UI_SEQTEST"] == "1" {
            runSeqTest()
        } else if env["A2UI_DEEPTEST"] == "1" {
            runDeepTest()
        } else if env["A2UI_SOAK"] == "1" {
            runSoakTest()
        } else if env["A2UI_OUTAGE"] == "1" {
            runOutageTest()
        } else if env["A2UI_LAUNCH"] == "1" {
            runLaunchTest()
        } else if env["A2UI_AUTOTEST"] == "1" {
            runAutotest()
        } else if env["A2UI_OUTBOX"] == "1" {
            runOutboxTest()
        } else if env["A2UI_BANNERTEST"] == "1" {
            runBannerTest()
        } else if env["A2UI_REJECTTEST"] == "1" {
            runRejectTest()
        } else if env["A2UI_THEMETEST"] == "1" {
            runThemeTest()
        } else if env["A2UI_SIZETEST"] == "1" {
            runSizeTest()
        } else if env["A2UI_GALLERYTEST"] == "1" {
            runGalleryTest()
        } else if env["A2UI_NESTTEST"] == "1" {
            runNestTest()
        } else if env["A2UI_MATRIXTEST"] == "1" {
            runMatrixTest()
        } else if env["A2UI_NMTEST"] == "1" {
            runNestMatrixTest()
        } else if env["A2UI_INTERACTTEST"] == "1" {
            runInteractTest()
        } else if env["A2UI_DITEST"] == "1" {
            runDeepInteractTest()
        } else if env["A2UI_MLIGHT"] == "1" {
            runMatrixLightTest()
        } else if env["A2UI_DSTORM"] == "1" {
            runDeepStormTest()
        } else if env["A2UI_MSTORM"] == "1" {
            runMatrixStormTest()
        } else if env["A2UI_NMSTORM"] == "1" {
            runNestMatrixStormTest()
        } else if env["A2UI_NMLIGHT"] == "1" {
            runNestMatrixLightTest()
        } else if env["A2UI_MTTEST"] == "1" {
            runMultiTemplateTest()
        }
    }

    /// seq 防护自测（M10）：纯内存灌帧，不连 server——
    /// 1) 正常序 patch 应用；2) 重复/过期 seq 丢掉不脏写树；
    /// 3) 缺帧（gap）冻结 + 自动 session.resume 拉权威树；
    /// 4) resume 回放 initial（带非零权威 seq）后从该值连续续流（M48）。
    /// M70 深帧防御自测：直灌超深嵌套 JSON 帧给 handle(text:)——
    /// JSONDecoder 递归解码对超深嵌套是栈溢出崩溃（try? 接不住
    /// EXC_BAD_ACCESS，server 侧 M69 限深挡正常流，MITM 旁路是
    /// App 自己的防线）。App 必须存活 + 深帧被丢 + 守卫内帧正常。
    /// A2UI_DEEP_OUT 出报告。
    func runDeepTest() {
        let env = ProcessInfo.processInfo.environment
        let host = A2Host.shared
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            let sid = "deeptest_1"
            let s = A2Session(id: sid, template: "t", title: "t")
            host.sessions.append(s)
            host.apply(.initial(FrameInitial(
                type: "frame.initial", session_id: sid, seq: 0,
                root: A2Node(type: "container", id: "root", children: [
                    A2Node(type: "text", id: "a", props: ["text": .string("v0")])]))))

            func nodeDepth(_ n: A2Node) -> Int {
                var best = 0
                var stack = [(n, 0)]
                while let (cur, d) = stack.popLast() {
                    best = max(best, d)
                    for c in cur.kids { stack.append((c, d + 1)) }
                }
                return best
            }
            // 嵌套单链深帧 JSON（字符串拼接——构造自己不能先递归炸）
            func deepJSON(_ n: Int, seq: Int) -> String {
                var open = ""
                for i in 0..<n {
                    open += "{\"type\":\"container\",\"id\":\"d\(i)\","
                        + "\"props\":{},\"children\":["
                }
                let leaf = "{\"type\":\"text\",\"id\":\"leaf\","
                    + "\"props\":{\"text\":\"deep\"}}"
                return "{\"type\":\"frame.patch\",\"session_id\":\"\(sid)\","
                    + "\"seq\":\(seq),\"ops\":[{\"op\":\"replace\","
                    + "\"target\":\"root\",\"node\":"
                    + "{\"type\":\"container\",\"id\":\"root\",\"props\":{},"
                    + "\"children\":[" + open + leaf
                    + String(repeating: "]}", count: n) + "]}}]}"
            }

            // 1) 超深帧（1 万层）：decode 层天然拒（Foundation 内部
            //    深度限制 ~100-300 之间，实测 300 拒/100 过，不崩）。
            //    这个行为要锁定：系统版本变化若放行超深，渲染递归会炸
            // 2) 守卫帧（100 层）：decode 过、> MAX_DEPTH(64) 必须被
            //    App 守卫拒——禁守卫时此帧会进树（红测区分度所在）
            // 3) 守卫内浅深帧（40 层）：正常应用
            host.handle(text: deepJSON(10000, seq: 1))
            host.handle(text: deepJSON(100, seq: 1))
            host.handle(text: deepJSON(40, seq: 1))

            // handle 把 apply 派发到 main async——断言必须等它落地
            q.asyncAfter(deadline: .now() + 1.0) {
                let depth = nodeDepth(s.tree ?? A2Node(type: "text", id: "x"))
                let report: [String: Any] = [
                    "survived": true,
                    // 深帧被丢的口径：树未被深子树污染（浅帧随后会推进
                    // lastSeq，不能用它做判据）
                    "deep_frame_dropped": depth < 100,
                    "shallow_frame_applied": s.lastSeq == 1 && depth >= 41,
                    // 哨兵：100 层必须过 decode（否则守卫判据测不到
                    // 守卫——未来系统收紧 decode 限制时先红这里）
                    "decode100_ok": A2Frame.parse(deepJSON(100, seq: 2)
                        .data(using: .utf8)!) != nil,
                    "diag_lastSeq": s.lastSeq,
                    "diag_treeDepth": depth]
                if let out = env["A2UI_DEEP_OUT"],
                   let d = try? JSONSerialization.data(withJSONObject: report,
                                                        options: .prettyPrinted) {
                    try? d.write(to: URL(fileURLWithPath: out))
                }
            }
        }
    }

    func runSeqTest() {
        let env = ProcessInfo.processInfo.environment
        let host = A2Host.shared
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            let sid = "seqtest_1"
            let s = A2Session(id: sid, template: "t", title: "t")
            host.sessions.append(s)

            func text(_ v: String) -> A2Node {
                A2Node(type: "text", id: "a", props: ["text": .string(v)])
            }
            func patch(_ seq: Int, to v: String) -> A2Frame {
                .patch(FramePatch(type: "frame.patch", session_id: sid, seq: seq,
                                   ops: [PatchOp(op: "replace", target: "a",
                                                node: text(v))]))
            }
            func initial(_ root: A2Node) -> A2Frame {
                .initial(FrameInitial(type: "frame.initial", session_id: sid,
                                      seq: 0, root: root))
            }
            let cur = { s.tree?.kids.first?.prop("text")?.stringValue ?? "?" }

            // 0) initial
            host.apply(initial(A2Node(type: "col", id: "root", children: [text("v0")])))
            let t0 = s.lastSeq == 0 && cur() == "v0"

            // 1) 正常序：seq=1 应用
            host.apply(patch(1, to: "ok1"))
            let t1 = s.lastSeq == 1 && cur() == "ok1"

            // 2) 过期/重复：seq=1 再来——必须丢，不脏写
            host.apply(patch(1, to: "BAD_STALE"))
            let t2 = s.lastSeq == 1 && cur() == "ok1"

            // 3) 缺帧：seq=5——冻结 + 自动 resume（outbox 里有 session.resume）
            let outBefore = host.outbox.count
            host.apply(patch(5, to: "BAD_GAP"))
            let resumed = host.outbox.dropFirst(outBefore).contains {
                ($0.msg["type"] as? String) == "session.resume"
                    && $0.msg["session_id"] as? String == sid
            }
            let t3 = s.lastSeq == .max && cur() == "ok1" && resumed

            // 4) resume 回放 initial（M48 起带非零权威 seq——归零会让
            //    fanout 下在线 co-viewer 的帧号倒退）：树恢复权威态，
            //    续流从 initial.seq+1 连续
            host.apply(.initial(FrameInitial(
                type: "frame.initial", session_id: sid, seq: 7,
                root: A2Node(type: "col", id: "root", children: [text("v0")]))))
            let t4a = s.lastSeq == 7 && cur() == "v0"
            host.apply(patch(8, to: "ok_after_resume"))
            let t4 = t4a && s.lastSeq == 8 && cur() == "ok_after_resume"

            let report: [String: Any] = [
                "initial": t0, "in_order": t1, "stale_dropped": t2,
                "gap_frozen_resumed": t3, "resume_replay": t4,
                "pass": t0 && t1 && t2 && t3 && t4,
            ]
            let msg = "seqtest: initial=\(t0) in_order=\(t1) stale_dropped=\(t2) "
                + "gap_frozen_resumed=\(t3) resume_replay=\(t4) "
                + "pass=\(report["pass"]!)"
            FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
            if let out = env["A2UI_SEQ_OUT"],
               let d = try? JSONSerialization.data(withJSONObject: report) {
                try? d.write(to: URL(fileURLWithPath: out))
            }
        }
    }

    /// tab 切换隔离测试：3s 切「我的」，5s 截图。
    /// A2UI_TABTEST=2：带 session + patch 流的完整场景复现。
    func runTabTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_snaps"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let q = DispatchQueue.main
        if env["A2UI_TABTEST"] == "2" {
            q.asyncAfter(deadline: .now() + 1.0) {
                A2Host.shared.openSession(template: "dir_inventory",
                                          params: ["path": "proto"])
            }
            q.asyncAfter(deadline: .now() + 1.3) {
                A2Host.shared.openSession(template: "text_summary", params: [:])
            }
            q.asyncAfter(deadline: .now() + 1.6) {
                A2Host.shared.openSession(template: "model_qa",
                                          params: ["n": 5])
            }
            q.asyncAfter(deadline: .now() + 5.0) {
                AppNav.shared.detail = A2Host.shared.sessions.last?.id
            }
            q.asyncAfter(deadline: .now() + 1.0) { self.snapshot("t01_before") }
            q.asyncAfter(deadline: .now() + 12.0) {
                FileHandle.standardError.write("tab set\n".data(using: .utf8)!)
                AppNav.shared.tab = .pantry
            }
            q.asyncAfter(deadline: .now() + 14.0) { self.snapshot("t02_after") }
            return
        }
        q.asyncAfter(deadline: .now() + 1.0) { self.snapshot("t01_before") }
        q.asyncAfter(deadline: .now() + 3.0) {
            FileHandle.standardError.write("tab set\n".data(using: .utf8)!)
            AppNav.shared.tab = .pantry
        }
        q.asyncAfter(deadline: .now() + 5.0) { self.snapshot("t02_after") }
    }

    /// 混合丝滑门：5000 行列表滚动**进行中**让分批 patch 落进来（unpause 续流），
    /// 同一棵树边滚边长——fps 不许掉。真丝滑的终极组合测试。
    func runMixPerfTest() {
        let env = ProcessInfo.processInfo.environment
        let path = env["A2UI_PERF_PATH"] ?? "/tmp/a2ui_perf_list_5k"
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "dir_inventory",
                                      params: ["path": path])
        }
        // 挂起剩余批（第一帧 patch 可能已在路上——够推详情用）
        q.asyncAfter(deadline: .now() + 1.2) {
            if let sid = A2Host.shared.sessions.last?.id {
                A2Host.shared.sendPause(sid)   // 内部接口：暂停这口锅
            }
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 4.0) {
            NotificationCenter.default.post(name: .scrollStress, object: nil)
        }
        // 滚到中途（第 3-4 趟）放流：6 帧 800 行 patch 边滚边 apply
        q.asyncAfter(deadline: .now() + 5.5) {
            if let sid = A2Host.shared.sessions.last?.id {
                A2Host.shared.sendUnpause(sid)
            }
        }
        q.asyncAfter(deadline: .now() + 13.0) { self.snapshot("mixperf") }
    }

    /// 长跑内存门自测（M11）：反复开锅→用→关锅，App RSS 增长由探针外部测量。
    /// A2UI_SOAK_SECS 默认 240；锅类型轮换（列表/模型问答/文本）。
    func runSoakTest() {
        let env = ProcessInfo.processInfo.environment
        let secs = Double(env["A2UI_SOAK_SECS"] ?? "") ?? 240
        let q = DispatchQueue.main
        var t = 1.0
        var i = 0
        let plans: [(String, [String: Any])] = [
            ("dir_inventory", ["path": "proto"]),
            ("model_qa", ["n": 2]),
            ("text_summary", [:]),
        ]
        while t < secs {
            let plan = plans[i % plans.count]
            let idx = i
            q.asyncAfter(deadline: .now() + t) {
                A2Host.shared.openSession(template: plan.0, params: plan.1)
            }
            // 5s 后关掉这口锅（炖着看 5 秒足够 patch 流过），防止越积越多。
            // A2UI_SOAK_NOCLOSE=1：不关（M36 App 重启恢复门——kill -9 时
            // 锅必须在场 + persist 里有 sid，重启后才有东西可 resume）
            if env["A2UI_SOAK_NOCLOSE"] != "1" {
                q.asyncAfter(deadline: .now() + t + 5.0) {
                    // 关最早未关的：锅里外都练一遍
                    if let first = A2Host.shared.sessions.first(where: { !$0.closed }) {
                        A2Host.shared.closeSession(first.id)
                    }
                }
            }
            _ = idx
            t += 8.0
            i += 1
        }
        // 收尾：全关，回到干净态
        q.asyncAfter(deadline: .now() + secs + 2.0) {
            for s in A2Host.shared.sessions where !s.closed {
                A2Host.shared.closeSession(s.id)
            }
        }
    }

    /// outbox 溢出测试（M40）：锚点 ledger 锅 + 断连窗口内 60 条 tap
    /// （value 序号 1..60）——outbox cap 50 FIFO 丢最旧，重连后只重放
    /// 最后 50 条（11..60），由 MITM 观察代理验证序号集合。
    /// 断连由探针 kill MITM 制造（server 活着，锚点锅 detach）。
    func runOutboxTest() {
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "ledger", params: [:])
        }
        // 连着时的 baseline（探针在 t≈4.5 才拔线）
        q.asyncAfter(deadline: .now() + 3.5) {
            if let sid = A2Host.shared.sessions.last?.id {
                A2Host.shared.interact(sid, nodeId: "btn_refresh", event: "tap")
            }
        }
        // 断连窗口内 60 条 tap，每条带 value 序号
        for i in 1...60 {
            q.asyncAfter(deadline: .now() + 5.0 + Double(i) * 0.2) {
                if let sid = A2Host.shared.sessions.last?.id {
                    A2Host.shared.interact(sid, nodeId: "btn_refresh",
                                           event: "tap", value: i)
                }
            }
        }
    }

    /// 开锅被拒 toast 测试（M55）：探针起隔离 host A2UI_REGISTRY_CAP=1
    /// ——第 1 锅成功、第 2 锅 server_busy 被拒。快照：第 1 锅正常 →
    /// 被拒窗口（toast 在，3s 存活期）→ 超时后（toast 消失）。
    func runRejectTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_reject"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.5) {
            A2Host.shared.openSession(template: "text_summary", params: [:])
        }
        q.asyncAfter(deadline: .now() + 3.5) {
            A2Host.shared.openSession(template: "ledger", params: [:])
        }
        q.asyncAfter(deadline: .now() + 5.0) { self.snapshot("r1_toast") }
        q.asyncAfter(deadline: .now() + 8.5) { self.snapshot("r2_gone") }
    }

    /// 外观主题测试（M57）：深（默认）→ 浅 → 切回深，三张快照。
    /// 锅用 dir_inventory（无模型、内容确定）；切换后留 2s 给 SwiftUI
    /// 重解析 Kitchen 动态色再截图（截图竞态坑见 snapshot() 注释）。
    func runThemeTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_theme"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.5) {
            A2Host.shared.openSession(template: "dir_inventory",
                                      params: ["path": "proto"])
        }
        q.asyncAfter(deadline: .now() + 5.5) { self.snapshot("th1_dark") }
        q.asyncAfter(deadline: .now() + 7.0) { AppTheme.shared.light = true }
        q.asyncAfter(deadline: .now() + 9.0) { self.snapshot("th2_light") }
        q.asyncAfter(deadline: .now() + 10.0) { AppTheme.shared.light = false }
        q.asyncAfter(deadline: .now() + 12.0) { self.snapshot("th3_back_dark") }
    }

    /// 字号档位测试（M58）：标准 → 特大 → 切回标准，三张快照。
    /// dir_inventory 锅（内容确定）；切换后留 2s 给 text style 重排。
    func runSizeTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_size"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.5) {
            A2Host.shared.openSession(template: "dir_inventory",
                                      params: ["path": "proto"])
        }
        q.asyncAfter(deadline: .now() + 5.5) { self.snapshot("sz1_regular") }
        q.asyncAfter(deadline: .now() + 7.0) { AppTheme.shared.textSize = .xlarge }
        q.asyncAfter(deadline: .now() + 9.0) { self.snapshot("sz2_xlarge") }
        q.asyncAfter(deadline: .now() + 10.0) { AppTheme.shared.textSize = .regular }
        q.asyncAfter(deadline: .now() + 12.0) { self.snapshot("sz3_back_regular") }
    }

    /// 组件画廊测试（M62）：开 component_gallery（grid/list/image/
    /// divider/container 五类此前零产出的组件词汇），截图供探针做
    /// AsyncImage 真渲染像素判据（橙/白双锚，占位块被排除）。
    /// M66：A2UI_GALLERY_ROWS 指定 n（重 grid 口径，默认 6）。
    func runGalleryTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_gallery"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let n = Int(env["A2UI_GALLERY_ROWS"] ?? "") ?? 6
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "component_gallery",
                                      params: ["n": n])
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 8.0) { self.snapshot("gallery_full") }
    }

    /// 深嵌套渲染测试（M71）：开 deep_nest（嵌套 column，proto M69
    /// 限深内的合法深树），NodeView 递归渲染 32 层 SwiftUI 嵌套——
    /// 契约内行为从未实测。截图供探针判据。
    func runNestTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_nest"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let depth = Int(env["A2UI_NEST_DEPTH"] ?? "") ?? 32
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "deep_nest",
                                      params: ["depth": depth])
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 8.0) { self.snapshot("nest_full") }
    }

    /// 嵌套矩阵渲染测试（M72）：开 grid_matrix（外层 grid × 每 cell
    /// 含 3×3 小 grid）——gridView 非 lazy ForEach 递归的组合爆炸
    /// 风险面。截图供探针判据。
    func runMatrixTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_matrix"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let n = Int(env["A2UI_MATRIX_ROWS"] ?? "") ?? 100
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "grid_matrix",
                                      params: ["n": n])
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 8.0) { self.snapshot("matrix_full") }
    }

    /// 深链矩阵渲染自测（M87）：matrix_nest n cell × d 链深——宽 grid ×
    /// 每 cell 深链的 NodeView 递归（宽 × 深组合爆炸）。nm_full 快照
    /// 哨兵：旧二进制无此分支 → 文件缺失 FAIL（M71 同款防假门）。
    func runNestMatrixTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_nestmatrix"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let n = Int(env["A2UI_NM_CELLS"] ?? "") ?? 20
        let d = Int(env["A2UI_NM_DEPTH"] ?? "") ?? 28
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "matrix_nest",
                                      params: ["n": n, "d": d])
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 9.0) { self.snapshot("nm_full") }
    }

    /// 深链矩阵浅色渲染自测（M92）：matrix_nest × 浅色主题——
    /// 31 层递归链在浅色底上的渲染（M87 验的是深色口径）。快照名
    /// nm_light 即哨兵（旧二进制无此分支必 FAIL 防假门）。
    func runNestMatrixLightTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_nmlight"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let n = Int(env["A2UI_NM_CELLS"] ?? "") ?? 20
        let d = Int(env["A2UI_NM_DEPTH"] ?? "") ?? 28
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "matrix_nest",
                                      params: ["n": n, "d": d])
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 9.0) { self.snapshot("nm_light") }
    }

    /// 多模板 App 渲染自测（M94）：单 App 同进程三重模板锅
    /// （matrix_nest + grid_matrix + deep_nest）——三树共存 SwiftUI
    /// 状态 + 详情切换渲染（重树重建）+ 内存有界。三快照名
    /// mt_nm / mt_gm / mt_dn + 切换后 mt_nm2 即哨兵（旧二进制无
    /// 此分支必 FAIL 防假门）。
    func runMultiTemplateTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_mt"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "matrix_nest",
                                      params: ["n": 20, "d": 29])
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            A2Host.shared.openSession(template: "grid_matrix",
                                      params: ["n": 100])
        }
        q.asyncAfter(deadline: .now() + 4.0) {
            A2Host.shared.openSession(template: "deep_nest",
                                      params: ["depth": 32])
        }
        // 第一遍：三锅依次进详情渲染 + 各自快照
        q.asyncAfter(deadline: .now() + 5.5) {
            AppNav.shared.detail = A2Host.shared.sessions.first?.id
        }
        q.asyncAfter(deadline: .now() + 8.0) { self.snapshot("mt_nm") }
        q.asyncAfter(deadline: .now() + 8.5) {
            AppNav.shared.detail = A2Host.shared.sessions.dropFirst().first?.id
        }
        q.asyncAfter(deadline: .now() + 11.0) { self.snapshot("mt_gm") }
        q.asyncAfter(deadline: .now() + 11.5) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 14.0) { self.snapshot("mt_dn") }
        // 第二遍：切回第一锅（切换轴——重树重建）
        q.asyncAfter(deadline: .now() + 17.0) {
            AppNav.shared.detail = A2Host.shared.sessions.first?.id
        }
        q.asyncAfter(deadline: .now() + 20.0) { self.snapshot("mt_nm2") }
    }

    /// 重树交互回写测试（M73）：开 grid_matrix（1200+ 节点）后
    /// 程序化连发 30 次交互（button/toggle/select 交替）——每次
    /// 应答 patch 应用都引发整树 re-render，与静态渲染不同的真实
    /// 用户操作轴。截图供探针判据。
    func runInteractTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_interact"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let n = Int(env["A2UI_MATRIX_ROWS"] ?? "") ?? 100
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "grid_matrix",
                                      params: ["n": n])
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            if let s = A2Host.shared.sessions.last {
                AppNav.shared.detail = s.id
            }
        }
        for i in 0..<30 {
            q.asyncAfter(deadline: .now() + 3.5 + Double(i) * 0.15) {
                guard let sid = A2Host.shared.sessions.last?.id else { return }
                switch i % 3 {
                case 0:
                    A2Host.shared.interact(sid, nodeId: "btn_bump",
                                           event: "tap")
                case 1:
                    A2Host.shared.interact(sid, nodeId: "tg_run",
                                           event: "toggle",
                                           value: i % 6 == 1)
                default:
                    A2Host.shared.interact(sid, nodeId: "sel_step",
                                           event: "change",
                                           value: ["轻", "中", "重"][i % 9 / 3])
                }
            }
        }
        q.asyncAfter(deadline: .now() + 12.0) { self.snapshot("interact_full") }
    }

    /// 深树交互回写测试（M77）：开 deep_nest（32 层 NodeView 递归
    /// 嵌套）后连发 30 次交互（btn/toggle/select 交替）——深树上
    /// 每次应答 patch 应用引发整树 re-render。截图供探针判据。
    func runDeepInteractTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_dinteract"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let depth = Int(env["A2UI_NEST_DEPTH"] ?? "") ?? 32
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "deep_nest",
                                      params: ["depth": depth])
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            if let s = A2Host.shared.sessions.last {
                AppNav.shared.detail = s.id
            }
        }
        for i in 0..<30 {
            q.asyncAfter(deadline: .now() + 3.5 + Double(i) * 0.15) {
                guard let sid = A2Host.shared.sessions.last?.id else { return }
                switch i % 3 {
                case 0:
                    A2Host.shared.interact(sid, nodeId: "btn_tick",
                                           event: "tap")
                case 1:
                    A2Host.shared.interact(sid, nodeId: "tg_fold",
                                           event: "toggle",
                                           value: i % 6 == 1)
                default:
                    A2Host.shared.interact(sid, nodeId: "sel_gear",
                                           event: "change",
                                           value: ["浅", "中", "深"][i % 9 / 3])
                }
            }
        }
        q.asyncAfter(deadline: .now() + 12.0) { self.snapshot("dit_full") }
    }

    /// 浅色 × 重矩阵测试（M78）：grid_matrix（1200+ 节点嵌套组合树）
    /// 在浅色主题下渲染——M59 vislight 只验过默认模板，重矩阵的
    /// tone 色块在浅色底上的混合色从未验。快照名 matrix_light 即
    /// 哨兵（旧二进制无此分支必 FAIL 防假门）。探针设
    /// A2UI_APPEARANCE=light 驱动 preferredColorScheme。
    func runMatrixLightTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_mlight"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let n = Int(env["A2UI_MATRIX_ROWS"] ?? "") ?? 100
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "grid_matrix",
                                      params: ["n": n])
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 8.0) { self.snapshot("matrix_light") }
    }

    /// 深树交互风暴测试（M79）：grid 树（deep_nest 32 层递归）上
    /// 200 连发交互（0.1s 间隔轮换 btn/toggle/select）——每次应答
    /// patch 应用都引发整树 re-render 的风暴轴（M77 是 30 交互）。
    /// 快照名 dstorm_full 即哨兵（旧二进制无此分支必 FAIL 防假门）。
    func runDeepStormTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_dstorm"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let depth = Int(env["A2UI_NEST_DEPTH"] ?? "") ?? 32
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "deep_nest",
                                      params: ["depth": depth])
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            if let s = A2Host.shared.sessions.last {
                AppNav.shared.detail = s.id
            }
        }
        for i in 0..<200 {
            q.asyncAfter(deadline: .now() + 3.5 + Double(i) * 0.1) {
                guard let sid = A2Host.shared.sessions.last?.id else { return }
                switch i % 3 {
                case 0:
                    A2Host.shared.interact(sid, nodeId: "btn_tick",
                                           event: "tap")
                case 1:
                    A2Host.shared.interact(sid, nodeId: "tg_fold",
                                           event: "toggle",
                                           value: i % 6 == 1)
                default:
                    A2Host.shared.interact(sid, nodeId: "sel_gear",
                                           event: "change",
                                           value: ["浅", "中", "深"][i % 9 / 3])
                }
            }
        }
        q.asyncAfter(deadline: .now() + 32.0) { self.snapshot("dstorm_full") }
    }

    /// 重矩阵风暴测试（M81）：grid_matrix n=1000（≈12003 节点组合树，
    /// M72 的 10 倍）上 200 连发交互（0.1s 间隔轮换 btn/tg/sel）
    /// ——宽重树上整树 re-render 风暴（M79 是窄深树、M73 是 n=100 +
    /// 30 交互）。快照名 mstorm_full 即哨兵（旧二进制无此分支必
    /// FAIL 防假门）。
    func runMatrixStormTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_mstorm"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let n = Int(env["A2UI_MATRIX_ROWS"] ?? "") ?? 1000
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "grid_matrix",
                                      params: ["n": n])
        }
        q.asyncAfter(deadline: .now() + 3.5) {
            if let s = A2Host.shared.sessions.last {
                AppNav.shared.detail = s.id
            }
        }
        for i in 0..<200 {
            q.asyncAfter(deadline: .now() + 5.0 + Double(i) * 0.1) {
                guard let sid = A2Host.shared.sessions.last?.id else { return }
                switch i % 3 {
                case 0:
                    A2Host.shared.interact(sid, nodeId: "btn_bump",
                                           event: "tap")
                case 1:
                    A2Host.shared.interact(sid, nodeId: "tg_run",
                                           event: "toggle",
                                           value: i % 6 == 1)
                default:
                    A2Host.shared.interact(sid, nodeId: "sel_step",
                                           event: "change",
                                           value: ["轻", "中", "重"][i % 9 / 3])
                }
            }
        }
        q.asyncAfter(deadline: .now() + 40.0) { self.snapshot("mstorm_full") }
    }

    /// 深链矩阵风暴测试（M89）：matrix_nest n=100 cell × d=29 链深
    /// （5907 节点树深 31，宽 × 深组合树的最大规模）上 200 连发交互
    /// （0.1s 间隔轮换 btn/tg/sel，matrix_nest 与 GridMatrix 同款控件）
    /// ——每次应答 patch 应用引发 31 层递归树整树 re-render 的风暴
    /// （M79 窄深树 / M81 宽浅树之后的宽 × 深组合轴）。快照名
    /// nmstorm_full 即哨兵（旧二进制无此分支必 FAIL 防假门）。
    func runNestMatrixStormTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_nmstorm"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let n = Int(env["A2UI_NM_CELLS"] ?? "") ?? 100
        let d = Int(env["A2UI_NM_DEPTH"] ?? "") ?? 29
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "matrix_nest",
                                      params: ["n": n, "d": d])
        }
        q.asyncAfter(deadline: .now() + 3.5) {
            if let s = A2Host.shared.sessions.last {
                AppNav.shared.detail = s.id
            }
        }
        for i in 0..<200 {
            q.asyncAfter(deadline: .now() + 5.0 + Double(i) * 0.1) {
                guard let sid = A2Host.shared.sessions.last?.id else { return }
                switch i % 3 {
                case 0:
                    A2Host.shared.interact(sid, nodeId: "btn_bump",
                                           event: "tap")
                case 1:
                    A2Host.shared.interact(sid, nodeId: "tg_run",
                                           event: "toggle",
                                           value: i % 6 == 1)
                default:
                    A2Host.shared.interact(sid, nodeId: "sel_step",
                                           event: "change",
                                           value: ["轻", "中", "重"][i % 9 / 3])
                }
            }
        }
        q.asyncAfter(deadline: .now() + 40.0) { self.snapshot("nmstorm_full") }
    }

    /// 断线横幅测试（M54）：探针经 MITM 代理在 t≈5.5 拔线、t≈10 恢复；
    /// 三张快照：连着（无横幅）→ 断线中（横幅在）→ 重连后（横幅无）。
    /// 开一锅 text_summary 保证有帧流动（connected 需要真帧）。
    func runBannerTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_banner"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.5) {
            A2Host.shared.openSession(template: "text_summary", params: [:])
        }
        q.asyncAfter(deadline: .now() + 4.5) { self.snapshot("b1_connected") }
        q.asyncAfter(deadline: .now() + 7.0) { self.snapshot("b2_offline") }
        q.asyncAfter(deadline: .now() + 14.0) { self.snapshot("b3_reconnected") }
    }

    /// 模型端点故障演练（M16）：模型不可达时骨架先行 + 「模型不可用」降级状态，
    /// App 不断流不崩溃（server 由探针指向一个不通的模型端口）。
    func runOutageTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_snaps"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "text_summary", params: [:])
        }
        q.asyncAfter(deadline: .now() + 6.0) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 12.0) { self.snapshot("13_model_outage") }
    }

    /// 冷启动指标（M17）：进程启动（内核 exec 时刻，sysctl kp_proc.p_starttime）
    /// → applicationDidFinishLaunching → 第一个 frame.initial 到达 → initial
    /// 应用到 SwiftUI 状态。A2UI_LAUNCH=1，写 A2UI_LAUNCH_OUT 后自行退出。
    /// 测前清 persistKey：旧锅 resume 回放的 initial 会让首帧口径失真。
    ///
    /// M86：A2UI_LAUNCH_TEMPLATE 参数化（默认 dir_inventory，M17 口径与回归
    /// cold_launch 完全不变）。grid_matrix 分支量两级：骨架 initial 应用 +
    /// 内容就绪（首个含 add gm 的大 patch 应用完成）——12003 节点重矩阵
    /// 的冷启动首内容路径（A2UI_MATRIX_ROWS 默认 1000）。
    func runLaunchTest() {
        let env = ProcessInfo.processInfo.environment
        let out = env["A2UI_LAUNCH_OUT"] ?? "/tmp/a2ui_launch.json"
        // M86 实测：直接执行二进制的进程里 removeObject 后 stringArray 仍
        // 读回旧值（cfprefzd 缓存怪癖）——旧锅 resume 回放帧会抢首帧口径。
        // 双保险：写空数组（set 真生效）+ 删键；再往下 sid 守卫兜底。
        UserDefaults.standard.set([String](), forKey: "a2ui.session_ids")
        UserDefaults.standard.removeObject(forKey: "a2ui.session_ids")

        var info = kinfo_proc()
        var size = MemoryLayout<kinfo_proc>.size
        var mib: [Int32] = [CTL_KERN, KERN_PROC, KERN_PROC_PID, getpid()]
        let procStart = sysctl(&mib, 4, &info, &size, nil, 0) == 0
            ? Double(info.kp_proc.p_starttime.tv_sec)
                + Double(info.kp_proc.p_starttime.tv_usec) / 1e6
            : Date().timeIntervalSince1970
        let tLaunch = Date().timeIntervalSince1970   // = didFinishLaunching 尾部

        let tpl = env["A2UI_LAUNCH_TEMPLATE"] ?? "dir_inventory"
        let rows = Int(env["A2UI_MATRIX_ROWS"] ?? "") ?? 1000
        let write: ([String: Any]) -> Void = { j in
            if let d = try? JSONSerialization.data(
                withJSONObject: j, options: [.prettyPrinted, .sortedKeys]) {
                try? d.write(to: URL(fileURLWithPath: out))
            }
        }

        let host = A2Host.shared
        host.connect()
        // 只量自己开的锅：残留 sid 的 resume 回放帧（首帧抢跑）全部忽略
        let mySid = tpl == "grid_matrix"
            ? host.openSession(template: "grid_matrix", params: ["n": rows])
            : host.openSession(template: "dir_inventory",
                               params: ["path": "proto"])   // 骨架同步发，不等模型
        // grid_matrix 模式下首帧骨架 initial 只是中间量（不退出），
        // 等内容 patch 应用后一并出报告
        var firstSid = ""
        var tFirstRecv = 0.0
        var tFirstApplied = 0.0
        host.onFirstInitial = { sid in
            guard sid == mySid else { return false }   // 别的锅的回放不算首帧
            let tRecv = Date().timeIntervalSince1970
            // 本块排在 apply 之后（main queue FIFO）——applied 时刻含 SwiftUI
            // 状态赋值完成
            DispatchQueue.main.async {
                let tApplied = Date().timeIntervalSince1970
                if tpl == "dir_inventory" {
                    let j: [String: Any] = [
                        "first_initial_sid": sid,
                        "proc_to_did_launch_ms": (tLaunch - procStart) * 1000,
                        "did_launch_to_first_initial_ms": (tRecv - tLaunch) * 1000,
                        "proc_to_first_initial_ms": (tRecv - procStart) * 1000,
                        "proc_to_first_applied_ms": (tApplied - procStart) * 1000,
                        "ts": ISO8601DateFormatter().string(from: Date()),
                    ]
                    write(j)
                    exit(0)
                }
                firstSid = sid
                tFirstRecv = tRecv
                tFirstApplied = tApplied
            }
            return true
        }
        // M86：内容就绪——骨架之后首个 add gm 的大 patch 应用完成时刻
        // （grid_matrix run() 只发这一个内容 patch；op 含 gm 节点——add op
        // 只有 parent+node 没有 target，两边都查防漏）。数树实证 12003
        // 节点级内容真的进了 SwiftUI 状态
        host.onFrameApplied = { frame in
            guard case .patch(let f) = frame, f.session_id == mySid,
                  f.ops.contains(where: {
                      $0.target == "gm" || $0.node?.id == "gm" }) else { return }
            let tReady = Date().timeIntervalSince1970
            var nodes = 0
            if let s = host.sessions.first(where: { $0.id == mySid }),
               let tree = s.tree {
                var stack = [tree]
                while let cur = stack.popLast() {
                    nodes += 1
                    stack.append(contentsOf: cur.kids)
                }
            }
            host.onFrameApplied = nil   // 恰一次
            let j: [String: Any] = [
                "first_initial_sid": firstSid,
                "template": tpl,
                "matrix_rows": rows,
                "proc_to_did_launch_ms": (tLaunch - procStart) * 1000,
                "did_launch_to_first_initial_ms": (tFirstRecv - tLaunch) * 1000,
                "proc_to_first_initial_ms": (tFirstRecv - procStart) * 1000,
                "proc_to_first_applied_ms": (tFirstApplied - procStart) * 1000,
                "proc_to_content_ready_ms": (tReady - procStart) * 1000,
                "content_nodes": nodes,
                "content_seq": f.seq,
                "ts": ISO8601DateFormatter().string(from: Date()),
            ]
            write(j)
            exit(0)
        }
    }

    /// 离线队列自测：断线期间起新锅（send 入 outbox），server 重启 + App 自动
    /// 重连后重放，锅卡必须出现（bash 编排在 t=10s 杀 server、t=14s 重启）。
    func runOfflineTest() {
        let env = ProcessInfo.processInfo.environment
        let dir = env["A2UI_SNAPSHOT_DIR"] ?? "/tmp/a2ui_snaps"
        try? FileManager.default.createDirectory(atPath: dir,
                                                 withIntermediateDirectories: true)
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(template: "dir_inventory",
                                      params: ["path": "proto"])
        }
        q.asyncAfter(deadline: .now() + 8.0) { self.snapshot("o1_online") }
        // t=12.0：此刻 server 已被外部杀掉（t=10）——openSession 进离线队列
        q.asyncAfter(deadline: .now() + 12.0) {
            A2Host.shared.openSession(template: "text_summary", params: [:])
        }
        // t=26.0：server 已重启（t=14）、App 已自动重连 + outbox 重放 + resume
        q.asyncAfter(deadline: .now() + 26.0) { self.snapshot("o2_after_reconnect") }
    }

    /// 帧率门自测：长列表 + 程序化滚动 12 趟，FPSMeter 出报告。
    /// A2UI_PERF_PATH / A2UI_PERF_ROWS 参数化（默认 1000 行；5000 行门槛用
    /// probes/fps_5000.py 编排）。M67：A2UI_PERF_TEMPLATE 可换锅
    /// （component_gallery / grid_matrix 时 params 传 n=rows）。
    func runPerftest() {
        let env = ProcessInfo.processInfo.environment
        let path = env["A2UI_PERF_PATH"] ?? "/tmp/a2ui_perf_list"
        let rows = Int(env["A2UI_PERF_ROWS"] ?? "") ?? 1000
        let tpl = env["A2UI_PERF_TEMPLATE"] ?? "dir_inventory"
        let params: [String: String]
        if tpl == "deep_nest" {
            params = ["depth": String(min(rows, 32))]   // M76：深链用 depth
        } else if tpl == "matrix_nest" {
            // M88：深链矩阵——n cell × d 链深（A2UI_NM_DEPTH 同自测口径）
            let d = Int(env["A2UI_NM_DEPTH"] ?? "") ?? 29
            params = ["n": String(rows), "d": String(d)]
        } else if tpl == "component_gallery" || tpl == "grid_matrix" {
            params = ["n": String(rows)]
        } else {
            params = ["path": path]
        }
        let q = DispatchQueue.main
        q.asyncAfter(deadline: .now() + 1.0) {
            A2Host.shared.openSession(
                template: tpl,
                params: params)
        }
        q.asyncAfter(deadline: .now() + 2.5) {
            AppNav.shared.detail = A2Host.shared.sessions.last?.id
        }
        q.asyncAfter(deadline: .now() + 4.0) {
            NotificationCenter.default.post(name: .scrollStress, object: nil)
        }
        q.asyncAfter(deadline: .now() + 13.0) { self.snapshot("06_perf_scroll") }
        _ = rows   // ScrollStress 从 env 读（同一来源）
    }
}

// MARK: - 手机壳：底部 tab

enum Tab: Int, CaseIterable {
    case kitchens, pantry
    var label: String { self == .kitchens ? "灶台" : "我的" }
    var icon: String { self == .kitchens ? "flame.fill" : "person.crop.circle" }
}

/// M54 断线横幅：断线静默重连（M7）对用户不可见——盯着冻结的界面
/// 不知道发生了什么。顶部胶囊提示「连接中断，重连中」，恢复即隐。
struct OfflineBanner: View {
    @ObservedObject private var theme = AppTheme.shared

    var body: some View {
        HStack(spacing: 8) {
            ProgressView().controlSize(.small)
            Text("连接中断 · 正在重连…").font(kf(.footnote, .medium))
        }
        .foregroundColor(Kitchen.cream)
        .padding(.vertical, 8)
        .padding(.horizontal, 14)
        .background(Kitchen.error.opacity(0.85))
        .clipShape(Capsule())
        .shadow(radius: 4, y: 2)
        .padding(.top, 6)
    }
}

/// M55 开锅失败 toast：registry 满被拒（server_busy）曾静默清簿记——
/// 用户点了「起新锅」却什么都没发生。底部提示 3s 自动消失。
struct RejectToast: View {
    let text: String
    @ObservedObject private var theme = AppTheme.shared

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill")
            Text(text).font(kf(.footnote, .medium))
        }
        .foregroundColor(Kitchen.cream)
        .padding(.vertical, 8)
        .padding(.horizontal, 14)
        .background(Kitchen.error.opacity(0.88))
        .clipShape(Capsule())
        .shadow(radius: 4, y: -2)
        .padding(.bottom, 52)   // 不压底部 tab bar
    }
}

struct PhoneShell: View {
    @EnvironmentObject var host: A2Host
    @ObservedObject private var nav = AppNav.shared
    @ObservedObject private var theme = AppTheme.shared

    var body: some View {
        VStack(spacing: 0) {
            ZStack {
                // 双 tab 常驻层级（opacity 切换）：ZStack if/else 会销毁视图，
                // 切走再切回 NavigationStack 详情页栈被重置——正在看的锅会丢。
                KitchensTab()
                    .opacity(nav.tab == .kitchens ? 1 : 0)
                    .allowsHitTesting(nav.tab == .kitchens)
                PantryTab()
                    .opacity(nav.tab == .pantry ? 1 : 0)
                    .allowsHitTesting(nav.tab == .pantry)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            tabBar
        }
        .background(Kitchen.bg.ignoresSafeArea())
        // M54 断线横幅：曾连上过但现在收不到帧（冷启动首帧前不算，
        // 不闪不误报）——重连成功收到帧自动消失。
        .overlay(alignment: .top) {
            if host.offline {
                OfflineBanner()
                    .transition(.move(edge: .top).combined(with: .opacity))
            }
        }
        .animation(.easeOut(duration: 0.18), value: host.offline)
        // M55 开锅失败 toast（底部，与断线横幅分居两端）
        .overlay(alignment: .bottom) {
            if let notice = host.notice {
                RejectToast(text: notice)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .animation(.easeOut(duration: 0.18), value: host.notice)
        // M57 深浅双主题：Kitchen 动态色按这里设置的渲染外观重解析
        .preferredColorScheme(theme.light ? .light : .dark)
        .frame(minWidth: 390, idealWidth: 390, minHeight: 844, idealHeight: 844)
        // SEQTEST 是纯内存灌帧自测：不连 server（outbox 断言才有意义）
        .onAppear {
            if ProcessInfo.processInfo.environment["A2UI_SEQTEST"] != "1"
                && ProcessInfo.processInfo.environment["A2UI_DEEPTEST"] != "1" {
                host.connect()
            }
        }
        // tab 生命周期 ↔ session 生命周期：切「我的」剧本在 emit 点挂起
        // （patch 停产、seq 冻结），切回原序续流。
        .onChange(of: nav.tab) { _, t in
            if t == .pantry { host.pauseAll() } else { host.unpauseAll() }
        }
    }

    private var tabBar: some View {
        HStack {
            ForEach(Tab.allCases, id: \.self) { t in
                Button {
                    withAnimation(.easeInOut(duration: 0.15)) { select(t) }
                } label: {
                    VStack(spacing: 3) {
                        Image(systemName: t.icon).font(.system(size: 20))
                        Text(t.label).font(kf(.caption2))
                    }
                    .foregroundColor(nav.tab == t ? Kitchen.fire : Kitchen.cream.opacity(0.5))
                    .frame(maxWidth: .infinity)
                    .overlay(alignment: .topTrailing) {
                        // 通知红点：不在灶台列表上（进了别的详情 / 切了 tab）时
                        // 没看的锅来过新帧 → 灶台 tab 亮点
                        if t == .kitchens, host.sessions.contains(where: { $0.hasNew }),
                           !(nav.tab == .kitchens && nav.viewing == nil) {
                            Circle().fill(Kitchen.error).frame(width: 8, height: 8)
                                .offset(x: 10, y: -2)
                        }
                    }
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.vertical, 8)
        .background(Kitchen.tabbar)
    }

    private func select(_ t: Tab) {
        AppNav.shared.tab = t
    }
}

// MARK: - tab 1：灶台（任务列表 + session 锅卡）

struct KitchensTab: View {
    @EnvironmentObject var host: A2Host
    @ObservedObject private var nav = AppNav.shared
    @ObservedObject private var theme = AppTheme.shared
    @State private var path: [String] = []
    @State private var newTask = false

    var body: some View {
        NavigationStack(path: $path) {
            ScrollView {
                LazyVStack(spacing: 12) {
                    if host.sessions.isEmpty {
                        emptyHint
                    }
                    ForEach(host.sessions) { s in
                        NavigationLink(value: s.id) {
                            PotCard(session: s)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(16)
            }
            .navigationTitle("灶台")
            .navigationDestination(for: String.self) { sid in
                if let s = host.sessions.first(where: { $0.id == sid }) {
                    PotDetail(session: s)
                }
            }
            .toolbar {
                ToolbarItem(placement: .primaryAction) {
                    Button { newTask = true } label: { Image(systemName: "plus") }
                        .tint(Kitchen.fire)
                }
            }
            .sheet(isPresented: $newTask) { NewTaskSheet() }
        }
        .onChange(of: nav.popRoot) { _, flag in
            if flag {
                path = []         // 弹回锅卡列表（自测用）
                nav.popRoot = false
            }
        }
        .onChange(of: nav.detail) { _, sid in
            if let sid, !sid.isEmpty {
                path = [sid]      // 程序化进详情（自测用）
                nav.viewing = sid
                nav.detail = nil
            }
        }
    }

    private var emptyHint: some View {
        VStack(spacing: 8) {
            Image(systemName: "flame").font(.system(size: 40)).foregroundColor(Kitchen.fire.opacity(0.4))
            Text("灶台空着").font(kf(.headline)).foregroundColor(Kitchen.cream)
            Text("点右上 + 起一锅任务").font(kf(.caption)).foregroundColor(Kitchen.cream.opacity(0.5))
        }
        .padding(.top, 120)
    }
}

struct PotCard: View {
    @ObservedObject var session: A2Session
    @ObservedObject private var theme = AppTheme.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(session.title).font(kf(.headline)).foregroundColor(Kitchen.cream)
                if session.hasNew {
                    Circle().fill(Kitchen.error).frame(width: 8, height: 8)
                }
                Spacer()
                Image(systemName: "chevron.right").font(kf(.caption)).foregroundColor(Kitchen.cream.opacity(0.3))
            }
            Text(session.template).font(kf(.caption)).foregroundColor(Kitchen.fire)
            HStack(spacing: 6) {
                Circle().fill(progress >= 1 ? Kitchen.ok : Kitchen.fire).frame(width: 7, height: 7)
                Text(statusText).font(kf(.caption2)).foregroundColor(Kitchen.cream.opacity(0.6))
                Text("帧 #\(session.lastSeq)").font(kf(.caption2)).foregroundColor(Kitchen.cream.opacity(0.4))
            }
        }
        .padding(12)
        .background(Kitchen.card)
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }

    private var progress: Double { findProgress(session.tree) ?? -1 }
    private var statusText: String {
        progress >= 1 ? "完成" : progress >= 0 ? "炖着…" : "准备中"
    }

    private func findProgress(_ n: A2Node?) -> Double? {
        guard let n else { return nil }
        if n.type == "progress", let v = n.prop("value")?.doubleValue, v >= 0 { return v }
        for c in n.kids { if let r = findProgress(c) { return r } }
        return nil
    }
}

struct PotDetail: View {
    @ObservedObject var session: A2Session
    @EnvironmentObject var host: A2Host
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        ScrollView {
            if let tree = session.tree {
                VStack(spacing: 12) {
                    NodeView(node: tree, session: session, host: host)
                }
                .padding(16)
            } else {
                ProgressView().tint(Kitchen.fire).padding(.top, 100)
            }
        }
        .modifier(ScrollStress())
        .onAppear { session.hasNew = false }   // 进锅看帧，红点即清
        .background(Kitchen.bg)
        .navigationTitle(session.title)
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button(role: .destructive) {
                    host.closeSession(session.id)
                    dismiss()   // 关锅 = 关 tab = session.close
                } label: { Image(systemName: "xmark.circle") }
            }
        }
    }
}

// MARK: - 新建任务 sheet（固定模板）

struct NewTaskSheet: View {
    @EnvironmentObject var host: A2Host
    @ObservedObject private var theme = AppTheme.shared
    @Environment(\.dismiss) private var dismiss

    struct Tpl { let id: String; let title: String; let sub: String; let icon: String }
    static let tpls = [
        Tpl(id: "dir_inventory", title: "目录清单", sub: "本地扫描，不需要模型", icon: "folder"),
        Tpl(id: "text_summary", title: "文本摘要", sub: "模型把长文折叠成要点", icon: "doc.text"),
        Tpl(id: "model_qa", title: "问答压测", sub: "连打模型 5 题，看吞吐", icon: "bolt"),
        Tpl(id: "clean_sweep", title: "清灶审批", sub: "L0-L3 审批卡全链路", icon: "checkmark.shield"),
        Tpl(id: "control_panel", title: "控制面板", sub: "五类控件交互全回路", icon: "slider.horizontal.3"),
        Tpl(id: "component_gallery", title: "组件画廊", sub: "20 类组件词汇全覆盖", icon: "square.grid.2x2"),
        Tpl(id: "deep_nest", title: "深嵌套", sub: "限深内合法深树渲染", icon: "arrow.down.to.line"),
        Tpl(id: "grid_matrix", title: "嵌套矩阵", sub: "grid 嵌 grid 组合渲染", icon: "squareshape.split.3x3"),
        Tpl(id: "ledger", title: "Token 账本", sub: "模型调用流水与 token 消耗", icon: "chart.bar"),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("起新锅").font(kf(.title3, .bold)).foregroundColor(Kitchen.cream)
            ForEach(Self.tpls, id: \.id) { t in
                Button {
                    host.openSession(template: t.id,
                                     params: t.id == "model_qa" ? ["n": 5] : [:])
                    dismiss()
                } label: {
                    HStack(spacing: 12) {
                        Image(systemName: t.icon).font(.system(size: 22)).foregroundColor(Kitchen.fire)
                            .frame(width: 36)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(t.title).font(kf(.body, .medium)).foregroundColor(Kitchen.cream)
                            Text(t.sub).font(kf(.caption)).foregroundColor(Kitchen.cream.opacity(0.5))
                        }
                        Spacer()
                        Image(systemName: "plus.circle.fill").foregroundColor(Kitchen.fire)
                    }
                    .padding(12)
                    .background(Kitchen.card)
                    .clipShape(RoundedRectangle(cornerRadius: 12))
                }
                .buttonStyle(.plain)
            }
            Spacer()
        }
        .padding(20)
        .background(Kitchen.bg)
    }
}

// MARK: - tab 2：我的（策略 / 账本 / 连接）

struct PantryTab: View {
    @EnvironmentObject var host: A2Host
    @ObservedObject private var theme = AppTheme.shared

    var body: some View {
        NavigationStack {
            List {
                Section("连接") {
                    LabeledRow(k: "host server", v: host.connected ? "在线" : "离线")
                    // M56：真实连接地址（隔离演练/多端点场景下不再写死 8900）
                    LabeledRow(k: "端点", v: host.url.absoluteString)
                    // 模型端点状态见「Token 账本」锅（切换/回切/探活计数）
                    if let e = host.lastError {
                        Text(e).font(kf(.caption)).foregroundColor(Kitchen.error)
                    }
                }
                Section("外观") {
                    Picker("主题", selection: $theme.light) {
                        Text("深色").tag(false)
                        Text("浅色").tag(true)
                    }
                    .pickerStyle(.segmented)
                    .listRowBackground(Kitchen.card)
                }
                Section("显示") {
                    Picker("字号", selection: $theme.textSize) {
                        ForEach(TextSize.allCases, id: \.self) { s in
                            Text(s.label).tag(s)
                        }
                    }
                    .pickerStyle(.segmented)
                    .listRowBackground(Kitchen.card)
                }
                Section("审批策略") {
                    LabeledRow(k: "L0 只读", v: "自动放行")
                    LabeledRow(k: "L1 记住", v: "首次确认")
                    LabeledRow(k: "L2 每次确认", v: "删文件 / 大推理")
                    LabeledRow(k: "L3 双确认", v: "清空历史")
                }
                Section("锅里") {
                    LabeledRow(k: "session 数", v: "\(host.sessions.count)")
                    LabeledRow(k: "总帧数", v: "\(host.sessions.reduce(0) { $0 + $1.lastSeq })")
                }
            }
            .scrollContentBackground(.hidden)
            .navigationTitle("我的")
        }
    }
}

struct LabeledRow: View {
    let k: String
    let v: String
    @ObservedObject private var theme = AppTheme.shared
    var body: some View {
        HStack {
            Text(k).foregroundColor(Kitchen.cream.opacity(0.7))
            Spacer()
            Text(v).font(kf(.caption).monospaced()).foregroundColor(Kitchen.cream)
        }
        .listRowBackground(Kitchen.card)
    }
}

// MARK: - main

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
