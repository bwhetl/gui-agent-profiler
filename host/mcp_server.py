"""显式本机 MCP 入口；默认 VM MCP 完全不变。"""
import argparse
import asyncio
from copy import deepcopy
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'server'))
from server import TOOLS as VM_TOOLS
sys.path.insert(0, str(ROOT / 'host'))
from host.driver import HostDriver
from mcp.server import Server
from mcp.server.stdio import stdio_server
import mcp.types as types
from jsonschema import validate
from action_schema import validate_act_arguments


TOOLS = deepcopy([tool for tool in VM_TOOLS if tool['name'] != 'ga_exec'])
for tool in TOOLS:
    tool['description'] = tool['description'].replace('指定虚拟机', '本机').replace('虚拟机', '本机').replace('；不操作宿主机、不调用模型。', '；不调用模型。')



async def serve(config):
    driver = HostDriver(config)
    async def list_tools(context, params):
        return types.ListToolsResult(tools=[types.Tool(**tool, annotations=types.ToolAnnotations(
            readOnlyHint=tool['name'] in ('ga_status', 'ga_inspect', 'ga_capabilities', 'ga_recall'), destructiveHint=tool['name'] in ('ga_act', 'ga_window'),
            openWorldHint=tool['name'] not in ('ga_inspect', 'ga_capabilities', 'ga_recall'))) for tool in TOOLS])
    async def call_tool(context, params):
        try:
            spec = next(tool for tool in TOOLS if tool['name'] == params.name)
            arguments = params.arguments or {}
            if params.name == 'ga_act': validate_act_arguments(arguments)
            if params.name not in ('ga_inspect', 'ga_capabilities', 'ga_recall'):
                validate(arguments, spec['inputSchema'])
            result = await asyncio.to_thread(driver.invoke, params.name, arguments)
            return types.CallToolResult.model_validate(result)
        except Exception as error:
            return types.CallToolResult(content=[types.TextContent(type='text', text=str(error))], isError=True)
    server = Server('ga-windows-host', version='0.1.0',
        instructions='这是用户明确接入的Windows本机前台执行器。先ga_status、ga_observe；首次操作须本机用户确认。长按Esc人工接管后不得自动恢复。只操作最新截图，不修改GA源码，结束调用ga_control(close)。',
        on_list_tools=list_tools, on_call_tool=call_tool,
        get_tool_input_schema=lambda name: next((tool['inputSchema'] for tool in TOOLS if tool['name'] == name), None))
    try:
        async with stdio_server() as (reader, writer):
            await server.run(reader, writer, server.create_initialization_options())
    finally:
        await asyncio.to_thread(driver.dispose)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    asyncio.run(serve(parser.parse_args().config))
