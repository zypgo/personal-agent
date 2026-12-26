// Exercise the actual page's submission/retry and access lifecycle without a
// browser profile, service worker, network or real session.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import { FakeElement, find } from "./fake_dom.mjs";
import { createChatMemory } from "../../src/personal_agent/channels/web/static/chat-memory.js";
import { createProductIcon } from "../../src/personal_agent/channels/web/static/product-shell.js";
import { toolProgress } from "../../src/personal_agent/channels/web/static/activity.js";
import { taskLocale } from "../../src/personal_agent/channels/web/static/task-model.js";
import { Store } from "../../src/personal_agent/channels/web/static/store.js";

const source = readFileSync(new URL("../../src/personal_agent/channels/web/static/app.js", import.meta.url), "utf8")
  .replace(/^import\b[\s\S]*?;\n/gm, "")
  .replace("import.meta.url", '"https://example.invalid/static/app.js"')
  .replace('import("./chat-memory.js")', "loadChatModule()")
  .replace(/\nmain\(\);\s*$/, "");

class Element extends FakeElement {
  constructor(tag) { super(tag); this.dataset = {}; this.style = {}; this.checked = false; this.value = ""; }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(kid => kid !== this); }
  insertBefore(item) { this.children.unshift(item); item.parent = this; }
  get isConnected() { return Boolean(this.parent); }
  focus() { if (this.ownerDocument) this.ownerDocument.activeElement = this; }
  append(...items) { super.append(...items); for (const item of this.children) item.parent = this; }
  removeAttribute(name) { this.attrs.delete(name); }
  showModal() { this.open = true; }
  close() { this.open = false; this.listeners.get("close")?.(); }
  click() { if (!this.disabled) return this.listeners.get("click")?.({currentTarget:this}); }
}

function chat({ search = "", kind = "personal", send, check, pref, history, oldStore = false, missing = false, layout, lang = "zh-CN" } = {}) {
  let serial = 0;
  const me = { principal: { id: "mine", authz_version: 4 }, role: "owner", space_id: "personal",
    page_context: "a".repeat(32), chat_generation: "b".repeat(32),
    spaces: [{ id: "personal", kind, owner_id: "mine" }] };
  const forms = [], events = [], denied = [], assigned = [], urls = [], paints = [], requests = [];
  const handlers = new Map();
  const context = {
    URL, URLSearchParams, FormData, Store, taskLocale, toolProgress, DOMException, location: { search }, me, oldStore, layout,
    requestAnimationFrame: fn => layout?.frames.push(fn), matchMedia: () => ({matches:layout?.reducedMotion ?? true}),
    paints, createProductIcon, createChatAssignments: () => ({ element: new Element("div") }),
    document: { documentElement: { lang }, hidden: false, addEventListener() {},
      getElementById: id => id === "app" ? new Element("div") : null,
      body:new Element("body"), createElement: tag => Object.assign(new Element(tag),{ownerDocument:context.document}),
      createElementNS: (_, tag) => new Element(tag) },
    window: { addEventListener: (key, fn) => handlers.set(key, fn) }, onAccessLost() {}, setInterval: () => 0, denied, assigned,
    newClientId: () => "client-" + ++serial,
    whoAmI: async space => { events.push(["check", space]); return check ? await check() : me; },
    scopedURL: path => path,
    loadChatModule: async () => missing ? Promise.reject(new Error("optional module unavailable")) : ({
      createChatMemory: args => createChatMemory({ ...args, fetcher: async (url, init) => {
        const actual = new URL(url, "https://example.invalid");
        urls.push(actual);
        events.push([actual.pathname, init.method]);
        return pref ? pref(init.signal) : Response.json({ enabled: true, version: 2 });
      } }),
    }),
    api: async (path, options) => {
      requests.push(path);
      if (history && path.startsWith("/api/history?")) return history(path);
      assert.equal(path, "/api/messages");
      forms.push(options.form);
      return send ? send(forms.length) : {};
    },
  };
  runInNewContext(source + `
    if (oldStore) store.clearMemoryReceipts = store.setMcpProgress = undefined;
    renderLog = () => { paints.push(store.pending.length); layout?.paint(ui, store.pending.at(-1)); };
    renderStatus = () => {};
    const paint = renderProgress;
    renderProgress = () => {};
    if (!layout) scrollToBottom = () => {};
    lostAccess = status => { clearChatMemory(ui); denied.push(status); };
    signedOut = () => { clearChatMemory(ui); denied.push(401); };
    session = { principal_id: "mine", space_id: "personal", features: { max_images: 2 },
      page_context: me.page_context, chat_generation: me.chat_generation };
    store.principalId = session.principal_id;
    live = { state: "open" };
    const input = document.createElement("textarea");
    ui = {
      page: { dataset: {} }, accessRetry: { hidden: true }, spaceId: "personal", role: "owner", authVersion: 4,
      account: me, chatGeneration: me.chat_generation, composer: {
        input, chips: document.createElement("div"), tools: document.createElement("div"), files: [], readOnly: false,
        canAssign: () => true, assign: kind => assigned.push(kind),
        refresh() { ui.memory?.setEligible(!chatCommand(input.value)); },
      },
    };
    const workingText = document.createElement("span");
    ui.log = layout?.log || document.createElement("main");
    ui.loadMore = document.createElement("button");
    ui.state = document.createElement("span");
    const holder = document.createElement("span");
    ui.workingLabel = workingText;
    ui.progressTrack = document.createElement("progress");
    for (const attr of ["max","value"]) Object.defineProperty(ui.progressTrack,attr,{
      get() { return Number(this.getAttribute(attr)); },
      set(n) { this.setAttribute(attr,String(n)); },
    });
    holder.append(workingText,ui.progressTrack);
    ui.working = { hidden: false, querySelector: () => holder };
    globalThis.page = {
      paint, workingText, holder, document, pendingNode, buildComposer, previews, renderChips, onHello, session, onScroll, pauseFollowing, nearBottom,
      loadEarlier, onTurn, appCommands, renderFollowing, after: () => store.lastId, unread: () => unread, rendered,
      ui, store, submit, deliver, editPending, setup: () => loadChatMemory(ui), hold: changed => holdChatMemory(ui, changed),
      resume: () => resumeChatMemory(ui), clear: () => clearChatMemory(ui), context: () => chatContext(ui),
    };
  `, context);
  const { page } = context;
  const composer = page.ui.composer;
  return {
    page, composer, me, events, forms, denied, assigned, urls, handlers, paints, requests, location: context.location,
    input: () => find(composer.tools, "input")[0],
    async send(text) { composer.input.value = text; composer.refresh(); await page.submit(); },
  };
}

// Reproduce the extra 47 px for the failure row and 44 px for reappearing
// receipts on 320 × 568. Model the browser's clamp when the log gets shorter.
function phone(failureHeight = 47) {
  let height = 504, top = 280;
  const log = {
    clientHeight: 224,
    get scrollHeight() { return height; },
    get scrollTop() { return top; },
    set scrollTop(value) { top = Math.max(0, Math.min(height - this.clientHeight, value)); },
    scrollTo({top}) { this.scrollTop = top; },
  };
  return {
    log, frames: [],
    paint(view, entry) {
      height = 504 + (entry && entry.state !== "sending" ? failureHeight : 0) - (view.page.dataset.memoryHeld ? 44 : 0);
      log.scrollTop = top;
    },
    resize(by) { height += by; },
    frame() { for (const fn of this.frames.splice(0)) fn(); },
    clearance: () => log.clientHeight + log.scrollTop - (height - 8.5),
  };
}

for (const status of [0, 503, 422]) test("pending actions stay in view on failure " + status + " and after reconnect", async () => {
  const layout = phone();
  let release;
  const f = chat({ layout, send: () => { throw Object.assign(new Error("offline"), {status}); },
    check: () => new Promise(resolve => { release = resolve; }) });
  await f.page.setup();
  f.input().checked = true;
  await f.send("今週の予定");
  assert.equal(layout.clearance(), 8.5, "the whole action row is above the composer");
  layout.frame();
  f.page.hold(false);
  assert.equal(layout.clearance(), 8.5);
  f.page.onHello({ chat_generation: f.me.chat_generation });
  layout.frame();
  release(f.me);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(layout.clearance(), 8.5, "space reclaimed by the receipt is restored on recheck");
  layout.resize(17);
  layout.frame();
  assert.equal(layout.clearance(), 8.5, "one late text wrap");
  assert.equal(f.forms.length, 1, "never retry from the layout or reconnect");
  assert.equal(f.forms[0].get("skip_memory"), "1");
});

test("an old hold frame cannot move a reader who scrolled up after a fast reconnect", async () => {
  const layout = phone();
  const f = chat({ layout, send: () => { throw new Error("unknown"); } });
  await f.page.setup();
  await f.send("核对原消息");
  layout.frame();
  f.page.hold(false);
  await f.page.resume();
  layout.log.scrollTop -= 12;
  const before = layout.log.scrollTop;
  layout.frame(); // Browser may defer the scroll event until after the queued callback.
  assert.equal(layout.log.scrollTop, before);
  f.page.onScroll();
  assert.equal(f.page.nearBottom(), false, "a delayed input focus check must not drag the reader back");
});

