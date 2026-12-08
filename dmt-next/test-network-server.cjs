const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs/promises'),os=require('node:os'),path=require('node:path');
const {NetworkServer,within}=require('./network-server'),{Measurement}=require('./measurement');
async function fixture(t,concurrency=1){const root=await fs.mkdtemp(path.join(os.tmpdir(),'dmt-network-test-'));const sources=path.join(root,'sources');await fs.mkdir(sources);const clients=[];const measurement=new Measurement(root);
 const createClient=(emit,options)=>{
  const client={options,pending:new Map(),busy:false,failure:null,taskId:'task-'+clients.length,
   snapshot:{root:{id:'root'},context:{lot_in:'TEST-'}},
   async call(method,args){
    if(method==='gui.action'&&args.action==='click'){
     this.busy=true;this.snapshot.busy=true;emit({event:'snapshot',snapshot:{...this.snapshot}});
     emit({event:'dialog',dialog:{id:1,kind:'message'}});
     return true;
    }
    if(method==='gui.action'&&args.action==='stop-task'){
     if(!this.busy||args.id!==this.taskId)return {applied:false,reason:'task-stale'};
     this.busy=false;this.snapshot.busy=false;emit({event:'snapshot',snapshot:{...this.snapshot}});return {applied:true,background:false};
    }
    if(method==='dialog.reply'){
     this.lastDialogReply=args;
     this.busy=false;this.snapshot.busy=false;emit({event:'snapshot',snapshot:{...this.snapshot}});return true;
    }
    if(method==='gui.action'&&args.action==='input')this.input=args.value;
    return this.snapshot;
   },
   async stopForUpdate(){this.closed=true;},
   close(){this.closed=true;}
  };
  clients.push(client);
  return client;
 };
 const local=createClient(()=>{},{});const server=new NetworkServer({root,uiDir:path.join(__dirname,'ui'),createClient,seed:async()=>({'yield/model':'TEST'}),local,measurement,version:'test'});server.config.host='127.0.0.1';server.config.port=0;server.config.concurrency=concurrency;server.config.roots=[sources];await server.start();const base=server.addresses()[0];
 const api=async(index,route='/api/status',payload,headers={})=>fetch(base+route,{method:payload===undefined?'GET':'POST',headers:{Authorization:'Bearer '+server.config.clients[index].token,...headers},body:payload===undefined?undefined:JSON.stringify(payload)});
 const rpc=async(i,method,args)=>{const res=await api(i,'/api/rpc',{method,args});const value=await res.json();if(!res.ok)throw new Error(value.error);return value;};
 t.after(async()=>{server.close();measurement.close();assert(within(os.tmpdir(),root));await fs.rm(root,{recursive:true,force:true});});return {server,root,sources,measurement,clients,api,rpc,base};}
