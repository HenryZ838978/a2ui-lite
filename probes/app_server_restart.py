"""App 在 server 重启下的自愈门（M35）：server 消失再回来，App 不死不僵。

M7 测过断线自动重连（2s 退避 + resume）和 outbox 回队（o1/o2）；
M16/M18/M19 测过模型端故障。这里压的是 server 进程本身整个消失：
App 的 WS 断了、重连全失败（没有 endpoint）、outbox 开始堆积——
然后 server 在同端口回来，App 必须：重连成功、恢复开锅流程、
进程存活不僵死。

  - 隔离 host :8928 + 假模型 :8886；
  - App SOAK 模式连它（每 8s 轮换开锅）；
  - T+20s：kill server（App 进入断连重连退避 + outbox）；
  - T+40s：同端口重启 server；
  - T+75s：断言 App 活、新 server 收到了 App 的连接和 session.open
    （日志证明重连+恢复成功）、App RSS 有界。

跑法：.venv/bin/python probes/app_server_restart.py
输出：reports/app_server_restart_<ts>.json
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

ROOT = Path(__file__).resolve().parent.parent
FAKE_MODEL_PORT = 8886
HOST_PORT = 8928
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
LOG1 = ROOT / "logs/app_server_restart_1.log"
LOG2 = ROOT / "logs/app_server_restart_2.log"


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        time.sleep(0.25)
        body = json.dumps({
            "choices": [{"message": {"content": "重启风暴中的回答。"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 8},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def spawn_server(log_path: Path) -> subprocess.Popen:
    log = open(log_path, "w")
    return subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))


def wait_listen(port: int, secs: float = 10) -> bool:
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


def main() -> int:
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    srv = spawn_server(LOG1)
    if not wait_listen(HOST_PORT):
        print("[restart] FAIL: 隔离 server 没起来")
        return 1

    env = dict(os.environ, A2UI_SOAK="1", A2UI_SOAK_SECS="120",
               A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        time.sleep(20)   # App 正常开锅阶段
        app_rss_before = rss_mb(app.pid)

        # 杀 server：App 断连 + 重连退避 + outbox 堆积
        srv.terminate()
        srv.wait()
        time.sleep(20)   # server 消失窗口（App 重连全失败）

        # server 回来
        srv = spawn_server(LOG2)
        if not wait_listen(HOST_PORT):
            print("[restart] FAIL: server 没能重启")
            return 1
        time.sleep(35)   # App 重连 + 恢复开锅

        app_alive = app.poll() is None
        app_rss_after = rss_mb(app.pid)
        text = LOG2.read_text()
        reconnects = len(re.findall(r"client connected", text))
        # server 日志不打 template 名：恢复开锅/重放直接体现在
        # REGISTRY 增长（sweeper 的 registry size= 周期日志）
        sizes = [int(m) for m in re.findall(r"registry size=(\d+)", text)]
        template_hits = max(sizes) if sizes else 0

        checks = {
            "app_survived": app_alive,
            "app_reconnected": reconnects >= 1,
            "sessions_reopened": template_hits >= 1,
            "app_rss_bounded": (app_rss_after - app_rss_before) < 60.0,
            "server_alive": srv.poll() is None,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"app_server_restart_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "app_rss_mb": {"before_kill": app_rss_before,
                           "after_recovery": app_rss_after},
            "reconnects": reconnects, "template_hits": template_hits,
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[restart] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[restart] server 消失 20s 后重启: App "
              f"{'存活' if app_alive else '死了'}, 重连 {reconnects} 次, "
              f"恢复开锅痕迹 {template_hits} 处, App RSS "
              f"{app_rss_before:.0f}->{app_rss_after:.0f}MB")
        print(f"[restart] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        if app.poll() is None:
            app.terminate()
        srv.terminate()
        fake.shutdown()
        fake.server_close()


if __name__ == "__main__":
    sys.exit(main())
