// The service worker, run against a pretend browser: what it keeps, what it never touches, and what
// it does when the network is gone. The one rule that matters is that /api/ (the conversation, the
// pictures, the live stream) is never answered from a copy.
// Service worker，在一个假的浏览器里运行：它保存什么、从不碰什么，以及网络断了之后它做什么。要紧的
// 那条规则是，/api/（对话、图片、实时流）永远不会用一份副本来回答。

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const SOURCE = readFileSync(fileURLToPath(new URL("../../src/personal_agent/channels/web/static/sw.js", import.meta.url)), "utf8");
const ORIGIN = "http://localhost:8765";

function boot({ version = "v1", stores = {} } = {}) {
  const handlers = {};
  const state = { skipped: 0, claimed: 0, fetched: [], precached: [], written: [], online: true, status: 200 };
  const caches = new Map(Object.entries(stores).map(([name, urls]) => [name, new Map(urls.map((u) => [new URL(u, ORIGIN).href, new Response("old " + u)]))]));
  const keyOf = (x) => new URL(typeof x === "string" ? x : x.url, ORIGIN).href;
  const cacheApi = {
    keys: async () => [...caches.keys()],
    delete: async (name) => caches.delete(name),
    open: async (name) => {
      if (state.denied) throw Error("storage blocked");
      if (!caches.has(name)) caches.set(name, new Map());
      const store = caches.get(name);
      return {
        addAll: async (requests) => {
          for (const request of requests) {
            state.precached.push(request);
            store.set(keyOf(request), new Response("shell " + request.url));
          }
        },
        put: async (request, response) => {
          if (state.pendingWrite) await state.pendingWrite;
          state.written.push(request);
          store.set(keyOf(request), response);
        },
        match: async (request) => store.get(keyOf(request))?.clone(),
        keys: async () => [...store.keys()],
      };
    },
  };
  const self = {
    location: { origin: ORIGIN },
    addEventListener: (type, fn) => (handlers[type] = fn),
    skipWaiting: async () => void (state.skipped += 1),
    clients: { claim: async () => void (state.claimed += 1) },
  };
  const net = async (request) => {
    state.fetched.push(request.url);
    if (!state.online) throw new TypeError("network down");
    const fresh = new Response("fresh " + request.url, { status: state.status, headers: state.headers });
    if (state.redirected) Object.defineProperty(fresh, "redirected", { value: true });
    return fresh;
  };
  // In a worker "/" means this origin's page; Node's Request wants a whole address.
  // 在 worker 里，"/" 指这个源的页面；Node 的 Request 要的是完整的地址。
  class WorkerRequest {
    constructor(url, init = {}) {
      this.url = new URL(url, ORIGIN).href;
      Object.assign(this, init);
    }
  }
  new Function("self", "caches", "fetch", "Request", SOURCE.replace("{{version}}", version))(self, cacheApi, net, WorkerRequest);
  return { handlers, state, caches };
}

async function lifecycle(worker, type) {
  const waiting = [];
  worker.handlers[type]({ waitUntil: (p) => waiting.push(p) });
  await Promise.all(waiting);
}

function ask(worker, url, { method = "GET", mode = "cors" } = {}) {
  const event = { request: { method, url: new URL(url, ORIGIN).href, mode }, answer: null };
  event.respondWith = (p) => (event.answer = Promise.resolve(p));
  const waiting = [];
  event.waitUntil = promise => waiting.push(promise);
  worker.handlers.fetch(event);
  event.done = Promise.all(waiting);
  return event;
}

test("it listens for install, activate and fetch, and nothing else", () => {
  assert.deepEqual(Object.keys(boot().handlers).sort(), ["activate", "fetch", "install"]);
});

test("installing keeps the page and its files, fetched fresh, then takes over at once", async () => {
  const worker = boot({ version: "abc123" });
  await lifecycle(worker, "install");
  const kept = [...worker.caches.get("pa-shell-abc123").keys()].map((u) => u.replace(ORIGIN, ""));
  assert.ok(kept.includes("/") && kept.includes("/manifest.webmanifest"));
  assert.ok(kept.includes("/static/app.js?v=abc123") && kept.includes("/static/style.css?v=abc123"));
  assert.equal(worker.state.skipped, 1);
  // Fetched past the browser's own cache, so a new version never keeps an old file.
  // 绕过浏览器自己的缓存去取，这样新版本不会一直留着旧文件。
  assert.ok(worker.state.precached.length > 0 && worker.state.precached.every((r) => r.cache === "reload"));
});

test("nothing it keeps is under /api/", async () => {
  const worker = boot();
  await lifecycle(worker, "install");
  for (const urls of [...worker.caches.values()].map((c) => [...c.keys()])) {
    assert.ok(urls.every((u) => !new URL(u).pathname.startsWith("/api/")), urls.join(", "));
  }
});

