#!/usr/bin/env python3
"""Soak tests: one model answering requests nonstop for a set time, several configurations one after another.

The phases are listed in plan.json and run in order. Each phase starts from a fresh boot, logs one JSON line per
request (latency, t/s, ok, pinned DMA-buf, temperatures) to soak-<name>.jsonl and runs until its own deadline.
A request stuck for 5 min, or a server that dies, counts as a freeze: it is logged and the board is reset via sysrq
(never a kill of the NPU process). The unit restarts after boot and carries on with the same phase. When a phase's
time is up the next phase is selected and the board rebooted; after the last phase the unit disables itself.
Phases can name the board they run on ("host"), so VENI, VIDI and VICI can share the queue."""
import glob, json, os, re, subprocess, sys, threading, time, urllib.error, urllib.request

HOME = "/home/arduino/llm-bench/soak"
MODELS = "/home/arduino/llm-models"
PLAN, STATE = json.load(open(f"{HOME}/plan.json")), f"{HOME}/plan_state.json"
APPLAB_COMPOSE = "/var/lib/arduino-app-cli/assets/0.13.2/services/arduino/llamacpp/service_compose.yaml"
APPLAB_OVERRIDE = f"{os.path.dirname(os.path.abspath(__file__))}/applab-override.yaml"   # cache off, 7 GB cap
PROMPTS = [
    "Explain in detail how a home router handles NAT, DHCP, DNS and its firewall.",
    "Write a Python function that parses an ISO 8601 date and returns the weekday. Include tests.",
    'Return only JSON: {"room": str, "action": "on"|"off", "brightness": int} for: dim the kitchen lights to 30%.',
    "Summarise the causes of the First World War in five bullet points.",
    "The thermostat reads 19.5C, target 22C, outside -3C. What should the heating schedule be tonight and why?",
]
TOOLS = [{"type": "function", "function": {"name": "set_light", "description": "Set a light",
          "parameters": {"type": "object", "properties": {"room": {"type": "string"}, "brightness": {"type": "integer"}},
                         "required": ["room", "brightness"]}}}]

# Several boards share one plan: a phase runs on the board named in its "host" (VENI when there is none) and the
# others skip it. Every row gets the board's name and kernel.
HOST, KERNEL = os.uname().nodename.upper(), os.uname().release


def mine(i):
    return PLAN[i].get("host", "VENI").upper() == HOST


def next_mine(i):
    """Index of this board's first phase at or after i (len(PLAN) when there is none)."""
    while i < len(PLAN) and not mine(i):
        i += 1
    return i


state = json.load(open(STATE)) if os.path.exists(STATE) else {"phase": 0}
if next_mine(state["phase"]) != state["phase"]:
    state = {"phase": next_mine(state["phase"])}
    json.dump(state, open(STATE, "w")); os.sync()
P = PLAN[state["phase"]] if state["phase"] < len(PLAN) else None
OUT = f"{HOME}/soak-{P['name']}.jsonl" if P else f"{HOME}/soak-done.jsonl"


def log(row):
    row["host"], row["kernel"] = HOST, KERNEL
    row["ts"] = time.strftime("%F %T")
    row["uptime_s"] = int(float(open("/proc/uptime").read().split()[0]))
    open(OUT, "a").write(json.dumps(row) + "\n"); os.sync()


def pinned_mb():
    try:
        for line in open("/sys/kernel/debug/dma_buf/bufinfo"):
            m = re.match(r"Total \d+ objects, (\d+) bytes", line)
            if m:
                return int(m.group(1)) // 1048576
    except Exception:
        return None


def temps():
    t = {}
    for z in glob.glob("/sys/class/thermal/thermal_zone*"):
        try:
            n = open(f"{z}/type").read().strip()
            if n.startswith(("cpu", "nsp", "cdsp", "ddr", "gpu", "aoss-0")):
                t[n] = int(open(f"{z}/temp").read()) // 1000
        except Exception:
            pass
    return {"max_c": max(t.values(), default=None), "nsp_c": max((v for k, v in t.items() if "nsp" in k), default=None),
            "cpu_c": max((v for k, v in t.items() if k.startswith("cpu")), default=None)}


