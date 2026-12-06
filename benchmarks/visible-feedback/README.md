# 可见桌面短提示采样

WGC 只提供“窗口有新帧”的通知。读出业务编号时，观察器在当前桌面截取自建测试窗中的 114×82 区域，验证归属后解码。单个动作保留首次变化的候选，并另记结束时的当前帧，两者共用 action_id。

## 先复核已有测量

双击 **复核离线记录.cmd**，或运行 `python -B replay.py`。Python 3.10 及以上即可。这个入口只读取本地 9.6 KiB 压缩记录。它核验摘要、动作归属、随机哨兵、业务 ID 和灯色，可复算 168 个动作中哪些可见桌面候选命中、哪些漏掉。

|原生 Windows 实验|时长|整屏轮询|窗口端|
|---|---:|---:|---:|
|窗口 surface 直接读回|16 / 33 / 67 / 120 / 300 ms|1 / 9 / 15 / 20 / 20|5 / 16 / 19 / 20 / 20|
|窗口通知唤醒后，从当前桌面 ROI 读回|33 / 67 / 180 ms|6 / 16 / 20|7 / 20 / 20|

表中每个时长每臂 20 个提示。第一行只测窗口表面可读性；其 WGC 分支中原定 33、33、67 ms 的三个提示实际 GDI 提交间隔为 0.24–0.34 ms，均计漏。第二行按真实桌面候选计分，33/67 ms 合计净多 5/40；安静界面的 33 ms 提示，通知臂仍漏 10/10。纯侧栏运动时桌面 ROI 被读回 22.35 次/s，超过预登记的持续开启负担线 20 次/s。WGC 通知到读回完成中位数 33.0 ms。这两个实验的图像来源、事件和分母应分别解读。

第二次实验采用两个顺序相反的区块。在 4 次完整不透明遮挡中，每种方法都于真实桌面读到独立覆盖层哨兵，并拒绝归给目标。移位、尺寸变化、焦点变化分别 4 次/臂，全部拒绝。两臂各 60 张正例动作末图都已看不到提示。历史数据在输出时已复核 257 张完整 PNG 的 SHA-256；随包只保留 25 个位置的原始 RGB、帧摘要与归属记录，脱离原始 PNG 无法再次计算整图摘要。`provenance.json` 记录两次源实验摘要和第一行配对计数。绘制日志证明提交，表中命中要求从图像读出标记。

## 在自有隔离 Windows 内运行小样

另提供两种可审查的**局部**采样器。定时臂每次桌面 ROI 采集后等待 55 ms，通知臂收到窗口通知才读同一 ROI。这个缩减版在相同位置比较时钟，输出仅含哨兵像素和局部帧摘要。表中历史整屏轮询包含整屏读回和生产反馈计算，不能用这里的局部定时器重现其成本。此版本做过离线回放、静态检查和拒绝入口测试，移植后尚未在新客体实测。

使用操作者独占的无网卡 Hyper-V Windows 客体及 x64 CPython 3.12。可先在联网的同架构 Windows 环境执行 `py -3.12 -m pip download --only-binary=:all: -r requirements-live.txt -d wheels`，再把目录带入客体。在客体内执行：

```powershell
py -3.12 -m pip install --no-index --find-links wheels -r requirements-live.txt
$guestUuid = (Get-CimInstance Win32_ComputerSystemProduct).UUID
py -3.12 live.py --vm-uuid $guestUuid --confirm OWN-WINDOW-ONLY --method poll   --out poll.json
py -3.12 live.py --vm-uuid $guestUuid --confirm OWN-WINDOW-ONLY --method notice --out notice.json
```

显式入口会核验本机 Hyper-V 客体型号、给定的客体 BIOS UUID 和零网卡。只接受新输出文件；程序创建随机类名的目标窗与本进程覆盖窗，不接受外部 HWND、桌面坐标或截整屏选项。开始前和读回后均校验交互桌面、PID、前台、客户区原点/尺寸、窗口层级和 ROI 归属。身份变化会丢弃候选。若窗口无法成为前台，程序退出。使用期间请留出测试区域，勿叠放其他窗口。

小样每种方法执行三个不同时长正例、一次不激活的覆盖和一次移位。输出的 `source` 表明定时或窗口通知；`frame_id`、`scope=visible_desktop_roi`、单调钟开始/结束、`sha256` 和 25 个像素属于**实际桌面采样**。候选通过 `candidate` 引用源帧，`current` 为动作结束后的另一次局部读回；拒绝时记录原因。窗口通知只保留序号和到达时刻，拿到帧句柄就释放。现场小样与历史正式实验的末图范围不同，历史记录来自整屏 PNG。

## 依赖与依据

`samplers.py` 保留单槽通知和 MSS 局部读回，`sentinel.py` 给出 16 位窗口 nonce、8 位 ID、业务灯色和坐标，`live.py` 管理自建窗口。依赖版本取自原实验的 Python 包元数据，包内未捆绑第三方二进制。窗口通知说明和 Python 绑定见 [Microsoft FrameArrived](https://learn.microsoft.com/en-us/uwp/api/windows.graphics.capture.direct3d11captureframepool.framearrived) 与 [PyWinRT](https://pywinrt.readthedocs.io/en/latest/)；桌面读回和窗口操作分别使用 [python-mss](https://github.com/BoboTiG/python-mss) 与 [pywin32](https://github.com/mhammond/pywin32)。
