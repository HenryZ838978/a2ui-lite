"""A2UI 子集协议真相（唯一实现）。

组件词汇表、props 白名单、patch op 语义、事件格式、校验与修复。
server/ 与 probes/ 一律 import 本模块，禁止自行复制常量。
规范文本见 context/A2UI.md 与 proto/README.md。
"""
from __future__ import annotations

import re
from typing import Any

# ---------------------------------------------------------------- vocabulary

STRUCTURE = ("container", "column", "row", "list", "grid", "section")
CONTENT = ("text", "heading", "image", "badge", "divider")
INTERACTIVE = ("button", "toggle", "text_field", "select", "slider")
STATUS = ("progress", "status", "skeleton")
APPROVAL = ("approval",)

COMPONENT_TYPES = frozenset(STRUCTURE + CONTENT + INTERACTIVE + STATUS + APPROVAL)

_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

# props 白名单：type -> 允许的 prop 名（未列出 = 非法，校验时剔除）。
# 语义槽位（value 类）由 host server 填充，模型只给 slot 名。
PROPS: dict[str, frozenset[str]] = {
    "container": frozenset({"padding", "gap"}),
    "column": frozenset({"padding", "gap"}),
    "row": frozenset({"padding", "gap", "align"}),
    "list": frozenset({"title"}),
    "grid": frozenset({"cols"}),
    "section": frozenset({"title"}),
    "text": frozenset({"text", "style"}),          # text: slot 名，服务端解析为值
    "heading": frozenset({"text", "level"}),
    "image": frozenset({"src", "alt"}),
    "badge": frozenset({"text", "tone"}),
    "divider": frozenset(),
    "button": frozenset({"label", "style", "event"}),
    "toggle": frozenset({"label", "value", "event"}),
    "text_field": frozenset({"label", "value", "placeholder", "event"}),
    "select": frozenset({"label", "options", "value", "event"}),
    "slider": frozenset({"label", "min", "max", "value", "event"}),
    "progress": frozenset({"value", "label"}),       # value 0.0-1.0 或 -1 (不确定)
    "status": frozenset({"state", "text"}),          # state: idle|active|done|error
    "skeleton": frozenset({"kind", "lines"}),        # 占位声明，防 late 重排
    "approval": frozenset({"level", "title", "detail",
                           "confirm_label", "cancel_label", "expiry"}),
}

# 叶子组件（无 children）
LEAF_TYPES = frozenset(
    {"text", "heading", "image", "badge", "divider", "button", "toggle",
     "text_field", "select", "slider", "progress", "status", "skeleton",
     "approval"})

# M69：树深度上限——合法 UI 树 <12 层；病态深树（1 万层嵌套）会打爆
# 递归实现（红点实测 RecursionError），sanitize 在此深度拒绝超深子树
MAX_DEPTH = 32

# ---------------------------------------------------------------- messages


def valid_id(node_id: Any) -> bool:
    return isinstance(node_id, str) and bool(_ID_RE.match(node_id))


def _check_value(type_: str, prop: str, value: Any) -> bool:
    """对关键 prop 做值域检查（宽松：宁可截断也不断流）。"""
    if type_ == "approval" and prop == "level":
        return value in ("L0", "L1", "L2", "L3")
    if type_ == "status" and prop == "state":
        return value in ("idle", "active", "done", "error")
    if prop in ("value", "min", "max") and type_ in ("progress", "slider"):
        return isinstance(value, (int, float))
    return True


def _sanitize_one(node: Any, path: str,
                   errors: list[str]) -> dict | None:
    """单节点校验（不含 children）——迭代版 sanitize_node 的内核。"""
    if not isinstance(node, dict):
        errors.append(f"{path}: node not dict")
        return None
    type_ = node.get("type")
    if type_ not in COMPONENT_TYPES:
        errors.append(f"{path}: unknown type {type_!r}")
        return None
    node_id = node.get("id")
    if not valid_id(node_id):
        errors.append(f"{path}: bad id {node_id!r} (regen)")
        node_id = _regen_id(type_)
    out: dict[str, Any] = {"type": type_, "id": node_id, "props": {}}
    allowed = PROPS[type_]
    props = node.get("props") or {}
    if not isinstance(props, dict):
        props = {}
        errors.append(f"{path}:{node_id}: props not dict")
    for k, v in props.items():
        if k not in allowed:
            errors.append(f"{path}:{node_id}: drop prop {k}")
            continue
        if not _check_value(type_, k, v):
            errors.append(f"{path}:{node_id}: bad value {k}={v!r}")
            continue
        out["props"][k] = v
    return out


