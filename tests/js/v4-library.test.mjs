import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import { FakeElement, FakeText, elements, find } from "./fake_dom.mjs";
import { RequestScope } from "../../src/personal_agent/channels/web/static/query.js";
import { boundAPI } from "../../src/personal_agent/channels/web/static/api.js";
import { canManageMemory, createAgentMark, createProductIcon } from "../../src/personal_agent/channels/web/static/product-shell.js";
import { taskLocale, taskText } from "../../src/personal_agent/channels/web/static/task-model.js";
import * as vaultModule from "../../src/personal_agent/channels/web/static/vault.js";
import * as obsidianModule from "../../src/personal_agent/channels/web/static/obsidian.js";
import * as memoryModule from "../../src/personal_agent/channels/web/static/memory.js";

// Boot the real host against its HTML, with in-memory modules, a controlled clock and synthetic HTTP.
// 加载工作台实际 HTML 和宿主代码，模块、时钟和网络由合成夹具控制。
const asset = file => readFileSync(new URL("../../src/personal_agent/channels/web/static/" + file, import.meta.url), "utf8");
const html = asset("workbench.html");
const source = asset("workbench.js").replace(/^import [^\n]*\n/gm,"")
  .replace(/import\("\.\/([a-z-]+)\.js"\)/g,'importModule("$1")');
const firstPage = "b".repeat(32), nextPage = "c".repeat(32), firstChat = "d".repeat(32);
const rootOwner = () => personal("owner",true);
const personal = (id="author",admin=false) => ({
  principal:{id,is_admin:admin,display_name:"Demo",authz_version:2},
  spaces:[{id:"personal-"+id,kind:"personal",owner_id:id,name:"Personal"}],
  space_id:"personal-"+id,role:"owner",page_context:firstPage,chat_generation:firstChat,
});
const project = (me=rootOwner()) => ({
  ...me,space_id:"team",page_context:nextPage,chat_generation:"e".repeat(32),
  spaces:[{id:"team",kind:"project",owner_id:"owner",name:"Team"}],
});
const summary = () => ({
  status:"review",
  counts:{configured:3,disabled:0,unchecked:0,review:1,login:0,stale:0,unavailable:0,available:2},
  capabilities:{tools:true,resources:true,templates:false,prompts:false,completions:false,tasks:true},
});
const response = (data,status=200) => ({ok:status===200,status,json:async()=>data});
const settled = async()=>{ for(let i=0;i<5;i++) await new Promise(setImmediate); };
function deferred() {
  let resolve;
  const promise = new Promise(done=>{resolve=done;});
  return {resolve,promise};
}
class Element extends FakeElement {
  constructor(tag,doc,type=1) {
    super(tag,type);
    this.doc=doc;
    this.dataset={};
    this.value="";
    this.hidden=this.open=this.disabled=false;
    this.classList={
      contains:name=>this.className.split(/\s+/).includes(name),
      toggle:(name,on)=>{
        const set=new Set(this.className.split(/\s+/).filter(Boolean));
        if(on) set.add(name); else set.delete(name);
        this.className=[...set].join(" ");
      },
      add:name=>this.classList.toggle(name,true),
      remove:name=>this.classList.toggle(name,false),
    };
  }
  append(...nodes){super.append(...nodes);for(const child of this.children)child.parentElement=this;}
  prepend(...nodes){this.replaceChildren(...nodes,...this.children);}
  replaceChildren(...nodes){for(const child of this.children) child.parentElement=null;this.children=[];this.append(...nodes);}
  remove(){if(this.parentElement)this.parentElement.replaceChildren(...this.parentElement.children.filter(child=>child!==this));}
  before(node){this.parentElement?.append(node);}
  removeAttribute(key){this.attrs.delete(key);}
  contains(node){return node===this||elements(this).includes(node);}
  get isConnected(){return this.doc.contains(this);}
  get childNodes(){return this.children;}
  get childElementCount(){return this.children.filter(child=>child.nodeType===1).length;}
  get elements(){const list=elements(this).filter(el=>["BUTTON","INPUT","TEXTAREA","SELECT"].includes(el.tagName));list.namedItem=n=>list.find(el=>el.name===n);return list;}
  reset(){for(const el of this.elements) el.value="";}
  matches(s){
    if(s==="[hidden]")return this.hidden;
    if(s==="dialog[open]")return this.tagName==="DIALOG"&&this.open;
    if(s.startsWith("."))return this.classList.contains(s.slice(1));
    if(s.startsWith("#"))return this.id===s.slice(1);
    if(s.startsWith("form[data-"))return this.tagName==="FORM"&&Boolean(this.dataset.busy||this.dataset.dirty);
    if(s==='input[type="search"]')return this.tagName==="INPUT"&&this.type==="search";
    return this.tagName===s.toUpperCase();
  }
  querySelectorAll(s){return elements(this).filter(el=>s.split(",").some(x=>el.matches(x.trim())));}
  querySelector(s){return this.querySelectorAll(s)[0]||null;}
  closest(s){return s.split(",").some(x=>this.matches(x.trim()))?this:this.parentElement?.closest(s);}
  getClientRects(){return this.isConnected&&!this.closest("[hidden]")?[{}]:[];}
  focus(){this.doc.activeElement=this;}
  select(){this.selected=true;}
  scrollIntoView(){this.scrolled=true;}
  showModal(){this.open=true;}
  close(){this.open=false;this.onclose?.();}
  fire(type,extra={}){
    const event={target:this,currentTarget:this,preventDefault(){this.defaultPrevented=true;},stopPropagation(){this.stopped=true;},...extra};
    this.listeners.get(type)?.(event);
    return event;
  }
  click(){if(!this.disabled){this.focus();this.onclick?.();this.fire("click");}}
}
function hostDocument(lang) {
  const doc=new Element("document");
  doc.doc=doc;
  doc.createElement=tag=>new Element(tag,doc);
  doc.createElementNS=(_,tag)=>doc.createElement(tag);
  doc.createTextNode=text=>new FakeText(text);
  doc.createDocumentFragment=()=>new Element("#fragment",doc,11);
  const stack=[doc],ids=new Map();
  for(const [,closing,tag,attrs] of html.matchAll(/<(\/?)([a-z0-9-]+)([^>]*)>/gi)){
    if(closing){stack.pop();continue;}
    const el=doc.createElement(tag);
    for(const [,name,value] of attrs.matchAll(/\s+([a-z-]+)(?:="([^"]*)")?/gi)){
      el.setAttribute(name,value??"");
      if(["name","id","type"].includes(name))el[name]=value;
      if(name==="hidden"||name==="disabled")el[name]=true;
      if(name==="id"){assert.equal(ids.has(value),false,value);ids.set(value,el);}
    }
    stack.at(-1).append(el);
    if(!["meta","link","input","img","br","hr"].includes(tag))stack.push(el);
  }
  doc.documentElement=doc.querySelector("html");
  doc.documentElement.lang=lang;
  doc.body=doc.querySelector("body");
  doc.getElementById=id=>ids.get(id)||null;
  return doc;
}
function setup({me=personal(),lang="zh-CN",tab="knowledge",view="",respond,modules={},url}={}){
  const doc=hostDocument(lang),get=doc.getElementById;
  const calls=[],imports=[],routes=[],clock=[],win=new Element("window",doc);
  const location=new URL(url||"https://example.invalid/workspace?space="+me.space_id+"&tab="+tab+(view?"&view="+view:""));
  const route=(...args)=>{routes.push(args);location.href=new URL(args[2],location).href;};
  const active={me,dirty:false,writing:false,loads:0,clears:0,edits:0,searches:0};
  const fakeMemory={
    createMemoryUI(options){
      active.options=options;
      return {
        load(){active.loads++;options.root.textContent="private-memory";},
        clear(){active.clears++;active.dirty=false;options.root.replaceChildren();},
        hasDraft:()=>active.dirty,isWriting:()=>active.writing,
        focusSearch(){active.searches++;return true;},
        commands:()=>[{id:"memory-new",label:"New memory",icon:"plus",run:()=>{active.edits++;}}],
      };
    },
  };
  const orchestration={createOrchestrationUI:({api})=>({
    loadAgents:()=>api("/api/v4/agents"),refreshTasks:async()=>{},clear(){},focusSearch(){return true;},
  })};
  const context={document:doc,window:win,location,navigator:{onLine:true},URL,URLSearchParams,AbortController,DOMException,boundAPI,
    history:{pushState:route,replaceState:route},createProductIcon,createAgentMark,canManageMemory,taskLocale,taskText,RequestScope,
    createProductShell(options){
      active.shell=options;
      return {toggle:doc.createElement("button"),commandButton:doc.createElement("button"),setContext(){},setActive(){},setRecent(){},setEnabled(value){active.enabled=value;}};
    },
    setInterval:handler=>clock.push(handler),
    importModule:async id=>{imports.push(id);return modules[id]||({memory:fakeMemory,vault:vaultModule,orchestration})[id];},
    fetch:async(path,options)=>{
      const url=new URL(path,location);
      const call={url,path:url.pathname,method:options.method,body:options.body&&JSON.parse(options.body),options};
      calls.push(call);
      const result=respond?.(call);
      if(result!==undefined)return await result;
      if(call.path==="/api/v3/me")return response(active.me);
      if(call.path==="/api/v3/mcp")return response(summary());
      if(call.path==="/api/v3/vault")return response({enabled:false});
      return response({});
    },
  };
  runInNewContext(source,context);
  const invoke=expr=>runInNewContext(expr,context);
  return {doc,get,calls,imports,routes,win,location,context,active,invoke,
    commands:()=>active.shell.commands(),command:id=>active.shell.commands().find(item=>item.id===id),
    async tick(){for(const f of clock)f();await settled();},
    async back(path){location.href=new URL(path,location).href;win.fire("popstate");await settled();},
  };
}
const privateCalls=s=>s.calls.filter(c=>/^\/api\/v3\/(?:memory|mcp)/.test(c.path));

