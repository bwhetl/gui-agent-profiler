export class LiveRecorder {
  constructor(ui){
    Object.assign(this,ui);this.active=false;this.url=null;
    ui.start.onclick=()=>this.begin();ui.stop.onclick=()=>this.finish();
  }
  async begin(){
    if(this.active)return;
    const canvas=this.canvas();
    if(!canvas?.width||!canvas?.height){this.status.textContent='请先连接直播';return;}
    if(!window.MediaRecorder||!canvas.captureStream){this.status.textContent='当前浏览器不支持画布录像，请使用 Chrome 或 Edge';return;}
    try{
      const mime=['video/webm;codecs=vp9','video/webm;codecs=vp8','video/webm'].find(x=>MediaRecorder.isTypeSupported(x));
      if(!mime)throw Error('浏览器不支持 WebM 录像');
      this.output=document.createElement('canvas');this.output.width=canvas.width;this.output.height=canvas.height;
      const context=this.output.getContext('2d',{alpha:false});context.drawImage(canvas,0,0);
      this.stream=this.output.captureStream(20);this.chunks=[];this.bytes=0;
      this.recorder=new MediaRecorder(this.stream,{mimeType:mime,videoBitsPerSecond:8000000});
      this.started=performance.now();this.size=[canvas.width,canvas.height];
      this.recorder.ondataavailable=e=>{if(e.data.size){this.chunks.push(e.data);this.bytes+=e.data.size;if(this.bytes>=512*1024*1024)this.finish('视频达到 512 MB，已自动保存');}};
      this.recorder.onerror=e=>{this.status.textContent='录制错误：'+(e.error?.message||'编码失败');this.finish('录制异常');};
      this.recorder.onstop=()=>{
        this.stream.getTracks().forEach(t=>t.stop());clearInterval(this.timer);clearInterval(this.frameTimer);
        this.active=false;this.start.disabled=false;this.stop.hidden=true;this.lock(false);
        if(!this.chunks.length){this.status.textContent='没有可保存的视频帧';return;}
        if(this.url)URL.revokeObjectURL(this.url);
        this.url=URL.createObjectURL(new Blob(this.chunks,{type:mime}));this.chunks=[];
        this.download.href=this.url;this.download.download='GA-虚拟机-'+new Date().toISOString().replace(/[:.]/g,'-')+'.webm';
        this.download.hidden=false;this.download.textContent='下载视频';this.download.click();
        this.status.textContent=this.reason||'录制完成';
      };
      this.reason='';this.recorder.start(1000);this.active=true;this.start.disabled=true;this.stop.hidden=false;this.download.hidden=true;this.lock(true);
      this.frameTimer=setInterval(()=>{context.drawImage(canvas,0,0);this.stream.getVideoTracks()[0]?.requestFrame?.();},50);
      this.timer=setInterval(()=>{
        this.stream.getVideoTracks()[0]?.requestFrame?.();
        if(canvas!==this.canvas()||canvas.width!==this.size[0]||canvas.height!==this.size[1]){this.finish('画面尺寸变化，已保存本段');return;}
        const sec=Math.floor((performance.now()-this.started)/1000);
        this.status.textContent='● 录制 '+Math.floor(sec/60)+':'+String(sec%60).padStart(2,'0')+' · '+this.size.join('×');
      },250);
    }catch(e){this.stream?.getTracks().forEach(t=>t.stop());this.status.textContent=e.message;}
  }
  finish(reason=''){
    if(!this.active||this.recorder.state==='inactive')return;
    this.reason=reason;this.stop.disabled=true;
    this.recorder.addEventListener('stop',()=>{this.stop.disabled=false;},{once:true});
    this.recorder.stop();
  }
}
