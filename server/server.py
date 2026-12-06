"""GA 纯执行插件：MCP stdio 入口，无模型调用和宿主机输入实现。"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
import mcp.types as types
from jsonschema import validate
from driver import Driver
from runtime_config import VERSION
import application_reference
from action_schema import ACT_SCHEMA, validate_act_arguments
from frame_inspection import FRAME_ID
from capabilities import SCHEMA as CAPABILITIES_SCHEMA


def obj(properties=None,required=None):
    return {'type':'object','properties':properties or {},'required':required or [],'additionalProperties':False}


TOOLS=[
    application_reference.TOOL,
    {'name':'ga_capabilities','description':'只读明确给出的扩展名关联和 .exe 程序名解析事实。仅 interactive_user_relation=same_user_verified 时，可将 execution_user 关联归属于活动物理控制台用户；unknown 时不可推断。不会控制桌面、启动应用或切换目标；旧客体协议返回 unsupported。','inputSchema':CAPABILITIES_SCHEMA},
    {'name':'ga_inspect','description':'从本会话归档帧读取高清局部图。box_px 为回传整图像素 [左,上,右,下)，裁剪仅供查看。','inputSchema':obj({
        'frame_id':{'type':'string','pattern':FRAME_ID,'maxLength':32},
        'box_px':{'type':'array','minItems':4,'maxItems':4,'items':{'type':'integer','minimum':0}}
    },['frame_id','box_px'])},
    {'name':'ga_exec','description':'以管理员身份在配置的虚拟机执行 PowerShell，不能执行宿主机命令。持有同一 VM 锁。用于安装、维护与文件操作；执行后旧截图失效。超时表示结果待核实，不自动重发；长任务应后台启动并查询日志。','inputSchema':obj({'script':{'type':'string','minLength':1,'maxLength':12000},'timeout_s':{'type':'integer','minimum':1,'maximum':30},'cwd':{'type':'string'}},['script'])},
    {'name':'ga_status','description':'查询 VM 身份、连接、桌面可交互性、占用和本会话归属。只读；维护资格见 maintenance。','inputSchema':obj()},
    {'name':'ga_observe','description':'获取桌面整图及 frame_id。monitor=0 为联合桌面，original=true 返回原始 PNG。首次观察取得虚拟机控制。','inputSchema':obj({'monitor':{'type':'integer','minimum':0},'original':{'type':'boolean'}})},
    {'name':'ga_windows','description':'列出虚拟机所有可见窗口及内部标识，支持跨应用操作；不需要用户提供 PID。','inputSchema':obj()},
    {'name':'ga_window','description':'激活、最大化、最小化、还原或调整虚拟机窗口；返回操作后桌面图。窗口标识取自 ga_windows。','inputSchema':obj({'window_id':{'type':'integer'},'action':{'enum':['activate','maximize','minimize','restore','move_resize']},'bounds':{'type':'array','minItems':4,'maxItems':4,'items':{'type':'integer'}}},['window_id','action'])},
    {'name':'ga_act','description':'在最新 frame_id 对应的整图上执行 1～8 个动作。点与区域使用回传图片像素，原点在左上。动作可用 watch_region 等结果区变化并稳定；短暂提示用 evidence_window。target_window 仅用于跨窗口纯键盘批次。','inputSchema':ACT_SCHEMA},
    {'name':'ga_control','description':'暂停、恢复、人工接管或结束插件会话。结束会话释放按键并交还虚拟机人工输入权限。','inputSchema':obj({'action':{'enum':['pause','resume','takeover','close']}},['action'])},
]


async def serve(config):
    driver=Driver(config)
    async def list_tools(context,params):
        return types.ListToolsResult(tools=[types.Tool(**v,annotations=types.ToolAnnotations(
            readOnlyHint=v['name'] in ('ga_status','ga_inspect','ga_capabilities','ga_recall'),destructiveHint=v['name'] in ('ga_act','ga_window','ga_exec'),openWorldHint=v['name'] not in ('ga_inspect','ga_capabilities','ga_recall'))) for v in TOOLS])
    async def call_tool(context,params):
        try:
            arguments=params.arguments or {}
            spec=next(v for v in TOOLS if v['name']==params.name)
            if params.name=='ga_act':validate_act_arguments(arguments)
            if params.name not in ('ga_inspect', 'ga_capabilities', 'ga_recall'):
                validate(arguments,spec['inputSchema'])
            result=await asyncio.to_thread(driver.invoke,params.name,arguments)
            return types.CallToolResult.model_validate(result)
        except Exception as error:
            if params.name not in ('ga_inspect', 'ga_capabilities', 'ga_recall'):
                driver.record['steps'].append({'tool':params.name,'arguments':params.arguments,'error':str(error)})
                driver.save()
            return types.CallToolResult(content=[types.TextContent(type='text',text=str(error))],isError=True)
    server=Server('ga-windows',version=VERSION,instructions='只操作配置的虚拟机；所有视觉判断由当前 agent 完成。先观察，再根据最新 frame_id 操作，核对输入回执与新截图。遇到连接或桌面故障，请 agent 先用 ga_status 核实状态，利用已有授权及可用维护入口主动排查恢复；其他任务占用时应等待，结果未知的动作不要重发。恢复后重新观察；无法解决或缺少必要条件时直接向用户求助，说明故障、已尝试的操作及需要的帮助。',
                  on_list_tools=list_tools,on_call_tool=call_tool,
                  get_tool_input_schema=lambda name:next((v['inputSchema'] for v in TOOLS if v['name']==name),None))
    try:
        async with stdio_server() as (reader,writer):
            await server.run(reader,writer,server.create_initialization_options())
    finally:
        await asyncio.to_thread(driver.dispose)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,required=True)
    asyncio.run(serve(parser.parse_args().config))
