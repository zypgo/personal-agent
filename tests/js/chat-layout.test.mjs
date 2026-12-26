import assert from "node:assert/strict";
import { test } from "node:test";
import { FakeElement, elements, find } from "./fake_dom.mjs";
import { DOCK_MIN_PX, createChatLayout, createConversationSearch, recentQuestions } from "../../src/personal_agent/channels/web/static/chat-layout.js";

class Element extends FakeElement {
  constructor(tag) { super(tag); this.dataset = {}; this.hidden = false; this.inert = false; this.tabIndex = 0; this.id = ""; this.value = ""; }
  get childNodes() { return this.children; }
  select() { this.selected = true; }
  removeAttribute(name) { this.attrs.delete(name); }
  contains(other) { return other === this || elements(this).includes(other); }
  focus() { this.ownerDocument.activeElement = this; }
}

/**
 * A page with the pieces the layout is given, a storage that can be looked into, and a resize observer to drive.
 *
 * 一个页面，带着交给布局的那些部分、一个可以查看的存储，和一个可以驱动的尺寸观察器。
 */
function page({ stored, observer = true, storage = true } = {}) {
  const memory = new Map(stored ? [["pa-tasks-panel", stored]] : []);
  const watchers = [], view = {}, refreshed = [];
  if (storage) view.localStorage = { getItem: key => memory.get(key) ?? null, setItem: (key, value) => memory.set(key, value) };
  if (observer) view.ResizeObserver = class { constructor(callback) { this.callback = callback; this.closed = false; watchers.push(this); } observe() {} disconnect() { this.closed = true; } };
  const document = { activeElement: null, defaultView: view };
  document.createElement = tag => { const element = new Element(tag); element.ownerDocument = document; return element; };
  document.createElementNS = (_namespace, tag) => document.createElement(tag);
  const main = document.createElement("div"), chat = document.createElement("div"), board = document.createElement("div");
  const layout = createChatLayout({ document, main, chat, board, href: "/workbench#tasks", onRefresh: () => refreshed.push(true) });
  return { layout, document, main, chat, board, memory, watchers, refreshed };
}
const press = (target, event = "click", detail = {}) => target.listeners.get(event)({ preventDefault() { detail.prevented = true; }, ...detail });
const tabsOf = layout => Object.fromEntries(find(layout.tabs, "button").map(button => [button.dataset.view, button]));
const badges = root => elements(root).filter(item => item.className === "tasks-badge");
const busy = { needs: 1, active: 2, tasks: 3 };

test("a chat with nothing to show has no toggle, no tabs and no board in reach", () => {
  const p = page();
  assert.equal(p.layout.element.dataset.has, "false");
  assert.equal(p.layout.toggle.hidden, true); assert.equal(p.layout.tabs.hidden, true);
  assert.equal(p.layout.panel.inert, true); assert.equal(p.chat.inert, false);
  p.layout.resize(1400);
  assert.equal(p.layout.mode, "docked");
  assert.equal(p.layout.toggle.hidden, true, "nothing to fold when nothing is there");
  assert.equal(p.layout.open, false);
});

test("it is the chat's own width that decides, from 960px up", () => {
  const p = page();
  assert.equal(DOCK_MIN_PX, 960);
  p.layout.resize(DOCK_MIN_PX - 1); assert.equal(p.layout.mode, "tabs");
  p.layout.resize(DOCK_MIN_PX); assert.equal(p.layout.mode, "docked");
  p.layout.resize(DOCK_MIN_PX - 1); assert.equal(p.layout.mode, "tabs");
  p.layout.resize(1500);
  for (const odd of [NaN, 0, -5, Infinity, undefined, "wide"]) p.layout.resize(odd);
  assert.equal(p.layout.mode, "docked", "a width that is not a width changes nothing");
  assert.equal(p.layout.element.dataset.layout, "docked");
});

test("the browser's resize observer drives it, and destroying the layout lets go", () => {
  const p = page();
  assert.equal(p.watchers.length, 1);
  p.watchers[0].callback([{ contentRect: { width: 1200 } }]);
  assert.equal(p.layout.mode, "docked");
  p.watchers[0].callback([{ contentRect: { width: 500 } }]);
  assert.equal(p.layout.mode, "tabs");
  // 隐藏的页面报告不出宽度
  p.watchers[0].callback([{ contentRect: { width: 0 } }]); // a hidden page reports no width
  assert.equal(p.layout.mode, "tabs");
  p.layout.destroy();
  assert.equal(p.watchers[0].closed, true);
  p.layout.resize(1500); p.layout.update(busy); p.layout.show("tasks");
  assert.equal(p.layout.mode, "tabs", "a layout that is gone no longer reacts");
  assert.equal(p.layout.element.dataset.has, "false");
});

