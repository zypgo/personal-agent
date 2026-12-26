import assert from "node:assert/strict";
import { test } from "node:test";
import { FakeElement, FakeText, elements, find, toHtml } from "./fake_dom.mjs";
import { createMemoryUI, createMemoryDialog } from "../../src/personal_agent/channels/web/static/memory.js";
import { boundAPI } from "../../src/personal_agent/channels/web/static/api.js";
import { RequestScope } from "../../src/personal_agent/channels/web/static/query.js";
import { createChatMemory } from "../../src/personal_agent/channels/web/static/chat-memory.js";
import * as shell from "../../src/personal_agent/channels/web/static/product-shell.js";

function context() {
  const space = "personal-fixture";
  return {
    space, epoch: 0,
    me: {
      space_id: space, role: "owner", page_context: "1".repeat(32), chat_generation: "2".repeat(32),
      principal: { id: "fixture", authz_version: 1, is_admin: false },
      spaces: [{ id: space, kind: "personal", owner_id: "fixture" }],
    },
  };
}

const base = "/api/v3/memory";
function boundPath(path, state) {
  return boundAPI(path, state.space, state.me.page_context);
}
function checkPath(path, state) {
  const url = new URL(path, "https://test.invalid");
  assert.match(url.pathname, /^\/api\/v3\/memory(?:\/query|\/write)?$/);
  assert.deepEqual([...url.searchParams.keys()].sort(), ["page_context", "space"]);
  assert.equal(url.searchParams.get("space"), state.space);
  assert.equal(url.searchParams.get("page_context"), state.me.page_context);
  assert.equal(url.hash, "");
  return url.pathname;
}
const pref = { enabled: false, version: 0 };
const ref = { id: "a".repeat(32), generation: 1, revision: 7 };
const span = { line_start: 2, line_end: 3 };
const item = {
  ...ref, title: "周报口径", paused: false, expired: false, updated_at: 101,
  source: { kind: "chat", turn_id: 42 },
};
const note = { ...item, text: "每周五\n按地区\n整理周报\n", can_edit: true };
const list = (items = [item], extra = {}) => ({ items, next_cursor: null, partial: false, ...extra });
function answer(body) {
  if (!body) return pref;
  if (body.action === "list") return list();
  if (body.action === "open") return note;
  throw new Error("unexpected operation");
}
function denied(status, error) {
  return Object.assign(new Error("private diagnostics"), { status, data: { error, detail: "secret details" } });
}
function pending() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

class Control extends FakeElement {
  constructor(doc, tag) {
    super(tag);
    this.ownerDocument = doc;
    this.value = "";
    this.scrollTop = 0;
    this.dataset = {};
    this.style = { setProperty() {}, removeProperty() {} };
  }
  get isConnected() { return this.ownerDocument.body.contains(this); }
  getClientRects() { return this.isConnected && !this.hidden ? [{}] : []; }
  contains(node) { return this === node || elements(this).includes(node); }
  append(...nodes) {
    super.append(...nodes);
    for (const child of this.children) child.parentNode = this;
  }
  remove() { this.parentNode?.replaceChildren(...this.parentNode.children.filter(child => child !== this)); }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parentNode = null;
    this.children = [];
    this.append(...nodes);
  }
  querySelectorAll(selectors) {
    return selectors.split(",").flatMap(name => {
      const selector = name.trim();
      if (selector.startsWith(".")) return elements(this).filter(node => node.className.split(" ").includes(selector.slice(1)));
      return find(this, selector);
    });
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  removeAttribute(key) { this.attrs.delete(key); }
  focus() { this.ownerDocument.activeElement = this; }
  showModal() { this.open = true; }
  close() {
    this.open = false;
    this.ownerDocument.activeElement = this.ownerDocument.body;
    this.fire("close");
  }
  fire(name = "click", extra = {}) {
    return this.listeners.get(name)?.({ target: this, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, ...extra });
  }
  scrollIntoView(options) { this.scrolled = options; }
}
function fixture({ chat = false, lang = "zh-CN", reply = answer, approve = () => true, ...hooks } = {}) {
  const state = context(), calls = [], confirmations = [], changed = [];
  const doc = {
    documentElement: { lang }, defaultView: { scrollY: 0, scrollTo({ top }) { this.scrollY = top; } },
    createElement: tag => new Control(doc, tag), createElementNS: (_, tag) => new Control(doc, tag),
    createTextNode: text => new FakeText(text),
  };
  const root = doc.createElement("div"), opener = doc.createElement("button");
  doc.body = doc.createElement("body");
  doc.body.append(root, opener);
  opener.focus();
  const options = {
    document: doc, getContext: () => state,
    api: async (path, options = {}) => {
      calls.push({ path, ...options });
      return reply(options.body, path, options);
    },
    confirm(...args) { confirmations.push(args); return approve(...args); },
    onChange(...args) { changed.push(args); },
    ...hooks,
  };
  const ui = chat ? createMemoryDialog(options) : createMemoryUI({ ...options, root });
  const get = selector => doc.body.querySelector(selector);
  const byName = label => find(doc.body, "button").find(node =>
    node.getAttribute("aria-label") === label || node.textContent === label);
  function click(label) {
    const control = byName(label);
    assert.ok(control, "missing control " + label + " in " + doc.body.textContent);
    assert.ok(!control.disabled, "disabled " + label);
    return control.fire();
  }
  const submit = () => get(".mem-editor").fire("submit");
  const writes = () => calls.filter(call => call.path === base + "/write");
  const open = async () => {
    if (chat) return ui.open({ ...ref, ...span }, opener);
    await ui.load();
    return get(".mem-row").fire();
  };
  return { state, doc, root, opener, ui, open, calls, writes, click, get, byName, submit, changed, confirmations,
    text: () => doc.body.textContent, latest: () => calls.at(-1).body };
}

// Access, scope and cleanup / 身份、作用域与退出清理
test("memory belongs to the selected personal owner, including non-admins", () => {
  assert.equal(shell.canManageMemory(context()), true);
  assert.equal(shell.canManageMemory(null), false);
  for (const change of [
    s => { s.me = null; }, s => { s.me.spaces = []; }, s => { s.me.role = "member"; },
    s => { s.me.space_id = "elsewhere"; }, s => { s.space = "elsewhere"; },
    s => { s.me.spaces[0].kind = "project"; }, s => { delete s.me.spaces[0].owner_id; },
    s => { s.me.spaces[0].owner_id = "someone"; s.me.principal.is_admin = true; },
    s => { s.me.spaces.push({ ...s.me.spaces[0] }); },
    s => { s.me.spaces[0].owner_id = s.me.principal.id = ""; },
    s => { s.me.space_id = s.me.spaces[0].id = s.space = ""; },
  ]) {
    const state = context();
    change(state);
    assert.equal(shell.canManageMemory(state), false);
  }
});

test("personal memory requires both opaque markers before loading private data", async () => {
  for (const name of ["page_context", "chat_generation"]) {
    for (const marker of [undefined, null, 0, false, "", "A".repeat(32), "a".repeat(31), "0".repeat(33),
      "x".repeat(32), "a".repeat(32) + "\n", ["0".repeat(32)]]) {
      const f = fixture();
      if (marker === undefined) delete f.state.me[name];
      else f.state.me[name] = marker;
      assert.equal(shell.canManageMemory(f.state), false);
      await f.ui.load();
      assert.equal(f.calls.length, 0);
      assert.equal(f.text(), "");
      assert.equal(createChatMemory({ document: f.doc, getContext: () => f.state }), null);
    }
  }
});

test("same-owner re-login revokes both old workbench controls and pending dialog writes", async () => {
  const f = fixture();
  await f.ui.load();
  const row = f.get(".mem-row");
  const create = f.ui.commands()[0];
  f.state.me.page_context = "c".repeat(32);
  await row.fire();
  await create.run();
  await f.ui.load();
  assert.equal(f.calls.length, 2);
  assert.equal(f.text(), "");
  const gate = pending();
  const g = fixture({ chat: true, reply: () => gate.promise });
  await g.ui.create({ text: "私有草稿", title: "更换会话" }, g.opener);
  const draft = g.get("textarea");
  const save = g.submit();
  g.state.me.page_context = "d".repeat(32);
  gate.resolve({ ...note, text: "私有草稿", title: "更换会话", source: { kind: "manual" } });
  await save;
  assert.equal(g.text(), "");
  assert.equal(draft.value, "");
  assert.equal(g.changed.length, 0);
  assert.equal(g.writes().length, 1);
  assert.equal(g.ui.create({ title: "过时的新建入口", text: "旧标签" }, g.opener), false);
});