def stop_npu():
    """Stop the compute DSP (cdsp0) from Linux before a reboot. Theory under test: warm reboots that hang in
    firmware are the ones that reset with the DSP still wedged. A stuck stop must not block the reboot, so the
    child is never reaped after the timeout (it may be in D state)."""
    rp = next((r for r in glob.glob("/sys/class/remoteproc/remoteproc*")
               if open(f"{r}/firmware").read().strip().endswith("cdsp0.mbn")), None)
    if not rp or open(f"{rp}/state").read().strip() != "running":
        return
    log({"event": "npu stop", "pinned_mb": pinned_mb()})
    t0 = time.time()
    p = subprocess.Popen(["sh", "-c", f"echo stop > {rp}/state"])
    try:
        res = f"rc={p.wait(30)}"
    except subprocess.TimeoutExpired:
        res = "timeout"
    state = open(f"{rp}/state").read().strip() if res != "timeout" else None   # don't touch a stuck rproc again
    log({"event": "npu stopped", "result": res, "state": state, "s": round(time.time() - t0, 1)})


REBOOTING = False


def _hold_on_error(*exc):
    # The watchdogs reboot from a timer thread while the main thread waits on the server. Stopping the NPU kills the
    # server, the main thread's request fails, and an uncaught error would end the process (and the daemon timer
    # thread with it) before the sysrq reboot. Keep the process alive while a reboot is under way.
    if REBOOTING:
        time.sleep(300)
    sys.__excepthook__(*exc)


sys.excepthook = _hold_on_error


def reboot():
    global REBOOTING
    REBOOTING = True
    try:
        stop_npu()
    except Exception as e:
        log({"event": "npu stop", "result": repr(e)})
    # Through systemd, not sysrq: systemd arms qcom_wdt with RebootWatchdogSec for the last stage of the reboot,
    # so a warm reset that hangs in firmware bites back. That only works with RebootWatchdogSec at or below the
    # driver's 32 s maximum: the boards had 2min, which systemd can't set, so the reboot was never covered
    # (2026-12-25). sysrq "b" skips systemd and the watchdog with it. If the orderly reboot stalls (a process stuck
    # on a wedged NPU), force it after 10 min.
    subprocess.run(["systemctl", "reboot"])
    time.sleep(600)
    log({"event": "reboot stalled, forcing"})
    os.sync()
    subprocess.run(["systemctl", "reboot", "--force", "--force"])


def cpu_bench_ticks():
    """CPU time used so far by llama-bench processes that run without the NPU (-dev none)"""
    t = 0
    for d in glob.glob("/proc/[0-9]*"):
        try:
            if os.path.basename(open(f"{d}/cmdline", "rb").read().split(b"\0")[0]) == b"llama-bench" and \
                    b"\0-dev\0none\0" in open(f"{d}/cmdline", "rb").read():
                f = open(f"{d}/stat").read().rsplit(")", 1)[1].split()
                t += int(f[11]) + int(f[12])
        except (OSError, IndexError, ValueError):
            pass
    return t


NPU_MAX_MODEL = 6e9   # bytes; see the check before llama-server starts


def used_npu(p):
    return p.get("engine", "llama") != "llama" or p.get("dev", "npu") == "npu"


def reboot_because(reason):
    log({"event": "reboot", "reason": reason, "pinned_mb": pinned_mb()})
    reboot()


def live_servers():
    """PIDs of llama-server processes that are still running. The last phase's server is our own child (execv
    keeps the PID), so once it exits it stays a zombie until reaped, and pgrep lists zombies too: that alone sent
    every CPU-to-CPU handoff into the 60 s timeout and a warm reboot (hung the board on 2026-11-27)."""
    while True:
        try:
            if os.waitpid(-1, os.WNOHANG)[0] == 0:
                break
        except ChildProcessError:
            break
    pids = []
    for d in glob.glob("/proc/[0-9]*"):
        try:
            if open(f"{d}/comm").read().strip() == "llama-server" and "\nState:\tZ" not in open(f"{d}/status").read():
                pids.append(int(os.path.basename(d)))
        except OSError:
            pass
    return pids


def holds_npu(pid):
    """True if the process has a FastRPC (NPU) device open. Those must never be killed, only rebooted away."""
    try:
        return any("fastrpc" in os.readlink(f) for f in glob.glob(f"/proc/{pid}/fd/*"))
    except OSError:
        return True


def next_phase(prev):
    """Start the next phase. Reboot only when the last one touched the NPU, or when the next one needs the NPU and
    buffers are still pinned: warm reboots sometimes hang this board in firmware where no watchdog reaches, so
    CPU-only work never reboots. Pinned buffers only get in the way of an NPU load, so a CPU phase runs beside them."""
    if used_npu(prev):
        reboot_because("previous phase used the NPU")
    nxt = next_mine(state["phase"])
    if (pinned_mb() or 0) > 100 and nxt < len(PLAN) and used_npu(PLAN[nxt]):
        reboot_because("buffers left pinned")
    stop_cpu_servers()
    log({"event": "next phase without reboot", "pinned_mb": pinned_mb()})
    os.execv("/usr/bin/python3", ["python3", __file__])