test("wide: the board sits beside the chat, open at first and folded with one press", () => {
  const p = page();
  p.layout.resize(1200); p.layout.update(busy);
  assert.equal(p.layout.element.dataset.layout, "docked"); assert.equal(p.layout.element.dataset.tasks, "open");
  assert.equal(p.layout.panel.inert, false); assert.equal(p.chat.inert, false);
  assert.equal(p.layout.toggle.hidden, false); assert.equal(p.layout.tabs.hidden, true);
  assert.equal(p.layout.toggle.getAttribute("aria-expanded"), "true");
  assert.equal(p.layout.toggle.getAttribute("aria-controls"), "tasks-panel");
  assert.equal(p.layout.toggle.getAttribute("aria-label"), "任务，1 件等你处理，2 件进行中");
  assert.deepEqual(badges(p.layout.toggle).map(item => [item.textContent, item.hidden]), [["2", false]], "the badge counts what is going");
  press(p.layout.toggle);
  assert.equal(p.layout.open, false); assert.equal(p.layout.element.dataset.tasks, "closed");
  assert.equal(p.layout.panel.inert, true, "a folded board is out of reach");
  assert.equal(p.layout.toggle.getAttribute("aria-expanded"), "false");
  assert.equal(p.memory.get("pa-tasks-panel"), "closed", "the person's choice is remembered");
  press(p.layout.toggle);
  assert.equal(p.layout.open, true); assert.equal(p.memory.get("pa-tasks-panel"), "open");
});

test("a board the person folded stays folded next time, but can be looked at for a moment", () => {
  const p = page({ stored: "closed" });
  p.layout.resize(1200); p.layout.update(busy);
  assert.equal(p.layout.open, false);
  p.layout.show("tasks"); // "go and handle it", a link, a notice / “去处理它”、一个链接、一条通知
  assert.equal(p.layout.open, true, "it opens for now");
  assert.equal(p.memory.get("pa-tasks-panel"), "closed", "without deciding for the person");
  p.layout.resize(700);
  assert.equal(p.layout.mode, "tabs");
  p.layout.resize(1200);
  assert.equal(p.layout.open, false, "and what was lent is given back when the layout changes");
});

test("with no more room than that the board is a second tab, and the chat is out of reach while it shows", () => {
  const p = page();
  p.layout.resize(700); p.layout.update(busy);
  const tabs = tabsOf(p.layout);
  assert.equal(p.layout.tabs.hidden, false); assert.equal(p.layout.toggle.hidden, true);
  assert.equal(p.layout.tabs.getAttribute("role"), "tablist");
  assert.deepEqual(Object.keys(tabs), ["chat", "tasks"]);
  assert.equal(tabs.chat.getAttribute("aria-selected"), "true"); assert.equal(tabs.tasks.getAttribute("aria-selected"), "false");
  assert.deepEqual([tabs.chat.tabIndex, tabs.tasks.tabIndex], [0, -1], "one stop for the keyboard, on the selected tab");
  assert.equal(p.layout.panel.inert, true); assert.equal(p.chat.inert, false);
  assert.equal(tabs.chat.getAttribute("aria-controls"), p.chat.id); assert.equal(tabs.tasks.getAttribute("aria-controls"), "tasks-panel");
  press(tabs.tasks);
  assert.equal(p.layout.view, "tasks"); assert.equal(p.layout.element.dataset.view, "tasks");
  assert.equal(p.chat.inert, true); assert.equal(p.layout.panel.inert, false);
  assert.equal(tabs.tasks.getAttribute("aria-selected"), "true"); assert.deepEqual([tabs.chat.tabIndex, tabs.tasks.tabIndex], [-1, 0]);
  assert.equal(p.layout.panel.getAttribute("role"), "tabpanel"); assert.equal(p.chat.getAttribute("role"), "tabpanel");
  assert.equal(p.layout.panel.getAttribute("aria-labelledby"), "chat-tab-tasks"); assert.equal(p.chat.getAttribute("aria-labelledby"), "chat-tab-chat");
  press(tabs.chat);
  assert.equal(p.layout.view, "chat"); assert.equal(p.chat.inert, false); assert.equal(p.layout.panel.inert, true);
});