for (const when of ["sending", "before frame", "reconnecting", "paused", "settled"]) {
  test("failure layout preserves the reader's position: " + when, async () => {
    const layout = phone();
    let fail, release;
    const f = chat({ layout, send: () => new Promise((_, reject) => { fail = reject; }),
      check: () => new Promise(resolve => { release = resolve; }) });
    await f.page.setup();
    const working = f.send("检查手动滚动");
    if (when === "sending") { layout.log.scrollTop -= 18; f.page.onScroll(); }
    if (when === "paused") f.page.pauseFollowing();
    const initial = layout.log.scrollTop;
    fail(new Error("offline"));
    await working;
    if (when === "paused" || when === "sending") assert.equal(layout.log.scrollTop, initial);
    if (when === "reconnecting") {
      layout.frame();
      f.page.hold(false);
      const resumed = f.page.resume();
      layout.log.scrollTop -= 18;
      f.page.onScroll();
      release(f.me);
      await resumed;
    }
    if (when === "before frame") { layout.log.scrollTop -= 9; f.page.onScroll(); }
    if (when === "settled") f.page.store.dropPending("client-1");
    const before = layout.log.scrollTop;
    layout.resize(39);
    layout.frame();
    assert.equal(layout.log.scrollTop, before);
    assert.equal(f.forms.length, 1);
  });
}

test("the actual page sends a single skip field on the matching attempt and identical retry", async () => {
  const f = chat({ send: attempt => {
    if (attempt === 1) throw Object.assign(new Error("timeout"), { status: 0 });
    return {};
  } });
  await f.page.setup();
  assert.deepEqual(f.events, [["/api/v3/memory", "GET"]]);
  assert.deepEqual([...f.urls[0].searchParams], [["space", "personal"], ["page_context", "a".repeat(32)]]);
  f.input().checked = true;
  await f.send("/single 准备图表");
  assert.deepEqual(f.assigned, ["single"]);
  assert.equal(f.forms.length, 0);
  assert.equal(f.input().checked, true);
  await f.send("这一个问题");
  const [pending] = f.page.store.pending;
  assert.equal(pending.unknown, true);
  assert.equal(f.input().checked, false);
  await f.send("另一条消息");
  f.input().checked = true;
  await f.page.deliver(pending);
  assert.deepEqual(f.forms.map(form => form.getAll("skip_memory")), [["1"], [], ["1"]]);
  assert.deepEqual(f.forms.map(form => form.getAll("memory_version")), [[], ["2"], []]);
  assert.deepEqual(f.forms.map(form => form.get("client_id")), ["client-1", "client-2", "client-1"]);
  assert.deepEqual([...f.forms[0]], [...f.forms[2]]);
  assert.deepEqual([...f.forms[0].keys()], ["text", "client_id", "skip_memory"]);
  assert.equal(f.input().checked, true, "a previous delivery cannot undo a later choice");
  assert.equal(f.page.store.pending.length, 0);
  await f.send("/reports 的命名方式");
  assert.deepEqual(f.forms.at(-1).getAll("skip_memory"), ["1"]);
});

test("an uncertain form keeps its original preference after disable, re-enable and retry", async () => {
  let enabled = true, version = 7;
  const f = chat({ pref: () => Response.json({ version, enabled }), send: attempt => {
    if ([1, 2].includes(attempt)) throw Object.assign(new Error("timeout"), { status: 0 });
    return {};
  } });
  await f.page.setup();
  await f.send("带偏好版本");
  const [first] = f.page.store.pending;
  enabled = false;
  version++;
  await f.page.ui.memory.load();
  await f.send("偏好已关闭");
  const second = f.page.store.pending[1];
  enabled = true;
  version++;
  await f.page.ui.memory.load();
  await f.send("新版本");
  await f.page.deliver(first);
  await f.page.deliver(second);
  assert.deepEqual(f.forms.map(form => form.getAll("memory_version")), [["7"], [], ["9"], ["7"], []]);
  assert.deepEqual([...f.forms[0]], [...f.forms[3]]);
  assert.deepEqual([...f.forms[1]], [...f.forms[4]]);
  assert.deepEqual([...f.forms[0].keys()], ["text", "client_id", "memory_version"]);
});

test("an invisible or unavailable choice, missing preference, command or media never opts a message in", async () => {
  let pref = { enabled: true, version: 1 };
  const f = chat({ pref: () => pref instanceof Response ? pref : Response.json(pref) });
  await f.page.setup();
  await f.send("/new");
  await f.send("/help@synthetic 更多");
  await f.send("/approve 1");
  const memory = f.page.ui.memory;
  memory.control.checkVisibility = () => false;
  await f.send("不可见的跳过控件");
  memory.control.checkVisibility = () => true;
  f.composer.files.push(new Blob(["fixture"]));
  await f.send("合成图片");
  for (pref of [{ enabled: true, version: 0 }, { enabled: true, version: Number.MAX_SAFE_INTEGER + 1 },
    { enabled: true, version: "1" }, { enabled: false, version: 4 }, new Response("", { status: 500 })]) {
    await memory.load();
    await f.send("无当前版本");
  }
  assert.equal(f.forms.length, 10);
  assert.equal(f.forms.every(form => !form.has("memory_version") && !form.has("skip_memory")), true);
  pref = { enabled: true, version: Number.MAX_SAFE_INTEGER };
  await memory.load();
  await f.send("/reports 是普通提问");
  assert.equal(f.forms.at(-1).get("memory_version"), String(Number.MAX_SAFE_INTEGER));
  pref = new Response("", { status: 500 });
  await memory.load();
  await f.send("最近一次读取失败");
  assert.equal(f.forms.at(-1).has("memory_version"), false);
});

test("a pending preference read does not reuse an earlier opt-in", async () => {
  let release;
  const f = chat({ pref: () => new Promise(resolve => { release = resolve; }) });
  const setup = f.page.setup();
  await new Promise(resolve => setImmediate(resolve));
  await f.send("尚未出现选项");
  release(Response.json({ enabled: true, version: 3 }));
  await setup;
  await f.send("已显示选项");
  const loading = f.page.ui.memory.load();
  await f.send("另一页可能改变偏好");
  release(Response.json({ enabled: false, version: 4 }));
  await loading;
  assert.deepEqual(f.forms.map(form => form.getAll("memory_version")), [[], ["3"], []]);
});

test("only actual shortcuts and server commands preserve the next skip", async () => {
  const f = chat();
  await f.page.setup();
  for (const command of ["/swarm", "/single"]) {
    f.input().checked = true;
    await f.send(command + " 交办");
    await f.send("/status@synthetic");
    await f.send(command + "@synthetic 这是普通提问");
    await f.send("下一条");
    assert.deepEqual(f.forms.slice(-3).map(form => form.getAll("skip_memory")), [[], ["1"], []]);
    assert.deepEqual(f.forms.slice(-3).map(form => form.getAll("memory_version")), [[], [], ["2"]]);
  }
  assert.deepEqual(f.assigned, ["swarm", "single"]);
});

test("a suffix shortcut offers no recall on the assignment and cancelling keeps the original skip", async () => {
  for (const name of ["single", "swarm"]) {
    const f = chat();
    await f.page.setup();
    f.input().checked = true;
    f.composer.input.value = "整理初稿 /" + name;
    f.composer.refresh();
    assert.equal(f.page.ui.memory.control.hidden, true);
    await f.page.submit();
    assert.deepEqual(f.assigned, [name]);
    assert.equal(f.composer.input.value, "整理初稿");
    assert.equal(f.forms.length, 0);
    assert.equal(f.input().checked, true);
    await f.page.submit();
    assert.deepEqual(f.forms[0].getAll("skip_memory"), ["1"]);
    assert.equal(f.forms[0].get("text"), "整理初稿");
  }
});

test("reverse delivery across a disconnect cannot consume the following choice or upgrade a pending message", async () => {
  const answers = [];
  let version = 2;
  const f = chat({ pref: () => Response.json({ enabled: true, version }),
    send: () => new Promise(resolve => answers.push(resolve)) });
  await f.page.setup();
  const first = f.send("第一条");
  f.input().checked = true;
  const second = f.send("第二条");
  f.input().checked = true;
  f.page.hold(false);
  answers[1]({});
  await second;
  version = 4;
  await f.page.resume();
  await new Promise(resolve => setImmediate(resolve));
  answers[0]({});
  await first;
  assert.equal(f.input().checked, true);
  assert.equal(f.page.store.pending.length, 0);
  assert.equal(f.forms.length, 2);
  assert.deepEqual(f.forms.map(form => form.getAll("memory_version")), [["2"], []]);
  assert.deepEqual(f.forms.map(form => form.getAll("skip_memory")), [[], ["1"]]);
});

test("manual submission and uncertain retries wait for a fresh page check without losing input", async () => {
  for (const kind of ["personal", "project"]) {
    let answer;
    const f = chat({ kind, check: () => new Promise(resolve => { answer = resolve; }),
      send: () => { throw Object.assign(new Error("timeout"), { status: 0 }); } });
    await f.page.setup();
    await f.send("上一条");
    const [pending] = f.page.store.pending;
    const before = pending.error;
    f.page.hold(false);
    const waiting = f.page.resume();
    await f.send("保留的草稿");
    await f.page.deliver(pending);
    assert.equal(f.forms.length, 1);
    assert.equal(f.composer.input.value, "保留的草稿");
    assert.equal(f.page.store.pending.length, 1);
    assert.equal(pending.error, before);
    answer(f.me);
    await waiting;
    assert.equal(f.forms.length, 1, "no automatic replay");
    await f.page.deliver(pending);
    assert.equal(f.forms.length, 2);
    assert.deepEqual([...f.forms[1]], [...f.forms[0]]);
  }
});