test("a changed generation during reconnection keeps the draft without the old target", async () => {
  for (const suspended of [true, false]) {
    const f = fixture({ chat: true });
    await f.open();
    await f.click("更正");
    f.get("textarea").value = "仅保留我的改稿";
    const form = f.get(".mem-editor");
    if (suspended) f.ui.suspend();
    f.state.me.chat_generation = "d".repeat(32);
    if (suspended) assert.equal(f.ui.resume(), true);
    await form.fire("submit");
    assert.equal(f.writes().length, 0);
    assert.equal(f.byName("核对原记忆"), undefined);
    assert.match(f.text(), /仅保留我的改稿/);
    assert.ok(f.byName("另存为新记忆"));
    assert.doesNotMatch(f.text(), /按地区|周报口径/);
  }
});

test("unauthorized hosts mount nothing and an old detached row cannot open a new session", async () => {
  for (const chat of [false, true]) {
    const f = fixture({ chat });
    f.state.me.role = "viewer";
    if (chat) {
      await f.open();
      await f.ui.create({ text: "草稿" }, f.opener);
    } else {
      await f.ui.load();
      assert.deepEqual(f.ui.commands(), []);
    }
    assert.equal(f.calls.length, 0);
    assert.equal(f.text(), "");
  }
  const f = fixture();
  await f.ui.load();
  const row = f.get(".mem-row"), commands = f.ui.commands();
  f.ui.clear();
  f.ui.clear();
  await f.ui.load();
  await row.fire();
  for (const command of commands) await command.run();
  assert.equal(f.calls.length, 4);
  assert.equal(f.get(".mem-editor"), null);
  f.state.me.principal.authz_version++;
  await f.get(".mem-row").fire();
  assert.equal(f.text(), "");
  assert.equal(f.calls.length, 4);
});

test("read-only DOM nodes and old actions are disarmed when a host unmounts the panel", async () => {
  const f = fixture();
  await f.ui.load();
  const row = f.get(".mem-row");
  f.root.remove();
  await row.fire();
  assert.equal(f.calls.length, 2);
  assert.equal(f.root.textContent, "");
});

test("401 or 403 from any private request clears the whole view without rendering error details", async () => {
  for (const status of [401, 403]) {
    for (const stage of ["preference", "list", "open", "pause"]) {
      const f = fixture({ reply: body => {
        if ((body?.action || "preference") === stage) throw denied(status, "forbidden");
        return answer(body);
      } });
      await f.ui.load();
      if (f.get(".mem-row")) await f.get(".mem-row").fire();
      if (f.byName("停用推荐")) await f.click("停用推荐");
      assert.equal(f.text(), "");
      assert.equal(f.ui.hasDraft(), false);
      assert.deepEqual(f.ui.commands(), []);
    }
  }
});

test("an obsolete confirmation and a late response cannot revive a cleared conversation", async () => {
  const approval = pending();
  const f = fixture({ chat: true, approve: () => approval.promise });
  await f.open();
  const remove = f.click("删除记忆");
  assert.equal(f.ui.isWriting(), true);
  f.state.epoch++;
  approval.resolve(true);
  await remove;
  assert.equal(f.writes().length, 0);
  assert.equal(f.text(), "");
  const read = pending();
  const g = fixture({ chat: true, reply: () => read.promise });
  const opening = g.open();
  g.ui.clear();
  assert.equal(g.calls[0].signal.aborted, true);
  await g.ui.create({ title: "新页面", text: "新稿" }, g.opener);
  read.resolve(note);
  await opening;
  assert.equal(g.get("textarea").value, "新稿");
  assert.doesNotMatch(g.text(), /按地区/);
});

test("the actual RequestScope sends scoped, no-store JSON and an incomplete write is never automatically replayed", async () => {
  const traffic = [];
  const scope = new RequestScope({
    resolve: path => boundPath(path, context()),
    fetcher: async (url, request) => {
      const body = request.body && JSON.parse(request.body);
      traffic.push({ url, request, body });
      if (body?.action === "delete") return new Response("{", { headers: { "Content-Type": "application/json" } });
      return Response.json(answer(body));
    },
  });
  scope.setContext("personal-fixture");
  try {
    const f = fixture({ api: (path, { method, body, signal }) => scope.request(path, { method, json: body, signal }) });
    await f.ui.load();
    f.get("input").value = "不写入URL的合成词";
    await f.get(".mem-search").fire("submit");
    await f.get(".mem-row").fire();
    await f.click("删除记忆");
    assert.match(f.text(), /未确认/);
    await f.click("重读核对");
    assert.deepEqual(traffic.map(({ body }) => body?.action), [undefined,"list","list","open","delete","list","open"]);
    assert.equal(traffic[2].body.query, "不写入URL的合成词");
    for (const { url, request, body } of traffic) {
      checkPath(url, f.state);
      assert.equal(request.credentials, "same-origin");
      assert.equal(request.cache, "no-store");
      assert.equal(request.headers["X-PA"], "1");
      assert.equal(request.method, body ? "POST" : "GET");
      if (body) assert.equal(request.headers["Content-Type"], "application/json");
    }
    assert.deepEqual(scope.activity, { pending: 0, cached: 0 });
  } finally { scope.dispose(); }
});

// Workbench navigation, keyboard and copy / 工作台导航、键盘与四语
test("workbench stays passive until authorized, loads preferences before the list, then opens only the selected version", async () => {
  const f = fixture();
  assert.deepEqual(f.calls, []);
  await f.ui.load();
  assert.deepEqual(f.calls.map(c => [c.path, c.method]), [[base,"GET"],[base + "/query","POST"]]);
  assert.equal(f.latest().action, "list");
  assert.equal(f.latest().limit, 20);
  assert.equal(f.latest().query, "");
  assert.equal(f.latest().cursor, null);
  assert.match(f.text(), /周报口径/);
  assert.doesNotMatch(f.text(), /按地区/);
  assert.equal(f.ui.focusSearch(), true);
  assert.equal(f.doc.activeElement.type, "search");
  const row = f.get(".mem-row");
  f.doc.defaultView.scrollY = 430;
  await row.fire();
  assert.deepEqual(f.latest(), { action: "open", ...ref });
  assert.match(f.text(), /按地区/);
  await f.click("返回");
  assert.equal(f.doc.activeElement, row);
  assert.equal(f.doc.defaultView.scrollY, 430);
  assert.equal(f.calls.length, 3);
  assert.doesNotMatch(f.text(), /按地区/);
  assert.deepEqual(f.writes(), []);
});

test("the first preference and list request cannot be cancelled by premature new or search actions", async () => {
  const first = pending(), second = pending();
  const f = fixture({ reply: b => !b ? first.promise : b.action === "list" ? second.promise : answer(b) });
  const loaded = f.ui.load();
  const add = f.byName("新建记忆");
  assert.equal(add.disabled, true);
  assert.deepEqual(f.ui.commands(), []);
  await add.fire();
  await f.get(".mem-search").fire("submit");
  assert.equal(f.calls.length, 1);
  first.resolve(pref);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.calls.length, 2);
  assert.equal(add.disabled, true);
  second.resolve(list());
  await loaded;
  assert.equal(add.disabled, false);
  assert.ok(f.get(".mem-row"));
  const create = f.ui.commands().find(c => c.id === "memory-new");
  await f.get(".mem-row").fire();
  assert.equal(await create.run(), false);
  assert.equal(f.text().includes("按地区"), true);
});

test("all four locales retain action names, opt-in disclosure and deletion scope", async () => {
  for (const [lang, save, search, enabled, edit, remove, model, history] of [
    ["zh-CN","新建记忆","搜索记忆","自动查找","更正","删除记忆",/对话模型/,/历史版本/],
    ["zh-TW","新增記憶","搜尋記憶","自動查找","更正","刪除記憶",/對話模型/,/歷史版本/],
    ["en","New memory","Search memories","Auto lookup","Correct","Delete memory",/chat model/,/earlier versions/],
    ["ja","メモリを作成","メモリを検索","自動検索","訂正","メモリを削除",/対話モデル/,/変更履歴/],
  ]) {
    const f = fixture({ lang, approve: () => false });
    await f.ui.load();
    assert.equal(f.get(".memory-panel").lang, lang);
    assert.ok(f.byName(save));
    assert.equal(f.get("input").getAttribute("aria-label"), search);
    assert.equal(f.ui.commands().find(command => command.id === "memory-new").label, save);
    await f.click(enabled);
    assert.match(f.confirmations[0][0], model);
    await f.get(".mem-row").fire();
    assert.ok(f.byName(edit));
    await f.click(remove);
    assert.match(f.confirmations[1][0], history);
    assert.equal(f.writes().length, 0);
    for (const btn of find(f.root, "button")) assert.ok(btn.textContent || btn.getAttribute("aria-label"));
  }
});

