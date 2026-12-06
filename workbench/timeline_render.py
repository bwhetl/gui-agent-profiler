"""既有时间线 UI 的单文件离线渲染；无服务、无第三方依赖。"""
import json
from pathlib import Path

PAGE = Path(__file__).resolve().parent / 'static/timeline'


def json_for_html(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).translate(
        str.maketrans({'<':r'\u003c','>':r'\u003e','&':r'\u0026','\u2028':r'\u2028','\u2029':r'\u2029'}))


def render_offline(payload, banner):
    """payload 必须是已筛选的事件/受控图片；banner 由调用者提供固定文案。"""
    html = (PAGE/'index.html').read_text(encoding='utf-8')
    html = html.replace('<link rel="stylesheet" href="/style.css" />', '<style>'+(PAGE/'style.css').read_text(encoding='utf-8')+'</style>')
    html = html.replace('<script src="/app.js" defer></script>', '')
    csp = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src blob: data:; connect-src 'none'; object-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'"
    html = html.replace('<meta charset="utf-8" />', '<meta charset="utf-8" /><meta http-equiv="Content-Security-Policy" content="'+csp+'" />')
    html = html.replace('<title>GA 耗时分析</title>', '<title>agent 会话离线时间线</title>')
    html = html.replace('</header>', '</header>'+banner)
    code = (PAGE/'app.js').read_text(encoding='utf-8').replace('</script', '<\\/script')
    return html.replace('</body>', '<script id="offline-data" type="application/json">'+json_for_html(payload)+'</script><script>'+code+'</script></body>')
