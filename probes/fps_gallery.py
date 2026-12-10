"""重 grid 滚动帧率门（M67）：component_gallery n=5000 滚动 ≥58fps。

M66 量了重 grid 的 apply p95 和首屏渲染，但没量滚动——App 的
gridView 是非 lazy 嵌套 VStack/HStack（ForEach 全量建视图），
5000 徽章 ×3 列 + 5000 行（10006 节点）全量建视图后滚动是
渲染路径的真实风险面。dir_inventory 的深而窄列表（fps_5000 系）
不能代表它。

锚点适配：gallery 页没有 n_xxxx 行 id，ScrollStress 按
A2UI_PERF_TEMPLATE 分支选 lt_<rows-1> / gb_0（硬套 dir_inventory
锚点会让 scrollTo 落空变静置帧率假门）。template 哨兵进报告
（旧二进制无此字段 → FAIL，M60 textsize 同款）。

协议侧（live :8900）：锚点节点 lt_4999/gb_4999 在树（scrollTo
目标视图存在——非 lazy 全量建视图，scrollTo 语义保证滚动）+
patch 应用 p95 <8ms。

跑法：.venv/bin/python probes/fps_gallery.py [字号档 0-3]
第二参数为字号档（M68）：特大档下跑（App env A2UI_TEXTSIZE 注入；
报告带 textsize 哨兵，旧二进制无该字段 → FAIL，防假门）。
输出：reports/fps_gallery_<ts>.json / fps_gallery_xlarge_<ts>.json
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
N = 5000
TS = int(sys.argv[1]) if len(sys.argv) > 1 else None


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
    import statistics
    import websockets
    sys.path.insert(0, str(ROOT))
    from proto.a2ui import apply_patch, sanitize_patch

    sid = f"g5g_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL, max_size=16 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "component_gallery",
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
        "anchor_bottom": find_node(tree, f"lt_{N - 1}") is not None,
        "anchor_top": find_node(tree, "gb_0") is not None,
        "tree_ge_10000": count_nodes(tree) >= 10000,
        "apply_p95_lt_8ms": p95 < 8,
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks,
                                  "apply_p95_ms": round(p95, 3)}


def main() -> int:
    prefix = "fps_gallery_xlarge_" if TS is not None else "fps_gallery_"
    out = Path("reports") / f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.unlink(missing_ok=True)

    env = dict(os.environ,
               A2UI_PERF="1",
               A2UI_PERF_TEMPLATE="component_gallery",
               A2UI_PERF_ROWS=str(N),
               A2UI_PERF_OUT=str(out.resolve()))
    if TS is not None:
        env["A2UI_TEXTSIZE"] = str(TS)
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        # 1s 开锅 + 2.5s 进详情 + 4s 起滚 + 12 趟 ~6.8s + 余量
        time.sleep(22)
        data = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        app.terminate()
        print("[fg] FAIL: no fps report")
        return 1
    finally:
        app.terminate()

    gate = data.get("fps_avg", 0) >= 58
    # M67 哨兵：模板口径必须真的生效（旧二进制无 template 字段）
    ts_ok = data.get("template") == "component_gallery"
    ok = gate and ts_ok
    # M68 哨兵：特大档口径必须真的生效（M60 textsize 同款）
    xl_ok = TS is None or data.get("textsize") == TS
    ok = ok and xl_ok
    if TS is not None:
        print(f"[fg] textsize 哨兵 {data.get('textsize')} vs {TS} -> "
              f"{'PASS' if xl_ok else 'FAIL'}")
    print(f"[fg] template 哨兵 {data.get('template')} -> "
          f"{'PASS' if ts_ok else 'FAIL'}")
    print(f"[fg] n={N} avg={data.get('fps_avg')} p50={data.get('fps_p50')} "
          f"p05={data.get('fps_p05')} samples={data.get('samples')} -> "
          f"{'PASS' if gate else 'FAIL'}")

    import asyncio
    ok_proto, proto = asyncio.run(protocol_checks())
    ok = ok and ok_proto
    for k, v in proto["checks"].items():
        print(f"[fg] {k:<18} {'PASS' if v else 'FAIL'}")
    data.update({"pass": ok, "n": N,
                 "checks": {**proto["checks"],
                            "fps_avg_ge_58": gate,
                            "template_sentinel": ts_ok,
                            **({"textsize_sentinel": xl_ok}
                               if TS is not None else {})},
                 "apply_p95_ms": proto["apply_p95_ms"]})
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(f"[fg] apply p95={proto['apply_p95_ms']}ms -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
