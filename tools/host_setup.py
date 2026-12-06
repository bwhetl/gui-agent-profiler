"""生成独立本机 MCP 配置，并按需接入 Codex Desktop / dsh；不启动键鼠控制。"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def prepare():
    config = ROOT / 'config/host.json'
    if not config.exists():
        config.write_text(json.dumps({'target': 'host', 'runtime_kind': 'ga-windows-host',
            'records_root': str(ROOT / 'data/host_runs'), 'idle_timeout_s': 180}, ensure_ascii=False, indent=2), encoding='utf-8')
    entry = {'command': str(ROOT / '.venv/Scripts/python.exe'),
        'args': ['-B', '-X', 'utf8', str(ROOT / 'host/mcp_server.py'), '--config', str(config)], 'cwd': str(ROOT)}
    destination = ROOT / 'state/host-mcp.json'; destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps({'mcpServers': {'ga-host': entry}}, ensure_ascii=False, indent=2), encoding='utf-8')
    return entry


def connect_dsh(folder, entry):
    folder = Path(folder).resolve()
    for name in ('web', 'headless'):
        path = folder / 'home/profiles' / name / 'cordis.patch.yml'
        if not path.exists():
            raise RuntimeError('请先安装 dsh profile：' + name)
        # 使用同环境现有 YAML 解析器，不覆盖用户的其他配置。
        script = "const fs=require('fs'),yaml=require('js-yaml');process.stdout.write(JSON.stringify(yaml.load(fs.readFileSync(process.argv[1],'utf8'))));"
        result = subprocess.run([shutil.which('node'), '-e', script, str(path)], cwd=folder,
            capture_output=True, text=True, encoding='utf-8', check=True)
        config = json.loads(result.stdout) or []
        for item in config:
            if 'insert' in item:
                item['insert'] = [v for v in item['insert'] if v.get('id') != 'mcp-ga-host']
        config = [v for v in config if v.get('id') != 'mcp-ga-host']
        config.append({'insert': [{'id': 'mcp-ga-host', 'name': '@deepseek-ai/dsh-mcp-client',
            'config': {'serverName': 'ga_host', 'transport': 'stdio', **entry, 'failOnStartupError': True}}]})
        backup = path.with_name('cordis.before-host.yml')
        if not backup.exists(): backup.write_bytes(path.read_bytes())
        path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--codex', action='store_true')
    parser.add_argument('--dsh', type=Path)
    args = parser.parse_args()
    entry = prepare()
    if args.codex:
        cli = shutil.which('codex.cmd') or shutil.which('codex.exe')
        if not cli: raise RuntimeError('未找到 Codex CLI')
        existing = subprocess.run([cli, 'mcp', 'get', 'ga-host', '--json'], capture_output=True, text=True, encoding='utf-8')
        if existing.returncode == 0:
            current = json.loads(existing.stdout).get('transport', {})
            if current.get('command') != entry['command'] or current.get('args') != entry['args']:
                raise RuntimeError('已有 ga-host 指向其他入口，未覆盖。请先核对原配置。')
        subprocess.run([cli, 'mcp', 'add', 'ga-host', '--', entry['command'], *entry['args']], check=True)
    if args.dsh:
        connect_dsh(args.dsh, entry)
    print('本机 MCP 配置已生成；没有启动截图、输入钩子或本机控制。首次使用会弹出确认窗。')


if __name__ == '__main__':
    main()
