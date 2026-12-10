"""深链矩阵滚动锚点可见性门（M95）：滚到底锚后链底徽章真在屏。

M74 起 scroll_anchors 哨兵验的是「锚点 id 存在且 scrollTo 被调用」
——scrollTo 落空时 fps 照样 60 的静置假门已被锁。但「滚到底锚后
链底徽章真在屏上」（内容维度可见性）从未有快照证据：scrollTo 若
部分失效（嵌套 ForEach 内 id 定位偏差），帧率/锚点哨兵都不红。

做法：ScrollStress 12 趟滚完后 A2UI_PERF_SNAP=1 时最后一滚到底锚
（nb_{rows-1}）稳定后由 AppDelegate 截 sv_matrix_nest 快照（M96 起按模板命名）
（文件名哨兵——旧二进制无此逻辑必 FAIL 防假门）。

哨兵：fps ≥58 / template / 锚点（nl_0_0->nb_19，M88 口径）+
sv_matrix_nest 存在 + 下半屏 info 蓝徽章色块 ≥30（badge tone
深色口径 M72——链底徽章真滚到屏内）。
协议侧（live :8900）：锚点节点在树 + 树深 31 + 节点 1187（代码
同剧本）+ apply p95 <8ms + 零 error。

跑法：.venv/bin/python probes/scroll_anchor_vis.py
输出：reports/scroll_anchor_vis_<ts>.json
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

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
URL = "ws://localhost:8900/a2ui"
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_scrollvis"
N = 20     # cell 数
D = 29     # 每 cell 链深（总树深 2 + d = 31）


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

    sid = f"sav_{time.strftime('%H%M%S')}"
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
        return False, {"checks": {"session_open": False}}
    tree = inits[0]["root"]
    timings = []
    gc_was = gc.isenabled()
    gc.disable()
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
        "session_open": True,
        "anchor_bottom": find_node(tree, "nb_19") is not None,
        "anchor_top": find_node(tree, "nl_0_0") is not None,
        "tree_depth_is_31": tree_depth(tree) == 31,
        "tree_nodes_match": count_nodes(tree) == exp_nodes,
        "apply_p95_lt_8ms": p95 < 8,
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks,
                                  "apply_p95_ms": round(p95, 3)}


def snap_checks() -> tuple[bool, dict]:
    """滚到底锚后的可见性判据：下半屏 info 蓝徽章色块。"""
    f = Path(SNAP_DIR) / "sv_matrix_nest.png"
    present = f.exists() and f.stat().st_size > 2000
    if not present:
        return False, {"snapshot_present": False}
    img = Image.open(f).convert("RGB")
    p = img.load()
    w, h = img.size
    # 下半屏（链底徽章应滚入视野；tone info 蓝深色口径 M72）
    lower_badge = 0
    upper_badge = 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = p[x, y]
            if b > 55 and b > r + 25 and b > g + 18:
                if y > h // 2:
                    lower_badge += 1
                else:
                    upper_badge += 1
    return lower_badge >= 30, {"snapshot_present": True,
                               "lower_badge_px": lower_badge,
                               "upper_badge_px": upper_badge}


def main() -> int:
    out = (Path("reports")
           / f"scroll_anchor_vis_{time.strftime('%Y%m%d_%H%M%S')}.json")
    out.unlink(missing_ok=True)

    import shutil
    shutil.rmtree(SNAP_DIR, ignore_errors=True)
    os.makedirs(SNAP_DIR)

    env = dict(os.environ,
               A2UI_PERF="1",
               A2UI_PERF_TEMPLATE="matrix_nest",
               A2UI_PERF_ROWS=str(N),
               A2UI_NM_DEPTH=str(D),
               A2UI_PERF_SNAP="1",
               A2UI_SNAPSHOT_DIR=SNAP_DIR,
               A2UI_PERF_OUT=str(out.resolve()))
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        # 1s 开锅 + 2.5s 进详情 + 4s 起滚 + 12 趟 × 1.4s ≈ 21.3s
        # + 尾滚快照 1.3s + 余量
        time.sleep(29)
        data = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        app.terminate()
        print("[sav] FAIL: no fps report")
        return 1
    finally:
        app.terminate()

    gate = data.get("fps_avg", 0) >= 58
    ts_ok = data.get("template") == "matrix_nest"
    anc_ok = data.get("scroll_anchors") == "nl_0_0->nb_19"
    ok_snap, snapd = snap_checks()
    print(f"[sav] template 哨兵 {data.get('template')} -> "
          f"{'PASS' if ts_ok else 'FAIL'}")
    print(f"[sav] 锚点哨兵 {data.get('scroll_anchors')} -> "
          f"{'PASS' if anc_ok else 'FAIL'}")
    print(f"[sav] 快照哨兵 sv_matrix_nest present={snapd.get('snapshot_present')} "
          f"-> {'PASS' if snapd.get('snapshot_present') else 'FAIL'}")
    print(f"[sav] 下半屏徽章色块 {snapd.get('lower_badge_px')} px -> "
          f"{'PASS' if ok_snap else 'FAIL'}")
    print(f"[sav] n={N} d={D} avg={data.get('fps_avg')} "
          f"p05={data.get('fps_p05')} -> {'PASS' if gate else 'FAIL'}")

    import asyncio
    ok_proto, proto = asyncio.run(protocol_checks())
    ok = gate and ts_ok and anc_ok and ok_snap and ok_proto
    for k, v in proto["checks"].items():
        print(f"[sav] {k:<18} {'PASS' if v else 'FAIL'}")
    data.update({"pass": ok, "n": N, "d": D,
                 "checks": {**proto["checks"],
                            "fps_avg_ge_58": gate,
                            "template_sentinel": ts_ok,
                            "anchor_sentinel": anc_ok,
                            "snapshot_present": snapd.get("snapshot_present",
                                                          False),
                            "bottom_badge_visible": ok_snap},
                 "apply_p95_ms": proto["apply_p95_ms"],
                 "lower_badge_px": snapd.get("lower_badge_px", 0),
                 "upper_badge_px": snapd.get("upper_badge_px", 0)})
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(f"[sav] apply p95={proto['apply_p95_ms']}ms -> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