test("IME and modifier keys do not leave the editor and Escape exits a single layer", async () => {
  const f = fixture();
  await f.open();
  await f.click("更正");
  const panel = f.get(".memory-panel");
  for (const extra of [{ isComposing: true }, { keyCode: 229 }, { ctrlKey: true }, { defaultPrevented: true }]) {
    await panel.fire("keydown", { key: "Escape", ...extra });
    assert.ok(f.get(".mem-editor"));
  }
  await panel.fire("keydown", { key: "Escape" });
  assert.equal(f.get(".mem-editor"), null);
  assert.match(f.text(), /按地区/);
  await panel.fire("keydown", { key: "Escape" });
  assert.equal(f.doc.activeElement, f.get(".mem-row"));
  assert.equal(f.calls.length, 3);
});

test("Escape closes one range, editor and detail at a time, and returns to the exact selected lines", async () => {
  for (const chat of [false, true]) {
    const f = fixture({ chat });
    await f.open();
    const panel = f.get(chat ? "dialog" : ".memory-panel");
    await f.click("更正");
    const choose = f.byName(chat ? "第 2–3 行" : "第 1–3 行");
    await choose.fire();
    await panel.fire("keydown", { key: "Escape" });
    assert.equal(choose.getAttribute("aria-expanded"), "false");
    assert.ok(f.doc.activeElement === choose);
    assert.ok(f.get(".mem-editor"));
    await panel.fire("keydown", { key: "Escape" });
    assert.equal(f.get(".mem-editor"), null);
    assert.equal(f.get(".mem-text").textContent, note.text);
    if (chat) assert.equal(f.get("mark").textContent, "按地区\n整理周报");
    await panel.fire("keydown", { key: "Escape" });
    assert.ok(f.doc.activeElement === (chat ? f.opener : f.get(".mem-row")));
    assert.equal(f.writes().length, 0);
  }
});

test("deleting the middle, last and only remaining record restores focus to a visible neighbor or search", async () => {
  const records = ["a", "b", "c"].map((letter, i) => ({ ...item, id: letter.repeat(32), title: "条目 " + i }));
  const f = fixture({ reply(body) {
    if (!body) return pref;
    if (body.action === "list") return list(records);
    if (body.action === "open") return { ...note, ...records.find(entry => entry.id === body.id) };
    if (body.action === "delete") return { ...ref, id: body.id, status: "removed" };
    assert.fail("unexpected operation");
  } });
  await f.ui.load();
  const input = f.get("input"), directory = f.get(".mem-directory");
  for (const [index, next] of [[1,"条目 2"], [1,"条目 0"], [0,null]]) {
    const rows = directory.querySelectorAll(".mem-row");
    directory.scrollTop = 80;
    await rows[index].fire();
    await f.click("删除记忆");
    assert.equal(directory.scrollTop, 80);
    assert.equal(f.doc.activeElement.isConnected, true);
    if (next) assert.ok(f.doc.activeElement.textContent.startsWith(next));
    else assert.ok(f.doc.activeElement === input);
    assert.equal(f.doc.activeElement.scrolled.block, "nearest");
  }
  assert.equal(f.writes().length, 3);
  assert.equal(f.calls.length, 8);
});

test("draft survives a declined exit or refresh but access loss clears all fields and invalidates commands", async () => {
  const f = fixture({ approve: () => false });
  await f.ui.load();
  await f.click("新建记忆");
  const form = f.get(".mem-editor");
  const input = form.querySelector("input"), text = f.get("textarea");
  input.value = "个人标题";
  text.value = "草稿片段";
  const back = f.ui.commands().find(command => command.id === "memory-back");
  await back.run();
  await f.ui.load();
  assert.equal(f.get("textarea").value, "草稿片段");
  assert.equal(f.calls.length, 2);
  f.state.epoch++;
  await back.run();
  assert.equal(input.value, "");
  assert.equal(text.value, "");
  assert.equal(f.ui.hasDraft(), false);
  assert.equal(f.text(), "");
  await form.fire("submit");
  assert.equal(f.writes().length, 0);
});

// Layout and visual viewport reductions are separate from user scrolling and pinch zoom.
// 用实拍原始边界模拟视口缩短，单独覆盖主动滚动、缩放和移焦。
async function shortEditor({ chat = false, visual = true } = {}) {
  const f = fixture({ chat }), win = f.doc.defaultView;
  const frames = new Map(), calls = [];
  const events = target => {
    const listeners = new Map();
    target.addEventListener = (name, fn) => {
      if (!listeners.has(name)) listeners.set(name, new Set());
      listeners.get(name).add(fn);
    };
    target.removeEventListener = (name, fn) => listeners.get(name)?.delete(fn);
    target.fire = name => { for (const fn of listeners.get(name) || []) fn({ type: name }); };
    target.count = name => listeners.get(name)?.size || 0;
    return target;
  };
  events(win);
  let id = 0;
  win.requestAnimationFrame = fn => { frames.set(++id, fn); return id; };
  win.cancelAnimationFrame = id => frames.delete(id);
  win.innerHeight = 844;
  win.getComputedStyle = () => ({ scrollMarginTop: "68px", scrollMarginBottom: "20px" });
  const viewport = events({ height: 844, offsetTop: 0, scale: 1 });
  if (visual) win.visualViewport = viewport;
  await f.open();
  await f.click("更正");
  const field = f.get("textarea"), button = f.byName("确认更正"), pane = f.get(".mem-detail");
  const rect = (top, bottom) => ({ top, bottom, height: bottom - top });
  const geometry = { top: 428.71875, bottom: 605.0625, submit: 661.0625 };
  pane.getBoundingClientRect = () => rect(68, viewport.height);
  field.getBoundingClientRect = () => rect(geometry.top, geometry.bottom);
  button.getBoundingClientRect = () => rect(geometry.submit - 44, geometry.submit);
  for (const target of [field, button]) target.scrollIntoView = options => {
    calls.push({ target: target === field ? "field" : "button", ...options });
  };
  function shrink(height, visualOnly = false) {
    if (!visualOnly) win.innerHeight = height;
    viewport.height = height;
    if (!visualOnly) win.fire("resize");
    viewport.fire("resize");
  }
  function flush() {
    for (const [id, go] of [...frames]) { frames.delete(id); go(); }
  }
  return { f, win, viewport, frames, calls, field, button, pane, geometry, shrink, flush };
}

test("a shorter viewport reveals the focused correction and, only when both fit, its submit button", async () => {
  for (const [chat, visual, height, target] of [[false,true,445,"button"], [false,false,445,"button"],
    [true,true,445,"button"], [false,true,285,"field"]]) {
    const { f, shrink, flush, field, calls, win, viewport } = await shortEditor({ chat, visual });
    const count = f.calls.length;
    field.value = "还在输入";
    shrink(height, visual && !chat);
    flush();
    assert.deepEqual(calls.map(c => c.target), [target]);
    assert.equal(calls[0].block, "nearest");
    assert.equal(calls[0].behavior, "instant");
    assert.ok(f.doc.activeElement === field);
    assert.equal(field.value, "还在输入");
    assert.equal(f.calls.length, count);
    assert.equal(f.writes().length, 0);
    f.ui.clear();
    assert.equal(win.count("resize") + viewport.count("resize"), 0);
  }
});

test("reflow never follows scroll, zoom, discarded editors, a changed focus or an obsolete identity", async () => {
  for (const step of ["scroll", "zoom", "pan", "offset", "grow", "same", "focus", "field", "page", "changed", "closed", "hidden", "visible"]) {
    const { f, shrink, flush, calls, win, viewport, button, pane, frames, geometry } = await shortEditor();
    if (step === "visible") Object.assign(geometry, { top: 102, bottom: 290 });
    if (step === "zoom") viewport.scale = 2;
    if (step === "scroll") { win.fire("scroll"); viewport.fire("scroll"); }
    else shrink(step === "same" ? 844 : 445);
    if (step === "focus") button.focus();
    if (step === "pan") viewport.scale = 2;
    if (step === "offset") viewport.offsetTop = 33;
    if (step === "hidden") f.doc.hidden = true;
    if (step === "grow") shrink(844);
    if (step === "field") pane.scrollTop += 42;
    if (step === "page") win.scrollY += 20;
    if (step === "changed") f.state.epoch++;
    if (step === "closed") f.ui.clear();
    flush();
    assert.deepEqual(calls, [], step);
    assert.equal(frames.size, 0);
    assert.equal(f.writes().length, 0);
  }
});

test("a height change reveals only the active title or line selector, without chasing the lower actions", async () => {
  for (const kind of ["title", "line"]) {
    const { f, shrink, flush, calls } = await shortEditor();
    if (kind === "title") {
      await f.click("取消");
      await f.click("新建记忆");
    } else await f.click("第 1–3 行");
    const input = f.doc.activeElement;
    assert.equal(input.tagName, "INPUT");
    input.getBoundingClientRect = () => ({ top: 423, bottom: 467, height: 44 });
    input.scrolled = null;
    shrink(445);
    flush();
    assert.equal(input.scrolled?.block, "nearest");
    assert.deepEqual(calls, []);
    assert.ok(f.doc.activeElement === input);
    assert.equal(f.writes().length, 0);
  }
});

