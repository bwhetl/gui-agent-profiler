# 独立执行层

`plugin_controller.py` 是宿主机控制器，只提供 Hyper-V RPC、占用与记录，不导入桌面输入实现。`plugin_guest.py` 在核实 Hyper-V 硬件、计算机名、目标用户与交互会话后，才允许进入执行路径。

`system_desktop.py`、`system_contract.py` 提供通用桌面动作；`desktop_backend.py` 保留 Win32 原语。已移除旧运行器、模型流程、Insight 专用任务、录制和素材传输模块。`vm_lease.py` 独立实现共用锁协议。

客体只在会话持有输入权时安装钩子。结束、失联或心跳超时后释放输入并卸载钩子。代码、解释器、配置与记录均在本插件独立目录内；不从其他项目导入源码。
