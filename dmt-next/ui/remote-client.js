/* Browser transport for the same original Studio renderer; no Electron privileges. */
(()=>{
 const listeners=new Set();
 const keyName='dmt-access-key';
 let token=sessionStorage.getItem(keyName)||localStorage.getItem(keyName)||'';
 let sequence=0,generation,connected=false,loginOverlay,downloadPanel,archiving=false;
 let unlock;const ready=new Promise(resolve=>unlock=resolve);
 const text=(ko,zh)=>localStorage.getItem('language')==='zh-TW'?zh:ko;
 async function request(route,options={}){const response=await fetch(route,{...options,headers:{...options.headers,Authorization:'Bearer '+token},cache:'no-store'});if(!response.ok){let detail;try{detail=(await response.json()).error;}catch{}const error=new Error(detail||'HTTP '+response.status);error.status=response.status;throw error;}return response;}
 async function rpc(method,args={}){await ready;return (await request('/api/rpc',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({method,args})})).json();}
 function diagnostic(kind,message='',stack=''){if(!connected)return;fetch('/api/diagnostics',{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify({kind,message:String(message).slice(0,4000),stack:String(stack).slice(0,6000),heapUsedBytes:performance.memory?.usedJSHeapSize,heapLimitBytes:performance.memory?.jsHeapSizeLimit}),keepalive:true}).catch(()=>{});}
 window.addEventListener('error',event=>diagnostic('javascript-error',event.message,event.error?.stack));window.addEventListener('unhandledrejection',event=>diagnostic('unhandled-rejection',event.reason?.message||event.reason,event.reason?.stack));window.addEventListener('pagehide',()=>diagnostic('pagehide'));
 let lastPollError='';
 const emit=e=>listeners.forEach(fn=>fn(e));
 function saveBlob(blob,name){const link=document.createElement('a');link.href=URL.createObjectURL(blob);link.download=name;link.click();setTimeout(()=>URL.revokeObjectURL(link.href),10000);}
 async function downloadFile(name){const data=await(await request('/api/download-ticket',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})})).json();const a=document.createElement('a');a.href='/api/file?ticket='+encodeURIComponent(data.ticket);a.download=name.split('/').pop();a.click();}
 async function previewCsv(name){
  const response=await request('/api/download?name='+encodeURIComponent(name));
  const reader=response.body.getReader(),decoder=new TextDecoder();
  const limit=512*1024;
  let content='',size=0,truncated=false;
  try{
   while(size<limit){
    const {value,done}=await reader.read();
    if(done)break;
    const chunk=value.subarray(0,limit-size);
    content+=decoder.decode(chunk,{stream:true});
    size+=chunk.length;
    if(size>=limit){truncated=true;break;}
   }
  }finally{await reader.cancel().catch(()=>{});}
  content+=decoder.decode();
  const body=el('div','column');
  if(truncated)body.append(el('p','',text('앞부분만 표시합니다. 전체 CSV는 다운로드하세요.','僅顯示前段，請下載完整 CSV。')));
  const pre=el('pre','text',content);
  const download=el('button','',text('내 PC에 다운로드','下載至本機'));
  download.onclick=()=>downloadFile(name).catch(error=>alert(error.message));
  body.append(pre,download);
  const overlay=modal(name,body,()=>overlay.remove());
  document.body.append(overlay);
 }
 async function refreshFiles(){try{const files=await (await request('/api/files')).json();if(!downloadPanel){downloadPanel=document.createElement('details');downloadPanel.className='group';document.getElementById('content').before(downloadPanel);}const summary=document.createElement('summary');summary.textContent=text('내 결과 다운로드','下載我的結果')+` (${files.length})`;downloadPanel.replaceChildren(summary);const archive=document.createElement('button');archive.textContent=text('결과 전체 ZIP 다운로드','下載全部結果 ZIP');archive.disabled=archiving||!files.length;archive.onclick=async()=>{archiving=true;archive.disabled=true;try{const result=await(await request('/api/archive',{method:'POST'})).json();await downloadFile(result.name);}catch(e){alert(e.message);}finally{archiving=false;refreshFiles();}};downloadPanel.append(archive);for(const file of files){const button=document.createElement('button');button.textContent=`${file.name} (${Math.ceil(file.size/1024)} KB)`;button.onclick=async()=>{try{await downloadFile(file.name);}catch(e){alert(e.message);}};if(/\.csv$/i.test(file.name)){
    const row=el('div','row');
    const preview=el('button','',text('CSV 바로 보기','直接檢視 CSV'));
    preview.onclick=()=>previewCsv(file.name).catch(error=>alert(error.message));
    row.append(button,preview);
    downloadPanel.append(row);
   }else downloadPanel.append(button);}}catch{}}
 async function poll(){if(!connected)return;try{const data=await (await request('/api/events?after='+sequence)).json();if(generation&&data.generation&&generation!==data.generation){location.reload();return;}generation=data.generation;lastPollError='';sequence=data.seq;for(const event of data.events)emit(event);let notice=document.getElementById('remote-queue');if(!notice){notice=document.createElement('p');notice.id='remote-queue';notice.className='group';document.getElementById('content').before(notice);}notice.textContent=text('클라이언트','用戶端')+' '+data.name+' · '+(data.queue?text('처리 순서를 기다리는 중 — 입력 잠금','排隊中 — 輸入已鎖定'):data.active?text('A PC에서 처리 중','A 電腦處理中'):text('A PC 연결됨','已連接 A 電腦'));if(data.queue){const cancel=document.createElement('button');cancel.textContent=text('대기 취소','取消排隊');cancel.onclick=()=>request('/api/cancel-queued',{method:'POST'});notice.append(cancel);}}catch(e){if(e.status===401){forgetKey();location.reload();return;}if(lastPollError!==e.message){diagnostic('poll-failed',e.message);lastPollError=e.message;}document.getElementById('alert').textContent=text('A PC 연결 확인: ','請確認 A 電腦連線：')+e.message;}finally{setTimeout(poll,1000);}}
 function forgetKey(){
  localStorage.removeItem(keyName);
  sessionStorage.removeItem(keyName);
 }
 function login(){const cover=document.createElement('div');cover.className='overlay';const box=document.createElement('section');box.className='modal';const title=document.createElement('h2');title.textContent='A PC 연결 / 連接 A 電腦';const help=document.createElement('p');help.textContent='A PC에서 발급한 PC별 접속 키를 입력하세요. / 請輸入 A 電腦提供的專用連線金鑰。';const input=document.createElement('input');input.type='password';input.autocomplete='off';input.value=token;input.placeholder='Access key';const button=document.createElement('button');button.textContent='연결 / 連線';const message=document.createElement('p');const form=document.createElement('form');form.className='column';form.append(title,help,input,button,message);box.append(form);cover.append(box);document.body.append(cover);loginOverlay=cover;
  form.onsubmit=async e=>{e.preventDefault();button.disabled=true;token=input.value.trim();try{await (await request('/api/status')).json();localStorage.setItem(keyName,token);sessionStorage.removeItem(keyName);connected=true;diagnostic('connected');cover.remove();unlock();poll();refreshFiles();setInterval(refreshFiles,4000);setInterval(()=>diagnostic('heap-sample'),30000);}catch(e){if(e.status===401)forgetKey();message.textContent=e.message;button.disabled=false;}};
  if(token)form.requestSubmit();
 }
 async function upload(file){const response=await request('/api/upload?name='+encodeURIComponent(file.name),{method:'POST',body:file});return (await response.json()).path;}
 function showFileDialog(d,reply){
  const body=el('div','column');const note=el('p','',text('폴더와 경로는 A PC 기준입니다. 저장 결과는 이 PC에서 다운로드할 수 있습니다.','資料夾與路徑以 A 電腦為準，儲存結果可下載至本機。'));body.append(note);const selected=new Set();let current='';
  const finish=async value=>{try{await reply(value);refreshFiles();}catch(error){note.textContent=error.message;}};const overlay=modal(d.title,body,()=>finish(null));overlay.dataset.remoteDialog=d.id;document.body.append(overlay);
  const close=()=>overlay.remove();
  if(d.kind==='save'){const name=el('input');name.value=(d.path||'result.txt').split(/[\\/]/).pop();const save=el('button','',text('A PC에 저장','儲存至 A 電腦'));save.onclick=()=>finish(name.value);body.append(name,save);return close;}
  const address=el('input');address.placeholder=text('A PC의 허용된 경로','A 電腦允許的路徑');const go=el('button','',text('이동','前往'));const list=el('div','remote-files');const chosen=el('p');const confirm=el('button','',text('선택 완료','完成選取'));const roots=el('button','',text('허용 폴더 목록','允許的資料夾'));body.append(address,go,roots,list,chosen,confirm);
  const preview=()=>chosen.textContent=[...selected].join('\n');
  async function browse(value){try{const data=await (await request('/api/browse',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path:value})})).json();list.replaceChildren();if(data.file){selected.clear();selected.add(data.file);preview();return;}current=data.path||'';address.value=current;
    if(data.path){const up=el('button','','↑ '+text('상위 폴더','上一層'));up.onclick=()=>browse(data.parent);list.append(up);}
    for(const item of data.roots?data.roots.map(p=>({name:p,path:p,directory:true})):data.entries){const row=el('div','row');const b=el('button','',`${item.directory?'📁':'📄'} ${item.name}`);b.onclick=()=>{if(item.directory)browse(item.path);else{if(d.kind!=='files')selected.clear();selected.add(item.path);preview();}};row.append(b);if(!item.directory&&d.kind==='files'){const remove=el('button','','×');remove.onclick=()=>{selected.delete(item.path);preview();};row.append(remove);}list.append(row);}
   }catch(e){note.textContent=e.message;}}
  go.onclick=()=>browse(address.value);roots.onclick=()=>browse('');confirm.onclick=()=>{if(d.kind==='directory'){if(current)finish(current);}else if(selected.size)finish(d.kind==='files'?[...selected]:[...selected][0]);};
  if(d.kind!=='directory'){const load=el('input');load.type='file';load.multiple=d.kind==='files';load.onchange=async()=>{try{for(const file of load.files){selected.add(await upload(file));}preview();}catch(e){note.textContent=e.message;}};body.append(el('label','',text('이 PC의 파일 업로드 (파일당 최대 8 MB)','上傳本機檔案（每個檔案最多 8 MB）')),load);}
  browse('');
  return close;
 }
 window.studio={remote:true,showFileDialog,language:async()=>{},snapshot:()=>rpc('gui.snapshot'),action:args=>rpc('gui.action',args),reply:args=>rpc('dialog.reply',args),stepImage:direction=>rpc('gui.image-step',{direction}),onEvent:fn=>{listeners.add(fn);return()=>listeners.delete(fn);},
  submitBugReport:window.dmtCaptureBugReport?async()=>{
   if(!connected)throw new Error('BUG_REPORT_CONNECT_REQUIRED');
   const jpeg=await window.dmtCaptureBugReport();
   return (await request('/api/bug-report',{method:'POST',headers:{'Content-Type':'image/jpeg'},body:new Uint8Array(jpeg)})).json();
  }:undefined,
  workflow:(method,args)=>rpc('workflow.'+method,args),exportWorkflows:async()=>{saveBlob(new Blob([JSON.stringify(await rpc('workflow.export'),null,2)],{type:'application/json'}),'dmt-workflows.json');return 'download';},
  modelSettings:()=>rpc('gui.models'),applyModel:args=>rpc('gui.apply-model',args),importSettings:()=>new Promise((resolve,reject)=>{const input=document.createElement('input');input.type='file';input.accept='.json,.txt';input.oncancel=()=>resolve(null);input.onchange=async()=>{try{if(input.files[0].size>5*1024*1024)throw new Error('Maximum 5 MB');resolve(await rpc('gui.import-models',{data:JSON.parse((await input.files[0].text()).replace(/^\uFEFF/,''))}));}catch(e){reject(e);}};input.click();}),
  backendStatus:async()=>({error:null}),retryBackend:async()=>{throw new Error(text('A PC 관리자에게 분석 엔진 재연결을 요청하세요.','請聯絡 A 電腦管理員重新連接分析引擎。'));},
  settingsFolder:async()=>{downloadPanel?.setAttribute('open','');},connection:async()=>{throw new Error('A PC에서 설정하세요. / 請於 A 電腦設定。');},saveConnection:async()=>{throw new Error('A PC only');},
  updateStatus:async()=>{await ready;const s=await (await request('/api/status')).json();return {version:s.version,status:'current'};},checkUpdate:async()=>{throw new Error('A PC에서 업데이트하세요. / 請於 A 電腦更新。');},onUpdate:()=>()=>{},installUpdate:async()=>{throw new Error('A PC only');}
 };
 document.addEventListener('DOMContentLoaded',()=>{document.getElementById('connection').hidden=true;document.getElementById('updates').hidden=true;document.getElementById('settings').hidden=true;login();});
})();
