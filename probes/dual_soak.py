"""双实例长 soak 门（M32）：两个 App 同时反复开/用/关锅，内存有界。

M11 的 soak 是单实例；这里两个 KitchenPass SOAK 模式同连 live host
（:8900 真模型）——双倍剧本流、双倍 session 生命周期、persist 交错写、
REGISTRY 双倍累积。断言：

  1. 双 App 全程存活；
  2. 双 App RSS 增长各 < 60MB；
  3. server RSS 增长 < 80MB（双倍负载放宽）；
  4. server 全程存活。

跑法：.venv/bin/python probes/dual_soak.py [秒数，默认 600]
输出：reports/dual_soak_<ts>.json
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
APP_GATE_MB = 60.0
SRV_GATE_MB = 80.0


def rss_mb(pid: int) -> float | None:
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=10)
        return int(out.stdout.strip()) / 1024.0
    except Exception:  # noqa: BLE001
        return None


def alive(pid) -> bool:
    if pid is None:
        return False
    return pid.poll() is None if hasattr(pid, "poll") else \
        subprocess.run(["kill", "-0", str(pid)],
                       capture_output=True).returncode == 0


def main() -> int:
    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 600
    r = subprocess.run(["lsof", "-tiTCP:8900", "-sTCP:LISTEN"],
                       capture_output=True, text=True)
    if not r.stdout.strip():
        print("[dsoak] FAIL: live host 8900 没起")
        return 1
    spid = int(r.stdout.strip().splitlines()[0])

    apps = []
    for i in range(2):
        env = dict(os.environ, A2UI_SOAK="1", A2UI_SOAK_SECS=str(secs))
        apps.append(subprocess.Popen([APP], env=env,
                                     stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL))
    time.sleep(15)   # 双方第一口锅开完，取稳态基线
    a0 = [rss_mb(a.pid) for a in apps]
    s0 = rss_mb(spid)
    curves = [[x] for x in a0]
    srv_curve = [s0]
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        time.sleep(30)
        for i, a in enumerate(apps):
            if not alive(a):
                print(f"[dsoak] FAIL: App{i} exited early")
                for a2 in apps:
                    a2.terminate()
                return 1
        for i, a in enumerate(apps):
            curves[i].append(rss_mb(a.pid))
        srv_curve.append(rss_mb(spid))
    a1 = [c[-1] for c in curves]
    s1 = srv_curve[-1]
    deltas = [y - x for x, y in zip(a0, a1)]
    srv_delta = s1 - s0

    data = {
        "secs": secs,
        "app_rss": [{"start_mb": x, "end_mb": y, "delta_mb": d, "curve": c}
                    for x, y, d, c in zip(a0, a1, deltas, curves)],
        "server_rss": {"start_mb": s0, "end_mb": s1,
                       "delta_mb": srv_delta, "curve": srv_curve},
        "app_alive": [alive(a) for a in apps],
        "server_alive": alive(spid),
    }
    gate = (all(data["app_alive"]) and data["server_alive"]
            and all(0 <= d < APP_GATE_MB for d in deltas)
            and -80.0 <= srv_delta < SRV_GATE_MB)
    data["pass"] = gate
    out = Path("reports") / (
        f"dual_soak_{time.strftime('%Y%m%d_%H%M%S')}.json")
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    print(f"[dsoak] {secs}s 双实例: App0 {a0[0]:.0f}->{a1[0]:.0f}MB "
          f"(Δ{deltas[0]:+.1f}), App1 {a0[1]:.0f}->{a1[1]:.0f}MB "
          f"(Δ{deltas[1]:+.1f}), server {s0:.0f}->{s1:.0f}MB "
          f"(Δ{srv_delta:+.1f}) -> {'PASS' if gate else 'FAIL'}")
    print(f"-> {out}")
    for a in apps:
        if alive(a):
            a.terminate()
    return 0 if gate else 1


if __name__ == "__main__":
    sys.exit(main())
