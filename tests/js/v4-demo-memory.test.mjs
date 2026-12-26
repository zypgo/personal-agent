import assert from "node:assert/strict";
import { test } from "node:test";
import { FakeElement, FakeText, elements, find, toHtml } from "./fake_dom.mjs";
import { createChatMemory } from "../../src/personal_agent/channels/web/static/chat-memory.js";
import { api, invalidateRequests } from "../../src/personal_agent/channels/web/static/api.js";

const base = "/api/v3/memory";
const ref = { id: "a".repeat(32), generation: 2, revision: 7, line_start: 2, line_end: 3 };
const current = { status: "current", reason: "phrase", ...ref };
const past = status => ({ status, reason: "terms" });
const rec = (...items) => ({ count: items.length, items });
const account = () => ({
  space: "my-space", epoch: 2, me: {
    page_context: "b".repeat(32), chat_generation: "c".repeat(32),
    space_id: "my-space", role: "owner", principal: { id: "mine", authz_version: 4, is_admin: false },
    spaces: [{ id: "my-space", owner_id: "mine", kind: "personal" }],
  },
});
const message = (id = 3) => ({ id, direction: "in", kind: "message", channel: "web",
  text: "周报按产品线整理", meta: { principal_id: "mine", client_request_id: "synthetic" } });
const reply = (count = 2, id = 4) => ({ ...message(id), direction: "out", text: "已按产品线整理周报",
  meta: { final_response: true, run_id: "run" }, memory_receipt: { count } });
const defer = () => { let resolve; const promise = new Promise(yes => { resolve = yes; }); return { promise, resolve }; };
const byClass = (root, name) => elements(root).filter(node => node.className.split(" ").includes(name));

