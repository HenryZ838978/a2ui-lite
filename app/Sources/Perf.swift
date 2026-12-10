// Perf.swift —— 帧率测量（CVDisplayLink）+ 性能自测场景。
// 验收门：长列表滚动 ≥58fps。无法用无障碍合成滚动手势，
// 改用 ScrollViewReader 程序化滚动（相同渲染路径），CVDisplayLink 记帧间隔。
import SwiftUI
import CoreVideo

final class FPSMeter: ObservableObject {
    private var link: CVDisplayLink?
    private var intervals: [Double] = []      // 秒
    private var last: Double?
    private static var secsPerTick: Double = 1
    private static let box = FPSMeter()

    static func shared() -> FPSMeter { box }

    func start() {
        guard link == nil else { return }
        intervals.removeAll()
        last = nil
        var l: CVDisplayLink?
        CVDisplayLinkCreateWithActiveCGDisplays(&l)
        guard let l else { return }
        var info = mach_timebase_info_data_t()
        mach_timebase_info(&info)
        FPSMeter.secsPerTick = Double(info.numer) / Double(info.denom) / 1e9

        let ctx = Unmanaged.passRetained(self).toOpaque()
        CVDisplayLinkSetOutputCallback(l, { _, now, _, _, _, userInfo in
            guard let userInfo else { return kCVReturnSuccess }
            let me = Unmanaged<FPSMeter>.fromOpaque(userInfo).takeUnretainedValue()
            let secs = Double(now.pointee.hostTime) * FPSMeter.secsPerTick
            if let last = me.last {
                me.intervals.append(max(0, secs - last))
            }
            me.last = secs
            return kCVReturnSuccess
        }, ctx)
        CVDisplayLinkStart(l)
        link = l
    }

    func stopAndReport() -> [String: Any]? {
        if let l = link {
            CVDisplayLinkStop(l)
            link = nil
        }
        last = nil
        guard !intervals.isEmpty else { return nil }
        let fps = intervals.sorted().map { 1.0 / $0 }
        let avg = 1.0 / (intervals.reduce(0, +) / Double(intervals.count))
        func pct(_ p: Double) -> Double {   // p 分位的 fps（低分位=最差）
            fps[min(fps.count - 1, Int(Double(fps.count) * p))]
        }
        return [
            "samples": intervals.count,
            "fps_avg": (avg * 100).rounded() / 100,
            "fps_p50": (pct(0.5) * 100).rounded() / 100,
            "fps_p05": (pct(0.05) * 100).rounded() / 100,
            "gate_fps_ge_58_avg": avg >= 58,
        ]
    }
}

/// 滚动压测：挂在 PotDetail 的 ScrollView 上，收到通知后上下滚 12 趟并出报告。
struct ScrollStress: ViewModifier {
    @State private var flip = false

