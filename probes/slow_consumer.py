"""慢消费者背压门（M43+M45）：客户端连着但不读，server 侧行为实测。

场景：客户端 S 开 1 个 model_qa n=30 锅（先开，握手完成——fanout
饿死测试的靶）+ 3 个大目录锅（~27MB 流量，2 倍于内核缓冲硬上限
client rcv 8MB + server snd 4MB——实测 macOS 自动调优会吞掉单锅 9MB，
洪水必须翻倍才保证 send 被 jam），从此**完全不 recv**（max_queue=2，
收侧队列封顶即 TCP 背压）。这是无人值守长跑里「一个卡死客户端」
的真实形状。jam 饱和后（+10s）S **在挂死的连接上再开一口 qa2**——
M45 红测焦点：on_open 的握手 send 无超时保护时会无限期挂死 drain，
剧本任务根本不起来（M44 回归 round 2 实测：F resume 只拿到骨架，
f_label 空、0 帧）。观测者 F（+13s）resume 两口 qa 锅。

两代红测抓到并修复（server.py）：
  - M43 fanout：串行 await 的一个挂死 host 永久饿死同 session 其他
    viewer。修：host.send 包 wait_for(SEND_TIMEOUT)，超时断开慢消费者
    （必须断连接——只 detach 的话 interaction 会静默丢失）。
  - M45 握手：on_open/on_resume/on_close 的直接 send 同样会挂死——
    挂的是 drain 消息循环（后续交互全冻结），且 on_open 挂在 ready
    上时剧本任务根本没起。修：握手帧走同款超时断开，但剧本任务
    照常起（session 已注册、树继续长、resume 可恢复）。

探针专属 A2UI_SEND_TIMEOUT=15：默认 5s 会在 qa2 开锅（+10s）之前
就把 S 的连接切掉（饱和 ~+2s + 5s = +7s），挡住「jam 期开锅」入口。
测量陷阱（PITFALLS#21/22）：权威树跑在 send 前面（patch_frame 先改
树），快照不能当 fanout 存活证据；内核缓冲自动调优吞小洪水。

跑法：.venv/bin/python probes/slow_consumer.py
输出：reports/slow_consumer_<ts>.json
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

import _fakes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE_MODEL_PORT = 8882
HOST_PORT = 8942
SLOW_ROWS = 30000          # 慢客户端的大目录：~38 批 × 600KB ≈ 22MB 流量
                          # （macOS 内核收发缓冲实测能吞 ~8MB——流量必须
                          #   远超缓冲才能保证 send 真被 jam 住，判据才确定）
SMALL_ROWS = 200           # 窗口期新连接的小目录（快速完成）
SLOW_DIR = f"/tmp/a2ui_slowcons_{SLOW_ROWS}"
SMALL_DIR = f"/tmp/a2ui_slowcons_{SMALL_ROWS}"
STOP_SECS = 45             # 慢客户端停读时长
URL = f"ws://localhost:{HOST_PORT}/a2ui"


def make_dir(d: str, n: int) -> None:
    os.makedirs(d, exist_ok=True)
    have = len(os.listdir(d))
    for i in range(have, n):
        open(f"{d}/item_{i:05d}.txt", "w").close()


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(0.5)   # qa 剧本节拍：6 题 × 0.5s，emit 持续到 F join 之后
        _fakes.send_openai(self, "背压门回答。", stream)

    def log_message(self, *a):
        pass


def rss_mb(pid: int) -> float:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                         capture_output=True, text=True)
    return int(out.stdout.strip() or 0) / 1024.0


def _log_has_cutoff() -> bool:
    """server 日志出现 slow consumer cut off（SEND_TIMEOUT 修复路径）。"""
    try:
        return "slow consumer cut off" in open(
            "logs/slow_consumer_server.log", errors="replace").read()
    except OSError:
        return False


def _log_jam_resolved_at() -> float | None:
    """server 日志里 jam 收场的墙钟时刻：最后一次 "slow consumer cut off"
    加 close_timeout 余量（close 是 fire-and-forget，abort 到点才真正释放
    transport 写缓冲）。稳态 RSS 窗口从这里起算——树建完 + 慢消费者全
    切掉之后，RSS 才没有「合法的增长」可解释。不能锚 "connection
    closed"：探针自己后段的连接（mid/n2/F/S 的 resume）也会关，会把
    锚点拖到采样窗口之外。"""
    import datetime
    last = None
    try:
        for ln in open("logs/slow_consumer_server.log", errors="replace"):
            if "slow consumer cut off" in ln:
                try:
                    last = datetime.datetime.strptime(
                        ln[:23], "%Y-%m-%d %H:%M:%S,%f").timestamp()
                except ValueError:
                    pass
    except OSError:
        pass
    return last + 5.0 if last is not None else None


def count_rows(root: dict) -> int:
    return sum(1 for n in walk(root) if n["type"] == "row")


def walk(n):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


async def send(ws, **msg) -> None:
    await ws.send(json.dumps(msg))


async def model_qa_round(ws, tag: str) -> int:
    """开一个 model_qa n=2，数 OK badge（正常路径健康 = 2）。"""
    await send(ws, type="session.open", session_id=tag,
               template="model_qa", params={"n": 2})
    badges = 0
    try:
        while True:
            f = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
            if f.get("type") == "frame.patch":
                for op in f.get("ops", []):
                    for n in walk(op.get("node") or {}):
                        if (n.get("type") == "badge"
                                and n.get("props", {}).get("text") == "OK"):
                            badges += 1
            if badges >= 2:
                break
    except (asyncio.TimeoutError, TimeoutError):
        pass
    return badges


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

    # --- 基线：正常客户端 N 先跑一轮 model_qa（慢客户端还没登场）
    async with websockets.connect(URL, max_size=8 << 20) as wn:
        baseline_badges = await model_qa_round(wn, "base")

    # --- 慢客户端 S：同一连接开 4 个锅——qa 先开（握手完成、S 进
    # hosts，fanout 饿死测试的靶），随后 3 个大目录（~27MB 洪水，
    # 2 倍于内核缓冲硬上限，保证 send 必被 jam）。从此完全不 recv：
    # 收侧队列 2 帧封顶 → pause_reading → TCP 背压。
    ws_slow = await websockets.connect(URL, max_size=8 << 20, max_queue=2)
    t_stop = time.monotonic()
    await send(ws_slow, type="session.open", session_id="qa",
               template="model_qa", params={"n": 30})
    for k in range(3):
        await send(ws_slow, type="session.open", session_id=f"slow{k}",
                   template="dir_inventory", params={"path": SLOW_DIR})

    rss_task = asyncio.create_task(sample_rss(STOP_SECS + 20))

    # --- +10s：洪水已把 transport 灌饱和（实测 ~+2s），S 仍在连接上
    # （SEND_TIMEOUT=15 的 fanout 断开要 ~+17s 才发生）——在挂死的
    # 连接上再开一口 qa2（M45 红测焦点：握手 send 撞上已暂停的
    # transport 时 on_open 不能挂死 drain、剧本必须起来）。
    await asyncio.sleep(10)
    await send(ws_slow, type="session.open", session_id="qa2",
               template="model_qa", params={"n": 5})

    # --- +13s：观测者 F resume 两口 qa 锅（M43：fanout 饿死；
    # M45：jam 期开的锅剧本要跑起来）。
    await asyncio.sleep(3)
    t_f = time.monotonic()
    f_first_patch_at = None
    wf = await websockets.connect(URL, max_size=8 << 20)
    await send(wf, type="session.resume", session_id="qa")
    snap = json.loads(await asyncio.wait_for(wf.recv(), timeout=10))
    f_label = ""
    if snap.get("type") == "frame.initial":
        for n in walk(snap["root"]):
            if n.get("type") == "progress":
                f_label = n["props"].get("label", "")
    await send(wf, type="session.resume", session_id="qa2")
    f_frames: list[dict] = []
    f2_label = ""
    try:
        # F 最多等 30s；qa 跑完（30/30）后对剩余等待收紧到 10s——
        # 红模式下 qa2 僵死无帧，别把探针拖长
        while True:
            f = json.loads(await asyncio.wait_for(
                wf.recv(),
                timeout=10 if f_label == "30/30" or f2_label else 30))
            f_frames.append(f)
            sid = f.get("session_id")
            if f.get("type") == "frame.patch":
                if f_first_patch_at is None:
                    f_first_patch_at = time.monotonic() - t_f
                for op in f["ops"]:
                    if (op.get("op") == "replace"
                            and op["node"].get("type") == "progress"):
                        if sid == "qa":
                            f_label = op["node"]["props"].get("label", "")
                        elif sid == "qa2":
                            f2_label = op["node"]["props"].get("label", "")
            if f_label == "30/30" and f2_label:
                break
    except (asyncio.TimeoutError, TimeoutError):
        pass

    # --- 慢窗口中段：正常客户端 N 不受影响 + 新连接 N2 正常开锅
    async with websockets.connect(URL, max_size=8 << 20) as wn:
        mid_badges = await model_qa_round(wn, "mid")
    async with websockets.connect(URL, max_size=8 << 20) as wn2:
        await send(wn2, type="session.open", session_id="n2",
                   template="dir_inventory", params={"path": SMALL_DIR})
        n2_done = ""
        try:
            while "共" not in n2_done:
                f = json.loads(await asyncio.wait_for(wn2.recv(), timeout=20))
                if f.get("type") == "frame.patch":
                    for op in f["ops"]:
                        if op.get("op") == "replace":
                            n2_done = op["node"]["props"].get("text", "")
        except (asyncio.TimeoutError, TimeoutError):
            pass

    # --- 停读满 STOP_SECS：S 恢复读。两种自愈路径都算过：
    #   A: 未被断开——保序收到剩余全部帧，status done「共 N 项」；
    #   B: 被 server 断开（SEND_TIMEOUT 演化后）——recv 抛 ConnectionClosed，
    #      重连 session.resume 拿全量快照。
    remaining = STOP_SECS - (time.monotonic() - t_stop)
    if remaining > 0:
        await asyncio.sleep(remaining)
    s_frames: list[dict] = []
    s_path = "A"
    s_errors = 0
    try:
        while True:
            f = json.loads(await asyncio.wait_for(ws_slow.recv(), timeout=30))
            s_frames.append(f)
            if f.get("type") == "error":
                s_errors += 1
            if f.get("type") == "frame.patch":
                for op in f["ops"]:
                    if (op.get("op") == "replace"
                            and op["node"]["type"] == "status"):
                        if "共" in op["node"]["props"].get("text", ""):
                            raise StopIteration
    except StopIteration:
        pass
    except (asyncio.TimeoutError, TimeoutError):
        s_path = "A" if s_frames else "NONE"
    except Exception:
        # server 断开（路径 B）：重连 + resume 拿权威树
        s_path = "B"
        await ws_slow.close()
        ws_slow = await websockets.connect(URL, max_size=8 << 20)
        await send(ws_slow, type="session.resume", session_id="slow0")
        while True:
            f = json.loads(await asyncio.wait_for(ws_slow.recv(), timeout=10))
            s_frames.append(f)
            if f.get("type") == "error":
                s_errors += 1
            if f.get("type") == "frame.initial":
                s_frames[-1]["_rows"] = count_rows(f["root"])
            if f.get("type") == "session.ready":
                break

    await rss_task

    # 收尾：关 F 的连接、S 的连接
    try:
        await send(wf, type="session.close", session_id="qa")
        await asyncio.wait_for(wf.close(), timeout=3)
    except Exception:  # noqa: BLE001
        pass
    try:
        await asyncio.wait_for(ws_slow.close(), timeout=3)
    except Exception:  # noqa: BLE001
        pass

    # --- 判据
    s_done_A = any(
        "共" in (op["node"]["props"].get("text", ""))
        for f in s_frames if f.get("type") == "frame.patch"
        for op in f.get("ops", [])
        if op.get("op") == "replace" and op["node"].get("type") == "status")
    s_rows_B = next((f["_rows"] for f in s_frames if "_rows" in f), None)
    s_seq_ok = True
    sq = [f["seq"] for f in s_frames if f.get("type") == "frame.patch"]
    if s_path == "A" and sq:
        s_seq_ok = sq == sorted(sq)  # 路径 A：严格递增（B 路径快照重置）

    # 稳态窗口：jam 收场（最后一个慢消费者被 SEND_TIMEOUT 切掉、连接
    # abort 释放写缓冲——server 日志墙钟锚定）之后的采样。收场前 RSS
    # 上升是合法的：3 个目录锅 staggered 建树 + 27MB 滞留 transport
    # 写缓冲。红模式下无 cut 行（keepalive ~43s 才断）→ 退化为后半段
    resolved_at = _log_jam_resolved_at()
    steady = ([r for t, r in zip(rss_times, rss_samples) if t >= resolved_at]
              if resolved_at is not None else rss_samples)
    if len(steady) < 3:
        steady = rss_samples[len(rss_samples) // 2:]
    f_first_patch_s = (round(f_first_patch_at, 1)
                       if f_first_patch_at is not None else None)
    checks = {
        "baseline_ok": baseline_badges == 2,
        # jam 铁证：server 日志见 SEND_TIMEOUT 修复路径的 "slow consumer
        # cut off"（区别于 keepalive ping timeout ~43s 的旧兜底——
        # 那条触发太晚且期间 fanout 饿死）
        "slow_consumer_evicted": _log_has_cutoff(),
        # M43：qa 锅的进度被 F 看到终点（30/30），首帧延迟有界
        # （SEND_TIMEOUT 15s + 解除余量；修复前 F 30s 收不到任何 patch）。
        # 快照即已 30/30 的退化角（挂死发生在最后一题的 emit 上）也算过。
        "fanout_no_starvation": f_label == "30/30" and (
            f_first_patch_at is not None and f_first_patch_at <= 27.0
            or not f_frames),  # 退化角：挂死恰在最后一题 emit，快照已满
        # M45：jam 中段在挂死连接上开的 qa2，剧本必须跑起来——
        # F 要看到它的 progress patch（红模式：on_open 挂在握手 send
        # 上，剧本根本不起，F 只拿到骨架）
        "late_open_script_runs": bool(f2_label),
        "normal_client_unaffected": mid_badges == 2,
        "new_connection_ok": "共" in n2_done,
        "slow_recovery_ok": (s_path == "A" and s_done_A) or
                            (s_path == "B" and s_rows_B == SLOW_ROWS),
        "slow_seq_in_order": s_seq_ok,
        "no_error_frames": s_errors == 0,
        # 稳态口径：jam 收场后 RSS 波动 < 30MB（树建完、写缓冲已释放）
        "server_rss_bounded": bool(steady) and (max(steady) - min(steady)) < 30.0,
    }
    return {
        "checks": checks, "pass": all(checks.values()),
        "detail": {
            "slow_path": s_path,
            "slow_frames_after_resume": len(s_frames),
            "slow_rows_from_resume": s_rows_B,
            "f_label_final": f_label,
            "f2_label": f2_label,
            "f_first_patch_s": f_first_patch_s,
            "f_frames_in_window": len(f_frames),
            "baseline_badges": baseline_badges,
            "mid_badges": mid_badges,
            "n2_done": n2_done,
            "rss_samples": [round(r, 1) for r in rss_samples],
            "steady_window": [round(r, 1) for r in steady],
        },
    }


def main() -> int:
    import websockets  # noqa: F401  提前失败（缺库别等到 server 起来）
    make_dir(SLOW_DIR, SLOW_ROWS)
    make_dir(SMALL_DIR, SMALL_ROWS)
    for p in (FAKE_MODEL_PORT, HOST_PORT):
        if subprocess.run(["lsof", f"-tiTCP:{p}"], capture_output=True,
                          text=True).stdout.strip():
            print(f"[slow] FAIL: 端口 {p} 被占用")
            return 1
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/slow_consumer_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}",
                 # 15s：默认 5s 会在 qa2 开锅（+10s）前就把 S 切掉
                 # （饱和 ~+2s + 5s = +7s），挡住「jam 期开锅」入口
                 A2UI_SEND_TIMEOUT="15"),
        stdout=log, stderr=log, cwd=str(ROOT))
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[slow] FAIL: 隔离 server 没起来")
            return 1
        time.sleep(1)

        result = asyncio.run(run_probe(srv.pid))

        checks = result["checks"]
        for k, v in checks.items():
            print(f"[slow] {k}: {'PASS' if v else 'FAIL'}")
        d = result["detail"]
        print(f"[slow] F 看到 qa 进度 {d['f_label_final']}"
              f"（首帧延迟 {d['f_first_patch_s']}s,"
              f" 窗口内 {d['f_frames_in_window']} 帧）, qa2（jam 期开锅）"
              f" {d['f2_label'] or '无帧'}, S 自愈路径"
              f" {d['slow_path']}"
              f"（resume 快照 {d['slow_rows_from_resume']} 行）, rss "
              f"{min(d['rss_samples']) if d['rss_samples'] else '-'}->"
              f"{max(d['rss_samples']) if d['rss_samples'] else '-'}MB")
        out = Path("reports") / (
            f"slow_consumer_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(f"[slow] -> {'PASS' if result['pass'] else 'FAIL'} {out}")
        return 0 if result["pass"] else 1
    finally:
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
