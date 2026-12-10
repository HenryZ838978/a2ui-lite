"""无障碍标签静态审计门（M63）。

Renderer.swift 的每个组件 view 分支必须满足其一：
  a) 含 accessibility 修饰符（accessibilityLabel / accessibilityHidden
     / accessibilityElement / accessibilityChildren）；
  b) 分支在 SELF_READ 白名单——纯 Text 输出，VoiceOver 平台默认
     读内容（SwiftUI 保证，加 label 反而丢 style 信息）。

这是源码级静态门：机器无 VoiceOver/无障碍权限（PITFALLS#16），
运行时读屏验证不可行，存在性审计是无人值守下能做的最强口径。

跑法：.venv/bin/python probes/a11y_audit.py
输出：reports/a11y_audit_<ts>.json
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "app/Sources/Renderer.swift"

# 纯 Text 输出分支（VoiceOver 默认读内容，不需要也不应该加 label）
SELF_READ = {"textView", "headingView", "badgeView", "fieldLabel"}

A11Y = ("accessibilityLabel(", "accessibilityHidden(",
        "accessibilityElement(", "accessibilityChildren(")


def sections(text: str) -> dict[str, str]:
    """按 `    private var xxxView: some View {` 切块（到下一个同级块）。"""
    marks = [(m.start(), m.group(1)) for m in re.finditer(
        r"^    private var (\w+): some View \{", text, re.M)]
    out: dict[str, str] = {}
    for i, (pos, name) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        out[name] = text[pos:end]
    return out


def main() -> int:
    text = SRC.read_text()
    blocks = sections(text)
    report: dict = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "n_views": len(blocks), "covered": {}, "missing": []}
    for name, body in blocks.items():
        if name in SELF_READ:
            report["covered"][name] = "self-read"
        elif any(a in body for a in A11Y):
            report["covered"][name] = "modifier"
        else:
            report["missing"].append(name)

    # ApprovalCard（审批卡）：struct 级，同样必须带修饰符
    ap = re.search(r"struct ApprovalCard: View \{.*", text, re.S)
    report["approval_card"] = bool(ap) and any(a in ap.group(0) for a in A11Y)

    checks = {
        "all_views_audited": len(blocks) >= 18,
        "no_missing_branch": not report["missing"],
        "approval_card_labeled": report["approval_card"],
    }
    ok = all(checks.values())
    report["pass"] = ok
    report["checks"] = checks
    out = Path("reports") / f"a11y_audit_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for k, v in checks.items():
        print(f"[a11y] {k:<24} {'PASS' if v else 'FAIL'}")
    if report["missing"]:
        print(f"[a11y] 缺铺设分支: {report['missing']}")
    print(f"views={report['n_views']} covered={len(report['covered'])}")
    print(f"-> {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
