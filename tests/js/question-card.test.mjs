import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import { FakeElement, FakeText, elements, toHtml } from "./fake_dom.mjs";
import { Store } from "../../src/personal_agent/channels/web/static/store.js";
import { toolLabel } from "../../src/personal_agent/channels/web/static/activity.js";
import { expiresIn } from "../../src/personal_agent/channels/web/static/format.js";
import { applyProductTheme, createProductIcon } from "../../src/personal_agent/channels/web/static/product-shell.js";

// A tool that is waiting for an answer while it runs (an MCP server asking a question) is a card of
// its own in the conversation: a box to write in, and "answer" or "refuse". The real page script
// builds it here, in a DOM that only holds what the page puts there.
// 一个工具在运行中等着一个回答（一个 MCP 服务器在提问），在对话里是一张自己的卡片：一个写回答的框，
// 和“提交回答”或“拒绝”。这里由真实的页面脚本来构建它，放在一个只装页面放进去的东西的 DOM 里。

class Element extends FakeElement {
  constructor(tag) {
    super(tag); this.value = ""; this.dataset = {}; this.style = {}; this.hidden = false;
    this.events = new Map(); this.disabled = false;
  }
  append(...nodes) { super.append(...nodes); for (const child of this.children) child.parentElement = this; }
  addEventListener(type, callback) {
    if (!this.events.has(type)) this.events.set(type, new Set());
    this.events.get(type).add(callback);
  }
  async fire(type, event = {}) { return await Promise.all([...(this.events.get(type) || [])].map(callback => callback({ preventDefault() {}, ...event }))); }
  click() { return this.fire("click"); }
  querySelectorAll(selector) { return selector === "button" ? elements(this).filter(item => item.tagName === "BUTTON") : []; }
  focus() {}
}

const source = readFileSync(new URL("../../src/personal_agent/channels/web/static/app.js", import.meta.url), "utf8")
  .replace(/^import\b[\s\S]*?;\n/gm, "")
  .replace("import.meta.url", '"https://example.invalid/static/app.js"')
  .replace(/\nmain\(\);\s*$/, "");

const settle = async () => { for (let index = 0; index < 12; index++) await Promise.resolve(); };
// The page builds its objects where it runs; to compare them with plain ones, look at their JSON.
// 页面在运行它的地方构建自己的对象；要和普通对象比较，就看它们的 JSON。
const plain = value => JSON.parse(JSON.stringify(value));

function page({ respond = async () => ({ ok: true }) } = {}) {
  const root = new Element("div"), body = new Element("body"), window = new Element("window");
  window.visualViewport = new Element("viewport"); window.innerHeight = 800;
  root.root = true; body.root = true;
  const document = {
    getElementById: () => root, createElement: tag => Object.assign(new Element(tag), { ownerDocument: document }),
    createElementNS: (_ns, tag) => Object.assign(new Element(tag), { ownerDocument: document }),
    createTextNode: text => new FakeText(text),
    addEventListener() {}, querySelectorAll: () => [], body, activeElement: body, documentElement: new Element("html"), title: "栖序", hidden: false,
  };
  root.ownerDocument = document; body.ownerDocument = document;
  const calls = [], intervals = [];
  const context = {
    document, window, location: { href: "https://example.invalid/", origin: "https://example.invalid", search: "", hash: "" },
    history: { replaceState() {} }, navigator: {}, URL, URLSearchParams, FormData, AbortController, Store,
    setTimeout: () => 0, clearTimeout() {}, setInterval: callback => { intervals.push(callback); return 0; }, clearInterval() {},
    onAccessLost() {}, invalidateRequests() {}, setRequestContext() {}, scopedURL: path => path,
    api: async (path, options) => { calls.push({ path, options }); return await respond(path, options); },
    toolLabel, expiresIn, applyProductTheme, createProductIcon, commandHints: () => [], matchMedia: () => ({ matches: false }), localStorage: { getItem() { return null; } },
  };
  runInNewContext(source + `
    renderLog = () => {};
    renderStatus = () => {};
    globalThis.page = {
      approvalNode, decide, expiryText, entrance,
      get store() { return store; },
      get settled() { return settled; }, set settled(value) { settled = value; },
      set ui(value) { ui = value; },
    };
  `, context);
  return { page: context.page, calls, intervals };
}

const soon = () => Date.now() / 1000 + 3600;
const question = (over = {}) => ({
  id: 12, tool: "demo/deploy", summary: "Which environment? [env: staging | production]",
  status: "pending", inline: true, expires_at: soon(), ...over,
});
const action = (over = {}) => ({ id: 7, tool: "shell", summary: "git push origin main", status: "pending", expires_at: soon(), ...over });

