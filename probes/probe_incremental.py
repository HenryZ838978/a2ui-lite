"""增量门探针（GOAL 验收表「初始帧后整树替换帧占比 = 0」）。

抓流统计：模型参与模板（text_summary）+ 长列表（dir_inventory 1000 行）：
  - frame.initial 恰好 1 帧（每 session）；
  - 其余全是 frame.patch，任何 patch 不含 "root" 字段（整树重发 = 0）；
  - 「整树替换帧」定义：单帧里 remove/replace 掉的**已渲染非骨架**节点
    ≥ 当时树上非骨架节点的 50%（patch 皮整树心）。骨架先行模式里首帧
    大批量 add 进空槽是设计行为，不算。
产出：reports/probe_incremental_<ts>.json
跑法：.venv/bin/python probes/probe_incremental.py
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
RUN = time.strftime('%H%M%S')   # 运行期唯一后缀：固定 sid 会在 TTL 内撞 session_exists 防护
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from proto.a2ui import apply_patch, sanitize_patch  # noqa: E402

URL = "ws://localhost:8900/a2ui"
PERF_DIR = "/tmp/a2ui_perf_list"


def node_count(n: dict) -> int:
    return 1 + sum(node_count(c) for c in n.get("children", []))


def collect_ids(n: dict, out: set) -> set:
    out.add(n["id"])
    for c in n.get("children", []):
        collect_ids(c, out)
    return out


async def run_session(sid: str, template: str, params: dict) -> dict:
    frames = []
    async with websockets.connect(URL) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": template, "params": params}))
        while True:
            try:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=3.0)))
            except (asyncio.TimeoutError, TimeoutError):
                break
    inits = [f for f in frames if f.get("type") == "frame.initial"]
    patches = [f for f in frames if f.get("type") == "frame.patch"]
    root_resend = sum(1 for p in patches if "root" in p)

    # 逐帧 apply，统计「整树替换帧」
    tree = inits[0]["root"]
    skel_ids = set()

    def walk_skel(n: dict):
        if n.get("type") == "skeleton":
            skel_ids.add(n["id"])
        for c in n.get("children", []):
            walk_skel(c)
    walk_skel(tree)
    wholesale_frames = 0
    worst_churn_ratio = 0.0
    for p in patches:
        ids_before = collect_ids(tree, set())
        rendered_before = [i for i in ids_before if i not in skel_ids]
        churn = sum(1 for op in p.get("ops", [])
                    if op.get("op") in ("remove", "replace")
                    and op.get("target") in ids_before
                    and op["target"] not in skel_ids)
        ratio = churn / max(len(rendered_before), 1)
        worst_churn_ratio = max(worst_churn_ratio, round(ratio, 3))
        if churn > 0 and ratio >= 0.5 and len(rendered_before) >= 5:
            wholesale_frames += 1
        tree = apply_patch(tree, sanitize_patch(p.get("ops", [])))
    return {
        "template": template,
        "frames": len(frames),
        "initial_frames": len(inits),
        "patch_frames": len(patches),
        "full_tree_resend": root_resend,
        "final_nodes": node_count(tree),
        "wholesale_frames": wholesale_frames,
        "worst_churn_ratio": worst_churn_ratio,
        "single_initial": len(inits) == 1,
        "patch_only_after_initial": len(frames) - len(inits) - len(patches) <= 2,
        "no_full_tree_resend": root_resend == 0,
        "no_wholesale_patch": wholesale_frames == 0,
    }


async def main() -> int:
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "sessions": []}
    report["sessions"].append(await run_session(f"pi_1_{RUN}", "dir_inventory",
                                               {"path": PERF_DIR}))
    report["sessions"].append(await run_session(f"pi_2_{RUN}", "text_summary", {}))
    ok = all(s["single_initial"] and s["no_full_tree_resend"]
             and s["no_wholesale_patch"]
             for s in report["sessions"])
    report["GATE_INCREMENTAL_PASS"] = ok
    Path("reports").mkdir(exist_ok=True)
    out = Path(f"reports/probe_incremental_"
               f"{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n[probe_incremental] {'PASS' if ok else 'FAIL'} -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
