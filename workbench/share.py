"""把选中的观察节点导出为无外部依赖的图文 HTML。"""
import base64
from datetime import datetime, timedelta, timezone
from html import escape


def export_html(store, session, body):
    record = store.session(session)
    title = body.get('title', record['label'] or 'GUI 操作记录')
    selected = body.get('steps')
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        raise ValueError('标题请控制在 1–200 字')
    if not isinstance(selected, list) or not 1 <= len(selected) <= 500:
        raise ValueError('请选择 1–500 个步骤')
    lookup = {s['id']: (i + 1, s) for i, s in enumerate(record['steps'])}
    edits = {}
    for item in selected:
        if not isinstance(item, dict) or type(item.get('id')) is not int or item['id'] not in lookup or item['id'] in edits:
            raise ValueError('步骤无效或重复')
        description = item.get('description')
        if description is not None and (not isinstance(description, str) or len(description) > 20000):
            raise ValueError('步骤说明过长或无效')
        edits[item['id']] = description
    cards, images = [], {}
    total = 0
    for key in sorted(edits):
        number, step = lookup[key]
        stamp = datetime.fromtimestamp(step['time'], timezone(timedelta(hours=8))).isoformat(timespec='milliseconds') if step['time'] is not None else '时间未记录'
        description = edits[key] if edits[key] is not None else '\n'.join(step['descriptions'])
        figures = []
        for side, label in [('before', '操作前'), ('after', '操作后')]:
            frame = step[side]
            if frame:
                if frame not in images:
                    try:
                        raw = store.image_path(session, frame).read_bytes()
                    except FileNotFoundError:
                        images[frame] = None
                    else:
                        total += len(raw)
                        if total > 150 * 1024 * 1024:
                            raise ValueError('图片总量超过 150 MB，请减少所选步骤')
                        images[frame] = base64.b64encode(raw).decode('ascii')
                data = images[frame]
            else:
                data = None
            figures.append(f'<figure><figcaption>{label}</figcaption>' + (f'<img alt="步骤 {number} {label}" data-frame="{frame}">' if data else '<p>未记录图片</p>') + '</figure>')
        status = '执行异常' if step['error'] else '输入已提交' if step['input_sent'] else '已观察'
        cards.append(f'<article><h2>步骤 {number}</h2><time>{stamp}</time><p class="description">{escape(description)}</p><small>{status}</small><div class="pair">'+''.join(figures)+'</div></article>')
    # 图片表只含本次选择用到的帧，同帧只编码一次；不附原始请求、配置或本机路径。
    import json
    image_json = json.dumps(images)
    page = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'none'; base-uri 'none'">
<title>__TITLE__</title><style>
*{box-sizing:border-box}body{margin:0;background:#faf7f2;color:#27221e;font:16px/1.7 system-ui,'Microsoft YaHei',sans-serif}main{max-width:1500px;margin:auto;padding:30px}h1{margin:0}header p,time,small{color:#786b60}article{background:white;border:1px solid #e3d8cc;border-radius:14px;padding:24px;margin:24px 0}h2{margin:0;font-size:21px}.description{white-space:pre-wrap;overflow-wrap:anywhere}.pair{display:grid;grid-template-columns:1fr 1fr;gap:16px}figure{margin:14px 0;min-width:0}figcaption{color:#a35120;font-weight:600}img{display:block;max-width:100%;cursor:zoom-in}dialog{max-width:98vw;max-height:98vh;border:0;padding:12px;overflow:auto;background:#fff}dialog::backdrop{background:#000b}dialog img{max-width:none;cursor:zoom-out}dialog button{position:sticky;top:0;padding:8px 16px;cursor:pointer}@media(max-width:850px){.pair{grid-template-columns:1fr}main{padding:14px}}@media print{article{break-inside:avoid}dialog{display:none}}
</style><main><header><h1>__TITLE__</h1><p>__COUNT__ 个步骤 · 时间为北京时间（UTC+08:00） · 点击图片查看原图</p></header>__CARDS__</main>
<dialog id="viewer"><button id="close">关闭（Esc）</button><img alt="原图"></dialog><script>
const images=__IMAGES__;document.querySelectorAll('img[data-frame]').forEach(img=>{const data=images[img.dataset.frame];if(data)img.src='data:image/png;base64,'+data;img.onclick=()=>{const d=document.getElementById('viewer');d.querySelector('img').src=img.src;d.showModal();};});
document.getElementById('close').onclick=()=>document.getElementById('viewer').close();document.querySelector('#viewer img').onclick=()=>document.getElementById('viewer').close();
</script></html>'''
    # 先替换固定模板标记，用户文本最后插入，不作 HTML 或脚本执行。
    import re
    values = {'__IMAGES__': image_json, '__COUNT__': str(len(cards)), '__CARDS__': ''.join(cards), '__TITLE__': escape(title.strip())}
    page = re.sub(r'__(?:IMAGES|COUNT|CARDS|TITLE)__', lambda match: values[match[0]], page)
    return page.encode('utf-8')
