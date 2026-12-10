"""深树滚动交互并发帧率门（M83）：deep_nest 32 层滚动 ≥58fps。

M80 是宽矩阵（grid_matrix）滚动中交互，M76 是深树静置滚动、
M77/M79 是深树静置交互——深树滚动进行中点控件的交叉从未验
（深树 32 层递归 NodeView 上，交互 patch 引发整树 re-render
与滚动帧率竞争）。做法：ScrollStress 12 趟滚动中每趟发 3 个
交互（btn_tick/tg_fold/sel_gear 轮换，0.15s 间隔，共 36 个）。

M85：特大字号档下同门（性能矩阵四轴收官——kf() 字体 × 32 层
递归深树 × 36 交互并发滚动，模板 × 滚动 × 交互 × 字号组合
全覆盖）。textsize 哨兵（M60 同款）。

哨兵：interacts 字段（M80 同款防静置假门）+ template 哨兵 +
锚点哨兵（M76 口径 row_0->leaf）。
协议侧（live :8900）：锚点节点在树 + 树深 33 + apply p95 <8ms +
零 error。

跑法：.venv/bin/python probes/fps_nest_interact.py [字号档 0-3]
输出：reports/fps_nest_interact_<ts>.json / fps_nest_interact_xlarge_<ts>.json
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
N_INTERACTS = 36
TS = int(sys.argv[1]) if len(sys.argv) > 1 else None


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
    stack = [tree]
    while stack:
        cur = stack.pop()
        if cur.get("id") == nid:
            return cur
        stack.extend(cur.get("children", []))
    return None


async def protocol_checks() -> tuple[bool, dict]:
    import asyncio
    import websockets
    sys.path.insert(0, str(ROOT))
    from proto.a2ui import apply_patch, sanitize_patch

    sid = f"fni_{time.strftime('%H%M%S')}"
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
        "ctl_present": find_node(tree, "btn_tick") is not None,
        "tree_depth_is_33": tree_depth(tree) == 33,
        "apply_p95_lt_8ms": p95 < 8,
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks,
                                  "apply_p95_ms": round(p95, 3)}


def main() -> int:
    prefix = ("fps_nest_interact_xlarge_" if TS is not None
              else "fps_nest_interact_")
    out = Path("reports") / f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.unlink(missing_ok=True)

    env = dict(os.environ,
               A2UI_PERF="1",
               A2UI_PERF_TEMPLATE="deep_nest",
               A2UI_PERF_ROWS=str(DEPTH),
               A2UI_PERF_INTERACT="1",
               A2UI_PERF_OUT=str(out.resolve()))
    if TS is not None:
        env["A2UI_TEXTSIZE"] = str(TS)
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        # 1s 开锅 + 2.5s 进详情 + 4s 起滚 + 12 趟 × (0.45+0.45+0.5)s
        # ≈ 16.8s + 余量
        time.sleep(27)
        data = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        app.terminate()
        print("[fni] FAIL: no fps report")
        return 1
    finally:
        app.terminate()

    gate = data.get("fps_avg", 0) >= 58
    ts_ok = data.get("template") == "deep_nest"
    anc_ok = data.get("scroll_anchors") == "row_0->leaf"
    # M80 哨兵：interacts 字段——旧二进制无此字段（A2UI_PERF_INTERACT
    # 无人认领 → 静置滚动 fps 60 假门），此字段锁交互真的发出过
    it_ok = data.get("interacts") == N_INTERACTS
    # M83 应答哨兵：交互期间收到的应答 patch 数——控件名错被
    # server 静默拒时交互「发过但没人理」，re-render 没发生
    rep_ok = data.get("interact_replies") == N_INTERACTS
    xl_ok = TS is None or data.get("textsize") == TS
    ok = gate and ts_ok and anc_ok and it_ok and rep_ok and xl_ok
    if TS is not None:
        print(f"[fni] textsize 哨兵 {data.get('textsize')} vs {TS} -> "
              f"{'PASS' if xl_ok else 'FAIL'}")
    print(f"[fni] template 哨兵 {data.get('template')} -> "
          f"{'PASS' if ts_ok else 'FAIL'}")
    print(f"[fni] 锚点哨兵 {data.get('scroll_anchors')} -> "
          f"{'PASS' if anc_ok else 'FAIL'}")
    print(f"[fni] interacts 哨兵 {data.get('interacts')} vs {N_INTERACTS} -> "
          f"{'PASS' if it_ok else 'FAIL'}")
    print(f"[fni] 应答哨兵 {data.get('interact_replies')} vs {N_INTERACTS} -> "
          f"{'PASS' if rep_ok else 'FAIL'}")
    print(f"[fni] depth={DEPTH} avg={data.get('fps_avg')} "
          f"p50={data.get('fps_p50')} p05={data.get('fps_p05')} "
          f"samples={data.get('samples')} -> {'PASS' if gate else 'FAIL'}")

    import asyncio
    ok_proto, proto = asyncio.run(protocol_checks())
    ok = ok and ok_proto
    for k, v in proto["checks"].items():
        print(f"[fni] {k:<18} {'PASS' if v else 'FAIL'}")
    data.update({"pass": ok, "depth": DEPTH,
                 "checks": {**proto["checks"],
                            "fps_avg_ge_58": gate,
                            "template_sentinel": ts_ok,
                            "anchor_sentinel": anc_ok,
                            "interacts_sentinel": it_ok,
                            "replies_sentinel": rep_ok,
                            **({"textsize_sentinel": xl_ok}
                               if TS is not None else {})},
                 "apply_p95_ms": proto["apply_p95_ms"]})
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(f"[fni] apply p95={proto['apply_p95_ms']}ms -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
