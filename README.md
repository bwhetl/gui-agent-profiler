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

- **SP vs TP trade-off**: Ulysses SP4 cuts 2K DiT denoising from `15.23 s → 3.97 s` (VAE fixed at `~0.97 s`) with **1,024 All-to-All ops/req** (`0.59–0.83 s` exposed non-overlapped communication via `msprof`); TP2 saves **~9 GiB HBM/die** and beats SP2 by **14%** on 4-ref image editing.

### 3. Upcoming Benchmarks *(In Progress — Plans in `docs/experiment_plans/`)*
- **Task 2 ([Plan](docs/experiment_plans/task2_omni_graph_and_mcp.md))**: MiniMax H3-Image VAE Tile Graph A/B (8× A3), single-card DiT `NPUGraph` port from `decode_graph.py` (`1024×1024` vs `2048×2048`, 1× A3), and Qwen-Image-2.1 SP4 end-to-end Omni MCP Perfetto trace (4× A3).
- **Task 3 ([Plan](docs/experiment_plans/task3_multimodal_replay_and_harness_ab.md))**: Mixed multimodal real HTTP trace replay comparing `4×TP2` colocated vs load-balanced KV-aware PD (`recompute_scheduler_enable=True`, 8× A3), and 5-task WAA Harness combined optimization A/B.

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
| `examples/` | Sanitized sample JSONL logs for offline timeline & Perfetto export |
| `tests/` | Automated unit test suite + GitHub Actions CI |