def stop_cpu_servers():
    """Stop llama-server processes that hold no NPU session (SIGTERM, then SIGKILL). The last phase's server
    outlives execv. One that holds the NPU is never killed (fix 7): the board is rebooted instead."""
    subprocess.run(["pkill", "-TERM", "-x", "llama-server"])
    for _ in range(60):
        if not live_servers():
            break
        time.sleep(1)
    else:
        stuck = live_servers()
        if any(holds_npu(p) for p in stuck):
            reboot_because(f"llama-server {stuck} ignored SIGTERM and holds the NPU")
        for p in stuck:
            os.kill(p, 9)
        time.sleep(10)
        if live_servers():
            # Stuck in the kernel. A reboot might hang the board, so stop the runner and leave it up for a person
            log({"event": "runner stopped", "reason": f"llama-server {stuck} survived SIGKILL"})
            subprocess.run(["systemctl", "disable", "veni-soak"])
            os._exit(0)
        log({"event": "killed stuck CPU llama-server", "pids": stuck})


RESETTING = threading.Event()


def reset(reason):
    RESETTING.set()
    log({"event": "wedge", "reason": reason, **temps(), "pinned_mb": pinned_mb()})
    if P is not None and not used_npu(P):
        # A CPU-only phase never reboots: restart the server and resume the phase (code phases skip the task
        # logged as a wedge). execv from a watchdog thread replaces the whole process.
        stop_cpu_servers()
        log({"event": "restart without reboot"})
        time.sleep(30)
        os.execv("/usr/bin/python3", ["python3", __file__])
    reboot()


def save_state():
    json.dump(state, open(STATE, "w")); os.sync()


if P is None:
    subprocess.run(["systemctl", "disable", "veni-soak"])
    raise SystemExit(0)
if "deadline" not in state:
    state["deadline"] = time.time() + P["hours"] * 3600
    save_state()
if time.time() > state["deadline"]:
    # Phase over: move on and reboot, so the next phase starts with a clean NPU
    log({"event": "deadline reached"})
    state = {"phase": state["phase"] + 1}
    save_state()
    if state["phase"] >= len(PLAN):
        subprocess.run(["systemctl", "disable", "veni-soak"])
        raise SystemExit(0)
    next_phase(P)

if P.get("kind") == "suite":
    # Hand the board to the main suite (veni-bench) and watch it: if neither its log nor its newest transcript
    # changes for 15 min, pause the runner (never kill the NPU process) and reset. When the suite has disabled
    # itself the queue is done: move on to the next phase.
    SUITE = "/home/arduino/llm-bench/suite"
    if not state.get("handed"):
        state["handed"] = True; save_state()
        subprocess.run(["systemctl", "enable", "veni-bench"])
        # The suite downloads its own models: a big GGUF left from the previous phase can fill the disk under it
        for f in os.listdir(MODELS):
            if f.endswith((".gguf", ".part")):
                os.remove(f"{MODELS}/{f}")
        log({"event": "handed to suite"})
        prev = PLAN[state["phase"] - 1] if state["phase"] else {}
        if used_npu(prev) or (pinned_mb() or 0) > 100:
            reboot_because("handing a clean NPU to the suite")
        subprocess.run(["systemctl", "start", "--no-block", "veni-bench"])
    last, still = None, 0
    while True:
        time.sleep(30)
        if subprocess.run(["systemctl", "is-enabled", "-q", "veni-bench"]).returncode != 0:
            log({"event": "suite finished"})
            state = {"phase": state["phase"] + 1}; save_state()
            reboot_because("suite finished")
        tr = sorted(glob.glob(f"{SUITE}/logs/*.transcript.jsonl"), key=os.path.getmtime)
        # A download in progress counts as progress: the model directory keeps growing
        models = sum(e.stat().st_size for e in os.scandir(MODELS) if e.is_file())
        # So does a CPU-only llama-bench burning CPU: it prints nothing until it ends, and a 20B run takes an hour
        sig = (os.path.getsize(f"{SUITE}/driver.log"), tr and (tr[-1], os.path.getsize(tr[-1])), models, cpu_bench_ticks())
        still = still + 1 if sig == last else 0
        last = sig
        if still >= 30:
            tail = open(f"{SUITE}/driver.log").read().splitlines()[-1:]
            pid = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", "veni-bench"],
                                 capture_output=True, text=True).stdout.strip()
            if pid and pid != "0":
                os.kill(int(pid), 19)          # SIGSTOP
            open(f"{SUITE}/driver.log", "a").write(time.strftime("%H:%M:%S ") +
                                                   "soak watcher: no progress 15 min, sysrq reset\n")
            reset(f"suite stalled: {tail}")

