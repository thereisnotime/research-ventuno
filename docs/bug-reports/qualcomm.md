# QCS8300: warm reset hangs in firmware after cDSP/fastrpc use, and fastrpc leaks DMA-bufs on teardown

**Filed:** 2026-12-17 as [qualcomm-linux/kernel#1664](https://github.com/qualcomm-linux/kernel/issues/1664)
(warm reset hang) and [qualcomm/fastrpc#448](https://github.com/qualcomm/fastrpc/issues/448) (DMA-buf leak).
The fastrpc part also belongs on linux-arm-msm.

---

**Platform**

- QCS8300 (Arduino VENTUNO Q, DT model "Qualcomm Technologies, Inc. Monaco Monza addons"), 16 GB LPDDR, 3 boards
- Ubuntu 24.04.5, kernels `6.8.0-1089-qcom` and `6.8.0-1093-qcom`, `linux-firmware-dragonwing` 20260612
  (`qcom/qcs8300/cdsp0.mbn`), `qcom-fastrpc1` 1.0.15+repack2
- Workload: llama.cpp with the Hexagon HTP backend (upstream `7fe450e`, `d5bbcd1`) and Genie, 1 to 4 fastrpc
  sessions per process
- `qcom_scm download_mode=off`, reboot mode cold, `watchdog.stop_on_reboot=0`, `qcom_wdt` armed at 30 s

**Issue 1: warm reset sometimes never completes**

A reboot through sysrq (`s`, `u`, `b`, so `emergency_restart()`, no device shutdown) usually works. Sometimes
the SoC never comes back: no boot and no network, for hours (6 h and 28 h in December) until
power is removed. We saw 8 of these on 3 boards between 2026-11-08 and 2026-12-15, in roughly 190 recorded boots.
Nearly all came after a session that used the cDSP. On 2026-12-15 the cDSP had been stopped cleanly through
remoteproc right before the reset (`remoteproc1` `26300000.remoteproc` state `offline`, rc 0), and the reset still
hung.

`qcom_wdt` stays armed through the reboot (`stop_on_reboot=0`, `RebootWatchdogSec=2min`) and never bites. So the
hang seems to be after Linux hands over to PSCI SYSTEM_RESET, in TZ or XBL, or in something that holds the bark/bite
off. Questions:

- Is there a known issue with warm reset on QCS8300 after cDSP or SMMU context-bank use, and a firmware fix?
- Does PSCI reset disable the APSS watchdog? If so, what is supposed to recover a hung reset?
- The PMK8350 PON block has a watchdog (S2 bark/bite). The upstream DT for this board has no node for it and
  `pm8916_wdt` doesn't match the PMK8350 register layout. Is there a supported way to use it as a last-resort reset?

**Issue 2: fastrpc leaks pinned DMA-bufs when a process with HTP sessions exits**

When an HTP session stops responding (llama.cpp logs `dspqueue_cpu.c:1864::error: 0xc ... wait_signal_locked(...)`
about once a second) and the process is killed, 5-6 GB of DMA-bufs stay attached to the `qcom,fastrpc-cb`
compute-cb devices with no owner (`/sys/kernel/debug/dma_buf/bufinfo`). A remoteproc stop/start of the cDSP restarts
the DSP fine but does not release them. New sessions then fail with `fastrpc_mmap failed` / `compute-cb@N: failed to
map buffer`. Only a reboot frees the memory, and that reboot runs into issue 1.

On process exit the kernel logs `refcount_warn_saturate` from `fastrpc_user_free` called by
`fastrpc_device_release`, so the driver loses count of its references on teardown. This fits the unmerged patch
"misc: fastrpc: fix context leak and hang on signal-interrupted invoke". Is that, or another fix, going into the
Qualcomm Linux / Ubuntu qcom kernels?

The wedges themselves (dspqueue wait timeouts) happen at random, across model sizes from 3B to 9B. With 9B models
they come every 20-30 requests. If there is DSP-side logging we can turn on to show why the queue stops, we can
capture it.

**Issue 3: firmware regression**

`linux-firmware-dragonwing` 20260825 (new `cdsp0.mbn` and `fastrpc_shell_3`) breaks HTP memory mapping. A Qwen3-4B
model that maps fine with the 20260612 files fails to map with the newer ones. We rolled back and hold the package.

**Reproduction**

1. Run llama-server with `-dev HTP0 -ngl 99` and a 4B-9B Q4_0 model. Send requests continuously until it logs the
   dspqueue errors. With Qwen3.5-9B this takes under an hour.
2. Kill it. Check `bufinfo`: the buffers stay pinned.
3. `echo s > /proc/sysrq-trigger; echo u > ...; echo b > ...`. Repeat across wedges. Expect a reset that never
   completes within a few dozen cycles.

Full logs, runner code and per-incident notes: https://github.com/thereisnotime/research-ventuno (`docs/board-notes.md`, `docs/stability-fixes.md`).
We can provide a serial console capture of a hung reset, or run debug firmware, if that helps.
