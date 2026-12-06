/* 本地工作台：只消费证据，页面交互不发送虚拟机输入。 */
'use strict';
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const state = {sessions:[], session:null, index:0, tab:'records', follow:false, overlays:true,
  images:{before:null,after:null}, imageLayout:'compare', zoom:1, native:false, center:[.5,.5], loadId:0, feedback:null, feedbackKey:null,
  annotations:[], items:[], activeItem:1, drawing:null, drawTool:'rect', annotationZoom:1, capture:null, sketch:null, build:'', polling:false, capturing:false,
  liveRecording:false, liveDownloadPending:false};
state.sharing=false;state.shareStarted=false;state.shareSelected=new Set();state.shareEdits=new Map();
const annotationColors=['#c35920','#167565','#3267b0','#875395','#a54d60','#77631c'];
const maxAnnotationZoom=8;
let token = sessionStorage.getItem('ga-workbench-token') || '';
function acceptToken() {
  const fragment=new URLSearchParams(location.hash.slice(1));
  if(!fragment.has('token'))return false;
  token=fragment.get('token');sessionStorage.setItem('ga-workbench-token',token);
  history.replaceState(null,'',location.pathname+location.search);return true;
}
acceptToken();
window.addEventListener('hashchange',()=>{if(acceptToken())location.reload();});
const initialLocation = new URLSearchParams(location.search);
const initialSession = initialLocation.get('session');
const timingParameters = ['source','key','at','lane','call','unlocated','clock','from','to'];
function timingSearch(params) {
  const result = new URLSearchParams();
  for(const name of timingParameters)if(params.has(name))result.set(name,params.get(name));
  return result;
}
let timingLocation = initialLocation.get('tab')==='timing' ? timingSearch(initialLocation) : new URLSearchParams();
function updateTimingLocation(open) {
  const url=new URL(location.href);
  if(!open&&url.searchParams.get('tab')!=='timing')return;
  for(const name of timingParameters)url.searchParams.delete(name);
  if(open){
    url.searchParams.set('tab','timing');
    for(const [name,value] of timingLocation)url.searchParams.set(name,value);
  }else url.searchParams.delete('tab');
  if(url.href!==location.href)history.replaceState(null,'',url);
}
const pictureCache = new Map();
const compactSidebar=matchMedia('(max-width:650px)');
let desktopSidebarVisible=true;
let sessionRequest=0, feedbackRequest=0, feedbackListScroll=0, feedbackListContent='';
let feedbackImages;
let toastTimer, pollTimer;
function toast(message) { $('toast').textContent=message; $('toast').hidden=false; clearTimeout(toastTimer); toastTimer=setTimeout(()=>$('toast').hidden=true,4000); }
async function api(path, options={}) {
  const response = await fetch(path, {...options, headers:{'X-GA-Token':token, ...(options.body?{'Content-Type':'application/json'}:{}),...options.headers}});
  if (!response.ok) {
    let message='请求失败'; try{message=(await response.json()).error || message;}catch{}
    const error=Error(message);error.status=response.status;throw error;
  }
  return response;
}
const json = async (path, options) => (await api(path,options)).json();
const shortDate = value => value ? new Date(value*1000).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}) : '时间未记录';
const timeOf = value => value ? new Date(value*1000).toLocaleTimeString('zh-CN',{hour12:false}) : '';
const statusName = value => ({running:'运行中',closed:'已结束',created:'未开始',start_failed:'启动失败',interrupted:'已中断',unverified:'状态未确认'}[value] || value || '未记录');
const currentStep = () => state.session?.steps[state.index];
function titleOf(row) { return row.label || ('执行记录 · '+shortDate(row.started)); }
function describe(step) { return step?.descriptions?.join('；') || '没有可回放步骤'; }
function showEntryNotice(message, retry=false) {
  clearInterval(pollTimer);
  document.querySelector('.shell').hidden=true;
  $('annotate').hidden=true;
  $('entry-message').textContent=message;
  $('entry-retry').hidden=!retry;
  $('entry-notice').hidden=false;
}
function reportError(error) {
  if(error.status===401){
    showEntryNotice('请在宿主机双击“打开GA工作台.cmd”进入。');
    return;
  }
  $('connection').textContent='连接异常';toast(error.message);
}

