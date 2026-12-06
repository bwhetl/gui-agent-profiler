import RFB from '/vendor/novnc/core/rfb.js';
import {LiveRecorder} from '/live-recorder.js';
const $=id=>document.getElementById(id), viewport=$('viewport'), screen=$('screen');
let token=sessionStorage.getItem('ga-workbench-token')||'', rfb, size=[0,0], fit=true, scale=1, generation=0;
const params=new URLSearchParams(location.hash.slice(1));
if(params.has('token')){token=params.get('token');sessionStorage.setItem('ga-workbench-token',token);history.replaceState(null,'',location.pathname);}
async function api(path,method='GET',body={}){
  const r=await fetch(path,{method,headers:{'X-GA-Token':token,...(method==='POST'?{'Content-Type':'application/json'}:{})},...(method==='POST'?{body:JSON.stringify(body)}:{})});
  const value=await r.json();
  if(!r.ok){const error=Error(value.error||'连接失败');error.status=r.status;throw error;}
  return value;
}
function showAccessMessage(error){
  const notice=document.createElement('p');
  notice.className='live-notice';notice.setAttribute('role','status');notice.textContent=error.message;
  viewport.replaceChildren(notice);document.body.classList.add('live-unavailable');
}
function layout(){
  if(!size[0])return;
  if(fit)scale=Math.min(viewport.clientWidth/size[0],viewport.clientHeight/size[1]);
  screen.style.width=Math.round(size[0]*scale)+'px';screen.style.height=Math.round(size[1]*scale)+'px';
  screen.style.margin=fit?'0 auto':'0';
  $('zoom').textContent=Math.round(scale*100)+'%';$('dimensions').textContent=size.join(' × ');
}
function zoom(factor){fit=false;scale=Math.max(.1,Math.min(4,scale*factor));layout();}
const canvasObserver=new MutationObserver(()=>{
  const c=screen.querySelector('canvas');
  if(c&&c.width>0&&c.height>0&&(c.width!==size[0]||c.height!==size[1])){size=[c.width,c.height];layout();}
});
canvasObserver.observe(screen,{subtree:true,childList:true,attributes:true,attributeFilter:['width','height']});
new ResizeObserver(()=>{if(fit)layout();}).observe(viewport);
const recorder=new LiveRecorder({
  canvas:()=>screen.querySelector('canvas'),start:$('record-start'),stop:$('record-stop'),status:$('record-status'),download:$('record-download'),
  lock:active=>{
    for(const id of ['reconnect','display-open','vm-connect'])$(id).disabled=active;
    if(window.parent!==window)window.parent.postMessage({type:'ga-live-recording',active},location.origin);
  }
});
async function connect(){
  if(recorder.active)throw Error('请先停止录制');
  const id=++generation,previous=rfb;rfb=null;$('status').textContent='连接中';
  if(previous){
    await new Promise(resolve=>{
      const timer=setTimeout(resolve,2000);
      previous.addEventListener('disconnect',()=>{clearTimeout(timer);resolve();},{once:true});
      previous.disconnect();
    });
  }
  if(id!==generation)return;
  screen.replaceChildren();size=[0,0];
  try{
    const info=await api('/api/live/info'), ticket=await api('/api/live/ticket','POST');if(id!==generation)return;
    $('name').textContent=info.name;
    $('display-open').hidden=!info.display_configurable;
    $('vm-connect').hidden=!info.vm_configurable;
    const url=new URL('/live',location.href);url.protocol=location.protocol==='https:'?'wss:':'ws:';url.port=info.ws_port;url.searchParams.set('ticket',ticket.ticket);
    const client=new RFB(screen,url.href,{credentials:{password:info.password},serverCursor:true});rfb=client;
    client.viewOnly=true;client.resizeSession=false;client.scaleViewport=true;client.focusOnClick=false;
    client.addEventListener('connect',()=>{if(id===generation)$('status').textContent='已连接';});
    client.addEventListener('disconnect',e=>{if(id===generation){$('status').textContent=e.detail.clean?'已断开':'连接中断，点击重连';recorder.finish('连接断开');}});
    client.addEventListener('securityfailure',()=>{if(id===generation)$('status').textContent='观看认证失败';});
  }catch(e){if(id===generation)$('status').textContent=e.message;}
}
$('fit').onclick=()=>{fit=true;layout();};$('native').onclick=()=>{fit=false;scale=1;layout();};
$('minus').onclick=()=>zoom(1/1.2);$('plus').onclick=()=>zoom(1.2);$('reconnect').onclick=connect;
$('fullscreen').onclick=()=>document.fullscreenElement?document.exitFullscreen():document.documentElement.requestFullscreen();
viewport.addEventListener('wheel',e=>{e.preventDefault();zoom(e.deltaY<0?1.1:1/1.1);},{passive:false});
let drag;
viewport.addEventListener('pointerdown',e=>{if(e.button!==0)return;drag=[e.clientX,e.clientY,viewport.scrollLeft,viewport.scrollTop];viewport.classList.add('dragging');viewport.setPointerCapture(e.pointerId);e.preventDefault();},true);
viewport.addEventListener('pointermove',e=>{if(drag){viewport.scrollLeft=drag[2]+drag[0]-e.clientX;viewport.scrollTop=drag[3]+drag[1]-e.clientY;}},true);
viewport.addEventListener('pointerup',()=>{drag=null;viewport.classList.remove('dragging');},true);viewport.addEventListener('pointercancel',()=>{drag=null;viewport.classList.remove('dragging');},true);
window.addEventListener('pagehide',()=>{recorder.finish('离开页面');rfb?.disconnect();});
window.addEventListener('beforeunload',e=>{if(recorder.active){e.preventDefault();e.returnValue='';}});
let displayInfo=null,displayLoading=false,displayApplying=false;
const modeValue=mode=>mode.width+'x'+mode.height;
function updateDisplayControls(){
  $('display-mode').disabled=displayLoading||displayApplying||!displayInfo;
  $('display-apply').disabled=displayLoading||displayApplying||!displayInfo||$('display-mode').value===modeValue(displayInfo.current);
  $('display-refresh').disabled=displayLoading||displayApplying;$('display-close').disabled=displayApplying;
}
function displayMessage(text,error=false){$('display-message').textContent=text;$('display-message').classList.toggle('error',error);}
async function loadDisplay(){
  displayLoading=true;displayInfo=null;updateDisplayControls();$('display-current').textContent='读取中…';
  try{
    const info=await api('/api/live/display');displayInfo=info;
    $('display-mode').replaceChildren(...info.modes.map(mode=>new Option(mode.width+' × '+mode.height,modeValue(mode))));
    $('display-mode').value=modeValue(info.current);$('display-current').textContent='当前：'+info.current.width+' × '+info.current.height;
    displayMessage('修改即时生效，不需要重启。');
  }catch(error){$('display-current').textContent='暂不能调整';$('display-mode').replaceChildren();displayMessage(error.message,true);}
  finally{displayLoading=false;updateDisplayControls();}
}
$('display-open').onclick=()=>{$('display-dialog').showModal();loadDisplay();};
$('display-refresh').onclick=loadDisplay;$('display-close').onclick=()=>$('display-dialog').close();
$('display-dialog').addEventListener('cancel',event=>{if(displayApplying)event.preventDefault();});
$('display-mode').onchange=updateDisplayControls;
$('display-apply').onclick=async()=>{
  if(displayLoading||displayApplying||!displayInfo)return;
  const [width,height]=$('display-mode').value.split('x').map(Number);
  displayApplying=true;updateDisplayControls();displayMessage('正在切换…');
  try{
    const result=await api('/api/live/display','POST',{width,height});displayInfo.current=result.current;
    $('display-current').textContent='当前：'+result.current.width+' × '+result.current.height;
    displayMessage('已切换为 '+result.current.width+' × '+result.current.height);
  }catch(error){displayMessage(error.message,true);displayInfo=null;}
  finally{displayApplying=false;updateDisplayControls();}
};
async function startVm(){
  $('vm-connect').disabled=true;
  try{
    let state=await api('/api/live/vm','POST');
    while(state.busy){
      $('status').textContent=state.message;
      await new Promise(resolve=>setTimeout(resolve,1000));
      state=await api('/api/live/vm');
    }
    if(!state.ready)throw Error(state.message);
    await connect();
  }catch(error){$('status').textContent=error.message;}
  finally{$('vm-connect').disabled=false;}
}
$('vm-connect').onclick=startVm;
async function initialize(){
  try{
    const info=await api('/api/live/info');
    $('vm-connect').hidden=!info.vm_configurable;
    if(info.vm_configurable)await startVm();else await connect();
  }catch(error){if(error.status===403)showAccessMessage(error);else $('status').textContent=error.message;}
}
initialize();

$('live-annotate').hidden=window.parent!==window&& !document.fullscreenElement;
document.addEventListener('fullscreenchange',()=>{$('live-annotate').hidden=window.parent!==window&&!document.fullscreenElement;});
$('live-annotate').onclick=()=>{if(window.parent!==window)window.parent.postMessage({type:'ga-annotate'},location.origin);else location.href='/?live=1&annotate=1';};
