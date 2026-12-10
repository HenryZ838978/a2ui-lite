"""冷启动指标门（M17）：App 进程启动 → 第一个 frame.initial 应用。

测量口径（写清方法，PITFALLS#17 纪律）：
  - t_proc：内核 exec 时刻（sysctl kp_proc.p_starttime），不是 main() 第一行——
    包含 dyld 加载 SwiftUI 链接库的全量冷启动成本。
  - 事件时刻由 App 自报（runLaunchTest 写 A2UI_LAUNCH_OUT）：
    did_finish_launching / first_initial_recv（网络回调线程）/
    first_initial_applied（main queue，排在 apply 之后）。
  - 测前清 persistKey + 杀残留测试 App：旧锅 resume 回放的 initial 会让
    首帧口径失真；只测真 server 8900 上的 dir_inventory 骨架（同步发，不等模型）。

跑法：.venv/bin/python probes/cold_launch.py [轮数=5，取中位；冷变体 3 轮]
输出：reports/cold_launch_<ts>.json
门：warm/cold 双口径 proc_to_first_applied_ms 中位均 < 1200ms（基线实测
269ms 中位、全冷首轮 739ms；门留 4 倍余量防系统抖动误报）

M21 冷 server 变体：每轮起全新隔离 host（:8916，冷 REGISTRY/冷事件循环/
本进程首个连接），App 用 A2UI_HOST_URL 指向它。server 在 App 启动前就绪
（探针等 listen），冷增量是 server 侧首连接路径，不含 server 启动等待。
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
GATE_MS = 1200.0
COLD_PORT = 8916


def one_run(i: int, host_url: str | None = None) -> dict | None:
    out = Path(f"/tmp/a2ui_launch_{i}.json")
    out.unlink(missing_ok=True)
    env_extra = {"A2UI_LAUNCH": "1", "A2UI_LAUNCH_OUT": str(out)}
    if host_url:
        env_extra["A2UI_HOST_URL"] = host_url
    env = dict(os.environ, **env_extra)
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(150):                     # 30s 上限（门 1200ms，
            # 只是容错上限：M37 回归 round1 遇过一次 20s 无报告的偶发
            # 抖动，进程活着没退出——多等 10s 比整轮回归报废便宜）
            if out.exists():
                try:
                    return json.loads(out.read_text())
                except json.JSONDecodeError:
                    pass
            if app.poll() is not None and not out.exists():
                print(f"[cold_launch] 第 {i} 轮 App 退出而无报告")
                return None
            time.sleep(0.2)
        # 留诊断：超时时 App 卡在什么状态
        subprocess.run(["ps", "-o", "stat,etime,rss=", "-p", str(app.pid)])
        print(f"[cold_launch] 第 {i} 轮超时无报告")
        return None
    finally:
        if app.poll() is None:
            app.terminate()
            try:
                app.wait(timeout=5)
            except subprocess.TimeoutExpired:
                app.kill()


def main() -> int:
    # 前置：真 server 在 8900；杀残留测试 App（别影响别的常驻）
    r = subprocess.run(["lsof", "-tiTCP:8900", "-sTCP:LISTEN"],
                       capture_output=True, text=True)
    if not r.stdout.strip():
        print("[cold_launch] FAIL: 8900 没有 host server（先按运行手册起）")
        return 1
    subprocess.run(["pkill", "-f", "KitchenPass.app/Contents/MacOS/KitchenPass"],
                   capture_output=True)
    time.sleep(1)

    n = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    runs = []
    for i in range(n):
        d = one_run(i, host_url=None)
        if d is None:
            return 1
        # 首帧必须是本轮新开的那口锅（不是 resume 回放的旧锅）
        if not d.get("first_initial_sid", "").startswith("tab_dir_inventory"):
            print(f"[cold_launch] FAIL: 首帧 session 不是 dir_inventory: "
                  f"{d.get('first_initial_sid')!r}")
            return 1
        runs.append(d)
        print(f"[cold_launch] run{i+1}: launch_ms={d['proc_to_did_launch_ms']:.0f}"
              f" first_initial={d['proc_to_first_initial_ms']:.0f}"
              f" applied={d['proc_to_first_applied_ms']:.0f}")
        time.sleep(1)

    med = sorted(r["proc_to_first_applied_ms"] for r in runs)[n // 2]

    # M21 冷 server 变体：3 轮，每轮全新隔离 host
    cold_runs = []
    for i in range(3):
        srv = spawn_cold_server()
        try:
            d = one_run(100 + i,
                        host_url=f"ws://localhost:{COLD_PORT}/a2ui")
        finally:
            srv.terminate()
        if d is None:
            return 1
        if not d.get("first_initial_sid", "").startswith("tab_dir_inventory"):
            print(f"[cold_launch] FAIL: 冷变体首帧 session 不是 dir_inventory: "
                  f"{d.get('first_initial_sid')!r}")
            return 1
        cold_runs.append(d)
        print(f"[cold_launch] cold{i+1}: launch_ms={d['proc_to_did_launch_ms']:.0f}"
              f" first_initial={d['proc_to_first_initial_ms']:.0f}"
              f" applied={d['proc_to_first_applied_ms']:.0f}")
        time.sleep(1)
    cold_med = sorted(r["proc_to_first_applied_ms"]
                      for r in cold_runs)[len(cold_runs) // 2]

    ok = med < GATE_MS and cold_med < GATE_MS
    report = {"runs": runs, "median_proc_to_first_applied_ms": med,
              "cold_runs": cold_runs,
              "cold_median_proc_to_first_applied_ms": cold_med,
              "gate_ms": GATE_MS, "pass": ok}
    out = Path("reports") / f"cold_launch_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(f"[cold_launch] 热中位 proc→first_applied: {med:.0f}ms; "
          f"冷 server 中位: {cold_med:.0f}ms "
          f"(门 <{GATE_MS:.0f}ms) -> {'PASS' if ok else 'FAIL'}")
    print(f"[cold_launch] -> {out}")
    return 0 if ok else 1


def spawn_cold_server():
    """全新隔离 host：冷 REGISTRY、冷事件循环、本进程第一个连接。"""
    log = open("logs/cold_launch_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(COLD_PORT)),
        stdout=log, stderr=log, cwd=str(ROOT))
    for _ in range(50):
        r = subprocess.run(["lsof", f"-tiTCP:{COLD_PORT}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            return srv
        time.sleep(0.2)
    srv.terminate()
    raise RuntimeError("冷 server 没起来")


if __name__ == "__main__":
    sys.exit(main())
