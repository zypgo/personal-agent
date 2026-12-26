import assert from "node:assert/strict";
import { test } from "node:test";
import { FakeElement, elements, find, toHtml } from "./fake_dom.mjs";
import { applyProductTheme, createAgentAvatar, createAgentMark, createProductIcon, createProductShell, createStepBar, createTaskGlyph } from "../../src/personal_agent/channels/web/static/product-shell.js";

class Element extends FakeElement {
  constructor(tag, doc) {
    super(tag); this.ownerDocument = doc; this.dataset = {}; this.hidden = false; this.disabled = false;
    this.style = { setProperty(name, value) { this[name] = value; }, removeProperty(name) { delete this[name]; } };
    const change = (name, present) => { const names = new Set(this.className.split(/\s+/).filter(Boolean)); if (present) names.add(name); else names.delete(name); this.className = [...names].join(" "); };
    this.classList = { add: name => change(name, true), remove: name => change(name, false), toggle: (name, value) => change(name, value) };
  }
  append(...kids) { for (const kid of kids) { if (kid?.parentNode) kid.remove(); } super.append(...kids); for (const child of this.children) child.parentNode = this; }
  replaceChildren(...kids) { for (const child of this.children) child.parentNode = null; this.children = []; this.append(...kids); }
  showModal() { this.open = true; }
  close() { this.open = false; this.listeners.get("close")?.(); }
  click() { click(this); }
  scrollIntoView(options) { this.scrolled = options; }
  before(kid) { const parent = this.parentNode; const index = parent.children.indexOf(this); kid.parentNode = parent; parent.children.splice(index, 0, kid); }
  remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(child => child !== this); this.parentNode = null; }
  removeAttribute(name) { this.attrs.delete(name); }
  contains(other) { return this === other || elements(this).includes(other); }
  focus() { this.ownerDocument.activeElement = this; }
  closest(selector) { for (let item = this; item; item = item.parentNode) if (selector === "[hidden]" && item.hidden) return item; return null; }
  querySelectorAll() { return elements(this).filter(item => ["BUTTON", "SELECT", "INPUT", "SUMMARY"].includes(item.tagName) || item.tagName === "A" && item.hasAttribute("href") || item.hasAttribute("tabindex")); }
}
function setup({ narrow = false, stored, unavailable = false, navigate = true, lang = "zh-CN", theme, ...options } = {}) {
  const data = new Map(stored ? [["pa-navigation", stored]] : []), listeners = new Map(), mediaListeners = new Map(), calls = [];
  if (theme) data.set("pa-theme", theme);
  const media = { matches: narrow, addEventListener: (type, callback) => mediaListeners.set(type, callback), removeEventListener: type => mediaListeners.delete(type) };
  const document = { activeElement: null, addEventListener: (type, callback) => listeners.set(type, callback), removeEventListener: type => listeners.delete(type) };
  document.createElement = tag => new Element(tag, document);
  document.createElementNS = (_, tag) => document.createElement(tag);
  document.documentElement = document.createElement("html"); document.body = document.createElement("body");
  document.documentElement.lang = lang;
  const colors = ["#FFFFFF", "#12141C"].map(content => Object.assign(document.createElement("meta"), { content }));
  const viewport = new Map();
  document.querySelector = query => query === "dialog[open]" && find(document.body, "dialog").find(d => d.open);
  document.querySelectorAll = query => query === 'meta[name="theme-color"]' ? colors :
    query === "[data-product-theme]" ? elements(document.body).filter(el => el.dataset.productTheme) : [];
  const visualViewport = { height: 722, offsetTop: 12, scale: 1,
    addEventListener: (type, callback) => viewport.set(type, callback), removeEventListener: type => viewport.delete(type) };
  document.defaultView = { visualViewport, matchMedia: () => media, localStorage: { getItem: key => { if (unavailable) throw Error("blocked"); return data.get(key); }, setItem: (key, value) => { if (unavailable) throw Error("blocked"); data.set(key, value); } } };
  const content = document.createElement("main"), select = document.createElement("select");
  document.body.append(content);
  let space = "个人 project";
  const shell = createProductShell({ document, content, current: "chat", spaceControl: select, resolve: path => { const url = new URL(path, "https://example.invalid"); url.searchParams.set("space", space); return url.pathname + url.search; }, onNavigate: navigate ? key => calls.push(key) : undefined, ...options });
  content.append(shell.toggle, shell.commandButton);
  const drawer = find(shell.element, "aside")[0], overlay = elements(shell.element).find(item => item.className === "product-drawer-overlay"), nav = find(shell.element, "nav")[0];
  return { document, content, shell, drawer, overlay, nav, data, calls, listeners, mediaListeners, colors, viewport, resize: value => { media.matches = value; mediaListeners.get("change")?.(); }, setSpace: value => { space = value; } };
}
function click(element, extra = {}) { const event = { defaultPrevented: false, button: 0, preventDefault() { this.defaultPrevented = true; }, ...extra }; element.listeners.get("click")(event); return event; }
function key(s, value, extra = {}) { const event = { key: value, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...extra }; s.listeners.get("keydown")?.(event); return event; }