test("all installed icons are available offline, while pairing artwork is loaded only on demand", async () => {
  const worker = boot();
  await lifecycle(worker, "install");
  const urls = worker.state.precached.map(entry => new URL(entry.url).pathname);
  for (const path of ["/static/pairing-swifts.webp", "/static/pairing-swifts.png"]) {
    assert.equal(urls.includes(path), false);
    assert.equal(ask(worker, path).answer, null);
  }
  worker.state.online = false;
  for (const asset of ["icon.svg", "icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png"]) {
    const path = "/static/" + asset;
    assert.ok(urls.includes(path), asset);
    assert.equal((await ask(worker, path).answer).status, 200);
  }
});

test("only Obsidian's two public files are kept, never source state, queries or writes", async () => {
  const worker = boot();
  await lifecycle(worker, "install");
  const cache = worker.caches.get("pa-shell-v1");
  const kept = [...cache.keys()].filter(url => url.includes("obsidian"));
  assert.deepEqual(kept.sort(), [ORIGIN + "/static/obsidian.css", ORIGIN + "/static/obsidian.js"]);
  for (const online of [true, false]) {
    worker.state.online = online;
    for (const method of ["GET", "POST"]) {
      for (const path of ["/api/v3/obsidian", "/api/v3/obsidian?space=personal-owner",
        "/api/v3/obsidian/query", "/api/v3/obsidian/write", "/%61pi/v3/obsidian"]) {
        assert.equal(ask(worker, path, { method }).answer, null);
      }
    }
  }
  assert.deepEqual(worker.state.fetched, []);
  assert.deepEqual(worker.state.written, []);
  for (const asset of kept) assert.equal((await ask(worker, asset).answer).status, 200);
});

test("memory caches only public modules and style, never a personal request", async () => {
  const worker = boot();
  await lifecycle(worker, "install");
  const cache = worker.caches.get("pa-shell-v1");
  const files = [...cache.keys()].filter(url => url.includes("memory")).sort();
  assert.deepEqual(files, [ORIGIN + "/static/chat-memory.js", ORIGIN + "/static/memory.css", ORIGIN + "/static/memory.js"]);
  for (const online of [true, false]) {
    worker.state.online = online;
    for (const path of ["/api/v3/memory", "/api/v3/memory/query", "/api/v3/memory/write", "/%61pi/v3/memory"]) {
      for (const method of ["POST", "GET"]) {
        assert.equal(ask(worker, path, { method }).answer, null);
        assert.equal(ask(worker, path + "?space=personal-fixture", { method }).answer, null);
      }
    }
  }
  assert.deepEqual(worker.state.fetched, []);
  assert.deepEqual(worker.state.written, []);
  for (const file of files) assert.equal((await ask(worker, file).answer).status, 200);
  assert.equal((await ask(worker, "/static/memory.css?v=v1").answer).status, 200);
  assert.equal((await ask(worker, "/static/memory.js?space=private").answer).status, 503);
});

test("scoped pages and unrecognized queries never enter cache keys or replace public files", async () => {
  const worker = boot();
  await lifecycle(worker, "install");
  const cache = worker.caches.get("pa-shell-v1");
  const installed = [...cache.keys()];
  for (const url of ["/?space=private", "/workspace?tab=tasks&space=private", "/workspace?invite=synthetic", "/static/app.js?v=v1&other=private", "/static/product-shell.css?v=old"]) {
    const event = ask(worker, url, { mode: "navigate" });
    assert.equal(await (await event.answer).text(), "fresh " + ORIGIN + url);
    await event.done;
  }
  assert.deepEqual(worker.state.written, []); assert.deepEqual([...cache.keys()], installed);
  worker.state.online = false;
  const path = "/workspace?tab=tasks&space=private";
  cache.set(ORIGIN + path, new Response("obsolete personalized body"));
  const offline = await ask(worker, path, { mode: "navigate" }).answer;
  assert.equal(await offline.text(), "shell " + ORIGIN + "/workspace");
  assert.equal((await ask(worker, path).answer).status, 503, "only actual navigation may substitute a public page");
  assert.equal((await ask(worker, "/static/app.js?v=v1&other=private").answer).status, 503);
});

test("an online page stays available when browser storage is disabled, delayed or full", async () => {
  const worker = boot();
  worker.state.denied = true;
  const request = ask(worker, "/workspace");
  assert.equal(await (await request.answer).text(), "fresh " + ORIGIN + "/workspace");
  await request.done;
  worker.state.online = false;
  assert.equal((await ask(worker, "/workspace", { mode: "navigate" }).answer).status, 503);
  worker.state.denied = false; worker.state.online = true;
  let release;
  worker.state.pendingWrite = new Promise(done => { release = done; });
  const next = ask(worker, "/static/product-shell.js");
  assert.equal((await next.answer).status, 200);
  assert.deepEqual(worker.state.written, []);
  release(); await next.done;
  assert.deepEqual(worker.state.written, ["/static/product-shell.js"], "only the public key is saved, never request headers");
});

