# GUI-Agent Profiler（`gui-agent-profiler`）

[English README](README.md)

**面向多模态 GUI-Agent 的全链路执行、跨层可观测与推理性能基准平台**——整合 Windows 纯执行 MCP、Omni/Diffusion 图像工具 MCP、四层融合 Perfetto 耗时剖析工作台，以及 Ascend NPU（`vLLM-Ascend` / `vLLM-Omni`）上的 VLM 与 Diffusion 推理基准套件。

---

## 系统架构

```mermaid
flowchart LR
    A["多模态 Agent<br/>(规划大脑 / Harness)"] -->|MCP stdio| W["Windows 纯执行 MCP<br/>(server/ · runtime/ · host/)"]
    A -->|MCP stdio| O["Omni 图像工具 MCP<br/>(omni_tools/)"]
    W -->|双基准像素差分自适应等待<br/>ROI 监测与 frame_id 复用| VM["Windows 虚拟机 / 宿主机<br/>(Hyper-V · Win32)"]
    O -->|落盘 PNG 与轻量回执| D["vLLM-Omni Diffusion<br/>(SP / TP / NPUGraph)"]
    A -->|HTTP 分段 / OTLP| OBS["四层跨栈观测台<br/>(workbench/ · plugins/vllm_timing/)"]
    S["vLLM-Ascend 推理服务<br/>(Prometheus · Device Exporter)"] --> OBS
    OBS -->|交互式泳道与导出| OUT["离线 HTML · Perfetto .trace.json<br/>Excel · GuideLLM / AIPerf"]
    BENCH["基准评测与报告套件<br/>(benchmarks/ · infra_reports/)"] --> OBS
```

---

## 核心特性

1. **Windows 纯执行 MCP（`server/`、`runtime/`、`host/`、`routing/`）**
   - 支持隔离 Hyper-V 虚拟机与本机前台双后端，提供多 Agent 设备租约互斥（`vm_lease.py`）与连接自愈。
   - **双基准像素差分自适应回图**：同时对比动作前基线（判变化）与相邻采样帧（判连续 110 ms 静止），配合 ROI 原分辨率监测与邻步 `frame_id` 零重复复用，消除固定等待与重复截图传输。
2. **四层跨栈可观测与耗时剖析（`workbench/`、`plugins/vllm_timing/`、`tools/`）**
   - 四档低侵入采集（`config/infra_levels.json`：`off` / `basic` / `service` / `detail`）：串联客户端 HTTP 分段、vLLM Prometheus 直方图差分、Ascend Device Exporter、OpenTelemetry OTLP Span 及可选的 vLLM `OutputProcessor` 引擎输出插件（`plugins/vllm_timing/`）。
   - 提供交互式泳道界面与无依赖离线导入器（`tools/import_timeline.py`），一键导出 **Perfetto Trace**、独立 HTML、带服务端增量表的 Excel（`workbench/timing_export.py`）与 Grafana 历史实验看板（`tools/grafana_history/`）。
3. **多模态并发容量基准与 Omni 工具化（`infra_reports/`、`benchmarks/`、`omni_tools/`）**
   - 集成 **GuideLLM 与 AIPerf 报告生成**（`infra_reports/`），支持 KV Prefix Cache 命中率、MTP 接受率、AICore 利用率与 HBM 占用的多并发对比分析。
   - 提供 **WAA 续跑审核与原始轨迹诊断套件**（`benchmarks/waa/`），分离模型推理失误、工具回执歧义与官方评分器异常。
   - 提供 **`omni_tools/` MCP**：对接 `vLLM-Omni` 文生图与多参考图编辑接口，图像直接落盘、仅回传紧凑元数据，避免 MB 级 Base64 撑爆对话上下文。

---

## 已验证基准结果

### 1. VLM 多并发 × TP × MTP 帕累托测试（8 卡 Ascend A3 预算）
*模型：`Qwen3.8-27B BF16`，图模式（`FULL_DECODE_ONLY`），关闭 Thinking，32 条真实多模态轨迹回放（42 组正式对照、2,688 条请求）。*

