"""登记 GA 机器并生成 Desktop / DSH 可用的独立会话 MCP 配置。"""
import argparse
import json
from pathlib import Path
import sys
import shutil
import subprocess
import tomllib

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from routing.store import RoutingStore, DEFAULT_DB


def connect_desktop(entry):
    cli=shutil.which('codex.cmd') or shutil.which('codex.exe')
    if not cli:
        raise RuntimeError('未找到 Desktop 配套 CLI')
    config=Path.home()/'.codex/config.toml'
    before=config.read_bytes()
    value=tomllib.loads(before.decode('utf8'))
    existing=value.get('mcp_servers',{}).get('ga-session')
    if existing:
        if existing.get('command')!=entry['command'] or existing.get('args')!=entry['args']:
            raise RuntimeError('已有 ga-session 使用其他配置，请先核对，未覆盖')
    else:
        subprocess.run([cli,'mcp','add','ga-session','--',entry['command'],*entry['args']],check=True,capture_output=True)
    text=config.read_text('utf8')
    lines=text.splitlines(keepends=True)
    start=next(i for i,line in enumerate(lines) if line.strip()=='[mcp_servers.ga-session]')
    end=next((i for i in range(start+1,len(lines)) if lines[i].lstrip().startswith('[')),len(lines))
    section=[line for line in lines[start+1:end] if not line.strip().startswith('tool_timeout_sec')]
    lines[start+1:end]=['tool_timeout_sec = 86400\n',*section]
    updated=''.join(lines)
    tomllib.loads(updated)
    backup=ROOT/'state/desktop-before-routing.toml'
    if not backup.exists():
        backup.write_bytes(before)
    if config.read_text('utf8') != text:
        raise RuntimeError('Desktop 配置被并发修改，请重新运行接入')
    config.write_text(updated,encoding='utf8')


def connect_dsh(folder,entry):
    entry = {**entry, "args": [*entry["args"], "--client", "dsh"]}
    folder=Path(folder).resolve(strict=True)
    for name in ('web','headless'):
        path=folder/'home/profiles'/name/'cordis.patch.yml'
        if not path.is_file():
            continue
        original=path.read_bytes()
        result=subprocess.run([sys.executable,str(folder/'run_node.py'),'-e',
            'const fs=require("fs"),yaml=require("js-yaml");process.stdout.write(JSON.stringify(yaml.load(fs.readFileSync(process.argv[1],"utf8"))))',str(path)],
            cwd=folder,capture_output=True,text=True,encoding='utf8',check=True)
        config=json.loads(result.stdout) or []
        plugin={'id':'mcp-ga-session','name':'@deepseek-ai/dsh-mcp-client',
                'config':{'serverName':'ga_session','transport':'stdio',**entry,'toolCallTimeoutMs':86400000,'failOnStartupError':True}}
        for item in config:
            if item.get('id')=='mcp-ga-session':
                raise ValueError('已有顶层 ga-session 配置，需先核对')
            if 'insert' in item:
                item['insert']=[v for v in item['insert'] if v.get('id')!='mcp-ga-session']
        config.append({'insert':[plugin]})
        backup=path.with_name('cordis.before-routing.yml')
        if not backup.exists():
            backup.write_bytes(original)
        if path.read_bytes()!=original:
            raise RuntimeError('DSH profile 被并发修改，请重新运行接入')
        path.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf8')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,default=DEFAULT_DB)
    parser.add_argument('--machine')
    parser.add_argument('--label')
    parser.add_argument('--kind',choices=['vm','host'])
    parser.add_argument('--config',type=Path)
    parser.add_argument('--desktop',action='store_true')
    parser.add_argument('--dsh',type=Path)
    args=parser.parse_args()
    store=RoutingStore(args.database)
    if args.machine:
        if not all((args.label,args.kind,args.config)):
            parser.error('登记机器需要 --machine、--label、--kind、--config')
        store.register(args.machine,args.label,args.kind,args.config)
    else:
        known={m['id'] for m in store.snapshot()['machines']}
        for mid,label,kind,path in [('local','本机','host',ROOT/'config/host.json'),('windows','Windows 虚拟机','vm',ROOT/'state/runtime.json')]:
            if path.is_file() and mid not in known:
                store.register(mid,label,kind,path)
    python=ROOT/'.venv/Scripts/python.exe'
    if not python.exists():
        raise RuntimeError('请先按项目安装说明准备 .venv')
    entry={'command':str(python),'args':['-B','-X','utf8',str(ROOT/'routing/server.py'),'--database',str(args.database.resolve())],'cwd':str(ROOT)}
    destination=ROOT/'state/routing-mcp.json'
    destination.write_text(json.dumps({'mcpServers':{'ga-session':entry}},ensure_ascii=False,indent=2),encoding='utf8')
    if args.desktop:
        connect_desktop(entry)
    if args.dsh:
        connect_dsh(args.dsh,entry)
    print('机器已登记，会话 MCP 配置已生成：'+str(destination))
    print('将 ga-session 接入 Desktop / DSH 后，在 GA 控制台“会话与机器”中选择每个会话的目标。')


if __name__=='__main__':
    main()