def sanitize_node(node: Any, path: str = "root",
                  errors: list[str] | None = None) -> dict | None:
    """校验并修复单个组件节点（含整棵子树）。返回修复后的节点或 None。

    修复策略：未知 type → None；props 里非法键/值 → 剔除；id 非法 → 重生成。
    M69 迭代化 + MAX_DEPTH：原递归版被病态深树（1 万层嵌套）打爆
    Python 递归栈（红点实测 RecursionError，intent.py 的「任意输入
    不抛异常」铁律破功）。显式栈遍历，超深子树拒绝（errors 记 too deep）。
    """
    if errors is None:
        errors = []
    root = _sanitize_one(node, path, errors)
    if root is None or root["type"] in LEAF_TYPES:
        return root
    # stack: (输出父节点, 输入父节点, 孩子 path 前缀, 父深度)
    stack: list[tuple[dict, dict, str, int]] = [
        (root, node, f"{path}/{root['id']}", 0)]
    while stack:
        parent_out, parent_in, prefix, depth = stack.pop()
        children = parent_in.get("children") or []
        if not isinstance(children, list):
            errors.append(f"{prefix}: children not list")
            children = []
        kids: list[dict] = []
        for i, c in enumerate(children):
            cpath = f"{prefix}[{i}]"
            if depth + 1 > MAX_DEPTH:
                errors.append(f"{cpath}: too deep (>{MAX_DEPTH})")
                continue
            fixed = _sanitize_one(c, cpath, errors)
            if fixed is not None:
                kids.append(fixed)
                if fixed["type"] not in LEAF_TYPES:
                    stack.append((fixed, c, f"{cpath}/{fixed['id']}",
                                  depth + 1))
        parent_out["children"] = kids
    return root


_id_counter = [0]


def _regen_id(type_: str) -> str:
    _id_counter[0] += 1
    return f"{type_}_{_id_counter[0]:04x}"


# ---------------------------------------------------------------- patches

PATCH_OPS = frozenset({"add", "remove", "replace", "move"})


def sanitize_patch_op(op: Any, errors: list[str] | None = None) -> dict | None:
    """校验单个 patch op。

    格式（按 id 定位，非 JSON Pointer）：
      {"op":"add",     "parent":"id", "index":int, "node":{...}}
      {"op":"remove",  "target":"id"}
      {"op":"replace", "target":"id", "node":{...}}     # 同 id 同型换 props/children
      {"op":"move",    "target":"id", "parent":"id", "index":int}
    """
    if errors is None:
        errors = []
    if not isinstance(op, dict):
        errors.append("op not dict")
        return None
    kind = op.get("op")
    if kind not in PATCH_OPS:
        errors.append(f"unknown op {kind!r}")
        return None
    out = {"op": kind}
    if kind == "add":
        if not valid_id(op.get("parent")):
            errors.append("add: bad parent")
            return None
        idx = op.get("index", 0)
        if not isinstance(idx, int) or idx < 0:
            idx = 0
        node = sanitize_node(op.get("node"), "patch", errors)
        if node is None:
            return None
        out.update(parent=op["parent"], index=idx, node=node)
    elif kind == "remove":
        if not valid_id(op.get("target")):
            errors.append("remove: bad target")
            return None
        out["target"] = op["target"]
    elif kind == "replace":
        if not valid_id(op.get("target")):
            errors.append("replace: bad target")
            return None
        node = op.get("node")
        if not isinstance(node, dict) or node.get("id") != op["target"]:
            # replace 必须保 id 稳定；不一致 → 强制对齐
            if isinstance(node, dict):
                node = dict(node)
                node["id"] = op["target"]
            else:
                errors.append("replace: no node")
                return None
        fixed = sanitize_node(node, "patch", errors)
        if fixed is None:
            return None
        fixed["id"] = op["target"]
        out.update(target=op["target"], node=fixed)
    else:  # move
        if not valid_id(op.get("target")) or not valid_id(op.get("parent")):
            errors.append("move: bad target/parent")
            return None
        idx = op.get("index", 0)
        if not isinstance(idx, int) or idx < 0:
            idx = 0
        out.update(target=op["target"], parent=op["parent"], index=idx)
    return out


