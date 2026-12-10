"""开锅被拒用户反馈门（M55）：registry 满（server_busy）时 App 曾
静默清簿记——用户点了「起新锅」却什么都没发生。底部红色 toast
「开锅被拒：服务器忙」显示 3s 自动消失。

编排：
  1. 假模型 + 隔离 host A2UI_REGISTRY_CAP=1（第 1 锅进得去、
     第 2 锅必被拒）。
  2. App A2UI_REJECTTEST=1：+1.5s 开 text_summary（成功）→ +3.5s
     开 ledger（server_busy 被拒）→ +5.0 截 r1_toast（toast 在）→
     +8.5 截 r2_gone（3s 超时后 toast 无）。

判据：
  1. app_alive；
  2. snapshots_present：两张快照齐全；
  3. first_pot_ok：第 1 锅正常（隔离 server 日志见到第 1 个 open 的
     ready 回放/或 App 快照 r1 有锅卡内容）；
  4. second_pot_rejected：server 日志出现 server_busy 拒绝记录；
  5. toast_while_rejected：r1 底部区域红像素 ≥阈值（toast 在）；
  6. toast_gone_after_timeout：r2 底部区域红像素 ≈0（3s 消失）。

红形状（旧代码静默失败）：被拒不显示 toast → r1 底部无红像素 →
toast_while_rejected FAIL。

跑法：.venv/bin/python probes/reject_gate.py
输出：reports/reject_gate_<ts>.json
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _fakes

ROOT = Path(__file__).resolve().parent.parent
FAKE_MODEL_PORT = 8898
HOST_PORT = 8960
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_reject"


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(0.25)
        _fakes.send_openai(self, "拒绝反馈测试中的回答。", stream)

    def log_message(self, *a):
        pass


def red_pixels_in_bottom(path: Path) -> int:
    """底部区域（tab bar 上方条带）的红像素——toast 所在。"""
    from PIL import Image
    img = Image.open(path).convert("RGB")
    p = img.load()
    w, h = img.size
    y0, y1 = int(h * 0.78), int(h * 0.94)
    return sum(1 for y in range(y0, y1) for x in range(0, w)
               if p[x, y][0] > 150 and p[x, y][1] < 90 and p[x, y][2] < 90)


def content_pixels(path: Path) -> int:
    """锅卡区（顶部 6-25%）内容像素——第 1 锅在不在。"""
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
    for p in (FAKE_MODEL_PORT, HOST_PORT):
        if subprocess.run(["lsof", f"-tiTCP:{p}"],
                          capture_output=True, text=True).stdout.strip():
            print(f"[reject] FAIL: 端口 {p} 被占用")
            return 1
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/reject_gate_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_REGISTRY_CAP="1",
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
            print("[reject] FAIL: 隔离 server 没起来")
            return 1

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_REJECTTEST="1", A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(10.5)   # App 时间线最晚 8.5s，留余量

        log.flush()
        log_text = Path("logs/reject_gate_server.log").read_text()
        busy_rejects = len(re.findall(r"server_busy", log_text))

        alive = app.poll() is None
        snaps = {n: Path(SNAP_DIR) / f"{n}.png"
                 for n in ("r1_toast", "r2_gone")}
        present = {n: (p.exists() and p.stat().st_size > 2000)
                   for n, p in snaps.items()}
        red = {n: (red_pixels_in_bottom(p) if present[n] else -1)
               for n, p in snaps.items()}
        content1 = content_pixels(snaps["r1_toast"]) \
            if present["r1_toast"] else -1

        # 第 1 锅成功的证据链：r1 快照有锅卡内容 + 「registry full (1/1)」
        # 的拒绝本身说明唯一 slot 被第 1 锅占着
        checks = {
            "app_alive": alive,
            "snapshots_present": all(present.values()),
            "first_pot_ok": content1 > 100 and busy_rejects >= 1,
            "second_pot_rejected": busy_rejects >= 1,
            "toast_while_rejected": red["r1_toast"] >= 300,
            "toast_gone_after_timeout": red["r2_gone"] < 100,
        }
        detail = {"red_bottom": red, "content_r1": content1,
                  "busy_rejects": busy_rejects}
        gate = all(checks.values())
        out = Path("reports") / (
            f"reject_gate_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({"checks": checks, "pass": gate,
                                   "detail": detail},
                                  ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[reject] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[reject] 底部红像素 r1={red['r1_toast']} "
              f"r2={red['r2_gone']}; busy 拒绝 {busy_rejects}, "
              f"r1 内容像素 {content1}")
        print(f"[reject] -> {'PASS' if gate else 'FAIL'} {out}")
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