// Search, pagination and preferences / 搜索、分页和偏好
test("search is deliberate, bounded by code points, and only its JSON body contains the query", async () => {
  const hit = { ...span, excerpt: "<script>fake</script> 按地区", reason: "terms" };
  const f = fixture({ reply(body) {
    if (body?.action === "list" && body.query) {
      if (!body.cursor) return list([], { next_cursor: "page-two", partial: true });
      return list([{ ...item, hit }]);
    }
    return answer(body);
  } });
  await f.ui.load();
  const input = f.get("input"), form = f.get(".mem-search");
  input.value = "😊".repeat(257);
  await form.fire("submit");
  assert.equal(f.calls.length, 2);
  assert.match(f.text(), /256/);
  input.value = "😊".repeat(256);
  await form.fire("submit", { isComposing: true });
  assert.equal(f.calls.length, 2);
  await form.fire("submit");
  assert.deepEqual(f.latest(), { action: "list", cursor: null, query: input.value, include_paused: false, limit: 20 });
  assert.match(f.text(), /仅显示部分结果/);
  assert.doesNotMatch(f.text(), /未找到/);
  await f.click("加载更多");
  assert.equal(f.latest().cursor, "page-two");
  assert.match(f.text(), /关键词匹配/);
  assert.doesNotMatch(f.text(), /仅显示部分结果/);
  assert.match(toHtml(f.root), /&lt;script&gt;fake/);
  assert.equal(f.get("script"), null);
  const row = f.get(".mem-row");
  await row.fire();
  assert.equal(f.get("mark").textContent, "按地区\n整理周报");
  await f.click("返回");
  assert.equal(f.doc.activeElement, row);
  assert.equal(input.value.length, 512);
  assert.ok(f.calls.every(call => [base, base + "/query"].includes(call.path)));
  await f.click("含已停用");
  assert.equal(f.latest().include_paused, true);
  await f.click("清除搜索");
  assert.equal(f.latest().query, "");
  assert.equal(f.latest().include_paused, false);
});

test("a repeated cursor ends pagination and a late search result cannot overwrite newer results", async () => {
  const delayed = pending();
  const f = fixture({ reply(body) {
    if (body?.query === "older") return delayed.promise;
    if (body?.query === "loop") return list([], { next_cursor: "cycle", partial: true });
    return answer(body);
  } });
  await f.ui.load();
  const input = f.get("input"), form = f.get(".mem-search");
  input.value = "older";
  const older = form.fire("submit");
  const signal = f.calls.at(-1).signal;
  input.value = "loop";
  await form.fire("submit");
  assert.equal(signal.aborted, true);
  delayed.resolve(list([{ ...item, title: "old secret" }]));
  await older;
  await f.click("加载更多");
  assert.equal(f.byName("加载更多"), undefined);
  assert.match(f.text(), /列表已变化/);
  assert.doesNotMatch(f.text(), /old secret/);
  assert.equal(f.calls.length, 5);
});

test("when pagination is invalidated, drop prior excerpts and controls immediately, but keep a temporary failure distinct", async () => {
  for (const scenario of ["conflict", "outdated", "repeat", "duplicate", "offline"]) {
    const hit = { ...span, excerpt: "旧页片段", reason: "phrase" };
    const f = fixture({ reply(body) {
      if (body?.action !== "list" || !body.query) return answer(body);
      if (!body.cursor) return list([{ ...item, hit }], { next_cursor: "second", partial: true });
      if (scenario === "offline") throw new TypeError("offline");
      if (scenario === "conflict") throw denied(409, "conflict");
      if (scenario === "outdated") throw denied(404, "not_found");
      if (scenario === "repeat") return list([], { next_cursor: "second", partial: true });
      return list([{ ...item, revision: 8 }]);
    } });
    await f.ui.load();
    const input = f.get("input");
    input.value = "周报";
    await f.get(".mem-search").fire("submit");
    const old = f.get(".mem-row");
    assert.match(f.text(), /旧页片段/);
    await f.click("加载更多");
    await old.fire();
    assert.equal(f.calls.length, 4);
    assert.equal(f.byName("加载更多"), undefined);
    assert.equal(input.value, "周报");
    if (scenario === "offline") assert.match(f.text(), /暂时无法读取.*旧页片段/);
    else {
      assert.match(f.text(), /列表已变化/);
      assert.doesNotMatch(f.text(), /旧页片段|周报口径|未找到相关记忆|仅显示部分/);
      assert.equal(Boolean(f.get(".mem-row")), false);
      assert.ok(f.doc.activeElement === f.byName("重新读取"));
    }
    await f.click("重新读取");
    assert.equal(f.calls.length, 5);
    assert.equal(f.latest().cursor, null);
    assert.equal(f.latest().query, "周报");
  }
});

test("a changed hit and its cursor vanish together; refresh is explicit, with no stale excerpt or empty claim", async () => {
  const hit = { ...span, excerpt: "旧搜索摘要", reason: "phrase" };
  let corrected = false;
  const f = fixture({ reply(body) {
    if (body?.action === "list" && body.query) {
      assert.equal(body.cursor, null);
      return corrected ? list([]) : list([{ ...item, hit }], { next_cursor: "stale-position", partial: true });
    }
    if (body?.action === "correct") {
      corrected = true;
      return { ...note, revision: 8, text: "每周五\n按产品线\n" };
    }
    return answer(body);
  } });
  await f.ui.load();
  const input = f.get("input");
  input.value = "按地区";
  await f.get(".mem-search").fire("submit");
  assert.match(f.text(), /旧搜索摘要/);
  const more = f.byName("加载更多");
  const old = f.get(".mem-row");
  await old.fire();
  await f.click("更正");
  f.get("textarea").value = "按产品线";
  await f.submit();
  await f.click("返回");
  await more.fire();
  await old.fire();
  assert.equal(f.calls.length, 5);
  assert.doesNotMatch(f.text(), /旧搜索摘要|加载更多|未找到|周报口径/);
  assert.ok(f.doc.activeElement === input);
  assert.equal(input.value, "按地区");
  await f.click("重新读取");
  assert.equal(f.calls.length, 6);
  assert.match(f.text(), /未找到相关记忆/);
});

test("an outdated detail, missing deletion receipt or wrong reference removes the stale selectable copy", async () => {
  for (const stage of ["changed", "outdated", "uncertain"]) {
    const f = fixture({ reply(body) {
      if (body?.action === "open" && stage === "changed") return { ...note, revision: 8 };
      if (body?.action === "open" && stage === "outdated") throw denied(404, "not_found");
      if (body?.action === "delete") return { ...ref, status: "removed", revision: 8 };
      return answer(body);
    } });
    await f.ui.load();
    const row = f.get(".mem-row");
    await row.fire();
    if (stage === "uncertain") await f.click("删除记忆");
    assert.equal(f.get(".mem-directory").textContent.includes("周报口径"), false);
    assert.equal(f.text().includes("按地区"), false);
    assert.equal(f.text().includes("已删除这篇记忆"), false);
    await row.fire();
    assert.equal(f.calls.length, stage === "uncertain" ? 4 : 3);
  }
});

test("invalid metadata, duplicate references and untrusted excerpt markup never enable a read", async () => {
  for (const bad of [
    list([item, item]), list([{ ...item, paused: "false" }]), list([{ ...item, generation: Number.MAX_SAFE_INTEGER + 1 }]),
    list([{ ...item, hit: { ...span, reason: "sound", excerpt: "<img src=evil>" } }]),
    list([{ ...item, hit: { ...span, reason: "terms", excerpt: "e".repeat(241) } }]),
    list([item], { next_cursor: "c".repeat(513) }), list([item], { partial: 1 }),
  ]) {
    const f = fixture({ reply: b => b ? bad : pref });
    await f.ui.load();
    assert.equal(f.get(".mem-row"), null);
    assert.equal(f.get("img"), null);
    assert.equal(f.calls.length, 2);
    assert.doesNotMatch(f.text(), /周报口径/);
  }
});

test("opting in requires explicit consent with the old version and changing it never opens a note", async () => {
  let allow = false;
  const f = fixture({
    approve: () => allow,
    reply: b => b?.action === "preference" ? { enabled: b.enabled, version: b.version + 1 } : answer(b),
  });
  await f.ui.load();
  const initial = f.get(".mem-switch");
  assert.equal(initial.getAttribute("aria-checked"), "false");
  assert.equal(initial.getAttribute("role"), "switch");
  await initial.fire();
  assert.match(f.confirmations[0][0], /片段.*发给.*对话模型/);
  assert.equal(f.writes().length, 0);
  allow = true;
  await initial.fire();
  assert.deepEqual(f.latest(), { action: "preference", enabled: true, version: 0 });
  assert.equal(f.get(".mem-switch").getAttribute("aria-checked"), "true");
  await initial.fire();
  await f.click("自动查找");
  assert.deepEqual(f.latest(), { action: "preference", enabled: false, version: 1 });
  assert.equal(f.writes().length, 2);
  assert.equal(f.calls.length, 4);
  assert.match(f.text(), /仍保留/);
});