class Control extends FakeElement {
  constructor(doc, tag) {
    super(tag);
    this.ownerDocument = doc;
    this.dataset = {};
    this.value = "";
    this.hidden = this.disabled = this.checked = false;
    this.style = { setProperty() {}, removeProperty() {} };
  }
  append(...nodes) { super.append(...nodes); for (const child of this.children) child.parentElement = this; }
  insertBefore(node, reference) {
    node.parentElement = this;
    this.children.splice(reference ? this.children.indexOf(reference) : this.children.length, 0, node);
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parentElement = null;
    this.children = [];
    this.append(...nodes);
  }
  contains(node) { return this === node || elements(this).includes(node) || node?.parentElement === this; }
  get isConnected() { return this.ownerDocument.body.contains(this); }
  getClientRects() { return this.isConnected && !this.hidden ? [{}] : []; }
  getBoundingClientRect() { return this.ownerDocument.geometry?.(this) ?? { top: 0, bottom: 0 }; }
  remove() {
    if (this.parentElement) this.parentElement.children = this.parentElement.children.filter(node => node !== this);
    this.parentElement = null;
  }
  removeAttribute(name) { this.attrs.delete(name); }
  focus() { this.ownerDocument.activeElement = this; }
  scrollIntoView() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
  fire(name, extra = {}) {
    return this.listeners.get(name)?.({ target: this, preventDefault() {}, stopPropagation() {}, ...extra });
  }
  click() { return this.fire("click"); }
  querySelectorAll(sel) {
    return sel.split(",").flatMap(part => {
      const tag = part.trim();
      return tag.startsWith(".") ? byClass(this, tag.slice(1)) : find(this, tag);
    });
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

function fixture({ lang = "zh-CN", context = account(), answer, loadDialog } = {}) {
  const doc = {
    documentElement: { lang }, defaultView: { confirm: () => true },
    createElement: tag => new Control(doc, tag), createElementNS: (_, tag) => new Control(doc, tag),
    createTextNode: text => new FakeText(text), getSelection: () => doc.selection,
  };
  doc.body = doc.createElement("body");
  const log = doc.createElement("main");
  log.scrollTop = 0;
  doc.body.append(log);
  doc.querySelector = sel => sel === "dialog.memory-dialog[open]" ?
    find(doc.body, "dialog").find(panel => panel.open) : doc.body.querySelector(sel);
  const rows = new Map(), calls = [], notices = [], lost = [], targets = [], opens = [], seeds = [];
  let imports = 0, options, clears = 0;
  const manager = createChatMemory({
    document: doc, log, getContext: () => context, lookup: id => rows.get(id),
    locate: node => targets.push(node), notice: text => notices.push(text),
    onAccessLost: status => lost.push(status),
    fetcher: async (url, init) => {
      const body = init.body ? JSON.parse(init.body) : null;
      const actual = new URL(url, "https://example.invalid");
      calls.push({ url: actual.pathname, body, init, params: [...actual.searchParams] });
      const data = await (answer ? answer(body, init) : body ? rec(current, past("removed")) : { enabled: true, version: 1 });
      return data instanceof Response ? data : Response.json(data);
    },
    loadDialog: loadDialog ?? (async () => {
      imports++;
      return { createMemoryDialog: callbacks => {
        options = callbacks;
        return {
          open(item, opener) { opens.push({ item, opener }); },
          create(seed, opener) { seeds.push({ seed, opener }); },
          clear() { clears++; }, hasDraft: () => seeds.length > 0, isWriting: () => false,
        };
      } };
    }),
  });
  if (manager) doc.body.append(manager.control);
  function mount(turn) {
    const [node, body, line, actions] = ["article", "div", "div", "div"].map(tag => doc.createElement(tag));
    body.append(turn.text);
    node.append(body, line);
    line.append(actions);
    log.append(node);
    rows.set(turn.id, { node, turn });
    manager.decorate(turn, line, actions, body);
    return { node, body, actions, line, save: byClass(actions, "save-memory")[0], receipt: byClass(line, "memory-receipt")[0] };
  }
  return { doc, log, manager, mount, context, rows, calls, notices, lost, targets, opens, seeds,
    get imports() { return imports; }, get options() { return options; }, get clears() { return clears; } };
}

test("personal owner only, status before controls, no dialog import or body prefetch", async () => {
  for (const change of [
    s => { s.me.role = "member"; }, s => { s.me.spaces[0].kind = "project"; },
    s => { s.me.spaces[0].owner_id = "other"; }, s => { s.me.space_id = "other"; },
    s => { delete s.me.page_context; }, s => { s.me.chat_generation = 1; },
  ]) {
    const context = account();
    change(context);
    const f = fixture({ context });
    assert.equal(f.manager, null);
    assert.equal(f.calls.length, 0);
  }
  const f = fixture();
  assert.equal(f.manager.control.hidden, true);
  assert.equal(await f.manager.load(), true);
  assert.equal(f.manager.control.hidden, false);
  f.mount(reply());
  assert.equal(f.imports, 0);
  assert.deepEqual(f.calls.map(c => [c.url, c.body, c.init.cache]), [[base, null, "no-store"]]);
  assert.deepEqual(f.calls[0].params, [["space", "my-space"], ["page_context", f.context.me.page_context]]);
  f.manager.clear();
  assert.equal(f.manager.control.isConnected, false);
});

test("single skip survives editing, resets on consumption, and disabled and older servers stay quiet", async () => {
  const f = fixture();
  await f.manager.load();
  const [input] = find(f.manager.control, "input");
  assert.equal(input.type, "checkbox");
  assert.match(f.manager.control.textContent, /本次不自动查找/);
  input.checked = true;
  f.manager.setEligible(false);
  assert.equal(f.manager.control.hidden, true);
  f.manager.setEligible(true);
  assert.equal(f.manager.takeSkip(), true);
  assert.equal(f.manager.takeSkip(), false);
  f.manager.restoreSkip(true);
  assert.equal(f.manager.takeSkip(), true);
  assert.equal(f.calls.length, 1);
  for (const result of [{ enabled: false, version: 2 }, { enabled: "true", version: 1 },
    { enabled: true, version: -1 }, { enabled: true, version: 1, extra: "hidden" }, new Response("", { status: 404 })]) {
    const other = fixture({ answer: () => result });
    const available = await other.manager.load();
    assert.equal(other.manager.control.hidden, true);
    assert.equal(other.manager.takeSkip(), false);
    assert.equal(available, result.enabled === false);
    other.manager.clear();
  }
  f.manager.clear();
});

test("receipts need delivered final Web messages and verified counts", async () => {
  const f = fixture();
  await f.manager.load();
  for (const turn of [message(), reply(true), reply(4), reply(0), reply("2"), reply(1, -1),
    { ...reply(), direction: "in" }, { ...reply(), channel: "telegram" },
    { ...reply(), kind: "approval_request" }, { ...reply(), meta: { final_response: false } },
    { ...reply(), memory_receipt: { count: 2, text: "hidden" } },
    { ...reply(), meta: { final_response: true, principal_id: "other" } }]) {
    assert.equal(f.mount(turn).receipt, undefined);
  }
  assert.ok(f.mount(reply()).receipt);
  assert.equal(f.calls.length, 1);
});

test("the current item opens its exact reference, past items explain the state without navigation", async () => {
  for (const [status, label] of [["updated", "已更新"], ["paused", "已停用"], ["expired", "已过期"],
    ["removed", "已删除"], ["unavailable", "不可用"]]) {
    const f = fixture({ answer: body => body ? rec(current, past(status)) : { enabled: false, version: 0 } });
    await f.manager.load();
    const { receipt, line } = f.mount(reply());
    assert.equal(receipt.getAttribute("aria-expanded"), "false");
    await receipt.click();
    assert.equal(receipt.getAttribute("aria-expanded"), "true");
    assert.deepEqual(f.calls.map(c => [c.url, c.body]), [[base, null], [base + "/query", { action: "receipt", turn_id: 4 }]]);
    assert.deepEqual(f.calls[1].params, [["space", "my-space"], ["page_context", f.context.me.page_context]]);
    assert.equal(f.imports, 0);
    assert.ok(line.textContent.includes(label));
    assert.match(line.textContent, /原文匹配.*2–3/);
    assert.doesNotMatch(toHtml(line), /aaaaaaa|generation|revision|turn_id/);
    const links = byClass(line, "memory-open");
    assert.equal(links.length, 1);
    await links[0].click();
    assert.equal(f.imports, 1);
    assert.deepEqual(f.opens, [{ item: ref, opener: links[0] }]);
    f.options.onChange();
    assert.equal(receipt.getAttribute("aria-expanded"), "false");
    assert.equal(byClass(line, "memory-open").length, 0);
    await links[0].click();
    assert.equal(f.opens.length, 1);
    await receipt.click();
    assert.equal(f.calls.length, 3);
    await line.fire("keydown", { key: "Escape" });
    assert.equal(f.doc.activeElement, receipt);
    assert.equal(receipt.getAttribute("aria-expanded"), "false");
    f.manager.clear();
  }
});

test("cross-message selection, borrowed text and mixed or oversized messages cannot silently become drafts", async () => {
  const f = fixture();
  await f.manager.load();
  for (const turn of [{ ...message(), channel: "telegram" }, { ...message(), text: "/new" },
    { ...message(), meta: { principal_id: "other" } }, { ...message(), meta: { principal_id: "mine", voice: true } },
    { ...reply(), meta: { final_response: true, forwarded: true } }, { ...message(), approvals: [{}] }]) {
    assert.equal(f.mount(turn).save, undefined);
  }
  const { save, body } = f.mount(message());
  const other = f.mount(reply());
  f.doc.selection = { isCollapsed: false, anchorNode: body, focusNode: other.body, toString: () => "borrowed" };
  await save.click();
  assert.equal(f.seeds.length, 0);
  f.doc.selection = { isCollapsed: false, anchorNode: body, focusNode: body, toString: () => "产品线" };
  await save.click();
  assert.equal(f.manager.hasDraft(), true);
  assert.deepEqual(f.seeds, [{ seed: { text: "产品线", source: { turn_id: 3 } }, opener: save }]);
  assert.equal(f.calls.length, 1);
  f.doc.selection = null;
  await f.mount({ ...message(8), text: "中".repeat(22000) }).save.click();
  assert.equal(f.seeds.length, 1);
  assert.equal(f.notices.length, 2);
});

test("source checks the selected account, generation, loaded message and visible node again on click", async () => {
  const f = fixture();
  await f.manager.load();
  const original = f.mount(message());
  await f.mount(reply()).save.click();
  assert.equal(f.options.canOpenSource("3"), false);
  assert.equal(f.options.canOpenSource(3), true);
  assert.equal(f.options.onSource(3), true);
  assert.deepEqual(f.targets, [original.node]);
  original.node.hidden = true;
  assert.equal(f.options.onSource(3), false);
  original.node.hidden = false;
  const previous = f.context.me.chat_generation;
  f.context.me.chat_generation = "d".repeat(32);
  assert.equal(f.options.canOpenSource(3), false);
  assert.equal(f.options.onSource(3), false);
  f.context.me.chat_generation = previous;
  f.context.epoch++;
  assert.equal(f.options.onSource(3), false);
  f.context.epoch--;
  original.node.remove();
  assert.equal(f.options.onSource(3), false);
  f.rows.delete(3);
  assert.equal(f.options.onSource(3), false);
  assert.equal(f.calls.length, 1);
  f.manager.clear();
  assert.equal(f.clears, 1);
  assert.equal(f.options.onSource(4), false);
});

test("receipt validation never renders partial rows or stale server text", async () => {
  const bad = patch => rec({ ...current, ...patch }, past("expired"));
  for (const result of [rec(current), bad({ id: "../private" }), bad({ generation: true }),
    bad({ revision: 0 }), bad({ line_start: 4 }), bad({ line_end: 65537 }), bad({ reason: "private" }),
    bad({ status: "paused" }), bad({ text: "private" }), rec(current, past("private")),
    new Response("private", { status: 404 }), new Response("private", { status: 500 })]) {
    const f = fixture({ answer: body => body ? result : { enabled: true, version: 0 } });
    await f.manager.load();
    const { line, receipt } = f.mount(reply());
    await receipt.click();
    assert.equal(byClass(line, "memory-open").length, 0);
    assert.doesNotMatch(line.textContent, /private|原文匹配/);
    assert.match(line.textContent, /无法核对|已失效/);
    assert.equal(f.imports, 0);
    f.manager.clear();
  }
});

async function receiptAtBottom({ top = 52, bottom = 396, height = 44, below = 40.5, answer } = {}) {
  const f = fixture({ answer });
  await f.manager.load();
  const { line, receipt, node } = f.mount(reply());
  f.log.scrollTop = 300;
  f.doc.geometry = el => {
    if (el === f.log) return { top, bottom };
    const position = bottom + below - (f.log.scrollTop - 300);
    const index = byClass(line, "memory-match").indexOf(el);
    const end = position + (el === receipt ? -height - 5 : index * height);
    return { top: end - height, bottom: end };
  };
  receipt.focus();
  return { ...f, line, receipt, node, top, bottom };
}

test("explicit receipt expansion reveals the first action by the smallest local scroll without moving focus", async () => {
  for (const size of [
    {}, // 320 × 568, first row 40.5 CSS pixels below the log.
    { top: 48, bottom: 178, height: 44 }, // landscape
    { top: 84, bottom: 362, height: 83, below: 77 }, // larger text
    { below: -22 }, // already visible
  ]) {
    const f = await receiptAtBottom(size);
    f.doc.defaultView.matchMedia = () => ({ matches: true });
    await f.receipt.click();
    const row = byClass(f.line, "memory-open")[0];
    assert.ok(row.getBoundingClientRect().bottom <= f.bottom);
    assert.ok(f.receipt.getBoundingClientRect().top >= f.top);
    assert.equal(f.doc.activeElement, f.receipt);
    const overflow = Math.max(0, size.below ?? 40.5);
    assert.ok(f.log.scrollTop >= 300 + overflow && f.log.scrollTop <= 300 + overflow + 8);
    if (!overflow) assert.equal(f.log.scrollTop, 300);
    f.line.fire("keydown", { key: "Escape" });
    assert.equal(f.receipt.getAttribute("aria-expanded"), "false");
    assert.equal(f.doc.activeElement, f.receipt);
  }
});

test("a longer reply list keeps the first action above a floating jump control", async () => {
  const f = await receiptAtBottom();
  f.log.clientHeight = f.bottom - f.top;
  f.log.scrollHeight = 810;
  f.doc.defaultView.getComputedStyle = () => ({ scrollPaddingBottom: "64px" });
  await f.receipt.click();
  assert.ok(byClass(f.line, "memory-open")[0].getBoundingClientRect().bottom <= f.bottom - 64);
  assert.ok(f.receipt.getBoundingClientRect().top >= f.top);
  assert.equal(f.doc.activeElement, f.receipt);
});

test("a past match followed by a current one leaves both in reach when there is room", async () => {
  const f = await receiptAtBottom({ answer: body => body ? rec(past("removed"), current) : { enabled: true, version: 0 } });
  await f.receipt.click();
  assert.ok(byClass(f.line, "memory-open")[0].getBoundingClientRect().bottom <= f.bottom);
  assert.ok(f.receipt.getBoundingClientRect().top >= f.top);
});

test("a delayed receipt never moves a reader who scrolled, changed focus or switched away", async () => {
  for (const mode of ["scroll", "focus", "panel", "hide", "close", "offline", "new-page", "new-chat"]) {
    const gate = defer();
    const f = await receiptAtBottom({ answer: body => body ? gate.promise : { enabled: true, version: 0 } });
    const loading = f.receipt.click();
    await Promise.resolve();
    if (mode === "scroll") f.log.scrollTop -= 12;
    if (mode === "focus") f.manager.control.focus();
    if (mode === "panel") f.node.checkVisibility = () => false;
    if (mode === "hide") f.doc.hidden = true;
    if (mode === "close") await f.receipt.click();
    if (mode === "offline") f.manager.disconnected();
    if (mode === "new-page") f.context.me.page_context = "d".repeat(32);
    if (mode === "new-chat") f.context.me.chat_generation = "d".repeat(32);
    const before = f.log.scrollTop, focus = f.doc.activeElement;
    gate.resolve(rec(current, past("updated")));
    await loading;
    assert.equal(f.log.scrollTop, before);
    assert.equal(f.doc.activeElement, focus);
    if (["panel", "close", "offline", "new-page", "new-chat"].includes(mode)) {
      assert.equal(byClass(f.line, "memory-open").length, 0);
      assert.equal(f.receipt.getAttribute("aria-expanded"), "false");
    }
  }
});

test("a collapsed, replaced or revoked receipt ignores even a late response", async () => {
  for (const mode of ["collapse", "replace", "revoke", "space"]) {
    const wait = defer();
    const f = fixture({ answer: body => body ? wait.promise : { enabled: true, version: 0 } });
    await f.manager.load();
    const { line, receipt } = f.mount(reply());
    const pending = receipt.click();
    await Promise.resolve();
    if (mode === "collapse") await receipt.click();
    const replacement = mode === "replace" ? f.mount(reply(2, 5)).receipt.click() : null;
    if (mode === "revoke") f.manager.clear();
    if (mode === "space") f.context.space = "other";
    wait.resolve(rec(current, past("expired")));
    await Promise.all([pending, replacement]);
    assert.equal(byClass(line, "memory-open").length, 0);
    if (mode !== "space") assert.equal(f.calls[1].init.signal.aborted, true);
  }
});

test("401 and 403 immediately revoke access, aborted imports and stale openers cannot create a draft", async () => {
  for (const status of [401, 403]) {
    const f = fixture({ answer: body => body ? new Response("private", { status }) : { enabled: true, version: 0 } });
    await f.manager.load();
    const { receipt } = f.mount(reply());
    await receipt.click();
    assert.deepEqual(f.lost, [status]);
    assert.equal(f.manager.control.isConnected, false);
    assert.equal(receipt.getAttribute("aria-expanded"), "false");
  }
  const wait = defer();
  const f = fixture({ loadDialog: () => wait.promise });
  await f.manager.load();
  const { save } = f.mount(message());
  const pending = save.click();
  await Promise.resolve();
  f.manager.clear();
  wait.resolve({ createMemoryDialog: () => assert.fail("revoked") });
  await pending;
  assert.deepEqual(f.notices, []);
});

const realDialog = () => import("../../src/personal_agent/channels/web/static/memory.js");
test("the receipt POST cannot cancel a concurrent conversation read", async t => {
  const gate = defer();
  t.mock.method(globalThis, "fetch", () => gate.promise);
  t.after(invalidateRequests);
  const reading = api("/api/history");
  const f = fixture();
  await f.manager.load();
  await f.mount(reply()).receipt.click();
  assert.equal(f.calls[1].init.method, "POST");
  assert.deepEqual(f.calls[1].params, [["space", "my-space"], ["page_context", f.context.me.page_context]]);
  f.manager.clear();
  gate.resolve(Response.json({ turns: [] }));
  assert.deepEqual(await reading, { turns: [] });
});
const created = body => ({
  id: "b".repeat(32), generation: 1, revision: 1, updated_at: 11, can_edit: true,
  title: body.title, text: body.text, paused: false, expired: false,
  source: body.source ? { kind: "chat", turn_id: body.source.turn_id } : { kind: "manual" },
});

test("the real dialog holds a late write behind revalidation, with no automatic resubmission", async () => {
  const gate = defer();
  const f = fixture({ loadDialog: realDialog, answer: body => body ? gate.promise : { enabled: true, version: 3 } });
  await f.manager.load();
  const { save } = f.mount(message());
  await save.click();
  const form = f.doc.querySelector(".mem-editor");
  assert.ok(form);
  assert.equal(find(form, "textarea")[0].value, "周报按产品线整理");
  find(form, "input")[0].value = "口径";
  assert.equal(f.calls.length, 1);
  const sending = form.fire("submit");
  assert.equal(f.manager.isWriting(), true);
  assert.equal(f.calls.length, 2);
  const write = f.calls[1];
  assert.equal(write.url, base + "/write");
  assert.deepEqual(write.body.source, { turn_id: 3 });
  f.manager.disconnected();
  assert.equal(f.doc.querySelector(".mem-editor"), null);
  gate.resolve(created(write.body));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.manager.isWriting(), true);
  assert.equal(f.doc.querySelector(".mem-text"), null);
  assert.equal(f.manager.resume(), true);
  await sending;
  assert.equal(f.manager.isWriting(), false);
  assert.equal(f.calls.filter(c => c.body?.action === "create").length, 1);
  assert.doesNotMatch(f.doc.body.textContent, /回到原消息/);
  assert.deepEqual(f.notices, []);
  f.manager.clear();
});

test("while disconnected the real dialog can discard a draft explicitly, and revocation always clears it", async () => {
  for (const revoked of [false, true]) {
    const f = fixture({ loadDialog: realDialog });
    await f.manager.load();
    await f.mount(message()).save.click();
    const form = f.doc.querySelector(".mem-editor");
    const field = find(form, "textarea")[0];
    f.manager.disconnected();
    assert.equal(f.manager.hasDraft(), true);
    assert.equal(f.doc.querySelector(".mem-editor"), null);
    if (revoked) {
      f.context.me.principal.authz_version++;
      assert.equal(f.manager.resume(), false);
      f.manager.clear();
    } else {
      const close = find(f.doc.body, "button").find(b => b.getAttribute("aria-label") === "关闭");
      f.doc.defaultView.confirm = () => false;
      await close.click();
      assert.ok(f.doc.querySelector("dialog"));
      f.doc.defaultView.confirm = () => true;
      await close.click();
    }
    assert.equal(f.doc.querySelector("dialog"), null);
    assert.equal(field.value, "");
    assert.equal(f.calls.length, 1);
    f.manager.clear();
  }
});

test("the four chat languages describe the receipt and its state without echoing response text", async () => {
  for (const [lang, expected] of [["zh-CN", /条记忆.*已删除/], ["zh-TW", /條記憶.*已刪除/],
    ["en", /memories included.*Deleted/], ["ja", /今回の記憶.*削除済み/]]) {
    const f = fixture({ lang });
    await f.manager.load();
    const row = f.mount(reply());
    await row.receipt.click();
    assert.match(row.line.textContent, expected);
    assert.ok(row.save.getAttribute("aria-label"));
    assert.ok(find(f.manager.control, "input")[0].getAttribute("aria-label"));
    f.manager.clear();
  }
});

test("a reset unlinks a real draft and requires a distinct save-as action and an explicit new submit", async () => {
  const f = fixture({ loadDialog: realDialog, answer: body => body ? created(body) : { enabled: true, version: 0 } });
  await f.manager.load();
  await f.mount(message()).save.click();
  const previous = f.doc.querySelector(".mem-editor");
  find(previous, "input")[0].value = "合成周报";
  find(previous, "textarea")[0].value = "我的改稿";
  f.manager.disconnected();
  f.manager.disconnected({ invalidated: true });
  assert.ok(f.manager.hasDraft());
  assert.equal(f.doc.querySelector(".mem-editor"), null);
  assert.equal(f.manager.resume(), true);
  assert.equal(f.doc.querySelector(".mem-editor"), null);
  await previous.fire("submit");
  assert.equal(f.calls.length, 1);
  const saveAs = find(f.doc.body, "button").find(b => b.textContent === "另存为新记忆");
  await saveAs.click();
  const next = f.doc.querySelector(".mem-editor");
  assert.notEqual(next, previous);
  assert.equal(find(next, "input")[0].value, "合成周报");
  assert.equal(find(next, "textarea")[0].value, "我的改稿");
  assert.equal(f.calls.length, 1);
  await next.fire("submit");
  assert.equal(f.calls.length, 2);
  assert.equal(f.calls[1].body.action, "create");
  assert.equal(Object.hasOwn(f.calls[1].body, "source"), false);
  assert.doesNotMatch(f.doc.body.textContent, /回到原消息/);
  f.manager.clear();
});

test("a receipt gone on the server loses its entry and cannot be reopened by an old click", async () => {
  const f = fixture({ answer: body => body ? new Response("", { status: 404 }) : { enabled: true, version: 1 } });
  await f.manager.load();
  const turn = reply();
  const { receipt } = f.mount(turn);
  await receipt.click();
  assert.equal(receipt.isConnected, false);
  await receipt.click();
  assert.equal(f.mount(turn).receipt, undefined);
  assert.equal(f.calls.length, 2);
  f.manager.clear();
});
