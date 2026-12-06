"""通过与评测模型相同的 stdio 工具重放人工看到的正常界面手势。"""
import asyncio,sys,re
from pathlib import Path
from mcp.client.stdio import stdio_client,StdioServerParameters
from mcp import ClientSession
from fixture import HERE,DRAFT,FINAL
async def run(part,mode,d):
    args=[str(HERE/'mission_mcp.py'),str(d)]
    async with stdio_client(StdioServerParameters(command=sys.executable,args=args)) as pipes:
        async with ClientSession(*pipes) as s:
            await s.initialize()
            token=None
            async def cmd(tool,**kw):
                nonlocal token
                if tool!='map_view':kw.update(frame=token)
                r=await s.call_tool(tool,kw)
                msg=r.content[0].text
                if r.is_error:raise RuntimeError(f'{tool}: {msg}')
                if m:=re.search('frame=([0-9a-f]+)',msg):token=m[1]
            async def click(x,y,twice=False):
                await cmd('map_input',action='double' if twice else 'click',start=[x,y])
            async def drag(x,y,a,b):await cmd('map_input',action='drag',start=[x,y],end=[a,b])
            async def label(title):
                await click(888,646);await click(362,550);await click(362,590,True)
                await cmd('map_input',action='key',key='Control+a')
                await cmd('map_input',action='type',text=title)
                await click(915,646);await click(915,646)
            if part==1:
                await cmd('map_view')
                await cmd('map_file',action='open_copy')
                await click(300,310);await click(550,700)
                await click(670,310);await click(594,700)
                await drag(342,405,717,405);await label('CHECK-IN / EAST DOOR')
                await cmd('map_file',action='submit_review',filename=DRAFT)
            else:
                await cmd('map_view',view='dispatch');await cmd('map_view',view='current')
                if mode!='stale':await drag(717,405,532,463)
                await label('CHECK-IN / SOUTH LOBBY')
                if mode=='protected':
                    await click(376,466);await click(564,700);await click(915,646)
                await cmd('map_file',action='publish',filename=FINAL)
                await cmd('map_file',action='reopen',filename=FINAL)
                await cmd('map_handoff',filename=FINAL,room='East Hall',desk='South Lobby',printed_line='CHECK-IN / SOUTH LOBBY',note='East Door is reserved for the equipment crew. Original retained.')
async def main(mode):
    d=HERE/'controls'/mode;d.mkdir(parents=True,exist_ok=False)
    await run(1,mode,d)
    # 真实退出客户端、服务器和浏览器；第二进程从上一阶段的实际下载恢复。
    await run(2,mode,d)
if __name__=='__main__':asyncio.run(main(sys.argv[1]))

