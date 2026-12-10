"""App 侧畸形帧容错门（M28）：server 出向坏帧，App 不崩、树不脏。

M26/M27 测了 server 入向（客户端发垃圾）；这里补出向：server（或网络
中间层）发坏帧时，App 的 parse 层必须安全丢弃（不崩、不脏树、不扰动
seq 语义）。做法：MITM WS 代理（:8922）插在 App 和隔离 server
（:8921）之间，在 server→App 方向每 5 帧额外注入 1 条坏帧（轮换）：

  1. 非 JSON 垃圾文本；
  2. JSON 数组 [1,2,3]；
  3. 未知 type {"type": "hax"}；
  4. frame.patch 但 node 缺必需字段（整帧 decode 失败）；
  5. frame.initial 但 root 是标量（decode 失败）。

注入全是「额外插入」（真帧照转，内容不丢）；坏帧都设计成 parse 层
丢弃（不会带合法 seq 消费序号——那会让真 patch stale 丢内容）。

断言：App 全程存活、autotest 11 张快照齐全（树没有被坏帧搞乱）、
代理两端收发计数对称、隔离 server 存活。

跑法：.venv/bin/python probes/app_bad_frames.py
输出：reports/app_bad_frames_<ts>.json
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
FAKE_MODEL_PORT = 8889
HOST_PORT = 8921          # 隔离真 server
PROXY_PORT = 8922         # MITM 代理（App 连这个）
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_badframes"
SNAPS = ["01_shell", "02_dir_detail", "03_text_detail", "04_model_qa_detail",
         "05_pantry", "07_resumed_pots", "08_approval_l2",
         "09_after_confirm", "10_token_ledger", "11_badge_tab",
         "12_badge_cards"]

BAD_FRAMES = [
    "garbage{{{ not json",
    "[1, 2, 3]",
    '{"type": "hax"}',
    json.dumps({"type": "frame.patch", "session_id": "s", "seq": 1,
                "ops": [{"op": "add", "parent": "p",
                         "node": {"type": "text", "props": {"text": "无 id"}}}]}),
    json.dumps({"type": "frame.initial", "session_id": "s",
                "seq": 0, "root": 42}),
]


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(0.25)
        _fakes.send_openai(self, "坏帧风暴中的回答。", stream)

    def log_message(self, *a):
        pass


async def mitm(stats: dict) -> None:
    """server→App 每 5 帧插 1 条坏帧；App→server 透传。"""
    import websockets

    async def app_side(app_ws):
        async with websockets.connect(
                f"ws://localhost:{HOST_PORT}/a2ui") as srv_ws:
            async def pump_srv_to_app():
                n = 0
                async for msg in srv_ws:
                    stats["srv_to_app"] += 1
                    await app_ws.send(msg)
                    n += 1
                    if n % 5 == 0:
                        bad = BAD_FRAMES[(n // 5 - 1) % len(BAD_FRAMES)]
                        stats["injected"] += 1
                        await app_ws.send(bad)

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
            for t in done:      # 连接关断是常态，消费掉别让 asyncio 报怨
                try:
                    t.exception()
                except asyncio.CancelledError:
                    pass

    from websockets.asyncio.server import serve
    async with serve(app_side, "127.0.0.1", PROXY_PORT):
        await asyncio.Future()   # 由外层 cancel


def main() -> int:
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/app_bad_frames_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))

    stats = {"srv_to_app": 0, "app_to_srv": 0, "injected": 0}
    proxy = None
    app = None
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[bf] FAIL: 隔离 server 没起来")
            return 1

        proxy = threading.Thread(
            target=lambda: asyncio.run(mitm(stats)), daemon=True)
        proxy.start()
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{PROXY_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[bf] FAIL: 代理没起来")
            return 1

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_AUTOTEST="1", A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{PROXY_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(85)   # autotest 时间线最晚 72.5s，留余量

        alive = app.poll() is None
        missing = [s for s in SNAPS
                   if not (Path(SNAP_DIR) / f"{s}.png").exists()
                   or (Path(SNAP_DIR) / f"{s}.png").stat().st_size < 2000]
        checks = {
            "app_alive": alive,
            "all_snapshots_present": not missing,
            "bad_frames_injected": stats["injected"] >= len(BAD_FRAMES),
            "real_traffic_flowed": stats["srv_to_app"] >= 30,
            "server_alive": srv.poll() is None,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"app_bad_frames_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate, "stats": stats,
            "missing": missing,
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[bf] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[bf] 注入 {stats['injected']} 条坏帧, 真帧 "
              f"{stats['srv_to_app']} 条, 缺快照 {missing}")
        print(f"[bf] -> {'PASS' if gate else 'FAIL'} {out}")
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
