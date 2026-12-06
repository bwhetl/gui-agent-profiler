"""宿主机人工紧急接管入口：不依赖 DSH、工作台网页或原 MCP 客户端。"""
import json
from pathlib import Path
import sys

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'runtime/app'))
from runtime_config import validate_config


def interrupt(config):
    config = validate_config(config)
    with requests.Session() as http:
        http.trust_env = False
        http.headers['Authorization'] = 'Bearer ' + config['controller_token']

        def call(path, body=None):
            if body is None:
                response = http.get(config['controller_url'] + path, timeout=(2, 8))
            else:
                response = http.post(config['controller_url'] + path, json=body, timeout=(2, 15))
            value = response.json()
            if not response.ok: raise RuntimeError(value.get('error', str(response.status_code)))
            return value

        state = call('/api/status')
        if state.get('vm_id') != config['vm_id'] or state.get('service_id') != config['service_id']:
            raise RuntimeError('控制器身份不符，未发送接管请求')
        owner = state.get('session_id')
        if owner:
            call('/api/rpc', {'method': 'system_close', 'params': {'session_id': owner}})
        state = call('/api/status')
        guest = state.get('guest') or {}
        inputs = guest.get('owned_inputs') or {}
        clean = (state.get('connected') is True and not state.get('session_id')
                 and not (state.get('lease') or {}).get('occupied')
                 and guest.get('system_session_id') is None and guest.get('paused') is True
                 and guest.get('hooks_active') is False and (guest.get('input_gate') or {}).get('owner') == 'human'
                 and not inputs.get('keys') and not inputs.get('buttons'))
        if not clean:
            raise RuntimeError('尚未确认完全交还控制；未强行删除锁、未关闭虚拟机，请查看控制器状态')
        return {'released': True, 'previous_owner': owner, 'vm_id': config['vm_id'],
                'input_owner': 'human', 'hooks_active': False, 'vm_occupied': False}


def main():
    try:
        result = interrupt(json.loads((ROOT / 'state/runtime.json').read_text(encoding='utf-8')))
        print('已紧急接管虚拟机，键鼠已归还人工。原 GA 会话不能继续发送操作。')
        print(json.dumps(result, ensure_ascii=False))
    except Exception as error:
        print('紧急接管未确认完成：' + str(error), file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