test("private, no-store and redirected responses are returned online but never reused offline", async () => {
  for (const options of [{ headers: { "cache-control": "private, max-age=3" } }, { headers: { "cache-control": "No-Store" } }, { redirected: true }]) {
    const worker = boot({ stores: { "pa-shell-v1": ["/workspace"] } });
    Object.assign(worker.state, options);
    const request = ask(worker, "/workspace");
    assert.equal((await request.answer).status, 200);
    await request.done;
    assert.deepEqual(worker.state.written, []);
    worker.state.online = false;
    assert.equal(await (await ask(worker, "/workspace").answer).text(), "old /workspace");
  }
});

test("a new version clears the old copies of itself, and only those", async () => {
  const worker = boot({ version: "new", stores: { "pa-shell-old": ["/"], "pa-shell-new": ["/"], "someone-elses": ["/"] } });
  await lifecycle(worker, "activate");
  assert.deepEqual([...worker.caches.keys()].sort(), ["pa-shell-new", "someone-elses"]);
  assert.equal(worker.state.claimed, 1);
});

for (const [what, url, options] of [
  ["the conversation", "/api/history?limit=40"],
  ["the live stream", "/api/stream?after=3"],
  ["a picture", "/api/media/" + "a".repeat(64)],
  ["the approvals", "/api/approvals"],
  ["an encoded API prefix", "/%61pi/history"],
  ["an encoded API separator", "/api%2Fhistory"],
  ["an unknown server route", "/private/report"],
  ["an unknown static path", "/static/../%61pi/history"],
  ["its own file", "/sw.js"],
  ["a message being sent", "/static/app.js", { method: "POST" }],
  ["another site", "https://example.com/static/app.js"],
]) {
  test(`it does not answer for ${what}: the browser asks the network itself`, async () => {
    const worker = boot();
    await lifecycle(worker, "install");
    worker.state.fetched.length = 0;
    const event = ask(worker, url, options);
    assert.equal(event.answer, null);
    assert.deepEqual(worker.state.fetched, []);
  });
}

test("the page's files come from the network when it is there, and are kept for later", async () => {
  const worker = boot();
  const event = ask(worker, "/static/md.js");
  const response = await event.answer;
  assert.equal(await response.text(), "fresh " + ORIGIN + "/static/md.js");
  await event.done;
  const cache = worker.caches.get("pa-shell-v1");
  assert.equal(await cache.get(ORIGIN + "/static/md.js").text(), "fresh " + ORIGIN + "/static/md.js");
});

test("an error page from the server is shown but never kept in place of a good copy", async () => {
  const worker = boot({ stores: { "pa-shell-v1": ["/static/md.js"] } });
  worker.state.status = 500;
  const event = ask(worker, "/static/md.js");
  const response = await event.answer;
  await event.done;
  assert.equal(response.status, 500);
  assert.equal(await worker.caches.get("pa-shell-v1").get(ORIGIN + "/static/md.js").text(), "old /static/md.js");
});

test("offline, a file it kept is served", async () => {
  const worker = boot({ stores: { "pa-shell-v1": ["/static/md.js"] } });
  worker.state.online = false;
  const response = await ask(worker, "/static/md.js").answer;
  assert.equal(await response.text(), "old /static/md.js");
});

test("the offline chat can reuse this version's public task styles without caching another copy or ignoring other queries", async () => {
  const worker = boot({ version: "demo" });
  await lifecycle(worker, "install");
  worker.state.online = false;
  for (const name of ["orchestration", "assistant", "product-shell"]) {
    const path = `/static/${name}.css`;
    assert.equal(await (await ask(worker, path + "?v=demo").answer).text(), "shell " + ORIGIN + path);
    for (const query of ["?v=old", "?v=demo&space=other"]) assert.equal((await ask(worker, path + query).answer).status, 503);
  }
  assert.equal((await ask(worker, "/static/assistant.js?v=demo").answer).status, 503);
  assert.equal(ask(worker, "/api/v4/tasks?v=demo").answer, null);
});

test("offline, a known page with a space query can fall back to the public shell", async () => {
  const worker = boot({ stores: { "pa-shell-v1": ["/"] } });
  worker.state.online = false;
  const response = await ask(worker, "/workspace?space=project", { mode: "navigate" }).answer;
  assert.equal(await response.text(), "old /");
});

test("offline with nothing kept, it says so plainly", async () => {
  const worker = boot();
  worker.state.online = false;
  const response = await ask(worker, "/static/md.js").answer;
  assert.equal(response.status, 503);
});

test("offline, an api call is not answered from the cache even if a copy somehow got in", async () => {
  const worker = boot({ stores: { "pa-shell-v1": ["/api/history?limit=40", "/api/status"] } });
  worker.state.online = false;
  for (const path of ["/api/history?limit=40", "/api/status", "/%61pi/history", "/api%2Fhistory"]) {
    assert.equal(ask(worker, path).answer, null);
  }
});

test("unknown navigation paths cannot retrieve a previously cached private response", async () => {
  const worker = boot({ stores: { "pa-shell-v1": ["/", "/%61pi/history", "/private/report"] } });
  worker.state.online = false;
  for (const path of ["/%61pi/history", "/private/report", "/some/old/bookmark"]) {
    assert.equal(ask(worker, path, { mode: "navigate" }).answer, null);
  }
});