test("an ordinary owner opens memory directly without loading the vault, MCP, or Obsidian",async()=>{
  const s=setup({view:"memory"});await settled();
  assert.equal(s.active.loads,1);
  assert.equal(s.get("knowledge-memory").hidden,false);
  assert.equal(s.get("knowledge-notes").hidden,true);
  assert.equal(s.get("knowledge-view-memory").getAttribute("aria-selected"),"true");
  assert.deepEqual(s.imports,["memory"]);
  assert.equal(s.active.options.getContext().space,"personal-author");
  assert.equal(s.active.options.onSource,undefined);
  assert.equal(s.active.options.canOpenSource,undefined);
  assert.equal(s.command("obsidian"),undefined);
  assert.equal(s.location.searchParams.get("view"),"memory");
  await s.tick();
  assert.equal(s.active.loads,1);
  assert.deepEqual(s.calls.map(c=>c.path),["/api/v3/me"]);
});

test("the agent directory never reads MCP until the root owner explicitly opens it",async()=>{
  const s=setup({me:rootOwner(),tab:"agents"});await settled();
  await s.tick();
  assert.equal(privateCalls(s).length,0);
  assert.equal(s.get("mcp-panel").hidden,false);
  s.get("mcp-toggle").click();await settled();
  assert.equal(privateCalls(s).length,1);
  assert.equal(s.get("mcp-toggle").getAttribute("aria-expanded"),"true");
  assert.match(s.get("mcp-panel").textContent,/待复核/);
  assert.match(s.get("mcp-panel").textContent,/工具/);
  assert.doesNotMatch(s.get("mcp-panel").textContent,/提示词/);
  await s.tick();
  assert.equal(privateCalls(s).length,1);
});

test("project owners, guests and missing or contradictory ownership cannot enter private views",async()=>{
  const cases=[project()];
  for(const change of [
    m=>{m.role="member";},m=>{m.role="viewer";},m=>{m.spaces[0].owner_id="someone-else";},
    m=>{delete m.spaces[0].owner_id;},m=>{m.spaces[0].kind="project";},
    m=>{m.spaces.push({...m.spaces[0]});},m=>{delete m.space_id;},
  ]){
    const me=rootOwner();change(me);cases.push(me);
  }
  for(const me of cases){
    const s=setup({me,view:"memory"});await settled();
    assert.equal(s.get("knowledge-switch").hidden,true);
    assert.equal(s.get("knowledge-memory").hidden,true);
    assert.equal(s.get("knowledge-notes").hidden,false);
    assert.equal(s.location.searchParams.has("view"),false);
    assert.equal(s.command("memory"),undefined);
    s.get("knowledge-view-memory").click();await settled();
    assert.equal(s.imports.includes("memory"),false);
    await s.invoke('selectTab("agents")');
    assert.equal(s.get("mcp-panel").hidden,true);
    assert.equal(s.command("mcp"),undefined);
    s.get("mcp-toggle").click();s.get("mcp-refresh").click();await settled();
    assert.equal(privateCalls(s).length,0);
  }
  for(const me of [personal(),personal("author",true),personal("owner",false)]){
    const s=setup({me,tab:"agents"});await settled();
    assert.equal(s.get("mcp-panel").hidden,true);
    assert.equal(s.command("mcp"),undefined);
    assert.ok(s.command("memory"));
    s.get("mcp-toggle").click();await settled();
    assert.equal(privateCalls(s).length,0);
  }
});

test("an ambiguous, foreign or unauthorized URL never opens memory in a fallback space",async()=>{
  for(const query of ["space=","space=other","space=personal-author&space=other","view=notes","tab=agents"]){
    const s=setup({url:"https://example.invalid/workspace?tab=knowledge&view=memory&"+query});
    await settled();
    assert.equal(s.get("knowledge-memory").hidden,true,query);
    assert.equal(s.imports.includes("memory"),false);
    assert.equal(privateCalls(s).length,0);
  }
  const s=setup({view:"memory",url:"https://example.invalid/workspace?space=former&tab=knowledge&view=memory",respond:c=>{
    if(c.path.endsWith("/me")&&c.url.searchParams.get("space")==="former")return response({error:"denied"},403);
  }});
  await settled();
  assert.equal(s.calls.filter(c=>c.path.endsWith("/me")).length,2);
  assert.equal(s.imports.includes("memory"),false);
  assert.equal(s.location.searchParams.get("space"),"personal-author");
  assert.equal(s.location.searchParams.has("view"),false);
});

test("the notes and memory tabs move focus without a request and support a disabled vault",async()=>{
  const s=setup({me:rootOwner()});await settled();
  const notes=s.get("knowledge-view-notes"),memory=s.get("knowledge-view-memory");
  assert.equal(notes.tabIndex,0);assert.equal(memory.tabIndex,-1);
  assert.equal(s.get("knowledge-switch").hidden,false);
  assert.equal(s.get("open-obsidian").hidden,false);
  assert.equal(s.get("knowledge-new").hidden,true);
  const old=s.command("obsidian");
  notes.focus();
  for(const key of [{key:"ArrowRight",isComposing:true},{key:"ArrowRight",keyCode:229},{key:"End",ctrlKey:true}]){
    assert.ok(!notes.fire("keydown",key).defaultPrevented);
    assert.equal(s.doc.activeElement,notes);
  }
  assert.ok(notes.fire("keydown",{key:"ArrowRight"}).defaultPrevented);
  assert.equal(s.doc.activeElement,memory);
  assert.equal(notes.getAttribute("aria-selected"),"true");
  assert.equal(s.imports.includes("memory"),false);
  memory.click();await settled();
  assert.equal(s.active.loads,1);
  assert.equal(memory.tabIndex,0);assert.equal(notes.tabIndex,-1);
  assert.equal(s.command("obsidian"),undefined);
  assert.equal(s.get("open-obsidian").hidden,true);
  assert.equal(await old.run(),false);
  assert.equal(await s.invoke("openObsidian()"),false);
  assert.equal(s.get("knowledge-memory").fire("keydown",{key:"Escape"}).stopped,true);
  const stale=s.command("memory-new");
  await stale.run();assert.equal(s.active.edits,1);
  await s.command("refresh").run();assert.equal(s.active.loads,2);
  await s.command("notes").run();
  assert.equal(s.active.clears,1);
  assert.equal(s.get("knowledge-memory").textContent,"");
  assert.equal(s.get("open-obsidian").hidden,false);
  assert.equal(s.location.searchParams.has("view"),false);
  await s.command("memory").run();
  assert.equal(await stale.run(),false);
  assert.equal(s.active.edits,1);
  assert.ok(!s.imports.includes("obsidian"));
});

