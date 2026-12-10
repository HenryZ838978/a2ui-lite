"""混合丝滑门（M9）：5000 行列表滚动进行中收分批 patch——边滚边长不掉帧。

编排（App A2UI_MIXPERF=1）：
  t=1.0  开 dir_inventory（5000 行 → server 分批 800 行/帧）
  t=1.2  pause（剩余批挂起；第一帧 patch 可能已在路上——够推详情）
  t=2.5  推详情
  t=4.0  scrollStress 开始滚 12 趟（CVDisplayLink 计帧）
  t=5.5  unpause：6 帧 × 800 行 patch 边滚边 apply（withAnimation）
  t=13   报告落盘

跑法：.venv/bin/python probes/fps_mixed.py
输出：reports/fps_mixed_<ts>.json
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
PERF_DIR = "/tmp/a2ui_perf_list_5k"
ROWS = 5000


def main() -> int:
    os.makedirs(PERF_DIR, exist_ok=True)
    have = len(os.listdir(PERF_DIR))
    for i in range(have, ROWS):
        open(f"{PERF_DIR}/item_{i:05d}.txt", "w").close()

    out = Path("reports") / f"fps_mixed_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.unlink(missing_ok=True)
    env = dict(os.environ, A2UI_MIXPERF="1", A2UI_PERF_PATH=PERF_DIR,
               A2UI_PERF_ROWS=str(ROWS), A2UI_PERF_OUT=str(out.resolve()))
    app = subprocess.Popen([APP], env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        time.sleep(20)
        data = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        print("[fps_mixed] FAIL: no fps report")
        return 1
    finally:
        app.terminate()

    gate = data.get("fps_avg", 0) >= 58
    print(f"[fps_mixed] rows={ROWS} 滚动中收 6×800 行 patch: "
          f"avg={data.get('fps_avg')} p50={data.get('fps_p50')} "
          f"p05={data.get('fps_p05')} samples={data.get('samples')} -> "
          f"{'PASS' if gate else 'FAIL'}")
    print(f"-> {out}")
    return 0 if gate else 1


if __name__ == "__main__":
    sys.exit(main())
