# Experiment Plan: Task 2 — vLLM-Omni Graph Capture (VAE & DiT NPUGraph) & Omni MCP Closed Loop

## Hardware Allocation
- **Subtask 2.1 (MiniMax H3 VAE Tile Graph A/B)**: **8 Ascend A3 NPUs**
- **Subtask 2.2 (Single-Card DiT `NPUGraph` Port & 1K/2K Speedup)**: **1 Ascend A3 NPU**
- **Subtask 2.3 (Qwen-Image-2.1-Turbo SP4 via Omni MCP End-to-End Trace)**: **4 Ascend A3 NPUs + 1 Windows VM**

> Recommended execution order: run **2.2 Phase A** (1-card `msprof` Host launch gap check) and **2.1** (8-card H3 VAE Graph) in parallel first, proceed to **2.2 Phase B** (`NPUGraph` port) once Host gaps are confirmed, and conclude with **2.3** (4-card SP4 + MCP end-to-end Perfetto capture).

---

## Subtask 2.1: MiniMax H3-Image VAE Decoder Tile Graph A/B (8 × A3)

### Fixed Controls
- Image & weights: `vLLM-Omni v0.34.0-a3` and verified weights under `<weights_dir>` (SHA-256 checked);
- Model config: MiniMax H3-Image (33B DiT + Qwen3-VL encoder + layered offload), keeping the validated 8-card parallel topology;
- Parameters: 6 denoising steps, `guidance_scale` omitted (CFG-distilled single-branch mode), VAE encoder kept on native FP32, 2 fixed prompts with fixed `seed`;
- Resolutions: `2048×2048` and `4096×4096`.

### Arms
- **Eager**: `--enforce-eager` (VAE Decoder Tile Graph disabled);
- **VAE Graph**: native Ascend VAE Decoder Tile Graph enabled (all else identical).

### Measurements
For each resolution, run **1 cold request + 5 hot requests** (never mix cold capture into hot medians):
1. Cold-start first-request latency (including graph capture);
2. Hot P50 stage breakdown: **Condition Encoder / 6-step DiT Denoising / Pure VAE Decoder / End-to-End Engine & HTTP**;
3. Pixel consistency under identical prompt and seed: **MAE and PSNR** between Eager and VAE Graph outputs.

---

## Subtask 2.2: Single-Card DiT `NPUGraph` Port & Speedup (1 × A3)

### Scope Boundary
- **Single card only (`SP=1, TP=1`, no CPU offload, `torch.compile` off)**. Do not attempt SP/TP collective graph capture or H3 offload capture in this subtask.

### Phase A: Pre-Port `msprof` Diagnosis
1. Run single-card eager inference on **Qwen-Image-2.1-Turbo** and **Z-Image-Turbo** at `1024×1024` (8 steps) and `2048×2048` (8 steps);
2. Export SQLite via `msprof --export=on --type=db` and compute per-DiT-step **device compute time, inter-kernel Host launch gap %, and step duration**;
3. Proceed to Phase B when significant Host launch overhead (e.g. >10% at 1K) is confirmed.

### Phase B: Port CUDA DiT Graph to `torch.npu.NPUGraph`
- Reference upstream files in `vLLM-Omni v0.34.0`:
  - `vllm_omni/diffusion/models/qwen_image_21/decode_graph.py` (handles cross-step static prefix KV buffers, weakref ownership, and layout keys; gated on CUDA)
  - `vllm_omni/diffusion/graph.py` (generic single-step graph runner)
  - `vllm_omni/platforms/npu/graph_tools.py` (`torch.npu.NPUGraph` + `get_global_graph_pool()` pattern)
- Porting steps (in an isolated patch/container):
  - Replace CUDA device guards and `torch.cuda.CUDAGraph` with `torch.npu.NPUGraph`, removing host-device syncs (`.item()`, `.cpu()`, dynamic scalar branches) inside captured regions;
  - Benchmark `1024×1024` T2I, `1024×1024` single-ref edit, and `2048×2048` T2I (1 cold capture + 10 hot runs each);
  - Report: **cold capture overhead, hot step 0, hot decode steps 1..N median, total DiT time, E2E P50, `msprof` Host-gap reduction, and pixel MAE/PSNR**; save `dit_npu_graph.patch`.

---

## Subtask 2.3: Qwen-Image-2.1-Turbo (SP4) via Omni MCP Closed Loop (4 × A3 + Windows VM)

1. Serve `Qwen-Image-2.1-Turbo` (`Ulysses SP4`, BF16, 8 steps) on 4 A3 NPUs and warm up both `1024×1024` and `2048×2048`;
2. Connect `omni_tools.mcp_server` (`omni_generate_image`, `omni_edit_image` — disk-backed PNG output, compact JSON receipt without Base64 bloat);
3. Run 1 full cross-modal task: **VLM planner → `omni_generate_image` (1K) → `omni_edit_image` → Windows Execution MCP opens/inspects result in VM**;
4. Export unified 4-layer timeline (`e2e_timeline.html`), Perfetto trace (`e2e_perfetto.json`), and stage breakdown table (VLM planning / Omni generation & edit / disk transfer / Windows MCP execution).

## Required Artifacts (`<runs_dir>/task2-omni-graph-mcp/`)
- `summary.md`, `metrics.json`, `dit_npu_graph.patch` (Phase B), `e2e_timeline.html`, `e2e_perfetto.json`.