test("an unavailable preference does not block manual reading and cannot be guessed from a bad response", async () => {
  for (const settings of [{ enabled: "true", version: 1 }, { enabled: true, version: false }, {}, null]) {
    const f = fixture({ reply: b => b ? answer(b) : settings });
    await f.open();
    assert.equal(f.get(".mem-switch"), null);
    assert.ok(f.byName("重读查找设置"));
    assert.match(f.text(), /按地区/);
    assert.equal(f.writes().length, 0);
  }
});

test("an unconfirmed preference can only be re-read, not toggled again blindly", async () => {
  let reads = 0;
  const f = fixture({ reply(b) {
    if (!b) return ++reads === 1 ? pref : { enabled: true, version: 1 };
    if (b.action === "preference") throw denied(500, "unconfirmed");
    return answer(b);
  } });
  await f.ui.load();
  const toggle = f.get(".mem-switch");
  await toggle.fire();
  await toggle.fire();
  assert.match(f.text(), /未确认/);
  assert.equal(f.get(".mem-switch"), null);
  await f.click("重读查找设置");
  assert.equal(f.get(".mem-switch").getAttribute("aria-checked"), "true");
  assert.equal(f.writes().length, 1);
  assert.equal(reads, 2);
});

// Versioned edits, conflicts and receipts / 按版本更正、冲突与回执
test("expired and uneditable notes can be read manually but never offer an invalid recommendation or correction", async () => {
  const f = fixture({ reply: b => b?.action === "open" ? { ...note, expired: true, paused: true, can_edit: false } : answer(b) });
  await f.open();
  assert.match(f.text(), /已过期/);
  assert.match(f.text(), /只读/);
  for (const label of ["更正","停用推荐","恢复推荐"]) assert.equal(f.byName(label), undefined);
  assert.equal(f.get(".mem-text").textContent, note.text);
});

test("edit exactly the requested lines, preserving blank lines, final LF and Unicode line separators", async () => {
  for (const [text, expected, updated] of [
    ["甲\n\n乙\u2028丙\n", "\n乙\u2028丙", "甲\n丁\n"],
    ["甲\n乙\n\n", "乙\n", "甲\n丁\n"],
    ["甲\n乙 \n 丙", "乙 \n 丙", "甲\n丁"],
    ["甲\n乙\n丙\n乙\n丙\n", "乙\n丙", "甲\n丁\n乙\n丙\n"],
  ]) {
    const f = fixture({ chat: true, reply: b => b.action === "correct" ?
      { ...note, revision: 8, text: updated } : { ...note, text } });
    await f.open();
    await f.click("更正");
    assert.equal(f.get("textarea").value, expected);
    f.get("textarea").value = "丁";
    await f.submit();
    assert.deepEqual(f.latest(), { action: "correct", ...ref, ...span, expected, replacement: "丁" });
    assert.equal(f.get(".mem-text").textContent, updated);
    assert.equal(f.changed.length, 1);
    assert.equal(f.ui.hasDraft(), false);
    assert.equal(f.writes().length, 1);
  }
});

test("correction boundaries must be chosen explicitly and confirmation protects unsaved edits", async () => {
  let allow = false;
  const f = fixture({ reply: b => b?.action === "correct" ? { ...note, text: "每周五\n按产品线\n整理周报\n", revision: 8 } : answer(b),
    approve: () => allow });
  await f.open();
  await f.click("更正");
  await f.click("第 1–3 行");
  const [start, end] = f.get(".mem-range").querySelectorAll("input");
  start.value = "0";
  await f.click("选取原文");
  assert.match(f.text(), /连续行/);
  start.value = end.value = "2";
  await f.click("选取原文");
  const input = f.get("textarea");
  assert.equal(input.value, "按地区");
  input.value = "按产品线";
  assert.equal(f.ui.hasDraft(), true);
  await f.submit();
  await f.click("取消");
  assert.equal(f.writes().length, 0);
  assert.equal(f.get("textarea").value, "按产品线");
  allow = true;
  await f.submit();
  assert.deepEqual(f.latest(), { ...ref, action: "correct", line_start: 2, line_end: 2, expected: "按地区", replacement: "按产品线" });
  assert.equal(f.get(".mem-text").textContent, "每周五\n按产品线\n整理周报\n");
  assert.equal(f.ui.hasDraft(), false);
  assert.equal(f.get(".mem-switch").disabled, false);
});

test("a conflict preserves the draft, compares the same ID only and requires a fresh review", async () => {
  const latest = { ...note, text: "按月交付\n", revision: 8 };
  const sameName = { ...item, id: "b".repeat(32), generation: 5 };
  const f = fixture({ chat: true, reply(body) {
    if (body.action === "correct" && body.revision === 7) throw denied(409, "conflict");
    if (body.action === "correct") return { ...latest, text: "按产品线\n", revision: 9 };
    if (body.action === "list") return list([sameName, { ...item, revision: 8 }]);
    if (body.revision === 8) return latest;
    return answer(body);
  } });
  await f.open();
  await f.click("更正");
  f.get("textarea").value = "按产品线";
  const oldForm = f.get(".mem-editor");
  await f.submit();
  assert.match(f.text(), /版本已变化/);
  assert.equal(f.get("textarea").readOnly, true);
  assert.equal(f.get("textarea").value, "按产品线");
  await oldForm.fire("submit");
  assert.equal(f.writes().length, 1);
  await f.click("重读核对");
  assert.deepEqual(f.latest(), { action: "open", ...ref, revision: 8 });
  assert.match(f.text(), /按月交付/);
  assert.equal(f.writes().length, 1);
  await f.click("基于新版更正");
  assert.equal(f.get("textarea").value, "按月交付");
  assert.match(f.text(), /按产品线/);
  assert.equal(f.ui.hasDraft(), true);
  await f.click("使用上次草稿");
  await oldForm.fire("submit");
  assert.equal(f.writes().length, 1);
  await f.submit();
  assert.deepEqual(f.latest(), { action: "correct", ...ref, revision: 8, line_start: 1, line_end: 1,
    expected: "按月交付", replacement: "按产品线" });
  assert.equal(f.writes().length, 2);
  assert.equal(f.get(".mem-text").textContent, "按产品线\n");
  assert.equal(f.ui.hasDraft(), false);
});

test("a multi-line conflict requires reselection before applying an earlier passage to the new revision", async () => {
  const fresh = { ...note, revision: 8, text: "开头\n  按地区\n\n本周\n  按地区\n" };
  const f = fixture({ chat: true, reply(body) {
    if (body.action === "correct" && body.revision === 7) throw denied(409, "conflict");
    if (body.action === "correct") return { ...fresh, revision: 9, text: "开头\n按产品线\n\n本周\n  按地区\n" };
    if (body.action === "list") return list([{ ...item, revision: 8 }]);
    return body.revision === 8 ? fresh : note;
  } });
  await f.open();
  await f.click("更正");
  f.get("textarea").value = "按产品线";
  await f.submit();
  await f.click("重读核对");
  await f.click("基于新版更正");
  assert.equal(f.byName("使用上次草稿").disabled, true);
  assert.equal(f.byName("确认更正").disabled, true);
  assert.equal(f.get("textarea").readOnly, true);
  const range = f.get(".mem-range");
  assert.equal(range.hidden, false);
  const [start, end] = range.querySelectorAll("input");
  assert.ok(f.doc.activeElement === start);
  await f.byName("使用上次草稿").fire();
  await f.submit();
  assert.equal(f.writes().length, 1);
  assert.equal(f.get("textarea").value, fresh.text.slice(0, -1), "the final LF stays outside the selection");
  start.value = end.value = "2";
  await f.click("选取原文");
  assert.equal(f.get("textarea").value, "  按地区");
  await f.click("使用上次草稿");
  assert.equal(f.get("textarea").value, "按产品线");
  assert.equal(f.writes().length, 1);
  await f.submit();
  assert.deepEqual(f.latest(), { action: "correct", ...ref, revision: 8, line_start: 2, line_end: 2,
    expected: "  按地区", replacement: "按产品线" });
  assert.equal(f.get(".mem-text").textContent, "开头\n按产品线\n\n本周\n  按地区\n");
  assert.equal(f.confirmations.length, 2);
});

