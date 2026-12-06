const matureTiming = (() => {
// 分类用于导航；缩进只使用记录中的父子调用关系。
const categories=[
  {id:'orchestration',name:'任务编排与协作',lanes:['execution','brain_session','brain','brain_consult','human']},
  {id:'vision',name:'模型请求',lanes:['model','image_processing','cli','model_wait','request_build','http_headers','http_body','parse','server_preprocess','server_queue','server_prefill','server_decode','client_finish','client_bridge','client_missing']},
  {id:'executor',name:'桌面执行',lanes:['communication','capture','desktop','ui_wait']},
  {id:'evidence',name:'证据与其他',lanes:['storage','unclassified']}
];
const ranks=new Map(categories.flatMap(c=>c.lanes).map((id,i)=>[id,i]));

function timingTree(value){
  const bySpan=new Map(value.spans.map(s=>[s.id,s]));
  const nodes=new Map(value.lanes.map(lane=>[lane.id,{...lane,kind:'lane',children:[]}]));
  if(value.breakdown.some(x=>x.lane==='unclassified'))nodes.set('unclassified',{id:'unclassified',name:'未细分',kind:'lane',children:[]});
  const candidates=new Map();
  for(const span of value.spans){
    if(!nodes.has(span.lane))continue;
    let parent=bySpan.get(span.parent_id);const seen=new Set([span.id]);
    while(parent&&parent.lane===span.lane&&!seen.has(parent.id)){seen.add(parent.id);parent=bySpan.get(parent.parent_id);}
    const id=parent&&nodes.has(parent.lane)&&parent.lane!==span.lane?parent.lane:null;
    if(!candidates.has(span.lane))candidates.set(span.lane,new Set());
    candidates.get(span.lane).add(id);
  }
  const parents=new Map();
  for(const [id,values] of candidates)if(values.size===1&&!values.has(null))parents.set(id,[...values][0]);
  // 同类环节可能在不同调用路径中出现；不把它们强行嵌套成一条路径。
  for(const id of parents.keys()){
    const seen=new Set([id]);let next=parents.get(id);
    while(next){if(seen.has(next)){parents.delete(id);break;}seen.add(next);next=parents.get(next);}
  }
  const roots=categories.map(c=>({...c,id:'category:'+c.id,kind:'category',children:[]}));
  for(const [id,node] of nodes){
    if(parents.has(id))nodes.get(parents.get(id)).children.push(node);
    else (roots.find((_,i)=>categories[i].lanes.includes(id))||roots.at(-1)).children.push(node);
  }
  const sort=items=>{items.sort((a,b)=>(ranks.get(a.id)??999)-(ranks.get(b.id)??999));for(const item of items)sort(item.children);};
  roots.forEach(root=>sort(root.children));
  // 服务端各阶段同属一个请求，放在同一分类下；分类本身不生成耗时。
  function groupServer(parent){
    for(const child of parent.children)groupServer(child);
    const server=parent.children.filter(n=>n.id.startsWith('server_'));
    if(!server.length)return;
    const first=parent.children.indexOf(server[0]);
    parent.children=parent.children.filter(n=>!server.includes(n));
    parent.children.splice(first,0,{id:'server:'+parent.id,name:'模型服务端',kind:'group',children:server});
  }
  roots.forEach(groupServer);
  const flat=[],paths=new Map(),depths=new Map();
  function walk(node,path=[],depth=0){
    const next=[...path,node.name];
    if(node.kind==='lane'){flat.push(node);paths.set(node.id,next);depths.set(node.id,depth);}
    node.children.forEach(child=>walk(child,next,depth+(node.kind==='category'?0:1)));
  }
  roots.forEach(root=>walk(root));
  return {roots:roots.filter(r=>r.children.length),flat,paths,depths,parents,bySpan};
}

function orderedLanes(tree,order){
  const ids=new Set(tree.flat.map(n=>n.id));
  const known=[...new Set(order||[])].filter(id=>ids.has(id));
  return [...known,...tree.flat.map(n=>n.id).filter(id=>!known.includes(id))];
}

function moveLane(ids,source,target,after=false){
  if(source===target||!ids.includes(source)||!ids.includes(target))return ids;
  const next=ids.filter(id=>id!==source);next.splice(next.indexOf(target)+(after?1:0),0,source);return next;
}

const displayText = value => String(value ?? "");


const colors={model:'var(--timing-model,#5d82cf)',model_wait:'var(--timing-model-wait,#8c72d5)',cli:'var(--timing-cli,#b797e2)',capture:'var(--timing-capture,#49aebb)',image_processing:'var(--timing-image-processing,#4e99ae)',communication:'var(--timing-communication,#55899b)',desktop:'var(--timing-desktop,#47b88a)',ui_wait:'var(--timing-ui-wait,#c9a344)',storage:'var(--timing-storage,#8491a4)',parse:'var(--timing-parse,#9aadbd)',brain_consult:'var(--timing-brain-consult,#a478bd)',brain:'var(--timing-brain,#b477bc)',brain_session:'var(--timing-brain,#b477bc)',execution:'var(--timing-execution,#7293bd)',human:'var(--timing-human,#c88455)',request_build:'var(--timing-request-build,#6998a5)',http_headers:'var(--timing-http-headers,#8776b8)',http_body:'var(--timing-http-body,#89a0be)',server_preprocess:'var(--timing-server-preprocess,#51aa9d)',server_queue:'var(--timing-server-queue,#d2a24f)',server_prefill:'var(--timing-server-prefill,#4b9ed2)',server_decode:'var(--timing-server-decode,#9d7cd4)'};
const el=(tag,text,cls='')=>{const e=document.createElement(tag);e.textContent=displayText(text);e.className=cls;return e;};
const stageNames={field_locate:'字段定位',field_read:'字段读值',fast_acceptance:'提取验收条件',fast_final_locate:'核验字段定位',fast_final_read:'核验字段读值',fast_actor:'检查并规划下一步',fast_final_check:'任务末尾核验',fast_target_check:'填写前控件核验',single_model_actor:'规划下一步',independent_plan:'定位控件',independent_check:'检查操作结果',precondition:'检查初始界面',final_grading:'验收任务结果','1_screenshot_qa':'截图问答'};
const titleOf=item=>stageNames[item.attributes?.stage]?'GA · '+stageNames[item.attributes.stage]:item.name;
const seconds=v=>v<.001?(v*1e6).toFixed(1)+' μs':v<1?(v*1000).toFixed(1)+' ms':v.toFixed(2)+' s';
const filterKey='ga-console-timing-lane-visibility',orderKey='ga-console-timing-lane-order',foldKey='ga-console-timing-filter-folds';
function read(key,initial){try{return JSON.parse(localStorage.getItem(key)||'null')??initial;}catch{return initial;}}
function save(key,value){try{localStorage.setItem(key,JSON.stringify(value));}catch{}}

function renderTiming(host,run){
  if(host.timingGesture){host.pendingTiming=run;return;}
  host.timingResize?.disconnect();if(host.timingCleanup)host.timingCleanup();
  const scrolls=scrollPositions(host),oldHeight=host.getBoundingClientRect().height;host.style.minHeight=oldHeight+'px';
  const value=run?.timing;host.replaceChildren();
  if(!value?.available){host.append(el('p','此记录尚无阶段计时。新任务会自动采集。','muted'));host.style.minHeight='';restoreScroll(scrolls);return;}
  const tree=timingTree(value),runKey=run.id||run.trace_url||'evaluation';
  const previous=host.timingView?.runKey===runKey?host.timingView:null,total=Math.max(.00001,value.duration_s);
  let left=previous?.left||0,right=previous?.full?total:previous?.right||total;
  let selected=tree.bySpan.get(previous?.selected?.id)||null,hover=null,pinned=previous?.pinned??null,geometry=null,gesture=null,suppressClick=false;
  const visible=read(filterKey,{}),folds=read(foldKey,{});let order=read(orderKey,[]);
  if(host.revealSelection&&selected)visible[selected.lane]=true;
  host.revealSelection=false;
  const show=id=>visible[id]!==false;
  const remember=()=>{host.timingView={runKey,left,right,selected,pinned,full:left===0&&right>=total-1e-8};host.onTimingRange?.(left,right);};
  const heading=el('div','','section-heading');heading.append(el('h3',value.duration_label+' · '+seconds(value.duration_s)));
  const tools=el('div','','task-actions'),reset=el('button','查看全程','secondary'),zoom=el('button','放大选中区间','secondary'),hierarchy=el('button','恢复层级排列','secondary'),focus=el('button','推理重点','secondary');
  const inferenceLanes=new Set(['brain','model','http_headers','http_body','request_build','server_prefill','server_decode']);
  focus.hidden=!tree.flat.some(lane=>inferenceLanes.has(lane.id));
  const download=el('a','导出 Perfetto');download.href='#';download.onclick=event=>{event.preventDefault();host.exportTrace?.();};
  tools.append(focus,reset,zoom,hierarchy,download);heading.append(tools);host.append(heading);
  const filters=el('section','','timing-filters');filters.setAttribute('aria-label','耗时环节筛选');
  const filterHeading=el('div','','timing-filter-heading');filterHeading.append(el('strong','显示环节'));
  const all=el('button','全部显示','quiet'),none=el('button','全部隐藏','quiet'),foldPanel=el('button','','quiet');filterHeading.append(all,none,foldPanel);filters.append(filterHeading);
  const options=el('div','','timing-filter-options');options.id='timing-filter-options';filters.append(options);host.append(filters);
  function syncFilterPanel(){
    options.hidden=folds.panel??true;
    foldPanel.textContent=options.hidden?'展开筛选':'收起筛选';
    foldPanel.setAttribute('aria-controls',options.id);
    foldPanel.setAttribute('aria-expanded',String(!options.hidden));
  }
  syncFilterPanel();
  foldPanel.onclick=()=>{folds.panel=!options.hidden;syncFilterPanel();save(foldKey,folds);};
  const inputs=new Map(),groupInputs=[];
  const descendants=node=>[...(node.kind==='lane'?[node.id]:[]),...node.children.flatMap(descendants)];
  function syncGroups(){for(const {input,ids} of groupInputs){const count=ids.filter(show).length;input.checked=count===ids.length;input.indeterminate=count>0&&count<ids.length;}}
  function renderFilter(node,parent){
    const branch=el('div','','timing-filter-branch'),row=el('div','','timing-filter-node');branch.dataset.node=node.id;parent.append(branch);branch.append(row);
    let children;
    if(node.children.length){
      const toggle=el('button',folds[node.id]?'▸':'▾','timing-tree-toggle');toggle.setAttribute('aria-label','展开或收起'+node.name);toggle.setAttribute('aria-expanded',String(!folds[node.id]));row.append(toggle);
      children=el('div','','timing-filter-children');children.hidden=!!folds[node.id];
      toggle.onclick=()=>{folds[node.id]=!folds[node.id];children.hidden=!!folds[node.id];toggle.textContent=folds[node.id]?'▸':'▾';toggle.setAttribute('aria-expanded',String(!folds[node.id]));save(foldKey,folds);};
    }else row.append(el('span','','timing-tree-spacer'));
    const label=el('label','','timing-filter-option'),input=document.createElement('input');input.type='checkbox';
    if(node.kind==='lane'){
      input.checked=show(node.id);input.dataset.lane=node.id;inputs.set(node.id,input);
      input.onchange=()=>{visible[node.id]=input.checked;changed();};
      const dot=el('span','','timing-lane-dot');dot.style.background=colors[node.id]||'#8491a4';label.append(input,dot,el('span',node.name));
    }else{
      const ids=descendants(node);groupInputs.push({input,ids});input.dataset.group=node.id;
      input.onchange=()=>{for(const id of ids){visible[id]=input.checked;inputs.get(id).checked=input.checked;}changed();};label.append(input,el('strong',node.name));
    }
    row.append(label);
    if(children){branch.append(children);node.children.forEach(child=>renderFilter(child,children));}
  }
  tree.roots.forEach(root=>{const card=el('div','','timing-filter-category');options.append(card);renderFilter(root,card);});syncGroups();
  const totals=el('div','','timing-totals');host.append(totals);
  const serverTotals=el('div','','timing-totals timing-server-totals');host.append(serverTotals);
  host.append(el('p','拖动泳道名称排序 · Ctrl＋滚轮缩放 · Shift＋滚轮平移 · 拖动时间线平移 · 单击固定时间光标','timing-help'));
  const chart=el('div','','timing-chart');chart.tabIndex=0;chart.setAttribute('aria-label','耗时泳道，Ctrl加滚轮缩放');
  const detail=host.timingRelations;
  host.append(chart);
  function changed(){save(filterKey,visible);syncGroups();if(selected&&!show(selected.lane)){selected=null;renderDetail();}draw();}
  all.onclick=()=>{for(const lane of tree.flat){visible[lane.id]=true;inputs.get(lane.id).checked=true;}changed();};
  focus.onclick=()=>{for(const lane of tree.flat){visible[lane.id]=inferenceLanes.has(lane.id);inputs.get(lane.id).checked=visible[lane.id];}changed();};
  none.onclick=()=>{for(const lane of tree.flat){visible[lane.id]=false;inputs.get(lane.id).checked=false;}changed();};
  function choose(item){if(!show(item.lane)&&inputs.has(item.lane)){visible[item.lane]=true;inputs.get(item.lane).checked=true;save(filterKey,visible);syncGroups();}selected=item; host.onTimingSelect?.(item);renderDetail();draw();}
  function renderDetail(){
    detail.replaceChildren();
    detail.hidden=true;
    if(!selected)return;
    const item=selected;
    const ancestors=[],seen=new Set([item.id]);let parent=tree.bySpan.get(item.parent_id);
    while(parent&&!seen.has(parent.id)){seen.add(parent.id);ancestors.unshift(parent);parent=tree.bySpan.get(parent.parent_id);}
    if(ancestors.length){
      const path=el('div','','timing-call-path');path.append(el('strong','调用路径'));
      for(const ancestor of ancestors){const b=el('button',titleOf(ancestor),'quiet');b.dataset.relatedSpan=ancestor.id;b.onclick=()=>choose(ancestor);path.append(b,el('span','›'));}
      path.append(el('span',titleOf(item)));detail.append(path);
    }
    const children=value.spans.filter(s=>s.parent_id===item.id);
    if(children.length){const list=el('div','','timing-call-children');list.append(el('strong','包含环节'));for(const child of children){const b=el('button',titleOf(child)+' · '+seconds(child.duration_s),'secondary');b.dataset.relatedSpan=child.id;b.onclick=()=>choose(child);list.append(b);}detail.append(list);}
    if(item.attributes?.provider)detail.append(el('p',(item.attributes.provider==='server'?'Ascend 部署':'MaaS / CodeAgent')+(item.attributes.model?' · '+item.attributes.model:''),'muted'));
    if(item.placement==='rpc_center_estimate')detail.append(el('p','客体时间位置估算 ±'+seconds(item.placement_uncertainty_s||0),'muted'));
    if(item.placement==='request_interval_center_estimate')detail.append(el('p','服务端时间位置估算 ±'+seconds(item.placement_uncertainty_s||0),'muted'));
    if(item.attributes?.request_id)detail.append(el('p','请求 '+item.attributes.request_id,'mono muted'));
    const mid=(run.run?.started_unix||0)+(item.start_s+item.end_s)/2;
    const request=run.inference?.requests.find(r=>r.id===item.attributes?.request_id)||(item.lane==='brain'?run.inference?.requests.find(r=>r.kind==='brain'&&r.started_unix<=mid&&mid<=r.finished_unix):run.inference?.requests.find(r=>r.kind==='ga'&&r.step_id&&r.step_id===item.step_id&&(!item.attributes?.stage||r.stage===item.attributes.stage)));
    if(request){const b=el('button','查看这次推理的输入、输出与性能','secondary');b.onclick=()=>host.openInference?.(request.id);detail.append(b);}
    detail.hidden=!detail.childElementCount;
  }
  function rows(){
    if(order.length){const byId=new Map(tree.flat.map(n=>[n.id,n]));return orderedLanes(tree,order).filter(show).map(id=>({...byId.get(id),depth:0}));}
    const result=[];
    function visit(node,depth=0){
      if(!descendants(node).some(show))return;
      if(node.kind!=='lane'||show(node.id))result.push({...node,depth});
      node.children.forEach(child=>visit(child,depth+(node.kind==='category'?0:1)));
    }
    tree.roots.forEach(root=>visit(root));return result;
  }
  function relatedIds(){
    const result=new Set();if(!selected)return result;
    let parent=tree.bySpan.get(selected.parent_id);
    while(parent&&!result.has(parent.id)){result.add(parent.id);parent=tree.bySpan.get(parent.parent_id);}
    value.spans.filter(s=>s.parent_id===selected.id).forEach(s=>result.add(s.id));return result;
  }
  function draw(){
    if(!host.isConnected)return;
    const savedScroll=scrollPositions(chart);chart.style.minHeight=chart.getBoundingClientRect().height+'px';
    remember();hierarchy.disabled=!order.length;zoom.disabled=!selected;
    totals.replaceChildren();for(const x of [...value.breakdown].filter(x=>show(x.lane)).sort((a,b)=>b.seconds-a.seconds)){const badge=el('span',x.name+' '+seconds(x.seconds),'badge');badge.dataset.lane=x.lane;totals.append(badge);}
    serverTotals.replaceChildren();const stages=(value.server_breakdown||[]).filter(x=>show(x.lane));
    if(stages.length){serverTotals.append(el('strong','服务端阶段'));for(const x of stages){const badge=el('span',x.name+' '+seconds(x.seconds),'badge');badge.dataset.lane=x.lane;serverTotals.append(badge);}}
    chart.replaceChildren();const chartRows=rows();
    if(!chartRows.some(n=>n.kind==='lane')){chart.append(el('p','请选择要查看的环节。','muted'));geometry=null;return;}
    const ns='http://www.w3.org/2000/svg',width=Math.max(680,Math.round(chart.clientWidth)),start=Math.min(260,Math.round(width*.25)),span=width-start-18,related=relatedIds();
    let nextY=36;for(const row of chartRows){row.y=nextY;row.height=row.kind==='lane'?(order.length?46:37):29;nextY+=row.height;}
    const h=nextY+8,svg=document.createElementNS(ns,'svg');svg.setAttribute('viewBox',`0 0 ${width} ${h}`);svg.setAttribute('role','img');svg.setAttribute('aria-label','任务阶段耗时泳道');
    svg.dataset.left=left;svg.dataset.right=right;svg.dataset.order=order.length?'custom':'hierarchy';
    const make=(tag,attrs,text,parent=svg)=>{const e=document.createElementNS(ns,tag);for(const [k,v]of Object.entries(attrs))e.setAttribute(k,v);if(text)e.textContent=displayText(text);parent.append(e);return e;};
    for(let i=0;i<=5;i++){const x=start+i*span/5;make('line',{x1:x,x2:x,y1:27,y2:h,stroke:'var(--chart-grid,#293b50)'});make('text',{x,y:18,fill:'var(--chart-text,#adbecd)','font-size':12,'text-anchor':i===5?'end':'start'},seconds(left+(right-left)*i/5));}
    const foldMarkers=new Map();
    for(const gap of value.breaks || []){
      if(gap.at<left||gap.at>right)continue;
      const x=start+(gap.at-left)/(right-left)*span, bucket=Math.floor(x/10);
      if(!foldMarkers.has(bucket))foldMarkers.set(bucket,{x,count:0,seconds:0});
      const marker=foldMarkers.get(bucket);
      marker.count++;
      marker.seconds+=gap.seconds;
    }
    for(const {x,count,seconds:folded} of foldMarkers.values()){
      const marker=make('path',{d:`M${x-3} 25h6l-3 6z`,fill:'#b6774e'});
      make('title',{},'折叠 '+count+' 处无记录间隔 · '+seconds(folded),marker);
    }
    const byLane=new Map();for(const item of value.spans){if(!byLane.has(item.lane))byLane.set(item.lane,[]);byLane.get(item.lane).push(item);}
    for(const row of chartRows){
      if(row.kind!=='lane'){
        make('path',{d:`M0 ${row.y+row.height-3} H${width}`,stroke:'var(--chart-grid,#304258)'});
        make('text',{x:row.depth*14+8,y:row.y+19,fill:row.kind==='category'?'var(--chart-heading,#c4dbf3)':'var(--chart-text,#9ab7cf)','font-size':row.kind==='category'?14:12,'font-weight':600},row.name);continue;
      }
      const label=make('g',{'data-lane-label':row.id,class:'timing-lane-label',tabindex:0,role:'button','aria-label':'拖动排序：'+row.name});
      make('path',{d:`M0 ${row.y} H${start-8} V${row.y+row.height} H0 Z`,fill:'transparent'},'',label);
      const labelY=row.y+(order.length?18:22);
      make('text',{x:5,y:labelY,fill:'var(--chart-handle,#66819b)','font-size':16},'⠿',label);
      make('text',{x:24+row.depth*14,y:labelY,fill:'var(--chart-heading,#dbe8ef)','font-size':12},(row.depth?'└ ':'')+row.name,label);
      if(order.length){const path=tree.paths.get(row.id).slice(0,-1).join(' › ');make('text',{x:24,y:row.y+35,fill:'var(--chart-text,#8ba0b4)','font-size':10},path.length>29?path.slice(0,28)+'…':path,label);}
      make('title',{},tree.paths.get(row.id).join(' → '),label);
      label.onkeydown=e=>{if(e.altKey&&['ArrowUp','ArrowDown'].includes(e.key)){e.preventDefault();const ids=orderedLanes(tree,order),shown=ids.filter(show),index=shown.indexOf(row.id),other=shown[index+(e.key==='ArrowUp'?-1:1)];if(other){order=moveLane(ids,row.id,other,e.key==='ArrowDown');save(orderKey,order);draw();chart.querySelector(`[data-lane-label="${row.id}"]`)?.focus();}}};
      for(const item of byLane.get(row.id)||[]){
        if(item.end_s<left||item.start_s>right)continue;
        const x=Math.min(width-19,start+Math.max(0,item.start_s-left)/(right-left)*span),w=(Math.min(right,item.end_s)-Math.max(left,item.start_s))/(right-left)*span;
        const rect=make('rect',{x,y:row.y+5,width:Math.min(Math.max(.7,w),width-18-x),height:24,rx:3,fill:colors[row.id]||'#8295b1',stroke:selected?.id===item.id?'var(--chart-selected,#ffffff)':item.status==='failed'?'#ff7777':related.has(item.id)?'#e2bb68':'transparent','stroke-width':2,tabindex:0,role:'button','aria-label':titleOf(item)+' '+seconds(item.duration_s)});
        rect.dataset.spanId=item.id;rect.dataset.stepId=item.step_id||'';rect.dataset.lane=row.id;if(related.has(item.id))rect.dataset.related='true';
        make('title',{},titleOf(item)+' · '+seconds(item.duration_s),rect);
        rect.onclick=e=>{e.stopPropagation();if(!suppressClick)choose(item);};rect.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();choose(item);}};
      }
    }
    const drop=make('line',{class:'timing-drop-line',x1:0,x2:width,y1:0,y2:0,stroke:'var(--accent,#69dcc9)','stroke-width':3,visibility:'hidden','pointer-events':'none'});
    function cursor(cls,color){const group=make('g',{class:cls,visibility:'hidden','pointer-events':'none'}),line=make('line',{y1:27,y2:h,stroke:color,'stroke-width':1,'stroke-dasharray':cls==='timing-hover-cursor'?'3 3':'none'},'',group),bg=make('rect',{y:0,width:96,height:23,rx:4,fill:color},'',group),text=make('text',{y:16,fill:'var(--primary-ink,#0c1724)','font-size':12,'font-weight':600},'',group);return{group,line,bg,text};}
    const fixedCursor=cursor('timing-fixed-cursor','var(--chart-cursor,#edbd69)'),hoverCursor=cursor('timing-hover-cursor','var(--chart-hover,#8ddcd5)');
    chart.append(svg);geometry={svg,width,start,span,h,chartRows,drop,hoverCursor,fixedCursor};updateCursors();chart.style.minHeight='';restoreScroll(savedScroll);
  }
  function point(event){const rect=geometry.svg.getBoundingClientRect();return{x:(event.clientX-rect.left)/rect.width*geometry.width,y:(event.clientY-rect.top)/rect.height*geometry.h};}
  function timeAt(x){return left+Math.max(0,Math.min(1,(x-geometry.start)/geometry.span))*(right-left);}
  function updateCursors(){
    if(!geometry)return;
    for(const [cursor,time] of [[geometry.hoverCursor,hover],[geometry.fixedCursor,pinned]]){
      const enabled=time!=null&&time>=left&&time<=right;cursor.group.setAttribute('visibility',enabled?'visible':'hidden');if(!enabled)continue;
      const x=geometry.start+(time-left)/(right-left)*geometry.span,labelX=Math.min(geometry.width-98,Math.max(geometry.start,x+6));
      cursor.line.setAttribute('x1',x);cursor.line.setAttribute('x2',x);cursor.bg.setAttribute('x',labelX);cursor.text.setAttribute('x',labelX+6);cursor.text.textContent=seconds(time);
    }
  }
  function windowAt(a,size){const clamped=Math.max(0,Math.min(total-size,a));left=clamped;right=clamped+size;}
  function sortTarget(event){
    const p=point(event),lanes=geometry.chartRows.filter(n=>n.kind==='lane');
    const target=lanes.reduce((a,b)=>Math.abs(b.y+b.height/2-p.y)<Math.abs(a.y+a.height/2-p.y)?b:a);
    gesture.target=target.id;gesture.after=p.y>target.y+target.height/2;const y=target.y+(gesture.after?target.height:0);
    geometry.drop.setAttribute('y1',y);geometry.drop.setAttribute('y2',y);geometry.drop.setAttribute('visibility','visible');
  }
  function scrollContainer(){
    for(let parent=chart.parentElement;parent;parent=parent.parentElement){if(parent.scrollHeight>parent.clientHeight+2&&/auto|scroll/.test(getComputedStyle(parent).overflowY))return parent;}
    return document.scrollingElement;
  }
  function dragScroll(){
    if(!gesture||gesture.kind!=='sort'||!gesture.moved)return;
    const scroller=gesture.scroller,root=scroller===document.scrollingElement,rect=root?{top:0,bottom:innerHeight}:scroller.getBoundingClientRect();
    const top=Math.max(0,rect.top),bottom=Math.min(innerHeight,rect.bottom),y=gesture.lastY;
    const delta=y<top+48?-Math.min(18,(top+48-y)*.4):y>bottom-48?Math.min(18,(y-bottom+48)*.4):0;
    if(delta){scroller.scrollTop+=delta;sortTarget({clientX:gesture.lastX,clientY:y});}
    gesture.raf=requestAnimationFrame(dragScroll);
  }
  chart.addEventListener('wheel',event=>{
    if((!event.ctrlKey&&!event.shiftKey)||!geometry||gesture)return;const p=point(event);if(p.x<geometry.start)return;
    if(event.shiftKey&&!event.ctrlKey){event.preventDefault();const delta=(event.deltaX||event.deltaY)*(event.deltaMode===1?16:event.deltaMode===2?600:1);windowAt(left+delta/geometry.span*(right-left),right-left);hover=null;draw();return;}
    event.preventDefault();const factor=Math.exp(Math.max(-1.2,Math.min(1.2,event.deltaY*(event.deltaMode===1?16:event.deltaMode===2?600:1)*.002)));
    const ratio=Math.max(0,Math.min(1,(p.x-geometry.start)/geometry.span)),anchor=timeAt(p.x),size=Math.max(Math.max(.000001,total*1e-8),Math.min(total,(right-left)*factor));
    windowAt(anchor-ratio*size,size);hover=anchor;draw();
  },{passive:false});
  chart.onpointerdown=event=>{
    if(!geometry||event.button!==0)return;const p=point(event),label=event.target.closest('[data-lane-label]');
    if(!label&&p.x<geometry.start)return;
    gesture={kind:label?'sort':'pan',id:label?.dataset.laneLabel,span:event.target.closest('[data-span-id]')?.dataset.spanId,pointer:event.pointerId,x:event.clientX,y:event.clientY,lastX:event.clientX,lastY:event.clientY,scroller:scrollContainer(),left,right,moved:false,target:null};host.timingGesture=true;chart.setPointerCapture(event.pointerId);event.preventDefault();
  };
  chart.onpointermove=event=>{
    if(!geometry)return;const p=point(event);
    if(!gesture){hover=p.x>=geometry.start?timeAt(p.x):null;updateCursors();return;}
    gesture.lastX=event.clientX;gesture.lastY=event.clientY;
    const dx=event.clientX-gesture.x,dy=event.clientY-gesture.y;
    if(Math.hypot(dx,dy)>4)gesture.moved=true;
    if(!gesture.moved)return;
    chart.classList.add('timing-dragging');
    if(gesture.kind==='pan'){
      const scale=geometry.svg.getBoundingClientRect().width/geometry.width;windowAt(gesture.left-dx/scale/geometry.span*(gesture.right-gesture.left),gesture.right-gesture.left);hover=null;draw();
    }else{
      sortTarget(event);if(!gesture.raf)gesture.raf=requestAnimationFrame(dragScroll);
    }
  };
  function endGesture(event,cancel=false){
    if(!gesture||gesture.pointer!==event.pointerId)return;const action=gesture;if(action.raf)cancelAnimationFrame(action.raf);gesture=null;host.timingGesture=false;chart.classList.remove('timing-dragging');
    if(chart.hasPointerCapture(event.pointerId))chart.releasePointerCapture(event.pointerId);
    if(!cancel&&action.kind==='sort'&&action.moved&&action.target){order=moveLane(orderedLanes(tree,order),action.id,action.target,action.after);save(orderKey,order);draw();}
    else if(!cancel&&action.kind==='pan'&&!action.moved){pinned=timeAt(point(event).x);remember();if(action.span)choose(tree.bySpan.get(action.span));else updateCursors();}
    if(action.kind==='pan'&&action.moved)host.commitTimingRange?.();
    if(geometry)geometry.drop.setAttribute('visibility','hidden');
    suppressClick=action.moved||!!action.span;setTimeout(()=>{suppressClick=false;},0);
    if(host.pendingTiming){const pending=host.pendingTiming;host.pendingTiming=null;queueMicrotask(()=>renderTiming(host,pending));}
  }
  chart.onpointerup=e=>endGesture(e);chart.onpointercancel=e=>endGesture(e,true);
  chart.onlostpointercapture=e=>{if(gesture)endGesture(e,true);};
  chart.onpointerleave=()=>{if(!gesture){hover=null;updateCursors();}};
  chart.onkeydown=e=>{if(e.key==='Escape'){pinned=null;hover=null;remember();updateCursors();}};
  reset.onclick=()=>{left=0;right=total;hover=null;draw();host.commitTimingRange?.();};
  zoom.onclick=()=>{if(!selected)return;const pad=Math.max(.00001,selected.duration_s*.1),size=Math.min(total,selected.duration_s+2*pad);windowAt(selected.start_s-pad,size);hover=null;draw();host.commitTimingRange?.();};
  hierarchy.onclick=()=>{order=[];save(orderKey,order);draw();};
  renderDetail();draw();host.style.minHeight='';restoreScroll(scrolls);
  let measuredWidth=chart.clientWidth;
  host.timingResize=new ResizeObserver(()=>{const width=chart.clientWidth;if(!gesture&&Math.abs(width-measuredWidth)>1){measuredWidth=width;draw();}});
  host.timingResize.observe(chart);
  host.timingCleanup=()=>{if(gesture?.raf)cancelAnimationFrame(gesture.raf);host.timingGesture=false;host.pendingTiming=null;chart.onlostpointercapture=null;};
}

