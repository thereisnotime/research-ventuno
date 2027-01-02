# Local LLM inference on the Arduino VENTUNO Q: an empirical evaluation of NPU and CPU backends

- **Hardware:** Arduino VENTUNO Q (Qualcomm QCS8300, Hexagon NPU, 16 GB LPDDR)
- **Engines:** llama.cpp (Hexagon/HTP and CPU backends), Qualcomm Genie (QNN)
- **Data collected:** 2026-11-08 to 2026-12-28 (main suite 11-08 to 11-18; coding, soaks and Aider to 12-28, on three boards from 11-29) · **Status:** complete for the models listed; see §6 for open items

> **Verdict: the VENTUNO Q is not usable for NPU inference without someone standing next to it.** Over five weeks on
> three boards, llama.cpp's NPU path wedged at random on every model size, and the boards froze hard after NPU use
> often enough that every unattended setup tried (hardware watchdog, sysrq reboots, stopping the DSP before reboot)
> still needed a person to pull the power (§5). The "40 TOPS" works out to about 3.5 TOPS with llama.cpp and 8-11
> TOPS with Qualcomm's own runtime (§4.7), and generation is capped by memory bandwidth, so the CPU is nearly as fast
> as the NPU. CPU-only inference was stable (one board ran 6 days without a fault) but slow. If you want a box for
> local LLMs, buy something else.
>
> Reported upstream on 2026-12-17: [qualcomm/fastrpc#448](https://github.com/qualcomm/fastrpc/issues/448)
> (pinned DMA-buf leak after a wedged NPU session) and
> [qualcomm-linux/kernel#1664](https://github.com/qualcomm-linux/kernel/issues/1664) (warm reset hangs after cDSP use).
> The full reports are in [docs/bug-reports/](docs/bug-reports/).
>
> **Update 2026-12-26:** with the newer kernel `6.8.0-1096-qcom` and a newer llama.cpp, the leak after a kill is
> gone and the NPU reruns finished on two boards without a single wedge: three soaks (Qwen3.5-9B wedged 26 times
> in the same run on 1089, Qwen3-4B-2507 froze twice) and 628 coding tasks, with about a dozen reboots that all
> came back on their own. If you have a VENTUNO Q, move to 1096 first. Two days is not five weeks, so treat the
> verdict above as "unusable on 1089, looking fixed on 1096" (§5).

## Abstract

This repository reports an evaluation of small open-weight language models (1.2B to 9B parameters, 4-bit) running
locally on the Arduino VENTUNO Q, a single-board computer built on the Qualcomm QCS8300 SoC. About twenty models and
configurations were tested on three inference paths: llama.cpp with the Hexagon NPU backend, llama.cpp on the Arm
CPU, and Qualcomm's Genie runtime. Each was measured for throughput (prompt processing and generation), memory use,
tool-calling accuracy (7 cases), structured JSON output, a 12-question reasoning quiz, long-context retrieval and,
where supported, image understanding (4 synthetic images). The best overall result was Qwen3-4B-Instruct-2507 on
the NPU (7/7 tools, 12/12 quiz, 12.6 tokens/s); the fastest usable model was LFM2.5-1.2B (29 tokens/s generation,
1264 tokens/s prompt processing). llama.cpp's NPU path was not stable: driver-level wedges occurred at random across
model sizes and in two cases froze the whole board, which is documented together with the mitigations used to finish
the run unattended. In 12-hour soaks Qualcomm's Genie (Qwen3-4B, 16.7 tokens/s) and Arduino's App Lab runner (Gemma 4
E4B) did not freeze, where llama.cpp on the NPU froze twice, so those two and LFM2-8B-A1B on the CPU are the
always-on picks. Even outside inference the boards were not reliable: after NPU use, a warm reboot froze the
board hard three times between 12-09 and 12-15, and neither the SoC watchdog nor stopping the DSP first got it back
without a power cycle, so NPU work was stopped on all three boards. A coding test (41 HumanEval tasks in Python, plus Go, Rust and TypeScript) put gpt-oss-20b on the CPU
first in every language (95% Python, 82-87% in the others) at about 8.5 tokens/s. Against the advertised "up to 40 dense TOPS" for LLMs, prompt processing with llama.cpp reached about
3.5 TOPS (9%) on two different models, with the NPU's matrix engine carrying all of it; Qualcomm's own runtime
reached about 8.3 TOPS (21%) at the same 512-token prompt, and about 10-11 TOPS on longer prompts once its fixed per-request cost is excluded. Generation is limited by memory: the board delivers about 28-30 GB/s, and the NPU
already generates at that limit, so the CPU nearly matches it. Many "out of NPU memory" failures turned out to be llama.cpp's default buffer
chunk size: with `GGML_HEXAGON_MBUF=256,256`, as Arduino's App Lab runner uses, 8-bit and 8B models load. Gemma 4
E4B runs only through Arduino's App Lab runner (7/7 tools), which in turn could not load user-installed Qwen3 models. All raw requests, responses and per-test results are published so every figure can be traced to the
model output it came from.

## 1. Motivation

The VENTUNO Q is marketed as an edge-AI board: eight Arm cores, 16 GB of RAM and a Hexagon NPU at the price of a
small PC. The intended use here is an always-on, LAN-only assistant for home automation that must (a) call tools
reliably, (b) read short text and simple images, and (c) answer at interactive speed, without cloud services or a
discrete GPU. Vendor material does not answer the practical questions this raises:

1. Which model and which engine (Genie or llama.cpp's Hexagon backend) give the best accuracy per unit of latency?
2. How large is the NPU's advantage over the CPU, for prompt processing and for generation?
3. Is the NPU stack stable enough for 24/7 operation, and if not, what are the failure modes and recovery options?
4. How much of the advertised "up to 40 dense TOPS of NPU acceleration for vision models, LLMs, and multi-modal
   AI inference" is usable for LLMs? (Vendor claims and archived sources: [docs/sources.md](docs/sources.md).)

## 2. Test environment

- Board: Arduino VENTUNO Q, SoC Qualcomm QCS8300 "Monaco" (DT model `Monaco Monza addons`), 16 GB RAM
- OS: Ubuntu 24.04.5 LTS (noble), Arduino image `BUILD_ID=20260710-235`
- Kernel: `6.8.0-1089-qcom #94-Ubuntu SMP PREEMPT_DYNAMIC Wed Sep 23 2026` (aarch64), 1078 still installed;
  cmdline adds `watchdog.stop_on_reboot=0` (from 2026-11-09)
- NPU kernel side: in-tree `fastrpc` (drivers/misc/fastrpc.ko), `qcom_q6v5_pas` remoteproc, `qcom_wdt`, `efi_pstore`
- DSP firmware (remoteproc, running): `qcom/qcs8300/cdsp0.mbn`, `adsp.mbn`, `gpdsp0.mbn`;
  packages `linux-firmware-dragonwing 20260825`, `linux-firmware 20240318...0ubuntu2.27`
- NPU userspace: `qcom-fastrpc1 1.0.15+repack2` (libcdsprpc), unsigned PD shell `/usr/lib/dsp/cdsp/fastrpc_shell_unsigned_3`
- llama.cpp, three builds: upstream `7fe450e` (main results, ggml 0.25.1), upstream `d5bbcd1` / `b12244`
  (§4.6, §4.7, MBUF retest) and Arduino App Lab's runner `f4d8af608` in `llamacpp-npu-runner:0.13.2` (§4.10).
  The `7fe450e` build: Hexagon backend (`libggml-hexagon`, HTP libs v73/v75/v79/v81),
  4 HTP sessions (`GGML_HEXAGON_DEVICES=4`, `-dev HTP0/HTP1/HTP2/HTP3`), `-c 4096`, `-fa 1`, `-t 4` pinned to cores 0-3
- Genie: arduino-app-cli 0.14.1, bundles `qwen3_4b_instruct_2507`, `qwen3_8b`, `qwen3_vl_8b_instruct` (`genie-w4a16-qualcomm_qcs8275`)
- Arduino meta: `arduino-ventunoq 0.2.0` (0.4.0 available but pulls `arduino-cloud-connector`, held back)

Kernel check (2026-11-09): 1089 is the newest `linux-qcom` in noble and Arduino's repo; there is no newer kernel
to try. Its changelog already carries the known fastrpc fixes (dma_buf leak in `fastrpc_map_lookup`,
CVE-2025-68252; map leak in `fastrpc_put_args`; use-after-free races; DMA address corruption) plus
`PENDING` Qualcomm patches. So the leak and wedges we hit are still unfixed upstream bugs, not a missing update.

### 2.1 Environment per run

Every run is tagged with an environment profile (`E1`, `E2`, …) that fingerprints everything under the model:
kernel and boot arguments, NPU firmware hash, `linux-firmware` and `qcom-fastrpc1` versions, and the engine
build (llama.cpp commit or Genie image). The **Env** and **Build** columns in every table link to
[reports/environments.md](reports/environments.md), which lists each profile in full and the runs that used it.
Runs from 2026-11-10 on record their environment themselves; earlier runs are inferred from the package and
boot history and are marked as such.

## 3. Method

Each configuration ran as one queued item on an otherwise idle board, one at a time, driven by
[`bench/performance/suite.py`](bench/performance/suite.py). Server tests talk to an OpenAI-compatible endpoint (llama-server or Genie) at
temperature 0 with model "thinking" disabled. Context 4096, flash attention on, 4 threads pinned to cores 0-3.

| Test | What is measured | Pass condition |
|---|---|---|
| Speed | Generation t/s for a 256-token reply; cold and warm time-to-first-token | — |
| Prefill / needle | Prompt t/s on a ~1.7k-token log with one buried fact | Fact (code `4417`) returned |
| Tools | 7 cases: single call, argument formatting, no-call, parallel calls, use of a tool result ([details](reports/tools.md)) | Correct function and arguments |
| JSON | Schema-constrained extraction (`response_format: json_schema`) | Valid JSON, correct fields |
| Quiz | 12 short arithmetic, logic, language and knowledge questions ([details](reports/quiz.md)) | Answer matches a regex |
| Vision | 4 generated 448×448 images: OCR, counting, colours, direction | Answer matches a regex |
| llama-bench | `pp512` / `tg128` at context depth 0 and 2048 | — |

Memory is sampled during each test (peak used RAM and peak pinned NPU memory). When pinned NPU memory leaked above a
threshold, or the NPU wedged, the runner hard-reset the board (sysrq) and resumed the queue.

**Reading the tables.** 🥇 🥈 🥉 mark the best three distinct values per column (ties share a medal; lower is
better for RAM and s/image; score medals require at least half marks). ✅ pass, ❌ fail, — not measured. ❌ before a
run name means the run produced no measurements. Pick badges: 🏆 best all-round, 🚀 fastest 4B, ⚡ fastest useful,
🛡️ CPU-only (no NPU risk), 👁️ vision pick, 🎯 most accurate vision, ⚠️ weak, ⛔ avoid. Every model and run name links
to a page with the exact prompts and replies; see also the [quiz matrix](reports/quiz.md), the
[tools matrix](reports/tools.md) and the [list of all runs](reports/index.md).

## 4. Results

### 4.1 Summary: best run per model

![Speed vs accuracy](docs/figures/speed-vs-quality.svg)

*Figure 1. Speed vs accuracy, best run per model and engine. Upper right is better.*

Table 1. Each model's run with the highest tools+quiz score (wedged or crashed runs lose automatically). Medals only count runs that produced numbers. Vision = best run with the image encoder working. `—` = never produced a valid result.

| Model | Pick | Engine | Build | Device | Env | Gen t/s | Prefill t/s | Tools | JSON | Quiz | Needle | Vision | s/image | Peak RAM MB |
|---|---|---|---|---|---|---:|---:|---|---|---|---|---|---:|---:|
| [lfm2.5-1.2b](reports/lfm2.5-1.2b.npu.server.b12244.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | 🥇 29.88 | 🥇 1317.85 | [🥈 6/7](reports/lfm2.5-1.2b.npu.server.b12244.md#tools) | ✅ | [🥉 10/12](reports/lfm2.5-1.2b.npu.server.b12244.md#quiz) | ✅ | — | — | 🥇 2382 |
| [lfm2.5-1.2b](reports/lfm2.5-1.2b.npu.server.mbuf256.md) | ⚡ fastest useful | llama | `7fe450e` | npu | [E3](reports/environments.md#e3) | 🥈 29.63 | 🥈 1277.36 | [🥈 6/7](reports/lfm2.5-1.2b.npu.server.mbuf256.md#tools) | ✅ | [🥉 10/12](reports/lfm2.5-1.2b.npu.server.mbuf256.md#quiz) | ✅ | — | — | 🥈 2468 |
| [lfm2-vl-1.6b](reports/lfm2-vl-1.6b.npu.server.md) |  | llama | `7fe450e` | npu | [E1](reports/environments.md#e1) | 🥉 29.51 | 🥉 1233.42 | [2/7](reports/lfm2-vl-1.6b.npu.server.md#tools) | ✅ | [🥉 10/12](reports/lfm2-vl-1.6b.npu.server.md#quiz) | ✅ | [🥈 3/4](reports/lfm2-vl-1.6b.npu.server.md#vision) | 🥈 5.1 | 3976 |
| [olmoe-1b-7b](reports/olmoe-1b-7b.npu.server.md) | ⚠️ bad at tools | llama | `7fe450e` | npu | [E3](reports/environments.md#e3) | 28.76 | 567.83 | [1/7](reports/olmoe-1b-7b.npu.server.md#tools) | ✅ | [7/12](reports/olmoe-1b-7b.npu.server.md#quiz) | ❌ | — | — | 7371 |
| [lfm2-8b-a1b](reports/lfm2-8b-a1b.cpu.server.tr.md) | 🛡️ safe 24/7 | llama | `7fe450e` | cpu | [E3](reports/environments.md#e3) | 24.7 | 49.0 | [🥈 6/7](reports/lfm2-8b-a1b.cpu.server.tr.md#tools) | ✅ | [🥉 10/12](reports/lfm2-8b-a1b.cpu.server.tr.md#quiz) | ✅ | — | — | 5430 |
| [lfm2-8b-a1b](reports/lfm2-8b-a1b.npu.server.b12244.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | 24.23 | 550.86 | [🥉 5/7](reports/lfm2-8b-a1b.npu.server.b12244.md#tools) | ✅ | [🥉 10/12](reports/lfm2-8b-a1b.npu.server.b12244.md#quiz) | ✅ | — | — | 6480 |
| [lfm2-8b-a1b](reports/lfm2-8b-a1b.npu.server.tr.md) |  | llama | `7fe450e` | npu | [E3](reports/environments.md#e3) | 23.97 | 511.4 | [🥈 6/7](reports/lfm2-8b-a1b.npu.server.tr.md#tools) | ✅ | [🥉 10/12](reports/lfm2-8b-a1b.npu.server.tr.md#quiz) | ✅ | — | — | 6597 |
| [phi-mini-moe](reports/phi-mini-moe.npu.server.md) | ⚠️ bad at tools | llama | `7fe450e` | npu | [E3](reports/environments.md#e3) | 18.63 | 352.77 | [1/7](reports/phi-mini-moe.npu.server.md#tools) | ❌ | [8/12](reports/phi-mini-moe.npu.server.md#quiz) | ❌ | — | — | 7306 |
| [qwen3_4b_instruct_2507](reports/genie-qwen3-4b.server.fix5.md) | 🚀 fastest 4B | genie | `1.5.0` | npu (QNN) | [E4](reports/environments.md#e4) | 16.45 | — | [🥈 6/7](reports/genie-qwen3-4b.server.fix5.md#tools) | ❌ | [🥉 10/12](reports/genie-qwen3-4b.server.fix5.md#quiz) | ✅ | — | — | 7752 |
| [deepseek-coder-v2-lite](reports/deepseek-coder-v2-lite.cpu.server.new.retry.md) |  | llama | `d5bbcd1` | cpu | [E5](reports/environments.md#e5) | 14.35 | 25.03 | [1/7](reports/deepseek-coder-v2-lite.cpu.server.new.retry.md#tools) | ✅ | [🥉 10/12](reports/deepseek-coder-v2-lite.cpu.server.new.retry.md#quiz) | ✅ | — | — | 9051 |
| [phi-4-mini](reports/phi-4-mini.npu.server.md) |  | llama | `7fe450e` | npu | [E1](reports/environments.md#e1) | 14.04 | 456.92 | [2/7](reports/phi-4-mini.npu.server.md#tools) | ✅ | [9/12](reports/phi-4-mini.npu.server.md#quiz) | ✅ | — | — | 5429 |
| [granite-4.2-3b](reports/granite-4.2-3b.npu.server.new.retry.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | 14.04 | 412.86 | [🥈 6/7](reports/granite-4.2-3b.npu.server.new.retry.md#tools) | ✅ | [🥉 10/12](reports/granite-4.2-3b.npu.server.new.retry.md#quiz) | ✅ | — | — | 4043 |
| [gemma-3-4b](reports/gemma-3-4b.npu.server.md) | 🎯 most accurate vision | llama | `7fe450e` | npu | [E1](reports/environments.md#e1) | 13.26 | 445.78 | [1/7](reports/gemma-3-4b.npu.server.md#tools) | ✅ | [🥇 12/12](reports/gemma-3-4b.npu.server.md#quiz) | ✅ | [🥇 4/4](reports/gemma-3-4b.npu.server.md#vision) | 27.7 | 7048 |
| [qwen3-4b-2507](reports/qwen3-4b-2507.npu.server.mbuf256.md) | 🏆 best all-round | llama | `7fe450e` | npu | [E3](reports/environments.md#e3) | 12.91 | 394.34 | [🥇 7/7](reports/qwen3-4b-2507.npu.server.mbuf256.md#tools) | ✅ | [🥇 12/12](reports/qwen3-4b-2507.npu.server.mbuf256.md#quiz) | ✅ | — | — | 5566 |
| [qwen3-4b-2507](reports/mbuf.m3.qwen3-4b.server.s4.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | 12.84 | 400.96 | [🥇 7/7](reports/mbuf.m3.qwen3-4b.server.s4.md#tools) | ✅ | [🥇 12/12](reports/mbuf.m3.qwen3-4b.server.s4.md#quiz) | ✅ | — | — | 5171 |
| [qwen3-vl-4b](reports/qwen3-vl-4b.npu.server.md) |  | llama | `7fe450e` | npu | [E1](reports/environments.md#e1) | 12.55 | 385.69 | [🥇 7/7](reports/qwen3-vl-4b.npu.server.md#tools) | ✅ | [🥈 11/12](reports/qwen3-vl-4b.npu.server.md#quiz) | ✅ | [🥈 3/4](reports/qwen3-vl-4b.npu.server.mbuf256.md#vision) | 🥉 7.9 | 6800 |
| [qwen3-4b-thinking-2507](reports/qwen3-4b-thinking-2507.npu.server.new.retry.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | 12.42 | 401.01 | [🥉 5/7](reports/qwen3-4b-thinking-2507.npu.server.new.retry.md#tools) | ❌ | [2/12](reports/qwen3-4b-thinking-2507.npu.server.new.retry.md#quiz) | ❌ | — | — | 5461 |
| [granite-4.2-3b](reports/granite-4.2-3b.cpu.server.new.md) |  | llama | `d5bbcd1` | cpu | [E5](reports/environments.md#e5) | 11.88 | 36.29 | [🥈 6/7](reports/granite-4.2-3b.cpu.server.new.md#tools) | ✅ | [9/12](reports/granite-4.2-3b.cpu.server.new.md#quiz) | ✅ | — | — | 3457 |
| [qwen3.5-4b](reports/qwen3.5-4b.npu.server.b12244.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | 10.6 | 372.61 | [🥇 7/7](reports/qwen3.5-4b.npu.server.b12244.md#tools) | ✅ | [🥈 11/12](reports/qwen3.5-4b.npu.server.b12244.md#quiz) | ✅ | [🥈 3/4](reports/qwen3.5-4b.npu.server.b12244.md#vision) | 21.2 | 8890 |
| [frognano-4b](reports/frognano-4b.npu.server.new.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | 10.54 | 367.36 | [🥇 7/7](reports/frognano-4b.npu.server.new.md#tools) | ✅ | [🥈 11/12](reports/frognano-4b.npu.server.new.md#quiz) | ✅ | — | — | 7555 |
| [gemma-4-e4b](reports/gemma-4-e4b.npu.server.md) | ⛔ never loaded | llama | `7fe450e` | npu | [E1](reports/environments.md#e1) | 10.47 | — | [0/7](reports/gemma-4-e4b.npu.server.md#tools) | ❌ | [0/12](reports/gemma-4-e4b.npu.server.md#quiz) | ❌ | — | — | 9007 |
| [qwen3-30b-a3b-2507](reports/qwen3-30b-a3b-2507.cpu.server.new.md) |  | llama | `d5bbcd1` | cpu | [E5](reports/environments.md#e5) | 10.01 | 13.27 | [🥇 7/7](reports/qwen3-30b-a3b-2507.cpu.server.new.md#tools) | ✅ | [🥇 12/12](reports/qwen3-30b-a3b-2507.cpu.server.new.md#quiz) | ✅ | — | — | 12129 |
| [qwen3-4b-2507](reports/qwen3-4b-2507.cpu.server.tr.md) |  | llama | `7fe450e` | cpu | [E3](reports/environments.md#e3) | 10.0 | 27.81 | [🥇 7/7](reports/qwen3-4b-2507.cpu.server.tr.md#tools) | ✅ | [🥈 11/12](reports/qwen3-4b-2507.cpu.server.tr.md#quiz) | ✅ | — | — | 4482 |
| [qwen3-4b-thinking-2507](reports/qwen3-4b-thinking-2507.cpu.server.new.md) |  | llama | `d5bbcd1` | cpu | [E5](reports/environments.md#e5) | 9.85 | 19.17 | [🥉 5/7](reports/qwen3-4b-thinking-2507.cpu.server.new.md#tools) | ❌ | [1/12](reports/qwen3-4b-thinking-2507.cpu.server.new.md#quiz) | ❌ | — | — | 4607 |
| [qwen3-4b-2507](reports/qwen3-4b-2507.cpu.server.b12244.md) |  | llama | `d5bbcd1` | cpu | [E5](reports/environments.md#e5) | 9.84 | 22.02 | [🥇 7/7](reports/qwen3-4b-2507.cpu.server.b12244.md#tools) | ✅ | [🥈 11/12](reports/qwen3-4b-2507.cpu.server.b12244.md#quiz) | ✅ | — | — | 4290 |
| [gemma-4-E4B_q4_0-it](reports/applab.gemma-4-e4b.server.md) | 🏅 runs via App Lab | applab | `f4d8af608 (runner 0.13.2)` | npu (App Lab) | [E6](reports/environments.md#e6) | 9.78 | 358.64 | [🥇 7/7](reports/applab.gemma-4-e4b.server.md#tools) | ✅ | [🥈 11/12](reports/applab.gemma-4-e4b.server.md#quiz) | ✅ | — | — | 7581 |
| [gpt-oss-20b](reports/gpt-oss-20b.cpu.bench.new.md) |  | llama | `d5bbcd1` | cpu | [E5](reports/environments.md#e5) | 9.24 | 13.25 | [🥈 6/7](reports/gpt-oss-20b.cpu.bench.new.md#tools) | ✅ | [🥇 12/12](reports/gpt-oss-20b.cpu.bench.new.md#quiz) | ❌ | — | — | 12478 |
| [qwen3.5-4b](reports/qwen3.5-4b.npu.server.md) | 👁️ fast vision | llama | `7fe450e` | npu | [E1](reports/environments.md#e1) | 8.59 | 151.21 | [🥇 7/7](reports/qwen3.5-4b.npu.server.md#tools) | ✅ | [🥈 11/12](reports/qwen3.5-4b.npu.server.md#quiz) | ✅ | [🥈 3/4](reports/qwen3.5-4b.npu.server.md#vision) | 🥇 3.9 | 9557 |
| [qwen2.5-coder-7b](reports/qwen2.5-coder-7b.npu.server.new.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | 8.21 | 285.89 | [1/7](reports/qwen2.5-coder-7b.npu.server.new.md#tools) | ✅ | [🥇 12/12](reports/qwen2.5-coder-7b.npu.server.new.md#quiz) | ✅ | — | — | 6636 |
| [frognano-4b](reports/frognano-4b.cpu.server.new.md) |  | llama | `d5bbcd1` | cpu | [E5](reports/environments.md#e5) | 8.13 | 29.92 | [🥇 7/7](reports/frognano-4b.cpu.server.new.md#tools) | ✅ | [🥈 11/12](reports/frognano-4b.cpu.server.new.md#quiz) | ✅ | — | — | 5953 |
| [qwen3-8b](reports/qwen3-8b.npu.server.md) |  | llama | `7fe450e` | npu | [E1](reports/environments.md#e1) | 7.64 | 250.26 | [🥇 7/7](reports/qwen3-8b.npu.server.md#tools) | ✅ | [🥉 10/12](reports/qwen3-8b.npu.server.md#quiz) | ✅ | — | — | 7370 |
| [qwen3-vl-8b](reports/qwen3-vl-8b.npu.server.md) |  | llama | `7fe450e` | npu | [E1](reports/environments.md#e1) | 7.57 | 246.36 | [🥇 7/7](reports/qwen3-vl-8b.npu.server.md#tools) | ✅ | [🥈 11/12](reports/qwen3-vl-8b.npu.server.md#quiz) | ✅ | — | — | 9079 |
| [ministral-3-8b](reports/ministral-3-8b.npu.server.vfix3.md) | 👁️ quality vision | llama | `7fe450e` | npu | [E3](reports/environments.md#e3) | 7.07 | 216.55 | [🥇 7/7](reports/ministral-3-8b.npu.server.vfix3.md#tools) | ✅ | [🥈 11/12](reports/ministral-3-8b.npu.server.vfix3.md#quiz) | ✅ | [🥈 3/4](reports/ministral-3-8b.npu.server.vfix3.md#vision) | 14.3 | 8531 |
| [qwen2.5-coder-7b](reports/qwen2.5-coder-7b.cpu.server.new.md) |  | llama | `d5bbcd1` | cpu | [E5](reports/environments.md#e5) | 5.95 | 18.62 | [1/7](reports/qwen2.5-coder-7b.cpu.server.new.md#tools) | ✅ | [🥇 12/12](reports/qwen2.5-coder-7b.cpu.server.new.md#quiz) | ✅ | — | — | 5364 |
| [qwen3.5-9b](reports/qwen3.5-9b.npu.server.md) |  | llama | `7fe450e` | npu | [E1](reports/environments.md#e1) | 5.83 | 99.5 | [🥇 7/7](reports/qwen3.5-9b.npu.server.md#tools) | ✅ | [🥉 10/12](reports/qwen3.5-9b.npu.server.md#quiz) | ✅ | [🥉 2/4](reports/qwen3.5-9b.npu.server.md#vision) | 10.1 | 12188 |
| [qwen4-35b-a3b](reports/qwen4-35b-a3b.cpu.server.md) |  | llama | `882eca0e0` | cpu | [E7](reports/environments.md#e7) | 5.18 | 7.94 | [🥇 7/7](reports/qwen4-35b-a3b.cpu.server.md#tools) | ✅ | [🥇 12/12](reports/qwen4-35b-a3b.cpu.server.md#quiz) | ✅ | — | — | 🥉 3412 |
| [granite-4-h-tiny](reports/granite-4-h-tiny.npu.server.md) | ⛔ froze the board | llama | `7fe450e` | npu | [E1](reports/environments.md#e1) | — | — | — | — | — | — | — | — | 8582 |
| [qwen3_4b_instruct_2507-genie-w4a16-qualcomm_qcs8275](reports/genie-qwen3-4b.server.md) |  | genie | `1.5.0` | npu (QNN) | [E4](reports/environments.md#e4) | — | — | — | — | — | — | — | — | 2032 |
| [qwen3_vl_8b_instruct-genie-w4a16-qualcomm_qcs8275](reports/genie-qwen3-vl-8b.server.md) |  | genie | `1.5.0` | npu (QNN) | [E4](reports/environments.md#e4) | — | — | — | — | — | — | — | — | 886 |
| [qwen3_vl_8b_instruct](reports/genie-qwen3-vl-8b.server.fix.md) | ⛔ hangs | genie | `1.5.0` | npu (QNN) | [E4](reports/environments.md#e4) | — | — | [0/7](reports/genie-qwen3-vl-8b.server.fix.md#tools) | ❌ | [0/12](reports/genie-qwen3-vl-8b.server.fix.md#quiz) | ❌ | — | — | 9561 |
| [ministral-3-8b](reports/ministral-3-8b.npu.server.b12244.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | — | — | — | — | — | — | — | — | 7545 |
| [gemma-4-e4b](reports/gemma-4-e4b.npu.server.b12244.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | — | — | — | — | — | — | — | — | 10370 |
| [qwen3-vl-8b](reports/qwen3-vl-8b.npu.server.b12244.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | — | — | — | — | — | — | — | — | 8478 |
| [qwen3-8b](reports/mbuf.m8.qwen3-8b.server.md) |  | llama | `d5bbcd1` | npu | [E5](reports/environments.md#e5) | — | — | — | — | — | — | — | — | 7448 |
| [bartowski/Qwen_Qwen3-4B-Instruct-2507-GGUF/Qwen_Qwen3-4B-Instruct-2507-Q4_0](reports/applab.qwen3-4b.server.md) |  | applab | `f4d8af608 (runner 0.13.2)` | npu (App Lab) | [E6](reports/environments.md#e6) | — | — | — | — | — | — | — | — | 3665 |
| [bartowski/Qwen_Qwen3-8B-GGUF/Qwen_Qwen3-8B-Q4_0](reports/applab.qwen3-8b.server.md) |  | applab | `f4d8af608 (runner 0.13.2)` | npu (App Lab) | [E6](reports/environments.md#e6) | — | — | — | — | — | — | — | — | 3440 |

### 4.2 Recommendations

| Use case | Configuration | Evidence |
|---|---|---|
| 🏆 General assistant (tools + reasoning), 24/7 | Qwen3-4B-Instruct-2507, llama.cpp NPU, kernel 1096, `7635c1f` with `GGML_HEXAGON_MM_FWHT=2` | 7/7 tools, 12/12 quiz, 15.5 t/s, 35/41 Python at 19 s/task; 0 freezes and every tool call made in its 1096 soaks (Table 8b). On stock kernel 1089 the same model froze the NPU twice in 12 h, so 1096 is required (§5) |
| 🔁 Always-on, stock kernel 1089 | Qwen3-4B-Instruct-2507, Genie | 16.7 t/s, 0 freezes and 307/307 tool calls in a 12 h soak (Table 8b); 6/7 tools, 10/12 quiz in the suite; no JSON-schema support, so use LFM2-8B-A1B CPU or Gemma 4 E4B App Lab (also 0 freezes) where you need it |
| 💻 Coding, fast | Qwen2.5-Coder-7B, llama.cpp NPU, kernel 1096, `7635c1f` with `GGML_HEXAGON_MM_FWHT=2` | 37/41 Python, 35/39 TypeScript, 30/38 Go, 25/39 Rust at 26, 15, 36 and 18 s/task (HMX off: the same scores, with 16 to 32% more time per task), 0 freezes in about 830 coding tasks on 1096; only 1/7 tools, so for code completion, not as an assistant. On 1089 it froze the NPU 11 times (§4.12) |
| 💻 Coding, best score | gpt-oss-20b (MXFP4), llama.cpp, CPU | 39/41 HumanEval subset (95%), but 91 s/task and 12 GB; 85 / 87 / 82% in TypeScript / Go / Rust. Gemma 4 12B CPU and Muse Glimmer 30B CPU also reach 39/41 in Python, at 155 and 404 s/task; §4.12 |
| 🤖 Agentic coding (edit files, run tests) | none | Best was 22 of 225 (10%) in Aider Polyglot; no model here is usable for it (§4.12) |
| ⚡ Lowest latency | LFM2.5-1.2B, llama.cpp, NPU | 29 t/s, 1264 t/s prefill, 6/7 tools, 2.5 GB |
| 🛡️ No NPU (stability first) | LFM2-8B-A1B, llama.cpp, CPU | 24.0 t/s over a 12 h soak with 0 freezes and 504/504 tool calls, 6/7 tools, no NPU involvement |
| 👁️ Vision, speed | Qwen3.5-4B, NPU + CPU image encoder | 3/4 images, 3.9 s/image, 7/7 tools |
| 👁️ Vision, quality | Ministral 3 8B, NPU + CPU image encoder | 3/4 images, 14.3 s/image, 7/7 tools, 11/12 quiz |
| 🏅 Vendor-supported path | Gemma 4 E4B via Arduino App Lab | 7/7 tools, 11/12 quiz, 9.8 t/s, 359 t/s prefill, 0 freezes in a 12 h soak; fails on plain llama.cpp |
| 🧠 Best answers, short prompts | Qwen3-30B-A3B-Instruct-2507 (Q2_K), llama.cpp, CPU | 7/7 tools, 12/12 quiz, 37/41 Python at 36 s/task, 10 t/s, but 13 t/s prefill (a 1.7k-token prompt takes 2 min) and 12 GB, so nothing else fits beside it; for long prompts use an NPU model (hundreds of t/s prefill) |
| 🎯 Vision, accuracy | Gemma 3 4B | 4/4 images, but 27.7 s/image and 1/7 tools |

**Settings for any llama.cpp deployment here:** `GGML_HEXAGON_MBUF=256,256` (no speed cost, removes random
`fastrpc_mmap` failures; §4.10), `GGML_HEXAGON_MM_FWHT=2` with `7635c1f` (HMX stays on, the Coder-3B wrong-output bug goes away, and coding tasks run
12-37% faster than with HMX off at the same scores; §4.12), and `--cache-ram 0` or a small value for `llama-server`. By default it keeps up to
8 GB of old prompts in RAM, on top of what the NPU pins: Qwen3-4B-2507 on the NPU sat at 8.5 GB of host RAM after
12 hours of soak. With Ministral 3 14B on the NPU (8.8 GB pinned) the same cache ran VENI out of memory, and the
second time the board froze until a power cycle (2026-12-30). Keep NPU models at or below about 5.5 GB (the 9B
Q4_0 models); the soak runner skips larger ones since. The main result tables predate both findings and ran with
the defaults.

Not recommended on this board: dense 8-9B models (slower without accuracy gains over the 4B models), Granite 4
H Tiny (froze the board), OLMoE-1B-7B and Phi-mini-MoE (fast but 1/7 tool calls), Genie Qwen3-VL-8B (hangs on a
~1.7k-token prompt), any NPU model on stock kernel 1089 (Qwen2.5-Coder-7B froze it 16 times in 4.3 h of coding,
the 3B about every 8 minutes; §4.12), Qwen2.5-Coder-3B on the NPU with HMX on and the default settings even on 1096
(wrong output, llama.cpp #36109; fine with `GGML_HEXAGON_MM_FWHT=2` or `GGML_HEXAGON_NHMX=0`), and DeepSeek-Coder-V2-Lite as a long-running server (on the CPU it slows to about
1 t/s after 12 to 35 requests until restarted; §4.12).

**Models added in November** (build `d5bbcd1`, all with `GGML_HEXAGON_MBUF=256,256`):

- **FrogNano-4B** is a drop-in alternative to Qwen3-4B-2507 on the NPU: 7/7 tools, 11/12 quiz, 10.5 t/s and
  367 t/s prefill, about 20% slower than Qwen3-4B.
- **Qwen3-30B-A3B-Instruct-2507** at Q2_K is the only model that runs 7/7 and 12/12 on the CPU alone, at 10 t/s.
  Prompt reading is its weak spot: 13 t/s, so the 1.7k-token prompt took 132 s before the first token.
- **Qwen4-35B-A3B** (released 2026-12-04) also scores 7/7 and 12/12, at about half Qwen3-30B-A3B's speed: 5.2 t/s
  and 7.9 t/s prompt reading, so the 1.7k-token prompt took 222 s. It needs llama.cpp `882eca0e0` (b13101), and
  its 21.8 GB n-gram table (Q8_0) doesn't fit the eMMC next to the 13.4 GB model (ISTA-DASLab GSQ-RCO IQ2_S), so
  the table was read over NFS from the NAS. Peak RAM was only 3.4 GB because both files are mmapped. Its
  coding results: 36/41 Python (88%), 85% TypeScript, 76% Go, 72% Rust (Tables 9 and 10), level with Qwen3-30B-A3B
  but slower. Its 12 h soak had no freeze, but only 25 of 92 tool requests produced a call (Table 8b). Not a
  recommendation: Qwen3-30B-A3B is twice as fast with the same scores and needs no NAS.
  The NAS share and the model files were removed after the run (2026-12-11).
- **gpt-oss-20b** on the CPU: 9.2 t/s, 6/7 tools, 12/12 quiz, but it missed the needle and read prompts at
  13 t/s. It needs 12.5 GB at peak, so nothing else fits beside it. In llama-bench it does 8.2 t/s generation
  and 18 t/s prompt reading at depth 0; Qwen3-30B-A3B does 10.5 and 15 t/s (6.1 and 11 t/s at depth 2048).
- **No 30B on the NPU.** Qwen3-30B-A3B (10.9 GB at Q2_K) needs more than four 3.1-3.5 GB NPU sessions. Asked
  for six, the DSP gave out three and refused the fourth (`HTP3 failed to reserve new session ... error 0x73`),
  so the model never loaded. Four-session runs work, so the cap is on how many sessions one process can hold
  at that size, not on board RAM. About 10-11 GB of weights stays the NPU ceiling.
- **Granite-4.2-3B** behaves, unlike Granite 4 H Tiny: 15 t/s and 471 t/s prefill in llama-bench on the NPU,
  6/7 tools and 9/12 quiz on the CPU. Its NPU server retry ran clean: 6/7 tools, 10/12 quiz, 14 t/s and
  413 t/s prefill in 4 GB.
- **DeepSeek-Coder-V2-Lite** (CPU, 16B MoE) is the fastest of the big models at 14.4 t/s, but 1/7 tools.
  **Qwen2.5-Coder-7B** is also 1/7 on tools and 12/12 on the quiz, at 8.2 t/s on the NPU and 6 t/s on the CPU.
  Both coding models ignore the tool schema and answer in plain text.
- **Qwen3-4B-Thinking-2507** scores 5/7 tools and 1-2/12 on the quiz, no JSON and no needle on both devices. The
  suite caps replies at 200-300 tokens and asks for no thinking; this model reasons anyway and most replies hit the
  cap with an empty answer. That measures the cap more than the model: with room to think it codes well (§4.12).

### 4.3 Server tests, every run

![NPU vs CPU](docs/figures/npu-vs-cpu.svg)

*Figure 2. Same model on NPU and CPU: generation speed is close, prompt reading is 10× faster on the NPU.*

Table 2. All llama-server and Genie runs. Gen = short-reply generation t/s; Prefill = t/s on the ~1.7k-token prompt;
`htp` = number of NPU sessions.

| Test | Env | htp | Gen t/s | Prefill t/s | Load s | Needle | Tools | JSON | Quiz | Vision | s/image | Peak RAM MB | Note |
|---|---|---|---:|---:|---:|---|---|---|---|---|---:|---:|---|
| [qwen3-4b-2507.npu.server](reports/qwen3-4b-2507.npu.server.md) | [E1](reports/environments.md#e1) | — | 12.55 | 394.97 | 6.1 | ✅ | 7/7 | ✅ | 12/12 | — | — | 6287 |  |
| [qwen3-4b-2507.cpu.server](reports/qwen3-4b-2507.cpu.server.md) | [E1](reports/environments.md#e1) | — | 9.93 | 27.88 | 8.0 | ✅ | 7/7 | ✅ | 11/12 | — | — | 5406 |  |
| [qwen3-8b.npu.server](reports/qwen3-8b.npu.server.md) | [E1](reports/environments.md#e1) | — | 7.64 | 250.26 | 58.2 | ✅ | 7/7 | ✅ | 10/12 | — | — | 7370 |  |
| [lfm2-8b-a1b.npu.server](reports/lfm2-8b-a1b.npu.server.md) | [E1](reports/environments.md#e1) | — | 23.5 | 511.43 | 8.0 | ✅ | 6/7 | ✅ | 10/12 | — | — | 6673 |  |
| [lfm2-8b-a1b.cpu.server](reports/lfm2-8b-a1b.cpu.server.md) | [E1](reports/environments.md#e1) | — | 24.54 | 49.22 | 8.0 | ✅ | 6/7 | ✅ | 10/12 | — | — | 5492 |  |
| ❌ [granite-4-h-tiny.npu.server](reports/granite-4-h-tiny.npu.server.md) | [E1](reports/environments.md#e1) | — | — | — | 54.1 | — | — | — | — | — | — | 8582 | [Errno 104] Connection reset by peer |
| [phi-4-mini.npu.server](reports/phi-4-mini.npu.server.md) | [E1](reports/environments.md#e1) | — | 14.04 | 456.92 | 6.1 | ✅ | 2/7 | ✅ | 9/12 | — | — | 5429 |  |
| [gemma-3-4b.npu.server](reports/gemma-3-4b.npu.server.md) | [E1](reports/environments.md#e1) | — | 13.26 | 445.78 | 18.1 | ✅ | 1/7 | ✅ | 12/12 | 4/4 | 27.7 | 7048 |  |
| [qwen3-vl-4b.npu.server](reports/qwen3-vl-4b.npu.server.md) | [E1](reports/environments.md#e1) | — | 12.55 | 385.69 | 6.0 | ✅ | 7/7 | ✅ | 11/12 | 0/4 | — | 6800 |  |
| [lfm2-vl-1.6b.npu.server](reports/lfm2-vl-1.6b.npu.server.md) | [E1](reports/environments.md#e1) | — | 29.51 | 1233.42 | 4.0 | ✅ | 2/7 | ✅ | 10/12 | 3/4 | 5.1 | 3976 |  |
| [qwen3-vl-8b.npu.server](reports/qwen3-vl-8b.npu.server.md) | [E1](reports/environments.md#e1) | — | 7.57 | 246.36 | 10.2 | ✅ | 7/7 | ✅ | 11/12 | 0/4 | — | 9079 |  |
| [qwen3.5-4b.npu.server](reports/qwen3.5-4b.npu.server.md) | [E1](reports/environments.md#e1) | — | 8.59 | 151.21 | 8.1 | ✅ | 7/7 | ✅ | 11/12 | 3/4 | 3.9 | 9557 |  |
| [qwen3.5-9b.npu.server](reports/qwen3.5-9b.npu.server.md) | [E1](reports/environments.md#e1) | — | 5.83 | 99.5 | 34.1 | ✅ | 7/7 | ✅ | 10/12 | 2/4 | 10.1 | 12188 |  |
| [gemma-4-e4b.npu.server](reports/gemma-4-e4b.npu.server.md) | [E1](reports/environments.md#e1) | — | 10.47 | — | 28.1 | ❌ | 0/7 | ❌ | 0/12 | 0/4 | — | 9007 |  |
| [ministral-3-8b.npu.server](reports/ministral-3-8b.npu.server.md) | [E2](reports/environments.md#e2) | — | 6.83 | 216.51 | 8.1 | ✅ | 7/7 | ✅ | 11/12 | 0/4 | — | 8677 |  |
| [lfm2.5-1.2b.npu.server](reports/lfm2.5-1.2b.npu.server.md) | [E3](reports/environments.md#e3) | — | 29.13 | 1263.86 | 2.1 | ✅ | 6/7 | ✅ | 10/12 | — | — | 2504 |  |
| [phi-mini-moe.npu.server](reports/phi-mini-moe.npu.server.md) | [E3](reports/environments.md#e3) | — | 18.63 | 352.77 | 8.0 | ❌ | 1/7 | ❌ | 8/12 | — | — | 7306 |  |
| [olmoe-1b-7b.npu.server](reports/olmoe-1b-7b.npu.server.md) | [E3](reports/environments.md#e3) | — | 28.76 | 567.83 | 8.0 | ❌ | 1/7 | ✅ | 7/12 | — | — | 7371 |  |
| ❌ [genie-qwen3-4b.server](reports/genie-qwen3-4b.server.md) | [E4](reports/environments.md#e4) | — | — | — | 10.2 | — | — | — | — | — | — | 2032 | HTTP Error 400: |
| ❌ [genie-qwen3-vl-8b.server](reports/genie-qwen3-vl-8b.server.md) | [E4](reports/environments.md#e4) | — | — | — | 4.2 | — | — | — | — | — | — | 886 | HTTP Error 400: |
| [qwen3-4b-2507.cpu.server.rerun](reports/qwen3-4b-2507.cpu.server.rerun.md) | [E3](reports/environments.md#e3) | 1 | 3.33 | 27.75 | 14.1 | ✅ | 7/7 | ✅ | 11/12 | — | — | 4225 |  |
| ❌ [qwen3-8b.npu.server.rerun](reports/qwen3-8b.npu.server.rerun.md) | [E3](reports/environments.md#e3) | 1 | — | — | — | — | — | — | — | — | — | 6341 | server did not become healthy |
| ❌ [lfm2-8b-a1b.npu.server.rerun](reports/lfm2-8b-a1b.npu.server.rerun.md) | [E3](reports/environments.md#e3) | 1 | — | — | — | — | — | — | — | — | — | 5820 | server did not become healthy |
| [lfm2-8b-a1b.cpu.server.rerun](reports/lfm2-8b-a1b.cpu.server.rerun.md) | [E3](reports/environments.md#e3) | 1 | 7.81 | 49.06 | 4.0 | ✅ | 6/7 | ✅ | 10/12 | — | — | 6163 |  |
| ❌ [qwen3-4b-2507.npu.server.s1](reports/qwen3-4b-2507.npu.server.s1.md) | [E3](reports/environments.md#e3) | 1 | — | — | — | — | — | — | — | — | — | 4274 | server did not become healthy |
| [genie-qwen3-4b.server.fix](reports/genie-qwen3-4b.server.fix.md) | [E4](reports/environments.md#e4) | 0 | 17.31 | — | 4.2 | ✅ | 0/7 | ❌ | 0/12 | — | — | 11785 |  |
| [genie-qwen3-vl-8b.server.fix](reports/genie-qwen3-vl-8b.server.fix.md) | [E4](reports/environments.md#e4) | 0 | — | — | 6.2 | ❌ | 0/7 | ❌ | 0/12 | 0/4 | — | 9561 |  |
| ❌ [qwen3-vl-4b.npu.server.vfix](reports/qwen3-vl-4b.npu.server.vfix.md) | [E3](reports/environments.md#e3) | 1 | — | — | — | — | — | — | — | — | — | 4311 | server did not become healthy |
| ❌ [qwen3-vl-8b.npu.server.vfix](reports/qwen3-vl-8b.npu.server.vfix.md) | [E3](reports/environments.md#e3) | 4 | — | — | — | — | — | — | — | — | — | 892 | server did not become healthy |
| ❌ [ministral-3-8b.npu.server.vfix](reports/ministral-3-8b.npu.server.vfix.md) | [E3](reports/environments.md#e3) | 4 | — | — | — | — | — | — | — | — | — | 886 | server did not become healthy |
| ❌ [gemma-4-e4b.npu.server.vfix](reports/gemma-4-e4b.npu.server.vfix.md) | [E3](reports/environments.md#e3) | 1 | — | — | — | — | — | — | — | — | — | 6878 | server did not become healthy |
| [genie-qwen3-4b.server.fix2](reports/genie-qwen3-4b.server.fix2.md) | [E4](reports/environments.md#e4) | 0 | 17.06 | — | 6.2 | ✅ | 0/7 | ❌ | 0/12 | — | — | 11508 |  |
| [genie-qwen3-vl-8b.server.fix2](reports/genie-qwen3-vl-8b.server.fix2.md) | [E4](reports/environments.md#e4) | 0 | — | — | 4.2 | ❌ | 0/7 | ❌ | 0/12 | 0/4 | 4.2 | 9730 |  |
| [qwen3-vl-4b.npu.server.vfix2](reports/qwen3-vl-4b.npu.server.vfix2.md) | [E3](reports/environments.md#e3) | 4 | 12.27 | 386.42 | 6.1 | ✅ | 7/7 | ✅ | 11/12 | 3/4 | 9.8 | 6418 |  |
| [genie-qwen3-4b.server.fix3](reports/genie-qwen3-4b.server.fix3.md) | [E4](reports/environments.md#e4) | 0 | 16.3 | — | 6.2 | ✅ | 0/7 | ❌ | 0/12 | — | — | 11347 |  |
| [genie-qwen3-vl-8b.server.fix3](reports/genie-qwen3-vl-8b.server.fix3.md) | [E4](reports/environments.md#e4) | 0 | — | — | 6.3 | ❌ | 0/7 | ❌ | 0/12 | 0/4 | 4.2 | 9679 |  |
| [qwen3-vl-8b.npu.server.vfix3](reports/qwen3-vl-8b.npu.server.vfix3.md) | [E3](reports/environments.md#e3) | 4 | 7.54 | 246.7 | 99.0 | ✅ | 2/7 | ❌ | 0/12 | 0/4 | — | 8469 |  |
| [ministral-3-8b.npu.server.vfix3](reports/ministral-3-8b.npu.server.vfix3.md) | [E3](reports/environments.md#e3) | 4 | 7.07 | 216.55 | 10.1 | ✅ | 7/7 | ✅ | 11/12 | 3/4 | 14.3 | 8531 |  |
| ❌ [gemma-4-e4b.npu.server.vfix3](reports/gemma-4-e4b.npu.server.vfix3.md) | [E3](reports/environments.md#e3) | 4 | — | — | — | — | — | — | — | — | — | 8090 | server did not become healthy |
| [genie-qwen3-4b.server.fix4](reports/genie-qwen3-4b.server.fix4.md) | [E4](reports/environments.md#e4) | 0 | 16.33 | — | 6.2 | ✅ | 0/7 | ❌ | 0/12 | — | — | 11601 |  |
| [genie-qwen3-vl-8b.server.fix4](reports/genie-qwen3-vl-8b.server.fix4.md) | [E4](reports/environments.md#e4) | 0 | — | — | 4.2 | ❌ | 0/7 | ❌ | 0/12 | 0/4 | 4.3 | 9703 |  |
| [genie-qwen3-4b.server.fix5](reports/genie-qwen3-4b.server.fix5.md) | [E4](reports/environments.md#e4) | 0 | 16.45 | — | 76.6 | ✅ | 6/7 | ❌ | 10/12 | — | — | 7752 |  |
| [genie-qwen3-vl-8b.server.fix5](reports/genie-qwen3-vl-8b.server.fix5.md) | [E4](reports/environments.md#e4) | 0 | — | — | 6.3 | ❌ | 0/7 | ❌ | 0/12 | 0/4 | 4.0 | 9704 |  |
| [qwen3-4b-2507.npu.server.tr](reports/qwen3-4b-2507.npu.server.tr.md) | [E3](reports/environments.md#e3) | 4 | 12.79 | 395.46 | 6.1 | ✅ | 7/7 | ✅ | 12/12 | — | — | 5405 |  |
| [qwen3-4b-2507.cpu.server.tr](reports/qwen3-4b-2507.cpu.server.tr.md) | [E3](reports/environments.md#e3) | 0 | 10.0 | 27.81 | 4.0 | ✅ | 7/7 | ✅ | 11/12 | — | — | 4482 |  |
| [lfm2-8b-a1b.npu.server.tr](reports/lfm2-8b-a1b.npu.server.tr.md) | [E3](reports/environments.md#e3) | 4 | 23.97 | 511.4 | 8.0 | ✅ | 6/7 | ✅ | 10/12 | — | — | 6597 |  |
| [lfm2-8b-a1b.cpu.server.tr](reports/lfm2-8b-a1b.cpu.server.tr.md) | [E3](reports/environments.md#e3) | 0 | 24.7 | 49.0 | 10.0 | ✅ | 6/7 | ✅ | 10/12 | — | — | 5430 |  |
| ❌ [qwen3-4b-2507.npu.server.b12244.s1](reports/qwen3-4b-2507.npu.server.b12244.s1.md) | [E5](reports/environments.md#e5) | 1 | — | — | — | — | — | — | — | — | — | 4355 | server did not become healthy |
| [qwen3-4b-2507.npu.server.b12244](reports/qwen3-4b-2507.npu.server.b12244.md) | [E5](reports/environments.md#e5) | 4 | 12.71 | 402.2 | 4.1 | ✅ | 7/7 | ✅ | 12/12 | — | — | 5287 |  |
| [lfm2.5-1.2b.npu.server.b12244](reports/lfm2.5-1.2b.npu.server.b12244.md) | [E5](reports/environments.md#e5) | 4 | 29.88 | 1317.85 | 2.0 | ✅ | 6/7 | ✅ | 10/12 | — | — | 2382 |  |
| [lfm2-8b-a1b.npu.server.b12244](reports/lfm2-8b-a1b.npu.server.b12244.md) | [E5](reports/environments.md#e5) | 4 | 24.23 | 550.86 | 6.0 | ✅ | 5/7 | ✅ | 10/12 | — | — | 6480 |  |
| [qwen3.5-4b.npu.server.b12244](reports/qwen3.5-4b.npu.server.b12244.md) | [E5](reports/environments.md#e5) | 4 | 10.6 | 372.61 | 6.0 | ✅ | 7/7 | ✅ | 11/12 | 3/4 | 21.2 | 8890 |  |
| ❌ [ministral-3-8b.npu.server.b12244](reports/ministral-3-8b.npu.server.b12244.md) | [E5](reports/environments.md#e5) | 4 | — | — | — | — | — | — | — | — | — | 7545 | server did not become healthy |
| ❌ [gemma-4-e4b.npu.server.b12244](reports/gemma-4-e4b.npu.server.b12244.md) | [E5](reports/environments.md#e5) | 4 | — | — | — | — | — | — | — | — | — | 10370 | server did not become healthy |
| ❌ [qwen3-vl-8b.npu.server.b12244](reports/qwen3-vl-8b.npu.server.b12244.md) | [E5](reports/environments.md#e5) | 4 | — | — | 6.0 | — | — | — | — | — | — | 8478 | [Errno 104] Connection reset by peer |
| [qwen3-4b-2507.cpu.server.b12244](reports/qwen3-4b-2507.cpu.server.b12244.md) | [E5](reports/environments.md#e5) | 0 | 9.84 | 22.02 | 6.0 | ✅ | 7/7 | ✅ | 11/12 | — | — | 4290 |  |
| ❌ [combo.c1.qwen3-8b.ngl28](reports/combo.c1.qwen3-8b.ngl28.md) | [E3](reports/environments.md#e3) | 4 | — | — | 32.2 | — | — | — | — | — | — | 6998 | [Errno 104] Connection reset by peer |
| [combo.c2.qwen3-8b.ngl20](reports/combo.c2.qwen3-8b.ngl20.md) | [E3](reports/environments.md#e3) | 3 | 0.89 | 24.66 | 62.6 | ✅ | 7/7 | ✅ | 10/12 | — | — | 7255 |  |
| [combo.c3.qwen3-4b.spec4](reports/combo.c3.qwen3-4b.spec4.md) | [E5](reports/environments.md#e5) | 4 | 12.53 | 401.19 | 14.0 | ✅ | 7/7 | ✅ | 12/12 | — | — | 5926 |  |
| [combo.c4.qwen3-4b.spec8](reports/combo.c4.qwen3-4b.spec8.md) | [E5](reports/environments.md#e5) | 4 | 12.44 | 400.64 | 6.0 | ✅ | 7/7 | ✅ | 7/12 | — | — | 5740 |  |
| [applab.gemma-4-e4b.server](reports/applab.gemma-4-e4b.server.md) | [E6](reports/environments.md#e6) | 4 | 9.78 | 358.64 | 2.1 | ✅ | 7/7 | ✅ | 11/12 | — | — | 7581 |  |
| ❌ [mbuf.m2.qwen3-4b.server.s1](reports/mbuf.m2.qwen3-4b.server.s1.md) | [E5](reports/environments.md#e5) | 1 | — | — | — | — | — | — | — | — | — | 4462 | server did not become healthy |
| [mbuf.m3.qwen3-4b.server.s4](reports/mbuf.m3.qwen3-4b.server.s4.md) | [E5](reports/environments.md#e5) | 4 | 12.84 | 400.96 | 12.1 | ✅ | 7/7 | ✅ | 12/12 | — | — | 5171 |  |
| ❌ [mbuf.m6.gemma-4-e4b.server](reports/mbuf.m6.gemma-4-e4b.server.md) | [E5](reports/environments.md#e5) | 4 | — | — | — | — | — | — | — | — | — | 10429 | server did not become healthy |
| ❌ [mbuf.m8.qwen3-8b.server](reports/mbuf.m8.qwen3-8b.server.md) | [E5](reports/environments.md#e5) | 4 | — | — | — | — | — | — | — | — | — | 7448 | server did not become healthy |
| ❌ [applab.qwen3-4b.server](reports/applab.qwen3-4b.server.md) | [E6](reports/environments.md#e6) | 4 | — | — | 4.1 | — | — | — | — | — | — | 3665 | HTTP Error 500: Internal Server Error |
| ❌ [applab.qwen3-8b.server](reports/applab.qwen3-8b.server.md) | [E6](reports/environments.md#e6) | 4 | — | — | 0.0 | — | — | — | — | — | — | 3440 | HTTP Error 500: Internal Server Error |
| ❌ [applab.qwen3-4b.server.r2](reports/applab.qwen3-4b.server.r2.md) | [E6](reports/environments.md#e6) | 4 | — | — | 2.1 | — | — | — | — | — | — | 3672 | HTTP Error 500: Internal Server Error |
| ❌ [applab.qwen3-4b.server.r3](reports/applab.qwen3-4b.server.r3.md) | [E6](reports/environments.md#e6) | 4 | — | — | 0.0 | — | — | — | — | — | — | 3801 | HTTP Error 500: Internal Server Error |
| ❌ [applab.qwen3-4b.server.no8b](reports/applab.qwen3-4b.server.no8b.md) | [E6](reports/environments.md#e6) | 4 | — | — | 2.1 | — | — | — | — | — | — | 3858 | HTTP Error 500: Internal Server Error |
| ❌ [applab.qwen3-4b.server.no8b2](reports/applab.qwen3-4b.server.no8b2.md) | [E6](reports/environments.md#e6) | 4 | — | — | 0.0 | — | — | — | — | — | — | 3628 | HTTP Error 500: Internal Server Error |
| [qwen3-4b-2507.npu.server.mbuf256](reports/qwen3-4b-2507.npu.server.mbuf256.md) | [E3](reports/environments.md#e3) | 4 | 12.91 | 394.34 | 6.1 | ✅ | 7/7 | ✅ | 12/12 | — | — | 5566 |  |
| [lfm2.5-1.2b.npu.server.mbuf256](reports/lfm2.5-1.2b.npu.server.mbuf256.md) | [E3](reports/environments.md#e3) | 4 | 29.63 | 1277.36 | 2.0 | ✅ | 6/7 | ✅ | 10/12 | — | — | 2468 |  |
| [lfm2-8b-a1b.npu.server.mbuf256](reports/lfm2-8b-a1b.npu.server.mbuf256.md) | [E3](reports/environments.md#e3) | 4 | 23.85 | 511.6 | 8.0 | ✅ | 6/7 | ✅ | 10/12 | — | — | 6634 |  |
| [qwen3.5-4b.npu.server.mbuf256](reports/qwen3.5-4b.npu.server.mbuf256.md) | [E3](reports/environments.md#e3) | 4 | 8.09 | 151.0 | 8.1 | ✅ | 7/7 | ✅ | 11/12 | 3/4 | 11.0 | 9374 |  |
| [qwen3-vl-4b.npu.server.mbuf256](reports/qwen3-vl-4b.npu.server.mbuf256.md) | [E3](reports/environments.md#e3) | 4 | 12.33 | 386.06 | 6.0 | ✅ | 7/7 | ✅ | 11/12 | 3/4 | 7.9 | 6665 |  |
| ❌ [ministral-3-8b.npu.server.mbuf256](reports/ministral-3-8b.npu.server.mbuf256.md) | [E3](reports/environments.md#e3) | 4 | — | — | 8.1 | — | — | — | — | — | — | 8084 | [Errno 104] Connection reset by peer |
| [qwen3-4b-thinking-2507.cpu.server.new](reports/qwen3-4b-thinking-2507.cpu.server.new.md) | [E5](reports/environments.md#e5) | 0 | 9.85 | 19.17 | 6.0 | ❌ | 5/7 | ❌ | 1/12 | — | — | 4607 |  |
| [granite-4.2-3b.cpu.server.new](reports/granite-4.2-3b.cpu.server.new.md) | [E5](reports/environments.md#e5) | 0 | 11.88 | 36.29 | 6.1 | ✅ | 6/7 | ✅ | 9/12 | — | — | 3457 |  |
| [frognano-4b.npu.server.new](reports/frognano-4b.npu.server.new.md) | [E5](reports/environments.md#e5) | 4 | 10.54 | 367.36 | 4.0 | ✅ | 7/7 | ✅ | 11/12 | — | — | 7555 |  |
| [frognano-4b.cpu.server.new](reports/frognano-4b.cpu.server.new.md) | [E5](reports/environments.md#e5) | 0 | 8.13 | 29.92 | 8.0 | ✅ | 7/7 | ✅ | 11/12 | — | — | 5953 |  |
| [qwen2.5-coder-7b.npu.server.new](reports/qwen2.5-coder-7b.npu.server.new.md) | [E5](reports/environments.md#e5) | 4 | 8.21 | 285.89 | 6.0 | ✅ | 1/7 | ✅ | 12/12 | — | — | 6636 |  |
| [qwen2.5-coder-7b.cpu.server.new](reports/qwen2.5-coder-7b.cpu.server.new.md) | [E5](reports/environments.md#e5) | 0 | 5.95 | 18.62 | 8.1 | ✅ | 1/7 | ✅ | 12/12 | — | — | 5364 |  |
| ❌ [deepseek-coder-v2-lite.cpu.server.new](reports/deepseek-coder-v2-lite.cpu.server.new.md) | [E5](reports/environments.md#e5) | 0 | — | — | 115.3 | — | — | — | — | — | — | 7778 | [Errno 28] No space left on device |
| [gpt-oss-20b.cpu.bench.new](reports/gpt-oss-20b.cpu.bench.new.md) | [E5](reports/environments.md#e5) | 0 | 9.24 | 13.25 | 112.3 | ❌ | 6/7 | ✅ | 12/12 | — | — | 12478 |  |
| [qwen3-30b-a3b-2507.cpu.server.new](reports/qwen3-30b-a3b-2507.cpu.server.new.md) | [E5](reports/environments.md#e5) | 0 | 10.01 | 13.27 | 4.1 | ✅ | 7/7 | ✅ | 12/12 | — | — | 12129 |  |
| [qwen3-4b-thinking-2507.npu.server.new.retry](reports/qwen3-4b-thinking-2507.npu.server.new.retry.md) | [E5](reports/environments.md#e5) | 4 | 12.42 | 401.01 | 4.0 | ❌ | 5/7 | ❌ | 2/12 | — | — | 5461 |  |
| [deepseek-coder-v2-lite.cpu.server.new.retry](reports/deepseek-coder-v2-lite.cpu.server.new.retry.md) | [E5](reports/environments.md#e5) | 0 | 14.35 | 25.03 | 52.1 | ✅ | 1/7 | ✅ | 10/12 | — | — | 9051 |  |
| [granite-4.2-3b.npu.server.new.retry](reports/granite-4.2-3b.npu.server.new.retry.md) | [E5](reports/environments.md#e5) | 4 | 14.04 | 412.86 | 4.0 | ✅ | 6/7 | ✅ | 10/12 | — | — | 4043 |  |
| [qwen4-35b-a3b.cpu.server](reports/qwen4-35b-a3b.cpu.server.md) | [E7](reports/environments.md#e7) | 0 | 5.18 | 7.94 | 12.2 | ✅ | 7/7 | ✅ | 12/12 | — | — | 3412 |  |

### 4.4 llama-bench

Table 3. `pp512` / `tg128` throughput in tokens/s at context depth 0 and 2048.

| Test | Env | htp | pp512 | tg128 | pp512 @2k | tg128 @2k | Note |
|---|---|---|---:|---:|---:|---:|---|
| [qwen3-4b-2507.npu.bench](reports/qwen3-4b-2507.npu.bench.md) | [E1](reports/environments.md#e1) | — | 441.41 | 12.99 | 330.31 | 9.19 |  |
| [qwen3-4b-2507.cpu.bench](reports/qwen3-4b-2507.cpu.bench.md) | [E1](reports/environments.md#e1) | — | 33.59 | 10.2 | 20.77 | 5.1 |  |
| ❌ [qwen3-8b.npu.bench](reports/qwen3-8b.npu.bench.md) | [E1](reports/environments.md#e1) | — | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| [lfm2-8b-a1b.npu.bench](reports/lfm2-8b-a1b.npu.bench.md) | [E1](reports/environments.md#e1) | — | 555.4 | 24.9 | 536.24 | 22.39 |  |
| [lfm2-8b-a1b.cpu.bench](reports/lfm2-8b-a1b.cpu.bench.md) | [E1](reports/environments.md#e1) | — | 50.52 | 25.09 | 46.72 | 7.82 |  |
| ❌ [granite-4-h-tiny.npu.bench](reports/granite-4-h-tiny.npu.bench.md) | [E1](reports/environments.md#e1) | — | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| [phi-4-mini.npu.bench](reports/phi-4-mini.npu.bench.md) | [E1](reports/environments.md#e1) | — | 502.45 | 13.73 | 398.25 | 10.51 |  |
| ❌ [gemma-3-4b.npu.bench](reports/gemma-3-4b.npu.bench.md) | [E1](reports/environments.md#e1) | — | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| [qwen3-vl-4b.npu.bench](reports/qwen3-vl-4b.npu.bench.md) | [E1](reports/environments.md#e1) | — | 430.88 | 13.0 | 323.27 | 9.16 |  |
| [lfm2-vl-1.6b.npu.bench](reports/lfm2-vl-1.6b.npu.bench.md) | [E1](reports/environments.md#e1) | — | 🥉 1440.54 | 27.87 | 🥉 1254.22 | 🥈 26.59 |  |
| [qwen3-vl-8b.npu.bench](reports/qwen3-vl-8b.npu.bench.md) | [E1](reports/environments.md#e1) | — | 263.45 | 7.79 | 218.88 | 6.25 |  |
| [qwen3.5-4b.npu.bench](reports/qwen3.5-4b.npu.bench.md) | [E1](reports/environments.md#e1) | — | 159.97 | 8.79 | 153.63 | 8.51 |  |
| ❌ [qwen3.5-9b.npu.bench](reports/qwen3.5-9b.npu.bench.md) | [E1](reports/environments.md#e1) | — | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| ❌ [gemma-4-e4b.npu.bench](reports/gemma-4-e4b.npu.bench.md) | [E1](reports/environments.md#e1) | — | — | — | — | — | llama-bench rc=-6: ['warning: 360\t../csu/libc-start.c: No s… |
| ❌ [granite-4.2-8b.npu.bench](reports/granite-4.2-8b.npu.bench.md) | [E1](reports/environments.md#e1) | — | — | — | — | — | llama-bench rc=-9: ['ggml-hex: device 3: HTP3 (phys=0, virt=… |
| [llama-3.2-3b.npu.bench](reports/llama-3.2-3b.npu.bench.md) | [E2](reports/environments.md#e2) | — | 593.74 | 16.54 | 467.02 | 12.58 |  |
| [lfm2.5-1.2b.npu.bench](reports/lfm2.5-1.2b.npu.bench.md) | [E3](reports/environments.md#e3) | — | 1438.99 | 🥉 29.47 | 🥈 1261.92 | 🥉 25.74 |  |
| [phi-mini-moe.npu.bench](reports/phi-mini-moe.npu.bench.md) | [E3](reports/environments.md#e3) | — | 411.07 | 18.35 | 326.34 | 11.82 |  |
| [olmoe-1b-7b.npu.bench](reports/olmoe-1b-7b.npu.bench.md) | [E3](reports/environments.md#e3) | — | 639.39 | 🥇 30.45 | 583.62 | 17.61 |  |
| ❌ [gemma-3-4b.npu.bench.d0](reports/gemma-3-4b.npu.bench.d0.md) | [E3](reports/environments.md#e3) | 1 | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| ❌ [qwen3-4b-2507.npu.bench.b12244.s1](reports/qwen3-4b-2507.npu.bench.b12244.s1.md) | [E5](reports/environments.md#e5) | 1 | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| [qwen3-4b-2507.npu.bench.b12244](reports/qwen3-4b-2507.npu.bench.b12244.md) | [E5](reports/environments.md#e5) | 4 | 445.53 | 9.69 | 334.96 | 9.21 |  |
| ❌ [qwen3-8b.npu.bench.b12244](reports/qwen3-8b.npu.bench.b12244.md) | [E5](reports/environments.md#e5) | 4 | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| ❌ [qwen3-4b-2507.npu.bench.b12244.s1.d0](reports/qwen3-4b-2507.npu.bench.b12244.s1.d0.md) | [E5](reports/environments.md#e5) | 1 | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| [lfm2.5-1.2b.npu.bench.b12244](reports/lfm2.5-1.2b.npu.bench.b12244.md) | [E5](reports/environments.md#e5) | 4 | 🥈 1461.56 | 🥈 30.31 | 🥇 1270.59 | 🥇 27.23 |  |
| [lfm2-8b-a1b.npu.bench.b12244](reports/lfm2-8b-a1b.npu.bench.b12244.md) | [E5](reports/environments.md#e5) | 4 | 595.55 | 24.26 | 562.52 | 22.39 |  |
| [qwen3.5-4b.npu.bench.b12244](reports/qwen3.5-4b.npu.bench.b12244.md) | [E5](reports/environments.md#e5) | 4 | 398.98 | 11.09 | 383.81 | 10.36 |  |
| ❌ [gemma-4-e4b.npu.bench.b12244](reports/gemma-4-e4b.npu.bench.b12244.md) | [E5](reports/environments.md#e5) | 4 | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| [qwen3-4b-2507.cpu.bench.b12244](reports/qwen3-4b-2507.cpu.bench.b12244.md) | [E5](reports/environments.md#e5) | 0 | 30.57 | 10.22 | 20.48 | 5.08 |  |
| [qwen3-8b.npu.bench.b12244.d0](reports/qwen3-8b.npu.bench.b12244.d0.md) | [E5](reports/environments.md#e5) | 4 | 269.82 | 7.99 | — | — |  |
| [tops.t1.qwen3-4b-q4.hmx](reports/tops.t1.qwen3-4b-q4.hmx.md) | [E5](reports/environments.md#e5) | 4 | 445.23 | 13.13 | — | — |  |
| [tops.t2.qwen3-4b-q4.nohmx](reports/tops.t2.qwen3-4b-q4.nohmx.md) | [E5](reports/environments.md#e5) | 4 | 24.81 | 12.99 | — | — |  |
| [tops.t3.qwen3-4b-q4.balanced](reports/tops.t3.qwen3-4b-q4.balanced.md) | [E5](reports/environments.md#e5) | 4 | 444.99 | 12.86 | — | — |  |
| ❌ [tops.t4.qwen3-4b-q8.hmx](reports/tops.t4.qwen3-4b-q8.hmx.md) | [E5](reports/environments.md#e5) | 4 | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| [tops.t5.lfm2.5-1.2b.hmx](reports/tops.t5.lfm2.5-1.2b.hmx.md) | [E5](reports/environments.md#e5) | 4 | 🥇 1463.7 | 20.73 | — | — |  |
| [tops.t5b.lfm2.5-1.2b.nohmx](reports/tops.t5b.lfm2.5-1.2b.nohmx.md) | [E5](reports/environments.md#e5) | 4 | 104.24 | 28.91 | — | — |  |
| ❌ [gemma-4-e4b.npu.bench.b12244.d0](reports/gemma-4-e4b.npu.bench.b12244.d0.md) | [E5](reports/environments.md#e5) | 4 | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| ❌ [mbuf.m1.qwen3-4b.bench.s1](reports/mbuf.m1.qwen3-4b.bench.s1.md) | [E5](reports/environments.md#e5) | 1 | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| [mbuf.m4.qwen3-4b-q8.bench](reports/mbuf.m4.qwen3-4b-q8.bench.md) | [E5](reports/environments.md#e5) | 4 | 439.51 | 8.45 | 332.34 | 6.65 |  |
| ❌ [mbuf.m5.gemma-4-e4b.bench](reports/mbuf.m5.gemma-4-e4b.bench.md) | [E5](reports/environments.md#e5) | 4 | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| [mbuf.m7.qwen3-8b.bench](reports/mbuf.m7.qwen3-8b.bench.md) | [E5](reports/environments.md#e5) | 4 | 268.66 | 7.85 | 223.8 | 6.27 |  |
| ❌ [mbuf.m1.qwen3-4b.bench.s1.d0](reports/mbuf.m1.qwen3-4b.bench.s1.d0.md) | [E5](reports/environments.md#e5) | 1 | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| ❌ [mbuf.m5.gemma-4-e4b.bench.d0](reports/mbuf.m5.gemma-4-e4b.bench.d0.md) | [E5](reports/environments.md#e5) | 4 | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mmap failed … |
| [qwen3-4b-thinking-2507.cpu.bench.new](reports/qwen3-4b-thinking-2507.cpu.bench.new.md) | [E5](reports/environments.md#e5) | 0 | 26.22 | 10.19 | 20.51 | 4.97 |  |
| [granite-4.2-3b.npu.bench.new](reports/granite-4.2-3b.npu.bench.new.md) | [E5](reports/environments.md#e5) | 4 | 471.36 | 14.97 | 333.48 | 11.28 |  |
| [granite-4.2-3b.cpu.bench.new](reports/granite-4.2-3b.cpu.bench.new.md) | [E5](reports/environments.md#e5) | 0 | 42.63 | 12.35 | 27.44 | 7.7 |  |
| [frognano-4b.npu.bench.new](reports/frognano-4b.npu.bench.new.md) | [E5](reports/environments.md#e5) | 4 | 396.99 | 11.16 | 383.45 | 10.52 |  |
| [frognano-4b.cpu.bench.new](reports/frognano-4b.cpu.bench.new.md) | [E5](reports/environments.md#e5) | 0 | 31.83 | 8.25 | 26.72 | 7.06 |  |
| [qwen2.5-coder-7b.npu.bench.new](reports/qwen2.5-coder-7b.npu.bench.new.md) | [E5](reports/environments.md#e5) | 4 | 301.37 | 8.42 | 262.54 | 7.52 |  |
| [qwen2.5-coder-7b.cpu.bench.new](reports/qwen2.5-coder-7b.cpu.bench.new.md) | [E5](reports/environments.md#e5) | 0 | 20.17 | 6.1 | 16.06 | 5.02 |  |
| [qwen3-4b-thinking-2507.npu.bench.new.retry](reports/qwen3-4b-thinking-2507.npu.bench.new.retry.md) | [E5](reports/environments.md#e5) | 4 | 443.73 | 12.6 | 333.89 | 9.0 |  |
| [deepseek-coder-v2-lite.cpu.bench.new.retry](reports/deepseek-coder-v2-lite.cpu.bench.new.retry.md) | [E5](reports/environments.md#e5) | 0 | 27.37 | 10.16 | 18.47 | 7.8 |  |
| ❌ [qwen3-30b-a3b-2507.npu6.llamabench](reports/qwen3-30b-a3b-2507.npu6.llamabench.md) | [E5](reports/environments.md#e5) | 6 | — | — | — | — | llama-bench rc=1: ["llama_bench: error: failed to load model… |
| ❌ [gpt-oss-20b.cpu.llamabench.retry](reports/gpt-oss-20b.cpu.llamabench.retry.md) | [E1](reports/environments.md#e1) | — | — | — | — | — | not enough disk for gpt-oss-20b-MXFP4.gguf: needs 11548 MB, … |
| [qwen3-30b-a3b-2507.cpu.llamabench.retry](reports/qwen3-30b-a3b-2507.cpu.llamabench.retry.md) | [E5](reports/environments.md#e5) | 0 | 14.85 | 10.45 | 10.95 | 6.13 |  |
| [gpt-oss-20b.cpu.llamabench.retry.d0](reports/gpt-oss-20b.cpu.llamabench.retry.d0.md) | [E5](reports/environments.md#e5) | 0 | 17.85 | 8.2 | — | — |  |

### 4.5 Runs without a result

| Test | Status |
|---|---|
| qwen3-8b.npu.bench.retry | started |
| granite-4.2-8b.npu.server | started |
| ministral-3-8b.npu.bench | skipped-unsafe |
| llama-3.2-3b.npu.server | started |
| qwen3-4b-2507.npu.server.rerun | started |
| qwen3-8b.npu.bench.d0 | skipped-unsafe |
| granite-4-h-tiny.npu.bench.d0 | skipped-unsafe |
| qwen3-8b.npu.bench.retry2 | skipped-unsafe |
| qwen3.5-9b.npu.bench.d0 | skipped-unsafe |
| gemma-4-e4b.npu.bench.d0 | skipped-unsafe |
| granite-4.2-8b.npu.bench.d0 | skipped-unsafe |
| qwen3-vl-8b.npu.server.vfix2 | hung |
| ministral-3-8b.npu.server.vfix2 | skipped-hung |
| gemma-4-e4b.npu.server.vfix2 | skipped-hung |
| qwen3-8b.npu.server.tr | hung (NPU wedged on the first request, board reset by hand) |
| qwen3-8b.npu.server.tr2 | hung after tool case 5 of 7 (NPU wedged, sysrq reset); [partial transcript](results/performance/transcripts/qwen3-8b.npu.server.tr2.transcript.jsonl) |
| qwen3-4b-thinking-2507.npu.bench.new, .server.new | no progress for 15 min, soak watcher reset; both passed on the retry |
| granite-4.2-3b.npu.server.new | no progress for 15 min (NPU stall), soak watcher reset; passed on the retry ([`.retry`](reports/granite-4.2-3b.npu.server.new.retry.md)) |
| deepseek-coder-v2-lite.cpu.bench.new | download stalled on a full disk, soak watcher reset; passed on the retry |
| gpt-oss-20b.cpu.server.new | silent for 15 min while loading with `--load-mode mmap+mlock`, soak watcher reset. The same model's `.bench.new` item ran the server tests with plain mmap, so the server numbers above come from that run |
| qwen3-30b-a3b-2507.cpu.bench.new | refused: gpt-oss's 12 GB file was still on disk after the reset. llama-bench for both big MoE models passed on the retry ([Qwen3-30B](reports/qwen3-30b-a3b-2507.cpu.llamabench.retry.md), [gpt-oss at depth 0](reports/gpt-oss-20b.cpu.llamabench.retry.d0.md)) |

### 4.6 llama.cpp build comparison

Table 4. Same model and device on the original build (`7fe450e`, 2026-10-02) and a newer upstream build
(`b12244` / `d5bbcd1`, 2026-11-10, built with the Snapdragon toolchain `arm64-linux:v0.8`). Best run per build.
🟢 better by 3% or more, 🔴 worse by 3% or more, ⚪ within 3%.

| Model | Device | Metric | `7fe450e` | `d5bbcd1` | Change |
|---|---|---|---:|---:|---:|
| deepseek-coder-v2-lite | cpu | server | ❌ | ❌ [deepseek-coder-v2-lite.cpu.server.new](reports/deepseek-coder-v2-lite.cpu.server.new.md) | |
| gemma-4-e4b | npu | llamabench | ❌ | ❌ [mbuf.m5.gemma-4-e4b.bench.d0](reports/mbuf.m5.gemma-4-e4b.bench.d0.md) | |
| gemma-4-e4b | npu | server | ok | ❌ [mbuf.m6.gemma-4-e4b.server](reports/mbuf.m6.gemma-4-e4b.server.md) | |
| lfm2-8b-a1b | npu | pp512_d0 | [555.4](reports/lfm2-8b-a1b.npu.bench.md) | [595.55](reports/lfm2-8b-a1b.npu.bench.b12244.md) | 🟢 +7% |
| lfm2-8b-a1b | npu | tg128_d0 | [24.9](reports/lfm2-8b-a1b.npu.bench.md) | [24.26](reports/lfm2-8b-a1b.npu.bench.b12244.md) | ⚪ -3% |
| lfm2-8b-a1b | npu | pp512_d2048 | [536.24](reports/lfm2-8b-a1b.npu.bench.md) | [562.52](reports/lfm2-8b-a1b.npu.bench.b12244.md) | 🟢 +5% |
| lfm2-8b-a1b | npu | tg128_d2048 | [22.39](reports/lfm2-8b-a1b.npu.bench.md) | [22.39](reports/lfm2-8b-a1b.npu.bench.b12244.md) | ⚪ +0% |
| lfm2-8b-a1b | npu | Gen t/s | [23.97](reports/lfm2-8b-a1b.npu.server.tr.md) | [24.23](reports/lfm2-8b-a1b.npu.server.b12244.md) | ⚪ +1% |
| lfm2-8b-a1b | npu | Prefill t/s | [511.4](reports/lfm2-8b-a1b.npu.server.tr.md) | [550.86](reports/lfm2-8b-a1b.npu.server.b12244.md) | 🟢 +8% |
| lfm2-8b-a1b | npu | Tools | 6/7 | 5/7 | |
| lfm2-8b-a1b | npu | Quiz | 10/12 | 10/12 | |
| lfm2-8b-a1b | npu | Peak RAM MB | [6597](reports/lfm2-8b-a1b.npu.server.tr.md) | [6480](reports/lfm2-8b-a1b.npu.server.b12244.md) | ⚪ -2% |
| lfm2.5-1.2b | npu | pp512_d0 | [1438.99](reports/lfm2.5-1.2b.npu.bench.md) | [1461.56](reports/lfm2.5-1.2b.npu.bench.b12244.md) | ⚪ +2% |
| lfm2.5-1.2b | npu | tg128_d0 | [29.47](reports/lfm2.5-1.2b.npu.bench.md) | [30.31](reports/lfm2.5-1.2b.npu.bench.b12244.md) | ⚪ +3% |
| lfm2.5-1.2b | npu | pp512_d2048 | [1261.92](reports/lfm2.5-1.2b.npu.bench.md) | [1270.59](reports/lfm2.5-1.2b.npu.bench.b12244.md) | ⚪ +1% |
| lfm2.5-1.2b | npu | tg128_d2048 | [25.74](reports/lfm2.5-1.2b.npu.bench.md) | [27.23](reports/lfm2.5-1.2b.npu.bench.b12244.md) | 🟢 +6% |
| lfm2.5-1.2b | npu | Gen t/s | [29.13](reports/lfm2.5-1.2b.npu.server.md) | [29.88](reports/lfm2.5-1.2b.npu.server.b12244.md) | ⚪ +3% |
| lfm2.5-1.2b | npu | Prefill t/s | [1263.86](reports/lfm2.5-1.2b.npu.server.md) | [1317.85](reports/lfm2.5-1.2b.npu.server.b12244.md) | 🟢 +4% |
| lfm2.5-1.2b | npu | Tools | 6/7 | 6/7 | |
| lfm2.5-1.2b | npu | Quiz | 10/12 | 10/12 | |
| lfm2.5-1.2b | npu | Peak RAM MB | [2504](reports/lfm2.5-1.2b.npu.server.md) | [2382](reports/lfm2.5-1.2b.npu.server.b12244.md) | 🟢 -5% |
| ministral-3-8b | npu | server | ok | ❌ [ministral-3-8b.npu.server.b12244](reports/ministral-3-8b.npu.server.b12244.md) | |
| qwen3-30b-a3b-2507 | npu | llamabench | ❌ | ❌ [qwen3-30b-a3b-2507.npu6.llamabench](reports/qwen3-30b-a3b-2507.npu6.llamabench.md) | |
| qwen3-4b-2507 | cpu | pp512_d0 | [33.59](reports/qwen3-4b-2507.cpu.bench.md) | [30.57](reports/qwen3-4b-2507.cpu.bench.b12244.md) | 🔴 -9% |
| qwen3-4b-2507 | cpu | tg128_d0 | [10.2](reports/qwen3-4b-2507.cpu.bench.md) | [10.22](reports/qwen3-4b-2507.cpu.bench.b12244.md) | ⚪ +0% |
| qwen3-4b-2507 | cpu | pp512_d2048 | [20.77](reports/qwen3-4b-2507.cpu.bench.md) | [20.48](reports/qwen3-4b-2507.cpu.bench.b12244.md) | ⚪ -1% |
| qwen3-4b-2507 | cpu | tg128_d2048 | [5.1](reports/qwen3-4b-2507.cpu.bench.md) | [5.08](reports/qwen3-4b-2507.cpu.bench.b12244.md) | ⚪ -0% |
| qwen3-4b-2507 | cpu | Gen t/s | [10.0](reports/qwen3-4b-2507.cpu.server.tr.md) | [9.84](reports/qwen3-4b-2507.cpu.server.b12244.md) | ⚪ -2% |
| qwen3-4b-2507 | cpu | Prefill t/s | [27.81](reports/qwen3-4b-2507.cpu.server.tr.md) | [22.02](reports/qwen3-4b-2507.cpu.server.b12244.md) | 🔴 -21% |
| qwen3-4b-2507 | cpu | Tools | 7/7 | 7/7 | |
| qwen3-4b-2507 | cpu | Quiz | 11/12 | 11/12 | |
| qwen3-4b-2507 | cpu | Peak RAM MB | [4482](reports/qwen3-4b-2507.cpu.server.tr.md) | [4290](reports/qwen3-4b-2507.cpu.server.b12244.md) | 🟢 -4% |
| qwen3-4b-2507 | npu | pp512_d0 | [441.41](reports/qwen3-4b-2507.npu.bench.md) | [445.23](reports/tops.t1.qwen3-4b-q4.hmx.md) | ⚪ +1% |
| qwen3-4b-2507 | npu | tg128_d0 | [12.99](reports/qwen3-4b-2507.npu.bench.md) | [13.13](reports/tops.t1.qwen3-4b-q4.hmx.md) | ⚪ +1% |
| qwen3-4b-2507 | npu | pp512_d2048 | [330.31](reports/qwen3-4b-2507.npu.bench.md) | ❌ |  |
| qwen3-4b-2507 | npu | tg128_d2048 | [9.19](reports/qwen3-4b-2507.npu.bench.md) | ❌ |  |
| qwen3-4b-2507 | npu | Gen t/s | [12.79](reports/qwen3-4b-2507.npu.server.tr.md) | [12.71](reports/qwen3-4b-2507.npu.server.b12244.md) | ⚪ -1% |
| qwen3-4b-2507 | npu | Prefill t/s | [395.46](reports/qwen3-4b-2507.npu.server.tr.md) | [402.2](reports/qwen3-4b-2507.npu.server.b12244.md) | ⚪ +2% |
| qwen3-4b-2507 | npu | Tools | 7/7 | 7/7 | |
| qwen3-4b-2507 | npu | Quiz | 12/12 | 12/12 | |
| qwen3-4b-2507 | npu | Peak RAM MB | [5405](reports/qwen3-4b-2507.npu.server.tr.md) | [5287](reports/qwen3-4b-2507.npu.server.b12244.md) | ⚪ -2% |
| qwen3-4b-2507-q8 | npu | llamabench | ❌ | ❌ [tops.t4.qwen3-4b-q8.hmx](reports/tops.t4.qwen3-4b-q8.hmx.md) | |
| qwen3-8b | npu | pp512_d0 | ❌ | [269.82](reports/qwen3-8b.npu.bench.b12244.d0.md) |  |
| qwen3-8b | npu | tg128_d0 | ❌ | [7.99](reports/qwen3-8b.npu.bench.b12244.d0.md) |  |
| qwen3-8b | npu | server | ok | ❌ [mbuf.m8.qwen3-8b.server](reports/mbuf.m8.qwen3-8b.server.md) | |
| qwen3-vl-8b | npu | pp512_d0 | [263.45](reports/qwen3-vl-8b.npu.bench.md) | ❌ |  |
| qwen3-vl-8b | npu | tg128_d0 | [7.79](reports/qwen3-vl-8b.npu.bench.md) | ❌ |  |
| qwen3-vl-8b | npu | pp512_d2048 | [218.88](reports/qwen3-vl-8b.npu.bench.md) | ❌ |  |
| qwen3-vl-8b | npu | tg128_d2048 | [6.25](reports/qwen3-vl-8b.npu.bench.md) | ❌ |  |
| qwen3-vl-8b | npu | server | ok | ❌ [qwen3-vl-8b.npu.server.b12244](reports/qwen3-vl-8b.npu.server.b12244.md) | |
| qwen3.5-4b | npu | pp512_d0 | [159.97](reports/qwen3.5-4b.npu.bench.md) | [398.98](reports/qwen3.5-4b.npu.bench.b12244.md) | 🟢 +149% |
| qwen3.5-4b | npu | tg128_d0 | [8.79](reports/qwen3.5-4b.npu.bench.md) | [11.09](reports/qwen3.5-4b.npu.bench.b12244.md) | 🟢 +26% |
| qwen3.5-4b | npu | pp512_d2048 | [153.63](reports/qwen3.5-4b.npu.bench.md) | [383.81](reports/qwen3.5-4b.npu.bench.b12244.md) | 🟢 +150% |
| qwen3.5-4b | npu | tg128_d2048 | [8.51](reports/qwen3.5-4b.npu.bench.md) | [10.36](reports/qwen3.5-4b.npu.bench.b12244.md) | 🟢 +22% |
| qwen3.5-4b | npu | Gen t/s | [8.59](reports/qwen3.5-4b.npu.server.md) | [10.6](reports/qwen3.5-4b.npu.server.b12244.md) | 🟢 +23% |
| qwen3.5-4b | npu | Prefill t/s | [151.21](reports/qwen3.5-4b.npu.server.md) | [372.61](reports/qwen3.5-4b.npu.server.b12244.md) | 🟢 +146% |
| qwen3.5-4b | npu | Tools | 7/7 | 7/7 | |
| qwen3.5-4b | npu | Quiz | 11/12 | 11/12 | |
| qwen3.5-4b | npu | Vision | 3/4 | 3/4 | |
| qwen3.5-4b | npu | Peak RAM MB | [9557](reports/qwen3.5-4b.npu.server.md) | [8890](reports/qwen3.5-4b.npu.server.b12244.md) | 🟢 -7% |

### 4.7 40 TOPS tests

![Measured TOPS vs advertised](docs/figures/tops.svg)

*Figure 3. Effective TOPS during prompt reading vs the advertised 40 TOPS.*

The vendor advertises "up to 40 dense TOPS of NPU acceleration for vision models, LLMs, and multi-modal AI
inference" ([sources](docs/sources.md)). These llama-bench runs (llama.cpp `d5bbcd1`, 4 NPU sessions, Q4_0) measure
how much of that an LLM workload reaches. Effective TOPS = prompt tokens/s × 2 × parameters, the usual estimate
for a transformer's forward pass. Generation is memory-bound and does not use the TOPS; see §4.1 and §6.

Table 5. Prompt throughput (t/s) by prompt size, with the matrix engine (HMX) on or off and two power modes.

| Test | Model | Matrix engine (HMX) | Power mode | pp128 | pp512 | pp2048 | tg128 | Effective TOPS (pp512) | Share of 40 |
|---|---|---|---|---:|---:|---:|---:|---:|---:|
| [tops.t1.qwen3-4b-q4.hmx](reports/tops.t1.qwen3-4b-q4.hmx.md) | qwen3-4b-2507 | on | burst (default) | 386.97 | 445.23 | 401.2 | 13.13 | 3.58 | 9% |
| [tops.t2.qwen3-4b-q4.nohmx](reports/tops.t2.qwen3-4b-q4.nohmx.md) | qwen3-4b-2507 | off | burst (default) | 27.99 | 24.81 | 16.97 | 12.99 | 0.2 | 0% |
| [tops.t3.qwen3-4b-q4.balanced](reports/tops.t3.qwen3-4b-q4.balanced.md) | qwen3-4b-2507 | on | balanced | 383.86 | 444.99 | 400.59 | 12.86 | 3.58 | 9% |
| ❌ [tops.t4.qwen3-4b-q8.hmx](reports/tops.t4.qwen3-4b-q8.hmx.md) | qwen3-4b-2507-q8 | on | burst (default) | — | — | — | — | — | llama-bench rc=-6: [' what(): ggml-hex: fastrpc_mm… |
| [tops.t5.lfm2.5-1.2b.hmx](reports/tops.t5.lfm2.5-1.2b.hmx.md) | lfm2.5-1.2b | on | burst (default) | 1191.64 | 1463.7 | 1383.25 | 20.73 | 3.43 | 9% |
| [tops.t5b.lfm2.5-1.2b.nohmx](reports/tops.t5b.lfm2.5-1.2b.nohmx.md) | lfm2.5-1.2b | off | burst (default) | 106.49 | 104.24 | 89.84 | 28.91 | 0.24 | 1% |

Findings:

- **The matrix engine does all the prompt work.** Turning it off (`GGML_HEXAGON_NHMX=0`) drops Qwen3-4B prompt
  reading from 445 to 25 t/s (18× slower, below the 4 CPU cores at 28 t/s) and LFM2.5-1.2B from 1464 to 104 t/s.
- **Prompt throughput hits the same ceiling of about 3.5 TOPS on both models** (1.2B and 4B), and it does not
  grow with prompt size. A fixed ceiling across models points at the execution path rather than the model: Q4_0
  weights are unpacked on the vector units and fed to the matrix engine at 16-bit precision, while the 40 TOPS
  figure is the matrix engine's dense 8-bit integer rate.
- **Power mode makes no difference** (`burst` vs `balanced`: 445 vs 445 t/s), so clock and bus votes are not the
  limit.
- **The 8-bit model (Q8_0), the closest format to the 40 TOPS precision, fails at the default buffer chunks**
  (`fastrpc_mmap failed`). With `GGML_HEXAGON_MBUF=256,256` it loads (§4.10) and reads prompts at 440 t/s, the
  same ~3.5 TOPS ceiling as Q4_0, so 8-bit weights do not unlock more of the matrix engine in llama.cpp.
- **Generation is unaffected by the matrix engine** (Qwen3-4B 13.1 vs 13.0 t/s). For LFM2.5-1.2B this llama-bench
  run measured lower generation with HMX on (20.7 vs 28.9 t/s), but the same build's earlier bench measured 30.3
  t/s with HMX on, so that difference is not reliable from one run.
- **Qualcomm's own runtime gets 2-3× further.** A like-for-like run at llama-bench's prompt sizes (fresh prompt of
  N tokens, time to first token, median of 3, [raw](results/probes/genie_prefill_sizes.txt),
  [script](bench/probes/genie_prefill.py)):

  | Prompt tokens | Genie TTFT | Genie t/s (incl. overhead) | llama.cpp NPU t/s |
  |---|---|---|---|
  | 128 | 0.207 s | 618 | 387 |
  | 512 | 0.495 s | 1034 | 445 |
  | 2048 | 1.909 s | 1073 | 401 |

  At 512 tokens that is **~8.3 TOPS, 21% of 40**, 2.3× llama.cpp. The difference between sizes (128→512: 1334 t/s,
  512→2048: 1086 t/s) removes Genie's fixed per-request cost and gives about 9-11 TOPS; the earlier single
  long-prompt probe (~2770 tokens in 2.15 s, ~1290 t/s, ~10.4 TOPS,
  [raw](results/probes/genie_prefill_qwen3-4b.txt)) agrees with that. Token counts are from the Qwen3 tokenizer,
  since Genie's stream does not report them. Each request used a fresh Genie session.
- **Result: with llama.cpp, LLM prompt processing reaches about 9% of the advertised 40 TOPS; with Qualcomm's
  Genie about 21-26%.** Neither comes close to 40 TOPS for an LLM.

### 4.8 Memory bandwidth

![Memory bandwidth](docs/figures/memory-bandwidth.svg)

*Figure 4. Measured memory bandwidth. Token generation is bounded by this ceiling.*

Table 6. CPU memory bandwidth measured on the board with a STREAM-style test
([source](bench/probes/bw.c), [raw](results/probes/memory_bandwidth.txt)), 256 MB per thread.

| Cores | Read GB/s | Copy GB/s |
|---|---:|---:|
| 1× Cortex-A78 | 16.7 | 24.7 |
| 2× Cortex-A78 | 27.8 | 30.2 |
| 4× Cortex-A78 | 26.1 | 27.2 |
| 4× Cortex-A55 | 5.7 | 8.7 |
| All 8 | 28.4 | 29.6 |

The usable memory bandwidth is **about 28-30 GB/s**, well below the ~51 GB/s that the product brief's
"4x16 LPDDR5/5x @ 3200 MHz" implies, and two CPU cores already saturate it. LLM generation reads every weight
once per token, so this is the ceiling for generation speed on any engine. Measured against it, NPU generation
is already at the limit: Qwen3-4B at 12.8 t/s reads ~2.4 GB per token, about 31 GB/s, and Qwen3-8B at 7.6 t/s
about 34 GB/s (the NPU may see slightly more bandwidth than the CPU cluster). This is why the CPU nearly matches
the NPU for generation while the NPU is 14× faster at reading prompts.

### 4.9 Combination tests

Table 7. Using the NPU and CPU together (llama.cpp; C1, C2 on `7fe450e`, the rest on `d5bbcd1`).

| Test | Setup | Result |
|---|---|---|
| [C1](reports/combo.c1.qwen3-8b.ngl28.md) | Qwen3-8B, 28 layers on NPU (4 sessions), rest on CPU | ❌ crashed after 30 min (connection reset) |
| [C2](reports/combo.c2.qwen3-8b.ngl20.md) | Qwen3-8B, 20 layers on NPU (3 sessions), rest on CPU | ✅ 7/7 tools, 10/12 quiz, but **0.89 t/s** generation, 25 t/s prefill |
| [C3](reports/combo.c3.qwen3-4b.spec4.md) | Qwen3-4B on NPU + Qwen3-0.6B draft on CPU, 4-token drafts | ✅ 7/7, 12/12, **12.5 t/s** (no gain over 12.7 without a draft) |
| [C4](reports/combo.c4.qwen3-4b.spec8.md) | Same, 8-token drafts | ❌ answered 7 quiz questions correctly, then hung and crashed (timeouts, connection refused) |
| [Parallel](results/probes/combo_parallel.jsonl) | Qwen3-4B on NPU (host threads on A55) + LFM2-8B-A1B on CPU (A78), both generating at once ([script](bench/probes/combo_parallel.py)) | NPU 10.9 → 10.3 t/s, CPU 26.4 → **15.4 t/s**, total **25.7 t/s**, 9.4 GB RAM |

Findings:

- **Splitting a model between NPU and CPU does not get around the NPU mapping limit usefully**: with more layers on
  the NPU it crashes, with fewer it works but is 8× slower than running it on the NPU alone.
- **Speculative decoding gives nothing here.** The draft model guesses essay text poorly, and every speculation
  step still has to read the full 4B model's weights; with 8-token drafts the server hung.
- **Running two models at once does not add throughput.** Both compete for the same ~30 GB/s; together they
  produce less than the CPU model alone. It is still useful when two different models must be available at once.
- Driving the NPU from the slow A55 cores costs about 15% generation speed (10.9 vs 12.7 t/s from the A78s).

### 4.10 Arduino App Lab path (Gemma 4 E4B)

Gemma 4 E4B is in Arduino's curated model list as a llama.cpp model (`llamacpp:gemma-4-E4B_q4_0-it`), installed
with `arduino-app-cli model install` and served by App Lab's own container
(`ghcr.io/arduino/app-bricks/llamacpp-npu-runner:0.13.2`, llama.cpp `f4d8af608`). The suite started that container
from Arduino's shipped `service_compose.yaml`, unchanged, and ran the same tests against it
([run](reports/applab.gemma-4-e4b.server.md)).

| | Gemma 4 E4B, App Lab | Gemma 4 E4B, plain llama.cpp (`7fe450e`, `d5bbcd1`) |
|---|---|---|
| Loads | ✅ first reply after 4.5 s | ❌ `fastrpc_mmap failed` / server never healthy, every attempt |
| Tools / quiz | **7/7**, **11/12** | — |
| JSON schema, needle | ✅, ✅ | — |
| Generation / prompt | 9.8 / 359 t/s | — |
| Peak RAM / pinned NPU memory | 7.6 GB / 3.4 GB | — |

What App Lab's runner does differently, from its compose file and `configure-llamacpp.py`:

- **`GGML_HEXAGON_MBUF=256,256`**: the backend maps NPU memory in 256 MiB chunks instead of the defaults (512 MiB
  compute, 1 GiB weights). Arduino's own notes: with 512 MiB chunks, "mapping a 512 MiB chunk failed at random
  (3 loads in 5 for gemma-4-E4B, 0 in 9 once MBUF was 256)". Every llama.cpp run in this report used the defaults.
- **Session sizing from the GGUF header**: one NPU session offers about 3134 MiB of address space; the runner sizes
  weights, KV cache and compute buffers per model and fills at most 85% of it per session, then picks the session
  count. Gemma 4's per-layer token embeddings stay on the CPU, so only about a third of the file goes to the NPU.
- Context capped automatically for models that need all four sessions; `GGML_HEXAGON_OPBATCH=2048`, batch
  1024 / micro-batch 512, threads pinned to the A78 cores.

### 4.11 MBUF rerun of the main picks

Seven NPU server configurations from the main tables were rerun on 2026-11-10 with `GGML_HEXAGON_MBUF=256,256`.
They used the original build (`7fe450e`) and environment E3, each from a fresh reboot.

Table 6. Same model and test, default buffer chunks vs `MBUF=256,256`.

| Model | Default: tools / quiz / vision | MBUF 256: tools / quiz / vision | Gen t/s | Prefill t/s | Outcome |
|---|---|---|---|---|---|
| Qwen3-4B-2507 | 7/7, 12/12 | [7/7, 12/12](reports/qwen3-4b-2507.npu.server.mbuf256.md) | 12.6 → 12.9 | 395 → 394 | ✅ same |
| LFM2.5-1.2B | 6/7, 10/12 | [6/7, 10/12](reports/lfm2.5-1.2b.npu.server.mbuf256.md) | 29.1 → 29.6 | 1264 → 1277 | ✅ same |
| LFM2-8B-A1B | 6/7, 10/12 | [6/7, 10/12](reports/lfm2-8b-a1b.npu.server.mbuf256.md) | 23.5 → 23.9 | 511 → 512 | ✅ same |
| Qwen3.5-4B | 7/7, 11/12, 3/4 | [7/7, 11/12, 3/4](reports/qwen3.5-4b.npu.server.mbuf256.md) | 8.6 → 8.1 | 151 → 151 | ✅ same, 11.0 s/image (3.9 before) |
| Qwen3-VL-4B | 7/7, 11/12, 0/4 | [7/7, 11/12, **3/4**](reports/qwen3-vl-4b.npu.server.mbuf256.md) | 12.6 → 12.3 | 386 → 386 | 🟢 vision works on the first run, 7.9 s/image |
| Ministral 3 8B | 7/7, 11/12, 0/4 | [❌ froze](reports/ministral-3-8b.npu.server.mbuf256.md) | 6.8 → 7.0 | — | 🔴 froze mid-generation |
| Qwen3-VL-8B | 7/7, 11/12, 0/4 | ❌ froze, no result row ([transcript](results/performance/transcripts/qwen3-vl-8b.npu.server.mbuf256.transcript.jsonl)) | 7.6 → 7.9 | — | 🔴 froze mid-generation |

Findings:

- **No speed cost.** Generation and prefill stayed within ±3% for every model that finished, and scores were identical.
- **Qwen3-VL-4B vision now works without the workaround.** Its default-settings run scored 0/4 on images, and
  3/4 needed a separate fix run. With MBUF 256 it scored 3/4 on the first run, at 7.9 s per image.
- **MBUF does not stop the 8B models freezing during generation.** Ministral 3 8B and Qwen3-VL-8B both loaded,
  then stopped mid-answer during the repeated speed-test generations, at a steady 7.0 and 7.9 t/s. Neither log has an error
  or assert, the kernel log has no fault, and 5.7 GB of NPU memory stayed pinned, so the process was stuck inside
  an NPU call. Both needed a sysrq reset. MBUF 256 fixes load failures, not this freeze.
- The smaller (1–4B and A1B) models passed every run in this batch without a freeze.

![Soak timeline](docs/figures/soak.svg)

*Figure 5. Soak timeline by request number (the board has no real-time clock, so wall time jumps at reboots).*

**12-hour soak** ([`bench/stability/`](bench/stability/), [raw log](results/stability/soak.jsonl)). Qwen3-4B on the NPU with
MBUF 256 answered requests nonstop from 21:45 to 09:43 (2026-11-10/11). It rotated five prompts (384-token cap,
temperature 0.7), with a tool call every 7th request. A request stuck for 5 minutes triggered a sysrq reset, and the
run resumed after boot.

Table 7. Soak results.

| Metric | Result |
|---|---|
| Requests completed | 1766, none failed |
| Freezes | **2** (after 2 h 7 min, then 8 min after that reset); none in the remaining 9 h 42 min |
| Freeze rate | 2 in 12 h, both mid-generation, both recovered by sysrq within about 30 s |
| Generation, answers over 200 tokens | 11.1 t/s average (10.1–12.7), no downward trend |
| Tool calls | 252/252 |
| Temperature (max sensor) | 36–40 °C, no throttling |
| Pinned NPU memory | 3475 MB on every request across all three boots, no leak |
| Latency | 22 s average, 112 s worst (384-token answers) |

So a 4B model with MBUF 256 does not degrade over time, but it is not freeze-free: the NPU froze twice in 12 hours,
close together, and then ran clean for almost 10 hours. Unattended use needs the freeze detection and reset loop.

**Soak variants** (2026-11-11/12, [raw logs](results/stability/)). Three 4-hour runs of the same Qwen3-4B NPU soak with
MBUF 256, each changing one thing, to find what affects the freeze. Same prompts and freeze rule as above.

Table 8. Soak variants, 4 hours each.

| Variant | Requests | Freezes while serving | Gen t/s (avg, range) | Tools | Max °C | Pinned MB |
|---|---|---|---|---|---|---|
| `-np 1` (one server slot instead of the default 4) | 599 | **0** | 11.2 (10.6–12.6) | 85/85 | 41 | 3474 |
| `GGML_HEXAGON_POWER_MODE=balanced` | 217 | 1, after 1 h 27 min | 11.2 (10.3–12.6) | 31/31 | 40 | 3474 |
| Newer build `d5bbcd1` | 588 | 1, after 57 min | 11.3 (10.7–12.3) | 84/84 | 41 | 3664 |

- `-np 1` is the only configuration so far with a clean 4 hours. One run is not proof, and Qwen2.5-Coder-3B froze
  repeatedly with `-np 1` in the coding test (§4.12), so the slot count is not the whole story.
- Neither the power mode nor the newer llama.cpp build stopped the freeze.
- The `balanced` freeze was not caught: the soak's 5-minute limit was a socket read timeout, and the stuck
  request kept the socket open, so the board sat idle for about 15 hours until it was reset by hand. Its log has no
  wedge row for that reason. The soak now uses a wall-clock watchdog per request, which caught the `d5bbcd1` freeze
  after 5 minutes. During that freeze the server logged
  `dspqueue_cpu.c:1864::error: 0xc: wait_signal_locked(...DSPQUEUE_SIGNAL_RESP_PACKET...)` once per second.
- The `-np 1` log has one wedge row at load: Genie still held NPU memory from the prompt-size probe, so the first
  load failed and the script rebooted. That is not a freeze during serving.

**12-hour soaks of the other recommended paths** ([raw logs](results/stability/)). Same prompts, tool calls and
freeze rule as Table 7, 12 hours each on VENI: LFM2-8B-A1B on the CPU (2026-11-12/13, the "safe 24/7" pick),
then Genie's Qwen3-4B and Gemma 4 E4B through App Lab (2026-11-30 to 12-01).

Table 8b. 12-hour soaks, one per engine.

| Run | Requests | Failed | Freezes | Gen t/s (avg, range) | Tools | Max °C | Pinned MB | Latency avg / worst |
|---|---|---|---|---|---|---|---|---|
| Qwen3-4B-2507, llama.cpp NPU (Table 7) | 1766 | 0 | 2 | 11.1 (10.1–12.7) | 252/252 | 36–40 | 3475 | 22 / 112 s |
| LFM2-8B-A1B, llama.cpp CPU | 3528 | 0 | **0** | 24.0 (13.6–24.5) | 504/504 | 36–42 | 0 | 10 / 29 s |
| Qwen3-4B-2507, Genie | 2155 | 0 | **0** | 16.7 (15.4–17.4) | 307/307 | 35–45 | 4939 | 18 / 141 s |
| Gemma 4 E4B, App Lab | 1565 | 0 | **0** | 9.6 (9.3–10.0) | 223/223 | 35–41 | 3351 | 26 / 60 s |
| Qwen4-35B-A3B, llama.cpp CPU ¹ | 645 | 0 | **0** | 4.6 (2.9–5.3) | 25/92 | 35–47 | 0 | 65 / 146 s |
| Qwen3.5-9B, llama.cpp CPU | 705 | 0 | **0** | 4.6 (1.9–4.7) | 100/100 | 36–49 | 0 | 59 / 147 s |
| Qwen3.5-4B, llama.cpp CPU ² | 1159 | 0 | **0** | 7.9 (1.2–8.2) | 165/165 | 41–55 | 4604 | 35 / 278 s |
| Gemma 4 26B-A4B (Q2_K), llama.cpp CPU | 933 | 0 | **0** | 6.3 (4.5–7.2) | 133/133 | 35–40 | 0 | 44 / 95 s |
| Gemma 4 E4B (QAT Q4_0), llama.cpp CPU | 1094 | 0 | **0** | 6.9 (4.0–7.6) | 156/156 | 42–46 | 0 | 37 / 78 s |
| Gemma 4 12B (QAT Q4_0), llama.cpp CPU | 451 | 0 | **0** | 3.1 (2.3–3.4) | 64/64 | 43–46 | 1 | 94 / 135 s |
| Qwen3.5-9B, llama.cpp NPU, kernel 1096 ³ | 1293 | 0 | **0** | 8.2 (8.0–8.4) | 184/184 | 38–41 | 5908 | 31 / 48 s |
| Qwen3.5-4B, llama.cpp NPU, kernel 1096 ³ | 2119 | 0 | **0** | 14.2 (13.8–14.7) | 302/302 | 37–41 | 3591 | 18 / 28 s |
| Qwen3-4B-2507, llama.cpp NPU, kernel 1096 ³ | 796 ⁴ | 0 | **0** | 15.5 (14.9–16.4) | 113/113 | 36–42 | 3566 | 16 / 26 s |
| Qwen3.5-9B, llama.cpp NPU, kernel 1096, `7635c1f` ⁵ | 1285 | 0 | **0** | 8.1 (7.1–8.3) | 183/183 | 38–44 | 5908 | 32 / 55 s |
| Qwen3-4B-2507, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off ⁶ | 2421 | 0 | **0** | 15.7 (15.1–16.3) | 345/345 | 38–44 | 3566 | 16 / 26 s |
| Qwen3.5-4B, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off ⁶ | 2084 | 0 | **0** | 14.3 (13.9–14.7) | 297/297 | 43–52 | 3591 | 19 / 29 s |
| Qwen3.5-9B, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off ⁶ | 1298 | 0 | **0** | 8.4 (8.2–8.6) | 185/185 | 38–46 | 5908 | 31 / 48 s |
| Qwen2.5-Coder-7B, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off ⁷ | 1434 | 0 | **0** | 9.8 (9.6–10.0) | 0/204 | 40–48 | 5120 | 28 / 42 s |
| Ministral 3 8B, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off ⁸ | 1145 | 0 | **0** | 8.0 (7.9–8.2) | 163/163 | 41–54 | 5869 | 35 / 76 s |
| Qwen3-30B-A3B-2507 (Q2_K), llama.cpp CPU ⁹ | 1089 | 0 | **0** | 7.2 (5.8–8.4) | 155/155 | 36–48 | 0 | 37 / 68 s |
| Qwen3-4B-2507, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off, 24 h ¹⁰ | 4805 | 0 | **0** | 15.6 (15.1–16.2) | 686/686 | 36–48 | 3566 | 16 / 26 s |
| Marlin-4B, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off ¹¹ | 2176 | 0 | **0** | 14.2 (13.8–14.8) | 310/310 | 42–47 | 3603 | 18 / 29 s |
| Marlin-9B, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off ¹¹ | 1314 | 0 | **0** | 8.4 (8.2–8.6) | 187/187 | 38–43 | 5854 | 31 / 48 s |
| Qwen3-4B-2507, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off, `--cache-ram 0` ¹² | 2250 | 0 | **0** | 15.1 (14.5–15.8) | 321/321 | 37–42 | 3566 | 17 / 27 s |
| LFM2.5-1.2B, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off ¹³ | 5559 | 0 | **0** | 39.2 (37.8–41.9) | 794/794 | 39–45 | 1173 | 6 / 10 s |
| gpt-oss-20b (MXFP4), llama.cpp CPU ¹⁴ | 975 | 0 | **0** | 7.2 (5.8–8.1) | 139/139 | 36–40 | 0 | 42 / 68 s |
| Qwen3.5-9B, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off, `--cache-ram 0` ¹⁵ | 1168 | 0 | **0** | 8.0 (7.9–8.2) | 166/166 | 39–44 | 5908 | 35 / 50 s |
| Qwen3.5-4B, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off, `--cache-ram 0`, 24 h ¹⁵ | 3977 | 0 | **0** | 14.4 (13.9–14.9) | 568/568 | 38–42 | 3591 | 20 / 29 s |
| Qwen3-4B-2507, llama.cpp NPU, kernel 1096, `7635c1f`, HMX off, `--cache-ram 0`, 24 h ¹⁵ | 4631 | 0 | **0** | 15.6 (15.2–16.3) | 661/661 | 39–48 | 3566 | 17 / 26 s |
| Qwen3-4B-2507, llama.cpp NPU, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2`, `--cache-ram 0` ¹⁶ | 2430 | 0 | **0** | 15.5 (15.0–16.4) | 347/347 | 37–42 | 3566 | 16 / 26 s |
| Qwen2.5-Coder-3B, llama.cpp NPU, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2`, `--cache-ram 0` ¹⁶ | 3585 | 0 | **0** | 19.9 (19.2–20.8) | 0/512 | 31–42 | 2554 | 10 / 20 s |
| Qwen3.5-9B, llama.cpp NPU, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2`, `--cache-ram 0` ¹⁶ | 1290 | 0 | **0** | 8.3 (8.1–8.5) | 184/184 | 39–44 | 5908 | 31 / 48 s |

- **None of the three froze** and none slowed down: the average of the last 100 long answers is within about 1% of
  the first 100 in every run, and pinned NPU memory stayed flat (no leak).
- Genie's and App Lab's worst latencies are the first request after start (118 s and 21 s before the first token
  while the runtime warms up); after that Genie answers its first token in a median 0.13 s and App Lab in 0.42 s.
- LFM2-8B-A1B's single 13.6 t/s answer is one outlier in 3528; it averaged 24.0 t/s from start to end.
- One 12-hour run per engine is not proof of stability. Still, Genie and App Lab's own llama.cpp runner both went
  through the same load on the NPU without a freeze, where our llama.cpp NPU build froze twice in Table 7.
- ¹ Qwen4-35B-A3B (2026-12-10) ran with its 21.8 GB n-gram table on NFS from the NAS (§4.2). No freeze, but it
  called the tool in only 25 of 92 tool requests, against 7/7 in the server test. The misses are spread over the
  whole 12 h, so it is not degrading: those requests got 100-190 tokens of text instead of a call. The soak uses
  temperature 0.7 and streaming; the server test does neither, which is the likely difference.
- ² Qwen3.5-4B ran on VICI next to 4.6 GB of NPU buffers left pinned by an earlier killed NPU run, which only a
  reboot frees (§5). It ran on the CPU only and the pinned amount didn't change. Both Qwen3.5 soaks (2026-12-17)
  went straight on from their coding runs without a reboot.
- The three Gemma 4 soaks on the CPU (26B-A4B and E4B 2026-12-24/25 on VIDI and VICI, 12B 12-26 on VICI) also went straight on from their coding runs, with
  no freeze, no failed request and every tool call made. E4B on the CPU averages 6.9 t/s against 9.6 for the same
  model on the NPU through App Lab. The dense 12B is the slowest at 3.1 t/s, so it got through only 451 requests.
- ³ Rerun on VIDI (2026-12-25) with kernel `6.8.0-1096-qcom` (#102, built 2026-12-10, with its own DTB) and
  llama.cpp `6db905f`, which includes the Hexagon dspqueue retry fix `f76d439`. The same model and settings on 1089 with
  build `b12244` wedged 26 times in 645 requests (12-15, §6). Two things changed at once, so the run does not say
  which one fixed the wedges. The pinned 5908 MB is the loaded model, not a leak: it stayed flat for 12 hours.
  Qwen3.5-4B (12-26) and Qwen3-4B-2507 (12-26) followed on the same board and setup, each after a `systemctl
  reboot`: no wedge either, and pinned memory flat for the whole run. Qwen3-4B-2507 is the run that froze twice
  on 1089 (first row); on 1096 it also generates faster (15.5 against 11.1 t/s), which is the newer llama.cpp.
- ⁴ The Qwen3-4B-2507 soak on 1096 was planned at 4 hours, not 12, to leave board time for the coding reruns.
- ⁵ The same Qwen3.5-9B soak on the latest llama.cpp (`7635c1f`, HMX on, VIDI, 12-28/29), to check that the build
  with the Coder-3B HMX bug (§4.12, ¹⁶) is stable under load. Same result as on `6db905f`: no freeze, no failed
  request, every tool call made, pinned memory flat at 5908 MB. Its one slow answer (7.1 t/s) is a single outlier.
  The same soak with HMX off follows, and Qwen3-4B-2507 and Qwen3.5-4B with HMX off run beside it on VENI and VICI.
- ⁶ `GGML_HEXAGON_NHMX=0` on `7635c1f` (VENI and VICI, Qwen3.5-9B on VIDI, 12-29), 12 hours each. No freeze, no
  failed request and every tool call made; generation speed is the same as with HMX on (15.7 against 15.5 t/s for
  Qwen3-4B-2507, 14.3 against 14.2 for Qwen3.5-4B, 8.4 against 8.1 for Qwen3.5-9B), so HMX off costs nothing here. With the 4-hour run (⁴) Qwen3-4B-2507 has
  now answered 3217 soak requests on 1096 without a freeze. VICI ran about 10 °C warmer than VIDI did with the
  same model; VICI was also the warmest board in its earlier CPU soak (²).
- ⁷ Qwen2.5-Coder-7B (VICI, 12-29/30, 12 hours), the fast coding pick in §4.2. No freeze and no failed request
  in 1434 requests, on top of about 600 coding tasks on 1096 without a freeze. It made none of the 204 tool calls:
  it answers them with text, as in the suite (1/7 tools), so use it for code, not as an assistant.
- ⁸ Ministral 3 8B (VICI, 12-30, 12 hours). No freeze, no failed request and every tool call made, unlike
  Coder-7B. It is slower than Qwen3.5-9B (8.0 against 8.4 t/s) on about the same pinned memory. This run and the
  ones above it used llama-server's default 8 GB prompt cache; runs from 12-31 on use `--cache-ram 0` (§4.2).
- ⁹ Qwen3-30B-A3B-2507 (VENI, 12-30/31, 12 hours, `--cache-ram 0`), the best-answers pick in §4.2. No freeze, no
  failed request, every tool call made. 7.2 t/s under the soak's long answers against 10 t/s in the server test.
  It was VENI's first run after the freeze of 12-29 (§4.2) and ran on the CPU only.
- ¹⁰ Qwen3-4B-2507 for 24 hours (VIDI, 12-30/31), with the default 8 GB prompt cache. No freeze in 4805 requests
  and every one of 686 tool calls made. The cache filled after about 12 hours and llama-server then stayed at
  8.5-8.6 GB, with 2.4-2.6 GB of RAM left free, flat for the second 12 hours. With `--cache-ram 0` the same
  server stays at about 0.2 GB, so that is the setting to use beside the NPU's pinned memory.
- ¹¹ Marlin-4B (VICI) and Marlin-9B (VIDI), 12-31, 12 hours each, `--cache-ram 0`: SimeronAI's fine-tunes of
  Qwen3.5-4B and -9B (Tables 9 and 10). No freeze, no failed request, every tool call made, and the same speed as
  their base models (14.2 against 14.3 t/s, 8.4 against 8.4). llama-server stayed at 0.16-0.27 GB.
- ¹² The recommended assistant setup again, with the prompt cache off, on VENI (12-31, 12 hours). VENI froze on
  12-29 when Ministral 3 14B's pinned NPU memory and the default 8 GB prompt cache together ran the board out of
  RAM (§4.2). This was its first NPU run after that: no freeze, llama-server at 0.1 GB and 10.9 GB of RAM free
  for the whole run, against 8.6 GB and 2.5 GB with the default cache (¹⁰).
- ¹³ LFM2.5-1.2B (VICI, 12-31, 12 hours, `--cache-ram 0`), the lowest-latency pick in §4.2. No freeze and no
  failed request in 5559 requests, the most of any soak, at 39 t/s with 1.2 GB pinned. It made all 794 tool calls
  here; in the suite it missed one of 7.
- ¹⁴ gpt-oss-20b (VENI, 12-31/01-01, 12 hours, llama.cpp `b13683`, `--cache-ram 0`), the best-score coding pick in
  §4.2. No freeze, no failed request, every tool call made. 423 of its 975 answers have no time to first token in
  the soak log: gpt-oss streams its reasoning first, as a separate field the soak does not time. Its 12 GB model
  is mapped from disk, so the board showed only 3.2 GB of RAM available, flat for the whole run.
- ¹⁵ With the prompt cache off (01-01): Qwen3.5-9B on VENI for 12 hours, its first run on that board since the
  freeze, and Qwen3.5-4B on VIDI for 24 hours. No freeze, no failed request, every tool call made, pinned memory
  flat. Available RAM held at 8.2-8.3 GB on VENI and 10.8 GB on VIDI for the whole run.
  Qwen3-4B-2507 for 24 hours on VICI (12-31/01-01) with the cache off: same result, 11.0 GB available throughout,
  against 2.4-2.6 GB in the 24-hour run with the default cache (¹⁰), at the same speed.
- ¹⁶ HMX on with `GGML_HEXAGON_MM_FWHT=2`, the workaround for the Coder-3B HMX bug (§4.12, ¹⁸ under Table 9), on
  VIDI for 12 hours (01-01/02). No freeze, no failed request, every tool call made, pinned memory flat at 3566 MB.
  Generation speed is the same as with HMX off (15.5 against 15.6 t/s); HMX speeds up prompt processing, which the
  coding runs show and these short soak prompts barely use. Qwen2.5-Coder-3B, the model the bug hit, ran the same
  12 hours on VENI (01-01/02): no freeze, no failed request, pinned memory flat at 2554 MB. Like Coder-7B it never
  calls a tool (0/512). Qwen3.5-9B, the largest NPU model, ran 12 hours with the setting on VIDI (01-02): no
  freeze, every tool call made, pinned memory flat at 5908 MB, 8.3 t/s against 8.0 with HMX off.

### 4.12 Coding test

Two variants on the same 41 HumanEval tasks (every 4th of the 164), temperature 0, script
[`bench/coding/code_bench.py`](bench/coding/code_bench.py), [raw results](results/coding/) with every reply:

- **Hidden tests:** the model gets the signature and docstring and writes the function. HumanEval's own tests,
  which the model never sees, decide pass or fail.
- **Self-test:** the model writes the function and at least 5 asserts of its own. The asserts are run against its
  code (does it think its code works?) and against HumanEval's reference solution (are its expected values right?),
  and the code is also checked with the hidden tests.

Every llama.cpp run used `-np 1` and MBUF 256. A task that froze the board counts as a fail and was skipped after
the reset. Reply limits are 768 tokens (hidden) and 1280 (self-test); 3072 / 4096 for the thinking models, and 8192
for both variants in the "8k" runs. Each request has a watchdog (420 s, 30 to 60 min for thinking models) that
resets the board if no reply comes back.

**What this test does not show.** HumanEval tasks are short, self-contained functions with a complete spec, and the
set has been public since 2021, so most of these models have likely seen the problems or close copies in training.
Scores here rank the models against each other on this board; they are not a measure of real coding work, which
means reading existing code across files, longer context, iterating on test failures, and doing it fast enough to
be interactive. At the board's speeds (minutes per answer, much slower with thinking or long context) none of these
models is a practical day-to-day coding assistant; the best ones are usable offline for small functions, scripts
and snippets. A harder run (Aider Polyglot: 225 exercises in six languages, two attempts with test feedback) was
started for Qwen3-30B-A3B and Qwen3-4B but produced no results (below).

![Coding](docs/figures/coding.svg)

*Figure 6. Hidden-test passes vs fully correct self-written asserts, per model.*

Table 9. Coding results, 41 tasks per variant.

| Model | Engine | Hidden tests pass | Self-test: code passes hidden | Own asserts all pass on own code | Asserts all correct on reference | Confident and wrong | Avg asserts | Resets | Median s/task |
|---|---|---|---|---|---|---|---|---|---|
| gpt-oss-20b (MXFP4) | llama.cpp CPU | **39 (95%)** | 37 ¹ | 32 | 27 | 0 | 7.0 | 0 | 93 |
| Qwen3-30B-A3B-Instruct-2507 (MoE, Q2_K) | llama.cpp CPU | 37 (90%) | **39** | 28 | 25 | 1 | 6.1 | 0 ⁴ | 36 |
| Gemma 4 12B (QAT Q4_0) | llama.cpp CPU | **39 (95%)** | 38 | 7 ¹² | 7 | 0 | 1.3 | 0 | 155 |
| Muse Glimmer 30B (Q2_K) ¹⁴ | llama.cpp CPU | **39 (95%)** | **39** | 31 | 28 | 1 | 6.9 | 0 | 404 |
| Gemma 4 26B-A4B (MoE, Q2_K) | llama.cpp CPU | 38 (93%) | 38 | 9 ¹¹ | 9 | 0 | 1.7 | 0 | 91 |
| Qwen2.5-Coder-7B, kernel 1096 ¹⁵ | llama.cpp NPU | 37 (90%) | **38** | 27 | 26 | 0 | 5.7 | **0** | 26 |
| Qwen2.5-Coder-7B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | 37 (90%) | **38** | 27 | 25 | 0 | 5.7 | 0 | 32 |
| Qwen2.5-Coder-7B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁸ | llama.cpp NPU | 37 (90%) | **38** | 27 | 26 | 0 | 5.9 | 0 | 26 |
| Ministral 3 8B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁷ | llama.cpp NPU | 37 (90%) | 37 | 13 | 13 | 0 | 7.4 | 0 | 45 |
| Qwen3-4B-Thinking-2507, 8k | llama.cpp CPU | 36 (88%) | **37** | **36** | **34** | 0 | 4.4 | 0 | 1062 |
| Gemma 4 E4B | App Lab (NPU) | 36 (88%) | **37** | 27 | 24 | 0 | 6.2 | 0 ⁵ | 48 |
| Gemma 4 E4B (QAT Q4_0) | llama.cpp CPU | 36 (88%) | **38** | 27 | 25 | 0 | 6.0 | 0 | 83 |
| Ternary-Bonsai-2.5-27B (Q2_0) | llama.cpp CPU | 36 (88%) | **38** | 32 | 30 | 0 | 7.2 | 0 | 462 |
| Qwen4-35B-A3B (IQ2_S) | llama.cpp CPU | 36 (88%) | **38** | 33 | 31 | 1 | **9.3** | 0 | 114 |
| Qwen3-4B-2507 | llama.cpp NPU | 35 (85%) | 35 | 18 | 17 | 0 | 6.8 | 1 | 27 |
| Qwen3-4B-2507, kernel 1096 ¹⁵ | llama.cpp NPU | 35 (85%) | 34 | 19 | 21 | 2 | 7.4 | 0 | 20 |
| Qwen3-4B-2507, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | 35 (85%) | 35 | 21 | 21 | 0 | 7.4 | 0 | 24 |
| Marlin-9B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁷ | llama.cpp NPU | 35 (85%) | 36 | 28 | 26 | 1 | 6.5 | 0 | 27 |
| Ministral 3 14B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁷ | llama.cpp NPU | 35 (85%) | 34 | 23 | 22 | 1 | 6.7 | 0 | 68 |
| Granite 4.2 3B, 8k | llama.cpp CPU | 34 (83%) | 34 | 29 | 30 | 1 | 6.3 | 0 | 203 |
| Qwen3.5-9B (Q4_0) | llama.cpp CPU | 34 (83%) | **37** | 16 ⁹ | 15 | 0 | 4.4 | 0 | 84 |
| Qwen3.5-9B (Q4_0), kernel 1096 | llama.cpp NPU | 34 (83%) | 34 | 12 | 13 | 0 | 4.3 | 0 ¹³ | 46 |
| Qwen3.5-9B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | 34 (83%) | 36 | 12 | 12 | 0 | 4.1 | 0 | 50 |
| DeepSeek-Coder-V2-Lite (MoE) | llama.cpp CPU | 34 (83%) | 32 of 39 ² | 11 | 13 | 0 | 4.6 | 2 | 43 |
| Qwen2.5-Coder-7B | llama.cpp NPU | 34 (83%) | 32 | 22 | 21 | 0 | 5.8 | **11** | 31 |
| Granite 4.2 3B | llama.cpp CPU | 33 (80%) | 29 | 26 | 27 | 1 | 5.5 | 0 | 203 |
| FrogNano-4B, kernel 1096 ¹⁵ | llama.cpp NPU | 34 (83%) | 33 | 25 | 24 | 2 | 6.1 | 0 | 26 |
| FrogNano-4B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | 34 (83%) | 34 | 31 | 28 | 3 | 5.9 | 0 | 29 |
| FrogNano-4B | llama.cpp NPU | 33 (80%) | 33 | 27 | 25 | 3 | 6.0 | 0 | 36 |
| Qwen3-4B-2507 | Genie | 33 (80%) | 31 | 21 | 18 | 1 | 5.9 | 0 | 18 |
| Qwen3.5-4B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | 35 (85%) | 32 | 28 | 24 | 2 | 5.4 | 0 | 29 |
| Qwen3.5-4B (Q4_0), kernel 1096 | llama.cpp NPU | 33 (80%) | 31 | 27 | 24 | 2 | 5.7 | 0 ¹³ | 26 |
| Qwen3.5-4B (Q4_0) | llama.cpp CPU | 32 (78%) | 32 | 27 | 24 | 2 | 5.2 | 0 | 52 |
| Qwen2.5-Coder-3B | llama.cpp CPU | 34 (83%) | 33 | 17 | 16 | 0 | 6.2 | 0 | 30 |
| Marlin-4B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁷ | llama.cpp NPU | 32 (78%) | 30 | 15 | 17 | 1 | 5.5 | 0 | 17 |
| Ministral 3 3B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁷ | llama.cpp NPU | 31 (76%) | 33 | 16 | 15 | 1 | 7.6 | 0 | 22 |
| Qwen2.5-Coder-3B | llama.cpp NPU | 30 (73%) | 33 | 15 | 13 | 0 | 6.6 | **10** | 18 |
| Qwen2.5-Coder-3B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | 34 (83%) | 36 | 15 | 14 | 0 | 6.5 | 0 | 17 |
| Qwen2.5-Coder-3B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁸ | llama.cpp NPU | 34 (83%) | 35 | 15 | 14 | 0 | 5.6 | 0 | 12 |
| Qwen2.5-Coder-3B, kernel 1096, `b12244` ¹⁶ | llama.cpp NPU | 30 (73%) | 30 | 16 | 13 | 0 | 5.8 | **10** | 22 |
| Qwen2.5-Coder-3B, kernel 1096 ¹⁵ | llama.cpp NPU | 0 (0%) ¹⁶ | 3 | 1 | 0 | 1 | 0.1 | 0 | 18 |
| LFM2-8B-A1B (MoE) | llama.cpp CPU | 29 (71%) | 31 | 17 | 15 | 1 | 4.7 | 0 | 13 |
| LFM2.5-1.2B, kernel 1096 ¹⁵ | llama.cpp NPU | 18 (44%) | 21 | 11 | 14 | 1 | 5.0 | 0 | 7 |
| LFM2.5-1.2B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | 16 (39%) | 20 | 10 | 15 | 1 | 4.7 | 0 | 8 |
| LFM2.5-1.2B | llama.cpp NPU | 17 (41%) | 19 | 10 | 15 | 0 | 5.4 | 0 | 11 |
| Qwen3-4B-Thinking-2507 | llama.cpp CPU | 15 (37%) | 15 | 13 | 12 | 0 | 1.6 | 7 ³ | 586 |

"Confident and wrong" = its own asserts all pass but the hidden tests fail. Median time per task covers both
variants. Resets on the NPU are driver freezes; on the CPU they are the watchdog firing on a reply that took too
long, not freezes. ¹ The last 2 self-test tasks (HumanEval/156 and /160) ran on 2026-12-07, three weeks after the rest: the phase hit its time limit after the board froze on 11-16 (§5), and the first rerun was OOM-killed loading with `--load-mode mmap+mlock` ([board notes](docs/board-notes.md)). The 12-07 run used plain mmap; both passed the hidden tests, and /160's own asserts were wrong. ² Two self-test tasks hit the 420 s watchdog, after the model's speed
had dropped to about 1 t/s (explained under Table 10). ³ Early runs with a 15 min watchdog; the replies were
just slow. ⁴ Killed once for running over the 13 GB memory cap (llama.cpp's prompt RAM cache, now off); not
a freeze. ⁵ Its first attempts on Nov 15 failed to load (App Lab misconfiguration, below); the run on
Nov 17 had no resets.
⁹ In 14 of its 41 self-test replies Qwen3.5-9B wrapped its asserts in a `def test_...()` function instead of
writing them at the top level as asked, so they never ran and count as no tests; 5 more hit the reply limit.
¹¹ Gemma 4 26B-A4B did the same in 31 of its 41 self-test replies: asserts inside `def test_...()`, called only
under `if __name__ == "__main__":`, so the harness saw no tests. Its code was right (38 of 41 pass the hidden tests).
¹² Gemma 4 12B wrapped its asserts in `def test_...()` in 34 of 41 self-test replies, like the 26B, so its own-test
columns are low for the same reason.
¹³ NPU reruns on kernel `6.8.0-1096-qcom` with llama.cpp `6db905f` (VIDI, 12-26), with a `systemctl reboot` after
each run. No wedges and no resets. On 1089 these two models were not run on the NPU for coding. Qwen3.5-9B wrapped
its asserts in `def test_...()` in 17 of 41 self-test replies, as it did on the CPU (⁹).
¹⁴ Muse Glimmer 30B is a dense 30B reasoning model (52 layers, 11 GB in Q2_K), run on VENI 12-24 with
`--reasoning-budget 0`. It generates about 1 t/s on the CPU, so the 82 tasks took 10.5 hours.
¹⁵ Reruns of five earlier NPU models on kernel `6.8.0-1096-qcom` with llama.cpp `6db905f` (VIDI, 12-27/28), with a
`systemctl reboot` after each run, all of which came back on their own. No wedges and no resets in 410 tasks. The
kernel 1089 rows above them used llama.cpp `b12244` or older.
¹⁷ Kernel 1096, `7635c1f`, HMX off, 12-29/30, no wedges and no resets in 410 tasks. Marlin-4B and -9B are SimeronAI's
fine-tunes of Qwen3.5-4B and -9B, converted to Q4_0 here (their tokenizer config needs Qwen3.5's to convert). Against
their base models in the same setup, Marlin-4B scores 32 against 35, and Marlin-9B 35 against 34 at about half the
time per task (27 s against 50 s). Ministral 3 Instruct 2512 is from unsloth's Q4_0 files. Ministral 3 8B ties
Qwen2.5-Coder-7B in Python, but most of the asserts it writes are wrong: they fail on the reference solution too.
Ministral 3 14B (7.8 GB, 8.8 GB pinned on the NPU) is the largest model run on the NPU here and too large for the
board: in its Go/Rust/TypeScript half it ran out of memory once and then froze VENI until a power cycle (§4.2).
¹⁶ Not a model result: llama.cpp `6db905f` computes Qwen2.5-Coder-3B (Q4_0) wrongly on the NPU. Most replies
ignore the prompt ("**Created Question**: ...") or rename the function. On the same build and model file the CPU
answers correctly and identically twice at temperature 0; the NPU gave two different wrong answers to the same
prompt (VIDI, 12-28). The older build `b12244` on the same kernel, board and model file answers correctly and
identically on the NPU, so this is a llama.cpp regression between the two builds, not a kernel problem. The other
models on `6db905f` are not affected. The full Coder-3B rerun with `b12244` on kernel 1096 (VIDI, 12-28) scores
30 of 41 again, but wedges the NPU 10 times in 82 tasks, the same as on 1089. Each wedge ended in a `systemctl
reboot` and the board came back on its own every time. So the wedges come from the older llama.cpp, which `6db905f`
fixes, and 1096's part is that recovery now works; for this model neither build is usable on the NPU. The bug is
still in the latest llama.cpp (`7635c1f`, 12-28) and goes away with `GGML_HEXAGON_NHMX=0`, so it is in the HMX matrix
path. Reported as [ggml-org/llama.cpp#36109](https://github.com/ggml-org/llama.cpp/issues/36109); a bisect on VIDI
puts the first bad commit at `e0f884d40` ("ggml-hexagon 2.0", int-hmx), its parent `f8b7ed525` being correct.
With HMX off on `7635c1f` (12-28) the model passes 34 of 41, its best score in this table, with no wedge in 82 tasks
and a median of 17 s per task, faster than the `b12244` run with HMX. Until the bug is fixed, `GGML_HEXAGON_MM_FWHT=2`
(¹⁸) is the setting to use; `GGML_HEXAGON_NHMX=0` also works but is slower.
Qwen2.5-Coder-7B on `7635c1f` with HMX on (12-28) gives exactly the same result as on `6db905f` (37 of 41, no wedge),
so the HMX bug does not touch every model.
¹⁸ HMX on with `GGML_HEXAGON_MM_FWHT=2` (VENI, 01-01). In #36109 another user traced the bug to W8A8 activation
quantization: with the default `GGML_HEXAGON_MM_FWHT=1`, Q4_0 matmuls skip the block-32 FWHT rotation, and an outlier
channel in `blk.1.ffn_norm.weight` then loses too much precision. Forcing the rotation on fixes the replies here: 34 of
41, the same as HMX off and the CPU, no wedge in 82 tasks, and a median of 12 s per task against 17 s with HMX off.
So with this setting the model keeps HMX's speed without the wrong output.
Qwen2.5-Coder-7B, which HMX never broke, gives the same score with the setting (37 of 41, VENI, 01-01) at 26 s per
task, against 25 s with HMX on and the default and 32 s with HMX off, so forcing the rotation costs next to nothing.
Turning HMX off costs little: Qwen3.5-9B on `7635c1f` with `GGML_HEXAGON_NHMX=0` (12-28) scores the same 34 of 41
with no wedge, at a median 50 s per task against 46 s with HMX on `6db905f`. The same holds for the 4B models
(12-28): Qwen3-4B-2507 scores 35 of 41 as before (median 24 s against 20 s) and Qwen3.5-4B 35 of 41 against 33
(29 s against 26 s), neither with a wedge. Qwen2.5-Coder-7B scores 37 of 41 with HMX off too (32 s against
26 s) and FrogNano-4B 34 of 41 (29 s against 26 s), again without a wedge. LFM2.5-1.2B drops from 18 to 16 of 41,
within the spread of a model this small (17 on 1089), at 8 s against 7 s.

HMX on with `GGML_HEXAGON_MM_FWHT=2` against HMX off, the other NPU models (kernel 1096, `7635c1f`, VICI, 01-01/02;
HMX off rows from 12-28/30). Hidden-test passes of 41 and median time per task. No wedge in any of the 738 tasks.

| Model | HMX off | HMX on, FWHT=2 | s/task off | s/task on |
|---|---|---|---|---|
| Qwen3-4B-2507 | 35 | 35 | 24 | 19 |
| Qwen3.5-4B | 35 | 36 | 29 | 24 |
| Qwen3.5-9B | 34 | 35 | 50 | 40 |
| FrogNano-4B | 34 | 35 | 29 | 24 |
| LFM2.5-1.2B | 16 | 17 | 8 | 7 |
| Ministral 3 3B | 31 | 29 | 22 | 17 |
| Ministral 3 8B | 37 | 36 | 45 | 34 |
| Marlin-4B | 32 | 31 | 17 | 11 |
| Marlin-9B | 35 | 35 | 27 | 17 |
| Qwen2.5-Coder-3B | 34 | 34 | 17 | 12 |
| Qwen2.5-Coder-7B | 37 | 37 | 32 | 26 |

Scores move by at most two tasks either way, within the run-to-run noise of a 41-task test, and every model is faster,
by 12 to 37%. So with `GGML_HEXAGON_MM_FWHT=2` HMX is worth turning back on for every model tested here.

- **gpt-oss-20b is the best coder on the board**, 39 of 41, on the CPU at about 8.5 t/s. It is a 21B MoE with
  3.6B active parameters, so it is fast for its size, but its 12 GB of weights leave little of the 15 GB RAM.
  It froze the board once by running it out of memory (§5). Locking the weights in RAM (`mmap+mlock`) did not
  work either: the locked 11.8 GB plus about 3 GB of repacked CPU weights ran the board out of memory at load,
  four times (once on 12-01, three times on 12-03). Its Python and Go/Rust/TypeScript rows were both produced
  with plain mmap (the Go/Rust/TypeScript run with the prompt RAM cache off as well), so they are comparable.
- **Muse Glimmer 30B also reaches 39 of 41 in Python**, and 39 in the self-test variant (only Qwen3-30B-A3B
  matches that), but at about 1 t/s it needs a median 404 s per task, four times gpt-oss-20b. In Go, Rust and TypeScript it
  lands at 79% in each: level with Gemma 4 12B in Rust, behind it and gpt-oss-20b in Go and TypeScript.
- **Gemma 4 12B ties gpt-oss-20b at 39 of 41 in Python** and is the best of all models in TypeScript (35 of 39),
  with 32 of 38 in Go and 31 of 39 in Rust. It is a dense 12B (Google's QAT Q4_0, 7 GB), so it is slow: 3.1 t/s
  and a median 2.6 min a task in Python, 2-4 min in the other three. All four languages and its 12 h soak ran on
  VICI (12-25/26) with no resets, no freezes and every tool call made.
- **Gemma 4 26B-A4B is next, 38 of 41 in Python**, at Q2_K (11 GB) on the CPU in about 1.5 min a task, and the
  best of all models in Rust (33 of 39), and 34 of 39 in TypeScript (tied with Qwen3-30B-A3B, behind Gemma 4 12B). All four languages ran in about 12 hours on VIDI with no resets.
  Gemma 4 E4B on the CPU (Google's QAT Q4_0 file) matches the same model on the NPU through App Lab in Python (36
  of 41) and within a task or two in Go and Rust, at about 60% of its speed (83 s against 48 s a task).
- **Qwen3-30B-A3B is the fast big model**: 37 of 41 in a median 36 s per task, 2.5 times faster than gpt-oss
  because only 3B of its 30B parameters are active per token. Its code passed the hidden tests on 39 of the
  self-test tasks, the best of any model, but it needs the 2-bit Q2_K quant to fit (10.4 GB).
- **Thinking models need room to think.** Qwen3-4B-Thinking with the normal limits passed only 15: 49 of its 82
  replies ran out of tokens before writing any code. With 8192 tokens it passes 36, writes the best tests of any
  model (34 fully correct sets of asserts) and is never confident and wrong, but it takes 18 min per task.
  Granite 4.2 3B gains less (33 to 34).
- **Coding-specific models don't win.** Qwen2.5-Coder-7B and DeepSeek-Coder-V2-Lite both reach 34, behind the
  general gpt-oss-20b and level with Granite 3B. Qwen2.5-Coder-7B froze the NPU 11 times, like its 3B sibling.
- **Ternary-Bonsai-2.5-27B is accurate and far too slow.** On the CPU (VIDI, 12-06/07) it scores 36 of 41, level
  with Gemma 4 E4B and Thinking 8k. Its self-test code passed the hidden tests 38 times (only Qwen3-30B did better),
  it writes the most asserts (7.2 per task), 30 fully correct sets, and it is never confident and wrong. But this
  llama.cpp build runs its ternary Q2_0 weights at 1.1 t/s generation and 1.3 t/s prompt reading, so a task takes a
  median 462 s (343 hidden, 693 self-test) and the 82 tasks took 12.7 hours. 6 replies hit the reply limit. No
  resets, no freezes.
  In Go, Rust and TypeScript (VENI, 12-15 to 12-17) it reaches 66-82%, close to Qwen4-35B-A3B, at 6-16 min a task.
- **Qwen3.5-9B and 4B on the CPU** (12-16/17, after NPU work stopped) score 34 and 32 of 41 in Python and 71-77% /
  64-74% in the other languages. Neither beats Qwen3-30B-A3B (90%, 36 s a task), which is also faster than the 9B
  (84 s). The 4B ties FrogNano-4B on the NPU in Python, at about half its speed. No resets in either.
- **Every model writes code better than it writes tests.** Even Qwen3-4B, whose code passed 35 of 41, wrote a
  fully correct set of asserts for only 17: it gets expected values wrong when it has to work them out by hand.
  Some replies argue with themselves inside the test block ("wait, need to recheck") and break the syntax.
- **Own tests are a weak signal, but rarely a false one.** "Confident and wrong" happened at most 3 times per
  model (FrogNano-4B): when a model's own tests pass, its code is almost always right. When they fail, the test
  is as likely to be wrong as the code.
- **Gemma 4 E4B through App Lab is the best NPU coder**: 36 of 41, ahead of Qwen3-4B-2507 on llama.cpp (35), in a
  median 48 s per task, with no resets and never confident and wrong. 3 of its 5 misses ran into the 768-token
  reply limit mid-function. It failed to load from Nov 15 on (`rpcmem_alloc failed`) until a second model was
  moved out of App Lab's models folder: the runner sizes its NPU sessions for every installed model, and Gemma
  doesn't fit when sized for Qwen3-4B (details in [board notes](docs/board-notes.md)).
- The first grading pass missed asserts that models put in the same code block as the function; the results
  were regraded from the stored replies with the fixed grader (`code_bench.py --regrade`).

**Go, Rust and TypeScript.** The same tasks in MultiPL-E's translations (38 in Go, 39 in Rust and TypeScript,
where MultiPL-E has them), graded off the board by [`grade_multi.py`](bench/coding/grade_multi.py): every program
is compiled and run in a throwaway container with no network. Go goes through `goimports` first; Rust and
TypeScript are compiled as written. MultiPL-E has no reference solutions, so there is no "asserts correct" column.
Reply limits are 1024 (hidden) and 1536 tokens (self-test), 3072 / 4096 for gpt-oss and 8192 for the "8k" and
"12k" runs.

Table 10. Go, Rust and TypeScript results.

| Model | Engine | Language | Hidden tests pass | Self-test: code passes hidden | Own test program passes | Compiles (hidden) | Confident and wrong | No code in reply | Median s/task |
|---|---|---|---|---|---|---|---|---|---|
| gpt-oss-20b (MXFP4) | llama.cpp CPU | Python (Table 9) | 39 of 41 (95%) | 37 | 32 | | 0 | | 93 |
| gpt-oss-20b (MXFP4) | llama.cpp CPU | TypeScript | 33 of 39 (85%) | 36 | 16 | 35 | 0 | 5 | 106 |
| gpt-oss-20b (MXFP4) | llama.cpp CPU | Go | 33 of 38 (87%) | 33 | 30 | 35 | 0 | 7 | 146 |
| gpt-oss-20b (MXFP4) | llama.cpp CPU | Rust | 32 of 39 (82%) | 31 | 32 | 34 | 1 | 9 | 142 |
| Gemma 4 12B (QAT Q4_0) | llama.cpp CPU | Python (Table 9) | 39 of 41 (95%) | 38 | 7 | | 0 | | 155 |
| Gemma 4 12B (QAT Q4_0) | llama.cpp CPU | TypeScript | 35 of 39 (90%) | 32 | 26 | 38 | 1 | 1 | 118 |
| Gemma 4 12B (QAT Q4_0) | llama.cpp CPU | Go | 32 of 38 (84%) | 33 | 18 | 35 | 2 | 3 | 232 |
| Gemma 4 12B (QAT Q4_0) | llama.cpp CPU | Rust | 31 of 39 (79%) | 32 | 28 | 36 | 1 | 1 | 148 |
| Muse Glimmer 30B (Q2_K) | llama.cpp CPU | Python (Table 9) | 39 of 41 (95%) | 39 | 31 | | 1 | | 404 |
| Muse Glimmer 30B (Q2_K) | llama.cpp CPU | TypeScript | 31 of 39 (79%) | 27 | 24 | 38 | 3 | 7 | 341 |
| Muse Glimmer 30B (Q2_K) | llama.cpp CPU | Go ¹⁴ | 30 of 38 (79%) | 34 | 20 | 36 | 1 | 2 | 725 |
| Muse Glimmer 30B (Q2_K) | llama.cpp CPU | Rust | 31 of 39 (79%) | 31 | 27 | 37 | 3 | 0 | 365 |
| Gemma 4 26B-A4B (MoE, Q2_K) | llama.cpp CPU | Python (Table 9) | 38 of 41 (93%) | 38 | 9 | | 0 | | 91 |
| Gemma 4 26B-A4B (MoE, Q2_K) | llama.cpp CPU | TypeScript | 34 of 39 (87%) | 34 | 28 | 38 | 1 | 3 | 75 |
| Gemma 4 26B-A4B (MoE, Q2_K) | llama.cpp CPU | Go | 31 of 38 (82%) | 31 | 14 | 34 | 2 | 3 | 155 |
| Gemma 4 26B-A4B (MoE, Q2_K) | llama.cpp CPU | Rust | 33 of 39 (85%) | 34 | 32 | 36 | 1 | 3 | 117 |
| Gemma 4 E4B | App Lab (NPU) | Python (Table 9) | 36 of 41 (88%) | 37 | 27 | | 0 | | 48 |
| Gemma 4 E4B | App Lab (NPU) | TypeScript | 33 of 39 (85%) | 33 | 21 | 36 | 2 | 4 | 49 |
| Gemma 4 E4B | App Lab (NPU) | Go | 29 of 38 (76%) | 26 | 15 | 34 | 2 | 3 | 70 |
| Gemma 4 E4B | App Lab (NPU) | Rust | 27 of 39 (69%) | 29 | 21 | 32 | 2 | 4 | 61 |
| Gemma 4 E4B (QAT Q4_0) | llama.cpp CPU | Python (Table 9) | 36 of 41 (88%) | 38 | 27 | | 0 | | 83 |
| Gemma 4 E4B (QAT Q4_0) | llama.cpp CPU | TypeScript | 32 of 39 (82%) | 32 | 26 | 35 | 4 | 3 | 85 |
| Gemma 4 E4B (QAT Q4_0) | llama.cpp CPU | Go | 28 of 38 (74%) | 26 | 12 | 33 | 1 | 5 | 128 |
| Gemma 4 E4B (QAT Q4_0) | llama.cpp CPU | Rust | 28 of 39 (72%) | 26 | 21 | 32 | 2 | 7 | 111 |
| Qwen3-30B-A3B-Instruct-2507 (Q2_K) | llama.cpp CPU | Python (Table 9) | 37 of 41 (90%) | 39 | 28 | | 1 | | 36 |
| Qwen3-30B-A3B-Instruct-2507 (Q2_K) | llama.cpp CPU | TypeScript | 34 of 39 (87%) | 32 | 26 | 39 | 3 | 0 | 29 |
| Qwen3-30B-A3B-Instruct-2507 (Q2_K) | llama.cpp CPU | Go | 29 of 38 (76%) | 31 | 24 | 35 | 2 | 0 | 70 |
| Qwen3-30B-A3B-Instruct-2507 (Q2_K) | llama.cpp CPU | Rust | 29 of 39 (74%) | 30 | 24 | 35 | 2 | 0 | 36 |
| Qwen4-35B-A3B (IQ2_S) | llama.cpp CPU | Python (Table 9) | 36 of 41 (88%) | 38 | 33 | | 1 | | 114 |
| Qwen4-35B-A3B (IQ2_S) | llama.cpp CPU | TypeScript | 33 of 39 (85%) | 33 | 31 | 39 | 2 | 1 | 74 |
| Qwen4-35B-A3B (IQ2_S) | llama.cpp CPU | Go | 29 of 38 (76%) | 30 | 21 | 37 | 2 | 0 | 138 |
| Qwen4-35B-A3B (IQ2_S) | llama.cpp CPU | Rust | 28 of 39 (72%) | 32 | 21 | 37 | 2 | 0 | 93 |
| Ternary-Bonsai-2.5-27B (Q2_0) | llama.cpp CPU | Python (Table 9) | 36 of 41 (88%) | 38 | 32 | | 0 | | 462 |
| Ternary-Bonsai-2.5-27B (Q2_0) | llama.cpp CPU | TypeScript | 32 of 39 (82%) | 34 | 31 | 35 | 2 | 5 | 388 |
| Ternary-Bonsai-2.5-27B (Q2_0) | llama.cpp CPU | Go | 25 of 38 (66%) | 27 | 14 | 30 | 0 | 8 | 976 |
| Ternary-Bonsai-2.5-27B (Q2_0) | llama.cpp CPU | Rust | 29 of 39 (74%) | 30 | 26 | 31 | 1 | 5 | 402 |
| Qwen3.5-9B (Q4_0) | llama.cpp CPU | Python (Table 9) | 34 of 41 (83%) | 37 | 16 | | 0 | | 84 |
| Qwen3.5-9B (Q4_0) | llama.cpp CPU | TypeScript | 30 of 39 (77%) | 30 | 27 | 38 | 1 | 0 | 67 |
| Qwen3.5-9B (Q4_0) | llama.cpp CPU | Go | 27 of 38 (71%) | 29 | 18 | 31 | 2 | 6 | 154 |
| Qwen3.5-9B (Q4_0) | llama.cpp CPU | Rust | 29 of 39 (74%) | 28 | 23 | 34 | 1 | 6 | 111 |
| Qwen3.5-9B (Q4_0), kernel 1096 ¹³ | llama.cpp NPU | Python (Table 9) | 34 of 41 (83%) | 34 | 12 | | 0 | | 46 |
| Qwen3.5-9B (Q4_0), kernel 1096 ¹³ | llama.cpp NPU | TypeScript | 30 of 39 (77%) | 30 | 27 | 39 | 1 | 1 | 30 |
| Qwen3.5-9B (Q4_0), kernel 1096 ¹³ | llama.cpp NPU | Go | 29 of 38 (76%) | 31 | 17 | 33 | 1 | 7 | 82 |
| Qwen3.5-9B (Q4_0), kernel 1096 ¹³ | llama.cpp NPU | Rust | 28 of 39 (72%) | 28 | 23 | 32 | 1 | 4 | 50 |
| Qwen3.5-9B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Python (Table 9) | 34 of 41 (83%) | 36 | 12 | | 0 | | 50 |
| Qwen3.5-9B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | TypeScript | 33 of 39 (85%) | 31 | 28 | 38 | 1 | 2 | 37 |
| Qwen3.5-9B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Go | 27 of 38 (71%) | 31 | 20 | 29 | 1 | 6 | 84 |
| Qwen3.5-9B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Rust | 27 of 39 (69%) | 28 | 19 | 33 | 1 | 2 | 59 |
| Qwen3.5-9B (Q4_0), kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | TypeScript | 32 of 39 (82%) | 29 | 30 | 38 | 4 | 2 | 30 |
| Qwen3.5-9B (Q4_0), kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Go | 26 of 38 (68%) | 30 | 17 | 30 | 1 | 6 | 81 |
| Qwen3.5-9B (Q4_0), kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Rust | 27 of 39 (69%) | 28 | 20 | 30 | 1 | 2 | 51 |
| Marlin-9B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Python (Table 9) | 35 of 41 (85%) | 36 | 28 | | 1 | | 27 |
| Marlin-9B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | TypeScript | 32 of 39 (82%) | 30 | 24 | 38 | 1 | 0 | 28 |
| Marlin-9B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Go | 28 of 38 (74%) | 22 | 8 | 36 | 2 | 3 | 60 |
| Marlin-9B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Rust | 27 of 39 (69%) | 26 | 20 | 35 | 3 | 0 | 32 |
| Qwen3.5-4B (Q4_0) | llama.cpp CPU | Python (Table 9) | 32 of 41 (78%) | 32 | 27 | | 2 | | 52 |
| Qwen3.5-4B (Q4_0) | llama.cpp CPU | TypeScript | 29 of 39 (74%) | 28 | 25 | 37 | 3 | 3 | 38 |
| Qwen3.5-4B (Q4_0) | llama.cpp CPU | Go | 26 of 38 (68%) | 21 | 0 ¹⁰ | 29 | 0 | 4 | 64 |
| Qwen3.5-4B (Q4_0) | llama.cpp CPU | Rust | 25 of 39 (64%) | 22 | 17 | 30 | 1 | 4 | 54 |
| Qwen3.5-4B (Q4_0), kernel 1096 ¹³ | llama.cpp NPU | Python (Table 9) | 33 of 41 (80%) | 31 | 27 | | 2 | | 26 |
| Qwen3.5-4B (Q4_0), kernel 1096 ¹³ | llama.cpp NPU | TypeScript | 28 of 39 (72%) | 32 | 22 | 38 | 1 | 2 | 17 |
| Qwen3.5-4B (Q4_0), kernel 1096 ¹³ | llama.cpp NPU | Go | 25 of 38 (66%) | 23 | 4 | 30 | 1 | 6 | 34 |
| Qwen3.5-4B (Q4_0), kernel 1096 ¹³ | llama.cpp NPU | Rust | 26 of 39 (67%) | 24 | 22 | 30 | 2 | 3 | 25 |
| Qwen3.5-4B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Python (Table 9) | 35 of 41 (85%) | 32 | 28 | | 2 | | 29 |
| Qwen3.5-4B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | TypeScript | 28 of 39 (72%) | 29 | 22 | 36 | 2 | 2 | 23 |
| Qwen3.5-4B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Go | 26 of 38 (68%) | 22 | 0 | 31 | 0 | 4 | 39 |
| Qwen3.5-4B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Rust | 27 of 39 (69%) | 22 | 21 | 31 | 1 | 5 | 31 |
| Qwen3.5-4B (Q4_0), kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | TypeScript | 31 of 39 (79%) | 27 | 24 | 38 | 3 | 2 | 17 |
| Qwen3.5-4B (Q4_0), kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Go | 25 of 38 (66%) | 24 | 1 | 31 | 0 | 8 | 32 |
| Qwen3.5-4B (Q4_0), kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Rust | 25 of 39 (64%) | 21 | 20 | 29 | 2 | 7 | 25 |
| Marlin-4B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Python (Table 9) | 32 of 41 (78%) | 30 | 15 | | 1 | | 17 |
| Marlin-4B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | TypeScript | 33 of 39 (85%) | 28 | 18 | 37 | 3 | 0 | 18 |
| Marlin-4B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Go | 22 of 38 (58%) | 25 | 1 | 29 | 0 | 5 | 33 |
| Marlin-4B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Rust | 22 of 39 (56%) | 20 | 14 | 34 | 1 | 2 | 18 |
| Qwen3-4B-2507 | llama.cpp NPU | Python (Table 9) | 35 of 41 (85%) | 35 | 18 | | 0 | | 27 |
| Qwen3-4B-2507 | llama.cpp NPU | TypeScript | 30 of 39 (77%) | 31 | 20 | 36 | 2 | 0 | 16 |
| Qwen3-4B-2507 | llama.cpp NPU | Go | 30 of 38 (79%) | 30 | 20 | 38 | 1 | 1 | 43 |
| Qwen3-4B-2507 | llama.cpp NPU | Rust | 27 of 39 (69%) | 27 | 10 | 34 | 1 | 0 | 32 |
| Qwen3-4B-2507, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Python (Table 9) | 35 of 41 (85%) | 35 | 21 | | 0 | | 24 |
| Qwen3-4B-2507, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | TypeScript | 30 of 39 (77%) | 33 | 20 | 37 | 0 | 0 | 18 |
| Qwen3-4B-2507, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Go | 31 of 38 (82%) | 31 | 23 | 37 | 1 | 0 | 39 |
| Qwen3-4B-2507, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Rust | 29 of 39 (74%) | 29 | 12 | 35 | 1 | 0 | 28 |
| Qwen3-4B-2507, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | TypeScript | 30 of 39 (77%) | 32 | 20 | 36 | 1 | 0 | 12 |
| Qwen3-4B-2507, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Go | 30 of 38 (79%) | 32 | 24 | 37 | 4 | 0 | 31 |
| Qwen3-4B-2507, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Rust | 27 of 39 (69%) | 26 | 15 | 33 | 2 | 0 | 24 |
| Qwen2.5-Coder-7B | llama.cpp NPU | Python (Table 9) | 34 of 41 (83%) | 32 | 22 | | 0 | | 31 |
| Qwen2.5-Coder-7B | llama.cpp NPU | TypeScript | 33 of 39 (85%) ⁶ | 30 | 22 | 37 | 1 | 0 | 18 |
| Qwen2.5-Coder-7B | llama.cpp NPU | Go | 29 of 38 (76%) ⁶ | 26 | 16 | 36 | 1 | 0 | 45 |
| Qwen2.5-Coder-7B | llama.cpp NPU | Rust | 24 of 39 (62%) ⁶ | 24 | 19 | 32 | 2 | 0 | 20 |
| Qwen2.5-Coder-7B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Python (Table 9) | 37 of 41 (90%) | 38 | 27 | | 0 | | 32 |
| Qwen2.5-Coder-7B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | TypeScript | 35 of 39 (90%) | 33 | 24 | 39 | 1 | 0 | 22 |
| Qwen2.5-Coder-7B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Go | 30 of 38 (79%) | 28 | 16 | 37 | 1 | 0 | 43 |
| Qwen2.5-Coder-7B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Rust | 25 of 39 (64%) | 27 | 21 | 33 | 2 | 0 | 24 |
| Qwen2.5-Coder-7B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Python (Table 9) | 37 of 41 (90%) | 38 | 27 | | 0 | | 26 |
| Qwen2.5-Coder-7B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | TypeScript | 35 of 39 (90%) | 34 | 26 | 39 | 1 | 0 | 15 |
| Qwen2.5-Coder-7B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Go | 30 of 38 (79%) | 28 | 17 | 37 | 1 | 0 | 36 |
| Qwen2.5-Coder-7B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Rust | 25 of 39 (64%) | 27 | 21 | 33 | 2 | 0 | 18 |
| Ministral 3 14B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Python (Table 9) | 35 of 41 (85%) | 34 | 23 | | 1 | | 68 |
| Ministral 3 14B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | TypeScript | 33 of 39 (85%) | 9 of 9 | 4 of 9 | 37 | 0 | 0 | 33 |
| Ministral 3 14B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Go | 28 of 38 (74%) | 30 | 16 | 35 | 1 | 0 | 76 |
| Ministral 3 14B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Rust | 23 of 39 (59%) | 26 | 16 | 29 | 2 | 0 | 53 |
| Ministral 3 8B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Python (Table 9) | 37 of 41 (90%) | 37 | 13 | | 0 | | 45 |
| Ministral 3 8B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | TypeScript | 27 of 39 (69%) | 34 | 16 | 38 | 2 | 0 | 34 |
| Ministral 3 8B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Go | 26 of 38 (68%) | 26 | 19 | 32 | 2 | 0 | 61 |
| Ministral 3 8B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Rust | 19 of 39 (49%) | 22 | 10 | 29 | 1 | 0 | 47 |
| Ministral 3 3B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Python (Table 9) | 31 of 41 (76%) | 33 | 16 | | 1 | | 22 |
| Ministral 3 3B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | TypeScript | 19 of 39 (49%) | 26 | 7 | 21 | 1 | 1 | 20 |
| Ministral 3 3B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Go | 18 of 38 (47%) | 19 | 18 | 29 | 6 | 0 | 30 |
| Ministral 3 3B (Q4_0), kernel 1096, `7635c1f`, HMX off ¹⁸ | llama.cpp NPU | Rust | 16 of 39 (41%) | 18 | 5 | 28 | 1 | 0 | 21 |
| DeepSeek-Coder-V2-Lite (MoE) | llama.cpp CPU | Python (Table 9) | 34 of 41 (83%) | 32 of 39 | 11 | | 0 | | 43 |
| DeepSeek-Coder-V2-Lite (MoE) | llama.cpp CPU | TypeScript | 32 of 39 (82%) ⁷ | 32 | 25 | 38 | 4 | 0 | 40 |
| DeepSeek-Coder-V2-Lite (MoE) | llama.cpp CPU | Go | 25 of 38 (66%) ⁷ | 27 | 6 | 36 | 1 | 0 | 62 |
| DeepSeek-Coder-V2-Lite (MoE) | llama.cpp CPU | Rust | 25 of 39 (64%) ⁷ | 25 | 17 | 36 | 1 | 1 | 50 |
| Qwen2.5-Coder-3B, kernel 1096, `7635c1f`, HMX off ¹⁷ | llama.cpp NPU | Python (Table 9) | 34 of 41 (83%) | 36 | 15 | | 0 | | 17 |
| Qwen2.5-Coder-3B, kernel 1096, `7635c1f`, HMX off ¹⁷ | llama.cpp NPU | TypeScript | 32 of 39 (82%) | 31 | 20 | 39 | 0 | 1 | 12 |
| Qwen2.5-Coder-3B, kernel 1096, `7635c1f`, HMX off ¹⁷ | llama.cpp NPU | Go | 10 of 38 (26%) ¹⁷ | 21 | 0 | 33 | 0 | 2 | 23 |
| Qwen2.5-Coder-3B, kernel 1096, `7635c1f`, HMX off ¹⁷ | llama.cpp NPU | Rust | 23 of 39 (59%) | 20 | 12 | 31 | 0 | 2 | 12 |
| Qwen2.5-Coder-3B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Python (Table 9) | 34 of 41 (83%) | 35 | 15 | | 0 | | 12 |
| Qwen2.5-Coder-3B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | TypeScript | 32 of 39 (82%) | 30 | 15 | 39 | 0 | 1 | 8 |
| Qwen2.5-Coder-3B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Go | 13 of 38 (34%) | 22 | 0 | 33 | 0 | 2 | 18 |
| Qwen2.5-Coder-3B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Rust | 22 of 39 (56%) | 20 | 12 | 30 | 0 | 1 | 9 |
| Qwen2.5-Coder-3B ¹⁷ | llama.cpp CPU | Python (Table 9) | 34 of 41 (83%) | 33 | 17 | | 0 | | 30 |
| Qwen2.5-Coder-3B ¹⁷ | llama.cpp CPU | TypeScript | 32 of 39 (82%) | 30 | 17 | 39 | 1 | 1 | 21 |
| Qwen2.5-Coder-3B ¹⁷ | llama.cpp CPU | Go | 21 of 38 (55%) | 24 | 0 | 33 | 0 | 3 | 43 |
| Qwen2.5-Coder-3B ¹⁷ | llama.cpp CPU | Rust | 26 of 39 (67%) | 23 | 15 | 33 | 2 | 2 | 22 |
| Qwen3-4B-2507 | Genie | Python (Table 9) | 33 of 41 (80%) | 31 | 21 | | 1 | | 18 |
| Qwen3-4B-2507 | Genie | TypeScript | 25 of 39 (64%) | 30 | 13 | 35 | 1 | 0 | 11 |
| Qwen3-4B-2507 | Genie | Go | 20 of 38 (53%) | 20 | 14 | 33 | 2 | 4 | 32 |
| Qwen3-4B-2507 | Genie | Rust | 17 of 39 (44%) | 18 | 3 | 26 | 0 | 0 | 15 |
| FrogNano-4B | llama.cpp NPU | Python (Table 9) | 33 of 41 (80%) | 33 | 27 | | 3 | | 36 |
| FrogNano-4B | llama.cpp NPU | TypeScript | 29 of 39 (74%) | 29 | 21 | 37 | 1 | 2 | 26 |
| FrogNano-4B | llama.cpp NPU | Go | 26 of 38 (68%) | 25 | 6 | 33 | 0 | 6 | 49 |
| FrogNano-4B | llama.cpp NPU | Rust | 22 of 39 (56%) | 23 | 23 | 32 | 3 | 2 | 32 |
| FrogNano-4B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Python (Table 9) | 34 of 41 (83%) | 34 | 31 | | 3 | | 29 |
| FrogNano-4B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | TypeScript | 29 of 39 (74%) | 29 | 19 | 37 | 1 | 4 | 23 |
| FrogNano-4B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Go | 28 of 38 (74%) | 25 | 5 | 35 | 0 | 4 | 41 |
| FrogNano-4B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Rust | 24 of 39 (62%) | 24 | 24 | 30 | 2 | 3 | 27 |
| LFM2-8B-A1B (MoE) | llama.cpp CPU | Python (Table 9) | 29 of 41 (71%) | 31 | 17 | | 1 | | 13 |
| LFM2-8B-A1B (MoE) | llama.cpp CPU | TypeScript | 24 of 39 (62%) | 26 | 10 | 37 | 1 | 1 | 13 |
| LFM2-8B-A1B (MoE) | llama.cpp CPU | Go | 19 of 38 (50%) | 16 | 10 | 30 | 1 | 0 | 17 |
| LFM2-8B-A1B (MoE) | llama.cpp CPU | Rust | 18 of 39 (46%) | 14 | 4 | 29 | 1 | 3 | 16 |
| LFM2.5-1.2B | llama.cpp NPU | Python (Table 9) | 17 of 41 (41%) | 19 | 10 | | 0 | | 11 |
| LFM2.5-1.2B | llama.cpp NPU | TypeScript | 13 of 39 (33%) | 17 | 6 | 33 | 1 | 0 | 11 |
| LFM2.5-1.2B | llama.cpp NPU | Go | 7 of 38 (18%) | 5 | 1 | 13 | 0 | 0 | 14 |
| LFM2.5-1.2B | llama.cpp NPU | Rust | 5 of 39 (13%) | 5 | 2 | 11 | 1 | 0 | 9 |
| LFM2.5-1.2B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Python (Table 9) | 16 of 41 (39%) | 20 | 10 | | 1 | | 8 |
| LFM2.5-1.2B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | TypeScript | 12 of 39 (31%) | 17 | 5 | 29 | 1 | 0 | 8 |
| LFM2.5-1.2B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Go | 6 of 38 (16%) | 6 | 3 | 17 | 1 | 0 | 11 |
| LFM2.5-1.2B, kernel 1096, `7635c1f`, HMX off ¹⁶ | llama.cpp NPU | Rust | 5 of 39 (13%) | 3 | 2 | 11 | 1 | 0 | 7 |
| LFM2.5-1.2B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | TypeScript | 11 of 39 (28%) | 16 | 4 | 28 | 1 | 0 | 7 |
| LFM2.5-1.2B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Go | 8 of 38 (21%) | 7 | 3 | 17 | 0 | 0 | 9 |
| LFM2.5-1.2B, kernel 1096, `7635c1f`, HMX on, `GGML_HEXAGON_MM_FWHT=2` ¹⁹ | llama.cpp NPU | Rust | 5 of 39 (13%) | 4 | 2 | 11 | 1 | 0 | 6 |
| Qwen3-4B-Thinking-2507 (stopped early) | llama.cpp CPU | Go | 4 of 38 (11%) | 0 | 0 | | 0 | 71 | 572 |
| Qwen3-4B-Thinking-2507 (stopped early) | llama.cpp CPU | Rust | 3 of 39 (8%) | 1 of 3 | 1 of 3 | | 0 | 34 | 567 |
| Qwen3-4B-Thinking-2507, 12k | llama.cpp CPU | Python (Table 9, 8k) | 36 of 41 (88%) | 37 | 36 | | 0 | | 1062 |
| Qwen3-4B-Thinking-2507, 12k | llama.cpp CPU | TypeScript | 31 of 39 (79%) | 29 | 29 | 31 | 0 | 15 | 998 |
| Qwen3-4B-Thinking-2507, 12k | llama.cpp CPU | Go | 28 of 38 (74%) | 17 | 12 | 29 | 0 | 25 | 2554 |
| Qwen3-4B-Thinking-2507, 12k | llama.cpp CPU | Rust | 16 of 39 (41%) | 18 | 19 | 18 | 1 | 18 | 1493 |
| Granite 4.2 3B | llama.cpp CPU | Python (Table 9) | 33 of 41 (80%) | 29 | 26 | | 1 | | 203 |
| Granite 4.2 3B | llama.cpp CPU | TypeScript | 27 of 39 (69%) | 23 | 21 | 29 | 2 | 21 | 218 |
| Granite 4.2 3B | llama.cpp CPU | Go | 17 of 38 (45%) | 13 | 2 | 20 | 0 | 36 | 398 |
| Granite 4.2 3B | llama.cpp CPU | Rust | 7 of 39 (18%) | 7 | 6 | 7 | 1 | 40 | 386 |
| Granite 4.2 3B, 8k | llama.cpp CPU | Python (Table 9) | 34 of 41 (83%) | 34 | 29 | | 1 | | 203 |
| Granite 4.2 3B, 8k | llama.cpp CPU | TypeScript ⁸ | 28 of 39 (72%) | 28 | 21 | 30 | 2 | 13 | 220 |
| Granite 4.2 3B, 8k | llama.cpp CPU | Go | 22 of 38 (58%) | 20 | 2 | 26 | 0 | 13 | 616 |
| Granite 4.2 3B, 8k | llama.cpp CPU | Rust | 9 of 39 (23%) | 11 | 8 | 9 | 1 | 25 | 599 |

⁶ 16 of its 232 tasks froze the NPU and count as fails (4 in the hidden variant: 2 TypeScript, 1 Go, 1 Rust).
⁷ 8 tasks hit the 420 s watchdog and count as fails (3 in the hidden variant, one per language); see below.
⁸ Run on two other boards (§6 of [reproduce.md](docs/reproduce.md)): the hidden-test half on VIDI, the self-test
half on VICI, merged before grading. Go and Rust ran on VENI. All three boards have the same kernel, firmware and
llama.cpp build.
¹⁰ 26 of its 38 Go test programs have no `func main`, so they don't build and count as failing.
¹³ Kernel `6.8.0-1096-qcom`, llama.cpp `6db905f` (Hexagon fix `f76d439`): the 9B on VIDI, the 4B on VICI, 12-26. No
wedges and no resets in 464 tasks.
¹⁴ The Go self-test half was rerun (12-26/27). Glimmer's chat template puts its reasoning in separate hidden
messages, and with `--reasoning-budget 0` (used for everything else in this row) each one was cut off, so the
model kept opening new ones until the reply limit: 24 of 38 Go self-test replies came back empty. The rerun used
no budget and the template's own `reasoning_strength=low`, with a 4096-token limit; 2 of 38 were still empty
(reasoning to the limit). The first attempt is kept in
[`results/coding/superseded/`](results/coding/superseded/glimmer-1.5-30b.cpu.goself-r1.jsonl).
¹⁷ Kernel 1096, llama.cpp `7635c1f` with HMX turned off (`GGML_HEXAGON_NHMX=0`, see ¹⁶), VIDI, 12-28; the CPU rows
ran on VICI the same day with `b13683`. No wedges. 15 of the NPU's 28 failed Go hidden tests are one glitch: when the
reply repeats the prompt's import block it writes `""fmt"` instead of `"fmt"`, which does not compile. The model
does this on the CPU too, but only in 4 of 38 replies, so the NPU makes it much more frequent even with HMX off;
TypeScript and Rust are about the same on both. The Go self-test programs fail on both for a different reason: 33
(NPU) and 36 (CPU) of 38 have no `func main`.

¹⁸ Kernel 1096, `7635c1f`, HMX off, 12-29/30; see ¹⁷ under Table 9. No wedges. Marlin-4B beats its base Qwen3.5-4B in
TypeScript (33 against 28) and loses in Go (22 against 26) and Rust (22 against 27); Marlin-9B matches Qwen3.5-9B
in all three. Ministral 3 3B imports packages that don't exist (`import { sort } from 'util'`, `mathjs`), so only
21 of its 39 TypeScript replies compile. Ministral 3 14B's run stopped after 202 of 232 tasks when VENI froze (out
of memory, §4.2): every hidden-test task finished, but only 9 of the 39 TypeScript self-test tasks did.
¹⁹ HMX on with `GGML_HEXAGON_MM_FWHT=2` (VENI, 01-01), the workaround for the HMX bug (¹⁸ under Table 9). No wedges
in 232 tasks. The scores match the HMX-off run within a task or three per language, and every language is faster:
8, 18 and 9 s per task against 12, 23 and 12 s. Qwen2.5-Coder-7B with the setting (VICI, 01-02) scores exactly what it
scored with HMX off in every language, with no wedge in 232 tasks, at 15, 36 and 18 s per task against 22, 43 and 24 s.
Qwen3-4B-2507 with the setting (VICI, 01-02): 30 / 30 / 27 against 30 / 31 / 29 with HMX off, no wedge, at 12, 31
and 24 s per task against 18, 39 and 28 s. Qwen3.5-4B: 31 / 25 / 25 against 28 / 26 / 27, no wedge, at 17, 32
and 25 s against 23, 39 and 31 s. Qwen3.5-9B: 32 / 26 / 27 against 33 / 27 / 27, no wedge, at 30, 81 and 51 s
against 37, 84 and 59 s. LFM2.5-1.2B: 11 / 8 / 5 against 12 / 6 / 5, no wedge, at 7, 9 and 6 s against 8, 11
and 7 s. The other NPU models follow on VICI and VIDI.

![Coding by language](docs/figures/coding-languages.svg)

*Figure 7. Hidden-test pass rate per language for every finished Go/Rust/TypeScript run, next to the same
configuration's Python score (for Qwen3-4B-Thinking the Python bar is the 8k run, the other languages ran with 12k).*

- **Gemma loses little in TypeScript and most in Rust**: 85% against 88% in Python, then 76% in Go and 69% in Rust,
  where 7 of 39 replies did not compile. Own test programs pass less often than in Python, mostly because they
  fail to compile, not because the asserts are wrong.
- The run was interrupted by the board freeze of Nov 18 (§5) and resumed after the power cycle. The task in
  flight at the time is left out of the median.
- **The 30B and Qwen3-4B land about where Gemma does.** All three lose 3 to 19 points against Python. Rust is
  the weakest language for every model in the table. The 30B is the only one that compiled every TypeScript reply.
- **Qwen3-4B on the NPU is the fastest** (16 to 43 s per task) and does better in Go (79%) than in TypeScript, but
  its own Rust test programs pass only 10 times out of 39, mostly because they don't compile.
- **Genie's Qwen3-4B drops much more than llama.cpp's**: 64/53/44% against 77/79/69% for the same model on the
  llama.cpp NPU build, while the two are only 5 points apart in Python. 22 of its 54 failed hidden-test replies
  did not compile (8 of 29 for llama.cpp).
- **The small models fall apart outside Python and TypeScript.** LFM2-8B-A1B stays around half in Go and Rust;
  LFM2.5-1.2B gets 7 of 38 in Go and 5 of 39 in Rust, and most of its Go and Rust replies don't compile.
- **Qwen3-4B-Thinking with the shorter budget was stopped halfway.** It is the same setup that scored 15 of 41 in
  Python (Table 9). After 118 of 232 tasks in 22 hours (about 10 min each), 104 replies were empty: the model
  spent the whole budget thinking and never wrote code. Go and Rust are shown as they stood; TypeScript never
  started. The run with the larger budget (36 of 41 in Python) ran next.
- **Qwen3-4B-Thinking with the larger budget** finished all 232 tasks in 4.6 days. Almost every miss is a reply
  with no code at all, the model still thinking when the budget ran out: 57 of 232, most of them in Go and Rust.
  When it does answer it is rarely wrong: 28 of 29 compiled Go replies pass the hidden tests, 16 of 18 in Rust,
  31 of 31 in TypeScript. Tasks take a median 17 to 43 min.
- **Granite 4.2 3B** has the same problem, worse: 97 of 232 replies have no code, 76 of them in Go and Rust,
  which leaves it at 45% in Go and 18% in Rust against 80% in Python. Its TypeScript holds up better (69%).
- The Qwen3-4B run was interrupted by the board freeze of Nov 18-19 (§5) and two more power cycles, and resumed
  each time. One Go task shows a 74 min latency that is really the clock jumping when NTP synced after a boot
  (the board has no RTC); medians are not affected.
- Qwen2.5-Coder-3B (NPU) is left out: its run locked up the NPU about every 8 minutes and kept resetting the board,
  so it was skipped after 15 Go tasks (11 passed, 4 froze). The partial log is in
  [`results/coding/multi/`](results/coding/multi/qwen2.5-coder-3b.npu.jsonl).

Runs added on 2026-11-29 to 12-04, split over three boards (VENI, VIDI, VICI):

- **gpt-oss-20b is the best coder in every language**: 85% in TypeScript, 87% in Go and 82% in Rust, against 95% in
  Python. It is the only model that holds above 80% in all four, and its Go and Rust own test programs pass 30 and
  32 times, far more than any other model. It is also slow and wordy: a median 106 to 146 s per task at 8.5 t/s,
  and 20 of 232 replies are empty because it spent the whole reply budget reasoning (the same happened on 4 of its
  80 Python tasks). It ran with plain mmap and the prompt RAM cache off: 232 tasks in 11.8 hours, no freezes and
  no resets.
- **Its TypeScript own tests mostly fail to compile, not to pass.** 20 of the 22 failed self-test programs that had
  code stop at `TS2395` (it re-declares or exports the function in its test block). Its code is fine: it passed the
  hidden tests on 36 of those 39 self-test tasks.
- **Qwen2.5-Coder-7B ties gpt-oss in TypeScript (85%)** and is the fastest of the new runs (18 to 45 s per task on
  the NPU), but it drops to 62% in Rust and froze the NPU 16 times in 4.3 hours, about once every 15 tasks (its
  Python run on VENI froze 11 times in 82). This run was on VIDI, so the freezes follow the model, not the board.
- **DeepSeek-Coder-V2-Lite compiles almost everything** (38 of 39 TypeScript, 36 of 38 Go, 36 of 39 Rust), and is
  close to Qwen2.5-Coder-7B (82 / 66 / 64%). Its 8 resets are not freezes: on the CPU its generation speed falls
  from 12-13 t/s to about 1 t/s after 12 to 35 requests, the next reply runs past the 420 s watchdog, and the
  reset brings the speed back. Its Python run on VENI shows the same pattern (2 resets). The cause was not found;
  this phase, unlike the big MoE runs, still had llama.cpp's prompt RAM cache on.
- **FrogNano-4B** (NPU, VICI) lands just behind Qwen3-4B on llama.cpp: 74 / 68 / 56% against 77 / 79 / 69%, at 26
  to 49 s per task, with no freezes in 3 hours. Its Go own test programs pass only 6 times out of 38.
- **Granite 4.2 3B with an 8k budget** leaves 51 replies without code instead of 97, and gains in every language:
  TypeScript 69 to 72%, Go 45 to 58%, Rust 18 to 23%. Rust is still where it runs out of budget (25 of the 51).
  The Go self-test tasks took a median 16 min. The first task's logged latency (35.6 h) is the board lying dead
  after a hung reboot on 11-27 ([stability fixes §14](docs/stability-fixes.md)), not model time.
- The grader cut gpt-oss's Rust replies short at first: gpt-oss puts ```` ``` ```` examples inside its Rust doc
  comments, which ended the code block early in 21 replies and scored its Rust at 26 of 39 instead of 32. Fences
  now count only at the start of a line. Of the other runs only one FrogNano TypeScript reply parses differently,
  so the older rows in this table are unchanged.
- **Qwen3.5 on the NPU with kernel 1096 (12-26)** scores within 5 points of the same models on the CPU in
  every language (9B: 83 / 77 / 76 / 72% in Python / TypeScript / Go / Rust; 4B: 80 / 72 / 66 / 67%) and takes
  about half the time per task (9B: 30 to 82 s against 67 to 154 s). The 4B's Go own test programs pass only 4
  times out of 38, close to the CPU run's 0. All 628 tasks (164 in Python, 464 in the other three languages) ran
  with no wedge and no reset, where Qwen2.5-Coder-7B froze the NPU 16 times on kernel 1089.
- **Five older NPU models rerun on kernel 1096 (12-27/28)** in Python. Qwen2.5-Coder-7B, which reset the NPU 11
  times in this test on 1089, ran all 82 tasks with no reset and passed 37 of 41 (34 before), the best NPU result
  in Table 9; the 1089 score was probably held down by the wedges. Qwen3-4B-2507 stayed at 35 and LFM2.5-1.2B went
  from 17 to 18, both within run-to-run noise. All three ran faster per task than on 1089 (26 vs 31 s, 20 vs 27 s,
  7 vs 11 s), with the newer llama.cpp as well as the newer kernel.
  FrogNano-4B went from 33 to 34 (36 to 26 s per task). Qwen2.5-Coder-3B no longer resets the NPU but now gets
  wrong output from it: 0 of 41, with replies that ignore the prompt, while the CPU on the same build answers
  correctly (¹⁶). Wrong answers without any error are worse than a crash, because nothing tells the user.
  With the older `b12244` on 1096 it answers correctly again (30 of 41) but wedges the NPU 10 times, as on 1089.
  With the latest llama.cpp and HMX turned off (`GGML_HEXAGON_NHMX=0`) it passes 34 of 41 with no wedge, at 17 s
  per task, the same score as on the CPU (34, at 30 s per task).
- **TypeScript, Go and Rust with HMX off on 1096 (12-28/29).** Qwen3-4B-2507, FrogNano-4B and LFM2.5-1.2B on
  `7635c1f` with `GGML_HEXAGON_NHMX=0`, compared with their 1089 runs: Qwen3-4B 30 / 31 / 29 (was 30 / 30 / 27),
  FrogNano-4B 29 / 28 / 24 (was 29 / 26 / 22), LFM2.5-1.2B 12 / 6 / 5 (was 13 / 7 / 5). The same or a little
  better, no wedge in 705 tasks, and mostly faster per task than on 1089 even without HMX.
  Qwen3.5-4B, compared with its HMX-on run on 1096 (`6db905f`): 28 / 26 / 27 (was 28 / 25 / 26), at 23 to 39 s
  per task against 17 to 34 s, so here HMX off costs about a quarter more time for the same score.
  Qwen2.5-Coder-7B: 35 / 30 / 25 (was 33 / 29 / 24 on 1089 with 11 wedges), and its 35 of 39 in TypeScript ties
  Gemma 4 12B on the CPU for the best TypeScript score in this table, at 22 s per task against 118 s. Qwen3.5-9B:
  33 / 27 / 27 against 30 / 29 / 28 with HMX on, so within run-to-run noise. No wedge in either run (515 tasks).

**Aider Polyglot.** The first attempt produced no results. Qwen3-30B-A3B (CPU, VIDI, phases 46 and 48, 11-30 to 12-06) and Qwen3-4B (NPU,
VICI, phase 47, 11-30 to 12-06) were served by the boards for Aider, which ran on a separate workstation
([`bench/aider/`](bench/aider/)). The board side worked: the server logs show about 650 requests answered by the
30B and about 25 by the 4B, whose phase also lost 31 hours to two failed NPU reloads ([board notes](docs/board-notes.md)).
But the workstation's work directory (`~/.cache/veni-aider`, with every exercise result and chat log) was lost when that
machine rebooted after an OS upgrade on 12-04 at 14:00 UTC, before the results were copied into the repo. From then
on no driver was running: the 30B's 48-hour continuation (phase 48) received no requests at all. There is nothing to
report, and no score is given for either model. The boards' phase logs are in [`results/aider/`](results/aider/).

Both runs were restarted on 12-07 with the driver's work directory moved from `~/.cache` to `~/.local/share/veni-aider`: phase 50 (30B, VIDI)
and phase 51 (4B, VICI). All 225 exercises were attempted by each; results and Aider's `stats.txt` are in
[`results/aider/serve.aider.qwen3-30b-a3b-2507.cpu.r2/`](results/aider/serve.aider.qwen3-30b-a3b-2507.cpu.r2/) and
[`results/aider/serve.aider.qwen3-4b.npu.r2/`](results/aider/serve.aider.qwen3-4b.npu.r2/).

| Model (board) | Pass, 1st try | Pass, 2nd try | C++ | Go | Java | JS | Python | Rust | Dates |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| Qwen3-30B-A3B-2507 (CPU, VIDI) | 19 (8.4%) | **38 (16.9%)** | 5/26 | 6/39 | 4/47 | 11/49 | 7/34 | 5/30 | 12-07 to 12-13 |
| Qwen3-4B-Instruct-2507 (NPU, VICI) | 8 (3.6%) | **23 (10.2%)** | 3/26 | 2/39 | 5/47 | 5/49 | 7/34 | 1/30 | 12-07 to 12-15 |
| Qwen3-4B-Instruct-2507 (NPU, VICI), kernel 1096 | 6 (2.7%) | **22 (9.8%)** | 2/26 | 2/39 | 5/47 | 5/49 | 7/34 | 1/30 | 12-27 to 12-28 |

Per-language columns are second-try passes. The 4B run took 8 days (about 25 minutes per exercise) because the NPU
wedged repeatedly and the board froze twice; its driver also hung after board resets until an idle watchdog was
added (`bench/aider/kick_idle.sh`). Neither model is useful for multi-file coding at these speeds.

The 4B was run again on kernel 1096 with llama.cpp `6db905f` (phase 91, 12-27 20:04 to 12-28 16:52 UTC,
[`results/aider/serve.aider.qwen3-4b.npu.k1096/`](results/aider/serve.aider.qwen3-4b.npu.k1096/)). Same score within one
exercise, but in 21 hours instead of 8 days (about 5 minutes per exercise), with no NPU wedge. It did not run
cleanly: on `killer-sudoku-helper` the model repeated itself for hours and llama-server grew to 9.9 GB and was
killed by the kernel's OOM killer at 184 of 225. The cause was llama-server's prompt cache, which defaults to
8 GiB of RAM (`--cache-ram 8192`) on top of the 4.8 GB of weights pinned for the NPU. With
`--cache-ram 2048` the server stayed under 2 GB for the rest of the run. That exercise's 185 MB chat history is cut in
the repo copy. The run also found a bug in the driver, which kept treating the redone exercise as broken because the
old connection error stayed in its history; it now looks only at the last attempt.

## 5. Stability findings

All fixes and workarounds that kept the board running (firmware rollback, leak guards, watchdog, sysrq
reboots, the never-kill procedure, the stall watcher and the Genie fixes) are collected with their exact
configuration in [docs/stability-fixes.md](docs/stability-fixes.md).

- The NPU wedges at random (Llama 3.2 3B, Qwen3-4B rerun, Qwen3-VL-8B twice); runs that wedged are listed in the
  detail tables but excluded above. See [docs/board-notes.md](docs/board-notes.md) for the freeze history and mitigations.
- One NPU session can't map a 4B model on this llama.cpp build (`fastrpc_mmap`), so all NPU runs use 4 sessions.
- Vision image encoders run on CPU (`--no-mmproj-offload`); on the NPU they fail to map.
- Genie needs: streaming only (non-streaming kills its LLM process), one session per request, and
  `HISTORY_EVICTION_THRESHOLD=100` (history eviction's facts pass crashes it). See [`engines/genie-compose.yaml`](engines/genie-compose.yaml).
- The two late CPU reruns (Qwen3-4B 3.3 t/s, LFM2-8B 7.8 t/s) were slowed by something else on the CPU; the
  original CPU numbers stand.
- **Warm reboots after NPU use freeze the board hard.** VICI on 12-09, VENI on 12-13 (28 hours dark) and VENI on
  12-15 hung during the sysrq reboot that followed an NPU session. The Qualcomm watchdog (30 s, armed through systemd)
  never fired, and stopping the DSP cleanly before the reboot (`remoteproc` state offline, rc 0) did not prevent the
  12-15 hang. A killed llama-server leaves 5-6 GB of DMA buffers pinned that only a reboot frees, so the NPU path
  needs a reboot after every wedge, and that reboot is what hangs. The board's PMIC (PMK8350) watchdog, which could
  reset it from outside, is not described in the device tree and not supported by the kernel driver. CPU-only runs
  need no reboots and never hung. After 12-15 all NPU work was stopped; the remaining runs are CPU-only.
- **Kernel 1096 (2026-12-25/26, two boards).** On VIDI with `6.8.0-1096-qcom` and llama.cpp `6db905f`:
  a killed llama-server released its 5.9 GB of pinned DMA buffers within 10 s (about 1 MB left), the Qwen3.5-9B
  NPU soak ran 12 hours without a wedge (Table 8b), and three `systemctl reboot`s, two of them with the NPU
  mid-request, came back in 58-63 s. 1096 carries the fastrpc patch "fix context leak and hang on
  signal-interrupted invoke" and drops FastRPC compute CB9 from the QCS8300 device tree. `RebootWatchdogSec` was
  2 min, above the Qualcomm watchdog's 32 s maximum, and is now 30 s. That setting only covers systemd's own
  reboots, so it does not explain why the watchdog missed the December hangs, which were sysrq reboots. The full
  NPU rerun set then ran on 1096 on VIDI and VICI (12-25 to 12-26): three soaks (Qwen3.5-9B, Qwen3.5-4B,
  Qwen3-4B-2507; Table 8b) and Qwen3.5-9B and 4B coding in four languages (Tables 9 and 10). No wedge, no reset,
  no failed request, and every `systemctl reboot` after an NPU run (about a dozen across the two boards) came back
  on its own. That is two days on two boards, against five weeks of wedges on 1089, so it is promising but not
  yet proof that the NPU path is fixed. On 12-27 three more NPU coding reruns on VIDI (Table 9) added 246 tasks
  and two more reboots, all clean. The same day VENI was moved from 1093 to 1096 and did not come back from the
  `systemctl reboot` into the new kernel, which was issued while still running 1093 after three days of CPU-only
  work; it needed a power cycle. Two more reruns on VIDI on 12-27/28 added 164 tasks and two more clean reboots
  (one after a short NPU check), but Qwen2.5-Coder-3B now gets wrong output from the NPU on that build (¹⁶ under
  Table 9).
- Genie (Qwen3-4B) and App Lab (Gemma 4 E4B) each ran a 12-hour soak without a freeze, as did LFM2-8B-A1B on the
  CPU (Table 8b).
- The big CPU models are limited by RAM, not the NPU: gpt-oss-20b with its weights locked in RAM (`mmap+mlock`) ran
  the 16 GB board out of memory at load four times, so it runs with plain mmap; DeepSeek-Coder-V2-Lite slows down to
  about 1 t/s after a few dozen requests until it is restarted (§4.12).

Not every NPU load failure was the driver: the random `fastrpc_mmap failed` errors at load time came from
llama.cpp mapping memory in 512 MiB / 1 GiB chunks, and disappear with `GGML_HEXAGON_MBUF=256,256` (§4.10). The hard
limit is about 3.1 GiB of address space per NPU session (four sessions per process). Wedges during inference are a
separate problem: MBUF 256 did not stop Ministral 3 8B or Qwen3-VL-8B freezing mid-generation, and Qwen3-4B froze
twice in a 12-hour soak (§4.11). The NPU wedges are consistent with open fastrpc driver bugs (context leak and hang on a signal-interrupted invoke)
that were not fixed in the newest kernel available for the board at the time (6.8.0-1089-qcom). The full incident
log, watchdog configuration and recovery procedure are in [docs/board-notes.md](docs/board-notes.md).

## 6. Limitations and open items

- Accuracy tests are small (7 tool cases, 12 quiz questions, 4 images). They separate usable from unusable
  models but are not a substitute for standard benchmarks; differences of one point should not be over-read.
- Most configurations were run once, so no variance is reported. Four were rerun on 2026-11-10 to capture
  transcripts (`*.tr`): Qwen3-4B (NPU, CPU) and LFM2-8B-A1B (NPU, CPU). Every tools, quiz, JSON and needle
  result matched the original run exactly, and throughput was within 2%. Qwen3-8B was rerun twice and wedged
  the NPU both times (on the first request, then mid-way through the tool tests), so it still has pass/fail
  results only; the second attempt's partial transcript is kept.
- The main suite and every soak ran on one board (VENI). From 2026-11-29 the remaining coding runs were split over
  VENI and two more VENTUNO Qs set up the same way (VIDI, VICI; same kernel, firmware and llama.cpp build); each row
  in `results/coding/` records its `host`. Two upstream llama.cpp builds were tested (`7fe450e`, `d5bbcd1`); the
  newer one did not change the 8B instability or generation speed (§4.6). The main tables (§4.1-4.5) ran with llama.cpp's default
  NPU buffer chunks. MBUF 256 was retested on the models that had failed (§4.10) and on seven main picks (§4.11). Qwen3-8B as a server did not
  load even with MBUF 256 (4 slots, default micro-batch).
- Arduino App Lab's runner failed to load user-installed Qwen3 GGUFs (`rpcmem_alloc failed`); the cause inside the
  runner was not found.
- Genie prompt speed was measured once, with repeated filler text (§4.7).
- Not measured: Qwen3-VL-8B vision (NPU wedged in every attempt). Gemma 4 E4B fails on plain llama.cpp but runs
  through Arduino's App Lab container (§4.10); its vision path was not tested (the curated install has no mmproj).
- The original early runs predate transcript capture; their pages show pass/fail only (see the `*.tr` reruns).
- The short-budget Qwen3-4B-Thinking run in Go/Rust/TypeScript
  was stopped halfway on purpose.
- The coding test is HumanEval-sized and likely contaminated (§4.12). It ranks models but says little about real,
  multi-file coding. Aider Polyglot covers that for two models only (§4.12).
- NPU reruns on kernel 1096 (12-25/26, VIDI and VICI) are in Tables 8b, 9 and 10 and §5. The other NPU results in
  this report (the main suite and the older coding runs) are from kernel 1089. Of the older coding runs,
  Qwen3-4B-2507, Qwen2.5-Coder-7B, LFM2.5-1.2B, FrogNano-4B and Qwen2.5-Coder-3B were rerun in Python on 1096
  (12-27/28, Table 9; Coder-3B gives wrong output on the NPU there), and the Qwen3-4B Aider Polyglot run was
  repeated on VICI (§4.12, 22 of 225, the same as on 1089).
- Stopped early on 12-15 when NPU work ended: the Qwen3.5-9B NPU soak (645 requests, 26 wedges). Qwen3.5-4B and 9B
  were then run on the CPU only (coding and 12 h soaks, 12-16/17, no reboots, no freezes).
- The Adreno 623 GPU is not usable for LLMs. Tested on 2026-12-24 with llama.cpp b13683's official Vulkan build
  (Mesa 25.2.8 Turnip, kernel 6.8.0-1089-qcom; the driver reports no integer dot product and no matrix cores):
  LFM2.5-1.2B generates 0.7 t/s on the GPU against 31.7 t/s on the CPU with the same build (prompt 30 vs 116 t/s),
  the same in Q4_0, Q8_0 and BF16. Qwen3-4B-2507 Q4_0 does not run at all: the GPU faulted 35 times in 10 s
  (`a6xx_fault_detect_irq ... gpu fault`, `hangcheck recover`) and llama-bench failed with
  `ggml_backend_sched_graph_compute_async failed`. The kernel recovered the GPU each time and the board stayed up.

## 7. Reproducibility

Step-by-step instructions for running the same tests on your own board, with the exact settings and
commands: **[docs/reproduce.md](docs/reproduce.md)**.

The repo is split by test type. Code is under `bench/`, raw data under `results/` with the same names:

| Test type | Code | Raw results |
|---|---|---|
| ⚡ Performance and server tests (speed, tools, JSON, quiz, long context) | [`bench/performance/`](bench/performance/): `suite.py`, `veni-bench.service` | [`results/performance/`](results/performance/): `results.jsonl` (one object per run), `transcripts/` (every request and reply), `queue.json`, `state.json`, `driver.log` |
| 💻 Coding (Python, Go, Rust, TypeScript) | [`bench/coding/`](bench/coding/): `code_bench.py`, `grade_multi.py`, [how it works](bench/coding/README.md) | [`results/coding/`](results/coding/): one `.jsonl` per model with every reply (`multi/` for Go, Rust, TypeScript); [`results/aider/`](results/aider/): board-side logs of the Aider phases, which have no results |
| 🔁 Stability (soaks; also schedules the coding runs) | [`bench/stability/`](bench/stability/): `soak.py`, `plan.json`, `veni-soak.service` | [`results/stability/`](results/stability/) |
| 🔬 Probes (memory bandwidth, Genie prompt speed, two models at once, stall watcher) | [`bench/probes/`](bench/probes/) | [`results/probes/`](results/probes/) |

| Other | Content |
|---|---|
| [`engines/genie-compose.yaml`](engines/genie-compose.yaml) | Working Genie configuration |
| [`engines/applab-llamacpp-service_compose.yaml`](engines/applab-llamacpp-service_compose.yaml) | Arduino App Lab's llama.cpp service (runner 0.13.2) exactly as tested; the suite starts it with `docker compose -p veni-applab -f … up -d` (engine `applab`). Models installed with `arduino-app-cli model install` |
| [`reports/`](reports/index.md) | Generated per-run pages and cross-model matrices; [`reports/environments.md`](reports/environments.md) has the environment profiles |
| [`tools/build_docs.py`](tools/build_docs.py), [`tools/plots.py`](tools/plots.py) | Regenerate `reports/`, the tables in this README and the figures in [`docs/figures/`](docs/figures/) (plots need matplotlib) |
| [`docs/reproduce.md`](docs/reproduce.md) | Step-by-step guide to rerun everything on your own board |
| [`docs/sources.md`](docs/sources.md) | Vendor claims under test, with Wayback Machine snapshots |
| [`docs/stability-fixes.md`](docs/stability-fixes.md) | Every crash fix and workaround, with config and verification status |
| [`docs/board-notes.md`](docs/board-notes.md) | Board setup, kernel and firmware notes, incident log |

On the board everything still runs from two flat folders, `~/llm-bench/suite/` and `~/llm-bench/soak/`
([setup](docs/reproduce.md)).

## License and citation

Code (`bench/`, `engines/`, `tools/`) is under the MIT license; results, transcripts and documentation are under CC BY 4.0.
See [LICENSE](LICENSE). Citation metadata is in [CITATION.cff](CITATION.cff).