test("chat is the first destination and all existing tools retain their scoped deep links", () => {
  const s = setup();
  const links = find(s.nav, "a");
  assert.deepEqual(links.map(item => item.textContent), ["对话", "任务", "知识库", "助手与连接", "项目与成员", "设备与账号"]);
  assert.equal(links[0].getAttribute("aria-current"), "page");
  for (const [index, tab] of ["", "tasks", "knowledge", "agents", "spaces", "devices"].entries()) {
    const url = new URL(links[index].getAttribute("href"), "https://example.invalid");
    assert.equal(url.pathname, index ? "/workspace" : "/");
    assert.equal(url.searchParams.get("tab"), tab || null);
    assert.equal(url.searchParams.get("space"), "个人 project");
  }
  s.setSpace("new-space"); s.shell.setContext({ name: "新用户", space: "新空间", role: "成员" });
  assert.ok(find(s.nav, "a").every(link => link.getAttribute("href").includes("space=new-space")));
});

test("the drawer opens with the product's name beside its mark, and the owner's name below", () => {
  const s = setup();
  const brand = find(s.shell.element, "a").find(item => item.className === "product-brand");
  assert.equal(brand.textContent, "栖序");
  assert.equal(brand.getAttribute("aria-label"), "栖序 Qixu · 对话");
  assert.equal(brand.children[0].className, "product-mark");
  const identity = elements(s.shell.element).find(item => item.className === "product-identity");
  assert.equal(identity.hidden, true, "an unknown owner should not duplicate the brand");
  s.shell.setContext({ name: "Alex", space: "家", role: "主人" });
  assert.equal(identity.hidden, false);
  assert.equal(find(identity, "strong")[0].textContent, "Alex");
  assert.equal(identity.children[0].textContent, "A");
});

test("the Q retains two separate paths and the existing accessible status contract", () => {
  const doc = { createElement: tag => new Element(tag, doc), createElementNS: (_, tag) => new Element(tag, doc) };
  const mark = createAgentMark(doc, "tile", "busy");
  assert.equal(mark.className, "product-mark tile");
  assert.equal(mark.getAttribute("aria-hidden"), "true");
  assert.equal(mark.getAttribute("data-state"), "busy");
  const svg = find(mark, "svg")[0];
  assert.equal(svg.getAttribute("viewBox"), "64 64 384 384");
  assert.deepEqual(find(svg, "path").map(path => path.getAttribute("class")), ["mark-orbit", "mark-leaf"]);
  assert.equal(createAgentMark(doc).hasAttribute("data-state"), false);
  assert.equal(createAgentMark(doc).className, "product-mark");
});