engine = P.get("engine", "llama")
port = {"llama": 8080, "genie": 9001, "applab": 9999}[engine]
log({"event": "boot", "phase": P, **temps(), "pinned_mb": pinned_mb()})
# Only the engine under test may hold the NPU
if engine != "genie":
    subprocess.run(["docker", "compose", "-f", "/opt/genie/compose.yaml", "stop"], capture_output=True)
if engine != "applab":
    subprocess.run(["docker", "compose", "-p", "veni-applab", "-f", APPLAB_COMPOSE, "-f", APPLAB_OVERRIDE, "stop"], capture_output=True)
srv = None
if engine == "llama":
    model = f"{MODELS}/{P['file']}"
    if not os.path.exists(model):
        # Disk is small: keep only the model of the next phase (if it is the same), re-download the rest later
        nxt_i = next_mine(state["phase"] + 1)
        nxt = PLAN[nxt_i].get("file") if nxt_i < len(PLAN) else None
        for f in os.listdir(MODELS):
            if (f.endswith(".gguf") and f != nxt) or f.endswith(".part"):
                os.remove(f"{MODELS}/{f}")
        if subprocess.run(["curl", "-sSfL", "--retry", "20", "--retry-all-errors", "--retry-delay", "30", "--speed-limit", "4096", "--speed-time", "120", "-C", "-", "-o", model + ".part", P["url"]]).returncode != 0:
            if os.path.exists(model + ".part"):
                os.remove(model + ".part")
            log({"event": "skipped", "reason": "download failed"})
            state = {"phase": state["phase"] + 1}
            save_state(); os.execv("/usr/bin/python3", ["python3", __file__])
        os.rename(model + ".part", model)
    if P.get("dev", "npu") == "npu" and os.path.getsize(model) > NPU_MAX_MODEL:
        # The NPU pins about 1.1x the file size in DMA buffers that the kernel can't reclaim. Ministral 3 14B (7.8 GB
        # file, 8.8 GB pinned) plus llama-server's prompt cache went past the 15 GB of RAM: one OOM kill, then a
        # freeze the watchdog did not reset and that needed a power cycle (VENI 2026-12-30). The cache is off now
        # (--cache-ram 0 below), but nothing that large has been shown to run safely here.
        # The largest model that has run here for days is 5.3 GB (Qwen3.5-9B Q4_0).
        log({"event": "skipped", "reason": f"model is {os.path.getsize(model) / 1e9:.1f} GB, over the NPU limit"})
        state = {"phase": state["phase"] + 1}
        save_state(); os.execv("/usr/bin/python3", ["python3", __file__])
    llama = P.get("llama", "/home/arduino/llama-npu")
    env = dict(os.environ, LD_LIBRARY_PATH=f"{llama}/lib", ADSP_LIBRARY_PATH=f"{llama}/lib",
               GGML_HEXAGON_DEVICES="4", GGML_HEXAGON_MBUF="256,256", **P.get("env", {}))
    dev = ["-dev", "HTP0,HTP1,HTP2,HTP3", "-ngl", "99"] if P.get("dev", "npu") == "npu" else ["-dev", "none", "-ngl", "0"]
    srv = subprocess.Popen([f"{llama}/bin/llama-server", "-m", model, "--alias", "m", *dev, "-fa", "on", "-t", "4",
                            "-c", str(P.get("ctx", 4096)), "--jinja", "--host", "0.0.0.0", "--port", str(port), "--no-webui",
                            # llama-server keeps up to 8 GB of old prompts in host RAM by default (--cache-ram 8192), on
                            # top of what the NPU pins; that ran VENI out of memory with Ministral 3 14B (2026-12-30)
                            *([] if "--cache-ram" in P.get("server_args", []) else ["--cache-ram", "0"]),
                            *P.get("server_args", [])],
                           env=env, stdout=open(f"{HOME}/server-{P['name']}.log", "a"), stderr=subprocess.STDOUT)
