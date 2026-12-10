// A2UICore.swift —— proto/a2ui.py 的 Swift 镜像：节点模型 + patch 语义。
// 协议真相在 proto/；本文件是客户端 SDK，apply 语义与服务端一致。
import Foundation

// MARK: - JSON 值（props 是异构字典，需要自解码）

enum JSONValue: Codable, Equatable, Hashable {
    case string(String)
    case number(Double)
    case bool(Bool)
    case null
    case array([JSONValue])
    case object([String: JSONValue])

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let v = try? c.decode(String.self) { self = .string(v) }
        else if let v = try? c.decode(Bool.self) { self = .bool(v) }
        else if let v = try? c.decode(Double.self) { self = .number(v) }
        else if c.decodeNil() { self = .null }
        else if let v = try? c.decode([JSONValue].self) { self = .array(v) }
        else if let v = try? c.decode([String: JSONValue].self) { self = .object(v) }
        else { throw DecodingError.dataCorruptedError(
            in: c, debugDescription: "unsupported JSON") }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .string(let v): try c.encode(v)
        case .number(let v): try c.encode(v)
        case .bool(let v): try c.encode(v)
        case .null: try c.encodeNil()
        case .array(let v): try c.encode(v)
        case .object(let v): try c.encode(v)
        }
    }

    var stringValue: String? { if case .string(let s) = self { return s }; return nil }
    var doubleValue: Double? { if case .number(let d) = self { return d }; return nil }
    var boolValue: Bool? { if case .bool(let b) = self { return b }; return nil }
    var arrayValue: [JSONValue]? { if case .array(let a) = self { return a }; return nil }
    var text: String { stringValue ?? "" }
}

// MARK: - 组件节点

struct A2Node: Codable, Equatable, Identifiable {
    var type: String
    var id: String
    var props: [String: JSONValue]?
    var children: [A2Node]?

    var kids: [A2Node] { children ?? [] }
    func prop(_ name: String) -> JSONValue? { props?[name] }
}

// MARK: - 帧与消息

struct FrameInitial: Codable {
    let type: String
    let session_id: String
    let seq: Int
    let root: A2Node
}

struct FramePatch: Codable {
    let type: String
    let session_id: String
    let seq: Int
    let ops: [PatchOp]
}

struct PatchOp: Codable {
    let op: String
    var target: String?
    var parent: String?
    var index: Int?
    var node: A2Node?
}

struct SessionReady: Codable {
    let type: String
    let session_id: String
    let template: String
    let title: String
}

struct FrameError: Codable {
    let code: String
    var detail: String?
    var sessionId: String?

    enum CodingKeys: String, CodingKey {
        case code, detail
        case sessionId = "session_id"
    }
}

enum A2Frame {
    case initial(FrameInitial)
    case patch(FramePatch)
    case ready(SessionReady)
    case failure(FrameError)
    case other(String)

    static func parse(_ data: Data) -> A2Frame? {
        guard let t = try? JSONDecoder().decode(
            [String: JSONValue].self, from: data)["type"]?.stringValue else { return nil }
        let dec = JSONDecoder()
        switch t {
        case "frame.initial":
            return (try? dec.decode(FrameInitial.self, from: data)).map { .initial($0) }
        case "frame.patch":
            return (try? dec.decode(FramePatch.self, from: data)).map { .patch($0) }
        case "session.ready":
            return (try? dec.decode(SessionReady.self, from: data)).map { .ready($0) }
        case "error":
            return (try? dec.decode(FrameError.self, from: data)).map { .failure($0) }
        default:
            return .other(t ?? "")
        }
    }
}

// MARK: - patch 应用（与服务端 proto.apply_patch 同语义：按 id 定位）

enum A2Tree {
    static func find(_ id: String, in node: A2Node,
                     parent: A2Node?,
                     siblings: [A2Node]) -> (A2Node, A2Node?, [A2Node])? {
        if node.id == id { return (node, parent, siblings) }
        for c in node.kids {
            if let r = find(id, in: c, parent: node, siblings: node.kids) {
                return r
            }
        }
        return nil
    }

