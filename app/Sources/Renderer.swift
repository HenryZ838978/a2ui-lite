// Renderer.swift —— A2UI 组件 → SwiftUI 原生视图。20 种 type 全覆盖。
// 铁律：无 WebView / 无 HTML / 无 JS / 无 CSS。
import SwiftUI
import AppKit

// 厨房配色（APP_CONCEPT.md）——M57 起深浅双主题：NSColor
// dynamicProvider 跟随 preferredColorScheme 自动重解析重渲染，
// 全部 Kitchen.xxx 引用零改动。fire/ok/error 两套主题同色（品牌色）。
enum Kitchen {
    /// RGB(0-255) 元组的动态色。
    private static func dyn(_ light: (CGFloat, CGFloat, CGFloat),
                            _ dark: (CGFloat, CGFloat, CGFloat)) -> Color {
        Color(nsColor: NSColor(name: nil) { ap in
            let c = ap.name == .darkAqua ? dark : light
            return NSColor(red: c.0/255, green: c.1/255, blue: c.2/255, alpha: 1)
        })
    }
    /// 透明度变体（卡片底/tab bar 这类叠加层）。
    private static func dynOverlay(darkWhite: CGFloat, darkAlpha: CGFloat,
                                   lightWhite: CGFloat, lightAlpha: CGFloat) -> Color {
        Color(nsColor: NSColor(name: nil) { ap in
            ap.name == .darkAqua
                ? NSColor(white: darkWhite, alpha: darkAlpha)
                : NSColor(white: lightWhite, alpha: lightAlpha)
        })
    }
    /// 背景：深=炭黑灶壁，浅=暖纸色。
    static let bg = dyn((0xF5, 0xF0, 0xE8), (0x14, 0x12, 0x0F))
    /// 品牌强调：炉火橙，主题不变。
    static let fire = Color(red: 0xE8/255, green: 0x84/255, blue: 0x2C/255)
    /// 主文字：深=奶油白，浅=深墨。
    static let cream = dyn((0x2A, 0x25, 0x1D), (0xF2, 0xEB, 0xDD))
    /// 锅卡底：深=白 6% 叠加，浅=黑 4.5% 叠加（纸上的浅压深）。
    static let card = dynOverlay(darkWhite: 1, darkAlpha: 0.06,
                                 lightWhite: 0, lightAlpha: 0.045)
    static let ok = Color.green
    static let error = Color.red
    /// tab bar 底：深=黑 35%，浅=白 65%。
    static let tabbar = dynOverlay(darkWhite: 0, darkAlpha: 0.35,
                                   lightWhite: 1, lightAlpha: 0.65)
}

// MARK: - 单节点渲染

struct NodeView: View {
    let node: A2Node
    let session: A2Session
    @ObservedObject var host: A2Host
    // M58：字号档位变化时组件字体（kf()）要重解析
    @ObservedObject private var theme = AppTheme.shared
    // M61：text_field 本地草稿（输入过程中不等 server 回显，
    // 提交时带 value 发出）
    @State private var draft = ""

    var body: some View {
        Group { dispatch }
    }

    // 大 switch 拆小方法，避免类型检查超时
    @ViewBuilder private var dispatch: some View {
        switch node.type {
        case "container", "column": columnView
        case "row": rowView
        case "grid": gridView
        case "list": listView
        case "section": sectionView
        case "text": textView
        case "heading": headingView
        case "image": imageView
        case "badge": badgeView
        case "divider": dividerView
        case "button": buttonView
        case "toggle": toggleView
        case "text_field": textFieldView
        case "select": selectView
        case "slider": sliderView
        case "progress": progressView
        case "status": statusView
        case "skeleton": skeletonView
        case "approval": ApprovalCard(node: node, session: session, host: host)
        default: EmptyView()   // 未知 type：静默（服务端已 sanitize，不该到这）
        }
    }

    private var columnView: some View {
        VStack(spacing: gap) { children }
            .accessibilityElement(children: .combine)
    }

    private var rowView: some View {
        HStack(spacing: gap) { children }
            .accessibilityElement(children: .combine)
    }

    private var gridView: some View {
        let cols = max(Int(node.prop("cols")?.doubleValue ?? 2), 1)
        let rows = stride(from: 0, to: node.kids.count, by: cols)
            .map { Array(node.kids[$0..<min($0 + cols, node.kids.count)]) }
        return VStack(spacing: gap) {
            ForEach(rows.indices, id: \.self) { r in
                HStack(spacing: gap) {
                    ForEach(rows[r]) { NodeView(node: $0, session: session, host: host) }
                }
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var listView: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let t = title {
                Text(t).font(kf(.subheadline)).foregroundColor(Kitchen.cream.opacity(0.7))
            }
            children
        }
        .accessibilityElement(children: .combine)
    }

    private var sectionView: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(node.prop("title")?.text ?? "")
                .font(kf(.subheadline, .semibold))
                .foregroundColor(Kitchen.fire)
            children
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }

