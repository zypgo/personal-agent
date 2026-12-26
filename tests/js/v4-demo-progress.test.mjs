import assert from "node:assert/strict";
import { test } from "node:test";
import { Live } from "../../src/personal_agent/channels/web/static/api.js";
import { Store } from "../../src/personal_agent/channels/web/static/store.js";
import * as activity from "../../src/personal_agent/channels/web/static/activity.js";

const me = { principal: { id: "owner", is_admin: true }, role: "owner", space_id: "personal-owner",
  spaces: [{ id: "personal-owner", kind: "personal", owner_id: "owner" }] };
const owner = { me, space: me.space_id };

test("a transient measurement needs the current tool and is never a result or a percentage", () => {
  const store = new Store();
  store.setMcpProgress({ progress: 4 }, owner);
  assert.equal(store.mcpProgress, null);
  store.setWorking(true, "web_search");
  store.setMcpProgress({ progress: 1 }, owner);
  assert.equal(store.mcpProgress, null);
  store.setWorking(true); // hello has no tool
  const value = { progress: 0, total: 3.5 };
  assert.equal(store.setMcpProgress(value), false, "unverified frames are ignored");
  assert.equal(store.setMcpProgress(value, owner), true);
  value.progress = 42;
  assert.deepEqual(store.mcpProgress, { progress: 0, total: 3.5 });
  assert.equal(store.setMcpProgress({ progress: 0, total: 3.5 }, owner), false);
  assert.equal(store.setMcpProgress({ progress: 3.5, total: 3.5 }, owner), true);
  assert.equal(store.setMcpProgress({ progress: 3, total: 3.5 }, owner), false);
  assert.equal(store.mcpProgress.progress, 3.5);
  assert.equal(activity.toolProgress(store.tool, store.mcpProgress), "正在使用工具 · 3.5 / 3.5");
  for (const lang of ["zh-CN", "zh-TW", "en", "ja"]) {
    const text = activity.toolProgress("mcp", { progress: 0.125 }, lang);
    assert.match(text, /0\.125$/);
    assert.doesNotMatch(text, /%|完成|done|\/|mcp/i);
  }
  assert.equal(activity.toolProgress("shell", { progress: 7 }), "正在运行命令…");
  assert.equal(store.working, true);
  assert.equal(store.lastId, 0);
  assert.deepEqual(store.timeline, []);
  store.setWorking(true, "mcp");
  assert.equal(store.mcpProgress, null);
  store.setMcpProgress({ progress: 0 }, owner);
  store.setMcpProgress({}, owner);
  assert.equal(store.mcpProgress, null);
  store.setMcpProgress({ progress: 2 }, owner);
  store.setWorking(false);
  assert.equal(store.mcpProgress, null);
});

test("malformed, overshared and out-of-range frames cannot remain in the page", () => {
  const store = new Store();
  store.setWorking(true, "mcp");
  for (const frame of [null, [], true, "private", {}, { total: 3 }, { progress: true },
    { progress: "3" }, { progress: Infinity }, { progress: -1 }, { progress: NaN },
    { progress: 4, total: 3 }, { progress: 0, total: 0 }, { progress: 0, total: null },
    { progress: 1, total: false }, { progress: 1, total: Infinity },
    { progress: 3, name: "private" }, { progress: 3, run_id: "private" },
    { progress: 1, message: "private" }]) {
    store.setMcpProgress({ progress: 1 }, owner);
    assert.equal(store.mcpProgress.progress, 1);
    store.setMcpProgress(frame, owner);
    assert.equal(store.mcpProgress, null);
    assert.equal(activity.toolProgress("mcp", frame), "正在使用工具…");
  }
});

test("only the instance owner's unambiguous personal conversation can display progress", () => {
  const allows = patch => activity.canShowMcpProgress({ me: { ...me, ...patch }, space: me.space_id });
  assert.equal(allows({}), true);
  assert.equal(allows({ principal: { id: "owner", is_admin: false } }), false);
  assert.equal(allows({ principal: { id: "other", is_admin: true } }), false);
  assert.equal(allows({ spaces: [...me.spaces, ...me.spaces] }), false);
  assert.equal(allows({ role: "viewer" }), false);
  assert.equal(allows({ spaces: [{ ...me.spaces[0], kind: "project" }] }), false);
  assert.equal(activity.canShowMcpProgress(null), false);
  assert.equal(activity.canShowMcpProgress({ me, space: "project" }), false);
});

test("a conversation reset retires receipt summaries without mutating or deleting the original transcript", () => {
  const turn = Object.freeze({ id: 7, direction: "out", text: "已核对", memory_receipt: { count: 2 } });
  const store = new Store();
  store.addTurns([turn]);
  store.clearMemoryReceipts();
  assert.equal(store.lastId, 7);
  assert.equal(store.turns.get(7).text, turn.text);
  assert.equal(store.turns.get(7).memory_receipt, undefined);
  store.addTurns([turn]);
  assert.equal(store.turns.get(7).memory_receipt, undefined);
  assert.equal(turn.memory_receipt.count, 2);
});

test("only an open, current stream can deliver progress, without advancing the turn cursor", t => {
  const previous = globalThis.EventSource;
  globalThis.EventSource = class {
    constructor(url) { this.url = url; this.listeners = new Map(); }
    addEventListener(name, listener) { this.listeners.set(name, listener); }
    emit(name, data) { this.listeners.get(name)?.({ data }); }
    close() {}
  };
  t.after(() => { if (previous) globalThis.EventSource = previous; else delete globalThis.EventSource; });
  const store = new Store();
  let invalidations = 0;
  const live = new Live({
    after: () => 7, onTurn: () => assert.fail("progress is not a turn"),
    onHello: () => store.setWorking(true), onMcpProgress: frame => store.setMcpProgress(frame, owner),
    onMemoryInvalidated: () => { invalidations++; store.setMcpProgress(null); },
    onState: state => { if (state !== "open") store.setMcpProgress(null); },
  });
  live.start();
  const first = live.source;
  first.emit("mcp_progress", '{"progress":2}');
  first.emit("memory_invalidated", "{}");
  assert.equal(invalidations, 0);
  assert.equal(store.mcpProgress, null);
  first.emit("hello", "{}");
  first.emit("mcp_progress", '{"progress":2}');
  assert.deepEqual(store.mcpProgress, { progress: 2 });
  first.emit("memory_invalidated", "{}");
  assert.equal(invalidations, 1);
  assert.equal(store.mcpProgress, null);
  first.emit("mcp_progress", '{"progress":2}');
  first.emit("mcp_progress", '{"progress":');
  assert.equal(store.mcpProgress, null);
  first.emit("mcp_progress", '{"progress":3}');
  first.readyState = 0;
  first.onerror();
  first.emit("mcp_progress", '{"progress":4}');
  assert.equal(store.mcpProgress, null);
  live.reconnect();
  assert.equal(live.source.url, "/api/stream?after=7");
  live.source.emit("hello", "{}");
  first.emit("mcp_progress", '{"progress":5}');
  first.emit("memory_invalidated", "{}");
  assert.equal(invalidations, 1);
  assert.equal(store.mcpProgress, null);
  live.source.emit("mcp_progress", '{"progress":6}');
  assert.equal(store.mcpProgress.progress, 6);
  live.stop();
  assert.equal(store.mcpProgress, null);
});
