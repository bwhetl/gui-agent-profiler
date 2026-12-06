"""只读直播与浏览器录像验收；不发送虚拟机键鼠。"""
import json,time
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'results/insight_demo_20261105';OUT.mkdir(parents=True,exist_ok=True)
config=json.loads((ROOT/'state/workbench.json').read_text(encoding='utf-8'))
with sync_playwright() as p:
 browser=p.chromium.launch(headless=True)
 page=browser.new_page(viewport={'width':1600,'height':1000},accept_downloads=True,bypass_csp=True)
 errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
 page.goto(f"http://127.0.0.1:{config['port']}/live.html#token={config['token']}")
 page.wait_for_function("document.getElementById('status').textContent==='已连接'",timeout=60000)
 page.wait_for_function("document.querySelector('#screen canvas')?.width>100",timeout=20000)
 page.screenshot(path=str(OUT/'live.png'))
 page.locator('#record-start').click();(OUT/'recording.ready').write_text('ready');
 for _ in range(900):
  if (OUT/'recording.stop').exists():break
  page.wait_for_timeout(1000)
 with page.expect_download(timeout=20000) as item:page.locator('#record-stop').click()
 download=item.value;download.save_as(OUT/'live.webm')
 size=page.locator('#screen canvas').evaluate('(c)=>[c.width,c.height]')
 assert (OUT/'live.webm').stat().st_size>1000
 # 通过浏览器解码生成的视频，核对媒体尺寸与时长，并保存解码后的一帧。
 result=page.evaluate('''async()=>{const v=document.createElement('video');v.src=document.getElementById('record-download').href;v.muted=true;await new Promise((ok,no)=>{v.onloadeddata=ok;v.onerror=no});await v.play();await new Promise(r=>setTimeout(r,100));const c=document.createElement('canvas');c.width=v.videoWidth;c.height=v.videoHeight;c.getContext('2d').drawImage(v,0,0);v.pause();return {size:[v.videoWidth,v.videoHeight],frame:c.toDataURL('image/png'),duration:v.duration}}''')
 import base64
 (OUT/'decoded.png').write_bytes(base64.b64decode(result.pop('frame').split(',')[1]))
 assert result['size']==size
 assert not errors,errors
 (OUT/'verification.json').write_text(json.dumps({'passed':True,'canvas':size,'decoded':result,'bytes':(OUT/'live.webm').stat().st_size,'page_errors':errors},ensure_ascii=False,indent=2),encoding='utf-8')
 print('Insight演示录像保存并解码通过，尺寸：',size)
 browser.close()

