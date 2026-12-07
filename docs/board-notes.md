# Board setup and stability notes

Arduino VENTUNO Q (Qualcomm QCS8300), Ubuntu image from Arduino. Notes kept while running the benchmark.

> **Historical log.** This is the running log from 2026-11-06 to 11-09, kept as written. Later results supersede
> some of it: the "~4 GB per process" mapping limit was partly llama.cpp's default buffer chunk size (fixed by
> `GGML_HEXAGON_MBUF=256,256`; the real limit is ~3.1 GiB per session, four sessions per process), Gemma 4 E4B runs
> through Arduino's App Lab runner, and the "still queued" items were all run. For current findings see the
> [README](../README.md), [stability fixes](stability-fixes.md) and [environments](../reports/environments.md).

### Canonical telemetry off (2026-11-08)

```bash
sudo systemctl disable --now motd-news.timer apport-autoreport.timer ua-timer.timer \
  apport.service ubuntu-advantage.service pollinate.service kerneloops.service
sudo systemctl mask motd-news.service motd-news.timer apport.service apport-autoreport.timer \
  apport-autoreport.service apport-forward@.service whoopsie.service whoopsie.path \
  pollinate.service ua-timer.timer ua-timer.service ubuntu-advantage.service kerneloops.service
sudo sed -i 's/^ENABLED=1/ENABLED=0/' /etc/default/motd-news
sudo sed -i 's/^enabled=1/enabled=0/' /etc/default/apport
sudo pro config set apt_news=false
```

| What | Called | Now |
|------|--------|-----|
| `motd-news` | login-banner news from Canonical | masked, `ENABLED=0` |
| `apport` / `whoopsie` | crash reports to Canonical | masked, `enabled=0` |
| `kerneloops` | kernel oops reports | masked |
| `pollinate` | entropy from `entropy.ubuntu.com` at boot | masked |
| `ubuntu-advantage` / `ua-timer` | Ubuntu Pro status checks, apt news | masked, `apt_news=false` |

Revert: `systemctl unmask` + `enable` the units and flip the two `/etc/default` flags back.

**Deliberately left on:** apt / `unattended-upgrades`, snapd refresh, `fwupd`, NTP
(`ntp.ubuntu.com`), Arduino's apt repo (`apt-repo.arduino.cc`), `api2.arduino.cc` and
`ghcr.io/arduino` pulls by App CLI. These are the update paths, not telemetry.

### Packages (2026-11-08)

- Booted the already-installed kernel `6.8.0-1089-qcom` (stock image ran `1078`).
- **Arduino Cloud agent blocked**: `arduino-ventunoq` 0.4.0 pulls in `arduino-cloud-connector`,
  so it is pinned to never install. App CLI's NOPASSWD self-update can't pull it in either;
  `arduino-ventunoq` stays on 0.2.0.

  ```
  # /etc/apt/preferences.d/no-arduino-cloud
  Package: arduino-cloud-connector
  Pin: release *
  Pin-Priority: -1
  ```
- `linux-firmware-dragonwing` stays held. Its 20260825 build breaks the NPU (see the LLM
  section); the 20260612 files are what's on disk.

### Desktop off, boots to console (2026-11-08)

GNOME + update-manager + Evolution/tracker held ~800 MB. Stopped and disabled:

```bash
sudo systemctl set-default multi-user.target
sudo systemctl stop gdm
```

Idle RAM used went from ~1.75 GB to ~0.98 GB (14.3 GB available).
Revert: `sudo systemctl set-default graphical.target && sudo systemctl start gdm`.

### Genie LLM API on the LAN (2026-11-08)

`/opt/genie/compose.yaml` runs Qualcomm's `genai-llm-vlm-service:1.5.0` the same way Arduino's
`genie` service does, but bound to `0.0.0.0:9001`, `restart: unless-stopped`, and one model
loaded at a time (`MAX_ACTIVE_MODELS=1`). **No auth, LAN only** (board has no public IP; `ufw`
is inactive).

- Endpoint: `http://<board-ip>:9001/v1` (OpenAI-compatible: `/v1/models`,
  `/v1/chat/completions`, streaming supported)
