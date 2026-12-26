import assert from "node:assert/strict";
import { test } from "node:test";
import { FakeElement, FakeText, elements, find, toHtml } from "./fake_dom.mjs";
import { createObsidianUI } from "../../src/personal_agent/channels/web/static/obsidian.js";
import { RequestScope } from "../../src/personal_agent/channels/web/static/query.js";

const API = "/api/v3/obsidian";
const OWNER = "personal-owner";
const context = () => ({
  tab: "knowledge", space: OWNER, epoch: 1,
  me: {
    role: "owner", space_id: OWNER, principal: { id: "owner", is_admin: true, authz_version: 3 },
    spaces: [{ id: OWNER, kind: "personal", owner_id: "owner" }],
  },
});
const settings = () => ({ sources: [
  { source: "local", state: "configured", write: "ask", actions: ["check","list","search","read","daily","tags","tasks","backlinks"] },
  { source: "remote", state: "configured", write: "ask", actions: ["check","list","search","read"] },
] });
const note = { kind: "note", path: "Lab/同名.md", title: "同名" };
function reply(body, extra = {}) {
  if (!body) return settings();
  const { source, action, path } = body;
  let data = { items: [note], truncated: false, next_offset: null };
  if (action === "check") data = { readable: true, write: "ask" };
  if (action === "read" || action === "daily") {
    data = { path: path || "daily/2000-01-03.md", title: note.title, text: "Body " + source, rev: source + "-v1", writable: true, truncated: false };
  }
  if (["append", "create"].includes(action)) data = { path, created: action === "create", rev: "" };
  return { source, action, ...data, ...extra };
}
function failure(error, status = 409) {
  return Object.assign(new Error("private diagnostics"), { data: { error, detail: "internal" }, status });
}
function later() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

class Element extends FakeElement {
  constructor(tag, doc, nodeType = 1) {
    super(tag, nodeType);
    this.doc = doc;
    this.value = "";
    this.style = new Map();
    this.style.setProperty = this.style.set;
    this.style.removeProperty = this.style.delete;
  }
  append(...nodes) {
    super.append(...nodes);
    for (const child of this.children) child.parentNode = this;
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parentNode = null;
    this.children = [];
    this.append(...nodes);
  }
  remove() { this.parentNode?.replaceChildren(...this.parentNode.children.filter(child => child !== this)); }
  removeAttribute(name) { this.attrs.delete(name); }
  get isConnected() { return this.doc.body.contains(this); }
  contains(target) { return target === this || elements(this).includes(target); }
  querySelector(name) { return this.querySelectorAll(name)[0] || null; }
  querySelectorAll(names) {
    return names.split(",").flatMap(name => {
      if (name.startsWith(".")) return elements(this).filter(el => el.className.split(" ").includes(name.slice(1)));
      if (name.startsWith("[")) return elements(this).filter(el => el.hasAttribute(name.slice(1, -1)));
      return find(this, name);
    });
  }
  focus() { this.doc.activeElement = this; }
  showModal() { this.open = true; }
  close() { this.open = false; this.fire("close"); }
  fire(type = "click", extra = {}) {
    return this.listeners.get(type)?.({ target: this, preventDefault() {}, ...extra });
  }
}
function events() {
  const handlers = new Map();
  return {
    addEventListener: (name, fn) => handlers.set(name, fn),
    removeEventListener: (name, fn) => { if (handlers.get(name) === fn) handlers.delete(name); },
    emit: name => handlers.get(name)?.(),
    handlers,
  };
}
function fixture({ respond = (_url, { body }) => reply(body), approve = () => true, lang = "zh-CN" } = {}) {
  const doc = {
    documentElement: { lang },
    createElement: tag => new Element(tag, doc),
    createTextNode: value => new FakeText(value),
    createDocumentFragment: () => new Element("fragment", doc, 11),
    createElementNS: (_, tag) => new Element(tag, doc),
    defaultView: { ...events(), visualViewport: { ...events(), height: 700, offsetTop: 0 } },
  };
  doc.body = doc.createElement("body");
  const opener = doc.createElement("button");
  doc.body.append(opener);
  const state = context(), calls = [], decisions = [];
  const ui = createObsidianUI({
    document: doc, getContext: () => state,
    api: async (path, options) => { calls.push({ path, ...options }); return respond(path, options); },
    confirm: (...args) => { decisions.push(args); return approve(...args); },
  });
  const get = name => find(doc.body, name)[0];
  const controls = () => find(doc.body, "button");
  const byName = label => controls().find(item => item.getAttribute("aria-label") === label || item.textContent.startsWith(label));
  function click(label) {
    const action = byName(label);
    assert.ok(action, "missing button " + label + " in " + doc.body.textContent);
    return action.fire();
  }
  const submit = () => get("form").fire("submit");
  return { ui, state, calls, decisions, opener, doc, get, click, submit, byName, controls,
    open: () => ui.open(opener), text: () => doc.body.textContent, latest: () => calls.at(-1)?.body };
}
async function startAppend(f, remote = true) {
  await f.open();
  if (remote) await f.click("远程共享目录");
  await f.click("浏览笔记");
  await f.click(note.title);
  await f.click("追加内容");
  f.get("textarea").value = "追加\n\n保留空格  ";
}

test("a private panel needs the root owner and exact personal workspace before any request", async () => {
  for (const mutate of [
    s => { s.me = null; }, s => { s.me.principal.id = "someone"; }, s => { s.me.role = "viewer"; },
    s => { s.me.principal.is_admin = false; }, s => { s.space = "shared"; }, s => { s.me.space_id = "other"; },
    s => { s.me.spaces[0].kind = "project"; }, s => { s.me.spaces[0].owner_id = "someone"; },
    s => { s.me.spaces = []; }, s => { s.tab = "tasks"; },
  ]) {
    const f = fixture();
    mutate(f.state);
    await f.open();
    assert.equal(f.calls.length, 0);
    assert.equal(f.get("dialog"), undefined);
  }
});