test("unconfirmed corrections never replay or attach to a recreated entry", async () => {
  for (const result of [
    denied(500, "unconfirmed"), denied(502, "unavailable"), new TypeError("lost response"), null,
    { ...note, revision: 8, text: "unexpected response" }, { ...note, id: "c".repeat(32), revision: 8 },
    { ...note, revision: "8" }, { ...note, generation: true },
  ]) {
    const f = fixture({ chat: true, reply(b) {
      if (b.action === "list") return list([{ ...item, id: "d".repeat(32) }]);
      if (b.action !== "correct") return answer(b);
      if (result instanceof Error) throw result;
      return result;
    } });
    await f.open();
    await f.click("更正");
    f.get("textarea").value = "按产品线";
    await f.submit();
    assert.equal(f.get("textarea").value, "按产品线");
    assert.equal(f.get("textarea").readOnly, true);
    assert.match(f.text(), /写入结果未确认/);
    assert.doesNotMatch(f.text(), /private diagnostics|secret details|unexpected response/);
    await f.submit();
    await f.click("重读核对");
    assert.equal(f.latest().action, "list");
    assert.equal(f.byName("基于新版更正"), undefined);
    assert.equal(f.calls.length, 3);
    assert.equal(f.writes().length, 1);
    assert.equal(f.ui.hasDraft(), true);
  }
});

test("pause and resume both bind the active generation with no implicit enabling", async () => {
  const f = fixture({ reply(b) {
    if (b?.action !== "pause") return answer(b);
    return { ...note, paused: b.paused, generation: b.generation + 1 };
  } });
  await f.open();
  const old = f.byName("停用推荐");
  await old.fire();
  assert.deepEqual(f.latest(), { action: "pause", ...ref, paused: true });
  assert.ok(f.byName("恢复推荐"));
  assert.match(f.text(), /已停用/);
  await old.fire();
  await f.click("恢复推荐");
  assert.deepEqual(f.latest(), { action: "pause", ...ref, generation: 2, paused: false });
  assert.equal(f.writes().length, 2);
  assert.equal(f.get(".mem-switch").getAttribute("aria-checked"), "false");
  assert.equal(f.get(".mem-text").textContent, note.text);
});

test("delete is confirmed for the original target only and cancellation never writes", async () => {
  let yes = false;
  const f = fixture({ approve: () => yes, reply: b =>
    b?.action === "delete" ? { ...ref, status: "removed" } : answer(b) });
  await f.open();
  const button = f.byName("删除记忆");
  await button.fire();
  assert.equal(f.writes().length, 0);
  const [message, label, destructive] = f.confirmations[0];
  assert.match(message, /整篇.*对话.*历史版本.*副本/);
  assert.equal(label, "删除记忆");
  assert.equal(destructive, true);
  yes = true;
  await button.fire();
  assert.deepEqual(f.latest(), { action: "delete", ...ref, confirm: true });
  assert.match(f.text(), /已删除这篇记忆/);
  assert.doesNotMatch(f.text(), /周报口径|按地区/);
  assert.equal(f.get(".mem-row"), null);
  await button.fire();
  assert.equal(f.writes().length, 1);
});

test("the wrong deletion receipt cannot be replaced by a missing list item", async () => {
  for (const change of [{ revision: 8 }, { revision: "7" }, { generation: true }, { generation: 2 },
    { id: "b".repeat(32) }, { status: "removed?" }, { status: undefined }]) {
    const f = fixture({ chat: true, reply(b) {
      if (b.action === "delete") return { ...ref, status: "removed", ...change };
      if (b.action === "list") return list([]);
      return answer(b);
    } });
    await f.open();
    const remove = f.byName("删除记忆");
    await remove.fire();
    assert.doesNotMatch(f.text(), /已删除这篇记忆|按地区/);
    await remove.fire();
    await f.click("重读核对");
    assert.match(f.text(), /未确认/);
    assert.doesNotMatch(f.text(), /已删除这篇记忆/);
    assert.equal(f.latest().action, "list");
    assert.equal(f.writes().length, 1);
  }
});

test("an uncertain workbench write leaves only review and exit available, including through stale commands", async () => {
  const f = fixture({ reply(b) {
    if (b?.action === "pause") throw denied(500, "unconfirmed");
    return answer(b);
  } });
  await f.open();
  const create = f.ui.commands().find(c => c.id === "memory-new");
  await f.click("停用推荐");
  assert.equal(f.byName("新建记忆").disabled, true);
  assert.equal(f.ui.focusSearch(), false);
  assert.equal(await create.run(), false);
  await f.get(".mem-search").fire("submit");
  await f.byName("新建记忆").fire();
  assert.equal(f.calls.length, 4);
  assert.equal(f.writes().length, 1);
  await f.click("重读核对");
  assert.equal(f.latest().action, "open");
  assert.equal(f.writes().length, 1);
  await f.click("返回");
  assert.equal(f.byName("新建记忆").disabled, false);
  assert.equal(f.ui.focusSearch(), true);
  assert.equal(f.writes().length, 1);
});

test("code points and UTF-8 bytes are counted independently without silent truncation", async () => {
  const f = fixture({ reply: b => b?.action === "create" ? { ...note, title: b.title, text: b.text, source: { kind: "manual" } } : answer(b) });
  await f.ui.load();
  await f.ui.commands().find(command => command.id === "memory-new").run();
  const form = f.get(".mem-editor"), input = form.querySelector("input"), text = f.get("textarea");
  input.value = "😀".repeat(121);
  text.value = "test";
  await f.submit();
  assert.match(f.text(), /120/);
  input.value = "😀".repeat(120);
  text.value = "🌱".repeat(16384) + "a";
  await f.submit();
  assert.match(f.text(), /超过保存上限/);
  assert.equal(f.writes().length, 0);
  assert.equal(text.value.length, 32769);
  text.value = text.value.slice(0, -1);
  await f.submit();
  assert.equal(f.writes().length, 1);
  assert.equal(f.latest().title.length, 240);
  assert.equal(f.latest().text.length, 32768);
  assert.equal(Object.hasOwn(f.latest(), "source"), false);
});

test("a refusal unlocks the same draft but an uncertain creation permits only reading", async () => {
  for (const [code, reason, locked] of [[400,"invalid",false], [413,"too_large",false],
    [500,"unconfirmed",true], [0,"offline",true], [502,"unavailable",true]]) {
    const f = fixture({ chat: true, reply: b => {
      if (b.action !== "create") return answer(b);
      throw denied(code, reason);
    } });
    await f.ui.create({ title: "标题", text: "正文" }, f.opener);
    await f.submit();
    assert.equal(f.get("textarea").value, "正文");
    assert.equal(f.get("textarea").readOnly, locked);
    assert.equal(f.ui.hasDraft(), true);
    if (locked) {
      await f.submit();
      await f.click("重读核对");
      await f.get(".mem-row").fire();
      assert.equal(f.latest().action, "open");
      assert.equal(f.get(".mem-review").querySelector(".mem-text").textContent, note.text);
      assert.match(f.text(), /未确认/);
    }
    assert.doesNotMatch(f.text(), /secret details|private diagnostics/);
    assert.equal(f.writes().length, 1);
  }
});

test("exit, refresh and repeated submit during a write cannot discard or send a draft twice", async () => {
  const delayed = pending();
  const f = fixture({ chat: true, reply: () => delayed.promise });
  await f.ui.create({ title: "标题", text: "原稿" }, f.opener);
  const first = f.submit();
  assert.equal(f.ui.isWriting(), true);
  assert.equal(f.get("textarea").readOnly, true);
  await f.submit();
  await f.click("关闭");
  await f.get("dialog").fire("cancel");
  assert.equal(f.get("textarea").value, "原稿");
  assert.equal(f.writes().length, 1);
  delayed.resolve({ ...note, title: "标题", text: "原稿", source: { kind: "manual" } });
  await first;
  assert.equal(f.ui.isWriting(), false);
  assert.equal(f.ui.hasDraft(), false);
  assert.equal(f.get(".mem-text").textContent, "原稿");
});