test('HTTP authentication, origin and static allowlist protect A PC',async t=>{const s=await fixture(t);assert.equal((await fetch(s.base+'/api/status')).status,401);assert.equal(s.clients.length,1);assert.equal((await s.api(0,'/api/status',undefined,{Origin:'https://evil.example'})).status,403);assert.equal((await fetch(s.base+'/network-server.json')).status,403);const html=await(await fetch(s.base)).text();assert(html.includes('remote-client.js'));assert(!html.includes('network-panel.js'));assert(html.includes("connect-src 'self'"));});
test('bug reports require a LAN key and forward only the JPEG body',async t=>{
 const s=await fixture(t);
 const jpeg=Buffer.from([0xff,0xd8,0xff,0xd9]);
 const posts=[];
 s.server.bugReports={status:()=>({configured:true}),submit:async(bytes,sender)=>{posts.push({bytes,sender});return {id:'test-report'};}};
 const post=(key,type='image/jpeg')=>fetch(s.base+'/api/bug-report',{
  method:'POST',headers:{'Content-Type':type,...(key?{Authorization:'Bearer '+key}:{})},body:jpeg,
 });
 const key=s.server.config.clients[0].token;
 assert.equal((await post(null)).status,401);
 assert.equal((await post(key,'application/json')).status,403);
 const response=await post(key);
 assert.equal(response.status,201);
 assert.deepEqual(await response.json(),{id:'test-report'});
 assert.deepEqual(posts,[{bytes:jpeg,sender:'B'}]);
 assert.equal(s.server.sessions.size,0);
 const config=path.join(s.sources,'bug-report-config.json');
 await fs.writeFile(config,'{}');
 assert.equal((await s.api(0,'/api/browse',{path:config})).status,403);
});
test('B/C/D get different backend processes, settings and output directories',async t=>{const s=await fixture(t);for(let n=0;n<3;n++)assert.equal((await s.api(n)).status,200);assert.equal(s.server.sessions.size,3);const sessions=[...s.server.sessions.values()];assert.equal(new Set(sessions.map(x=>x.dir)).size,3);assert.equal(new Set(sessions.map(x=>x.client.options.env.DMT_SETTINGS_FILE)).size,3);for(const x of sessions){assert.equal(x.client.options.env.DMT_REMOTE_SESSION,'1');assert.equal(x.client.options.env.DMT_CACHE_DIR,path.join(s.root,'cache'));}await s.rpc(0,'gui.action',{action:'input',value:'B LOT'});assert.equal(sessions[0].client.input,'B LOT');assert.equal(sessions[1].client.input,undefined);});
test('concurrency one queues C, locks its inputs and admits after B completes',async t=>{const s=await fixture(t);await s.rpc(0,'gui.action',{action:'click'});let started=false;const queued=s.rpc(1,'gui.action',{action:'click'}).then(()=>started=true);await new Promise(r=>setTimeout(r,50));assert.equal(started,false);assert.equal((await(await s.api(1)).json()).queue,true);assert.equal(s.server.busy,true);await assert.rejects(s.rpc(1,'gui.action',{action:'input',value:'wrong LOT'}),/排隊/);await assert.rejects(s.server.stop(),/작업/);await s.rpc(0,'dialog.reply',{id:1,value:true});await queued;assert.equal(started,true);assert.equal(s.server.leases.size,1);await s.rpc(1,'dialog.reply',{id:1,value:true});assert.equal(s.server.busy,false);assert(s.measurement.runs.some(x=>x.client===Array.from(s.server.sessions.values())[1].id&&x.waitMs>0));});
test('concurrency two actually admits two independent sessions',async t=>{const s=await fixture(t,2);await Promise.all([s.rpc(0,'gui.action',{action:'click'}),s.rpc(1,'gui.action',{action:'click'})]);assert.equal(s.server.leases.size,2);assert.equal(s.server.queue.length,0);await Promise.all([s.rpc(0,'dialog.reply',{id:1}),s.rpc(1,'dialog.reply',{id:1})]);assert.equal(s.server.leases.size,0);});
test('four active workspaces include A and three remote clients',async t=>{const s=await fixture(t,4);await Promise.all([s.server.localCall('gui.action',{action:'click'}),...Array.from({length:3},(_,i)=>s.rpc(i,'gui.action',{action:'click'}))]);assert.equal(s.server.leases.size,4);assert.equal(s.server.queue.length,0);assert([...s.measurement.active.values()].every(run=>run.maxConcurrency===4));s.server.local.busy=false;s.server.release(s.server.localSession);await Promise.all(Array.from({length:3},(_,i)=>s.rpc(i,'dialog.reply',{id:1})));assert.equal(s.server.leases.size,0);});
test('queued client can cancel without touching the running client',{timeout:10000},async t=>{
 const s=await fixture(t);
 await s.rpc(0,'gui.action',{action:'click'});
 const queued=s.rpc(1,'gui.action',{action:'click'});
 const rejected=assert.rejects(queued,/취소/);
 for(let attempt=0;attempt<250&&s.server.queue.length===0;attempt++)await new Promise(resolve=>setTimeout(resolve,20));
 assert.equal(s.server.queue.length,1);
 assert.equal((await s.api(1,'/api/cancel-queued',{})).status,200);
 await rejected;
 assert.equal(s.server.queue.length,0);
 assert.equal(s.server.leases.size,1);
 await s.rpc(0,'dialog.reply',{id:1});
});
test('a progress stop reaches only its own active client and releases the next queued job',{timeout:10000},async t=>{
 const s=await fixture(t);
 await s.rpc(0,'gui.action',{action:'click'});
 const [first]=s.server.sessions.values();
 const queued=s.rpc(1,'gui.action',{action:'click'});
 for(let attempt=0;attempt<250&&s.server.queue.length===0;attempt++)await new Promise(resolve=>setTimeout(resolve,20));
 assert.equal(s.server.queue.length,1);
 const request={action:'stop-task',id:first.client.taskId};
 assert.equal((await s.rpc(1,'gui.action',request)).applied,false);
 assert.equal(first.client.busy,true);
 assert.equal((await s.rpc(0,'gui.action',request)).applied,true);
 await queued;
 const second=[...s.server.sessions.values()][1];
 assert.equal(second.client.busy,true);
 assert.equal(s.measurement.runs.find(run=>run.client===first.id).outcome,'cancelled');
 assert.equal((await s.rpc(0,'gui.action',request)).applied,false);
 await s.rpc(1,'dialog.reply',{id:1});
});
test('browser reconnect sees only outstanding dialogs, not old completed saves',async t=>{const s=await fixture(t);await s.api(0);const session=[...s.server.sessions.values()][0];s.server.observe(session,{event:'dialog',dialog:{id:1,kind:'save'}});await s.rpc(0,'dialog.reply',{id:1,value:'out.json'});s.server.observe(session,{event:'dialog',dialog:{id:2,kind:'message',level:'information'}});const events=await(await s.api(0,'/api/events?after=0')).json();assert.deepEqual(events.events.filter(e=>e.event==='dialog').map(e=>e.dialog.id),[2]);});
test('remote browsing rejects traversal and symlinks; downloads belong to the key',async t=>{const s=await fixture(t);await s.api(0);await s.api(1);const sessions=Array.from(s.server.sessions.values());await fs.writeFile(path.join(s.sources,'allowed.txt'),'source');await fs.writeFile(path.join(s.root,'private.txt'),'private');assert.equal((await s.api(0,'/api/browse',{path:s.sources})).status,200);assert.equal((await s.api(0,'/api/browse',{path:path.join(s.sources,'../private.txt')})).status,403);assert.equal((await s.api(0,'/api/browse',{path:path.join(s.root,'.env')})).status,403);
 await fs.symlink(s.root,path.join(s.sources,'escape'),'junction');assert.equal((await s.api(0,'/api/browse',{path:path.join(s.sources,'escape/private.txt')})).status,403);
 await fs.writeFile(path.join(sessions[0].dir,'outputs','result.txt'),'B result');await fs.writeFile(path.join(sessions[1].dir,'outputs','result.txt'),'C result');assert.equal(await(await s.api(0,'/api/download?name=result.txt')).text(),'B result');assert.equal(await(await s.api(1,'/api/download?name=result.txt')).text(),'C result');assert.equal((await s.api(0,'/api/download?name=..%2F.env')).status,403);await assert.rejects(s.rpc(0,'gui.export-settings',{}),/Unsupported/);});
