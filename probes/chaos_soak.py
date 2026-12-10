"""混沌 soak 门（M42）：长跑中轮流注入四类故障，系统持续自愈。

M35-M41 把单类故障各自测死；真实无人值守长跑是故障交错的：
断线、App 崩、host 重启、模型挂，都在同一个 5 分钟窗口里连续发生。
本探针把四类故障按固定时间表轮流注入（确定性序列，可复现），
全程 App SOAK 开锅不停，最后留 30s 稳定窗口验证：

  - 隔离 host :8940 + 假模型 :8883（协议/App 韧性为主，模型语义
    M37 已用真模型测过）+ MITM 可拔线代理 :8941；
  - t=30  MITM 拔线 15s（App 断连重连 + outbox 排队）；
  - t=80  kill -9 App → t=90 重启（persist sid resume）；
  - t=140 kill host → t=150 同端口重启（REGISTRY 清零，App 旧 sid
    被拒清理后继续开锅）；
  - t=200 kill 假模型 → t=210 同端口重启（死窗口的锅降级、
    后面恢复）；
  - t=260 MITM 再拔线 15s；
  - t=300 起稳定 30s：验证最新连接上新开锅完整生命周期
    （initial + ready + patch）、三方全活、RSS 有界、registry 防失控。

跑法：.venv/bin/python probes/chaos_soak.py
输出：reports/chaos_soak_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL_PORT = 8883
HOST_PORT = 8940
PROXY_PORT = 8941
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
LOG_HOST = ROOT / "logs/chaos_soak_host.log"


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        time.sleep(0.25)
        body = json.dumps({
            "choices": [{"message": {"content": "混沌长跑中的回答。"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 8},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def spawn_model():
    # 假模型用内嵌 HTTP server 同端口重启：这里单独起线程版进程不划算，
    # 直接用 Python 单行 server 脚本文件方式起独立进程
    script = ROOT / "logs/chaos_fake_model.py"
    script.write_text(
        "import threading, time\n"
        "from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def do_POST(self):\n"
        "        import json\n"
        "        n = int(self.headers.get('Content-Length', 0))\n"
        "        self.rfile.read(n); time.sleep(0.25)\n"
        "        b = json.dumps({'choices': [{'message': "
        "{'content': '混沌长跑中的回答。'}}], 'usage': "
        "{'prompt_tokens': 10, 'completion_tokens': 8}}).encode()\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'application/json')\n"
        "        self.send_header('Content-Length', str(len(b)))\n"
        "        self.end_headers(); self.wfile.write(b)\n"
        "    def log_message(self, *a): pass\n"
        f"s = ThreadingHTTPServer(('127.0.0.1', {MODEL_PORT}), H)\n"
        "s.serve_forever()\n")
    return subprocess.Popen([sys.executable, str(script)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def spawn_host():
    log = open(LOG_HOST, "a")
    return subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))


def spawn_app():
    env = dict(os.environ, A2UI_SOAK="1", A2UI_SOAK_SECS="400",
               A2UI_SOAK_NOCLOSE="1",
               A2UI_HOST_URL=f"ws://localhost:{PROXY_PORT}/a2ui")
    return subprocess.Popen([APP], env=env,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


async def mitm(stats: dict, running: threading.Event) -> None:
    import websockets

    async def app_side(app_ws):
        if not running.is_set():
            await app_ws.close()
            return
        conn = stats["connections"] + 1
        stats["connections"] = conn
        stats["open_ws"].append(app_ws)
        try:
            async with websockets.connect(
                    f"ws://localhost:{HOST_PORT}/a2ui") as srv_ws:
                async def pump(a, b, direction: str):
                    async for msg in a:
                        try:
                            d = json.loads(msg)
                            t, sid = d.get("type"), d.get("session_id")
                        except (json.JSONDecodeError, AttributeError):
                            d, t, sid = {}, "?", None
                        stats["events"].append(
                            {"conn": conn, "dir": direction, "type": t,
                             "sid": sid})
                        await b.send(msg)

                done, pending = await asyncio.wait(
                    [asyncio.create_task(pump(app_ws, srv_ws, "up")),
                     asyncio.create_task(pump(srv_ws, app_ws, "down"))],
                    return_when=asyncio.FIRST_COMPLETED)
                for t in pending:
                    t.cancel()
                for t in done:
                    try:
                        t.exception()
                    except asyncio.CancelledError:
                        pass
        except OSError:
            # host 死窗口（探针注入）：App 撞上来连不到 host——
            # 断开 App 侧（App 走正常断连重连路径），不是异常
            try:
                await app_ws.close()
            except Exception:  # noqa: BLE001
                pass

    from websockets.asyncio.server import serve
    async with serve(app_side, "127.0.0.1", PROXY_PORT):
        while running.is_set():
            await asyncio.sleep(0.2)
        for ws in list(stats["open_ws"]):
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass
        stats["open_ws"].clear()


def start_mitm(stats: dict) -> threading.Event:
    running = threading.Event()
    running.set()
    threading.Thread(target=lambda: asyncio.run(mitm(stats, running)),
                     daemon=True).start()
    return running


def wait_listen(port: int, secs: float = 15, want: bool = True) -> bool:
    deadline = time.monotonic() + secs
    while time.monotonic() < deadline:
        r = subprocess.run(["lsof", f"-tiTCP:{port}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if bool(r.stdout.strip()) == want:
            return True
        time.sleep(0.2)
    return False


def rss_mb(pid: int) -> float:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                         capture_output=True, text=True)
    return int(out.stdout.strip() or 0) / 1024.0


def main() -> int:
    subprocess.run(["defaults", "delete", "voxlab.kitchenpass",
                    "a2ui.session_ids"], capture_output=True)

    model = spawn_model()
    srv = spawn_host()
    stats = {"connections": 0, "events": [], "open_ws": []}
    t0 = time.monotonic()
    events: list[tuple[float, str]] = []   # (时间, 故障描述)

    def mark(name):
        events.append((time.monotonic() - t0, name))

    def chaos():
        """确定性故障时间表（探针主线程逐段执行，协程里跑）。"""
        nonlocal srv, model, running
        app.append(spawn_app())
        time.sleep(30)
        running.clear()                     # t=30 拔线
        mark("proxy 拔线 1")
        time.sleep(15)
        running = start_mitm(stats)         # t=45 回来
        mark("proxy 回来 1")
        time.sleep(35)
        app[0].kill()                       # t=80 App 死
        app[0].wait()
        mark("App kill -9")
        time.sleep(10)
        app[0] = spawn_app()               # t=90 App 回来
        mark("App 重启")
        time.sleep(50)
        srv.terminate()                     # t=140 host 死
        srv.wait()
        mark("host kill")
        time.sleep(10)
        srv = spawn_host()                  # t=150 host 回来
        mark("host 重启")
        time.sleep(50)
        model.kill()                        # t=200 模型死
        model.wait()
        mark("模型 kill")
        time.sleep(10)
        model = spawn_model()               # t=210 模型回来
        mark("模型重启")
        time.sleep(50)
        running.clear()                     # t=260 拔线 2
        mark("proxy 拔线 2")
        time.sleep(15)
        running = start_mitm(stats)         # t=275 回来
        mark("proxy 回来 2")
        time.sleep(25)                      # t=300 进入稳定窗口

    app: list[subprocess.Popen] = []
    running = None
    try:
        if not wait_listen(MODEL_PORT) or not wait_listen(HOST_PORT):
            print("[chaos] FAIL: 起始环境没就绪")
            return 1
        running = start_mitm(stats)
        if not wait_listen(PROXY_PORT):
            print("[chaos] FAIL: 代理没起来")
            return 1

        srv_rss0 = rss_mb(srv.pid)
        chaos_runner = threading.Thread(target=chaos, daemon=True)
        chaos_runner.start()
        chaos_runner.join(timeout=420)
        # 稳定窗口 30s：SOAK 继续开锅
        stable_conn_before = stats["connections"]
        time.sleep(30)

        app_alive = app[0].poll() is None
        app_rss = rss_mb(app[0].pid)
        srv_rss1 = rss_mb(srv.pid)

        # 最新一段连接（稳定窗口结束时的代数）上的完整锅生命周期
        final_conn = stats["connections"]
        ev = [e for e in stats["events"] if e["conn"] == final_conn]
        pots = {}
        for e in ev:
            if e["sid"]:
                pots.setdefault(e["sid"], {"initial": 0, "ready": 0,
                                           "patch": 0})
                if e["dir"] == "up" and e["type"] == "session.open":
                    pots[e["sid"]]["open"] = 1
                if e["dir"] == "down" and e["type"] == "frame.initial":
                    pots[e["sid"]]["initial"] += 1
                if e["dir"] == "down" and e["type"] == "session.ready":
                    pots[e["sid"]]["ready"] += 1
                if e["dir"] == "down" and e["type"] == "frame.patch":
                    pots[e["sid"]]["patch"] += 1
        stable_new = [sid for sid, p in pots.items() if p.get("open")]
        stable_complete = [sid for sid in stable_new
                           if pots[sid]["initial"] >= 1
                           and pots[sid]["ready"] >= 1
                           and pots[sid]["patch"] >= 1]

        text = LOG_HOST.read_text()
        sizes = [int(m) for m in re.findall(r"registry size=(\d+)", text)]
        max_registry = max(sizes) if sizes else 0

        checks = {
            "app_survived": app_alive,
            "server_alive": srv.poll() is None,
            "model_alive": model.poll() is None,
            "final_connection_active": final_conn >= stable_conn_before
                                       and len(ev) >= 10,
            "stable_pots_opened": len(stable_new) >= 2,
            "stable_pots_complete": len(stable_complete) >= 1,
            "app_rss_bounded": app_rss < 150.0,
            "server_rss_bounded": (srv_rss1 - srv_rss0) < 100.0,
            "registry_sane": max_registry < 100,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"chaos_soak_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "faults": [{"t_s": round(t, 1), "what": n} for t, n in events],
            "connections_total": stats["connections"],
            "final_conn_pots": len(pots), "stable_new": len(stable_new),
            "stable_complete": len(stable_complete),
            "max_registry": max_registry,
            "app_rss_mb": round(app_rss, 1),
            "server_rss_mb": {"start": srv_rss0, "end": srv_rss1},
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[chaos] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[chaos] 混沌 5 分钟({len(events)} 次故障): 连接 "
              f"{stats['connections']} 代, 稳定窗口新锅 "
              f"{len(stable_new)} 口(完整 {len(stable_complete)}), "
              f"registry 峰值 {max_registry}, App RSS {app_rss:.0f}MB, "
              f"server {srv_rss0:.0f}->{srv_rss1:.0f}MB")
        print(f"[chaos] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        for a in app:
            if a.poll() is None:
                a.terminate()
        if running is not None:
            running.clear()
        srv.terminate()
        model.kill()
        try:
            srv.wait()
            model.wait()
        except Exception:  # noqa: BLE001
            pass
        subprocess.run(["defaults", "delete", "voxlab.kitchenpass",
                        "a2ui.session_ids"], capture_output=True)


if __name__ == "__main__":
    sys.exit(main())
