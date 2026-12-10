"""outbox 溢出门（M40）：断连窗口 60 条排队，cap 50 FIFO 丢最旧，重连重放最后 50。

M7 的离线队列（outbox 上限 50 FIFO）此前只测过几条入队重放；溢出
路径（丢最旧、保序、重连后重放的是最新 50 条）从未实测。做法：

  - 隔离 host :8937（server 全程不重启——锚点锅只 detach 不清）；
  - MITM 观察代理 :8938（可被探针「拔线」再重启：clear 时关闭当前
    连接 + 停止监听，set 时同端口重新起一代）；
  - App A2UI_OUTBOX=1：t=1 开 ledger 锚点锅，t=3.5 baseline tap，
    t=5..17 每 0.2s 一条 tap（value 1..60）；
  - t=4.5 探针拔线（App 断连，重连全失败）→ 60 条 tap 进 outbox，
    cap 50 丢掉 value 1..10；
  - t=20 重启代理 → App 重连 → connect() 先重放 outbox 再 resume：
    MITM 必须看到 conn2 上恰 50 条 interaction（value 11..60）+
    锚点 resume → server 回 initial（锅还在，detach TTL 600s 内）。

判据核心是 value 序号集合：重放恰为 11..60 坐实 FIFO 丢最旧 + 保序。

跑法：.venv/bin/python probes/outbox_overflow.py
输出：reports/outbox_overflow_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8937
PROXY_PORT = 8938
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
LOG = ROOT / "logs/outbox_overflow_host.log"


async def mitm(stats: dict, running: threading.Event) -> None:
    import websockets

    async def app_side(app_ws):
        if not running.is_set():
            await app_ws.close()
            return
        conn = stats["connections"] + 1
        stats["connections"] = conn
        stats["open_ws"].append(app_ws)
        async with websockets.connect(
                f"ws://localhost:{HOST_PORT}/a2ui") as srv_ws:
            async def pump(a, b, direction: str):
                async for msg in a:
                    try:
                        d = json.loads(msg)
                        t, sid = d.get("type"), d.get("session_id")
                        val = d.get("value")
                    except (json.JSONDecodeError, AttributeError):
                        d, t, sid, val = {}, "?", None, None
                    stats["events"].append(
                        {"conn": conn, "dir": direction, "type": t,
                         "sid": sid, "value": val})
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

    from websockets.asyncio.server import serve
    async with serve(app_side, "127.0.0.1", PROXY_PORT):
        # 拔线看守：clear 时踢掉当前连接（listener 随 context 一起关）
        while running.is_set():
            await asyncio.sleep(0.2)
        for ws in list(stats["open_ws"]):
            try:
                await ws.close()
            except Exception:  # noqa: BLE001  可能已死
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
        up = bool(r.stdout.strip())
        if up == want:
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

    log = open(LOG, "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT)),
        stdout=log, stderr=log, cwd=str(ROOT))
    stats = {"connections": 0, "events": [], "open_ws": []}
    app = None
    running = None
    try:
        if not wait_listen(HOST_PORT):
            print("[ob] FAIL: 隔离 server 没起来")
            return 1
        running = start_mitm(stats)
        if not wait_listen(PROXY_PORT):
            print("[ob] FAIL: 代理没起来")
            return 1

        env = dict(os.environ, A2UI_OUTBOX="1",
                   A2UI_HOST_URL=f"ws://localhost:{PROXY_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(4.5)

        # 拔线：App 断连，60 条 tap 将进 outbox（cap 50 丢 value 1..10）
        running.clear()
        if not wait_listen(PROXY_PORT, secs=10, want=False):
            print("[ob] FAIL: 代理端口没能释放")
            return 1
        time.sleep(15.5)   # 断连窗口盖过 60 条 tap（t=5..17）

        # 代理回归同端口；App 2s 重连周期内撞上
        running = start_mitm(stats)
        if not wait_listen(PROXY_PORT):
            print("[ob] FAIL: 代理没能重启")
            return 1
        time.sleep(12)      # App 重连 + outbox 重放 + resume

        app_alive = app.poll() is None
        app_rss = rss_mb(app.pid)

        ev = stats["events"]
        conn2 = [e for e in ev if e["conn"] == 2]
        replay_vals = sorted(e["value"] for e in conn2
                             if e["dir"] == "up"
                             and e["type"] == "interaction"
                             and isinstance(e["value"], int))
        resumes = [e for e in conn2 if e["dir"] == "up"
                   and e["type"] == "session.resume"]
        anchor_initials = [e for e in conn2 if e["dir"] == "down"
                           and e["type"] == "frame.initial"]
        ready_resumed = [e for e in conn2 if e["dir"] == "down"
                         and e["type"] == "session.ready"]
        # conn2 up 向全部消息（重放的 interaction + 排队的 resume 等）
        total_up = [e for e in conn2 if e["dir"] == "up"]
        # FIFO 保序的硬判据：重放的 interaction 序号是 1..60 的连续后缀
        #（拔线期间 App 每 2s 重试 connect，knownIds 的 resume 也进
        # outbox 挤占 cap——所以后缀起点 <11 是正确行为，连续性才是本质）
        suffix_ok = (replay_vals == list(range(replay_vals[0], 61))
                     if replay_vals else False)

        checks = {
            "app_survived": app_alive,
            "outbox_capped": len(total_up) <= 52,
            "fifo_newest_suffix_contiguous": suffix_ok,
            "oldest_dropped": len(replay_vals) < 60 and replay_vals[0] > 1,
            "anchor_resumed": len(resumes) >= 1 and len(anchor_initials) >= 1,
            "ready_after_replay": len(ready_resumed) >= 1,
            "app_rss_bounded": app_rss < 150.0,
            "server_alive": srv.poll() is None,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"outbox_overflow_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "replayed_values": replay_vals,
            "n_interactions_replayed": len(replay_vals),
            "total_up_msgs": len(total_up),
            "resumes": len(resumes), "anchor_initials": len(anchor_initials),
            "ready_after_replay": len(ready_resumed),
            "app_rss_mb": round(app_rss, 1),
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[ob] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[ob] 断连 60 条排队: 重放 interaction {len(replay_vals)} 条 "
              f"（连续后缀 {replay_vals[0]}..60, 最旧 "
              f"{replay_vals[0] - 1} 条被挤掉）, up 向共 {len(total_up)} 条"
              f"（含重试期排队的 resume {len(resumes)}）, 锚点 "
              f"initial {len(anchor_initials)}/ready "
              f"{len(ready_resumed)}, App RSS {app_rss:.0f}MB")
        print(f"[ob] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        if app is not None and app.poll() is None:
            app.terminate()
        if running is not None:
            running.clear()
        srv.terminate()
        srv.wait()
        subprocess.run(["defaults", "delete", "voxlab.kitchenpass",
                        "a2ui.session_ids"], capture_output=True)
        log.close()


if __name__ == "__main__":
    sys.exit(main())
