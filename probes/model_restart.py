"""模型 server 重启门（M37）：模型进程消失再回来，host 不重启全程活。

M16/M18/M19 测了模型端故障（不可达降级/慢/挂死/中途挂）；M35/M36 测了
host 进程和 App 进程各自的死而复生。这里补三方对偶的最后一角——
**模型进程**整个消失再回来，同一个 host 进程、同一条 WS 连接必须：

  1. 模型死前开的锅正常完成（真模型回答）；
  2. 模型死窗口内开的锅优雅降级（骨架先行 + status error + 不断流）；
  3. 模型回来后新开的锅恢复正常完成——host 的 ModelClient 无需任何
     重启/重置，下一次调用直接成功。

做法：起第二个真模型实例（mlx_lm :8801，同 Qwen3-4B-4bit——绝不碰
live :8800），隔离 host :8932 指向它，全程单 WS 连接收帧：

  开锅 A（等「完成」）→ kill 模型（按 PID）→ 开锅 B（等 error 降级）
  → 重启模型等 /health → 开锅 C（等「完成」）。

跑法：.venv/bin/python probes/model_restart.py
输出：reports/model_restart_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL_PORT = 8801          # 隔离模型实例（live 8800 绝不碰）
HOST_PORT = 8932
LOG_MODEL = ROOT / "logs/model_restart_model.log"
LOG_HOST = ROOT / "logs/model_restart_host.log"


def spawn_model() -> subprocess.Popen:
    log = open(LOG_MODEL, "a")
    return subprocess.Popen(
        [str(ROOT / ".venv/bin/mlx_lm.server"),
         "--model", os.path.expanduser("~/models/Qwen3-4B-4bit"),
         "--port", str(MODEL_PORT)],
        stdout=log, stderr=log)


def wait_healthy(secs: float = 180) -> bool:
    """mlx_lm.server 加载要几十秒——/health 通了才算活。"""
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


def main() -> int:
    # 1. 隔离模型 + host
    model = spawn_model()
    if not wait_healthy():
        model.kill()
        print("[mr] FAIL: 隔离模型实例没起来（180s）")
        return 1
    log = open(LOG_HOST, "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    host_pid = srv.pid
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[mr] FAIL: 隔离 host 没起来")
            return 1

        import websockets
        url = f"ws://localhost:{HOST_PORT}/a2ui"
        tag = time.strftime("%H%M%S")

        async def run_pot(ws, sid, want, secs):
            """开锅收流：done=等「完成」；degraded=等 status error。"""
            await ws.send(json.dumps({"type": "session.open",
                                      "session_id": sid,
                                      "template": "text_summary",
                                      "params": {}}))
            frames, patches, err_frames = 0, 0, 0
            done = degraded = False
            deadline = asyncio.get_running_loop().time() + secs
            while asyncio.get_running_loop().time() < deadline:
                try:
                    f = json.loads(await asyncio.wait_for(
                        ws.recv(), timeout=max(
                            0.5, deadline
                            - asyncio.get_running_loop().time())))
                except (asyncio.TimeoutError, TimeoutError):
                    break
                frames += 1
                if f.get("type") == "error":
                    err_frames += 1
                if f.get("type") != "frame.patch" or \
                        f.get("session_id") != sid:
                    continue
                patches += 1
                for op in f["ops"]:
                    props = op.get("node", {}).get("props", {}) or {}
                    if (want == "done" and op.get("op") == "replace"
                            and props.get("label") == "完成"):
                        done = True
                    if (want == "degraded" and op.get("op") == "replace"
                            and props.get("state") == "error"):
                        degraded = True
                if done or degraded:
                    break
            return {"frames": frames, "patches": patches, "done": done,
                    "degraded": degraded, "error_frames": err_frames}

        async def scenario():
            async with websockets.connect(url) as ws:
                # 锅 A：模型活——真模型回答必须完成
                a = await run_pot(ws, f"mra_{tag}", "done", 120)
                # 2. 模型进程消失（按 PID，绝不碰 live 8800）
                model.kill()
                model.wait()
                # 锅 B：模型死窗口——骨架先行 + 降级 + 不断流
                b = await run_pot(ws, f"mrb_{tag}", "degraded", 30)
                return a, b

        a, b = asyncio.run(scenario())

        # 3. 模型回来（同端口重启）
        model2 = spawn_model()
        if not wait_healthy():
            model2.kill()
            print("[mr] FAIL: 模型没能在重启后变健康")
            return 1

        async def scenario2():
            # 同一条新 WS 连接，但 host 进程未动
            async with websockets.connect(url) as ws:
                # 锅 C：模型回来了——必须恢复正常完成
                return await run_pot(ws, f"mrc_{tag}", "done", 120)

        c = asyncio.run(scenario2())

        # host 进程没重启过：同 PID 且活着
        same = (srv.poll() is None
                and srv.pid == host_pid
                and int(subprocess.run(
                    ["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                    capture_output=True, text=True).stdout.split()[0])
                == host_pid)
        host_rss = int(subprocess.run(
            ["ps", "-o", "rss=", "-p", str(host_pid)],
            capture_output=True, text=True).stdout.strip() or 0) / 1024.0
        log.flush()
        text = LOG_HOST.read_text()
        model_errs = len(re.findall(r"model error", text))

        checks = {
            "pot_a_completed_before_kill": a["done"],
            "pot_b_degraded_not_crash": b["degraded"],
            "pot_b_no_error_frames": b["error_frames"] == 0,
            "pot_c_completed_after_restart": c["done"],
            "host_same_process_alive": same,
            "model_errors_logged": model_errs >= 1,
            "host_rss_bounded": host_rss < 200.0,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"model_restart_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate,
            "pot_a": a, "pot_b": b, "pot_c": c,
            "host_rss_mb": round(host_rss, 1),
            "model_errors_logged": model_errs,
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[mr] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[mr] 模型 kill 再回来: 锅A(死前) 完成={a['done']} "
              f"({a['patches']} patch), 锅B(死窗口) 降级={b['degraded']} "
              f"(error 帧 {b['error_frames']}), 锅C(回来后) 完成="
              f"{c['done']} ({c['patches']} patch), host 同进程 {same}, "
              f"RSS {host_rss:.0f}MB")
        print(f"[mr] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        model.kill()
        try:
            model2.kill()
        except UnboundLocalError:
            pass
        log.close()


if __name__ == "__main__":
    sys.exit(main())
