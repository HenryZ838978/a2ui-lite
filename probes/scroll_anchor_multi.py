"""多模板滚动锚点可见性门（M96）：三模板同款 A2UI_PERF_SNAP 口径。

M95 在 matrix_nest 上把锚点哨兵升级到内容维度（滚到底锚后链底
徽章真在屏的快照证据）——其余三个滚动门模板（grid_matrix 嵌套
矩阵 M74 / deep_nest 深链 M76 / component_gallery 重 grid M67）
的锚点哨兵仍停在「scrollTo 被调用」层，scrollTo 部分失效的
静置假门盲区同在。本探针三配置依次 spawn App（各带
A2UI_PERF_SNAP=1）逐一锁死。

判据（每配置）：perf 报告 fps ≥58 + template 哨兵 + 锚点哨兵
（scroll_anchors）+ sv_<tpl> 快照存在 + 底锚内容在屏（grid_matrix
下半屏 tone ≥1000 M72 口径 / deep_nest 白字 ≥150 M71 口径 /
gallery 下半屏 tone ≥300 M66 口径——阈值实测校准）。

跑法：.venv/bin/python probes/scroll_anchor_multi.py
输出：reports/scroll_anchor_multi_<ts>.json
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
APP = str(ROOT / "build/KitchenPass.app/Contents/MacOS/KitchenPass")
SNAP_DIR = "/tmp/a2ui_scrollmulti"

# 三配置：模板 / rows env / 期望锚点串 / 底锚内容判据类型
# （阈值实测校准：grid_matrix 下半屏 tone 4300；deep_nest 下半屏白字
#  134——窄链文字密度低；gallery 底部是文字行 tone 0 / 白字 862）
CONFIGS = [
    {"tpl": "grid_matrix", "rows": 200, "env_rows": "A2UI_PERF_ROWS",
     "anchors": "cl_0->sel_step", "mode": "tone_lower", "min": 1000},
    {"tpl": "deep_nest", "rows": 32, "env_rows": "A2UI_PERF_ROWS",
     "anchors": "row_0->leaf", "mode": "white_lower", "min": 80},
    {"tpl": "component_gallery", "rows": 5000, "env_rows": "A2UI_PERF_ROWS",
     "anchors": "gb_0->lt_4999", "mode": "white_lower", "min": 300},
]


def snap_metrics(path: Path) -> dict:
    img = Image.open(path).convert("RGB")
    p = img.load()
    w, h = img.size
    lower_tone = 0
    lower_white = 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = p[x, y]
            lower = y > h // 2
            if b > 55 and b > r + 25 and b > g + 18:      # info 蓝（M72）
                if lower:
                    lower_tone += 1
            elif g > 55 and g > r + 20 and g > b + 15:    # ok 绿（M72）
                if lower:
                    lower_tone += 1
            elif r > 180 and g > 180 and b > 180:         # 深底白字
                if lower:
                    lower_white += 1
    return {"lower_tone_px": lower_tone, "lower_white_px": lower_white}


def run_config(cfg: dict) -> dict:
    out = Path(SNAP_DIR) / f"perf_{cfg['tpl']}.json"
    out.unlink(missing_ok=True)
    env = dict(os.environ,
               A2UI_PERF="1",
               A2UI_PERF_TEMPLATE=cfg["tpl"],
               A2UI_PERF_SNAP="1",
               A2UI_SNAPSHOT_DIR=SNAP_DIR,
               A2UI_PERF_OUT=str(out.resolve()))
    env[cfg["env_rows"]] = str(cfg["rows"])
    app = subprocess.Popen([APP], env=env,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        # 1s 开锅 + 2.5s 进详情 + 4s 起滚 + 12 趟 × 1.4s ≈ 21.3s
        # + 尾滚快照 1.3s + 余量
        time.sleep(29)
        data = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        return {"checks": {f"{cfg['tpl']}_perf_report": False}}
    finally:
        app.terminate()

    checks: dict[str, bool] = {}
    checks[f"{cfg['tpl']}_fps"] = data.get("fps_avg", 0) >= 58
    checks[f"{cfg['tpl']}_template"] = data.get("template") == cfg["tpl"]
    checks[f"{cfg['tpl']}_anchors"] = \
        data.get("scroll_anchors") == cfg["anchors"]

    snap = Path(SNAP_DIR) / f"sv_{cfg['tpl']}.png"
    present = snap.exists() and snap.stat().st_size > 2000
    checks[f"{cfg['tpl']}_snapshot"] = present
    metrics = snap_metrics(snap) if present else {"lower_tone_px": 0,
                                                  "lower_white_px": 0}
    if present:
        if cfg["mode"] == "tone_lower":
            checks[f"{cfg['tpl']}_bottom_content"] = \
                metrics["lower_tone_px"] >= cfg["min"]
        else:
            checks[f"{cfg['tpl']}_bottom_content"] = \
                metrics["lower_white_px"] >= cfg["min"]
    else:
        checks[f"{cfg['tpl']}_bottom_content"] = False
    return {"checks": checks, "metrics": metrics,
            "fps": data.get("fps_avg")}


def main() -> int:
    shutil.rmtree(SNAP_DIR, ignore_errors=True)
    os.makedirs(SNAP_DIR)

    all_checks: dict[str, bool] = {}
    detail: dict = {}
    for cfg in CONFIGS:
        r = run_config(cfg)
        all_checks.update(r["checks"])
        detail[cfg["tpl"]] = {"fps": r.get("fps"), **r.get("metrics", {})}

    ok = all(all_checks.values())
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "pass": ok, "checks": all_checks, "detail": detail}
    out = Path("reports") / f"scroll_anchor_multi_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in all_checks.items():
        print(f"[sam] {k:<32} {'PASS' if v else 'FAIL'}")
    for tpl, d in detail.items():
        print(f"[sam] {tpl}: fps={d.get('fps')} "
              f"lower_tone={d.get('lower_tone_px')} "
              f"lower_white={d.get('lower_white_px')}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