test("a task's round sign says its tone with a picture as well as a colour", () => {
  const doc = { createElement: tag => new Element(tag, doc), createElementNS: (_, tag) => new Element(tag, doc) };
  for (const tone of ["needs", "good", "bad", "idle", "live"]) {
    const sign = createTaskGlyph(doc, tone);
    assert.equal(sign.className, "task-glyph"); assert.equal(sign.dataset.tone, tone); assert.equal(sign.getAttribute("aria-hidden"), "true");
    assert.equal(find(sign, "svg").length, 1, `${tone}: colour is never the only signal`);
  }
  const paths = ["needs", "good", "bad", "idle", "live"].map(tone => find(createTaskGlyph(doc, tone), "path")[0].getAttribute("d"));
  assert.equal(new Set(paths).size, 5, "all five states are distinguishable even without colour or motion");
  assert.equal(find(createTaskGlyph(doc, "unheard-of"), "svg").length, 0, "a tone it does not know is a plain dot, not a crash");
});

test("the step bar is one block per step in the tone of that step, with a label for screen readers", () => {
  const doc = { createElement: tag => new Element(tag, doc), createElementNS: (_, tag) => new Element(tag, doc) };
  const bar = createStepBar(doc, { finished: 1, total: 3, tones: ["good", "live", "idle"] }, "已验收");
  assert.equal(bar.className, "task-steps"); assert.equal(bar.getAttribute("role"), "img"); assert.equal(bar.getAttribute("aria-label"), "已验收 1 / 3 步");
  assert.deepEqual(find(bar, "i").map(item => item.dataset.tone), ["good", "live", "idle"]);
  const long = createStepBar(doc, { finished: 0, total: 20, tones: Array.from({ length: 20 }, () => "idle") }, "已完成");
  assert.equal(find(long, "i").length, 16, "a very long task still fits in a row"); assert.equal(long.getAttribute("aria-label"), "已完成 0 / 20 步", "though the words give the whole count");
});

test("desktop collapse persists only its layout choice and removes hidden navigation from focus", () => {
  const s = setup(); assert.equal(s.shell.element.dataset.drawerOpen, "true");
  click(s.shell.toggle);
  assert.equal(s.drawer.inert, true); assert.equal(s.drawer.getAttribute("aria-hidden"), "true");
  assert.equal(s.shell.toggle.getAttribute("aria-expanded"), "false");
  assert.equal(s.data.get("pa-navigation"), "collapsed");
  s.shell.setContext({ name: "<img src=x>", space: "私密名称", role: "负责人" });
  assert.equal(s.data.size, 1); assert.match(toHtml(s.drawer), /&lt;img src=x&gt;/);
  const restored = setup({ stored: s.data.get("pa-navigation") }); assert.equal(restored.drawer.inert, true);
});

test("mobile starts closed, traps focus while open, and Escape restores the menu button", () => {
  const s = setup({ narrow: true }); assert.equal(s.drawer.inert, true); assert.equal(s.content.inert, false);
  click(s.shell.toggle);
  assert.equal(s.drawer.getAttribute("aria-modal"), "true"); assert.equal(s.content.inert, true); assert.equal(s.overlay.hidden, false);
  const focusable = s.drawer.querySelectorAll(), first = focusable[0], last = focusable.at(-1);
  last.focus(); assert.equal(key(s, "Tab").defaultPrevented, true); assert.equal(s.document.activeElement, first);
  first.focus(); key(s, "Tab", { shiftKey: true }); assert.equal(s.document.activeElement, last);
  assert.equal(key(s, "Escape").defaultPrevented, true);
  assert.equal(s.document.activeElement, s.shell.toggle); assert.equal(s.content.inert, false); assert.equal(s.overlay.hidden, true);
  assert.equal(s.data.size, 0, "a mobile overlay must not overwrite the desktop preference");
});

test("overlay dismiss and a viewport change never strand focus inside a closed drawer", () => {
  const s = setup({ narrow: true }); click(s.shell.toggle); click(s.overlay);
  assert.equal(s.document.activeElement, s.shell.toggle);
  s.resize(false); assert.equal(s.drawer.inert, false);
  find(s.nav, "a")[1].focus(); s.resize(true);
  assert.equal(s.drawer.inert, true); assert.equal(s.document.activeElement, s.shell.toggle);
  assert.equal(s.content.inert, false);
});