// Chat history, sources and explicit saving / 聊天回执、来源与主动保存
test("real chat adapter, receipt, editor and source jump work together through in-memory HTTP", async () => {
  const f = fixture(), { doc } = f;
  const byId = new Map(), requests = [], notices = [];
  doc.defaultView.confirm = () => true;
  doc.querySelector = selector => selector === "dialog.memory-dialog[open]" && f.get("dialog")?.open ? f.get("dialog") : null;
  const manager = createChatMemory({
    document: doc, getContext: () => f.state, lookup: id => byId.get(id),
    resolve: path => boundPath(path, f.state),
    locate: node => node.focus(), notice: message => notices.push(message), onAccessLost: assert.fail,
    fetcher: async (path, init) => {
      const body = init.body && JSON.parse(init.body);
      requests.push({ path, body });
      if (!body) return Response.json({ enabled: true, version: 1 });
      if (body.action === "receipt") return Response.json({ count: 1, items: [{ status: "current", reason: "terms", ...ref, ...span }] });
      if (body.action === "open") return Response.json(note);
      if (body.action === "correct") return Response.json({ ...note, text: "每周五\n按产品线\n", revision: 8 });
      if (body.action === "create") return Response.json({ ...note, id: "b".repeat(32), text: body.text, title: body.title });
      return Response.json({ error: "invalid" }, { status: 400 });
    },
  });
  function add(turn) {
    const [node, body, actions, line] = ["article","div","div","div"].map(doc.createElement);
    node.append(body, actions, line);
    body.append(turn.text);
    doc.body.append(node);
    byId.set(turn.id, { node, turn });
    manager.decorate(turn, line, actions, body);
    return node;
  }
  try {
    await manager.load();
    const source = add({ id: 42, channel: "web", direction: "in", kind: "message", text: "按地区整理周报", meta: { principal_id: "fixture" } });
    add({ id: 43, channel: "web", direction: "out", kind: "message", text: "已整理", meta: { final_response: true }, memory_receipt: { count: 1 } });
    const trigger = f.get(".memory-receipt");
    assert.equal(requests.length, 1);
    await trigger.fire();
    const open = f.get(".memory-open");
    await open.fire();
    assert.deepEqual(requests.slice(1).map(r => r.body), [{ action: "receipt", turn_id: 43 }, { action: "open", ...ref }]);
    assert.equal(f.get("mark").textContent, "按地区\n整理周报");
    await f.click("回到原消息");
    assert.equal(f.doc.activeElement, source);
    assert.equal(f.get("dialog"), null);
    await open.fire();
    await f.click("更正");
    f.get("textarea").value = "按产品线";
    await f.submit();
    assert.equal(f.get(".memory-open"), null, "a changed version must invalidate receipt details");
    assert.equal(trigger.getAttribute("aria-expanded"), "false");
    assert.equal(f.get(".mem-text").textContent, "每周五\n按产品线\n");
    await f.click("关闭");
    assert.equal(doc.activeElement, trigger, "after an edit, focus the surviving receipt trigger");
    const save = source.querySelector(".save-memory");
    await save.fire();
    assert.equal(manager.hasDraft(), true);
    assert.equal(f.get("textarea").value, "按地区整理周报");
    assert.equal(requests.length, 5, "opening a draft does not save it");
    f.get(".mem-editor").querySelector("input").value = "新的口径";
    await f.submit();
    assert.equal(requests.at(-1).body.action, "create");
    assert.deepEqual(requests.at(-1).body.source, { turn_id: 42 });
    assert.equal(requests.length, 6);
    assert.deepEqual(requests.map(entry => checkPath(entry.path, f.state)), [
      base, base + "/query", base + "/query", base + "/query", base + "/write", base + "/write",
    ]);
    await f.click("关闭");
    assert.equal(doc.activeElement, save);
    assert.deepEqual(notices, []);
  } finally { manager.clear(); }
});

test("a chat receipt opens the exact reference in place and restores its invoking button", async () => {
  const f = fixture({ chat: true });
  await f.open();
  assert.equal(f.get("dialog").open, true);
  assert.deepEqual(f.latest(), { action: "open", ...ref });
  assert.equal(f.get("mark").textContent, "按地区\n整理周报");
  assert.equal(f.calls.length, 1);
  await f.click("关闭");
  assert.equal(f.get("dialog"), null);
  assert.equal(f.doc.activeElement, f.opener);
  assert.equal(f.text(), "");
});

test("bad references, invalid ranges and historical chat states do not disclose text", async () => {
  const invalid = [
    { id: "short" }, { id: "A".repeat(32) }, { revision: true }, { generation: 0 },
    { revision: Number.MAX_SAFE_INTEGER + 1 }, { line_start: 0 }, { line_end: false }, { line_end: 1 }, { line_end: 65537 },
    ...["removed","updated","expired","paused","unavailable"].map(status => ({ status })),
  ];
  const f = fixture({ chat: true });
  for (const change of invalid) await f.ui.open({ ...ref, ...span, ...change }, f.opener);
  assert.equal(f.calls.length, 0);
  assert.equal(f.text(), "");
  for (const override of [{ generation: 2 }, { revision: 8 }, { paused: true }, { expired: true },
    { id: "b".repeat(32) }, { text: "按地区" }, { can_edit: "yes" }, { source: { kind: "chat", turn_id: true } }]) {
    const g = fixture({ chat: true, reply: () => ({ ...note, ...override }) });
    await g.open();
    assert.doesNotMatch(g.text(), /按地区|周报口径/);
    assert.equal(g.byName("更正"), undefined);
    assert.equal(g.calls.length, 1);
  }
});

test("an uncertain chat source never opens another conversation and a changed source disappears", async () => {
  let available = true;
  const jumps = [];
  const f = fixture({ chat: true, canOpenSource: id => id === 42 && available, onSource: id => jumps.push(id) });
  await f.open();
  available = false;
  await f.click("回到原消息");
  assert.deepEqual(jumps, []);
  assert.equal(f.byName("回到原消息"), undefined);
  assert.equal(f.get("dialog").open, true);
  for (const ok of [false, true]) {
    const g = fixture({ chat: true, canOpenSource: () => true, onSource: id => {
      assert.equal(g.get("dialog").open, false, "the underlying conversation must be focusable");
      assert.equal(id, 42);
      return ok;
    } });
    await g.open();
    await g.click("回到原消息");
    assert.equal(Boolean(g.get("dialog")), !ok);
    assert.equal(g.byName("回到原消息"), undefined);
    assert.equal(g.calls.length, 1);
  }
});

test("a chat save is an editable draft and only the verified turn ID can be attached", async () => {
  const f = fixture({ chat: true, reply: b => ({ ...note, title: b.title, text: b.text }) });
  await f.ui.create({ text: " 原文中的片段  \n", source: { turn_id: 42, kind: "fake", who: "invented" } }, f.opener);
  assert.equal(f.calls.length, 0);
  assert.equal(f.get("textarea").value, " 原文中的片段  \n");
  assert.equal(f.ui.hasDraft(), true);
  f.get("input").value = "备忘";
  const form = f.get(".mem-editor");
  await f.submit();
  assert.equal(f.writes().length, 1);
  const { request_id, ...body } = f.latest();
  assert.match(request_id, /^[a-zA-Z0-9._-]{1,128}$/);
  assert.deepEqual(body, { action: "create", title: "备忘", text: " 原文中的片段  \n", source: { turn_id: 42 } });
  assert.equal(f.ui.hasDraft(), false);
  assert.deepEqual(f.changed, [[]]);
  await form.fire("submit");
  assert.equal(f.writes().length, 1);
});

test("edited chat text cannot inherit an unverifiable source, and a seed cannot be mutated into another turn", async () => {
  for (const modified of [true, false]) {
    const f = fixture({ chat: true, reply: b => ({ ...note, title: b.title, text: b.text, source: { kind: "manual" } }) });
    const seed = { title: "口径", text: "按地区", source: { turn_id: 42 } };
    await f.ui.create(seed, f.opener);
    seed.source.turn_id = 99;
    if (modified) f.get("textarea").value = "按产品线";
    await f.submit();
    assert.deepEqual(f.latest().source, modified ? undefined : { turn_id: 42 });
    assert.equal(f.writes().length, 1);
  }
});

// Disconnects and conversation resets / 暂时失联与会话换代
test("suspending a chat removes private nodes until the same owner is verified again", async () => {
  let approved = false;
  const f = fixture({ chat: true, approve: () => approved });
  await f.ui.create({ title: "模型笔记", text: "临时草稿" }, f.opener);
  const before = f.get("textarea"), form = f.get(".mem-editor");
  before.focus();
  assert.equal(f.ui.suspend(), true);
  f.state.me.role = "pending";
  assert.equal(f.get("dialog").open, true);
  assert.equal(f.doc.activeElement, f.byName("关闭"));
  assert.equal(f.get("textarea"), null);
  assert.equal(before.isConnected, false);
  assert.doesNotMatch(f.text(), /模型笔记|临时草稿/);
  assert.match(f.text(), /核对/);
  assert.equal(f.ui.hasDraft(), true);
  await form.fire("submit");
  await f.click("关闭");
  assert.equal(f.confirmations.length, 1);
  assert.equal(f.ui.hasDraft(), true);
  assert.equal(f.ui.create({ text: "不能顶替" }, f.opener), false);
  f.state.me.role = "owner";
  assert.equal(f.ui.resume(), true);
  assert.equal(f.get("textarea"), before);
  assert.equal(f.doc.activeElement, before);
  assert.equal(before.value, "临时草稿");
  assert.equal(f.calls.length, 0);
  approved = true;
  f.ui.suspend();
  await f.get("dialog").fire("cancel");
  assert.equal(f.get("dialog"), null);
  assert.equal(f.ui.resume(), false);
  assert.equal(before.value, "");
  assert.equal(f.calls.length, 0);
});

