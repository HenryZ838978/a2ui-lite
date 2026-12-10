import pytest

from server.intent import parse_ops

from a2ui import (COMPONENT_TYPES, MAX_DEPTH, PROPS, apply_patch,
                  sanitize_node, sanitize_patch, valid_id, valid_interaction)


def test_vocabulary_size():
    # 6 结构 + 5 内容 + 5 交互 + 3 状态 + 1 审批 = 20（规范上限 22）
    assert len(COMPONENT_TYPES) == 20
    assert all(t in PROPS for t in COMPONENT_TYPES)


def test_sanitize_good_node():
    node = {"type": "button", "id": "btn_ok",
            "props": {"label": "OK", "event": "confirm"}}
    out = sanitize_node(node)
    assert out == node


def test_sanitize_drops_unknown_prop_and_type():
    node = {"type": "marquee", "id": "bad", "props": {}, "children": []}
    assert sanitize_node(node) is None
    node2 = {"type": "text", "id": "t1", "props": {"text": "hi", "evil": 1}}
    out = sanitize_node(node2)
    assert out["props"] == {"text": "hi"}


def test_sanitize_regen_bad_id():
    node = {"type": "text", "id": "999", "props": {"text": "x"}}
    out = sanitize_node(node)
    assert valid_id(out["id"])


def test_sanitize_nested():
    tree = {"type": "column", "id": "root", "props": {},
            "children": [
                {"type": "heading", "id": "h1", "props": {"text": "T"}},
                {"type": "nope", "id": "x", "props": {}}]}
    out = sanitize_node(tree)
    assert len(out["children"]) == 1
    assert out["children"][0]["id"] == "h1"


def _deep_chain(n):
    """n 层嵌套单链树（最病态形状）。"""
    cur = {"type": "text", "id": "leaf", "props": {"text": "底"}}
    for i in range(n - 1, -1, -1):
        cur = {"type": "container", "id": f"d_{i}", "props": {},
               "children": [cur]}
    return cur


def _depth(node):
    best, stack = 0, [(node, 0)]
    while stack:
        cur, d = stack.pop()
        best = max(best, d)
        for c in cur.get("children", []):
            stack.append((c, d + 1))
    return best


def test_sanitize_deep_tree_no_recursion_crash():
    """M69：病态深树（1 万层）不炸递归栈，超深子树被拒。"""
    ops = sanitize_patch([{"op": "add", "parent": "root", "index": 0,
                           "node": _deep_chain(10000)}])
    # 深子树被拒：留下的 node（若有）深度必须有界
    for op in ops:
        if "node" in op:
            assert _depth(op["node"]) <= MAX_DEPTH


def test_sanitize_depth_boundary():
    """深度 MAX_DEPTH 保留 / +1 拒绝。"""
    out = sanitize_node(_deep_chain(MAX_DEPTH + 1))
    assert _depth(out) == MAX_DEPTH
    out = sanitize_node(_deep_chain(MAX_DEPTH + 2))
    assert _depth(out) <= MAX_DEPTH


def test_parse_ops_deep_json_no_crash():
    """M69：模型文本含深树 JSON → parse_ops 不抛（intent 铁律）。"""
    n = 5000
    leaf = '{"type":"text","id":"leaf","props":{"text":"底"}}'
    payload = ('[{"op":"add","parent":"root","index":0,"node":'
               + "".join('{"type":"container","id":"d_%d","props":{},'
                          '"children":[' % i for i in range(n))
               + leaf + "]}" * n + "}]")
    ops = parse_ops(f"```json\n{payload}\n```")
    for op in ops:
        if "node" in op:
            assert _depth(op["node"]) <= MAX_DEPTH


def test_approval_level_bad_value_dropped():
    node = {"type": "approval", "id": "ap1",
            "props": {"level": "L9", "title": "t"}}
    out = sanitize_node(node)
    assert "level" not in out["props"]


def _tree():
    return {"type": "column", "id": "root", "props": {},
            "children": [
                {"type": "heading", "id": "h1", "props": {"text": "A"}},
                {"type": "text", "id": "t1", "props": {"text": "b"}}]}


def test_apply_add_remove():
    t = apply_patch(_tree(), sanitize_patch([
        {"op": "add", "parent": "root", "index": 1,
         "node": {"type": "text", "id": "t2", "props": {"text": "c"}}}]))
    assert [c["id"] for c in t["children"]] == ["h1", "t2", "t1"]
    t = apply_patch(t, sanitize_patch([{"op": "remove", "target": "t1"}]))
    assert [c["id"] for c in t["children"]] == ["h1", "t2"]


def test_apply_replace_keeps_id():
    t = apply_patch(_tree(), sanitize_patch([
        {"op": "replace", "target": "t1",
         "node": {"type": "status", "id": "t1",
                  "props": {"state": "done", "text": "ok"}}}]))
    assert t["children"][1]["type"] == "status"


def test_apply_move():
    t = apply_patch(_tree(), sanitize_patch([
        {"op": "move", "target": "t1", "parent": "root", "index": 0}]))
    assert [c["id"] for c in t["children"]] == ["t1", "h1"]


def test_apply_patch_is_pure():
    t0 = _tree()
    apply_patch(t0, sanitize_patch([{"op": "remove", "target": "h1"}]))
    assert [c["id"] for c in t0["children"]] == ["h1", "t1"]


def test_sanitize_patch_bad_ops_dropped():
    ops = sanitize_patch([
        {"op": "explode", "target": "h1"},
        {"op": "remove", "target": "not an id!"},
        {"op": "remove", "target": "h1"}])
    assert ops == [{"op": "remove", "target": "h1"}]


def test_valid_interaction():
    assert valid_interaction({"session_id": "s1", "node_id": "btn_ok",
                              "event": "tap", "value": None})
    assert not valid_interaction({"session_id": "s1", "node_id": "btn_ok",
                                 "event": "explode"})
