'use strict';
// Preload for one pinned CLI invocation. No unbound listen, child command or outbound socket.
const assert = require('node:assert/strict');
const cp = require('node:child_process');
const dns = require('node:dns');
const fs = require('node:fs');
const http = require('node:http');
const net = require('node:net');
const {syncBuiltinESMExports} = require('node:module');

const emit = event => fs.writeSync(2, '\n@conformance ' + JSON.stringify(event) + '\n');
function blocked() {
  emit({event:'blocked'});
  process.exit(78);
}
function check(ok) { if (!ok) blocked(); }

const {slots, name, revision, python, site} = JSON.parse(process.env.CONFORMANCE_PLAN);
delete process.env.CONFORMANCE_PLAN;
const sensitive = name === 'auth/client-credentials-jwt';
const privacy = sensitive ? require('./conformance_privacy.cjs')(blocked) : null;
if (sensitive) check(slots.length === 2 && !('MCP_CONFORMANCE_CONTEXT' in process.env));
check(slots.length >= 1 && slots.length <= 3);
const ports = slots.map(s => s.port);
check(new Set(ports).size === slots.length);
check(new Set(slots.map(s => s.fd)).size === slots.length);
for (const {fd, port} of slots) {
  check(Number.isInteger(fd) && fd > 2 && fd < 192);
  check(Number.isInteger(port) && port >= 1024 && port < 65536 && port !== 33418);
}
check(/^\/[A-Za-z0-9 ./_-]+$/.test(python));
const address = 'http://localhost:' + ports.at(-1);
const servers = new Set();
const originalListen = net.Server.prototype.listen;
function lock(obj, key, value) {
  Object.defineProperty(obj, key, {value, writable:false, configurable:false});
}
lock(net.Server.prototype, 'listen', function (...args) {
  check(this instanceof http.Server && !servers.has(this) && servers.size < slots.length);
  check(args[0] === 0 && (args.length === 1 || (args.length === 2 && typeof args[1] === 'function')));
  const {fd, port} = slots[servers.size];
  servers.add(this);
  this.prependListener('connection', socket => {
    check(launched && socket.remoteAddress === '127.0.0.1' && socket.remoteFamily === 'IPv4');
    check(socket.localAddress === '127.0.0.1' && socket.localPort === port);
    accepted.push([socket.remotePort, port]);
    check(accepted.length <= 96);
  });
  const result = originalListen.call(this, {fd}, ...args.slice(1));
  const actual = this.address();
  check(result === this && actual.address === '127.0.0.1' && actual.family === 'IPv4');
  check(actual.port === port);
  return result;
});
lock(net.Socket.prototype, 'connect', blocked);
lock(globalThis, 'fetch', blocked);
for (const api of [dns, dns.promises]) {
  for (const key of ['lookup','resolve','lookupService','reverse']) lock(api, key, blocked);
}
const spawn = cp.spawn;
const accepted = [];
let launched = false;
let finished = false;
for (const key of ['exec','execFile','fork','spawnSync','execSync','execFileSync']) {
  lock(cp, key, blocked);
}
lock(cp, 'spawn', function (file, args, options) {
  check(!launched && servers.size === slots.length && [...servers].every(s => s.listening));
  check(file === 'exec' && args.length === 2 && args[0] === 'conformance-client');
  check(args[1] === address || args[1] === address + '/mcp');
  check(options.shell === true && options.stdio === 'pipe');
  const env = options.env;
  check(env.MCP_CONFORMANCE_SCENARIO === name);
  check(env.MCP_CONFORMANCE_PROTOCOL_VERSION === revision);
  check(!env.MCP_CONFORMANCE_CONTEXT || env.MCP_CONFORMANCE_CONTEXT.length < 8192);
  const childEnv = {
    ...process.env, MCP_CONFORMANCE_SCENARIO:name, MCP_CONFORMANCE_PROTOCOL_VERSION:revision,
    CONFORMANCE_PORTS: JSON.stringify(ports), CONFORMANCE_SITE:site,
  };
  if (env.MCP_CONFORMANCE_CONTEXT && !sensitive) childEnv.MCP_CONFORMANCE_CONTEXT = env.MCP_CONFORMANCE_CONTEXT;
  launched = true;
  const cmd = "exec '" + python + "' -IBS ./conformance_peer.py '" + args[1] + "'";
  const stdio = sensitive ? ['pipe', 'pipe', 'ignore'] : 'pipe';
  const child = spawn(cmd, {shell:true, stdio, detached:false, env:childEnv});
  check(child.spawnfile === '/bin/sh');
  assert.deepEqual(child.spawnargs, ['/bin/sh', '-c', cmd]);
  child.on('error', blocked);
  let output = '', stderr = 0, ready = false;
  child.stdout.on('data', chunk => {
    output += chunk.toString('utf8');
    check(output.length <= 2048);
    if (!ready && output.includes('\n')) {
      check(output === 'READY\n');
      ready = true;
      emit({event:'ready', pid:child.pid});
      process.stdin.once('data', data => {
        check(data.toString() === 'GO\n');
        process.stdin.pause();
        if (privacy) privacy.deliver(env, child.stdin);
        else child.stdin.end('GO\n');
      });
    }
  });
  if (child.stderr) child.stderr.on('data', chunk => {stderr += chunk.length; check(stderr <= 65536);});
  child.on('close', (code, signal) => {
    check(ready && !signal && (code === 0 || code === 1));
    const lines = output.trimEnd().split('\n');
    check(lines.length === 2 && lines[0] === 'READY');
    const report = JSON.parse(lines[1]);
    check(['complete','failed','rejected'].includes(report.status));
    check(report.category === null || /^[a-z_]{1,32}$/.test(report.category));
    check(report.connections === accepted.length);
    check(JSON.stringify(report.pairs.sort()) === JSON.stringify(accepted.sort()));
    check(Number.isInteger(report.requests) && report.requests > 0 && report.requests <= 96);
    check(report.handshake === true && (report.negotiated === revision || report.negotiated === null));
    if (name.startsWith('auth/')) {
      check(report.auth && Object.values(report.auth).every(n => Number.isSafeInteger(n) && n >= 0 && n <= 512));
    } else check(report.auth === null);
    check((code === 0) === (report.status === 'complete'));
    finished = true;
    emit({event:'result',code,status:report.status,negotiated:report.negotiated,category:report.category,
          requests:report.requests,connections:accepted.length,auth:report.auth});
  });
  return child;
});
syncBuiltinESMExports();
process.on('exit', () => {
  emit({event:'exit',finished:finished && (!privacy || privacy.complete()),
        closed:servers.size === slots.length && [...servers].every(s => !s.listening)});
});