elif engine == "genie":
    subprocess.run(["docker", "compose", "-f", "/opt/genie/compose.yaml", "up", "-d"], capture_output=True)
else:
    subprocess.run(["docker", "compose", "-p", "veni-applab", "-f", APPLAB_COMPOSE, "-f", APPLAB_OVERRIDE, "up", "-d"], capture_output=True)


def load_failed(why):
    """The model did not come up. Retry once from a fresh boot; the same failure twice skips the phase."""
    global state
    state["load_fails"] = state.get("load_fails", 0) + 1
    if state["load_fails"] >= 2:
        log({"event": "skipped", "reason": why})
        state = {"phase": state["phase"] + 1}
    save_state(); time.sleep(30); reset(why)


t0 = time.time()
while True:
    try:
        if urllib.request.urlopen(f"http://127.0.0.1:{port}/{'v1/models' if engine == 'genie' else 'health'}",
                                  timeout=2).status == 200:
            break
    except Exception:
        pass
    if (srv is not None and srv.poll() is not None) or time.time() - t0 > 300:
        load_failed(f"server exit at load (rc {srv.returncode})" if srv is not None and srv.poll() is not None
                    else "load timeout")
    time.sleep(2)
log({"event": "up", "load_s": round(time.time() - t0, 1), "pinned_mb": pinned_mb()})
if state.pop("load_fails", None):   # two failures in a row skip a phase, not two in its lifetime
    save_state()

if P.get("kind") == "code":
    # Coding test instead of a soak: every task once, then on to the next phase. A task that hangs the board is
    # logged as a wedge row, so the resumed run after the reset skips it
    import code_bench
    rows = [r for r in map(json.loads, open(OUT)) if "variant" in r]
    done = {(r["lang"], r["variant"], r["task"]) if P.get("langs") else (r["variant"], r["task"]) for r in rows}
    dog = [None]

    def arm():
        def fire():
            v, t = code_bench.CURRENT or ("?", "?")
            lang, _, v = v.rpartition("/")
            log({"variant": v, "task": t, "wedge": True, "hidden": False, **({"lang": lang} if lang else {})})
            reset(f"code {v} {t}: watchdog, no reply in {P.get('watchdog', 420)} s")
        dog[0] = threading.Timer(P.get("watchdog", 420), fire); dog[0].daemon = True; dog[0].start()

    def row(r):
        if RESETTING.is_set():
            return
        dog[0].cancel(); log(r); arm()

    arm()
    try:
        code_bench.run(port, P.get("model", "m"), engine, row, done, P.get("thinking", False), P.get("budget"),
                       P.get("langs"), P.get("variants"))
    except urllib.error.HTTPError as e:
        # App Lab answers /health before its model has loaded, and reports a failed load as HTTP 500 on the first request
        dog[0].cancel()
        load_failed(f"HTTP {e.code} from the server: {e.read()[:200].decode(errors='replace')}")
    except Exception:
        # The watchdog thread is restarting the server (CPU phase): the request in flight ends with a short reply
        # or "connection refused" during its 30 s wait, which used to kill this process first (VENI 2026-12-25).
        # Wait for its execv instead.
        if not RESETTING.is_set():
            raise
    while RESETTING.is_set():
        time.sleep(60)
    dog[0].cancel()
    state["deadline"] = 0; save_state()
    os.execv("/usr/bin/python3", ["python3", __file__])