function scrollPositions(element){const values=[];for(let p=element.parentElement;p;p=p.parentElement)values.push([p,p.scrollLeft,p.scrollTop]);values.push([document.scrollingElement,document.scrollingElement.scrollLeft,document.scrollingElement.scrollTop]);return values;}
function restoreScroll(values){for(const [element,x,y] of values){element.scrollLeft=x;element.scrollTop=y;}}

return renderTiming;
})();
'use strict';
const $ = (id) => document.getElementById(id);
const parameters = new URLSearchParams(location.search);
const offline = $('offline-data') ? JSON.parse($('offline-data').textContent) : null;
const embedded = !offline && parameters.get('embedded') === '1' && parent !== window;
if (embedded) {
  document.body.classList.add('embedded');
  $('catalog-heading').append($('export-xlsx'),$('export'));
}
const offlineImages = new Map();
const integrated = !offline && location.pathname.startsWith('/timing');
const apiHeaders = integrated ? {'X-GA-Token':sessionStorage.getItem('ga-workbench-token') || ''} : {};
const frameRequests = new Map();
const frameUrls = new Set();
let frameController = new AbortController();
if (offline) {
  for (const [sha, encoded] of Object.entries(offline.images)) {
    const bytes = Uint8Array.from(atob(encoded), (c) => c.charCodeAt(0));
    offlineImages.set(sha, URL.createObjectURL(new Blob([bytes], {type:'image/png'})));
  }
  document.querySelectorAll('[data-kind]').forEach(b => { b.hidden = b.dataset.kind !== offline.timeline.key.split('/')[0]; });
}
const source = (parameters.get('key') || offline?.timeline.key)?.split('/')[0] || parameters.get('source');
let kind = ['codex','dsh','vm','host'].includes(source) ? source : 'codex';
let key = parameters.get('key') || offline?.timeline.key || '',
  data = null,
  selected = null;
