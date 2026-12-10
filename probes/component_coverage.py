"""组件词汇全覆盖门（M62）。

component_gallery 模板（本地确定性，不碰模型）：grid/list/image/
divider/container 五类组件（M62 盘点：此前零模板产出，App 渲染分支
是死代码）经 patch 增量路径进树。

协议侧：直连隔离 host 断言五类节点存在 + grid cols/list title/
image src + seq 连续 + 零 error。
App 侧：A2UI_GALLERYTEST=1 驱动开锅截屏，AsyncImage 必须真出图——
炉火橙像素 ≥3000 + 奶油白竖线像素 ≥100（占位块是暗灰 card 色，
橙/白双锚把它排除）。快照不存在 → FAIL（防空洞 PASS，M59 教训）。

跑法：.venv/bin/python probes/component_coverage.py
输出：reports/component_coverage_<ts>.json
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

import websockets
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from proto.a2ui import apply_patch, sanitize_patch  # noqa: E402
import _fakes  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HOST_PORT = 8965
FAKE_MODEL_PORT = 8897
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_gallery_snaps"
URL = f"ws://localhost:{HOST_PORT}/a2ui"
FIVE = ("grid", "list", "image", "divider", "container")


def walk(tree: dict):
    yield tree
    for c in tree.get("children", []):
        yield from walk(c)


async def protocol_checks() -> tuple[bool, dict]:
    import asyncio

    sid = f"s_cov_{time.strftime('%H%M%S')}"
    async with websockets.connect(URL) as ws:
        await ws.send(json.dumps({"type": "session.open", "session_id": sid,
                                  "template": "component_gallery",
                                  "params": {}}))
        frames = []
        while True:
            try:
                frames.append(json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=2.0)))
            except (asyncio.TimeoutError, TimeoutError):
                break
    errors = [f for f in frames if f["type"] == "error"]
    inits = [f for f in frames if f["type"] == "frame.initial"]
    checks: dict = {"session_open": bool(inits)}
    if not inits:
        return False, {"checks": checks, "open_errors": errors}
    tree = inits[0]["root"]
    seqs = []
    for f in frames:
        if f["type"] == "frame.patch":
            seqs.append(f["seq"])
            apply_patch(tree, sanitize_patch(f["ops"]), copy_tree=False)
    nodes = {n["id"]: n for n in walk(tree)}
    types = {n["type"] for n in walk(tree)}
    # 五类全覆盖（grid/list/image/divider 经 patch 进树，container 在
    # initial）——sanitize 若拒收哪一类，这里就少一类
    checks["five_types_in_tree"] = all(t in types for t in FIVE)
    checks["grid_cols_children"] = (nodes.get("gr", {}).get("props", {})
                                    .get("cols") == 3
                                    and len(nodes.get("gr", {})
                                            .get("children", [])) == 6)
    checks["list_title"] = nodes.get("ls", {}).get("props", {}).get(
        "title") == "覆盖清单"
    checks["image_src_file"] = str(nodes.get("img", {}).get("props", {})
                                   .get("src", "")).startswith("file://")
    checks["seq_contiguous"] = seqs == list(range(1, len(seqs) + 1))
    checks["zero_error"] = not errors
    checks["png_generated"] = os.path.exists(
        "/tmp/a2ui_gallery.png") and os.path.getsize(
            "/tmp/a2ui_gallery.png") > 500   # 600×200 简单图实测 ~880B
    return all(checks.values()), {"checks": checks, "n_patches": len(seqs)}


def app_checks() -> tuple[bool, dict]:
    """App 侧：AsyncImage 真渲染（橙/白双锚像素判据）。"""
    snaps = Path(SNAP_DIR) / "gallery_full.png"
    present = snaps.exists() and snaps.stat().st_size > 2000
    # 哨兵：旧二进制不识 A2UI_GALLERYTEST → 无快照（M59 教训：没有
    # 哨兵的口径扩展是假门）
    if not present:
        return False, {"snapshot_present": False}
    img = Image.open(snaps).convert("RGB")
    p = img.load()
    fire = 0
    white = 0
    for y in range(0, img.size[1], 2):        # 隔行采样够了
        for x in range(0, img.size[0], 2):
            r, g, b = p[x, y]
            if abs(r - 232) < 40 and abs(g - 132) < 40 and abs(b - 44) < 50:
                fire += 1
            elif r > 225 and g > 218 and b > 200:
                white += 1
    # 采样减半 → 阈值同步减半口径：橙 ≥3000、白 ≥100
    ok = fire >= 3000 and white >= 100
    return ok, {"snapshot_present": True, "fire_px": fire, "white_px": white}


def main() -> int:
    for p in (HOST_PORT, FAKE_MODEL_PORT):
        r = subprocess.run(["lsof", f"-tiTCP:{p}", "-sTCP:LISTEN"],
                           capture_output=True, text=True)
        if r.stdout.strip():
            subprocess.run(["kill", *r.stdout.split()])
            time.sleep(0.5)

    class FakeModel(BaseHTTPRequestHandler):
        def do_POST(self):   # noqa: N802  http.server 接口
            _fakes.send_openai(self, "画廊不调模型。", _fakes.wants_stream(self))

        def log_message(self, *a):  # noqa: N802  静默
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    log = open("logs/host_component_coverage.log", "w")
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
            print("[cov] FAIL: 隔离 server 没起来")
            return 1

        import asyncio
        ok_proto, proto = asyncio.run(protocol_checks())

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_GALLERYTEST="1",
                   A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(12)     # App 时间线：1s 开锅 → patch → 8s 截图，留余量
        ok_app, appd = app_checks()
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

    checks = {**proto["checks"],
              "app_snapshot_present": appd.get("snapshot_present", False),
              "app_asyncimage_rendered": ok_app}
    ok = ok_proto and ok_app
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "pass": ok, "checks": checks,
              "detail": {"n_patches": proto.get("n_patches", 0),
                         "fire_px": appd.get("fire_px", 0),
                         "white_px": appd.get("white_px", 0)}}
    out = Path("reports") / f"component_coverage_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[cov] {k:<28} {'PASS' if v else 'FAIL'}")
    print(f"fire_px={appd.get('fire_px', 0)} white_px={appd.get('white_px', 0)} "
          f"patches={proto.get('n_patches', 0)}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
