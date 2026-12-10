"""深树滚动帧率门（M76）：deep_nest 32 层窄链滚动 ≥58fps。

M71 量了深树的静态渲染（白字 546）、M74/M75 量了宽矩阵的滚动
（默认档/特大档）——窄链深树的程序化滚动从未量化：32 层嵌套
column（每层一行）在 ScrollView 里的滚轴行为与宽树、平铺列表
都不同轴。

锚点：ScrollStress 按 A2UI_PERF_TEMPLATE 分支选 leaf（链底）/
row_0（首层行）。scroll_anchors 报告哨兵锁死（旧二进制无
deep_nest 分支 → 回退 n_0031（树里不存在），scrollTo 不动 =
静置帧率假门；锚点快照写 "n_0031->n_0000" ≠ 期望 → FAIL）。

协议侧（live :8900）：树深 33、锚点节点在树、apply p95 <8ms、
零 error。

跑法：.venv/bin/python probes/fps_nest.py
输出：reports/fps_nest_<ts>.json
"""
from __future__ import annotations

import copy
import gc
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
URL = "ws://localhost:8900/a2ui"
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
DEPTH = 32


def tree_depth(tree: dict) -> int:
    best = 0
    stack = [(tree, 0)]
    while stack:
        cur, d = stack.pop()
        best = max(best, d)
        for c in cur.get("children", []):
            stack.append((c, d + 1))
    return best


def find_node(tree: dict, nid: str) -> dict | None:
    if tree["id"] == nid:
        return tree
    for c in tree.get("children", []):
        n = find_node(c, nid)
        if n:
            return n
    return None


async def protocol_checks() -> tuple[bool, dict]:
    import asyncio
    import websockets
    sys.path.insert(0, str(ROOT))
    from proto.a2ui import apply_patch, sanitize_patch

    sid = f"nst_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL, max_size=16 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "deep_nest",
                                  "params": {"depth": DEPTH}}))
        frames = []
        try:
            while True:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=6.0)))
        except (asyncio.TimeoutError, TimeoutError):
            pass
    errors = [f for f in frames if f["type"] == "error"]
    inits = [f for f in frames if f["type"] == "frame.initial"]
    if not inits:
        return False, {"anchor_bottom": False, "anchor_top": False}
    tree = inits[0]["root"]
    timings = []
    gc_was = gc.isenabled()
    gc.disable()   # 小样本 p95 会被单次 GC 打爆（fps_5000 同款教训）
    try:
        for f in (f for f in frames if f["type"] == "frame.patch"):
            ops = sanitize_patch(f["ops"])
            best = None
            for _ in range(3):   # 确定性纯计算：重放 3 遍取 min
                base = copy.deepcopy(tree)
                t0 = time.perf_counter()
                apply_patch(base, ops, copy_tree=False)
                ms = (time.perf_counter() - t0) * 1000
                best = ms if best is None or ms < best else best
            timings.append(best)
            apply_patch(tree, ops, copy_tree=False)
    finally:
        if gc_was:
            gc.enable()
    timings.sort()
    p95 = timings[int(len(timings) * 0.95)] if timings else 999
    checks = {
        "anchor_bottom": find_node(tree, "leaf") is not None,
        "anchor_top": find_node(tree, "row_0") is not None,
        "tree_depth_is_33": tree_depth(tree) == 33,
        "apply_p95_lt_8ms": p95 < 8,
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks,
                                  "apply_p95_ms": round(p95, 3)}


def main() -> int:
    out = Path("reports") / f"fps_nest_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.unlink(missing_ok=True)

    env = dict(os.environ,
               A2UI_PERF="1",
               A2UI_PERF_TEMPLATE="deep_nest",
               A2UI_PERF_ROWS=str(DEPTH),
               A2UI_PERF_OUT=str(out.resolve()))
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        # 1s 开锅 + 2.5s 进详情 + 4s 起滚 + 12 趟 ~6.8s + 余量
        time.sleep(22)
        data = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        app.terminate()
        print("[fn] FAIL: no fps report")
        return 1
    finally:
        app.terminate()

    gate = data.get("fps_avg", 0) >= 58
    # M76 双哨兵：template 照写（M67 起就有）+ 锚点快照（M74 起）
    # ——旧二进制无 deep_nest 锚点分支回退 n_0031（树里不存在），
    # scrollTo 不动 = 静置帧率假门，锚点快照不匹配 → FAIL 锁死
    ts_ok = data.get("template") == "deep_nest"
    anc_ok = data.get("scroll_anchors") == "row_0->leaf"
    ok = gate and ts_ok and anc_ok
    print(f"[fn] template 哨兵 {data.get('template')} -> "
          f"{'PASS' if ts_ok else 'FAIL'}")
    print(f"[fn] 锚点哨兵 {data.get('scroll_anchors')} -> "
          f"{'PASS' if anc_ok else 'FAIL'}")
    print(f"[fn] depth={DEPTH} avg={data.get('fps_avg')} "
          f"p50={data.get('fps_p50')} p05={data.get('fps_p05')} "
          f"samples={data.get('samples')} -> {'PASS' if gate else 'FAIL'}")

    import asyncio
    ok_proto, proto = asyncio.run(protocol_checks())
    ok = ok and ok_proto
    for k, v in proto["checks"].items():
        print(f"[fn] {k:<18} {'PASS' if v else 'FAIL'}")
    data.update({"pass": ok, "depth": DEPTH,
                 "checks": {**proto["checks"],
                            "fps_avg_ge_58": gate,
                            "template_sentinel": ts_ok,
                            "anchor_sentinel": anc_ok},
                 "apply_p95_ms": proto["apply_p95_ms"]})
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(f"[fn] apply p95={proto['apply_p95_ms']}ms -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