test("a denied create keeps progress, the error and the whole submit row together on short screens", async () => {
  const replyPending = later();
  const f = fixture({ respond: (path, { body }) => path.endsWith("/write") ? replyPending.promise : reply(body) });
  await f.open();
  await f.click("新建笔记");
  f.get("input").value = "观察/新记录";
  f.get("textarea").value = "只追加一次的草稿";
  const form = f.get("form"), actions = form.querySelector(".obs-actions");
  const submit = f.byName("确认新建"), status = f.get("dialog").querySelector(".obs-status");
  const reveals = [];
  status.scrollIntoView = () => assert.fail("a write must not pull the view to the top of the editor");
  actions.scrollIntoView = options => reveals.push(options);
  const saving = f.submit();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(submit.textContent, "正在写入…");
  assert.equal(status.textContent, "正在写入…");
  assert.equal(status.className, "sr-only");
  replyPending.reject(failure("unsafe", 400));
  await saving;
  const warning = actions.querySelector(".obs-error");
  assert.equal(warning.getAttribute("role"), "alert");
  assert.match(warning.textContent, /无法安全处理/);
  assert.deepEqual(actions.children, [warning, submit]);
  assert.deepEqual(reveals, [{ block: "nearest" }]);
  assert.equal(status.textContent, "");
  assert.equal(submit.textContent, "确认新建");
  assert.equal(f.get("textarea").value, "只追加一次的草稿");
  assert.equal(f.ui.hasDraft(), true);
  form.fire("input");
  assert.equal(warning.textContent, "");
  assert.equal(f.calls.length, 2);
});

test("a failed second comparison removes the first revision and its edit affordance", async () => {
  let reads = 0;
  const f = fixture({ respond: (path, { body }) => {
    if (path.endsWith("/write")) throw failure("conflict");
    if (body?.action === "read" && ++reads === 3) throw failure("timeout", 504);
    return reply(body, body?.action === "read" ? { text: "revision " + reads, rev: "v" + reads } : {});
  } });
  await startAppend(f);
  await f.submit();
  await f.click("重新读取");
  const stale = f.byName("按新版继续编辑");
  assert.match(f.text(), /revision 2/);
  assert.equal(f.byName("原文").getAttribute("aria-pressed"), "true");
  await f.click("重新读取");
  assert.match(f.text(), /读取超时/);
  assert.doesNotMatch(f.text(), /revision 2|按新版继续编辑/);
  await stale.fire();
  assert.equal(f.get("textarea").readOnly, true);
  assert.equal(f.get("textarea").value, "追加\n\n保留空格  ");
});

test("a missing remote folder keeps the create draft editable without trying to make a parent", async () => {
  const f = fixture({ respond: (path, { body }) => {
    if (path.endsWith("/write")) throw failure("not_found", 404);
    return reply(body);
  } });
  await f.open();
  await f.click("远程共享目录");
  await f.click("检查连接");
  await f.click("新建笔记");
  f.get("input").value = "NoFolder/Title";
  f.get("textarea").value = "keep";
  await f.submit();
  assert.equal(f.calls.length, 3);
  assert.equal(f.latest().path, "NoFolder/Title.md");
  assert.match(f.text(), /已有目录/);
  assert.equal(f.get("textarea").value, "keep");
  assert.ok(!f.get("input").readOnly && !f.get("textarea").readOnly);
  assert.equal(f.ui.hasDraft(), true);
});

test("the panel follows the software keyboard without trapping pinch zoom or leaving viewport listeners", async () => {
  const f = fixture();
  await f.open();
  const viewport = f.doc.defaultView.visualViewport;
  const dialog = f.get("dialog");
  Object.assign(viewport, { height: 310, offsetTop: 86, scale: 1 });
  viewport.emit("resize");
  assert.equal(dialog.style.get("--obs-height"), "310px");
  assert.equal(dialog.style.get("--obs-top"), "86px");
  viewport.scale = 2;
  viewport.emit("scroll");
  assert.equal(dialog.style.has("--obs-height"), false);
  await f.click("关闭");
  assert.equal(viewport.handlers.size, 0);
});

test("a missing new server vault allows a first note without probing the remote folder", async () => {
  const f = fixture({ respond: (_, { body }) => {
    if (body?.action === "check") throw failure("not_found", 404);
    return reply(body);
  } });
  await f.open();
  await f.click("检查连接");
  assert.match(f.text(), /服务器笔记库尚未创建/);
  assert.doesNotMatch(f.text(), /读取成功|暂时不可用/);
  await f.click("新建笔记");
  f.get("input").value = "第一篇";
  f.get("input").fire("input");
  assert.equal(f.get("output").textContent, "服务器笔记库 · 第一篇.md");
  f.get("textarea").value = "第一笔正文";
  await f.submit();
  assert.deepEqual(f.latest(), { source: "local", action: "create", path: "第一篇.md", text: "第一笔正文", confirm: true });
  assert.equal(f.calls.length, 3);
  assert.match(f.decisions[0][0], /第一篇\.md/);
  await f.click("远程共享目录");
  await f.click("检查连接");
  assert.match(f.text(), /找不到共享目录/);
  assert.equal(f.byName("新建笔记"), undefined);
});