test("same person signing in again never adopts the earlier page or its draft", async () => {
  const f = chat({ check: () => ({ ...f.me, page_context: "d".repeat(32) }) });
  await f.page.setup();
  f.page.hold(false);
  await f.page.resume();
  assert.deepEqual(f.denied, [401]);
  assert.equal(f.input(), undefined);
  assert.equal(f.forms.length, 0);
});

test("reconnection retires receipts and correction targets even when the last turn ID was already seen", async () => {
  const other = "c".repeat(32);
  for (const [hello, me, retired] of [
    [null, null, false], [other, other, true], [undefined, other, true], [null, other, true], [other, undefined, true],
  ]) {
    const f = chat({ check: () => ({ ...f.me, chat_generation: me === null ? f.me.chat_generation : me }) });
    await f.page.setup();
    const suspended = [], memory = f.page.ui.memory;
    const original = memory.disconnected;
    memory.disconnected = options => { suspended.push(options.invalidated); original(options); };
    f.page.store.addTurns([{ id: 91, direction: "out", memory_receipt: { count: 1 } }]);
    f.composer.input.value = "尚未发送";
    f.page.hold(false);
    f.page.onHello({ chat_generation: hello === null ? f.me.chat_generation : hello });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(f.page.store.lastId, 91);
    assert.equal(f.page.store.turns.get(91).memory_receipt == null, retired);
    assert.equal(suspended.includes(true), retired);
    assert.equal(f.composer.input.value, "尚未发送");
    assert.equal(f.forms.length, 0);
  }
});

test("a newer stream handshake outranks a delayed account check from the preceding stream", async () => {
  const replies = [], generation = "d".repeat(32);
  const f = chat({ check: () => new Promise(resolve => replies.push(resolve)) });
  await f.page.setup();
  f.page.hold(false);
  const first = f.page.resume();
  assert.equal(replies.length, 1);
  f.page.onHello({ chat_generation: generation });
  replies[0](f.me);
  await first;
  assert.equal(f.page.ui.chatGeneration, generation);
  assert.ok(f.page.ui.memoryHeld);
  assert.equal(replies.length, 2);
  replies[1]({ ...f.me, chat_generation: generation });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.page.ui.memoryHeld, null);
  assert.equal(f.page.ui.account.chat_generation, generation);
});

test("returning to a still visible chat refreshes preference and preserves a pending choice", async () => {
  let enabled = false;
  const f = chat({ pref: () => Response.json({ version: 3, enabled }) });
  await f.page.setup();
  assert.equal(f.page.ui.memory.control.hidden, true);
  enabled = true;
  f.handlers.get("focus")?.();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.page.ui.memory.control.hidden, false);
  f.input().checked = true;
  enabled = false;
  f.handlers.get("focus")?.();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.input().checked, true);
  assert.equal(f.page.ui.memory.control.hidden, false);
  await f.send("单次选择");
  assert.equal(f.forms[0].get("skip_memory"), "1");
  assert.equal(f.forms[0].has("memory_version"), false);
  assert.equal(f.page.ui.memory.control.hidden, true);
});

for (const mode of ["focus", "reconnect", "new-chat"]) {
  test("a pending earlier preference cannot survive a newer " + mode + " check", async () => {
    for (const chosen of [false, true]) {
      let resolveOld;
      const signals = [];
      const f = chat({
        pref: signal => {
          signals.push(signal);
          if (signals.length === 2) return new Promise(resolve => { resolveOld = resolve; });
          return Response.json(signals.length === 1 ? { enabled: true, version: 2 } : { enabled: false, version: 3 });
        },
        check: () => ({ ...f.me, chat_generation: mode === "new-chat" ? "e".repeat(32) : f.me.chat_generation }),
      });
      await f.page.setup();
      f.input().checked = chosen;
      f.handlers.get("focus")();
      await new Promise(resolve => setImmediate(resolve));
      assert.equal(signals.length, 2);
      if (mode === "focus") f.handlers.get("focus")();
      else if (mode === "reconnect") { f.page.hold(false); await f.page.resume(); }
      else f.page.onHello({ chat_generation: "e".repeat(32) });
      await new Promise(resolve => setImmediate(resolve));
      resolveOld(Response.json({ enabled: true, version: 2 })); // Transport ignores abort.
      await new Promise(resolve => setImmediate(resolve));
      assert.equal(signals.length, 3);
      assert.equal(signals[1].aborted, true);
      assert.equal(f.page.ui.memory.recallVersion(), null);
      assert.equal(f.page.ui.memory.control.hidden, !chosen);
      assert.equal(f.input().checked, chosen);
      await f.send("查找偏好已关闭");
      assert.equal(f.forms[0].has("memory_version"), false);
      assert.deepEqual(f.forms[0].getAll("skip_memory"), chosen ? ["1"] : []);
      assert.equal(f.page.ui.memory.control.hidden, true);
    }
  });
}

test("focus also supersedes the initial preference read before the first control is mounted", async () => {
  let release;
  const signals = [];
  const f = chat({ pref: signal => {
    signals.push(signal);
    if (signals.length === 1) return new Promise(resolve => { release = resolve; });
    return Response.json({ enabled: false, version: 3 });
  } });
  const first = f.page.setup();
  await new Promise(resolve => setImmediate(resolve));
  f.handlers.get("focus")();
  await new Promise(resolve => setImmediate(resolve));
  release(Response.json({ enabled: true, version: 2 }));
  await first;
  assert.equal(signals.length, 2);
  assert.equal(signals[0].aborted, true);
  assert.equal(f.page.ui.memory.control.hidden, true);
  await f.send("旧的首次响应不应恢复偏好");
  assert.equal(f.forms[0].has("memory_version"), false);
});

test("edit a rejected submission without silently changing its one-message choice", async () => {
  const f = chat({ send: attempt => {
    if (attempt === 1) throw Object.assign(new Error("invalid"), { status: 422 });
    return {};
  } });
  await f.page.setup();
  f.input().checked = true;
  await f.send("初稿");
  const [pending] = f.page.store.pending;
  assert.equal(pending.state, "rejected");
  f.page.editPending(pending);
  assert.equal(f.composer.input.value, "初稿");
  assert.equal(f.input().checked, true);
  await f.send("已修改");
  assert.deepEqual(f.forms.map(form => form.getAll("skip_memory")), [["1"], ["1"]]);
  assert.notEqual(f.forms[0].get("client_id"), f.forms[1].get("client_id"));
  assert.equal(f.input().checked, false);
  await f.send("下条");
  assert.equal(f.forms[2].has("skip_memory"), false);
});

test("malformed space selections, mismatched accounts and owned projects never load private chat controls", async () => {
  for (const search of ["?space=", "?space=project", "?space=personal&space=personal", "?space=personal&space="]) {
    const f = chat({ search });
    await f.page.setup();
    assert.equal(f.events.length, 0);
    assert.equal(f.page.context(), null);
  }
  for (const modify of [f => { f.me.spaces[0].kind = "project"; }, f => { f.me.principal.id = "other"; },
    f => { delete f.me.page_context; }, f => { delete f.me.chat_generation; },
    f => { f.me.page_context = "c".repeat(32); }, f => { delete f.page.session.page_context; },
    f => { f.me.spaces[0].owner_id = "other"; }, f => { f.page.ui.checkingAccess = true; }]) {
    const f = chat();
    modify(f);
    await f.page.setup();
    assert.equal(f.events.length, 0);
  }
  const legacy = chat({ pref: () => new Response("", { status: 404 }) });
  await legacy.page.setup();
  await legacy.send("普通提问");
  assert.equal(legacy.input(), undefined);
  assert.equal(legacy.forms[0].has("skip_memory"), false);
  assert.equal(legacy.forms[0].has("memory_version"), false);
});

test("a late reconnect cannot release a different generation, submit the draft or restore revoked controls", async () => {
  let answer;
  const f = chat({ check: () => new Promise(resolve => { answer = resolve; }) });
  await f.page.setup();
  f.composer.input.value = "保留的提问";
  f.input().checked = true;
  f.page.hold(false);
  const first = f.page.resume();
  const previous = answer;
  f.page.hold(true);
  const second = f.page.resume();
  previous(f.me);
  await first;
  assert.equal(f.page.ui.page.dataset.memoryHeld, "true");
  answer(f.me);
  await second;
  assert.equal(f.page.ui.page.dataset.memoryHeld, undefined);
  assert.equal(f.input().checked, true);
  assert.equal(f.composer.input.value, "保留的提问");
  assert.equal(f.forms.length, 0);
  f.page.hold(false);
  const third = f.page.resume();
  answer({ ...f.me, principal: { id: "elsewhere" } });
  await third;
  assert.deepEqual(f.denied, [401]);
  assert.equal(f.input(), undefined);
});

test("partially updated clients keep sending ordinary messages without presenting a non-functional choice", async () => {
  for (const profile of [{ oldStore: true }, { missing: true }]) {
    const f = chat(profile);
    await f.page.setup();
    assert.equal(f.input(), undefined);
    await f.send("合成消息");
    assert.equal(f.events.length, 0);
    assert.deepEqual([...f.forms[0].keys()], ["text", "client_id"]);
  }
});

test("a 403 at the optional preference check revokes controls once and cannot create a refresh loop", async () => {
  const f = chat({ pref: () => new Response("", { status: 403 }) });
  await f.page.setup();
  await f.page.setup();
  assert.deepEqual(f.denied, [403]);
  assert.equal(f.input(), undefined);
  assert.equal(f.events.length, 1);
});