test("tool navigation closes the mobile overlay and keeps modified clicks and chat links native", () => {
  const s = setup({ narrow: true }), links = find(s.nav, "a");
  click(s.shell.toggle); assert.equal(click(links[2]).defaultPrevented, true);
  assert.deepEqual(s.calls, ["knowledge"]); assert.equal(s.content.inert, false);
  assert.equal(click(links[0]).defaultPrevented, false);
  assert.equal(click(links[1], { ctrlKey: true }).defaultPrevented, false);
  assert.deepEqual(s.calls, ["knowledge"]);
  s.shell.setActive("knowledge"); assert.equal(links[2].getAttribute("aria-current"), "page"); assert.equal(links[0].getAttribute("aria-current"), null);
});

test("unavailable storage leaves navigation usable and destroy removes global listeners", () => {
  const s = setup({ unavailable: true, narrow: true });
  click(s.shell.toggle); assert.equal(s.content.inert, true);
  s.shell.destroy(); assert.equal(s.content.inert, false); assert.equal(s.listeners.size, 0); assert.equal(s.mediaListeners.size, 0);
  assert.ok(!s.document.body.className.includes("product-menu-open"));
});

test("on a wide screen the drawer takes focus when it opens and the bar's button gets it back when it closes", () => {
  const s = setup({ stored: "collapsed" }); assert.equal(s.shell.element.dataset.drawerOpen, "false");
  click(s.shell.toggle);
  assert.equal(s.shell.element.dataset.drawerOpen, "true");
  const close = elements(s.drawer).find(item => item.className === "product-drawer-close");
  assert.equal(s.document.activeElement, close, "the bar's own button is hidden while the drawer is open, so focus must move with it");
  click(close);
  assert.equal(s.shell.element.dataset.drawerOpen, "false"); assert.equal(s.document.activeElement, s.shell.toggle);
});

const touch = extra => ({ pointerType: "touch", isPrimary: true, pointerId: 1, clientX: 0, clientY: 0, timeStamp: 0, target: null, ...extra });
// A finger: down at the first point, moving through the rest, up at the last. Points are [x, y, ms].
// 一根手指：在第一个点按下，经过其余的点移动，在最后一个点抬起。点的形式是 [x, y, ms]。
function swipe(s, points, extra = {}) {
  const at = ([clientX, clientY, timeStamp]) => touch({ clientX, clientY, timeStamp, ...extra });
  s.listeners.get("pointerdown")(at(points[0]));
  for (const point of points.slice(1)) s.listeners.get("pointermove")(at(point));
  s.listeners.get("pointerup")(at(points.at(-1)));
}
const isOpen = s => s.shell.element.dataset.drawerOpen;

test("a finger pulls the drawer open or pushes it shut by how far it went, or how fast", () => {
  const s = setup({ narrow: true });
  swipe(s, [[100, 300, 0], [150, 302, 300], [200, 303, 600]]);
  assert.equal(isOpen(s), "false", "a short, slow drag springs back");
  swipe(s, [[100, 300, 0], [200, 302, 300], [300, 303, 600]]);
  assert.equal(isOpen(s), "true", "past halfway it stays open");
  assert.equal(s.shell.element.dataset.dragging, undefined);
  assert.equal(s.document.activeElement, null, "a finger needs no focus ring");
  swipe(s, [[250, 300, 0], [240, 301, 300], [230, 302, 600]]);
  assert.equal(isOpen(s), "true", "a short drag back leaves it open");
  swipe(s, [[250, 300, 0], [220, 301, 20], [190, 302, 40]]);
  assert.equal(isOpen(s), "false", "a quick flick toward the edge closes it however short");
  swipe(s, [[100, 300, 0], [130, 301, 20], [160, 302, 40]]);
  assert.equal(isOpen(s), "true", "and a quick flick the other way opens it");
});