| 配置 | 单并发 P95 | 并发 8 P95 | 并发 8 吞吐 | 峰值输出吞吐 | AICore 均值利用率 | MTP 接受率 |
|---|---:|---:|---:|---:|---:|---:|
| `tp2_r4_k0` | 5.465 s | 6.454 s | 2.067 req/s | 319.6 tok/s (C32) | 57.3% | — |
| `tp2_r4_k1` | 3.549 s | 6.994 s | 2.264 req/s | 297.3 tok/s (C32) | 60.9% | 94.0% |
| `tp2_r4_k2` | 2.710 s | 4.701 s | 2.905 req/s | 322.7 tok/s (C16) | **79.4%** | 88.0% |
| `tp2_r4_k3` | 2.406 s | 4.506 s | 3.163 req/s | **371.1** tok/s (C32) | 64.5% | 81.5% |
| `tp2_r4_k4` | **2.223 s** | **4.190 s** | **3.218** req/s | 346.8 tok/s (C16) | 65.9% | 74.2% |
| `tp4_r2_k0` | 3.616 s | 6.202 s | 2.372 req/s | 307.5 tok/s (C32) | 52.2% | — |
| `tp8_r1_k0` | 3.122 s | 7.963 s | 1.997 req/s | 233.8 tok/s (C32) | 29.0% | — |

- **单请求逐级拆解**（固定 1278×1250 视觉定位+核验两步）：由 `22.871 s`（TP2 Eager 冗长输出，ITL `105.9 ms`）→ `2.456 s`（TP2 图模式+精简协议，ITL `35.5 ms`）→ `1.418 s`（TP8 图模式+MTP，ITL `15.0 ms`）。
- **长程多模态上下文画像**（OSWorld-V2 30 轮任务，均值 40.6k 输入 token）：**多模态 Prefix Cache 命中率 94.0%**，Decode 占端到端耗时 **83.5%**（`207.92 s / 249.07 s`）；关闭云端模型 Thinking 后同 WAA 任务由 `283 s` 降至 `39.8 s`（**7.1× 提速**）。

### 2. Diffusion / Omni 并行策略与 `msprof` 通信剖析
*模型：`Qwen-Image-2.1-Turbo`（`vLLM-Omni v0.34.0-a3`，BF16，eager，8 步去噪，热态引擎 P50）。*

| 用例 | 单 die | Ulysses SP2 | Ulysses SP4 | TP2 |
|---|---:|---:|---:|---:|
| 1024×1024 文生图 | 2.71 s | 1.87 s | **1.20 s** | — |
| 1536×1536 文生图 | 7.23 s | 4.34 s | **2.65 s** | — |
| 2048×2048 文生图 | 16.33 s | 9.25 s | **5.42 s** | 9.54 s |
| 1024×1024 编辑（1 / 2 / 4 参考图） | 3.79 / 4.93 / 7.52 s | 2.82 / 3.74 / 6.07 s | **1.96 / 2.67 / 4.54 s** | — / — / 5.22 s |
| 2K 每 die 峰值 HBM | 58.6 GiB | 59.4 GiB | 59.4 GiB | **50.4 GiB** |

- **SP vs TP 选型洞察**：Ulysses SP4 将 2K DiT 去噪从 `15.23 s` 降至 `3.97 s`（VAE 解码固定约 `0.97 s`），`msprof` 导出测得单次 2K 请求 **1,024 次 All-to-All** 的未重叠暴露通信为 `0.59–0.83 s`；TP2 每 die 省约 **9 GiB HBM** 且在 4 参考图编辑反超 SP2 快 **14%**。

### 3. Diffusion 图加速与端到端 Omni MCP 闭环
*详情报告与补丁：[Task 2 实验报告](docs/results/task2_omni_graph_and_mcp.md) · [`patches/zimage_dit_npu_graph.patch`](patches/zimage_dit_npu_graph.patch) · [Perfetto Trace](examples/omni_mcp_e2e/e2e_perfetto.json)*

- **`MiniMax H3-Image` VAE Decoder Tile Graph（8× A3，TP8 DiT/Encoder，50 层 offload，6 步）**：
  - **4K（`4096×4096`）**：VAE 解码由 `1.739 s → 1.008 s`（**1.73× 提速**，`−0.731 s`），热态 HTTP P50 由 `8.469 s → 7.701 s`（`−0.769 s`，约 9.1% E2E 收益，Amdahl 上界 `1.258×`）；**2K（`2048×2048`）**：VAE 解码由 `0.389 s → 0.286 s`（**1.36×**）。12 组对比输出全部 bit-exact（**MAE = 0，PSNR = ∞**）。