test("real status rendering prefers a current measurement to a draft, clears hidden text and has no requests", () => {
  const { page, events } = chat();
  const owner = { space: "personal-owner", me: { space_id: "personal-owner", role: "owner",
    principal: { id: "owner", is_admin: true }, spaces: [{ id: "personal-owner", kind: "personal", owner_id: "owner" }] } };
  page.store.setWorking(true, "mcp");
  page.store.replaceDrafts([{ run_id: "private", sequence: 1, text: "partial" }]);
  page.store.setMcpProgress({ progress: 2, total: 4 }, owner);
  page.paint();
  assert.equal(page.workingText.textContent, "正在使用工具 · 2 / 4");
  assert.equal(page.ui.state.textContent, page.workingText.textContent);
  assert.equal(page.holder.textContent, page.workingText.textContent);
  assert.equal(page.ui.state.children.at(-1).textContent, " · 2 / 4");
  assert.equal(page.ui.state.children.at(-1).className, "progress-amount");
  assert.equal(page.workingText.hidden, true);
  assert.equal(page.ui.progressTrack.hidden, false);
  assert.equal(page.ui.progressTrack.max, 4);
  assert.equal(page.ui.progressTrack.value, 2);
  assert.equal(page.ui.state.getAttribute("aria-live"), "off");
  page.store.setMcpProgress(null);
  page.paint();
  assert.equal(page.ui.state.textContent, "正在回复…");
  assert.equal(page.ui.state.getAttribute("aria-live"), "polite");
  assert.equal(page.ui.working.hidden, true);
  assert.equal(page.workingText.textContent, "");
  assert.equal(page.ui.progressTrack.hidden, true);
  assert.equal(page.ui.progressTrack.hasAttribute("value"), false);
  assert.equal(page.ui.progressTrack.hasAttribute("max"), false);
  page.store.setWorking(false);
  page.paint();
  assert.equal(page.ui.state.textContent, "");
  assert.deepEqual(events, []);
});

const copy = [
  ["zh-CN","确认发送结果","移除","取消",/沿用原请求编号.*未送达.*会发出/,/丢失.*本地草稿.*不会撤回/],
  ["zh-TW","確認傳送結果","移除","取消",/原請求編號.*未送達.*送出/,/遺失.*本機草稿.*不會收回/],
  ["en","Check and send if needed","Remove","Cancel",/original request ID.*send.*if it wasn.t delivered/i,/local draft.*won.t recall/i],
  ["ja","送信結果を確認","削除","キャンセル",/元のリクエスト ID.*未達.*送信/,/下書き.*削除.*取り消せません/],
];
for (const [lang, placeholder, name, submit, sending, retry, edit] of [
  ["zh-CN","说说你想做的事…","给栖序发消息","发送","正在发送…","重新发送","修改消息"],
  ["zh-Hant","說說你想做的事…","傳訊息給栖序","傳送","正在傳送…","重新傳送","修改訊息"],
  ["en-GB","What would you like to do?","Message 栖序","Send","Sending…","Retry","Edit message"],
  ["ja-JP","やりたいことを入力…","栖序 にメッセージを送信","送信","送信中…","再送信","メッセージを編集"],
]) {
  test(lang + " localizes composer, delivery and retry without resending on render", async () => {
    const f = chat({ lang, send: () => { throw Object.assign(new Error("failure"), {status: 429}); } });
    const { page } = f;
    const { input, send, setReadOnly } = page.buildComposer();
    assert.equal(input.getAttribute("placeholder"), placeholder);
    assert.equal(input.getAttribute("aria-label"), name);
    assert.equal(send.getAttribute("aria-label"), submit);
    setReadOnly(true);
    setReadOnly(false);
    assert.equal(input.getAttribute("placeholder"), placeholder);
    const task = f.send("draft");
    const [entry] = page.store.pending;
    assert.ok(page.pendingNode(entry,true,true).textContent.endsWith(sending));
    await task;
    assert.equal(find(page.pendingNode(entry,true,true),"button")[0].textContent, retry);
    entry.state = "rejected";
    assert.equal(find(page.pendingNode(entry,true,true),"button")[0].textContent, edit);
    assert.equal(f.forms.length, 1);
  });
}

for (const [lang, retry, remove, cancel, delivery, consequence] of copy) {
  test(lang + " unknown delivery explains the write, removal can be cancelled, retry preserves the request", async () => {
    // Allow for a second line of actions as well as a wrapped explanation on 320 px.
    const layout = phone(47 + 44 + 18);
    const f = chat({ lang, layout, send: attempt => {
      if (attempt === 1) throw new Error("unconfirmed");
      return {};
    }});
    await f.page.setup();
    f.input().checked = true;
    await f.send("same message");
    layout.frame();
    assert.equal(layout.clearance(), 8.5);
    const { page } = f, [entry] = page.store.pending;
    const pending = page.pendingNode(entry,true,true);
    page.document.body.append(pending);
    const [confirm,discard] = find(pending,"button");
    assert.equal(confirm.textContent,retry);
    assert.equal(discard.textContent,remove);
    assert.match(pending.textContent,delivery);
    assert.ok(confirm.getAttribute("aria-describedby"));
    const keep = {name:"existing.png"};
    f.composer.files.push(keep);
    f.composer.input.value = "new text";
    discard.click();
    const [dialog] = find(page.document.body,"dialog");
    assert.ok(dialog?.open);
    assert.match(dialog.textContent,consequence);
    const [back,erase] = find(dialog,"button");
    assert.equal(back.textContent,cancel);
    assert.equal(erase.textContent,remove);
    assert.equal(page.document.activeElement,back);
    back.click();
    assert.equal(page.document.activeElement,discard);
    assert.equal(layout.clearance(), 8.5);
    assert.equal(page.store.pending[0],entry);
    assert.equal(f.composer.files.length,1);
    assert.equal(f.composer.files[0],keep);
    assert.equal(f.composer.input.value,"new text");
    assert.equal(f.forms.length,1);
    await confirm.click();
    assert.equal(f.forms.length,2);
    assert.deepEqual([...f.forms[1]],[...f.forms[0]]);
    assert.equal(f.forms[1].get("skip_memory"),"1");
    assert.equal(f.composer.input.value,"new text");
    await confirm.click();
    assert.equal(f.forms.length,2, "stale retry button cannot resubmit a settled item");
  });
}

test("confirming removal drops only the local pending item, without resending or losing the new input", async () => {
  const f = chat({send:()=>{throw new Error("offline");}});
  await f.send("draft");
  const {page}=f, [entry]=page.store.pending;
  const photo = new Blob(["placeholder"], {type:"image/png"});
  entry.files.push(photo);
  const pending=page.pendingNode(entry,true,true);
  page.ui.log.append(pending);
  f.composer.input.value="keep this";
  const other={name:"new.jpg"};
  f.composer.files.push(other);
  const opener = find(pending,"button").at(-1);
  opener.click();
  assert.ok(page.previews.has(photo));
  page.ui.discardDialog.close();
  assert.equal(page.document.activeElement,opener);
  assert.equal(entry.files[0],photo);
  assert.ok(page.previews.has(photo));
  assert.equal(f.forms.length,1);
  opener.click();
  const [dialog] = find(page.document.body,"dialog");
  find(dialog,"button").at(-1).click();
  assert.equal(page.store.pending.length,0);
  assert.equal(page.previews.has(photo),false);
  assert.equal(page.document.activeElement,page.ui.log);
  assert.equal(f.forms.length,1);
  assert.equal(f.composer.files[0],other);
  assert.equal(f.composer.input.value,"keep this");
});

test("a live delivery while removing cannot erase the next draft or start a retry", async () => {
  const f = chat({ send: () => { throw new Error("connection closed"); } });
  await f.send("draft");
  const {page}=f, [entry]=page.store.pending;
  const pending=page.pendingNode(entry,true,true);
  page.ui.log.append(pending);
  const [retry, remove] = find(pending,"button");
  remove.click();
  remove.click();
  assert.equal(find(page.document.body,"dialog").length, 1);
  const dialog=page.ui.discardDialog;
  page.store.settle(entry.clientId);
  const next=page.store.addPending({clientId:"other",text:"unrelated"});
  find(dialog,"button").at(-1).click();
  assert.equal(page.ui.discardDialog,null);
  assert.equal(page.document.activeElement,page.ui.log);
  assert.equal(page.store.pending.length,1);
  assert.equal(page.store.pending[0],next);
  await retry.click();
  assert.equal(f.forms.length,1);
});

test("MCP unknown totals use no percentage, zero and full remain in progress, and clearing drops stale values", () => {
  const { page,events }=chat({lang:"ja"});
  const { store, ui, workingText, holder }=page;
  store.setWorking(true,"mcp");
  for(const [point,mode] of [[{progress:0,total:8},"ratio"],[{progress:8,total:8},"ratio"],[{progress:9},"active"],[null,"active"]]){
    store.mcpProgress=point;
    page.paint();
    assert.equal(ui.working.hidden,false);
    assert.equal(holder.dataset.meter,mode);
    assert.equal(workingText.hidden,true);
    assert.equal(ui.state.textContent,holder.textContent);
    assert.match(ui.state.textContent,/ツールを使用中/);
    assert.doesNotMatch(ui.state.textContent,/%|完了/);
    assert.equal(ui.progressTrack.hidden,mode!=="ratio");
    if (mode==="ratio") assert.equal(ui.progressTrack.value,point.progress);
    else assert.ok(!ui.progressTrack.hasAttribute("value") && !ui.progressTrack.hasAttribute("max"));
  }
  store.setWorking(true,"shell");
  page.paint();
  assert.equal(holder.dataset.meter,undefined);
  assert.equal(workingText.hidden,false);
  assert.equal(ui.state.textContent,"正在运行命令…");
  assert.deepEqual(events,[]);
});