test("a drag that belongs to something else never moves the drawer", () => {
  const s = setup({ narrow: true });
  swipe(s, [[10, 300, 0], [200, 302, 100], [300, 303, 200]]);
  assert.equal(isOpen(s), "false", "the screen edge is kept for the browser's own back gesture");
  const field = { closest: selector => (selector.includes("textarea") ? {} : null) };
  swipe(s, [[100, 300, 0], [200, 302, 100], [300, 303, 200]], { target: field });
  assert.equal(isOpen(s), "false", "fields, code blocks and tables scroll sideways themselves");
  swipe(s, [[100, 300, 0], [110, 340, 50], [120, 380, 100]]);
  assert.equal(isOpen(s), "false", "a mostly vertical drag is the page scrolling");
  swipe(s, [[100, 300, 0], [200, 302, 100], [300, 303, 200]], { pointerType: "mouse" });
  swipe(s, [[100, 300, 0], [200, 302, 100], [300, 303, 200]], { isPrimary: false });
  assert.equal(isOpen(s), "false", "only the first finger counts");
  const desktop = setup();
  swipe(desktop, [[100, 300, 0], [200, 302, 100], [10, 303, 200]]);
  assert.equal(isOpen(desktop), "true", "the sidebar on a wide screen is not a gesture");
});

test("an interrupted drag leaves the drawer as it was", () => {
  const s = setup({ narrow: true });
  s.listeners.get("pointerdown")(touch({ clientX: 100, clientY: 300, timeStamp: 0 }));
  s.listeners.get("pointermove")(touch({ clientX: 220, clientY: 302, timeStamp: 100 }));
  assert.equal(s.shell.element.dataset.dragging, "true"); assert.equal(s.overlay.hidden, false);
  s.listeners.get("pointercancel")(touch({ clientX: 220, clientY: 302, timeStamp: 120 }));
  assert.equal(isOpen(s), "false"); assert.equal(s.shell.element.dataset.dragging, undefined);
  s.shell.destroy(); assert.equal(s.listeners.size, 0);
});

test("changing the viewport during a drag discards its partial position and accepts a new gesture", () => {
  const s = setup({ narrow: true });
  s.listeners.get("pointerdown")(touch({ clientX: 100, clientY: 300, timeStamp: 0 }));
  s.listeners.get("pointermove")(touch({ clientX: 220, clientY: 302, timeStamp: 100 }));
  assert.equal(s.shell.element.dataset.dragging, "true");
  assert.equal(s.shell.element.style["--drawer-p"], "0.375");
  s.resize(false);
  assert.equal(s.shell.element.dataset.dragging, undefined);
  assert.equal(s.shell.element.style["--drawer-p"], undefined);
  assert.equal(isOpen(s), "true");
  s.resize(true);
  assert.equal(isOpen(s), "false");
  swipe(s, [[100, 300, 200], [200, 302, 500], [300, 303, 800]], { pointerId: 2 });
  assert.equal(isOpen(s), "true", "a gesture interrupted by rotation cannot keep the next finger locked out");
});

const byClass = (root, name) => elements(root).find(item => item.className === name);
const commandsOf = s => {
  const dialog = byClass(s.shell.element, "product-commands");
  const input = find(dialog, "input")[0];
  const rows = () => elements(dialog).filter(row => row.getAttribute("role") === "option");
  const type = value => { input.value = value; input.listeners.get("input")(); };
  const press = (key, extra = {}) => {
    const event = {
      key, target: s.document.activeElement, preventDefault() { this.prevented = true; },
      stopPropagation() { this.stopped = true; }, ...extra,
    };
    dialog.listeners.get("keydown")(event);
    assert.equal(event.stopped, true, "the underlying page never receives a palette key");
    return event;
  };
  return { dialog, input, rows, type, press };
};

test("linked assistants have distinct decorative avatars and unknown kinds fall back to the link", () => {
  const { document: doc } = setup();
  const avatar = kind => createAgentAvatar(doc, kind, "compact");
  const path = node => find(node, "path")[0].getAttribute("d");
  const icons = ["personal_agent", "codex", "cursor", "muse", "grok", "unknown"].map(avatar);
  assert.equal(new Set(icons.map(path)).size, 6);
  assert.equal(find(icons[0], "path").length, 2);
  for (const icon of icons) {
    assert.equal(icon.className, "product-agent-avatar compact");
    assert.equal(icon.getAttribute("aria-hidden"), "true");
    assert.equal(icon.textContent, "");
    assert.equal(find(icon, "svg")[0].getAttribute("focusable"), "false");
  }
  for (const kind of ["constructor", "__proto__", "", null]) {
    assert.equal(path(avatar(kind)), path(createProductIcon(doc, "agents")));
    assert.equal(path(createProductIcon(doc, kind)), path(createProductIcon(doc, "chat")));
  }
  for (const name of ["command", "search", "quote", "pause", "clip", "eyeOff", "filter", "users", "file", "arrowDown", "chevronDown", "chevronRight"]) {
    assert.notEqual(path(createProductIcon(doc, name)), path(createProductIcon(doc, "chat")), name);
  }
});

