"""全量回归编排器：GOAL 要求「连续 3 次全量回归通过」才算 GOAL REACHED。

一轮包含：
  1. pytest proto/ server/
  2. probes/run_gates.py           （G1 单 initial / G3 patch p95 / G4 交互 / G5 网络）
  3. probes/probe_incremental.py   （增量门）
  4. probes/probe_reflow.py        （重排门）
  5. probes/token_ledger.py        （token 账本门）
  6. probes/probe_cloud_audit.py   （云审计门）
  7. probes/approval_probe.py      （审批 L0-L3 + move 重排门）
  8. probes/resume_probe.py        （session 恢复门）
  9. App 帧率门（A2UI_PERF=1 实测 fps_scroll.json）

跑法：.venv/bin/python probes/regression.py [轮数，默认 3]
输出：reports/regression_<ts>.json（逐轮逐门结果）
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

Rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 3
PY = str(Path(".venv/bin/python").absolute())   # 不用 resolve()：会穿透 venv 符号链接
APP = "build/KitchenPass.app/Contents/MacOS/KitchenPass"


def sh(cmd: list[str], timeout: int = 300) -> tuple[bool, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, (r.stdout + r.stderr)[-2000:]
    except subprocess.TimeoutExpired:
        return False, "timeout"


def fps_gate() -> tuple[bool, dict]:
    """App 实测：长列表程序化滚动，读 fps_scroll.json。"""
    out = Path("reports/fps_scroll.json")
    out.unlink(missing_ok=True)
    import os
    env = dict(os.environ, A2UI_PERF="1", A2UI_PERF_OUT=str(out.resolve()))
    try:
        app = subprocess.Popen([APP], env=env,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    except OSError as e:
        return False, {"error": str(e)}
    time.sleep(16)
    app.terminate()
    try:
        data = json.loads(out.read_text())
    except (OSError, json.JSONDecodeError):
        return False, {"error": "no fps report"}
    return bool(data.get("gate_fps_ge_58_avg")), data


def main() -> int:
    results = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "rounds": []}
    all_ok = True
    for i in range(Rounds):
        rd: dict = {"round": i + 1, "start": time.strftime("%H:%M:%S")}
        steps = [
            ("pytest", [PY, "-m", "pytest", "proto/", "server/", "-q"], 120),
            ("gates", [PY, "probes/run_gates.py"], 180),
            ("incremental", [PY, "probes/probe_incremental.py"], 180),
            ("reflow", [PY, "probes/probe_reflow.py"], 180),
            ("token_ledger", [PY, "probes/token_ledger.py"], 300),
            ("cloud_audit", [PY, "probes/probe_cloud_audit.py"], 300),
            ("approval", [PY, "probes/approval_probe.py"], 180),
            ("resume", [PY, "probes/resume_probe.py"], 180),
            ("pause", [PY, "probes/pause_probe.py"], 240),
            ("fps_5000", [PY, "probes/fps_5000.py"], 240),
            # M9 混合丝滑门：5000 行滚动进行中 unpause 收 6×800 行 patch
            ("fps_mixed", [PY, "probes/fps_mixed.py"], 240),
            # M10 seq 防护：过期 patch 丢弃、缺帧 resume 自愈
            ("seq_guard", [PY, "probes/seq_guard.py"], 60),
            # M11 长跑内存门：反复开/用/关锅 soak，RSS 增长 <60MB（回归用 180s 版）
            ("soak", [PY, "probes/soak_probe.py", "180"], 300),
            # M14 视觉回归：快照结构不变量（tab 切换/审批卡消失/红点/tone）
            ("visual", [PY, "probes/visual_regression.py"], 180),
            # M59 双口径：浅色主题 / 特大字号档下重跑同一套不变量
            # + 哨兵（证明口径生效，防旧二进制假门）
            ("visual_light", [PY, "probes/visual_regression.py",
                              "--appearance", "light"], 180),
            ("visual_xlarge", [PY, "probes/visual_regression.py",
                              "--textsize", "3"], 180),
            # M16 模型端点故障演练：骨架先行+降级 error 状态+App 不断流
            ("model_outage", [PY, "probes/model_outage.py"], 120),
            # M17 冷启动指标：进程启动→首帧 initial 应用，中位 <1200ms
            ("cold_launch", [PY, "probes/cold_launch.py", "5"], 240),
            # M18 流式中途挂模型：前 2 题内容保留、挂掉的题 ERR badge、
            # 后续题继续问、seq 连续、0 error 帧
            ("midstream_outage", [PY, "probes/midstream_outage.py"], 120),
            # M19 慢/挂死模型：TTFT 5s 骨架先行；挂死端点 A2UI_MODEL_TIMEOUT=3
            # 窗口内降级 ERR（不是挂默认 120s）
            ("slow_model", [PY, "probes/slow_model.py"], 240),
            # M20 多客户端并发：双连接路由隔离、sid 冲突拒绝（session_exists）、
            # 关一边不伤另一边
            ("concurrent_clients", [PY, "probes/concurrent_clients.py"], 120),
            # M22 更重并发：4 客户端 × 2 session（2000 行目录 + model_qa）
            # 混合负载，8 并发 session 路由/seq/RSS 门
            ("heavy_concurrency", [PY, "probes/heavy_concurrency.py"], 180),
            # M23 App 级双实例：两个 KitchenPass autotest 同连 live 8900，
            # 快照完整性 + persist 合法性 + 双进程存活
            ("multi_app", [PY, "probes/multi_app.py"], 180),
            # M24 规模门：10000 行目录（13 帧分批，30004 节点）fps + apply p95
            ("fps_10000", [PY, "probes/fps_5000.py", "10000"], 240),
            # M65：特大字号 × 10000 行——性能矩阵最重组合（kf() 字体
            # × 30004 节点），textsize 哨兵同 M60
            ("fps_xlarge_10000", [PY, "probes/fps_5000.py", "10000", "3"],
             300),
            # M60：特大字号档下的 5000 行滚动门——kf() 自定义字体
            # （M58）的布局开销在特大档下量化 + textsize 哨兵防假门
            ("fps_xlarge", [PY, "probes/fps_5000.py", "5000", "3"], 240),
            # M25 断连风暴：3 session × 6 轮换连接交接，resume 回放权威树
            # + 新 seq 空间 + 终态完整
            ("reconnect_storm", [PY, "probes/reconnect_storm.py"], 120),
            # M26 恶意/畸形消息：坏 JSON/非 dict/未知 type/坏 payload
            # /超长 sid/2MB 大包——坏消息只丢自己不断连接
            ("malformed_input", [PY, "probes/malformed_input.py"], 120),
            # M27 intent fuzz：模型畸形输出解析永不崩（属性级 177 例 +
            # 端到端 8 场景 text_summary 不断流）
            ("intent_fuzz", [PY, "probes/intent_fuzz.py"], 120),
            # M28 App 侧坏帧容错：MITM 代理注入 5 类坏帧，App 存活 +
            # 快照齐全
            ("app_bad_frames", [PY, "probes/app_bad_frames.py"], 180),
            # M29 App 侧坏 patch ops：MITM 改写保 seq 换坏 ops（7 类），
            # apply 层 guard+continue + Renderer default 兜底实测
            ("app_bad_patches", [PY, "probes/app_bad_patches.py"], 180),
            # M30 ledger 真模型漂移：8 轮 text_summary 后账本 calls 精确
            # +1/轮、tokens 单调、errors 不增（live 8900 + 8800）
            ("ledger_drift", [PY, "probes/ledger_drift.py"], 300),
            # M31→M46 REGISTRY CAP 准入门：满 cap 新 open 拒 server_busy
            # （A2UI_REGISTRY_CAP=12 小 cap 确定性验证）+ 腾位回填
            ("registry_cap", [PY, "probes/registry_cap.py"], 240),
            # M32 双实例长 soak（回归用 240s 版；独立 600s 已验证）
            ("dual_soak", [PY, "probes/dual_soak.py", "240"], 300),
            # M33 混合压力：App 10000 行滚动 + 4 连接 × 2 session
            # 协议负载同挂一个 server
            ("mixed_stress", [PY, "probes/mixed_stress.py"], 180),
            # M34 DETACH TTL 过期回收：短 TTL 下 TTL 内 resume 活、
            # 过期后 unknown_session 不复活僵尸
            ("detach_ttl", [PY, "probes/detach_ttl.py"], 240),
            # M35 server 进程消失再回来：App 存活、重连、恢复开锅
            # （registry 增长）、RSS 有界
            ("app_server_restart", [PY, "probes/app_server_restart.py"], 240),
            # M36 App 进程 kill -9 后重启：persist 的 sid 跨进程传递、
            # 全部 resume、server 回放权威树、SOAK 继续
            ("app_kill_restart", [PY, "probes/app_kill_restart.py"], 240),
            # M37 模型进程 kill 再回来：死前锅完成/死窗口降级/回来后
            # 恢复，host 同进程全程活（真模型第二实例 :8801）
            ("model_restart", [PY, "probes/model_restart.py"], 480),
            # M38 交互风暴：单连接 200 连发交互 seq 连续 + 账本零漂移
            # + pause 穿透 20 交互实测
            ("interaction_storm", [PY, "probes/interaction_storm.py"], 180),
            # M39 全链三方齐死：App+host+模型同时 kill，逆序重启后
            # App 重连 + 旧 sid 被拒清理 + SOAK 新锅真模型完成
            ("total_blackout", [PY, "probes/total_blackout.py"], 480),
            # M40 outbox 溢出：断连 60 条排队 cap 50 FIFO 丢最旧，
            # 重连重放连续后缀 + 锚点 resume 回放
            ("outbox_overflow", [PY, "probes/outbox_overflow.py"], 240),
            # M41 双 App 混合压力：10000+5000 行双 App 重滚动 +
            # 2×2 协议负载挤同一 server
            ("dual_app_stress", [PY, "probes/dual_app_stress.py"], 240),
            # M42 混沌 soak：5 分钟内拔线/App kill/host 重启/模型重启
            # 轮流注入，稳定窗口新锅完整生命周期
            ("chaos_soak", [PY, "probes/chaos_soak.py"], 540),
            # M43：慢消费者背压——S 停读 27MB 洪水 jam 住 fanout，
            # SEND_TIMEOUT 断开自愈，F 不被饿死
            ("slow_consumer", [PY, "probes/slow_consumer.py"], 240),
            # M44：sid 撞号自愈——MITM 把双 App 首个 open 改写成同一
            # sid 强制撞号，换号重发 + persist 期末非空
            ("sid_collision", [PY, "probes/sid_collision.py"], 240),
            # M48：多慢消费者 fanout 量化门——3 个不读的 co-viewer
            # resume 3 锅（66MB/viewer），F 的饿死上界 ≤ N×SEND_TIMEOUT；
            # 附带 M48 协议修复红测（co-viewer resume 不得倒退在线
            # viewer 的 seq 空间）
            ("multi_slow_consumer", [PY, "probes/multi_slow_consumer.py"],
             300),
            # M49：模型流式渐进 patch——SSE delta + 截断 JSON 元素完成
            # 边界提取，text_summary 要点逐条出现/结论打字机生长；
            # 真模型下首内容 patch ≈1s（旧一次性路径 5.3s 憋尾）
            ("stream_progressive", [PY, "probes/stream_progressive.py"],
             180),
            # M50：model_qa 流式打字机 + 停止键 delta 粒度打断——
            # atxt 渐进 replace、流中停止亚秒生效（旧题级打断等整题）
            ("qa_stream_stop", [PY, "probes/qa_stream_stop.py"], 120),
            # M51：多模型端点故障切换——A2UI_MODEL_URL 逗号多端点，
            # 主挂切备/主复活回切/全挂降级/复活自愈 7 锅剧情
            ("model_failover", [PY, "probes/model_failover.py"], 180),
            # M52：模型端点后台健康探针——主复活后静默期（0 流量）
            # 探活攒证据自动回切
            ("model_health", [PY, "probes/model_health.py"], 120),
            # M53：WS 握手 Origin 信任边界——无 Origin（App 形状）/
            # 本机页面放行，外部 Origin 403（防 CSWSH 恶意网页直连）
            ("origin_gate", [PY, "probes/origin_gate.py"], 60),
            # M54：App 断线重连横幅——MITM 拔线窗口内横幅可见，
            # 恢复后消失、锅卡内容存活
            ("banner_gate", [PY, "probes/banner_gate.py"], 60),
            # M55：开锅被拒反馈 toast——registry 满被拒不再静默，
            # 底部红 toast 3s 自动消失
            ("reject_gate", [PY, "probes/reject_gate.py"], 60),
            # M56：模型链路可观测——failover/回切/探活计数进账本，
            # 切换对用户不再是黑盒
            ("ledger_failover", [PY, "probes/ledger_failover.py"], 60),
            # M57：深浅双主题——切换即时生效可逆，两套主题文字都可见
            ("theme_gate", [PY, "probes/theme_gate.py"], 60),
            # M58：Dynamic Type 字号档位——text style 按档位自动缩放，
            # 切换可逆、特大档布局不死
            ("textsize_gate", [PY, "probes/textsize_gate.py"], 60),
            # M61：交互控件全回路——toggle/slider/select/text_field/button
            # 五控件逐个交互，server 应答回显 + seq 连续 + 零 error
            ("control_roundtrip", [PY, "probes/control_roundtrip.py"], 120),
            # M62：组件词汇全覆盖——grid/list/image/divider/container
            # 五类此前零产出的组件经 patch 进树 + App AsyncImage 真渲染
            # （橙/白像素双锚，快照哨兵防假门）
            ("component_coverage", [PY, "probes/component_coverage.py"], 120),
            # M63：无障碍标签静态审计——Renderer 18 分支 + ApprovalCard
            # 每块必须有 accessibility 修饰符（纯 Text 分支白名单自读）
            ("a11y_audit", [PY, "probes/a11y_audit.py"], 60),
            # M64：多会话控件状态隔离——3 个 control_panel 会话交叉
            # 交互，树状态互不串扰 + seq 各自连续 + 零 error
            ("control_isolation", [PY, "probes/control_isolation.py"], 120),
            # M66：重 grid 门槛——component_gallery n=500（500 徽章×3 列
            # + 500 行），非 lazy gridView 全量建视图 + App tone 色块锚
            ("gallery_heavy", [PY, "probes/gallery_heavy.py"], 180),
            # M67：重 grid 滚动帧率——component_gallery n=5000 全量建
            # 视图后程序化滚动 ≥58fps + template 哨兵 + apply p95
            ("fps_gallery", [PY, "probes/fps_gallery.py"], 180),
            # M68：特大字号 × 重 grid——性能矩阵补 gallery 轴
            # （kf() 字体 × 10006 节点非 lazy grid），双哨兵
            ("fps_gallery_xlarge", [PY, "probes/fps_gallery.py", "3"], 240),
            # M69：深嵌套树防护——sanitize 对病态深树（1 万层）不抛
            # 异常 + MAX_DEPTH=32 限深 + intent parse 路径同口径
            ("deep_nesting", [PY, "probes/deep_nesting.py"], 120),
            # M70：App 深帧防御——MITM 旁路的超深帧（server M69 之外
            # App 自己的防线），decode 层天然拒 + 守卫拒 + 浅帧正常
            ("deep_frame", [PY, "probes/deep_frame.py"], 120),
            # M71：合法深树渲染门——deep_nest 32 层嵌套链（sanitize
            # 上限内），NodeView 递归渲染实测 + 快照哨兵
            ("nest_render", [PY, "probes/nest_render.py"], 120),
            # M72：grid in grid 嵌套重渲染——外 grid 100 cell × 每 cell
            # 3×3 小 grid（1203 节点 4 层组合树），非 lazy ForEach
            # 递归的组合爆炸风险面
            ("grid_matrix", [PY, "probes/grid_matrix.py"], 120),
            # M73：重树交互回写——1200+ 节点树就绪后 30 次交互
            # 连发（btn/toggle/select），每次应答 patch 应用引发
            # 整树 re-render 的真实用户操作轴
            ("heavy_interact", [PY, "probes/heavy_interact.py"], 180),
            # M74：嵌套矩阵滚动帧率——grid_matrix n=200（2207 节点
            # 4 层组合树）程序化滚动 ≥58fps + 锚点哨兵（锚点落空
            # = 静置帧率假门）
            ("fps_matrix", [PY, "probes/fps_matrix.py"], 180),
            # M75：特大字号 × 嵌套矩阵——性能矩阵 fps 轴补档
            # （kf() 字体 × 2207 节点嵌套组合树），双哨兵
            ("fps_matrix_xlarge", [PY, "probes/fps_matrix.py", "3"], 240),
            # M76：深树滚动帧率——deep_nest 32 层窄链的程序化
            # 滚动（窄链深树滚轴与宽树/平铺不同轴）+ 锚点哨兵
            ("fps_nest", [PY, "probes/fps_nest.py"], 180),
            # M77：深树交互回写——32 层递归树上 30 次交互，
            # 每次应答 patch 应用引发整树 re-render
            ("deep_interact", [PY, "probes/deep_interact.py"], 180),
            # M78：浅色主题 × 重渲染矩阵——1203 节点嵌套组合树在
            # 浅色底上渲染，tone 色块浅色口径 + 底亮哨兵
            ("matrix_light", [PY, "probes/matrix_light.py"], 120),
            # M79：深树交互风暴——deep_nest 200 连发 + pause
            # 穿透 20 tap 交叉（M38 宽平铺 + M77 深树 30 交互的
            # 从未验组合）
            ("deep_storm", [PY, "probes/deep_storm.py"], 180),
            # M80：滚动中交互并发帧率——grid_matrix n=200 滚动
            # 进行中 36 交互连发（re-render 与滚动帧率竞争），
            # interacts 哨兵防静置滚动假门
            ("fps_interact", [PY, "probes/fps_interact.py"], 180),
            # M81：重矩阵风暴——grid_matrix n=1000（≈12003 节点）
            # 200 连发 + pause 穿透（宽重树 re-render 风暴）
            ("matrix_storm", [PY, "probes/matrix_storm.py"], 240),
            # M82：特大字号 × 滚动交互——性能矩阵收官三轴最重
            # 组合（kf() 字体 × 2207 节点 × 36 交互并发滚动）
            ("fps_interact_xlarge", [PY, "probes/fps_interact.py", "3"],
             180),
            # M83：深树滚动交互——deep_nest 32 层滚动中 36 交互
            # 并发（深树 re-render 与滚动帧率竞争），应答哨兵
            # 防「控件名错被静默拒」假门
            ("fps_nest_interact", [PY, "probes/fps_nest_interact.py"],
             180),
            # M84：宽重树滚动——grid_matrix n=1000（≈12003 节点）
            # 滚动帧率（组合爆炸在滚动路径上的风险面）
            ("fps_matrix_1000", [PY, "probes/fps_matrix.py", "-", "1000"],
             240),
            # M85：特大字号 × 深树滚动交互——性能矩阵四轴收官
            # （kf() 字体 × 32 层递归 × 36 交互并发滚动）
            ("fps_nest_interact_xlarge",
             [PY, "probes/fps_nest_interact.py", "3"], 180),
            # M86：冷启动 × 重矩阵首帧——grid_matrix n=1000（12003 节点）
            # 内容就绪冷启动（骨架 initial + 大 patch 应用双口径）
            ("cold_matrix", [PY, "probes/cold_matrix.py"], 240),
            # M87：深链矩阵渲染——grid cell × 深链（宽 × 深组合
            # 爆炸，20 cell × 29 层链 1187 节点树深 31）
            ("nest_matrix", [PY, "probes/nest_matrix.py"], 180),
            # M88：深链矩阵滚动交互——matrix_nest 滚动中 36 交互
            # 并发（宽 × 深组合树在滚动/交互路径上的帧率）
            ("fps_nest_matrix", [PY, "probes/fps_nest_matrix.py"], 180),
            # M89：深链矩阵风暴——matrix_nest n=100×d=29（5907 节点
            # 树深 31）200 连发 + pause 穿透（宽 × 深组合树 re-render 风暴）
            ("nest_matrix_storm", [PY, "probes/nest_matrix_storm.py"], 240),
            # M90：深链矩阵特大档——matrix_nest × kf() 特大字号
            # （31 层递归链 × 字号档 3，M87 渲染门的字号口径）
            ("nest_matrix_xlarge", [PY, "probes/nest_matrix.py", "3"], 180),
            # M91：特大档深链矩阵滚动交互——kf() 字体 × 31 层递归链
            # × 滚动 × 36 交互并发（性能矩阵四轴深链轴字号口径收官）
            ("fps_nest_matrix_xlarge",
             [PY, "probes/fps_nest_matrix.py", "3"], 180),
            # M92：浅色深链矩阵渲染——matrix_nest × 浅色底（M78 浅色
            # 轴的深链口径，深字浅色口径实测校准）
            ("nest_matrix_light", [PY, "probes/nest_matrix_light.py"], 180),
            # M93：多模板并发混合负载——三重模板锅（matrix_nest /
            # grid_matrix n=500 / deep_nest）并发挤同一 server
            #（三类渲染树爆炸形态同时建树 + 同时交互回写）
            ("multi_template_stress",
             [PY, "probes/multi_template_stress.py"], 240),
            # M94：多模板 App 渲染——单 App 三重模板锅共存 +
            # 详情切换重树重建 + 内存有界（M93 的 App 维度）
            ("multi_template_app",
             [PY, "probes/multi_template_app.py"], 180),
            # M95：深链矩阵滚动锚点可见性——滚到底锚后链底徽章
            # 真在屏的快照证据（scrollTo 内容维度）
            ("scroll_anchor_vis", [PY, "probes/scroll_anchor_vis.py"], 180),
            # M96：多模板滚动锚点可见性——grid_matrix / deep_nest /
            # component_gallery 三模板同款 A2UI_PERF_SNAP 口径
            ("scroll_anchor_multi",
             [PY, "probes/scroll_anchor_multi.py"], 240),
            # M97：浅色滚动交互——grid_matrix 滚动中 36 交互并发在
            # 浅色底上（浅色轴 × 滚动/交互轴首次组合）
            ("fps_interact_light",
             [PY, "probes/fps_interact.py", "-", "light"], 180),
            # M98：特大档深链矩阵风暴——kf() 字体 × 5907 节点
            # × 200 连发整树 re-render（深链轴风暴 × 字号首次组合）
            ("nest_matrix_storm_xlarge",
             [PY, "probes/nest_matrix_storm.py", "3"], 240),
            # M99：浅色重 grid——10006 节点非 lazy grid 在浅色底上
            # 渲染（浅色轴第 4 形态）
            ("gallery_light",
             [PY, "probes/gallery_heavy.py", "light"], 180),
            # M100：浅色深树风暴——32 层递归树 200 连发 + pause
            # 穿透在浅色底上（风暴轴浅色口径）
            ("deep_storm_light",
             [PY, "probes/deep_storm.py", "light"], 180),
        ]
        for name, cmd, to in steps:
            ok, tail = sh(cmd, to)
            rd[name] = {"pass": ok}
            if not ok:
                rd[name]["tail"] = tail
                print(f"  [round {i+1}] {name} FAIL:\n{tail}", flush=True)
            print(f"  [round {i+1}] {name}: {'PASS' if ok else 'FAIL'}",
                  flush=True)
        ok, data = fps_gate()
        rd["fps"] = {"pass": ok, "data": data}
        print(f"  [round {i+1}] fps: {'PASS' if ok else 'FAIL'}", flush=True)
        rd["ROUND_PASS"] = all(v["pass"] for k, v in rd.items()
                               if isinstance(v, dict) and "pass" in v)
        all_ok = all_ok and rd["ROUND_PASS"]
        results["rounds"].append(rd)
        print(f"[regression] round {i+1}: "
              f"{'PASS' if rd['ROUND_PASS'] else 'FAIL'}\n", flush=True)
    results["ALL_ROUNDS_PASS"] = all_ok
    Path("reports").mkdir(exist_ok=True)
    out = Path(f"reports/regression_{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}.json")
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"[regression] {'ALL PASS' if all_ok else 'SOME FAILED'} ({Rounds} rounds) -> {out}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
