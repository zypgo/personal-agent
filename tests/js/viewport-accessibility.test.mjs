import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

// Exercise the page's real visual-viewport handler. Browser zoom also reduces
// visualViewport.height; it must not be mistaken for the software keyboard.
// 运行页面真实的可视视口处理函数。浏览器缩放也会降低 visualViewport.height；不能把它误当成软键盘。
const source = readFileSync(new URL("../../src/personal_agent/channels/web/static/app.js", import.meta.url), "utf8");
const start = source.indexOf("function watchViewport() {");
const end = source.indexOf("\nfunction setBadge(", start);
assert.ok(start >= 0 && end > start);
const viewportHandler = source.slice(start, end);

function setup({ supported = true } = {}) {
  const handlers = new Map();
  const viewport = {
    height: 800, offsetTop: 0, scale: 1,
    addEventListener(type, listener) { handlers.set(type, listener); },
    removeEventListener(type, listener) { if (handlers.get(type) === listener) handlers.delete(type); },
  };
  let scrolls = 0;
  const context = {
    window: { innerHeight: 800, visualViewport: supported ? viewport : undefined },
    root: { style: {} }, ui: {}, pinned: true,
    scrollToBottom() { scrolls++; },
  };
  runInNewContext(`${viewportHandler}\nglobalThis.cleanup = watchViewport();`, context);
  return {
    context, viewport, handlers,
    resize(values) { Object.assign(viewport, values); handlers.get("resize")?.(); },
    get scrolls() { return scrolls; },
  };
}

test("an open keyboard follows panning without displacing a reader of older messages", () => {
  const s = setup();
  s.context.pinned = false;
  s.resize({ height: 420, offsetTop: 12 });
  assert.equal(s.context.root.style.height, "420px");
  s.viewport.offsetTop = 46;
  s.handlers.get("scroll")();
  assert.equal(s.context.root.style.transform, "translateY(46px)");
  s.resize({ height: 740, offsetTop: 0 });
  assert.equal(s.context.root.style.height, "");
  assert.equal(s.context.root.style.transform, "");
  assert.equal(s.scrolls, 0);
});

test("late keyboard events cannot resize or scroll a replacement conversation", () => {
  const s = setup();
  const queued = [...s.handlers.values()];
  assert.ok(queued.length);
  s.context.cleanup();
  s.context.ui = {};
  s.context.root.style.height = "510px";
  s.context.root.style.transform = "translateY(8px)";
  Object.assign(s.viewport, { height: 310, offsetTop: 22 });
  for (const callback of queued) callback();
  assert.equal(s.context.root.style.height, "510px");
  assert.equal(s.context.root.style.transform, "translateY(8px)");
  assert.equal(s.scrolls, 0);
});

test("without the visual viewport API the page keeps its native layout", () => {
  const s = setup({ supported: false });
  assert.equal(s.handlers.size, 0);
  assert.deepEqual(s.context.root.style, {});
  assert.equal(s.scrolls, 0);
  s.context.cleanup?.();
});

test("software keyboard sizing remains active at normal zoom and teardown restores the page", () => {
  const s = setup();
  s.resize({ height: 420, offsetTop: 18 });
  assert.equal(s.context.root.style.height, "420px");
  assert.equal(s.context.root.style.transform, "translateY(18px)");
  assert.equal(s.scrolls, 1);
  s.context.cleanup();
  assert.equal(s.handlers.size, 0);
  assert.equal(s.context.root.style.height, "");
  assert.equal(s.context.root.style.transform, "");
});

test("pinch zoom never shrinks the layout or forces the conversation back to the latest message", () => {
  const s = setup();
  s.resize({ scale: 2, height: 400, offsetTop: 150 });
  assert.equal(s.context.root.style.height, "");
  assert.equal(s.context.root.style.transform, "");
  assert.equal(s.scrolls, 0);
  s.resize({ scale: 1, height: 420, offsetTop: 18 });
  assert.equal(s.context.root.style.height, "420px");
  assert.equal(s.scrolls, 1);
  s.resize({ scale: 1.5, height: 280, offsetTop: 90 });
  assert.equal(s.context.root.style.height, "");
  assert.equal(s.context.root.style.transform, "");
  assert.equal(s.scrolls, 1);
});
