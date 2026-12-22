'use strict';

// Runs in the image build (wrapper-tests stage): starts the real server with the installed Express and SDK.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const net = require('node:net');
const path = require('node:path');
const test = require('node:test');

function freePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer().once('error', reject);
    probe.listen(0, '127.0.0.1', () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

async function startServer() {
  const port = await freePort();
  const server = spawn(process.execPath, [path.join(__dirname, 'server.js')], {
    env: { ...process.env, PORT: String(port) },
    stdio: 'ignore',
  });
  const base = `http://127.0.0.1:${port}`;
  for (let attempt = 0; attempt < 100; attempt += 1) {
    try {
      if ((await fetch(`${base}/health`)).ok) return { base, server };
    } catch {
      // Not listening yet.
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  server.kill();
  throw new Error('server did not start');
}

test('a rejected body gets the JSON error envelope on both switchback routes', async (t) => {
  const { base, server } = await startServer();
  t.after(() => server.kill());
  for (const route of ['assign', 'permutation']) {
    for (const body of ['null', '"text"', '7', 'true', '{', '[]', '{}']) {
      const response = await fetch(`${base}/switchback/${route}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body,
      });
      const text = await response.text();
      assert.equal(response.status, 400, `${route} ${body}: ${text}`);
      const reply = JSON.parse(text);
      assert.deepEqual(Object.keys(reply).sort(), ['error', 'events'], `${route} ${body}`);
      assert.ok(typeof reply.error === 'string' && reply.error !== '', `${route} ${body}`);
      assert.deepEqual(reply.events, [], `${route} ${body}`);
    }
  }
});
