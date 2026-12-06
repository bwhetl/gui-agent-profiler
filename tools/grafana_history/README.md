# Grafana 历史推理实验分析

打开「模型推理 · 实验列表」，点击实验名称进入实际运行时段。左右两张请求图分别以输入 token 为横轴，点开下方明细中的序号可以缩小设备采样窗口。点击「全部实验」可返回比较吞吐、首输出 P95 和 TPOT P95。列表中的得分来自 OSWorld 评分文件。

## 导入一次运行

使用仓库的 Python 环境安装 `pip install "psycopg[binary]>=3.2,<4" "prometheus-client>=0.20,<1"`。准备一个 PostgreSQL 数据库，导入账号需要在目标 schema 建表及写入权限。用环境变量 `GA_HISTORY_DSN` 或 libpq 的 PG 环境变量配置连接。从仓库根目录执行，例如：

```text
python tools/grafana_history/import_run.py <DSH运行目录> --score <任务评分.json> --tp 2 --hardware "Ascend A3" --variant "精简输出" --die 2 --die 3 --dedicated
```

输入包括 run.json、result.json、infra.jsonl 和索引引用的采样文件。运行目录名用作实验 ID。一次导入在单个事务内替换同 ID 的历史记录。指定 `--die` 后只导入所选逻辑 die 的设备指标。原始截图、HTTP 请求正文和响应保留在采集目录。可用 `--trace` 登记回放数据集名称；回放实验采用同一输入格式时，可增加 `--copies`、`--speed`、`--concurrency`、`--cache`。仅有 HTTP 成功日志时无法还原设备或请求耗时。

## 连接 Grafana

1. 给 Grafana 配置单独的 PostgreSQL 只读登录账号，授予目标 schema 的 USAGE 及四张表和 ga_requests 视图的 SELECT 权限。导入账号和展示账号分别配置。
2. 运行 `python tools/grafana_history/dashboards.py <看板目录>` 生成两份 Grafana dashboard JSON。
3. 把本目录 `provisioning` 下的两份 YAML 分别放入 Grafana provisioning 的 datasources 和 dashboards 目录。为 Grafana 进程配置 `GA_PG_ADDRESS`（主机:端口）、`GA_PG_DATABASE`、`GA_PG_READER`、`GA_PG_PASSWORD`、`GA_PG_SSLMODE` 和 `GA_HISTORY_DASHBOARDS`（上一步的绝对目录）。本机回环可用 sslmode=disable，跨主机按实际证书配置。
4. 启动 Grafana，打开 `/d/ga-inference-history/history`。以后新增实验只需运行导入命令并刷新列表。

## 统计口径

- 图中的 decode、prefill 来自 vLLM 直方图累计和的差分。显式指定独占实例后，按请求完成顺序与单引擎采样窗口关联，仅在全程完成数一致、窗口内恰好完成一个请求、生成 token 数一致时填写。多完成窗口、未关联窗口留空。TPOT 为 decode 秒数 × 1000 / (输出 token − 1)。
- 全程吞吐使用全部输出 token 除以实验墙钟时间。首输出 P95 使用主请求的客户端 first_output。TPOT P95 使用已关联且输出大于一个 token 的主请求；表中附有效样本数。
- ga_point 保存工作台解析器读出的有限数值样本，ga_series 保存名称和标签。原始采样频率保留，服务端与设备均按采样时间显示。设备指标缺失时图中显示无数据。
