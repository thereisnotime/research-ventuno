#!/usr/bin/env bash
# Desktop alert when a board running a phase has been unreachable for 15 min (a hung reboot needs a power
# cycle) or when the runner's NPU stop before a reboot did not succeed. Run every 5 min by
# veni-board-watch.timer; alerts once per incident.
set -uo pipefail
state=${XDG_STATE_HOME:-$HOME/.local/state}/veni-board-watch
mkdir -p "$state"
now=$(date +%s)
ssh_b() { timeout 20 ssh -i ~/.ssh/id_zone10_master.ed25519 -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=5 "arduino@$1" "$2" </dev/null 2>/dev/null; }
alert() { echo "$1"; notify-send -u critical "VENTUNO" "$1" 2>/dev/null || true; }

for b in VENI:56 VIDI:58 VICI:59; do
    n=${b%:*}; ip=192.168.42.${b#*:}
    out=$(ssh_b "$ip" 'systemctl is-enabled -q veni-soak && echo enabled; f=$(ls -t /home/arduino/llm-bench/soak/soak-*.jsonl | head -1); grep -h "npu stopped" "$f" | grep -v "\"rc=0\"" | tail -1')
    if [ $? -ne 0 ] && [ -z "$out" ]; then
        [ -f "$state/$n.down" ] || echo "$now" > "$state/$n.down"
        since=$(cat "$state/$n.down")
        if (( now - since >= 900 )) && [ ! -f "$state/$n.alerted" ]; then
            alert "$n unreachable for $(( (now - since) / 60 )) min: likely hung, needs a power cycle"
            touch "$state/$n.alerted"
        fi
        continue
    fi
    [ -f "$state/$n.alerted" ] && alert "$n reachable again"
    rm -f "$state/$n.down" "$state/$n.alerted"
    bad=$(grep -v '^enabled$' <<<"$out")
    if [ -n "$bad" ] && [ "$bad" != "$(cat "$state/$n.npu" 2>/dev/null)" ]; then
        alert "$n: NPU stop before reboot did not succeed: ${bad:0:150}"
        printf '%s' "$bad" > "$state/$n.npu"
    fi
done
