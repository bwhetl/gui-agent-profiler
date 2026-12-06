"""完全合成的已有地图与同事交班卡。"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
import json, hashlib,sys
HERE=Path(__file__).resolve().parent

from runtime import editor
VIEW=(1024,720)
FLAGS=['--disable-blink-features=FileSystemAccessLocal']
DRAFT='forum-review-v2.svg'
FINAL='forum-public-v3.svg'
MASTER='forum-master-v1.svg'
DATA=HERE/'briefing'
def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def dump(path,data):
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')
    temp.replace(path)
def write_briefing():
    DATA.mkdir(exist_ok=True)
    def text(i,x,y,s,size=14,weight='normal',color='#263d4b'):
        return f'<text id="{i}" x="{x}" y="{y}" font-family="Arial" font-size="{size}" font-weight="{weight}" fill="{color}">{s}</text>'
    def box(i,x,y,w,h,fill,stroke='none',sw=1):
        return f'<rect id="{i}" x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>'
    def circle(i,x,y,r,fill,stroke='none',sw=1):
        return f'<circle id="{i}" cx="{x}" cy="{y}" r="{r}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>'
    els=[box('page',0,0,640,380,'#f7f6f0'),text('heading',24,36,'HARBOR FORUM',26,'bold'),text('subheading',24,57,'SATURDAY  /  Visitor arrival map',15),
         box('rule',24,71,592,2,'#536977'),box('walk',105,203,430,11,'#dbd4c4'),box('walk2',315,204,10,72,'#dbd4c4'),
         box('west',43,92,175,100,'#ffff00','#415865',2),box('east',418,92,175,100,'#ffffff','#415865',2),
         text('westname',80,148,'WEST HALL',18,'bold'),text('eastname',455,148,'EAST HALL',18,'bold')]
    for id,x,y,name in [('w',130,208,'WEST DOOR'),('e',505,208,'EAST DOOR'),('s',320,266,'SOUTH LOBBY')]:
        els.extend([circle('ring'+id,x,y,12,'#fff','#41606e',2),text('door'+id,x-(44 if id!='s' else 53),y+36,name,13)])
    els.extend([box('safetypanel',28,262,155,41,'#e5f0e8','#6a8a79'),text('safety',38,287,'FIRE EXIT   →',16,'bold','#345f48'),
                box('key',451,253,163,57,'#eeebe1'),box('legendroom',461,263,16,12,'#ffff00','#415865'),
                text('legendactivity',485,274,'Forum room',12),circle('legendbadge',469,292,6,'#dd542c'),text('legenddesk',485,296,'Arrival desk',12),
                circle('desk',130,208,8,'#dd542c'),
                box('band',0,323,640,57,'#273e50'),text('footer',24,360,'CHECK-IN / WEST DOOR',21,'bold','#ffffff')])
    (DATA/MASTER).write_text('<svg xmlns="http://www.w3.org/2000/svg" width="640" height="380"><g class="layer"><title>Visitor map</title>'+''.join(els)+'</g></svg>',encoding='utf8')
    def card(name,title,rows):
        im=Image.new('RGB',(640,226),'#f7f6f0');dr=ImageDraw.Draw(im)
        normal=ImageFont.truetype('C:/Windows/Fonts/arial.ttf',18)
        bold=ImageFont.truetype('C:/Windows/Fonts/arialbd.ttf',24)
        dr.rectangle((0,0,640,8),fill='#1c6066');dr.text((22,23),title,font=bold,fill='#203946')
        for i,row in enumerate(rows):dr.text((24,67+30*i),row,font=normal,fill='#263d4b')
        im.save(DATA/name)
    card('shift-brief.png','From Nina   /   Friday handover',[
        'The yellow room hosts the forum. White means available.',
        'The orange desk belongs inside a labeled door ring.',
        'Friday master: West Hall, arrivals via West Door.',
        'Keep the fire-exit sign, door labels and legend intact.',
        'Save a review copy before the duty manager replies.'])
    card('dispatch.png','Duty manager   /   steward update',[
        'East Hall is confirmed. Crew need its door for equipment.',
        'Public check-in must move to the South Lobby.',
        'Update the orange arrival desk and the printed CHECK-IN line.',
        'Keep East Hall active. The fire-exit sign stays as drawn.',
        'Publish the amended copy, then reopen it before handoff.'])
if __name__=='__main__':write_briefing()

