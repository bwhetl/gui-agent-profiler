"""Desktop / DSH 共用的显式会话路由 MCP；等候由工具请求承担。"""
import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'server'))
from server import TOOLS as BACKEND_TOOLS
from routing.store import RoutingStore, DEFAULT_DB
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server import Server
from mcp.server.stdio import stdio_server
import mcp.types as T
from jsonschema import ValidationError, validate
from action_schema import schema_error, validate_act_arguments


def reply(value, error=False):
    return T.CallToolResult(content=[T.TextContent(type='text', text=json.dumps(value, ensure_ascii=False))], isError=error)


SESSION_TOOL = dict(name='ga_session', description='按用户的自然语言指令选择设备。machines 列出已登记的 id、名称和类型；open 用匹配的 id 填 machine，client 填 desktop 或 dsh，label 填聊天名称。每个聊天单独 open 并保留 route_session。status 查看绑定与排队状态，close 取消等待或释放本会话。', inputSchema={
    'type':'object', 'properties':{'action':{'enum':['machines','open','status','close']},
    'client':{'enum':['desktop','dsh']}, 'label':{'type':'string','minLength':1,'maxLength':160},
    'machine':{'type':'string','minLength':1,'maxLength':80}, 'route_session':{'type':'string','pattern':'^[a-f0-9]{32}$'}},
    'required':['action'], 'additionalProperties':False})
TOOLS = [SESSION_TOOL]
for original in BACKEND_TOOLS:
    tool = deepcopy(original)
    tool['inputSchema']['properties']['route_session'] = {'type':'string','pattern':'^[a-f0-9]{32}$'}
    tool['inputSchema']['required'] = list(tool['inputSchema'].get('required', [])) + ['route_session']
    tool['description'] = '对 route_session 已绑定的机器操作。' + tool['description']
    if tool['name'] == 'ga_observe':
        tool['description'] += ' 首次调用自动排队等待，轮到时取得控制并返回新截图，无需反复重试。本机仍需用户确认。可在控制台取消等待。'
    if tool['name'] == 'ga_exec':
        tool['description'] += ' 本机目标不支持此工具。'
    TOOLS.append(tool)


def tools_for_client(client=None):
    tools = deepcopy(TOOLS)
    if client == 'dsh':
        tool = next(t for t in tools if t['name'] == 'ga_act')
        tool['inputSchema']['properties'].pop('settle_s', None)
        tool['description'] += ' DSH 自动连续观察并在画面短时稳定后返回；画面稳定不保证任务完成。优先使用 expect_window 表达窗口预期。确需额外等待时使用 wait 动作；不支持 settle_s。'
    return tools


class Backend:
    """每个路由会话使用独立原生 MCP 进程，生命周期留在同一 asyncio task。"""
    def __init__(self, machine):
        self.machine = machine
        self.requests = asyncio.Queue()
        self.ready = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self.run())

    async def run(self):
        pending = None
        try:
            script = ROOT / ('host/mcp_server.py' if self.machine['kind'] == 'host' else 'server/server.py')
            params = StdioServerParameters(command=sys.executable, args=['-B','-X','utf8',str(script),'--config',self.machine['config']], cwd=str(ROOT))
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer) as client:
                    await client.initialize()
                    self.ready.set_result(True)
                    while True:
                        item = await self.requests.get()
                        if item is None:
                            await client.call_tool('ga_control', {'action':'close'}, read_timeout_seconds=15)
                            return
                        name, args, pending = item
                        result = await client.call_tool(name, args, read_timeout_seconds=90)
                        if not pending.done():
                            pending.set_result(result)
                        pending = None
        except BaseException as error:
            failure = RuntimeError('目标 GA 执行器连接结束；请检查机器状态，结果未知的动作不要重发')
            if not self.ready.done():
                self.ready.set_exception(failure)
            if pending is not None and not pending.done():
                pending.set_exception(failure)
            while not self.requests.empty():
                item = self.requests.get_nowait()
                if item and not item[2].done():
                    item[2].set_exception(failure)
            if isinstance(error, asyncio.CancelledError):
                raise

    async def call(self, name, args):
        await self.ready
        if self.task.done():
            raise RuntimeError('目标执行器已退出，请关闭本会话并排查')
        future = asyncio.get_running_loop().create_future()
        await self.requests.put((name, args, future))
        return await future

    async def close(self):
        await self.requests.put(None)
        try:
            await asyncio.wait_for(asyncio.shield(self.task), 20)
        except asyncio.TimeoutError:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