let range = [0, 1],
  full = [0, 1],
  hits = [],
  drag = null,
  limit = 100,
  version = 0,
  searchVersion = 0;
let eventGroup = '';
let eventIds = new Map();
let viewUrlTimer;
const includeOtherByKind = {};
const palette = {
  模型调用:'#8c72d5',
  请求准备: '#9173aa',
  'HTTP 往返': '#247e86',
  响应流: '#6da99b',
  'GA 工具': '#c0783b',
  其他工具: '#9b7860',
  Token: '#737daa',
  对话: '#667681',
  回合: '#c3cdd1',
  未细分: '#e1e6e8',
  关联说明: '#a56b71',
};
const laneOrder = [
  '模型调用',
  '图片摘要',
  '后台请求',
  '等待首段内容',
  '请求收尾',
  '步骤衔接',
  '请求边界缺失',
  '回合',
  '请求准备',
  'HTTP 往返',
  '响应流',
  'GA 工具',
  '其他工具',
  'Token',
  '对话',
  '未细分',
  '关联说明',
];
const notes = {
  'HTTP 往返':
    '从客户端压缩结束日志到该轮 POST /responses 响应头日志，包含传输、代理和上游等待。',
  响应流:
    '从响应头到首个已记录输出项。这个边界与首字节、服务端首 token 有区别。',
  请求准备: '压缩耗时来自 agent 客户端，大小为压缩前后的请求体字节数。',
  'GA 工具': '工具计时包含动作与回图。截图是当时的证据，输入回执只确认提交。',
  未细分: '已知回合内没有更细的区间记录。',
  回合: '回合墙钟覆盖其内部事件；嵌套区间不可相加。',
  Token: '每次模型请求单独记录的用量，缓存输入属于总输入的一部分。',
};
const labels = {
  request_id: '请求 ID', parent_request_id: '所属主请求 ID', model: '模型',
  purpose: '请求用途', outcome: '结束状态', server_done: '收到协议结束标记',
  images_sent: '发送图片数', summary_ms: '图片摘要耗时（毫秒，已含在准备中）',
  meaning: '测量边界',
  request_index: '请求序号（本次导入）',
  request_bytes: '请求包体字节',
  image_blocks: '图像块数',
  headers_known: '响应头已记录',
  stream_end_known: '流终止已记录',
  end_known: '结束已记录',
  association: '事件关联',
  call_index: '工具序号（本次导入）',
  event_type: '事件类别',
  stage: '阶段',
  hit_count: '命中经验数',
  identity_verified: 'VM 身份已核实',
  gui_interactive: 'GUI 可交互',
  vm_occupied: 'VM 已被占用',
  evidence_window_supported: '客体支持取证窗',
  input_tokens: '输入 token',
  cached_input_tokens: '缓存输入 token',
  output_tokens: '输出 token',
  reasoning_output_tokens: '推理输出 token',
  pre_compression_bytes: '压缩前字节',
  post_compression_bytes: '压缩后字节',
  compression_duration_ms: '压缩毫秒',
  http_status: 'HTTP 状态',
  output: '输出项',
  window: '前台窗口',
  target_title: '键盘批次目标',
  stop_reason: '停止原因',
  unsent_actions: '未发送的后续动作',
  bytes: '图片字节',
  image_mime_type: '回图格式',
  original_png_bytes: '原始 PNG 字节',
  rpc_ms: '客体 RPC 毫秒',
  call_id: '调用 ID',
  status: '调用状态',
  explanation: '关联说明',
};
function el(tag, value, cls) {
  const node = document.createElement(tag);
  if (value != null) node.textContent = value;
  if (cls) node.className = cls;
  return node;
}
const sec = (n) => (n < 1 ? Math.round(n * 1000) + ' ms' : n.toFixed(2) + ' s');
function durationLabel(r) {
  if (r.detail.end_known === false && !r.detail.parent_span_id) {
    return r.end > r.start ? '已观测 ' + sec(r.end - r.start) : '结束未知';
  }
  if (data?.measurement && r.start === r.end) {
    const d = r.detail;
    return (d.end_known === false && (d.call_index || d.event_type === 'request')) || d.stream_end_known === false ? '结束未知' : '时点';
  }
  return sec(r.end - r.start);
}
const local = (t) =>
  new Date(t * 1000).toLocaleString('zh-CN', { hour12: false });
