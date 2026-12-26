import assert from "node:assert/strict";
import { test } from "node:test";
import { api, artifactBlob, Live, invalidateRequests, scopedURL, setRequestContext, whoAmI } from "../../src/personal_agent/channels/web/static/api.js";

const space = "private-a", page = "a".repeat(32), generation = "b".repeat(32);
const original = { principal_id: "first", space_id: space, page_context: page, chat_generation: generation };
const url = path => new URL(path, "https://example.invalid");

function fixture(t) {
  const oldLocation = globalThis.location, oldSource = globalThis.EventSource;
  const calls = [], sources = [];
  let browser = { ...original };
  globalThis.location = { origin: "https://example.invalid", search: "" };
  globalThis.EventSource = class {
    constructor(path) { sources.push(path); this.listeners = new Map(); }
    addEventListener(name, callback) { this.listeners.set(name, callback); }
    close() { this.closed = true; }
  };
  t.after(() => {
    invalidateRequests();
    if (oldLocation) globalThis.location = oldLocation; else delete globalThis.location;
    if (oldSource) globalThis.EventSource = oldSource; else delete globalThis.EventSource;
  });
  t.mock.method(globalThis, "fetch", async (path, init) => {
    const actual = url(path);
    calls.push({ actual, init });
    const check = actual.searchParams.get("page_context");
    const selected = actual.searchParams.get("space");
    if ((check && check !== browser.page_context) || (selected && selected !== browser.space_id)) {
      return Response.json({ error: "forbidden" }, { status: 403 });
    }
    if (actual.pathname === "/api/v3/me") return Response.json({ ...browser, principal: { id: browser.principal_id } });
    if (actual.pathname.startsWith("/api/artifacts/")) return new Response("synthetic file");
    return Response.json({ ok: true, ...browser });
  });
  return { calls, sources, change: patch => { browser = { ...browser, ...patch }; } };
}

function bound(path) {
  const query = url(path).searchParams;
  assert.deepEqual(query.getAll("space"), [space]);
  assert.deepEqual(query.getAll("page_context"), [page]);
  assert.equal(query.has("chat_generation"), false);
}

test("the initial verified scope follows every API call, download and EventSource, never a workspace navigation", async t => {
  const f = fixture(t);
  const session = await api("/api/session");
  assert.equal(f.calls.shift().actual.search, "");
  setRequestContext(session.principal_id, session);
  await api("/api/history?limit=40");
  await whoAmI();
  await whoAmI(space);
  await api("/api/assistant/cards");
  await artifactBlob("c".repeat(32));
  for (const path of ["/api/messages", "/api/approvals/1", "/api/assistant/cards/demo/begin",
    "/api/v3/memory/write", "/api/v4/agent-tasks", "/api/logout"]) {
    await api(path, { method: "POST", json: { example: true } });
  }
  assert.equal(f.calls.length, 11);
  for (const { actual, init } of f.calls) { bound(actual); assert.equal(init.cache, "no-store"); }
  const live = new Live({ after: () => 27, onState() {}, onHello() {} });
  live.start();
  live.reconnect();
  live.stop();
  assert.equal(f.sources.length, 2);
  for (const path of f.sources) { bound(path); assert.equal(url(path).searchParams.get("after"), "27"); }
  bound(scopedURL("/api/media/" + "d".repeat(64)));
  for (const path of ["/", "/workspace?tab=tasks", "/workspace?tab=devices"]) {
    assert.equal(url(scopedURL(path)).searchParams.has("page_context"), false);
  }
  assert.equal(globalThis.location.search, "");
});

test("another tab switching accounts or signing in again cannot redirect a stale reader or multipart retry", async t => {
  const f = fixture(t);
  setRequestContext(original.principal_id, original);
  for (const next of [
    { principal_id: "second", space_id: "private-b", page_context: "c".repeat(32) },
    { ...original, page_context: "d".repeat(32) },
  ]) {
    f.change(next);
    const form = new FormData();
    form.set("client_id", "same-request");
    form.set("text", "合成消息");
    form.append("image", new Blob(["fake"]), "sample.png");
    await assert.rejects(api("/api/messages", { method: "POST", form }), { status: 403 });
    await assert.rejects(api("/api/history"), { status: 403 });
    assert.equal(await whoAmI(), 403);
    await assert.rejects(api("/api/session"), { status: 403 });
  }
  for (const { actual } of f.calls) bound(actual);
});

test("a bound stream accepts chat frames only between its own hello and disconnect", t => {
  fixture(t);
  setRequestContext(original.principal_id, original);
  const frames = [];
  const live = new Live({
    after: () => 7, onState() {}, onHello() {}, onTurn: data => frames.push(data.id),
    onDrafts: () => frames.push("draft"), onMemoryInvalidated: () => frames.push("reset"),
  });
  live.start();
  const source = live.source;
  const send = (event, data = {}) => source.listeners.get(event)({ data: JSON.stringify(data) });
  send("turn", { id: 1 });
  send("hello", { chat_generation: generation });
  send("turn", { id: 2 });
  source.readyState = 0;
  source.onerror();
  send("drafts");
  send("hello", { chat_generation: generation });
  send("turn", { id: 3 });
  invalidateRequests();
  send("turn", { id: 4 });
  send("memory_invalidated");
  live.stop();
  assert.deepEqual(frames, [2, 3]);
});

test("blank, conflicting or duplicate scope arguments fail before a request, even on a bare home page", async t => {
  const f = fixture(t);
  setRequestContext(original.principal_id, original);
  for (const suffix of ["?space=", "?space=other", "?space=private-a&space=private-a",
    "?page_context=", "?page_context=bad", "?page_context=" + page + "&page_context=" + page,
    "?chat_generation=" + generation]) {
    await assert.rejects(api("/api/v3/memory" + suffix), { status: 403 });
  }
  globalThis.location.search = "?space=" + space;
  for (const path of ["/workspace/../api/messages", "//example.invalid/api/messages", "/api/../workspace"]) {
    await assert.rejects(api(path, { method: "POST" }), { status: 403 });
  }
  for (const search of ["?space=other", "?space=", "?space=private-a&space=private-a"]) {
    globalThis.location.search = search;
    await assert.rejects(api("/api/messages", { method: "POST" }), { status: 403 });
  }
  assert.equal(f.calls.length, 0);
});

test("an invalid modern binding is rejected and explicit teardown is needed to change the account", t => {
  fixture(t);
  for (const bad of [{ page_context: "" }, { page_context: "A".repeat(32) },
    { space_id: "" }, { principal_id: "another" }, { page_context: null }]) {
    assert.throws(() => setRequestContext("first", { ...original, ...bad }), { status: 403 });
  }
  setRequestContext(original.principal_id, original);
  assert.throws(() => setRequestContext("first", { ...original, page_context: "d".repeat(32) }), { status: 403 });
  invalidateRequests();
  assert.equal(scopedURL("/api/session"), "/api/session");
});
