# WAA 续跑审核

通过 Agent Harness 和 Windows 执行 MCP 运行 WAA（Windows Agent Arena）。首批复用已验证的记事本建文档、词频统计和 Writer 字体三题，以及各自的官方评分函数。执行入口支持兼容 OpenAI 接口的云端 API 与自部署模型，默认关闭 thinking。

## 启动

在仓库根目录使用已安装依赖的 Python 环境执行。需提前准备对应的 WAA 任务环境和本机运行资料。审核使用独立的 CLI reviewer，也可以用 `--reviewer` 明确指定。地址填虚拟机能够访问的宿主机 Hyper-V 网卡地址。

```text
python -B -X utf8 benchmarks/waa/run.py --dsh-root <AGENT_HOME> --address <宿主地址> --task draft --provider tencent
```

`--task` 和 `--provider` 可以重复传入。任务名为 `draft`、`count`、`writer-font`。模型入口为 `bailian`、`volcano`、`tencent`、`selfhosted`。本地模型需要传入已经验收且当前在线的 `--deployment` 文件。`--output` 可指定本轮输出目录。每局使用独立的来宾 scratch 目录。

## 审核和收卷

| 阈值 | 时间 | Agent 决策步 | 行为 |
|---|---:|---:|---|
| 第一次审核 | 8 分钟 | 40 | 允许继续已有进展或验证有依据的新路线 |
| 第二次审核 | 14 分钟 | 70 | 要求出现新的具体进展或可观察的收尾动作 |
| 硬截止 | 22 分钟 | 110 | 停止执行并按截止时已保存的文件评分 |

每档由先到的时间或步数触发。两次软审核均在步之间进行。循环检测可以提前消耗下一次审核机会。连续三次出现相同的短序列，且动作和对应的窗口、画面指纹均重复，才触发循环审核。审核输入包括原任务、最近 15 步、最近截图和只读落盘摘要。审核结论保存在 runner，执行 agent 在同一会话里接续。

硬截止由宿主 runner 执行，审核等待包含在整局时间里。单次审核最多 20 秒，失败或超时默认放行。模型请求使用最长 120 秒的超时，且受剩余全局时间约束。终止后路由拒绝新的 GUI 输入，runner 关闭本局进程树。最终评分沿用 WAA 评分函数。审核用时和理由单独留档。

默认 `--mode enforce` 会执行收卷判定。`--mode shadow` 只记录审核结果，执行 agent 可继续至硬截止或自然结束。`--limits 480/40,840/70,1320/110` 可设置试验用的三组秒数和步数。现有来宾取证进程有 25 分钟寿命，覆盖范围内的硬截止参数最高为 1400 秒。

## 轨迹回放和回归测试

回放会逐步读取历史 `events.jsonl`，审核只能看到指定决策步及此前的证据。可传一个或两个 `--step`。截图从指定的 GA 留档目录读取。

```text
python -B -X utf8 benchmarks/waa/replay.py <历史局目录> --frames <GA/data/runs> --reviewer <codex.exe> --output <回放输出> --step 9 --step 16
python -B -X utf8 -m unittest discover -s benchmarks/waa -v
```

代码和测试同在 `benchmarks/waa/`。每局的输出包括 `gate.jsonl`、`run.json`、审核证据与判定、起止截图、落盘文件及 `score.json`。既有运行目录仍提供任务准备、评分及模型 trace。当前决策门按兼容的 Agent 决策循环接入，检测到不同循环结构会终止启动。

## 官方清单批次

`full_run.py` 从固定 WAA 源码读取 `test_all.json` 的 154 道 normal 任务，默认分别运行百炼、火山、腾讯。`official_task.py` 使用官方 setup、getter 和评分函数。`native_server.py` 供配置好的 Windows 来宾加载官方服务。在现有虚拟机运行需准备 WAA 用户目录映射、来宾 WAA 服务、对应应用、浏览器 CDP，以及宿主的官方评分 Python 环境。`--snapshot` 指定每局的同一基线环境，虚拟机在末局收卷后保留当时状态。

```text
python -B -X utf8 benchmarks/waa/full_run.py --dsh-root <AGENT_HOME> --official-python <WAA评分Python> --guest-ip <VM地址> --output <结果目录> --vm-name <虚拟机名> --snapshot <起始检查点>
```

每个任务、每个模型各有独立记录。setup、模型运行、评分日志和错误按尝试留存。重复运行同一结果目录时跳过已经写入 `score.json` 的局。可用 `--category`、`--task-id` 和 `--provider` 单独复跑环境失败的局。

在输出目录建立空文件 `pause-after-current` 可请求当局评分落盘后暂停。续跑、复测等多个进程可用 `--pause-file` 指向同一个标记。恢复时移除标记，使用原输出目录重新运行。

每次评分的 `evaluation.json` 记录实际调用的 getter、返回状态和原分。评分异常的官方产物留在尝试目录中，队列不会将其登记为有效完成。资产同比、七位 ID、ZIP、照片关键词、Explorer 视图和排序另有 `diagnostic.json`。两张表和 ZIP 的实际文件随尝试保存；七位 ID 另存由来宾 Calc 导出的显示文本。
