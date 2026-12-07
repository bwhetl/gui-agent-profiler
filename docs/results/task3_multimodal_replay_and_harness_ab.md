# Task 3 Results: Multimodal Colocated vs PD Replay & WAA Harness A/B

---

## 3A. Multimodal Real HTTP Trace Mixed Replay: Colocated vs KV-aware PD (8× Ascend A3)

- **Configuration**: `Qwen3.8-27B BF16`, `FULL_DECODE_ONLY` Graph Mode, D-side `recompute_scheduler_enable=True`, TP2 per instance (`4×TP2 Colocated`, `3P1D`, `2P2D`), 3 real OSWorld-V2 traces, concurrency `1 / 4 / 8 / 12 / 16` (ascending & descending order).
- **Scale & Reliability**: **8,460 / 8,460 requests succeeded** with **0 failures, 0 timeouts, and 0 recomputation preemptions**.

![Multimodal Colocated vs PD Capacity](../assets/3a_multimodal_colocated_vs_pd.png)

### Concurrency = 16 Comparison (All-Sessions-Online Window, Ascending / Descending)

| Deployment | Output Throughput | Client TTFT P95 | Engine ITL P99 | Client SSE ITL P95 | Engine >200 ms Stalls | Prefix Cache Hit |
|---|---:|---:|---:|---:|---:|---:|
| **`4×TP2` Colocated** | **`249–251 tok/s`** | **`3.9–4.0 s`** | `385–386 ms` | `307–321 ms` | >0 (cross-req prefill) | **`93.7%–94.4%`** |
| **`3P1D` (KV-aware PD)** | `122–137 tok/s` | `49.8–54.5 s` | `88–90 ms` (**−77.0%**) | `100–108 ms` (**−66.7%**) | **`0.00%`** | `53.7%–76.4%` (P) |
| **`2P2D` (KV-aware PD)** | `121–130 tok/s` | `52.0–93.7 s` | **`66–68 ms` (−82.6%)** | **`81–84 ms` (−73.7%)** | **`0.00%`** | Spillover drops P hit |

### Quantitative Causal Mechanisms

1. **Why Colocated Stalls Under Concurrency**: On the same `4×TP2` instance at conc=16, overlapping another session's long-image request (≥1 MB payload, ≥60k input tokens) prefill window amplifies >200 ms SSE ITL stalls by **3.3× (`5.4% → 18.0%–18.1%`)**. Colocated Engine ITL P99 begins climbing steeply from conc=8 (`180–191 ms`), and Client SSE ITL P95 hits its knee at conc=12 (`94–98 ms → 231–246 ms`).
2. **Why PD Trades TTFT & Throughput Under a Fixed 8-Card Budget**: `3P1D` and `2P2D` completely isolate Decode from Prefill interference (`0.00%` engine >200 ms stalls, **−77.0% to −82.6%** Engine ITL P99). However, under fixed 8 cards at conc=16, P-side load-gap spillover bounces active sessions off their sticky Prefill instance, dropping P-side Prefix Cache hit rate from `93.7%–94.4%` down to `53.7%–76.4%` and inducing prefill recomputation + P queuing (`TTFT P95 49.8–93.7 s`, ~50% lower aggregate throughput).

---

## 3B. 5-Task WAA Harness Combined Optimization A/B (20 Runs, ABBA Order)

- **Scope**: 5 desktop tasks across 5 applications (`Qwen3.8-Flash`, 300 s timeout cap, 20 ABBA runs total).
- **Combined Optimizations**: Dual-baseline pixel-diff adaptive wait, adjacent-step `frame_id` reuse, concise prompt/action protocol, and async history summary compression (`agent_execution_optimizations`).
- **Sample Timeline Artifact**: [`examples/waa_harness_ab/3b_swimlane.json`](../../examples/waa_harness_ab/3b_swimlane.json)

| Metric | Baseline (A) | Optimized (B) | Delta |
|---|---:|---:|---:|
| **Independent Diagnostic Pass Rate** | **7 / 10** | **7 / 10** | Preserved (caught 4 getter bugs + 1 false positive) |
| **Overall Mean Duration** | `194.6 s` | **`161.4 s`** | **−17.1%** |
| **Overall Median Duration** | `208.2 s` | **`139.5 s`** | **−33.0%** |
| **Mutually Passing Pairs Mean (6 pairs)** | `182.2 s` | **`141.1 s`** | **−22.6%** |
| **Output Tokens / Run** | `7,862` | **`2,749`** | **−65.0%** |
| **History Summary Blocking / Run** | `8.78 s` | **`1.69 s`** | **−80.8%** |
| **Action / Wait Phase / Run** | `27.85 s` | **`22.58 s`** | **−18.9%** |

- **Per-App Behavior**: 4 of 5 applications sped up by **26.5%–66.8%**; only `libreoffice_writer` exhibited a single stochastic retry outlier.