test('overlapping dialogs replay on reconnect and every save reply keeps path validation',async t=>{
 const s=await fixture(t);
 await s.api(0);
 const session=[...s.server.sessions.values()][0];
 const events=async after=>(await s.api(0,'/api/events?after='+after)).json();
 const pending=async()=> (await events(0)).events.filter(e=>e.event==='dialog').map(e=>e.dialog.id);
 for(const [id,kind] of [[1,'save'],[2,'save'],[3,'message']]){
  s.server.observe(session,{event:'dialog',dialog:{id,kind}});
 }
 assert.deepEqual(await pending(),[1,2,3]);
 const {seq}=await events(0);
 await s.rpc(0,'dialog.reply',{id:3,value:1024});
 assert((await events(seq)).events.some(event=>event.event==='dialog-closed'&&event.id===3));
 assert.deepEqual(await pending(),[1,2]);
 await assert.rejects(s.rpc(0,'dialog.reply',{id:1,value:'../private.txt'}),/파일명/);
 assert.deepEqual(await pending(),[1,2]);
 await s.rpc(0,'dialog.reply',{id:1,value:'report.xlsx'});
 assert.equal(session.client.lastDialogReply.value,path.join(session.dir,'outputs','report.xlsx'));
 assert.deepEqual(await pending(),[2]);
 await s.rpc(0,'dialog.reply',{id:2,value:null});
 assert.deepEqual(await pending(),[]);
});
test('canonical output paths work through Windows directory aliases',async t=>{const s=await fixture(t);await s.api(0);const session=[...s.server.sessions.values()][0];await fs.writeFile(path.join(session.dir,'outputs','report.txt'),'aliased output');const alias=path.join(s.root,'session-alias');await fs.symlink(session.dir,alias,'junction');session.dir=alias;assert.equal(await(await s.api(0,'/api/download?name=report.txt')).text(),'aliased output');});
test('measurement keeps actual runs, includes queues and requires three different LOTs',async t=>{const s=await fixture(t);for(let n=0;n<3;n++){s.measurement.begin('A',{lot_in:'LOT'+n,control:'IVS 스캔'},n*10);const run=s.measurement.active.get('A');Object.assign(run,{started:Date.now()-10000,peakRssBytes:100000,peakHostCpu:20,peakHostMemory:30});s.measurement.end('A');}assert.equal(s.measurement.report().recommendation.trialConcurrency,2);assert.equal(s.measurement.report().recommendation.distinctLots,3);s.measurement.sample();assert(s.measurement.latest.totalMemoryBytes>0);assert(s.measurement.export().notes.length>0);s.measurement.enabled=false;s.measurement.begin('A');s.measurement.end('A');assert.equal(s.measurement.runs.length,3);});