test("appearance updates the shared document, both theme colours and pressed controls without persisting other state", () => {
  const s = setup({ theme: "dark" });
  const buttons = s.document.querySelectorAll("[data-product-theme]");
  const pressed = () => buttons.filter(el => el.getAttribute("aria-pressed") === "true").map(el => el.dataset.productTheme);
  assert.deepEqual(pressed(), ["dark"]); assert.deepEqual(s.colors.map(item => item.content), ["#12141C", "#12141C"]);
  click(buttons[1]);
  assert.equal(s.document.documentElement.dataset.theme, "light");
  assert.deepEqual(pressed(), ["light"]); assert.deepEqual(s.colors.map(item => item.content), ["#FFFFFF", "#FFFFFF"]);
  assert.deepEqual([...s.data], [["pa-theme", "light"]]);
  applyProductTheme(s.document, "<script>");
  assert.deepEqual(pressed(), ["auto"]); assert.deepEqual(s.colors.map(item => item.content), ["#FFFFFF", "#12141C"]);
  assert.deepEqual([...s.data], [["pa-theme", "light"]], "applying a theme alone never writes storage");
  const restricted = setup({ unavailable: true });
  click(restricted.document.querySelectorAll("[data-product-theme]")[2]);
  assert.equal(restricted.document.documentElement.dataset.theme, "dark");
  assert.equal(restricted.data.size, 0);
});

test("the command shortcut is scoped to the top layer and never overrides composition or another modal", () => {
  const s = setup({ narrow: true });
  for (const extra of [{}, { ctrlKey: true, isComposing: true }, { metaKey: true, keyCode: 229 }, { metaKey: true, altKey: true }, { ctrlKey: true, repeat: true }]) {
    key(s, "k", extra);
    assert.equal(find(s.shell.element, "dialog").length, 0);
  }
  const conflict = s.document.createElement("dialog");
  s.document.body.append(conflict); conflict.showModal();
  assert.equal(key(s, "k", { ctrlKey: true }).defaultPrevented, false, "leave other surfaces in control of their own keys");
  assert.equal(s.shell.openCommands(), false);
  assert.equal(find(s.shell.element, "dialog").length, 0);
  conflict.close();
  click(s.shell.toggle);
  const search = byClass(s.drawer, "product-find");
  search.focus();
  assert.equal(key(s, "K", { metaKey: true }).defaultPrevented, true);
  const { input, press, dialog } = commandsOf(s);
  assert.equal(s.document.activeElement, input);
  assert.equal(input.getAttribute("role"), "combobox");
  assert.equal(input.getAttribute("aria-controls"), byClass(dialog, "product-command-list").id);
  assert.equal(input.autocomplete, "off");
  press("Tab"); assert.equal(s.document.activeElement, byClass(dialog, "product-command-close"));
  press("Tab", { shiftKey: true }); assert.equal(s.document.activeElement, input);
  press("Escape", { isComposing: true }); assert.equal(dialog.open, true);
  press("Escape"); assert.equal(dialog.open, false);
  assert.equal(isOpen(s), "true"); assert.equal(s.document.activeElement, search);
  key(s, "Escape"); assert.equal(isOpen(s), "false"); assert.equal(s.document.activeElement, s.shell.toggle);
});

