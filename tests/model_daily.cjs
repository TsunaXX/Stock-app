const fs=require('fs'),z=require('zlib'),assert=require('node:assert/strict'),crypto=require('crypto');
const table=[['scope','part','data','updated_at']];
let written=0;
const sheet={
 getLastRow:()=>table.length,getMaxRows:()=>99999,deleteRows:(r,n)=>table.splice(r-1,n),
 getRange(r,c,n,w){return {
   getDisplayValues:()=>table.slice(r-1,r-1+n).map(x=>x.slice(c-1,c-1+w)),
   setNumberFormat(){return this},setValues(rows){written+=Buffer.byteLength(JSON.stringify(rows));table.splice(r-1,n,...rows)}
 }}
};
global.SpreadsheetApp={getActiveSpreadsheet:()=>({getSheetByName:()=>sheet}),flush(){}};
global.LockService={getScriptLock:()=>({waitLock(){},releaseLock(){}})};
global.Utilities={formatDate:()=>'20261220',DigestAlgorithm:{},Charset:{},computeDigest:(_,s)=>[...crypto.createHash('sha256').update(s).digest()]};
global.ContentService={MimeType:{},createTextOutput:s=>({setMimeType:()=>s})};
const code=fs.readFileSync('google_apps_script.gs','utf8');
const api=new Function(code+';return {doGet,doPost,prepareModelDays,splitJsonChunks_}')();
function seed(scope,version,data){
 const parts=api.splitJsonChunks_(JSON.stringify(data));
 parts.forEach((x,i)=>table.push([scope,version+'|'+i+'|'+parts.length,x,'']));
}
const get=(scope,args={})=>JSON.parse(api.doGet({parameter:{scope,...args}}));
const post=(scope,records)=>JSON.parse(api.doPost({postData:{contents:JSON.stringify({scope,data:{model_trades:records}})}}));
const base='strategy_signals';
if(process.argv[2]){
 for(const m of ['', '-202610','-202611','-202612']){
  const d=JSON.parse(z.gunzipSync(fs.readFileSync(process.argv[2]+'/'+base+m+'.gz')));
  seed(d.scope,d.version,d.data);
 }
 function bench(){
   let bytes=0,count=0;
   const t=performance.now(),cat=get(base);
   bytes+=Buffer.byteLength(JSON.stringify(cat));
   for(const m of cat.data.model_months){
     const days=cat.data.model_days?.[m];
     const hot=days&&Object.keys(days).filter(d=>days[d]||d>='20261220');
     if(hot&&!hot.length)continue;
     const res=get(base+':'+m,hot?{days:hot.join(',')}:{});
     assert.ok(res.success,res.error);
     count+=res.data.model_trades.length;
     bytes+=Buffer.byteLength(JSON.stringify(res));
   }
   console.log({ms:performance.now()-t,count,bytes});
 }
 const scope=base+':202612';
 const sample=get(scope).data.model_trades.find(r=>r.交易日==='2026-12-21' && r.狀態==='已平倉');
 const writeBench=()=>{
   const copy=table.slice();
   written=0;
   const start=performance.now(),result=post(scope,[sample]);
   assert.ok(result.success,result.error);
   const row=get(scope,{trade_ids:sample.交易ID}).data.model_trades;
   assert.equal(row.length,1);
   console.log('POST+GET',{written,ms:performance.now()-start});
   table.splice(0,table.length,...copy);
 };
 bench();
 writeBench();
 for(let i=0;i<3;i++){
  written=0;api.prepareModelDays(); console.log('migration bytes',written);
 }
 bench();
 writeBench();
 for(const m of ['202610','202611','202612']){
   const old=JSON.parse(z.gunzipSync(fs.readFileSync(process.argv[2]+'/'+base+'-'+m+'.gz'))).data.model_trades;
   const now=get(base+':'+m).data.model_trades;
   assert.equal(now.length,old.length);
   for(const r of now){
     const orig=old.find(x=>x.交易ID===r.交易ID);
     if(r.事件封存&&!orig.事件封存){
       assert.equal(r.事件封存.sha,crypto.createHash('sha256').update(JSON.stringify(orig.事件)).digest('hex'));
       for(const k of ['事件封存','事件格式','事件數','事件']){delete r[k];delete orig[k]}
     }
     assert.deepEqual(r,orig);
   }
 }
 console.log('all trades match');
} else {
 const scope=base+':202612',id='a'.repeat(64);
 const row={交易ID:id,商品鍵:'sample',策略版本:'V1',方向:'偏多',進場價:100,停損價:99,目標價:102,市場:'股票',策略:'當沖',狀態:'訊號失效',交易日:'2026-12-01',來源時間:'2026-12-01T09:10:00',事件:Array.from({length:130},(_,i)=>({事件ID:String(i),狀態:'等待進場'}))};
 seed(base,'100',{model_months:['202612'],model_versions:{202612:'99'},model_active_months:{202612:true}});
 seed(scope,'99',{model_trades:[row]});
 api.prepareModelDays();
 const before=get(scope).data.model_trades[0];
 assert.equal(before.事件.length,1);
 const detail=get(before.事件封存.scope).data.records[0];
 assert.equal(detail.sha,before.事件封存.sha);
 assert.deepEqual(JSON.parse(detail.events_json),row.事件);
 const next={...row,事件:[],交易日:'2026-12-21',交易ID:'b'.repeat(64),狀態:'模擬持倉'};
 for(let i=0;i<2;i++){
  const saved=post(scope,[next]); assert.ok(saved.success,saved.error);
  const read=get(scope,{trade_ids:next.交易ID});
  assert.equal(read.data.model_version,saved.model_version);
  assert.equal(read.data.model_trades.length,1);
 }
 assert.equal(get(scope).data.model_trades.length,2);
 assert.equal(get(scope,{days:'20261221'}).data.model_trades[0].交易ID,next.交易ID);
 assert.deepEqual(get(scope,{trade_ids:id}).data.model_trades[0],before);
 const extra={...next,交易ID:'c'.repeat(64)};
 assert.ok(post(scope,[extra]).success);
 assert.ok(table.some(r=>r[0]==='model_patch:20261221'));
 assert.equal(get(scope,{trade_ids:extra.交易ID}).data.model_trades[0].交易ID,extra.交易ID);
 assert.equal(get(scope).data.model_trades.length,3);
 assert.equal(post(scope,[{...next,交易日:'2026-12-02'}]).success,false);
 assert.ok(post(scope,[next,extra]).success);
 assert.equal(get(scope).data.model_trades.length,3);
 assert.ok(post('strategy_signals:202701',[{...next,交易日:'2027-01-02'}]).success);
 assert.equal(get(base).data.model_days['202612']['20261221'],true);
}
