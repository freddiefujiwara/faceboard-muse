import assert from 'node:assert/strict';
import {spawn, execFileSync} from 'node:child_process';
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
const dir=mkdtempSync(join(tmpdir(),'faceboard-muse-'));
const faceboard=resolve(process.env.FACEBOARD_PACKAGE || 'node_modules/faceboard');
const child=spawn(process.execPath,[join(faceboard,'bin/faceboard.js'),'serve','--port',String(port),'--state-file',join(dir,'screen.json')],{stdio:['ignore','pipe','inherit']});
const base='http://127.0.0.1:'+port;
let browser;
try {
  await once(child.stdout,'data');
  const example=JSON.parse(readFileSync(join(faceboard,'examples/yes-no.json'),'utf8'));
  const res=await fetch(base+'/screen',{method:'POST',body:JSON.stringify(example),headers:{'Content-Type':'application/json','X-Faceboard':'1'}});
  assert.equal(res.status,200);
  const state=async()=>await (await fetch(base+'/state')).json();
  const before=await state();
  browser=await chromium.launch({headless:true,...(process.env.CHROMIUM_PATH?{executablePath:process.env.CHROMIUM_PATH}:{}),args:['--no-sandbox']});
  const page=await browser.newPage();
  await page.goto(base);
  await page.waitForFunction(()=>document.querySelector('#caption')?.textContent==='この予定でよろしいですか？');
  execFileSync(process.env.PYTHON || 'python3',['-m','faceboard_muse','--demo','--port',String(port)],{stdio:'inherit'});
  await page.waitForFunction(()=>document.querySelector('#caption')?.textContent==='こんにちは、Faceboardです。');
  const after=await state();
  assert.equal(after.screen.caption,'こんにちは、Faceboardです。');
  assert.equal(after.screen.id,before.screen.id);
  assert.deepEqual(after.screen.board,before.screen.board);
  assert.deepEqual(after.screen.buttons,before.screen.buttons);
  assert.deepEqual(after.screen.face,before.screen.face);
  assert.equal(after.revision,before.revision);
  console.log('PASS: real Faceboard 1.0.6, Python CLI, Chromium SSE caption, unchanged board/buttons/face/revision');
} finally {
  if(browser) await browser.close();
  child.kill();
  await once(child,'exit');
  rmSync(dir,{recursive:true,force:true});
}
