"""深浅双主题门（M57）：App 写死深色（preferredColorScheme(.dark) +
Kitchen 单套深色调色板）——真实 App 必备浅色外观。切换要即时生效
（动态色重解析）且可逆、跨进程持久化（本探针验即时 + 可逆）。

编排：
  1. 假模型 + 隔离 host（dir_inventory 不碰模型，假模型只是兜底）。
  2. App A2UI_THEMETEST=1：+1.5s 开 dir_inventory（内容确定）→
     +5.5 截 th1_dark（默认深色）→ +7.0 切浅色 → +9.0 截
     th2_light → +10.0 切回深 → +12.0 截 th3_back_dark。

判据：
  1. app_alive；
  2. snapshots_present：三张快照齐全；
  3. bg_dark：th1 背景区亮度 < 60（炭黑灶壁）；
  4. bg_light：th2 背景区亮度 > 180（暖纸）——量级分离，动态色真切换；
  5. text_visible_dark：th1 锅卡区亮文字像素 ≥100（奶油白字在深底上）；
  6. text_visible_light：th2 锅卡区暗文字像素 ≥100（深墨字在纸底上）
     ——浅色不是「白屏」，内容真的渲染了；
  7. accent_both：th1/th2 炉火橙像素各 ≥20（品牌色两套主题都在）；
  8. theme_toggle_reversible：th3 背景亮度回 < 60（切回生效，非一次性）。

红形状（旧二进制无 THEMETEST）：不识 env → 无快照 → FAIL。

跑法：.venv/bin/python probes/theme_gate.py
输出：reports/theme_gate_<ts>.json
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
HOST_PORT = 8962
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_theme"


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        stream = _fakes.wants_stream(self)
        _fakes.send_openai(self, "主题测试中的回答。", stream)

    def log_message(self, *a):
        pass


def bg_luminance(path: Path) -> float:
    """右缘竖条（x ∈ [w-12, w-4]）平均亮度——锅卡列表 padding 16，
    这条带只有背景色。返回 0-255 均值。"""
    from PIL import Image
    img = Image.open(path).convert("RGB")
    p = img.load()
    w, h = img.size
    xs = range(w - 12, w - 4)
    ys = range(int(h * 0.15), int(h * 0.85))
    total = sum(p[x, y][0] + p[x, y][1] + p[x, y][2]
                for y in ys for x in xs)
    return total / (len(xs) * len(ys) * 3)


def content_pixels(path: Path) -> tuple[int, int]:
    """锅卡区亮/暗文字像素——(亮像素数, 暗像素数)。深主题文字=奶油白
    （亮），浅主题文字=深墨（暗）。卡片在内容区最顶部（macOS 的
    NavigationStack 标题融入窗口 chrome，列表从 y≈12/872 起排，
    首卡高约 78px——区域取 1.2%-13%）。"""
    from PIL import Image
    img = Image.open(path).convert("RGB")
    p = img.load()
    w, h = img.size
    bright = dark = 0
    for y in range(int(h * 0.012), int(h * 0.13)):
        for x in range(0, w, 2):
            r, g, b = p[x, y]
            if r + g + b > 380:
                bright += 1
            elif r + g + b < 240:
                dark += 1
    return bright, dark


def fire_pixels(path: Path) -> int:
    """炉火橙（Kitchen.fire ≈ 232,132,44）像素数。"""
    from PIL import Image
    img = Image.open(path).convert("RGB")
    p = img.load()
    w, h = img.size
    return sum(1 for y in range(0, h, 2) for x in range(0, w, 2)
               if p[x, y][0] > 195 and 90 < p[x, y][1] < 180 and p[x, y][2] < 90)


def main() -> int:
    for p in (FAKE_MODEL_PORT, HOST_PORT):
        if subprocess.run(["lsof", f"-tiTCP:{p}"],
                          capture_output=True, text=True).stdout.strip():
            print(f"[theme] FAIL: 端口 {p} 被占用")
            return 1
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_MODEL_PORT), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    log = open("logs/theme_gate_server.log", "w")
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
            print("[theme] FAIL: 隔离 server 没起来")
            return 1

        subprocess.run(["rm", "-rf", SNAP_DIR])
        os.makedirs(SNAP_DIR)
        env = dict(os.environ, A2UI_THEMETEST="1", A2UI_SNAPSHOT_DIR=SNAP_DIR,
                   A2UI_HOST_URL=f"ws://localhost:{HOST_PORT}/a2ui")
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(14.5)   # App 时间线最晚 12s，留余量

        alive = app.poll() is None
        snaps = {n: Path(SNAP_DIR) / f"{n}.png"
                 for n in ("th1_dark", "th2_light", "th3_back_dark")}
        present = {n: (p.exists() and p.stat().st_size > 2000)
                   for n, p in snaps.items()}

        lum = {n: (bg_luminance(p) if present[n] else -1)
               for n, p in snaps.items()}
        b1, d1 = content_pixels(snaps["th1_dark"]) if present["th1_dark"] else (-1, -1)
        b2, d2 = content_pixels(snaps["th2_light"]) if present["th2_light"] else (-1, -1)
        fire = {n: (fire_pixels(p) if present[n] else -1)
                for n, p in snaps.items()}

        checks = {
            "app_alive": alive,
            "snapshots_present": all(present.values()),
            # lum 缺快照时是 -1：必须显式拒掉（-1<60 会空洞 PASS）
            "bg_dark": 0 <= lum["th1_dark"] < 60,
            "bg_light": lum["th2_light"] > 180,
            "text_visible_dark": b1 >= 100,
            "text_visible_light": d2 >= 100,
            "accent_both": fire["th1_dark"] >= 20 and fire["th2_light"] >= 20,
            "theme_toggle_reversible": 0 <= lum["th3_back_dark"] < 60,
        }
        detail = {"bg_luminance": lum,
                  "th1_bright_dark": b1, "th2_darktext": d2,
                  "fire_pixels": fire}
        gate = all(checks.values())
        out = Path("reports") / (
            f"theme_gate_{time.strftime('%Y%m%d_%H%M%S')}.json")
        out.write_text(json.dumps({"checks": checks, "pass": gate,
                                   "detail": detail},
                                  ensure_ascii=False, indent=1))
        for k, v in checks.items():
            print(f"[theme] {k}: {'PASS' if v else 'FAIL'}")
        print(f"[theme] 背景亮度 th1={lum['th1_dark']:.0f} "
              f"th2={lum['th2_light']:.0f} th3={lum['th3_back_dark']:.0f}; "
              f"亮字(th1)={b1} 暗字(th2)={d2}; "
              f"fire th1={fire['th1_dark']} th2={fire['th2_light']}")
        print(f"[theme] -> {'PASS' if gate else 'FAIL'} {out}")
        return 0 if gate else 1
    finally:
        if app is not None and app.poll() is None:
            app.terminate()
        # THEMETEST 中途被杀时 App 可能留下浅色持久化，后续步骤的 App
        # 会以浅色启动、visual_regression 基准全错——无条件清掉恢复默认深色
        subprocess.run(["defaults", "delete", "voxlab.kitchenpass",
                        "a2ui.appearance"], capture_output=True)
        srv.terminate()
        fake.shutdown()
        fake.server_close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