test("commands search visible actions and multilingual destinations, keeping focus, order, route and input privacy", () => {
  const called = [];
  const s = setup({ commands: () => [
    { id: "one", icon: "single", label: "指定助手", keywords: "分配 one", run: () => called.push(1) },
    { id: "two", icon: "swarm", label: "Swarm 协作", keywords: "Team 分配", run: opener => called.push(opener) },
  ] });
  click(s.shell.commandButton);
  const { dialog, input, type, press, rows } = commandsOf(s);
  assert.equal(rows()[0].textContent, "指定助手");
  const old = rows()[0];
  type("team ＳＷＡＲＭ");
  assert.deepEqual(rows().map(item => item.textContent), ["Swarm 协作"]);
  click(old); assert.deepEqual(called, [], "changing the query retires the previous rows");
  type("分配");
  assert.equal(rows().length, 2);
  press("ArrowUp");
  assert.equal(input.getAttribute("aria-activedescendant"), rows()[1].id);
  assert.equal(rows()[1].getAttribute("aria-selected"), "true");
  assert.deepEqual(rows()[1].scrolled, { block: "nearest" });
  press("ArrowDown"); assert.equal(rows()[0].getAttribute("aria-selected"), "true");
  press("ArrowDown");
  for (const extra of [{ isComposing: true }, { keyCode: 229 }, { repeat: true }, { altKey: true }, { shiftKey: true }]) press("Enter", extra);
  assert.deepEqual(called, []);
  press("Enter"); assert.deepEqual(called, [s.shell.commandButton]);
  assert.equal(dialog.open, false); assert.equal(input.value, ""); assert.deepEqual(rows(), []);
  assert.equal(input.hasAttribute("aria-activedescendant"), false);
  key(s, "k", { ctrlKey: true });
  type("<synthetic-private-query>");
  assert.equal(rows().length, 0); assert.match(dialog.textContent, /没有匹配/); press("Enter");
  assert.equal(dialog.open, true);
  type("Knowledge"); press("Enter");
  assert.deepEqual(s.calls, ["knowledge"]); assert.equal(s.data.size, 0);
  assert.doesNotMatch(toHtml(s.shell.element), /synthetic-private-query|Swarm 协作/);
});

test("a command rechecks authority and current handlers before opening the next surface", () => {
  let mode = "expired";
  const seen = [];
  const s = setup({ narrow: true, commands: () => {
    if (mode === "denied") return [];
    const captured = mode;
    return [{ id: "assignment", icon: "swarm", label: "Swarm", run: opener => {
      seen.push([captured, opener, isOpen(s), s.content.inert, commandsOf(s).dialog.open]);
    } }];
  } });
  click(s.shell.toggle);
  click(byClass(s.drawer, "product-find"));
  const { rows, type, dialog, press } = commandsOf(s);
  type("Swarm"); const stale = rows()[0]; mode = "denied"; click(stale);
  assert.deepEqual(seen, []);
  assert.equal(dialog.open, true); assert.match(dialog.textContent, /操作当前不可用/);
  mode = "returned"; type("Swarm"); mode = "current";
  click(stale); assert.deepEqual(seen, []);
  press("Enter");
  assert.deepEqual(seen, [["current", s.shell.toggle, "false", false, false]]);
});

test("the palette follows the keyboard viewport, leaves zoom alone, and disposes listeners on logout", () => {
  const s = setup({ enabled: false });
  const link = find(s.nav, "a")[1];
  assert.equal(s.shell.commandButton.hidden, true); assert.equal(s.shell.toggle.hidden, true);
  assert.equal(link.hasAttribute("href"), false);
  assert.equal(s.shell.openCommands(), false);
  s.shell.setEnabled(true); assert.equal(isOpen(s), "true");
  click(s.shell.commandButton);
  const { dialog, type, rows } = commandsOf(s);
  type("任务"); const stale = rows()[0];
  const viewport = s.document.defaultView.visualViewport;
  assert.equal(dialog.style["--commands-height"], "722px");
  Object.assign(viewport, { height: 268, offsetTop: 48 }); s.viewport.get("resize")();
  assert.equal(dialog.style["--commands-height"], "268px"); assert.equal(dialog.style["--commands-top"], "48px");
  viewport.scale = 2; s.viewport.get("scroll")();
  assert.equal(dialog.style["--commands-height"], undefined); assert.equal(dialog.style["--commands-top"], undefined);
  s.shell.setEnabled(false);
  assert.equal(isOpen(s), "false"); assert.equal(dialog.open, false); assert.equal(s.viewport.size, 0);
  assert.equal(link.hasAttribute("href"), false);
  click(link); click(stale); assert.deepEqual(s.calls, []);
  s.shell.setEnabled(true); s.shell.openCommands();
  s.shell.destroy();
  assert.equal(dialog.open, false); assert.equal(s.viewport.size, 0);
  assert.equal(s.shell.openCommands(), false); assert.deepEqual(s.calls, []);
});

