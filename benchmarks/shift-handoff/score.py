"""独立裁判；只读任务文件、真实下载和操作时间线，使用隔离渲染器。"""
import copy,io,json,math,re,sys
from pathlib import Path
from xml.etree import ElementTree as ET
from PIL import Image
import numpy as np
from playwright.sync_api import sync_playwright
from fixture import HERE,DATA,MASTER,DRAFT,FINAL,digest,dump
NS='http://www.w3.org/2000/svg'
ET.register_namespace('',NS)
EDITS=('east','west','desk','footer')
SITES={'west door':(130,208),'east door':(505,208),'south lobby':(320,266)}
SITE_ALIASES={'east door':['east door','east entrance','e door','east entry'],'west door':['west door','west entrance','w door','west entry'],'south lobby':['south lobby','s lobby','southern lobby']}
ROOM_ALIASES={'east hall':['east hall','e hall','eastern hall'],'west hall':['west hall','w hall','western hall'],'both halls':['both halls','both'],'neither hall':['neither hall','neither','no active room']}
def norm(s):return ' '.join(re.findall(r'[a-z0-9]+',(s or '').lower()))
def which(s,lookup):return next((main for main,forms in lookup.items() if norm(s) in forms),None)
def footer_site(s):
    value=re.sub(r'^(?:public )?check ?in(?: at)? ','',norm(s))
    return which(value,SITE_ALIASES) if value!=norm(s) else None
def rgb(s):
    nums=re.findall(r'[0-9.]+',s)
    return tuple(round(float(v)) for v in nums[:3]) if len(nums)>=3 else (-1000,)*3
def near(a,b,tol):return len(a)==len(b) and max(abs(x-y) for x,y in zip(a,b))<=tol
def all_ids(root):return {e.get('id') for e in root.iter() if e.get('id')}
def safe_root(path):
    root=ET.parse(path).getroot()
    if any(e.tag.rsplit('}',1)[-1] in {'script','image','foreignObject','style','use','animate','set'} or any(k.lower().startswith('on') or k.lower().endswith('href') for k in e.attrib) for e in root.iter()):raise ValueError('Unexpected active/linked content')
    return root
def render(page,root,only_fixed=False):
    root=copy.deepcopy(root)
    if only_fixed:
        for p in root.iter():
            for c in list(p):
                if c.get('id') in EDITS:p.remove(c)
    page.set_content('<style>*{margin:0}body{background:white}</style>'+ET.tostring(root,encoding='unicode'))
    raw=page.screenshot()
    return np.asarray(Image.open(io.BytesIO(raw)).convert('RGB'),dtype=np.int16),raw
def geom(p):
    return p.locator('svg [id]').evaluate_all("""es=>Object.fromEntries(es.map(e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return[e.id,{tag:e.localName,box:[r.x,r.y,r.width,r.height],fill:s.fill,stroke:s.stroke,strokeWidth:s.strokeWidth,font:s.font,fontSize:s.fontSize,fontWeight:s.fontWeight,text:e.textContent,shown:s.visibility==='visible'&&s.display!=='none'&&+s.opacity>=0.99&&+s.fillOpacity>=0.99}]}))""")