- Models dir: `/var/lib/arduino-app-cli/models/genai/` (every Genie bundle in there is listed)
- Manage: `docker compose -f /opt/genie/compose.yaml up -d | down | logs -f`

```bash
curl http://<board-ip>:9001/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"qwen3_4b_instruct_2507","messages":[{"role":"user","content":"hi"}]}'
```

Genie bundles are fetched with Arduino's downloader container (needs no AI Hub account):

```bash
docker run --rm -v /var/lib/arduino-app-cli/models/genai:/models \
  -e model_type=genie -e model_name=qwen3_8b -e models_repository=genai \
  -e model_directory=qwen3_8b-genie-w4a16-qualcomm_qcs8275 \
  -e quantization=w4a16 -e chipset=qualcomm-qcs8275 \
  --entrypoint /app/ai_hub/ai_hub_model_downloader.sh \
  ghcr.io/arduino/app-bricks/models-downloader:0.13.2
```

### NPU crash guards (2026-11-08)

After a crash-looping llama-server leaked 7.4 GB of fastrpc DMA-bufs and the board froze on
reboot (no log after `systemd-shutdown` SIGTERM, needed a manual power cycle):

- `/usr/local/sbin/npu-precheck.sh` refuses to start when more than 1500 MB of DMA-buf is already
  pinned (`NPU_DMABUF_LIMIT_MB` overrides). Leaked buffers only come back with a reboot.
- `llama-server.service`: `ExecStartPre=+/usr/local/sbin/npu-precheck.sh`, `-c 4096` (8192 OOMs the
  NPU mapping), `RestartSec=30`, `StartLimitIntervalSec=300` / `StartLimitBurst=2` in `[Unit]`.
  Never auto-restart an NPU service without a cap.
- `/etc/systemd/system.conf.d/10-watchdog.conf`: `RuntimeWatchdogSec=30s`, `RebootWatchdogSec=2min`
  on `qcom_wdt` (stock: 10 min on reboot only).
- `/etc/sysctl.d/90-hang-panic.conf`: `kernel.panic=10`, `softlockup_panic=1`,
  `hung_task_panic=1` with `hung_task_timeout_secs=120` (was 300 until 2026-11-09), so a stuck task panics and reboots.
- Crash logs: `efi_pstore` loaded at boot (`/etc/modules-load.d/efi-pstore.conf`), panic dumps are
  archived by `systemd-pstore` to `/var/lib/systemd/pstore/`. Not proven yet that this UEFI keeps
  the variables. Wi-Fi can't do netconsole; serial is `ttyMSM0` 115200.
- Docker would not help here: the leak is in the kernel driver that containers share.

Second freeze (2026-11-08 22:16 UTC): the suite's 5th self-reboot, with 833 MB still pinned, hung
after journald stopped, same as the first one. It stayed hung until the power cycle the next morning.
There is no RTC, so the boot after that started with the old clock, and the driver log shows a fake
10 h gap until NTP synced at 08:34. The `RebootWatchdogSec` above never fired because the
kernel's watchdog core defaults to `stop_on_reboot=Y` and disarms `qcom_wdt` as the reboot starts.
Fix: `/etc/default/grub.d/99-zz-watchdog-reboot.cfg` adds `watchdog.stop_on_reboot=0`, so a hung
warm reboot now gets reset by the hardware watchdog within about 30 s. Confirmed active after a
reboot (`/sys/module/watchdog/parameters/stop_on_reboot` = 0). Not yet seen rescuing a real hang.
Reboots 1 to 4 that night, at lower pinned memory, were all fine.

## LLM benchmark (2026-11-08)

Two NPU runtimes ship with the board: Arduino's **llama.cpp NPU runner**
(`ghcr.io/arduino/app-bricks/llamacpp-npu-runner:0.13.2`, any GGUF, port 9999) and Qualcomm's
**Genie** service (`genai-llm-vlm-service:1.5.0`, AI Hub pre-compiled models only, OpenAI-style
API on port 9001). Both were run with the same devices, mounts and limits as Arduino's own
compose files (`/var/lib/arduino-app-cli/assets/0.13.2/services/arduino/{llamacpp,genie}/`).
The pre-pulled runner `0.11.2` cannot open an NPU session (`error 0x80000406`); use `0.13.2`.