test("memory HTTP is private, does not carry chat identifiers in URLs and cannot fetch chat history",async()=>{
  const s=setup({view:"memory"});await settled();
  const {api}=s.active.options;
  const read={action:"list",query:"private search",cursor:null,limit:20,include_paused:false};
  await api("/api/v3/memory");
  await api("/api/v3/memory/query",{method:"POST",body:read});
  const ok=privateCalls(s);
  assert.equal(ok.length,2);
  assert.deepEqual(ok[1].body,read);
  for(const call of ok){
    assert.deepEqual([...call.url.searchParams],[["space","personal-author"],["page_context",firstPage]]);
    assert.equal(call.options.cache,"no-store");
    assert.equal(call.options.credentials,"same-origin");
    assert.equal(call.options.headers["X-PA"],"1");
  }
  for(const [path,body] of [
    ["/api/v3/memory/query",{action:"receipt",turn_id:8}],
    ["/api/v3/memory/query?query=leak",read],
    ["/api/v3/memory/write",{action:"create",source:{turn_id:8}}],
    ["/api/v3/mcp",read],["/api/history",read],
  ])await assert.rejects(api(path,{method:"POST",body}));
  assert.equal(privateCalls(s).length,2);
  assert.equal(s.calls.some(c=>c.path==="/api/history"),false);
  assert.doesNotMatch(JSON.stringify(s.routes),/private search|turn_id|cursor/);
  await s.command("notes").run();
  await assert.rejects(api("/api/v3/memory"),{name:"AbortError"});
  assert.equal(privateCalls(s).length,2);
});

const entry = () => ({
  id:"a".repeat(32),generation:2,revision:8,title:"synthetic title",updated_at:123456789,
  paused:false,expired:false,source:{kind:"chat",turn_id:77},
});
async function openMemory(respond,options={}){
  const s=setup({...options,view:"memory",modules:{memory:memoryModule},respond:call=>{
    const custom=respond?.(call);
    if(custom!==undefined)return custom;
    if(call.path==="/api/v3/memory")return response({enabled:false,version:2});
    if(call.body?.action==="list")return response({items:[entry()],next_cursor:null,partial:false});
    if(call.body?.action==="open")return response({...entry(),can_edit:true,text:"original text"});
  }});
  await settled();
  s.root=s.get("knowledge-memory");
  return s;
}
async function editMemory(s){
  s.root.querySelector(".mem-row").click();await settled();
  s.root.querySelector(".mem-actions").querySelector(".mem-main").click();
  const form=s.root.querySelector(".mem-editor");
  form.querySelector("textarea").value="updated text";
  form.fire("submit");
  assert.equal(s.get("workspace-confirm").open,true);
  assert.equal(s.doc.activeElement,s.get("confirm-cancel"));
  return form;
}

test("real memory list, find shortcut and reader use only a private POST and never a chat callback",async()=>{
  const s=await openMemory();
  assert.deepEqual(s.calls.map(c=>c.path),["/api/v3/me","/api/v3/memory","/api/v3/memory/query"]);
  assert.match(s.root.textContent,/synthetic title/);
  const input=s.root.querySelector('input[type="search"]');
  assert.ok(s.command("find"));
  const key=extra=>s.doc.fire("keydown",{key:"/",target:s.doc.body,...extra});
  for(const extra of [{isComposing:true},{keyCode:229},{target:input},{ctrlKey:true}]){
    assert.ok(!key(extra).defaultPrevented);
    assert.notEqual(s.doc.activeElement,input);
  }
  assert.equal(key().defaultPrevented,true);
  assert.equal(s.doc.activeElement,input);
  input.value="private lookup";
  input.closest("form").fire("submit");await settled();
  assert.equal(s.calls.at(-1).body.query,"private lookup");
  s.root.querySelector(".mem-row").click();await settled();
  assert.match(s.root.textContent,/original text/);
  assert.match(s.root.textContent,/来自对话/);
  assert.doesNotMatch(s.root.textContent,/回到原消息/);
  assert.deepEqual(s.calls.at(-1).body,{action:"open",id:entry().id,generation:2,revision:8});
  assert.doesNotMatch(JSON.stringify([s.routes,s.doc.title,s.commands(),s.calls.map(c=>c.url)]),
    /original text|synthetic title|private lookup|turn_id|aaaaaaaaaaaaaaaa/);
  assert.ok(s.calls.every(c=>!c.body||["list","open"].includes(c.body.action)));
  await s.command("memory-back").run();
  assert.equal(s.doc.activeElement,s.root.querySelector(".mem-row"));
  assert.equal(input.value,"private lookup");
  await s.command("notes").run();
  assert.equal(input.value,"");
  assert.equal(s.root.textContent,"");
});

test("a rejected correction keeps the draft across canceled navigation and never replays a write",async()=>{
  for(const [error,status,copy] of [["conflict",409,/草稿已保留/],["unconfirmed",500,/未确认/]]){
    const s=await openMemory(c=>c.path.endsWith("/write")?response({error},status):undefined);
    const form=await editMemory(s);
    s.get("confirm-accept").click();await settled();
    assert.match(s.root.textContent,copy);
    const text=form.querySelector("textarea");
    assert.equal(text.value,"updated text");
    assert.equal(text.readOnly,true);
    assert.equal(s.win.fire("beforeunload").defaultPrevented,true);
    form.fire("submit");await s.tick();
    s.get("refresh-knowledge").click();await settled();
    assert.match(s.get("notice").textContent,/核对/);
    await s.back("/workspace?space=personal-author&tab=knowledge");
    assert.equal(s.get("workspace-confirm").open,true);
    s.get("confirm-cancel").click();await settled();
    assert.equal(s.location.searchParams.get("view"),"memory");
    assert.equal(text.value,"updated text");
    assert.equal(text.isConnected,true);
    assert.equal(s.calls.filter(c=>c.path.endsWith("/write")).length,1);
    assert.deepEqual(s.calls.at(-1).body,{action:"correct",id:entry().id,generation:2,revision:8,
      expected:"original text",replacement:"updated text",line_start:1,line_end:1});
    s.get("knowledge-view-notes").click();await settled();
    s.get("confirm-accept").click();await settled();
    assert.equal(text.value,"");
    assert.equal(s.root.textContent,"");
    assert.equal(s.location.searchParams.has("view"),false);
  }
});

test("an interrupted write stays private until the same owner is verified and stays locked afterwards",async()=>{
  const write=deferred(),me=deferred();
  let check=false;
  const s=await openMemory(c=>{
    if(check&&c.path.endsWith("/me"))return me.promise;
    if(c.path.endsWith("/write"))return write.promise;
  });
  const form=await editMemory(s),text=form.querySelector("textarea");
  s.get("confirm-accept").click();await settled();
  assert.equal(s.calls.at(-1).body.action,"correct");
  assert.equal(await s.invoke('switchSpace("team")'),false);
  await s.back("/workspace?space=personal-author&tab=agents");
  assert.equal(s.location.searchParams.get("view"),"memory");
  check=true;
  s.context.navigator.onLine=false;
  s.win.fire("offline");await settled();
  assert.ok(s.root.hidden);
  assert.equal(s.root.textContent,"");
  assert.equal(text.isConnected,false);
  assert.equal(s.command("memory-new"),undefined);
  write.resolve(response({error:"unconfirmed"},500));await settled();
  assert.equal(text.value,"updated text");
  assert.ok(s.root.hidden);
  s.context.navigator.onLine=true;
  s.win.fire("online");await settled();
  assert.ok(s.root.hidden);
  assert.equal(text.isConnected,false);
  me.resolve(response(personal()));await settled();
  assert.equal(s.root.hidden,false);
  assert.equal(text.isConnected,true);
  assert.equal(text.readOnly,true);
  assert.match(s.root.textContent,/未确认/);
  form.fire("submit");await s.tick();
  assert.equal(s.calls.filter(c=>c.path.endsWith("/write")).length,1);
  assert.equal(s.calls.filter(c=>c.path.endsWith("/me")).length,2);
});

