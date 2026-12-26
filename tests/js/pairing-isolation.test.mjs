import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import { ApiError, RequestScope } from "../../src/personal_agent/channels/web/static/query.js";
import { Store } from "../../src/personal_agent/channels/web/static/store.js";
import { parsePairing } from "../../src/personal_agent/channels/web/static/format.js";
import { recentQuestions } from "../../src/personal_agent/channels/web/static/chat-layout.js";
import * as productShell from "../../src/personal_agent/channels/web/static/product-shell.js";
import { FakeElement, FakeText, elements } from "./fake_dom.mjs";

// Exercise the real pairing, history, request-cancellation and SSE code together. The transport
// deliberately ignores cancellation so a late private response must be rejected by RequestScope.
// 把真实的配对、历史记录、请求取消和 SSE 代码放在一起跑一遍。这里的传输层故意不理会取消，所以
// 迟到的私有响应，必须由 RequestScope 拒绝。
const source = name => readFileSync(new URL(`../../src/personal_agent/channels/web/static/${name}.js`, import.meta.url), "utf8")
  .replace(/^import\b[\s\S]*?;\n/gm, "")
  .replace(/^export \{[^}]+\};\n/gm, "")
  .replace(/^export /gm, "")
  .replace("import.meta.url", '"https://example.invalid/static/app.js"')
  .replace(/\nmain\(\);\s*$/, "");
const answer = (value, status = 200) => new Response(JSON.stringify(value), {status, headers:{"Content-Type":"application/json"}});
const deferred = () => {let resolve;const promise = new Promise(done => {resolve=done;});return {promise,resolve};};
const settle = async () => {for(let i=0;i<5;i++) await new Promise(setImmediate);};
const turn = (text, id = 1) => ({id,text,direction:"out",channel:"web",kind:"message",at:1700000000,meta:{}});

class Element extends FakeElement {
  constructor(tag) {super(tag);this.dataset={};this.style={};this.listeners=new Map();}
  addEventListener(event, callback) {this.listeners.set(event,callback);}
  replaceChildren(...children) {this.children=[];this.append(...children);}
  focus() { this.ownerDocument.activeElement = this; }
  get isConnected() { return elements(this.ownerDocument.getElementById("app")).includes(this); }
  scrollTo() {}
}

function page(t, fetcher) {
  const root = new Element("div"), window = new Element("window"), streams = [], notices = [];
  const create = tag => Object.assign(new Element(tag), { ownerDocument: document });
  const document = {
    getElementById: () => root, createElement: create, createElementNS: (_, tag) => create(tag),
    createTextNode: text => new FakeText(text), querySelectorAll: () => [], addEventListener() {}, title: "栖序",
  };
  root.ownerDocument = document;
  const location = {};
  const setLocation = value => {const url=new URL(value,"https://example.invalid");Object.assign(location,{href:url.href,origin:url.origin,pathname:url.pathname,search:url.search,hash:url.hash});};
  setLocation("/");
  class Events {
    constructor(url) {this.url=url;this.listeners=new Map();this.closed=false;streams.push(this);}
    addEventListener(event, callback) {this.listeners.set(event,callback);}
    close() {this.closed=true;}
    fire(event, value) {this.listeners.get(event)?.({data:JSON.stringify(value)});}
  }
  const context = {document,window,location,history:{replaceState:(_a,_b,path)=>setLocation(path)},navigator:{},URL,URLSearchParams,AbortController,FormData,Store,ApiError,parsePairing,
    RequestScope:class extends RequestScope {constructor(options) {super({...options,fetcher});t.after(()=>this.dispose());}},
    EventSource:Events,setTimeout:()=>0,clearTimeout(){},setInterval:()=>0,clearInterval(){},notices,
    ...productShell, recentQuestions, pageTitle:agent=>agent, matchMedia: () => ({ matches: false }), fetch: fetcher,
  };
  runInNewContext(source("api") + "\n" + source("app") + `
    toast = text => notices.push(text);
    scrollToBottom = () => {};
    renderStatus = () => {};
    renderLog = () => { if (ui) ui.log.textContent = [...store.turns.values()].map(turn => turn.text).join("|"); };
    buildChat = () => {
      ui = {
        composer: { destroy() {}, setReadOnly(value) { this.readOnly = value; },
          assignments: { setContext(value) { this.context = value; } } },
        cards: { destroy() {}, refresh: async () => {} },
        shell: { destroy() {}, setContext(value) { this.context = value; }, setRecent(value) { this.recent = value; } },
        log:document.createElement("div"),spaceSelect:document.createElement("select"),banner:document.createElement("div"),loadMore:{disabled:false}};
      Object.assign(ui.log,{scrollHeight:0,scrollTop:0,clientHeight:0});root.replaceChildren(ui.log);
    };
    globalThis.page = {
      start, loadEarlier, deliver,
      seed() {
        store.setApprovals([{id:"private-approval",status:"pending"}]);
        store.replaceDrafts([{run_id:"old-run",sequence:1,text:"old-private-draft"}]);
        store.completedRuns.add("completed-old-run");
        return store.addPending({clientId:"old-pending",text:"old-private-message",files:[],at:0});
      },
      get snapshot() {return {principal:store.principalId,turns:[...store.turns.values()],pending:store.pending.length,approvals:store.approvals.size,drafts:store.drafts.size,completed:store.completedRuns.size,cache:requests.activity.cached};},
      get live() {return live;}, get view() {return ui;},
    };
  `, context);
  return {page:context.page,root,window,streams,notices,setLocation,document,location};
}

