"""模型端点故障演练门（M16）：模型不可达时——骨架先行、降级不崩溃、不断流。

编排：
  1. 起 host server 隔离实例（端口 8911，A2UI_MODEL_URL 指向不通的 8899）。
  2. 协议级：开 text_summary → 恰好 1 个 initial（骨架）+ patch 里 status
     state=error（「模型不可用」）+ 0 个 error 帧（session 级不崩）。
  3. App 级：A2UI_HOST_URL 指向演练实例 + A2UI_OUTAGE=1 → 13_model_outage
     截图有 error 状态渲染（红状态点）+ App 进程存活。

跑法：.venv/bin/python probes/model_outage.py
输出：reports/model_outage_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
PORT = 8911
DEAD_MODEL = "http://localhost:8899"   # 没有任何东西在听


async def ws_checks() -> dict:
    import websockets
    async with websockets.connect(f"ws://localhost:{PORT}/a2ui") as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": "out1",
                                  "template": "text_summary", "params": {}}))
        frames = []
        try:
            while True:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=4)))
        except (asyncio.TimeoutError, TimeoutError):
            pass
    inits = [f for f in frames if f["type"] == "frame.initial"]
    patches = [f for f in frames if f["type"] == "frame.patch"]
    errors = [f for f in frames if f["type"] == "error"]
    err_states = [op for p in patches for op in p["ops"]
                 if op.get("op") == "replace"
                 and (op.get("node", {}).get("props", {}).get("state") == "error")]
    return {
        "skeleton_initial": len(inits) == 1,
        "degraded_error_state": len(err_states) >= 1,
        "degraded_text": (err_states[0]["node"]["props"].get("text", "")
                      if err_states else ""),
        "no_session_error_frames": len(errors) == 0,
    }


def main() -> int:
    log = open("logs/outage_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(PORT), A2UI_MODEL_URL=DEAD_MODEL),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[model_outage] FAIL: 演练 server 没起来")
            return 1
        time.sleep(1)

        checks = asyncio.run(ws_checks())

        with tempfile.TemporaryDirectory() as td:
            app = subprocess.Popen(
                [APP], env=dict(os.environ, A2UI_OUTAGE="1",
                                A2UI_HOST_URL=f"ws://localhost:{PORT}/a2ui",
                                A2UI_SNAPSHOT_DIR=td),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                time.sleep(16)
                checks["app_alive"] = app.poll() is None
                from PIL import Image
                img = Image.open(os.path.join(td, "13_model_outage.png"))
                img.save("results/snapshots/13_model_outage.png")
                p = img.convert("RGB").load()
                w, h = img.size
                # 内容区（y<800 排除 tab 红点——首版靠 tab 红点假 PASS 过一次）
                red = sum(1 for y in range(0, 800) for x in range(w)
                          if p[x, y][0] > 180 and p[x, y][1] < 80
                          and p[x, y][2] < 80)
                checks["app_error_status_rendered"] = red >= 20
            finally:
                app.terminate()

        gate = all(checks.values())
        out = Path("reports") / f"model_outage_{time.strftime('%Y%m%d_%H%M%S')}.json"
        out.write_text(json.dumps({"checks": checks, "pass": gate},
                                  ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[model_outage] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[model_outage] 降级文案: {checks.get('degraded_text')!r}")
        print(f"[model_outage] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