test("suspension cancels an open confirmation, retains the same owner's draft and clears it on revocation",async()=>{
  const s=await openMemory();
  const form=await editMemory(s),text=form.querySelector("textarea");
  const accept=s.get("confirm-accept").onclick;
  s.doc.hidden=true;s.doc.fire("visibilitychange");await settled();
  assert.equal(s.get("workspace-confirm").open,false);
  assert.equal(s.root.hidden,true);
  assert.equal(s.get("confirm-detail").textContent,"");
  assert.equal(s.root.textContent,"");
  assert.equal(s.command("find"),undefined);
  s.doc.hidden=false;s.doc.fire("visibilitychange");await settled();
  assert.equal(text.value,"updated text");
  assert.equal(text.isConnected,true);
  accept();await settled();
  assert.equal(s.calls.filter(c=>c.path.endsWith("/write")).length,0);
  s.doc.hidden=true;s.doc.fire("visibilitychange");
  s.active.me=personal();s.active.me.principal.authz_version++;
  s.doc.hidden=false;s.doc.fire("visibilitychange");await settled();
  assert.equal(text.value,"");
  assert.equal(text.isConnected,false);
  assert.equal(s.root.textContent,"");
  assert.equal(s.root.hidden,true);
  assert.equal(s.location.searchParams.has("view"),false);
});

test("memory POST completion cannot cancel identity verification or a following agent read",async()=>{
  const query=deferred(),me=deferred(),late=deferred(),agents=deferred();
  let verify=false;
  const s=setup({view:"memory",respond:c=>{
    if(verify&&c.path.endsWith("/me"))return me.promise;
    if(c.path.endsWith("/query"))return c.body.query==="old"?late.promise:query.promise;
    if(c.path==="/api/v4/agents")return agents.promise;
  }});
  await settled();
  const {api,getContext}=s.active.options;
  const search=q=>api("/api/v3/memory/query",{method:"POST",body:{action:"list",query:q}});
  const first=search("new");
  verify=true;
  const verifying=s.invoke("resumeWorkspace()");await settled();
  const checking=s.calls.at(-1);
  assert.equal(checking.path,"/api/v3/me");
  query.resolve(response({items:[]}));await first;
  assert.equal(checking.options.signal.aborted,false);
  me.resolve(response(personal()));await verifying;
  const ignored=assert.rejects(search("old"),{name:"AbortError"});await settled();
  const old=s.calls.at(-1);
  const switching=s.invoke('selectTab("agents")');await settled();
  const next=s.calls.at(-1);
  assert.equal(next.path,"/api/v4/agents");
  assert.equal(old.options.signal.aborted,true);
  assert.equal(getContext(),null);
  late.resolve(response({error:"denied"},401));await ignored;
  assert.equal(next.options.signal.aborted,false);
  agents.resolve(response({}));await switching;
  assert.equal(s.active.enabled,true);
  assert.equal(s.get("panel-agents").hidden,false);
  assert.equal(s.get("knowledge-memory").textContent,"");
});

test("a delayed memory import cannot mount after leaving and does not duplicate the next visit",async()=>{
  const imported=deferred();
  const s=setup({view:"memory",modules:{memory:imported.promise}});await settled();
  assert.equal(s.get("memory-load").hidden,false);
  await s.invoke('selectTab("knowledge")');
  const returning=s.command("memory").run();await settled();
  let mounted=0;
  imported.resolve({createMemoryUI(opts){mounted++;return memoryModule.createMemoryUI(opts);}});
  await returning;await settled();
  assert.equal(mounted,1);
  assert.equal(privateCalls(s).filter(c=>c.path.endsWith("/memory")).length,1);
  assert.equal(s.get("knowledge-memory").hidden,false);
  assert.equal(s.get("memory-load").hidden,true);
});

test("401 and 403 invalidate both memory and MCP, while a new session ignores the old buttons",async()=>{
  for(const status of [401,403])for(const page of ["memory","mcp"]){
    let deny=false;
    const respond=c=>deny&&(c.path.endsWith("/mcp")||c.path.endsWith("/query"))?response({error:"private-server-error"},status):undefined;
    const s=page==="memory"?await openMemory(respond,{me:rootOwner()}):setup({me:rootOwner(),tab:"agents",respond});
    await settled();
    const stale=s.command(page==="memory"?"memory-new":"mcp");
    if(page==="mcp")await stale.run();
    s.active.me=project();
    deny=true;
    if(page==="memory")s.root.querySelector(".mem-row").click();
    else s.get("mcp-refresh").click();
    await settled();
    assert.equal(s.get("knowledge-memory").textContent,"");
    assert.equal(s.get("mcp-overview").textContent,"");
    assert.equal(s.get("mcp-state").textContent,"");
    assert.equal(s.get("mcp-panel").hidden,true);
    assert.equal(s.get("knowledge-switch").hidden,true);
    assert.equal(await stale.run(),false);
    assert.equal(s.get("login").hidden,status===403);
    assert.equal(s.active.enabled,false);
    assert.doesNotMatch(s.doc.body.textContent,/synthetic title|original text|private-server-error/);
    if(status===403){
      assert.equal(s.get("workspace-error").hidden,false);
      assert.equal(s.location.searchParams.has("space"),false);
      assert.equal(s.calls.filter(c=>c.path.endsWith("/me")).length,1);
    }
  }
});

test("a late private response cannot surface between two background identity checks",async()=>{
  const first=deferred(),second=deferred();
  const replies=[undefined,first.promise,second.promise];
  const s=await openMemory(c=>c.path.endsWith("/me")?replies.shift():undefined);
  const blur=()=>{s.doc.hidden=true;s.doc.fire("visibilitychange");};
  const focus=()=>{s.doc.hidden=false;s.doc.fire("visibilitychange");};
  blur();focus();await settled();
  blur();focus();await settled();
  first.resolve(response(personal()));await settled();
  assert.equal(s.root.hidden,true);
  assert.equal(s.command("memory-new"),undefined);
  assert.equal(s.calls.filter(c=>c.path.endsWith("/me")).length,3);
  second.resolve(response(project()));await settled();
  assert.equal(s.root.textContent,"");
  assert.equal(s.location.searchParams.has("space"),false);
  assert.equal(s.get("workspace-error").hidden,false);
  assert.equal(s.command("memory"),undefined);
  assert.equal(privateCalls(s).length,2);
});

function single(status){
  const result=summary();result.status=status;
  for(const key in result.counts)result.counts[key]=Number(status!=="unconfigured"&&(key===status||key==="configured"));
  for(const key in result.capabilities)result.capabilities[key]=status==="available";
  return result;
}
function agents(respond,lang){
  return setup({me:rootOwner(),tab:"agents",lang,respond:c=>c.path.endsWith("/mcp")?respond(c):undefined});
}

