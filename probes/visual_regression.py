"""视觉回归门（M14）：autotest 12 张快照的不变量自动检查（像素级）。

快照字节对比太脆（亚灰度噪声/滚动抖动都 DIFF），模型输出的快照天然变化——
改查「结构不变量」，每条判据都对着一个历史真实 bug：
  - 01: tab 选中在灶台（左橙右无）+ 无红点 —— tab 状态机
  - 02: DIR 绿徽章 ≥200px 且 FILE 蓝徽章 ≥500px —— 列表渲染 + tone 区分
  - 05: tab 切到我的（左无右橙）—— M7 后台 timer 合并 bug（05 拍成灶台）的守卫
  - 08↔09: 差异 ≥10% —— M8 flatten bug（确认后审批卡不消失）的守卫
  - 11/12: 红点存在 —— 通知红点
  - 04/07/10: 快照存在且非空

M59 双口径：--appearance light（浅色主题下重跑同一套不变量）与
--textsize 3（特大字号档下重跑）。各加一条哨兵判据证明口径真的生效
（否则旧二进制不识 env 时 12 项照常全过 = 假门）：
  - light：01 右缘背景亮度 >200（深色 ≈18）
  - 特大字号：01 文字像素 ≥280（标准 ≈224 / 特大 ≈451）

跑法：.venv/bin/python probes/visual_regression.py
      [--appearance dark|light] [--textsize 0-3]
输出：reports/visual_<ts>.json（默认）/
      vislight_<ts>.json（浅色）/ vissize_<ts>.json（特大字号）
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parent.parent
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")


def px(img, x0, y0, x1, y1, test) -> int:
    p = img.load()
    return sum(1 for y in range(y0, y1) for x in range(x0, x1) if test(*p[x, y]))


def is_fire(r, g, b):
    return abs(r - 232) < 45 and abs(g - 132) < 45 and abs(b - 44) < 55


def is_red(r, g, b):
    return r > 180 and g < 80 and b < 80


def is_green_badge(r, g, b):
    return g > 60 and g > r + 25 and g > b + 25


def is_blue_badge(r, g, b):
    return b > 60 and b > r + 25 and b > g + 20


def bg_luminance(img) -> float:
    """右缘纯背景竖条的平均亮度（x∈[w-12,w-4]）——与 theme_gate 同口径。"""
    p = img.load()
    w, h = img.size
    vals = [sum(p[x, y]) / 3 for y in range(int(h * 0.3), int(h * 0.7), 3)
            for x in range(w - 12, w - 4, 2)]
    return sum(vals) / len(vals) if vals else -1.0


def text_px(img) -> int:
    """内容区文字像素（01 是灶台 tab：奶白字，亮像素）。"""
    p = img.load()
    w, h = img.size
    return sum(1 for y in range(int(h * 0.012), int(h * 0.13))
               for x in range(0, w, 2) if sum(p[x, y]) > 380)


def run(appearance: str = "dark", textsize: int | None = None) -> int:
    with tempfile.TemporaryDirectory() as td:
        env = dict(os.environ, A2UI_AUTOTEST="1", A2UI_SNAPSHOT_DIR=td)
        # M59：环境覆盖入口（init 赋值不触发 didSet → 不写 defaults，
        # 共享域零污染——比 defaults write + finally delete 干净）
        if appearance != "dark":
            env["A2UI_APPEARANCE"] = appearance
        if textsize is not None:
            env["A2UI_TEXTSIZE"] = str(textsize)
        app = subprocess.Popen([APP], env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        try:
            time.sleep(78)
        finally:
            app.terminate()
        snaps = {p.stem: p for p in Path(td).glob("*.png")}

        checks: dict[str, bool] = {}

        def need(name):
            return Image.open(snaps[name]).convert("RGB") if name in snaps else None

        img = need("01_shell")
        checks["01_no_badge"] = img is not None and px(img, 0, 0, 390, 872, is_red) == 0
        checks["01_tab_left"] = img is not None and px(img, 0, 812, 195, 872, is_fire) >= 100
        checks["01_tab_right_off"] = img is not None and px(img, 195, 812, 390, 872, is_fire) == 0

        # 哨兵：证明口径生效（旧二进制不识 env → 深色/标准 → FAIL）
        if appearance != "dark":
            checks["light_applied"] = img is not None and bg_luminance(img) > 200
        if textsize is not None:
            checks["xlarge_applied"] = img is not None and text_px(img) >= 280

        img = need("02_dir_detail")
        checks["02_dir_green"] = img is not None and px(img, 0, 100, 390, 800, is_green_badge) >= 200
        checks["02_file_blue"] = img is not None and px(img, 0, 100, 390, 800, is_blue_badge) >= 500

        img = need("05_pantry")
        checks["05_tab_switched"] = (img is not None
                                     and px(img, 195, 812, 390, 872, is_fire) >= 100
                                     and px(img, 0, 812, 195, 872, is_fire) == 0)

        a, b = need("08_approval_l2"), need("09_after_confirm")
        if a is not None and b is not None:
            d = ImageChops.difference(a, b)
            hist = d.convert("L").histogram()
            changed = sum(hist[8:]) / (a.size[0] * a.size[1])
            checks["08_09_structure_changed"] = changed >= 0.10
        else:
            checks["08_09_structure_changed"] = False

        img = need("11_badge_tab")
        checks["11_tab_badge"] = img is not None and px(img, 0, 0, 390, 872, is_red) >= 20
        img = need("12_badge_cards")
        checks["12_card_badge"] = img is not None and px(img, 0, 0, 390, 872, is_red) >= 100

        for name in ("04_model_qa_detail", "07_resumed_pots", "10_token_ledger"):
            p = snaps.get(name)
            checks[f"{name}_exists"] = p is not None and p.stat().st_size > 5000

    gate = all(checks.values())
    prefix = "visual_"
    if appearance != "dark":
        prefix = "vislight_"
    elif textsize is not None:
        prefix = "vissize_"
    out = Path("reports") / f"{prefix}{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps({"checks": checks, "pass": gate},
                              ensure_ascii=False, indent=1))
    for k, v in checks.items():
        print(f"[visual] {k}: {'PASS' if v else 'FAIL'}")
    print(f"[visual] -> {'PASS' if gate else 'FAIL'} {out}")
    return 0 if gate else 1


def main() -> int:
    appearance, textsize = "dark", None
    args = sys.argv[1:]
    if "--appearance" in args:
        appearance = args[args.index("--appearance") + 1]
    if "--textsize" in args:
        textsize = int(args[args.index("--textsize") + 1])
    return run(appearance, textsize)


if __name__ == "__main__":
    sys.exit(main())