async function get(path) {
  if (offline) {
    const [route, search] = path.split('?', 2);
    const query = new URLSearchParams(search || '');
    if (route === '/api/catalog') {
      const q = query.get('q') || '';
      const record = offline.timeline;
      return query.get('kind') === record.key.split('/')[0] && (record.title.toLowerCase().includes(q.toLowerCase()) || record.key.includes(q)) ?
        [{key:record.key,title:record.title,time:record.events[0]?.start ?? null}] : [];
    }
    if (route === '/api/timeline' && query.get('key') === offline.timeline.key)
      return offlineValue(offline.timeline);
    throw Error('离线文件仅包含指定的这条记录');
  }
  if(path.startsWith('/api/catalog')) path += '&include_other=' + ($('include-other')?.checked ? '1' : '0');
  const res = await fetch(integrated ? path.replace('/api/', '/api/timing/') : path, {headers:apiHeaders});
  if (!res.ok) throw Error('无法读取这条记录');
  return res.json();
}
function releaseFrames() {
  frameController.abort();
  frameController = new AbortController();
  for (const url of frameUrls) URL.revokeObjectURL(url);
  frameRequests.clear();
  frameUrls.clear();
}
function loadEvidenceImage(image, source, onReady) {
  const show = url => {image.src = url; onReady?.(url);};
  if (!integrated || !source.startsWith('/frames/')) {
    show(source);
    return;
  }
  const {signal} = frameController;
  let pending = frameRequests.get(source);
  if (!pending) {
    pending = fetch('/api/timing' + source, {headers:apiHeaders,signal}).then(async response => {
      if (!response.ok) throw Error('归档原帧不可用');
      const blob = await response.blob();
      signal.throwIfAborted();
      const url = URL.createObjectURL(blob);
      frameUrls.add(url);
      return url;
    });
    frameRequests.set(source, pending);
  }
  pending.then(url => {
    if (!signal.aborted && image.isConnected) show(url);
  }, () => {
    if (frameRequests.get(source) === pending) frameRequests.delete(source);
    if (!signal.aborted && image.isConnected) image.onerror?.();
  });
}
function offlineValue(value) {
  if (typeof value === 'string' && Object.hasOwn(offline.image_refs, value))
    return offlineImages.get(offline.image_refs[value]) || null;
  if (Array.isArray(value)) return value.map(offlineValue);
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k,v]) => [k,offlineValue(v)]));
  return value;
}
async function list(auto = false, requestedKey = '') {
  const revision = ++searchVersion;
  const runs = kind === 'vm' || kind === 'host';
  $('include-other-label').hidden = !!offline;
  $('include-other').checked = !!includeOtherByKind[kind];
  $('include-other-text').textContent = runs ? '包括仅查询或关闭的记录' : '包括普通会话';
  document
    .querySelectorAll('[data-kind]')
    .forEach((b) => b.classList.toggle('active', b.dataset.kind === kind));
  try {
    const rows = await get(
      '/api/catalog?kind=' +
        encodeURIComponent(kind) +
        '&q=' +
        encodeURIComponent($('search').value),
    );
    if (revision !== searchVersion) return;
    $('catalog').replaceChildren(
      ...rows.map((r) => {
        const b = el('button', r.title, 'record');
        b.title = r.title;
        b.dataset.key = r.key;
        b.classList.toggle('selected', key === r.key);
        b.append(el('small', r.time == null ? '时间未定位' : local(r.time)));
        b.onclick = () => openRun(r.key);
        return b;
      }),
    );
    if (!rows.length) $('catalog').append(el('div', '没有匹配的记录', 'empty'));
    if (auto) {
      const next = requestedKey || (rows.some(row => row.key === key) ? key : rows[0]?.key);
      if (next && (next !== key || !data)) openRun(next);
      else if (!next) {
        version++;
        key = '';
        clearRun('选择运行记录');
        updateRunUrl('');
      }
    }
  } catch (e) {
    if (revision === searchVersion) $('catalog').textContent = e.message;
  }
}
function clearRun(title) {
  clearTimeout(viewUrlTimer);
  releaseFrames();
  if ($('evidence-viewer').open) $('evidence-viewer').close();
  data = null;
  selected = null;
  hits = [];
  const chart = $('chart');
  chart.timingCleanup?.();
  chart.timingResize?.disconnect();
  chart.timingView = null;
  chart.revealSelection = false;
  chart.replaceChildren();
  $('events').replaceChildren();
  delete $('events').dataset.signature;
  eventIds.clear();
  eventGroup = '';
  $('event-search').value = '';
  $('event-status').value = '';
  $('event-order').value = 'time';
  $('event-group').hidden = true;
  $('locate-selected').hidden = true;
  $('detail').textContent = '选择一个事件查看详情。';
  $('relations').replaceChildren();
  $('relations').hidden = true;
  $('activity-note').textContent = '';
  $('title').textContent = title;
  $('origin').textContent = '';
  $('summary').textContent = '';
  $('overview').hidden = true;
  $('slow-events-panel').hidden = true;
  $('back-overview').hidden = true;
  $('unlocated-panel').hidden = true;
  $('timeline-content').hidden = true;
  $('export').disabled = true; $('export-xlsx').disabled = true;
  document.querySelector('header b').textContent = '▥ GA 耗时分析';
}
function replaceTimingUrl(url) {
  if (url.href === location.href) return;
  history.replaceState(null, '', url);
  if (embedded) parent.postMessage({type:'ga-timing-location',search:url.search},location.origin);
}
function updateRunUrl(id) {
  const url = new URL(location.href);
  if (url.searchParams.get('key') !== id) {
    for (const name of ['at','lane','call','unlocated','from','to']) url.searchParams.delete(name);
  }
  url.searchParams.set('source',kind);
  if (id) url.searchParams.set('key', id);
  else url.searchParams.delete('key');
  replaceTimingUrl(url);
  return url.searchParams;
}
function writeTimeView(params) {
  const view=$('chart').timingView;
  if (view?.runKey===key&&!view.full) {
    params.set('from',view.left.toFixed(6));
    params.set('to',view.right.toFixed(6));
  } else {
    params.delete('from');
    params.delete('to');
  }
  if ($('compact-time').checked) params.delete('clock');
  else params.set('clock','natural');
}
function updateViewUrl() {
  clearTimeout(viewUrlTimer);
  const url=new URL(location.href);
  writeTimeView(url.searchParams);
  replaceTimingUrl(url);
}
function restoreTimeView(selection) {
  if (!selection.has('from')||!selection.has('to')) return;
  const left=Number(selection.get('from'));
  const right=Math.min(Number(selection.get('to')),displayTime(full[1]));
  if (Number.isFinite(left)&&Number.isFinite(right)&&left>=0&&left<right) {
    $('chart').timingView={runKey:key,left,right,full:false};
  }
}
function eventIdentity(row) {
  const value=row.detail.call_id || row.detail.span_id || row.detail.request_id;
  return typeof value==='string'&&/^[a-z0-9_-]{1,100}$/i.test(value)?value:null;
}
async function openRun(id) {
  const revision = ++version;
  key = id;
  clearRun('读取记录中…');
  const selection = updateRunUrl(id);
  document
    .querySelectorAll('.record')
    .forEach((b) => b.classList.toggle('selected', b.dataset.key === id));
  try {
    const loaded = await get('/api/timeline?key=' + encodeURIComponent(id));
    if (revision !== version) return;
    data = {...loaded, events: [...loaded.events]};
    $('compact-time').checked=selection.get('clock')!=='natural';
    $('timeline-content').hidden = false;
    $('compact-time-label').hidden = !data.activity?.available;
    $('compact-time-text').textContent = data.activity?.basis === 'tools_only' ? '折叠工具间无记录间隔' : '折叠无记录间隔';
    const rows = data.events;
    $('timeline-panel').hidden = !rows.length;
    $('events-panel').hidden = !rows.length;
    const imported = data.measurement;
    if (imported) {
      document.querySelector('header b').textContent = '▥ agent 耗时分析';
      document.querySelector('#overview .section-title small').textContent = '已知墙钟并集 · 秒';
      $('export').disabled = false; $('export-xlsx').disabled = !integrated || !!offline;
    }
    renderUnlocated();
    $('title').textContent = data.title;
    $('origin').textContent = {
      vm: '虚拟机 GA',
      host: '本机 GA',
      codex: 'desktop 会话',
      dsh: 'DSH 会话',
    }[kind];
    if (offline) $('origin').textContent += ' · 离线回放';
    if (!rows.length) {
      $('summary').textContent = '没有可定位到时间轴的事件。' + (data.unlocated_events?.length ? '另有 ' + data.unlocated_events.length + ' 条时间未定位记录。' : '');
      selected = data.unlocated_events?.[Number(selection.get('unlocated')) || 0];
      detail();
      return;
    }
    full = [
      rows[0].start,
      rows.reduce((end, v) => Math.max(end, v.end), rows[0].start + 0.001),
    ];
    range = [0, displayTime(full[1])];
    limit = 100;
    const covered = rows.filter((v) => v.lane !== '回合' && !v.detail.summary_ignore && v.end > v.start);
    const gaps = [];
    for (const turn of rows.filter((v) => v.lane === '回合')) {
      let at = turn.start;
      for (const e of covered) {
        if (e.start >= turn.end) break;
        if (e.end <= at) continue;
        if (e.start - at >= 0.05)
          gaps.push({
            lane: '未细分',
            name: '未细分区间',
            start: at,
            end: e.start,
            detail: {},
          });
        at = Math.max(at, e.end);
      }
      if (turn.end - at >= 0.05)
        gaps.push({
          lane: '未细分',
          name: '未细分区间',
          start: at,
          end: turn.end,
          detail: {},
        });
    }
    const count = rows.length;
    rows.push(...gaps);
    rows.sort((a, b) => a.start - b.start);
    eventIds = new Map(rows.map((row,index) => [row,index]));
    $('summary').textContent =
      local(full[0]) +
      '　·　记录跨度 ' +
      sec(full[1] - full[0]) +
      '　·　' +
      count +
      ' 个原始事件　·　' +
      rows.filter((v) => v.lane === 'GA 工具').length +
      ' 次 GA 调用' +
      (kind === 'codex'
        ? '　·　' +
          rows.filter((v) => v.lane === 'HTTP 往返').length +
          ' 段 HTTP 往返'
        : '');
    if (kind === 'dsh') {
      const requests = rows.filter(r => r.detail.span_id);
      if (requests.length) $('summary').textContent += ' · ' + requests.filter(r=>r.detail.purpose==='agent').length + ' 次主请求 · ' + requests.filter(r=>r.detail.purpose==='image_summary').length + ' 次图片摘要（包含在准备中） · ' + requests.filter(r=>!r.detail.end_known).length + ' 次结束缺失';
    }
    if (imported) {
      const c = imported.counts;
      $('summary').textContent = '日志观测窗口 ' + sec(imported.request_window_s) +
        ' · 脚本起止未知 · agent POST ' + (c['agent-step'] || 0) +
        ' · 摘要 POST ' + (c['history-summary'] || 0) +
        ' · /models ' + (c.catalog || 0) +
        ' · 工具请求 ' + (c.tool_calls || c.fixture_request || 0) +
        ' · 图像记录 ' + (c.image_blocks || c.fixture_frame || 0) +
        ' · 流结束缺失 ' + ((c['agent-step'] || 0) + (c['history-summary'] || 0) + (c.catalog || 0) + (c.unknown || 0) - (c.known_stream_ends || 0));
      $('summary').textContent += imported.schema === 'native' ?
        ' · 已知完整模型请求并集 ' + sec(imported.model_complete_union_s) +
        ' · GA 已知并集 ' + sec(imported.ga_known_union_s) +
        ' · 两者重叠 ' + sec(imported.model_ga_overlap_s) :
        ' · 模型至响应头已知并集 ' + sec(imported.model_observed_union_s) +
        ' · 摘要至响应头 ' + sec(imported.summary_observed_union_s) + '（完整生成耗时未知）';
      if (imported.first_summary) $('summary').textContent +=
        ' · 首次摘要 POST #' + imported.first_summary.post +
        '（此前 ' + imported.first_summary.after_agent_steps + ' 次 agent POST）';
    }
    if (data.unlocated_events?.length) $('summary').textContent += '　·　' + data.unlocated_events.length + ' 条时间未定位';
    const lanes = laneOrder.filter((l) => rows.some((r) => r.lane === l));
    $('filter').replaceChildren(
      ...['全部类型', ...lanes].map((t) => el('option', t)),
    );
    $('export').disabled = false; $('export-xlsx').disabled = !integrated || !!offline;
    selected =
      rows.find(
        (r) => r.lane === 'GA 工具' && r.detail.before && r.detail.after,
      ) ||
      rows.find((r) => r.lane === 'HTTP 往返') ||
      rows[0];
    if (selection.has('at')) {
      const t = Number(selection.get('at'));
      const lane = selection.get('lane');
      const identity=selection.get('call');
      const target = rows.find(r=>r.lane===lane&&r.start.toFixed(4)===selection.get('at')&&(!identity||eventIdentity(r)===identity)) ||
        rows.find(r=>r.lane===lane&&r.start<=t&&r.end>=t);
      if (target) selected = target;
    }
    if (selection.has('unlocated'))
      selected = data.unlocated_events?.[Number(selection.get('unlocated'))] || selected;
    restoreTimeView(selection);
    $('chart').revealSelection=selection.has('at');
    renderOverview(rows, data.breakdown);
    draw();
    detail();
    if (selection.has('at')) $('timeline-panel').scrollIntoView({block:'start'});
  } catch (e) {
    if (revision === version) {
      clearRun('记录不可用');
      $('summary').textContent = e.message;
    }
  }
}
function renderUnlocated() {
  const rows = data.unlocated_events || [];
  $('unlocated-panel').hidden = !rows.length;
  $('unlocated-title').textContent = '时间未定位 · ' + rows.length + ' 条';
  $('unlocated').replaceChildren();
  if (!rows.length) return;
  $('unlocated').append(el('p', '原记录没有可靠时间；未放入时间轴及耗时统计。', 'note'));
  rows.forEach((r) => {
    const b = el('button', r.name + (r.detail.status === 'failed' ? ' · 失败' : ''));
    b.onclick = () => select(r);
    $('unlocated').append(b);
  });
}
function renderOverview(rows, breakdown) {
  const parts = Object.entries(breakdown || {}).sort((a, b) => b[1] - a[1]);
  const byGroup = new Map();
  if (kind === 'dsh') {
    for (const row of rows) {
      if (!row.summary_group || row.end <= row.start) continue;
      if (!byGroup.has(row.summary_group)) byGroup.set(row.summary_group, []);
      byGroup.get(row.summary_group).push(row);
    }
  }
  const longest = parts.find(([name]) => byGroup.has(name))?.[0] || byGroup.keys().next().value;
  $('overview-layout').classList.toggle('has-slow-events', Boolean(longest && parts.length));
  if (longest) {
    renderSlowEvents(longest, byGroup.get(longest));
    $('back-overview').hidden = false;
  }
  if (!parts.length) return;
  $('overview').hidden = false;
  const total = parts.reduce((sum, [, s]) => sum + s, 0);
  const box = $('breakdown');
  box.replaceChildren();
  for (const [name, s] of parts) {
    const candidates = byGroup.get(name);
    const line = el(candidates ? 'button' : 'div', null, 'part');
    const meter = el('progress');
    meter.max = total;
    meter.value = s;
    line.append(
      el('span', name),
      meter,
      el('b', sec(s)),
      el('small', ((s / total) * 100).toFixed(1) + '%'),
    );
    if (candidates) {
      line.setAttribute('aria-controls', 'slow-events');
      line.setAttribute('aria-pressed', String(name === longest));
      line.onclick = () => {
        for (const button of box.querySelectorAll('button.part')) button.setAttribute('aria-pressed', String(button === line));
        renderSlowEvents(name, candidates);
      };
    }
    box.append(line);
  }
  const checks = rows
    .filter((r) => r.detail.recheck)
    .sort((a, b) => b.detail.recheck.seconds - a.detail.recheck.seconds);
  const review = $('rechecks');
  review.replaceChildren();
  if (!checks.length) return;
  const details = el('details');
  const seconds = checks.reduce((sum, r) => sum + r.detail.recheck.seconds, 0);
  details.append(
    el(
      'summary',
      '动作后又请求观察：' + checks.length + ' 次 · 涉及 ' + sec(seconds),
    ),
  );
  details.append(
    el(
      'p',
      '仅列出同一回合、同一桌面记录中有独立 HTTP 请求证据的复查。时间已计入上方分类，能否省掉需对照两张截图判断。',
      'note',
    ),
  );
  for (const r of checks) {
    const b = el(
      'button',
      r.detail.recheck.action + ' → 再观察　' + sec(r.detail.recheck.seconds),
    );
    b.onclick = () => {
      select(r);
      $('detail').scrollIntoView({ block: 'nearest' });
    };
    details.append(b);
  }
  review.append(details);
}
function renderSlowEvents(group, rows) {
  $('slow-events-panel').hidden = false;
  $('slow-events-title').textContent = group + ' · 耗时最长';
  const all = $('slow-events-all');
  all.textContent = '查看全部 ' + rows.length + ' 项';
  all.onclick = () => {
    eventGroup = group;
    const filter = $('event-group');
    filter.textContent = group + ' ×';
    filter.setAttribute('aria-label', '清除分类筛选 ' + group);
    filter.hidden = false;
    $('filter').value = '全部类型';
    $('event-search').value = '';
    $('event-status').value = '';
    $('event-order').value = 'duration';
    limit = 100;
    $('chart').timingView = null;
    draw();
    $('events-panel').scrollIntoView({block:'start'});
    $('event-search').focus({preventScroll:true});
  };
  const ranked = [...rows].sort((a,b) => (b.end-b.start)-(a.end-a.start));
  const list = $('slow-events');
  const mainRequests = data.events.filter(r => r.detail.span_id && r.detail.purpose === 'agent');
  const requestNumber = new Map(mainRequests.map((r,i) => [r.detail.span_id,i+1]));
  list.replaceChildren();
  for (const row of ranked.slice(0,5)) {
    const name = row.lane === 'GA 工具' ? row.name.split('__').at(-1) : row.name;
    const button = el('button', null, 'slow-event');
    const label = el('span', name);
    const number = requestNumber.get(row.detail.parent_span_id);
    const context = (number ? '主请求 ' + number + ' · ' : '') + '原始 +' + (row.start-full[0]).toFixed(2) + ' s';
    label.append(el('small', context));
    button.append(label, el('strong', durationLabel(row)), el('span', '↗', 'jump'));
    button.setAttribute('aria-label', '定位 ' + name + '，' + context + '，' + durationLabel(row));
    button.onclick = () => {
      list.querySelector('[data-located]')?.removeAttribute('data-located');
      button.dataset.located = '';
      locateEvent(row);
    };
    list.append(button);
  }
}
function locateEvent(row) {
  const parentId = row.detail.parent_span_id || row.detail.parent_request_id;
  const parent = parentId && data.events.find(r => r.detail.span_id === parentId);
  const start = displayTime(parent?.start ?? row.start), end = displayTime(parent?.end ?? row.end);
  const pad = Math.max(2,(end-start)*.3);
  $('chart').timingView = {runKey:key,left:Math.max(0,start-pad),right:Math.min(displayTime(full[1]),end+pad),full:false};
  $('chart').revealSelection = true;
  select(row);
  $('timeline-panel').scrollIntoView({block:'start'});
  $('detail-title').focus({preventScroll:true});
}
function activeSegments() {
  return $('compact-time')?.checked && data?.activity?.available ? data.activity.segments : null;
}
function displayTime(t, segments=activeSegments()) {
  if(!segments)return t-full[0];
  let lower=0, upper=segments.length;
  while(lower<upper){
    const middle=Math.floor((lower+upper)/2);
    if(segments[middle].end<t)lower=middle+1;
    else upper=middle;
  }
  const segment=segments[lower];
  return segment?segment.offset+Math.max(0,t-segment.start):data.activity.active_seconds;
}
function draw() {
  if (!data?.events.length) return;
  const a=data.activity, segments=activeSegments();
  $('activity-note').textContent=segments ?
    '保留 '+sec(a.active_seconds)+' 的已记录区间，折叠 '+sec(a.idle_seconds)+' 的无记录间隔。刻度为折叠后的累计时间。' +
    (a.basis==='tools_only'?' 此来源只含工具记录。':' 回合外已记录的事件也会保留。') :
    (a?.available?'显示自然时间，保留原始间隔。':'缺少完整回合边界，按自然时间显示。');
  const mapping = {'图片摘要':'image_processing','后台请求':'cli','等待首段内容':'model_wait','请求收尾':'client_finish','步骤衔接':'client_bridge','请求边界缺失':'client_missing','模型调用':'model','回合':'execution','请求准备':'request_build','HTTP 往返':'http_headers','响应流':'http_body','GA 工具':'desktop','其他工具':'communication','Token':'parse','对话':'brain_session','未细分':'unclassified','关联说明':'storage'};
  const spans = data.events.map((event, index) => {
    const start=displayTime(event.start,segments), end=displayTime(event.end,segments);
    return {
      id: event.detail.span_id || 'event-' + index, parent_id: event.detail.parent_span_id || event.detail.parent_request_id, lane: mapping[event.lane] || 'storage',
      name: event.name, status: event.detail.status, start_s: start, end_s: end,
      duration_s: Math.max(0,end-start), step_id: String(index),
    };
  });
  const lanes = [...new Set(data.events.map(event => event.lane))].map(name => ({id: mapping[name] || 'storage', name}));
  const host = $('chart');
  host.classList.add('desktop-timeline');
  host.timingRelations = $('relations');
  if(selected){const current=host.timingView||{runKey:key,full:true};host.timingView={...current,selected:spans[data.events.indexOf(selected)]};}
  host.exportTrace = () => $('export').click();
  host.commitTimingRange = updateViewUrl;
  host.onTimingRange = (a,b) => {
    const moved=range[0]!==a||range[1]!==b;
    range=[a,b];
    renderEvents();
    if(moved){
      clearTimeout(viewUrlTimer);
      viewUrlTimer=setTimeout(updateViewUrl,160);
    }
  };
  host.onTimingSelect = span => {
    selected = data.events[Number(span.step_id)];
    updateEventUrl(selected);
    detail();
  };
  matureTiming(host, {id:key, timing:{available:true,duration_label:segments?'已记录区间':'记录跨度',duration_s:displayTime(full[1],segments),spans,lanes,breaks:(segments||[]).slice(1).map((segment,index)=>({at:segment.offset,seconds:segment.start-segments[index].end})),breakdown:lanes.map(lane=>{const ranges=spans.filter(s=>s.lane===lane.id).map(s=>[s.start_s,s.end_s]).sort((a,b)=>a[0]-b[0]);let end=-Infinity,seconds=0;for(const [a,b] of ranges){seconds+=Math.max(0,b-Math.max(end,a));end=Math.max(end,b);}return {lane:lane.id,name:lane.name,seconds};})}});
}
function eventStatus(row) {
  const d=row.detail;
  if (d.parent_span_id) return '';
  if (d.status==='failed'||d.outcome==='error'||d.outcome==='eof_without_done') return 'failed';
  return d.end_known===false||d.stream_end_known===false ? 'unfinished' : '';
}
function visible() {
  const segments=activeSegments();
  const lane=$('filter').value, status=$('event-status').value;
  const query=$('event-search').value.trim().toLowerCase();
  const matches=data.events.filter(
    (v) =>
      (lane === '全部类型' || v.lane === lane) &&
      (!eventGroup || v.summary_group === eventGroup) &&
      (!status || eventStatus(v) === status) &&
      displayTime(v.end,segments) >= range[0] &&
      displayTime(v.start,segments) <= range[1] &&
      (!query || [v.name,v.lane,v.detail.model,v.detail.request_id,v.detail.call_id,
        ...(v.detail.actions||[]).map(action=>action['动作'])].join(' ').toLowerCase().includes(query)),
  );
  if ($('event-order').value === 'duration') {
    const duration = row => eventStatus(row) === 'unfinished' ? -1 : row.end-row.start;
    matches.sort((a,b)=>duration(b)-duration(a));
  }
  return matches;
}
function renderEvents() {
  const box = $('events');
  if (!data) return;
  const rows = visible();
  const listed=rows.slice(0,limit);
  const signature=JSON.stringify([rows.length,...listed.map(r=>[eventIds.get(r),displayTime(r.start).toFixed(2)])]);
  if (box.dataset.signature===signature) {
    const active=box.querySelector('.event.active');
    const target=box.querySelector('[data-event="'+eventIds.get(selected)+'"]');
    if (active!==target) {
      active?.classList.remove('active');
      active?.removeAttribute('aria-current');
      target?.classList.add('active');
      target?.setAttribute('aria-current','true');
    }
    return;
  }
  const focused=box.contains(document.activeElement)?document.activeElement.dataset.event:null;
  box.dataset.signature=signature;
  $('events-count').textContent=rows.length+' 项';
  box.replaceChildren();
  for (const r of listed) {
    const b = el('button', null, 'event');
    b.dataset.event=eventIds.get(r);
    b.classList.toggle('active', selected === r);
    if(selected===r)b.setAttribute('aria-current','true');
    const desc = el('span', r.name, 'desc');
    const status=eventStatus(r);
    desc.append(el('small', r.lane + (status==='failed'?' · 异常':status==='unfinished'?' · 结束未记录':'')));
    b.append(
      el('span', '+' + displayTime(r.start).toFixed(2)),
      desc,
      el('span', durationLabel(r)),
    );
    b.onclick = () => select(r);
    box.append(b);
  }
  if (rows.length > limit) {
    const b = el('button', '显示更多（共 ' + rows.length + '）', 'more');
    b.onclick = () => {
      limit += 150;
      renderEvents();
    };
    box.append(b);
  }
  if (!rows.length) box.append(el('p', '当前时间范围内没有匹配的事件。', 'empty'));
  if(focused!=null)box.querySelector('[data-event="'+focused+'"]')?.focus({preventScroll:true});
}
function updateEventUrl(r) {
  if (!r) return;
  const url = new URL(location.href);
  for (const name of ['at','lane','call','unlocated']) url.searchParams.delete(name);
  if (r.start == null) url.searchParams.set('unlocated', data.unlocated_events.indexOf(r));
  else {
    url.searchParams.set('at', r.start.toFixed(4));
    url.searchParams.set('lane', r.lane);
    const identity=eventIdentity(r);
    if(identity)url.searchParams.set('call',identity);
  }
  writeTimeView(url.searchParams);
  replaceTimingUrl(url);
}
function select(r) {
  selected = r;
  updateEventUrl(r);
  draw();
  detail();
}
function enlarge(node, title) {
  const dialog = $('evidence-viewer');
  const close = el('button', '关闭');
  close.className = 'close-viewer';
  close.onclick = () => dialog.close();
  const copy = node.cloneNode(true);
  if (copy.tagName === 'A') copy.replaceChildren(...copy.children);
  copy.removeAttribute('href');
  copy.classList.add('enlarged-evidence');
  copy.removeAttribute('role');
  copy.removeAttribute('tabindex');
  const originals = node.querySelectorAll('canvas');
  copy.querySelectorAll('canvas').forEach((canvas, i) => canvas.getContext('2d').drawImage(originals[i], 0, 0));
  const zoom = el('button', '原始尺寸');
  zoom.className = 'zoom-viewer';
  zoom.onclick = () => { const native = copy.classList.toggle('native-pixels'); zoom.textContent = native ? '适应窗口' : '原始尺寸'; };
  dialog.replaceChildren(close, zoom, el('h2', title), copy);
  dialog.showModal();
}
function zoomable(node, title) {
  node.tabIndex = 0;
  node.setAttribute('role', 'button');
  node.setAttribute('aria-label', title + '，点击放大');
  node.title = '点击放大';
  node.onclick = () => enlarge(node, title);
  node.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); enlarge(node, title); } };
}
function sourceRegion(source, size, box, title) {
  const figure = el('figure', null, 'evidence-source');
  const visual = el('div', null, 'source-view');
  const image = el('img');
  image.alt = title;
  const rectangle = el('span', null, 'crop-outline');
  rectangle.style.cssText = `left:${100*box[0]/size[0]}%;top:${100*box[1]/size[1]}%;width:${100*(box[2]-box[0])/size[0]}%;height:${100*(box[3]-box[1])/size[1]}%`;
  visual.append(image, rectangle);
  image.onerror = () => { visual.replaceChildren(el('p', '归档原帧不可用', 'note')); };
  figure.append(el('figcaption', title), visual);
  loadEvidenceImage(image, source, () => zoomable(figure, title));
  return {figure, image};
}
function frameLink(source, title) {
  const link = el('a', title);
  const image = el('img');
  image.alt = title;
  image.onerror = () => {
    image.replaceWith(el('small', '（原帧不可用）'));
    link.removeAttribute('href');
    link.onclick = null;
  };
  link.append(image);
  loadEvidenceImage(image, source, url => {
    link.href = url;
    link.onclick = event => {event.preventDefault(); enlarge(link, title);};
  });
  return link;
}
function inspection(box, info) {
  const section = el('section', null, 'evidence');
  section.append(el('h4', '历史证据 · ga_inspect'), el('p', '裁剪来自已归档原帧；红框标出来源。点击图片放大。', 'note'));
  if (!info.source) {
    section.append(el('p', '未关联到本次记录的归档原帧。', 'note'));
    box.append(section);
    return;
  }
  const {figure, image} = sourceRegion(info.source, info.size, info.box, '原帧与裁剪位置');
  const crop = el('figure', null, 'crop-view');
  const canvas = el('canvas');
  canvas.setAttribute('aria-label', '历史裁剪放大图');
  canvas.width = info.box[2]-info.box[0];
  canvas.height = info.box[3]-info.box[1];
  image.onload = () => {
    if (image.naturalWidth !== info.size[0] || image.naturalHeight !== info.size[1]) {
      crop.replaceChildren(el('p', '原帧尺寸与裁剪记录不符，未重建裁剪。', 'note'));
      return;
    }
    canvas.getContext('2d').drawImage(image, ...info.box.slice(0,2), canvas.width, canvas.height, 0, 0, canvas.width, canvas.height);
  };
  crop.append(el('figcaption', '历史裁剪 · 按归档像素框重建'), canvas);
  zoomable(crop, '历史裁剪放大图');
  section.append(figure, crop, el('p', '原图 ' + info.size.join(' × ') + ' px · 像素框 [' + info.box.join(', ') + '] · 仅供阅读历史证据', 'note'));
  box.append(section);
}
function capabilityFacts(box, value) {
  const section = el('section', null, 'capabilities');
  section.append(el('h4', '能力查询 · ' + ({host:'本机', vm:'虚拟机'}[value.target] || '目标未确认')));
  const relation = {same_user_verified:'执行身份与当前活动物理控制台用户一致（本次已核验）', different_user_verified:'执行身份与当前交互用户不同', unknown:'执行身份与当前交互用户的关系未确认'};
  section.append(el('p', relation[value.user_relation] || relation.unknown, 'measure'));
  if (value.observed_unix != null) section.append(el('p', '查询时间：' + local(value.observed_unix), 'note'));
  if (value.status === 'unsupported') section.append(el('p', '客体只读协议不支持，未取得客体事实。', 'note'));
  const statuses = {association_found:'已找到文件关联',no_association_in_scope:'限定范围内无文件关联',executable_resolved:'已解析可执行程序',not_found_in_scope:'限定范围内未找到',unknown:'未确认'};
  const table = el('table', null, 'facts');
  const head = el('tr');
  ['请求项','查询结果','程序','范围'].forEach(t => head.append(el('th',t)));
  table.append(head);
  for (const fact of value.facts || []) {
    const row = el('tr');
    [fact.query, statuses[fact.status] || '未确认', fact.executable || '—', {machine:'整机关联',execution_user:'执行用户关联',bounded_program_search:'限定程序位置'}[fact.scope] || '未确认'].forEach(t => row.append(el('td',t)));
    table.append(row);
  }
  if (value.facts?.length) section.append(table);
  section.append(el('p', '请求 ' + value.requested_count + ' 项 · 返回 ' + (value.facts?.length || 0) + ' 项；仅为只读查询，应用启动情况需另行验证。', 'note'));
  box.append(section);
}
function pixelEvidence(box, value) {
  const section = el('section', null, 'evidence');
  section.append(el('h4', '动作后的证据窗'), el('p', '采样 ' + value.samples + ' 帧 · 请求窗口 ' + value.requested_ms + ' ms；时间相对输入提交。', 'note'));
  if (value.latest_sample_after_input_ms != null) section.append(el('p', '当前整图采样：输入后 +' + value.latest_sample_after_input_ms + ' ms', 'measure'));
  const history = value.historical;
  if (history?.image) {
    const figure = el('figure', null, 'crop-view');
    const image = el('img'); image.alt = '历史像素证据';
    image.onerror = () => image.replaceWith(el('p', '历史裁剪文件不可用', 'note'));
    figure.append(el('figcaption', '历史像素证据 · 输入后 +' + history.after_input_ms + ' ms'), image);
    loadEvidenceImage(image, history.image, () => zoomable(figure, '历史像素证据'));
    section.append(figure);
    if (history.current_source) section.append(sourceRegion(history.current_source, history.size, history.box, '区域位置参考 · 当前返回整图').figure);
    section.append(el('p', '历史裁剪仅供阅读。继续操作需依据当前可操作整图。', 'note'));
  } else section.append(el('p', '本次记录没有历史裁剪图。', 'note'));
  box.append(section);
}
function sampling(box, f) {
  const states = {
    settled: '变化后短时稳定',
    deadline: '观察到变化，达到采样时限',
    no_change_observed: '采样期间未见明显变化',
    window_not_ready: '等待目标窗口到时',
  };
  box.append(
    el(
      'p',
      (states[f.state] || f.state) +
        ' · ' +
        f.samples +
        ' 帧 · ' +
        f.sample_ms +
        ' ms',
      'measure',
    ),
  );
  if (f.changed_before_input != null)
    box.append(
      el(
        'p',
        '输入前复采：' +
          (f.changed_before_input
            ? '与上次返回画面已有差异'
            : '与上次返回画面接近'),
        'note',
      ),
    );
  if (f.first_change_ms != null)
    box.append(el('p', '首次观测变化 +' + f.first_change_ms + ' ms', 'note'));
  const series = f.series_ms_window_pixels_motion_coherent;
  if (f.expected_window) {
    const target = f.expected_window === true ? '新的前台窗口' :
      typeof f.expected_window === 'string' ? f.expected_window :
      [f.expected_window.app, f.expected_window.title].filter(Boolean).join(' · ');
    box.append(el('p','期望：'+target+'　·　'+(f.window_ready?'已确认就绪':'未确认就绪'),'note'));
  }
  if (series)
    box.append(
      el(
        'p',
        '稳定判定范围：' +
          (f.scope === 'watch_region' ? '指定结果区' : f.focus_box_px || f.focus_box_1000 ? '新前台窗口' : '整张屏幕') +
          '。采样时间从动作后的观察开始计算。',
        'note',
      ),
    );
  if (series?.length) {
    const table = el('table', null, 'samples');
    let tr = el('tr');
    for (const v of ['毫秒', '窗口变', '相对前图变', '帧间变', '采样一致'])
      tr.append(el('th', v));
    table.append(tr);
    for (const row of series) {
      tr = el('tr');
      row.forEach((x, i) => tr.append(el('td', i ? (x ? '是' : '否') : x)));
      table.append(tr);
    }
    box.append(table);
  }
}
function detail() {
  const r = selected,
    box = $('detail');
  box.replaceChildren();
  $('detail-scroll').scrollTop=0;
  $('locate-selected').hidden=r?.start==null;
  if (!r) return;
  box.append(
    el('h3', r.name),
    el(
      'p',
      r.start == null ? '时间未定位 · 未计入耗时统计' : '时间轴 +' +
        displayTime(r.start).toFixed(3) +
        ' s　→　+' +
        displayTime(r.end).toFixed(3) +
        ' s　·　' +
        durationLabel(r),
      'measure',
    ),
  );
  if (r.start != null && activeSegments()) box.append(el('p', '原始时间 ' + local(r.start), 'note'));
  if (r.name === 'ga_capabilities') box.append(el('p', '计时覆盖本次只读能力查询，不取得输入控制权。', 'note'));
  else if (r.name === 'ga_inspect') box.append(el('p', '计时覆盖归档原帧读取与裁剪。', 'note'));
  else if (r.detail.meaning) box.append(el('p', r.detail.meaning, 'note'));
  else if (data.measurement) box.append(el('p', '导入日志仅保证已记录的边界；未知结束显示点。模型请求包含网络与上游等待，不能解释为纯计算。', 'note'));
  else if (notes[r.lane]) box.append(el('p', notes[r.lane], 'note'));
  const d = r.detail,
    dl = el('dl');
  const failedGa=kind==='dsh'&&r.lane==='GA 工具'&&d.status==='failed';
  if(failedGa){
    const failure=el('div',null,'ga-call-failure');
    failure.append(el('strong','调用失败'),el('p',d.stop_reason||'日志未记录失败原因'));
    if(d.requested_actions?.length)failure.append(el('p','请求动作 · '+d.requested_actions.join(' → ')));
    const sent=d.input_sent===true?'已发送输入':d.input_sent===false?'未发送输入':'日志未确认是否发送输入';
    failure.append(el('p',sent));
    box.append(failure);
  }
  const showSummaries = kind === 'dsh' && r.lane === '请求准备' && d.parent_span_id && Number.isFinite(d.summary_ms) && d.summary_ms > 0;
  if (showSummaries) {
    const summaries = data.events.filter(event => event.lane === '图片摘要' && event.detail.parent_request_id === d.parent_span_id)
      .sort((a,b) => (b.end-b.start)-(a.end-a.start));
    const block = el('div', null, 'request-summaries');
    block.append(el('strong', '图片摘要 ' + sec(d.summary_ms/1000)), el('p', '已计入本次请求准备耗时', 'note'));
    for (const [index, event] of summaries.entries()) {
      const link = el('button', '摘要请求 ' + (index+1) + ' · ' + durationLabel(event));
      link.onclick = () => locateEvent(event);
      block.append(link);
    }
    box.append(block);
  }
  for (const [k, v] of Object.entries(d)) {
    if ((k === 'summary_ms' && showSummaries)||(k === 'stop_reason'&&failedGa)) continue;
    const translated = typeof v === 'boolean' ? (v ? '是' : '否') :
      k === 'outcome' ? ({completed:'完整结束',cancelled:'已取消',error:'请求失败',eof_without_done:'流已断开，缺少协议结束标记'}[v] || v) :
      k === 'purpose' ? ({agent:'主模型请求',image_summary:'图片摘要','session-title':'会话标题'}[v] || v) :
      k === 'status' ? ({completed:'已完成',failed:'失败'}[v] || v) : v;
    if (v != null && labels[k] && k !== 'meaning') dl.append(el('dt', labels[k]), el('dd', translated));
  }
  box.append(dl);
  if (d.span_id && d.phase_times?.length) {
    const table = el('table');
    for (const phase of d.phase_times) {
      const row = el('tr'); row.append(el('th', phase.name), el('td', sec(phase.seconds))); table.append(row);
    }
    box.append(table);
  }
  if (d.missing_images?.length) box.append(el('p', '缺少归档图：' + d.missing_images.join('、') + '。该处未内嵌图片。', 'note'));
  if (d.inspection) inspection(box, d.inspection);
  if (d.capabilities) capabilityFacts(box, d.capabilities);
  if (d.pixel_observation) pixelEvidence(box, d.pixel_observation);
  for (const action of d.actions || []) {
    const facts=[action['动作']];
    if(action['提交事件']!=null)facts.push('提交 '+action['提交事件']+' 个输入事件');
    if(action['执行毫秒']!=null)facts.push('执行 '+action['执行毫秒']+' ms');
    if(facts.filter(Boolean).length)box.append(el('p',facts.filter(Boolean).join(' · ')));
    const times = action['分段毫秒'];
    if (times)
      box.append(
        el(
          'p',
          '输入前采样 ' +
            times.before_sample +
            ' ms　·　校验与执行 ' +
            times.validate_and_execute +
            ' ms　·　观察与保存 ' +
            times.feedback_and_save +
            ' ms',
          'note',
        ),
      );
    if (times && times.fixed_wait != null) {
      box.append(el('p', '主动固定等待 ' + times.fixed_wait + ' ms · 连续观察/采图 ' + times.observation + ' ms · 编码与保存 ' + times.save + ' ms · 观察重试及外围处理 ' + times.observation_overhead + ' ms', 'note'));
      if (times.explicit_wait) box.append(el('p', '显式 wait 动作 ' + times.explicit_wait + ' ms（已包含在执行中，不重复相加）', 'note'));
    } else if (times) box.append(el('p', '旧记录未拆分等待、观察与保存，不能从总时长反推各项。', 'note'));
    if (action['采样']) sampling(box, action['采样']);
  }
  if (d.feedback) sampling(box, d.feedback);
  const frames = el('div', null, 'frames');
  if (d.recheck) {
    box.append(
      el(
        'p',
        d.recheck.action +
          ' 回图至本次观察返回 ' +
          sec(d.recheck.seconds) +
          '，期间测到 ' +
          d.recheck.requests +
          ' 次 HTTP 请求，累计 ' +
          sec(d.recheck.http_seconds) +
          '。',
        'measure',
      ),
    );
    if (d.recheck.frame) frames.append(frameLink(d.recheck.frame, '上次动作返回帧'));
  }
  for (const [k, label] of [
    ['before', '动作依据帧'],
    ['after', d.pixel_observation ? '当前返回整图' + (d.pixel_observation.latest_sample_after_input_ms != null ? ' · 输入后 +' + d.pixel_observation.latest_sample_after_input_ms + ' ms' : '') : '返回帧'],
  ]) {
    if (d[k]) frames.append(frameLink(d[k], label));
  }
  box.append(frames);
}
$('kinds').onclick = (e) => {
  if (!e.target.dataset.kind || e.target.dataset.kind === kind) return;
  kind = e.target.dataset.kind;
  key = '';
  version++;
  clearRun('选择运行记录');
  updateRunUrl('');
  $('catalog').textContent = '正在读取记录…';
  $('search').value = '';
  list(true);
};
let timer;
$('search').oninput = () => {
  clearTimeout(timer);
  timer = setTimeout(() => list(), 180);
};
$('filter').onchange = () => {
  limit = 100;
  renderEvents();
};
$('event-search').oninput = $('event-status').onchange = $('event-order').onchange = $('filter').onchange;
$('event-group').onclick = () => {
  eventGroup='';
  $('event-group').hidden=true;
  $('filter').onchange();
  $('event-search').focus();
};
$('locate-selected').onclick = () => locateEvent(selected);
$('back-overview').onclick = () => {
  $('overview-layout').scrollIntoView({block:'start'});
  const list = $('slow-events');
  (list.querySelector('[data-located]') || list.querySelector('.slow-event'))?.focus({preventScroll:true});
};
$('reset').onclick = () => {
  $('chart').timingView=null;
  draw();
};
$('export').onclick = () => {
  const events = [];
  for (const [i, l] of laneOrder.entries())
    events.push({
      name: 'thread_name',
      ph: 'M',
      pid: 1,
      tid: i + 1,
      args: { name: l },
    });
  for (const r of data.events) {
    const ts = Math.round((r.start - full[0]) * 1e6),
      dur = Math.round((r.end - r.start) * 1e6);
    events.push({
      name: r.name,
      cat: r.lane,
      ph: dur ? 'X' : 'i',
      ...(dur ? { dur } : { s: 't' }),
      ts,
      pid: 1,
      tid: laneOrder.indexOf(r.lane) + 1,
      args: r.detail,
    });
  }
  const url = URL.createObjectURL(
    new Blob([JSON.stringify({ traceEvents: events })], {
      type: 'application/json',
    }),
  );
  const a = el('a');
  a.href = url;
  a.download = 'ga-trace-' + key.split('/')[1] + '.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
};
window.addEventListener('resize', draw);
$('evidence-viewer').onclick = (e) => { if (e.target === $('evidence-viewer')) $('evidence-viewer').close(); };
list(true, key);

window.addEventListener('pagehide',event=>{if(!event.persisted)releaseFrames();});

$('include-other').onchange=()=>{includeOtherByKind[kind]=$('include-other').checked;list(true);};
$('compact-time').onchange=()=>{$('chart').timingView=null;draw();updateViewUrl();detail();};

$('export-xlsx').onclick = async () => {
  const button=$('export-xlsx'), selectedKey=key, title=data?.title||'会话';
  button.disabled=true;button.textContent='正在生成 Excel…';
  try {
    const response=await fetch('/api/timing/spreadsheet?key='+encodeURIComponent(selectedKey),{headers:apiHeaders});
    if(!response.ok)throw new Error(await response.text());
    const url=URL.createObjectURL(await response.blob()),a=document.createElement('a');
    a.href=url;a.download=title.replace(/[\\/:*?"<>|]/g,'_')+'-耗时分析.xlsx';a.click();setTimeout(()=>URL.revokeObjectURL(url),60000);
  } catch(error){alert('表格生成失败：'+error.message);}
  finally {button.textContent='下载耗时数据表 .xlsx';button.disabled=!data||!integrated||!!offline;}
};
