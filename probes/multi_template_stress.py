"""多模板并发混合负载门（M93）：三重模板锅并发挤同一 server。

M20 验多客户端路由隔离、M22 验重并发混合（2000 行目录 +
model_qa）、M33/M41 验 App + 协议挤同一 server——三重重模板
（matrix_nest 宽 × 深 1187 节点树深 31 + grid_matrix n=500 宽
嵌套 + deep_nest 纯深链树深 33）并发开锅 + 并发交互回写从未验：
三类渲染树爆炸形态同时建树、每次应答 patch 应用引发各自整树
重算，路由 / seq / 树结构互不串扰是并发轴的新形态。

每锅剧本：连接 → open（各自模板/参数）→ 收 initial + patch 至
静默 → 20 交互连发（各自控件名轮换）→ 收满 20 应答 + seq 连续。
判据：三锅树结构完整（锚点 / 树深 / 节点数）+ st 文案计数精确
（代码同剧本推导，不手算——M73 教训）+ 零 error + server
存活 + RSS 有界。

跑法：.venv/bin/python probes/multi_template_stress.py
输出：reports/multi_template_stress_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from proto.a2ui import apply_patch, sanitize_patch  # noqa: E402
import _fakes  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8979
FAKE_MODEL_PORT = 8899
URL = f"ws://localhost:{HOST_PORT}/a2ui"
N_INTERACTS = 20

# 三锅剧本：模板 / 参数 / 控件名 / 档位 / 树判据（锚点+树深）
POTS = [
    {"key": "nm", "template": "matrix_nest", "params": {"n": 20, "d": 29},
     "btn": "btn_bump", "tg": "tg_run", "sel": "sel_step",
     "steps": ["轻", "中", "重"], "st": "st_nm",
     "anchor": "nb_19", "depth": 31, "nodes": 20 * (2 * 29 + 1) + 7},
    {"key": "gm", "template": "grid_matrix", "params": {"n": 500},
     "btn": "btn_bump", "tg": "tg_run", "sel": "sel_step",
     "steps": ["轻", "中", "重"], "st": "st_m",
     # 每 cell = cell 容器 + cl text + ig grid + 9 badge = 12；
     # 外加 root/st_m/it_row 含 3 控件 = 7（实测 6007 纠偏）
     "anchor": "ib_499_8", "depth": 4, "nodes": 500 * 12 + 7},
    {"key": "dn", "template": "deep_nest", "params": {"depth": 32},
     "btn": "btn_tick", "tg": "tg_fold", "sel": "sel_gear",
     "steps": ["浅", "中", "深"], "st": "st_nest",
     "anchor": "leaf", "depth": 33, "nodes": None},   # 不硬数（结构判据）
]


def count_nodes(tree: dict) -> int:
    total = 0
    stack = [tree]
    while stack:
        cur = stack.pop()
        total += 1
        stack.extend(cur.get("children", []))
    return total


def tree_depth(tree: dict) -> int:
    best = 0
    stack = [(tree, 0)]
    while stack:
        cur, d = stack.pop()
        best = max(best, d)
        for c in cur.get("children", []):
            stack.append((c, d + 1))
    return best


def find_node(tree: dict, nid: str) -> dict | None:
    stack = [tree]
    while stack:
        cur = stack.pop()
        if cur.get("id") == nid:
            return cur
        stack.extend(cur.get("children", []))
    return None


def interact_msg(pot: dict, sid: str, i: int) -> dict:
    if i % 3 == 0:
        return {"type": "interaction", "session_id": sid,
                "node_id": pot["btn"], "event": "tap"}
    if i % 3 == 1:
        return {"type": "interaction", "session_id": sid,
                "node_id": pot["tg"], "event": "toggle",
                "value": i % 6 == 1}
    return {"type": "interaction", "session_id": sid,
            "node_id": pot["sel"], "event": "change",
            "value": pot["steps"][i % 9 // 3]}


async def run_pot(pot: dict, idx: int) -> dict:
    """单锅全生命周期：open → 静默建树 → 20 交互 → 收满应答。"""
    sid = f"mts{idx}_{time.strftime('%H%M%S')}"
    checks: dict[str, bool] = {}
    async with websockets.connect(URL, max_size=32 << 20) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": pot["template"],
                                  "params": pot["params"]}))
        tree = None
        seqs: list[int] = []
        errors = 0
        while True:
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(), 10.0))
            except (asyncio.TimeoutError, TimeoutError):
                break
            if f["type"] == "error":
                errors += 1
                continue
            if f["type"] == "frame.initial":
                tree = f["root"]
            elif f["type"] == "frame.patch":
                seqs.append(f["seq"])
                apply_patch(tree, sanitize_patch(f["ops"]), copy_tree=False)

        checks["opened"] = tree is not None
        if tree is None:
            return {"checks": checks, "sid": sid}
        nodes = count_nodes(tree)
        checks["anchor_present"] = find_node(tree, pot["anchor"]) is not None
        checks["tree_depth"] = tree_depth(tree) == pot["depth"]
        if pot["nodes"] is not None:
            checks["tree_nodes_match"] = nodes == pot["nodes"]

        # 并发交互窗口：20 连发（0.03s 间隔）→ 收满 20 应答
        for i in range(N_INTERACTS):
            await ws.send(json.dumps(interact_msg(pot, sid, i)))
            await asyncio.sleep(0.03)
        want = len(seqs) + N_INTERACTS
        contiguous = True
        deadline = asyncio.get_running_loop().time() + 30
        while len(seqs) < want:
            left = deadline - asyncio.get_running_loop().time()
            if left <= 0:
                break
            try:
                f = json.loads(await asyncio.wait_for(ws.recv(), left))
            except (asyncio.TimeoutError, TimeoutError):
                break
            if f["type"] == "error":
                errors += 1
                continue
            if f["type"] == "frame.patch":
                if f["seq"] != seqs[-1] + 1:
                    contiguous = False
                seqs.append(f["seq"])
                apply_patch(tree, sanitize_patch(f["ops"]), copy_tree=False)

    # 期望值：与剧本同公式代码推导（M73 教训——不手算）
    exp_taps = sum(1 for i in range(N_INTERACTS) if i % 3 == 0)
    tg_is = [i for i in range(N_INTERACTS) if i % 3 == 1]
    sel_is = [i for i in range(N_INTERACTS) if i % 3 == 2]
    exp_tg = bool(tg_is[-1] % 6 == 1)
    exp_sel = pot["steps"][sel_is[-1] % 9 // 3]

    st = find_node(tree, pot["st"])
    tg = find_node(tree, pot["tg"])
    sel = find_node(tree, pot["sel"])
    checks["replies_complete"] = len(seqs) >= want
    checks["seq_contiguous"] = contiguous
    checks["zero_error"] = errors == 0
    checks["taps_counted"] = st is not None \
        and f"交互 {exp_taps} 次" in st["props"]["text"]
    checks["ctl_values_echoed"] = tg is not None and sel is not None \
        and tg["props"]["value"] is exp_tg \
        and sel["props"]["value"] == exp_sel
    return {"checks": checks, "sid": sid,
            "detail": {"nodes": nodes, "n_patches": len(seqs),
                       "exp_taps": exp_taps}}


def rss_kb(pid: int) -> int:
    r = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                       capture_output=True, text=True)
    try:
        return int(r.stdout.strip())
    except ValueError:
        return 0


def main() -> int:
    for p in (HOST_PORT, FAKE_MODEL_PORT):
        r = subprocess.run(["lsof", f"-tiTCP:{p}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            subprocess.run(["kill", *r.stdout.split()])
            time.sleep(0.5)

    class FakeModel(BaseHTTPRequestHandler):
        def do_POST(self):   # noqa: N802  http.server 接口
            _fakes.send_openai(self, "多模板并发不调模型。",
                               _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_multi_template_stress.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[mts] FAIL: 隔离 server 没起来")
            return 1

        rss0 = rss_kb(srv.pid)

        async def all_pots():
            # 三锅并发全生命周期（同时开锅 / 同时建树 / 同时交互回写）
            return await asyncio.gather(
                *(run_pot(pot, i) for i, pot in enumerate(POTS)))

        results = asyncio.run(all_pots())
        rss1 = rss_kb(srv.pid)
        alive = srv.poll() is None
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
        fake.shutdown()
        fake.server_close()
        log.close()

    checks: dict[str, bool] = {}
    detail: dict = {"rss_start_mb": round(rss0 / 1024, 1),
                   "rss_end_mb": round(rss1 / 1024, 1)}
    for pot, res in zip(POTS, results):
        for k, v in res["checks"].items():
            checks[f"{pot['key']}_{k}"] = v
        detail[pot["key"]] = res.get("detail", {})
    checks["server_alive"] = alive
    checks["rss_bounded"] = rss1 - rss0 < 300 * 1024   # 三锅建树 <300MB

    ok = all(checks.values())
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "pass": ok, "checks": checks, "detail": detail}
    out = Path("reports") / f"multi_template_stress_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[mts] {k:<26} {'PASS' if v else 'FAIL'}")
    print(f"nodes nm={detail['nm'].get('nodes')} gm={detail['gm'].get('nodes')} "
          f"dn={detail['dn'].get('nodes')}, rss "
          f"{detail['rss_start_mb']}->{detail['rss_end_mb']}MB")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
