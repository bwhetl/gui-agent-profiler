'use strict';
const states={unbound:'未绑定',idle:'已绑定',waiting:'等待中',reserved:'正在连接',active:'使用中',closed:'已结束',cancelled:'已取消',expired:'连接已断开'};
let fingerprint='';
const element=(tag,text)=>{const node=document.createElement(tag);node.textContent=text;return node;};
async function request(path,body){
  const headers={'X-GA-Token':sessionStorage.getItem('ga-workbench-token')||''};
  if(body)headers['Content-Type']='application/json';
  const response=await fetch(path,body?{method:'POST',headers,body:JSON.stringify(body)}:{headers});
  const value=await response.json();if(!response.ok)throw Error(value.error||'请求失败');return value;
}
async function update(){
  try{
    const data=await request('/api/routing');
    const stamp=JSON.stringify([data.machines,data.sessions.map(s=>[s.id,s.label,s.machine,s.state,s.connected,s.position])]);
    const message=document.getElementById('message');
    message.textContent=data.machines.length?'':'尚未登记设备，请先运行“配置GA会话入口.cmd”。';
    message.hidden=!message.textContent;
    message.className='';
    if(stamp===fingerprint)return;
    fingerprint=stamp;const list=document.getElementById('sessions');list.replaceChildren();
    const machineLabels=new Map(data.machines.map(machine=>[machine.id,machine.label]));
    if(!data.sessions.length)list.append(element('p','还没有通过会话入口接入的 agent。'));
    for(const session of data.sessions){
      const card=element('article','');card.className='session';
      const identity=element('div','');identity.className='identity';identity.append(element('h2',session.label),element('small',`${session.client} · ${session.id.slice(0,8)}`));
      const machine=element('span',machineLabels.get(session.machine)??session.machine??'未绑定设备');machine.className='machine';
      const state=element('span',!session.connected&&!['closed','cancelled','expired'].includes(session.state)?'连接已断开':states[session.state]);state.className='state';
      if(session.connected&&session.position)state.textContent+=` · 队列第 ${session.position} 位`;
      card.append(identity,machine,state);
      if(session.connected&&['unbound','idle','waiting','reserved'].includes(session.state)){
        const cancel=element('button','取消等待');cancel.onclick=()=>act('/api/routing/cancel',{session:session.id});card.append(cancel);
      }
      list.append(card);
    }
  }catch(error){showError(error);}
}
function showError(error){const message=document.getElementById('message');message.textContent=error.message;message.className='error';message.hidden=false;}
async function act(path,body){try{await request(path,body);fingerprint='';await update();}catch(error){showError(error);}}
update();setInterval(update,2000);
