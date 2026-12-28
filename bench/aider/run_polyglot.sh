#!/usr/bin/env bash
# Aider Polyglot (225 Exercism exercises in C++, Go, Java, JavaScript, Python and Rust, two tries with the failing
# test output in between) against the board. The board only serves the model during a serve.aider.* soak phase;
# aider and the test toolchains run here, in rootless podman, so compiles don't compete with the model.
#
#   VENI_HOST=<board address> VENI_SSH="ssh <options> arduino@<board>" bench/aider/run_polyglot.sh <phase name>
#
# Waits until the board is serving that phase, runs or resumes the benchmark, saves the results under
# results/aider/<phase>/ and then tells the board to move on. Safe to stop and restart at any point.
set -euo pipefail
phase=${1:?phase name, e.g. serve.aider.qwen3-4b.npu}
: "${VENI_HOST:?}" "${VENI_SSH:?}"
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
# Not under ~/.cache: the first runs lost everything there when the workstation rebooted (2026-12-04)
work=${AIDER_WORK:-$HOME/.local/share/veni-aider}
AIDER_REV=5dc9490 POLYGLOT_REV=7e0611e
image=veni-aider-bench

mkdir -p "$work/bench"
if [ ! -d "$work/aider" ]; then
    git clone -q https://github.com/Aider-AI/aider.git "$work/aider"
    git -C "$work/aider" checkout -q "$AIDER_REV"
fi
if [ ! -d "$work/bench/polyglot-benchmark" ]; then
    git clone -q https://github.com/Aider-AI/polyglot-benchmark.git "$work/bench/polyglot-benchmark"
    git -C "$work/bench/polyglot-benchmark" checkout -q "$POLYGLOT_REV"
fi
podman image exists "$image" ||
    podman build -q --from docker.io/library/buildpack-deps:jammy -t "$image" -f "$work/aider/benchmark/Dockerfile" "$work/aider"

serving() {
    [ "$($VENI_SSH 'python3 -c "import json; d=\"/home/arduino/llm-bench/soak/\"; print(json.load(open(d+\"plan.json\"))[json.load(open(d+\"plan_state.json\"))[\"phase\"]][\"name\"])"' 2>/dev/null)" = "$phase" ] &&
        curl -sf "http://$VENI_HOST:8080/health" >/dev/null
}
until serving; do sleep 120; done
echo "$(date -u +%FT%TZ) board is serving $phase"

name="veni-aider-${phase//./-}"
# Stopping the unit only kills the podman client: the container would keep running (and sleeping through aider's
# backoff), and the next start would then fail on the name. Remove it on exit and before each run.
trap 'podman rm -f "$name" >/dev/null 2>&1' EXIT
trap 'exit 143' TERM INT
run() {
    podman rm -f "$name" >/dev/null 2>&1 || true
    podman run --rm --name "$name" --memory=12g \
        -v "$work/aider:/aider" -v "$work/bench:/benchmarks" -v "$here/model-settings.yml:/settings.yml:ro" \
        -e AIDER_DOCKER=1 -e AIDER_BENCHMARK_DIR=/benchmarks \
        -e OPENAI_API_BASE="http://$VENI_HOST:8080/v1" -e OPENAI_API_KEY=none \
        "$image" python3 benchmark/benchmark.py "$@"
}
out="$repo/results/aider/$phase"
# Copy what is there into the repo after every pass, not only at the end
save() {
    mkdir -p "$out"
    run "$(basename "$dir")" --stats > "$out/stats.txt" 2>&1 || true
    (cd "$dir" && find . -name .aider.results.json -o -name .aider.chat.history.md) | while read -r f; do
        mkdir -p "$out/$(dirname "$f")"; cp "$dir/$f" "$out/$f"
    done
}
# A board reset mid-run kills the request in flight; --cont picks up where the run stopped. Exercises that errored
# out because the board was down are redone: their results file is deleted before the next pass.
for pass in 1 2 3; do
    until serving; do sleep 120; done
    run "$phase" --cont --model openai/m --edit-format whole --threads 1 \
        --read-model-settings /settings.yml --exercises-dir polyglot-benchmark || true
    dir=$(ls -d "$work/bench/"*--"$phase" | tail -1)
    # aider retries a failed request for about a minute, then gives up and records a normal failed exercise;
    # the error is only in that exercise's chat history. A redone exercise appends a new session to the same
    # history, so only the last session counts (12-28: an old error kept one redone exercise "broken" forever)
    broken=$(for h in "$dir"/*/exercises/practice/*/.aider.chat.history.md; do
                 [ -f "$h" ] && awk '/^# aider chat started/ {e = 0}
                     /litellm\.(APIConnectionError|ServiceUnavailableError|InternalServerError|Timeout)/ {e = 1}
                     END {exit !e}' "$h" && echo "${h%.aider.chat.history.md}.aider.results.json"
             done || true)
    total=$(ls "$dir"/*/exercises/practice/*/.aider.results.json 2>/dev/null | wc -l)
    echo "$(date -u +%FT%TZ) pass $pass: $total results, $(echo -n "$broken" | grep -c . || true) hit a connection error"
    save
    [ "$total" -ge 225 ] && [ -z "$broken" ] && break
    [ -n "$broken" ] && rm -f $broken
done
save

# Only a complete run ends the board's phase. Anything else exits non-zero so the unit restarts and carries on
# (12-09: a failed podman run looked like a finished one and the phase was ended with 11 of 225 done).
if [ "$total" -lt 225 ] || [ -n "$broken" ]; then
    echo "$(date -u +%FT%TZ) incomplete after 3 passes ($total results), not ending the phase"; exit 1
fi
$VENI_SSH "touch /home/arduino/llm-bench/soak/serve-done-$phase"
echo "$(date -u +%FT%TZ) done, results in $out"
