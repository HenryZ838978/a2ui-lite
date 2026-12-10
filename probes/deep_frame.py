"""App 深帧防御门（M70）：超深嵌套 JSON 帧不崩 App、被丢，浅帧正常。

M69 挡住了 server 侧（sanitize 限深），但 App 直接收到的帧只有
自己的防线——JSONDecoder 递归解码对超深嵌套是栈溢出崩溃
（try? 接不住 EXC_BAD_ACCESS）。MITM 注入（app_bad_frames 场景）
就是这条路径。App 侧 A2UI_DEEPTEST 自测直灌 1 万层深帧：

  1. app_alive：App 进程存活（崩溃则探针侧 poll 探到）
  2. report_sentinel：自测报告写出（快照缺失哨兵，M59 教训）
  3. deep_frame_dropped：1 万层帧被丢（树未变、seq 未进）
  4. shallow_frame_applied：40 层（守卫内）帧正常应用

跑法：.venv/bin/python probes/deep_frame.py
输出：reports/deep_frame_<ts>.json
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
OUT = "/tmp/a2ui_deep_frame.json"


def main() -> int:
    Path(OUT).unlink(missing_ok=True)
    env = dict(os.environ, A2UI_DEEPTEST="1", A2UI_DEEP_OUT=OUT)
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    alive = None
    report = {}
    try:
        for _ in range(60):          # 最多 12s：1s 起测 + 帧注入即时
            time.sleep(0.2)
            if app.poll() is not None:
                break                # 崩了
            if os.path.exists(OUT):
                time.sleep(0.3)
                break
        alive = app.poll() is None
        if os.path.exists(OUT):
            report = json.loads(open(OUT).read())
    finally:
        app.terminate()

    checks = {
        "app_alive": alive is True,
        "report_sentinel": bool(report),
        # 哨兵：100 层必须过 decode——否则守卫判据（100 层该被 App
        # 守卫拒）测不到守卫本身（未来系统收紧 decode 限制时先红这里）
        "decode100_sentinel": report.get("decode100_ok", False),
        "deep_frame_dropped": report.get("deep_frame_dropped", False),
        "shallow_frame_applied": report.get("shallow_frame_applied", False),
    }
    ok = all(checks.values())
    ts = time.strftime("%Y%m%d_%H%M%S")
    out = Path("reports") / f"deep_frame_{ts}.json"
    out.write_text(json.dumps(
        {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
         "pass": ok, "checks": checks,
         "detail": {"report": report}}, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[deepframe] {k:<22} {'PASS' if v else 'FAIL'}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
