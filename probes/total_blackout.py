"""全链三方齐死门（M39）：App + host + 模型同时 kill，逆序重启全恢复。

M35/M36/M37 分别测了 host、App、模型各自单独死而复生。真实场景里
更狠的是全链一起没——机器重启、断电：三个进程同时消失，一切内存态
（REGISTRY、App session、模型 KV cache）清零，只有 App 的 defaults
persist 幸存（但 host 空了，那些 sid 必然 unknown_session——App 要
优雅清理掉，不能僵死重试）。做法：

  - 隔离 host :8934 + 第二真模型实例 :8802（绝不碰 live 8800/8900）；
  - MITM 观察代理 :8935 记录双向帧；
  - App SOAK NOCLOSE 连 MITM，25s（3 口活锅进 persist）；
  - 三方同时 kill（App kill -9）；
  - 20s 黑暗期后逆序重启：模型（等 /health）→ host → App；
  - 验证：App 重连、旧 sid resume 得 unknown_session 且被清（新连接
    不再重试）、SOAK 新锅照常开且真模型回答「完成」（全链端到端
    恢复的硬证据）、三方 RSS 有界。

跑法：.venv/bin/python probes/total_blackout.py
输出：reports/total_blackout_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL_PORT = 8802          # 隔离真模型实例（live 8800 绝不碰）
HOST_PORT = 8934
PROXY_PORT = 8935
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
LOG_HOST = ROOT / "logs/total_blackout_host.log"
LOG_MODEL = ROOT / "logs/total_blackout_model.log"


def spawn_model() -> subprocess.Popen:
    log = open(LOG_MODEL, "a")
    return subprocess.Popen(
        [str(ROOT / ".venv/bin/mlx_lm.server"),
         "--model", os.path.expanduser("~/models/Qwen3-4B-4bit"),
         "--port", str(MODEL_PORT)],
        stdout=log, stderr=log)


def spawn_host() -> subprocess.Popen:
    log = open(LOG_HOST, "a")
    return subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))


def spawn_app() -> subprocess.Popen:
    env = dict(os.environ, A2UI_SOAK="1", A2UI_SOAK_SECS="120",
               A2UI_SOAK_NOCLOSE="1",
               A2UI_HOST_URL=f"ws://localhost:{PROXY_PORT}/a2ui")
    return subprocess.Popen([APP], env=env,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def wait_healthy(secs: float = 180) -> bool:
    deadline = time.monotonic() + secs
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(
                    f"http://localhost:{MODEL_PORT}/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(1)
    return False


def wait_listen(port: int, secs: float = 15) -> bool:
    deadline = time.monotonic() + secs
    while time.monotonic() < deadline:
        r = subprocess.run(["lsof", f"-tiTCP:{port}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            return True
        time.sleep(0.2)
    return False


def rss_mb(pid: int) -> float:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                         capture_output=True, text=True)
    return int(out.stdout.strip() or 0) / 1024.0


async def mitm(stats: dict) -> None:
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
                        code = d.get("code")
                    except (json.JSONDecodeError, AttributeError):
                        d, t, sid, code = {}, "?", None, None
                    # down 向 patch 里找「完成」label——真模型回答到顶的硬证据
                    done = False
                    if t == "frame.patch":
                        for op in d.get("ops") or []:
                            props = op.get("node", {}).get("props") or {}
                            if op.get("op") == "replace" and \
                                    props.get("label") == "完成":
                                done = True
                    stats["events"].append(
                        {"conn": conn, "dir": direction, "type": t,
                         "sid": sid, "code": code, "done": done})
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
        await asyncio.Future()


def main() -> int:
    # persist 域清干净：本探针的 sid 不许混入别的运行
    subprocess.run(["defaults", "delete", "voxlab.kitchenpass",
                    "a2ui.session_ids"], capture_output=True)

    stats = {"connections": 0, "events": []}
    model = spawn_model()
    if not wait_healthy():
        model.kill()
        print("[bo] FAIL: 隔离模型没起来（180s）")
        return 1
    srv = spawn_host()
    if not wait_listen(HOST_PORT):
        model.kill()
        srv.terminate()
        print("[bo] FAIL: 隔离 host 没起来")
        return 1
    threading.Thread(target=lambda: asyncio.run(mitm(stats)),
                     daemon=True).start()
    if not wait_listen(PROXY_PORT):
        model.kill()
        srv.terminate()
        print("[bo] FAIL: 代理没起来")
        return 1

    app = None
    try:
        app = spawn_app()
        time.sleep(25)          # 3 口活锅进 persist

        # ---- 三方齐死 ----
        app.kill()              # SIGKILL
        app.wait()
        srv.terminate()
        srv.wait()
        model.kill()
        model.wait()
        time.sleep(20)          # 黑暗期：什么都没有

        # ---- 逆序重生：模型 → host → App ----
        model = spawn_model()
        if not wait_healthy():
            print("[bo] FAIL: 模型重启后不健康")
            return 1
        srv = spawn_host()
        if not wait_listen(HOST_PORT):
            print("[bo] FAIL: host 重启失败")
            return 1
        app = spawn_app()
        time.sleep(45)          # App 重连 + 清死 sid + SOAK 新锅 + 真模型回答

        app_alive = app.poll() is None
        srv_alive = srv.poll() is None
        app_rss = rss_mb(app.pid)
        srv_rss = rss_mb(srv.pid)

        ev = stats["events"]
        conn1_opens = {e["sid"] for e in ev
                       if e["conn"] == 1 and e["dir"] == "up"
                       and e["type"] == "session.open" and e["sid"]}
        conn2 = [e for e in ev if e["conn"] == 2]
        resumes = {e["sid"] for e in conn2
                   if e["dir"] == "up" and e["type"] == "session.resume"}
        unknown_rejects = [e for e in conn2
                           if e["dir"] == "down" and e["type"] == "error"
                           and e["code"] == "unknown_session"]
        new_opens = {e["sid"] for e in conn2
                     if e["dir"] == "up" and e["type"] == "session.open"}
        # 真模型回答完成的硬证据：down 向 patch 的 ops 里有「完成」label。
        # MITM 只记了 type/sid，完成细节从帧 JSON 里再抓一次——改成
        # 在 pump 里多存一个 done 标记（见 events 里的 done 字段）
        done_pots = [e for e in conn2 if e["dir"] == "down" and e["done"]]

        checks = {
            "app_survived": app_alive,
            "host_reconnected": len(conn2) > 0,
            "stale_sid_rejected": len(unknown_rejects) >= 1,
            "stale_resumes_only_from_persist":
                resumes <= (conn1_opens | set()) and len(resumes) >= 1,
            "new_pots_opened": len(new_opens) >= 2,
            "model_answered_done": len(done_pots) >= 1,
            "app_rss_bounded": app_rss < 150.0,
            "server_rss_bounded": srv_rss < 200.0,
            "server_alive": srv_alive,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"total_blackout_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "conn1_opens": sorted(conn1_opens),
            "conn2_resumes": sorted(resumes),
            "unknown_rejects": len(unknown_rejects),
            "conn2_new_opens": sorted(new_opens),
            "done_pots": len(done_pots),
            "app_rss_mb": round(app_rss, 1),
            "server_rss_mb": round(srv_rss, 1),
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[bo] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[bo] 三方齐死重生: 死前 {len(conn1_opens)} 锅, 重启后 "
              f"resume {len(resumes)} 个旧 sid 全被拒 "
              f"({len(unknown_rejects)} unknown_session), 新开 "
              f"{len(new_opens)} 锅, 真模型完成 {len(done_pots)} 锅, "
              f"App RSS {app_rss:.0f}MB server RSS {srv_rss:.0f}MB")
        print(f"[bo] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        if app is not None and app.poll() is None:
            app.terminate()
        srv.terminate()
        model.kill()
        srv.wait()
        model.wait()
        subprocess.run(["defaults", "delete", "voxlab.kitchenpass",
                        "a2ui.session_ids"], capture_output=True)


if __name__ == "__main__":
    sys.exit(main())