    private var textView: some View {
        Text(node.prop("text")?.text ?? "")
            .font(style(node.prop("style")?.text ?? "body"))
            .foregroundColor(textColor)
    }

    private var headingView: some View {
        Text(node.prop("text")?.text ?? "")
            .font(Int(node.prop("level")?.doubleValue ?? 2) == 1
                  ? kf(.title) : kf(.title3))
            .foregroundColor(Kitchen.cream)
    }

    private var imageView: some View {
        AsyncImage(url: URL(string: node.prop("src")?.text ?? "")) {
            $0.resizable().scaledToFit()
        } placeholder: {
            Rectangle().fill(Kitchen.card)
        }
        .frame(maxHeight: 160).clipShape(RoundedRectangle(cornerRadius: 10))
        // M63：alt prop 首次进 VoiceOver 管道（AsyncImage 不自动读 alt）
        .accessibilityLabel(node.prop("alt")?.text
                            ?? node.prop("src")?.text ?? "图片")
    }

    private var badgeView: some View {
        let tone = toneColor(node.prop("tone")?.text ?? "info")
        return Text(node.prop("text")?.text ?? "")
            .font(kf(.caption2, .bold))
            .padding(.horizontal, 8).padding(.vertical, 3)
            .background(tone.opacity(0.25))
            .foregroundColor(tone)
            .clipShape(Capsule())
    }

    private var dividerView: some View {
        Divider().overlay(Kitchen.cream.opacity(0.15))
            // 装饰性分隔线：读屏跳过
            .accessibilityHidden(true)
    }