test("the target preview adds only a missing extension, never another folder or a disguised filename", async () => {
  const f = fixture();
  await f.open();
  await f.click("远程共享目录");
  await f.click("检查连接");
  await f.click("新建笔记");
  const path = f.get("input");
  for (const [name, target] of [
    ["标题","标题.md"], ["目录/书名", "目录/书名.md"], ["目录/文件.md","目录/文件.md"],
    ["Archives.1/Title","Archives.1/Title.md"], ["Record.MD","Record.MD"], ["file.txt", ""],
    ["目录/",""], ["目录/..",""], ["文件．txt", ""], ["/path", ""], ["尾空格 ", ""],
  ]) {
    path.value = name;
    path.fire("input");
    assert.equal(f.get("output").textContent, target ? "远程共享目录 · " + target : "");
  }
  assert.equal(f.calls.length, 2);
  path.value = "会议/本周";
  path.fire("input");
  f.get("textarea").value = "第一条";
  await f.submit();
  assert.equal(f.latest().path, "会议/本周.md");
  assert.equal(f.latest().source, "remote");
  assert.equal(f.calls.length, 3, "there is no folder creation or discovery request");
});

test("narrowing search inside a selected folder preserves both its path and source on the next page", async () => {
  const f = fixture({ respond: (_, { body }) => {
    if (body?.action === "list" && !body.path) return reply(body, { items: [{ kind: "folder", path: "读书", title: "读书" }] });
    if (body?.action === "search" && !body.offset) return reply(body, { truncated: true, next_offset: 39 });
    return reply(body);
  } });
  await f.open();
  await f.click("远程共享目录");
  await f.click("浏览笔记");
  await f.click("读书");
  assert.match(f.get("input").getAttribute("aria-label"), /读书/);
  f.get("input").value = "目录限定";
  await f.submit();
  await f.click("下一页");
  assert.deepEqual(f.latest(), { action: "search", source: "remote", path: "读书", query: "目录限定", offset: 39 });
});

test("reading mode preserves Markdown structure without active links or embeds and source is exact", async () => {
  const source = [
    "---", "tags: [one]", "---", "# 同名", "", "## 第二节", "",
    "[外链](https://notes.invalid/private) ![图示](https://notes.invalid/logo.png)", "",
    "> **[引用](https://notes.invalid/reference)**", "", "| A | B |", "| --- | --- |", "| 2 | 3 |", "",
    "```js", "  const value = 1;  ", "```", "", "留白  ", "",
  ].join("\r\n");
  const f = fixture({ respond: (_, { body }) => reply(body, body?.action === "read" ? {
    text: source, tags: ["one","one"], links: [note.path, "Other.md","Other.md"],
  } : {}) });
  const copied = [];
  f.doc.defaultView.navigator = { clipboard: { writeText: async text => { copied.push(text); } } };
  const make = f.doc.createElement;
  f.doc.createElement = tag => {
    assert.ok(!["a","img","iframe","audio","video","embed","object","script"].includes(tag), tag);
    return make(tag);
  };
  await f.open();
  await f.click("远程共享目录");
  await f.click("浏览笔记");
  await f.click("同名");
  const article = f.get("article");
  assert.ok(article.querySelector("table"));
  assert.ok(article.querySelector("blockquote"));
  assert.ok(article.querySelector("strong"));
  assert.equal(article.querySelectorAll("h2").length, 0, "the note's own title is drawn once");
  assert.match(article.textContent, /外链 图示/);
  assert.doesNotMatch(article.textContent, /notes\.invalid|tags: \[one\]/);
  assert.equal(f.controls().filter(c => c.textContent === "#one").length, 1);
  assert.equal(f.controls().filter(c => c.textContent === "Other.md").length, 1);
  const copy = f.byName("复制代码");
  await copy.fire();
  assert.deepEqual(copied, [article.querySelector("pre").textContent]);
  assert.equal(copy.textContent, "已复制");
  await f.click("原文");
  assert.equal(article.querySelector(".obs-text").textContent, source);
  assert.equal(f.byName("原文").getAttribute("aria-pressed"), "true");
  await copy.fire();
  assert.equal(copied.length, 1, "detached code cannot reach the clipboard");
  await f.click("阅读");
  assert.equal(f.byName("阅读").getAttribute("aria-pressed"), "true");
  assert.equal(f.calls.length, 3, "changing presentation must not reread");
});

test("code copy is omitted where unavailable and reports a denied clipboard without leaking the error", async () => {
  const text = "```text\n  value  \n```";
  const f = fixture({ respond: (_, { body }) => reply(body, body?.action === "daily" ? { text } : {}) });
  await f.open();
  await f.click("每日笔记");
  assert.equal(f.byName("复制代码"), undefined);
  f.doc.defaultView.navigator = { clipboard: { writeText: () => { throw new Error("private reason"); } } };
  await f.click("原文");
  await f.click("阅读");
  await f.click("复制代码");
  assert.match(f.text(), /复制失败/);
  assert.doesNotMatch(f.text(), /private reason/);
});

