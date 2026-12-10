"""嵌套矩阵滚动帧率门（M74）：grid_matrix n=200 滚动 ≥58fps。

M67/M68 量的是 dir_inventory 深窄行列表和 gallery 平铺 grid，
M72/M73 量了嵌套矩阵的静态渲染与交互回写——嵌套树的程序化滚动
帧率（非 lazy VStack/HStack + NodeView 递归的组合视图在滚动路径
上的开销）从未量化。n=200 cell → 2207 节点 4 层组合树。

M75：特大字号档下同门（性能矩阵 fps 轴补档——kf() 字体 ×
嵌套组合树，M68 的 xlarge × gallery 是平铺）。双哨兵：锚点
哨兵（M74）+ textsize 哨兵（M60，旧二进制无该字段 → FAIL）。

M84：n 参数化（argv[2]，默认 200）——n=1000（≈12003 节点，
M81 证明可建可交互，但宽重树滚动帧率从未量，组合爆炸在滚动
路径上的风险面）。树节点阈值按 n 缩放（n*11）。

锚点适配（M67 同款教训：锚点落空 = 静置帧率假门）：
grid_matrix 无 n_xxxx 行 id，ScrollStress 按 A2UI_PERF_TEMPLATE
分支选 sel_step（树尾交互行）/ cl_0（首 cell 标签，嵌套
ForEach 内的 id）。template 哨兵进报告（旧二进制无此分支 →
锚点回退 dir_inventory 落空 + template 字段仍会写
dir_inventory → FAIL，防假门）。

协议侧（live :8900）：锚点节点在树（scrollTo 目标存在）+
apply p95 <8ms。

跑法：.venv/bin/python probes/fps_matrix.py [字号档 0-3 | -] [n]
输出：reports/fps_matrix_<ts>.json / fps_matrix_xlarge_<ts>.json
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
N = int(sys.argv[2]) if len(sys.argv) > 2 else 200
TS = (None if sys.argv[1:] and sys.argv[1] == "-"
      else int(sys.argv[1]) if sys.argv[1:] else None)


def count_nodes(tree: dict) -> int:
    return 1 + sum(count_nodes(c) for c in tree.get("children", []))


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

    sid = f"mtx_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL, max_size=16 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "grid_matrix",
                                  "params": {"n": N}}))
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
        "anchor_bottom": find_node(tree, "sel_step") is not None,
        "anchor_top": find_node(tree, "cl_0") is not None,
        "tree_min_nodes": count_nodes(tree) >= N * 11,
        "apply_p95_lt_8ms": p95 < 8,
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks,
                                  "apply_p95_ms": round(p95, 3)}


def main() -> int:
    prefix = ("fps_matrix_xlarge_" if TS is not None
              else "fps_matrix_1000_" if N > 500
              else "fps_matrix_")
    out = Path("reports") / f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.unlink(missing_ok=True)

    env = dict(os.environ,
               A2UI_PERF="1",
               A2UI_PERF_TEMPLATE="grid_matrix",
               A2UI_PERF_ROWS=str(N),
               A2UI_PERF_OUT=str(out.resolve()))
    if TS is not None:
        env["A2UI_TEXTSIZE"] = str(TS)
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        # 1s 开锅 + 2.5s 进详情 + 4s 起滚 + 12 趟 ~6.8s + 余量；
        # M84：n=1000 时建树/分批 patch/渲染更重，余量加大
        time.sleep(30 if N > 500 else 22)
        data = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        app.terminate()
        print("[fm] FAIL: no fps report")
        return 1
    finally:
        app.terminate()

    gate = data.get("fps_avg", 0) >= 58
    # M74 哨兵：模板字段（M67 起）+ 锚点快照（本门新增）——旧二进制
    # 无 grid_matrix 锚点分支：template 照写 grid_matrix 但锚点落空
    # 回退 n_0199，scrollTo 不动 = 静置帧率 60 假门；锚点快照字段
    # 旧二进制不写 → FAIL 锁死
    ts_ok = data.get("template") == "grid_matrix"
    anc_ok = data.get("scroll_anchors") == "cl_0->sel_step"
    ok = gate and ts_ok and anc_ok
    # M75 哨兵：特大档口径必须真的生效（M60 textsize 同款）
    xl_ok = TS is None or data.get("textsize") == TS
    ok = ok and xl_ok
    if TS is not None:
        print(f"[fm] textsize 哨兵 {data.get('textsize')} vs {TS} -> "
              f"{'PASS' if xl_ok else 'FAIL'}")
    print(f"[fm] template 哨兵 {data.get('template')} -> "
          f"{'PASS' if ts_ok else 'FAIL'}")
    print(f"[fm] 锚点哨兵 {data.get('scroll_anchors')} -> "
          f"{'PASS' if anc_ok else 'FAIL'}")
    print(f"[fm] n={N} avg={data.get('fps_avg')} p50={data.get('fps_p50')} "
          f"p05={data.get('fps_p05')} samples={data.get('samples')} -> "
          f"{'PASS' if gate else 'FAIL'}")

    import asyncio
    ok_proto, proto = asyncio.run(protocol_checks())
    ok = ok and ok_proto
    for k, v in proto["checks"].items():
        print(f"[fm] {k:<18} {'PASS' if v else 'FAIL'}")
    data.update({"pass": ok, "n": N,
                 "checks": {**proto["checks"],
                            "fps_avg_ge_58": gate,
                            "template_sentinel": ts_ok,
                            "anchor_sentinel": anc_ok,
                            **({"textsize_sentinel": xl_ok}
                               if TS is not None else {})},
                 "apply_p95_ms": proto["apply_p95_ms"]})
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(f"[fm] apply p95={proto['apply_p95_ms']}ms -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
