#!/bin/zsh
# 被动采样器：高频记录 voxlab.kitchenpass 域的 a2ui.session_ids 演化
# （只读 defaults，不写任何东西，不干扰被测对象）。用于抓 multi_app
# round 2 persist_n=0 的空数组是哪一步写出来的。
# 跑法：nohup zsh probes/persist_sampler.sh > logs/persist_sampler.log 2>&1 &
# 停：rm /tmp/a2ui_persist_sampler.stop
LOG="${A2UI_LOG_DIR:-logs}/persist_sampler.log"
while [[ ! -f /tmp/a2ui_persist_sampler.stop ]]; do
  ts=$(date -u +%H:%M:%S.%3N)
  ids=$(defaults read voxlab.kitchenpass a2ui.session_ids 2>/dev/null)
  apps=$(pgrep -x KitchenPass | tr '\n' ',' )
  echo "$ts apps=[$apps] ids=$ids" >> $LOG
  sleep 0.4
done
