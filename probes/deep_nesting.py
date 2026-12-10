"""深嵌套树防护门（M69）：sanitize 对病态深树永不抛异常且限深。

红点（2026-12-06 直测）：1 万层嵌套 container 经 sanitize_patch →
RecursionError——intent.py 铁律「parse_ops 任意输入不抛异常」被
打破（intent_fuzz 只测了属性级畸形，没测结构级深嵌套）。树操作
（sanitize_node/collect_ids/apply_patch 内 reg/unreg/find）全是
递归 Python，栈深默认 1000。

判据：
  1. sanitize_10k_deep_no_crash：1 万层嵌套 add op 经 sanitize_patch
     不抛异常（返回 ops 列表），深子树被拒绝（输出 ops 里不含它
     或其 node 深度 ≤MAX_DEPTH）
  2. depth_boundary：深度 MAX_DEPTH 保留 / MAX_DEPTH+1 拒绝
  3. sanitized_depth_bounded：sanitize 输出的任何 node 深度 ≤MAX_DEPTH
  4. apply_after_sanitize_safe：sanitize 后的 ops apply 到真树不抛
  5. intent_parse_ops_deep：parse_ops（模型文本含深树 JSON）不抛
     + 输出节点深度 ≤MAX_DEPTH（intent 铁律 e2e）

跑法：.venv/bin/python probes/deep_nesting.py
输出：reports/deep_nesting_<ts>.json
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from proto.a2ui import MAX_DEPTH, apply_patch, sanitize_patch  # noqa: E402
from server.intent import parse_ops  # noqa: E402


def make_deep(n: int, type_: str = "container") -> dict:
    """n 层嵌套单链树（最病态形状：深度最大化）。"""
    cur = {"type": "text", "id": "leaf", "props": {"text": "底"}}
    for i in range(n - 1, -1, -1):
        cur = {"type": type_, "id": f"d_{i}", "props": {}, "children": [cur]}
    return cur


def depth_of(node: dict) -> int:
    """迭代算深度（探针自己不能再递归）。"""
    best = 0
    stack = [(node, 0)]
    while stack:
        cur, d = stack.pop()
        best = max(best, d)
        for c in cur.get("children", []):
            stack.append((c, d + 1))
    return best


def max_op_depth(ops: list[dict]) -> int:
    best = 0
    for op in ops:
        if "node" in op:
            best = max(best, depth_of(op["node"]))
    return best


def tree_template() -> dict:
    return {"type": "container", "id": "root", "props": {},
            "children": [{"type": "text", "id": "t0",
                          "props": {"text": "占位"}}]}


def main() -> int:
    checks: dict[str, bool] = {}
    detail: dict = {"max_depth_allowed": MAX_DEPTH}

    # 1. 一万层深树：不抛异常 + 深子树被拒
    try:
        ops = sanitize_patch([{"op": "add", "parent": "root", "index": 0,
                               "node": make_deep(10000)}])
        no_crash = True
        rejected = all(op.get("node", {}).get("id") != "d_0"
                       for op in ops) or max_op_depth(ops) <= MAX_DEPTH
    except RecursionError:
        no_crash, rejected = False, False
        ops = []
    checks["sanitize_10k_deep_no_crash"] = no_crash
    checks["deep_subtree_rejected"] = rejected
    detail["op_count_10k"] = len(ops)

    # 2. 边界：MAX_DEPTH 深度保留 / +1 拒绝
    #    深度定义：被 add 的 node 自身深度 0，嵌套 child +1
    ops32 = sanitize_patch([{"op": "add", "parent": "root", "index": 0,
                             "node": make_deep(MAX_DEPTH + 1)}])
    kept = bool(ops32) and ops32[0].get("node", {}).get("id") == "d_0"
    checks["depth_max_kept"] = kept
    ops33 = sanitize_patch([{"op": "add", "parent": "root", "index": 0,
                             "node": make_deep(MAX_DEPTH + 2)}])
    checks["depth_over_rejected"] = max_op_depth(ops33) <= MAX_DEPTH

    # 3. sanitize 输出深度恒有界（两档边界合并验证）
    checks["sanitized_depth_bounded"] = max_op_depth(ops32 + ops33) <= MAX_DEPTH

    # 4. sanitize 后 apply 不抛
    try:
        tree = tree_template()
        for op in ops32:
            apply_patch(tree, [op])
        apply_safe = True
    except Exception:  # noqa: BLE001  这里任何异常都是红
        apply_safe = False
    checks["apply_after_sanitize_safe"] = apply_safe

    # 5. intent 铁律 e2e：模型文本含深树 JSON → parse_ops 不抛 + 有界
    #    （json.dumps/loads 对超深嵌套同样递归炸——红点二连：parse
    #    路径的 RecursionError 也没人接，铁律破功。payload 用字符串
    #    拼接构造，探针自己不能先炸）
    n = 10000
    leaf = '{"type":"text","id":"leaf","props":{"text":"底"}}'
    payload = ('[{"op":"add","parent":"root","index":0,"node":'
               + "".join('{"type":"container","id":"d_%d","props":{},'
                          '"children":[' % i for i in range(n))
               + leaf + "]}" * n + "}]")
    try:
        out_ops = parse_ops(f"思考… ```json\n{payload}\n```")
        intent_ok = max_op_depth(out_ops) <= MAX_DEPTH
    except RecursionError:
        intent_ok = False
        out_ops = []
    checks["intent_parse_ops_deep"] = intent_ok
    detail["intent_ops"] = len(out_ops)

    ok = all(checks.values())
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "pass": ok, "checks": checks, "detail": detail}
    out = Path("reports") / f"deep_nesting_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[deep] {k:<28} {'PASS' if v else 'FAIL'}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
