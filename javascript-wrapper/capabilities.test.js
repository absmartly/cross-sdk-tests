'use strict';

// Runs in the image build of every JavaScript-based wrapper (wrapper-tests stage): starts the wrapper's own server.js
// with stubbed self-tests and checks that GET /capabilities reports each result as it is.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const test = require('node:test');

const PROBES = {
  holdouts: ['./holdoutSelfTest', 'runHoldouts'],
  holdout_arms: ['./holdoutSelfTest', 'runHoldoutArms'],
  assignmentRules: ['./assignmentRulesSelfTest', 'runAssignmentRules'],
  semverOperators: ['./assignmentRulesSelfTest', 'runSemverOperators'],
  sharedVariableKeys: ['./sharedVariableKeysSelfTest', 'runSharedVariableKeys'],
};
// Only the javascript wrapper has this self-test.
if (fs.existsSync(path.join(__dirname, 'switchbackSelfTest.js'))) {
  PROBES.switchback = ['./switchbackSelfTest', 'runSwitchback'];
}

let failing;
for (const [capability, [file, run]] of Object.entries(PROBES)) {
  const selfTest = require(file);
  assert.equal(typeof selfTest[run], 'function', `${file} ${run}`);
  selfTest[run] = async () => capability !== failing;
}

function startServer() {
  return new Promise((resolve) => {
    const { createServer } = http;
    http.createServer = (...args) => {
      const server = createServer(...args);
      server.once('listening', () => resolve(server));
      return server;
    };
    process.env.PORT = '0';
    require('./server.js');
  });
}

test('GET /capabilities reports every self-test result as it is', async (t) => {
  const server = await startServer();
  t.after(() => {
    server.close();
    server.closeAllConnections();
  });
  for (failing of [undefined, ...Object.keys(PROBES)]) {
    const response = await fetch(`http://127.0.0.1:${server.address().port}/capabilities`);
    assert.equal(response.status, 200);
    const reported = await response.json();
    for (const capability of Object.keys(PROBES)) {
      assert.equal(reported[capability], capability !== failing, `${capability} while ${failing} fails`);
    }
  }
});