const inbound = () => ({id:41, at:12, direction:"in", channel:"web", text:"same message",
  meta:{principal_id:"mine",client_request_id:"client-1"}});
async function unknown(history = () => ({turns:[inbound()],more:false}), media = false) {
  const f = chat({history,send: () => { throw new Error("lost response"); }});
  f.page.ui.historyFailed = true;
  Object.assign(f.page.ui.log,{clientHeight:200,scrollHeight:600,scrollTop:400});
  if (media) f.composer.files.push(new Blob(["placeholder"], {type:"image/png"}));
  await f.send("same message");
  assert.equal(f.page.store.pending[0].unknown,true);
  return f;
}

for (const order of ["history only", "history then stream", "stream then history", "cached then stream"]) {
  test(order + " resolves the same delivery once and dismisses removal without resending", async () => {
    const f = await unknown(undefined,true);
    const { page, paints } = f;
    const { ui, store } = page, [entry] = store.pending;
    const pending = page.pendingNode(entry,true,true);
    page.document.body.append(pending);
    const [retry, remove] = find(pending,"button");
    f.composer.input.value = "keep this";
    remove.click();
    const dialog = ui.discardDialog;
    assert.ok(dialog.open && page.previews.has(entry.files[0]));
    if (order.startsWith("history")) {
      assert.equal(await page.loadEarlier(),true);
      assert.equal(store.pending.length,0, "reconnect after=41 cannot replay this turn");
      assert.equal(page.after(),41);
    }
    if (order === "cached then stream") store.addTurns([inbound()]);
    if (order !== "history only") page.onTurn(inbound());
    if (order === "stream then history") assert.equal(await page.loadEarlier(),true);
    assert.equal(paints.at(-1),0);
    assert.equal(store.pending.length,0);
    assert.equal(store.turns.size,1);
    assert.equal(ui.discardDialog,null);
    assert.equal(dialog.open,false);
    assert.equal(page.previews.has(entry.files[0]),false);
    assert.equal(page.document.activeElement,ui.log);
    assert.equal(f.composer.input.value,"keep this");
    const previous=paints.length;
    if (order !== "history only") page.onTurn(inbound());
    assert.equal(paints.length,previous);
    assert.equal(page.unread(),0);
    await retry.click();
    assert.equal(f.forms.length,1);
    assert.deepEqual(f.requests,order === "cached then stream"
      ? ["/api/messages"] : ["/api/messages","/api/history?limit=40"]);
  });
}

for (const [name, mutate] of [
  ["other author", (_,row) => row.meta.principal_id="other"],
  ["older authorization", (_,row) => row.meta.principal_version=3],
  ["different space in payload", (_,row) => row.space_id="other"],
  ["different generation in payload", (_,row) => row.meta.chat_generation="c".repeat(32)],
  ["different page in payload", (_,row) => row.meta.page_context="d".repeat(32)],
  ["no author", (_,row) => delete row.meta.principal_id],
  ["other request", (_,row) => row.meta.client_request_id="client-2"],
  ["no request", (_,row) => delete row.meta.client_request_id],
  ["outgoing", (_,row) => row.direction="out"],
  ["other channel", (_,row) => row.channel="telegram"],
  ["page changed", f => f.me.page_context=f.page.session.page_context="c".repeat(32)],
  ["space changed", f => f.me.space_id=f.page.session.space_id=f.page.ui.spaceId="another"],
  ["chat changed", f => f.me.chat_generation=f.page.ui.chatGeneration="c".repeat(32)],
  ["retired generation", f => f.page.ui.memoryGeneration=2],
  ["access reissued", f => f.page.ui.accessEpoch=2],
  ["unknown session", f => delete f.page.session.page_context],
  ["not writable", f => f.composer.readOnly=true],
  ["duplicate URL", f => f.location.search="?space=personal&space=personal"],
  ["unrelated cached ID", f => f.page.store.addTurns([{...inbound(),meta:{principal_id:"other"}}])],
]) test("history keeps the pending copy for " + name, async () => {
  const row = inbound(), f = await unknown(() => ({turns:[row],more:false}));
  const [entry] = f.page.store.pending;
  mutate(f,row);
  assert.equal(await f.page.loadEarlier(),true);
  assert.equal(f.page.store.pending[0],entry);
  assert.equal(f.forms.length,1);
});

test("a pending message without a request ID is never inferred by matching text in history", async () => {
  const row = inbound();
  delete row.meta.client_request_id;
  const f = await unknown(() => ({turns:[row],more:false}));
  const [entry] = f.page.store.pending;
  entry.state="sending";
  assert.equal(await f.page.loadEarlier(),true);
  assert.equal(f.page.store.pending[0],entry);
  assert.equal(f.forms.length,1);
});

test("live delivery captured during a hold waits for the same page and generation", async () => {
  for (const changed of [false,true]) {
    const f=await unknown();
    const {page}=f;
    page.hold(false);
    page.onTurn(inbound());
    assert.equal(page.store.pending.length,1);
    if (changed) f.me.chat_generation="c".repeat(32);
    await page.resume();
    assert.equal(page.store.pending.length,changed ? 1 : 0);
    assert.equal(f.forms.length,1);
  }
});

test("delivery arriving during the HTTP request retires only its own preview", async () => {
  let reject;
  const f = chat({send:() => new Promise((_, fail) => { reject=fail; }),
    history:() => ({turns:[inbound()],more:false})});
  const {page}=f;
  page.ui.historyFailed=true;
  const file=new Blob(["local"], {type:"image/png"});
  f.composer.files.push(file);
  const sending=f.send("same message");
  const [item]=page.store.pending;
  page.pendingNode(item,true,true);
  assert.ok(page.previews.has(file));
  await page.loadEarlier();
  assert.equal(page.previews.has(file),false);
  assert.equal(page.store.pending.length,0);
  reject(new Error("lost"));
  await sending;
  assert.equal(page.store.pending.length,0);
  assert.equal(f.forms.length,1);
});

test("a history response crossing a chat reset cannot reconcile or append old turns", async () => {
  let resolve;
  const f = await unknown(() => new Promise(done => { resolve=done; }));
  const loading=f.page.loadEarlier();
  f.page.ui.memoryGeneration=1;
  resolve({turns:[inbound()],more:false});
  await loading;
  assert.equal(f.page.store.pending.length,1);
  assert.equal(f.page.store.turns.size,0);
  assert.equal(f.forms.length,1);
});

test("loading earlier messages preserves the old anchor even if the pending item disappears below it", async () => {
  const f = await unknown();
  const {ui,store,rendered,loadEarlier}=f.page;
  ui.historyFailed=false;
  ui.paused=true;
  ui.log.scrollTop=130;
  store.addTurns([{...inbound(),id:47,meta:{}}]);
  const before=f.paints.length;
  rendered.set("t47",{node:{getBoundingClientRect() {
    if(f.paints.length===before) return {top:-120};
    ui.log.scrollHeight=650; // appended 140 px above and removed a 90 px pending item below
    return {top:20};
  }}});
  await loadEarlier();
  assert.equal(ui.log.scrollTop,270);
  assert.equal(ui.paused,true);
  assert.equal(store.pending.length,0);
  assert.deepEqual(f.requests,["/api/messages","/api/history?limit=40&before=47"]);
});

test("a repeated receipt while reading cannot increment counts, move the log or unpause", async () => {
  const f=await unknown();
  const {store,ui,onTurn,unread,document}=f.page;
  ui.log.scrollTop=260;
  ui.paused=true;
  ui.jump={dataset:{count:"3"}};
  document.hidden=true;
  store.addTurns([inbound()]);
  onTurn(inbound());
  onTurn(inbound());
  assert.equal(f.paints.at(-1),0);
  assert.equal(ui.log.scrollTop,260);
  assert.equal(ui.paused,true);
  assert.equal(ui.jump.dataset.count,"3");
  assert.equal(unread(),0);
  assert.equal(f.forms.length,1);
});

test("a modern sender never matches by text, and a legacy single-user stream can still settle its pending text", async () => {
  for (const modern of [true,false]) {
    let done;
    const f=chat({send:() => new Promise(resolve => {done=resolve;})});
    const {session,ui,store,onTurn}=f.page;
    Object.assign(ui.log,{clientHeight:100,scrollHeight:400,scrollTop:300});
    if (!modern) {
      for (const obj of [session,f.me]) {
        delete obj.page_context;
        delete obj.chat_generation;
      }
      ui.chatGeneration=undefined;
    }
    const sending=f.send("same message");
    const row=inbound();
    delete row.meta.client_request_id;
    onTurn(row);
    assert.equal(store.pending.length, modern ? 1 : 0);
    done({turn:row});
    await sending;
    assert.equal(store.pending.length,0);
    assert.equal(store.order.length,1);
    assert.equal(f.forms.length,1);
  }
});

test("a different generation cannot settle via stream even after a retry", async () => {
  const f=await unknown();
  f.me.chat_generation=f.page.ui.chatGeneration="c".repeat(32);
  const [entry]=f.page.store.pending;
  await f.page.deliver(entry);
  f.page.onTurn(inbound());
  assert.equal(f.page.store.pending[0],entry);
  assert.equal(f.forms.length,2);
  assert.equal(f.forms[1].get("client_id"),f.forms[0].get("client_id"));
});

