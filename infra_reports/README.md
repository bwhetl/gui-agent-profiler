# vLLM Inference Report Builders (GuideLLM & AIPerf)

Generate interactive HTML reports (GuideLLM) and multi-run Dash visualizations (AIPerf) from recorded vLLM HTTP replay runs.

GuideLLM 是本地独立 HTML 报告，位于 `results/multiuser_20261102/展示方案对比/GuideLLM.html`。上方切换同并发配置对比、单配置并发扫描和补充实验；页内保留上游的指标卡、图表、表格、页签和悬浮提示。

AIPerf 是本地原生 Dash 分析器，地址为 <http://127.0.0.1:18781/>。点击左上角菜单可筛选实验组；点击图中的实验点查看配置，再点 **View Single-Run Plots**，在新标签页查看该组真实请求的延迟、TPOT和时间线。每张图的齿轮可调整指标、统计量和分组，眼睛按钮隐藏图表，箭头切换图表大小。上方可切换实验范围，并按需展开缓存、MTP及NPU采样。

关闭启动窗口或浏览器后，AIPerf服务继续运行；再次启动会复用服务。独立使用 `pythonw.exe`，不依赖GA后台，也不连接模型服务器。服务日志为报告目录中的 `AIPerf服务.log`。本轮使用全部已有记录，没有重新占用NPU。

## 数据范围与口径

默认比较七种部署配置、六个并发档位，共42组、2688请求。有效展示数据共99组、7201请求，另外分别保留复测、到达负载、模拟用户、分发策略、采样开关、缓存诊断、客户端重放和设备Profiler实验。预热及旧客户端失效阶段不进入配置比较，排除清单见报告目录的 `数据导入验收.json`；原始文件不改动。

数据为本项目的历史HTTP回放记录，经适配后进入上游展示，不声称由GuideLLM或AIPerf重新采集。TTFT使用服务HTTP入口至首token；TPOT使用首token至末token时间除以输出token数减一，显示其逐请求分布，不构造流式逐token ITL。GuideLLM另展示E2E/输出token，名称与TPOT分开。少于1000条请求不展示P99。媒体缓存是预处理缓存指标；格式有效率不代表GUI任务准确率。NPU指标来自当时周期采样，每卡吞吐按固定8卡预算折算。

## 上游代码与复用边界

GuideLLM固定为 `vllm-project/guidellm@2aeb2fbdd80e0b08d45dd318a9152737751b2a40`。保留原始HTML、CSS和JS；`guide_renderer.py`从相同版本提取7个独立渲染函数，只改变资源读取位置。`build.py`负责导入数据、增加实验范围导航与指标明细，并明确改名TPOT和E2E/token、缩短图表轴标签。没有安装或运行GuideLLM压测引擎。其Apache-2.0许可证保留在 `upstream/guidellm/LICENSE`。

AIPerf固定为 `ai-dynamo/aiperf@6b565f4e4872755087c13285ba43dd0695c12b8a`，版本0.13.0，安装在独立的 `.venv_infra_reports`。直接使用上游DataLoader、DashboardBuilder、PlotGenerator及回调，不另画一个相似外观。`server.py`提供实验范围导航、本地CSS与路径适配，并移除上游独立的显隐CSS回调，统一通过图表状态控制隐藏和恢复，避免主题切换时误隐藏；`aiperf_plots.yaml`固定默认图表、坐标和分组。上游源码归档及版本清单位于 `upstream/`，不修改site-packages。Bootstrap 5.3.6 CSS也保存在本地，页面不需要CDN。

这次的固定布局和交互可以继续修改、保留。新数据的接入在 `data.py` 中处理，前端资源和默认图表配置继续复用。本适配器当前针对本项目 `remote/<配置>/<阶段>/requests.jsonl + summary.json + workload.json` 格式；其他vLLM压测格式需要明确字段映射。

重新生成：在仓库根目录执行 `python -X utf8 infra_reports/build.py --source <实验目录> --output <成品目录>`；AIPerf 服务支持 `--output <成品目录> --port <端口>`。

重建独立环境时，在 `infra_reports/` 目录安装锁定依赖 `pip install -r infra_reports/requirements-lock.txt`。无需重新部署模型。
