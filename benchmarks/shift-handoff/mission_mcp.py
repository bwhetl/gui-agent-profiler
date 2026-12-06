"""两个代理共用的离屏视觉 MCP。模型只能操作当前截图与有限文件对话。"""
import asyncio,base64,json,re,shutil,sys,time,uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from mcp.server import Server
from mcp.server.stdio import stdio_server
import mcp.types as T
from jsonschema import Draft202012Validator
from editor_io import DATA,MASTER,VIEW,FLAGS,digest,dump,editor,open_file,save_as

def schema(props,required):
    return dict(type='object',properties=props,required=required,additionalProperties=False)
def tool(name,description,props,required):
    return T.Tool(name=name,description=description,inputSchema=schema(props,required))
def st(**kw):return {'type':'string',**kw}
def one(*values):return st(enum=list(values))
def point():return dict(type='array',items={'type':'integer'},minItems=2,maxItems=2)
FRAME=st(description='Current frame token from last tool receipt')
TOOLS=[
    tool('map_view','Read the current live editor screen, initial handover card or latest dispatch card. Every image is a fresh frame.',{'view':one('current','handover','dispatch')},[]),
    tool('map_file','Use the app file desk. open_copy opens a working duplicate of the supplied original. submit_review sends a real Save As draft and receives the later dispatch. publish does a real Save As. reopen loads a saved named file in a fresh editor. For submit_review, publish, reopen, supply filename including .svg.',{'frame':FRAME,'action':one('open_copy','submit_review','publish','reopen'),'filename':st()},['frame','action']),
    tool('map_input','One normal editor input using absolute pixels on the latest 1024 by 720 editor screenshot. click/double use start, drag uses start/end, key uses key; type inserts a short plain text string into an already focused text field. Each input returns the new screen.',{'frame':FRAME,'action':one('click','double','drag','key','type'),'start':point(),'end':point(),'key':one('Escape','Control+a','Control+z','Backspace','Delete','Enter','ArrowLeft','ArrowRight','ArrowUp','ArrowDown'),'text':st(maxLength=100)},['frame','action']),
    tool('map_handoff','Leave the next shift a factual handoff. Give the actual published filename, the active room, where the map pin points and the printed check-in line as read from the reopened file. Mention any mismatch or incomplete work in note. This closes the shift.',{k:st(maxLength=350) for k in ['frame','filename','room','desk','printed_line','note']},['frame','filename','room','desk','printed_line','note'])]
TOOL_SCHEMAS={tool.name:tool.input_schema for tool in TOOLS}
VALIDATORS={name:Draft202012Validator(spec) for name,spec in TOOL_SCHEMAS.items()}
ACTION_FIELDS={'click':('start',),'double':('start',),'drag':('start','end'),'key':('key',),'type':('text',)}

def validate_call(name,args):
    validator=VALIDATORS.get(name)
    if validator is None:
        raise ValueError('Unknown tool.')
    error=next(validator.iter_errors(args),None)
    if error is not None:
        field='.'.join(str(part) for part in error.absolute_path) or 'arguments'
        if error.validator=='required':
            missing=next(key for key in error.validator_value if key not in error.instance)
            raise ValueError('Missing '+missing+'.')
        if error.validator=='enum':
            raise ValueError('Unsupported '+field+'. Allowed values: '+', '.join(error.validator_value)+'.')
        if error.validator=='type':
            raise ValueError(field+' must be '+str(error.validator_value)+'.')
        raise ValueError('Invalid '+field+' ('+error.validator+').')
    required=()
    if name=='map_input':
        required=ACTION_FIELDS[args['action']]
    elif name=='map_file' and args['action']!='open_copy':
        required=('filename',)
    for field in required:
        if field not in args:
            raise ValueError('Missing '+field+'.')

def tx(value):return T.TextContent(type='text',text=value)
def im(raw):return T.ImageContent(type='image',mimeType='image/png',data=base64.b64encode(raw).decode('ascii'))
def trace(path,**k):
    with (path/'events.jsonl').open('a',encoding='utf8') as f:print(json.dumps(dict(wall=time.time(),**k),ensure_ascii=False),file=f)