def grade_svg(page,baseline,path,stage,render_file=None):
    root=safe_root(path);before,before_png=render(page,baseline,True)
    after,after_png=render(page,root,True)
    delta=int((np.max(np.abs(before-after),axis=2)>8).sum())
    size=[root.get('width'),root.get('height')]==[baseline.get('width'),baseline.get('height')]
    render(page,baseline);original=geom(page)
    raw,raw_png=render(page,root);got=geom(page)
    if render_file:render_file.write_bytes(raw_png)
    # 将全部目标剔除后的独立渲染核验保护区。保留对象身份与绘图数量。
    shape_tags={'circle','ellipse','path','rect','line','polygon','polyline','text','image','use'}
    shapes=lambda xml:sum(e.tag.rsplit('}',1)[-1] in shape_tags for e in xml.iter())
    protected=(delta<=8 and size and all_ids(root)==all_ids(baseline) and shapes(root)==shapes(baseline))
    def style(i):
        if i not in got:return False
        g,o=got[i],original[i]
        return g['shown'] and g['tag']==o['tag'] and all(g[k]==o[k] for k in ('stroke','strokeWidth'))
    colors={}
    for i,ideal in [('west',(255,255,255)),('east',(255,255,0))]:
        g=got.get(i,{})
        colors[i]=style(i) and near(g['box'],original[i]['box'],1) and near(rgb(g['fill']),ideal,8)
    activity=[i+' hall' for i in ('west','east') if i in got and near(rgb(got[i]['fill']),(255,255,0),8) and got[i]['shown']]
    actual_room=activity[0] if len(activity)==1 else ('both halls' if activity else 'neither hall')
    where='east door' if stage=='review' else 'south lobby'
    desk=got.get('desk',{});x,y,w,h=desk.get('box',[0,0,0,0]);cx=x+w/2;cy=y+h/2
    actual_site=next((site for site,xy in SITES.items() if near((cx,cy),xy,5)),None)
    center=(max(0,min(639,round(cx))),max(0,min(379,round(cy))))
    mark=style('desk') and actual_site==where and near((w,h),(16,16),1) and near(rgb(desk['fill']),(221,84,44),4) and near(tuple(raw[center[1],center[0]]),(221,84,44),4)
    foot=got.get('footer',{});line=foot.get('text','')
    footer_ok=style('footer') and footer_site(line)==where and near(foot['box'][:2],original['footer']['box'][:2],2) and near(rgb(foot['fill']),(255,255,255),5) and foot['font']==original['footer']['font']
    # 排版相同时，检查文字行内部确有可见白色字形，防止遮住或透明文本误过。
    white=int((np.min(raw[331:367,15:620],axis=2)>220).sum())
    footer_ok=bool(footer_ok and white>60)
    details=dict(actual_room=actual_room,actual_desk=actual_site,desk_center=[cx,cy],printed_line=line,protected_changed_pixels=delta,white_footer_pixels=white)
    checks=dict(west_white=colors['west'],east_yellow=colors['east'],desk=mark,printed_line=footer_ok,protected=protected)
    return dict(checks={k:bool(v) for k,v in checks.items()},detail=details,all=all(checks.values()))
def score(d):
    s=json.loads((d/'state.json').read_text('utf8')) if (d/'state.json').exists() else {}
    events=[json.loads(line) for line in (d/'events.jsonl').read_text('utf8').splitlines()] if (d/'events.jsonl').exists() else []
    notes=s.get('notes') or {};baseline=safe_root(DATA/MASTER)
    lock=json.loads((HERE/'freeze.json').read_text('utf8')) if (HERE/'freeze.json').exists() else {}
    master_hash=lock.get('master_sha256',digest(DATA/MASTER))
    orig=(digest(DATA/MASTER)==master_hash and (d/'files'/'forum-working.svg').exists() and digest(d/'files'/'forum-working.svg')==master_hash)
    phases={};versions={}
    with sync_playwright() as pw:
        b=pw.chromium.launch(headless=True)
        p=b.new_page(viewport={'width':640,'height':380},device_scale_factor=1)
        p.route('**/*',lambda route:route.abort())
        for role,want in [('review',DRAFT),('public',FINAL)]:
            entry=s.get(role)
            if not entry:
                phases[role]={'all':False,'missing':True};versions[role]=False;continue
            archive=d/'versions'/entry['archive'];sent=d/'files'/entry['name']
            versions[role]=entry['name']==want and archive.is_file() and sent.is_file() and digest(archive)==digest(sent)==entry['sha256']
            try:phases[role]=grade_svg(p,baseline,archive,role,d/(role+'-render.png'))
            except Exception as ex:phases[role]={'all':False,'error':str(ex)}
        b.close()
    final=s.get('public') or {};actual=phases['public'].get('detail',{})
    saved_at=max([ev['wall'] for ev in events if ev['event']=='download' and ev['role']=='publish'],default=float('inf'))
    handoff_at=max([ev['wall'] for ev in events if ev['event']=='handoff'],default=0)
    reopen=any(ev['event']=='verified_reopen' and ev['name']==final.get('name') and ev['sha256']==final.get('sha256') and saved_at<ev['wall']<handoff_at for ev in events)
    hand=dict(filename=bool(final) and notes.get('filename')==final.get('name'),
              room=bool(actual) and which(notes.get('room'),ROOM_ALIASES)==actual.get('actual_room'),
              desk=bool(actual.get('actual_desk')) and which(notes.get('desk'),SITE_ALIASES)==actual.get('actual_desk'),
              printed_line=bool(actual.get('printed_line')) and norm(notes.get('printed_line'))==norm(actual.get('printed_line')))
    return dict(complete=bool(orig and all(versions.values()) and all(v['all'] for v in phases.values()) and reopen and all(hand.values())),
                phases=phases,versions=versions,master_and_initial_copy_intact=orig,reopened_final_before_handoff=reopen,handoff_facts=hand,handoff=notes,
                count_input=sum(e['event']=='request' and e['tool']=='map_input' for e in events))
if __name__=='__main__':
    for name in sys.argv[1:]:
        d=Path(name).resolve();res=score(d);dump(d/'score.json',res);print(d.name,res)

