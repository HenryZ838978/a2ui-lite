"""App 级双实例并发门（M23）：两个 KitchenPass 同跑互不踩。

协议级多客户端（M20/M22）已过，这里测 App 层的真实互扰面：
  - 两个 autotest 实例同连 8900：各自的锅/patch 流/截图都必须完整；
  - UserDefaults persistKey 共享（同 user 同 domain）：两实例交错写
    persistSessions，期末必须是合法 JSON 数组且 ≤12（last-writer-wins
    是可接受语义——单实例常态，双实例属调试场景）；
  - 两个 App 进程全程存活。

跑法：.venv/bin/python probes/multi_app.py
输出：reports/multi_app_<ts>.json
"""
from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
# 06_perf_scroll 只有 A2UI_PERF 模式才拍（runPerfTest），autotest 不产
SNAPS = ["01_shell", "02_dir_detail", "03_text_detail", "04_model_qa_detail",
         "05_pantry", "07_resumed_pots", "08_approval_l2",
         "09_after_confirm", "10_token_ledger", "11_badge_tab",
         "12_badge_cards"]


def main() -> int:
    r = subprocess.run(["lsof", "-tiTCP:8900", "-sTCP:LISTEN"],
                       capture_output=True, text=True)
    if not r.stdout.strip():
        print("[multi_app] FAIL: 8900 没有 host server")
        return 1

    dirs = ["/tmp/a2ui_multi_a", "/tmp/a2ui_multi_b"]
    for d in dirs:
        subprocess.run(["rm", "-rf", d])
        os.makedirs(d)
    log_sizes = {}
    for d in dirs:
        log_sizes[d] = Path("logs/host_server.log").stat().st_size

    apps = []
    for d in dirs:
        env = dict(os.environ, A2UI_AUTOTEST="1", A2UI_SNAPSHOT_DIR=d)
        apps.append(subprocess.Popen(
            [APP], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

    # autotest 时间线最晚 72.5s，留余量
    time.sleep(80)

    try:
        alive = [a.poll() is None for a in apps]
        missing = {d: [s for s in SNAPS
                       if not (Path(d) / f"{s}.png").exists()
                       or (Path(d) / f"{s}.png").stat().st_size < 2000]
                   for d in dirs}
        # server 日志增量里数连接数（双实例应各有一串）——
        # 必须按字节切（日志含中文，byte offset != str index，切 str 会错位）
        new_log = Path("logs/host_server.log").read_bytes()[
            log_sizes[dirs[0]]:].decode(errors="replace")
        connects = new_log.count("client connected")

        # persist 期末状态：合法数组且 ≤12
        # defaults read 输出 plist 括号格式（不是 JSON）——用 defaults export
        # 拿二进制/XML plist 再 plistlib 解析
        persist_ok = False
        persist_n = -1
        rp = subprocess.run(["defaults", "export", "voxlab.kitchenpass", "-"],
                            capture_output=True)
        if rp.returncode == 0:
            try:
                dom = plistlib.loads(rp.stdout)
                ids = dom.get("a2ui.session_ids")
                persist_n = len(ids) if isinstance(ids, list) else -1
                persist_ok = isinstance(ids, list) and 0 < len(ids) <= 12
            except plistlib.InvalidFileException:
                persist_ok = False

        checks = {
            "both_apps_alive": all(alive),
            "all_snapshots_present": all(not m for m in missing.values()),
            "server_saw_both_clients": connects >= 2,
            "persist_valid": persist_ok,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"multi_app_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate, "missing": missing,
            "server_connects": connects, "persist_n": persist_n,
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[multi_app] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[multi_app] 缺快照: {missing}; server 新连接 {connects}; "
              f"persist {persist_n} 个")
        print(f"[multi_app] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        for a in apps:
            if a.poll() is None:
                a.terminate()


if __name__ == "__main__":
    sys.exit(main())
