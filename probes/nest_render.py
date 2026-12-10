"""深嵌套渲染门（M71）：proto M69 限深（MAX_DEPTH=32）内的
合法深树，App 渲染从未实测——NodeView 递归 32 层 SwiftUI 嵌套是
契约内行为。M70 防的是「该拒的深帧」（>64），本门量的是「该放的
深树」（32）：守卫不误伤 + 渲染路径真跑通。

协议侧：deep_nest depth=32 嵌套链结构（nest_0..nest_31 + row_* +
leaf）+ 树深恰好 32（贴 sanitize 上限不越界）+ seq 连续 + 零 error
+ st_nest 完成态收尾。
App 侧：A2UI_NESTTEST=1 开锅渲染，快照存在（nest_full 文件名即
哨兵——旧二进制无此分支必 FAIL，防假门）+ 屏上文字像素 ≥150
（前几层「层级 i」行 + 完成态 status 真渲染）+ App 存活。

跑法：.venv/bin/python probes/nest_render.py
输出：reports/nest_render_<ts>.json
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import websockets
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from proto.a2ui import apply_patch, sanitize_patch  # noqa: E402
import _fakes  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8969
FAKE_MODEL_PORT = 8896
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_nest_render"
URL = f"ws://localhost:{HOST_PORT}/a2ui"
DEPTH = 32


def tree_depth(tree: dict) -> int:
    """树深（边数口径，迭代防爆栈）——root=0。"""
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

    sid = f"s_nest_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL, max_size=8 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "deep_nest",
                                  "params": {"depth": DEPTH}}))
        frames = []
        while True:
            try:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=3.0)))
            except (asyncio.TimeoutError, TimeoutError):
                break
    errors = [f for f in frames if f["type"] == "error"]
    inits = [f for f in frames if f["type"] == "frame.initial"]
    if not inits:
        return False, {"checks": {"session_open": False},
                       "open_errors": errors}
    tree = inits[0]["root"]
    seqs = []
    for f in frames:
        if f["type"] != "frame.patch":
            continue
        seqs.append(f["seq"])
        apply_patch(tree, sanitize_patch(f["ops"]), copy_tree=False)
    st = find_node(tree, "st_nest")
    checks = {
        "session_open": True,
        "nest_chain_full": find_node(tree, "nest_31") is not None,
        "leaf_present": find_node(tree, "leaf") is not None,
        "rows_present": find_node(tree, "row_0") is not None
        and find_node(tree, "row_31") is not None,
        # 全树边数深 = root + 32 层嵌套 column + leaf = 33
        # （sanitize 只按 add 子树自身算：nest_0=0 起，leaf=32 恰贴限）
        "tree_depth_is_33": tree_depth(tree) == 33,
        "st_done": st is not None and st["props"]["state"] == "done",
        "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
        "zero_error": not errors,
    }
    return all(checks.values()), {"checks": checks, "n_patches": len(seqs),
                                  "tree_depth": tree_depth(tree)}


def app_checks() -> tuple[bool, dict]:
    snaps = Path(SNAP_DIR) / "nest_full.png"
    present = snaps.exists() and snaps.stat().st_size > 2000
    if not present:
        return False, {"snapshot_present": False}
    img = Image.open(snaps).convert("RGB")
    p = img.load()
    white = 0
    for y in range(0, img.size[1], 2):
        for x in range(0, img.size[0], 2):
            r, g, b = p[x, y]
            if r > 180 and g > 180 and b > 180:   # 深底白字
                white += 1
    return white >= 150, {"snapshot_present": True, "white_px": white}


def main() -> int:
    for p in (HOST_PORT, FAKE_MODEL_PORT):
        r = subprocess.run(["lsof", f"-tiTCP:{p}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            subprocess.run(["kill", *r.stdout.split()])
            time.sleep(0.5)

    class FakeModel(BaseHTTPRequestHandler):
        def do_POST(self):   # noqa: N802  http.server 接口
            _fakes.send_openai(self, "深嵌套不调模型。", _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_nest_render.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    app = None
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[nest] FAIL: 隔离 server 没起来")
            return 1

        import asyncio
        ok_proto, proto = asyncio.run(protocol_checks())

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_NESTTEST="1",
                   A2UI_NEST_DEPTH=str(DEPTH),
                   A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(14)     # 32 层嵌套渲染余量
        ok_app, appd = app_checks()
        alive = app.poll() is None
    finally:
        if app is not None:
            app.terminate()
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
        fake.shutdown()
        fake.server_close()
        log.close()

    checks = {**proto["checks"],
              "app_alive": alive,
              "app_snapshot_present": appd.get("snapshot_present", False),
              "app_content_rendered": ok_app}
    ok = ok_proto and ok_app and alive
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "pass": ok, "checks": checks,
              "detail": {"n_patches": proto.get("n_patches", 0),
                          "tree_depth": proto.get("tree_depth"),
                          "white_px": appd.get("white_px", 0)}}
    out = Path("reports") / f"nest_render_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[nest] {k:<24} {'PASS' if v else 'FAIL'}")
    print(f"tree_depth={proto.get('tree_depth')} white_px={appd.get('white_px', 0)}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
