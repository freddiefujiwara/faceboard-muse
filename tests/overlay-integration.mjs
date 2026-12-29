import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {mkdtempSync, readFileSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join, resolve} from 'node:path';
import net from 'node:net';
import {chromium} from 'playwright';

const listener=net.createServer();
await new Promise(r=>listener.listen(0,'127.0.0.1',r));
const port=listener.address().port;
await new Promise(r=>listener.close(r));
const dir=mkdtempSync(join(tmpdir(),'faceboard-muse-overlay-'));
const faceboard=resolve(process.env.FACEBOARD_OVERLAY_PACKAGE);
const server=spawn(process.execPath,[join(faceboard,'bin/faceboard.js'),'serve','--port',String(port),'--state-file',join(dir,'screen.json')],{stdio:['ignore','pipe','inherit']});
const base='http://127.0.0.1:'+port;
const headers={'Content-Type':'application/json','X-Faceboard':'1'};
const overlay=async()=>await (await fetch(base+'/overlay')).json();
const screen=async()=>await (await fetch(base+'/state')).json();
const example=JSON.parse(readFileSync(join(faceboard,'examples/yes-no.json'),'utf8'));
async function show(id) {
  const res=await fetch(base+'/screen?force=1',{method:'POST',body:JSON.stringify({...example,id}),headers});
  assert.equal(res.status,200);
}
async function waitFor(fn) {
  for(let i=0;i<200;i++){if(await fn())return;await new Promise(r=>setTimeout(r,25));}
  throw new Error('Timed out waiting for overlay');
}
let browser, adapter;
try{
  await once(server.stdout,'data');
  await show('start');
  const previous=JSON.parse(readFileSync(process.env.FACEBOARD_AVATAR_BOARD,'utf8'));
  const stale=await fetch(base+'/overlay',{method:'POST',headers,body:JSON.stringify({caption:'stale caption',avatar:previous,buttons:[{id:'microphone',label:'Previous mic',enabled:false},{id:'mic',label:'mic',icon:'microphone',enabled:true},{id:'old',label:'マイク',icon:'microphone',enabled:true},{id:'keep',label:'Keep',enabled:true}]})});
  assert.equal(stale.status,200);
  browser=await chromium.launch({headless:true,...(process.env.CHROMIUM_PATH?{executablePath:process.env.CHROMIUM_PATH}:{}),args:['--no-sandbox']});
  const page=await browser.newPage();
  await page.goto(base);
  adapter=spawn(process.env.PYTHON||'python3',['-m','tests.overlay_fixture',String(port),process.env.FACEBOARD_AVATAR_BOARD],{stdio:'inherit'});
  for(let i=1;i<=2;i++){
    await waitFor(async()=> (await overlay()).buttons.some(b=>b.id==='microphone'&&b.enabled&&b.icon==='microphone'));
    assert.equal((await overlay()).caption,null);
    assert.equal((await overlay()).avatar,null);
    assert.equal((await overlay()).buttons.find(b=>b.id==='microphone').icon,'microphone');
    // Exactly one microphone: legacy registrations are removed via
    // the overlay API, unrelated overlay buttons are kept, and the
    // screen's normal answer buttons are never cleared.
    assert.equal((await overlay()).buttons.filter(b=>b.icon==='microphone').length,1);
    assert.ok((await overlay()).buttons.some(b=>b.id==='keep'));
    assert.deepEqual((await screen()).screen.buttons,example.buttons);
    await page.getByRole('button',{name:'はい',exact:true}).waitFor({state:'visible'});
    await page.getByRole('button',{name:'いいえ',exact:true}).waitFor({state:'visible'});
    // Waiting: idle/待機中 via POST /status (id/face/caption only,
    // accepted with HTTP 200 by real Faceboard).
    await waitFor(async()=> (await screen()).screen.face.state==='idle'&&(await screen()).screen.caption==='待機中');
    const mic=page.getByRole('button',{name:'マイク',exact:true});
    await mic.click();
    await waitFor(async()=> (await overlay()).caption==='テスト発話 '+i);
    // During the call the same place is a × button, enabled after
    // a short delay so the starting press cannot land on it.
    await waitFor(async()=>{const b=(await overlay()).buttons.find(b=>b.id==='microphone');return b.label==='×'&&b.enabled;});
    const cross=(await overlay()).buttons.find(b=>b.id==='microphone');
    assert.equal(cross.icon,undefined);
    // During the call: speaking/通話中 on the screen, answer
    // buttons still present.
    assert.equal((await screen()).screen.face.state,'speaking');
    assert.equal((await screen()).screen.caption,'通話中');
    assert.deepEqual((await screen()).screen.buttons,example.buttons);
    await waitFor(async()=>Boolean((await overlay()).avatar));
    await page.locator('#mini-board').waitFor({state:'visible'});
    const before=await overlay();
    assert.equal(before.caption,'テスト発話 '+i);
    await show('during-'+i);
    assert.equal((await overlay()).caption,before.caption);
    assert.deepEqual((await overlay()).avatar,before.avatar);
    await page.waitForFunction(text=>document.body.innerText.includes(text),before.caption);
    assert.equal((await screen()).screen.id,'during-'+i);
    await show('finish-'+i);
    await waitFor(async()=> (await overlay()).avatar===null);
    // After the call: back to idle/待機中, answer buttons intact.
    await waitFor(async()=> (await screen()).screen.face.state==='idle'&&(await screen()).screen.caption==='待機中');
    assert.deepEqual((await screen()).screen.buttons,example.buttons);
    await page.getByRole('button',{name:'はい',exact:true}).waitFor({state:'visible'});
    await page.locator('#mini-board').waitFor({state:'hidden'});
  }
  const [code]=await once(adapter,'exit');
  assert.equal(code,0);
  assert.deepEqual((await overlay()).buttons,[{id:'keep',label:'Keep',enabled:true}]);
  assert.equal((await overlay()).caption,null);
  assert.equal((await overlay()).avatar,null);
  console.log('PASS: real Faceboard overlay, /status 200 speaking/idle, one microphone, answer buttons kept, two browser microphone presses, × button during calls, two mock calls, idle rearm, caption and UI speaking avatar across board changes, avatar hidden at end, no Muse hardware');
} finally{
  if(browser)await browser.close();
  if(adapter&&adapter.exitCode===null){adapter.kill();await once(adapter,'exit');}
  server.kill();
  await once(server,'exit');
  rmSync(dir,{recursive:true,force:true});
}
