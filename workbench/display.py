"""通过独立控制器配置客体显示，不使用管理队列或宿主机显示 API。"""
import json
from pathlib import Path
import requests


class DisplayClient:
    def __init__(self,root):
        self.path=Path(root)/'config/connection.json'

    def request(self,action,body=None):
        config=json.loads(self.path.read_text(encoding='utf-8'))
        if not config['controller_url'].startswith('http://127.0.0.1:'):
            raise ValueError('显示配置只连接本机独立控制器')
        with requests.Session() as session:
            session.trust_env=False
            try:
                response=session.post(config['controller_url']+'/api/display',
                    headers={'Authorization':'Bearer '+config['controller_token']},
                    json={'action':action,**(body or {})},timeout=(2,25))
            except requests.Timeout:
                raise ValueError('请求超时，结果尚未确认；请刷新当前分辨率，不要重复提交') from None
            except requests.ConnectionError:
                raise ValueError('独立 GA 执行器未连接，请先启动执行器') from None
        value=response.json()
        if not response.ok:
            raise ValueError(value.get('error','显示配置请求失败'))
        return value
