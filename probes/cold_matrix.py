"""冷启动 × 重矩阵首帧门（M86）：grid_matrix n=1000 内容就绪。

M17/M21 的 cold_launch 量的是默认模板 dir_inventory 骨架（首帧 initial
中位 <1200ms）；12003 节点重矩阵（M81/M84 证明可建可滚可交互）的冷启动
首内容从未量化：进程 exec → SwiftUI 链接库加载 → 骨架 initial 应用 →
12003 节点大 patch（remove skel_m / add gm / add it_row / replace st_m
done）接收+应用。本门量 proc_to_content_ready_ms（App 自报，onFrameApplied
钩子在 main queue apply 之后取时刻）。

哨兵（防假门，M74/M83 纪律）：
  - sid 哨兵：first_initial_sid 以 tab_grid_matrix 开头（旧二进制无
    A2UI_LAUNCH_TEMPLATE 分支 → 开 dir_inventory → FAIL）
  - template 字段哨兵（同上）
  - content_nodes ≥11000：数树实证 12003 节点级内容真的进了 SwiftUI
    状态（不是骨架 4 节点就报就绪）
  - content_seq == 1：内容 patch 恰是骨架 initial 之后第一帧

冷 server 变体（M21 同款）：每轮起全新隔离 host（:8917，避开 cold_launch
的 :8916），冷 REGISTRY/冷事件循环/本进程首个连接。

跑法：.venv/bin/python probes/cold_matrix.py [热轮数=5；冷变体固定 3 轮]
输出：reports/cold_matrix_<ts>.json
门：热/冷双口径 proc_to_content_ready_ms 中位均 < 3500ms（基线实测热
836ms / 冷 453ms，~4 倍余量；骨架门 1200ms 的余量纪律同源）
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
# 基线实测（M86 校准轮）：热中位 836ms / 冷 server 中位 453ms / 全冷首轮
# ~1300ms。门取热基线 ~4 倍余量（M17 骨架门 269→1200 同源纪律）。
GATE_MS = 3500.0
MIN_NODES = 11000
COLD_PORT = 8917
N = 1000


def one_run(i: int, host_url: str | None = None) -> dict | None:
    out = Path(f"/tmp/a2ui_launch_{i}.json")
    out.unlink(missing_ok=True)
    env_extra = {"A2UI_LAUNCH": "1", "A2UI_LAUNCH_OUT": str(out),
                 "A2UI_LAUNCH_TEMPLATE": "grid_matrix",
                 "A2UI_MATRIX_ROWS": str(N)}
    if host_url:
        env_extra["A2UI_HOST_URL"] = host_url
    env = dict(os.environ, **env_extra)
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(150):                     # 30s 上限（容错口径同 cold_launch）
            if out.exists():
                try:
                    return json.loads(out.read_text())
                except json.JSONDecodeError:
                    pass
            if app.poll() is not None and not out.exists():
                print(f"[cold_matrix] 第 {i} 轮 App 退出而无报告")
                return None
            time.sleep(0.2)
        subprocess.run(["ps", "-o", "stat,etime,rss=", "-p", str(app.pid)])
        print(f"[cold_matrix] 第 {i} 轮超时无报告")
        return None
    finally:
        if app.poll() is None:
            app.terminate()
            try:
                app.wait(timeout=5)
            except subprocess.TimeoutExpired:
                app.kill()


def check(d: dict, tag: str) -> bool:
    """哨兵组：sid / template / content_nodes / content_seq。"""
    ok = True
    if not d.get("first_initial_sid", "").startswith("tab_grid_matrix"):
        print(f"[cold_matrix] FAIL({tag}): 首帧 session 不是 grid_matrix: "
              f"{d.get('first_initial_sid')!r}")
        ok = False
    if d.get("template") != "grid_matrix":
        print(f"[cold_matrix] FAIL({tag}): template 哨兵 "
              f"{d.get('template')!r} != grid_matrix")
        ok = False
    if (d.get("content_nodes") or 0) < MIN_NODES:
        print(f"[cold_matrix] FAIL({tag}): content_nodes "
              f"{d.get('content_nodes')} < {MIN_NODES}")
        ok = False
    if d.get("content_seq") != 1:
        print(f"[cold_matrix] FAIL({tag}): content_seq "
              f"{d.get('content_seq')!r} != 1")
        ok = False
    return ok


def main() -> int:
    # 前置：真 server 在 8900；杀残留测试 App（别影响别的常驻）
    r = subprocess.run(["lsof", "-tiTCP:8900", "-sTCP:LISTEN"],
                       capture_output=True, text=True)
    if not r.stdout.strip():
        print("[cold_matrix] FAIL: 8900 没有 host server（先按运行手册起）")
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
        if not check(d, f"热{i+1}"):
            return 1
        runs.append(d)
        print(f"[cold_matrix] run{i+1}: "
              f"first_applied={d['proc_to_first_applied_ms']:.0f}"
              f" content_ready={d['proc_to_content_ready_ms']:.0f}"
              f" nodes={d['content_nodes']}")
        time.sleep(1)

    med = sorted(r["proc_to_content_ready_ms"] for r in runs)[n // 2]

    # M21 冷 server 变体：3 轮，每轮全新隔离 host
    cold_runs = []
    for i in range(3):
        srv = spawn_cold_server()
        try:
            d = one_run(200 + i,
                        host_url=f"ws://localhost:{COLD_PORT}/a2ui")
        finally:
            srv.terminate()
        if d is None:
            return 1
        if not check(d, f"冷{i+1}"):
            return 1
        cold_runs.append(d)
        print(f"[cold_matrix] cold{i+1}: "
              f"first_applied={d['proc_to_first_applied_ms']:.0f}"
              f" content_ready={d['proc_to_content_ready_ms']:.0f}"
              f" nodes={d['content_nodes']}")
        time.sleep(1)
    cold_med = sorted(r["proc_to_content_ready_ms"]
                      for r in cold_runs)[len(cold_runs) // 2]

    ok = med < GATE_MS and cold_med < GATE_MS
    report = {"runs": runs, "median_proc_to_content_ready_ms": med,
              "cold_runs": cold_runs,
              "cold_median_proc_to_content_ready_ms": cold_med,
              "gate_ms": GATE_MS, "n": N, "pass": ok}
    out = Path("reports") / f"cold_matrix_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(f"[cold_matrix] 热中位 proc→content_ready: {med:.0f}ms; "
          f"冷 server 中位: {cold_med:.0f}ms "
          f"(门 <{GATE_MS:.0f}ms) -> {'PASS' if ok else 'FAIL'}")
    print(f"[cold_matrix] -> {out}")
    return 0 if ok else 1


def spawn_cold_server():
    """全新隔离 host：冷 REGISTRY、冷事件循环、本进程第一个连接。"""
    log = open("logs/cold_matrix_server.log", "w")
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