function account(id, space = id, role = "owner") {
  return {
    principal: { id, display_name: id }, role, space_id: space,
    spaces: [{ id: space, kind: space === id ? "personal" : "project", name: space }],
  };
}

test("pairing still works without the illustration and redeems a submitted code only once", async t => {
  const requests = [], receipt = deferred();
  let signedIn = false;
  const s = page(t, async (url, options) => {
    requests.push({ url, options });
    if (url === "/api/pair") return receipt.promise;
    if (url === "/api/session") return signedIn ? answer({ principal_id: "user-a", agent: "栖序" }) : answer({}, 401);
    if (url.startsWith("/api/history")) return answer({ turns: [], more: false });
    if (url === "/api/v3/me") return answer(account("user-a"));
    throw new Error(`Unexpected request ${url}`);
  });
  await s.page.start();
  const find = tag => elements(s.root).filter(el => el.tagName === tag);
  const [art] = find("IMG"), [input] = find("INPUT"), [form] = find("FORM");
  assert.equal(art.getAttribute("src")?.split("?")[0], "/static/pairing-swifts.webp");
  assert.equal(art.getAttribute("alt"), "");
  art.listeners.get("error")();
  assert.ok(art.hidden || !art.isConnected);
  assert.equal(input.getAttribute("type"), "password");
  assert.equal(input.getAttribute("autocomplete"), "off");
  assert.ok(input.getAttribute("aria-label"));
  const code = "e".repeat(43);
  const submit = () => form.listeners.get("submit")({ preventDefault() {} });
  input.value = `https://other.invalid/#pair=${code}`;
  await submit();
  assert.equal(input.getAttribute("aria-invalid"), "true");
  assert.equal(s.document.activeElement, input);
  assert.equal(requests.length, 1);
  input.value = `https://example.invalid/#pair=${code}`;
  const first = submit(), duplicate = submit();
  await settle();
  assert.equal(input.value, "");
  const calls = requests.filter(r => r.url === "/api/pair");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].options.method, "POST");
  assert.deepEqual(JSON.parse(calls[0].options.body), { code });
  signedIn = true;
  receipt.resolve(answer({ ok: true }));
  await Promise.all([first, duplicate]);
  await settle();
  assert.equal(s.page.snapshot.principal, "user-a");
  assert.equal(find("IMG").length, 0);
  assert.equal(form.isConnected, false);
  input.value = code;
  await submit();
  assert.equal(requests.filter(r => r.url === "/api/pair").length, 1);
  const surfaces = [s.location.href, s.document.title, s.root.textContent, ...requests.map(r => r.url), ...s.streams.map(e => e.url)];
  assert.ok(surfaces.every(value => !value.includes(code)));
});

