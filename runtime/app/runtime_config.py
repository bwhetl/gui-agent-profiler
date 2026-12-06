"""独立运行时配置：地址与本地路径在启动前统一检查。"""
from pathlib import Path
from urllib.parse import urlsplit
import uuid

VERSION = '0.2.0'
RUNTIME_KIND = 'ga-windows-independent'


def validate_config(value):
    value = dict(value)
    value['vm_id'] = str(uuid.UUID(value['vm_id']))
    value['service_id'] = str(uuid.UUID(value['service_id']))
    url = urlsplit(value['controller_url'])
    if (url.scheme != 'http' or url.hostname != '127.0.0.1' or not url.port or url.path
            or url.query or url.fragment or url.username or url.password):
        raise ValueError('控制器只允许 http://127.0.0.1:端口 的根地址')
    for key in ('lease_root', 'records_root'):
        if not Path(value[key]).is_absolute():
            raise ValueError(key + ' 必须是绝对路径')
    token = value.get('controller_token', '')
    if not isinstance(token, str) or len(token) < 32 or not token.isascii() or any(c.isspace() for c in token):
        raise ValueError('请先准备至少 32 个字符的独立控制器认证令牌')
    timeout = value.get('session_timeout_s', 12)
    if type(timeout) not in (int, float) or not 6 <= timeout <= 60:
        raise ValueError('session_timeout_s 必须为 6～60 秒')
    value['session_timeout_s'] = timeout
    return value