def sanitize_patch(ops: Any) -> list[dict]:
    """整条 patch 消息清洗。坏 op 剔除，不抛异常。"""
    if not isinstance(ops, list):
        return []
    errors: list[str] = []
    out = []
    for op in ops:
        fixed = sanitize_patch_op(op, errors)
        if fixed is not None:
            out.append(fixed)
    if errors:
        import logging
        logging.getLogger("a2ui").warning("patch sanitized: %s", errors)
    return out


# ---------------------------------------------------------------- tree utils


def collect_ids(node: dict, into: set | None = None) -> set:
    if into is None:
        into = set()
    into.add(node["id"])
    for c in node.get("children", []):
        collect_ids(c, into)
    return into


def apply_patch(tree: dict, ops: list[dict],
               copy_tree: bool = True) -> dict:
    """把 patch 应用到树，返回新树（服务端权威树也用它维护）。

    纯函数；客户端 SDK 同语义实现，保证两端一致。
    索引化：先一遍 O(N) 建 id→(node, parent, siblings) 映射，之后每个 op
    O(1) 定位（逐 op 全树 DFS 是 O(N×ops)——5000 行单帧实测 p95 36.9ms）。
    copy_tree=False 是客户端语义（树是自己的，原位修改，不做防御性深拷）；
    server 维护权威树用默认 True（隔离 ops 里共享的 dict 引用）。
    """
    if copy_tree:
        import copy
        tree = copy.deepcopy(tree)

    # id -> (node, parent, siblings)；根是 (root, None, None)
    index: dict[str, tuple] = {}

    def reg(node: dict, parent: dict | None, sibs: list | None) -> None:
        stack = [(node, parent, sibs)]
        while stack:
            n, p, s = stack.pop()
            index[n["id"]] = (n, p, s)
            kids = n.get("children")
            if kids:
                for c in kids:
                    stack.append((c, n, kids))

    def unreg(node: dict) -> None:
        stack = [node]
        while stack:
            n = stack.pop()
            kids = n.get("children")
            if kids:
                stack.extend(kids)
            index.pop(n["id"], None)

    reg(tree, None, None)

    for op in ops:
        kind = op["op"]
        if kind == "add":
            hit = index.get(op["parent"])
            if not hit:
                continue
            pnode = hit[0]
            pnode.setdefault("children", [])
            idx = min(op["index"], len(pnode["children"]))
            pnode["children"].insert(idx, op["node"])
            reg(op["node"], pnode, pnode["children"])
        elif kind == "remove":
            hit = index.get(op["target"])
            if not hit:
                continue
            node, sibs = hit[0], hit[2]
            if sibs is None:
                continue  # 不许删根
            unreg(node)
            sibs[:] = [c for c in sibs if c["id"] != op["target"]]
        elif kind == "replace":
            hit = index.get(op["target"])
            if not hit:
                continue
            node, parent, sibs = hit
            if sibs is None:
                # 替换根：只允许换内容保 id；根换了整棵索引重建
                if op["node"]["id"] == tree["id"]:
                    tree = op["node"]
                    index.clear()
                    reg(tree, None, None)
                continue
            unreg(node)
            for i, c in enumerate(sibs):
                if c["id"] == op["target"]:
                    sibs[i] = op["node"]
                    break
            reg(op["node"], parent, sibs)
        elif kind == "move":
            hit = index.get(op["target"])
            if not hit:
                continue
            node, sibs = hit[0], hit[2]
            if sibs is None:
                continue
            sibs[:] = [c for c in sibs if c["id"] != op["target"]]
            dest = index.get(op["parent"])
            if not dest:
                sibs.append(node)  # 目的地没了就放回原处末尾
                continue
            dnode = dest[0]
            dnode.setdefault("children", [])
            idx = min(op["index"], len(dnode["children"]))
            dnode["children"].insert(idx, node)
            index[op["target"]] = (node, dnode, dnode["children"])
    return tree


# ---------------------------------------------------------------- events

EVENTS = frozenset({"tap", "toggle", "change", "submit", "confirm", "cancel"})


def valid_interaction(msg: Any) -> bool:
    return (isinstance(msg, dict)
            and valid_id(msg.get("node_id"))
            and msg.get("event") in EVENTS
            and isinstance(msg.get("session_id"), str))


def valid_session_msg(msg: Any) -> bool:
    """session.pause / session.unpause 的消息级校验：至少得是带非空
    session_id 的 dict（unknown_session 归 server 生命周期层判断）。"""
    sid = msg.get("session_id") if isinstance(msg, dict) else None
    return isinstance(sid, str) and bool(sid.strip())
