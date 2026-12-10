"""sid 撞号自愈门（M43 后续）：双 App 同模板随机撞号，App 必须换号重发。

背景（multi_app 回归 round 2 实测 FAIL 的根因）：openSession 的 sid 随机
空间只有 100...999（900 个值），双实例同模板开锅有 1/900 撞号概率。
第二个 App 的 open 撞上 session_exists 被静默拒绝（.failure 只处理
unknown_session），锅少一口；autotest 44.2s 的 prefix(6) 清理在锅数
≤6 时把活锅全关 → persist 期末被写成空数组（multi_app persist_valid
FAIL）。三处修复（app/）：
  1. sid 随机空间 100000...999999（90 万）；
  2. .failure 对 session_exists 换新号重发（≤2 次），开锅不静默丢失；
  3. autotest 44.2s 清理加 count > 6 护栏（锅数不足时不清）。

本探针把撞号从 1/900 概率变成 100% 确定性：MITM 代理把每个连接的
第一个 session.open 都改写成同一个固定 sid——先到的成功占坑，后到的
必然被拒。判据：重试发生（被拒连接随后又发 open 且 sid 不同）、双 App
快照齐全、52s pauseAll 时两个 App 的 ledger 都在（server 日志两个
不同 tab_ledger_* 被 pause——撞号锅丢失时第二个 App 无锅可暂停）、
persist 期末非空数组。

跑法：.venv/bin/python probes/sid_collision.py [app二进制路径]
（默认 build/KitchenPass.app/Contents/MacOS/KitchenPass；红测时可传
旧版二进制）
输出：reports/sid_collision_<ts>.json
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
FAKE_MODEL_PORT = 8881
HOST_PORT = 8943
PROXY_PORT = 8944
APP = sys.argv[1] if len(sys.argv) > 1 else str(
    ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAPS = ["01_shell", "02_dir_detail", "03_text_detail", "04_model_qa_detail",
         "05_pantry", "07_resumed_pots", "08_approval_l2",
         "09_after_confirm", "10_token_ledger", "11_badge_tab",
         "12_badge_cards"]
FIXED_SID = "collide_probe_fixed"


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        time.sleep(0.25)
        _fakes.send_openai(self, "撞号门的回答。", stream)

    def log_message(self, *a):
        pass


async def mitm(stats: dict) -> None:
    """App→server 方向：每连接第一个 session.open 的 sid 改写成固定值
    （两连接撞同一 sid，后者必被 session_exists 拒）；其余透传。"""
    import websockets

    async def app_side(app_ws):
        opened_first = False
        first_sid = None          # 本连接第一个 open 的原始 sid（被改写前）
        conn_id = stats["conns"] = stats["conns"] + 1
        info = {"reject_at": None, "opens": []}
        stats.setdefault("conn_info", {})[conn_id] = info
        async with websockets.connect(
                f"ws://localhost:{HOST_PORT}/a2ui") as srv_ws:
            async def pump_app_to_srv():
                nonlocal opened_first, first_sid
                async for msg in app_ws:
                    stats["app_to_srv"] += 1
                    m = json.loads(msg)
                    if m.get("type") == "session.open":
                        if not opened_first:
                            opened_first = True
                            first_sid = m.get("session_id")
                            stats["rewrites"] += 1
                            m["session_id"] = FIXED_SID
                            msg = json.dumps(m, ensure_ascii=False)
                        else:
                            # 换号 open（重试或后续正常开锅）：记时间戳——
                            # 重试的判据是被拒后 2s 内又发（正常剧本下一口
                            # 锅最早 5.8s，窗口不重叠）
                            info["opens"].append(
                                (time.monotonic(), m.get("session_id")))
                    await srv_ws.send(msg)

            async def pump_srv_to_app():
                async for msg in srv_ws:
                    stats["srv_to_app"] += 1
                    # server 的 session_exists 错误回的是改写后的 sid——
                    # 改回原始 sid 再转给 App：从 App 视角看就是「我挑的
                    # 号真被占了」（真实场景没有中间改写，App 簿记靠原始 sid）
                    if '"session_exists"' in msg:
                        stats["rejected"] += 1
                        if opened_first and first_sid:
                            m = json.loads(msg)
                            if m.get("detail") == FIXED_SID:
                                m["detail"] = first_sid
                                msg = json.dumps(m, ensure_ascii=False)
                        info["reject_at"] = time.monotonic()
                    await app_ws.send(msg)

            done, pending = await asyncio.wait(
                [asyncio.create_task(pump_app_to_srv()),
                 asyncio.create_task(pump_srv_to_app())],
                return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                try:
                    t.exception()
                except asyncio.CancelledError:
                    pass

    from websockets.asyncio.server import serve
    async with serve(app_side, "127.0.0.1", PROXY_PORT):
        await asyncio.Future()   # 由外层 cancel


def read_persist() -> list:
    import plistlib
    rp = subprocess.run(["defaults", "export", "voxlab.kitchenpass", "-"],
                        capture_output=True)
    if rp.returncode != 0:
        return None
    try:
        dom = plistlib.loads(rp.stdout)
        ids = dom.get("a2ui.session_ids")
        return ids if isinstance(ids, list) else None
    except plistlib.InvalidFileException:
        return None


def main() -> int:
    import websockets  # noqa: F401
    APP_BIN = APP
    for p in (FAKE_MODEL_PORT, HOST_PORT, PROXY_PORT):
        if subprocess.run(["lsof", f"-tiTCP:{p}"], capture_output=True,
                          text=True).stdout.strip():
            print(f"[sidcoll] FAIL: 端口 {p} 被占用")
            return 1

    # 域清零：R=0 确定性（残留 resume 锅会干扰 pause 计数口径）
    subprocess.run(["defaults", "delete", "voxlab.kitchenpass"],
                   capture_output=True)

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/sid_collision_server.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    stats = {"conns": 0, "rewrites": 0, "rejected": 0,
             "app_to_srv": 0, "srv_to_app": 0}
    apps = []
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[sidcoll] FAIL: 隔离 server 没起来")
            return 1
        proxy = threading.Thread(
            target=lambda: asyncio.run(mitm(stats)), daemon=True)
        proxy.start()
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{PROXY_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[sidcoll] FAIL: 代理没起来")
            return 1

        dirs = ["/tmp/a2ui_sidcoll_a", "/tmp/a2ui_sidcoll_b"]
        for d in dirs:
            subprocess.run(["rm", "-rf", d])
            os.makedirs(d)
        for d in dirs:
            env = dict(os.environ, A2UI_AUTOTEST="1", A2UI_SNAPSHOT_DIR=d,
                       A2UI_HOST_URL=f"ws://localhost:{PROXY_PORT}/a2ui")
            apps.append(subprocess.Popen(
                [APP_BIN], env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

        time.sleep(85)   # autotest 时间线最晚 72.5s，留余量

        alive = [a.poll() is None for a in apps]
        missing = {d: [s for s in SNAPS
                       if not (Path(d) / f"{s}.png").exists()
                       or (Path(d) / f"{s}.png").stat().st_size < 2000]
                   for d in dirs}

        # 52s pauseAll：两个 App 的 ledger 都应被 pause（server 日志里
        # 不同的 tab_ledger_* sid）——撞号锅丢失时第二个 App 无锅可暂停
        srv_log = open("logs/sid_collision_server.log",
                       errors="replace").read()
        ledger_paused = {ln.split()[5] for ln in srv_log.splitlines()
                         if " paused" in ln and "tab_ledger_" in ln
                         and len(ln.split()) > 5}

        # 重试证据：任一被拒连接在被拒后 2s 内又发过换号 open（正常剧本
        # 的下一口锅最早 5.8s，窗口不重叠——旧二进制无重试时必然 FAIL；
        # 谁先到 FIXED_SID 坑有 launch 竞态，不锁死是哪一条连接）
        retried = any(
            info.get("reject_at") and any(
                t < info["reject_at"] + 2.0
                for t, _ in info.get("opens", []))
            for info in stats.get("conn_info", {}).values())

        persist = read_persist()
        persist_n = len(persist) if persist is not None else -1

        checks = {
            # 注入对称：两连接的首个 open 都被改写成同一 sid
            "collision_injected": stats["rewrites"] == 2,
            "server_rejected": stats["rejected"] >= 1,
            "retry_after_reject": retried,
            "both_apps_alive": all(alive),
            "all_snapshots_present": all(not m for m in missing.values()),
            "both_ledgers_alive": len(ledger_paused) >= 2,
            "persist_final_nonempty": 0 < persist_n <= 12,
        }
        gate = all(checks.values())
        out = Path("reports") / (
            f"sid_collision_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({
            "checks": checks, "pass": gate, "missing": missing,
            "persist_n": persist_n, "ledger_paused": sorted(ledger_paused),
            "stats": {k: v for k, v in stats.items() if k != "conn_info"},
            "retried_conns": [cid for cid, info
                              in stats.get("conn_info", {}).items()
                              if info.get("reject_at") is not None],
            "app_bin": APP_BIN,
        }, ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[sidcoll] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[sidcoll] 缺快照: {missing}; persist {persist_n} 个; "
              f"ledger 被 pause 的 sid: {sorted(ledger_paused)}")
        print(f"[sidcoll] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        for a in apps:
            if a.poll() is None:
                a.terminate()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
