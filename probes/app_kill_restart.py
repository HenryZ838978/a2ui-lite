"""App 进程重启恢复门（M36）：App 被 kill -9 后重启，跨进程恢复会话。

M35 测了 server 进程消失再回来；这里对偶压 App 本身：App 整个进程被
SIGKILL（不是断连——内存 session、outbox、连接全没了），defaults 里
persist 的 session id 是唯一幸存的记忆。重启后 App 必须：重连、把
persist 的 sid 全部 session.resume、server 回放权威树（initial）。

做法：MITM WS 代理（:8931）插在 App 和隔离 server（:8929）之间做
观察者（不改写不注入），记录每个连接双向每条消息的 type/sid：

  1. App SOAK + A2UI_SOAK_NOCLOSE（开锅不关，persist 里积累 sid）；
  2. 25s 时 kill -9（3 口活锅在 persist）；
  3. 5s 后重启 App（SOAK 继续）；
  4. 再 35s 后断言：连接 2 上 resume 了 persist 的 sid、server 对
     每个 resume 回了 frame.initial、SOAK 新锅继续开、App RSS 有界。

判据里 sid 传递是硬验证：连接 2 resume 的 sid 集合必须 ⊆ 连接 1
session.open 的 sid 集合（defaults persist 真的跨进程传对了）。

跑法：.venv/bin/python probes/app_kill_restart.py
输出：reports/app_kill_restart_<ts>.json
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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE_MODEL_PORT = 8885
HOST_PORT = 8929          # 隔离真 server
PROXY_PORT = 8931         # MITM 观察代理（App 连这个）
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
LOG = ROOT / "logs/app_kill_restart_server.log"


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        time.sleep(0.25)
        body = json.dumps({
            "choices": [{"message": {"content": "重启后的回答。"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 8},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


async def mitm(stats: dict) -> None:
    """纯观察 MITM：双向透传，记录每条消息的 (conn, dir, type, sid)。"""
    import websockets

    async def app_side(app_ws):
        conn = stats["connections"] + 1
        stats["connections"] = conn
        async with websockets.connect(
                f"ws://localhost:{HOST_PORT}/a2ui") as srv_ws:
            async def pump(a, b, direction: str):
                async for msg in a:
                    try:
                        d = json.loads(msg)
                        t, sid = d.get("type"), d.get("session_id")
                        resumed = d.get("resumed")
                    except (json.JSONDecodeError, AttributeError):
                        t, sid, resumed = "?", None, None
                    stats["events"].append(
                        {"conn": conn, "dir": direction, "type": t,
                         "sid": sid, "resumed": resumed})
                    await b.send(msg)

            done, pending = await asyncio.wait(
                [asyncio.create_task(pump(app_ws, srv_ws, "up")),
                 asyncio.create_task(pump(srv_ws, app_ws, "down"))],
                return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:      # 连接关断是常态（kill -9 更是），消费掉
                try:
                    t.exception()
                except asyncio.CancelledError:
                    pass

    from websockets.asyncio.server import serve
    async with serve(app_side, "127.0.0.1", PROXY_PORT):
        await asyncio.Future()   # 由外层 cancel


def rss_mb(pid: int) -> float:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                         capture_output=True, text=True)
    return int(out.stdout.strip() or 0) / 1024.0


def main() -> int:
    # persist 域先清干净（本探针的 sid 不许混进别的运行残留）
    subprocess.run(["defaults", "delete", "voxlab.kitchenpass",
                    "a2ui.session_ids"], capture_output=True)

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open(LOG, "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    stats = {"connections": 0, "events": []}
    app = None
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[kr] FAIL: 隔离 server 没起来")
            return 1

        threading.Thread(target=lambda: asyncio.run(mitm(stats)),
                         daemon=True).start()
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{PROXY_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[kr] FAIL: 代理没起来")
            return 1

        env = dict(os.environ, A2UI_SOAK="1", A2UI_SOAK_SECS="120",
                   A2UI_SOAK_NOCLOSE="1",
                   A2UI_HOST_URL=f"ws://localhost:{PROXY_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(25)          # SOAK NOCLOSE：t=1/9/17 三口活锅进 persist

        # kill -9：App 整个进程消失（内存 session/outbox/连接全没）
        app.kill()
        app.wait()
        rss0 = None
        time.sleep(5)            # server 侧 detach（TTL 600s 内）

        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(35)           # 重启 App：重连 + resume persist 的 sid + SOAK 继续

        alive = app.poll() is None
        rss1 = rss_mb(app.pid)

        # ---- 从 MITM 记录提取判据 ----
        ev = stats["events"]
        conn1_opens = {e["sid"] for e in ev
                       if e["conn"] == 1 and e["dir"] == "up"
                       and e["type"] == "session.open" and e["sid"]}
        conn2_resumes = {e["sid"] for e in ev
                         if e["conn"] == 2 and e["dir"] == "up"
                         and e["type"] == "session.resume" and e["sid"]}
        conn2_initials = {e["sid"] for e in ev
                          if e["conn"] == 2 and e["dir"] == "down"
                          and e["type"] == "frame.initial" and e["sid"]}
        conn2_resumed_ready = [e for e in ev
                               if e["conn"] == 2 and e["dir"] == "down"
                               and e["type"] == "session.ready"
                               and e["resumed"] is True]
        conn2_new_opens = {e["sid"] for e in ev
                           if e["conn"] == 2 and e["dir"] == "up"
                           and e["type"] == "session.open"}

        checks = {
            "app_survived": alive,
            "reconnected": stats["connections"] >= 2,
            "resumes_match_persist": len(conn2_resumes) >= 3
                                     and conn2_resumes <= conn1_opens,
            "initials_replayed": conn2_resumes <= conn2_initials,
            "resumed_ready_seen": len(conn2_resumed_ready) >= 3,
            "soak_continues": len(conn2_new_opens - conn2_resumes) >= 1,
            "app_rss_bounded": rss1 < 150.0,
            "server_alive": srv.poll() is None,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"app_kill_restart_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "conn1_opens": sorted(conn1_opens),
            "conn2_resumes": sorted(conn2_resumes),
            "conn2_initials": sorted(conn2_initials),
            "conn2_new_opens": sorted(conn2_new_opens),
            "resumed_ready": len(conn2_resumed_ready),
            "app_rss_mb": rss1,
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[kr] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[kr] App kill -9 后重启: conn1 开锅 {len(conn1_opens)}, "
              f"conn2 resume {len(conn2_resumes)} (初始回放 "
              f"{len(conn2_initials)}, resumed ready {len(conn2_resumed_ready)}), "
              f"新开锅 {len(conn2_new_opens)}, App RSS {rss1:.0f}MB")
        print(f"[kr] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        if app is not None and app.poll() is None:
            app.terminate()
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        # 探针的锅是隔离 server 的（已死），残留 sid 对后续运行只是噪音
        subprocess.run(["defaults", "delete", "voxlab.kitchenpass",
                        "a2ui.session_ids"], capture_output=True)
        log.close()


if __name__ == "__main__":
    sys.exit(main())
