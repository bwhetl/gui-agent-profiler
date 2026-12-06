/* 统一处理可见高度、Windows 全屏底部留白和浮动标注入口。 */
(() => {
  const root=document.documentElement;
  const button=document.querySelector('.floating-feedback');
  const storageKey='ga-feedback-position';
  let position=null, drag=null, suppressClick=false;
  try{const p=JSON.parse(localStorage.getItem(storageKey));if(p&&Number.isFinite(p.x)&&Number.isFinite(p.y))position=p;}catch{}
  function dimensions(){
    const viewport=window.visualViewport;
    const height=viewport?viewport.height:innerHeight;
    // F11 不触发 Fullscreen API；浏览器占满显示器时同样预留任务栏高度。
    const full=!!document.fullscreenElement||innerHeight>=screen.height-4;
    // 自动隐藏任务栏出现时不会缩小浏览器 viewport，因此全屏至少留 48 CSS 像素。
    const inset=full?Math.max(48,Math.min(120,screen.height-screen.availHeight)):0;
    return {width:viewport?viewport.width:innerWidth,height:height-inset,inset};
  }
  function move(x,y){
    const d=dimensions(),w=button.offsetWidth||30,h=button.offsetHeight||30;
    const left=Math.max(8,Math.min(d.width-w-8,x)),top=Math.max(8,Math.min(d.height-h-8,y));
    button.style.left=left+'px';button.style.top=top+'px';button.style.right='auto';button.style.bottom='auto';
    return {x:left/Math.max(1,d.width-w),y:top/Math.max(1,d.height-h)};
  }
  function update(){
    const d=dimensions();root.style.setProperty('--ga-viewport-height',(d.height+d.inset)+'px');root.style.setProperty('--ga-bottom-inset',d.inset+'px');
    if(button){const w=button.offsetWidth||30,h=button.offsetHeight||30;move(position?position.x*(d.width-w):d.width-w-14,position?position.y*(d.height-h):Math.min(120,d.height/3));}
    window.dispatchEvent(new Event('ga-viewport-change'));
  }
  if(button){
    button.addEventListener('pointerdown',event=>{
      if(event.button!==0)return;
      const rect=button.getBoundingClientRect();drag={x:event.clientX,y:event.clientY,left:rect.left,top:rect.top,moved:false};suppressClick=false;button.setPointerCapture(event.pointerId);
    });
    button.addEventListener('pointermove',event=>{
      if(!drag)return;const dx=event.clientX-drag.x,dy=event.clientY-drag.y;
      if(Math.hypot(dx,dy)>5)drag.moved=true;
      if(drag.moved){position=move(drag.left+dx,drag.top+dy);button.classList.add('dragging');}
    });
    const finish=()=>{if(!drag)return;suppressClick=drag.moved;drag=null;button.classList.remove('dragging');if(position)try{localStorage.setItem(storageKey,JSON.stringify(position));}catch{}};
    button.addEventListener('pointerup',finish);button.addEventListener('pointercancel',finish);
    button.addEventListener('click',event=>{if(suppressClick){event.preventDefault();event.stopImmediatePropagation();suppressClick=false;}},true);
  }
  window.addEventListener('resize',update);window.visualViewport?.addEventListener('resize',update);
  document.addEventListener('fullscreenchange',update);
  window.addEventListener('storage',event=>{if(event.key===storageKey){try{position=JSON.parse(event.newValue);}catch{}update();}});
  update();
})();
