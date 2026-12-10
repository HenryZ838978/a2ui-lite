"""断线重连横幅门（M54）：断线静默重连（M7）对用户不可见——盯着
冻结的界面不知道发生了什么。顶部红色胶囊「连接中断 · 正在重连…」，
重连成功（收到帧）自动消失。

编排：
  1. 假模型 + 隔离 host :8958 + MITM WS 代理 :8959（App 连代理，
     代理带 cut 开关：断线窗口关掉 App↔server 连接并拒绝重试，
     恢复后放行）。
  2. App A2UI_BANNERTEST=1：+1.5s 开 text_summary（保证帧流动，
     connected=true 需要真帧）；+4.5s 截 b1_connected（无横幅）；
     +7.0s 截 b2_offline（横幅在）；+14.0s 截 b3_reconnected
     （横幅无）。
  3. 探针在 t≈5.5 拔线（cut=True）、t≈10 恢复（App 2s 退避重连，
     resume 回放 initial → 帧 → connected=true）。

判据：
  1. app_alive：App 全程存活；
  2. snapshots_present：3 张快照齐全；
  3. no_banner_when_connected：b1 顶部无横幅（红像素 ≈0）；
  4. banner_while_offline：b2 顶部有横幅（红像素 ≥阈值）；
  5. banner_gone_after_reconnect：b3 顶部无横幅；
  6. reconnect_completed：恢复后代理侧有 App 的新连接（b3 时确实
     重连上了，不是横幅因超时消失）；
  7. session_survived：b3 截面树仍有内容（开的那口锅在断线往返后
     内容还在/权威树恢复）——树区非空白。

红形状（旧代码无横幅）：b2 顶部无红像素 → banner_while_offline FAIL。

跑法：.venv/bin/python probes/banner_gate.py
输出：reports/banner_gate_<ts>.json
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _fakes

ROOT = Path(__file__).resolve().parent.parent
FAKE_MODEL_PORT = 8897
HOST_PORT = 8958
PROXY_PORT = 8959
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_banner"


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(0.25)
        _fakes.send_openai(self, "横幅测试中的回答。", stream)

    def log_message(self, *a):
        pass


async def mitm(state: dict, stats: dict) -> None:
    """MITM WS 代理：双向透传；state['cut']=True 时关掉当前连接并
    拒绝新连接（App 视角=网络断了，静默重连直到放行）。"""
    import websockets

    async def app_side(app_ws):
        if state["cut"]:
            stats["rejected_during_cut"] += 1
            await app_ws.close()
            return
        stats["app_connections"] += 1
        async with websockets.connect(
                f"ws://localhost:{HOST_PORT}/a2ui") as srv_ws:
            async def pump_srv_to_app():
                async for msg in srv_ws:
                    await app_ws.send(msg)

            async def pump_app_to_srv():
                async for msg in app_ws:
                    await srv_ws.send(msg)

            async def watch_cut():
                while True:
                    await asyncio.sleep(0.2)
                    if state["cut"]:
                        await app_ws.close()
                        return

            done, pending = await asyncio.wait(
                [asyncio.create_task(pump_srv_to_app()),
                 asyncio.create_task(pump_app_to_srv()),
                 asyncio.create_task(watch_cut())],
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


def red_pixels_in_top(path: Path) -> int:
    from PIL import Image
    img = Image.open(path).convert("RGB")
    p = img.load()
    w, h = img.size
    top = max(0, int(h * 0.12))     # 横幅 overlay 顶部区域
    return sum(1 for y in range(0, top) for x in range(0, w)
               if p[x, y][0] > 150 and p[x, y][1] < 90 and p[x, y][2] < 90)


def content_pixels(path: Path) -> int:
    """非背景像素（bg 深色）——锅卡区域有没有内容的粗判。
    灶台页的锅卡在顶部（标题栏下方），中下部本来就空白。"""
    from PIL import Image
    img = Image.open(path).convert("RGB")
    p = img.load()
    w, h = img.size
    n = 0
    for y in range(int(h * 0.06), int(h * 0.25)):
        for x in range(0, w, 2):
            r, g, b = p[x, y]
            if r + g + b > 260:
                n += 1
    return n


def main() -> int:
    for p in (FAKE_MODEL_PORT, HOST_PORT, PROXY_PORT):
        if subprocess.run(["lsof", f"-tiTCP:{p}"],
                          capture_output=True, text=True).stdout.strip():
            print(f"[banner] FAIL: 端口 {p} 被占用")
            return 1
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/banner_gate_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    state = {"cut": False}
    stats = {"app_connections": 0, "rejected_during_cut": 0}
    app = None
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[banner] FAIL: 隔离 server 没起来")
            return 1
        threading.Thread(target=lambda: asyncio.run(mitm(state, stats)),
                          daemon=True).start()
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{PROXY_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[banner] FAIL: 代理没起来")
            return 1

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_BANNERTEST="1", A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{PROXY_PORT}/a2ui")
        t0 = time.perf_counter()
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        # 时间线与 App 端 runBannerTest 对齐：+4.5 b1 / +7 b2 / +14 b3
        while time.perf_counter() - t0 < 5.5:
            time.sleep(0.2)
        conns_before_cut = stats["app_connections"]
        state["cut"] = True            # +5.5 拔线
        while time.perf_counter() - t0 < 10.0:
            time.sleep(0.2)
        state["cut"] = False           # +10 放行（App 2s 退避内重连）
        conns_at_reopen = stats["app_connections"]
        while time.perf_counter() - t0 < 16.5:
            time.sleep(0.2)
        conns_after = stats["app_connections"]

        alive = app.poll() is None
        snaps = {n: Path(SNAP_DIR) / f"{n}.png"
                 for n in ("b1_connected", "b2_offline", "b3_reconnected")}
        present = {n: (p.exists() and p.stat().st_size > 2000)
                   for n, p in snaps.items()}
        red = {n: (red_pixels_in_top(p) if present[n] else -1)
               for n, p in snaps.items()}
        content = {n: (content_pixels(p) if present[n] else -1)
                   for n, p in snaps.items()}

        # 红像素量级：无横幅时锅卡自身红点 ~50；横幅（error 色胶囊）~4000
        checks = {
            "app_alive": alive,
            "snapshots_present": all(present.values()),
            "no_banner_when_connected": red["b1_connected"] < 300,
            "banner_while_offline": red["b2_offline"] >= 800,
            "banner_gone_after_reconnect": red["b3_reconnected"] < 300,
            "reconnect_completed": conns_after > conns_at_reopen,
            # 断线往返后锅卡内容还在（相对 b1 基线，而不是绝对阈值——
            # 深色主题下锅卡像素本就不多）
            "session_survived": (content["b3_reconnected"]
                                 >= 0.5 * content["b1_connected"]
                                 and content["b3_reconnected"] > 50),
        }
        detail = {
            "red_pixels": red, "content": content,
            "conns_before_cut": conns_before_cut,
            "conns_at_reopen": conns_at_reopen,
            "conns_after": conns_after,
            "rejected_during_cut": stats["rejected_during_cut"],
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"banner_gate_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({"checks": checks, "pass": gate,
                                   "detail": detail},
                                  ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[banner] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[banner] 顶部红像素 b1={red['b1_connected']} "
              f"b2={red['b2_offline']} b3={red['b3_reconnected']}; "
              f"内容像素 b1={content['b1_connected']} "
              f"b3={content['b3_reconnected']}; "
              f"连接 {conns_before_cut}->{conns_at_reopen}->"
              f"{conns_after}, 断线期拒 {stats['rejected_during_cut']}")
        print(f"[banner] -> {'PASS' if gate else 'FAIL'} {out}")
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
