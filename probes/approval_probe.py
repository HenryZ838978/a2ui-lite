"""审批 L0-L3 全链路门 + 交互重排（move op）门（M5）。

clean_sweep 模板剧本（本地确定性，不碰模型）：
  L0 只读（刷新）→ 自动放行，不出卡；
  L2 单项删除 → 出卡，confirm 才 move 进「已清」区；cancel 则不动；
  L1 会话记住 → toggle 后单项删除免卡直通；
  L3 全部清灶 → 双确认（第一次 confirm 只换卡，第二次才执行）。
重排门：确认后的「删除」全部走 move op（id 稳定、跨父节点迁移），
树里 id 一个不少、无整树重排。

跑法：.venv/bin/python probes/approval_probe.py
输出：reports/approval_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from proto.a2ui import apply_patch, sanitize_patch  # noqa: E402

URL = "ws://localhost:8900/a2ui"
SID = f"s_appr_1_{time.strftime('%H%M%S')}   # 运行期唯一：固定 sid 会撞 session_exists 防护"


def find_node(tree: dict, nid: str):
    """返回 (node, parent) 或 (None, None)。"""
    for c in tree.get("children", []):
        if c["id"] == nid:
            return c, tree
        n, p = find_node(c, nid)
        if n:
            return n, p
    return None, None


def all_ids(tree: dict) -> set[str]:
    ids = {tree["id"]}
    for c in tree.get("children", []):
        ids |= all_ids(c)
    return ids


async def main() -> int:
    report: dict = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    moves_total = 0

    async with websockets.connect(URL) as ws:
        async def interact(node: str, event: str, value=None) -> list[dict]:
            msg = {"type": "interaction", "session_id": SID,
                   "node_id": node, "event": event}
            if value is not None:
                msg["value"] = value
            await ws.send(json.dumps(msg))
            frames = []
            while True:
                try:
                    frames.append(json.loads(
                        await asyncio.wait_for(ws.recv(), timeout=0.6)))
                except (asyncio.TimeoutError, TimeoutError):
                    return frames

        await ws.send(json.dumps({"type": "session.open", "session_id": SID,
                                  "template": "clean_sweep",
                                  "params": {"path": "proto"}}))
        frames = []
        while True:
            try:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=1.5)))
            except (asyncio.TimeoutError, TimeoutError):
                break
        tree = frames[0]["root"]
        for f in frames[1:]:
            if f["type"] == "frame.patch":
                tree = apply_patch(tree, sanitize_patch(f["ops"]))
        report["initial_rows"] = len(
            find_node(tree, "sec_keep")[0]["children"])
        n_items = report["initial_rows"]
        assert n_items >= 3, f"需要 ≥3 行，实际 {n_items}"

        # ---- L0：只读刷新，不出卡
        fs = await interact("btn_refresh", "tap")
        patches = [f for f in fs if f["type"] == "frame.patch"]
        has_ap = any(any(op.get("node", {}).get("type") == "approval"
                         for op in f["ops"]) for f in patches)
        report["l0_no_card"] = not has_ap and len(patches) >= 1
        for f in patches:
            tree = apply_patch(tree, sanitize_patch(f["ops"]))

        # ---- L2：出卡 → confirm → move 进已清
        fs = await interact("btn_00", "tap")
        card = any(any(op.get("node", {}).get("type") == "approval"
                       and op["node"]["props"]["level"] == "L2"
                       for op in f["ops"]) for f in fs
                   if f["type"] == "frame.patch")
        report["l2_card_shown"] = card
        for f in fs:
            if f["type"] == "frame.patch":
                tree = apply_patch(tree, sanitize_patch(f["ops"]))

        fs = await interact("ap", "confirm")
        moved = any(any(op["op"] == "move" and op["target"] == "row_00"
                        for op in f["ops"]) for f in fs
                    if f["type"] == "frame.patch")
        moves_total += sum(sum(1 for op in f["ops"] if op["op"] == "move")
                           for f in fs if f["type"] == "frame.patch")
        for f in fs:
            if f["type"] == "frame.patch":
                tree = apply_patch(tree, sanitize_patch(f["ops"]))
        _, parent = find_node(tree, "row_00")
        report["l2_confirm_moves"] = moved and parent is not None \
            and parent["id"] == "sec_trash"

        # ---- L2 cancel：不动
        await interact("btn_01", "tap")
        await asyncio.sleep(0.3)
        fs = await interact("ap", "cancel")
        for f in fs:
            if f["type"] == "frame.patch":
                tree = apply_patch(tree, sanitize_patch(f["ops"]))
        _, parent = find_node(tree, "row_01")
        report["l2_cancel_keeps"] = parent is not None \
            and parent["id"] == "sec_keep"

        # ---- L1：记住选择 → 免卡直通
        await interact("tg_remember", "toggle", value=True)
        await asyncio.sleep(0.3)
        fs = await interact("btn_02", "tap")
        has_ap = any(any(op.get("node", {}).get("type") == "approval"
                         for op in f["ops"]) for f in fs
                     if f["type"] == "frame.patch")
        moved = any(any(op["op"] == "move" and op["target"] == "row_02"
                        for op in f["ops"]) for f in fs
                    if f["type"] == "frame.patch")
        moves_total += sum(sum(1 for op in f["ops"] if op["op"] == "move")
                           for f in fs if f["type"] == "frame.patch")
        for f in fs:
            if f["type"] == "frame.patch":
                tree = apply_patch(tree, sanitize_patch(f["ops"]))
        _, parent = find_node(tree, "row_02")
        report["l1_remember_direct"] = (not has_ap) and moved \
            and parent is not None and parent["id"] == "sec_trash"

        # ---- L3：双确认才全清
        fs = await interact("btn_all", "tap")
        l3card = any(any(op.get("node", {}).get("type") == "approval"
                         and op["node"]["props"]["level"] == "L3"
                         for op in f["ops"]) for f in fs
                     if f["type"] == "frame.patch")
        report["l3_card_shown"] = l3card
        for f in fs:
            if f["type"] == "frame.patch":
                tree = apply_patch(tree, sanitize_patch(f["ops"]))

        fs = await interact("ap", "confirm")   # 第一次确认：只换卡，不执行
        executed = any(any(op["op"] == "move" for op in f["ops"])
                       for f in fs if f["type"] == "frame.patch")
        stage2 = any(any(op.get("node", {}).get("type") == "approval"
                         and "第二步" in op["node"]["props"].get("detail", "")
                         for op in f["ops"]) for f in fs
                     if f["type"] == "frame.patch")
        report["l3_first_confirm_no_exec"] = (not executed) and stage2
        for f in fs:
            if f["type"] == "frame.patch":
                tree = apply_patch(tree, sanitize_patch(f["ops"]))

        fs = await interact("ap", "confirm")   # 第二次确认：执行全清
        keep_before = len(find_node(tree, "sec_keep")[0]["children"])
        n_moved = sum(sum(1 for op in f["ops"] if op["op"] == "move")
                      for f in fs if f["type"] == "frame.patch")
        moves_total += n_moved
        for f in fs:
            if f["type"] == "frame.patch":
                tree = apply_patch(tree, sanitize_patch(f["ops"]))
        keep_kids = find_node(tree, "sec_keep")[0]["children"]
        report["l3_second_confirm_executes"] = n_moved == keep_before \
            and keep_before > 0 and len(keep_kids) == 0

    # ---- 重排门：全程 id 稳定（无增删伪造），move 是唯一迁移手段
    report["move_ops_total"] = moves_total
    report["rearrange_move_only"] = moves_total >= n_items
    ids_now = all_ids(tree)
    report["ids_all_preserved"] = all(
        f"row_{i:02d}" in ids_now for i in range(n_items))

    keys = ("l0_no_card", "l2_card_shown", "l2_confirm_moves",
            "l2_cancel_keeps", "l1_remember_direct", "l3_card_shown",
            "l3_first_confirm_no_exec", "l3_second_confirm_executes",
            "rearrange_move_only", "ids_all_preserved")
    ok = all(report[k] for k in keys)
    report["GATE_APPROVAL_PASS"] = ok

    Path("reports").mkdir(exist_ok=True)
    out = Path(f"reports/approval_{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n[approval_probe] {'PASS' if ok else 'FAIL'} -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
