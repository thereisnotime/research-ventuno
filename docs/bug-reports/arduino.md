# VENTUNO Q: NPU inference wedges and warm reboots hang the board until power is cut

**Where to file:** Arduino support ticket (VENTUNO Q), and/or the VENTUNO Q category on forum.arduino.cc.

---

**Summary**

We ran LLM inference on three VENTUNO Q boards for five weeks (2026-11-08 to 2026-12-15). On the Hexagon NPU the
boards are not usable unattended:

1. llama.cpp on the NPU stops responding mid-generation at random, on every model size we tried (1.2B to 9B).
2. After a wedge, the killed process leaves 5-6 GB of DMA buffers pinned. Only a reboot frees them.
3. That reboot sometimes hangs the board hard (8 hangs in roughly 190 recorded boots). The board stays dead (no network, no reset) until
   someone unplugs it. We needed 8 manual power cycles for reboot hangs. The longest one left a board dead for 36 hours.

The SoC watchdog (`qcom_wdt`) is armed through the reboot and never resets the board. CPU-only workloads that don't
reboot never hung (one board ran 6 days straight).

**Boards and software**

- 3x Arduino VENTUNO Q (QCS8300, DT model "Qualcomm Technologies, Inc. Monaco Monza addons"), Arduino's
  Ubuntu 24.04.5 image, headless (`multi-user.target`)
- Kernels `6.8.0-1089-qcom` and `6.8.0-1093-qcom` (both reproduce), `linux-firmware-dragonwing` 20260612,
  `qcom-fastrpc1` 1.0.15+repack2, `arduino-ventunoq` 0.4.0
- `linux-firmware-dragonwing` 20260825 is held back because it broke NPU memory mapping (a 4B model no longer
  loaded). This is a separate regression worth checking.
- Kernel cmdline adds `watchdog.stop_on_reboot=0`. systemd `RuntimeWatchdogSec=30s`, `RebootWatchdogSec=2min`.
- llama.cpp with the Hexagon backend (upstream builds `7fe450e`, `d5bbcd1`, and the Arduino App Lab runner), plus
  Qualcomm Genie via App Lab

**1. NPU wedges during inference**

llama-server stops producing tokens and logs this about once a second, indefinitely:

```
dspqueue_cpu.c:1864::error: 0xc ... wait_signal_locked(...)
```

Seen with Llama 3.2 3B, Qwen3-4B, Qwen3.5-4B/9B, Ministral 3 8B, Qwen3-VL-8B and Granite 4.2 8B.
Qwen3-4B-Instruct-2507 wedged twice in a 12-hour soak. Qwen3.5-9B wedged 26 times in 645 requests.
`GGML_HEXAGON_MBUF=256,256`, the setting your App Lab runner uses, fixes the load-time `fastrpc_mmap failed`
errors but not these wedges.

**2. Pinned memory after the process exits**

After a wedged llama-server exits, about 5-6 GB of DMA-bufs (54 buffers in one case) stay attached to the fastrpc
compute-cb devices, owned by no process (`/sys/kernel/debug/dma_buf/bufinfo`). Restarting the cdsp through
remoteproc (`echo stop` / `echo start` on `remoteproc1`) works, but it does not free them. The next NPU load then
fails with `fastrpc_mmap failed`. On exit the kernel logs a `refcount_warn_saturate` warning in
`fastrpc_user_free`, called from `fastrpc_device_release`.

**3. Warm reboot hangs**

We reboot with sysrq (`s`, `u`, `b`), because `systemctl reboot` can hang tearing down fastrpc sessions. Most of
these reboots work. Some hang after the sysrq `b`: the journal ends normally, the board never comes back and nothing
answers on the network. It stays that way for hours until power is cut. Dates:
2026-11-08 (x2), 11-17 (x2), 11-27, 12-09, 12-13 (28 hours dead) and 12-15 (6 hours).

On 12-15 we stopped the cdsp cleanly (`remoteproc1` state `offline`, rc 0) right before the reboot. It still hung.
Because sysrq `b` skips the kernel's device shutdown and goes straight to PSCI reset, and the 30 s hardware
watchdog never fires, the hang looks like it is in the reset path below Linux (TrustZone or XBL). The 11-27
hang came after a CPU-only phase, so NPU use makes the hangs much more frequent but may not be the only trigger.

The PMIC (PMK8350) has its own watchdog, which could reset the board from outside a hung SoC. Your device tree has
no node for it (`pon@1200` only has pwrkey and resin), and the kernel's `pm8916_wdt` driver doesn't cover this
PMIC. So there is no way to recover these boards remotely.

**Questions**

1. Is the warm reboot hang known? Is there newer boot firmware (XBL/TZ) for the VENTUNO Q that fixes it, and how is
   it installed?
2. Can you enable the PMIC watchdog in the device tree (or document why it can't be used)?
3. Is a kernel with the fastrpc fixes planned? The leak and hang match the unmerged upstream patch "misc: fastrpc:
   fix context leak and hang on signal-interrupted invoke".
4. Why did `linux-firmware-dragonwing` 20260825 break NPU memory mapping that 20260612 handles?
5. Are LLMs on the NPU meant to run continuously on this board? The product page suggests they are, but we could
   not get there.

**Evidence**

All raw logs, per-request results, the runner that does the reboots and the full incident history are public:
https://github.com/thereisnotime/research-ventuno. Incident log: `docs/board-notes.md`; every workaround we tried: `docs/stability-fixes.md`.
We can capture a serial console log (`ttyMSM0`, 115200) of a hang if you tell us which header and settings to use.