// Native disabled/hidden buttons lose focus to the body. Model that loss
// here so a test cannot pass just because the synthetic DOM retained focus.
function historyKey({ earlier = false, source = "keyboard" } = {}) {
  let release;
  const layout = {
    log: new Element("main"), frames: [],
    paint(view) { view.loadMore.hidden = !f.page.store.more && !view.historyFailed; },
  };
  const f = chat({ layout, history: () => new Promise(resolve => { release = resolve; }) });
  const { document: doc, ui, store, loadEarlier } = f.page;
  const { log, loadMore: button } = ui, { input } = f.composer;
  const state = { focused:true, dialog:false, hidden:false, handoffs:0 };
  doc.hasFocus = () => state.focused;
  doc.querySelector = sel => sel === "dialog[open]" && state.dialog ? {} : null;
  doc.body.append(log,input);
  log.append(button);
  Object.assign(log, { ownerDocument:doc, scrollTop:112, clientHeight:200, scrollHeight:600 });
  log.getClientRects = () => state.hidden ? [] : [{}];
  button.closest = () => state.hidden ? log : null;
  log.focus = options => {
    state.handoffs++;
    if (!options?.preventScroll) log.scrollTop=0;
    doc.activeElement=log;
  };
  for (const key of ["hidden","disabled"]) {
    let flag=false;
    Object.defineProperty(button,key,{ get:()=>flag, set(on) {
      flag=on;
      if (on && doc.activeElement===button) doc.activeElement=doc.body;
    }});
  }
  ui.paused=true;
  ui.historyFailed=!earlier;
  if (earlier) { store.more=true; store.addTurns([{...inbound(),id:50}]); }
  Object.assign(input,{value:"keep this text",selectionStart:2,selectionEnd:8,selectionDirection:"backward"});
  (source==="search" ? input : button).focus();
  const event = source==="search" ? undefined :
    {currentTarget:button,detail:source==="pointer"?1:0,isTrusted:source!=="script"};
  const pending = loadEarlier(event);
  if (event) event.currentTarget=null; // browser clears this at the end of dispatch
  const finish = async (result="last") => {
    release(result==="error" ? Promise.reject(Object.assign(new Error("unavailable"),{status:503})) :
      { more: result==="more", turns:result==="empty" ? [] : [inbound()] });
    await pending;
    assert.equal(f.requests.length,1);
    assert.equal(f.forms.length,0);
    assert.equal(button.disabled,false);
    assert.equal(button.hasAttribute("aria-disabled"),false);
    assert.equal(ui.historyBusy,false);
    assert.equal(ui.paused,true);
    assert.equal(log.scrollTop,112);
    assert.equal(input.value,"keep this text");
    assert.deepEqual([input.selectionStart,input.selectionEnd,input.selectionDirection],[2,8,"backward"]);
  };
  return {doc,ui,log,input,button,state,finish,loadEarlier};
}

for (const earlier of [false,true]) for (const result of ["error","more","last","empty"]) {
  test("keyboard history " + (earlier?"prepend ":"retry ") + result + " keeps a usable focus target",async () => {
    const h=historyKey({earlier});
    assert.equal(h.doc.activeElement,h.button);
    assert.equal(h.button.getAttribute("aria-disabled"),"true");
    await h.loadEarlier({currentTarget:h.button,detail:0,isTrusted:true});
    await h.finish(result);
    const stays=result==="error"||result==="more";
    assert.equal(h.doc.activeElement,stays?h.button:h.log);
    assert.equal(h.state.handoffs,stays?0:1);
    assert.equal(h.button.hidden,!stays);
  });
}

for (const mode of ["input","body","dialog","background","blur","resumed","hidden","generation","access","hold","pointer","search","script"]) {
  test("history completion cannot take focus from " + mode,async () => {
    const h=historyKey({source:mode});
    if (mode==="input") h.input.focus();
    if (mode==="body") h.doc.activeElement=h.doc.body;
    if (mode==="dialog") h.state.dialog=true;
    if (mode==="background") h.doc.hidden=true;
    if (mode==="blur") h.state.focused=false;
    if (mode==="resumed") h.ui.composer.epoch=1;
    if (mode==="hidden") h.state.hidden=true;
    if (mode==="generation") h.ui.memoryGeneration=1;
    if (mode==="access") h.ui.accessEpoch=1;
    if (mode==="hold") h.ui.memoryHeld={};
    await h.finish();
    assert.equal(h.state.handoffs,0);
    if (mode==="input"||mode==="search") assert.equal(h.doc.activeElement,h.input);
    if (mode==="body") assert.equal(h.doc.activeElement,h.doc.body);
  });
}

for (const more of [true,false]) for (const moved of [false,true]) {
  test("an older-page 503 then success preserves the old first row, more=" + more + ", moved=" + moved, async () => {
    let reads=0,resolve;
    const f=chat({history:async () => {
      if (++reads===1) throw Object.assign(new Error("try again"),{status:503});
      return new Promise(done => {resolve=done;});
    }});
    const {document:doc,store,ui,loadEarlier,rendered}=f.page;
    const {log,loadMore:button}=ui;
    const notice=ui.historyNotice=doc.createElement("p");
    doc.hasFocus=()=>true;
    doc.querySelector=()=>null;
    doc.body.append(log);
    log.append(notice,button);
    button.closest=()=>null;
    Object.assign(log,{scrollTop:0,scrollHeight:700,clientHeight:300});
    store.addTurns([{...inbound(),id:50}]);
    store.more=true;
    // Simulate a 21px notice, a 52px control and 110px of prepended text.
    const y=()=>84+(notice.textContent?21:0)+(store.more?52:0)+(store.firstId===50?0:110)-log.scrollTop;
    rendered.set("t50",{node:{getBoundingClientRect:()=>({top:y()})}});
    const key=()=>loadEarlier({isTrusted:true,detail:0,currentTarget:button});
    button.focus();
    assert.equal(await key(),false);
    const before=y();
    const pending=key();
    assert.equal(y(),before);
    assert.equal(notice.style.visibility,"hidden");
    if (moved) { f.composer.input.focus(); log.scrollTop=43; }
    const current=moved?y():before;
    resolve({turns:[inbound()],more});
    assert.equal(await pending,true);
    assert.equal(y(),current);
    assert.equal(notice.textContent,"");
    assert.equal(notice.style.visibility,"");
    assert.equal(doc.activeElement,moved?f.composer.input:more?button:log);
    assert.equal(reads,2);
    assert.equal(f.forms.length,0);
  });
}

// Model the available header width, not the viewport. The production branch
// uses measured overflow, so a sidebar or a larger font can also trigger it.
function measuredHeader(lang, width, geometry) {
  const f=chat({lang}), {document:doc,ui,store,paint}=f.page;
  const original=doc.createElement;
  let reads=0;
  if (geometry) doc.createRange=()=>{
    let part;
    return {
      selectNodeContents(node) { part=node; },
      getBoundingClientRect() { reads++; return {width:geometry(part,width)[0]}; },
    };
  };
  doc.createElement=tag=>{
    const node=original(tag);
    if (geometry) {
      node.getBoundingClientRect=()=>{ reads++; return {width:geometry(node,width)[1]}; };
      Object.defineProperties(node,{
        scrollWidth:{get:()=>{ reads++; return Math.round(geometry(node,width)[0]); }},
        clientWidth:{get:()=>{ reads++; return Math.round(geometry(node,width)[1]); }},
      });
      return node;
    }
    Object.defineProperties(node,{
      scrollWidth:{get:()=>{ reads++; return node.className==="progress-action" ? (lang==="ja"?84:72) : node.textContent.length*8; }},
      clientWidth:{get:()=>node.className==="progress-action"
        ? Math.max(0,Math.min(node.scrollWidth,width-ui.state.children[1].scrollWidth))
        : Math.min(node.scrollWidth,width)},
    });
    return node;
  };
  store.setWorking(true,"mcp");
  return {...f, reads:()=>reads, show(point,change) {
    if (change) width=change;
    ui.readingWidth=width;
    store.mcpProgress=point;
    paint();
    return ui.state.children;
  }};
}

for (const lang of ["zh-CN","zh-TW","en","ja"]) test(lang+" compact progress keeps the original reading for assistive technology and expands on resize",()=>{
  const f=measuredHeader(lang,160), {ui,store,workingText}=f.page;
  const point={progress:0.1+0.2,total:1};
  const raw=" · 0.30000000000000004 / 1";
  const [action,visible,exact]=f.show(point);
  assert.equal(action.textContent,toolProgress("mcp",point,lang).split(" · ")[0]);
  assert.equal(visible.textContent," · 30%");
  assert.equal(visible.getAttribute("aria-hidden"),"true");
  assert.equal(visible.getAttribute("title"),action.textContent+raw);
  assert.equal(exact.className,"sr-only progress-exact");
  assert.equal(exact.textContent,raw);
  assert.equal(exact.hasAttribute("aria-hidden"),false);
  assert.equal(workingText.textContent,action.textContent+raw);
  assert.equal(ui.progressTrack.value,point.progress);
  assert.equal(ui.progressTrack.max,point.total);
  assert.equal(store.mcpProgress,point);
  const reads=f.reads();
  for (let i=0;i<100;i++) assert.equal(f.show({...point},160)[1],visible);
  assert.equal(f.reads(),reads);
  const wide=f.show(point,720);
  assert.equal(wide.length,2);
  assert.equal(wide[1].textContent,raw);
  assert.equal(wide[1].hasAttribute("aria-hidden"),false);
  assert.equal(f.show(point,160)[1].textContent," · 30%");
  const [smallAction,small,original]=f.show(point,109);
  assert.match(smallAction.className,/sr-only/);
  assert.equal(small.textContent,"30%");
  assert.equal(small.getAttribute("title"),smallAction.textContent+raw);
  assert.equal(original.textContent,raw);
  assert.equal(f.show(point,160)[0].className,"progress-action");
  assert.equal(f.show({progress:4,total:8})[1].textContent," · 4 / 8");
  assert.equal(f.show({progress:2.5})[1].textContent," · 2.5");
  assert.equal(ui.state.children.length,2);
  f.show(null);
  assert.equal(ui.state.textContent,toolProgress("mcp",null,lang));
  store.setWorking(false);
  f.page.paint();
  assert.equal(ui.state.textContent,"");
  assert.deepEqual(f.requests,[]);
});