test('maintenance blocks new local and remote actions but preserves status and denies cleanup admin RPC',async t=>{const s=await fixture(t);await s.api(0);s.server.maintenance=true;await assert.rejects(s.rpc(0,'gui.action',{id:'x',action:'click'}),/TXT/);await assert.rejects(s.server.localCall('gui.action',{id:'x',action:'click'}),/TXT/);assert.equal((await s.api(0,'/api/rpc',{method:'gui.cleanup-roots'})).status,403);assert.equal((await s.api(0,'/api/rpc',{method:'cleanup:delete'})).status,403);assert(await s.rpc(0,'gui.snapshot',{}));s.server.maintenance=false;assert(await s.rpc(0,'gui.action',{id:'x',action:'input',value:'ready'}));});

test('A work roots update an existing remote session without manual registration',async t=>{
 const s=await fixture(t);
 s.server.config.roots=[];
 const automatic=path.join(s.root,'work-data');
 await fs.mkdir(automatic);
 await fs.writeFile(path.join(automatic,'report.txt'),'fixture');
 await fs.writeFile(path.join(automatic,'.env'),'protected');
 assert.equal((await s.api(0,'/api/browse',{path:automatic})).status,403);
 await fs.writeFile(s.server.workRootsFile,JSON.stringify([automatic]));
 const browse=await (await s.api(0,'/api/browse',{path:automatic})).json();
 assert.deepEqual(browse.entries.map(entry=>entry.name),['report.txt']);
 assert.equal((await s.api(0,'/api/browse',{path:path.join(automatic,'.env')})).status,403);
 await fs.writeFile(s.server.workRootsFile,'[]');
 assert.equal((await s.api(0,'/api/browse',{path:automatic})).status,403);
});

test('server restart preserves the per-key output workspace and changes event generation',async t=>{
 const s=await fixture(t);
 const initial=await (await s.api(0,'/api/events')).json();
 const [session]=s.server.sessions.values();
 await fs.writeFile(path.join(session.dir,'outputs','reconnect.txt'),'retained');
 await s.server.stop(false);
 const saved=JSON.parse(await fs.readFile(path.join(s.root,'network-server.json'),'utf8'));
 assert.equal(saved.enabled,true);
 s.server.config.port=Number(new URL(s.base).port);
 await s.server.start();
 const restored=await (await s.api(0,'/api/events?after=9999')).json();
 assert.notEqual(restored.generation,initial.generation);
 assert.equal(await (await s.api(0,'/api/download?name=reconnect.txt')).text(),'retained');
});