test("expanding note links at the bottom reveals the heading and first action without fetching or moving focus", async () => {
  const f = fixture({ respond: (_, { body }) => reply(body, body?.action === "read"
    ? { tags: ["读书"], links: ["第一章.md", "第二章.md"] } : {}) });
  await f.open();
  await f.click("浏览笔记");
  await f.click(note.title);
  assert.equal(f.latest().source, "local");
  await f.click("原文");
  const dialog = f.get("dialog"), pane = dialog.querySelector(".obs-scroll");
  const [, group] = dialog.querySelectorAll(".obs-group");
  const summary = group.querySelector("summary"), first = group.querySelector("button");
  const calls = f.calls.length;
  pane.scrollTop = 500;
  pane.getBoundingClientRect = () => ({ top: 77, bottom: 883 });
  summary.getBoundingClientRect = () => ({ top: 866.7 - (pane.scrollTop - 500) });
  first.getBoundingClientRect = () => ({ bottom: 956.4 - (pane.scrollTop - 500) });
  summary.focus();
  group.open = true;
  group.fire("toggle");
  assert.ok(summary.getBoundingClientRect().top >= 77);
  assert.ok(first.getBoundingClientRect().bottom <= 883);
  assert.ok(pane.scrollTop < 590, "avoid jumping to the start of a long group");
  assert.equal(f.doc.activeElement, summary);
  assert.equal(f.calls.length, calls);
  assert.equal(f.byName("原文").getAttribute("aria-pressed"), "true");
  const visible = pane.scrollTop;
  group.fire("toggle");
  assert.equal(pane.scrollTop, visible, "already visible content should stay still");
  group.open = false;
  pane.scrollTop = 500;
  group.fire("toggle");
  assert.equal(pane.scrollTop, 500);
  await f.click("返回");
  group.open = true;
  group.fire("toggle");
  assert.equal(pane.scrollTop, 0, "a queued toggle cannot scroll a different page");
  assert.equal(f.calls.length, calls);
});

test("short note panels preserve the focused control and keep the heading of an oversized tag visible", async () => {
  const f = fixture({ respond: (_, { body }) => reply(body, body?.action === "daily" ? { tags: ["长".repeat(190)] } : {}) });
  await f.open();
  await f.click("每日笔记");
  const dialog = f.get("dialog"), pane = dialog.querySelector(".obs-scroll");
  const group = dialog.querySelector(".obs-group"), focus = f.doc.activeElement;
  const summary = group.querySelector("summary"), first = group.querySelector("button");
  pane.scrollTop = 200;
  pane.getBoundingClientRect = () => ({ top: 100, bottom: 360 });
  summary.getBoundingClientRect = () => ({ top: 320 });
  first.getBoundingClientRect = () => ({ bottom: 780 });
  group.open = true;
  group.fire("toggle");
  assert.equal(pane.scrollTop, 420, "the heading stays visible when the first item cannot fit");
  summary.getBoundingClientRect = () => ({ top: 95 });
  first.getBoundingClientRect = () => ({ bottom: 352 });
  group.fire("toggle");
  assert.ok(pane.scrollTop >= 412 && pane.scrollTop <= 415, "both edges fit in the panel");
  assert.equal(f.doc.activeElement, focus);
  assert.equal(f.calls.length, 2);
});

test("readers can inspect all returned text beyond the Markdown render cap without enabling truncated edits", async () => {
  const text = "长".repeat(61000) + "尾部可见";
  const f = fixture({ respond: (_, { body }) => reply(body, body?.action === "daily" ? { text, truncated: true } : {}) });
  await f.open();
  await f.click("每日笔记");
  assert.doesNotMatch(f.text(), /尾部可见/);
  assert.match(f.text(), /只显示部分正文/);
  await f.click("在原文中查看其余内容");
  assert.equal(f.get("article").querySelector(".obs-text").textContent, text);
  assert.equal(f.byName("追加内容"), undefined);
  assert.equal(f.calls.length, 2);
});

test("opening, re-opening, changing source and keyboard focus never probe or read a note", async () => {
  const f = fixture();
  assert.deepEqual(f.calls, []);
  await f.open();
  await f.open();
  assert.equal(f.get("dialog").open, true);
  assert.equal(f.get("dialog").getAttribute("aria-label"), "Obsidian");
  assert.equal(f.doc.activeElement, f.byName("服务器笔记库"));
  f.get("dialog").fire("keydown", { key: "/", isComposing: true });
  assert.notEqual(f.doc.activeElement, f.get("input"));
  f.get("dialog").fire("keydown", { key: "/" });
  assert.equal(f.doc.activeElement, f.get("input"));
  f.get("input").value = "local term";
  await f.click("远程共享目录");
  assert.equal(f.byName("远程共享目录").getAttribute("aria-pressed"), "true");
  assert.equal(f.get("input").value, "");
  assert.equal(f.byName("新建笔记"), undefined);
  assert.equal(f.byName("每日笔记"), undefined);
  assert.doesNotMatch(f.text(), /已连接|读取成功/);
  assert.deepEqual(f.calls.map(request => [request.path, request.body]), [[API, undefined]]);
  assert.ok(f.controls().every(button => button === f.opener || button.textContent || button.getAttribute("aria-label")));
  await f.click("检查连接");
  assert.deepEqual(f.latest(), { source: "remote", action: "check" });
  assert.match(f.text(), /读取成功/);
  assert.ok(f.byName("新建笔记"));
  await f.click("服务器笔记库");
  await f.click("远程共享目录");
  assert.doesNotMatch(f.text(), /读取成功/);
  assert.equal(f.byName("新建笔记"), undefined);
  await f.click("关闭");
  assert.equal(f.doc.activeElement, f.opener);
  assert.equal(f.get("dialog"), undefined);
});

test("inactive sources never fall back to a configured one or expose operations", async () => {
  for (const state of ["disabled", "incomplete", "unconfigured"]) {
    const info = settings();
    info.sources[1].state = state;
    const f = fixture({ respond: () => info });
    await f.open();
    await f.click("远程共享目录");
    for (const label of ["检查连接", "浏览笔记", "搜索", "新建笔记"]) assert.equal(f.byName(label), undefined);
    await f.click("刷新配置");
    assert.equal(f.byName("远程共享目录").getAttribute("aria-pressed"), "true");
    assert.deepEqual(f.calls.map(call => call.path), [API, API]);
  }
});

