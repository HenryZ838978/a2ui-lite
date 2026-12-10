"""深链矩阵滚动交互并发帧率门（M88）：matrix_nest 滚动 ≥58fps。

M87 验的是 matrix_nest（宽 × 深组合树：20 cell × 29 层链，1187 节点
树深 31）的静态渲染；滚动路径（非 lazy ForEach × NodeView 递归深链在
滚动时的开销）与滚动中交互回写（re-render 与滚动帧率竞争，M83 应答
哨兵口径）从未量化——模板 × 滚动 × 交互性能矩阵的最后一个模板轴
补档。做法：ScrollStress 12 趟滚动中每趟发 3 个交互
（btn_bump/tg_run/sel_step 轮换，0.15s 间隔，共 36 个；matrix_nest 与
GridMatrix 同款控件名与档位）。

M91 特大字号档下同门（kf() 字体 × 31 层递归链 × 滚动 × 36 交互
并发——M85 深树之后性能矩阵四轴在深链轴的最后一块）。
argv[1] 传字号档（0-3），textsize 哨兵（M60 同款）。

哨兵：fps / template / 锚点（nl_0_0->nb_19，M88 口径）/ interacts
（M80）/ 应答 interact_replies（M83——控件名错被 server 静默拒时
交互「发过但没人理」的假门锁死）。

协议侧（live :8900，M87 已重启加载 matrix_nest 模板）：锚点节点在树
+ 树深 31 + 节点 1187（代码同剧本）+ apply p95 <8ms + 零 error。

跑法：.venv/bin/python probes/fps_nest_matrix.py [字号档 0-3]
输出：reports/fps_nest_matrix_<ts>.json（特大档 fps_nest_matrix_xlarge_<ts>.json）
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
N = 20     # cell 数
D = 29     # 每 cell 链深（总树深 2 + d = 31）
N_INTERACTS = 36
TS = int(sys.argv[1]) if len(sys.argv) > 1 else None   # M91 字号档


def count_nodes(tree: dict) -> int:
    total = 0
    stack = [tree]
    while stack:
        cur = stack.pop()
        total += 1
        stack.extend(cur.get("children", []))
    return total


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

    sid = f"fnm_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL, max_size=16 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "matrix_nest",
                                  "params": {"n": N, "d": D}}))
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
    exp_nodes = N * (2 * D + 1) + 7
    checks = {
        "anchor_bottom": find_node(tree, "nb_19") is not None,
        "anchor_top": find_node(tree, "nl_0_0") is not None,
        "ctl_present": find_node(tree, "btn_bump") is not None,
        "tree_depth_is_31": tree_depth(tree) == 31,
        "tree_nodes_match": count_nodes(tree) == exp_nodes,
        "apply_p95_lt_8ms": p95 < 8,
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks,
                                  "apply_p95_ms": round(p95, 3)}


def main() -> int:
    prefix = ("fps_nest_matrix_xlarge_" if TS is not None
              else "fps_nest_matrix_")
    out = (Path("reports")
           / f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}.json")
    out.unlink(missing_ok=True)

    env = dict(os.environ,
               A2UI_PERF="1",
               A2UI_PERF_TEMPLATE="matrix_nest",
               A2UI_PERF_ROWS=str(N),
               A2UI_NM_DEPTH=str(D),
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
        print("[fnm] FAIL: no fps report")
        return 1
    finally:
        app.terminate()

    gate = data.get("fps_avg", 0) >= 58
    ts_ok = data.get("template") == "matrix_nest"
    anc_ok = data.get("scroll_anchors") == "nl_0_0->nb_19"
    # M80 哨兵：interacts——滚动真的发生中交互发出过
    it_ok = data.get("interacts") == N_INTERACTS
    # M83 应答哨兵：交互期间收到的应答 patch 数（静默拒假门锁死）
    rep_ok = data.get("interact_replies") == N_INTERACTS
    # M91 textsize 哨兵：特大档口径必须真的生效（旧报告无 textsize）
    xl_ok = TS is None or data.get("textsize") == TS
    ok = gate and ts_ok and anc_ok and it_ok and rep_ok and xl_ok
    print(f"[fnm] template 哨兵 {data.get('template')} -> "
          f"{'PASS' if ts_ok else 'FAIL'}")
    if TS is not None:
        print(f"[fnm] textsize 哨兵 {data.get('textsize')} vs {TS} -> "
              f"{'PASS' if xl_ok else 'FAIL'}")
    print(f"[fnm] 锚点哨兵 {data.get('scroll_anchors')} -> "
          f"{'PASS' if anc_ok else 'FAIL'}")
    print(f"[fnm] interacts 哨兵 {data.get('interacts')} vs {N_INTERACTS} -> "
          f"{'PASS' if it_ok else 'FAIL'}")
    print(f"[fnm] 应答哨兵 {data.get('interact_replies')} vs {N_INTERACTS} -> "
          f"{'PASS' if rep_ok else 'FAIL'}")
    print(f"[fnm] n={N} d={D} avg={data.get('fps_avg')} "
          f"p50={data.get('fps_p50')} p05={data.get('fps_p05')} "
          f"samples={data.get('samples')} -> {'PASS' if gate else 'FAIL'}")

    import asyncio
    ok_proto, proto = asyncio.run(protocol_checks())
    ok = ok and ok_proto
    for k, v in proto["checks"].items():
        print(f"[fnm] {k:<18} {'PASS' if v else 'FAIL'}")
    data.update({"pass": ok, "n": N, "d": D, "textsize": TS,
                 "checks": {**proto["checks"],
                            "fps_avg_ge_58": gate,
                            "template_sentinel": ts_ok,
                            "anchor_sentinel": anc_ok,
                            "interacts_sentinel": it_ok,
                            "replies_sentinel": rep_ok,
                            "xlarge_sentinel": xl_ok},
                 "apply_p95_ms": proto["apply_p95_ms"]})
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(f"[fnm] apply p95={proto['apply_p95_ms']}ms -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