test("only the board's tab carries a count, and only for what is going", () => {
  const p = page();
  p.layout.resize(700); p.layout.update({ needs: 3, active: 0, tasks: 3 });
  assert.equal(badges(tabsOf(p.layout).chat).length, 0, "the conversation's tab has no badge at all");
  assert.deepEqual(badges(tabsOf(p.layout).tasks).map(item => item.hidden), [true], "what waits for the person is the header's job");
  p.layout.update({ needs: 3, active: 4, tasks: 7 });
  assert.deepEqual(badges(tabsOf(p.layout).tasks).map(item => [item.textContent, item.hidden]), [["4", false]]);
  assert.equal(tabsOf(p.layout).tasks.getAttribute("aria-label"), "任务，3 件等你处理，4 件进行中");
  p.layout.update({ needs: 0, active: 0, tasks: 2 });
  assert.equal(tabsOf(p.layout).tasks.getAttribute("aria-label"), "任务");
});

test("the arrow keys, Home and End move between the two tabs, and other keys are left alone", () => {
  const p = page();
  p.layout.resize(700); p.layout.update(busy);
  const tabs = tabsOf(p.layout);
  const sent = name => { const detail = { key: name }; press(p.layout.tabs, "keydown", detail); return detail; };
  assert.equal(sent("ArrowRight").prevented, true);
  assert.equal(p.layout.view, "tasks"); assert.equal(p.document.activeElement, tabs.tasks, "focus follows the tab");
  assert.equal(sent("ArrowRight").prevented, true); assert.equal(p.layout.view, "chat", "it wraps round");
  assert.equal(sent("ArrowLeft").prevented, true); assert.equal(p.layout.view, "tasks");
  assert.equal(sent("Home").prevented, true); assert.equal(p.layout.view, "chat"); assert.equal(p.document.activeElement, tabs.chat);
  assert.equal(sent("End").prevented, true); assert.equal(p.layout.view, "tasks");
  for (const other of ["Tab", "Enter", "ArrowUp", "a"]) assert.equal(sent(other).prevented, undefined, `${other} keeps its own job`);
  assert.equal(p.layout.view, "tasks");
});

test("when the board empties, the person is not left on a tab with nothing in it", () => {
  const p = page();
  p.layout.resize(700); p.layout.update(busy); p.layout.show("tasks");
  assert.equal(p.layout.view, "tasks");
  p.layout.update({ needs: 0, active: 0, tasks: 0 });
  assert.equal(p.layout.view, "chat"); assert.equal(p.chat.inert, false); assert.equal(p.layout.tabs.hidden, true);
  p.layout.show("tasks");
  assert.equal(p.layout.view, "chat", "and cannot be sent to an empty board");
  assert.equal(p.chat.getAttribute("role"), null, "the tab roles go with the tabs");
});

test("going between wide and narrow does not carry a tab or a borrowed board across", () => {
  const p = page();
  p.layout.resize(700); p.layout.update(busy); p.layout.show("tasks");
  p.layout.resize(1200);
  assert.equal(p.layout.element.dataset.layout, "docked"); assert.equal(p.chat.inert, false, "wide has no hidden chat");
  assert.equal(p.layout.panel.getAttribute("role"), null);
  assert.equal(p.layout.panel.getAttribute("aria-labelledby"), "tasks-panel-title");
});

test("folding the board with focus inside it puts focus back on the button that opens it", () => {
  const p = page();
  p.layout.resize(1200); p.layout.update(busy);
  const fold = find(p.layout.panel, "button").find(button => button.getAttribute("aria-label") === "收起任务面板");
  p.document.activeElement = fold;
  press(fold);
  assert.equal(p.layout.open, false); assert.equal(p.document.activeElement, p.layout.toggle);
  p.document.activeElement = p.main; p.layout.setOpen(true); p.layout.setOpen(false);
  assert.equal(p.document.activeElement, p.main, "focus elsewhere is left where it was");
});

test("the board's frame has a refresh button, a fold button and the way to the full page", () => {
  const p = page();
  const names = find(p.layout.panel, "button").map(button => button.getAttribute("aria-label"));
  assert.deepEqual(names, ["刷新任务", "收起任务面板"]);
  press(find(p.layout.panel, "button")[0]); assert.deepEqual(p.refreshed, [true]);
  const link = find(p.layout.panel, "a")[0];
  assert.equal(link.href, "/workbench#tasks"); assert.equal(link.textContent, "打开完整的任务页");
  assert.ok(p.layout.panel.children[1].contains(link), "the link is the last thing in the scrolling part, not a bar of its own");
  assert.equal(p.layout.element.children[0], p.main); assert.equal(p.layout.element.children[1], p.layout.panel);
  assert.equal(p.layout.panel.getAttribute("aria-labelledby"), "tasks-panel-title");
});