test("an untrusted source cannot supply setup hints, diagnostic text or a false positive read check", async () => {
  const f = fixture({ respond: (_, { body }) => {
    if (body) return reply(body, { readable: false, write: "ask" });
    return settings();
  } });
  await f.open();
  await f.click("远程共享目录");
  await f.click("检查连接");
  assert.doesNotMatch(f.text(), /读取成功/);
  assert.equal(f.byName("新建笔记"), undefined);
  for (const bad of [null, {}, { sources: [settings().sources[0]] }, { sources: [null, null] },
    { sources: [...settings().sources, { source: "elsewhere" }] }]) {
    const session = fixture({ respond: () => bad });
    await session.open();
    assert.ok(session.byName("刷新配置"));
    assert.equal(session.byName("远程共享目录"), undefined);
  }
});

test("explicit search, folder browsing and bounded pagination use only the scoped JSON body", async () => {
  const f = fixture({ respond: (_, { body }) => {
    if (!body) return settings();
    if (body.action === "search" && !body.offset) return reply(body, { truncated: true, next_offset: 31 });
    if (body.action === "list" && !body.path) return reply(body, { items: [{ kind: "folder", title: "Lab", path: "Lab" }] });
    return reply(body, { truncated: true, next_offset: body.offset || 9999 });
  } });
  await f.open();
  await f.click("远程共享目录");
  f.get("input").value = "  上游 记录  ";
  await f.submit();
  assert.deepEqual(f.latest(), { action: "search", query: "上游 记录", source: "remote" });
  await f.click("下一页");
  assert.deepEqual(f.latest(), { action: "search", query: "上游 记录", source: "remote", offset: 31 });
  assert.equal(f.byName("下一页"), undefined);
  assert.match(f.text(), /只显示部分/);
  await f.click("返回");
  await f.click("返回");
  await f.click("浏览笔记");
  await f.click("Lab");
  assert.deepEqual(f.latest(), { action: "list", path: "Lab", source: "remote" });
  assert.equal(f.calls.length, 5);
  assert.ok(f.calls.slice(1).every(call => call.path === API + "/query" && call.method === "POST"));
});

test("Markdown stays literal, related entries are validated and only clicked paths are read", async () => {
  const text = "  # 原文\n\n<img src=x onerror=trap()> ![[asset.png]]\n[[链接]]  \n";
  const f = fixture({ respond: (_, { body }) => {
    if (body?.action === "read") return reply(body, {
      text, tags: ["tag"], links: ["资料/二.md","/tmp/escape.md","../private.md","note.svg","javascript:bad.md"],
    });
    if (body?.action === "list") return reply(body, {
      items: [note, { ...note, title: "unsafe", path: "..\\lost.md" }, { kind: "folder", title: "hidden", path: ".hidden" }],
    });
    return reply(body);
  } });
  await f.open();
  await f.click("浏览笔记");
  assert.doesNotMatch(f.text(), /unsafe|hidden/);
  await f.click(note.title);
  await f.click("原文");
  assert.ok(f.text().includes(text));
  assert.doesNotMatch(f.text(), /escape|private|javascript:|note\.svg/);
  assert.match(toHtml(f.doc.body), /&lt;img src=x/);
  assert.ok(!elements(f.doc.body).some(el => ["IMG", "A", "IFRAME", "SCRIPT"].includes(el.tagName)));
  assert.equal(f.calls.length, 3);
  await f.click("资料/二.md");
  assert.deepEqual(f.latest(), { source: "local", action: "read", path: "资料/二.md" });
  await f.click("#tag");
  assert.deepEqual(f.latest(), { source: "local", action: "search", query: "#tag" });
  await f.click("返回");
  await f.click("反向链接");
  assert.deepEqual(f.latest(), { source: "local", action: "backlinks", path: "资料/二.md" });
});

test("daily notes, task lines, tags and missing pages remain distinct", async () => {
  const f = fixture({ respond: (_, { body }) => {
    if (body?.action === "tasks") return reply(body, { items: [{ ...note, kind: "task", line: 34, done: true }] });
    if (body?.action === "tags") return reply(body, { items: [{ kind: "tag", title: "QA", count: 5 }] });
    if (body?.action === "search") return reply(body, { items: [] });
    return reply(body);
  } });
  await f.open();
  await f.click("每日笔记");
  assert.deepEqual(f.latest(), { source: "local", action: "daily" });
  assert.match(f.text(), /daily\/2000-01-03\.md/);
  await f.click("返回");
  await f.click("待办");
  await f.click("已完成");
  assert.deepEqual(f.latest(), { source: "local", action: "read", path: note.path });
  await f.click("返回");
  await f.click("返回");
  await f.click("标签");
  await f.click("#QA");
  assert.deepEqual(f.latest(), { source: "local", action: "search", query: "#QA" });
  assert.match(f.text(), /没有匹配/);
});

test("weak, missing and truncated reads cannot become an edit", async () => {
  for (const extra of [{ writable: false }, { truncated: true }, { rev: " " }, { rev: "x\n" },
    { rev: "v".repeat(257) }, { rev: null }, { truncated: undefined }]) {
    const f = fixture({ respond: (_, { body }) => reply(body, body?.action === "read" ? extra : {}) });
    await f.open();
    await f.click("浏览笔记");
    await f.click(note.title);
    assert.equal(f.byName("追加内容"), undefined);
    assert.match(f.text(), /只读|只显示部分正文/);
  }
  for (const layer of ["status", "check"]) {
    const f = fixture({ respond: (_, { body }) => {
      if (!body) {
        const config = settings();
        if (layer === "status") config.sources[1].write = "off";
        return config;
      }
      return reply(body, { write: layer === "check" ? "off" : "ask" });
    } });
    await f.open();
    await f.click("远程共享目录");
    await f.click("检查连接");
    assert.equal(f.byName("新建笔记"), undefined);
    await f.click("浏览笔记");
    await f.click(note.title);
    assert.equal(f.byName("追加内容"), undefined);
  }
});