test("all MCP states and limited capabilities render only explicit, bounded evidence",async()=>{
  let current=single("unconfigured");
  const s=agents(()=>response(current));await settled();
  const state=s.get("mcp-state"),overview=s.get("mcp-overview"),reload=s.get("mcp-refresh");
  reload.click();await settled();
  assert.equal(privateCalls(s).length,0);
  await s.command("mcp").run();
  assert.equal(s.doc.activeElement,s.get("mcp-toggle"));
  assert.equal(state.textContent,"未配置");
  assert.match(overview.textContent,/pa mcp add/);
  assert.equal(overview.querySelector(".mcp-capabilities"),null);
  for(const [key,label,next] of [
    ["disabled","已停用",/启用/],["unchecked","未检查",/没有检查结果/],
    ["review","待复核",/pa mcp trust/],["login","需登录",/pa mcp login/],
    ["stale","已过期",/重新核对/],["unavailable","暂不可用",/配置/],
    ["available","可用",/工具.*资源.*资源模板.*提示词.*参数补全.*异步任务/],
  ]){
    current=single(key);
    reload.click();await settled();
    assert.equal(state.textContent,label+" · 1");
    assert.match(overview.textContent,next);
    assert.equal(overview.querySelectorAll("li").length,key==="available"?6:0);
  }
  current=summary();
  Object.assign(current.counts,{review:999,configured:999,login:3,stale:4,unchecked:7});
  reload.click();await settled();
  assert.match(state.textContent,/待复核 · 999/);
  assert.match(overview.textContent,/需登录 · 3.*已过期 · 4.*可用 · 2.*未检查 · 7/);
  assert.equal(overview.querySelector(".mcp-capabilities").querySelectorAll("li").length,3);
  // One catalog kind can fail while another already-approved capability remains available.
  current=single("unavailable");current.capabilities.tools=true;
  reload.click();await settled();
  assert.equal(state.textContent,"暂不可用 · 1");
  assert.match(overview.textContent,/已授权能力.*工具/);
  for(const c of privateCalls(s)){
    assert.equal(c.method,"GET");
    assert.equal(c.body,undefined);
    assert.equal(c.url.search,"?space=personal-owner&page_context="+firstPage);
    assert.equal(c.options.cache,"no-store");
  }
  assert.equal(privateCalls(s).length,10);
  assert.ok(!s.get("mcp-panel").fire("keydown",{key:"Escape",isComposing:true}).defaultPrevented);
  assert.ok(s.get("mcp-panel").fire("keydown",{key:"Escape"}).defaultPrevented);
  assert.equal(s.doc.activeElement,s.get("mcp-toggle"));
  assert.ok(overview.hidden);
  assert.equal(overview.textContent+state.textContent,"");
});

test("unknown, malformed and failed MCP responses discard prior values without leaking private errors",async()=>{
  let current=response(summary());
  const s=agents(()=>current);await settled();
  await s.command("mcp").run();
  const panel=s.get("mcp-panel");
  assert.match(panel.textContent,/工具/);
  for(const change of [
    x=>{x.status="private-target";},x=>{x.status="available";},
    x=>{x.target="private-target";},x=>{x.capabilities.skills=true;},
    x=>{delete x.capabilities.resources;},x=>{x.capabilities.tools="private-target";},
    x=>{x.counts.available=true;},x=>{x.counts.review=-1;},x=>{x.counts.configured=1;},
    x=>{x.counts.configured=1000;},x=>{x.counts.available=0.5;},x=>{delete x.counts.stale;},
    x=>{Object.assign(x,single("unchecked"));x.capabilities.tools=true;},
    x=>{Object.assign(x,single("unconfigured"));x.capabilities.tasks=true;},
    x=>{Object.assign(x,single("available"));x.capabilities=single("unchecked").capabilities;},
    null,
  ]){
    const value=summary();
    if(change)change(value);
    current=change?response(value):response({error:"private-target"},502);
    s.get("mcp-refresh").click();await settled();
    assert.equal(s.get("mcp-state").textContent,"状态未知");
    assert.doesNotMatch(s.doc.body.textContent,/private-target|pa mcp trust/);
    assert.doesNotMatch(panel.textContent,/工具|检查连接配置|待复核/);
    assert.equal(panel.querySelector("li"),null);
    assert.equal(s.get("mcp-refresh").disabled,false);
  }
});

test("an interrupted MCP read cannot repopulate a closed, offline or departed view",async()=>{
  for(const action of ["close","offline","leave"]){
    const delayed=deferred();
    const s=agents(()=>delayed.promise);await settled();
    const old=s.command("mcp"),pending=old.run();await settled();
    const first=privateCalls(s)[0];
    assert.equal(s.get("mcp-refresh").getAttribute("aria-disabled"),"true");
    assert.equal(s.get("mcp-refresh").disabled,false);
    await old.run();
    assert.equal(privateCalls(s).length,1);
    if(action==="leave")await s.invoke('selectTab("knowledge")');
    if(action==="offline"){s.context.navigator.onLine=false;s.win.fire("offline");}
    if(action==="close")s.get("mcp-toggle").click();
    assert.equal(first.options.signal.aborted,true);
    assert.equal(s.get("mcp-overview").hidden,true);
    delayed.resolve(response(summary()));await pending;await settled();
    assert.equal(s.get("mcp-state").textContent,"");
    assert.equal(s.get("mcp-overview").textContent,"");
    if(action==="offline"){
      s.get("mcp-toggle").click();await settled();
      assert.equal(s.get("mcp-state").textContent,"状态未知");
      s.context.navigator.onLine=true;s.win.fire("online");await settled();
    }
    if(action!=="close")assert.equal(await old.run(),false);
    await s.tick();
    assert.equal(privateCalls(s).length,1);
  }
});

test("the shell, memory component and diagnostics use the same locale in all four languages",async()=>{
  for(const [lang,notes,memory,findText,cancel,mcp,review] of [
    ["zh-CN","笔记","记忆","搜索记忆","取消","MCP 连接","待复核"],
    ["zh-TW","筆記","記憶","搜尋記憶","取消","MCP 連線","待複核"],
    ["en-US","Notes","Memory","Search memories","Cancel","MCP connections","Review needed"],
    ["ja-JP","ノート","メモリ","メモリを検索","キャンセル","MCP 接続","要確認"],
  ]){
    const s=await openMemory(undefined,{lang,me:rootOwner()});
    assert.equal(s.get("knowledge-view-notes").textContent,notes);
    assert.equal(s.get("knowledge-view-memory").textContent,memory);
    assert.equal(s.root.querySelector(".memory-panel").getAttribute("aria-label"),memory);
    assert.equal(s.command("find").label,findText);
    assert.equal(s.root.querySelector('input[type="search"]').placeholder,findText);
    assert.equal(s.get("confirm-cancel").textContent,cancel);
    await s.invoke('selectTab("agents")');
    assert.equal(s.command("mcp").label,mcp);
    assert.equal(s.get("mcp-label").textContent,mcp);
    await s.command("mcp").run();
    assert.equal(s.get("mcp-state").textContent,review+" · 1");
  }
});

