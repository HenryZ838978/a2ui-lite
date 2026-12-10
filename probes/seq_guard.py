"""seq 防护门（M10）：过期/重复 patch 丢弃、缺帧冻结+自动 resume、回放续流。

App A2UI_SEQTEST=1 纯内存灌帧（不连 server，outbox 断言才有意义）：
  1) initial seq=0 落树
  2) seq=1 正常应用
  3) seq=1 再来（重复/过期）→ 丢，不脏写
  4) seq=5（缺帧）→ lastSeq 冻结 + session.resume 进离线队列
  5) resume 回放 initial → seq 归零、续流正常

跑法：.venv/bin/python probes/seq_guard.py
输出：reports/seq_guard_<ts>.json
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


def main() -> int:
    out = Path("reports") / f"seq_guard_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.unlink(missing_ok=True)
    env = dict(os.environ, A2UI_SEQTEST="1", A2UI_SEQ_OUT=str(out.resolve()))
    app = subprocess.Popen([APP], env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        for _ in range(30):
            if out.exists():
                time.sleep(0.2)   # 落盘冲刷
                break
            time.sleep(0.5)
        data = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        print("[seq_guard] FAIL: no report")
        return 1
    finally:
        app.terminate()

    checks = ["initial", "in_order", "stale_dropped", "gap_frozen_resumed",
              "resume_replay"]
    for k in checks:
        print(f"[seq_guard] {k}: {'PASS' if data.get(k) else 'FAIL'}")
    gate = bool(data.get("pass"))
    print(f"[seq_guard] -> {'PASS' if gate else 'FAIL'} {out}")
    return 0 if gate else 1


if __name__ == "__main__":
    sys.exit(main())
