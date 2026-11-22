import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import { ApiError, RequestScope } from "../../src/personal_agent/channels/web/static/query.js";
import { Store } from "../../src/personal_agent/channels/web/static/store.js";
import { parsePairing } from "../../src/personal_agent/channels/web/static/format.js";
import { FakeElement, FakeText } from "./fake_dom.mjs";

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
  scrollTo() {}
}

function page(t, fetcher) {
  const root = new Element("div"), window = new Element("window"), streams = [], notices = [];
  const document = {getElementById:()=>root,createElement:tag=>new Element(tag),createTextNode:text=>new FakeText(text),querySelectorAll:()=>[],addEventListener(){},title:"栖序"};
  const location = {};
  const setLocation = value => {const url=new URL(value,"https://example.invalid");Object.assign(location,{href:url.href,origin:url.origin,pathname:url.pathname,search:url.search,hash:url.hash});};
  setLocation("/");
  class Events {
    constructor() {this.listeners=new Map();this.closed=false;streams.push(this);}
    addEventListener(event, callback) {this.listeners.set(event,callback);}
    close() {this.closed=true;}
    fire(event, value) {this.listeners.get(event)?.({data:JSON.stringify(value)});}
  }
  const context = {document,window,location,history:{replaceState:(_a,_b,path)=>setLocation(path)},navigator:{},URL,URLSearchParams,AbortController,FormData,Store,ApiError,parsePairing,
    RequestScope:class extends RequestScope {constructor(options) {super({...options,fetcher});t.after(()=>this.dispose());}},
    EventSource:Events,setTimeout:()=>0,clearTimeout(){},setInterval:()=>0,clearInterval(){},notices,
    pageTitle:agent=>agent,createAgentMark:()=>new Element("span"),
  };
  runInNewContext(source("api") + "\n" + source("app") + `
    toast = text => notices.push(text);
    scrollToBottom = () => {};
    renderStatus = () => {};
    renderLog = () => { if (ui) ui.log.textContent = [...store.turns.values()].map(turn => turn.text).join("|"); };
    buildChat = () => {
      ui = {composer:{destroy(){},setReadOnly(){}},cards:{destroy(){},refresh:async()=>{}},shell:{destroy(){},setContext(){}},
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
  return {page:context.page,root,window,streams,notices,setLocation};
}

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
