"""多慢消费者 fanout 门（M48）：同 session N 个不读的 co-viewer，
快 viewer 的饿死上界量化。

M43（单慢消费者）证明 SEND_TIMEOUT 断开后同 session 的其他 viewer
不被永久饿死。但 fanout 是**串行** await：一个 emit 对 N 个 jam 的
host 依次 wait_for 各 5s 才轮到快 viewer F——理论上界 N×SEND_TIMEOUT。
本探针量化这个上界真的有界（且切断后流恢复全速）：

  - F（正常客户端）开 3 个 30000 行目录锅（66MB/viewer 流量，分批
    patch；单锅 22MB 只超出内核缓冲吸收 ~9.5MB，3 锅才保证 jam，
    PITFALLS#22）；
  - F 发 session.pause ×3 锁流（剧本挂第一个 emit 点，建树照跑 ~15s），
    期间 S1/S2/S3（max_queue=2 从不 recv）从容连上并 resume 全部 3 锅
    ——成为 fanout 的 co-viewer。不锁流的话 S 会错过流的开头（建树
    同步段把连接处理挤到 25s 后，只赶上流尾，吞不下足以 jam 的量）；
  - unpause → 洪水开始，S 各自 transport 被灌满后 jam；
  - F 记录每条 patch 的到达时刻：
      * F 必须收满 3 锅到终态 status「共 30000 项」；
      * F 的相邻 patch 最大间隔 ≤ 3×SEND_TIMEOUT + 余量（3 个 jam host
        依次各等满 5s 的理论形状）；
      * F 的 patch seq 全程连续（M48 协议修复的红测：co-viewer resume
        归零 seq 会把在线 F 的帧序号倒退——旧实现此处 FAIL）；
  - server 日志 ≥3 条 "slow consumer cut off"（每个 jam host 一条）；
  - 稳态 RSS（最后一个 cut +5s 之后）波动 < 30MB。

与 M43 的区别：那边是单慢消费者的「饿死 vs 不饿死」；这边是 N 个
慢消费者时快 viewer 的**量化延迟上界**（fanout 串行的固有代价）。

跑法：.venv/bin/python probes/multi_slow_consumer.py
输出：reports/multi_slow_consumer_<ts>.json
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE_MODEL_PORT = 8881
HOST_PORT = 8943
SLOW_ROWS = 30000
SLOW_DIR = f"/tmp/a2ui_multislow_{SLOW_ROWS}"
URL = f"ws://localhost:{HOST_PORT}/a2ui"
N_SLOW = 3
N_SESSIONS = 3           # 3 锅 × 22MB = 66MB/viewer——单锅 22MB 只超出
                         # 缓冲吸收 ~9.5MB，3 锅才能保证 jam（PITFALLS#22）
# 3 个 jam host 各等满 SEND_TIMEOUT(5s) + 建树/调度余量
MAX_GAP_SECS = 3 * 5 + 15


def make_dir(d: str, n: int) -> None:
    os.makedirs(d, exist_ok=True)
    have = len(os.listdir(d))
    for i in range(have, n):
        open(f"{d}/item_{i:05d}.txt", "w").close()


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        body = json.dumps({
            "choices": [{"message": {"content": "fanout 门回答。"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 8},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def rss_mb(pid: int) -> float:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                         capture_output=True, text=True)
    return int(out.stdout.strip() or 0) / 1024.0


def _log_last_cut_at() -> float | None:
    """最后一个 "slow consumer cut off" 的墙钟时刻 + close_timeout 余量
    （fire-and-forget close，abort 到点才释放写缓冲）。锚稳态 RSS 窗口。"""
    import datetime
    last = None
    try:
        for ln in open("logs/multi_slow_consumer_server.log",
                       errors="replace"):
            if "slow consumer cut off" in ln:
                try:
                    last = datetime.datetime.strptime(
                        ln[:23], "%Y-%m-%d %H:%M:%S,%f").timestamp()
                except ValueError:
                    pass
    except OSError:
        pass
    return last + 5.0 if last is not None else None


async def run_probe(srv_pid: int) -> dict:
    import websockets

    rss_samples: list[float] = []
    rss_times: list[float] = []

    async def sample_rss(secs: float) -> None:
        end = time.monotonic() + secs
        while time.monotonic() < end:
            rss_times.append(time.time())
            rss_samples.append(rss_mb(srv_pid))
            await asyncio.sleep(5)

    # F：正常客户端，同连接开 3 锅。收到 3 组 initial+ready 说明 open
    # 都已处理，随即 pause ×3 锁流——剧本建树（同步段 ~5s/锅）照跑，
    # 但第一个 emit 就挂起（M7 pause 语义），等 S 就位后 unpause 放流
    wf = await websockets.connect(URL, max_size=8 << 20)
    for k in range(N_SESSIONS):
        await wf.send(json.dumps({"type": "session.open",
                                  "session_id": f"fan{k}",
                                  "template": "dir_inventory",
                                  "params": {"path": SLOW_DIR}}))
    readies = 0
    while readies < N_SESSIONS:
        f = json.loads(await asyncio.wait_for(wf.recv(), timeout=30))
        if f.get("type") == "session.ready":
            readies += 1
    for k in range(N_SESSIONS):
        await wf.send(json.dumps({"type": "session.pause",
                                  "session_id": f"fan{k}"}))

    # 建树期间 S 从容连上（剧本全挂 pause-wait，事件循环空闲），
    # resume 全部 3 锅（66MB/viewer 流量）后从不 recv（max_queue=2 →
    # TCP 背压）。快照是骨架树（emit 还没放行），整条洪水都在后头
    await asyncio.sleep(20)   # 3 锅建树 ~15s + 握手余量
    slows = []
    join_errors = 0
    for _ in range(N_SLOW):
        try:
            ws = await websockets.connect(URL, max_size=8 << 20,
                                          max_queue=2, open_timeout=15)
        except (asyncio.TimeoutError, TimeoutError, OSError):
            join_errors += 1
            continue
        for k in range(N_SESSIONS):
            await ws.send(json.dumps({"type": "session.resume",
                                      "session_id": f"fan{k}"}))
        slows.append(ws)
    await asyncio.sleep(1)   # 快照握手处理完
    for k in range(N_SESSIONS):
        await wf.send(json.dumps({"type": "session.unpause",
                                  "session_id": f"fan{k}"}))
    t_s = time.monotonic()

    rss_task = asyncio.create_task(sample_rss(70))

    # F：收 3 锅的 patch，各到终态 status「共 N 项」
    patch_times: list[float] = []
    seqs_by_sid: dict[str, list[int]] = {f"fan{k}": [] for k in range(N_SESSIONS)}
    done_sids: set[str] = set()
    try:
        while len(done_sids) < N_SESSIONS:
            f = json.loads(await asyncio.wait_for(wf.recv(), timeout=90))
            sid = f.get("session_id")
            if f.get("type") == "frame.patch" and sid in seqs_by_sid:
                patch_times.append(time.monotonic() - t_s)
                seqs_by_sid[sid].append(f.get("seq", 0))
                for op in f.get("ops", []):
                    if op.get("op") == "replace" \
                            and op["node"].get("type") == "status" \
                            and "共" in op["node"]["props"].get("text", ""):
                        done_sids.add(sid)
    except (asyncio.TimeoutError, TimeoutError):
        pass

    # 收尾：关 F 的 3 锅（S 已被 server 断开或挂着——按 PID 收），停采样
    try:
        for k in range(N_SESSIONS):
            await wf.send(json.dumps({"type": "session.close",
                                      "session_id": f"fan{k}"}))
        await asyncio.wait_for(wf.close(), timeout=3)
    except Exception:  # noqa: BLE001
        pass
    for ws in slows:
        try:
            await asyncio.wait_for(ws.close(), timeout=2)
        except Exception:  # noqa: BLE001
            pass
    await rss_task

    # F 的相邻 patch 最大间隔（饿死上界观测量）
    gaps = [round(b - a, 1) for a, b in zip(patch_times, patch_times[1:])]
    max_gap = max(gaps) if gaps else None
    seq_contig = all(
        seqs == list(range(seqs[0], seqs[0] + len(seqs)))
        for seqs in seqs_by_sid.values() if seqs)

    # 稳态窗口：最后一个 cut +5s（close_timeout abort 释放写缓冲）之后
    resolved_at = _log_last_cut_at()
    steady = ([r for t, r in zip(rss_times, rss_samples) if t >= resolved_at]
              if resolved_at is not None else rss_samples)
    if len(steady) < 3:
        steady = rss_samples[len(rss_samples) // 2:]

    cuts = 0
    try:
        cuts = open("logs/multi_slow_consumer_server.log",
                    errors="replace").read().count("slow consumer cut off")
    except OSError:
        pass

    checks = {
        "fanout_streams_complete": len(done_sids) == N_SESSIONS,
        "f_seq_contiguous": seq_contig and all(seqs_by_sid.values()),
        "slow_viewers_joined": join_errors == 0 and len(slows) == N_SLOW,
        "slow_viewers_all_cut": cuts >= N_SLOW,
        # 饿死现象被观测（gap ≥1s：fanout 确实被 jam 拖住）且被界定
        # （≤ 3×SEND_TIMEOUT + 余量：cut 后流恢复全速）——量化门的
        # 两半，缺一不可
        "starvation_observed_and_bounded": max_gap is not None
                                           and 1.0 <= max_gap <= MAX_GAP_SECS,
        "server_rss_bounded": bool(steady)
                              and (max(steady) - min(steady)) < 30.0,
    }
    return {
        "checks": checks, "pass": all(checks.values()),
        "detail": {
            "n_patches": len(patch_times),
            "done_sids": sorted(done_sids),
            # 修复后应为 1..38 连续；旧实现（resume 归零 seq）呈
            # 1..k 后回卷重放——倒退形状直接可读
            "seqs_by_sid": {s: seqs for s, seqs in seqs_by_sid.items()},
            "join_errors": join_errors,
            "max_gap_s": max_gap,
            "gaps_over_5s": [g for g in gaps if g > 5][:5],
            "cuts": cuts,
            "first_patch_after_s_s": round(patch_times[0], 1)
            if patch_times else None,
            "last_patch_after_s_s": round(patch_times[-1], 1)
            if patch_times else None,
            "rss_samples": [round(r, 1) for r in rss_samples],
            "steady_window": [round(r, 1) for r in steady],
        },
    }


def main() -> int:
    import websockets  # noqa: F401  提前失败
    make_dir(SLOW_DIR, SLOW_ROWS)
    for p in (FAKE_MODEL_PORT, HOST_PORT):
        if subprocess.run(["lsof", f"-tiTCP:{p}"], capture_output=True,
                          text=True).stdout.strip():
            print(f"[mslow] FAIL: 端口 {p} 被占用")
            return 1
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    import threading
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/multi_slow_consumer_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}",
                                "-sTCP:LISTEN"], capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[mslow] FAIL: 隔离 server 没起来")
            return 1
        time.sleep(1)

        result = asyncio.run(run_probe(srv.pid))

        for k, v in result["checks"].items():
            print(f"[mslow] {k}: {'PASS' if v else 'FAIL'}")
        d = result["detail"]
        print(f"[mslow] F 收 {d['n_patches']} 条 patch, "
              f"{len(d['done_sids'])}/{N_SESSIONS} 锅到终态, 最大间隔 "
              f"{d['max_gap_s']}s, cut {d['cuts']} 条, rss "
              f"{min(d['rss_samples']) if d['rss_samples'] else '-'}->"
              f"{max(d['rss_samples']) if d['rss_samples'] else '-'}MB")
        out = Path("reports") / (
            f"multi_slow_consumer_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(f"[mslow] -> {'PASS' if result['pass'] else 'FAIL'} {out}")
        return 0 if result["pass"] else 1
    finally:
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