const buttons = card => elements(card).filter(item => item.tagName === "BUTTON");
const button = (card, label) => buttons(card).find(item => item.textContent === label);
const box = card => elements(card).find(item => item.tagName === "INPUT");

test("a question from a tool is drawn as a question: who asks, what, and a box for the answer", () => {
  const { page: p } = page();
  const card = p.approvalNode(question());
  assert.match(card.className, /\bquestion\b/);
  const html = toHtml(card);
  assert.match(html, /有问题问你/);
  assert.equal(elements(card).find(item => item.className === "tool").textContent, "demo/deploy", "the one that is asking is named as it is");
  assert.match(html, /#12/, "with the number to answer by");
  assert.match(html, /Which environment\?/);
  assert.ok(box(card), "there is a box to write in");
  assert.ok(button(card, "提交回答") && button(card, "拒绝"));
});

test("it does not ask for approval of an action: there is nothing to run", () => {
  const { page: p } = page();
  const html = toHtml(p.approvalNode(question()));
  assert.doesNotMatch(html, /需要你确认|批准执行/);
  assert.doesNotMatch(html, /note"[^>]*hidden/, "and no hidden reason box for a refusal");
});

test("the words written go with the yes, trimmed", async () => {
  const { page: p, calls } = page();
  const card = p.approvalNode(question());
  box(card).value = "  production  ";
  await button(card, "提交回答").fire("click"); await settle();
  assert.deepEqual(plain(calls), [{ path: "/api/approvals/12", options: { method: "POST", json: { decision: "approve", note: "production" } } }]);
});

test("an empty box is a plain yes, with no words", async () => {
  const { page: p, calls } = page();
  const card = p.approvalNode(question());
  await button(card, "提交回答").fire("click"); await settle();
  assert.deepEqual(plain(calls[0].options.json), { decision: "approve" });
});

test("the enter key in the box answers, like the button", async () => {
  const { page: p, calls } = page();
  const card = p.approvalNode(question());
  box(card).value = "staging";
  await box(card).fire("keydown", { key: "Enter" }); await settle();
  assert.deepEqual(plain(calls[0].options.json), { decision: "approve", note: "staging" });
  await box(card).fire("keydown", { key: "a" }); await settle();
  assert.equal(calls.length, 1, "any other key only types");
});

test("composition, consumed Enter and key repeats never approve a tool question", async () => {
  const { page: p, calls } = page();
  const card = p.approvalNode(question()), answer = box(card);
  answer.value = "线上";
  for (const extra of [{ isComposing: true }, { keyCode: 229 }, { defaultPrevented: true }, { repeat: true }]) {
    await answer.fire("keydown", { key: "Enter", ...extra });
  }
  assert.deepEqual(calls, []);
  await answer.fire("keydown", { key: "Enter" });
  await answer.fire("keydown", { key: "Enter" });
  await button(card, "拒绝").fire("click");
  assert.deepEqual(plain(calls.map(call => call.options.json)), [{ decision: "approve", note: "线上" }]);
});

test("detached, replaced and read-only tool questions cannot be answered from a retained handler", async () => {
  for (const change of ["detached", "replaced", "viewer", "answered"]) {
    const { page: p, calls } = page(), view = { composer: {} };
    p.ui = view;
    const card = p.approvalNode(question());
    if (change === "detached") card.isConnected = false;
    if (change === "replaced") p.ui = { composer: {} };
    if (change === "viewer") view.composer.readOnly = true;
    if (change === "answered") p.store.setApprovals([question({ status: "approved" })]);
    await box(card).fire("keydown", { key: "Enter" });
    await button(card, "拒绝").fire("click");
    assert.deepEqual(calls, [], change);
  }
});

test("refusing sends the no, and not what was typed", async () => {
  const { page: p, calls } = page();
  const card = p.approvalNode(question());
  box(card).value = "production";
  await button(card, "拒绝").fire("click"); await settle();
  assert.deepEqual(plain(calls[0].options.json), { decision: "deny" });
  assert.ok(buttons(card).every(item => item.disabled), "and it cannot be sent twice");
});

test("once it is answered it says so, without a box", () => {
  const { page: p } = page();
  const card = p.approvalNode(question({ status: "approved" }));
  const html = toHtml(card);
  assert.match(html, /已回答/);
  assert.doesNotMatch(html, /已批准/);
  assert.equal(box(card), undefined);
  assert.doesNotMatch(html, /answer-hint/, "and nothing left to explain about writing one");
  assert.equal(buttons(card).length, 0);
  assert.match(toHtml(p.approvalNode(question({ status: "denied" }))), /已拒绝/);
});

test("the newest word on a question is the one that is drawn", () => {
  const { page: p } = page();
  p.store.setApprovals([question({ status: "approved" })]);
  assert.match(toHtml(p.approvalNode(question())), /已回答/, "an old snapshot does not bring the box back");
});

test("an approval of an action is still the card it was", async () => {
  const { page: p, calls } = page();
  const card = p.approvalNode(action());
  assert.doesNotMatch(card.className, /\bquestion\b/);
  const html = toHtml(card);
  assert.match(html, /需要你确认/);
  assert.doesNotMatch(html, /有问题问你/);
  assert.ok(button(card, "批准执行"));
  await button(card, "批准执行").fire("click"); await settle();
  assert.deepEqual(plain(calls[0].options.json), { decision: "approve" });
  assert.match(toHtml(p.approvalNode(action({ status: "approved" }))), /已批准/);
});

// ---- what a real browser showed ------------------------------------------------------------------
// ---- 真实浏览器里看到的 ----
test("how to write several fields is said under the box, whole; the box says only what it is for", () => {
  const { page: p } = page();
  const card = p.approvalNode(question());
  // A long placeholder was cut off in the box on a narrow screen, and gone once a letter was typed.
  // 长占位符在窄屏上被框截断，而且一输入字母它就没了。
  assert.equal(box(card).getAttribute("placeholder"), "你的回答");
  const hint = elements(card).find(item => item.className === "answer-hint");
  assert.ok(hint, "the way to write it is on the card");
  assert.match(hint.textContent, /多个字段写成 名称=值，用分号隔开/);
  assert.match(hint.textContent, /留空表示同意/);
  assert.ok(hint.getAttribute("id"), "it can be pointed at");
  assert.equal(box(card).getAttribute("aria-describedby"), hint.getAttribute("id"), "so a screen reader reads it with the box");
});

test("each question has a hint of its own, so the box and its words stay together", () => {
  const { page: p } = page();
  const ids = [12, 13].map(id => elements(p.approvalNode(question({ id }))).find(item => item.className === "answer-hint").getAttribute("id"));
  assert.notEqual(ids[0], ids[1]);
});

test("a question nobody answers is let go, and says so in its own words, not those of an action", () => {
  const { page: p } = page();
  const now = Date.now() / 1000;
  const foot = card => elements(card).find(item => item.className === "expires");
  const ask = foot(p.approvalNode(question({ expires_at: now + 300 })));
  assert.match(ask.textContent, /内未回答，这个问题将被忽略/);
  assert.doesNotMatch(ask.textContent, /操作|确认/);
  assert.equal(ask.dataset.question, "1", "the clock that counts it down knows which kind it is");
  assert.match(p.expiryText(now - 5, true), /这个问题已过期，不会再等你回答/);
  // An action is counted down as it always was.
  // 操作的倒计时，和以前一样。
  const act = foot(p.approvalNode(action({ expires_at: now + 300 })));
  assert.match(act.textContent, /内未确认，本次操作将过期/);
  assert.equal(act.dataset.question, undefined);
  assert.match(p.expiryText(now - 5), /确认已过期，这次操作不会执行/);
});

test("the clock that counts the cards down keeps each kind in its own words", () => {
  const { page: p, intervals } = page();
  const now = Date.now() / 1000;
  const ask = p.approvalNode(question({ expires_at: now + 300 }));
  const act = p.approvalNode(action({ expires_at: now + 300 }));
  const log = new Element("div");
  log.append(ask, act);
  const counted = () => elements(log).filter(item => item.className === "expires");
  log.querySelectorAll = selector => (selector === ".expires[data-expires]" ? counted() : []);
  p.ui = { log };
  assert.equal(intervals.length, 1, "the page keeps one such clock");
  for (const node of counted()) node.textContent = "-";
  intervals[0]();
  const [asked, acted] = counted();
  assert.match(asked.textContent, /未回答，这个问题将被忽略/);
  assert.match(acted.textContent, /未确认，本次操作将过期/);
});

test("a message that was on the page when it opened does not arrive again when it is drawn once more", () => {
  const { page: p } = page();
  // Drawn with the opening screenful: no entrance.
  // 随第一屏画出来：没有入场动画。
  assert.equal(p.settled, false);
  assert.equal(p.entrance("t1"), false);
  p.settled = true;
  // Drawn again later (its approval was answered, a message came in after it): it stays where it is.
  // 之后又被重画（它的审批有了回答，后面来了一条消息）：它留在原处。
  assert.equal(p.entrance("t1"), false);
  // One that comes in after the page has settled arrives once, and only once.
  // 页面稳定之后才来的，入场一次，只一次。
  assert.equal(p.entrance("t2"), true);
  assert.equal(p.entrance("t2"), false);
});
