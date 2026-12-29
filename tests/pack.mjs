import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import http from 'node:http';
const dir = mkdtempSync(join(tmpdir(), 'faceboard-muse-package-'));
const npm = process.platform === 'win32' ? 'npm.cmd' : 'npm';
const npx = process.platform === 'win32' ? 'npx.cmd' : 'npx';
const requests = [];
const server = http.createServer((req, res) => {
  let body = '';
  req.on('data', chunk => body += chunk);
  req.on('end', () => {
    if (body) requests.push(JSON.parse(body));
    res.writeHead(200, {'Content-Type':'application/json'});
    res.end(JSON.stringify({screen:{id:'demo'}}));
  });
});
try {
  const [pack] = JSON.parse(execFileSync(npm, ['pack','--json','--pack-destination',dir],{encoding:'utf8'}));
  assert(pack.files.some(f=>f.path==='faceboard_muse/cli.py'));
  assert(pack.files.every(f=>/^(README\.md|LICENSE|package\.json|bin\/faceboard-muse\.js|faceboard_muse\/[a-z_]+\.py)$/.test(f.path)));
  execFileSync(npm,['init','-y'],{cwd:dir});
  execFileSync(npm,['install','--ignore-scripts','--omit=dev',join(dir,pack.filename)],{cwd:dir});
  assert.match(execFileSync(npx,['--no-install','faceboard-muse','--help'],{cwd:dir,encoding:'utf8'}), /--persistent/);
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const child = spawn(npx,['--no-install','faceboard-muse','--demo','--port',String(server.address().port)],{cwd:dir,stdio:'inherit'});
  const code=await new Promise((r,j)=>{child.once('exit',r);child.once('error',j)});
  assert.equal(code,0);
  assert(requests.some(body=>body.caption==='こんにちは、Faceboardです。'));
  console.log('PASS: clean npm package install, npx --help and real Python demo');
} finally {
  server.close();
  rmSync(dir,{recursive:true,force:true});
}
