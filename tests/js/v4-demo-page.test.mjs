// Exercise the page and both real request scopes in the same VM. The mock
// transport intentionally accepts unbound legacy chat to catch any missing pin.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import { FakeElement, FakeText, find } from "./fake_dom.mjs";
import { createChatMemory } from "../../src/personal_agent/channels/web/static/chat-memory.js";
import { createProductIcon } from "../../src/personal_agent/channels/web/static/product-shell.js";
import { ApiError, RequestScope } from "../../src/personal_agent/channels/web/static/query.js";
import { Store } from "../../src/personal_agent/channels/web/static/store.js";

const script = file => readFileSync(new URL("../../src/personal_agent/channels/web/static/" + file + ".js", import.meta.url), "utf8")
  .replace(/^import\b[\s\S]*?;\n/gm, "").replace(/^export \{[^}]+\};\n/gm, "").replace(/^export /gm, "")
  .replace("import.meta.url", '"https://example.invalid/static/app.js"')
  .replace('import("./chat-memory.js")', "chatModule()")
  .replace(/\nmain\(\);\s*$/, "");
const tick = () => new Promise(resolve => setImmediate(resolve));
const page = "a".repeat(32), generation = "b".repeat(32), space = "owner-space";
const owner = { principal_id: "mine", space_id: space, page_context: page, chat_generation: generation };
const denied = () => Response.json({ error: "forbidden" }, { status: 403 });

class Node extends FakeElement {
  constructor(tag) { super(tag); this.style = {}; this.dataset = {}; this.value = ""; }
  insertBefore(child) { this.children.unshift(child); child.parent = this; }
  get isConnected() { return !!this.parent; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(item => item !== this); }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  close() { this.open = false; }
  focus() {}
  scrollTo() {}
}

async function setup(t, search = "") {
  const calls = [], streams = [], writes = [], links = [];
  const root = new Node("main");
  let account = { ...owner }, dialog, serial = 0;
  const fetcher = async (path, init) => {
    const url = new URL(path, "https://example.invalid"), key = url.pathname;
    calls.push({ url, init });
    if (url.searchParams.has("page_context") && (url.searchParams.get("page_context") !== account.page_context ||
        url.searchParams.get("space") !== account.space_id)) return denied();
    if (key === "/api/session") return Response.json({ ...account, agent: "栖序", features: {} });
    if (key === "/api/v3/me") return Response.json({ ...account, principal: { id: account.principal_id, authz_version: 1 },
      role: "owner", spaces: [{ id: account.space_id, kind: "personal", owner_id: account.principal_id }] });
    if (key === "/api/history") return Response.json({ turns: [{ id: 43, direction: "out", memory_receipt: { count: 1 } }] });
    if (key === "/api/v3/memory") return Response.json({ enabled: true, version: 7 });
    if (init.method === "POST") writes.push(key);
    return Response.json({ ok: true });
  };
  class Stream {
    constructor(url) { this.url = new URL(url, "https://example.invalid"); streams.push(this); this.handlers = {}; }
    addEventListener(key, handler) { this.handlers[key] = handler; }
    hello() { this.handlers.hello({ data: JSON.stringify({ chat_generation: account.chat_generation }) }); }
    close() { this.closed = true; }
  }
  const env = {
    URL, URLSearchParams, FormData, DOMException, AbortController, ApiError, Store, EventSource: Stream,
    RequestScope: class extends RequestScope {
      constructor(options) { super({ ...options, fetcher }); t.after(() => this.dispose()); }
    },
    chatModule: async () => ({ createChatMemory: args => createChatMemory({ ...args, fetcher }) }),
    document: { documentElement: { dataset: {}, lang: "zh-CN" }, hidden: false, addEventListener() {},
      createElement: tag => new Node(tag), createElementNS: (_, tag) => new Node(tag),
      createTextNode: text => new FakeText(text), getElementById: () => root, querySelectorAll: () => [] },
    window: { addEventListener() {} }, navigator: {}, location: { origin: "https://example.invalid", search, hash: "" },
    history: { replaceState: (_a, _b, path) => links.push(path) }, fetch: fetcher,
    setTimeout: () => 0, setInterval: () => 0, clearTimeout() {}, clearInterval() {},
    pageTitle: agent => agent, createProductIcon, canRecord: () => false, connectionLabel: () => "",
    createAgentMark: doc => doc.createElement("span"),
    parsePairing: () => null, presentSheet: sheet => { dialog = sheet; dialog.open = true; },
    matchMedia: () => ({ matches: false }), newClientId: () => "synthetic-" + ++serial,
  };
  runInNewContext(script("api") + "\n" + script("app") + `
    renderStatus = renderProgress = scrollToBottom = toast = () => {};
    renderLog = () => gateApprovals(ui);
    showPairing = () => teardownChat();
    buildChat = () => {
      const el = tag => document.createElement(tag);
      ui = {
        page: el("div"), accessRetry: { hidden: true }, banner: el("div"), log: el("main"), spaceSelect: el("select"),
        shell: { setContext() {}, destroy() {} },
        cards: { refresh: () => api("/api/assistant/cards"), destroy() {} },
        composer: { input: el("textarea"), chips: el("div"), tools: el("div"), files: [],
          assignments: { setContext() {} }, setReadOnly(value) { this.readOnly = value; },
          refresh() {}, destroy() {}, hasDraft: () => false },
      };
    };
    globalThis.host = {
      start, openSettings, store, teardownChat, get view() { return ui; },
      decide, approvalState,
      send(text) { ui.composer.input.value = text; return submit(); },
      reconnect: () => live.reconnect(),
      action: () => chatRequest(ui, "/api/assistant/cards/plan/begin", { method: "POST", json: {} }),
    };
  `, env);
  const host = env.host;
  t.after(host.teardownChat);
  await host.start();
  await tick();
  streams[0].hello();
  await tick();
  return { host, root, streams, calls, writes, links, get dialog() { return dialog; },
    change(patch) { account = { ...account, ...patch }; } };
}