- **单卡 DiT `NPUGraph` 移植、CANN 捕图修复与观测失真定位（`Z-Image-Turbo`，1× A3，8 步）**：
  - 定位并修复 MindIE FlashAttention 辅助 mask 流未在 `capture_end` 前汇合引发的 **CANN `107025 / EE1017`** 捕图失败：在 `NPUDenoiseGraphedForward._capture_graph` 期间切换 `CompilationConfig.aclgraph_only = True` 并在 `finally` 恢复（[最小补丁](patches/zimage_dit_npu_graph.patch)），1K 文生图、1K 参考图编辑与 2K 文生图均实现 bit-exact（**MAE = 0，PSNR = ∞**）。
  - **Profiler 观测失真发现**：开启 `msprof` 时 Z-Image 1K 空泡由 `32.01% → 0.10%`（延迟下发 `24.41% → 0.00%`），但采数自身将 1K 请求拖慢至 `3.970 s`（非采数 `2.405 s`）并放大了 Host 下发空泡；关闭 `msprof` 进行 10 轮热态基准测试后，1K 端到端收益为 `1.0028×`（`2.373 → 2.367 s`）、2K 为 `1.0037×`（`14.268 → 14.216 s`），证明未插桩下单卡已接近算力饱和。
- **端到端 Omni MCP + Windows VM 闭环（`Qwen-Image-2.1-Turbo` SP4，4× A3）**：串联 VLM 规划 → `omni_generate_image`（`6.111 s` tool / `1.437 s` server）→ `omni_edit_image`（`16.847 s` tool / `10.562 s` server）→ Windows 执行 MCP 在画图打开与 SHA-256 校验，并导出一体化 Perfetto Trace。

![Omni MCP E2E 时间线](docs/assets/omni_mcp_e2e_timeline.png)

### 4. 多模态真实 Trace 混部 vs PD 回放与 WAA Harness A/B
*详情报告与样本：[Task 3 实验报告](docs/results/task3_multimodal_replay_and_harness_ab.md) · [WAA 泳道样本](examples/waa_harness_ab/3b_swimlane.json)*

*8× Ascend A3，`Qwen3.8-27B BF16`，`FULL_DECODE_ONLY`，D 侧开启 `recompute_scheduler_enable=True`，3 条 OSWorld-V2 轨迹在并发 1–16 正倒序回放（8,460/8,460 零失败、零超时、零抢占）。*

| 并发 16 架构（全在线窗口） | 输出吞吐 | 客户端 TTFT P95 | 引擎 ITL P99 | 客户端 SSE P95 | 引擎 >200 ms 卡顿 |
|---|---:|---:|---:|---:|---:|
| **`4×TP2` 混部** | **`249–251 tok/s`** | **`3.9–4.0 s`** | `385–386 ms` | `307–321 ms` | 跨请求 Prefill 干扰 |
| **`3P1D`（KV-aware PD）** | `122–137 tok/s` | `49.8–54.5 s` | `88–90 ms`（**−77.0%**） | `100–108 ms`（**−66.7%**） | **`0.00%`** |
| **`2P2D`（KV-aware PD）** | `121–130 tok/s` | `52.0–93.7 s` | **`66–68 ms`（−82.6%）** | **`81–84 ms`（−73.7%）** | **`0.00%`** |

- **定量因果边界**：混部并发 16 下同实例叠加大图像请求（≥1 MB、≥60k tokens）Prefill 窗口时，>200 ms SSE 卡顿放大 **3.3 倍（`5.4% → 18.0%–18.1%`）**；而固定 8 卡下 PD 的 P 侧负载均衡溢出会把长会话打散到非粘性 P 实例，导致 P 侧 Prefix Cache 命中率从 `93.7%–94.4%` 跌至 `53.7%–76.4%`，引发 Prefill 重算与 P 队列积压（`TTFT P95 49.8–93.7 s`）。
- **5 题 WAA Harness 联合优化 A/B（20 轮 ABBA）**：独立诊断通过率保持 **7/10 vs 7/10**（官方 `5/10 → 6/10`），端到端 **中位耗时降低 33.0%**（`208.2 → 139.5 s`）、**均值降低 17.1%**（`194.6 → 161.4 s`）、输出 token 减少 **65.0%**、摘要阻塞降低 **80.8%**、动作/等待耗时降低 **18.9%**。

![多模态混部 vs PD 容量对比](docs/assets/3a_multimodal_colocated_vs_pd.png)

---

## 快速开始

```bash
# 1. 安装依赖
pip install -r requirements.txt
pip install -r requirements-dev.txt

# 2. 运行离线时间线与 Perfetto 导出 Demo（无需 VM 或 NPU）
python tools/import_timeline.py \
  examples/sample_timeline/requests.jsonl \
  examples/sample_timeline/tools.jsonl \
  --output /tmp/sample_timeline.html --no-open --overwrite

# 3. 运行单元测试
python -m pytest tests/ --ignore=tests/test_live.py --ignore=tests/install_integration.py -q
```