test("a local note draft survives opening memory and both drafts share one space-switch decision",async()=>{
  const s=setup({modules:{memory:memoryModule},respond:c=>{
    if(c.path.endsWith("/vault"))return response({enabled:true,exists:true,notes:1,areas:{},issues:{},backlog:0});
    if(c.path.endsWith("/vault/notes"))return response({folder:"",query:"",folders:[],notes:[{path:"a.md",title:"Note"}]});
    if(c.path.endsWith("/memory"))return response({enabled:false,version:1});
    if(c.path.endsWith("/query"))return response({items:[],next_cursor:null,partial:false});
  }});
  await settled();
  assert.equal(find(s.get("knowledge-list"),"button")[0].textContent,"Note");
  await s.command("new-note").run();
  const note=s.get("vault-note").querySelector("textarea");
  note.value="synthetic note draft";note.closest("form").fire("input");
  assert.equal(s.win.fire("beforeunload").defaultPrevented,true);
  await s.command("memory").run();
  assert.equal(s.get("workspace-confirm").open,false);
  assert.equal(s.command("new-note"),undefined);
  assert.equal(s.get("knowledge-notes").hidden,true);
  assert.equal(s.get("knowledge-new").hidden,true);
  await s.command("notes").run();
  assert.equal(s.get("vault-note").querySelector("textarea"),note);
  assert.equal(note.value,"synthetic note draft");
  await s.command("memory").run();
  await s.command("memory-new").run();
  const text=s.get("knowledge-memory").querySelector("textarea");
  text.value="synthetic memory draft";
  const stay=s.invoke('switchSpace("team")');await settled();
  assert.ok(s.get("workspace-confirm").open);
  s.get("confirm-cancel").click();
  assert.equal(await stay,false);
  assert.equal(text.value,"synthetic memory draft");
  assert.equal(note.value,"synthetic note draft");
  assert.equal(s.get("space-select").value,"personal-author");
  s.active.me=project(personal());
  const change=s.invoke('switchSpace("team")');await settled();
  s.get("confirm-accept").click();
  assert.equal(await change,true);
  const transfer=s.calls.filter(c=>c.path==="/api/v3/me").at(-1);
  assert.equal(transfer.url.searchParams.get("switch_to"),"team");
  assert.equal(transfer.url.searchParams.get("space"),"personal-author");
  assert.equal(transfer.url.searchParams.get("page_context"),firstPage);
  assert.equal(s.get("workspace-confirm").open,false);
  assert.equal(s.location.searchParams.get("space"),"team");
  assert.equal(s.command("memory"),undefined);
  assert.equal(s.get("knowledge-memory").textContent,"");
  assert.equal(text.value,"");
  assert.equal(note.isConnected,false);
  assert.ok(!s.win.fire("beforeunload").defaultPrevented);
  assert.equal(s.calls.filter(c=>c.path.endsWith("/write")).length,0);
});

test("automatic lookup and deletion have separate, cancel-first confirmations and exact write shapes",async()=>{
  const s=await openMemory(c=>{
    if(c.body?.action==="preference")return response({enabled:true,version:3});
    if(c.body?.action==="delete")return response({status:"removed",id:entry().id,generation:2,revision:8});
  });
  const writes=()=>s.calls.filter(c=>c.path.endsWith("/write")).map(c=>c.body);
  const toggle=s.root.querySelector(".mem-switch");
  assert.equal(toggle.getAttribute("aria-checked"),"false");
  toggle.click();
  assert.match(s.get("confirm-detail").textContent,/片段.*模型/);
  assert.equal(s.doc.activeElement,s.get("confirm-cancel"));
  s.get("confirm-cancel").click();await settled();
  assert.deepEqual(writes(),[]);
  toggle.click();s.get("confirm-accept").click();await settled();
  assert.equal(s.root.querySelector(".mem-switch").getAttribute("aria-checked"),"true");
  assert.deepEqual(writes(),[{action:"preference",enabled:true,version:2}]);
  s.root.querySelector(".mem-row").click();await settled();
  const remove=s.root.querySelector(".mem-danger");
  remove.click();
  assert.match(s.get("confirm-detail").textContent,/整篇.*对话.*历史/);
  assert.equal(s.doc.activeElement,s.get("confirm-cancel"));
  assert.equal(s.get("confirm-accept").className,"danger");
  s.get("confirm-cancel").click();await settled();
  assert.equal(writes().length,1);
  remove.click();s.get("confirm-accept").click();await settled();
  assert.equal(writes().length,2);
  assert.deepEqual(writes()[1],{action:"delete",id:entry().id,generation:2,revision:8,confirm:true});
  assert.equal(s.root.querySelector(".mem-row"),null);
  assert.doesNotMatch(s.root.textContent,/synthetic title|original text/);
});

test("a confirmed manual creation is sent once with no chat source, and clearing the page wipes fields",async()=>{
  const s=await openMemory(c=>c.body?.action==="create"?response({
    ...entry(),id:"b".repeat(32),title:c.body.title,text:c.body.text,can_edit:true,source:{kind:"manual"},
  }):undefined);
  await s.command("memory-new").run();
  const form=s.root.querySelector(".mem-editor");
  form.querySelector("input").value="new synthetic title";
  form.querySelector("textarea").value="new synthetic text";
  form.fire("submit");form.fire("submit");await settled();
  const writes=s.calls.filter(c=>c.path.endsWith("/write"));
  assert.equal(writes.length,1);
  assert.deepEqual(Object.keys(writes[0].body).sort(),["action","request_id","text","title"]);
  assert.equal(writes[0].body.action,"create");
  assert.match(writes[0].body.request_id,/^[a-zA-Z0-9_.-]{1,128}$/);
  assert.match(s.root.textContent,/new synthetic text/);
  const search=s.root.querySelector('input[type="search"]');
  search.value="synthetic search";
  s.win.fire("pagehide");await settled();
  assert.equal(search.value,"");
  assert.equal(s.root.textContent,"");
  assert.ok(s.root.hidden);
  assert.equal(s.command("memory-new"),undefined);
  s.win.fire("pageshow",{persisted:true});await settled();
  assert.equal(s.calls.at(-1).path,"/api/v3/me");
  assert.equal(s.root.textContent,"");
  assert.equal(s.get("memory-load").hidden,false);
  s.get("refresh-knowledge").click();await settled();
  assert.ok(s.root.querySelector(".mem-row"));
  assert.equal(s.calls.filter(c=>c.path.endsWith("/write")).length,1);
});

test("manual MCP retry after failed revalidation checks the owner first and never follows a new identity",async()=>{
  for(const changed of [false,true]){
    let check=0;
    const s=setup({me:rootOwner(),tab:"agents",respond:c=>{
      if(c.path!=="/api/v3/me")return;
      check++;
      if(check===2)return response({error:"private-api-exception"},502);
      if(check===3&&changed)return response(project());
    }});
    await settled();
    await s.command("mcp").run();
    s.context.navigator.onLine=false;s.win.fire("offline");
    s.get("mcp-toggle").click();await settled();
    assert.ok(s.get("mcp-panel").textContent.includes("状态未知"));
    s.context.navigator.onLine=true;s.win.fire("online");await settled();
    assert.equal(privateCalls(s).length,1);
    assert.equal(check,2);
    const at=s.calls.length;
    s.get("mcp-refresh").click();await settled();
    assert.equal(check,3);
    assert.equal(s.calls[at].path,"/api/v3/me");
    assert.equal(privateCalls(s).length,changed?1:2);
    assert.equal(s.get("mcp-panel").hidden,changed);
    if(changed)assert.equal(s.get("mcp-state").textContent,"");
    else assert.match(s.get("mcp-panel").textContent,/工具/);
  }
});

test("a rejected module load stays local, offers a manual retry and does not reopen Notes",async()=>{
  const modules={memory:{createMemoryUI(){throw Error("private dependency error");}}};
  const s=setup({view:"memory",modules});await settled();
  assert.equal(s.get("knowledge-notes").hidden,true);
  assert.match(s.get("memory-load").textContent,/刷新重试/);
  assert.doesNotMatch(s.doc.body.textContent,/private dependency error/);
  assert.equal(s.get("knowledge-memory").hasAttribute("aria-busy"),false);
  await s.tick();
  assert.deepEqual(s.imports,["memory"]);
  modules.memory=memoryModule;
  await s.command("refresh").run();
  assert.deepEqual(s.imports,["memory","memory"]);
  assert.equal(s.get("memory-load").hidden,true);
  assert.ok(s.get("knowledge-memory").querySelector(".memory-panel"));
  assert.equal(s.calls.filter(c=>c.path.endsWith("/memory")).length,1);
});

function assertBound(call,space="personal-owner",page=firstPage) {
  assert.deepEqual(call.url.searchParams.getAll("space"),[space],call.path);
  assert.deepEqual(call.url.searchParams.getAll("page_context"),[page],call.path);
  assert.equal(call.url.searchParams.has("chat_generation"),false);
  assert.equal(call.options.cache,"no-store");
  assert.equal(call.options.credentials,"same-origin");
  assert.equal(call.options.headers["X-PA"],"1");
}

