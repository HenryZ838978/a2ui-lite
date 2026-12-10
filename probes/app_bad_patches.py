"""App 侧坏 patch ops 容错门（M29）：带合法 seq 的坏 ops，apply 层不崩。

M28 测了 parse 层丢弃类坏帧；这里补 apply 层：MITM 代理**改写**（保持
seq 不变，只换 ops）真 frame.patch，轮换 7 类坏 ops：

  1. ops 空数组；
  2. add 的 parent 不存在；
  3. add 的 node id 与树里已有节点重复（索引冲突面）；
  4. remove 不存在的 target；
  5. replace 不存在的 target；
  6. 未知 op 名（"explode"）；
  7. index 大越界 + node type 未知（"hologram"，Renderer default
     EmptyView 兜底）。

Swift 端三层防御（parse 失败丢帧 → apply 每 op guard+continue →
render 未知 type EmptyView）理论完整，这里在真 App 上注入实测。

断言：App 全程存活、autotest 11 张快照齐全、改写数达标、server 活。

跑法：.venv/bin/python probes/app_bad_patches.py
输出：reports/app_bad_patches_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import _fakes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE_MODEL_PORT = 8888
HOST_PORT = 8923          # 隔离真 server
PROXY_PORT = 8924         # MITM 代理（App 连这个）
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_badpatches"
SNAPS = ["01_shell", "02_dir_detail", "03_text_detail", "04_model_qa_detail",
         "05_pantry", "07_resumed_pots", "08_approval_l2",
         "09_after_confirm", "10_token_ledger", "11_badge_tab",
         "12_badge_cards"]


def bad_ops_for(i: int, orig_ops: list) -> list:
    """第 i 类坏 ops（保留原始帧的 sid/seq，只换 ops）。"""
    sid_op = [
        [],
        [{"op": "add", "parent": "no_such_parent", "index": 0,
          "node": {"type": "text", "id": "ghost",
                   "props": {"text": "孤儿"}}}],
        [{"op": "add", "parent": "root", "index": 0,
          "node": {"type": "text", "id": "hd",     # 与树里 heading 撞 id
                   "props": {"text": "撞 id"}}}],
        [{"op": "remove", "target": "no_such_target"}],
        [{"op": "replace", "target": "no_such_target",
          "node": {"type": "text", "id": "x", "props": {"text": "x"}}}],
        [{"op": "explode", "target": "hd"}],
        [{"op": "add", "parent": "root", "index": 99999,
          "node": {"type": "hologram", "id": "holo",
                   "props": {"text": "未知类型"}}}],
    ]
    return sid_op[i % len(sid_op)]


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(0.25)
        _fakes.send_openai(self, "坏 ops 风暴中的回答。", stream)

    def log_message(self, *a):
        pass


async def mitm(stats: dict) -> None:
    """server→App 方向每 2 条 frame.patch 改写 1 条的 ops（保 seq）。"""
    import websockets

    async def app_side(app_ws):
        async with websockets.connect(
                f"ws://localhost:{HOST_PORT}/a2ui") as srv_ws:
            async def pump_srv_to_app():
                n = 0
                async for msg in srv_ws:
                    try:
                        f = json.loads(msg)
                    except (json.JSONDecodeError, ValueError):
                        await app_ws.send(msg)
                        continue
                    if (isinstance(f, dict)
                            and f.get("type") == "frame.patch"):
                        stats["patches"] += 1
                        n += 1
                        if n % 2 == 0:
                            f["ops"] = bad_ops_for(stats["rewritten"],
                                                   f.get("ops", []))
                            stats["rewritten"] += 1
                            msg = json.dumps(f, ensure_ascii=False)
                    stats["srv_to_app"] += 1
                    await app_ws.send(msg)

            async def pump_app_to_srv():
                async for msg in app_ws:
                    stats["app_to_srv"] += 1
                    await srv_ws.send(msg)

            done, pending = await asyncio.wait(
                [asyncio.create_task(pump_srv_to_app()),
                 asyncio.create_task(pump_app_to_srv())],
                return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                try:
                    t.exception()
                except asyncio.CancelledError:
                    pass

    from websockets.asyncio.server import serve
    async with serve(app_side, "127.0.0.1", PROXY_PORT):
        await asyncio.Future()


def main() -> int:
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/app_bad_patches_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))

    stats = {"srv_to_app": 0, "app_to_srv": 0,
             "patches": 0, "rewritten": 0}
    app = None
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[bp] FAIL: 隔离 server 没起来")
            return 1

        threading.Thread(
            target=lambda: asyncio.run(mitm(stats)), daemon=True).start()
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{PROXY_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[bp] FAIL: 代理没起来")
            return 1

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_AUTOTEST="1", A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{PROXY_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(85)

        alive = app.poll() is None
        missing = [s for s in SNAPS
                   if not (Path(SNAP_DIR) / f"{s}.png").exists()
                   or (Path(SNAP_DIR) / f"{s}.png").stat().st_size < 2000]
        checks = {
            "app_alive": alive,
            "all_snapshots_present": not missing,
            "patches_rewritten": stats["rewritten"] >= 7,
            "real_traffic_flowed": stats["patches"] >= 15,
            "server_alive": srv.poll() is None,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"app_bad_patches_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate, "stats": stats,
            "missing": missing,
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[bp] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[bp] 改写 {stats['rewritten']}/{stats['patches']} 条 patch "
              f"ops 为坏 ops, 缺快照 {missing}")
        print(f"[bp] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        if app is not None and app.poll() is None:
            app.terminate()
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
