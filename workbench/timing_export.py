"""从工作台已记录事件生成中文 Excel；保持原始时间节点可追溯。"""
import json, math, os, statistics, subprocess, tempfile, shutil, threading
from pathlib import Path
from datetime import datetime, timezone, timedelta
ROOT=Path(__file__).resolve().parents[1]
LOCK=threading.Lock()
NAMES={'请求准备':'多模请求准备','等待响应头':'发请求到收到回复等待','等待首段内容':'发请求到收到回复等待','响应流（已记录）':'decode流接收','步骤衔接':'未细分耗时','运行中未细分':'未细分耗时'}
def duration(e):return max(0,e['end']-e['start'])
def union(rows):
 end=None;total=0
 for a,b in sorted((r['start'],r['end']) for r in rows):
  total+=max(0,b-max(a,end if end is not None else a));end=max(b,end if end is not None else b)
 return total
def percentile(values,q):
 a=sorted(values);x=(len(a)-1)*q;i=int(x);return a[i]+(a[min(i+1,len(a)-1)]-a[i])*(x-i)
def server_metrics(sid):
 runs=Path(os.environ.get('GAP_SELFHOSTED_RUNS', ROOT/'examples/sample_selfhosted_runs'))
 for run in sorted(runs.glob('*'),reverse=True):
  events=run/'events.jsonl'
  if not events.is_file():continue
  with events.open(encoding='utf-8',errors='replace') as stream:head=stream.read(16384)
  if sid not in head:continue
  before,after=run/'metrics-before.txt',run/'metrics-after.txt'
  if not before.exists() or not after.exists():return None
  def parse(path):
   result={}
   for line in path.read_text(encoding='utf-8').splitlines():
    if not line or line.startswith('#'):continue
    try:
     metric,value=line.rsplit(' ',1);name=metric.split('{')[0];result[name]=result.get(name,0)+float(value)
    except ValueError:continue
   return result
  a,b=parse(before),parse(after)
  rows=[['服务端指标','样本数增量','累计耗时增量（秒）','平均耗时（秒）','计数增量','采集目录']]
  for name,label in [('request_queue_time_seconds','排队'),('request_prefill_time_seconds','Prefill'),('request_decode_time_seconds','Decode'),('time_to_first_token_seconds','首 Token 延迟 TTFT'),('inter_token_latency_seconds','Token 间隔 ITL')]:
   k='vllm:'+name
   if k+'_count' in a and k+'_count' in b and k+'_sum' in a and k+'_sum' in b:
    n=b[k+'_count']-a[k+'_count'];total=b[k+'_sum']-a[k+'_sum']
    rows.append([label,n if n>=0 else None,total if total>=0 else None,total/n if n>0 and total>=0 else None,None,str(run)])
  for name in ('prompt_tokens_total','generation_tokens_total','prefix_cache_hits_total','prefix_cache_queries_total','spec_decode_num_draft_tokens_total','spec_decode_num_accepted_tokens_total'):
   k='vllm:'+name
   if k in a and k in b:rows.append([name,None,None,None,b[k]-a[k] if b[k]>=a[k] else None,str(run)])
  return rows
 return None
