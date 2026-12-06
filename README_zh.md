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

### 3. 待合入验证实验 *（执行方案见 `docs/experiment_plans/`）*
- **Task 2（[执行方案](docs/experiment_plans/task2_omni_graph_and_mcp.md)）**：MiniMax H3 VAE Tile Graph 实测（8× A3）、单卡 DiT `NPUGraph` 移植与 1K/2K 加速比（1× A3）、Qwen-Image-2.1 SP4 接入 Omni MCP 端到端 Perfetto 闭环（4× A3）。
- **Task 3（[执行方案](docs/experiment_plans/task3_multimodal_replay_and_harness_ab.md)）**：多模态真实 Trace 混排并发回放对比 `4×TP2` 混部与均衡 KV-aware PD 分离（开启 `recompute_scheduler_enable`，8× A3），及 5 题 WAA Harness 联合优化 A/B 对照。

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