async function loadPicture(path) {
  if (pictureCache.has(path)) return pictureCache.get(path);
  const blob = await (await api(path)).blob();
  const image = new Image(), url=URL.createObjectURL(blob);
  try { image.src=url; await image.decode(); } finally { URL.revokeObjectURL(url); }
  pictureCache.set(path,image);
  while (pictureCache.size>14) pictureCache.delete(pictureCache.keys().next().value);
  return image;
}
function frameUrl(session, frame) { return '/api/image/'+encodeURIComponent(session)+'/'+encodeURIComponent(frame); }
function matchingSessions() {
  const search=$('search').value.trim().toLowerCase();
  return state.sessions.filter(row=>(titleOf(row)+' '+row.id).toLowerCase().includes(search) &&
    (row.status==='running' || (($('show-tests').checked||row.purpose!=='workbench_test') &&
    ($('show-empty').checked||row.frames>0||row.errors>0))));
}
function renderSessionGroup(group, rows) {
  const existing=new Map(Array.from(group.querySelectorAll('[data-session]'),button=>[button.dataset.session,button]));
  group.querySelector('.empty-note')?.remove();
  let next=group.firstElementChild;
  for(const row of rows){
    const button=existing.get(row.id)||document.createElement('button');
    existing.delete(row.id);
    const selected=row.id===state.session?.id;
    button.className='session-card'+(selected?' active':'');
    button.dataset.session=row.id;
    if(selected)button.setAttribute('aria-current','true');
    else button.removeAttribute('aria-current');
    const stats=row.actions+' 个动作 · '+row.frames+' 张截图'+(row.errors?' · '+row.errors+' 个异常':'')+(row.purpose==='workbench_test'?' · 自测':'');
    const tag=row.status==='running'?'running':row.status==='start_failed'?'error':'';
    const content='<span class="tag '+tag+'">'+esc(statusName(row.status))+'</span><strong>'+esc(titleOf(row))+'</strong><small>'+esc(stats)+'</small>';
    if(button.dataset.content!==content){button.innerHTML=content;button.dataset.content=content;}
    if(button!==next)group.insertBefore(button,next);
    next=button.nextElementSibling;
  }
  for(const button of existing.values())button.remove();
}
function renderSessions() {
  const rows=matchingSessions(), running=$('running-sessions'), history=$('session-list');
  const live=rows.filter(row=>row.status==='running');
  const signature=JSON.stringify(rows.map(r=>[r.id,r.label,r.status,r.actions,r.frames,r.errors,r.purpose]))+state.session?.id;
  if(history.dataset.signature===signature)return;
  history.dataset.signature=signature;
  renderSessionGroup(running,live);
  running.hidden=!live.length;
  renderSessionGroup(history,rows.filter(row=>row.status!=='running'));
  if(!rows.length)history.innerHTML='<p class="empty-note">暂无匹配记录</p>';
}
async function selectSession(id, stepId=null, navigate=true) {
  const request=++sessionRequest;
  let record;
  try{record=await json('/api/sessions/'+encodeURIComponent(id));}catch(error){
    if(request===sessionRequest)throw error;
    return;
  }
  if(request!==sessionRequest||state.capturing||!$('annotation-modal').hidden)return;
  if(state.session?.id!==id){
    state.sharing=false;state.shareStarted=false;state.shareSelected.clear();state.shareEdits.clear();
    state.imageLayout='compare';
    $('share-panel').hidden=true;$('share-panel').querySelector('details').open=false;
  }
  state.session=record;
  state.follow=stepId===null&&record.status==='running';
  state.index=state.follow ? Math.max(0,record.steps.length-1) :
    Math.max(0,record.steps.findIndex(s=>s.id===stepId));
  $('follow').checked=state.follow;
  state.zoom=1; state.center=[.5,.5];
  if(navigate)setTab('records');
  else if(state.tab==='records'){renderRecord();revealStep();}
  renderSessions();await loadStepImages();
}
function setTab(tab) {
  if(!$('sidebar-backdrop').hidden)setSidebar(false,true);
  if(state.tab==='feedback'&&tab!=='feedback'){
    releaseFeedbackImages();$('feedback-detail').hidden=true;
  }
  if(state.tab!==tab)sessionRequest++;
  $('routing-view').hidden=tab!=='routing';$('routing-tab').classList.toggle('active',tab==='routing');
  document.body.classList.toggle('timing-mode',tab==='timing'||tab==='infra');
  $('infra-view').hidden=tab!=='infra'; $('infra-catalog').hidden=tab!=='infra'; $('infra-tab').classList.toggle('active',tab==='infra');
  const here=new URL(location.href);
  if(here.searchParams.get('tab')==='infra'&&tab!=='infra'){here.searchParams.delete('tab');here.searchParams.delete('run');history.replaceState(null,'',here);}
  $('timing-view').hidden=tab!=='timing';$('timing-tab').classList.toggle('active',tab==='timing');
  state.tab=tab; $('record-view').hidden=tab!=='records'; $('feedback-view').hidden=tab!=='feedback';
  updateTimingLocation(tab==='timing');
  $('live-view').hidden=tab!=='live';$('live-tab').classList.toggle('active',tab==='live');
  const liveFrame=$('live-frame');
  if(tab!=='live'&&!state.liveRecording&&!state.liveDownloadPending)liveFrame.removeAttribute('src');
  $('annotate').hidden=false;$('help').hidden=tab==='live';
  $('records-tab').classList.toggle('active',tab==='records');
  $('feedback-tab').classList.toggle('active',tab==='feedback');
  if(tab==='infra'){
    document.body.classList.remove('focus-mode');$('title').textContent='自部署推理';$('subtitle').textContent='DSH 运行分析';
    const frame=$('infra-frame'),url=new URL(location.href);
    url.searchParams.set('tab','infra');
    if(infraRun)url.searchParams.set('run',infraRun);
    history.replaceState(null,'',url);
    if(!frame.hasAttribute('src'))frame.src='/selfhosted/?run='+encodeURIComponent(url.searchParams.get('run')||'');
    return;
  }
  if(tab==='routing'){document.body.classList.remove('focus-mode');$('title').textContent='会话队列';$('subtitle').textContent='查看设备占用和排队进度';if(!$('routing-frame').src)$('routing-frame').src='/routing.html';return;}
  if(tab==='timing'){
    document.body.classList.remove('focus-mode');$('title').textContent='耗时分析';$('subtitle').textContent='选择来源与运行记录，查看事件耗时';
    const frame=$('timing-frame');
    if(!frame.hasAttribute('src')){
      const params=new URLSearchParams(timingLocation);
      params.set('embedded','1');
      frame.src='/timing?'+params;
    }
    return;
  }
  if(tab==='live'){
    document.body.classList.remove('focus-mode');
    $('title').textContent='虚拟机直播';$('subtitle').textContent='独立桌面 · 只读观看';
    state.liveDownloadPending=false;
    if(!liveFrame.hasAttribute('src'))liveFrame.src='/live.html';
    return;
  }
  if(tab==='feedback') {
    document.body.classList.remove('focus-mode');
    $('title').textContent='界面反馈'; $('subtitle').textContent='把位置、图示和修改意见放在一起';
    return loadFeedback().catch(reportError);
  } else {renderRecord();revealStep();}
}
function setSidebar(visible, moveFocus=false) {
  if(!compactSidebar.matches)desktopSidebarVisible=visible;
  const drawer=visible&&compactSidebar.matches, toggle=$('toggle-sidebar');
  document.body.classList.toggle('sidebar-hidden',!visible);
  $('sidebar-backdrop').hidden=!drawer;
  $('workspace').inert=drawer;
  toggle.setAttribute('aria-expanded',String(visible));
  toggle.title=visible?'收起导航':'展开导航';
  toggle.setAttribute('aria-label',toggle.title);
  if(moveFocus)(drawer?$('hide-sidebar'):toggle).focus({preventScroll:true});
}
function renderRecordHeader() {
  const record=state.session;
  if(state.tab==='records') {
    $('title').textContent=record?titleOf(record):'执行记录';
    $('subtitle').textContent=record ? shortDate(record.started)+' · '+statusName(record.status)+' · '+record.steps.length+' 个观察节点' : '选择一条记录开始复盘';
  }
  $('run-status').textContent=record ? statusName(record.status) : '';
}
function renderRecord() {
  const record=state.session, step=currentStep();
  const waiting=record?.status==='running'&&!step;
  renderRecordHeader();
  renderImageLayout();
  $('position').textContent=record?.steps.length ? (state.index+1)+' / '+record.steps.length : '0 / 0';
  $('focus-prev').disabled=$('prev').disabled=!step||state.index===0;
  $('focus-next').disabled=$('next').disabled=!step||state.index>=record.steps.length-1;
  $('follow').disabled=!record;
  $('share-open').disabled=!record?.steps.length;
  const strip=$('step-strip'), scroll=strip.scrollLeft;
  strip.innerHTML=record?.steps.length ? record.steps.map((s,i)=>'<div class="step-choice">'+(state.sharing?'<input class="share-check" type="checkbox" data-share-id="'+s.id+'" aria-label="分享步骤 '+(i+1)+'" '+(state.shareSelected.has(s.id)?'checked':'')+'>':'')+'<button class="step-card '+(i===state.index?'active':'')+'" data-step="'+i+'" title="'+esc(describe(s))+'"><strong><span class="number">'+(i+1)+'</span>'+esc(s.descriptions[0])+'</strong><small>'+esc(timeOf(s.time))+' · '+(s.elapsed_s==null?'—':s.elapsed_s.toFixed(2)+' s')+(s.error?' · 异常':'')+'</small></button></div>').join('') : '<p class="empty-note">'+(waiting?'等待 agent 返回第一个观察节点':record?'这条记录还没有截图或异常步骤':'选择一条执行记录')+'</p>';
  strip.scrollLeft=scroll;
  updateShareCount();
  if(state.sharing){
    const description=$('share-description'), stepId=step?String(step.id):'';
    if(document.activeElement!==description||description.dataset.stepId!==stepId){
      description.value=state.shareEdits.get(step?.id)??step?.descriptions.join('\n')??'';
      description.dataset.stepId=stepId;
    }
  }
  if(step) {
    $('step-summary').innerHTML='<div class="time">'+esc(timeOf(step.time))+' · 工具用时 '+(step.elapsed_s==null?'—':step.elapsed_s.toFixed(2)+' s')+'</div><ol class="actions">'+step.descriptions.map(x=>'<li>'+(x.length>120?'<details><summary>'+esc(x.slice(0,120))+'… · 展开全文</summary><div class="full-action">'+esc(x)+'</div></details>':esc(x))+'</li>').join('')+'</ol>'+
      '<div class="receipt-box"><strong>'+(step.error?'执行异常':step.input_sent?'输入已提交':step.tool==='ga_observe'?'已观察':'已返回画面')+'</strong><p>'+esc(step.error || (step.input_sent?step.submitted_events+' 个输入事件；效果请对照图片核对':'截图 '+(step.size?step.size.join(' × '):'尺寸未记录')))+'</p></div>'+
      (step.window?'<p class="context-label">'+esc(step.window.title||'')+'</p>':'');
    const raw=$('step-raw'), content=JSON.stringify(step.raw,null,2)??'';
    if(raw.textContent!==content){raw.textContent=content;raw.scrollTop=0;}
  } else $('step-summary').innerHTML='<p class="empty-note">'+(waiting?'操作完成后会显示在这里':record?'暂无操作细节':'选择记录后查看操作细节')+'</p>';
  $('step-receipt').hidden=!step;
  $('focus-position').textContent='步骤 '+(step?state.index+1:0)+' / '+(record?.steps.length||0);
  $('focus-description').textContent=describe(step);
}
function revealStep() {
  const strip=$('step-strip'),card=strip.querySelector('.active');if(!card)return;
  const target=card.getBoundingClientRect(),container=strip.getBoundingClientRect();
  if(target.left<container.left)strip.scrollLeft-=container.left-target.left;
  else if(target.right>container.right)strip.scrollLeft+=target.right-container.right;
}
async function changeStep(delta, absolute=false) {
  if(!state.session?.steps.length) return;
  state.follow=false; $('follow').checked=false;
  state.index=Math.max(0,Math.min(state.session.steps.length-1,absolute?delta:state.index+delta));
  state.zoom=1;state.center=[.5,.5];renderRecord();
  revealStep();
  await loadStepImages();
}
async function loadStepImages() {
  const step=currentStep(), loadId=++state.loadId;
  state.images={before:null,after:null}; paintImages();
  if(!step){
    const message=state.session?.status==='running'?'等待首张截图':state.session?'暂无截图':'选择一条执行记录';
    for(const side of ['before','after'])$(side+'-stage').querySelector('.image-empty').textContent=message;
    return;
  }
  await Promise.all(['before','after'].map(async side=>{
    const frame=step[side], empty=$(side+'-stage').querySelector('.image-empty');
    empty.textContent=frame?'读取图片…':side==='before'?'首个观察节点，没有操作前截图':'该步骤未返回截图';
    if(!frame) {empty.hidden=false;return;}
    try {
      const image=await loadPicture(frameUrl(state.session.id,frame));
      if(loadId!==state.loadId) return;
      state.images[side]=image; empty.hidden=true; paintImages();
    }catch(error){
      if(loadId!==state.loadId) return;
      empty.textContent='图片读取失败 · 点击重试'; empty.hidden=false;toast(error.message);
    }
  }));
}
function drawAction(ctx, imageWidth, imageHeight, action, number, scale) {
  if(!action.point) return;
  const sx=currentStep()?.pixel_actions ? 1 : imageWidth/1000;
  const sy=currentStep()?.pixel_actions ? 1 : imageHeight/1000;
  const x=action.point[0]*sx,y=action.point[1]*sy;
  ctx.strokeStyle='#ffae67';ctx.fillStyle='#a84416';ctx.lineWidth=2/scale;
  const radius=12/scale;ctx.beginPath();ctx.arc(x,y,radius,0,Math.PI*2);ctx.fill();ctx.stroke();
  ctx.fillStyle='#fff';ctx.font='bold '+(11/scale)+'px sans-serif';ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillText(String(number),x,y);
  if(action.end_point) {
    const ex=action.end_point[0]*sx,ey=action.end_point[1]*sy;
    ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(ex,ey);ctx.stroke();
    ctx.beginPath();ctx.arc(ex,ey,7/scale,0,Math.PI*2);ctx.stroke();
  }
}
function geometry(side) {
  const canvas=$(side+'-canvas'), image=state.images[side];
  if(!image) return null;
  const w=canvas.clientWidth,h=canvas.clientHeight;
  const scale=state.native ? 1/(devicePixelRatio||1) : Math.min(w/image.naturalWidth,h/image.naturalHeight)*state.zoom;
  return {w,h,scale,x:w/2-state.center[0]*image.naturalWidth*scale,y:h/2-state.center[1]*image.naturalHeight*scale};
}
function renderImageLayout() {
  const step=currentStep(), pair=Boolean(step?.before&&step.after);
  const layout=pair?state.imageLayout:step?.before?'before':'after';
  $('comparison').classList.toggle('single-image',layout!=='compare');
  for(const [side,label] of [['before','操作前'],['after','操作后']]){
    $(side+'-panel').hidden=layout!=='compare'&&layout!==side;
    const button=$(side+'-layout'), expanded=layout===side;
    button.hidden=!pair;
    button.textContent=expanded?'返回并排':'单图查看';
    button.setAttribute('aria-label',expanded?'返回并排对比':'单独查看'+label+'截图');
  }
}
function paintImages() {
  for(const side of ['before','after']) {
    const canvas=$(side+'-canvas'), stage=$(side+'-stage'), ratio=devicePixelRatio||1;
    const w=stage.clientWidth,h=stage.clientHeight;
    if(!w||!h) continue;
    if(canvas.width!==Math.round(w*ratio)||canvas.height!==Math.round(h*ratio)){canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);}
    const ctx=canvas.getContext('2d');ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,w,h);
    stage.classList.toggle('zoomed',state.native||state.zoom>1);
    const image=state.images[side],empty=stage.querySelector('.image-empty');empty.hidden=!!image;
    $(side+'-size').textContent=image?image.naturalWidth+' × '+image.naturalHeight:'';
    if(!image) continue;
    const g=geometry(side);
    ctx.save();ctx.translate(g.x,g.y);ctx.scale(g.scale,g.scale);ctx.drawImage(image,0,0);
    if(state.overlays) (currentStep()?.actions||[]).forEach((a,i)=>drawAction(ctx,image.naturalWidth,image.naturalHeight,a,i+1,g.scale));
    ctx.restore();
  }
  $('native-size').classList.toggle('selected',state.native);
}
function fit(){state.zoom=1;state.native=false;state.center=[.5,.5];paintImages();}
function setFocus(value) {
  document.body.classList.toggle('focus-mode',value);
  if(!value&&state.tab==='records')revealStep();
  requestAnimationFrame(paintImages);
}
function bindImage(side) {
  const stage=$(side+'-stage');let drag=null;
  $(side+'-layout').onclick=()=>{
    state.imageLayout=state.imageLayout===side?'compare':side;
    renderImageLayout();
    paintImages();
  };
  stage.addEventListener('pointerdown',event=>{
    if(!state.images[side]) {loadStepImages();return;}
    drag={x:event.clientX,y:event.clientY,c:[...state.center],moved:false}; stage.setPointerCapture(event.pointerId);
  });
  stage.addEventListener('pointermove',event=>{
    if(!drag||!state.images[side]||(!state.native&&state.zoom<=1)) return;
    const g=geometry(side),image=state.images[side],dx=event.clientX-drag.x,dy=event.clientY-drag.y;
    if(Math.abs(dx)+Math.abs(dy)>4) drag.moved=true;
    state.center=[Math.max(0,Math.min(1,drag.c[0]-dx/(g.scale*image.naturalWidth))),Math.max(0,Math.min(1,drag.c[1]-dy/(g.scale*image.naturalHeight)))];
    paintImages();
  });
  stage.addEventListener('pointerup',event=>{
    if(!drag) return;
    if(!drag.moved && state.images[side]) {
      if(state.native||state.zoom>1) fit();
      else {
        const g=geometry(side),rect=stage.getBoundingClientRect(),image=state.images[side];
        state.center=[Math.max(0,Math.min(1,(event.clientX-rect.left-g.x)/(g.scale*image.naturalWidth))),Math.max(0,Math.min(1,(event.clientY-rect.top-g.y)/(g.scale*image.naturalHeight)))];
        state.zoom=2.2;paintImages();
      }
    }
    drag=null;
  });
  stage.addEventListener('pointercancel',()=>drag=null);
  stage.addEventListener('dblclick',fit);
  stage.addEventListener('wheel',event=>{
    event.preventDefault(); if(!state.images[side]) return;
    const before=geometry(side),rect=stage.getBoundingClientRect(),image=state.images[side];
    if(state.native){state.zoom=before.scale/Math.min(before.w/image.naturalWidth,before.h/image.naturalHeight);state.native=false;}
    const x=event.clientX-rect.left,y=event.clientY-rect.top;
    const ix=(x-before.x)/(before.scale*image.naturalWidth),iy=(y-before.y)/(before.scale*image.naturalHeight);
    state.zoom=Math.max(1,Math.min(12,state.zoom*Math.exp(-event.deltaY*.0018)));
    const after=geometry(side);
    state.center=[Math.max(0,Math.min(1,ix-(x-after.w/2)/(after.scale*image.naturalWidth))),Math.max(0,Math.min(1,iy-(y-after.h/2)/(after.scale*image.naturalHeight)))];
    if(state.zoom===1) state.center=[.5,.5];paintImages();
  },{passive:false});
  new ResizeObserver(paintImages).observe(stage);
}
function stroke(ctx,annotation,w,h) {
  const points=annotation.points.map(p=>[p[0]*w,p[1]*h]),a=points[0],b=points.at(-1);
  const color=annotationColors[(annotation.item_id-1)%annotationColors.length];
  ctx.strokeStyle=color;ctx.fillStyle=color;ctx.lineWidth=Math.max(3,w/550);ctx.lineCap='round';ctx.lineJoin='round';
  if(annotation.kind==='rect')ctx.strokeRect(a[0],a[1],b[0]-a[0],b[1]-a[1]);
  else {
    ctx.beginPath();ctx.moveTo(...a);for(const p of points.slice(1))ctx.lineTo(...p);ctx.stroke();
    if(annotation.kind==='arrow') {
      const angle=Math.atan2(b[1]-a[1],b[0]-a[0]),length=Math.max(15,w/80);
      ctx.beginPath();ctx.moveTo(...b);ctx.lineTo(b[0]-length*Math.cos(angle-.45),b[1]-length*Math.sin(angle-.45));
      ctx.moveTo(...b);ctx.lineTo(b[0]-length*Math.cos(angle+.45),b[1]-length*Math.sin(angle+.45));ctx.stroke();
    }
  }
  const radius=Math.max(13,w/120),x=Math.max(radius,a[0]),y=Math.max(radius,a[1]);
  ctx.beginPath();ctx.arc(x,y,radius,0,Math.PI*2);ctx.fill();ctx.strokeStyle='#fff';ctx.lineWidth=2;ctx.stroke();
  ctx.fillStyle='#fff';ctx.textAlign='center';ctx.textBaseline='middle';ctx.font='bold '+(radius*1.2)+'px sans-serif';ctx.fillText(String(annotation.item_id),x,y);
}
function saveActiveItem() {
  const item=state.items.find(i=>i.id===state.activeItem);
  if(item){item.description=$('feedback-text').value;item.scope=$('whole-page').checked?'page':'region';item.sketch=state.sketch;}
}
function renderComments() {
  $('comment-list').innerHTML=state.items.map(item=>{
    const count=state.annotations.filter(a=>a.item_id===item.id).length;
    return '<button class="comment-choice '+(item.id===state.activeItem?'selected':'')+'" data-comment="'+item.id+'"><span class="number-badge">'+item.id+'</span><span class="comment-preview">'+esc(item.description||'未填写意见')+'</span><small>'+(item.scope==='page'?'整张界面':count+' 处')+'</small></button>';
  }).join('');
  $('active-comment').textContent='意见 '+state.activeItem;
  $('delete-comment').disabled=state.items.length===1;
}
function renderSketch() {
  $('sketch-preview').hidden=!state.sketch;
  $('sketch-preview').innerHTML=state.sketch?'<img alt="当前意见的草图"><button class="text-button" id="remove-sketch">移除</button>':'';
  if(state.sketch) {
    $('sketch-preview').querySelector('img').src=state.sketch;
    $('remove-sketch').onclick=()=>{state.sketch=null;$('sketch').value='';saveActiveItem();renderSketch();};
  }
}
function selectComment(id) {
  saveActiveItem();state.activeItem=id;
  const item=state.items.find(i=>i.id===id);if(!item)return;
  $('feedback-text').value=item.description;$('whole-page').checked=item.scope==='page';state.sketch=item.sketch||null;
  $('sketch').value='';renderComments();renderSketch();
}
function layoutAnnotation() {
  const stage=$('annotation-stage'), canvas=$('annotation-canvas');
  if(!state.capture)return;
  const {width,height}=stage.getBoundingClientRect();
  if(!width||!height)return;
  const scale=Math.min(width/canvas.width,height/canvas.height)*state.annotationZoom;
  canvas.style.width=Math.floor(canvas.width*scale)+'px';
  canvas.style.height=Math.floor(canvas.height*scale)+'px';
  $('annotation-scale').textContent=Math.round(state.annotationZoom*100)+'%';
  $('annotation-minus').disabled=$('annotation-fit').disabled=state.annotationZoom===1;
  $('annotation-plus').disabled=state.annotationZoom===maxAnnotationZoom;
}
function zoomAnnotation(zoom, pointer) {
  const stage=$('annotation-stage'),canvas=$('annotation-canvas');
  if(!state.capture||state.drawing)return;
  const bounds=canvas.getBoundingClientRect(), view=stage.getBoundingClientRect();
  if(!bounds.width||!bounds.height)return;
  const x=pointer?.clientX??view.left+stage.clientWidth/2;
  const y=pointer?.clientY??view.top+stage.clientHeight/2;
  const relativeX=(x-bounds.left)/bounds.width,relativeY=(y-bounds.top)/bounds.height;
  state.annotationZoom=zoom<1.0001?1:Math.min(maxAnnotationZoom,zoom);
  layoutAnnotation();
  const resized=canvas.getBoundingClientRect();
  stage.scrollLeft+=resized.left+relativeX*resized.width-x;
  stage.scrollTop+=resized.top+relativeY*resized.height-y;
}
function paintAnnotation() {
  if(!state.capture)return;
  const canvas=$('annotation-canvas'),ctx=canvas.getContext('2d');
  ctx.clearRect(0,0,canvas.width,canvas.height);ctx.drawImage(state.capture,0,0);
  [...state.annotations,...(state.drawing?[state.drawing]:[])].forEach(a=>stroke(ctx,a,canvas.width,canvas.height));
  $('annotation-count').textContent=state.items.length+' 条意见 · '+state.annotations.length+' 处标注';
}
function hideClosedDetails(clone) {
  clone.querySelectorAll('details:not([open])').forEach(detail=>{
    [...detail.children].filter(child=>child.tagName!=='SUMMARY').forEach(child=>child.style.display='none');
  });
}
async function captureFrame(view, scale) {
  const frame=$(view+'-frame'), doc=frame.contentDocument, win=doc?.defaultView;
  if(!win||doc.URL==='about:blank'||doc.readyState==='loading'||!frame.clientWidth||!frame.clientHeight){
    throw Error((view==='timing'?'耗时分析':'直播')+'页面尚未就绪');
  }
  const width=frame.clientWidth, height=frame.clientHeight;
  const {scrollX,scrollY}=win;
  const picture=await html2canvas(doc.documentElement,{
    backgroundColor:view==='live'?'#252728':'#faf8f5',scale,width,height,windowWidth:width,windowHeight:height,
    scrollX,scrollY,x:scrollX,y:scrollY,logging:false,onclone:hideClosedDetails,
  });
  return picture.toDataURL('image/png');
}
async function startAnnotation() {
  if(state.capturing||!$('annotation-modal').hidden)return;
  const captureRoot=document.querySelector('.shell');
  const view=state.tab, record=view==='records'?state.session:null, step=record?currentStep():null, index=state.index;
  state.annotationOpener=document.activeElement;
  const button=$('annotate');button.disabled=true;state.capturing=true;
  captureRoot.inert=true;
  try {
    if(typeof html2canvas!=='function') throw Error('截图组件未加载，请刷新页面');
    if(document.fullscreenElement)await document.exitFullscreen();
    // 在打开标注层之前捕获浏览器画面，不调用宿主机截图/输入。
    const scale=Math.min(devicePixelRatio||1,2);
    const frameCapture=view==='live'||view==='timing'?await captureFrame(view,scale):null;
    const capture=await html2canvas(captureRoot,{
      backgroundColor:'#faf8f5',scale,width:innerWidth,height:innerHeight,
      windowWidth:innerWidth,windowHeight:innerHeight,logging:false,
      onclone:clone=>{
        const feedbackButton=clone.getElementById('annotate');
        feedbackButton.disabled=false;clone.querySelector('.shell').appendChild(feedbackButton);
        if(frameCapture){
          const frame=clone.getElementById(view+'-frame'),image=clone.createElement('img');
          image.src=frameCapture;image.style.cssText='width:100%;height:100%;object-fit:fill;display:block';frame.replaceWith(image);
        }
        hideClosedDetails(clone);
      }});
    const image=new Image();image.src=capture.toDataURL('image/png');await image.decode();
    state.capture=image;state.annotations=[];state.drawing=null;state.sketch=null;state.annotationZoom=1;
    state.items=[{id:1,description:'',scope:'region',sketch:null}];state.activeItem=1;
    state.feedbackContext={session:record?.id??null,step:step?.id??null,before:step?.before??null,after:step?.after??null,view};
    const canvas=$('annotation-canvas');canvas.width=image.naturalWidth;canvas.height=image.naturalHeight;
    $('feedback-text').value='';$('whole-page').checked=false;$('sketch').value='';$('feedback-error').textContent='';renderComments();renderSketch();
    $('feedback-context').textContent=(record?titleOf(record)+(step?' · 步骤 '+(index+1):''):$('title').textContent)+' · 版本 '+state.build.slice(0,6);
    $('annotation-modal').hidden=false;$('annotation-form').scrollTop=0;
    $('cancel-annotation').focus();
    layoutAnnotation();$('annotation-stage').scrollTo(0,0);paintAnnotation();
  }catch(error){captureRoot.inert=false;button.disabled=false;toast(error.message);}finally{state.capturing=false;}
}
function closeAnnotation(force=false) {
  if(force!==true&&$('submit-feedback').disabled)return;
  saveActiveItem();
  if(force!==true&&(state.annotations.length||state.items.some(i=>i.description.trim()||i.sketch||i.scope==='page'))&&
     !confirm('还有未保存的修改意见，确定放弃本次批注？'))return;
  $('annotation-modal').hidden=true;state.drawing=null;state.capture=null;
  document.querySelector('.shell').inert=false;$('annotate').disabled=false;
  if(force!==true)state.annotationOpener?.focus();
  state.annotationOpener=null;
}
function annotationPoint(event) {
  const r=$('annotation-canvas').getBoundingClientRect();
  return [Math.max(0,Math.min(1,(event.clientX-r.left)/r.width)),Math.max(0,Math.min(1,(event.clientY-r.top)/r.height))];
}
function bindAnnotation() {
  const canvas=$('annotation-canvas'),stage=$('annotation-stage');
  let pan=null;
  $('annotation-minus').onclick=()=>zoomAnnotation(state.annotationZoom/1.4);
  $('annotation-plus').onclick=()=>zoomAnnotation(state.annotationZoom*1.4);
  $('annotation-fit').onclick=()=>zoomAnnotation(1);
  stage.addEventListener('wheel',event=>{
    if(!event.ctrlKey||!event.deltaY)return;
    event.preventDefault();zoomAnnotation(state.annotationZoom*(event.deltaY<0?1.4:1/1.4),event);
  },{passive:false});
  canvas.addEventListener('pointerdown',event=>{
    if(event.button!==0||!event.isPrimary)return;
    if(state.drawTool==='pan'){
      pan={x:event.clientX,y:event.clientY,left:stage.scrollLeft,top:stage.scrollTop};
      stage.classList.add('panning');canvas.setPointerCapture(event.pointerId);
      return;
    }
    if(state.annotations.length>=200)return toast('最多保留 200 处标注');
    const p=annotationPoint(event);state.drawing={kind:state.drawTool,item_id:state.activeItem,points:[p,p]};canvas.setPointerCapture(event.pointerId);paintAnnotation();
  });
  canvas.addEventListener('pointermove',event=>{
    if(!event.isPrimary)return;
    if(pan){stage.scrollLeft=pan.left+pan.x-event.clientX;stage.scrollTop=pan.top+pan.y-event.clientY;return;}
    if(!state.drawing)return;const p=annotationPoint(event);
    if(state.drawing.kind==='pen'&&state.drawing.points.length<2000)state.drawing.points.push(p);
    else state.drawing.points[1]=p;paintAnnotation();
  });
  canvas.addEventListener('pointerup',event=>{
    if(!event.isPrimary)return;
    pan=null;stage.classList.remove('panning');
    if(state.drawing){state.annotations.push(state.drawing);state.drawing=null;paintAnnotation();renderComments();}
  });
  canvas.addEventListener('lostpointercapture',()=>{pan=null;stage.classList.remove('panning');state.drawing=null;paintAnnotation();});
  new ResizeObserver(layoutAnnotation).observe(stage);
}
async function submitFeedback() {
  saveActiveItem();
  for(const item of state.items) {
    if(!item.description.trim()){$('feedback-error').textContent='请填写意见 '+item.id+' 的文字';selectComment(item.id);$('feedback-text').focus();return;}
    if(item.scope==='region'&&!state.annotations.some(a=>a.item_id===item.id)){$('feedback-error').textContent='请为意见 '+item.id+' 标注区域，或选择“整张界面”';selectComment(item.id);return;}
  }
  const button=$('submit-feedback');button.disabled=true;button.textContent='正在保存…';$('feedback-error').textContent='';
  const body=$('annotation-body');body.inert=true;$('cancel-annotation').disabled=true;
  try{
    const value=await json('/api/feedback',{method:'POST',body:JSON.stringify({
      items:state.items,capture:state.capture.src,
      annotations:state.annotations,context:state.feedbackContext})});
    closeAnnotation(true);state.feedbackKey=value.id;await setTab('feedback');toast('反馈已保存');
  }catch(error){$('feedback-error').textContent=error.message;}finally{button.disabled=false;button.textContent='保存整组意见';body.inert=false;$('cancel-annotation').disabled=false;}
}
async function loadFeedback() {
  const key=state.feedbackKey;
  const rows=await json('/api/feedback');state.feedback=rows;
  $('feedback-count').textContent=rows.filter(r=>r.status==='待处理').length||'';
  if(state.tab!=='feedback')return;
  if(key&&state.feedbackKey===key)await showFeedback(key);
  else if(!state.feedbackKey)renderFeedbackList();
}
function renderFeedbackList() {
  const list=$('feedback-list');
  if(!$('feedback-detail').hidden)releaseFeedbackImages();
  $('feedback-detail').hidden=true;list.hidden=false;
  const filter=$('feedback-filter').value,rows=(state.feedback||[]).filter(r=>!filter||r.status===filter);
  const content=rows.length?rows.map(row=>{
    const preview=row.item_count===1?row.description?.replace(/^1\.\s*/,''):row.description;
    return '<button class="feedback-card" data-feedback="'+esc(row.id)+'"><span class="tag '+(row.status==='已完成'?'good':'')+'">'+esc(row.status)+'</span><strong>'+esc(preview||row.title)+'</strong><small>'+row.item_count+' 条意见 · '+row.annotation_count+' 处标注 · '+esc(new Date(row.created).toLocaleString('zh-CN',{hour12:false}))+'</small></button>';
  }).join(''):'<p class="empty-note">没有'+esc(filter||'已保存的')+'反馈。</p>';
  if(feedbackListContent===content)return;
  const focused=document.activeElement?.dataset.feedback;
  feedbackListContent=content;
  list.innerHTML=content;
  if(focused)list.querySelector('[data-feedback="'+CSS.escape(focused)+'"]')?.focus({preventScroll:true});
}
async function downloadMaterial(key,name,filename) {
  const blob=await (await api('/api/feedback/'+key+'/'+name)).blob(),url=URL.createObjectURL(blob);
  const link=document.createElement('a');link.href=url;link.download=filename;link.click();setTimeout(()=>URL.revokeObjectURL(url),10000);
}
function feedbackImage(asset, label) {
  return '<div class="feedback-evidence"><button type="button" class="feedback-image-button" aria-label="'+esc('放大'+label)+'" hidden>'+
    '<img data-asset="'+esc(asset)+'" alt="'+esc(label)+'"></button><p class="context-label">正在加载'+esc(label)+'…</p></div>';
}
function releaseFeedbackImages() {
  if(!feedbackImages)return;
  const {observer,controller,urls}=feedbackImages;
  observer.disconnect();controller.abort();
  if($('feedback-image-viewer').open)$('feedback-image-viewer').close();
  for(const url of urls)URL.revokeObjectURL(url);
  feedbackImages=null;
}
function viewFeedbackImage(image) {
  const dialog=$('feedback-image-viewer'), photo=$('feedback-image-photo');
  $('feedback-image-title').textContent=image.alt;
  photo.src=image.src;photo.alt=image.alt;
  setFeedbackImageSize(false);
  dialog.showModal();
}
function setFeedbackImageSize(native) {
  const stage=$('feedback-image-stage');
  stage.classList.toggle('native-size',native);stage.scrollTo(0,0);
  $('feedback-image-size').textContent=native?'适应窗口':'原始大小';
}
function observeFeedbackImages(panel,key) {
  const controller=new AbortController(),urls=new Set(),{signal}=controller;
  const observer=new IntersectionObserver(entries=>{
    for(const {target,isIntersecting} of entries){
      if(!isIntersecting)continue;
      observer.unobserve(target);
      const image=target.querySelector('img'),button=image.parentElement,notice=target.querySelector('p');
      const load=async()=>{
        try{
          const response=await api('/api/feedback/'+key+'/'+image.dataset.asset,{signal});
          const blob=await response.blob();
          if(signal.aborted)return;
          const url=URL.createObjectURL(blob);urls.add(url);
          image.src=url;await image.decode();
          if(signal.aborted)return;
          notice.hidden=true;button.hidden=false;
          button.onclick=()=>viewFeedbackImage(image);
        }catch(error){if(!signal.aborted)notice.textContent='无法读取'+image.alt;}
      };
      load();
    }
  },{root:$('feedback-view'),rootMargin:'240px'});
  feedbackImages={observer,controller,urls};
  panel.querySelectorAll('.feedback-evidence').forEach(item=>observer.observe(item));
}
async function showFeedback(key) {
  const panel=$('feedback-detail');
  const request=++feedbackRequest;
  state.feedbackKey=key;
  const stillSelected=()=>state.tab==='feedback'&&state.feedbackKey===key&&request===feedbackRequest;
  let detail;
  try{detail=await json('/api/feedback/'+key);}catch(error){
    if(!stillSelected())return;
    state.feedbackKey=panel.hidden?null:panel.dataset.key;
    throw error;
  }
  if(!stillSelected())return;
  // 轮询不重建正在阅读或填写的表单。
  if(panel.dataset.key===key&&panel.dataset.updated===detail.updated&&!panel.hidden)return;
  const view=$('feedback-view'), fromList=!$('feedback-list').hidden;
  if(fromList)feedbackListScroll=view.scrollTop;
  const switched=panel.hidden||panel.dataset.key!==key;
  releaseFeedbackImages();
  panel.dataset.key=key;panel.dataset.updated=detail.updated;
  $('feedback-list').hidden=true;panel.hidden=false;
  panel.innerHTML='<header><button id="back-feedback">← 返回列表</button><h2>界面修改意见 · '+detail.items.length+' 条</h2><button id="refresh-feedback" hidden>有新处理记录，点此查看</button><span class="tag">'+esc(detail.status)+'</span></header>'+
    '<p class="context-label">页面版本 '+esc(detail.context.build)+' · 画面编号对应下面的意见'+(detail.context.session?' · 已关联执行步骤':'')+'</p>'+
    feedbackImage('annotated.png','带标注的反馈截图')+
    '<div class="feedback-exports"><button id="export-materials" class="primary">导出图文材料</button><button id="export-markdown">下载 Markdown</button>'+(detail.context.session?'<button id="open-context">查看关联步骤</button>':'')+'</div>'+
    '<details><summary>可直接交给 agent 的本机文档路径</summary><p class="feedback-doc-path">'+esc(detail.document_path)+'</p></details>'+
    detail.items.map(item=>'<section class="feedback-item"><h3><span class="number-badge">'+item.id+'</span>意见 '+item.id+'<span class="tag">'+esc(item.status)+'</span></h3><p class="feedback-description">'+esc(item.description)+'</p>'+
      (detail.annotations.some(a=>a.item_id===item.id)?feedbackImage('region-'+item.id+'.png','意见 '+item.id+' 的对应区域'):'<p class="context-label">针对整张界面</p>')+
      (item.has_sketch?'<h4>本条草图</h4>'+feedbackImage('sketch-'+item.id+'.png','意见 '+item.id+' 的草图'):'')+'</section>').join('')+
    '<div class="feedback-history">'+detail.history.map(h=>'<p><span class="tag">'+esc(h.status)+'</span> <small>'+(h.item_id?'意见 '+h.item_id+' · ':'整组 · ')+esc(new Date(h.time).toLocaleString('zh-CN',{hour12:false}))+'</small></p><p>'+esc(h.message)+'</p>'+(h.evidence_session?'<button data-evidence="'+esc(h.evidence_session)+'">查看验证记录</button>':'')).join('')+'</div>'+
    '<h3>处理记录</h3><div class="feedback-update"><select id="update-target" aria-label="选择意见"><option value="">整组意见</option>'+detail.items.map(item=>'<option value="'+item.id+'">意见 '+item.id+'</option>').join('')+'</select><select id="update-status" aria-label="反馈处理状态">'+['待处理','处理中','待验收','已完成'].map(s=>'<option '+(s===detail.status?'selected':'')+'>'+s+'</option>').join('')+'</select><textarea id="update-message" placeholder="记录修改说明或验收结果"></textarea><button id="save-update">保存状态</button></div>';
  $('back-feedback').onclick=()=>{
    state.feedbackKey=null;renderFeedbackList();view.scrollTop=feedbackListScroll;
    $('feedback-list').querySelector('[data-feedback="'+CSS.escape(key)+'"]')?.focus({preventScroll:true});
  };
  if(switched){view.scrollTop=0;$('back-feedback').focus({preventScroll:true});}
  $('refresh-feedback').onclick=()=>{panel.dataset.updated='';showFeedback(key).catch(reportError);};
  $('export-materials').onclick=()=>downloadMaterial(key,'materials.zip','GA界面意见-'+key.slice(0,8)+'.zip').catch(reportError);
  $('export-markdown').onclick=()=>downloadMaterial(key,'feedback.md','feedback.md').catch(reportError);
  $('update-target').onchange=()=>{$('update-status').value=$('update-target').value?detail.items.find(i=>i.id===Number($('update-target').value)).status:detail.status;};
  if($('open-context'))$('open-context').onclick=()=>selectSession(detail.context.session,detail.context.step).catch(reportError);
  $('save-update').onclick=async()=>{
    try{await json('/api/feedback/'+key,{method:'PATCH',body:JSON.stringify({status:$('update-status').value,message:$('update-message').value,item_id:$('update-target').value?Number($('update-target').value):null})});await showFeedback(key);toast('处理记录已保存');}catch(error){toast(error.message);}
  };
  panel.querySelectorAll('[data-evidence]').forEach(button=>button.onclick=()=>selectSession(button.dataset.evidence).catch(reportError));
  observeFeedbackImages(panel,key);
}
async function poll({initial=false}={}) {
  if(state.polling||state.capturing||!$('annotation-modal').hidden)return;state.polling=true;
  const pollRequest=sessionRequest;
  try {
    const rows=await json('/api/sessions');if(state.capturing||!$('annotation-modal').hidden)return;
    state.sessions=rows;renderSessions();
    if(!state.session&&state.tab==='records'&&pollRequest===sessionRequest){
      const visible=matchingSessions();
      const first=(initial&&rows.find(row=>row.id===initialSession)) ||
        visible.find(row=>row.status==='running') || (initial&&visible[0]);
      if(first)await selectSession(first.id,null,false);
      else if(initial)renderRecord();
    }else if(state.session&&pollRequest===sessionRequest) {
      const latest=rows.find(row=>row.id===state.session.id);
      if(latest&&latest.revision!==state.session.revision){
        const selected=state.session, request=sessionRequest;
        const record=await json('/api/sessions/'+encodeURIComponent(selected.id));
        if(state.capturing||!$('annotation-modal').hidden)return;
        if(state.session===selected&&sessionRequest===request){
          const previous=currentStep();state.session=record;
          state.index=state.follow?Math.max(0,record.steps.length-1):Math.max(0,record.steps.findIndex(s=>s.id===previous?.id));
          const step=currentStep();
          const changed=step?.id!==previous?.id||record.steps.length!==selected.steps.length;
          if(changed||!step)renderRecord();
          else renderRecordHeader();
          if(state.follow&&changed)revealStep();
          if(step?.before!==previous?.before||step?.after!==previous?.after||!step)void loadStepImages();
        }
      }else if(latest&&(latest.label!==state.session.label||latest.status!==state.session.status)){
        state.session.label=latest.label;
        state.session.status=latest.status;
        if(currentStep())renderRecordHeader();
        else{renderRecord();void loadStepImages();}
      }
    }
    $('connection').textContent='记录已同步';
    const feedback=await json('/api/feedback');
    state.feedback=feedback;
    $('feedback-count').textContent=feedback.filter(r=>r.status==='待处理').length||'';
    if(state.tab==='feedback'&&!state.feedbackKey)renderFeedbackList();
    else if(state.tab==='feedback'&&state.feedbackKey){
      const row=feedback.find(r=>r.id===state.feedbackKey);
      if(row&&row.updated!==$('feedback-detail').dataset.updated&&$('refresh-feedback'))$('refresh-feedback').hidden=false;
    }
  }catch(error){
    if(error.status===401)reportError(error);
    else $('connection').textContent='连接中断';
  }finally{state.polling=false;}
}
function bind() {
  window.addEventListener('error',event=>toast('页面错误：'+event.message));
  window.addEventListener('unhandledrejection',event=>toast('操作未完成：'+(event.reason?.message||event.reason)));
  for(const id of ['running-sessions','session-list']){
    $(id).onclick=event=>{const button=event.target.closest('[data-session]');if(button)selectSession(button.dataset.session).catch(reportError);};
  }
  $('step-strip').onclick=event=>{const button=event.target.closest('[data-step]');if(button)changeStep(Number(button.dataset.step),true).catch(reportError);};
  $('feedback-list').onclick=event=>{const button=event.target.closest('[data-feedback]');if(button)showFeedback(button.dataset.feedback).catch(reportError);};
  $('records-tab').onclick=()=>setTab('records');
  $('feedback-tab').onclick=()=>{state.feedbackKey=null;setTab('feedback');};
  $('search').oninput=renderSessions;$('show-tests').onchange=renderSessions;$('show-empty').onchange=renderSessions;
  $('feedback-filter').onchange=()=>{state.feedbackKey=null;renderFeedbackList();$('feedback-view').scrollTop=0;};
  $('prev').onclick=()=>changeStep(-1);$('next').onclick=()=>changeStep(1);
  $('focus-prev').onclick=()=>changeStep(-1);$('focus-next').onclick=()=>changeStep(1);
  $('focus-exit').onclick=()=>setFocus(false);$('focus-feedback').onclick=startAnnotation;
  $('fit').onclick=fit;
  $('native-size').onclick=()=>{state.native=true;state.center=[.5,.5];paintImages();};
  $('focus').onclick=()=>setFocus(true);
  $('overlays').onclick=()=>{state.overlays=!state.overlays;$('overlays').classList.toggle('selected',state.overlays);paintImages();};
  const compactInfo=matchMedia('(max-width:900px)'), toggleInfo=$('toggle-info');
  let infoPreference;
  const updateInfo=()=>{
    const visible=infoPreference??!compactInfo.matches;
    document.body.classList.toggle('info-hidden',!visible);
    toggleInfo.classList.toggle('selected',visible);
    toggleInfo.setAttribute('aria-expanded',String(visible));
  };
  toggleInfo.onclick=()=>{infoPreference=document.body.classList.contains('info-hidden');updateInfo();};
  compactInfo.addEventListener('change',updateInfo);
  updateInfo();
  $('toggle-sidebar').onclick=()=>setSidebar(document.body.classList.contains('sidebar-hidden'),compactSidebar.matches);
  $('hide-sidebar').onclick=$('sidebar-backdrop').onclick=()=>setSidebar(false,true);
  compactSidebar.addEventListener('change',()=>setSidebar(!compactSidebar.matches&&desktopSidebarVisible,
    compactSidebar.matches&&$('sidebar').contains(document.activeElement)));
  setSidebar(!compactSidebar.matches);
  $('follow').onchange=async()=>{state.follow=$('follow').checked;if(state.follow&&state.session){state.index=Math.max(0,state.session.steps.length-1);renderRecord();revealStep();await loadStepImages();}};
  $('annotate').onclick=startAnnotation;$('cancel-annotation').onclick=closeAnnotation;$('submit-feedback').onclick=submitFeedback;
  $('undo').onclick=()=>{state.annotations.pop();paintAnnotation();renderComments();};
  $('feedback-text').oninput=()=>{saveActiveItem();renderComments();};
  $('whole-page').onchange=()=>{saveActiveItem();renderComments();};
  $('comment-list').onclick=event=>{const button=event.target.closest('[data-comment]');if(button)selectComment(Number(button.dataset.comment));};
  $('add-comment').onclick=()=>{
    if(state.items.length>=50)return toast('每张截图最多 50 条意见');
    saveActiveItem();const id=Math.max(...state.items.map(i=>i.id))+1;state.items.push({id,description:'',scope:'region',sketch:null});selectComment(id);paintAnnotation();$('feedback-text').focus();
  };
  $('delete-comment').onclick=()=>{
    if(state.items.length<=1)return;
    const id=state.activeItem;state.items=state.items.filter(i=>i.id!==id);state.annotations=state.annotations.filter(a=>a.item_id!==id);selectComment(state.items[0].id);paintAnnotation();
  };
  $('clear-regions').onclick=()=>{state.annotations=state.annotations.filter(a=>a.item_id!==state.activeItem);paintAnnotation();renderComments();};
  const drawingTools=document.querySelectorAll('[data-draw]');
  drawingTools.forEach(button=>button.onclick=()=>{
    state.drawTool=button.dataset.draw;
    $('annotation-stage').classList.toggle('pan-mode',state.drawTool==='pan');
    drawingTools.forEach(tool=>{
      tool.classList.toggle('selected',tool===button);
      tool.setAttribute('aria-pressed',String(tool===button));
    });
  });
  $('sketch').onchange=async()=>{
    const file=$('sketch').files[0];if(!file)return;
    if(file.size>12*1024*1024||!['image/png','image/jpeg','image/webp'].includes(file.type)){toast('请选取 12 MB 以内的 PNG、JPEG 或 WebP');return;}
    const item=state.items.find(i=>i.id===state.activeItem);
    const sketch=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsDataURL(file);});
    if(!state.items.includes(item)||$('annotation-modal').hidden)return;
    item.sketch=sketch;
    if(item.id===state.activeItem){state.sketch=sketch;renderSketch();}
  };
  $('help').onclick=()=>$('help-dialog').showModal();
  const imageViewer=$('feedback-image-viewer');
  $('feedback-image-close').onclick=()=>imageViewer.close();
  $('feedback-image-size').onclick=()=>setFeedbackImageSize(!$('feedback-image-stage').classList.contains('native-size'));
  imageViewer.addEventListener('close',()=>$('feedback-image-photo').removeAttribute('src'));
  $('share-open').onclick=openShare;
  document.addEventListener('keydown',event=>{
    if(!$('entry-notice').hidden||imageViewer.open||state.capturing||event.defaultPrevented||event.ctrlKey||event.metaKey||event.altKey)return;
    if(event.key==='Escape'){
      if(!$('annotation-modal').hidden){closeAnnotation();return;}
      if(!$('sidebar-backdrop').hidden){setSidebar(false,true);return;}
      setFocus(false);return;
    }
    if(!$('sidebar-backdrop').hidden)return;
    const active=document.activeElement;
    const editing=active?.isContentEditable||['TEXTAREA','SELECT'].includes(active?.tagName)||
      (active?.tagName==='INPUT'&&active.type!=='checkbox');
    if(!editing&&$('annotation-modal').hidden&&!$('help-dialog').open&&state.tab==='records'){
      if(event.key==='ArrowLeft'){event.preventDefault();changeStep(-1);}
      if(event.key==='ArrowRight'){event.preventDefault();changeStep(1);}
      if(event.key==='Home'){event.preventDefault();changeStep(0,true);}
      if(event.key==='End'){event.preventDefault();changeStep((state.session?.steps.length||1)-1,true);}
      if(event.key.toLowerCase()==='d')setFocus(!document.body.classList.contains('focus-mode'));
    }
  });
  ['before','after'].forEach(bindImage);bindAnnotation();
}
function refreshDshUpdate(){
json('/api/dsh-update').then(s=>{$('dsh-update-status').textContent=`当前 ${s.current||'未登记'}；候选 ${s.candidate||'未检查'}；验收 ${{passed:'通过',failed:'未通过',running:'进行中',pending:'待执行'}[s.validation?.status]||'待执行'}。${s.message||''}`;}).catch(()=>{$('dsh-update-status').textContent='更新状态暂未读取';});
}
async function init() {
  bind();
  $('entry-retry').onclick=()=>location.reload();
  $('live-tab').onclick=()=>setTab('live');
  $('routing-tab').onclick=()=>setTab('routing');
  $('infra-tab').onclick=()=>setTab('infra');$('infra-search').oninput=drawInfraRuns;
  $('timing-tab').onclick=()=>setTab('timing');
  try{
    const meta=await json('/api/meta');state.build=meta.build;$('build').textContent=meta.build.slice(0,6);
    refreshDshUpdate();setInterval(refreshDshUpdate,10000);
    document.querySelector('.shell').hidden=false;$('annotate').hidden=false;$('entry-notice').hidden=true;
    await poll({initial:true});
    if(!$('entry-notice').hidden)return;
    if(initialLocation.get('tab')==='infra')setTab('infra');
    else if(initialLocation.get('tab')==='timing')setTab('timing');
    else if(state.tab==='records'&&initialLocation.get('live')==='1'){
      setTab('live');
      if(initialLocation.has('annotate'))$('live-frame').addEventListener('load',()=>setTimeout(startAnnotation,1500),{once:true});
    }
  }catch(error){
    if(error.status===401)reportError(error);
    else if(!$('entry-notice').hidden)showEntryNotice('暂时无法连接工作台。确认本机服务已启动后重试。',true);
    else reportError(error);
  }
  if($('entry-notice').hidden)pollTimer=setInterval(poll,2000);
}
let infraItems=[],infraRun='';
function drawInfraRuns(){
  const q=$('infra-search').value.toLowerCase(),div=$('infra-runs');div.replaceChildren();
  for(const r of infraItems.filter(r=>[r.title,r.id,r.host,r.model].join(' ').toLowerCase().includes(q))){
    const b=document.createElement('button'),name=document.createElement('strong'),meta=document.createElement('small');
    name.textContent=r.title||r.model;meta.textContent=[r.host,shortDate(r.ts)].join(' · ');
    b.append(name,meta);b.title=r.id;b.setAttribute('aria-pressed',String(r.id===infraRun));
    b.onclick=()=>{$('infra-frame').contentWindow.postMessage({type:'infra-select',id:r.id},location.origin);if(compactSidebar.matches)setSidebar(false,true);};div.append(b);
  }
  if(!div.children.length)div.textContent='无匹配运行';
}
window.addEventListener('message',event=>{
  if(event.origin!==location.origin)return;
  if(event.source===$('infra-frame').contentWindow && event.data?.type==='infra-runs'){
    infraItems=event.data.items;infraRun=event.data.id;drawInfraRuns();
    if(state.tab==='infra'&&infraRun){const u=new URL(location.href);u.searchParams.set('run',infraRun);history.replaceState(null,'',u);}
    return;
  }
  if(event.source===$('timing-frame').contentWindow&&event.data?.type==='ga-timing-location'&&typeof event.data.search==='string'){
    timingLocation=timingSearch(new URLSearchParams(event.data.search));
    if(state.tab==='timing')updateTimingLocation(true);
    return;
  }
  if(event.source!==$('live-frame').contentWindow)return;
  if(event.data?.type==='ga-annotate')startAnnotation();
  if(event.data?.type==='ga-live-recording'){
    const active=event.data.active===true;
    if(state.liveRecording&&!active&&state.tab!=='live')state.liveDownloadPending=true;
    state.liveRecording=active;
    $('live-recording-indicator').hidden=!active;
  }
});
function openShare(){
  if(!state.session?.steps.length)return;
  if(!state.shareStarted){
    state.shareStarted=true;state.shareSelected.add(currentStep().id);
    $('share-title').value=titleOf(state.session);$('share-error').textContent='';
  }
  state.sharing=true;
  $('share-panel').hidden=false;renderRecord();
}
function updateShareCount(){
  $('share-count').textContent='已选 '+state.shareSelected.size+' 步';
  $('share-open').textContent=state.sharing?'分享中':'分享步骤';
  $('share-open').setAttribute('aria-expanded',String(state.sharing));
}
$('share-close').onclick=()=>{state.sharing=false;$('share-panel').hidden=true;renderRecord();};
$('step-strip').addEventListener('change',event=>{
  const check=event.target.closest('[data-share-id]');if(!check)return;
  const id=Number(check.dataset.shareId);if(check.checked)state.shareSelected.add(id);else state.shareSelected.delete(id);updateShareCount();
});
$('share-description').oninput=event=>{
  const {value,dataset}=event.currentTarget;
  if(dataset.stepId)state.shareEdits.set(Number(dataset.stepId),value);
};
for(const [id,checked] of [['share-all',true],['share-none',false]])$(id).onclick=()=>{
  state.shareSelected=checked?new Set(state.session.steps.map(s=>s.id)):new Set();renderRecord();
};
$('share-download').onclick=async()=>{
  const record=state.session;
  const title=$('share-title').value;
  const steps=record.steps.filter(s=>state.shareSelected.has(s.id)).map(s=>({id:s.id,description:state.shareEdits.get(s.id)??s.descriptions.join('\n')}));
  if(!steps.length){$('share-error').textContent='请至少选择一个步骤';return;}
  $('share-download').disabled=true;$('share-error').textContent='正在打包图片…';
  try{
    const response=await api('/api/sessions/'+encodeURIComponent(record.id)+'/share',{method:'POST',body:JSON.stringify({title,steps})});
    const url=URL.createObjectURL(await response.blob()),a=document.createElement('a');a.href=url;a.download=(title.replace(/[<>:"/\\|?*]/g,'_').slice(0,80)||'GUI操作记录')+'.html';a.click();setTimeout(()=>URL.revokeObjectURL(url),30000);
    if(state.session?.id===record.id)$('share-error').textContent='已导出';
  }catch(error){if(state.session?.id===record.id)$('share-error').textContent=error.message;}finally{$('share-download').disabled=false;}
};
init();
