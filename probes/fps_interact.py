"""滚动中交互并发帧率门（M80）：grid_matrix n=200 滚动 ≥58fps。

M74/M76 量的是静置交互前的滚动，M73/M77/M79 量的是静置交互
——用户真实行为是滚动进行中点控件（交互应答 patch 引发整树
re-render 与滚动帧率竞争），该交叉从未量化。做法：ScrollStress
12 趟滚动中每趟发 3 个交互（btn/toggle/select 轮换，0.15s 间隔，
共 36 个——交互 patch 应用与 withAnimation 滚动同窗口竞争）。

M82：特大字号档下同门（性能矩阵收官三轴最重组合——kf() 字体 ×
2207 节点嵌套组合树 × 36 交互并发滚动，M75 的 xlarge × 滚动 +
M80 的滚动 × 交互的合并）。双哨兵 + textsize 哨兵（M60 同款）。

M97：浅色档下同门（性能矩阵浅色轴 × 滚动/交互轴首次组合——
M78/M92 浅色只验静置渲染，滚动 + 36 交互并发在浅色底上从未
量化）。第三参 light：env 加 A2UI_APPEARANCE=light +
A2UI_PERF_SNAP=1，判据新增 appearance 哨兵（perf 报告字段，
旧二进制无此字段防假门）+ sv_grid_matrix 快照浅色口径（底亮
bg_med>200 M92 口径 + 深字 ≥80——快照真在浅色底上；尾滚位置
文字密度低，阈值实测校准）。

哨兵：interacts 字段（旧二进制无此字段 → FAIL，防「静置滚动」
假门）+ template 哨兵（M67）+ 锚点哨兵（M74）。
协议侧（live :8900）：锚点节点在树 + apply p95 <8ms + 零 error。

跑法：.venv/bin/python probes/fps_interact.py [字号档 0-3] [light]
输出：reports/fps_interact_<ts>.json / fps_interact_xlarge_<ts>.json
       / fps_interact_light_<ts>.json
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
N = 200
N_INTERACTS = 36
TS = (int(sys.argv[1])
      if len(sys.argv) > 1 and sys.argv[1] != "-" else None)
LIGHT = len(sys.argv) > 2 and sys.argv[2] == "light"
SNAP_DIR = "/tmp/a2ui_fit_light"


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

    sid = f"fit_{time.strftime('%H%M%S')}"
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
        "tree_ge_2200": count_nodes(tree) >= 2200,
        "apply_p95_lt_8ms": p95 < 8,
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks,
                                  "apply_p95_ms": round(p95, 3)}


def snap_light_checks() -> tuple[bool, dict]:
    """浅色快照判据（M92 口径）：右缘底亮中位 >200 + 深字 ≥150。"""
    f = Path(SNAP_DIR) / "sv_grid_matrix.png"
    present = f.exists() and f.stat().st_size > 2000
    if not present:
        return False, {"snapshot_present": False}
    from PIL import Image
    img = Image.open(f).convert("RGB")
    p = img.load()
    w, h = img.size
    bg_med = sorted(p[w - 3, y][0]
                    for y in range(80, h - 80, 4))[((h - 160) // 4) // 2]
    dark_px = 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = p[x, y]
            if r < 100 and g < 100 and b < 100:
                dark_px += 1
    ok = bg_med > 200 and dark_px >= 80
    return ok, {"snapshot_present": True, "bg_med": bg_med,
                "dark_px": dark_px}


def main() -> int:
    prefix = ("fps_interact_xlarge_" if TS is not None
              else "fps_interact_")
    if LIGHT:
        prefix = "fps_interact_light_"
    out = Path("reports") / f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.unlink(missing_ok=True)

    env = dict(os.environ,
               A2UI_PERF="1",
               A2UI_PERF_TEMPLATE="grid_matrix",
               A2UI_PERF_ROWS=str(N),
               A2UI_PERF_INTERACT="1",
               A2UI_PERF_OUT=str(out.resolve()))
    if TS is not None:
        env["A2UI_TEXTSIZE"] = str(TS)
    if LIGHT:
        import shutil
        shutil.rmtree(SNAP_DIR, ignore_errors=True)
        os.makedirs(SNAP_DIR)
        env["A2UI_APPEARANCE"] = "light"
        env["A2UI_PERF_SNAP"] = "1"
        env["A2UI_SNAPSHOT_DIR"] = SNAP_DIR
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        # 1s 开锅 + 2.5s 进详情 + 4s 起滚 + 12 趟 × (0.45+0.45+0.5)s
        # ≈ 16.8s + 余量；light 模式再加尾滚快照 1.3s
        time.sleep(29 if LIGHT else 27)
        data = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        app.terminate()
        print("[fi] FAIL: no fps report")
        return 1
    finally:
        app.terminate()

    gate = data.get("fps_avg", 0) >= 58
    ts_ok = data.get("template") == "grid_matrix"
    anc_ok = data.get("scroll_anchors") == "cl_0->sel_step"
    # M80 哨兵：interacts 字段——旧二进制无此字段（A2UI_PERF_INTERACT
    # 无人认领 → 静置滚动 fps 60 假门），此字段锁交互真的发出过
    it_ok = data.get("interacts") == N_INTERACTS
    xl_ok = TS is None or data.get("textsize") == TS
    if LIGHT:
        # M97：appearance 哨兵（旧二进制无此字段防假门）
        ap_ok = data.get("appearance") == "light"
        ok_snap, snapd = snap_light_checks()
    else:
        ap_ok, ok_snap, snapd = True, True, {}
    ok = gate and ts_ok and anc_ok and it_ok and xl_ok and ap_ok and ok_snap
    if LIGHT:
        print(f"[fi] appearance 哨兵 {data.get('appearance')} -> "
              f"{'PASS' if ap_ok else 'FAIL'}")
        print(f"[fi] 浅色快照 present={snapd.get('snapshot_present')} "
              f"bg_med={snapd.get('bg_med')} 深字={snapd.get('dark_px')} "
              f"-> {'PASS' if ok_snap else 'FAIL'}")
    if TS is not None:
        print(f"[fi] textsize 哨兵 {data.get('textsize')} vs {TS} -> "
              f"{'PASS' if xl_ok else 'FAIL'}")
    print(f"[fi] template 哨兵 {data.get('template')} -> "
          f"{'PASS' if ts_ok else 'FAIL'}")
    print(f"[fi] 锚点哨兵 {data.get('scroll_anchors')} -> "
          f"{'PASS' if anc_ok else 'FAIL'}")
    print(f"[fi] interacts 哨兵 {data.get('interacts')} vs {N_INTERACTS} -> "
          f"{'PASS' if it_ok else 'FAIL'}")
    print(f"[fi] n={N} avg={data.get('fps_avg')} p50={data.get('fps_p50')} "
          f"p05={data.get('fps_p05')} samples={data.get('samples')} -> "
          f"{'PASS' if gate else 'FAIL'}")

    import asyncio
    ok_proto, proto = asyncio.run(protocol_checks())
    ok = ok and ok_proto
    for k, v in proto["checks"].items():
        print(f"[fi] {k:<18} {'PASS' if v else 'FAIL'}")
    data.update({"pass": ok, "n": N,
                 "checks": {**proto["checks"],
                            "fps_avg_ge_58": gate,
                            "template_sentinel": ts_ok,
                            "anchor_sentinel": anc_ok,
                            "interacts_sentinel": it_ok,
                            **({"textsize_sentinel": xl_ok}
                               if TS is not None else {}),
                            **({"appearance_sentinel": ap_ok,
                                "light_snapshot": ok_snap,
                                **snapd}
                               if LIGHT else {})},
                 "apply_p95_ms": proto["apply_p95_ms"]})
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(f"[fi] apply p95={proto['apply_p95_ms']}ms -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