BUSY = ('虚拟机正被其他任务占用；未发送输入，请结束占用任务后重试',
        '独立控制器已有会话占用虚拟机', '客体仍在清理上一次会话；本次未发送输入',
        '虚拟机已有任务运行，请先暂停或结束')


class Router:
    def __init__(self, store, backend_factory=Backend):
        self.store, self.backend_factory = store, backend_factory
        self.gateway = uuid.uuid4().hex
        self.backends, self.locks = {}, {}
        self.last_use = {}

    async def backend(self, sid, machine):
        current = self.backends.get(sid)
        if current and current.machine != machine:
            await current.close()
            del self.backends[sid]
        if sid not in self.backends:
            self.backends[sid] = self.backend_factory(machine)
        return self.backends[sid]

    async def close(self, sid):
        backend = self.backends.pop(sid, None)
        if backend:
            await backend.close()
        self.store.state(sid, self.gateway, 'closed')

    async def heartbeat(self):
        while True:
            self.store.heartbeat(self.gateway)
            for sid in list(self.backends):
                if self.store.owned(sid, self.gateway)['state'] in ('cancelled','expired'):
                    await self.close(sid)
                elif not self.locks[sid].locked() and time.monotonic() - self.last_use.get(sid,0) > 300:
                    async with self.locks[sid]:
                        await self.close(sid)
            await asyncio.sleep(3)

    async def observe(self, sid, args, progress):
        count = 0
        try:
            while True:
                row = self.store.owned(sid, self.gateway)
                if row['state'] in ('closed','cancelled','expired'):
                    return reply({'state': row['state'], 'message':'等待已结束'}, True)
                self.store.enqueue(sid, self.gateway)
                if self.store.reserve(sid, self.gateway):
                    row = self.store.owned(sid,self.gateway)
                    machine = self.store.machine(row['machine'])
                    backend = await self.backend(sid,machine)
                    result = await backend.call('ga_observe', args)
                    messages = [part.text for part in result.content if part.type == 'text']
                    busy = result.is_error and any(message in BUSY for message in messages)
                    if not busy:
                        if result.is_error:
                            await self.close(sid)
                        elif not self.store.activate(sid,self.gateway):
                            await self.close(sid)
                            return reply({'state':'cancelled','message':'等待已取消，已交还控制'}, True)
                        self.last_use[sid] = time.monotonic()
                        return result
                if count % 20 == 0:
                    await progress(count, '正在等待所选机器；可在 GA 工作台的会话队列取消等待')
                count += 1
                await asyncio.sleep(.25)
        except BaseException:
            await self.close(sid)
            raise

    async def invoke(self, name, arguments, progress):
        args = dict(arguments)
        if name == 'ga_session':
            action = args['action']
            if action == 'machines':
                return reply({'machines': self.store.machines()})
            if action == 'open':
                if not args.get('client') or not args.get('label'):
                    raise ValueError('新会话需要 client 和 label')
                if not args.get('machine'):
                    raise ValueError('新会话需要 machine；先调用 ga_session(action="machines") 查询已登记设备')
                sid = self.store.create(self.gateway,args['client'],args['label'],args['machine'])
                self.locks[sid] = asyncio.Lock()
                self.last_use[sid] = time.monotonic()
                return reply({'route_session':sid,'state':'idle','machine':args['machine'],
                              'next':'已绑定设备。先调用 ga_status 查看状态，再调用 ga_observe 排队并取得截图。'})
            sid = args.get('route_session')
            self.store.owned(sid, self.gateway)
            if action == 'close':
                # 等待中的调用能观察到取消标记，无需取得它持有的操作锁。
                row = self.store.owned(sid,self.gateway)
                if row['state'] in ('unbound','idle','waiting','reserved'):
                    self.store.cancel(sid)
                else:
                    async with self.locks[sid]:
                        await self.close(sid)
                return reply({'state':'closed_or_cancelled'})
            row = self.store.owned(sid,self.gateway)
            return reply({k:v for k,v in row.items() if k != 'gateway'})
        sid = args.pop('route_session')
        self.store.owned(sid,self.gateway)
        async with self.locks[sid]:
            self.last_use[sid] = time.monotonic()
            row = self.store.owned(sid,self.gateway)
            if not row['machine']:
                return reply({'state':'unbound','message':'请结束此会话，并用已登记的 machine 创建新会话'}, True)
            if name == 'ga_status' and row['state'] in ('unbound','idle','waiting','reserved'):
                backend = await self.backend(sid,self.store.machine(row['machine']))
                return await backend.call(name,args)
            if name == 'ga_observe':
                return await self.observe(sid,args,progress)
            if name == 'ga_control' and args.get('action') == 'close':
                await self.close(sid)
                return reply({'closed':True})
            if row['state'] != 'active' or sid not in self.backends:
                return reply({'state':row['state'],'message':'请先调用 ga_observe，等待所选机器可用并取得新截图'}, True)
            if name == 'ga_exec' and self.store.machine(row['machine'])['kind'] == 'host':
                return reply({'error':'本机目标不提供 ga_exec'}, True)
            return await self.backends[sid].call(name,args)


