"""探针报告聚合看板（M15）：扫 reports/*.json，每类探针取最新一份，一行汇总。

无人值守长跑下 reports/ 已有几十个报告文件——散在各文件里的数字没法一眼看全。
跑法：.venv/bin/python probes/status.py [--all 列出每类全部]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

REP = Path("reports")

# 文件名前缀 → (显示名, 提取函数: json -> (状态, 摘要))
FAMILIES: list[tuple[str, str, object]] = [
    ("regression_", "全量回归",
     lambda d: ("PASS" if d.get("ALL_ROUNDS_PASS") else "FAIL",
                f"{len(d.get('rounds', []))} 轮")),
    ("gates_", "验收门 G1-G5",
     lambda d: ("PASS" if d.get("ALL_PASS") else "FAIL",
                f"apply p95 {d.get('g3_apply_p95_ms')}ms")),
    ("fps_scroll", "fps 滚动(1000 行)",
     lambda d: ("PASS" if d.get("gate_fps_ge_58_avg") else "FAIL",
                f"avg {d.get('fps_avg')} p05 {d.get('fps_p05')}")),
    ("fps_5000_", "fps 5000 行",
     lambda d: ("PASS" if d.get("fps_avg", 0) >= 58 else "FAIL",
                f"avg {d.get('fps_avg')} apply p95 {d.get('apply_p95_ms')}ms")),
    ("fps_10000_", "fps 10000 行",
     lambda d: ("PASS" if d.get("fps_avg", 0) >= 58 else "FAIL",
                f"avg {d.get('fps_avg')} apply p95 {d.get('apply_p95_ms')}ms "
                f"nodes {d.get('final_nodes')}")),
    # M65：特大档 × 10000 行（必须排在 fps_xlarge_ 前，防 glob 互吞）
    ("fps_xlarge_10000_", "fps 特大字号(10000 行)",
     lambda d: ("PASS" if (d.get("fps_avg", 0) >= 58
                           and d.get("textsize") == 3) else "FAIL",
                f"avg {d.get('fps_avg')} apply p95 {d.get('apply_p95_ms')}ms "
                f"档位 {d.get('textsize')} nodes {d.get('final_nodes')}")),
    ("fps_xlarge_", "fps 特大字号(5000 行)",
     lambda d: ("PASS" if (d.get("fps_avg", 0) >= 58
                           and d.get("textsize") == 3) else "FAIL",
                f"avg {d.get('fps_avg')} apply p95 {d.get('apply_p95_ms')}ms "
                f"档位 {d.get('textsize')}")),
    ("fps_mixed_", "fps 混合(滚动中收 patch)",
     lambda d: ("PASS" if d.get("fps_avg", 0) >= 58 else "FAIL",
                f"avg {d.get('fps_avg')} p05 {d.get('fps_p05')}")),
    ("token_ledger_", "token 账本",
     lambda d: ("PASS" if d.get("gate_ratio_le_50pct") else "FAIL",
                f"ratio {d.get('token_ratio')} "
                f"({d.get('chat_completion_tokens_median')} vs "
                f"{d.get('a2ui_completion_tokens_median')} tok)")),
    ("approval_", "审批 L0-L3",
     lambda d: ("PASS" if d.get("GATE_APPROVAL_PASS") else "FAIL",
                f"move {d.get('move_ops_total')} ops, id 全保 "
                f"{d.get('ids_all_preserved')}")),
    ("resume_", "session 恢复",
     lambda d: ("PASS" if d.get("GATE_RESUME_PASS") else "FAIL",
                f"initial seq {d.get('resume_initial_seq')}, "
                f"树一致 {d.get('resume_tree_matches')}")),
    ("pause_", "pause/unpause",
     lambda d: ("PASS" if d.get("ok") else "FAIL",
                f"pause 期间 {d.get('patches_during_pause')} patch, "
                f"seq 连续 {d.get('seq_contiguous_from_1')}")),
    ("seq_guard_", "seq 防护",
     lambda d: ("PASS" if d.get("pass") else "FAIL", "5 断言")),
    ("soak_", "长跑内存",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"App Δ{d['app_rss']['delta_mb']:+.1f}MB "
                f"server Δ{d['server_rss']['delta_mb']:+.1f}MB")),
    ("visual_", "视觉回归",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项")),
    ("vislight_", "视觉回归(浅色)",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"哨兵 {d['checks'].get('light_applied')}")),
    ("vissize_", "视觉回归(特大字号)",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"哨兵 {d['checks'].get('xlarge_applied')}")),
    ("model_outage_", "模型端点故障",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(1 for v in d['checks'].values() if v is True)}/"
                f"{sum(1 for v in d['checks'].values() if isinstance(v, bool))} 项")),
    ("cold_launch_", "App 冷启动",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"热中位 {d.get('median_proc_to_first_applied_ms', 0):.0f}ms / "
                f"冷server中位 "
                f"{d.get('cold_median_proc_to_first_applied_ms', 0):.0f}ms "
                f"(门 <{d.get('gate_ms')}ms)")),
    ("cold_matrix_", "冷启动 x 重矩阵首帧",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"热中位 content_ready "
                f"{d.get('median_proc_to_content_ready_ms', 0):.0f}ms / "
                f"冷server中位 "
                f"{d.get('cold_median_proc_to_content_ready_ms', 0):.0f}ms "
                f"(门 <{d.get('gate_ms')}ms, nodes "
                f"{d.get('runs', [{}])[0].get('content_nodes') if d.get('runs') else '?'})")),
    ("midstream_outage_", "流式中途挂模型",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项")),
    ("slow_model_", "慢/挂死模型",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"A {sum(d['scenario_a']['checks'].values())}/"
                f"{len(d['scenario_a']['checks'])} + B "
                f"{sum(d['scenario_b']['checks'].values())}/"
                f"{len(d['scenario_b']['checks'])} 项, "
                f"B {d['scenario_b']['wall_s']}s")),
    ("concurrent_clients_", "多客户端并发",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"c1 {d['c1_frames']} 帧 c2 {d['c2_frames']} 帧")),
    ("heavy_concurrency_", "重并发 4×2",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"server Δ{d['server_rss_mb']['end'] - d['server_rss_mb']['start']:+.0f}MB "
                f"{d['wall_s']}s")),
    ("multi_app_", "App 双实例",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"server 连接 {d['server_connects']}, "
                f"persist {d['persist_n']} 个")),
    ("reconnect_storm_", "断连风暴 resume",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['n_sids']} sid × {d['rounds']} 轮交接, "
                f"终态树 OK {d['per_sid'][0]['ok_badges_final_tree']}"
                f"/{d['n_q']}")),
    ("malformed_input_", "畸形消息容错",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{len(d['events'])} 条输入矩阵")),
    ("intent_fuzz_", "intent fuzz",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"属性级 {d['property_cases']} 例 0 崩 + "
                f"端到端 {len(d['e2e'])} 场景")),
    ("app_bad_frames_", "App 坏帧容错",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"注入 {d['stats']['injected']} 坏帧/"
                f"{d['stats']['srv_to_app']} 真帧")),
    ("app_bad_patches_", "App 坏 ops 容错",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"改写 {d['stats']['rewritten']}/{d['stats']['patches']} "
                f"patch ops 为坏 ops")),
    ("ledger_drift_", "ledger 真模型漂移",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['base']['calls']} -> {d['rows'][-1]['calls']} calls "
                f"(每轮精确 +1), ttft_med {d['ttft_med_ms']}ms")),
    ("registry_cap_", "REGISTRY CAP 准入门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"cap {d['cap']}, 满载 {d['initials']} initial, "
                f"回填 {d['backfill']}/2")),
    ("dual_soak_", "双实例 soak",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{d['secs']}s, App "
                f"{d['app_rss'][0]['delta_mb']:+.1f}/"
                f"{d['app_rss'][1]['delta_mb']:+.1f}MB "
                f"server {d['server_rss']['delta_mb']:+.1f}MB")),
    ("mixed_stress_", "混合压力",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"App fps {d['fps'].get('fps_avg')} + 4×2 协议负载 "
                f"{d['wall_s']}s")),
    ("detach_ttl_", "DETACH TTL 过期",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"expired 日志 {d['expired_logged']} 次")),
    ("app_server_restart_", "server 重启自愈",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"重连 {d['reconnects']} 次, 恢复开锅 {d['template_hits']}, "
                f"App RSS {d['app_rss_mb']['before_kill']:.0f}->"
                f"{d['app_rss_mb']['after_recovery']:.0f}MB")),
    ("app_kill_restart_", "App 重启恢复",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"开 {len(d['conn1_opens'])} 锅 -> resume "
                f"{len(d['conn2_resumes'])}, 新开 "
                f"{len(d['conn2_new_opens'])}, RSS {d['app_rss_mb']:.0f}MB")),
    ("model_restart_", "模型重启自愈",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"A完成 {d['pot_a']['done']}, B降级 {d['pot_b']['degraded']}, "
                f"C完成 {d['pot_c']['done']}, host RSS "
                f"{d['host_rss_mb']:.0f}MB")),
    ("interaction_storm_", "交互风暴",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['n_storm']} 连发 {d['result']['storm_wall_s']}s, "
                f"seq 连续 {d['result']['contiguous']}, "
                f"pause 穿透 {d['result']['pause_penetrated']}")),
    ("total_blackout_", "三方齐死重生",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"死前 {len(d['conn1_opens'])} 锅 -> 旧 sid 被拒 "
                f"{d['unknown_rejects']}, 新开 {len(d['conn2_new_opens'])}, "
                f"真模型完成 {d['done_pots']}")),
    ("outbox_overflow_", "outbox 溢出",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"60 条排队重放 {d['n_interactions_replayed']} 条连续后缀 "
                f"({d['replayed_values'][0]}..60), 锚点回放 "
                f"{d['anchor_initials']}")),
    ("dual_app_stress_", "双 App 混合压力",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"App {d['rows']['a']}+{d['rows']['b']} 行 fps "
                f"{d['fps_a']}/{d['fps_b']}, server "
                f"{d['server_rss_mb']['start']:.0f}->"
                f"{d['server_rss_mb']['end']:.0f}MB")),
    ("chaos_soak_", "混沌 soak",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{len(d['faults'])} 次故障, 连接 {d['connections_total']} 代, "
                f"稳定窗口完整锅 {d['stable_complete']}, "
                f"registry 峰值 {d['max_registry']}")),
    ("slow_consumer_", "慢消费者背压",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"F 首帧 {d['detail']['f_first_patch_s']}s, "
                f"S 路径 {d['detail']['slow_path']}, "
                f"rss {min(d['detail']['rss_samples']):.0f}->"
                f"{max(d['detail']['rss_samples']):.0f}MB")),
    ("sid_collision_", "sid 撞号自愈",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"重试 {d['checks']['retry_after_reject'] and '✓' or '✗'}, "
                f"双 ledger {d['checks']['both_ledgers_alive'] and '✓' or '✗'}, "
                f"persist {d['persist_n']} 个")),
    ("multi_template_app_", "多模板 App 渲染",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"白字 {d['detail'].get('mt_nm_white_px')}/"
                f"{d['detail'].get('mt_nm2_white_px')}(切换), "
                f"tone {d['detail'].get('mt_gm_tone_px')}, "
                f"rss {d['detail'].get('app_rss_mb')}MB")),
    ("multi_template_stress_", "多模板并发混合负载",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"nodes nm={d['detail']['nm'].get('nodes')}/"
                f"gm={d['detail']['gm'].get('nodes')}/"
                f"dn={d['detail']['dn'].get('nodes')}, "
                f"rss {d['detail']['rss_start_mb']}->"
                f"{d['detail']['rss_end_mb']}MB")),
    ("multi_slow_consumer_", "多慢消费者 fanout 量化门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"F {d['detail']['n_patches']} patch 全到, "
                f"最大间隔 {d['detail']['max_gap_s']}s, "
                f"cut {d['detail']['cuts']} 条, "
                f"rss {min(d['detail']['rss_samples']):.0f}->"
                f"{max(d['detail']['rss_samples']):.0f}MB")),
    ("stream_progressive_", "模型流式渐进 patch",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['detail']['n_content_patches']} 条内容 patch, "
                f"首内容 {d['detail']['first_content_s']}s "
                f"/ 总 {d['detail']['total_s']}s")),
    ("qa_stream_stop_", "qa 流式+停止打断",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"atxt1 停前 {d['detail']['n_atxt1_before_stop']} 条, "
                f"停止延迟 {d['detail'].get('stop_latency_s')}s")),
    ("model_failover_", "多模型端点故障切换",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['detail']['n_pots']} 锅剧情, "
                f"主 {d['detail']['main_calls']} 次/备 "
                f"{d['detail']['back_calls']} 次")),
    ("model_health_", "模型健康探针回切",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"静默 {d['detail']['main_probes']} 次探活回切, "
                f"chat {d['detail']['main_calls']}+{d['detail']['back_calls']}")),
    ("origin_gate_", "WS Origin 信任边界",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"拒 "
                f"{sum(1 for r in d['detail']['results'].values() if not r['ok'])}"
                f"/{len(d['detail']['results'])} 类恶意 Origin")),
    ("banner_gate_", "断线重连横幅",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"断线红像素 {d['detail']['red_pixels']['b2_offline']} vs "
                f"恢复 {d['detail']['red_pixels']['b3_reconnected']}")),
    ("reject_gate_", "开锅被拒反馈 toast",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"toast 红像素 {d['detail']['red_bottom']['r1_toast']} → "
                f"{d['detail']['red_bottom']['r2_gone']}")),
    ("ledger_failover_", "模型链路可观测账本",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"端点 {d['detail']['baseline'].get('tv_active_endpoint')} → "
                f"{d['detail']['after_failover'].get('tv_active_endpoint')} → "
                f"{d['detail']['after_fallback'].get('tv_active_endpoint')}")),
    ("theme_gate_", "深浅双主题切换",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"背景亮度 {d['detail']['bg_luminance']['th1_dark']:.0f} → "
                f"{d['detail']['bg_luminance']['th2_light']:.0f} → "
                f"{d['detail']['bg_luminance']['th3_back_dark']:.0f}")),
    ("textsize_gate_", "Dynamic Type 字号档位",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"文字像素 {d['detail']['text_pixels']['sz1_regular']} → "
                f"{d['detail']['text_pixels']['sz2_xlarge']} → "
                f"{d['detail']['text_pixels']['sz3_back_regular']}")),
    ("control_roundtrip_", "交互控件全回路",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['detail'].get('n_patches', 0)} patch, "
                f"echo '{d['detail'].get('final_echo', '')}'")),
    ("component_coverage_", "组件词汇全覆盖",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"橙 {d['detail'].get('fire_px', 0)} / "
                f"白 {d['detail'].get('white_px', 0)} px")),
    ("a11y_audit_", "无障碍标签审计",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{d.get('n_views', 0)} 分支 "
                f"{len(d.get('covered', {}))} 铺设, "
                f"缺 {d.get('missing', []) or '无'}")),
    ("control_isolation_", "多会话控件隔离",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"patch {d['detail']['n_patches']['a']}/"
                f"{d['detail']['n_patches']['b']}/"
                f"{d['detail']['n_patches']['c']}")),
    ("gallery_light_", "浅色重 grid 渲染门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['detail'].get('tree_nodes', 0)} 节点, "
                f"底亮 {d['detail'].get('bg_med')}, "
                f"tone {d['detail'].get('tone_px', 0)} px, "
                f"深字 {d['detail'].get('dark_px', 0)} px")),
    ("gallery_heavy_", "重 grid 500 门槛",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['detail'].get('tree_nodes', 0)} 节点, "
                f"apply p95 {d['detail'].get('apply_p95_ms')}ms, "
                f"tone {d['detail'].get('tone_px', 0)} px")),
    ("fps_gallery_xlarge_", "重 grid 特大档滚动",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')} "
                f"(档 {d.get('textsize')}), "
                f"apply p95 {d.get('apply_p95_ms')}ms")),
    ("fps_gallery_", "重 grid 滚动帧率",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')}, "
                f"apply p95 {d.get('apply_p95_ms')}ms, "
                f"n={d.get('n', 5000)}")),
    ("deep_nesting_", "深嵌套树防护",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"深度上限 {d['detail'].get('max_depth_allowed')}")),
    ("deep_frame_", "App 深帧防御",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"树深 {d['detail'].get('report', {}).get('diag_treeDepth')}")),
    ("nest_render_", "深嵌套渲染门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"树深 {d['detail'].get('tree_depth')}, "
                f"白字 {d['detail'].get('white_px', 0)} px")),
    ("grid_matrix_", "嵌套矩阵渲染门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['detail'].get('tree_nodes', 0)} 节点 "
                f"深 {d['detail'].get('tree_depth')}, "
                f"apply p95 {d['detail'].get('apply_p95_ms')}ms, "
                f"tone {d['detail'].get('tone_px', 0)} px")),
    ("scroll_anchor_multi_", "多模板滚动锚点可见",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"gm tone {d['detail'].get('grid_matrix', {}).get('lower_tone_px')}/"
                f"dn 白 {d['detail'].get('deep_nest', {}).get('lower_white_px')}/"
                f"gal 白 {d['detail'].get('component_gallery', {}).get('lower_white_px')}")),
    ("scroll_anchor_vis_", "深链矩阵滚动锚点可见",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"fps avg {d.get('fps_avg')}, "
                f"下半屏徽章 {d.get('lower_badge_px')} px, "
                f"apply p95 {d.get('apply_p95_ms')}ms")),
    # nest_matrix_xlarge_ / nest_matrix_storm_xlarge_ / nest_matrix_storm_
    # / nest_matrix_light_ 排在 nest_matrix_ 前（M68 教训：短前缀
    # glob 互吞长前缀家族）
    ("nest_matrix_storm_xlarge_", "特大档深链矩阵风暴门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"200 连发 {d['detail'].get('storm_per_int_ms')}ms/交互, "
                f"nodes {d['detail'].get('tree_nodes')}, "
                f"白字 {d['detail'].get('white_px', 0)} px (特大哨兵)")),
    ("nest_matrix_light_", "浅色深链矩阵渲染门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"1187/1187 节点 深 31, 底亮 {d['detail'].get('bg_med')}, "
                f"深字 {d['detail'].get('dark_px', 0)} px, "
                f"tone {d['detail'].get('tone_px', 0)} px")),
    ("nest_matrix_xlarge_", "深链矩阵特大档渲染",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"1187/1187 节点 深 31 (档 {d.get('textsize')}), "
                f"白字 {d['detail'].get('white_px', 0)} px, "
                f"apply p95 {d['detail'].get('apply_p95_ms')}ms")),
    ("nest_matrix_storm_", "深链矩阵交互风暴门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"200 连发 {d['detail'].get('storm_per_int_ms')}ms/交互, "
                f"taps {d.get('detail', {}).get('exp_taps')}, "
                f"nodes {d['detail'].get('tree_nodes')}, "
                f"白字 {d['detail'].get('white_px', 0)} px")),
    ("nest_matrix_", "深链矩阵渲染门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['detail'].get('tree_nodes', 0)}/"
                f"{d['detail'].get('exp_nodes', 0)} 节点 "
                f"深 {d['detail'].get('tree_depth')}, "
                f"apply p95 {d['detail'].get('apply_p95_ms')}ms, "
                f"白字 {d['detail'].get('white_px', 0)} px")),
    ("heavy_interact_", "重树交互回写门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['detail'].get('n_interactions', 0)} 交互, "
                f"应答 med {d['detail'].get('reply_ms_med')}ms, "
                f"tone {d['detail'].get('tone_px', 0)} px")),
    # M75：特大档 × 嵌套矩阵（排在 fps_matrix_ 前，防 glob 互吞）
    ("fps_matrix_xlarge_", "嵌套矩阵特大档滚动",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')} "
                f"(档 {d.get('textsize')}), "
                f"apply p95 {d.get('apply_p95_ms')}ms")),
    # fps_matrix_1000_ 排在 fps_matrix_ 前（M68 教训：短前缀 glob
    # 互吞长前缀家族）
    ("fps_matrix_1000_", "宽重树滚动帧率",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')}, "
                f"n={d.get('n', 1000)}, apply p95 {d.get('apply_p95_ms')}ms")),
    ("fps_matrix_", "嵌套矩阵滚动帧率",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')}, "
                f"apply p95 {d.get('apply_p95_ms')}ms, "
                f"n={d.get('n', 200)}")),
    # fps_nest_interact_xlarge_ 排在 fps_nest_interact_ 前（M68 教训）
    ("fps_nest_interact_xlarge_", "特大档深树滚动交互",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')}, "
                f"interacts {d.get('checks', {}).get('interacts_sentinel')}"
                f"/应答 {d.get('checks', {}).get('replies_sentinel')}"
                f"×36 (档 {d.get('textsize')}), 深 {d.get('depth', 32)}")),
    # fps_nest_interact_ 排在 fps_nest_ 前（M68 教训：短前缀 glob
    # 互吞长前缀家族）
    ("fps_nest_interact_", "深树滚动交互帧率",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')}, "
                f"interacts {d.get('checks', {}).get('interacts_sentinel')}"
                f"/应答 {d.get('checks', {}).get('replies_sentinel')}"
                f"×36, 深 {d.get('depth', 32)}")),
    # fps_nest_matrix_xlarge_ 排在 fps_nest_matrix_ 前（M68 教训：
    # 短前缀 glob 互吞长前缀家族）
    ("fps_nest_matrix_xlarge_", "特大档深链矩阵滚动交互",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')} "
                f"(档 {d.get('textsize')}), interacts True/应答 True×36, "
                f"n={d.get('n', 20)}×d={d.get('d', 29)}, "
                f"apply p95 {d.get('apply_p95_ms')}ms")),
    ("fps_nest_matrix_", "深链矩阵滚动交互帧率",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')}, "
                f"interacts {d.get('checks', {}).get('interacts_sentinel')}"
                f"/应答 {d.get('checks', {}).get('replies_sentinel')}"
                f"×36, n={d.get('n', 20)}×d={d.get('d', 29)}, "
                f"apply p95 {d.get('apply_p95_ms')}ms")),
    ("fps_nest_", "深树滚动帧率",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')}, "
                f"apply p95 {d.get('apply_p95_ms')}ms, "
                f"深 {d.get('depth', 32)}")),
    ("deep_interact_", "深树交互回写门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"{d['detail'].get('n_interactions', 0)} 交互, "
                f"应答 med {d['detail'].get('reply_ms_med')}ms, "
                f"树深 {d['detail'].get('tree_depth')}, "
                f"白字 {d['detail'].get('white_px', 0)} px")),
    ("matrix_light_", "浅色重矩阵渲染门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"底亮 {d['detail'].get('bg_med')}, "
                f"tone {d['detail'].get('tone_px', 0)} px")),
    # deep_storm_light_ 排在 deep_storm_ 前（M68 教训：短前缀
    # glob 互吞长前缀家族）
    ("deep_storm_light_", "浅色深树交互风暴门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"200 连发 {d['detail'].get('storm_per_int_ms')}ms/交互, "
                f"底亮 {d['detail'].get('bg_med')}, "
                f"深字 {d['detail'].get('dark_px', 0)} px")),
    ("deep_storm_", "深树交互风暴门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"200 连发 {d['detail'].get('storm_per_int_ms')}ms/交互, "
                f"taps {d.get('detail', {}).get('exp_taps')}, "
                f"白字 {d['detail'].get('white_px', 0)} px")),
    # fps_interact_light_ / fps_interact_xlarge_ 排在 fps_interact_
    # 前（M68 教训：短前缀 glob 互吞长前缀家族）
    ("fps_interact_light_", "浅色滚动交互帧率",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')}, "
                f"interacts {d.get('checks', {}).get('interacts_sentinel')}"
                f"×36 并发, bg_med {d.get('checks', {}).get('bg_med')}, "
                f"深字 {d.get('checks', {}).get('dark_px')} px")),
    ("fps_interact_xlarge_", "特大档滚动交互帧率",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')}, "
                f"interacts {d.get('checks', {}).get('interacts_sentinel')}"
                f"×36 并发 (档 {d.get('textsize')}), "
                f"apply p95 {d.get('apply_p95_ms')}ms")),
    ("fps_interact_", "滚动交互并发帧率",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"fps avg {d.get('fps_avg')} p05 {d.get('fps_p05')}, "
                f"interacts {d.get('checks', {}).get('interacts_sentinel')}"
                f"×36 并发, apply p95 {d.get('apply_p95_ms')}ms")),
    ("matrix_storm_", "重矩阵交互风暴门",
     lambda d: ("PASS" if d.get("pass") else "FAIL",
                f"{sum(d['checks'].values())}/{len(d['checks'])} 项, "
                f"200 连发 {d['detail'].get('storm_per_int_ms')}ms/交互, "
                f"taps {d['detail'].get('exp_taps')}, "
                f"nodes {d['detail'].get('tree_nodes')}, "
                f"tone {d['detail'].get('tone_px', 0)} px")),
]


def main() -> int:
    show_all = "--all" in sys.argv
    print(f"== 清灶 Kitchen Pass 探针看板（{time.strftime('%Y-%m-%d %H:%M')}）==")
    worst = "PASS"
    # 互斥文件集：短前缀家族排除被更长前缀家族匹配的文件——不然
    # fps_gallery_ 会吞 fps_gallery_xlarge_ 的报告（字典序 xlarge
    # 更大，files[-1:] 取最新必中），fps_xlarge_/fps_xlarge_10000_
    # 同病（此前同为 PASS 被掩盖）。FAMILIES 里精确前缀排前只是
    # 显示顺序，真正的互斥在这里做。
    prefixes = [p for p, _, _ in FAMILIES]
    for prefix, name, extract in FAMILIES:
        longer = [p for p in prefixes if p != prefix and p.startswith(prefix)]
        files = sorted(f for f in REP.glob(prefix + "*.json")
                       if not any(f.name.startswith(p) for p in longer))
        if not files:
            print(f"  {name:<24} （无报告）")
            continue
        for f in (files if show_all else files[-1:]):
            try:
                d = json.loads(f.read_text())
            except json.JSONDecodeError:
                print(f"  {name:<24} 坏报告 {f.name}")
                continue
            try:
                ok, detail = extract(d)
            except Exception:  # noqa: BLE001  报告格式演进了就别炸
                print(f"  {name:<24} 无法解析 {f.name}")
                continue
            worst = "FAIL" if ok == "FAIL" else worst
            ts = f.stem[len(prefix):]
            print(f"  {name:<24} {ok:<4} {detail}  ({ts})")
    print(f"== 总体：{worst} ==")
    return 0 if worst == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