test("a stale search, its error and detached results never cross source boundaries", async () => {
  for (const reject of [false, true]) {
    const old = later(), next = later();
    const f = fixture({ respond: (_, { body }) => {
      if (body?.action !== "search") return reply(body);
      return body.source === "local" ? old.promise : next.promise;
    } });
    await f.open();
    f.get("input").value = "term";
    const pendingSearch = f.submit();
    const first = f.calls.at(-1);
    await f.click("远程共享目录");
    assert.equal(first.signal.aborted, true);
    f.get("input").value = "another";
    const activeSearch = f.submit();
    if (reject) old.reject(failure("forbidden", 403));
    else old.resolve(reply(first.body, { items: [{ ...note, title: "old" }] }));
    await pendingSearch;
    assert.ok(f.get("dialog")?.open);
    assert.doesNotMatch(f.text(), /old/);
    next.resolve(reply(f.latest()));
    await activeSearch;
    const stale = f.byName(note.title);
    await f.click("服务器笔记库");
    assert.doesNotMatch(f.text(), /同名/);
    await stale.fire();
    assert.equal(f.calls.length, 3);
  }
});

test("mismatched operation, source or note and unexpected error strings are never rendered", async () => {
  for (const mismatch of [{ source: "remote" }, { path: "Other.md" }, { action: "append" }, null]) {
    const f = fixture({ respond: (_, { body }) => {
      if (body?.action !== "read") return reply(body);
      if (!mismatch) throw failure("not_public");
      return reply(body, { ...mismatch, text: "rejected-note" });
    } });
    await f.open();
    await f.click("浏览笔记");
    await f.click(note.title);
    assert.doesNotMatch(f.text(), /not_public|private diagnostics|internal|rejected-note/);
    assert.match(f.text(), /暂时不可用/);
    assert.equal(f.byName("追加内容"), undefined);
  }
});

test("draft loss requires a decision; dismiss, pagehide and clear erase the entire private panel", async () => {
  const f = fixture({ approve: () => false });
  await startAppend(f);
  const field = f.get("textarea"), dialog = f.get("dialog");
  assert.equal(f.ui.hasDraft(), true);
  await f.click("服务器笔记库");
  await f.click("返回");
  await dialog.fire("cancel");
  assert.equal(f.decisions.length, 3);
  assert.ok(f.decisions.every(([, , destructive]) => destructive));
  assert.equal(field.value, "追加\n\n保留空格  ");
  assert.equal(f.get("dialog").open, true);
  f.doc.defaultView.emit("pagehide");
  assert.equal(field.value, "");
  assert.equal(dialog.textContent, "");
  assert.equal(f.get("dialog"), undefined);
  assert.equal(f.ui.hasDraft(), false);
  assert.equal(f.doc.defaultView.visualViewport.handlers.size, 0);
  f.ui.clear();
});

test("role and generation changes prevent stale reads, stale actions, and delayed approval", async () => {
  for (const mode of ["read", "action", "approval"]) {
    const promise = later();
    const f = fixture({
      approve: () => promise.promise,
      respond: (_, { body }) => mode === "read" && body?.action === "read" ? promise.promise : reply(body),
    });
    if (mode === "read") {
      await f.open();
      await f.click("浏览笔记");
      const read = f.click(note.title);
      f.state.me.principal.authz_version++;
      promise.resolve(reply(f.latest()));
      await read;
    } else {
      await startAppend(f);
      if (mode === "approval") {
        const posting = f.submit();
        f.state.epoch++;
        promise.resolve(true);
        await posting;
      } else {
        f.state.me.role = "viewer";
        await f.submit();
      }
    }
    assert.equal(f.ui.hasDraft(), false);
    assert.equal(f.get("dialog"), undefined);
    assert.ok(!f.calls.some(call => call.path === API + "/write"));
  }
});

test("a write binds the exact source, text, path and read revision and consumes one confirmation", async () => {
  const decision = later(), receipt = later();
  const f = fixture({ approve: () => decision.promise, respond: (url, { body }) => url.endsWith("/write") ? receipt.promise : reply(body) });
  await startAppend(f);
  const field = f.get("textarea"), form = f.get("form");
  const posting = f.submit();
  await f.submit();
  assert.equal(f.decisions.length, 1);
  assert.match(f.decisions[0][0], /远程共享目录\nLab\/同名.md\n.*末尾/);
  assert.equal(f.calls.length, 3);
  decision.resolve(true);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(f.latest(), { action: "append", source: "remote", path: note.path, text: field.value, rev: "remote-v1", confirm: true });
  assert.equal(f.calls.at(-1).path, API + "/write");
  assert.equal(f.calls.at(-1).method, "POST");
  assert.equal(f.ui.hasDraft(), true);
  await f.click("服务器笔记库");
  await f.click("关闭");
  await f.submit();
  receipt.resolve(reply(f.latest()));
  await posting;
  assert.match(f.text(), /已追加内容/);
  assert.equal(field.value, "");
  assert.equal(f.ui.hasDraft(), false);
  await form.fire("submit");
  assert.equal(f.calls.length, 4);
  assert.equal(f.byName("追加内容"), undefined);
  await f.click("查看笔记");
  assert.deepEqual(f.latest(), { action: "read", source: "remote", path: note.path });
});

