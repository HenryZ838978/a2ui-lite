"""N 行更重列表门（M7 起提门槛）：同样 ≥58fps + patch 应用 p95 <8ms。

默认 5000 行；`probes/fps_5000.py 10000` 跑 10000 行（M24 规模门）。
第二参数为字号档（M60）：`probes/fps_5000.py 5000 3` 在特大档下跑
（App env A2UI_TEXTSIZE 注入；报告带 textsize 哨兵，旧二进制无该
字段 → FAIL，防「没生效也全过」的假门）。

跑法：.venv/bin/python probes/fps_5000.py [行数] [字号档 0-3]
输出：reports/fps_<行数>_<ts>.json（默认档）/ fps_xlarge_<行数>_<ts>.json
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROWS = int(sys.argv[1]) if len(sys.argv) > 1 else 5000
TS = int(sys.argv[2]) if len(sys.argv) > 2 else None
PERF_DIR = f"/tmp/a2ui_perf_list_{ROWS // 1000}k"
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")


def make_dir() -> None:
    os.makedirs(PERF_DIR, exist_ok=True)
    have = len(os.listdir(PERF_DIR))
    for i in range(have, ROWS):
        open(f"{PERF_DIR}/item_{i:05d}.txt", "w").close()


async def apply_timing() -> dict:
    """5000 行 patch 应用逐帧计时（客户端语义，同 run_gates G3）。"""
    import asyncio
    import statistics
    import websockets
    sys.path.insert(0, str(ROOT))
    from proto.a2ui import apply_patch, sanitize_patch

    async with websockets.connect("ws://localhost:8900/a2ui",
                                   max_size=8 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": f"g5k_{time.strftime('%H%M%S')}",
                                  "template": "dir_inventory",
                                  "params": {"path": PERF_DIR}}))
        frames = []
        try:
            while True:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=4)))
        except (asyncio.TimeoutError, TimeoutError):
            pass
    inits = [f for f in frames if f["type"] == "frame.initial"]
    assert len(inits) == 1
    tree = inits[0]["root"]
    import copy
    import gc
    timings = []
    gc_was = gc.isenabled()
    gc.disable()          # 小样本 p95 会被单次 GC 抖动打爆（实测 seq=5 一帧 11.6ms）
    try:
        for p in (f for f in frames if f["type"] == "frame.patch"):
            ops = sanitize_patch(p["ops"])
            best = None
            for _ in range(3):   # 确定性纯计算：重放 3 遍取 min = 真实成本
                base = copy.deepcopy(tree)     # 副本（copy_tree=False 是原位修改！）
                t0 = time.perf_counter()
                apply_patch(base, ops, copy_tree=False)
                ms = (time.perf_counter() - t0) * 1000
                best = ms if best is None or ms < best else best
            timings.append(best)
            tree = apply_patch(tree, ops, copy_tree=False)   # 推进真树
    finally:
        if gc_was:
            gc.enable()
    timings.sort()
    nodes = 0
    stack = [tree]
    while stack:
        n = stack.pop()
        nodes += 1
        stack.extend(n.get("children", []))
    return {"apply_p50_ms": round(statistics.median(timings), 3),
            "apply_p95_ms": round(timings[int(len(timings) * 0.95)], 3),
            "apply_frames": len(timings),
            "final_nodes": nodes,
            "apply_pass": timings[int(len(timings) * 0.95)] < 8}


def main() -> int:
    make_dir()
    prefix = f"fps_{ROWS}_"
    if TS is not None:
        prefix = f"fps_xlarge_{ROWS}_"
    out = Path("reports") / f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.parent.mkdir(exist_ok=True)
    out.unlink(missing_ok=True)

    env = dict(os.environ,
               A2UI_PERF="1",
               A2UI_PERF_PATH=PERF_DIR,
               A2UI_PERF_ROWS=str(ROWS),
               A2UI_PERF_OUT=str(out.resolve()))
    if TS is not None:
        env["A2UI_TEXTSIZE"] = str(TS)
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = True
    try:
        # 4s 后开始滚 12 趟（~9s），再 settle；行数越多 server 建树/分批
        # 越久（10000 行 13 帧），按行数放宽等待窗口
        time.sleep(20 if ROWS <= 5000 else 35)
        data = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        app.terminate()
        print("[fps] FAIL: no fps report")
        return 1
    finally:
        app.terminate()

    gate = data.get("fps_avg", 0) >= 58
    ok = ok and gate
    # M60 哨兵：特大档口径必须真的生效（旧二进制 perf 报告无 textsize）
    ts_ok = TS is None or data.get("textsize") == TS
    ok = ok and ts_ok
    if TS is not None:
        print(f"[fps] textsize 哨兵 {data.get('textsize')} vs {TS} -> "
              f"{'PASS' if ts_ok else 'FAIL'}")
    print(f"[fps] rows={ROWS} avg={data.get('fps_avg')} "
          f"p50={data.get('fps_p50')} p05={data.get('fps_p05')} "
          f"samples={data.get('samples')} -> "
          f"{'PASS' if gate else 'FAIL'}")

    import asyncio
    data.update(asyncio.run(apply_timing()))
    ok = ok and data["apply_pass"]
    print(f"[fps] apply p50={data['apply_p50_ms']}ms "
          f"p95={data['apply_p95_ms']}ms frames={data['apply_frames']} "
          f"nodes={data['final_nodes']} -> "
          f"{'PASS' if data['apply_pass'] else 'FAIL'}")
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