test("overlapping pairing links consume each fragment once and old authorization failures stay in their own session", async t => {
  const first = "e".repeat(43), second = "f".repeat(43);
  const receipt = deferred(), oldRole = deferred();
  const redeemed = [], paths = [];
  let id, oldSignal;
  const s = page(t, async (url, options) => {
    paths.push(url);
    if (url === "/api/pair") {
      redeemed.push({ code: JSON.parse(options.body).code, hash: s.location.hash });
      id = redeemed.length === 1 ? "account-a" : "account-b";
      return id === "account-a" ? receipt.promise : answer({ ok: true });
    }
    if (url === "/api/session") return answer({ principal_id: id, agent: id });
    if (url.startsWith("/api/history")) return answer({ turns: [turn(id)], more: false });
    if (url === "/api/v3/me") {
      if (id === "account-b") return answer(account(id));
      oldSignal = options.signal;
      return oldRole.promise;
    }
    throw new Error(`Unexpected request ${url}`);
  });
  const visit = code => {
    s.setLocation(`/#pair=${code}`);
    s.window.listeners.get("hashchange")();
  };
  visit(first);
  visit(first);
  await settle();
  assert.equal(redeemed.length, 1);
  visit(second);
  receipt.resolve(answer({ ok: true }));
  await settle();
  assert.deepEqual(redeemed, [{ code: first, hash: "" }, { code: second, hash: "" }]);
  assert.equal(s.location.hash, "");
  assert.equal(oldSignal.aborted, true);
  assert.ok(paths.every(path => !path.includes(first) && !path.includes(second)));
  assert.equal(s.streams.length, 2);
  assert.equal(s.streams[0].closed, true);
  const view = s.page.view;
  oldRole.resolve(answer({ error: "old account expired" }, 401));
  s.streams[0].fire("signout");
  await settle();
  assert.equal(s.page.view, view);
  assert.equal(view.shell.context.name, "account-b");
  assert.equal(view.composer.assignments.context.principal.id, "account-b");
  assert.equal(s.root.textContent, "account-b");
  assert.equal(s.streams[1].closed, false);
});

test("an expired project session removes the old title, history, suggestions and live updates", async t => {
  const paths = [];
  const s = page(t, async url => {
    paths.push(url);
    const { pathname, searchParams } = new URL(url, "https://example.invalid");
    if (!searchParams.has("space")) return answer({}, 401);
    if (pathname === "/api/session") return answer({ principal_id: "user-a", agent: "project-alpha", space_id: "alpha" });
    if (pathname === "/api/history") return answer({
      turns: [{ ...turn("old-message"), direction: "in", meta: { principal_id: "user-a" } }], more: false,
    });
    if (pathname === "/api/v3/me") return answer(account("user-a", "alpha", "viewer"));
    if (pathname === "/api/v3/members") return answer({ members: [] });
    throw new Error(`Unexpected request ${url}`);
  });
  s.setLocation("/?space=alpha");
  await s.page.start();
  await settle();
  const { shell, composer } = s.page.view;
  assert.equal(composer.readOnly, true);
  assert.equal(shell.context.space, "alpha");
  assert.equal(s.root.textContent, "old-message");
  assert.deepEqual(Array.from(shell.recent, item => item.label), ["old-message"]);
  assert.ok([...paths, s.streams[0].url].every(url => new URL(url, s.location.origin).searchParams.get("space") === "alpha"));
  s.page.seed();
  s.streams[0].fire("signout");
  await settle();
  assert.equal(paths.at(-1), "/api/v3/me");
  assert.equal(s.page.view, null);
  assert.equal(s.streams[0].closed, true);
  assert.equal(s.page.snapshot.principal, null);
  assert.equal(s.page.snapshot.turns.length, 0);
  assert.equal(s.page.snapshot.pending, 0);
  assert.equal(s.page.snapshot.approvals, 0);
  assert.equal(s.page.snapshot.drafts, 0);
  assert.equal(shell.recent.length, 0);
  assert.doesNotMatch(s.root.textContent, /old-message|project-alpha|user-a/);
  assert.doesNotMatch(s.document.title, /project-alpha|user-a/);
  assert.ok(elements(s.root).some(el => el.getAttribute("type") === "password"));
});