test("compact measurements never invent a total or round an unfinished operation to 0 or 100",()=>{
  const f=measuredHeader("ja",160);
  for(const [point,expected] of [
    [{progress:12345,total:100000},"12.35%"],
    [{progress:14680064,total:104857600},"14%"],
    [{progress:Number.MIN_VALUE,total:Number.MAX_VALUE},"<0.1%"],
    [{progress:0,total:Number.MAX_VALUE},"0%"],
    [{progress:0.9999999999999999,total:1},">99.9%"],
    [{progress:123456789,total:123456789},"100%"],
    [{progress:0.1+0.2},"0.3"],
    [{progress:1234567890123},"1.23e12"],
  ]) {
    const [action,amount,original]=f.show(point);
    const fits=expected!=="1.23e12";
    assert.equal(action.className,fits?"progress-action":"sr-only progress-action");
    assert.equal(amount.textContent,(fits?" · ":"")+expected);
    const full=toolProgress("mcp",point,"ja");
    assert.equal(original.textContent,full.slice(full.indexOf(" · ")));
    assert.equal(f.page.ui.progressTrack.hidden,point.total===undefined);
    assert.equal(f.page.ui.working.hidden,false);
  }
  const [action,amount,exact]=f.show({progress:14680064,total:104857600},42);
  assert.match(action.className,/sr-only/);
  assert.equal(amount.textContent,"14%");
  assert.equal(exact.textContent," · 14680064 / 104857600");
});

test("an unchanged Japanese reading follows the width of its own column as tabs move",()=>{
  const f=measuredHeader("ja",372);
  const point={progress:0.1+0.2,total:1};
  for(const [space,value] of [[372," · 0.30000000000000004 / 1"],[240," · 30%"],[372," · 0.30000000000000004 / 1"]]){
    const [action,amount]=f.show(point,space);
    assert.equal(action.className,"progress-action");
    assert.equal(amount.textContent,value);
    const reads=f.reads();
    for(let i=0;i<100;i++) assert.equal(f.show({...point},space)[1],amount);
    assert.equal(f.reads(),reads);
  }
  assert.equal(f.requests.length,0);
});

// Chrome rounds both CSSOM integer widths to the same pixel at these boundaries.
for (const [lang,point,short,label,amount,room] of [
  ["zh-CN",{progress:14680064,total:104857600},"14%",72,36.546875,108.21875],
  ["ja",{progress:0.1+0.2,total:1},"30%",84,36.546875,120.21875],
  ["en",{progress:12345,total:100000},"12.35%",67.265625,55.21875,122.21875],
]) test(lang+" fractional clipping of an action keeps a complete measurement without an ellipsis",()=>{
  const full=toolProgress("mcp",point,lang), raw=full.slice(full.indexOf(" · "));
  const f=measuredHeader(lang,room,(node,width)=>{
    const numeric=f.page.ui.state.children[1].textContent===raw?160:amount;
    return node.className==="progress-action"
      ? [label,Math.max(0,Math.min(label,width-numeric))]
      : [numeric,Math.min(numeric,width)];
  });
  for(const width of [room-1,room,room+1,room,160+label,159.671875+label,160+label]){
    const [action,value,exact]=f.show(point,width);
    const tiny=width<label+amount, wide=width>=label+160;
    assert.equal(action.className,tiny?"sr-only progress-action":"progress-action");
    assert.equal(value.textContent,wide?raw:tiny?short:" · "+short);
    assert.equal(exact?.textContent,wide?undefined:raw);
    assert.equal(value.getAttribute("title"),wide?null:full);
    const reads=f.reads();
    for(let i=0;i<100;i++) assert.equal(f.show({...point},width)[1],value);
    assert.equal(f.reads(),reads);
  }
});

test("a fractional cap on the quantity alone is detected for the full and short readings",()=>{
  const point={progress:14680064,total:104857600};
  const f=measuredHeader("zh-CN",160,(node,cap)=>{
    if (node.className==="progress-action") return [72,72];
    const text=node.textContent===" · 14%"?36.375:160;
    return [text,Math.min(text,cap)];
  });
  assert.equal(f.show(point,160)[1].textContent," · 14680064 / 104857600");
  assert.equal(f.show(point,159.75)[1].textContent," · 14%");
  assert.equal(f.show(point,36.375)[1].textContent," · 14%");
  assert.equal(f.show(point,36.125)[1].textContent,"14%");
});

// A new <img> can still lack intrinsic dimensions while using an existing blob URL.
// Simulate scroll before load, including the 120 -> 192 px case and a manual scroll.
for (const manual of [false,true]) test("a decoded chip keeps its dimensions through a send failure, manual="+manual,async()=>{
  const layout=phone(0);
  let reject,node;
  const f=chat({layout,send:()=>new Promise((_,fail)=>{reject=fail;})});
  const {page,composer}=f, file=new Blob(["preview"],{type:"image/png"});
  composer.files.push(file);
  page.renderChips();
  const [chip]=find(composer.chips,"img");
  Object.assign(chip,{complete:true,naturalWidth:192,naturalHeight:192});
  const initial=layout.log.scrollHeight;
  layout.paint=(view,entry)=>{
    if(entry) {
      node=page.pendingNode(entry,true,true);
      layout.resize(initial+(find(node,"img")[0].naturalHeight||120)-layout.log.scrollHeight);
    }
  };
  const done=f.send("讨论安排在周五上午。");
  const [sending]=find(node,"img");
  const top=layout.log.scrollTop;
  if(manual)layout.log.scrollTop-=12;
  if(!sending.naturalHeight)layout.resize(72);
  page.onScroll();
  reject(new Error("lost"));
  await done;
  const [failed]=find(node,"img");
  if(!failed.naturalHeight)layout.resize(72);
  layout.frame();
  const gap=layout.log.scrollHeight-layout.log.clientHeight-layout.log.scrollTop;
  assert.equal(gap,manual?12:0);
  assert.equal(layout.log.scrollTop,top-(manual?12:0));
  assert.equal(sending===chip&&failed===chip,true);
  assert.equal(f.forms.length,1);
  page.onTurn(inbound());
  assert.equal(page.previews.has(file),false);
});

for(const broken of [false,true]) test("a late preview keeps its slot alongside a loaded one, broken="+broken,async()=>{
  const f=chat({send:()=>{throw new Error("lost");}});
  const {page,composer}=f;
  composer.files.push(new Blob(["first"]),new Blob(["second"]));
  page.renderChips();
  const [ready,late]=find(composer.chips,"img");
  Object.assign(ready,{complete:true,naturalWidth:120,naturalHeight:260});
  Object.assign(late,{complete:false,naturalWidth:broken?180:0,naturalHeight:broken?140:0});
  await f.send("文字和图片");
  const [item]=page.store.pending;
  assert.equal(f.forms[0].getAll("image").length,2);
  const frame=late.parent;
  assert.equal(frame.className,"picture preview-slot");
  page.document.documentElement.lang="ja";
  Object.assign(late,{complete:true,naturalWidth:broken?0:300,naturalHeight:broken?0:180});
  const images=find(page.pendingNode(item,true,true),"img");
  assert.equal(images[0]===ready&&images[1]===late,true);
  assert.ok(images.every(image=>image.getAttribute("alt")==="送信待ちの画像"));
  for(const image of images) image.setAttribute=()=>assert.fail("a stable preview needs no attribute writes");
  page.pendingNode(item,false,true);
  assert.equal(ready.parent.className,"picture");
  assert.equal(late.parent===frame,true);
  page.onTurn(inbound());
  assert.equal(item.files.some(file=>page.previews.has(file)),false);
});

