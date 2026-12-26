'use strict';
// Installed before the release's entry point for the single ephemeral signing case.
// Its normal console diagnostics include context and its verbose checks include bodies.
const fs = require('node:fs');

const ids = new Set([
  'authorization-server-metadata', 'client-credentials-assertion-type',
  'client-credentials-grant-type', 'client-credentials-jwt-iss',
  'client-credentials-jwt-sub', 'client-credentials-jwt-verified',
  'incoming-auth-request', 'incoming-request', 'outgoing-auth-response',
  'outgoing-response', 'prm-pathbased-requested', 'token-request', 'valid-bearer-token',
]);
const states = new Set(['SUCCESS', 'FAILURE', 'WARNING', 'SKIPPED', 'INFO']);

module.exports = function shield(blocked) {
  let contextLogs = 0, sends = 0, outputs = 0;
  function lock(object, key, value) {
    Object.defineProperty(object, key, {value, configurable:false, writable:false});
  }
  process.on('uncaughtException', blocked);
  process.on('unhandledRejection', blocked);
  lock(process.stdout, 'write', blocked);
  lock(process.stderr, 'write', blocked);
  for (const key of ['warn', 'debug', 'trace', 'info', 'dir']) lock(console, key, blocked);
  lock(console, 'error', (...lines) => {
    for (const line of lines) {
      if (typeof line !== 'string' || /timed out/i.test(line)) blocked();
      if (line.startsWith('With context: ')) contextLogs++;
    }
  });
  lock(console, 'log', raw => {
    if (outputs++ || typeof raw !== 'string' || raw.length > 2 * 1024 * 1024) blocked();
    const checks = JSON.parse(raw);
    if (!Array.isArray(checks) || !checks.length || checks.length > 1000) blocked();
    const safe = checks.map(({id, status}) => {
      if (!ids.has(id) || !states.has(status)) blocked();
      return {id, status};
    });
    fs.writeSync(1, JSON.stringify(safe) + '\n');
  });
  return {
    deliver(env, stream) {
      if (sends++ || contextLogs !== 1 || process.env.MCP_CONFORMANCE_CONTEXT !== undefined) blocked();
      const raw = env.MCP_CONFORMANCE_CONTEXT;
      delete env.MCP_CONFORMANCE_CONTEXT;
      if (!raw || /[\r\n]/.test(raw) || Buffer.byteLength(raw) > 1023) blocked();
      const input = Buffer.from('GO\n' + raw + '\n');
      stream.end(input, () => input.fill(0));
    },
    complete() { return contextLogs === 1 && sends === 1 && outputs === 1; },
  };
};
