# 离线复跑港湾论坛换场任务

## 任务接口版本 2.1

四个工具先在服务端检查已公布的参数类型、枚举、必填字段和动作必需参数，再接触编辑器或改变会话。未知视图不能提前领取通知，未知文件动作不能触发下载，缺少终点的拖动不能按下鼠标，缺字段的交班不能关闭任务。接口 2.1 没有增加公开工具或业务动作。请在新目录运行，使用 `python -m unittest test_mission_input test_input_contract` 验证。V2.0 的模型成绩仍按原标签和原回执存档。

## 任务接口版本 2.0

本版修复原有颜色对话框、数值属性栏的 shadow DOM 焦点识别，并使用正常按键事件把输入提交给编辑器。界面中文本、色值与数值均用真实 Save As 下载回归。进入源码、未获焦点以及过期帧仍拒绝输入。部署后先执行 `python -m unittest test_mission_input`。每次使用新的运行目录；2.0 会拒绝接管以前接口产生的目录。历史 1.0 的任务材料、评分和原有运行结果保持封存，`freeze.json` 记录原研究哈希；私仓中的 1.0 版本可用其原始提交定位。2.0 未进行冻结任务的模型成绩比较。

本目录的源码与两张交接卡足以接入任意支持 stdio MCP 图片返回的长程代理。SVG 编辑器在无界面 Chromium 内运行，页面请求仅允许本进程的回环静态服务。远端模型调用须由接入方自己配置；模型也完全离线时请使用本地推理端。

## 最小文件

运行工具需保留 `mission_mcp.py`、`editor_io.py`、`runtime.py`、`fixture.py`，以及 `briefing` 里的原始 SVG 和两张 PNG。将 `task.txt` 原样作为模型任务。独立判分还需 `score.py` 和 `freeze.json`。正负控回归另用 `controls.py`。本包还给出 `prepare_assets.py`、Python 依赖清单和任务预登记。正式配对试验使用的模型路由、计量转发器及本机私有配置均无需分发。

## 在有网机器预取

本机验收组合为 Windows x64、Python 3.12.10、MCP Python SDK 2.3.0、Playwright 1.64.1、Pillow 13.0.0、NumPy 2.5.4。Windows 自带 Arial 影响文本排版，交接卡 PNG 已预生成；无需复制系统字体。每种目标 OS、架构和 Python ABI 分别缓存自己的 wheels、浏览器及系统依赖。跨平台像素等价未经实测。

在同平台机器预取 Python wheels。将依赖安装到独立虚拟环境后，设置 `PLAYWRIGHT_BROWSERS_PATH` 到可携带的缓存目录，执行 `python -m playwright install chromium --only-shell`。本次浏览器为 Playwright 管理的 chromium-headless-shell revision 1248，浏览器版本 156.0.8078.4；浏览器可以通过官方 Playwright 安装器单独获取。保留安装器下载的同平台辅助文件和 FFmpeg，避免把系统 Chrome 自动升级混入对照。Python 包来自 PyPI，对应 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) 和 [Playwright Python](https://github.com/microsoft/playwright-python)。

```text
python -m pip download --only-binary=:all: --dest wheelhouse -r requirements.lock
```

从 [SVG-Edit 官方 npm 发行包](https://registry.npmjs.org/svgedit/-/svgedit-7.3.8.tgz) 缓存 `svgedit-7.3.8.tgz`。版本是 7.3.8，固定 SHA512 SRI 为 `sha512-+miJUrUabSZCIscDsyZHRpg+EmVcMUOP11mPSgH4bh768bGmE43CdHuB5uYAWDulb5E7zuq+UTJIjjKG3tiHhA==`。安装器校验归档，只提取 dist/editor 与第三方许可证、作者信息；源项目公开在 [SVG-Edit](https://github.com/SVG-Edit/svgedit)。

## 在离线机器启动

在交付目录创建独立 Python 虚拟环境，确保下列 `python` 指向该环境。从已缓存目录安装，并将 `PLAYWRIGHT_BROWSERS_PATH` 设置为预取的浏览器目录。接下来安装任务自己的静态资源，脚本会在本机生成 `.local` 及 `editor_release.txt`。

```text
python -m pip install --no-index --find-links wheelhouse -r requirements.lock
python prepare_assets.py --archive /absolute/path/svgedit-7.3.8.tgz
```

在任意 MCP 客户端注册一个 stdio server，命令为虚拟环境 Python 可执行文件，参数依次为 `-B`、`-X`、`utf8`、`mission_mcp.py 的绝对路径`、`本次独占运行目录绝对路径`。每次新试验用空的独立目录。不给受测代理 shell、文件或通用电脑工具，不向模型展示工作目录、预登记、控制脚本或裁判。仅向其提供 `task.txt`，以截图和四个 MCP 工具操作；宿主驱动自行限制最多 45 个模型请求或 1500 秒。断线重连指向同一目录，从最近的真实下载恢复。多个客户端不要同时连接同一个运行目录。

试验后从控制端执行 `python score.py /absolute/path/to/run`，阅读 `score.json`、两版渲染图、`events.jsonl` 和 `files` 中实际下载。每一行交班信息仍需核对自然语言含义：冻结的严格别名比较可能将附带解释的正确地点判错。对应的预登记分数、复核说明应分别报告。

有条件时先执行 `python controls.py clean`，再执行 `python score.py controls/clean`，检查两次下载、跨进程恢复、最终重开、事实交接和完整正控。用 `stale` 和 `protected` 替换 `clean` 可运行两种负控。每个控制目录均须首次创建，用新的副本避免覆盖既有实验。

## 私仓范围

源码、预登记、上述合成地图/卡片及校验值可进入私仓，目录内清单已明确限定。保留 Python/编辑器上游出处，并在独立缓存分发依赖时保留其许可。浏览器、wheelhouse、npm 归档、展开的编辑器、`.local`、`editor_release.txt`、虚拟环境、模型凭据、企业地址、代理配置、CLI 完整会话、运行数据及图片均排除。复跑者单独取得第三方发行物和本机访问配置。