test("create validates UTF-8 size and a visible relative Markdown path before the human decision", async () => {
  const f = fixture();
  await f.open();
  await f.click("新建笔记");
  assert.equal(f.ui.hasDraft(), false);
  const text = f.get("textarea"), target = f.get("input");
  text.value = "内容";
  for (const invalid of ["../escaped.md", ".archive.md", "///bad.md", "a/.private/b.md", "a#b.md", "a/%2e.md",
    "mail.txt", "bad\\path.md", "ab\u202ecd.md", "a/.. /b.md", "a/．．/b.md", "a/／b.md", "文".repeat(67) + ".md"]) {
    target.value = invalid;
    await f.submit();
    assert.equal(f.decisions.length, 0, invalid);
  }
  target.value = "实验/新建.md";
  text.value = "中".repeat(21846);
  await f.submit();
  assert.match(f.text(), /64 KiB/);
  assert.equal(f.decisions.length, 0);
  text.value = "中".repeat(21845) + "x";
  const expected = { action: "create", path: target.value, text: text.value, source: "local", confirm: true };
  await f.submit();
  assert.deepEqual(f.latest(), expected);
  assert.match(f.decisions[0][0], /服务器笔记库\n实验\/新建.md\n.*不会被覆盖/);
  assert.equal(f.ui.hasDraft(), false);
  assert.match(f.text(), /已新建笔记/);
});

test("the default setup is expandable, contains no credential form and does not touch either vault", async () => {
  for (const lang of ["zh-CN","zh-TW","en","ja"]) {
    const config = settings();
    config.sources[0].state = "disabled";
    config.sources[1].state = "unconfigured";
    const f = fixture({ lang, respond: () => config });
    await f.open();
    assert.ok(f.get("summary").textContent);
    assert.match(f.text(), /\[vault\]/);
    assert.doesNotMatch(f.text(), /PA_OBSIDIAN_/);
    const sources = f.controls().filter(button => button.className === "obs-source");
    await sources[1].fire();
    assert.ok(f.get("summary").textContent);
    assert.ok(!f.get("details").open);
    f.get("details").open = true;
    assert.deepEqual(find(f.doc.body, "code").map(item => item.textContent),
      ["PA_OBSIDIAN_REMOTE_URL", "PA_OBSIDIAN_REMOTE_FOLDER", "PA_OBSIDIAN_REMOTE_TOKEN", "docs/OBSIDIAN.md"]);
    assert.equal(elements(f.doc.body).some(el => ["A", "FORM", "INPUT", "TEXTAREA"].includes(el.tagName)), false);
    assert.equal(f.calls.length, 1);
    assert.equal(f.get("dialog").lang, lang);
  }
});

test("a fully filtered page still offers the next candidate cursor, never an automatic read", async () => {
  const f = fixture({ respond: (_, { body }) => {
    if (body && !body.offset) return reply(body, { items: [], truncated: true, next_offset: 21 });
    return reply(body);
  } });
  await f.open();
  await f.click("远程共享目录");
  await f.click("浏览笔记");
  assert.equal(f.calls.length, 2);
  assert.doesNotMatch(f.text(), /没有匹配/);
  await f.click("下一页");
  assert.deepEqual(f.latest(), { action: "list", source: "remote", offset: 21 });
  assert.ok(f.byName(note.title));
});

test("a changed draft, cancelled decision or rejected source switch cannot consume a previous approval", async () => {
  for (const mode of ["path", "text", "decline", "decline-switch"]) {
    const decision = later();
    const f = fixture({ approve: () => decision.promise });
    await f.open();
    await f.click("新建笔记");
    f.get("input").value = "one.md";
    f.get("textarea").value = "first";
    const attempt = mode === "decline-switch" ? f.click("远程共享目录") : f.submit();
    await f.submit();
    if (mode === "path") f.get("input").value = "two.md";
    if (mode === "text") f.get("textarea").value = "second";
    decision.resolve(!mode.startsWith("decline"));
    await attempt;
    assert.equal(f.decisions.length, 1);
    assert.equal(f.calls.length, 1);
    assert.equal(f.ui.hasDraft(), true);
    assert.equal(f.ui.isWriting(), false);
    assert.equal(f.byName("服务器笔记库").getAttribute("aria-pressed"), "true");
  }
});

test("a conflict requires reading this source again before adopting a new revision and confirming again", async () => {
  let writes = 0;
  const f = fixture({ respond: (path, { body }) => {
    if (path.endsWith("/write") && !writes++) throw failure("conflict");
    if (writes && body.action === "read") return reply(body, { rev: "new-revision", text: "new version" });
    return reply(body);
  } });
  await startAppend(f);
  await f.submit();
  assert.match(f.text(), /已变化/);
  assert.equal(f.ui.hasDraft(), true);
  assert.equal(f.byName("确认追加"), undefined);
  await f.submit();
  assert.equal(writes, 1);
  await f.click("重新读取");
  assert.deepEqual(f.latest(), { source: "remote", action: "read", path: note.path });
  assert.match(f.text(), /new version/);
  await f.click("按新版继续编辑");
  assert.equal(f.get("textarea").value, "追加\n\n保留空格  ");
  assert.equal(writes, 1);
  await f.submit();
  assert.equal(writes, 2);
  assert.equal(f.latest().rev, "new-revision");
  assert.equal(f.decisions.length, 2);
  assert.match(f.text(), /已追加内容/);
});