for (const [lang,latest,one,two] of [
  ["zh-CN","回到最新","1 条新消息","2 条新消息"],
  ["zh-TW","回到最新","1 則新訊息","2 則新訊息"],
  ["en","Jump to latest","1 new message","2 new messages"],
  ["ja","最新に戻る","新着メッセージ 1 件","新着メッセージ 2 件"],
]) test(lang+" pending actions keep the latest command after a small scroll or a pause",async()=>{
  const layout=phone(0);
  const f=chat({lang,layout,send:()=>{throw new Error("lost");}});
  const {page}=f,{ui,document}=page;
  await f.send("original");
  const label=document.createElement("span"),jump=document.createElement("button");
  jump.querySelector=()=>label;
  Object.assign(ui,{jump,pause:document.createElement("button"),waiting:{hidden:true},layout:{show(){}},search:{close(){}}});
  ui.log.focus=options=>{assert.equal(options.preventScroll,true);document.activeElement=ui.log;};
  const command=()=>page.appCommands(ui).find(item=>item.id==="latest");
  const bottom=ui.log.scrollTop;
  page.renderFollowing();
  assert.equal(command(),undefined);
  ui.log.scrollTop=bottom-1;
  page.onScroll();
  assert.ok(jump.hidden);
  ui.log.scrollTop=bottom-5;
  page.onScroll();
  assert.equal(ui.log.scrollTop,bottom-5);
  assert.equal(command().label,latest);
  assert.equal(label.textContent,latest);
  assert.equal(jump.getAttribute("aria-label"),latest);
  assert.equal(jump.title,latest);
  assert.equal(jump.dataset.badge,"");
  ui.log.scrollTop=bottom;
  page.onScroll();
  page.store.setWorking(true);
  page.renderFollowing();
  assert.ok(jump.hidden&&!ui.pause.hidden);
  page.pauseFollowing();
  assert.ok(!jump.hidden&&ui.pause.hidden);
  assert.equal(page.nearBottom(),false);
  for(const [i,text] of [one,two].entries()){
    page.onTurn({id:i+1,at:i+1,direction:"out",text:"reply",meta:{}});
    assert.equal(label.textContent,text);
    assert.equal(jump.dataset.badge,String(i+1));
    assert.equal(jump.getAttribute("aria-label"),text+" · "+latest);
    assert.equal(command().label,latest);
    assert.equal(ui.log.scrollTop,bottom);
  }
  jump.dataset.count="999";
  page.renderFollowing();
  assert.equal(jump.dataset.badge,"999");
  page.onTurn({id:3,at:3,direction:"out",text:"reply",meta:{}});
  assert.equal(jump.dataset.badge,"999+");
  assert.equal(jump.dataset.count,"1000");
  assert.equal(jump.title,two.replace("2","1000")+" · "+latest);
  assert.equal(jump.getAttribute("aria-label"),jump.title);
  jump.focus();
  command().run();
  assert.equal(document.activeElement,ui.log);
  assert.equal(command(),undefined);
  assert.equal(jump.dataset.count,"0");
  assert.equal(jump.dataset.badge,"");
  assert.equal(label.textContent,latest);
  assert.equal(jump.getAttribute("aria-label"),latest);
  assert.equal(page.store.pending.length,1);
  assert.equal(f.forms.length,1);
});

for (const [height, gap, reducedMotion, expected] of [
  [344, 5, false, "smooth"], [344, 687.5, false, "smooth"], [344, 688, false, "smooth"],
  [344, 688.5, false, "auto"], [344, 9499, false, "auto"], [664, 9500, false, "auto"],
  [664, 688.5, false, "smooth"], [664, 5, true, "auto"], [664, 9500, true, "auto"],
  [undefined, 9500, false, "smooth"], [0, 9500, false, "smooth"],
]) test("latest command keeps focus and respects viewport distance and motion " + [height, gap, reducedMotion], async () => {
  const layout = phone(0);
  layout.reducedMotion = reducedMotion;
  const f = chat({ layout, send: () => { throw new Error("lost"); } });
  await f.send("original");
  const { page } = f, { ui, document } = page;
  const jump = document.createElement("button"), label = document.createElement("span");
  jump.querySelector = () => label;
  const bottom = 12000, moves = [];
  let focused = 0;
  const log = {
    clientHeight: height, scrollHeight: bottom + (height || 0), scrollTop: bottom - gap,
    focus(options) { assert.equal(options.preventScroll, true); focused++; document.activeElement = log; },
    scrollTo({ top, behavior }) { assert.equal(top, this.scrollHeight); moves.push(behavior); this.scrollTop = bottom; },
  };
  Object.assign(ui, { log, jump, pause: {}, waiting: { hidden: true }, layout: { show() {} }, search: { close() {} } });
  page.pauseFollowing();
  jump.dataset.count = "101";
  page.renderFollowing();
  const latest = page.appCommands(ui).find(item => item.id === "latest");
  jump.focus();
  latest.run();
  assert.deepEqual(moves, [expected]);
  assert.equal(log.scrollTop, bottom);
  assert.equal(document.activeElement, log);
  assert.equal(jump.dataset.count, "0");
  assert.ok(jump.hidden);
  latest.run();
  assert.equal(log.scrollTop, bottom);
  assert.equal(focused, 1);
  assert.equal(f.forms.length, 1);
  assert.equal(page.store.pending.length, 1);
});

for (const mode of [
  "unknown", "rejected", "success", "receipt", "pointer", "script", "unfocused", "input",
  "body", "away and back", "scroll", "scroll and back", "before scroll event", "offscreen",
  "hidden", "dialog", "blur", "inert", "hold", "generation", "access", "space", "replacement",
  "cleared", "missed handoff", "reconnected", "401", "403", "aborted",
]) test("keyboard retry hands off only its own failure notice: " + mode, async () => {
  let settle;
  const layout = phone(0);
  const f = chat({ layout, send: n => {
    if (n !== 2) throw new Error("unknown");
    return new Promise(resolve => { settle = resolve; });
  }});
  const { page, composer } = f, { ui, document: doc, store, rendered } = page;
  const { log } = ui, { input } = composer;
  const listeners = new Set(), focused = [];
  let blocked = false, dialog = false, front = true, retry, tag;
  doc.hasFocus = () => front;
  doc.querySelector = () => dialog ? {} : null;
  Object.assign(log, {
    isConnected: true, closest: () => blocked ? log : null, contains: node => node === tag,
    getBoundingClientRect: () => ({ top: 40, bottom: 264 }),
    addEventListener(type, fn) { assert.equal(type, "blur"); listeners.add(fn); },
    removeEventListener(type, fn) { assert.equal(type, "blur"); listeners.delete(fn); },
  });
  const focus = node => options => {
    assert.ok(options.preventScroll);
    if (doc.activeElement === log) for (const fn of listeners) fn();
    doc.activeElement = node;
    focused.push(node);
  };
  log.focus = mode === "missed handoff" ? () => {} : focus(log);
  layout.paint = (_, entry) => {
    if (retry && doc.activeElement === retry) doc.activeElement = doc.body;
    if (!entry) return;
    const node = page.pendingNode(entry, true, true);
    [retry] = find(node, "button");
    [tag] = find(node, "span");
    node.querySelector = s => s === ".retry" ? retry : s === ".meta.error .tag" ? tag : null;
    tag.focus = focus(tag);
    tag.getBoundingClientRect = () => ({ top: mode === "offscreen" ? 10 : 120, height: 20, bottom: 140 });
    rendered.set("p" + entry.clientId, { node });
  };
  await f.send("first");
  const entry = store.pending[0], original = retry;
  Object.assign(input, { value: "do not submit", selectionStart: 2, selectionEnd: 5 });
  (mode === "unfocused" ? input : original).focus();
  const press = () => original.listeners.get("click")({
    isTrusted: mode !== "script", detail: mode === "pointer" ? 1 : 0, currentTarget: original,
  });
  const pending = press();
  assert.equal(entry.state, "sending");
  const handoff = !["pointer", "script", "unfocused", "missed handoff"].includes(mode);
  assert.equal(doc.activeElement === log, handoff);
  assert.equal(listeners.size, Number(handoff));
  await press();
  assert.equal(f.forms.length, 2);
  if (mode === "input") input.focus();
  if (mode === "body") doc.activeElement = doc.body;
  if (mode === "away and back") { for (const fn of listeners) fn(); input.focus(); log.focus({ preventScroll: true }); }
  if (mode.startsWith("scroll") || mode === "before scroll event") {
    log.scrollTop -= 14;
    if (mode !== "before scroll event") page.onScroll();
    if (mode === "scroll and back") { log.scrollTop += 14; page.onScroll(); }
  }
  if (mode === "hidden") doc.hidden = true;
  if (mode === "dialog") dialog = true;
  if (mode === "blur") front = false;
  if (mode === "inert") blocked = true;
  if (mode === "hold") ui.memoryHeld = {};
  if (mode === "generation") ui.memoryGeneration = 1;
  if (mode === "access") ui.accessEpoch = 1;
  if (mode === "space") f.location.search = "?space=other";
  if (mode === "replacement") store.pending[0] = { ...entry };
  if (mode === "missed handoff") doc.activeElement = log;
  if (mode === "reconnected") composer.epoch = 1;
  if (mode === "cleared") { page.clear(); assert.equal(listeners.size, 0); }
  if (mode === "receipt") page.onTurn(inbound());
  const prior = doc.activeElement, top = log.scrollTop;
  const status = mode === "rejected" ? 422 : Number(mode) || 503;
  const error = Object.assign(new Error("offline"), { status, name: mode === "aborted" ? "AbortError" : "Error" });
  settle(mode === "success" ? { turn: inbound() } : Promise.reject(error));
  await pending;
  assert.equal(listeners.size, 0);
  assert.equal(log.scrollTop, top);
  if (mode === "unknown" || mode === "rejected") {
    assert.ok(doc.activeElement === tag && tag.tagName === "SPAN" && tag.tabIndex === -1);
    assert.equal(tag.getAttribute("id"), retry.getAttribute("aria-describedby"));
    assert.equal(tag.listeners.size, 0);
    await press();
  } else assert.ok(doc.activeElement === prior);
  if (!handoff) assert.equal(focused.length, 0);
  assert.equal(f.forms.length, 2);
  assert.equal(f.forms[0].get("client_id"), f.forms[1].get("client_id"));
  assert.equal(f.forms[1].get("text"), "first");
  assert.deepEqual([input.value, input.selectionStart, input.selectionEnd], ["do not submit", 2, 5]);
});