test("a page opened without space pins every private API, with no page marker in navigation",async()=>{
  const s=setup({me:rootOwner(),url:"https://example.invalid/workspace?tab=knowledge"});
  await settled();
  assert.equal(s.calls[0].url.search,"");
  assert.equal(s.calls[0].path,"/api/v3/me");
  const api=s.invoke("api");
  for(const path of ["/api/v3/vault/note?path=folder%2Fsample.md","/api/v3/members","/api/v3/devices",
    "/api/v3/review-jobs","/api/v4/tasks","/api/v4/agents","/api/session","/api/v3/obsidian"]) await api(path);
  for(const source of ["local","remote"])for(const action of ["query","write"])
    await api("/api/v3/obsidian/"+action,{method:"POST",body:{source,action:action==="query"?"read":"append",path:"sample.md"}});
  for(const path of ["/api/v3/tasks","/api/v3/jobs/a/approve","/api/v3/review-jobs","/api/v4/tasks/a/approve","/api/logout"])
    await api(path,{method:"POST",body:{confirm:true}});
  await s.command("memory").run();await s.active.options.api("/api/v3/memory");
  await s.invoke('selectTab("agents")');await s.command("mcp").run();
  for(const call of s.calls.slice(1))assertBound(call);
  const n=s.calls.length;
  for(const path of ["/api/v3/me?space=other","/api/v3/me?space=personal-owner&space=personal-owner",
    "/api/v3/tasks?page_context="+nextPage,"/api/v3/tasks?switch_to=team","/api/v3/tasks?chat_generation="+firstChat,
    "//example.invalid/api/v3/me","/api/../workspace"])await assert.rejects(api(path));
  assert.equal(s.calls.length,n);
  const sinks=[s.routes,s.location.href,s.doc.title,s.commands(),s.doc.body.textContent,s.active.shell.resolve("/workspace?tab=agents"),
    s.get("header-chat-link").getAttribute("href"),s.calls.map(c=>c.body)];
  for(const token of [firstPage,firstChat,"page_context","chat_generation"])assert.ok(!JSON.stringify(sinks).includes(token));
});

test("a changed login, user, space or invalid page marker cannot restore a suspended editor or silently retry",async()=>{
  for(const change of [
    m=>{m.page_context=nextPage;}, m=>{m.page_context="";}, m=>{delete m.page_context;},
    m=>{m.principal.id="other";}, m=>{m.space_id="team";m.spaces[0].id="team";},
  ]){
    const s=await openMemory();
    const form=await editMemory(s),text=form.querySelector("textarea"),old=s.command("find");
    s.doc.hidden=true;s.doc.fire("visibilitychange");
    const next=personal();change(next);s.active.me=next;
    s.doc.hidden=false;s.doc.fire("visibilitychange");await settled();
    assert.equal(s.get("workspace").hidden,true);
    assert.equal(s.get("workspace-error").hidden,false);
    assert.equal(s.active.enabled,false);
    assert.equal(text.value,"");assert.equal(s.root.textContent,"");
    assert.equal(s.invoke("state.me"),null);
    if(old)assert.equal(await old.run(),false);
    const before=s.calls.length;
    form.fire("submit");s.win.fire("online");s.win.fire("pageshow",{persisted:true});await s.tick();
    assert.equal(s.calls.length,before);
    assert.equal(s.calls.filter(c=>c.path.endsWith("/me")).length,2);
    assert.equal(s.calls.filter(c=>c.path.endsWith("/write")).length,0);
    assertBound(s.calls.at(-1),"personal-author");
  }
});

test("an explicit switch binds the original page, then only the verified target, including browser back",async()=>{
  const me=personal(),team=project(me);
  me.spaces.push(team.spaces[0]);team.spaces.push(me.spaces[0]);
  const s=setup({me,view:"memory"});await settled();
  const prior=s.active.options,oldCommand=s.command("memory-new");
  s.active.me=team;
  assert.ok(await s.invoke('switchSpace("team")'));
  const first=s.calls.filter(c=>c.path==="/api/v3/me").at(-1);
  assertBound(first,me.space_id);assert.deepEqual(first.url.searchParams.getAll("switch_to"),["team"]);
  assertBound(s.calls.at(-1),"team",nextPage);
  await assert.rejects(prior.api("/api/v3/memory"));
  assert.equal(await oldCommand.run(),false);
  s.active.me=me;
  await s.back("/workspace?space=personal-author&tab=knowledge&view=memory");
  const back=s.calls.filter(c=>c.path==="/api/v3/me").at(-1);
  assertBound(back,"team",nextPage);
  assert.deepEqual(back.url.searchParams.getAll("switch_to"),["personal-author"]);
  await s.active.options.api("/api/v3/memory");
  assertBound(s.calls.at(-1),me.space_id);
  assert.doesNotMatch(JSON.stringify(s.routes),/page_context|switch_to|chat_generation/);
});

test("a failed or spoofed space switch cannot become an unbound account lookup",async()=>{
  for (const target of [response({},403),response(project()),response(personal()),response({...project(personal()),page_context:firstPage})]){
    const s=setup({view:"memory",respond:c=>c.url.searchParams.has("switch_to")?target:undefined});await settled();
    assert.equal(await s.invoke('switchSpace("team")'),false);
    assert.equal(s.get("workspace-error").hidden,false);
    assert.equal(s.get("workspace").hidden,true);
    assert.equal(s.calls.length,2);
    assertBound(s.calls.at(-1),"personal-author");
    assert.equal(s.location.searchParams.has("space"),false);
  }
});

test("MCP refresh stays keyboard reachable in flight, Escape collapses, and a later reply cannot pull focus back",async()=>{
  for(const move of [false,true]){
    const second=deferred();let reads=0;
    const s=agents(()=>++reads===1?response(summary()):second.promise);await settled();
    const toggle=s.get("mcp-toggle"),refresh=s.get("mcp-refresh");
    toggle.click();await settled();refresh.click();await settled();
    assert.equal(refresh.disabled,false);
    assert.equal(refresh.getAttribute("aria-disabled"),"true");
    assert.equal(s.doc.activeElement,refresh);
    refresh.click();await settled();assert.equal(reads,2);
    if(move)s.get("refresh-agents").focus();
    second.resolve(response(summary()));await settled();
    assert.equal(refresh.getAttribute("aria-disabled"),null);
    assert.equal(s.doc.activeElement,move?s.get("refresh-agents"):refresh);
    if(!move){
      s.get("mcp-panel").fire("keydown",{key:"Escape",target:refresh});
      assert.equal(s.get("mcp-overview").hidden,true);
      assert.equal(s.doc.activeElement,toggle);
    }
  }
});

test("focus return masks an existing dialog and never releases an old response into a new login",async()=>{
  for(const match of [true,false]){
    const check=deferred(),waiting=deferred();let probes=0;
    const s=setup({me:rootOwner(),respond:c=>{
      if(c.path==="/api/v3/me" && ++probes===2)return check.promise;
      if(c.path==="/api/v3/obsidian/query")return waiting.promise;
    }});
    await settled();
    s.invoke('showSecret("title","synthetic","description")');
    const api=s.invoke("api");
    let late=0;
    const reading=api("/api/v3/obsidian/query",{method:"POST",body:{source:"local",action:"read"}})
      .then(()=>{late++;},e=>assert.equal(e.name,"AbortError"));
    s.win.fire("blur");s.win.fire("focus");await settled();
    assert.equal(s.get("workspace-check").open,true);
    assert.equal(s.get("secret-value").hidden,true);
    waiting.resolve(response({text:"earlier"}));await settled();
    assert.equal(late,0);
    const writes=s.calls.length;
    await assert.rejects(api("/api/v3/obsidian/write",{method:"POST",body:{source:"remote"}}));
    assert.equal(s.calls.length,writes);
    const next=rootOwner();if(!match)next.page_context=nextPage;
    check.resolve(response(next));await reading;await settled();
    assert.equal(s.get("workspace-check").open,false);
    assert.equal(late,match?1:0);
    assert.equal(s.get("secret-value").value,match?"synthetic":"");
    assert.equal(s.get("secret-dialog").open,match);
    assert.equal(s.calls.filter(c=>c.path==="/api/v3/me").length,2);
    for(const call of s.calls.slice(1))assertBound(call);
  }
});