    /// 纯函数：返回应用后的新树。
    /// 索引化（与 proto/a2ui.py 对齐）：值语义 struct 树逐 op 全树 replace
    /// 是 O(N×ops)（5000 行实测单帧 54.7ms）——class Box 引用语义建一次
    /// id→(节点, 父节点) 索引、原位修改、最后一次性展平回值树。
    static func apply(_ tree: A2Node, ops: [PatchOp]) -> A2Node {
        final class Box {
            var node: A2Node
            var kids: [Box]
            init(_ n: A2Node) {
                node = n
                kids = n.kids.map { Box($0) }
            }
        }
        var idx: [String: (box: Box, parent: Box?)] = [:]

        func reg(_ b: Box, parent: Box?) {
            idx[b.node.id] = (b, parent)
            for k in b.kids { reg(k, parent: b) }
        }
        func unreg(_ b: Box) {
            for k in b.kids { unreg(k) }
            idx[b.node.id] = nil
        }
        func flatten(_ b: Box) -> A2Node {
            var n = b.node
            // 空也必须覆盖：Box.kids 是权威（remove 只改了它），
            // node.children 还是建 Box 时的旧孩子
            n.children = b.kids.isEmpty ? nil : b.kids.map(flatten)
            return n
        }

        let root = Box(tree)
        reg(root, parent: nil)

        for op in ops {
            switch op.op {
            case "add":
                guard let parent = op.parent, let node = op.node,
                      let p = idx[parent] else { continue }
                let nb = Box(node)
                let i = min(op.index ?? 0, p.box.kids.count)
                p.box.kids.insert(nb, at: i)
                reg(nb, parent: p.box)
            case "remove":
                guard let target = op.target, let hit = idx[target],
                      hit.parent != nil else { continue }   // 不许删根
                unreg(hit.box)
                hit.parent!.kids.removeAll { $0.node.id == target }
            case "replace":
                guard let target = op.target, var node = op.node,
                      let hit = idx[target] else { continue }
                node.id = target   // replace 保 id
                if hit.parent == nil {
                    // 替换根：只允许换内容保 id
                    if node.id == root.node.id {
                        root.node = node
                        root.kids = node.kids.map { Box($0) }
                        idx.removeAll()
                        reg(root, parent: nil)
                    }
                    continue
                }
                unreg(hit.box)
                let nb = Box(node)
                if let i = hit.parent!.kids.firstIndex(where: { $0.node.id == target }) {
                    hit.parent!.kids[i] = nb
                }
                reg(nb, parent: hit.parent)
            case "move":
                guard let target = op.target, let parentID = op.parent,
                      let hit = idx[target], hit.parent != nil else { continue }   // 不许动根
                hit.parent!.kids.removeAll { $0.node.id == target }
                guard let dest = idx[parentID] else {
                    hit.parent!.kids.append(hit.box)   // 目的地没了：放回原处末尾
                    continue
                }
                let i = min(op.index ?? 0, dest.box.kids.count)
                dest.box.kids.insert(hit.box, at: i)
                idx[target] = (hit.box, dest.box)
            default:
                continue
            }
        }
        return flatten(root)
    }

    static func replace(id: String, in tree: A2Node, with new: A2Node) -> A2Node? {
        if tree.id == id { return new }
        var t = tree
        t.children = t.kids.map { replace(id: id, in: $0, with: new) ?? $0 }
        return t
    }

    /// 返回 nil 表示「这个节点该被删」；根被删时由调用方兜底。
    static func remove(id: String, from tree: A2Node) -> A2Node? {
        if tree.id == id { return nil }
        var t = tree
        t.children = t.kids.compactMap { remove(id: id, from: $0) }
        return t
    }
}