test("without a link the frame has no empty bar, and fold buttons exist only beside the chat", () => {
  const document = { activeElement: null, defaultView: {} };
  document.createElement = tag => { const element = new Element(tag); element.ownerDocument = document; return element; };
  document.createElementNS = (_namespace, tag) => document.createElement(tag);
  const layout = createChatLayout({ document, main: document.createElement("div"), chat: document.createElement("div"), board: document.createElement("div") });
  assert.equal(find(layout.panel, "a").length, 0);
  const fold = find(layout.panel, "button").find(button => button.getAttribute("aria-label") === "收起任务面板");
  layout.resize(700); assert.equal(fold.hidden, true, "narrow: the tab is the way out");
  layout.resize(1200); assert.equal(fold.hidden, false);
});

test("storage that fails or is missing never stops the board from working", () => {
  const missing = page({ storage: false });
  missing.layout.resize(1200); missing.layout.update(busy);
  assert.equal(missing.layout.open, true);
  press(missing.layout.toggle); assert.equal(missing.layout.open, false, "the choice holds for this visit");
  const broken = page();
  broken.watchers.length = 0;
  Object.defineProperty(broken.document.defaultView, "localStorage", { get() { throw new Error("blocked"); } });
  assert.doesNotThrow(() => { broken.layout.resize(1200); broken.layout.update(busy); press(broken.layout.toggle); });
});

test("a value it did not write is not taken for a choice", () => {
  const p = page({ stored: "banana" });
  p.layout.resize(1200); p.layout.update(busy);
  assert.equal(p.layout.open, true);
});

test("keyboard tab navigation leaves active input composition and handled keys alone", () => {
  const { layout } = page();
  layout.resize(390);
  layout.update(busy);
  for (const data of [{ isComposing: true }, { keyCode: 229 }, { defaultPrevented: true }]) {
    press(layout.tabs, "keydown", { key: "ArrowRight", ...data });
    assert.equal(layout.view, "chat");
  }
});

function historyPage(load = async () => true) {
  const { document, memory } = page();
  const highlights = new Map(), rows = [], jumps = [];
  document.defaultView.CSS = { highlights };
  document.defaultView.Highlight = class { constructor(range) { this.range = range; } };
  document.createRange = () => ({
    setStart(node, offset) { this.start = [node.textContent, offset]; },
    setEnd(node, offset) { this.end = [node.textContent, offset]; },
  });
  const make = (name, text = "", cls = "") => {
    const node = document.createElement(name);
    node.value = ""; node.textContent = text; node.className = cls;
    return node;
  };
  const row = (id, ...content) => {
    const node = make("article"), body = make("div", "", "body");
    node.isConnected = true;
    node.querySelector = selector => selector === ".body" ? body : null;
    node.classList = new Set();
    node.classList.remove = node.classList.delete;
    body.append(...content);
    node.append(body, make("span", "不应检索的时间戳", "meta"));
    rows.push({ id, node });
    return node;
  };
  const session = { document, memory, highlights, rows, jumps, make, row, more: true };
  const search = createConversationSearch({
    document, rows: () => rows, hasMore: () => session.more,
    loadMore: () => load(session), locate: (...args) => jumps.push(args),
  });
  const [field, previous, next, close] = search.element.children;
  const [count, older] = search.element.children.at(-1).children;
  const query = text => { field.value = text; press(field, "input"); };
  const key = (key, data = {}) => press(search.element, "keydown", { key, target: field, ...data });
  const origin = make("button");
  search.open(origin);
  return { ...session, search, field, previous, next, close, count, older, query, key, origin };
}

