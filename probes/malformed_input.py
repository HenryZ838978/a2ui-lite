"""恶意/畸形消息输入门（M26）：坏消息只丢自己，不许断连接。

App 是自己人发的都是好消息；这里测 server 对垃圾输入的容错边界
（红测抓到真 bug：合法 JSON 但非 dict（如 [1,2,3]）让 .get 崩掉
handle()——一条坏消息断整条连接，连接上所有活跃 session 陪葬；
已修：非 dict 走 warning + drop）。

矩阵（每条发送后验证连接仍活）：
  1. 非 JSON 垃圾文本；
  2. 合法 JSON 但非 dict：数组 / 数字 / 字符串 / null；
  3. dict 缺 type / 未知 type；
  4. open 未知 template → error unknown_template；
  5. resume 不存在的 sid → error unknown_session；
  6. pause 缺 session_id → error bad_session_msg；
  7. interaction 坏 payload → error bad_interaction；
  8. 超长 session_id（50KB）open：能开能关；
  9. 风暴后正常 model_qa 跑完 3 题（连接未被污染）；
 10. 2MB 超大 payload：WS 库层 1009 断连（可接受——但 server 进程
     必须活着，新连接正常）。

跑法：.venv/bin/python probes/malformed_input.py
输出：reports/malformed_input_<ts>.json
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
FAKE_MODEL_PORT = 8891
HOST_PORT = 8919


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(0.2)
        _fakes.send_openai(self, "垃圾风暴后的回答。", stream)

    def log_message(self, *a):
        pass


def walk(n):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


def main() -> int:
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/malformed_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[mal] FAIL: 隔离 server 没起来")
            return 1
        time.sleep(1)

        async def alive(ws, secs: float = 0.4) -> bool:
            """发送窗口内连接没有断开（recv 超时算活，ConnectionClosed 算死）。"""
            try:
                await asyncio.wait_for(ws.recv(), timeout=secs)
                return True
            except (asyncio.TimeoutError, TimeoutError):
                return True
            except Exception:
                return False

        async def run() -> dict:
            import websockets
            url = f"ws://localhost:{HOST_PORT}/a2ui"
            run_tag = time.strftime("%H%M%S")
            events = []

            async with websockets.connect(url) as ws:
                # 1-3. 静默垃圾：drop 后连接必须活着
                for bad in ["not json{{{", "[1,2,3]", "42", '"str"', "null",
                            '{"no_type": 1}', '{"type": "hax"}']:
                    await ws.send(bad)
                    events.append(("silent", bad[:12], await alive(ws)))
                # 4-7. 有 error 响应的坏消息
                async def expect_error(payload: dict, code: str):
                    await ws.send(json.dumps(payload))
                    try:
                        f = json.loads(await asyncio.wait_for(ws.recv(), 3))
                        events.append(("error", code,
                                       f.get("type") == "error"
                                       and f.get("code") == code))
                    except Exception:
                        events.append(("error", code, False))

                await expect_error(
                    {"type": "session.open", "session_id": "nope",
                     "template": "no_such_tpl"}, "unknown_template")
                await expect_error(
                    {"type": "session.resume", "session_id": "ghost_sid"},
                    "unknown_session")
                await expect_error(
                    {"type": "session.pause", "session_id": ""},
                    "bad_session_msg")
                await expect_error(
                    {"type": "interaction", "session_id": "x"}, "bad_interaction")

                # 8. 超长 sid：能开能关
                long_sid = "L" * 50_000
                await ws.send(json.dumps({
                    "type": "session.open", "session_id": long_sid,
                    "template": "dir_inventory",
                    "params": {"path": "/tmp"}}))
                opened = False
                for _ in range(3):
                    f = json.loads(await asyncio.wait_for(ws.recv(), 3))
                    if f.get("type") == "session.ready":
                        opened = True
                        break
                await ws.send(json.dumps({"type": "session.close",
                                          "session_id": long_sid}))
                await alive(ws)
                events.append(("long_sid", "open+close", opened))

                # 9. 风暴后正常 session：model_qa 3 题全 OK
                sid = f"mi_{run_tag}"
                await ws.send(json.dumps({
                    "type": "session.open", "session_id": sid,
                    "template": "model_qa", "params": {"n": 3}}))
                frames = []
                deadline = asyncio.get_running_loop().time() + 12
                while True:
                    left = deadline - asyncio.get_running_loop().time()
                    if left <= 0:
                        break
                    try:
                        frames.append(json.loads(
                            await asyncio.wait_for(ws.recv(), timeout=left)))
                    except (asyncio.TimeoutError, TimeoutError):
                        break
                # M50 后 badge 走「add 生成中 + replace 终态」——apply_patch
                # 维护真树再数（deepcopy：f["root"] 是帧里的持久对象）
                import copy as _copy
                sys.path.insert(0, str(ROOT))
                from proto.a2ui import apply_patch as _apply, sanitize_patch
                tree = None
                for f in frames:
                    if f["type"] == "frame.initial":
                        tree = _copy.deepcopy(f["root"])
                    elif f["type"] == "frame.patch":
                        _apply(tree, sanitize_patch(f["ops"]),
                               copy_tree=False)
                ok_badges = [n["props"].get("text") for n in walk(tree)
                             if n["type"] == "badge"] if tree else []
                events.append(("after_storm", "model_qa",
                               ok_badges.count("OK") == 3))

            # 10. 2MB 超大 payload：WS 库层 1009 断连（预期），
            #     server 进程必须活着且新连接正常
            big_died = False
            async with websockets.connect(url) as ws:
                await ws.send("x" * (2 << 20))
                try:
                    await asyncio.wait_for(ws.recv(), timeout=3)
                except Exception:
                    big_died = True
            fresh_ok = False
            async with websockets.connect(url) as ws2:
                await ws2.send(json.dumps({
                    "type": "session.open", "session_id": f"mi2_{run_tag}",
                    "template": "dir_inventory",
                    "params": {"path": "/tmp"}}))
                f = json.loads(await asyncio.wait_for(ws2.recv(), 3))
                fresh_ok = f.get("type") == "frame.initial"
            return {"events": events, "big_died": big_died,
                    "fresh_ok": fresh_ok, "server_alive": srv.poll() is None}

        r = asyncio.run(run())

        def kind_ok(kind: str) -> bool:
            return all(v for k, _, v in r["events"] if k == kind)

        checks = {
            "silent_garbage_tolerated": kind_ok("silent"),
            "error_responses_correct": kind_ok("error"),
            "oversized_sid_open_close": kind_ok("long_sid"),
            "session_intact_after_storm": kind_ok("after_storm"),
            "big_payload_connection_dies": r["big_died"],
            "server_survives_new_conn_ok": r["server_alive"] and r["fresh_ok"],
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"malformed_input_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "events": [(k, n, bool(v)) for k, n, v in r["events"]],
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[mal] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[mal] {len(r['events'])} 项输入矩阵 -> "
              f"{'PASS' if gate else 'FAIL'}")
        print(f"[mal] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