def tables(v, *, include_metrics=True):
 rows=v['events'];sid=v['key'].split('/',1)[-1];requests=[r for r in rows if r['lane'] in ('模型调用','提前图片摘要','图片摘要','后台请求')];tools=[r for r in rows if r['lane'] in ('GA 工具','其他工具')];main=[r for r in requests if r.get('detail',{}).get('purpose')=='agent'];models=sorted({r.get('detail',{}).get('model','') for r in requests});origin=min((r['start'] for r in rows),default=0)
 route='CodeAgent API' if any('codeagent' in m.lower() or m.startswith('maas-') for m in models) else '未记录（请按部署记录核对）'
 overview=[['指标','值'],['会话名称',v['title']],['会话 ID',sid],['来源标识',v['key']],['模型接入方式',route],['模型名称','、'.join(models)],['开始时间（北京时间）',datetime.fromtimestamp(origin,timezone(timedelta(hours=8))).strftime('%Y年%m月%d日 %H:%M:%S')],['任务总耗时（秒）',v.get('activity',{}).get('active_seconds')],['主模型请求次数',len(main)],['工具调用次数',len(tools)],['图片摘要请求次数',sum(r.get('detail',{}).get('purpose')=='image_summary' for r in requests)],['任务结果','未接入任务验收结果'],['统计范围','当前日志快照；缺失值为空，原始事件保留既有脱敏字段'],['自部署服务端指标','本会话导出尚无可靠关联的服务端 metrics，未填入其他运行的数据']]
 sums={}
 for k,val in v.get('breakdown',{}).items():name=NAMES.get(k,k);sums[name]=sums.get(name,0)+val
 stats=[['阶段','主流程耗时（秒）','占比','样本数','累计调用耗时（秒）','平均（秒）','P50（秒）','P95（秒）','最大（秒）','合并重叠后的耗时（秒）']]
 total=sum(sums.values())
 for name,seconds in sums.items():
  vals=[]
  for request in main:
   ph={x['name']:x['seconds'] for x in request.get('detail',{}).get('phase_times',[])}
   fields={'多模请求准备':['准备请求'],'发请求到收到回复等待':['等待响应头','等待首段内容'],'decode流接收':['接收响应内容'],'请求收尾':['请求收尾']}.get(name,[])
   if fields and all(k in ph for k in fields):vals.append(sum(ph[k] for k in fields))
  if name=='工具执行':vals=[duration(r) for r in tools]
  stats.append([name,seconds,seconds/total if total else None,len(vals) if vals else None,sum(vals) if vals else None,statistics.mean(vals) if vals else None,percentile(vals,.5) if vals else None,percentile(vals,.95) if vals else None,max(vals) if vals else None,None])
 for lane in ('模型调用','GA 工具','其他工具','提前图片摘要','图片摘要'):
  group=[r for r in rows if r['lane']==lane];vals=[duration(r) for r in group]
  if vals:stats.append([lane+'（调用统计）',None,None,len(vals),sum(vals),statistics.mean(vals),percentile(vals,.5),percentile(vals,.95),max(vals),union(group)])
 req=[['会话 ID','请求 ID','父请求 ID','用途','模型','相对开始（秒）','请求总耗时（秒）','多模请求准备（秒）','发请求到收到回复等待（秒）','decode流接收（秒）','请求收尾（秒）','请求体大小（字节）','发送图片数','HTTP 状态','完成状态','结束节点已记录']]
 for r in requests:
  d=r.get('detail',{});ph={x['name']:x['seconds'] for x in d.get('phase_times',[])}
  wait=ph.get('等待响应头',0)+ph.get('等待首段内容',0) if '等待响应头' in ph and '等待首段内容' in ph else None
  req.append([sid,d.get('request_id'),d.get('parent_request_id'),d.get('purpose'),d.get('model'),r['start']-origin,duration(r) if d.get('end_known') else None,ph.get('准备请求'),wait,ph.get('接收响应内容'),ph.get('请求收尾'),d.get('request_bytes'),d.get('images_sent'),d.get('http_status'),d.get('outcome'),d.get('end_known')])
 tool=[['会话 ID','调用 ID','工具','动作概要','相对开始（秒）','总耗时（秒）','输入执行（毫秒）','回图采样（毫秒）','编码保存（毫秒）','状态','错误摘要','截图路径']]
 for r in tools:
  d=r.get('detail',{});actions=d.get('actions',[])
  def ms(key):
   vals=[a.get('分段毫秒',{}).get(key) for a in actions];vals=[x for x in vals if isinstance(x,(float,int))];return sum(vals) if vals else None
  tool.append([sid,d.get('call_id'),r['name'],'、'.join(str(a.get('动作','')) for a in actions),r['start']-origin,duration(r),ms('validate_and_execute'),ms('observation'),ms('save'),d.get('status'),d.get('stop_reason'),d.get('after')])
 raw=[['事件序号','泳道','事件名称','开始 Unix秒','结束 Unix秒','耗时（秒）','请求 ID','调用 ID','已记录详情 JSON']]
 for i,r in enumerate(rows,1):
  d=r.get('detail',{});raw.append([i,r['lane'],r['name'],r['start'],r['end'],duration(r),d.get('request_id'),d.get('call_id'),json.dumps(d,ensure_ascii=False)])
 notes=[['字段','口径'],['多模请求准备','适配器开始到调用网络发送接口，含鉴权、附件和图片处理'],['发请求到收到回复等待','调用发送接口到首段有效文本、推理或工具内容'],['decode流接收','首段有效内容到响应体读取结束，包含网络和客户端流读取'],['缺少 body_end 的摘要请求','保留在原始事件；decode流接收留空，不混用 protocol_finish'],['步骤衔接','统计表并入未细分耗时，原始事件保留'],['合并重叠后的耗时','同一类调用的时间区间取并集；并发5秒+5秒合并为5秒'],['占比','按主流程已分类时间计算；调用统计行不可与主流程行相加'],['P50/P95','样本线性插值分位数；小样本仅供排查'],['工具输入执行','validate_and_execute：包含校验和输入执行'],['原始事件','工作台解析后的脱敏事件，不含原始请求正文或认证信息']]
 result={'运行概览':overview,'耗时统计':stats,'模型请求明细':req,'工具调用明细':tool,'原始事件':raw,'字段说明':notes}
 metrics=server_metrics(sid) if include_metrics else None
 if metrics:
  overview[4][1]='自部署模型';overview[-1][1]='已按会话 ID 关联运行前后 metrics；增量包含同期同服务的其他请求，计数器重置留空'
  result['服务端指标增量']=metrics
 return result
def export(v):
 return export_tables(tables(v))

def export_tables(sheets):
 deps=Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node';node=deps/'bin/node.exe'
 if not node.exists():raise RuntimeError('Excel 导出需要已配置的表格运行环境')
 runtime=ROOT/'results/timing_exports/runtime';runtime.mkdir(parents=True,exist_ok=True)
 with LOCK:
  link=runtime/'node_modules'
  if not link.exists():subprocess.run(['cmd','/c','mklink','/J',str(link),str(deps/'node_modules')],check=True,capture_output=True)
 with tempfile.TemporaryDirectory(dir=runtime) as folder:
  folder=Path(folder);shutil.copy2(ROOT/'workbench/timing_export.mjs',folder/'build.mjs');(folder/'data.json').write_text(json.dumps(sheets,ensure_ascii=False),encoding='utf-8')
  subprocess.run([str(node),str(folder/'build.mjs'),str(folder/'data.json'),str(folder/'result.xlsx')],check=True,capture_output=True,timeout=120)
  return (folder/'result.xlsx').read_bytes()