test("find stays in visible message text and reaches a match across inline formatting", () => {
  const h = historyPage(), { make } = h;
  const hidden = make("p", "隐藏段落"); hidden.hidden = true;
  const link = make("a", "网页"); link.setAttribute("href", "https://secret.invalid");
  const newest = h.row(7, "开头", make("strong", "核对"), "清单和核对清单", link,
    make("button", "复制代码"), hidden, make("div", "待审批", "approval"), make("section", "文档名", "artifact"));
  const oldest = h.row(3, "请核对清单");
  assert.equal(h.document.activeElement, h.field);
  for (const text of ["隐藏段落", "复制代码", "secret.invalid", "不应检索", "待审批", "文档名"]) {
    h.query(text);
    assert.equal(h.jumps.length, 0);
    assert.match(h.count.textContent, /未找到/);
  }
  h.query("核对清单");
  assert.equal(h.count.textContent, "第 1 条，共 2 条");
  assert.equal(h.jumps[0][0], newest);
  assert.deepEqual(h.highlights.get("conversation-match").range.start, ["核对", 0]);
  assert.deepEqual(h.jumps[0][2].end, ["清单和核对清单", 2]);
  for (const flag of [{ keyCode: 229 }, { isComposing: true }, { repeat: true }, { defaultPrevented: true }]) h.key("Enter", flag);
  assert.equal(h.jumps.length, 1);
  h.key("Enter");
  assert.equal(h.jumps.at(-1)[0], oldest);
  h.key("Enter", { shiftKey: true });
  assert.equal(h.jumps.at(-1)[0], newest);
  press(h.previous);
  assert.ok(oldest.classList.has("search-match"));
  press(h.next);
  assert.ok(newest.classList.has("search-match"));
  h.key("Escape");
  assert.equal(h.jumps.at(-1)[1], true);
  assert.equal(h.field.value, "");
  assert.equal(h.highlights.size, 0);
  assert.ok(!newest.classList.has("search-match"));
  assert.equal(h.search.element.hidden, true);
  assert.equal(h.memory.size, 0);
});

test("earlier history is explicit and a late page cannot steal a new search or a closed view", async () => {
  let finish, calls = 0;
  const h = historyPage(() => { calls++; return new Promise(resolve => { finish = resolve; }); });
  const first = h.row(6, "Project notes");
  h.query("project");
  assert.equal(calls, 0);
  const page1 = press(h.older);
  await press(h.older);
  assert.equal(calls, 1);
  const second = h.row(2, "PROJECT minutes");
  finish(true);
  await page1;
  assert.equal(h.jumps.at(-1)[0], second);
  const page2 = press(h.older);
  h.query("notes");
  h.row(1, "More notes");
  finish(true); await page2;
  assert.equal(h.jumps.at(-1)[0], first);
  const page3 = press(h.older);
  h.search.destroy();
  finish(true); await page3;
  press(h.next);
  h.search.open(h.origin);
  assert.equal(h.jumps.length, 3);
  assert.equal(h.highlights.size, 0);
  assert.equal(h.search.element.hidden, true);
  assert.equal(h.count.textContent, "");
});

test("failed history lookup is retryable in place and restores the trigger without a hit", async () => {
  const h = historyPage(async () => false);
  h.query("missing");
  await press(h.older);
  assert.equal(h.older.disabled, false);
  assert.match(h.count.textContent, /重试/);
  press(h.close);
  assert.equal(h.document.activeElement, h.origin);
});

test("recent questions require an explicit author, a known message shape and plain prose", () => {
  const store = { principalId: "alice", order: [], turns: new Map() };
  const push = (text, meta = {}, fields = {}) => {
    const id = store.order.push(store.order.length + 1);
    store.turns.set(id, { id, text, direction: "in", kind: "message", channel: "web",
      meta: { principal_id: "alice", ...meta }, ...fields });
  };
  for (let i = 1; i <= 6; i++) push("行程 " + i, { membership_version: 1, principal_version: 2, client_request_id: "web-" + i });
  push("  分工   与日程  ");
  push("需要按周梳理的项目准备工作和主持人及记录人确认的事项清单请再复核一遍");
  for (const text of ["/approve 1", "密钥", "配对码", "PIN 2345", "API key", "SECRET", "123456", "ab1234567890abcdef",
    "https://private.invalid", "private.invalid", "138 1234 5678", "恢复码小写", "多行\n不显示", "正文".repeat(150)]) push(text);
  for (const meta of [{ principal_id: "bob" }, { principal_id: "" }, { voice: true }, { forwarded: true },
    { attachments: [{}] }, { hidden: true }, { unknown: "other" }]) push("不可见", meta);
  for (const fields of [{ direction: "out" }, { channel: "telegram" }, { hidden: true }, { private: true }, { meta: null }, { kind: "notice" }, { approvals: [{}] }]) push("不可见", {}, fields);
  assert.deepEqual(recentQuestions(store, "bob"), []);
  const labels = recentQuestions(store, "alice");
  assert.deepEqual(labels.map(row => row.id), [8, 7, 6, 5, 4]);
  assert.match(labels[0].label, /…$/);
  assert.equal(labels[1].label, "分工 与日程");
  assert.equal(JSON.stringify(labels).includes("web-"), false);
});