| Model | Runtime | Device | Prompt t/s | Gen t/s | Peak RAM used |
|-------|---------|--------|-----------:|--------:|--------------:|
| Qwen3-4B Instruct 2507 (w4a16) | Genie | NPU | — (TTFT 0.11 s, 30-token prompt) | **16.5** | ~8.8 GB |
| Qwen3-8B (w4a16, 5 parts, 5.2 GB) | Genie | NPU | fails to load | — | — |
| Qwen3-VL-8B Instruct (w4a16, 6.9 GB) | Genie | NPU | fails to load | — | — |
| Qwen3-8B Q4_0 (bartowski GGUF) | llama.cpp | NPU | fails to load | — | — |
| Qwen3-8B Q4_0 | llama.cpp | CPU (cores 0-3) | 18.5 | 3.8 ± 2.2 | ~6.2 GB |
| Qwen3-14B Q4_0 | llama.cpp | NPU | fails to load | — | — |
| Qwen3-14B Q4_0 | llama.cpp | CPU (cores 0-3) | 9.2 | 2.7 ± 0.5 | ~9.6 GB |

- llama.cpp: `llama-bench -p 512 -n 128 -r 2 -t 4`, `-fa on` for NPU runs. Peak RAM is
  system-wide `used` (baseline ~1.8 GB).
- Genie: 3 streamed requests of 256 tokens; the first one includes the ~23 s model load.
- **llama.cpp's Hexagon backend (marked experimental) runs out of NPU-mappable memory at
  roughly 4 GB** (`rpcmem_alloc failed`). Splitting across two sessions (`GGML_HEXAGON_NDEV=2`)
  fails too. That matches Arduino only listing ≤4B models for llama.cpp on this board.
- **Genie 8B fails the same way**: Qwen3-8B maps 4 of 5 parts, then
  `fastrpc memory map ... length 876609536 failed` / `Could not map shared weights buffer`, and
  the kernel logs `qcom,fastrpc-cb ... compute-cb@N: failed to map buffer`. The NPU's IOMMU
  mapping tops out around 4 GB per process, so Arduino's advertised Qwen 3-VL-8B does not run
  on this board either. Tried on 2026-11-08, none of it helped:
  - kernel `6.8.0-1089-qcom` (now booted, kept): 8B still fails, 4B fine.
  - `linux-firmware-dragonwing` 20260825 (new `cdsp0.mbn` + `fastrpc_shell_3`): **regression**,
    even the 4B fails to map. Rolled back by restoring the 20260612 files from
    `/var/backups/fw-guard/dragonwing-20260612-files.tar` + `update-initramfs -u`.
    **dpkg still records 20260825** (the old .deb is gone from the repo) and the package is on
    hold, so apt won't touch it; just don't `apt-mark unhold` it. The disabled one-shot
    rollback guard is in `/usr/local/sbin/fw-guard.sh` / `fw-guard.service`.
- Genie lists only 8B as its largest build for `qualcomm-qcs8275` (Qwen3-8B, Qwen3-VL-8B);
  Llama / Mistral / Falcon / Granite are licence-gated. GPT-OSS-20B exists only as GenieX
  (llama.cpp).
