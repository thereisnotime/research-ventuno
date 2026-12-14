#!/usr/bin/env bash
# Restarts an Aider driver that has stopped sending work. After a board reset the driver can sit on a dead
# connection, with litellm's retry backoff growing to hours, while the board's server is back and idle.
# For every running veni-aider-*.service: if the board answers /health but /slots has not been busy for
# IDLE_MIN minutes, restart the unit (run_polyglot.sh resumes with --cont). Run every minute by
# veni-aider-kick.timer.
set -uo pipefail
idle_min=${IDLE_MIN:-10}
state=${XDG_STATE_HOME:-$HOME/.local/state}/veni-aider-kick
mkdir -p "$state"
now=$(date +%s)

for unit in $(systemctl --user list-units --state=active --plain --no-legend 'veni-aider-*.service' | awk '{print $1}'); do
    [ "$unit" = veni-aider-kick.service ] && continue
    host=$(systemctl --user show -p Environment --value "$unit" | tr ' ' '\n' | sed -n 's/^VENI_HOST=//p')
    [ -n "$host" ] || continue
    f="$state/$unit"
    if ! curl -sf -m 10 "http://$host:8080/health" | grep -q '"ok"'; then
        rm -f "$f"; continue                     # loading or rebooting: the board's own watchdog handles that
    fi
    if curl -sf -m 10 "http://$host:8080/slots" | grep -q '"is_processing":true'; then
        rm -f "$f"; continue
    fi
    [ -f "$f" ] || { echo "$now" > "$f"; continue; }
    since=$(cat "$f")
    if (( now - since >= idle_min * 60 )); then
        echo "$unit: $host healthy but idle for $(( (now - since) / 60 )) min, restarting the driver"
        rm -f "$f"
        systemctl --user restart --no-block "$unit"
    fi
done