    func body(content: Content) -> some View {
        ScrollViewReader { proxy in
            content
                .onReceive(NotificationCenter.default.publisher(
                    for: .scrollStress)) { _ in
                    Task { @MainActor in
                        FPSMeter.shared().start()
                        let env = ProcessInfo.processInfo.environment
                        var sentInteracts = 0   // M80：interacts 哨兵
                        // M83：交互应答哨兵基线——交互期间 lastSeq 增量
                        // = 收到的应答 patch 数（控件名错被 server 静默
                        // 拒 → 增量 0，防「发过但没人理」的假门）
                        let seq0 = A2Host.shared.sessions.last?.lastSeq ?? 0
                        let rows = Int(env["A2UI_PERF_ROWS"] ?? "") ?? 1000
                        // M67：滚动锚点按模板适配——gallery 页没有
                        // n_xxxx 行 id，硬套 dir_inventory 的锚点会让
                        // scrollTo 落空变「静置帧率」假门
                        let tpl = env["A2UI_PERF_TEMPLATE"] ?? "dir_inventory"
                        let bottom: String, top: String
                        if tpl == "component_gallery" {
                            bottom = "lt_\(rows - 1)"   // gallery 行 id 无零填充
                            top = "gb_0"
                        } else if tpl == "grid_matrix" {
                            // M74：嵌套矩阵——底锚是交互行 select（树尾），
                            // 顶锚是首 cell 标签（嵌套 ForEach 内的 id）
                            bottom = "sel_step"
                            top = "cl_0"
                        } else if tpl == "deep_nest" {
                            // M76：深嵌套窄链——顶锚首层行、底锚叶子
                            //（都在嵌套 ForEach 内的 id）
                            bottom = "leaf"
                            top = "row_0"
                        } else if tpl == "matrix_nest" {
                            // M88：深链矩阵——顶锚首 cell 首层行、底锚
                            // 末 cell 链底徽章（嵌套 ForEach × 递归链内 id）
                            bottom = "nb_\(rows - 1)"
                            top = "nl_0_0"
                        } else {
                            bottom = String(format: "n_%04d", rows - 1)
                            top = "n_0000"
                        }
                        for i in 0..<12 {
                            let target = i % 2 == 0 ? bottom : top
                            withAnimation(.linear(duration: 0.45)) {
                                proxy.scrollTo(target, anchor: .top)
                            }
                            // M80：滚动进行中并发交互——交互应答 patch
                            // 引发整树 re-render 与滚动帧率竞争（真实
                            // 用户操作轴：滚动中点控件）
                            // M83：交互控件按模板适配（deep_nest 的
                            // 交互行控件名与 grid_matrix 不同）
                            if env["A2UI_PERF_INTERACT"] == "1" {
                                let isNest = tpl == "deep_nest"
                                let btn = isNest ? "btn_tick" : "btn_bump"
                                let tg = isNest ? "tg_fold" : "tg_run"
                                let sel = isNest ? "sel_gear" : "sel_step"
                                let gears = isNest ? ["浅", "中", "深"]
                                                  : ["轻", "中", "重"]
                                for j in 0..<3 {
                                    try? await Task.sleep(
                                        nanoseconds: 150_000_000)
                                    guard let sid =
                                        A2Host.shared.sessions.last?.id
                                        else { break }
                                    switch (i * 3 + j) % 3 {
                                    case 0:
                                        A2Host.shared.interact(
                                            sid, nodeId: btn,
                                            event: "tap")
                                    case 1:
                                        A2Host.shared.interact(
                                            sid, nodeId: tg,
                                            event: "toggle",
                                            value: (i * 3 + j) % 6 == 1)
                                    default:
                                        A2Host.shared.interact(
                                            sid, nodeId: sel,
                                            event: "change",
                                            value: gears[
                                                (i * 3 + j) % 9 / 3])
                                    }
                                    sentInteracts += 1
                                }
                            }
                            try? await Task.sleep(nanoseconds: 500_000_000)
                        }
                        // M95：锚点可见性——最后一滚到底锚稳住后快照
                        // 滚动末位置（A2UI_PERF_SNAP=1 时；scrollTo
                        // 之后链底徽章真在屏的快照证据，文件名哨兵）
                        // M96：通知 object 传模板名（sv_<tpl>）——
                        // 快照按模板命名，推广到全部滚动门模板
                        if env["A2UI_PERF_SNAP"] == "1" {
                            withAnimation(.linear(duration: 0.45)) {
                                proxy.scrollTo(bottom, anchor: .top)
                            }
                            try? await Task.sleep(nanoseconds: 900_000_000)
                            NotificationCenter.default.post(
                                name: .scrollSnapBottom,
                                object: "sv_\(tpl)")
                            try? await Task.sleep(
                                nanoseconds: 400_000_000)
                        }
                        if var r = FPSMeter.shared().stopAndReport(),
                           let dir = ProcessInfo.processInfo.environment["A2UI_PERF_OUT"] {
                            // M60：档位快照进报告当哨兵（旧二进制无此字段
                            // → 探针可证特大档口径真的生效，防假门）
                            r["textsize"] = AppTheme.shared.textSize.rawValue
                            // M97：主题快照同款哨兵（浅色口径真的生效）
                            r["appearance"] =
                                AppTheme.shared.light ? "light" : "dark"
                            // M67：模板快照同款哨兵
                            r["template"] = tpl
                            // M74：锚点快照同款——锚点落空 scrollTo 不动
                            // 是静置帧率假门（60fps 照样过），此字段锁锚点
                            r["scroll_anchors"] = "\(top)->\(bottom)"
                            // M80：并发交互哨兵——旧二进制无此字段，
                            // 证明交互真的在滚动窗口里发出去过
                            r["interacts"] = sentInteracts
                            // M83：应答哨兵——交互发出的 patch 帧回来
                            // 的数量（re-render 真的发生过）
                            r["interact_replies"] =
                                (A2Host.shared.sessions.last?.lastSeq ?? 0)
                                - seq0
                            let url = URL(fileURLWithPath: dir)
                            if let data = try? JSONSerialization.data(
                                withJSONObject: r, options: .prettyPrinted) {
                                try? data.write(to: url)
                            }
                        }
                    }
                }
        }
    }
}

extension Notification.Name {
    static let scrollStress = Notification.Name("a2ui.scrollStress")
    // M95：ScrollStress 尾滚到底锚稳住后，让 AppDelegate 截一张
    // 滚动末位置（锚点可见性——链底徽章真在屏的快照证据）
    static let scrollSnapBottom = Notification.Name("a2ui.scrollSnapBottom")
}