- **8B does run on the NPU with current upstream llama.cpp split over several sessions**
  (2026-11-08). Prebuilt from [ThinkOffApp/ventuno](https://github.com/ThinkOffApp/ventuno)
  release `v0.1-7fe450e` (`pkg-linux-7fe450e.tgz`, sha256 `3940dbafd8e2…38e7eb`), installed
  without sudo into `~/llama-npu` (its `build/install-on-ventuno.sh` just untars and symlinks
  `libcdsprpc.so`). A socket monitor on every `~/llama-npu` process saw **no network
  connections** during install, device probe or the benchmark. Arduino's runner fails because
  its script sets `GGML_HEXAGON_NDEV`; ggml itself reads `GGML_HEXAGON_DEVICES`.

  ```bash
  D=~/llama-npu; export LD_LIBRARY_PATH=$D/lib ADSP_LIBRARY_PATH=$D/lib
  GGML_HEXAGON_DEVICES=3 taskset -c 0-3 $D/bin/llama-bench -m Qwen_Qwen3-8B-Q4_0.gguf \
    -dev HTP0/HTP1/HTP2 -ngl 99 -t 4 -fa 1 -p 512 -n 128 -r 2
  ```

  | Model | Runtime | Device | Prompt t/s | Gen t/s | Peak RAM used |
  |-------|---------|--------|-----------:|--------:|--------------:|
  | Qwen3-8B Q4_0 (bartowski) | upstream llama.cpp `7fe450e` | NPU, 3 sessions | **266.7** | **7.8** | ~6.5 GB |

  Generation is memory-bandwidth bound (~7-8 t/s for 8B), but prompt reading is 14x the CPU.

  **What "3 sessions" means and what it unlocks:** there is one NPU. The ~3.5 GB cap is per
  fastrpc session, so `GGML_HEXAGON_DEVICES=N` opens N sessions on the same NPU and llama.cpp
  splits the layers across them (HTP0 → HTP1 → HTP2, run in sequence, not in parallel). It is a
  fit fix, not a speed-up. With that, the ceiling becomes RAM: ~14 GB free headless, minus KV
  cache and headroom ≈ **10-11 GB of GGUF max** (a 13.7 GB model OOMs per ThinkOffApp).
  Generation speed scales roughly with bytes read per token: dense 14B Q4_0 (~8.5 GB) should
  land around 4 t/s; MoE models (few active params per token) are the way to get bigger
  without the speed falling off a cliff.
- **NPU buffer leak:** after a failed or killed NPU load, the DMA buffers stay pinned
  (4.9 GB seen in `/sys/kernel/debug/dma_buf/bufinfo` with nothing running) and later loads
  fail to map. Known fastrpc bug, fixed in Toradex's Torizon BSP but not in Ubuntu's `qcom`
  kernel. **Reboot after any crashed NPU load.**
- Takeaway: Genie Qwen3-4B (16.5 t/s) for chat speed; upstream llama.cpp Qwen3-8B (7.8 t/s)
  when quality matters more. CPU-only runs are too slow
  to bother with; the GGUFs were deleted.
- Benchmark scripts and raw results are in `~/llm-bench` on the board.

## Overnight LLM suite (2026-11-08/09, stopped, 31 results)

Full results, raw JSON, request/reply transcripts and the runner live in
[README](../README.md). The tables below are the early partial snapshot.

Exact kernel, modules, firmware and llama.cpp/Genie versions are in the results file's
"Test environment" section. No newer kernel exists; 1089 already has the known fastrpc fixes.

Incidents on 2026-11-09 (all NPU, kernel 6.8.0-1089-qcom):
- Granite 4.2 8B llama-bench wedged the NPU (`dspqueue wait_signal_locked` timeouts) for 48 min.
  I SIGKILLed it, the suite's reboot went through fine, then the board hard-froze ~15 s into the
  Granite 4.2 server load. The hardware watchdog did not reset it, so it needed a power cycle.
- Llama 3.2 3B llama-server stalled mid-reply at token 196 (NPU stopped answering). The suite was
  paused before its 30 min guard could kill it, and the board was powered off cleanly.
- Takeaway: the NPU can wedge on any model size, and killing or tearing down a wedged session can
  freeze the box. Only run NPU work when someone can power-cycle it, or behind an HA smart plug,
  until there's a kernel with fastrpc fixes. Skipped NPU benches are marked `skipped-unsafe`.
- Suite reboots now go through sysrq (`s`ync, `u`nmount read-only, re`b`oot) instead of `systemctl reboot`,
  so the kernel never runs the fastrpc teardown that hangs. Likely cause per research: unmerged
  "misc: fastrpc: fix context leak and hang on signal-interrupted invoke" (2026, not in 1089).
- The suite (`veni-bench.service`) is disabled. `suite.py` now stops itself instead of killing a
  llama-bench that runs past 15 min.

Freeze on 2026-11-16 (CPU only, no NPU involved): gpt-oss-20b (MXFP4, 12.1 GB file, mmap'd) had run
the coding test for 3 h at a steady 8.5 t/s on a 15 GB board with no swap. At about 23:33 UTC it
dropped to 0.9 t/s from the first token of a new reply, which looks like the kernel evicting model
pages and reading them back from eMMC on every token. At 23:57 an ssh login started the desktop user
session (pipewire, wireplumber, snap helpers), the journal stops 30 s later, and the board was off
the network (no ping, no ARP on Wi-Fi) until a power cycle 9.5 h later. Nothing reset it: the box was
most likely livelocked in memory reclaim rather than frozen, so PID 1 still fed the watchdog, no task
sat in D state long enough for `hung_task_panic`, and the OOM killer never ran because the pages were
file-backed. Fixes:
- `--load-mode mmap+mlock` for the gpt-oss-20b and Qwen3-30B-A3B runs (`plan.json` and the suite's
  server items), so the weights can't be evicted. This llama.cpp build no longer has `--mlock`; my
  first try with it made llama-server exit at load twice, and the runner skipped Qwen3-30B. Both
  models are queued again with the right flag, next to their multi-language runs so the file is reused.
  (Later reversed for gpt-oss-20b: with mlock it ran out of memory at load, so it loads with plain mmap
  from 2026-12-03; see below and [stability fixes §16](stability-fixes.md).)
- `MemoryMax=13G` on `veni-soak` and `veni-bench` (13.5G since 2026-12-03). A model plus KV cache that doesn't fit now gets
  OOM-killed inside the service and the phase fails cleanly, with ~2 GB always left for the OS.
- Masked the pipewire, pipewire-pulse, wireplumber and filter-chain user units (`systemctl --global
  mask`); the board is headless and each ssh login was starting them.

Wi-Fi drops (2026-11-17): the board is on Wi-Fi only (`end0` has no cable), and it preferred a 5 GHz
network on channel 100 (5500 MHz). That is a DFS channel, which the access point must leave whenever it
detects radar. On one boot the AP vanished at 99 s (beacon loss, `ssid-not-found`) and the board was off
the network for about 150 s until NetworkManager fell back to 2.4 GHz. A drop like that looks the same
as a freeze from outside (no ping, no ARP), so some of the "freezes" may have been the network while the
benchmarks kept running, and a drop in the middle of a model download made curl give up and the phase
get skipped. Fixes:
- The 2.4 GHz connection now has the higher autoconnect priority.
- `tools/board/net-watchdog.{sh,service,timer}` (in `/usr/local/sbin` and `/etc/systemd/system`):
  pings the gateway every minute; after 3 failures it brings up the connection named in
  `/etc/default/net-watchdog`, after 6 it restarts NetworkManager, then toggles the radio. It never
  reboots. Its journal lines also show afterwards whether the board was alive during an outage.
- Downloads in `soak.py` and `suite.py` retry 20 times, 30 s apart, on any error and resume the
  partial file (`curl --retry-all-errors -C -`).
- Still worth doing: an Ethernet cable on `end0`, or moving the AP's 5 GHz radio to a non-DFS channel
  (36 to 48).

Later the same morning the board looked frozen again for 13 min, but the watchdog's journal shows it
was up the whole time. The link never reported a disconnect, yet nothing got through (silent ath11k
data-path stall). Restarting NetworkManager reassociated but DHCP still got no answer; switching the
radio off and on fixed it at once. Fixes:
- Wi-Fi power save off (`tools/board/wifi-powersave-off.conf` in `/etc/NetworkManager/conf.d/`, and
  `802-11-wireless.powersave 2` on both connections), the usual trigger for these ath11k stalls.
- The network watchdog now toggles the radio after 2 failed minutes instead of 10.
- curl gives up on a transfer that moves under 4 KB/s for 2 min and resumes it (`--speed-limit`),
  instead of hanging forever on a dead connection. The soak runner, which resets the board when the
  suite shows no progress for 15 min, now counts a growing model directory as progress. Before this, a
  download stuck by a Wi-Fi stall led to a needless board reset.

The reset that followed (sysrq `s`,`u`,`b` at 10:21) did hang: the journal ends at 10:21:15 and the
next boot is at 11:26, after a power cycle. That makes two warm-reboot hangs on 2026-11-17 (09:52 and
10:21), out of about ten reboots. The hardware watchdog is armed with `stop_on_reboot=0` and still
never fires, so the hang is most likely in the firmware or bootloader, which disarms or never reaches
the watchdog. Linux can't fix that, so the runner now reboots less: `soak.py` only reboots between
phases when the last phase used the NPU (Genie, App Lab or llama.cpp on HTP) or left more than 100 MB
of DMA-buf pinned. After a CPU-only phase it stops the old llama-server with SIGTERM and starts the
next phase in place. That removes about half of the reboots left in the plan. A real cure needs power
control from outside the board (a smart plug with a ping check).

Same day, afternoon: the suite stopped itself on Qwen2.5-Coder-7B's CPU llama-bench, because its 15 min
"NPU wedged" timeout applied to CPU runs too. CPU runs now get 3 h and are killed normally if they overrun,
and the soak watcher counts a CPU-only llama-bench burning CPU as progress. Then Qwen3-30B was OOM-killed by
the 13G cap 26 min into its coding run: llama.cpp's host prompt cache (`--cache-ram`, 8 GB by default) grew
on top of the 10.4 GB of locked weights. The big CPU models now run with `--cache-ram 0` and stay flat at
about 11.5 GB.

Disk full (2026-11-17, evening): the Qwen3-30B GGUF (10.9 GB) was left in place for a later phase while the
suite downloaded DeepSeek and gpt-oss next to it. The disk filled, the download stalled, the soak watcher
reset the board, and Docker could not start on the next boot (`mkdir /var/lib/docker/tmp: no space left`).
The soak now clears the model directory when it hands the board to the suite, and `suite.py` checks the
download size against free space (keeping 1 GB spare) and fails the item instead of filling the disk.

Gemma 4 E4B in App Lab "failed to load" from 2026-11-15 on (`rpcmem_alloc failed` for a 343 MB HTP0
compute buffer). Not the NPU and not the model file (its sha256 matches Hugging Face). App Lab's runner sizes
its Hexagon sessions from every model in its models folder: an App Lab copy of Qwen3-4B, which needs 3
sessions at App Lab's 16k context, made it configure 3 sessions, and Gemma does not fit its buffers that
way (it needs 2). Moving the Qwen3-4B copy out of `/var/lib/arduino-app-cli/models/llamacpp/` (parked in
`llamacpp-parked/`, with the old `models.ini`) brought Gemma back. Also: the Genie container had
`restart: on-failure`, so after a hard reset Docker brought it back and it could hold NPU memory during
another phase. It is `restart: "no"` now; the soak starts it for Genie phases.

Second suite pass (2026-11-17, night): two more resets. gpt-oss's server item went silent for 15 min while
loading with `--load-mode mmap+mlock` and the watcher reset the board. After the reset its 12 GB file was still
on disk, so Qwen3-30B's next item failed the free-space check. `suite.py` now deletes unneeded models before
each item, not only after it. The two big MoE models' `.bench.new` items had been queued with kind `bench`
instead of `llamabench`, which `suite.py` runs as a server test, so both have server numbers (plain mmap) but
no llama-bench yet. Those, and Granite-4.2-3B's NPU server run, are queued for a `suite.retry` phase before the
Genie and App Lab soaks.

Freeze on 2026-11-18 (App Lab, Gemma 4 E4B, Go/Rust/TypeScript coding run): the board dropped off the network at
03:02 UTC and stayed there for 13.5 h until a power cycle. This one was not a reboot hang: syslog runs normally up to
03:01:54 and then stops, with no kernel message, no OOM kill and no reset. sysstat shows why. Used memory climbed
by about 30 MB/min from the start of the phase (8.9 GB at 00:10, 11.9 GB at 01:30, 15.2 GB at 03:00) until only
79 MB was available and the page cache was down to 92 MB. With no swap the box livelocked on re-reading the
mmap'd model, PID 1 kept feeding the watchdog, and nothing reset it, the same signature as the gpt-oss freeze on
11-16. The leak is App Lab's own llama-server: the runner leaves `--cache-ram` at its 8 GiB default (one prompt
state kept per request) and its compose file allows 12 GB with `oom_score_adj: -500`, so the 2 GB reserve on our
own units did not cover it. The Python run before it was short enough to finish first.
Fix: `bench/stability/applab-override.yaml` is merged over Arduino's compose file by `soak.py`. It sets
`LLAMA_ARG_CACHE_RAM=0`, a 7 GB memory limit and `oom_score_adj: 300`, so a leak gets killed inside the container
instead of freezing the board. After the change the container stayed flat at 2.9 GB and available memory at
8.07 GB, where before it fell about 45 MB/min. The run resumed where it stopped (rows already logged are skipped).

Idle boards on 2026-12-01/03: two causes. VENI's runner was OOM-killed at 04:06 UTC on 12-01 while loading
gpt-oss-20b with `--load-mode mmap+mlock` (phase 43): 12.1 GB locked plus ~1.5 GB anon and kernel memory is exactly
the old `MemoryMax=13G`, and with `Restart=no` it sat failed for 2.5 days. The limit is now 13.5G, which still
leaves about 1 GB for the OS (it uses ~0.5 GB); mlock stays, because plain mmap is what livelocked the board on
11-16. Second, unattended-upgrades runs needrestart every morning around 06:20-06:50 and it restarted `veni-soak`
mid-phase on VICI (12-01 and 12-02) and VIDI (12-03). On a CPU phase that only costs a reload, but on VICI it killed
the NPU llama-server of the Aider Qwen3-4B run, the reload failed twice with `fastrpc_mmap failed` (9 GB still
pinned) and the runner skipped the phase with 6 of 225 exercises done. `tools/board/needrestart-veni.conf` goes in
`/etc/needrestart/conf.d/` so apt never restarts the runners. The Aider Qwen3-4B phase (47) runs again on VICI;
Bonsai moves from VENI to VIDI (phase 49), after VIDI's Aider Qwen3-30B run, which gets a 48 h continuation
(phase 48, same name, so the driver carries on) because at ~2 exercises/h it won't finish inside its 96 h cap.

gpt-oss and mlock again (2026-12-03): with the higher cap, phase 44 (gpt-oss Go/Rust/TypeScript) still died at load
three times in 7 minutes with `mmap+mlock` (twice `llama-server` rc -9, once the whole unit OOM-killed). The kernel
log has the reason: 11.8 GB of file pages locked plus about 3 GB of anonymous memory for the CPU-repacked weights,
`anon-rss:3117348kB, file-rss:11827456kB`. Both gpt-oss phases now load with plain mmap and `--cache-ram 0`, the
same load mode as its 11-15/16 Python rows; the Go/Rust/TypeScript run then finished 232 tasks in 11.8 h without a
problem. Phase 43 (the 2 missing Python tasks) had already passed its deadline while the runner sat failed, so those
2 tasks were never run. They were queued once more and ran on 2026-12-07 in 9 minutes (both pass the hidden tests).

Aider results lost (2026-12-04): the Aider driver ran on a workstation, not on the boards, and kept its work
directory in `~/.cache/veni-aider`. That machine rebooted into an OS upgrade on 12-04 at 14:00 UTC and the directory
was gone afterwards, with every exercise result and chat log of the Qwen3-30B (phase 46) and Qwen3-4B (phase 47)
runs. Nothing had been copied into `results/aider/` yet. The boards kept serving until their deadlines (VIDI's
phase 48 to 12-06 14:06, VICI's phase 47 to 12-06 14:09) with no client: the 30B's server log shows 649 requests
over its first three boots and none in phase 48. Only the boards' phase logs are kept. A rerun should keep the work
directory somewhere that survives a reboot and copy results out as they finish.

Queue finished 2026-12-07: Ternary-Bonsai-2.5-27B's Python coding run (phase 49, VIDI) ended at 03:02 UTC, and all
three boards are at the end of the plan (`plan_state` 50).

`~/llm-bench/suite/suite.py` runs as `veni-bench.service`, one item at a time, and disables itself when
the queue is done. Per model: `llama-bench` (pp512/tg128, empty and 2048-token context, 3 reps)
and a server pass through the OpenAI API. Server pass: load time, generation speed, prefill on a 1.7k-token prompt with a
needle, 7 tool-calling cases (pick tool, args, date format, no-tool, parallel calls, use tool result),
JSON schema output, 12-question quiz, 4 vision images where supported. Qwen3 thinking off.
All llama.cpp runs: upstream `7fe450e`, Q4_0, 4 HTP sessions, `-c 4096`, `-fa on`, `-t 4` on cores
0-3. Reboots when more than 1.2 GB of DMA-buf is pinned. Raw data: `results.jsonl`, request/reply transcripts in
`logs/*.transcript.jsonl`.

Partial results (17 of 51 items, 22:11):

| Model | Dev | Load | Gen t/s | Long-prompt prefill t/s | Tools | JSON | Quiz | Needle | Vision | Peak RAM |
|---|---|---:|---:|---:|---:|:-:|---:|:-:|---:|---:|
| Qwen3-4B-2507 | NPU | 6 s | 12.6 | 395 | 7/7 | ✓ | 12/12 | ✓ | – | 6.3 GB |
| Qwen3-4B-2507 | CPU | 8 s | 9.9 | 28 | 7/7 | ✓ | 11/12 | ✓ | – | 5.4 GB |
| Qwen3-8B | NPU | 58 s | 7.6 | 250 | 7/7 | ✓ | 10/12 | ✓ | – | 7.4 GB |
| LFM2-8B-A1B (MoE) | NPU | 8 s | 23.5 | 511 | 6/7 | ✓ | 10/12 | ✓ | – | 6.7 GB |
| LFM2-8B-A1B (MoE) | CPU | 8 s | 24.5 | 49 | 6/7 | ✓ | 10/12 | ✓ | – | 5.5 GB |
| Phi-4-mini | NPU | 6 s | 14.0 | 457 | 2/7 | ✓ | 9/12 | ✓ | – | 5.4 GB |
| Gemma 3 4B | NPU | 18 s | 13.3 | 446 | 1/7 | ✓ | 12/12 | ✓ | 4/4 | 7.0 GB |
| Granite 4.0 H Tiny | NPU | 54 s | hung on first request (20 min, needed SIGKILL) | | | | | | | 8.6 GB |

llama-bench (t/s):

| Model | Dev | pp512 | tg128 | pp512 @2k ctx | tg128 @2k ctx |
|---|---|---:|---:|---:|---:|
| Qwen3-4B-2507 | NPU | 441 | 13.0 | 330 | 9.2 |
| Qwen3-4B-2507 | CPU | 34 | 10.2 | 21 | 5.1 |
| LFM2-8B-A1B | NPU | 555 | 24.9 | 536 | 22.4 |
| LFM2-8B-A1B | CPU | 51 | 25.1 | 47 | 7.8 |
| Phi-4-mini | NPU | 502 | 13.7 | 398 | 10.5 |
| Qwen3-VL-4B | NPU | 431 | 13.0 | 323 | 9.2 |

Qwen3-8B, Granite H Tiny and Gemma 3 4B failed llama-bench with `fastrpc_mmap failed`. The 2048-depth
run needs more mapping, and their server tests worked. Depth-0 retries on a fresh boot are queued.

Takeaways so far:
- Qwen3-4B-2507 on the NPU is the best all-rounder (perfect tools and quiz, 12.6 t/s, 6 s load) and
  beats Qwen3-8B everywhere.
- LFM2-8B-A1B generates as fast on CPU as on NPU (~24 t/s, memory-bandwidth bound). The NPU wins
  10-14x on prefill and holds speed with 2k context; on CPU, tg drops to 7.8.
- Gemma 3 4B: best vision so far, but it can't do tool calls. Phi-4-mini is weak at tools too.

Still queued: Qwen3-VL-4B/8B, LFM2-VL-1.6B, Qwen3.5-4B/9B, Gemma 4 E4B, Granite 4.2 8B,
Ministral 3 8B, Llama 3.2 3B, LFM2.5-1.2B, Phi-mini-MoE, OLMoE-1B-7B, Genie Qwen3-4B / VL-8B,
transcript reruns, depth-0 retries.

