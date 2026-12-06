import fs from 'node:fs/promises';
import {Workbook,SpreadsheetFile} from '@oai/artifact-tool';
const [input,output]=process.argv.slice(2);
const data=JSON.parse(await fs.readFile(input,'utf8')),wb=Workbook.create();
const order=[...(data['耗时统计']?['耗时统计']:[]),...Object.keys(data).filter(n=>n!=='耗时统计')];
function block(sh,row,values,tableName){
 const r=sh.getRangeByIndexes(row,0,values.length,values[0].length);
 r.values=values.map(line=>line.map(v=>typeof v==='string'&&v.startsWith('=')?"'"+v:v));
 if(values.length>1)sh.tables.add(r,true,tableName);
 r.format.font={name:'Microsoft YaHei',size:10};r.format.rowHeight=34;r.format.columnWidth=15;
 r.format.horizontalAlignment='center';r.format.verticalAlignment='center';r.format.wrapText=true;
 const h=sh.getRangeByIndexes(row,0,1,values[0].length);
 h.format.fill='#17365D';h.format.font={bold:true,color:'#FFFFFF'};h.format.rowHeight=44;
 for(let c=0;c<values[0].length;c++){
  const col=sh.getRangeByIndexes(row+1,c,Math.max(1,values.length-1),1);
  if(values[0][c].includes('秒'))col.format.numberFormat='0.00';
  if(values[0][c].includes('Unix'))col.format.numberFormat='0.000';
  if(values[0][c]==='占比')col.format.numberFormat='0.0%';
  if(values[0][c].includes('ID'))col.format.columnWidth=29;
 }
 return r;
}
for(const name of order){
 const sh=wb.worksheets.add(name);sh.showGridLines=false;
 sh.freezePanes.freezeRows(1);sh.freezePanes.freezeColumns(1);
 if(name==='耗时统计'){
  const main=data[name].slice(1).filter(r=>typeof r[1]==='number').sort((a,b)=>b[1]-a[1]);
  const calls=data[name].slice(1).filter(r=>r[1]===null);
  const rows=[['主流程阶段','耗时（秒）','占比','样本数','平均（秒）','P50（秒）','P95（秒）','最大（秒）','关注'],...main.map(r=>[r[0],r[1],r[2],r[3],r[5],r[6],r[7],r[8],r[2]>=.1?'重点关注':''])];
  block(sh,0,rows,'StageStats');sh.getRange('A:A').format.columnWidth=25;
  if(main.length){
   const last=rows.length;
   sh.getRange(`A2:I${last}`).conditionalFormats.addCustom('AND(ISNUMBER($C2),$C2>=0.1)',{fill:'#FFF0CB',font:{bold:true,color:'#7C4100'}});
   const total=sh.getRangeByIndexes(last,0,1,9);total.values=[['主流程合计',null,null,null,null,null,null,null,null]];
   sh.getRange(`B${last+1}`).formulas=[[`=SUM(B2:B${last})`]];sh.getRange(`C${last+1}`).formulas=[[`=SUM(C2:C${last})`]];
   total.format.fill='#DFEAF5';total.format.font={bold:true};total.format.rowHeight=32;total.format.horizontalAlignment='center';total.format.verticalAlignment='center';
   sh.getRange(`B${last+1}`).format.numberFormat='0.00';sh.getRange(`C${last+1}`).format.numberFormat='0.0%';
  }
  const noteRow=rows.length+3;
  const note=sh.getRangeByIndexes(noteRow,0,1,9);note.merge();note.values=[['以下为调用统计，含并行调用；与上方主流程耗时分别阅读，不相加。']];note.format.font={color:'#475569',size:10};note.format.horizontalAlignment='center';note.format.verticalAlignment='center';note.format.rowHeight=32;
  block(sh,noteRow+1,[['调用类别','次数','累计耗时（秒）','平均（秒）','P50（秒）','P95（秒）','最大（秒）','合并重叠后（秒）'],...calls.map(r=>[r[0].replace('（调用统计）',''),r[3],r[4],r[5],r[6],r[7],r[8],r[9]])],'CallStats');
  sh.getRange('A:A').format.columnWidth=25;
 } else {
  block(sh,0,data[name],'Timing'+wb.worksheets.items.length);
  if(name==='运行概览'||name==='字段说明'){
   sh.getRange('A:A').format.columnWidth=25;sh.getRange('B:B').format.columnWidth=62;
   sh.getUsedRange().format.rowHeight=name==='字段说明'?48:40;
  }else{
   sh.getUsedRange().format.rowHeight=44;
   if(name==='原始事件'){sh.getRange('C:C').format.columnWidth=27;sh.getRange('I:I').format.columnWidth=38;}
  }
 }
}
wb.recalculate();await (await SpreadsheetFile.exportXlsx(wb)).save(output);
if(process.env.GA_EXPORT_PREVIEW){for(const name of order){const blob=await wb.render({sheetName:name,range:name==='耗时统计'?'A1:I17':'A1:F12',scale:1});await fs.writeFile(process.env.GA_EXPORT_PREVIEW+'/'+name+'.png',new Uint8Array(await blob.arrayBuffer()));}}
