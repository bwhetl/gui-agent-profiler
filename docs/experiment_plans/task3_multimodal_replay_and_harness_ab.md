# Experiment Plan: Task 3 — Multimodal Trace Concurrent Replay (3A) & Harness A/B (3B)

## Hardware Allocation
- **Subtask 3A (Multimodal Trace Colocated vs PD Separation Crossover)**: **8 Ascend A3 NPUs**
- **Subtask 3B (5-Task WAA Harness Combined Optimization A/B)**: **0 extra NPUs** (using API backend) or **2 Ascend A3 NPUs** (local Qwen3.8-27B TP2) + **1 Windows VM**

---

## Subtask 3A: Mixed Multimodal Real HTTP Trace Replay — Colocated vs PD Separation (8 × A3)

### Mandatory Pre-Checks (Avoiding Prior Experimental Confounds)
1. **Model & Engine**: `Qwen3.8-27B BF16`, vLLM `0.30.0` / vLLM-Ascend `0.30.0rc2`, MTP disabled, Graph Mode enabled;
2. **Enable Hybrid PD Recomputation Semantics**: All PD Decode instances must enable `additional_config.scheduler_config.recompute_scheduler_enable: True` so PD last-token recomputation executes inside the `FULL` Decode graph rather than falling back to `PIECEWISE`;
3. **Load-Balanced Prefix Routing on P**: Do not use unbalanced default P scoring; use **Session/Prefix-affinity routing with load-gap protection**, and verify per-instance request counts and prefill token balance in the final report.

### Workload Construction
- Select **2–3 recorded real multimodal OSWorld-V2 HTTP traces** of varying lengths and image counts (including full raw bodies and realistic inter-turn tool delays) from `<runs_dir>`;
- Use **staggered virtual user starts** so concurrent sessions do not hit the server at the exact same millisecond;
- Apply a distinct per-session prefix/salt across concurrent virtual users (while preserving real multi-turn multimodal Prefix Cache reuse within each user session).

### Topology & Concurrency Matrix (Fixed 8 × A3 Budget, All Instances TP2)
1. **Colocated**: `4 × TP2`
2. **PD 3P1D**: `3 × TP2 P + 1 × TP2 D`
3. **PD 2P2D**: `2 × TP2 P + 2 × TP2 D` (recommended especially if 3P1D saturates D)

Sweep virtual concurrency: **`1 / 4 / 8 / 12 / 16`** (extend to `20 / 24` if knee not yet reached; include reverse-order repeat).

### Required Metrics
- Latency: **TTFT P50/P95**, **ITL (engine + client) P50/P95**, **E2E P50/P95**;
- Throughput & stability: **completed req/s**, **output tok/s**, **failures/timeouts**, **`num_preemptions_total`**;
- Attribution: **multimodal Prefix Cache hit rate**, **per-P/D request distribution & KV peak usage**, **NPU AICore utilization**.

---

## Subtask 3B: 5-Task WAA Harness Combined Optimization A/B (Windows VM)

### Task Set & Design
- Select **5 deterministic WAA tasks** (`benchmarks/waa/`) of moderate duration (1–5 min per run) spanning Notepad/Explorer, LibreOffice Writer/Calc, and browser/settings;
- Fix the same VLM backend across both arms and run **2–3 ABBA-ordered repeats per task** with clean VM snapshot resets.

### Arms
- **Baseline**: fixed `2.5 s` post-action wait + serial history image summarization (when payload limit triggers) + default Thinking enabled & verbose receipts;
- **Optimized**: dual-baseline pixel-diff + ROI adaptive waiting + adjacent `frame_id` reuse + parallel non-blocking history summarization + Thinking disabled (`enable_thinking: false`) + concise structured receipts (**do not aggressively truncate planner reasoning text**).

### Required Metrics
- Per-task & aggregate **official WAA score** and **independent diagnostic score**;
- **Wall-clock duration** (mean, median, % reduction);
- **4-layer breakdown**: model main request time / history summary blocking time / action execution & wait time / step count & output tokens;
- Save at least 1 paired Baseline vs Optimized timeline for side-by-side comparison.

## Required Artifacts (`<runs_dir>/task3-multimodal-ab/`)
- `3a_summary.md`, `3a_metrics.json`, `3b_summary.md`, `3b_metrics.json`, and manifest of raw `events.jsonl` / metrics snapshots.
