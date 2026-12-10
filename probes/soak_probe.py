"""长跑内存门（M11）：App 反复开锅/用/关锅 soak，RSS 增长必须有限。

App A2UI_SOAK=1（A2UI_SOAK_SECS）：每 8s 轮换开 dir_inventory/model_qa/
text_summary，5s 后关最早未关的锅——session 生命周期、patch 流、close 全链路
反复跑。探针外部采样 App 与 host server 的 RSS（ps），门：双方增长 < 60MB
且进程存活、无崩溃。

跑法：.venv/bin/python probes/soak_probe.py [秒数，默认 300]
输出：reports/soak_<ts>.json
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
GATE_MB = 60.0


def rss_mb(pid: int) -> float | None:
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=10)
        return int(out.stdout.strip()) / 1024.0
    except Exception:  # noqa: BLE001
        return None


def server_pid() -> int | None:
    try:
        out = subprocess.run(["lsof", "-tiTCP:8900", "-sTCP:LISTEN"],
                             capture_output=True, text=True, timeout=10)
        return int(out.stdout.strip().splitlines()[0]) if out.stdout.strip() else None
    except Exception:  # noqa: BLE001
        return None


def alive(pid: int | None) -> bool:
    if pid is None:
        return False
    return subprocess.run(["kill", "-0", str(pid)],
                         capture_output=True).returncode == 0


def main() -> int:
    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    env = dict(os.environ, A2UI_SOAK="1", A2UI_SOAK_SECS=str(secs))
    app = subprocess.Popen([APP], env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    spid = server_pid()
    time.sleep(12)   # 等第一口锅开完，取基线（之后的都是稳态增长）
    a0, s0 = rss_mb(app.pid), rss_mb(spid) if spid else None
    app_curve, srv_curve = [a0], [s0]
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        time.sleep(30)
        if not alive(app.pid):
            print("[soak] FAIL: App exited early")
            return 1
        app_curve.append(rss_mb(app.pid))
        if spid:
            srv_curve.append(rss_mb(spid))
    a1, s1 = app_curve[-1], srv_curve[-1] if srv_curve[-1] is not None else None
    app_delta = (a1 - a0) if a0 is not None and a1 is not None else None
    srv_delta = (s1 - s0) if s0 is not None and s1 is not None else None

    data = {
        "secs": secs,
        "app_rss": {"start_mb": a0, "end_mb": a1, "delta_mb": app_delta,
                    "curve": app_curve},
        "server_rss": {"start_mb": s0, "end_mb": s1, "delta_mb": srv_delta,
                       "curve": srv_curve},
        "app_alive": alive(app.pid),
        "server_alive": alive(spid),
    }
    gate = (data["app_alive"] and data["server_alive"] is not None
            and data["server_alive"]
            and app_delta is not None and 0 <= app_delta < GATE_MB
            and srv_delta is not None and -80.0 <= srv_delta < GATE_MB)
    data["gate_growth_lt_mb"] = GATE_MB
    data["pass"] = gate

    out = Path("reports") / f"soak_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    print(f"[soak] {secs}s 反复开/用/关锅: App {a0:.0f}->{a1:.0f}MB "
          f"(Δ{app_delta:+.1f}), server {s0:.0f}->{s1:.0f}MB (Δ{srv_delta:+.1f}) "
          f"-> {'PASS' if gate else 'FAIL'}")
    print(f"-> {out}")
    app.terminate()
    return 0 if gate else 1


if __name__ == "__main__":
    sys.exit(main())