if P.get("kind") == "serve":
    # Model server for a benchmark driven from another machine (Aider Polyglot, bench/aider/). The driver writes
    # the done flag when it has finished; the deadline is the cap. A dead or unresponsive server resets the board
    # and the phase resumes after the reboot; the driver retries the exercise it was on.
    # /health is not enough: a wedged NPU (dspqueue timeouts, VICI 2026-12-07) kept answering it for 25 h while the
    # request in the slot never moved. So /slots is polled too: time spent busy without a prompt token processed or
    # a token decoded adds up, any progress clears it, and the board is reset once it passes "stall" seconds (default
    # 600) or 3x the longest gap between two progress updates seen so far, whichever is longer. The count only moves
    # per prompt batch, and on the CPU a 2048-token batch at 6k+ context takes over 600 s (30B, 12-09: 205, 360,
    # 510, 660+ s), so a fixed limit reset VIDI every hour on the same long prompt. The driver retries a timed-out
    # request as a new task, so a new task counts as progress only once it has processed something. Idle time
    # neither adds nor clears.
    DONE = f"{HOME}/serve-done-{P['name']}"
    bad, stalled, gap, last, slots_ok = 0, 0, 0, None, True
    while time.time() < state["deadline"] and not os.path.exists(DONE):
        time.sleep(30)
        if srv is not None and srv.poll() is not None:
            reset(f"serve: llama-server exited (rc {srv.returncode})")
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=10)
            bad = 0
        except Exception as e:
            bad += 1
            if bad >= 10:
                reset(f"serve: /health failing for 5 min ({e})")
        if not slots_ok:
            continue
        try:
            s = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/slots", timeout=20))[0]
        except urllib.error.HTTPError as e:
            slots_ok = e.code not in (404, 501)   # /slots disabled or not served by this engine: health only
            continue
        except Exception:
            s = None   # /slots waits on the server's task loop, so a timeout here means it is stuck too
        if s is not None and not s.get("is_processing"):
            continue
        cur = None if s is None else (s.get("id_task"), s.get("n_prompt_tokens_processed", 0)
                                      + sum(t.get("n_decoded", 0) for t in s.get("next_token", [])))
        moved = cur is not None and (cur[1] > last[1] if last is not None and cur[0] == last[0] else cur[1] > 0)
        if cur is not None:
            last = cur
        if moved:
            gap, stalled = max(gap, stalled + 30), 0
        else:
            stalled += 30
        if stalled >= max(P.get("stall", 600), 3 * gap):
            reset(f"serve: no prompt or decode progress for {stalled} s (slot {cur})")
    log({"event": "serve finished", "driver_done": os.path.exists(DONE)})
    state["deadline"] = 0; save_state()
    os.execv("/usr/bin/python3", ["python3", __file__])

def request(n):
    """One streamed request. Returns (latency, ttft, tokens, gen t/s, tool call made)."""
    body = {"model": P.get("model", "m"), "messages": [{"role": "user", "content": PROMPTS[n % len(PROMPTS)]}],
            "max_tokens": 384, "temperature": 0.7, "stream": True, "user": f"soak-{time.time_ns()}"}
    if engine != "genie":
        body["chat_template_kwargs"] = {"enable_thinking": False}
    if n % 7 == 0:
        body.update(messages=[{"role": "user", "content": "Set the bedroom light to 40%."}], tools=TOOLS)
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    s = time.time(); first = None; chunks = 0; tool = False; timings = None
    with urllib.request.urlopen(req, timeout=300) as r:
        for line in r:
            line = line.decode().strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            d = json.loads(line[5:])
            timings = d.get("timings") or timings
            for c in d.get("choices") or []:
                dl = c.get("delta") or {}
                if dl.get("content") or dl.get("tool_calls"):
                    first = first or time.time()
                    chunks += 1
                tool = tool or bool(dl.get("tool_calls"))
    end = time.time()
    if timings:
        tokens, tps = timings["predicted_n"], timings["predicted_per_second"]
    else:                                 # Genie sends no timings: one streamed chunk per token
        tokens, tps = chunks, (chunks - 1) / (end - first) if first and end > first and chunks > 1 else None
    return end - s, (first - s) if first else None, tokens, tps, tool


n = state.get("n", 0)
fails = 0
while time.time() < state["deadline"]:
    n += 1
    s = time.time()
    # urlopen's timeout is per socket read, and a wedged server can leave the read blocked for hours: a wall-clock
    # watchdog resets regardless of what the socket is doing
    state["n"] = n
    dog = threading.Timer(300, lambda: (save_state(), reset(f"request {n}: watchdog, no reply in 300 s")))
    dog.daemon = True; dog.start()
    try:
        lat, ttft, tokens, tps, tool = request(n)
        dog.cancel()
        fails = 0
        log({"n": n, "ok": True, "lat_s": round(lat, 1), "ttft_s": round(ttft, 2) if ttft else None,
             "gen_tps": round(tps, 2) if tps else None, "tokens": tokens, "tool": tool if n % 7 == 0 else None,
             "pinned_mb": pinned_mb(), **temps()})
    except Exception as e:
        dog.cancel()
        fails += 1
        log({"n": n, "ok": False, "err": str(e)[:200], "lat_s": round(time.time() - s, 1), **temps()})
        if (srv is not None and srv.poll() is not None) or time.time() - s >= 290 or fails >= 3:
            state["n"] = n; save_state()
            reset(f"request {n}: {e}")
    if n % 20 == 0:
        state["n"] = n; save_state()
    time.sleep(2)
state["n"] = n; save_state()
os.execv("/usr/bin/python3", ["python3", __file__])   # handles the deadline: next phase or done