test("suspension drops read-only dialogs, aborts old reads and never restores a draft to a changed identity", async () => {
  const waiting = pending();
  const f = fixture({ chat: true, reply: () => waiting.promise });
  const read = f.open();
  assert.equal(f.ui.suspend(), false);
  assert.equal(f.calls[0].signal.aborted, true);
  waiting.resolve(note);
  await read;
  assert.equal(f.get("dialog"), null);
  const g = fixture({ chat: true });
  await g.open();
  assert.ok(g.get(".mem-text"));
  g.ui.suspend();
  assert.equal(g.get("dialog"), null);
  await g.ui.create({ title: "测试", text: "必须清除" }, g.opener);
  const original = g.get("textarea");
  g.ui.suspend();
  g.state.me.principal.authz_version++;
  assert.equal(g.ui.resume(), false);
  assert.equal(g.get("dialog"), null);
  assert.equal(g.ui.hasDraft(), false);
  assert.equal(original.value, "");
});

test("the result of one in-flight write is held while suspended, then verified without replay", async () => {
  for (const outcome of ["ok", "unknown", "lost"]) {
    const waiting = pending();
    const f = fixture({ chat: true, reply: () => waiting.promise });
    await f.ui.create({ title: "待核", text: "未确认草稿" }, f.opener);
    const draft = f.get("textarea");
    const write = f.submit();
    f.ui.suspend();
    f.ui.suspend();
    f.state.me.role = "pending";
    if (outcome === "ok") waiting.resolve({ ...note, title: "待核", text: draft.value, source: { kind: "manual" } });
    else waiting.reject(denied(outcome === "lost" ? 403 : 500, "unconfirmed"));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(f.writes().length, 1);
    if (outcome === "lost") {
      await write;
      assert.equal(draft.value, "");
      assert.equal(f.get("dialog"), null);
      continue;
    }
    assert.equal(f.ui.isWriting(), true);
    assert.equal(f.get("textarea"), null);
    assert.doesNotMatch(f.text(), /未确认草稿|已保存/);
    f.state.me.role = "owner";
    assert.equal(f.ui.resume(), true);
    await write;
    if (outcome === "ok") assert.equal(f.get(".mem-text").textContent, "未确认草稿");
    else {
      assert.equal(f.get("textarea").value, "未确认草稿");
      assert.equal(f.get("textarea").readOnly, true);
      await f.submit();
      assert.match(f.text(), /未确认/);
    }
    assert.equal(f.writes().length, 1);
  }
});

test("an interrupted write can be abandoned only after warning that the request may already have taken effect", async () => {
  const waiting = pending();
  let discard = false, warning;
  const f = fixture({ chat: true, reply: () => waiting.promise,
    confirmDiscard(message) { warning = message; return discard; } });
  await f.ui.create({ title: "测试标题", text: "合成正文" }, f.opener);
  const field = f.get("textarea");
  const sending = f.submit();
  f.ui.suspend();
  await f.click("关闭");
  assert.match(warning, /未确认.*仍可能生效/);
  assert.equal(f.ui.hasDraft(), true);
  assert.equal(f.ui.isWriting(), true);
  discard = true;
  await f.click("关闭");
  assert.equal(field.value, "");
  assert.equal(f.ui.resume(), false);
  assert.equal(f.writes()[0].signal.aborted, true);
  waiting.resolve({ ...note, title: "测试标题", text: "合成正文", source: { kind: "manual" } });
  await sending;
  assert.equal(f.text(), "");
  assert.equal(f.writes().length, 1);
});

test("a confirmation started before suspension cannot write after revalidation", async () => {
  const approved = pending();
  const f = fixture({ chat: true, approve: () => approved.promise });
  await f.open();
  await f.click("更正");
  f.get("textarea").value = "改稿";
  const submit = f.submit();
  f.ui.suspend();
  assert.equal(f.ui.resume(), true);
  assert.equal(f.get("textarea"), null);
  assert.equal(f.calls.length, 1);
  await f.click("核对原记忆");
  assert.deepEqual(f.latest(), { action: "open", ...ref });
  approved.resolve(true);
  await submit;
  assert.equal(f.writes().length, 0);
  assert.equal(f.get("textarea").value, "改稿");
  assert.equal(f.ui.hasDraft(), true);
});

test("an untouched original is not a user draft and a reset cannot convert it into one", async () => {
  const f = fixture({ chat: true });
  await f.open();
  await f.click("更正");
  assert.equal(f.ui.hasDraft(), false);
  assert.equal(f.ui.suspend({ invalidated: true }), false);
  assert.equal(f.ui.resume(), false);
  assert.equal(f.ui.hasDraft(), false);
  assert.equal(f.text(), "");
});

test("a chat source never follows a draft through reconnect, and saving again needs two explicit actions", async () => {
  for (const invalidated of [false, true]) {
    const f = fixture({ chat: true, reply: body => ({
      ...note, title: body.title, text: body.text, source: { kind: "manual" },
    }) });
    await f.ui.create({ title: "我的标题", text: "界面中的草稿", source: { turn_id: 42 } }, f.opener);
    const before = f.get(".mem-editor");
    f.ui.suspend({ invalidated });
    f.ui.resume();
    assert.equal(f.ui.hasDraft(), true);
    assert.match(f.text(), /原来源|原消息/);
    assert.match(f.text(), /界面中的草稿/);
    assert.equal(f.get(".mem-editor"), null);
    await before.fire("submit");
    await f.click("另存为新记忆");
    assert.equal(f.calls.length, 0);
    assert.equal(f.get(".mem-editor").querySelector("input").value, "我的标题");
    assert.equal(f.get("textarea").value, "界面中的草稿");
    await f.submit();
    assert.equal(f.writes().length, 1);
    assert.equal(f.latest().action, "create");
    assert.equal(Object.hasOwn(f.latest(), "source"), false);
    assert.match(f.text(), /已保存/);
  }
});

test("a second suspension that invalidates the conversation removes every old correction capability", async () => {
  const f = fixture({ chat: true });
  await f.open();
  await f.click("更正");
  const original = f.get("textarea"), form = f.get(".mem-editor");
  original.value = "自填的更正";
  f.ui.suspend();
  f.ui.suspend({ invalidated: true });
  f.ui.resume();
  assert.equal(original.value, "");
  assert.equal(f.byName("核对原记忆"), undefined);
  assert.equal(f.byName("确认更正"), undefined);
  assert.doesNotMatch(f.text(), /每周五|按地区|周报口径/);
  assert.match(f.text(), /自填的更正/);
  await form.fire("submit");
  await f.click("另存为新记忆");
  assert.equal(f.get(".mem-editor").querySelector("input").value, "");
  assert.equal(f.get("textarea").value, "自填的更正");
  assert.equal(f.calls.length, 1);
  assert.equal(f.writes().length, 0);
});

test("a changed version, changed text, expiry or paused status cannot regain a previous edit", async () => {
  for (const change of [{ revision: 8 }, { text: "文件另改" }, { expired: true }, { paused: true }, { can_edit: false }]) {
    let first = true;
    const f = fixture({ chat: true, reply: () => {
      if (first) { first = false; return note; }
      return { ...note, ...change };
    } });
    await f.open();
    await f.click("更正");
    f.get("textarea").value = "仍要保留";
    f.ui.suspend();
    f.ui.resume();
    await f.click("核对原记忆");
    assert.match(f.text(), /仍要保留/);
    assert.doesNotMatch(f.text(), /文件另改/);
    assert.equal(f.get(".mem-editor"), null);
    assert.equal(f.writes().length, 0);
  }
});

test("an invalidated in-flight correction stays unconfirmed and may never turn into a new submission", async () => {
  const result = pending();
  const f = fixture({ chat: true, reply: body => body.action === "correct" ? result.promise : note });
  await f.open();
  await f.click("更正");
  f.get("textarea").value = "待核实的修订";
  const request = f.submit();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.writes().length, 1);
  f.ui.suspend({ invalidated: true });
  assert.equal(f.text().includes("待核实的修订"), false);
  f.ui.resume();
  result.resolve({ ...note, revision: 8, text: "每周五\n待核实的修订\n" });
  await request;
  assert.match(f.text(), /未确认/);
  assert.match(f.text(), /待核实的修订/);
  assert.doesNotMatch(f.text(), /已更正|已保存|另存为新记忆|核对原记忆|每周五/);
  assert.equal(f.get(".mem-editor"), null);
  assert.equal(f.writes().length, 1);
  assert.equal(f.ui.isWriting(), false);
  assert.equal(f.ui.hasDraft(), true);
});

test("an invalidated deletion cannot expose an old title, offer save-as or claim a user draft", async () => {
  const waiting = pending();
  const f = fixture({ chat: true, reply: body => body.action === "delete" ? waiting.promise : note });
  await f.open();
  const removing = f.click("删除记忆");
  await new Promise(resolve => setImmediate(resolve));
  f.ui.suspend({ invalidated: true });
  f.ui.resume();
  waiting.resolve({ ...ref, status: "removed" });
  await removing;
  assert.match(f.text(), /未确认/);
  assert.doesNotMatch(f.text(), /草稿|周报口径|按地区|另存|已删除/);
  assert.equal(f.writes().length, 1);
  await f.click("关闭");
  assert.equal(f.confirmations.at(-1)[1], "关闭");
});