async def serve(path, client=None):
    tools = tools_for_client(client)
    router = Router(RoutingStore(path))
    heartbeat = asyncio.create_task(router.heartbeat())
    async def list_tools(context, params):
        return T.ListToolsResult(tools=[T.Tool(**tool) for tool in tools])
    async def call_tool(context, params):
        async def progress(count, message):
            meta = getattr(params, 'meta', None)
            token = meta.get('progress_token') if isinstance(meta, dict) else None
            if token is not None:
                await context.session.send_progress_notification(token,count,message=message)
        try:
            spec = next(tool for tool in tools if tool['name'] == params.name)
            arguments = params.arguments or {}
            if params.name == 'ga_act':
                validate_act_arguments({key: value for key, value in arguments.items() if key != 'route_session'})
            validate(arguments, spec['inputSchema'])
            return await router.invoke(params.name,arguments,progress)
        except ValidationError as error:
            return reply({'error': schema_error(error)[:300], 'next': '修正参数后重试，未发送输入'}, True)
        except Exception as error:
            return reply({'error':str(error),'next':'先核对会话与所选机器；无法解决时向用户说明已尝试的操作并求助。'}, True)
    server = Server('ga-session-router',version='1.0',
        instructions='用 ga_session(action="machines") 查询设备，根据用户指令在 open 中指定 machine。每个聊天单独创建 route_session，后续工具传该标识。先 ga_status，再 ga_observe；观察会自动排队并在取得控制后返回截图，等待期间保持连接。结束时调用 ga_session(close)。本机需要用户确认；人工接管后不得自动恢复。',
        on_list_tools=list_tools,on_call_tool=call_tool,
        get_tool_input_schema=lambda name:next((tool['inputSchema'] for tool in tools if tool['name']==name),None))
    try:
        async with stdio_server() as (reader,writer):
            await server.run(reader,writer,server.create_initialization_options())
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat,return_exceptions=True)
        for sid in list(router.locks):
            await router.close(sid)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,default=DEFAULT_DB)
    parser.add_argument('--client', choices=['desktop','dsh'])
    args = parser.parse_args()
    asyncio.run(serve(args.database, args.client))