for (const [name, url, me] of [
  ["a different account", "/?space=alpha", account("user-b", "alpha")],
  ["a different project", "/?space=alpha", account("user-a", "beta")],
  ["a different default space", "/", account("user-a", "beta")],
]) test(`a profile for ${name} cannot relabel the session or unlock its history and assignments`, async t => {
  const s = page(t, async path => {
    const { pathname } = new URL(path, "https://example.invalid");
    if (pathname === "/api/session") return answer({ principal_id: "user-a", space_id: "alpha", agent: "栖序" });
    if (pathname === "/api/history") return answer({
      turns: [{ ...turn("当前空间的问题"), direction: "in", meta: { principal_id: "user-a" } }], more: false,
    });
    if (pathname === "/api/v3/me") return answer(me);
    if (pathname === "/api/v3/members") return answer({ members: [] });
    throw new Error(`Unexpected request ${path}`);
  });
  s.setLocation(url);
  await s.page.start();
  await settle();
  const view = s.page.view;
  if (!view) {
    assert.equal(s.page.snapshot.principal, null);
    assert.doesNotMatch(s.root.textContent, /当前空间的问题|user-b|beta/);
    return;
  }
  assert.equal(view.composer.readOnly, true);
  assert.ok(!view.composer.assignments.context);
  assert.equal(view.shell.recent?.length || 0, 0);
  assert.notEqual(view.shell.context?.name, "user-b");
  assert.notEqual(view.shell.context?.space, "beta");
  assert.doesNotMatch(view.spaceSelect.textContent, /beta/);
});

for (const succeeds of [true, false]) test(`same-tab pairing ${succeeds ? "switches identity" : "fails safely"} without retaining private state or late responses`, async t => {
  let principal = "account-a", oldReadSignal, oldWriteSignal, instance;
  const oldRead=deferred(), oldWrite=deferred(), pairing=deferred();
  const fetcher = async (url, options) => {
    if (url.includes("before=")) {oldReadSignal=options.signal;return oldRead.promise;}
    if (url === "/api/messages") {oldWriteSignal=options.signal;return oldWrite.promise;}
    if (url === "/api/pair") {
      assert.equal(instance.streams[0].closed,true,"the previous SSE is closed before the cookie changes");
      assert.equal(oldReadSignal.aborted,true);assert.equal(oldWriteSignal.aborted,true);
      const state=instance.page.snapshot;
      assert.equal(state.principal,null);assert.equal(state.turns.length,0);assert.equal(state.pending,0);
      assert.equal(state.approvals,0);assert.equal(state.drafts,0);assert.equal(state.completed,0);assert.equal(state.cache,0);
      assert.doesNotMatch(instance.root.textContent,/account-a|old-private/);
      return pairing.promise;
    }
    if (url === "/api/session") return answer({principal_id:principal,agent:"栖序"});
    if (url.startsWith("/api/history")) return answer({turns:[turn(principal)],more:true});
    if (url === "/api/v3/me") return answer({principal:{id:principal,display_name:principal},role:"owner",space_id:principal,spaces:[{id:principal,kind:"personal"}]});
    throw new Error(`Unexpected request ${url}`);
  };
  instance=page(t,fetcher);
  await instance.page.start();await settle();
  assert.equal(instance.root.textContent,"account-a");
  const previousView=instance.page.view, previousLive=instance.page.live;
  const pending=instance.page.seed();
  const read=instance.page.loadEarlier(), write=instance.page.deliver(pending);
  await settle();
  instance.setLocation(`/#pair=${"d".repeat(43)}`);
  instance.window.listeners.get("hashchange")();
  const login=instance.page.start();
  await settle();
  if(succeeds) principal="account-b";
  pairing.resolve(succeeds ? answer({ok:true}) : answer({error:"Link unavailable"},403));
  await login;await settle();
  assert.notEqual(instance.page.view,previousView);assert.notEqual(instance.page.live,previousLive);
  assert.equal(instance.page.snapshot.principal,principal);
  assert.deepEqual(Array.from(instance.page.snapshot.turns, row=>row.text),[principal],"equal IDs in separate accounts never preserve the prior account's turn");
  instance.streams[0].fire("turn",turn("stale-private-sse",99));
  instance.streams[0].fire("approvals",{approvals:[{id:"stale-approval",status:"pending"}]});
  instance.streams[0].fire("drafts",{drafts:[{run_id:"stale",sequence:1,text:"stale-draft"}]});
  oldRead.resolve(answer({turns:[turn("stale-private-history",98)],more:false}));
  oldWrite.resolve(answer({turn:turn("stale-private-write",97)}));
  await Promise.all([read,write]);await settle();
  assert.deepEqual(Array.from(instance.page.snapshot.turns,row=>row.text),[principal]);
  assert.equal(instance.page.snapshot.approvals,0);assert.equal(instance.page.snapshot.drafts,0);assert.equal(instance.page.snapshot.pending,0);
  assert.equal(instance.root.textContent,principal);
  if(!succeeds) assert.match(instance.notices.at(-1),/当前设备已有登录.*核对当前账号/);
});
