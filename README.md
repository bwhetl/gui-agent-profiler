# GUI-Agent Profiler (`gui-agent-profiler`)

[![CI](https://github.com/bwhetl/gui-agent-profiler/actions/workflows/ci.yml/badge.svg)](https://github.com/bwhetl/gui-agent-profiler/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)

[中文文档 (README_zh.md)](README_zh.md)

**A full-stack execution, cross-layer observability, and inference benchmarking suite for multimodal GUI Agents** — unifying a pure-execution Windows MCP server, an Omni/Diffusion image tool MCP, 4-layer Perfetto trace correlation, and reproducible VLM / Diffusion capacity benchmarks on Ascend NPU (`vLLM-Ascend` & `vLLM-Omni`).

---

## Architecture

```mermaid
flowchart LR
    A["Multimodal Agent<br/>(Planner / Harness)"] -->|MCP stdio| W["Windows Execution MCP<br/>(server/ · runtime/ · host/)"]
    A -->|MCP stdio| O["Omni Image MCP<br/>(omni_tools/)"]
    W -->|Dual-Baseline Adaptive Wait<br/>ROI Diff & frame_id Reuse| VM["Windows VM / Host<br/>(Hyper-V · Win32)"]
    O -->|Disk-Backed PNG/Edit| D["vLLM-Omni Diffusion<br/>(SP / TP / NPUGraph)"]
    A -->|HTTP Trace / OTLP| OBS["4-Layer Observability<br/>(workbench/ · plugins/vllm_timing/)"]
    S["vLLM-Ascend Serving<br/>(Prometheus · Device Exporter)"] --> OBS
    OBS -->|Interactive Swimlane & Exports| OUT["HTML Timeline · Perfetto .trace.json<br/>Excel · GuideLLM / AIPerf"]
    BENCH["Benchmark Suite<br/>(benchmarks/ · infra_reports/)"] --> OBS
```

---

## Core Capabilities

1. **Pure-Execution Windows MCP (`server/`, `runtime/`, `host/`, `routing/`)**
   - Supports both isolated Hyper-V Windows VMs and host foreground execution with multi-agent lease mutex (`vm_lease.py`).
   - **Dual-baseline pixel-diff adaptive waiting**: compares frames against both the pre-action baseline (detecting visual change) and adjacent samples (confirming UI settle within 110 ms), paired with ROI full-resolution monitoring and zero-duplicate `frame_id` handoff.
2. **4-Layer Cross-Stack Observability (`workbench/`, `plugins/vllm_timing/`, `tools/`)**
   - Four configurable overhead tiers (`off`, `basic`, `service`, `detail` in `config/infra_levels.json`): client HTTP stage boundaries, vLLM Prometheus histogram deltas, Ascend Device Exporter metrics, OpenTelemetry OTLP spans, and an optional vLLM `OutputProcessor` timing plugin (`plugins/vllm_timing/`).
   - Interactive swimlane UI + offline CLI importer (`tools/import_timeline.py`) exporting **Perfetto traces**, standalone HTML timelines, Excel workbooks (`workbench/timing_export.py`), and Grafana history dashboards (`tools/grafana_history/`).
3. **Multimodal Serving & Diffusion Benchmarking (`infra_reports/`, `benchmarks/`)**
   - **GuideLLM & AIPerf report builders** (`infra_reports/`) for analyzing multi-concurrency VLM replay sweeps (KV Prefix Cache, MTP acceptance rate, AICore utilization, HBM usage).
   - **WAA (Windows Agent Arena) trace diagnostics & gated runner** (`benchmarks/waa/`) with soft/hard budget auditing, independent diagnostic evaluators, and regression tests.
   - **Omni / Diffusion MCP (`omni_tools/`)**: OpenAI-compatible client & MCP server for `vLLM-Omni` image generation and multi-reference editing, returning disk-backed metadata without bloating agent context.

---

## Verified Benchmark Highlights

### 1. VLM Multi-Concurrency × TP × MTP Pareto Sweep (8 × Ascend A3 Budget)
*Model: `Qwen3.8-27B BF16`, Graph Mode (`FULL_DECODE_ONLY`), Thinking off, 32-trace multimodal replay (42 formal runs, 2,688 requests).*

| Config | Single-Req P95 | Conc=8 P95 | Conc=8 Req/s | Peak Output (tok/s) | AICore Avg Util | MTP Acceptance |
|---|---:|---:|---:|---:|---:|---:|
| `tp2_r4_k0` | 5.465 s | 6.454 s | 2.067 | 319.6 (C32) | 57.3% | — |
| `tp2_r4_k1` | 3.549 s | 6.994 s | 2.264 | 297.3 (C32) | 60.9% | 94.0% |
| `tp2_r4_k2` | 2.710 s | 4.701 s | 2.905 | 322.7 (C16) | **79.4%** | 88.0% |
| `tp2_r4_k3` | 2.406 s | 4.506 s | 3.163 | **371.1** (C32) | 64.5% | 81.5% |
| `tp2_r4_k4` | **2.223 s** | **4.190 s** | **3.218** | 346.8 (C16) | 65.9% | 74.2% |
| `tp4_r2_k0` | 3.616 s | 6.202 s | 2.372 | 307.5 (C32) | 52.2% | — |
| `tp8_r1_k0` | 3.122 s | 7.963 s | 1.997 | 233.8 (C32) | 29.0% | — |

- **Single-request progressive optimization** (fixed 1278×1250 visual locate + verify pair): `22.871 s` (TP2 Eager verbose, ITL `105.9 ms`) → `2.456 s` (TP2 Graph concise, ITL `35.5 ms`) → `1.418 s` (TP8 Graph + MTP concise, ITL `15.0 ms`).
- **Long-horizon multimodal trace profile** (OSWorld-V2 30-step task, avg 40.6k input tokens): **94.0% KV Prefix Cache hit rate**; Decode accounts for **83.5%** of E2E latency (`207.92 s / 249.07 s`), while disabling Thinking cuts cloud WAA task latency by **7.1×** (`283 s → 39.8 s`).

### 2. Diffusion / Omni Parallelism & `msprof` Communication Profiling
*Model: `Qwen-Image-2.1-Turbo` on `vLLM-Omni v0.34.0-a3` (BF16, eager, 8 denoising steps, hot engine P50).*

| Workload | Single-Die | Ulysses SP2 | Ulysses SP4 | TP2 |
|---|---:|---:|---:|---:|
| 1024×1024 Text-to-Image | 2.71 s | 1.87 s | **1.20 s** | — |
| 1536×1536 Text-to-Image | 7.23 s | 4.34 s | **2.65 s** | — |
| 2048×2048 Text-to-Image | 16.33 s | 9.25 s | **5.42 s** | 9.54 s |
| 1024×1024 Edit (1 / 2 / 4 refs) | 3.79 / 4.93 / 7.52 s | 2.82 / 3.74 / 6.07 s | **1.96 / 2.67 / 4.54 s** | — / — / 5.22 s |
| 2K Peak HBM / Die | 58.6 GiB | 59.4 GiB | 59.4 GiB | **50.4 GiB** |

- **SP vs TP trade-off**: Ulysses SP4 cuts 2K DiT denoising from `15.23 s → 3.97 s` (VAE fixed at approx. `0.97 s`) with **1,024 All-to-All ops/req** (`0.59–0.83 s` exposed non-overlapped communication via `msprof`); TP2 saves **approx. 9 GiB HBM/die** and beats SP2 by **14%** on 4-ref image editing.

### 3. Diffusion Graph Acceleration & Omni MCP Closed Loop
*Detailed writeup & patch: [Task 2 Report](docs/results/task2_omni_graph_and_mcp.md) · [`patches/zimage_dit_npu_graph.patch`](patches/zimage_dit_npu_graph.patch) · [Perfetto Trace](examples/omni_mcp_e2e/e2e_perfetto.json)*

- **`MiniMax H3-Image` VAE Decoder Tile Graph (8× A3, TP8 DiT/Encoder, 50-layer offload, 6 steps)**:
  - **4K (`4096×4096`)**: VAE Decoder `1.739 s → 1.008 s` (**1.73×**, `−0.731 s`), hot HTTP P50 `8.469 s → 7.701 s` (`−0.769 s`, ~9.1% E2E; Amdahl upper bound `1.258×`); **2K (`2048×2048`)**: VAE Decoder `0.389 s → 0.286 s` (**1.36×**). All 12 pairs are bit-exact (**MAE = 0, PSNR = ∞**).
- **Single-Card DiT `NPUGraph` Port & CANN Bug Fix (`Z-Image-Turbo`, 1× A3, 8 steps)**:
  - Solved **CANN `107025 / EE1017`** (MindIE FlashAttention auxiliary mask stream failing to rejoin capture stream before `capture_end`) via `CompilationConfig.aclgraph_only = True` in `NPUDenoiseGraphedForward._capture_graph` with `finally` restore ([patch](patches/zimage_dit_npu_graph.patch)). Bit-exact across 1K T2I, 1K edit, and 2K T2I (**MAE = 0, PSNR = ∞**).
  - **Profiler Observer Distortion**: Under `msprof`, Z-Image 1K kernel gap dropped `32.01% → 0.10%` (`24.41% → 0.00%` delayed submission), but `msprof` instrumentation slowed the 1K request (`2.405 s → 3.970 s`) and inflated Host gaps; with `msprof` OFF (10 formal hot runs), E2E gain is `1.0028×` on 1K (`2.373 → 2.367 s`) and `1.0037×` on 2K (`14.268 → 14.216 s`).
- **End-to-End Omni MCP + Windows VM Closed Loop (`Qwen-Image-2.1-Turbo` SP4, 4× A3)**:
  - Verified VLM planner → `omni_generate_image` (`6.111 s` tool / `1.437 s` server) → `omni_edit_image` (`16.847 s` tool / `10.562 s` server) → Windows Execution MCP inspection in MS Paint (host/VM SHA-256 identical) + unified Perfetto export.

![Omni MCP E2E Timeline](docs/assets/omni_mcp_e2e_timeline.png)

### 4. Multimodal Real-Trace Colocated vs PD Replay & WAA Harness A/B
*Detailed writeup & artifacts: [Task 3 Report](docs/results/task3_multimodal_replay_and_harness_ab.md) · [WAA Swimlane Sample](examples/waa_harness_ab/3b_swimlane.json)*

*8× Ascend A3, `Qwen3.8-27B BF16`, `FULL_DECODE_ONLY`, D `recompute_scheduler_enable=True`, 3 OSWorld-V2 traces across conc 1–16 (8,460/8,460 requests, 0 failures/timeouts/preemptions).*

| Conc=16 Config | Throughput | Client TTFT P95 | Engine ITL P99 | Client SSE ITL P95 | Engine >200 ms Stalls |
|---|---:|---:|---:|---:|---:|
| **`4×TP2` Colocated** | **`249–251 tok/s`** | **`3.9–4.0 s`** | `385–386 ms` | `307–321 ms` | Cross-req prefill interference |
| **`3P1D` (KV-aware PD)** | `122–137 tok/s` | `49.8–54.5 s` | `88–90 ms` (**−77.0%**) | `100–108 ms` (**−66.7%**) | **`0.00%`** |
| **`2P2D` (KV-aware PD)** | `121–130 tok/s` | `52.0–93.7 s` | **`66–68 ms` (−82.6%)** | **`81–84 ms` (−73.7%)** | **`0.00%`** |

- **Causal Mechanisms**: On colocated conc=16, overlapping another session's long-image request (≥1 MB, ≥60k tokens) prefill window amplifies >200 ms SSE stalls **3.3× (`5.4% → 18.0%–18.1%`)**. Conversely, under fixed 8 cards, P-side load-gap spillover bounces sessions off their sticky P, dropping P Prefix Cache hit rate (`93.7%–94.4% → 53.7%–76.4%`) and driving prefill recomputation + P queuing (`TTFT P95 49.8–93.7 s`).
- **5-Task WAA Harness Combined Optimization A/B (20 runs ABBA)**: Preserves **7/10 vs 7/10** independent diagnostic pass rate (official `5/10 → 6/10`) while cutting **median E2E latency by 33.0%** (`208.2 → 139.5 s`), **mean latency by 17.1%** (`194.6 → 161.4 s`), output tokens by **65.0%**, history summary blocking by **80.8%**, and action/wait by **18.9%**.

![Multimodal Colocated vs PD Capacity](docs/assets/3a_multimodal_colocated_vs_pd.png)

---

## Quick Start

### 1. Install Dependencies
```bash
pip install -r requirements.txt
pip install -r requirements-dev.txt
```

### 2. Run the Offline Timeline & Perfetto Export Demo (No VM / NPU Required)
```bash
python tools/import_timeline.py \
  examples/sample_timeline/requests.jsonl \
  examples/sample_timeline/tools.jsonl \
  --output /tmp/sample_timeline.html --no-open --overwrite
```
This outputs a standalone interactive HTML swimlane report, `.trace.json` (loadable in [Perfetto UI](https://ui.perfetto.dev/)), `.requests.json`, and a SHA-256 `.manifest.json`.

### 3. Run Unit Tests
```bash
python -m pytest tests/ --ignore=tests/test_live.py --ignore=tests/install_integration.py -q
```

### 4. Launch MCP Servers
```bash
# Windows Execution MCP
python server/server.py --config config/runtime.example.json

# Omni Image Generation & Editing MCP
python -m omni_tools.mcp_server --base-url http://127.0.0.1:8000 --model Qwen-Image-2.1-Turbo
```

---

## Repository Layout

| Directory | Purpose |
|---|---|
| `server/`, `runtime/`, `host/`, `routing/` | Windows VM & host execution MCP, Hyper-V transport, multi-agent lease mutex, pixel-diff adaptive wait |
| `omni_tools/` | OpenAI-compatible `vLLM-Omni` image generation/edit client & MCP server |
| `workbench/`, `tools/` | 4-layer timeline UI, self-hosted Prometheus/OTLP/Device correlation, Perfetto & Excel exporters, Grafana sync |
| `plugins/vllm_timing/` | Optional vLLM `OutputProcessor` timing plugin for per-token engine instrumentation |
| `infra_reports/` | GuideLLM HTML & AIPerf Dash report builders for multi-concurrency VLM sweeps |
| `benchmarks/` | WAA gated runner, trajectory diagnostics, and desktop micro-benchmarks |
| `examples/` | Sanitized sample JSONL logs, Perfetto traces, and WAA swimlane artifacts |
| `patches/` | Minimal upstream bugfix patches (e.g., `Z-Image-Turbo` DiT `NPUGraph` CANN fix) |
| `docs/` | Architecture notes, experiment plans, result reports (`docs/results/`), and charts |
| `tests/` | Automated unit test suite + GitHub Actions CI |
