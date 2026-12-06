"""逐行 JSON 的 MCP 调试入口；真正通过 stdio 调用插件，图片仅返回保存路径。"""
import argparse
import asyncio
import json
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def serve(config):
    parameters = StdioServerParameters(command=str(ROOT/'.venv/Scripts/python.exe'),
        args=['-B', '-X', 'utf8', str(ROOT/'server/server.py'), '--config', str(config)])
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            while True:
                line = await asyncio.to_thread(sys.stdin.readline)
                if not line:
                    break
                try:
                    request = json.loads(line)
                    if request['tool'] == 'exit':
                        break
                    if request['tool'] == 'tools/list':
                        tools = await client.list_tools()
                        value = {'tools': [tool.model_dump(by_alias=True) for tool in tools.tools]}
                    else:
                        result = await client.call_tool(request['tool'], request.get('arguments', {}))
                        texts, messages = [], []
                        for part in result.content:
                            if part.type != 'text':
                                continue
                            try:
                                item = json.loads(part.text)
                            except json.JSONDecodeError:
                                messages.append(part.text)
                            else:
                                if isinstance(item, dict):
                                    texts.append(item)
                                else:
                                    messages.append(part.text)
                        value = {'isError': result.is_error, 'result': texts,
                                 'image_paths': [item['frame']['image'] for item in texts if item.get('frame')]}
                        if messages:
                            value['messages'] = messages
                    print(json.dumps(value, ensure_ascii=False), flush=True)
                except Exception as error:
                    print(json.dumps({'isError': True, 'error': str(error)}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT/'state/runtime.json')
    asyncio.run(serve(parser.parse_args().config))
