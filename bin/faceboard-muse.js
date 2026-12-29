#!/usr/bin/env node
import { spawn } from 'node:child_process';
import { constants } from 'node:os';
import { dirname, delimiter } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const python = process.env.FACEBOARD_MUSE_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
const env = { ...process.env, PYTHONPATH: [root, process.env.PYTHONPATH].filter(Boolean).join(delimiter) };
const child = spawn(python, ['-m', 'faceboard_muse', ...process.argv.slice(2)], {
  env, stdio: 'inherit', shell: false,
});
const handlers = new Map(['SIGINT', 'SIGTERM'].map(signal => [signal, () => child.kill(signal)]));
for (const [signal, handler] of handlers) process.on(signal, handler);
function cleanup() {
  for (const [signal, handler] of handlers) process.off(signal, handler);
}
child.once('error', () => {
  cleanup();
  console.error('Cannot start Python. Set FACEBOARD_MUSE_PYTHON to your SDK Python executable.');
  process.exitCode = 1;
});
child.once('exit', (code, signal) => {
  cleanup();
  process.exitCode = code ?? (128 + constants.signals[signal]);
});