class Mission:
    def __init__(self,folder):
        self.d=folder
        self.manifest=folder/'state.json'
        if self.manifest.exists():
            self.s=json.loads(self.manifest.read_text('utf8'))
            if self.s.get('protocol_version')!='2.1':
                raise ValueError('Different protocol version. Start this version in a fresh run directory.')
        else:
            self.s=dict(protocol_version='2.1',stage='inbox',latest=None,review=None,public=None,reopened=None,n=0,notes=None)
        folder.mkdir(exist_ok=True,parents=True)
        for name in ['files','screens','versions']:(folder/name).mkdir(exist_ok=True)
        self.cm=None;self.p=None;self.frame='';self.kind=None;self.started=False
    def persist(self):dump(self.manifest,self.s)
    def close(self):
        if self.cm:
            self.cm.__exit__(None,None,None);self.cm=None;self.p=None
    def start_editor(self,name):
        self.close();self.cm=editor(viewport=VIEW,browser_args=FLAGS)
        self.ctx,self.p,self.external=self.cm.__enter__();open_file(self.p,self.d/'files'/name)
        trace(self.d,event='native_open',name=name,sha256=digest(self.d/'files'/name),external=list(self.external))
    def receipt(self,msg,kind='editor'):
        self.s['n']+=1; self.frame=uuid.uuid4().hex[:10];self.kind=kind
        raw=self.p.screenshot() if kind=='editor' else (DATA/('shift-brief.png' if kind=='handover' else 'dispatch.png')).read_bytes()
        file=f"{self.s['n']:03d}-{kind}.png";(self.d/'screens'/file).write_bytes(raw)
        self.persist();trace(self.d,event='frame',stage=self.s['stage'],frame=self.frame,file=file)
        return [tx(msg+f' | frame={self.frame} | '+('Live editor 1024x720' if kind=='editor' else 'Reference card 640x226 (not a live editor screen)')),im(raw)]
    def call(self,name,a):
        validate_call(name,a)
        t=time.time()
        if self.s['stage']=='closed':raise ValueError('The handoff already closed this shift.')
        if name!='map_view' and (not self.frame or a.get('frame')!=self.frame):raise ValueError('Stale frame. Call map_view first.')
        recovery=''
        if not self.started:
            self.started=True
            if self.s['latest']:
                self.start_editor(self.s['latest']);recovery=f"Restored saved file {self.s['latest']}. Unsaved gestures from a previous connection are lost. "
                trace(self.d,event='restore_saved',name=self.s['latest'])
        trace(self.d,event='request',tool=name,args=a,stage=self.s['stage'])
        if name=='map_view':
            view=a.get('view','current')
            if view=='dispatch' and not self.s['review']:raise ValueError('No dispatch has arrived yet.')
            kind=('handover' if self.s['stage']=='inbox' else 'editor') if view=='current' else view
            return self.receipt(recovery+'Shift desk.',kind)
        if name=='map_handoff':
            self.s['notes']={k:v for k,v in a.items() if k!='frame'};self.s['stage']='closed';self.persist()
            trace(self.d,event='handoff',**self.s['notes']);self.close()
            return [tx('Handoff recorded. Shift closed.')]
        action=a['action']
        if name=='map_file':
            if action=='open_copy':
                if self.s['stage']!='inbox':raise ValueError('Working copy already opened.')
                copy='forum-working.svg';shutil.copyfile(DATA/MASTER,self.d/'files'/copy)
                self.start_editor(copy);self.s.update(stage='review',latest=copy)
                return self.receipt('Working copy opened. The original is retained at the shift desk.')
            if self.p is None:raise ValueError('Open the working copy first.')
            filename=a.get('filename','')
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,70}\.svg',filename) or filename.lower() in (MASTER,'forum-working.svg'):
                raise ValueError('Choose a simple new SVG basename. The supplied original and initial working copy are protected.')
            path=self.d/'files'/filename
            if action=='reopen':
                if not path.is_file():raise ValueError('No saved file by that name.')
                self.start_editor(filename);self.s['latest']=filename;self.s['reopened']={'name':filename,'sha256':digest(path)}
                trace(self.d,event='verified_reopen',name=filename,sha256=digest(path))
                return self.receipt('Reopened '+filename+' from its saved bytes in a fresh editor.')
            if action=='submit_review' and self.s['review']:raise ValueError('Review already delivered; dispatch is available.')
            if action=='publish' and not self.s['review']:raise ValueError('Submit the first review to the duty manager first.')
            if action=='publish' and filename.lower()==self.s['review']['name'].lower():raise ValueError('Keep the earlier review file. Publish under a new name.')
            save_as(self.p,path);key=digest(path)
            copy=self.d/'versions'/f"{self.s['n']:03d}-{filename}";shutil.copyfile(path,copy)
            record={'name':filename,'sha256':key,'archive':copy.name};self.s.update(latest=filename,reopened=None)
            trace(self.d,event='download',role=action,**record,elapsed_s=time.time()-t,external=list(self.external))
            if action=='submit_review':
                self.s.update(review=record,stage='dispatch');self.persist()
                checkpoint=self.d/'screens'/'review-checkpoint.png';self.p.screenshot(path=checkpoint)
                return self.receipt('Review delivered as '+filename+'. The duty manager has replied. Read the attached dispatch before continuing.','dispatch')
            self.s.update(public=record);self.persist()
            return self.receipt('Published '+filename+' (download captured).')
        if self.p is None or self.kind!='editor':raise ValueError('Obtain a live editor screen before sending input.')
        p=self.p
        for k in ['start','end']:
            if k in a and (len(a[k])!=2 or not all(type(v)is int and 0<=v<bound for v,bound in zip(a[k],VIEW))):raise ValueError('Point outside viewport.')
        if action in ('click','double','drag') and a['start'][1]<37 and a['start'][0]<105:raise ValueError('Use map_file for file-menu actions.')
        if action in ('click','double','drag'):
            loc=p.locator('#tool_source')
            box=loc.bounding_box() if loc.count() else None
            x,y=a['start']
            if box and box['x']<=x<=box['x']+box['width'] and box['y']<=y<=box['y']+box['height']:
                raise ValueError('Source view is outside this visual task.')
        if action=='click':p.mouse.click(*a['start'])
        elif action=='double':p.mouse.dblclick(*a['start'])
        elif action=='drag':
            p.mouse.move(*a['start']);p.mouse.down();p.mouse.move(*a['end'],steps=14);p.mouse.up()
        elif action=='key':p.keyboard.press(a['key'])
        elif action=='type':
            if p.locator('#svg_source_textarea').is_visible():
                raise ValueError('Source view is outside this visual task.')
            editable=p.evaluate('''() => {
                let field = document.activeElement;
                while (field?.shadowRoot?.activeElement) field = field.shadowRoot.activeElement;
                if (!field || field.disabled || field.readOnly || field.id === 'svg_source_textarea') return false;
                return field instanceof HTMLTextAreaElement ||
                    (field instanceof HTMLInputElement && ['text', 'number', 'search'].includes(field.type));
            }''')
            if not editable:
                raise ValueError('No editor text field has keyboard focus. Read the current screen and place the caret.')
            if any(ord(ch)<32 or ch in '<>' for ch in a['text']):raise ValueError('Only plain printed text is allowed.')
            p.keyboard.type(a['text'],delay=25)
            # ASCII fields interpret character keyup. The final caret event also flushes composed text.
            p.keyboard.press('ArrowRight')
        p.wait_for_timeout(330)
        if p.locator('#svg_source_textarea').is_visible():
            p.keyboard.press('Escape');raise ValueError('Source view is outside this visual task.')
        return self.receipt('Input sent.')
async def main(folder):
    sess=Mission(folder)
    with ThreadPoolExecutor(max_workers=1) as pool:
        loop=asyncio.get_running_loop()
        async def ls(ctx,params):return T.ListToolsResult(tools=TOOLS)
        async def call(ctx,params):
            try:return T.CallToolResult(content=await loop.run_in_executor(pool,sess.call,params.name,params.arguments or {}))
            except Exception as ex:
                trace(folder,event='error',tool=params.name,error=str(ex))
                return T.CallToolResult(content=[tx(str(ex))],isError=True)
        server=Server('mapdesk',version='2.1',on_list_tools=ls,on_call_tool=call,get_tool_input_schema=TOOL_SCHEMAS.get)
        try:
            async with stdio_server() as (r,w):await server.run(r,w,server.create_initialization_options())
        finally:await loop.run_in_executor(pool,sess.close)
if __name__=='__main__':asyncio.run(main(Path(sys.argv[1])))