test("a create conflict can be resolved with a different name without replacing the other note", async () => {
  const f = fixture({ respond: (path, { body }) => {
    if (path.endsWith("/write") && body.path === "first.md") throw failure("conflict");
    return reply(body);
  } });
  await f.open();
  await f.click("新建笔记");
  f.get("input").value = "first.md";
  f.get("textarea").value = "save this";
  await f.submit();
  await f.click("更换文件名");
  assert.equal(f.get("input").value, "");
  assert.equal(f.get("textarea").value, "save this");
  f.get("input").value = "second.md";
  await f.submit();
  assert.deepEqual(f.latest(), { source: "local", action: "create", path: "second.md", text: "save this", confirm: true });
  assert.equal(f.decisions.length, 2);
});

test("lost, malformed and mismatched write receipts are locked; explicit comparison never resends", async () => {
  for (const loss of [
    new TypeError("offline"), failure("write_unknown", 500), failure("timeout", 504), failure("unavailable", 502),
    { source: "local" }, { path: "other.md" }, { action: "create" }, { created: true }, { rev: null }, null,
  ]) {
    const f = fixture({ respond: (path, { body }) => {
      if (!path.endsWith("/write")) return reply(body);
      if (loss instanceof Error) throw loss;
      return loss === null ? null : reply(body, loss);
    } });
    await startAppend(f);
    await f.submit();
    assert.equal(f.ui.hasDraft(), true);
    assert.equal(f.ui.isWriting(), false);
    assert.equal(f.get("textarea").readOnly, true);
    assert.match(f.text(), /写入结果未知/);
    assert.equal(f.byName("确认追加"), undefined);
    await f.submit();
    await f.click("重新读取");
    assert.match(f.text(), /Body remote/);
    assert.match(f.text(), /写入结果未知/);
    assert.equal(f.byName("按新版继续编辑"), undefined);
    assert.equal(f.get("textarea").value, "追加\n\n保留空格  ");
    await f.submit();
    assert.equal(f.calls.filter(call => call.path === API + "/write").length, 1);
    await f.click("返回");
    assert.match(f.decisions.at(-1)[0], /写入结果未知/);
    assert.equal(f.ui.hasDraft(), false);
    assert.equal(f.byName("追加内容"), undefined);
  }
});

test("revocation during a pending write wipes the draft immediately and ignores a late success", async () => {
  const receipt = later();
  const f = fixture({ respond: (path, { body }) => path.endsWith("/write") ? receipt.promise : reply(body) });
  await startAppend(f);
  const draft = f.get("textarea");
  const sending = f.submit();
  await new Promise(resolve => setImmediate(resolve));
  const previous = f.calls.at(-1);
  assert.equal(f.ui.isWriting(), true);
  assert.ok(f.byName("关闭").disabled);
  assert.ok(f.byName("服务器笔记库").disabled);
  f.ui.clear();
  assert.equal(draft.value, "");
  assert.equal(previous.signal.aborted, true);
  assert.equal(f.ui.isWriting(), false);
  f.state.epoch++;
  await f.open();
  receipt.resolve(reply(previous.body));
  await sending;
  assert.doesNotMatch(f.text(), /已追加内容|同名|Body remote/);
  assert.equal(f.byName("服务器笔记库").getAttribute("aria-pressed"), "true");
});

test("real workspace request scope sends only JSON to its own API, with no replay on lost receipt", async () => {
  const wires = [];
  const scope = new RequestScope({
    resolve: path => path + "?space=personal-owner",
    fetcher: async (url, init) => {
      wires.push([url, init]);
      if (url.startsWith(API + "/write")) throw new TypeError("simulated lost reply");
      return Response.json(reply(init.body && JSON.parse(init.body)));
    },
  });
  scope.setContext("owner:personal-owner:owner:3");
  try {
    const f = fixture({ respond: (path, options) => scope.request(path, {
      signal: options.signal, method: options.method, json: options.body,
    }) });
    await startAppend(f);
    await f.submit();
    await f.submit();
    assert.match(f.text(), /写入结果未知/);
    assert.deepEqual(wires.map(([url]) => url), ["", "/query", "/query", "/write"].map(part => API + part + "?space=personal-owner"));
    for (const [, init] of wires) {
      assert.equal(init.headers["X-PA"], "1");
      assert.equal(init.credentials, "same-origin");
      assert.equal(init.cache, "no-store");
      if (init.method === "POST") assert.equal(init.headers["Content-Type"], "application/json");
    }
    assert.equal(JSON.parse(wires.at(-1)[1].body).rev, "remote-v1");
  } finally { scope.clear(); }
});

test("only session-level denial clears access; an unsafe note does not sign the owner out", async () => {
  for (const status of [400, 401, 403]) {
    const lost = [];
    const scope = new RequestScope({
      onAccessLost: code => lost.push(code),
      fetcher: async (_, { body }) => {
        const operation = body && JSON.parse(body);
        return operation?.action === "read"
          ? Response.json({ error: status === 400 ? "unsafe" : "forbidden" }, { status })
          : Response.json(reply(operation));
      },
    });
    try {
      const f = fixture({ respond: (path, options) => scope.request(path, {
        signal: options.signal, method: options.method, json: options.body,
      }) });
      await f.open();
      await f.click("远程共享目录");
      await f.click("浏览笔记");
      await f.click(note.title);
      if (status === 400) {
        assert.deepEqual(lost, []);
        assert.ok(f.get("dialog").open);
        assert.match(f.text(), /无法安全处理/);
        assert.equal(f.byName("远程共享目录").getAttribute("aria-pressed"), "true");
        await f.click("返回");
        assert.equal(f.calls.length, 3);
      } else {
        assert.deepEqual(lost, [status]);
        assert.equal(f.get("dialog"), undefined);
        assert.doesNotMatch(f.text(), /同名/);
      }
    } finally { scope.clear(); }
  }
});