    private var buttonView: some View {
        let secondary = node.prop("style")?.text == "secondary"
        return Button {
            host.interact(session.id, nodeId: node.id,
                          event: node.prop("event")?.text ?? "tap")
        } label: {
            Text(node.prop("label")?.text ?? "")
                .font(kf(.subheadline, .semibold))
                .frame(maxWidth: .infinity)
                .padding(.vertical, 10)
                .background(secondary ? Kitchen.cream.opacity(0.1) : Kitchen.fire)
                .foregroundColor(secondary ? Kitchen.cream : .black)
                .clipShape(RoundedRectangle(cornerRadius: 10))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(node.prop("label")?.text ?? "按钮")
    }

    private var toggleView: some View {
        Toggle(node.prop("label")?.text ?? "", isOn: Binding(
            get: { node.prop("value")?.boolValue ?? false },
            set: { host.interact(session.id, nodeId: node.id, event: "toggle", value: $0) }))
            .tint(Kitchen.fire)
            .accessibilityLabel(node.prop("label")?.text ?? "开关")
    }

    private var textFieldView: some View {
        VStack(alignment: .leading, spacing: 4) {
            fieldLabel(node.prop("label")?.text)
            TextField(node.prop("placeholder")?.text ?? "", text: $draft)
                .textFieldStyle(.roundedBorder)
                .onSubmit {
                    // M61：提交把用户输入带给 server（此前不带 value，
                    // server 只知道「提交了」不知道提交了什么）
                    host.interact(session.id, nodeId: node.id,
                                  event: "submit", value: draft)
                }
        }
        .onAppear {
            if draft.isEmpty, let v = node.prop("value")?.text, !v.isEmpty {
                draft = v     // server 下发的初值进输入框（一次性）
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var selectView: some View {
        VStack(alignment: .leading, spacing: 4) {
            fieldLabel(node.prop("label")?.text)
            // M61：select 活控件——此前 .constant 是死选择器，选择永不
            // 回发 server。与 slider/toggle 同一权威回显模式：本地 set
            // 只上报，值以 server patch 回写的 node value 为准。
            Picker("", selection: Binding(
                get: { node.prop("value")?.text ?? "" },
                set: { host.interact(session.id, nodeId: node.id,
                                      event: "change", value: $0) })) {
                ForEach(node.prop("options")?.arrayValue ?? [], id: \.self) { o in
                    Text(o.text).tag(o.text)
                }
            }
            .pickerStyle(.menu)
            .tint(Kitchen.fire)
        }
        .accessibilityElement(children: .combine)
    }

    private var sliderView: some View {
        VStack(alignment: .leading, spacing: 4) {
            fieldLabel(node.prop("label")?.text)
            Slider(value: Binding(
                get: { node.prop("value")?.doubleValue ?? 0 },
                set: { host.interact(session.id, nodeId: node.id, event: "change", value: $0) }),
                in: (node.prop("min")?.doubleValue ?? 0)...(node.prop("max")?.doubleValue ?? 1))
                .tint(Kitchen.fire)
        }
        .accessibilityElement(children: .combine)
    }

    private var progressView: some View {
        let v = node.prop("value")?.doubleValue ?? -1
        return VStack(alignment: .leading, spacing: 4) {
            if let label = node.prop("label")?.text {
                Text(label).font(kf(.caption)).foregroundColor(Kitchen.cream.opacity(0.6))
            }
            if v < 0 { ProgressView().tint(Kitchen.fire) }
            else { ProgressView(value: v).tint(Kitchen.fire) }
        }
        // icon-only spinner 无文案——读屏要能说出「在等什么」
        .accessibilityLabel(node.prop("label")?.text
                            ?? (v < 0 ? "进行中" : "进度"))
        .accessibilityValue(v < 0 ? "" : "\(Int(v * 100))%")
    }

    private var statusView: some View {
        HStack(spacing: 6) {
            Circle().fill(stateColor).frame(width: 8, height: 8)
            Text(node.prop("text")?.text ?? "")
                .font(kf(.caption)).foregroundColor(Kitchen.cream.opacity(0.8))
        }
        // 状态圆点无语义，文本自读——combine 成一条朗读
        .accessibilityElement(children: .combine)
    }

    private var skeletonView: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(0..<Int(node.prop("lines")?.doubleValue ?? 1), id: \.self) { _ in
                RoundedRectangle(cornerRadius: 4)
                    .fill(Kitchen.cream.opacity(0.08))
                    .frame(height: 12)
            }
        }
        .accessibilityLabel("加载中")
    }

    private func fieldLabel(_ text: String?) -> some View {
        Group {
            if let t = text {
                Text(t).font(kf(.caption)).foregroundColor(Kitchen.cream.opacity(0.6))
            }
        }
    }

    private var textColor: Color {
        (node.prop("style")?.text ?? "body") == "caption"
            ? Kitchen.cream.opacity(0.6) : Kitchen.cream
    }

    private var title: String? { node.prop("title")?.text }
    private var gap: CGFloat { node.prop("gap")?.doubleValue ?? 10 }
    @ViewBuilder private var children: some View {
        ForEach(node.kids) { NodeView(node: $0, session: session, host: host) }
    }

    private func style(_ s: String) -> Font {
        switch s {
        case "caption": return kf(.caption)
        case "title": return kf(.title3)
        case "body": fallthrough
        default: return kf(.body)
        }
    }

    private var stateColor: Color {
        switch node.prop("state")?.text ?? "idle" {
        case "done": return Kitchen.ok
        case "error": return Kitchen.error
        case "active": return Kitchen.fire
        default: return .gray
        }
    }

    private func toneColor(_ t: String) -> Color {
        switch t {
        case "ok": return Kitchen.ok
        case "error": return Kitchen.error
        case "warn": return Kitchen.fire
        default: return .blue
        }
    }
}

// MARK: - 审批卡（L0-L3，原生确认位）

struct ApprovalCard: View {
    let node: A2Node
    let session: A2Session
    @ObservedObject var host: A2Host
    // M58：字号档位变化时审批卡字体（kf()）要重解析
    @ObservedObject private var theme = AppTheme.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("审批 \(node.prop("level")?.text ?? "L1")")
                    .font(kf(.caption, .bold))
                    .padding(.horizontal, 8).padding(.vertical, 2)
                    .background(levelColor.opacity(0.25))
                    .foregroundColor(levelColor)
                    .clipShape(Capsule())
                Text(node.prop("title")?.text ?? "")
                    .font(kf(.subheadline, .semibold)).foregroundColor(Kitchen.cream)
            }
            if let detail = node.prop("detail")?.text {
                Text(detail).font(kf(.caption)).foregroundColor(Kitchen.cream.opacity(0.7))
            }
            HStack(spacing: 8) {
                Button {
                    host.interact(session.id, nodeId: node.id, event: "cancel")
                } label: {
                    Text(node.prop("cancel_label")?.text ?? "取消")
                        .frame(maxWidth: .infinity).padding(.vertical, 8)
                        .background(Kitchen.cream.opacity(0.1))
                        .foregroundColor(Kitchen.cream)
                        .clipShape(RoundedRectangle(cornerRadius: 8))
                }.buttonStyle(.plain)
                Button {
                    host.interact(session.id, nodeId: node.id, event: "confirm")
                } label: {
                    Text(node.prop("confirm_label")?.text ?? "确认")
                        .frame(maxWidth: .infinity).padding(.vertical, 8)
                        .background(Kitchen.fire).foregroundColor(.black)
                        .clipShape(RoundedRectangle(cornerRadius: 8))
                }.buttonStyle(.plain)
            }
        }
        .padding(12)
        .background(Kitchen.card)
        .clipShape(RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(levelColor.opacity(0.4)))
        // M63：整卡合并朗读（徽章+标题+说明），确认/取消按钮各自可聚焦
        .accessibilityElement(children: .contain)
    }

    private var levelColor: Color {
        switch node.prop("level")?.text ?? "L1" {
        case "L3": return .red
        case "L2": return Kitchen.fire
        case "L1": return .yellow
        default: return .blue
        }
    }
}
