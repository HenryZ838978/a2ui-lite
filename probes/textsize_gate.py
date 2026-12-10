"""Dynamic Type 字号档位门（M58）：字号只有系统默认一档——真实 App
必备无障碍维度（老花眼/远距离读屏）。macOS SwiftUI 的 dynamicTypeSize
环境对 text style 实测不缩放（最小实验见 AUDIT 2026-12-05 17:50Z），
App 侧用 kf()（text style 基准 pt × 档位系数）手动实现四档缩放。

编排：
  1. 假模型 + 隔离 host（dir_inventory 不碰模型，假模型兜底）。
  2. App A2UI_SIZETEST=1：+1.5s 开 dir_inventory → +5.5 截
     sz1_regular（标准档）→ +7.0 切特大 → +9.0 截 sz2_xlarge →
     +10.0 切回标准 → +12.0 截 sz3_back_regular。

判据：
  1. app_alive；
  2. snapshots_present：三张快照齐全；
  3. text_grows：sz2 文字像素 > sz1 × 1.2（字号真变大——
     特大档的奶油白字形面积明显大于标准档）；
  4. card_grows：sz2 首卡高度比 sz1 高 ≥10px（文字变大卡片撑高，
     text style 布局跟随——判据意图是与 scaleEffect 式假缩放「卡高
     0 增长」分离，0 与 +11px 已是数量级分离，不留 1px 级脆阈值）；
  5. size_toggle_reversible：sz3 文字像素回到 sz1 ±15%（切回生效）；
  6. layout_alive：sz2 内容像素仍存在（特大档没把界面挤没了）。

红形状（旧二进制无 SIZETEST）：不识 env → 无快照 → FAIL。

跑法：.venv/bin/python probes/textsize_gate.py
输出：reports/textsize_gate_<ts>.json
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _fakes

ROOT = Path(__file__).resolve().parent.parent
FAKE_MODEL_PORT = 8898
HOST_PORT = 8963
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_size"


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        _fakes.send_openai(self, "字号测试中的回答。", _fakes.wants_stream(self))

    def log_message(self, *a):
        pass


CARD_BG = (34, 32, 29)   # 白 6% 叠深底
WIN_BG = (20, 18, 15)    # 深主题灶黑


def text_pixels(path: Path) -> int:
    """内容区（tab bar 之上）亮文字像素——字号越大字形面积越大。"""
    from PIL import Image
    img = Image.open(path).convert("RGB")
    p = img.load()
    w, h = img.size
    return sum(1 for y in range(int(h * 0.01), int(h * 0.90))
               for x in range(0, w, 2)
               if sum(p[x, y]) > 380)


def card_height(path: Path) -> int:
    """首卡高度：含卡片底色的行数（连续从内容顶起算的行跨度）。"""
    from PIL import Image
    img = Image.open(path).convert("RGB")
    p = img.load()
    w, h = img.size
    rows = []
    for y in range(0, int(h * 0.5)):
        # 该行有 ≥50 个卡片底色采样点（隔 4 取 1）才算卡片行
        n = sum(1 for x in range(0, w, 4)
                if abs(p[x, y][0] - CARD_BG[0]) <= 2
                and abs(p[x, y][1] - CARD_BG[1]) <= 2
                and abs(p[x, y][2] - CARD_BG[2]) <= 2)
        if n >= 50:
            rows.append(y)
    return (max(rows) - min(rows) + 1) if rows else 0


def main() -> int:
    for p in (FAKE_MODEL_PORT, HOST_PORT):
        if subprocess.run(["lsof", f"-tiTCP:{p}"],
                          capture_output=True, text=True).stdout.strip():
            print(f"[size] FAIL: 端口 {p} 被占用")
            return 1
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/textsize_gate_server.log", "w")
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
            print("[size] FAIL: 隔离 server 没起来")
            return 1

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_SIZETEST="1", A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(14.5)   # App 时间线最晚 12s，留余量

        alive = app.poll() is None
        snaps = {n: Path(SNAP_DIR) / f"{n}.png"
                 for n in ("sz1_regular", "sz2_xlarge", "sz3_back_regular")}
        present = {n: (p.exists() and p.stat().st_size > 2000)
                   for n, p in snaps.items()}

        txt = {n: (text_pixels(p) if present[n] else -1)
               for n, p in snaps.items()}
        ch = {n: (card_height(p) if present[n] else -1)
              for n, p in snaps.items()}

        # 像素判据必须显式要求快照在：缺失时 txt=-1，-1>-1.2 与
        # |−1−(−1)|=0 都是空洞 PASS（M57 theme_gate lum=-1 同款坑）
        ok_px = all(present.values())
        checks = {
            "app_alive": alive,
            "snapshots_present": all(present.values()),
            "text_grows": ok_px and txt["sz2_xlarge"] > txt["sz1_regular"] * 1.2,
            "card_grows": ok_px and ch["sz2_xlarge"] >= ch["sz1_regular"] + 10,
            "size_toggle_reversible": ok_px and (
                abs(txt["sz3_back_regular"] - txt["sz1_regular"])
                <= max(20, txt["sz1_regular"] * 0.15)),
            "layout_alive": ok_px and txt["sz2_xlarge"] >= 100,
        }
        detail = {"text_pixels": txt, "card_height": ch}
        gate = all(checks.values())
        out = Path("reports") / (
            f"textsize_gate_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({"checks": checks, "pass": gate,
                                   "detail": detail},
                                  ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[size] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[size] 文字像素 sz1={txt['sz1_regular']} "
              f"sz2={txt['sz2_xlarge']} sz3={txt['sz3_back_regular']}; "
              f"卡高 sz1={ch['sz1_regular']} sz2={ch['sz2_xlarge']}")
        print(f"[size] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        if app is not None and app.poll() is None:
            app.terminate()
        # SIZETEST 中途被杀时 App 可能留下特大字号持久化——
        # 无条件清掉恢复默认标准档，防污染后续步骤
        subprocess.run(["defaults", "delete", "voxlab.kitchenpass",
                        "a2ui.textsize"], capture_output=True)
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