function verify(f, search = "") {
  const [first, ...later] = f.calls;
  assert.equal(first.url.pathname, "/api/session");
  assert.equal(first.url.search, search);
  for (const { url } of [...later, ...f.streams]) {
    assert.deepEqual(url.searchParams.getAll("space"), [space], url.pathname);
    assert.deepEqual(url.searchParams.getAll("page_context"), [page], url.pathname);
    assert.equal(url.searchParams.has("chat_generation"), false);
  }
  assert.equal(f.links.some(link => link.includes(page) || link.includes(generation)), false);
}

test("the whole page pins session, history, cards, preference, message, status and logout even after clearing the screen", async t => {
  for (const search of ["", "?space=" + space]) {
    const f = await setup(t, search);
    assert.ok(f.host.view.memory);
    await f.host.send("合成提问");
    const form = f.calls.find(call => call.url.pathname === "/api/messages").init.body;
    assert.deepEqual([...form.keys()], ["text", "client_id", "memory_version"]);
    assert.equal(form.get("memory_version"), "7");
    await f.host.action();
    await f.host.openSettings();
    const link = find(f.dialog, "a")[0].getAttribute("href");
    assert.match(link, /^\/workspace\?tab=devices/);
    assert.doesNotMatch(link, /page_context|chat_generation/);
    const logout = find(f.dialog, "button").find(button => button.className === "danger");
    await logout.listeners.get("click")();
    assert.equal(f.host.view, null);
    assert.deepEqual(f.writes, ["/api/messages", "/api/assistant/cards/plan/begin", "/api/logout"]);
    verify(f, search);
  }
});

test("the old tab cannot send to a second account or release an earlier page after signing in again", async t => {
  for (const patch of [{ principal_id: "peer", space_id: "peer-space" }, {}]) {
    const f = await setup(t);
    f.change({ ...patch, page_context: "c".repeat(32) });
    await f.host.send("不得转投的文字");
    await tick();
    assert.equal(f.host.view, null);
    assert.equal(f.host.store.turns.size, 0);
    assert.equal(f.host.store.pending.length, 0);
    assert.equal(f.streams[0].closed, true);
    assert.deepEqual(f.writes, []);
    assert.equal(f.calls.at(-1).url.pathname, "/api/messages", "a bound refusal clears immediately without a fallback login");
    assert.match(f.root.textContent, /重新连接/);
    assert.doesNotMatch(f.root.textContent, /不得转投|当前设备已退出/);
    verify(f);
    await find(f.root, "button")[0].listeners.get("click")();
    await tick();
    assert.equal(f.host.view.account.page_context, "c".repeat(32));
    assert.deepEqual(f.writes, []);
  }
});

test("the first hello on a reconnected stream clears references without replaying the last turn", async t => {
  const f = await setup(t);
  assert.equal(f.host.store.turns.get(43).memory_receipt.count, 1);
  f.change({ chat_generation: "d".repeat(32) });
  f.host.reconnect();
  assert.ok(f.host.view.memoryHeld);
  assert.equal(f.streams[1].url.searchParams.get("after"), "43");
  f.streams[1].hello();
  await tick();
  assert.equal(f.host.view.memoryHeld, null);
  assert.equal(f.host.store.turns.get(43).memory_receipt, undefined);
  assert.equal(f.host.view.account.chat_generation, "d".repeat(32));
  assert.deepEqual(f.writes, []);
  verify(f);
});

test("neither a copied query nor a joined-space notice can put API markers into browser history", async t => {
  const f = await setup(t, "?space=" + space + "&page_context=external&chat_generation=external&switch_to=peer&joined=owner");
  assert.ok(f.links.length > 0);
  for (const link of f.links) assert.doesNotMatch(link, /page_context|chat_generation|switch_to/);
  assert.equal(f.calls[0].url.search, "?space=" + space);
  assert.equal(f.calls[1].url.searchParams.get("page_context"), page);
});

test("a temporary disconnect preserves the approval input node and blocks answers and card actions", async t => {
  const f = await setup(t);
  const approval = { id: 1, status: "pending", inline: true, expires_at: Date.now() / 1000 + 300 };
  const turn = { approvals: [approval] };
  const buttons = [{ isConnected: true, disabled: false }, { isConnected: true, disabled: true }];
  f.host.view.log.querySelectorAll = selector => {
    assert.equal(selector, ".approval.pending button:enabled");
    return buttons.filter(button => !button.disabled);
  };
  f.host.store.setApprovals([approval]);
  const signature = f.host.approvalState(turn);
  f.host.reconnect();
  assert.ok(f.host.view.memoryHeld);
  assert.equal(f.host.approvalState(turn), signature, "a new cache signature would discard the typed answer");
  assert.deepEqual(buttons.map(button => button.disabled), [true, true]);
  await f.host.decide(approval, "approve", { querySelectorAll: () => [] }, "尚未发送");
  await assert.rejects(f.host.action(), { name: "AbortError" });
  assert.deepEqual(f.writes, []);
  f.streams[1].hello();
  await tick();
  assert.equal(f.host.view.memoryHeld, null);
  assert.deepEqual(buttons.map(button => button.disabled), [false, true]);
  assert.deepEqual(f.writes, []);
});
