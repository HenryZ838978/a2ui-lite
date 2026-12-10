"""多模板 × App 渲染门（M94）：单 App 同进程三重模板锅。

M93 验了协议级三重模板锅并发——App 维度从未验：单 App 进程里
matrix_nest（宽 × 深 1187 节点树深 31）+ grid_matrix（宽嵌套
1203 节点）+ deep_nest（纯深链 32 层）三树共存 SwiftUI 状态，
详情切换渲染（重树重建）+ 三树共存内存有界。

App 侧：A2UI_MTTEST=1 开三锅 → 依次进详情渲染 + 快照
mt_nm / mt_gm / mt_dn → 切回第一锅再渲染 + 快照 mt_nm2（切换轴）。
快照名即哨兵（旧二进制无此分支必 FAIL 防假门）。

判据：mt_nm 白字 ≥150（M87 口径）/ mt_gm tone ≥3000（M72 口径：
100 cell × 9 徽章首屏可见）/ mt_dn 白字 ≥150（M71 口径）/
mt_nm2 白字 ≥150（切换轴重建成功）+ App 存活 + App RSS 有界。

跑法：.venv/bin/python probes/multi_template_app.py
输出：reports/multi_template_app_<ts>.json
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _fakes  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8980
FAKE_MODEL_PORT = 8899
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_mt"


def count_white(img: Image.Image) -> int:
    p = img.load()
    w, h = img.size
    white = 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = p[x, y]
            if r > 180 and g > 180 and b > 180:   # 深底白字（M71/M87 口径）
                white += 1
    return white


def count_tone(img: Image.Image) -> int:
    p = img.load()
    w, h = img.size
    tone = 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = p[x, y]
            if b > 55 and b > r + 25 and b > g + 18:      # info 蓝（25% 混合）
                tone += 1
            elif g > 55 and g > r + 20 and g > b + 15:    # ok 绿（25% 混合）
                tone += 1
    return tone


def app_checks() -> tuple[bool, dict]:
    d = {}
    for name in ("mt_nm", "mt_gm", "mt_dn", "mt_nm2"):
        f = Path(SNAP_DIR) / f"{name}.png"
        d[f"{name}_present"] = f.exists() and f.stat().st_size > 2000
    checks: dict[str, bool] = {}
    detail: dict = {}
    for name in ("mt_nm", "mt_dn", "mt_nm2"):
        f = Path(SNAP_DIR) / f"{name}.png"
        if d[f"{name}_present"]:
            img = Image.open(f).convert("RGB")
            white = count_white(img)
            detail[f"{name}_white_px"] = white
            checks[f"{name}_rendered"] = white >= 150
        else:
            checks[f"{name}_rendered"] = False
    f = Path(SNAP_DIR) / "mt_gm.png"
    if d["mt_gm_present"]:
        img = Image.open(f).convert("RGB")
        tone = count_tone(img)
        detail["mt_gm_tone_px"] = tone
        checks["mt_gm_rendered"] = tone >= 3000
    else:
        checks["mt_gm_rendered"] = False
    checks.update(d)
    return all(checks.values()), {"checks": checks, "detail": detail}


def rss_mb(pid: int) -> int:
    r = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)],
                       capture_output=True, text=True)
    try:
        return int(r.stdout.strip()) // 1024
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
            _fakes.send_openai(self, "多模板 App 渲染不调模型。",
                               _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_multi_template_app.log", "w")
    srv = subprocess.Popen(
        [str(ROOT / ".venv/bin/python"), "-m", "server"],
        env=dict(os.environ, A2UI_PORT=str(HOST_PORT),
                 A2UI_MODEL_URL=f"http://localhost:{FAKE_MODEL_PORT}"),
        stdout=log, stderr=log, cwd=str(ROOT))
    app = None
    try:
        for _ in range(50):
            r = subprocess.run(["lsof", f"-tiTCP:{HOST_PORT}", "-sTCP:LISTEN"],
                               capture_output=True, text=True)
            if r.stdout.strip():
                break
            time.sleep(0.2)
        else:
            print("[mta] FAIL: 隔离 server 没起来")
            return 1

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_MTTEST="1",
                   A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(25)     # 三锅建树 + 两遍切换渲染 + 四快照余量
        rss = rss_mb(app.pid) if app.poll() is None else 0
        ok_app, appd = app_checks()
        alive = app.poll() is None
    finally:
        if app is not None:
            app.terminate()
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
        fake.shutdown()
        fake.server_close()
        log.close()

    checks = {**appd.get("checks", {}),
              "app_alive": alive,
              "app_rss_bounded": 0 < rss < 800}   # 三树共存（实测校准）
    ok = ok_app and alive
    detail = appd.get("detail", {})
    detail["app_rss_mb"] = rss
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "pass": ok, "checks": checks, "detail": detail}
    out = Path("reports") / f"multi_template_app_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[mta] {k:<24} {'PASS' if v else 'FAIL'}")
    print(f"white nm={detail.get('mt_nm_white_px')} "
          f"nm2={detail.get('mt_nm2_white_px')} "
          f"tone gm={detail.get('mt_gm_tone_px')}, app rss={rss}MB")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
