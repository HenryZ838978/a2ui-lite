"""重排门探针（GOAL 验收表「late 组件注入引发已渲染区域重排帧数 = 0」）。

骨架先行语义验证：模型结果晚到时只能就地替换 skeleton 占位（replace 保 id、
add 进已有 section），不得 remove/re-add 已渲染的实内容节点（那会推挤兄弟）。
对 text_summary（骨架→内容）与 model_qa（循环注入）抓流统计：
  - reflow 帧 = 含有对非 skeleton id 的 remove 或 move（父节点变更）的 patch；
  - 允许：replace(skel_*)、add(sec_*/q_*)、replace(pg/st)。
产出：reports/probe_reflow_<ts>.json
跑法：.venv/bin/python probes/probe_reflow.py
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
RUN = time.strftime('%H%M%S')   # 运行期唯一后缀：固定 sid 会在 TTL 内撞 session_exists 防护
from pathlib import Path

import websockets

URL = "ws://localhost:8900/a2ui"


async def run_session(sid: str, template: str, params: dict) -> dict:
    frames = []
    async with websockets.connect(URL) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": template, "params": params}))
        while True:
            try:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=4.0)))
            except (asyncio.TimeoutError, TimeoutError):
                break
    # 初始树里的 skeleton id（合法的就地替换目标）
    inits = [f for f in frames if f.get("type") == "frame.initial"]
    skel_ids: set[str] = set()

    def walk(n: dict):
        if n.get("type") == "skeleton":
            skel_ids.add(n["id"])
        for c in n.get("children", []):
            walk(c)
    if inits:
        walk(inits[0]["root"])
    # 合法 add 目标 = 初始树已声明的节点（骨架槽位先行）；初始树已渲染的
    # 实内容 id 不许被 remove/move（那才是推挤已渲染区域的重排）
    initial_ids = set()

    def walk_all(n: dict):
        initial_ids.add(n["id"])
        for c in n.get("children", []):
            walk_all(c)
    if inits:
        walk_all(inits[0]["root"])

    reflow_frames = 0
    offenders: list[str] = []
    for p in [f for f in frames if f.get("type") == "frame.patch"]:
        bad = False
        for op in p.get("ops", []):
            if op["op"] == "remove" and op.get("target") not in skel_ids \
                    and op.get("target") not in ("ap",):
                bad = True
                offenders.append(f"remove({op['target']})")
            if op["op"] == "move" and op.get("target") not in ("ap",):
                bad = True
                offenders.append(f"move({op['target']})")
            if op["op"] == "add" and op.get("parent") not in initial_ids:
                bad = True
                offenders.append(f"add(parent={op.get('parent')})")
        if bad:
            reflow_frames += 1
    return {
        "template": template,
        "skeleton_ids": sorted(skel_ids),
        "patch_frames": len([f for f in frames
                             if f.get("type") == "frame.patch"]),
        "reflow_frames": reflow_frames,
        "offenders": offenders[:10],
        "gate": reflow_frames == 0,
    }


async def main() -> int:
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "sessions": []}
    report["sessions"].append(await run_session(f"pr_1_{RUN}", "text_summary", {}))
    report["sessions"].append(await run_session(f"pr_2_{RUN}", "model_qa", {"n": 2}))
    ok = all(s["gate"] for s in report["sessions"])
    report["GATE_REFLOW_PASS"] = ok
    Path("reports").mkdir(exist_ok=True)
    out = Path(f"reports/probe_reflow_"
               f"{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n[probe_reflow] {'PASS' if ok else 'FAIL'} -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
