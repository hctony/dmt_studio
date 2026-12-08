const {app,BrowserWindow}=require('electron');
const assert=require('node:assert/strict');
const path=require('node:path');const fs=require('node:fs');
app.setPath('userData',path.join(__dirname,'smoke-user-data'));
process.env.DMT_HEADLESS='1';
app.disableHardwareAcceleration();
require('./desktop');
const delay=ms=>new Promise(r=>setTimeout(r,ms));
async function until(check,label){
 for(let attempt=0;attempt<100;attempt++){
  const found=await check();
  if(found)return found;
  await delay(50);
 }
 throw new Error('Timed out: '+label);
}
async function verifyYieldRecalculation(win){
 const js=code=>win.webContents.executeJavaScript(code);
 const input=(id,action,value)=>js('window.studio.action('+JSON.stringify({id,action,value})+')');
 const walk=w=>w?[w,...(w.children||[]).flatMap(walk),...walk(w.content)]:[];
 const txt=path.join(app.getPath('userData'),'yield-recalc-smoke.txt');
 const lines='1,RX1234-,RX1234-01\nRX1234-,RX1234-01,1,1,T,SM03\nRX1234-,RX1234-01,EOS\n';
 fs.writeFileSync(txt,lines+'0,RX1234-,\nRX1234-,,EOS\nRX1234-,EOL\n');
 await input((await js('window.studio.snapshot()')).root.id,'tab',6);
 const widgets=walk((await js('window.studio.snapshot()')).root);
 const fields=widgets.filter(w=>w.type==='input');
 assert.equal(fields.length,11);
 const values=['SMOKE-YIELD',txt,'','','','','','','','4','3'];
 for(const [i,value] of values.entries())await input(fields[i].id,'input',value);
 const button=text=>JSON.stringify('button[data-control="'+widgets.find(w=>w.type==='button'&&w.text===text).id+'"]');
 const calc=button('수율 계산');
 const preview=button('코드 미리보기');
 const click=selector=>js('document.querySelector('+selector+').click()');
 const title=()=>js("document.querySelector('#modals .overlay:last-child h2')?.textContent");
 const accept=()=>js("document.querySelector('#modals .overlay:last-child .modal-actions button').click()");
 await js("void window.studio.onEvent(m=>{if(m.event==='dialog'&&m.dialog.title==='입력 변경')window.sawStaleYieldInput=true;})");
 await click(calc);
 const firstWarning=await until(title,'calculation warning');
 assert.match(firstWarning,/Strip ID/);
 await input(fields[9].id,'input','5');
 await click(preview);
 await until(()=>js('window.sawStaleYieldInput'),'stale input warning event');
 assert.equal(await title(),firstWarning);
 assert.equal(await js('document.querySelector('+calc+').disabled'),true);
 await accept();
 await until(async()=>await title()==='입력 변경','stale input warning after calculation warning');
 await accept();
 await until(()=>js('!document.querySelector('+calc+').disabled'),'calculation button unlocked');
 fs.writeFileSync(txt,lines+'RX1234-,EOL\n');
 await click(calc);
 await until(()=>js("document.getElementById('content').textContent.includes('총 Unit: 5개')&&!document.querySelector("+calc+").disabled"),'new Unit count');
 await click(preview);
 await until(async()=>await title()==='성적서 코드 미리보기','preview after recalculation');
 await js("document.querySelector('#modals .modal-head button').click()");
 await until(async()=>!await title(),'preview closed');
}
app.whenReady().then(async()=>{
 try{
  let win;for(let i=0;i<100;i++){win=BrowserWindow.getAllWindows()[0];if(win&&!win.webContents.isLoading())break;await delay(100);}
  await delay(1000);
  const initial=await win.webContents.executeJavaScript('window.studio.snapshot()');
  if(initial.root.labels.length!==13)throw new Error('Missing tabs');
  for(let i=0;i<11;i++){
   await win.webContents.executeJavaScript(`window.studio.action({id:${JSON.stringify(initial.root.id)},action:'tab',value:${i}})`);
   await delay(100);
   const count=await win.webContents.executeJavaScript("document.querySelectorAll('#content button').length");
   if(count===0)throw new Error('No controls in tab '+i);
  }
  await win.webContents.executeJavaScript("document.getElementById('language').value='zh-TW';document.getElementById('language').dispatchEvent(new Event('change'))");
  const translated=await win.webContents.executeJavaScript("document.getElementById('title').textContent");
  if(translated!=='作業員檢驗履歷')throw new Error('History tab translation failed: '+translated);
  await win.webContents.executeJavaScript(`window.studio.action({id:${JSON.stringify(initial.root.id)},action:'tab',value:11})`);
  await delay(150);
  const xmlHistory=await win.webContents.executeJavaScript("document.getElementById('title').textContent");
  if(xmlHistory!=='後續 XML 驗證履歷')throw new Error('XML history tab translation failed: '+xmlHistory);
  await win.webContents.executeJavaScript('window.studio.action({id:'+JSON.stringify(initial.root.id)+",action:'tab',value:12})");
  await until(()=>win.webContents.executeJavaScript("document.getElementById('title').textContent==='BGA TXT 彙總'"),'BGA TXT tab translation');
  assert.equal(await win.webContents.executeJavaScript("document.querySelectorAll('#content input').length"),2);
  assert.deepEqual(await win.webContents.executeJavaScript("[...document.querySelectorAll('#content th')].map(h=>h.textContent)"),
   ['不良代碼','不良 Unit 數']);
  const originalPath='C:\\검사 통계\\수율 계산.xml';
  const literalTable={type:'table',id:'literal-history-test',headers:['작업자','원본 경로'],rows:[['테스트',originalPath]],start:0,total:1,selected:0,literalCells:true};
  const cells=await win.webContents.executeJavaScript(`Array.from(render(${JSON.stringify(literalTable)}).querySelectorAll('tbody td'),td=>td.textContent)`);
  if(cells[0]!=='테스트'||cells[1]!==originalPath)throw new Error('History original values were translated');
  const proof=await win.webContents.executeJavaScript(`render(${JSON.stringify({type:'text',readonly:true,literal:true,text:'원본 경로: '+originalPath+'\n88,RX-,RX-01\nRX-,RX-01,EOS'})}).textContent`);
  if(!proof.includes(originalPath)||!proof.includes('RX-,RX-01,EOS'))throw new Error('History original proof was translated');
  const processSource = originalPath.replace('.xml', '.TXT');
  const stripAlert = ['VRS · RX-', processSource, '  Strip ID 공백 2 · L5, L6', '  Strip ID 자릿수 불일치'].join('\n');
  const translatedAlert = await win.webContents.executeJavaScript('t(' + JSON.stringify(stripAlert) + ')');
  if (!translatedAlert.includes(processSource) || !translatedAlert.includes('Strip ID 空白 2') ||
      !translatedAlert.includes('Strip ID 長度不一致')) throw new Error('Process TXT alert or original path is incorrect');
  const progressStop = await win.webContents.executeJavaScript(`(() => {
   const originalAction = action;
   let invocation;
   action = (...args) => { invocation = args; };
   try {
    const job = {stage:'현재 Trial 진행률',value:2,max:4,elapsed:1,stopTask:'smoke-job'};
    renderProgress([job]);
    const button = document.querySelector('#task-progress button');
    if (button.disabled || button.textContent !== '停止工作') return false;
    button.click();
    renderProgress([{...job, stopping:true}]);
    return invocation[0] === 'smoke-job' && invocation[1] === 'stop-task' &&
           document.querySelector('#task-progress button').disabled;
   } finally {
    action = originalAction;
    renderProgress(snapshot.tasks);
   }
  })()`);
  if (!progressStop) throw new Error('The translated progress panel did not route or disable its stop button');
  await delay(200);
  fs.writeFileSync(path.join(__dirname,'smoke-user-data','history-zh.png'),(await win.webContents.capturePage()).toPNG());
  await win.webContents.executeJavaScript("document.getElementById('language').value='ko';document.getElementById('language').dispatchEvent(new Event('change'))");
  await win.webContents.executeJavaScript(`window.studio.action({id:${JSON.stringify(initial.root.id)},action:'tab',value:8})`);
  await delay(100);
  await win.webContents.executeJavaScript("[...document.querySelectorAll('#content button')].find(b=>b.textContent==='미리보기').click()");
  await delay(250);
  const modal=await win.webContents.executeJavaScript("!!document.querySelector('#modals .modal')");
  if(!modal)throw new Error('Validation dialog not rendered');
  await win.webContents.executeJavaScript("document.querySelector('#modals .modal-actions button').click()");
  await delay(250);
  const state=await win.webContents.executeJavaScript('window.studio.snapshot()');if(state.busy)throw new Error('Dialog reply did not complete');
  await win.webContents.executeJavaScript("document.getElementById('workflow').click()");await delay(150);
  const workflowModal=await win.webContents.executeJavaScript("[...document.querySelectorAll('.modal h2')].some(e=>e.textContent.includes('LOT 테스트'))");
  if(!workflowModal)throw new Error('Workflow panel missing');
  const workflowImage=await win.webContents.capturePage();fs.writeFileSync(path.join(__dirname,'workflow-smoke.png'),workflowImage.toPNG());
  await win.webContents.executeJavaScript("document.querySelector('body > .overlay .modal-head button').click()");
  await win.webContents.executeJavaScript("window.studio.workflow('start',{model:'SMOKE',lot:'SMOKE01-'})");
  await win.webContents.executeJavaScript("[...document.querySelectorAll('#content button')].find(b=>b.textContent==='미리보기').click()");await delay(200);
  await win.webContents.executeJavaScript("document.querySelector('#modals .modal-actions button').click()");await delay(150);
  await win.webContents.executeJavaScript("window.studio.workflow('finish',{outcome:'failed',note:'Automated UI validation only'})");
  const exportPath=path.join(__dirname,'smoke-user-data','exported-workflows.json');
  require('electron').dialog.showSaveDialog=async()=>({canceled:false,filePath:exportPath});
  await win.webContents.executeJavaScript('window.studio.exportWorkflows()');
  const exported=JSON.parse(fs.readFileSync(exportPath,'utf8'));
  if(!exported.runs.some(r=>r.lot==='SMOKE01-'&&r.events.some(e=>e.event==='action')))throw new Error('Workflow action log not exported');
  await verifyYieldRecalculation(win);
  await win.webContents.executeJavaScript(`window.studio.action({id:${JSON.stringify(initial.root.id)},action:'tab',value:0})`);
  await delay(800);
  try{const image=await win.webContents.capturePage();fs.writeFileSync(path.join(__dirname,'studio-smoke.png'),image.toPNG());}catch(e){console.log('Screenshot unavailable: '+e.message);}
  console.log(JSON.stringify({tabs:initial.root.labels.length,translation:translated,dialogRoundTrip:true,yieldRecalculation:true,workflowPanel:true,workflowExport:true}));
  app.quit();
 }catch(e){console.error(e);app.exit(1);}
});
