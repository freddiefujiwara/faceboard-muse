import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { test } from 'node:test';
import { resolve } from 'node:path';

const bin = resolve('bin/faceboard-muse.js');
const env = { ...process.env, FACEBOARD_MUSE_PYTHON: process.platform === 'win32' ? 'python' : 'python3' };

test('explicit SDK Python and default Python show help and preserve exit code', () => {
  const chosen = spawnSync(process.execPath, [bin, '--help'], { env, encoding: 'utf8' });
  assert.equal(chosen.status, 0);
  assert.match(chosen.stdout, /--persistent/);
  const defaults = { ...env };
  delete defaults.FACEBOARD_MUSE_PYTHON;
  const normal = spawnSync(process.execPath, [bin, '--help'], { env: defaults, encoding: 'utf8' });
  assert.equal(normal.status, 0);
  assert.match(normal.stdout, /--vm-id/);
  const invalid = spawnSync(process.execPath, [bin, '--invalid'], { env, encoding: 'utf8' });
  assert.equal(invalid.status, 2);
});

test('missing Python fails clearly', () => {
  const result = spawnSync(process.execPath, [bin, '--help'], {
    env: { ...env, FACEBOARD_MUSE_PYTHON: 'nonexistent-python-for-test' }, encoding: 'utf8',
  });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /FACEBOARD_MUSE_PYTHON/);
});

test('Windows default selects python', () => {
  const defaults = { ...env };
  delete defaults.FACEBOARD_MUSE_PYTHON;
  const override = "data:text/javascript,Object.defineProperty(process,'platform',{value:'win32'})";
  const result = spawnSync(process.execPath, ['--import',override, bin, '--help'], { env: defaults, encoding:'utf8' });
  assert.equal(result.status,0);
  assert.match(result.stdout,/--persistent/);
});

test('SIGTERM propagates to Python and reports signal exit', async () => {
  const {createServer}=await import('node:http');
  const server=createServer();
  const request=once(server,'request');
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const child=spawn(process.execPath,[bin,'--demo','--port',String(server.address().port)],{env,stdio:'ignore'});
  try {
    await request;
    const exit=once(child,'exit');
    child.kill('SIGTERM');
    assert.deepEqual(await exit,[143,null]);
  } finally {
    server.closeAllConnections();
    server.close();
  }
});