test("offline confirmation is discarded and a failed check can only retry the original page",async()=>{
  for(const lang of ["zh-CN","zh-TW","en-US","ja-JP"]){
    let checked=0;
    const s=setup({me:rootOwner(),lang,respond:c=>c.path==="/api/v3/me"&&++checked===2?response({},502):undefined});
    await settled();
    const decision=s.invoke('ask("synthetic","confirm")');
    const old=s.get("confirm-accept").onclick;
    s.context.navigator.onLine=false;s.win.fire("offline");await settled();
    assert.equal(s.get("workspace-confirm").open,false);
    assert.equal(await decision,false);
    old();
    s.context.navigator.onLine=true;s.win.fire("online");await settled();
    assert.equal(s.get("workspace-check").open,true);
    const retry=s.get("verify-workspace");
    assert.equal(retry.hidden,false);
    assert.ok(retry.textContent.length);
    assert.equal(s.get("workspace-check").fire("cancel").defaultPrevented,true);
    retry.click();await settled();
    assert.equal(s.get("workspace-check").open,false);
    assert.equal(checked,3);
    for(const call of s.calls.slice(1))assertBound(call);
    assert.equal(s.calls.filter(c=>c.method==="POST").length,0);
  }
});

test("a bound download stays in memory, is invalidated on account change and never puts the check in a link",async()=>{
  const responseBlob=deferred();
  const s=setup({me:rootOwner(),respond:c=>c.path.startsWith("/api/artifacts/")?responseBlob.promise:undefined});
  await settled();
  const waiting=s.invoke('downloadArtifact("/api/artifacts/a","sample")').catch(e=>e.name);
  await settled();
  const pending=s.calls.at(-1);
  assertBound(pending);
  s.doc.hidden=true;s.doc.fire("visibilitychange");
  s.active.me={...rootOwner(),page_context:nextPage};
  s.doc.hidden=false;s.doc.fire("visibilitychange");await settled();
  assert.equal(pending.options.signal.aborted,true);
  responseBlob.resolve({ok:true,status:200,blob:async()=>new Blob(["synthetic"])});
  assert.equal(await waiting,"AbortError");
  assert.equal(s.invoke("artifactUrls.size"),0);
  assert.ok(!find(s.doc,"a").some(a=>String(a.href).includes(firstPage)));
});

test("missing or malformed page evidence cannot open memory and no fallback request is unbound",async()=>{
  for(const field of ["page_context","chat_generation"])for(const invalid of [null,undefined,0,[],firstPage.slice(1),firstPage+"0","A".repeat(32)]){
    const me=personal();
    if(invalid===undefined)delete me[field];else me[field]=invalid;
    const s=setup({me,view:"memory"});await settled();
    assert.equal(s.command("memory"),undefined);
    assert.equal(s.get("knowledge-switch").hidden,true);
    assert.equal(s.get("knowledge-memory").hidden,true);
    assert.equal(privateCalls(s).length,0);
    assert.ok(!s.imports.includes("memory"));
    if(field==="page_context") {
      assert.equal(s.get("workspace").hidden,true);
      assert.equal(s.calls.length,1);
    } else {
      assert.equal(s.get("workspace").hidden,false);
      for(const call of s.calls.slice(1))assertBound(call,me.space_id);
    }
  }
});

test("a lookup started before suspension cannot repaint old text even when the login still matches",async()=>{
  for(const kind of ["list","open"]){
    let pause=false;
    const late=deferred();
    const s=await openMemory(c=>{
      if(pause && c.body?.action===kind)return late.promise;
    });
    pause=true;
    if(kind==="open")s.root.querySelector(".mem-row").click();
    else s.root.querySelector(".mem-search").fire("submit");
    await settled();
    s.doc.hidden=true;s.doc.fire("visibilitychange");
    const previous={...entry(),title:"obsolete sample"};
    late.resolve(response(kind==="open"?{...previous,title:entry().title,text:"obsolete sample",can_edit:true}:
      {items:[previous],partial:false,next_cursor:null}));
    await settled();
    assert.equal(s.root.textContent,"");
    s.doc.hidden=false;s.doc.fire("visibilitychange");await settled();
    assert.ok(!s.root.textContent.includes("obsolete sample"));
    assert.equal(s.root.querySelector(".mem-editor"),null);
    pause=false;s.get("refresh-knowledge").click();await settled();
    assert.ok(s.root.querySelector(".mem-row"));
    assert.equal(s.calls.filter(c=>c.path.endsWith("/write")).length,0);
  }
});

test("a new chat in another tab preserves a personal draft but never resumes its confirmation",async()=>{
  const s=await openMemory();
  const form=await editMemory(s),text=form.querySelector("textarea"),accept=s.get("confirm-accept").onclick;
  s.doc.hidden=true;s.doc.fire("visibilitychange");
  s.active.me={...personal(),chat_generation:"9".repeat(32)};
  s.doc.hidden=false;s.doc.fire("visibilitychange");await settled();
  accept();await settled();
  assert.equal(s.get("workspace-confirm").open,false);
  assert.equal(s.invoke("state.me.chat_generation"),"9".repeat(32));
  assert.equal(text.value,"updated text");
  assert.equal(text.isConnected,true);
  assert.equal(s.calls.filter(c=>c.path.endsWith("/write")).length,0);
});

test("both real Obsidian editors discard an old confirmation, then bind one explicit write and wipe on relogin",async()=>{
  for (const source of ["local","remote"]) {
    let writes=0;
    const s=setup({me:rootOwner(),modules:{obsidian:obsidianModule},respond:call=>{
      if(!call.path.startsWith("/api/v3/obsidian"))return;
      assertBound(call);
      if(!call.body)return response({sources:["local","remote"].map(name=>({
        source:name,state:"configured",write:"ask",actions:["check","list","read","search"],
      }))});
      const {source:which,action}=call.body;
      assert.equal(which,source);
      if(action==="check")return response({source,action,readable:true,write:"ask"});
      if(action==="create"){writes++;return response({error:"forbidden"},403);}
      assert.fail("unexpected Obsidian action");
    }});
    await settled();
    await s.command("obsidian").run();await settled();
    const dialog=s.doc.querySelector(".obsidian-panel");
    const select=()=>dialog.querySelectorAll(".obs-source");
    assert.equal(select().length,2);
    if(source==="remote"){
      select()[1].click();await settled();
      const check=dialog.querySelector(".obs-tools").querySelectorAll("button")[1];
      check.click();await settled();
      assert.equal(s.calls.at(-1).body.action,"check");
    }
    dialog.querySelector(".obs-primary").click();await settled();
    const form=dialog.querySelector(".obs-edit"),field=form.querySelector("textarea");
    form.querySelector("input").value="Lab/sample";
    field.value="synthetic unsent value";
    form.fire("submit");await settled();
    assert.equal(s.get("workspace-confirm").open,true);
    const old=s.get("confirm-accept").onclick;
    s.doc.hidden=true;s.doc.fire("visibilitychange");
    assert.equal(s.get("workspace-confirm").open,false);
    s.doc.hidden=false;s.doc.fire("visibilitychange");await settled();
    old();await settled();
    assert.equal(writes,0);
    assert.equal(field.value,"synthetic unsent value");
    form.fire("submit");await settled();
    s.get("confirm-accept").click();await settled();
    assert.equal(writes,1);
    assert.equal(s.get("workspace-error").hidden,false);
    assert.equal(field.value,"");
    assert.equal(dialog.isConnected,false);
    assert.equal(s.get("workspace-confirm").open,false);
    assert.equal(s.get("confirm-detail").textContent,"");
    form.fire("submit");await settled();
    assert.equal(writes,1);
    assert.equal(s.calls.filter(c=>c.path.endsWith("/me")).length,2);
    assert.ok(!JSON.stringify(s.routes).includes("sample"));
  }
});