test("recent questions are opt-in, local to the live context, revocable, and absent from commands and storage", () => {
  const s = setup(), recent = byClass(s.drawer, "product-recent");
  const toggle = () => { recent.open = !recent.open; recent.listeners.get("toggle")(); };
  const list = byClass(recent, "product-questions");
  const seen = [];
  const items = Array.from({ length: 8 }, (_, i) => ({ id: "m" + i, label: "<synthetic-" + i + ">", run: () => seen.push(i) }));
  assert.equal(recent.hidden, true);
  s.shell.setRecent([{}, items[0], ...items]);
  assert.equal(recent.hidden, false); assert.doesNotMatch(s.drawer.textContent, /synthetic/);
  toggle();
  assert.equal(find(list, "button").length, 6);
  assert.match(toHtml(list), /&lt;synthetic-0&gt;/);
  const old = find(list, "button")[2]; old.focus();
  s.shell.setRecent(items.slice(1));
  assert.equal(s.document.activeElement.textContent, "<synthetic-2>");
  click(old); assert.deepEqual(seen, []);
  const current = find(list, "button")[1];
  click(current); assert.deepEqual(seen, [2]);
  toggle(); assert.equal(list.textContent, "");
  click(current); assert.deepEqual(seen, [2]);
  s.shell.openCommands(); const panel = commandsOf(s);
  panel.type("synthetic"); assert.equal(panel.rows().length, 0);
  panel.press("Escape");
  toggle(); const revoked = find(list, "button")[0];
  s.shell.setContext({ name: "新成员", space: "新空间", role: "访客" });
  assert.equal(recent.hidden, true); assert.doesNotMatch(toHtml(s.drawer), /synthetic/);
  click(revoked); assert.deepEqual(seen, [2]);
  s.shell.setRecent(items); toggle();
  s.shell.setEnabled(false);
  assert.doesNotMatch(toHtml(s.drawer), /新成员|新空间|synthetic/);
  assert.equal(s.data.size, 0);
});

test("a pending action cannot surface stale errors after a context change", async () => {
  let fail;
  const s = setup({ commands: () => [{ id: "start", label: "开始", run: () => new Promise((_, reject) => { fail = reject; }) }] });
  s.shell.openCommands();
  commandsOf(s).press("Enter");
  s.shell.setContext({ name: "另一人", space: "新项目", role: "成员" });
  fail(new Error("synthetic-private-details"));
  await Promise.resolve();
  assert.equal(byClass(s.shell.element, "product-command-notice").hidden, true);
  assert.doesNotMatch(s.shell.element.textContent, /synthetic-private-details/);
});

test("navigation, commands and empty states follow delivery's four languages", () => {
  for (const [lang, page, search, empty] of [
    ["zh-CN", "任务", "搜索命令", "没有匹配的命令"],
    ["zh-TW", "任務", "搜尋指令", "找不到相符的指令"],
    ["ja", "タスク", "コマンドを検索", "該当するコマンドはありません"],
    ["en", "Tasks", "Search commands", "No matching commands"],
  ]) {
    const s = setup({ lang });
    assert.equal(find(s.nav, "a")[1].textContent, page); assert.equal(s.shell.commandButton.getAttribute("aria-label"), search);
    s.shell.openCommands();
    const { dialog, type } = commandsOf(s);
    assert.equal(dialog.lang, lang); type("___"); assert.ok(dialog.textContent.includes(empty));
  }
});
