# Task 2 Results: Diffusion Graph Acceleration & End-to-End Omni MCP Closed Loop

*Hardware: Ascend A3 NPU · Serving Stack: `vLLM-Omni v0.34.0-a3` & `CANN` · All timing deltas and accuracy checks verified after final patch.*

---

## 2.1 `MiniMax H3-Image` VAE Decoder Tile Graph A/B (8× A3)

- **Configuration**: 8× Ascend A3, TP8 DiT/Text Encoder, 50-layer CPU offload, 6 denoising steps, seed 42, no startup dummy warmup (`VAE Tile Graph` toggled off vs on).

| Resolution | Metric | Eager Baseline | VAE Tile Graph | Delta / Speedup |
|---|---|---:|---:|---:|
| **4K (`4096×4096`)** | VAE Decoder (hot P50) | `1.739 s` | **`1.008 s`** | **1.73× (`−0.731 s`)** |
| **4K (`4096×4096`)** | Hot HTTP E2E P50 | `8.469 s` | **`7.701 s`** | **`−0.769 s` (~9.1% E2E)** |
| **2K (`2048×2048`)** | VAE Decoder (hot P50) | `0.389 s` | **`0.286 s`** | **1.36× (`−0.103 s`)** |
| **2K (`2048×2048`)** | Hot HTTP E2E P50 | `2.864 s` | **`2.843 s`** | `−0.021 s` |

- **Amdahl Bound**: At 4K, VAE accounts for 20.5% of Eager HTTP latency (theoretical Amdahl upper bound `1.258×`); at 2K, VAE is only 13.6% (upper bound `1.157×`, DiT accounts for 74%).
- **Accuracy**: Across all 12 output pairs (4K & 2K), outputs are bit-exact (**MAE = 0, PSNR = ∞**).

---

## 2.2 Single-Card DiT `NPUGraph` Port & CANN Capture Bug Fix (`Z-Image-Turbo`, 1× A3)

- **Configuration**: 1× Ascend A3, `SP=1, TP=1`, BF16, 8 denoising steps, no offload / torch.compile.
- **Pre-port `msprof` Triage**:
  - `Qwen-Image-2.1-Turbo` (1K / 2K) is already compute-saturated (`msprof` kernel gap `0.10% / 0.02%`).
  - `Z-Image-Turbo` 1K showed a **`32.01%` kernel gap** (`24.41%` delayed host submission) under `msprof`.
- **Root-Cause CANN Bug & Minimal Patch**: [`patches/zimage_dit_npu_graph.patch`](../../patches/zimage_dit_npu_graph.patch)
  - Initial `NPUGraph` port failed during graph capture with **CANN `107025 / EE1017`**: MindIE FlashAttention's auxiliary mask stream failed to rejoin the primary capture stream before `capture_end`.
  - Fixed in `NPUDenoiseGraphedForward._capture_graph` by setting `CompilationConfig.aclgraph_only = True` during capture and restoring the prior flag in a `finally` block.
- **Accuracy**: 1K Text-to-Image, 1K single-reference editing, and 2K Text-to-Image are all bit-exact against Eager (**MAE = 0, PSNR = ∞**).
- **Profiler Observer Distortion Discovery (Measured `msprof` ON vs OFF)**:
  - With `msprof` ON, Z-Image 1K kernel gap dropped from `32.01% → 0.10%` (delayed submission `24.41% → 0.00%`).
  - With `msprof` OFF (10 formal hot runs per arm), E2E latency changed by `1.0028×` on 1K T2I (`2.373 s → 2.367 s`, `−6.5 ms`), `1.0025×` on 1K edit (`2.441 s → 2.435 s`), and `1.0037×` on 2K T2I (`14.268 s → 14.216 s`, `−52.6 ms`).
  - Root cause: `msprof` host/device instrumentation slowed the profiled 1K HTTP request from `2.405 s` down to `3.970 s`, inflating apparent Host dispatch gaps, whereas unprofiled single-card `Z-Image-Turbo` 1K (~273 ms/step) is already near compute-saturated.

---

## 2.3 End-to-End Omni MCP + Windows VM Closed Loop (`Qwen-Image-2.1-Turbo` SP4, 4× A3)

- Verified full closed loop: VLM planner generated prompt → `omni_generate_image` (blue ceramic cup, `6.111 s` tool / `1.437 s` server) → `omni_edit_image` (recolor to red ceramic cup, `16.847 s` tool / `10.562 s` server) → Windows Execution MCP opened and verified the edited image inside MS Paint (host vs VM SHA-256 identical) → exported unified Perfetto trace [`examples/omni_mcp_e2e/e2e_perfetto.json`](../../examples/omni_mcp_e2e/e2e_perfetto.json).

![Omni MCP E2E Timeline](../assets/omni_mcp_e2e_timeline.png)
