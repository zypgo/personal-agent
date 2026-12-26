import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { deliveryTask, taskSummary, routePreview, swarmTask, assignmentReceipt } from "./delivery-fixtures.mjs";
import { FakeElement, elements, find, makeDocument, toHtml } from "./fake_dom.mjs";
import { createChatAssignments } from "../../src/personal_agent/channels/web/static/assistant.js";
import { createOrchestrationUI, buildCollaborationTask, secretReferences, wakeDescription, createDescription, hostCommands, artifactPath, statusLabel, wakeStatus, connectionStatus, threadOf, arrangeThreads } from "../../src/personal_agent/channels/web/static/orchestration.js";

class Element extends FakeElement {
  constructor(tag) {
    super(tag);this.dataset={};this.value="";this.disabled=false;this.checked=false;this.hidden=false;
    this.classList={add:value=>this.className=`${this.className} ${value}`.trim(),toggle:(value,on)=>{const names=new Set(this.className.split(/\s+/).filter(Boolean));if(on)names.add(value);else names.delete(value);this.className=[...names].join(" ");}};
  }
  append(...kids){super.append(...kids);for(const child of this.children)child.parentElement=this;}
  replaceChildren(...kids){for(const child of this.children)child.parentElement=null;this.children=[];this.append(...kids);}
  contains(value){return this===value || elements(this).includes(value);}
  focus(){if(this.ownerDocument)this.ownerDocument.activeElement=this;}
  scrollIntoView(options){this.scrollOptions=options;}
  dispatchEvent(event){this.listeners.get(event.type)?.(event);}
  showModal(){this.open=true;}
  close(){this.open=false;this.listeners.get("close")?.();}
  remove(){if(this.parentElement)this.parentElement.children=this.parentElement.children.filter(node=>node!==this);this.parentElement=null;}
  closest(tag){for(let item=this;item;item=item.parentElement)if(item.tagName===tag.toUpperCase())return item;return null;}
  querySelector(selector){return this.querySelectorAll(selector)[0] || null;}
  querySelectorAll(selector){return selector.includes("data-dirty")?find(this,"form").filter(f=>f.dataset.dirty==="1" || f.dataset.busy==="1"):selector==="form"?find(this,"form"):[];}
  get elements(){const controls=elements(this).filter(el=>["INPUT","SELECT","TEXTAREA","BUTTON"].includes(el.tagName));controls.namedItem=name=>controls.find(el=>el.name===name) || null;return controls;}
}
const SUMMARY="/api/v4/tasks?view=summary",ROUTED="/api/v4/routing/tasks";
const agentsFixture=()=>[
  {id:"grok-a",name:"Grok 研究",kind:"grok",owner_id:"alice",state:"active",allowed_actor_ids:[],shared_environment:true,availability:"unknown",wake_mode:"manual"},
  {id:"muse-a",name:"Muse 整理",kind:"muse",owner_id:"bob",state:"active",shared_environment:true,availability:"unknown",wake_mode:"manual"},
];
const taskFixture=()=>({
  id:"task-a",title:"研究计划",actor_id:"alice",visibility:"private",state:"planned",revision:3,plan_hash:"confirmed-plan",created_at:100,
  steps:[{id:"s1",agent_id:"grok-a",prompt:"研究市场",acceptance:"注明来源",required:true,depends_on:[],state:"planned",attempt:null}],questions:[],
});
function setup({task=taskFixture(),agents=agentsFixture(),principal="alice",role="member",admin=false,respond,confirm=true,documentExtras={},onOpenTasks,randomUUID=()=>"stable-request"}={}) {
  const ids=new Map();const get=id=>{if(!ids.has(id))ids.set(id,new Element("div"));return ids.get(id);};
  const create=tag=>Object.assign(new Element(tag),{ownerDocument:document});
  const document={...makeDocument(),createElement:create,createElementNS:(_namespace,tag)=>create(tag),getElementById:get,activeElement:null,...documentExtras};
  const context={epoch:0,space:"space-a",me:{principal:{id:principal,display_name:"Alice",is_admin:admin},role,spaces:[{id:"space-a",kind:"project"}]}};
  const calls=[],notices=[],secrets=[],downloads=[],opened=[];
  const api=async(path,options={})=>{
    calls.push({path,body:options.body,method:options.method || "GET"});
    const override=respond?.(path,options);if(override!==undefined)return await override;
    if(path==="/api/v4/agents")return options.method==="POST"?{agent:{id:"new-agent",owner_id:principal,...options.body},worker_token:"single-display-credential",connection:{instructions:"在连接设置中保存",mcp_url:"https://example.invalid/api/v4/mcp"}}:{agents};
    if(path.endsWith("/token"))return {agent:agents[0],worker_token:"rotated-single-display"};
    if(path==="/api/v3/members")return {members:[{principal_id:"alice",display_name:"Alice",role:"member"},{principal_id:"bob",display_name:"Bob",role:"member"}]};
    if(path===ROUTED && options.method==="POST")return {task:assignmentReceipt(options.body,agents)};
    if(path===SUMMARY || path==="/api/v4/tasks")return options.method==="POST"
      ? {task:{...task,space_id:context.space,actor_id:principal,request_id:options.body.client_request_id}} : {tasks:[task]};
    if(path===`/api/v4/tasks/${task.id}`)return {task};
    return {task};
  };
  const ui=createOrchestrationUI({api,getContext:()=>context,document,onOpenTasks,confirm:()=>confirm,randomUUID,notice:(...args)=>notices.push(args),showSecret:(...args)=>secrets.push(args),onOpenNote:path=>opened.push(path),downloadArtifact:(...args)=>downloads.push(args)});
  return {ui,get,document,context,calls,notices,secrets,downloads,opened,task,agents};
}
const button=(root,text)=>find(root,"button").find(el=>el.textContent===text);
/**
 * The blocks of a terminal command on a card (the protocol text in the fold is a `pre` too).
 *
 * 一张卡片上终端命令的各个块（折叠里的协议文本也是一个 `pre`）。
 */
const commandTexts=root=>find(root,"pre").filter(el=>el.className.split(" ").includes("or-command-text"));
const submit=async form=>form.listeners.get("submit")({preventDefault(){}});
const click=async el=>el.listeners.get("click")();

test("parallel and sequential plans contain only explicit context, ordered dependencies and default private visibility",()=>{
  const fields={title:" Work ",prompt:"Provided context",acceptance:"Cite evidence",steps:[{agent_id:"grok",instruction:"Research"},{agent_id:"muse",instruction:"Synthesize"}]};
  const parallel=buildCollaborationTask({...fields,mode:"parallel"},"request");
  assert.equal(parallel.client_request_id,"request");assert.equal(parallel.visibility,"private");
  assert.deepEqual(parallel.steps.map(step=>step.depends_on),[[],[]]);
  assert.equal(parallel.steps[0].prompt,"Provided context\n\n本步骤要求：\nResearch");
  const serial=buildCollaborationTask({...fields,mode:"sequential",visibility:"space"},"request");
  assert.deepEqual(serial.steps[1].depends_on,["s1"]);assert.equal(serial.steps[1].required,true);
  assert.equal(serial.visibility,"space");assert.throws(()=>buildCollaborationTask({...fields,steps:[]},"request"),/选择/);
});

test("parallel research followed by synthesis waits for every earlier accepted result",()=>{
  const task=buildCollaborationTask({title:"Research",prompt:"Explicit context",acceptance:"Cite sources",mode:"research_then_synthesis",steps:[{agent_id:"a"},{agent_id:"b"},{agent_id:"c",instruction:"Write a final report"}]},"request");
  assert.deepEqual(task.steps.map(step=>step.depends_on),[[],[],["s1","s2"]]);
  assert.match(task.steps[2].prompt,/汇总全部已验收的前序成果/);assert.match(task.steps[2].prompt,/Write a final report/);
  assert.throws(()=>buildCollaborationTask({title:"R",prompt:"P",acceptance:"A",mode:"research_then_synthesis",steps:[{agent_id:"a"}]},"r"),/至少需要两个/);
});

test("the expected result is optional: a task needs a name and a goal, nothing more",()=>{
  const task=buildCollaborationTask({title:"Look into it",prompt:"Find out why the build is slow",mode:"parallel",steps:[{agent_id:"a"}]},"r");
  assert.equal(task.steps[0].acceptance,"");assert.equal(task.steps[0].prompt,"Find out why the build is slow");
  assert.throws(()=>buildCollaborationTask({title:"x",prompt:"  ",mode:"parallel",steps:[{agent_id:"a"}]},"r"),/任务名称和目标/);
  const synthesis=buildCollaborationTask({title:"x",prompt:"P",acceptance:"",mode:"research_then_synthesis",steps:[{agent_id:"a"},{agent_id:"b"}]},"r");
  assert.doesNotMatch(synthesis.steps[1].prompt,/验收标准/);
});

test("credential references reject raw URLs, secrets and shell expressions",()=>{
  assert.deepEqual(secretReferences(" GROK_ROUTINE_URL ","GROK_KEY"),{webhook_url:"GROK_ROUTINE_URL",webhook_key:"GROK_KEY"});
  for(const raw of ["https://example.invalid/hook","$(cat key)","abc-token-value","secret\nTOKEN"])assert.throws(()=>secretReferences(raw,""),/环境变量名/);
  assert.deepEqual(secretReferences("",""),{});
});

test("Muse wake labels distinguish manual and existing native schedules",()=>{
  assert.match(wakeDescription({kind:"muse",wake_mode:"manual"}),/手动领取/);
  assert.match(wakeDescription({kind:"muse",wake_mode:"native_schedule"}),/原生定时领取/);
  assert.equal(wakeDescription({kind:"cursor",wake_mode:"manual"}),"自有电脑执行 · 要在你的电脑上运行 pa 命令行，才会领取任务。");
  assert.equal(wakeDescription({kind:"codex",wake_mode:"manual"}),wakeDescription({kind:"cursor",wake_mode:"manual"}));
  // Before the connection exists the page says what happens next; afterwards it does not repeat it.
  // 连接建立之前，页面说明接下来会发生什么；之后就不再重复。
  assert.equal(createDescription({kind:"codex",wake_mode:"manual"}),"自有电脑执行 · 要在你的电脑上运行 pa 命令行，才会领取任务。保存后，页面会给出连接用的命令。");
  for(const agent of [{kind:"muse",wake_mode:"manual"},{kind:"grok",wake_mode:"grok_routine"},{kind:"personal_agent",wake_mode:"manual"}])assert.equal(createDescription(agent),wakeDescription(agent));
  assert.equal(statusLabel("planned"),"待确认计划");assert.equal(statusLabel("private_internal_code"),"等待状态更新");
});

test("connection observations expire honestly and wake acknowledgments never imply execution",()=>{
  assert.equal(connectionStatus({availability:"online",last_seen_at:100},1000),"等待下次响应");
  assert.equal(connectionStatus({availability:"online",last_seen_at:995},1000),"刚有响应");
  assert.match(wakeStatus({state:"sent"}).message,/等待 Agent 领取/);
  assert.match(wakeStatus({state:"uncertain"}).message,/不会自动重复触发/);
  assert.equal(wakeStatus({state:"uncertain",claimed_at:100}).attention,false);
});

test("agent creation is pull-only for ordinary members, limits sharing explicitly and shows credential once",async()=>{
  const {ui,get,calls,secrets}=setup();await ui.loadAgents();
  const form=find(get("agent-create-content"),"form")[0];
  assert.equal(form.elements.namedItem("webhook_url_env"),null);
  assert.equal(form.elements.namedItem("wake_mode").children.length,1);
  assert.equal(form.elements.namedItem("shared_environment").disabled,true);
  form.elements.namedItem("name").value="My Grok";
  const grant=form.elements.find(el=>el.name==="allowed_actor_ids");grant.checked=true;
  await submit(form);
  const sent=calls.find(call=>call.path==="/api/v4/agents" && call.method==="POST");
  assert.deepEqual(sent.body.secret_env,{});assert.equal(sent.body.wake_mode,"manual");assert.deepEqual(sent.body.allowed_actor_ids,["bob"]);
  assert.equal("availability" in sent.body,false);
  assert.equal(secrets.length,1);assert.equal(secrets[0][1],"single-display-credential");
  assert.doesNotMatch(get("agents-list").textContent+get("agent-create-content").textContent,/single-display-credential/);
  assert.match(get("agents-list").textContent,/已授权给你使用/);
  const source=readFileSync(new URL("../../src/personal_agent/channels/web/static/orchestration.js",import.meta.url),"utf8");
  assert.doesNotMatch(source,/localStorage|sessionStorage|console\./);
});

test("only agent owner receives rotation and revoke controls; revoked agents cannot be selected",async()=>{
  const agents=agentsFixture();agents[0].state="revoked";
  const {ui,get}=setup({agents,principal:"carol",role:"owner"});await ui.loadAgents();
  assert.equal(find(get("agents-list"),"button").length,0);
  await ui.loadTasks();const form=find(get("collaboration-compose-content"),"form")[0];
  assert.deepEqual(form.elements.filter(el=>el.name==="selected_agent").map(el=>el.value),["muse-a"]);
});

test("agent edits preserve existing capability declarations and use the full PATCH contract",async()=>{
  const agents=agentsFixture();agents[0]={...agents[0],capabilities:["claim"],wake_mode:"grok_routine",secret_env:{webhook_url:"OLD_URL",webhook_key:"OLD_KEY"}};
  const {ui,get,calls,secrets}=setup({agents,admin:true,respond:(path,options)=>path==="/api/v4/agents/grok-a" ? {agent:options.method==="PATCH"?{...agents[0],...options.body}:agents[0]} : undefined});
  await ui.loadAgents();await click(button(get("agents-list"),"编辑连接"));
  const form=find(get("agent-create-content"),"form")[0];assert.equal(form.elements.namedItem("webhook_url_env").value,"OLD_URL");
  form.elements.namedItem("webhook_url_env").value="NEW_URL";await submit(form);
  const sent=calls.find(call=>call.method==="PATCH");assert.equal(sent.path,"/api/v4/agents/grok-a");assert.deepEqual(sent.body.capabilities,["claim"]);
  assert.deepEqual(sent.body.secret_env,{webhook_url:"NEW_URL",webhook_key:"OLD_KEY"});assert.equal("availability" in sent.body,false);assert.equal(secrets.length,0);
  const ordinary=setup({agents});await ordinary.ui.loadAgents();assert.equal(button(ordinary.get("agents-list"),"编辑连接"),undefined);
});

test("new connections become selectable without losing a task draft or its lost-response request ID",async()=>{
  const agents=agentsFixture();const {ui,get}=setup({agents});await ui.loadTasks();
  const form=find(get("collaboration-compose-content"),"form")[0];form.elements.namedItem("title").value="Keep this draft";form.elements.namedItem("prompt").value="Explicit background";form.dataset.dirty="1";form.dataset.requestId="keep-retry-key";
  agents.push({id:"new",name:"New Agent",kind:"muse",state:"active"});await ui.loadTasks();
  const refreshed=find(get("collaboration-compose-content"),"form")[0];assert.notEqual(refreshed,form);
  assert.equal(refreshed.elements.namedItem("title").value,"Keep this draft");assert.equal(refreshed.elements.namedItem("prompt").value,"Explicit background");assert.equal(refreshed.dataset.requestId,"keep-retry-key");
  assert.ok(refreshed.elements.find(el=>el.name==="selected_agent" && el.value==="new"));
});

test("creating a plan never dispatches it; approval binds to its exact revision and hash",async()=>{
  const {ui,get,calls}=setup();await ui.loadTasks();
  const form=find(get("collaboration-compose-content"),"form")[0];
  form.elements.namedItem("title").value="Compare";form.elements.namedItem("prompt").value="Only this context";form.elements.namedItem("acceptance").value="Citations";
  const choice=form.elements.find(el=>el.name==="selected_agent");choice.checked=true;choice.listeners.get("change")();
  await submit(form);
  assert.equal(calls.filter(call=>call.path.endsWith("/approve")).length,0);
  const sent=calls.find(call=>call.path==="/api/v4/tasks" && call.method==="POST");
  assert.equal(sent.body.visibility,"private");assert.equal(sent.body.client_request_id,"stable-request");
  const approval=find(get("collaboration-detail"),"form").find(item=>button(item,"批准并派发"));
  assert.ok(approval);
  await submit(approval);
  assert.deepEqual(calls.find(call=>call.path.endsWith("/approve")).body,{revision:3,plan_hash:"confirmed-plan"});
});

test("a lost plan-create response retains its request ID for a deliberate retry and never auto-replays",async()=>{
  let attempts=0;const {ui,get,calls}=setup({respond:(path,options)=>{if(path==="/api/v4/tasks" && options.method==="POST"){attempts++;if(attempts===1)throw new TypeError("network");}}});
  await ui.loadTasks();const form=find(get("collaboration-compose-content"),"form")[0];
  for(const [name,value] of [["title","Research"],["prompt","Explicit context"],["acceptance","Evidence"]])form.elements.namedItem(name).value=value;
  const choice=form.elements.find(el=>el.name==="selected_agent");choice.checked=true;choice.listeners.get("change")();
  await submit(form);assert.equal(attempts,1);assert.equal(form.dataset.requestId,"stable-request");await submit(form);
  const writes=calls.filter(call=>call.path==="/api/v4/tasks" && call.method==="POST");assert.equal(writes.length,2);assert.deepEqual(writes[0].body,writes[1].body);
});

test("untrusted prompts, results, agent names and questions remain text; artifact links use owned authenticated paths",async()=>{
  const task=taskFixture();task.title='<img src=x onerror="attack()">';task.state="result_reported";
  task.steps[0]={...task.steps[0],state:"result_reported",prompt:"<script>attack()</script>",attempt:{id:"attempt-a",result:{text:"<svg onload=attack()>",artifacts:[{id:"file-a",name:"<img>.txt",download_url:"javascript:attack()"}]}}};
  task.questions=[{id:"q-a",state:"open",text:"<iframe src=attack>",choices:[]}];
  const {ui,get,downloads}=setup({task});await ui.loadTasks();ui.renderTask(task);
  const detail=get("collaboration-detail");for(const tag of ["img","script","svg","iframe"])assert.equal(find(detail,tag).length,0);
  assert.match(toHtml(detail),/&lt;script/);await click(button(detail,"下载 <img>.txt"));
  assert.deepEqual(downloads,[["/api/v4/artifacts/file-a","<img>.txt"]]);assert.equal(artifactPath({id:"../private"}),null);
});

test("reported results need explicit acceptance and bind the exact step, attempt and approved plan",async()=>{
  const task=taskFixture();task.state="result_reported";task.steps[0]={...task.steps[0],state:"result_reported",current_attempt:"attempt-a",attempt:{id:"attempt-a",result:{text:"Report",artifacts:[],outcome:"succeeded"}}};
  const {ui,get,calls}=setup({task});ui.renderTask(task);await click(button(get("collaboration-detail"),"验收通过"));
  assert.deepEqual(calls.find(call=>call.path.endsWith("/accept")).body,{step_id:"s1",attempt_id:"attempt-a",revision:3,plan_hash:"confirmed-plan"});
  assert.equal(task.steps[0].state,"result_reported");assert.match(get("collaboration-detail").textContent,/0 \/ 1 步已验收/);
});

test("private task owners and server capability flags govern action controls independently of project owner role",()=>{
  const task=taskFixture();task.questions=[{id:"q",state:"open",text:"A question",choices:[]}];
  const {ui,get}=setup({task,principal:"bob",role:"owner"});ui.renderTask(task);
  assert.equal(find(get("collaboration-detail"),"form").length,0);assert.equal(button(get("collaboration-detail"),"取消任务"),undefined);
  task.visibility="space";task.can_manage=true;task.can_approve=false;ui.renderTask(task);
  assert.ok(button(get("collaboration-detail"),"取消任务"));assert.equal(button(get("collaboration-detail"),"批准并派发"),undefined);
  task.can_approve=true;ui.renderTask(task);assert.ok(button(get("collaboration-detail"),"批准并派发"));
  const viewer=setup({task,principal:"alice",role:"viewer"});viewer.ui.renderTask(task);assert.equal(find(viewer.get("collaboration-detail"),"form").length,0);
});

test("shared-task reviewers see the actual recipient metadata even without an agent-use grant",async()=>{
  const task=taskFixture();task.visibility="space";task.can_manage=true;task.can_approve=true;task.steps[0]={...task.steps[0],agent_id:"unlisted",agent_name:"Bob's Grok",agent_kind:"grok",agent_owner_id:"bob",shared_environment:true};
  const {ui,get}=setup({task,agents:[],role:"owner"});await ui.loadTasks();ui.renderTask(task);
  assert.match(get("collaboration-detail").textContent,/Bob's Grok/);assert.match(get("collaboration-detail").textContent,/Grok · 所有者：Bob/);
});

test("uncertain execution offers no retry or acceptance, and queued dependencies remain blocked until accepted",async()=>{
  const task=taskFixture();task.state="uncertain";task.steps[0]={...task.steps[0],state:"uncertain",attempt:{id:"attempt-a",result:{text:"Late result",artifacts:[]}}};
  task.steps.push({id:"s2",agent_id:"muse-a",prompt:"Continue",acceptance:"Summary",state:"queued",depends_on:["s1"],required:true});
  const {ui,get}=setup({task});await ui.loadTasks();ui.renderTask(task);const detail=get("collaboration-detail");
  assert.match(detail.textContent,/不会自动重派/);assert.match(detail.textContent,/等待前序验收/);
  assert.equal(button(detail,"验收通过"),undefined);assert.equal(button(detail,"重试"),undefined);
});

test("cancel requests do not manufacture a terminal state",async()=>{
  const task=taskFixture();task.state="running";
  const {ui,get,calls,notices}=setup({task});ui.renderTask(task);await click(button(get("collaboration-detail"),"取消任务"));
  assert.ok(calls.find(call=>call.path.endsWith("/cancel")));assert.equal(task.state,"running");
  assert.match(notices.at(-1)[0],/已提交取消/);assert.match(get("collaboration-detail").textContent,/正在处理/);
});

test("failed remote results cannot be accepted even when another task step is eligible",()=>{
  const task=taskFixture();task.state="result_reported";task.can_accept=true;
  task.steps[0]={...task.steps[0],state:"result_reported",attempt:{id:"attempt-a",result:{text:"Failure",artifacts:[],outcome:"failed"}}};
  const {ui,get}=setup({task});ui.renderTask(task);
  assert.equal(button(get("collaboration-detail"),"验收通过"),undefined);
  assert.ok(button(get("collaboration-detail"),"确认不通过"));
});

test("stop confirmation needs the owner capability and names the current attempt",async()=>{
  const task=taskFixture();task.state="uncertain";task.steps[0]={...task.steps[0],state:"uncertain",can_confirm_stopped:true,attempt:{id:"attempt-a"}};
  const {ui,get,calls}=setup({task});ui.renderTask(task);
  const form=find(get("collaboration-detail"),"form").find(item=>button(item,"确认已停止"));
  await submit(form);
  assert.deepEqual(calls.find(call=>call.path.endsWith("/stopped")).body,{step_id:"s1",attempt_id:"attempt-a",note:"已确认停止"});
  task.steps[0].can_confirm_stopped=false;ui.renderTask(task);assert.equal(button(get("collaboration-detail"),"确认已停止"),undefined);
});

test("Grok wake uncertainty is visible and the owner can release a wake",async()=>{
  const task=taskFixture();task.state="queued";task.steps[0].state="queued";task.wakes=[{id:"wake-a",step_id:"s1",state:"uncertain",can_confirm_stopped:true}];
  const {ui,get,calls}=setup({task});await ui.loadTasks();ui.renderTask(task);
  assert.match(get("collaboration-list").textContent,/触发待核查/);assert.match(get("collaboration-detail").textContent,/未确认 Routine 是否收到触发/);
  const form=find(get("collaboration-detail"),"form").find(f=>button(f,"确认触发已结束"));
  await submit(form);
  assert.deepEqual(calls.find(call=>call.path.endsWith("/wakes/wake-a/stopped")).body,{note:"已确认停止"});
});

test("connection guide shows server-provided MCP, OpenAPI and Bridge addresses without retaining a credential",async()=>{
  const {ui,get,downloads}=setup({respond:path=>path==="/api/v4/agents/grok-a" ? {connection:{mcp_url:"https://example.invalid/mcp",openapi_url:"https://example.invalid/openapi.json",openapi_download_path:"/api/v4/agents/grok-a/openapi.json",bridge_url:"https://example.invalid/bridge.py",worker_token:"must-not-render"}} : undefined});
  await ui.loadAgents();const guide=find(get("agents-list"),"details")[0];guide.open=true;await guide.listeners.get("toggle")();
  const addresses=find(guide,"input").map(el=>el.value);
  assert.deepEqual(addresses,["https://example.invalid/mcp","https://example.invalid/openapi.json","https://example.invalid/bridge.py"]);
  assert.equal(find(guide,"button").filter(el=>el.textContent==="复制").length,3);
  assert.doesNotMatch(guide.textContent,/must-not-render/);
  // The cloud agents keep their guide as it was: no terminal command, no fold around the addresses.
  // 云端智能体保持它们原来的指南：没有终端命令，地址外面也没有折叠。
  assert.equal(commandTexts(guide).length,0);assert.equal(find(guide,"details").length,0);
  assert.match(guide.textContent,/把凭据存成 Bearer Token/);assert.doesNotMatch(guide.textContent,/pa 命令行|自有电脑/);
  await click(button(guide,"下载 OpenAPI 定义"));assert.deepEqual(downloads,[["/api/v4/agents/grok-a/openapi.json","Grok 研究-openapi.json"]]);
  ui.clear();assert.equal(get("agents-list").textContent,"");
});

// Codex and Cursor work on the person's own computer. The page hands over the commands for it, with
// the address and ids of this very connection filled in; only the credential is left to the person.
// Codex 和 Cursor 在这个人自己的电脑上工作。页面把给它们的命令交出去，已经填好了这个连接的地址和各
// 个 id；只剩凭据留给这个人。
const HOST = {base_url:"https://agent.example.test",agent_id:"ag0123456789abcdef0123456789abcdef",space_id:"personal-owner"};
const codexAgent = () => [{id:HOST.agent_id,name:"我的 Codex",kind:"codex",owner_id:"alice",state:"active",wake_mode:"manual"}];
const created = (extra = {}) => (path, options) => path === "/api/v4/agents" && options.method === "POST"
  ? {agent:{id:HOST.agent_id,owner_id:"alice",...options.body},worker_token:"single-display-credential",connection:{...HOST,instructions:"协议说明",mcp_url:"https://agent.example.test/api/v4/mcp",...extra}}
  : undefined;
async function createConnection(kind, name, respond) {
  const made = setup({respond});await made.ui.loadAgents();
  const form = find(made.get("agent-create-content"),"form")[0];
  form.elements.namedItem("kind").value = kind;form.elements.namedItem("name").value = name;await submit(form);
  return made;
}

test("the connection form says what happens next only for the kinds that get a command",async()=>{
  const {ui,get}=setup();await ui.loadAgents();
  const form=find(get("agent-create-content"),"form")[0],kind=form.elements.namedItem("kind");
  const note=()=>find(get("agent-create-content"),"p").find(el=>el.className==="or-connection-note").textContent;
  for(const value of ["codex","cursor","muse","grok","personal_agent"]) {
    kind.value=value;kind.listeners.get("change")();
    assert.equal(note(),createDescription({kind:value,wake_mode:"manual"}),value);
  }
  kind.value="codex";kind.listeners.get("change")();
  assert.match(note(),/保存后，页面会给出连接用的命令。$/);
  kind.value="grok";kind.listeners.get("change")();
  assert.doesNotMatch(note(),/保存后/);
});

test("Codex and Cursor get the commands with this connection's address and ids in them, and nothing secret",()=>{
  const codex = hostCommands("codex",HOST);
  assert.equal(codex.again,'pa agents --home ~/.qixu/codex-01234567 host --provider codex --cwd "$PWD" --watch');
  assert.equal(codex.first,[
    "pa agents --home ~/.qixu/codex-01234567 setup --token-stdin \\",
    "  --url https://agent.example.test --agent ag0123456789abcdef0123456789abcdef --space personal-owner \\",
    '  && pa agents --home ~/.qixu/codex-01234567 host --provider codex --cwd "$PWD" --watch',
  ].join("\n"));
  // The credential is typed in when `setup` asks for it: never an argument, never in the history.
  // 凭据在 `setup` 问起时再输入：绝不是参数，也绝不进历史记录。
  assert.match(codex.first,/--token-stdin/);assert.doesNotMatch(codex.first,/--token(?!-stdin)|--token-env|<<<|echo |pbpaste/);
  const cursor = hostCommands("cursor",HOST);
  assert.match(cursor.first,/--home ~\/\.qixu\/cursor-01234567 setup/);assert.match(cursor.again,/host --provider cursor --cwd/);
  // Another connection of the same kind keeps its own state directory.
  // 同一种类的另一个连接，保留它自己的状态目录。
  assert.notEqual(hostCommands("codex",{...HOST,agent_id:"agffffffffffffffffffffffffffffffff"}).again,codex.again);
  for (const kind of ["grok","muse","personal_agent","constructor","__proto__","",undefined])assert.equal(hostCommands(kind,HOST),null,String(kind));
  assert.equal(hostCommands("codex",null),null);assert.equal(hostCommands("codex",{}),null);
});

test("the commands are made only from an address a computer connects to and from plain ids, since they are pasted into a terminal",()=>{
  assert.match(hostCommands("codex",{...HOST,base_url:"http://127.0.0.1:18765"}).first,/--url http:\/\/127\.0\.0\.1:18765 /);
  assert.match(hostCommands("codex",{...HOST,base_url:"http://localhost:8765/"}).first,/--url http:\/\/localhost:8765 /);
  assert.match(hostCommands("codex",{...HOST,base_url:"http://[::1]:8765"}).first,/--url http:\/\/\[::1\]:8765 /);
  for (const base_url of ["http://192.168.1.5:8765","http://agent.example.test","https://user:pw@agent.example.test","https://:pw@agent.example.test","https://agent.example.test/app","https://agent.example.test/?x=1","https://agent.example.test/#x","ftp://agent.example.test","not a url","",undefined,42,null])
    assert.equal(hostCommands("codex",{...HOST,base_url}),null,String(base_url));
  for (const bad of ["a b","a;b","a$(id)","a`id`","a\nb","a'b",'a"b',"a&b","a|b","a>b","a\\b","../x","a.b","",undefined,7,null,"x".repeat(81)]) {
    assert.equal(hostCommands("codex",{...HOST,agent_id:bad}),null,`agent ${String(bad)}`);
    assert.equal(hostCommands("codex",{...HOST,space_id:bad}),null,`space ${String(bad)}`);
  }
  assert.ok(hostCommands("codex",{...HOST,agent_id:"x".repeat(80),space_id:"s_0-9_A"}));
});

test("a new Codex connection shows the credential once, together with the command for the computer that will do the work",async()=>{
  const {secrets,get}=await createConnection("codex","我的 Codex",created());
  assert.equal(secrets.length,1);
  const [title,value,description,extra,options] = secrets[0];
  assert.equal(title,"我的 Codex · 连接凭据");assert.equal(value,"single-display-credential");
  assert.equal(options.command.text,hostCommands("codex",HOST).first);
  assert.match(options.command.label,/cd 到你的 Git 项目/);assert.match(options.command.label,/等凭据/);
  assert.match(extra,/Codex，并且登录过/);assert.match(extra,/pa 命令行/);assert.match(extra,/第二条命令/);
  // None of the cloud-agent wording (Bearer token, MCP address) belongs to this kind.
  // 云端智能体的任何措辞（Bearer token、MCP 地址），都不属于这一种。
  assert.doesNotMatch(`${description}${extra}${options.command.label}`,/MCP|Bearer|OpenAPI/);
  assert.doesNotMatch(options.command.text+get("agents-list").textContent,/single-display-credential/);
  const cursor = await createConnection("cursor","我的 Cursor",created());
  assert.match(cursor.secrets[0][3],/agent login/);assert.doesNotMatch(cursor.secrets[0][3],/--executable/);
  assert.match(cursor.secrets[0][4].command.text,/--provider cursor/);
});

test("a Codex connection on an address the computer would not connect to says so instead of showing a command that cannot work",async()=>{
  const {secrets}=await createConnection("codex","我的 Codex",created({base_url:"http://192.168.1.5:8765"}));
  assert.equal(secrets.length,1);assert.equal(secrets[0].length,4);
  assert.equal(secrets[0][1],"single-display-credential");assert.match(secrets[0][3],/不是 https/);assert.match(secrets[0][3],/重新生成连接凭据/);
});

test("Grok and Muse connections keep their addresses and get no terminal command",async()=>{
  for (const kind of ["grok","muse"]) {
    const {secrets}=await createConnection(kind,"助手",created());
    assert.equal(secrets[0].length,4);assert.match(secrets[0][3],/MCP 地址：https:\/\/agent\.example\.test\/api\/v4\/mcp/);
  }
});

test("regenerating a Codex credential shows the command again",async()=>{
  const agents = codexAgent();
  const {ui,get,secrets}=setup({agents,respond:path=>path.endsWith("/token") ? {agent:agents[0],worker_token:"rotated-single-display",connection:HOST} : undefined});
  await ui.loadAgents();await click(button(get("agents-list"),"重新生成连接凭据"));
  assert.equal(secrets.length,1);assert.equal(secrets[0][1],"rotated-single-display");
  assert.equal(secrets[0][4].command.text,hostCommands("codex",HOST).first);
});

test("the card of a Codex connection shows both commands, and keeps the other ways in a fold",async()=>{
  const copied = [];
  Object.defineProperty(globalThis.navigator,"clipboard",{value:{writeText:async text=>{copied.push(text);}},configurable:true});
  try {
    const {ui,get,notices}=setup({agents:codexAgent(),respond:path=>path===`/api/v4/agents/${HOST.agent_id}` ? {connection:{...HOST,mcp_url:"https://agent.example.test/mcp",instructions:"协议说明",worker_token:"must-not-render"}} : undefined});
    await ui.loadAgents();const guide=find(get("agents-list"),"details")[0];guide.open=true;await guide.listeners.get("toggle")();
    const commands = hostCommands("codex",HOST);
    const boxes = commandTexts(guide);
    assert.deepEqual(boxes.map(el=>el.textContent),[commands.first,commands.again]);
    assert.deepEqual(boxes.map(el=>el.getAttribute("aria-label")),["第一次的命令","以后的命令"]);
    assert.ok(boxes.every(el=>el.tabIndex===0),"a keyboard can reach them to select them");
    assert.match(guide.textContent,/第一次：先 cd 到你的 Git 项目/);assert.match(guide.textContent,/以后：这台电脑已经连接过/);
    assert.match(guide.textContent,/Codex，并且登录过/);assert.match(guide.textContent,/凭据只在创建时显示一次/);assert.match(guide.textContent,/pa 命令行/);
    assert.doesNotMatch(guide.textContent,/must-not-render/);
    const fold = find(guide,"details").find(el=>el.children[0]?.textContent.startsWith("其他接入方式"));
    assert.ok(fold);assert.deepEqual(find(fold,"input").map(el=>el.value),["https://agent.example.test/mcp"]);
    assert.equal(find(guide,"input").length,1);
    const copies = find(guide,"button").filter(el=>el.textContent==="复制命令");assert.equal(copies.length,2);
    await click(copies[0]);await click(copies[1]);assert.deepEqual(copied,[commands.first,commands.again]);
    assert.deepEqual(notices.map(args=>args[0]),["已复制命令。","已复制命令。"]);
  } finally { delete globalThis.navigator.clipboard; }
});

test("the card of a Codex connection works without any cloud address, and without a usable server address",async()=>{
  const bare = setup({agents:codexAgent(),respond:path=>path===`/api/v4/agents/${HOST.agent_id}` ? {connection:HOST} : undefined});
  await bare.ui.loadAgents();const guide=find(bare.get("agents-list"),"details")[0];guide.open=true;await guide.listeners.get("toggle")();
  assert.equal(commandTexts(guide).length,2);assert.equal(find(guide,"details").length,0);assert.doesNotMatch(guide.textContent,/暂不可用/);
  const lan = setup({agents:codexAgent(),respond:path=>path===`/api/v4/agents/${HOST.agent_id}` ? {connection:{...HOST,base_url:"http://192.168.1.5:8765"}} : undefined});
  await lan.ui.loadAgents();const other=find(lan.get("agents-list"),"details")[0];other.open=true;await other.listeners.get("toggle")();
  assert.equal(commandTexts(other).length,0);assert.match(other.textContent,/不是 https/);
});

test("on a page with no clipboard the copy button selects the command instead",async()=>{
  const picked=[];
  const range={selectNodeContents:el=>picked.push(["range",el])};
  const selection={removeAllRanges:()=>picked.push(["clear"]),addRange:given=>picked.push(["add",given])};
  const connection=path=>path===`/api/v4/agents/${HOST.agent_id}` ? {connection:HOST} : undefined;
  const select=setup({agents:codexAgent(),respond:connection,documentExtras:{createRange:()=>range,defaultView:{getSelection:()=>selection}}});
  await select.ui.loadAgents();const guide=find(select.get("agents-list"),"details")[0];guide.open=true;await guide.listeners.get("toggle")();
  const [first,again]=commandTexts(guide);const copies=find(guide,"button").filter(el=>el.textContent==="复制命令");
  await click(copies[1]);
  assert.deepEqual(picked.map(([what])=>what),["range","clear","add"]);assert.equal(picked[0][1],again,"the command that belongs to the button");assert.equal(picked[2][1],range);
  assert.deepEqual(select.notices.map(args=>args[0]),["命令已选中，请复制。"]);assert.notEqual(first,again);
  // A page that can neither copy nor select says what to do by hand.
  // 一个既不能复制、也不能选中的页面，会说明怎么手动做。
  const none=setup({agents:codexAgent(),respond:connection});
  await none.ui.loadAgents();const bare=find(none.get("agents-list"),"details")[0];bare.open=true;await bare.listeners.get("toggle")();
  await click(find(bare,"button").find(el=>el.textContent==="复制命令"));
  assert.deepEqual(none.notices,[["这里复制不了，请手动选中上面的命令。"]]);
});

test("a connection of the app's own id format gets a tidy state directory",()=>{
  assert.equal(hostCommands("codex",{...HOST,agent_id:"ag_41f6bec786986ebbf1bb7773"}).again,'pa agents --home ~/.qixu/codex-41f6bec7 host --provider codex --cwd "$PWD" --watch');
  assert.match(hostCommands("cursor",{...HOST,agent_id:"ag_0a1b2c3d4e5f"}).first,/--home ~\/\.qixu\/cursor-0a1b2c3d setup/);
});

test("resource owner can clear opaque occupancy without fetching another member's private task",async()=>{
  const {ui,get,calls}=setup({respond:path=>path==="/api/v4/agents/grok-a/occupancy" ? {attempts:[{task_id:"private-task",step_id:"s-private",attempt_id:"attempt-private",state:"uncertain",can_confirm_stopped:true,prompt:"must-not-render-private-prompt"}],wakes:[]} : undefined});
  await ui.loadAgents();const panel=find(get("agents-list"),"details").find(el=>el.children[0].textContent==="处理占用与失联");panel.open=true;await panel.listeners.get("toggle")();
  assert.doesNotMatch(panel.textContent,/must-not-render-private-prompt|private-task|attempt-private/);
  const form=find(panel,"form")[0];
  await submit(form);assert.deepEqual(calls.find(call=>call.path==="/api/v4/tasks/private-task/stopped").body,{step_id:"s-private",attempt_id:"attempt-private",note:"已确认停止"});
  assert.equal(calls.some(call=>call.path==="/api/v4/tasks/private-task"),false);
});

test("progress comes from cursor-based events for the current attempt and stays text",async()=>{
  const task=taskFixture();task.state="running";task.steps[0]={...task.steps[0],state:"running",attempt:{id:"attempt-a"}};
  const {ui,get,calls}=setup({task,respond:path=>path.includes("/events?") ? {cursor:9,events:[{id:9,event_type:"worker.progress",step_id:"s1",attempt_id:"attempt-a",data:{text:"Checked sources <img src=x>"}}]} : undefined});
  ui.renderTask(task);await ui.loadTasks(true);assert.match(get("collaboration-detail").textContent,/Checked sources/);assert.equal(find(get("collaboration-detail"),"img").length,0);
  await ui.loadTasks();assert.ok(calls.some(call=>call.path.endsWith("/events?after=9")));ui.clear();assert.equal(get("collaboration-detail").textContent,"");
});

test("periodic refresh preserves an unsent answer and answer POST targets the displayed question",async()=>{
  const task=taskFixture();task.state="waiting_input";task.questions=[{id:"q-a",state:"open",text:"Which format?",choices:[]}];
  const {ui,get,calls}=setup({task});ui.renderTask(task);
  const form=find(get("collaboration-detail"),"form").find(item=>item.elements.namedItem("answer"));form.elements.namedItem("answer").value="CSV";form.listeners.get("input")();
  await ui.loadTasks();assert.ok(find(get("collaboration-detail"),"form").includes(form));assert.equal(form.elements.namedItem("answer").value,"CSV");
  await ui.refreshTasks(true);assert.ok(find(get("collaboration-detail"),"form").includes(form));
  await submit(form);assert.deepEqual(calls.find(call=>call.path.endsWith("/questions/q-a/answer")).body,{answer:"CSV"});
});

test("question choices keep exact whitespace and an answered pause waits for the executor",async()=>{
  const task=taskFixture();task.state="waiting_input";task.steps[0].state="waiting_input";task.questions=[{id:"q-a",step_id:"s1",state:"open",text:"Format?",choices:[" CSV ","Text"]}];
  const {ui,get,calls}=setup({task});ui.renderTask(task);
  const form=find(get("collaboration-detail"),"form").find(f=>f.elements.namedItem("answer"));form.elements.namedItem("answer").value=" CSV ";await submit(form);
  assert.equal(calls.find(call=>call.path.endsWith("/answer")).body.answer," CSV ");
  task.questions[0].state="answered";task.questions[0].answer=" CSV ";ui.renderTask(task);
  assert.match(get("collaboration-detail").textContent,/等待 Agent 继续/);assert.doesNotMatch(get("collaboration-detail").textContent,/等待你的回答/);
  assert.equal(button(get("collaboration-detail"),"发送补充回答"),undefined);
});

test("switching space discards in-flight private reads and one-time token responses",async()=>{
  let release;const late=new Promise(resolve=>{release=resolve;});
  const {ui,get,context,secrets}=setup({respond:(path,options)=>path==="/api/v4/agents" && options.method==="POST"?late:undefined});
  await ui.loadAgents();const form=find(get("agent-create-content"),"form")[0];form.elements.namedItem("name").value="New Agent";
  const creating=submit(form);context.epoch++;context.space="space-b";ui.clear();release({agent:{name:"Old Space"},worker_token:"must-discard"});await creating;
  assert.equal(secrets.length,0);assert.equal(get("agents-list").textContent,"");assert.equal(get("collaboration-detail").hidden,true);
  let finishRead;const reading=new Promise(resolve=>{finishRead=resolve;});
  const other=setup({respond:path=>path==="/api/v4/agents"?reading:undefined});const pending=other.ui.loadAgents();other.context.epoch++;other.ui.clear();finishRead({agents:agentsFixture()});
  await assert.rejects(pending,{name:"AbortError"});assert.equal(other.get("agents-list").textContent,"");
});

test("reselecting the current collaboration task preserves an unanswered draft",async()=>{
  const task=taskFixture();task.state="waiting_input";task.steps[0].state="waiting_input";
  task.questions=[{id:"question-a",step_id:"s1",state:"open",text:"What should be included?",choices:[]}];
  const {ui,get,calls}=setup({task});
  await ui.loadTasks();ui.renderTask(task);
  const editor=find(get("collaboration-detail"),"form").find(item=>item.elements.namedItem("answer"));
  editor.elements.namedItem("answer").value="Keep my unfinished answer";editor.listeners.get("input")();
  await ui.loadTasks();
  const reads=calls.filter(call=>call.path===`/api/v4/tasks/${task.id}`).length;
  const selected=find(get("collaboration-list"),"button").find(item=>item.dataset.taskId===task.id);
  await click(selected);
  assert.ok(find(get("collaboration-detail"),"form").includes(editor));
  assert.equal(editor.elements.namedItem("answer").value,"Keep my unfinished answer");
  assert.equal(editor.dataset.dirty,"1");
  assert.equal(calls.filter(call=>call.path===`/api/v4/tasks/${task.id}`).length,reads);
});

for(const reduced of [true,false])test(`opening an agent editor ${reduced ? "honors reduced motion" : "uses the standard scroll transition"}`,async()=>{
  const {ui,get,document}=setup();
  const scrolls=[];
  document.defaultView={matchMedia:query=>({matches:query==="(prefers-reduced-motion:reduce)" && reduced})};
  get("agent-create").scrollIntoView=options=>scrolls.push(options);
  await ui.loadAgents();await click(button(get("agents-list"),"编辑连接"));
  assert.deepEqual(scrolls,[{behavior:reduced ? "auto" : "smooth",block:"start"}]);
  assert.equal(get("agent-create").open,true);
});

// ---- every task is a thread: the ones that need you come first, finished ones can be put away ----
// ---- 每个任务都是一条线索：需要你的排在最前，已完成的可以收起来 ----
const threaded=(id,state,thread={})=>({...taskFixture(),id,title:`任务 ${id}`,state,thread:{phase:"running",label:"进行中",need:null,archived:false,snoozed_until:null,note:null,...thread}});
const row=(root,title)=>find(root,"button").find(el=>el.className.includes("task-card") && el.textContent.includes(title));
// The titles on the rows, in the order the rows are in.  各行上的标题，按行的顺序。
const titles=root=>find(root,"strong").filter(el=>el.className.split(" ").includes("task-title")).map(el=>el.textContent);

test("tasks that need you come first and the filters count what they would show",()=>{
  const tasks=[
    threaded("a","running"),
    threaded("b","succeeded",{phase:"done",label:"完成了"}),
    threaded("c","awaiting_acceptance",{phase:"needs_you",label:"等你验收",need:"accept"}),
    threaded("d","succeeded",{phase:"archived",label:"完成了",archived:true}),
  ];
  const all=arrangeThreads(tasks);
  assert.deepEqual(all.shown.map(task=>task.id),["c","a","b"]);
  assert.deepEqual(all.counts,{all:3,needs:1,archived:1});
  assert.deepEqual(arrangeThreads(tasks,"needs").shown.map(task=>task.id),["c"]);
  assert.deepEqual(arrangeThreads(tasks,"archived").shown.map(task=>task.id),["d"]);
});

test("a server that does not describe the thread still gets a sensible list",()=>{
  const plain=taskFixture();
  assert.equal(threadOf(plain).phase,"running");
  assert.equal(threadOf({...plain,state:"succeeded"}).phase,"done");
  assert.equal(threadOf({...plain,state:"failed"}).phase,"closed");
  assert.equal(arrangeThreads([plain]).counts.archived,0);
});

test("the list shows the thread's own words, and the filter bar switches what is listed",async()=>{
  const tasks=[
    threaded("a","running"),
    threaded("c","awaiting_acceptance",{phase:"needs_you",label:"等你验收",need:"accept"}),
    threaded("d","succeeded",{phase:"archived",label:"完成了",archived:true}),
  ];
  const {ui,get}=setup({respond:(path,options)=>path===SUMMARY && options.method!=="POST" ? {tasks} : undefined});
  await ui.loadTasks();
  const list=get("collaboration-list"),bar=get("thread-filter");
  assert.equal(bar.hidden,false);
  assert.deepEqual(find(bar,"button").map(el=>el.textContent),["全部","等你处理 1","已收起 1"]);
  assert.deepEqual(titles(list),["任务 c","任务 a"]);
  assert.match(row(list,"任务 c").textContent,/等你验收/);assert.match(row(list,"任务 a").textContent,/进行中/);
  await click(button(bar,"已收起 1"));
  assert.deepEqual(titles(list),["任务 d"]);
  assert.match(row(list,"任务 d").textContent,/已收起/);
  assert.equal(button(bar,"已收起 1").className,"selected");assert.equal(button(bar,"已收起 1").getAttribute("aria-pressed"),"true");
  await click(button(bar,"全部"));
  assert.deepEqual(titles(list),["任务 c","任务 a"]);
});

test("a filter with nothing left in it goes back to the full list",async()=>{
  const tasks=[threaded("a","running"),threaded("d","succeeded",{phase:"archived",archived:true})];
  const {ui,get}=setup({respond:(path,options)=>path===SUMMARY && options.method!=="POST" ? {tasks} : undefined});
  await ui.loadTasks();await click(button(get("thread-filter"),"已收起 1"));
  tasks[1].thread.archived=false;tasks[1].thread.phase="done";
  await ui.loadTasks(true);
  assert.deepEqual(titles(get("collaboration-list")),["任务 a","任务 d"]);
  assert.deepEqual(find(get("thread-filter"),"button").map(el=>el.textContent),["全部"]);
});

test("when every task is put away the list says where they went and no tasks hides the bar",async()=>{
  const tasks=[threaded("d","succeeded",{phase:"archived",archived:true})];
  const {ui,get}=setup({respond:(path,options)=>path===SUMMARY && options.method!=="POST" ? {tasks} : undefined});
  await ui.loadTasks();
  assert.match(get("collaboration-list").textContent,/已收起/);
  tasks.length=0;await ui.loadTasks(true);
  assert.equal(get("thread-filter").hidden,true);assert.match(get("collaboration-list").textContent,/还没有协作任务/);
});

test("a finished task can be put away and brought back from its detail",async()=>{
  const done=threaded("a","succeeded",{phase:"done",label:"完成了"});done.actor_id="alice";
  const {ui,get,calls,notices}=setup({task:done});
  ui.renderTask(done);
  assert.equal(button(get("collaboration-detail"),"先不提醒我"),undefined,"nothing is waiting on the owner");
  await click(button(get("collaboration-detail"),"收起"));
  assert.deepEqual(calls.find(call=>call.path==="/api/v4/tasks/a/archive").body,{});
  assert.match(notices.at(-1)[0],/已收起/);
  const away={...done,thread:{...done.thread,phase:"archived",archived:true}};
  ui.renderTask(away);
  assert.equal(button(get("collaboration-detail"),"收起"),undefined);
  await click(button(get("collaboration-detail"),"放回列表"));
  assert.ok(calls.some(call=>call.path==="/api/v4/tasks/a/unarchive"));
});

test("an open task that waits on you can be quieted for a day, once",async()=>{
  const waiting=threaded("a","awaiting_acceptance",{phase:"needs_you",label:"等你验收",need:"accept"});waiting.actor_id="alice";
  const {ui,get,calls,notices}=setup({task:waiting});
  ui.renderTask(waiting);
  assert.equal(button(get("collaboration-detail"),"收起"),undefined,"a running or waiting task is not put away");
  await click(button(get("collaboration-detail"),"先不提醒我"));
  assert.deepEqual(calls.find(call=>call.path==="/api/v4/tasks/a/snooze").body,{hours:24});
  assert.match(notices.at(-1)[0],/24 小时/);
  const quiet={...waiting,thread:{...waiting.thread,snoozed_until:Date.now()/1000+3600}};
  ui.renderTask(quiet);
  assert.equal(button(get("collaboration-detail"),"先不提醒我"),undefined);
  assert.match(get("collaboration-detail").textContent,/提醒推迟到/);
});

test("the thread note opens in the knowledge base, and people who cannot manage the task cannot put it away",async()=>{
  const done=threaded("a","succeeded",{phase:"done",label:"完成了",note:"threads/a.md"});done.actor_id="alice";
  const {ui,get,opened}=setup({task:done});
  ui.renderTask(done);
  await click(button(get("collaboration-detail"),"在知识库里看这条线索"));
  assert.deepEqual(opened,["threads/a.md"]);
  const other=setup({task:done,principal:"bob"});
  other.ui.renderTask(done);
  assert.equal(button(other.get("collaboration-detail"),"收起"),undefined);
  assert.ok(button(other.get("collaboration-detail"),"在知识库里看这条线索"),"reading is allowed");
  const viewer=setup({task:done,role:"viewer"});
  viewer.ui.renderTask(done);
  assert.equal(button(viewer.get("collaboration-detail"),"收起"),undefined);
});

// ---- the list and an opened task read the way the chat's task panel reads ----
// ---- 列表和打开的任务，读起来和聊天里的任务面板一样 ----
const part=(root,className)=>elements(root).filter(el=>el.className===className);
const stepFixture=(id,state,extra={})=>({id,agent_id:"grok-a",agent_name:"Grok 研究",prompt:"做",acceptance:"好",required:true,depends_on:[],state,attempt:null,...extra});

test("a row of the list says where the task stands, who has it, how far it has got and what it last said",async()=>{
  const now=Date.now()/1000;
  const running={...threaded("m","running"),updated_at:now-300,steps:[stepFixture("m1","accepted"),stepFixture("m2","running",{progress_text:"读到第三章"}),stepFixture("m3","planned",{depends_on:["m2"]})]};
  const waiting={...threaded("w","awaiting_acceptance",{phase:"needs_you",label:"等你验收",need:"accept"}),updated_at:now-7200,steps:[stepFixture("w1","result_reported")]};
  const {ui,get}=setup({respond:(path,options)=>path===SUMMARY && options.method!=="POST" ? {tasks:[running,waiting]} : undefined});
  await ui.loadTasks();
  const [first,second]=find(get("collaboration-list"),"button").filter(el=>el.className.includes("task-card"));
  assert.deepEqual([first.dataset.tone,second.dataset.tone],["needs","live"],"what waits for the person comes first");
  assert.deepEqual([part(first,"task-glyph")[0].dataset.tone,part(second,"task-glyph")[0].dataset.tone],["needs","live"]);
  assert.deepEqual([part(first,"task-state")[0].textContent,part(second,"task-state")[0].textContent],["等你验收","进行中"]);
  assert.deepEqual([part(first,"task-who")[0].textContent,part(second,"task-who")[0].textContent],["Grok 研究","Grok 研究"]);
  assert.deepEqual([part(first,"task-when")[0].textContent,part(second,"task-when")[0].textContent],["2 小时前","5 分钟前"]);
  assert.equal(part(first,"task-steps").length,0,"a task of one step needs no bar");
  const bar=part(second,"task-steps")[0];
  assert.equal(bar.getAttribute("aria-label"),"已验收 1 / 3 步");assert.deepEqual(find(bar,"i").map(el=>el.dataset.tone),["good","live","idle"]);
  assert.deepEqual(part(second,"task-progress").map(el=>el.textContent),["读到第三章"]);assert.equal(part(first,"task-progress").length,0,"only a running task says what it is doing");
});

test("an opened task wears its chip and one line of facts, and a no says what it will do before it is pressed",()=>{
  const now=Date.now()/1000;
  const task={...threaded("a","result_reported",{phase:"needs_you",label:"等你验收",need:"accept"}),actor_id:"alice",updated_at:now-120,deadline_at:now+3000,
    steps:[stepFixture("s1","result_reported",{attempt:{id:"attempt-a",result:{text:"好了",outcome:"succeeded"}}}),stepFixture("s2","planned",{depends_on:["s1"]})]};
  const {ui,get}=setup({task});ui.renderTask(task);
  const detail=get("collaboration-detail"),chip=part(detail,"task-chip")[0];
  assert.equal(chip.textContent,"等你验收");assert.equal(chip.dataset.tone,"needs");
  assert.equal(part(detail,"task-detail-meta")[0].textContent,"等你验收Grok 研究 · 仅你可查看 · 更新于 2 分钟前 · 期限还剩 50 分钟");
  const no=find(detail,"details").find(el=>find(el,"summary")[0]?.textContent==="不通过…");
  assert.ok(no,"turning the result down is a fold, not a button next to accept");
  assert.match(no.textContent,/这一步是必须通过的：不通过的话，任务会就此结束/);
  assert.ok(button(no,"确认不通过"));
  const optional={...task,steps:[{...task.steps[0],required:false},task.steps[1]]},other=setup({task:optional});other.ui.renderTask(optional);
  assert.match(other.get("collaboration-detail").textContent,/依赖这一步的后续步骤不会开始/,"for a step that can be skipped, it says what hangs on it instead");
});

const taskDetail = s => s.get("collaboration-detail");
const mutations = s => s.calls.filter(call => call.method !== "GET");
const summary = (root, label) => find(root,"summary").find(el=>el.textContent===label);
const escapeDetail = (root,target) => root.onkeydown({key:"Escape",target,preventDefault(){}});
const fillStop = form => {
  form.elements.namedItem("verified").checked=true;
  form.elements.namedItem("note").value="  已核实该次执行确已结束  ";
  form.listeners.get("input")();
};

test("the delivery queue promotes only actionable tasks, labels all timeouts and restores focus after Escape",async()=>{
  const stale=deliveryTask("acceptance_timeout",{title:"已交回",thread:{phase:"needs_you",label:"待验收",need:"accept"}});
  const review=deliveryTask("awaiting_acceptance",{title:"待检查"});
  const tasks=[stale,deliveryTask("running"),deliveryTask("approval_timeout"),deliveryTask("claim_timeout"),deliveryTask("execution_timeout",{title:"需核实"}),review];
  const s=setup({task:stale,respond:path=>path===SUMMARY ? {tasks} : undefined});
  await s.ui.loadTasks();
  const list=s.get("collaboration-list"), filter=s.get("thread-filter");
  assert.deepEqual(titles(list).slice(0,2),["需核实","待检查"]);
  assert.equal(find(filter,"button")[0].textContent,"等你处理 2");
  for(const label of ["审批超时","领取超时","执行超时","验收超时"])assert.ok(list.textContent.includes(label));
  assert.match(row(list,"已交回").textContent,/查看证据/);
  assert.equal(s.calls.some(call=>call.path.includes("/events")),false);
  await click(row(list,"已交回"));
  const root=taskDetail(s), target=summary(root,"只读证据");
  assert.equal(s.document.activeElement,target);
  assert.equal(target.parentElement.open,true);
  assert.match(root.textContent,/执行端报告成功.*附件 1/);
  assert.match(root.textContent,/已按来源整理样本/);
  assert.equal(button(root,"验收通过"),undefined);
  assert.equal(button(root,"确认不通过"),undefined);
  assert.equal(s.calls.some(call=>call.path.includes("/events")),false);
  await click(button(root,"下载 核对表.csv"));
  assert.deepEqual(s.downloads,[["/api/v4/artifacts/sample-report","核对表.csv"]]);
  escapeDetail(root,target);assert.equal(target.parentElement.open,false);
  escapeDetail(root,target);assert.equal(s.document.activeElement,row(list,"已交回"));
  assert.equal(root.hidden,true);
  assert.deepEqual(mutations(s),[]);
  await click(button(filter,"等你处理 2"));assert.deepEqual(titles(list),["需核实","待检查"]);
});

test("current result permissions govern controls independently, including after expiry or a revoked grant",async()=>{
  for(const stage of ["acceptance_timeout","revoked","execution_timeout","succeeded"]) {
    const task=deliveryTask(stage),step=task.steps[0];
    step.state="result_reported";step.can_accept=step.can_reject=task.can_accept=true;
    step.attempt.result_eligible=true;step.attempt.state="result_reported";
    task.questions=[{id:"stale",state:"open",text:"旧问题",step_id:step.id,attempt_id:step.attempt.id}];
    const s=setup({task});s.ui.renderTask(task);
    assert.doesNotMatch(taskDetail(s).textContent,/验收通过|确认不通过|批准并派发|发送补充回答/);
    assert.deepEqual(mutations(s),[]);
  }
  const task=deliveryTask("awaiting_acceptance"),step=task.steps[0];
  step.can_accept=false;step.attempt.result.outcome="failed";task.delivery.evidence[0].outcome="failed";
  const s=setup({task});s.ui.renderTask(task);
  assert.equal(button(taskDetail(s),"验收通过"),undefined);
  const form=button(taskDetail(s),"确认不通过").closest("form");
  form.elements.namedItem("reason").value=" ";await submit(form);assert.deepEqual(mutations(s),[]);
  form.elements.namedItem("reason").value=" 未附核对表 ";await submit(form);
  assert.deepEqual(mutations(s).map(call=>call.body),[{step_id:"s1",attempt_id:step.attempt.id,revision:3,plan_hash:"demo-plan",reason:"未附核对表"}]);
});

test("plans show order and prerequisite criteria before dispatch and approval is an explicit revision-bound action",async()=>{
  const task=deliveryTask("awaiting_approval");
  task.steps.push({...task.steps[0],id:"s2",agent_name:"Codex",depends_on:["s1"],prompt:"独立复核"});
  const s=setup({task});await s.ui.loadTasks();await s.ui.openTask(task.id);
  const root=taskDetail(s);
  assert.match(root.textContent,/按顺序接力.*依赖第 1 步验收通过.*独立复核.*批准并派发/);
  assert.deepEqual(mutations(s),[]);
  await submit(button(root,"批准并派发").closest("form"));
  assert.deepEqual(mutations(s).map(call=>call.body),[{revision:3,plan_hash:"demo-plan"}]);
  task.can_approve=false;s.ui.renderTask(task);assert.equal(button(root,"批准并派发"),undefined);
});

test("step receipts are read-only for late worker reports; evidence text and filenames are inert",async()=>{
  const task=deliveryTask("awaiting_acceptance"),step=task.steps[0];
  task.delivery.evidence[0].late=true;
  step.attempt.result.text="<script>unsafe()</script>";
  step.attempt.result.artifacts=[{id:"..",name:"unavailable"},{id:"owned",name:"<img>.csv",download_url:"https://example.invalid/foreign"}];
  const s=setup({task});s.ui.renderTask(task);const root=taskDetail(s);
  assert.match(root.textContent,/只读证据迟到回报/);
  assert.equal(button(root,"验收通过"),undefined);assert.equal(button(root,"确认不通过"),undefined);
  assert.equal(find(root,"script").length+find(root,"img").length,0);
  assert.equal(button(root,"下载 unavailable"),undefined);
  await click(button(root,"下载 <img>.csv"));
  assert.deepEqual(s.downloads,[["/api/v4/artifacts/owned","<img>.csv"]]);
  s.ui.clear();assert.equal(taskDetail(s).textContent,"");
});

test("a stop receipt for an accepted run requires this owner, both generations, a check and a nonempty note",async()=>{
  const task=deliveryTask("succeeded"),step=task.steps[0],attempt=step.attempt;
  const s=setup({task});await s.ui.loadTasks();await s.ui.openTask(task.id);
  const root=taskDetail(s),pane=summary(root,"补录停止证明").parentElement;
  assert.equal(pane.open,false);
  assert.match(pane.textContent,/第 2 次执行.*保留验收、成果和后续依赖.*不会远程停止、重派/);
  assert.doesNotMatch(pane.textContent,/run-succeeded|demo-plan/);
  const form=button(root,"登记停止证明").closest("form");
  await submit(form);
  form.elements.namedItem("verified").checked=true;form.elements.namedItem("note").value="  ";await submit(form);
  assert.deepEqual(mutations(s),[]);
  fillStop(form);await submit(form);
  assert.deepEqual(mutations(s),[{method:"POST",path:"/api/v4/tasks/succeeded/stopped",body:{step_id:"s1",attempt_id:attempt.id,note:"已核实该次执行确已结束"}}]);
  assert.equal(task.state,"succeeded");assert.equal(step.state,"accepted");assert.equal(find(s.get("thread-filter"),"button").some(b=>b.dataset.filter==="needs"),false);
  for(const options of [{role:"viewer"},{principal:"bob",role:"owner"},{principal:"bob",role:"member"}]) {
    const other=setup({task,...options});other.ui.renderTask(task);
    assert.equal(summary(taskDetail(other),"补录停止证明"),undefined);
  }
  for(const patch of [{current_attempt:"old"},{generation:1},{agent_generation:5},{can_record_stop:false},{agent_owner_id:null}]) {
    const copy={...task,steps:[{...step,...patch}]};
    const other=setup({task:copy});other.ui.renderTask(copy);assert.equal(summary(taskDetail(other),"补录停止证明"),undefined,JSON.stringify(patch));
  }
  attempt.stopped_at=120;attempt.stopped_by="alice";attempt.stop_note="<img>已核实停止";s.ui.renderTask(task);
  assert.ok(summary(root,"停止回执"));assert.match(root.textContent,/由 我 登记.*<img>已核实停止/);
  assert.equal(find(root,"img").length,0);assert.equal(button(root,"登记停止证明"),undefined);
  assert.equal(s.calls.some(call=>call.path.includes("stop-receipt")),false,"no worker endpoint");
});

test("a rotated connection neither erases the previous owner's proof nor changes its recorded wake mode",async()=>{
  const agents=agentsFixture();
  Object.assign(agents[1],{owner_id:"alice",generation:12,wake_mode:"manual"});
  const task=deliveryTask("succeeded",{can_manage:false});
  const s=setup({agents,task});await s.ui.loadTasks();await s.ui.openTask(task.id);
  const form=button(taskDetail(s),"登记停止证明").closest("form");
  fillStop(form);await submit(form);
  assert.deepEqual(mutations(s).map(call=>call.body.attempt_id),["run-succeeded"]);
  const queued=deliveryTask("unclaimed");
  s.ui.renderTask(queued);assert.doesNotMatch(taskDetail(s).textContent,/手动领取/);
  queued.steps[0].agent_wake_mode="native_schedule";
  s.ui.renderTask(queued);assert.match(taskDetail(s).textContent,/原生定时领取/);
  assert.doesNotMatch(taskDetail(s).textContent,/手动领取/);
});

test("the current stop form cannot post after moving spaces or opening another task",async()=>{
  for(const transition of ["space","authz","task","attempt"]) {
    const task=deliveryTask("succeeded"),s=setup({task});s.ui.renderTask(task);
    const form=button(taskDetail(s),"登记停止证明").closest("form");fillStop(form);
    if(transition==="space"){s.context.epoch++;s.context.space="space-b";s.ui.clear();}
    if(transition==="task")s.ui.renderTask(deliveryTask("running"));
    if(transition==="authz")s.context.me.principal.authz_version=3;
    if(transition==="attempt")task.steps[0].current_attempt="other";
    await submit(form);assert.deepEqual(mutations(s),[],transition);
  }
});

test("execution checks and trigger checks never wake an assistant, reassign or automatically accept",async()=>{
  const task=deliveryTask("execution_timeout");
  const s=setup({task});await s.ui.loadTasks();await s.ui.openTask(task.id);
  const root=taskDetail(s),form=button(root,"确认已停止").closest("form");
  assert.equal(form.closest("details").open,true);assert.match(form.textContent,/不会远程停止或重派/);
  await submit(form);assert.deepEqual(mutations(s),[]);
  fillStop(form);await submit(form);
  assert.deepEqual(mutations(s).map(call=>call.path),["/api/v4/tasks/execution_timeout/stopped"]);
  const wake=deliveryTask("claim_timeout");
  wake.delivery.needs_you=true;wake.delivery.next_action="verify_wake";
  wake.wakes=[{id:"demo-wake",state:"uncertain",step_id:"s1",can_confirm_stopped:true}];
  const other=setup({task:wake,confirm:false});other.ui.renderTask(wake);
  const action=button(taskDetail(other),"确认触发已结束");assert.ok(action);await submit(action.closest("form"));
  assert.deepEqual(mutations(other),[]);
  wake.wakes[0].claimed_at=123;other.ui.renderTask(wake);assert.equal(button(taskDetail(other),"确认触发已结束"),undefined);
});

test("known authorized links only, lazy cursor pages, inert event data and no cross-space response",async()=>{
  const task=deliveryTask("acceptance_timeout");
  let resolveRead;
  const later=new Promise(resolve=>{resolveRead=resolve;});
  const events=Array.from({length:100},(_,index)=>({id:index+1,task_id:task.id,event_type:"task.created",data:{note:"not-rendered"}}));
  events[0]={id:1,event_type:"worker.progress",step_id:"s1",data:{text:"<img>逐项核对",other:"not-rendered"}};
  events[1]={id:2,event_type:"worker.progress",task_id:"other",data:{text:"wrong-space"}};
  const s=setup({task,respond:path=>path.endsWith("after=0")?{events,cursor:100}:path.endsWith("after=100")?later:undefined});
  await s.ui.loadTasks();assert.equal(await s.ui.openTask("other"),false);assert.ok(s.calls.every(c=>!c.path.endsWith("/other")));
  await s.ui.openTask(task.id,{timeline:true});await new Promise(setImmediate);
  const root=taskDetail(s);assert.equal(summary(root,"时间线").parentElement.open,true);
  assert.match(root.textContent,/<img>逐项核对/);assert.doesNotMatch(root.textContent,/not-rendered|wrong-space/);
  assert.equal(find(root,"img").length,0);
  const next=click(button(root,"下一页"));
  s.context.epoch++;s.ui.clear();resolveRead({events:[{event_type:"worker.progress",data:{text:"other-space-late-resolve"}}],cursor:101});
  await next;assert.equal(root.textContent,"");assert.deepEqual(mutations(s),[]);
  assert.deepEqual(s.calls.filter(c=>c.path.includes("events?")).map(c=>c.path.split("?")[1]),["after=0","after=100"]);
});

test("opening a timeline never replays writes after a failed read and retry is deliberate",async()=>{
  const task=deliveryTask("claim_timeout");let attempts=0;
  const s=setup({task,respond:path=>{if(path.includes("events?")){if(!attempts++)throw new TypeError("offline");return {events:[{event_type:"task.deadline_elapsed"}],cursor:1};}}});
  await s.ui.loadTasks();await s.ui.openTask(task.id);await new Promise(setImmediate);
  assert.equal(attempts,1);const root=taskDetail(s);assert.match(root.textContent,/时间线加载失败/);
  await click(button(root,"重新读取"));assert.equal(attempts,2);assert.match(root.textContent,/已到任务期限/);assert.deepEqual(mutations(s),[]);
});

test("delivery controls and evidence use one locale at a time",async()=>{
  for(const [language,stage,action,proof] of [["en-GB","Review timed out","View evidence","Read-only evidence"],["ja","検収期限切れ","記録を見る","閲覧専用の記録"],["zh-Hant","驗收逾時","檢視證據","唯讀證據"]]){
    const task=deliveryTask(), s=setup({task,documentExtras:{defaultView:{navigator:{language}}}});
    await s.ui.loadTasks();const list=s.get("collaboration-list");assert.ok(list.textContent.includes(stage));assert.ok(list.textContent.includes(action));
    await click(row(list,task.title));assert.ok(summary(taskDetail(s),proof));assert.doesNotMatch(taskDetail(s).textContent,/只读证据/);
  }
});

test("queue reads omit bodies, do not prefetch sibling details, and keep settled evidence until it changes",async()=>{
  const full=deliveryTask("acceptance_timeout");
  full.steps[0].attempt.result.text="long-body".repeat(2000);
  const other=deliveryTask("running");
  other.steps[0].progress_text="已完成对照";
  const tasks=[full,other,deliveryTask("succeeded",{space_id:"space-b"})].map(taskSummary);
  const s=setup({task:full,respond:path=>path===SUMMARY ? {tasks:structuredClone(tasks)} : undefined});
  await s.ui.loadTasks();
  const list=s.get("collaboration-list");
  assert.match(list.textContent,/已完成对照/);
  assert.doesNotMatch(list.textContent,/long-body|核对表\.csv/);
  const reads=()=>s.calls.filter(c=>c.path.startsWith("/api/v4/tasks")).map(c=>c.path);
  assert.deepEqual(reads(),[SUMMARY]);
  assert.equal(await s.ui.openTask("succeeded"),false);
  await s.ui.openTask(full.id);
  assert.match(taskDetail(s).textContent,/long-body/);assert.ok(button(taskDetail(s),"下载 核对表.csv"));
  await s.ui.loadTasks();
  assert.deepEqual(reads(),[SUMMARY,"/api/v4/tasks/acceptance_timeout",SUMMARY]);
  tasks[0].updated_at++;
  await s.ui.loadTasks();
  assert.equal(reads().at(-1),"/api/v4/tasks/acceptance_timeout");
  assert.deepEqual(mutations(s),[]);
});

test("only an unsupported summary query enables legacy list fallback, and only within this context",async()=>{
  for(const status of [400,404,422,401,403,429,500,0]) {
    const s=setup({respond:path=>{if(path===SUMMARY)throw Object.assign(new Error("request failed"),{status});}});
    if([400,404,422].includes(status)){
      await s.ui.loadTasks();await s.ui.loadTasks();assert.equal(s.calls.filter(c=>c.path===SUMMARY).length,1);
      assert.equal(s.calls.filter(c=>c.path==="/api/v4/tasks").length,2);
      s.ui.clear();await s.ui.loadTasks();assert.equal(s.calls.filter(c=>c.path===SUMMARY).length,2);
    } else {
      await assert.rejects(s.ui.loadTasks(),/request failed/);
      assert.ok(!s.calls.some(c=>c.path==="/api/v4/tasks"),String(status));
    }
    assert.deepEqual(mutations(s),[]);
  }
});

test("a refreshed grant invalidates an old stop form even while its note is being entered",async()=>{
  for(const field of ["can_record_stop","generation","agent_generation","owner","stopped"]) {
    let task=deliveryTask("succeeded");
    const s=setup({task,respond:path=>path===SUMMARY ? {tasks:[taskSummary(task)]} : path.endsWith("/succeeded") ? {task} : undefined});
    await s.ui.loadTasks();await s.ui.openTask(task.id);
    const old=button(taskDetail(s),"登记停止证明").closest("form");fillStop(old);
    await s.ui.loadTasks();assert.equal(button(taskDetail(s),"登记停止证明").closest("form"),old);
    task=structuredClone(task);
    const step=task.steps[0];
    if(field==="can_record_stop")step.can_record_stop=false;
    if(field==="owner")step.agent_owner_id="bob";
    if(field==="generation" || field==="agent_generation")step[field]++;
    if(field==="stopped"){step.can_record_stop=false;step.attempt.stopped_at=120;step.attempt.stopped_by="alice";}
    await s.ui.loadTasks();
    assert.equal(button(taskDetail(s),"登记停止证明"),undefined,field);
    await submit(old);assert.deepEqual(mutations(s),[],field);
  }
});

test("an explicit can_answer denial closes a dirty answer but ordinary progress and IME preserve it",async()=>{
  let task=deliveryTask("waiting_input");
  const s=setup({task,respond:path=>path===SUMMARY ? {tasks:[taskSummary(task)]} : path.endsWith("/waiting_input") ? {task} : undefined});
  await s.ui.loadTasks();await s.ui.openTask(task.id);
  const root=taskDetail(s),form=button(root,"发送补充回答").closest("form");
  const answer=form.elements.namedItem("answer");answer.value=" 第一组 ";form.listeners.get("input")();
  let requested=0;form.requestSubmit=()=>{requested++;};
  const key=event=>answer.listeners.get("keydown")({key:"Enter",preventDefault(){},...event});
  key({});key({ctrlKey:true,isComposing:true});assert.equal(requested,0);
  key({ctrlKey:true});key({metaKey:true});assert.equal(requested,2);
  task=structuredClone(task);task.updated_at++;task.steps[0].progress_text="收到进展";
  await s.ui.loadTasks();assert.equal(button(root,"发送补充回答").closest("form"),form);
  task.questions[0].can_answer=false;await s.ui.loadTasks();
  assert.equal(button(root,"发送补充回答"),undefined);
  await submit(form);assert.deepEqual(mutations(s),[]);
});

test("a duplicate or conflicting review cannot be posted while in flight or after a lost reply",async()=>{
  const task=deliveryTask("awaiting_acceptance");
  let reject;
  const lost=new Promise((_,fail)=>{reject=fail;});
  const s=setup({task,respond:path=>path.endsWith("/accept") ? lost : undefined});
  await s.ui.loadTasks();await s.ui.openTask(task.id);
  const root=taskDetail(s),accept=button(root,"验收通过"),form=button(root,"确认不通过").closest("form");
  const posting=click(accept);
  form.elements.namedItem("reason").value="请补充";
  await click(accept);await submit(form);assert.equal(mutations(s).length,1);
  reject(new TypeError("offline"));await posting;await click(accept);await submit(form);
  assert.equal(mutations(s).length,1);
  await s.ui.refreshTasks(true);
  assert.equal(mutations(s).length,1);
  assert.notEqual(button(root,"验收通过"),accept);
});

test("owner-declared skills and costs are optional, independent of provider and preserve custom labels",async()=>{
  const agents=agentsFixture(),s=setup({agents});await s.ui.loadAgents();
  const form=()=>find(s.get("agent-create-content"),"form")[0];
  const roles=()=>form().elements.filter(control=>control.name==="specialty");
  const cost=()=>form().elements.namedItem("cost_tier");
  assert.equal(Boolean(summary(form(),"专长与费用（可选）").parentElement.open),false);
  assert.deepEqual(roles().map(control=>control.value),["research","synthesis","verify","review","coding"]);
  assert.equal(roles().some(control=>control.checked),false);assert.equal(cost().value,"");
  const kind=form().elements.namedItem("kind");kind.value="codex";kind.listeners.get("change")();
  assert.equal(roles().some(control=>control.checked),false);assert.equal(cost().value,"");
  form().elements.namedItem("name").value="验证助手";roles()[2].checked=true;cost().value="cost:included";
  form().elements.namedItem("capabilities").value="ci.custom\nbuild:unit";
  await submit(form());
  assert.deepEqual(mutations(s)[0].body.capabilities,["verify","cost:included","ci.custom","build:unit"]);
  for(const values of [["web_search","review","custom","cost:low"],["cost:future","cost:high","code_review","coding"]]) {
    agents[0].capabilities=values;agents[0].observed_capabilities=["verify"];
    const page=setup({agents});await page.ui.loadAgents();
    await click(button(page.get("agents-list"),"编辑连接"));
    const edit=find(page.get("agent-create-content"),"form")[0];
    assert.match(edit.textContent,/旧计划会失效/);
    assert.equal(edit.elements.find(control=>control.value==="verify").checked,false);
    assert.equal(edit.elements.namedItem("cost_tier").value,values.includes("cost:low")?"cost:low":"keep");
    await submit(edit);assert.deepEqual(mutations(page)[0].body.capabilities,values);
  }
});

const PREVIEW="/api/v4/routing/preview";
const composeForm=s=>find(s.get("collaboration-compose-content"),"form")[0];
const change=(form,name,value)=>{
  const control=form.elements.namedItem(name);
  if(typeof value==="boolean")control.checked=value;else control.value=value;
  control.listeners.get("change")?.();
};
const edit=(form,name,value)=>{
  const control=form.elements.namedItem(name);
  control.value=value;control.listeners.get("input")?.();form.listeners.get("input")();
};
async function prepareAssignment({respond,language,kind="research_synthesis_verify",...options}={}) {
  const s=setup({documentExtras:{defaultView:{navigator:{language}}},...options,respond:(path,request)=>{
    const override=respond?.(path,request);
    if(override!==undefined)return override;
    if(path===PREVIEW)return {routing:routePreview(request.body)};
  }});
  await s.ui.loadTasks();
  const form=composeForm(s);
  edit(form,"title"," 核查样本 ");edit(form,"prompt"," 仅使用合成样本 ");edit(form,"acceptance","列出依据");
  change(form,"task_kind",kind);
  return s;
}
const startPreview=form=>click(button(form,"预览分工") || button(form,"重新预览"));

test("three user-selected workflows preview criteria only and create the exact reviewed plan without dispatch",async()=>{
  for(const [kind,ids] of [["research_synthesis_verify",["research","synthesis","verify"]],["research_synthesis_review",["research","synthesis","review"]],["independent_review",["draft","review"]]]) {
    const s=await prepareAssignment({kind});
    const form=composeForm(s);
    change(form,"max_cost","standard");change(form,"require_recent",true);change(form,"space_visibility",true);
    assert.equal(button(form,"生成待确认计划").disabled,true);
    await submit(form);assert.deepEqual(mutations(s),[]);
    await startPreview(form);
    const body={task_kind:kind,max_cost:"standard",require_recent:true,visibility:"space"};
    assert.deepEqual(mutations(s),[{path:PREVIEW,method:"POST",body}]);
    assert.match(form.textContent,/每日研究.*Grok.*已含在套餐内.*Routine 触发待确认.*综合助手.*原生定时领取.*第 1 步/);
    if(ids.length===3)assert.match(form.textContent,/本地检查.*Codex.*手动领取.*第 2 步/);
    assert.doesNotMatch(form.textContent,/example-research|aaaaaaaaaaa/);
    assert.equal(button(form,"生成待确认计划").disabled,false);
    for(const id of ids)edit(form,`route_${id}`,`核对 ${id}`);
    await submit(form);
    const sent=mutations(s)[1];
    assert.deepEqual(mutations(s).map(item=>item.path),[PREVIEW,"/api/v4/tasks"]);
    assert.deepEqual(sent.body.routing,{...body,preview_id:"a".repeat(64)});
    assert.equal(sent.body.visibility,"space");
    assert.deepEqual(sent.body.steps,ids.map((id,index)=>({
      id,agent_id:`example-${id}`,depends_on:index ? [ids[index-1]] : [],required:true,
      prompt:`仅使用合成样本\n\n本步骤要求：\n核对 ${id}`,acceptance:"列出依据",
    })));
    assert.ok(button(taskDetail(s),"批准并派发"));
    await submit(form);assert.equal(mutations(s).length,2,"a detached form cannot send a duplicate");
  }
});

test("a blocked or unavailable preview has a manual path, no raw error and no hidden recipient selection",async()=>{
  for(const failure of ["network","unavailable","denied","budget","blocked","distinct"]) {
    const s=await prepareAssignment({respond:(path,request)=>{
      if(path!==PREVIEW)return;
      if(failure==="network")throw new TypeError("internal-transport-detail");
      if(["unavailable","denied"].includes(failure))throw Object.assign(new Error("internal-transport-detail"),{status:failure==="denied"?403:404});
      const reasons={budget:["budget_exhausted"],blocked:["cost_over_limit","specialty_not_declared","internal-debug-code"],distinct:["distinct_agents_required"]}[failure];
      return {routing:{...request.body,steps:[],preview_id:null,reasons,blocked_steps:failure==="blocked"?{verify:reasons}:{}}};
    }});
    const form=composeForm(s);
    await startPreview(form);await submit(form);
    const reason={network:"暂时无法预览",unavailable:"暂时无法预览",denied:"无权预览",budget:"预算已用完",blocked:"验证 · 超出费用上限 · 未声明对应专长",distinct:"不同的助手"}[failure];
    assert.ok(form.textContent.includes(reason),failure);
    assert.doesNotMatch(form.textContent,/internal-|example-verify/);
    assert.equal(button(form,"生成待确认计划").disabled,true);
    await click(button(form,"手动选择助手"));
    assert.equal(form.elements.namedItem("task_kind").value,"manual");
    assert.equal(form.elements.namedItem("prompt").value," 仅使用合成样本 ");
    assert.equal(form.elements.some(field=>field.name==="selected_agent" && field.checked),false);
    assert.deepEqual(mutations(s).map(item=>item.path),[PREVIEW]);
  }
});

test("changing criteria or refreshing recipients invalidates preview but preserves edited instructions and the manual draft",async()=>{
  const s=await prepareAssignment(),form=composeForm(s);
  change(form,"task_kind","manual");
  const first=form.elements.namedItem("selected_agent");first.checked=true;first.listeners.get("change")();
  edit(form,"instruction_0","仅手选时使用");
  change(form,"task_kind","research_synthesis_verify");
  await startPreview(form);edit(form,"route_research","核实出处");
  change(form,"max_cost","standard");assert.equal(button(form,"生成待确认计划").disabled,true);
  await startPreview(form);assert.equal(form.elements.namedItem("route_research").value,"核实出处");
  change(form,"require_recent",true);await startPreview(form);
  change(form,"space_visibility",true);await startPreview(form);
  s.agents[0].generation=8;
  await s.ui.loadTasks();const fresh=composeForm(s);
  assert.notEqual(fresh,form);assert.equal(button(fresh,"生成待确认计划").disabled,true);
  assert.match(fresh.textContent,/请重新预览/);
  assert.equal(fresh.elements.namedItem("max_cost").value,"standard");assert.equal(fresh.elements.namedItem("require_recent").checked,true);
  assert.equal(fresh.elements.namedItem("space_visibility").checked,true);
  await submit(form);await submit(fresh);
  await startPreview(fresh);assert.equal(fresh.elements.namedItem("route_research").value,"核实出处");
  await click(button(fresh,"手动选择助手"));assert.equal(fresh.elements.namedItem("instruction_0").value,"仅手选时使用");
  assert.equal(mutations(s).filter(item=>item.path===PREVIEW).length,5);
  assert.equal(mutations(s).some(item=>item.path==="/api/v4/tasks"),false);
});

test("out-of-order and cross-space previews cannot repopulate the form or submit a plan",async()=>{
  for(const transition of ["space","authz","condition","viewer"]){
    let resolve;
    const waiting=new Promise(done=>{resolve=done;});
    const s=await prepareAssignment({respond:path=>path===PREVIEW?waiting:undefined});
    const form=composeForm(s),pending=startPreview(form);
    const policy=mutations(s)[0].body;
    if(transition==="space"){s.context.epoch++;s.context.space="space-b";s.ui.clear();}
    if(transition==="authz")s.context.me.principal.authz_version=6;
    if(transition==="condition")change(form,"max_cost","low");
    if(transition==="viewer")s.context.me.role="viewer";
    resolve({routing:routePreview(policy)});await pending;await submit(form);
    assert.doesNotMatch(s.get("collaboration-compose-content").textContent,/每日研究|本地检查/);
    assert.deepEqual(mutations(s).map(item=>item.path),[PREVIEW]);
  }
  const s=setup({role:"viewer"});await s.ui.loadTasks();assert.equal(composeForm(s),undefined);
});

test("a stale proposal is blocked until a new preview, while an uncertain retry preserves its original request",async()=>{
  let creates=0;
  const s=await prepareAssignment({respond:(path,request)=>{
    if(path==="/api/v4/tasks" && request.method==="POST"){
      if(++creates===1)throw Object.assign(new Error("private-id"),{status:409});
      if(creates===2)throw new TypeError("lost");
    }
  }});
  const form=composeForm(s);await startPreview(form);edit(form,"route_verify","只核验离线结果");
  await submit(form);assert.equal(button(form,"生成待确认计划").disabled,true);
  assert.match(form.textContent,/请重新预览/);assert.doesNotMatch(JSON.stringify(s.notices),/private-id/);
  await submit(form);assert.equal(creates,1);
  await startPreview(form);assert.equal(form.elements.namedItem("route_verify").value,"只核验离线结果");
  await submit(form);assert.equal(creates,2);await submit(form);
  const writes=mutations(s).filter(c=>c.path==="/api/v4/tasks");
  assert.equal(writes.length,3);assert.deepEqual(writes[1],writes[2]);
  assert.ok(!s.calls.some(c=>c.path.endsWith("/approve")));
});

test("a preview with altered conditions, duplicated recipients or broader dependencies cannot be submitted",async()=>{
  for(const mutate of [
    route=>route.steps[1].agent_id=route.steps[0].agent_id,
    route=>route.steps[2].depends_on.push("research"),
    route=>route.steps[2].role="review",
    route=>route.steps[1].agent_generation=0,
    route=>route.steps[0].contact="stale",
    route=>route.steps[2].cost="high",
    route=>route.requires_human_approval=false,
    route=>route.preview_id=null,
    route=>route.visibility="space",
  ]){
    const s=await prepareAssignment({respond:(path,request)=>{
      if(path===PREVIEW){const routing=routePreview(request.body);mutate(routing);return {routing};}
    }});
    const form=composeForm(s);
    change(form,"max_cost","standard");change(form,"require_recent",true);
    await startPreview(form);await submit(form);
    assert.equal(button(form,"生成待确认计划").disabled,true);
    assert.deepEqual(mutations(s).map(item=>item.path),[PREVIEW]);
  }
});

test("localized workflow labels include alternate recipients and show contact and cost uncertainty honestly",async()=>{
  for(const [language,buttonText,unknown,alternate] of [["zh-CN","预览分工","费用未声明或有冲突","采用备选助手"],["en-GB","Preview assignments","Missing or conflicting cost","Alternate assistant"],["ja","分担を確認","費用の申告なし","代替の担当"],["zh-Hant","預覽分工","費用未聲明或衝突","採用備選助手"]]){
    const s=await prepareAssignment({language,respond:(path,request)=>{
      if(path!==PREVIEW)return;
      const routing=routePreview(request.body);
      Object.assign(routing.steps[0],{agent_name:"<img>候选",cost:"unknown",contact:"stale",warnings:["alternate_provider"],fallback_reasons:["no_recent_contact","hidden-reason"]});
      return {routing};
    }});
    const form=composeForm(s);await click(button(form,buttonText));
    assert.ok(form.textContent.includes(unknown));assert.ok(form.textContent.includes(alternate));
    assert.equal(find(form,"img").length,0);assert.doesNotMatch(form.textContent,/hidden-reason/);
  }
});

test("re-previewing or refreshing connections after a lost reply always reuses the original request",async()=>{
  for(const transition of ["direct","preview","agents","edit-restored","access-lost","new-space","queue-offline"]){
    let ids=0,lost=false;
    const s=await prepareAssignment({randomUUID:()=>`proposal-${++ids}`,respond:(path,request)=>{
      if(path==="/api/v4/tasks" && request.method==="POST" && !lost){lost=true;throw new TypeError("reply lost");}
      if(path===SUMMARY && lost && transition==="queue-offline")throw new TypeError("cannot check");
    }});
    let form=composeForm(s);
    await startPreview(form);await submit(form);
    assert.ok(button(form,"核对并重试"));assert.match(form.textContent,/上次建单结果未知/);
    if(transition==="agents"){s.agents[1].generation=9;await s.ui.loadTasks();form=composeForm(s);}
    if(transition==="edit-restored"){edit(form,"title","改名");edit(form,"title"," 核查样本 ");}
    if(transition==="access-lost"){s.context.me.principal.id="bob";s.context.epoch++;s.ui.clear();}
    if(transition==="new-space"){s.context.space="space-b";s.context.epoch++;s.ui.clear();}
    if(transition!=="direct")await startPreview(form);
    await submit(form);
    const writes=mutations(s).filter(c=>c.path==="/api/v4/tasks");
    if(["access-lost","new-space","queue-offline"].includes(transition)){
      assert.equal(writes.length,1);
      if(transition!=="queue-offline"){
        await s.ui.loadTasks();const current=composeForm(s);
        assert.ok(button(current,"生成待确认计划"));assert.equal(current.elements.namedItem("prompt").value,"");
        assert.equal(current.elements.namedItem("task_kind").value,"manual");
      }
    } else {
      assert.equal(writes.length,2);
      assert.deepEqual(writes[0],writes[1]);assert.equal(writes[0].body.client_request_id,"proposal-1");
      const last=s.calls.lastIndexOf(writes[1]);
      assert.equal(s.calls[last-1].path,SUMMARY,"a receipt is checked before another post");
    }
  }
});

test("a receipt discovered after a lost response opens the original without replacing later edits",async()=>{
  const saved=deliveryTask("awaiting_approval",{id:"existing",request_id:"first",space_id:"space-a"});
  let created=false;
  const s=await prepareAssignment({task:saved,randomUUID:()=>"first",respond:(path,options)=>{
    if(path==="/api/v4/tasks" && options.method==="POST"){created=true;throw Object.assign(new Error("unknown"),{status:503});}
    if(path===SUMMARY)return {tasks:created?[taskSummary(saved)]:[]};
  }});
  const form=composeForm(s);
  await startPreview(form);await submit(form);
  edit(form,"title","保留我的草稿");await startPreview(form);await submit(form);
  assert.equal(mutations(s).filter(c=>c.path==="/api/v4/tasks").length,1);
  assert.equal(s.ui.selectedTaskId,"existing");assert.ok(button(taskDetail(s),"批准并派发"));
  assert.equal(composeForm(s).elements.namedItem("title").value,"保留我的草稿");
  assert.match(s.notices.at(-1)[0],/未重复建单/);
  assert.ok(!s.calls.some(call=>call.path.endsWith("/approve")));
});

test("a changed proposal cannot silently become a second task, or adopt another actor's receipt",async()=>{
  for(const confirm of [true,false]) {
    let created=false,ids=0;
    const other=deliveryTask("awaiting_approval",{request_id:"attempt-1",actor_id:"bob",space_id:"space-a"});
    const foreign={...other,actor_id:"alice",space_id:"space-b"};
    const s=await prepareAssignment({confirm,randomUUID:()=>`attempt-${++ids}`,respond:(path,options)=>{
      if(path===SUMMARY && created)return {tasks:[other,foreign]};
      if(path==="/api/v4/tasks" && options.method==="POST" && !created){created=true;throw new TypeError("offline");}
    }});
    const form=composeForm(s);
    await startPreview(form);await submit(form);
    edit(form,"route_synthesis","新提案");await submit(form);
    assert.equal(mutations(s).filter(c=>c.path==="/api/v4/tasks").length,1);
    assert.equal(s.ui.selectedTaskId,null);
    assert.ok(button(form,confirm?"生成待确认计划":"核对并重试"));
    await submit(form);
    const sent=mutations(s).filter(c=>c.path==="/api/v4/tasks");
    assert.equal(sent.length,confirm?2:1);
    if(confirm)assert.equal(sent[1].body.client_request_id,"attempt-2");
  }
});

test("changing the recipient after a lost response calls for a separate deliberate proposal",async()=>{
  let ids=0,lost=false;
  const s=await prepareAssignment({randomUUID:()=>`request-${++ids}`,respond:(path,options)=>{
    if(path===PREVIEW && lost){
      const routing=routePreview(options.body);
      Object.assign(routing.steps[1],{agent_id:"alternate",agent_name:"备选助手"});
      routing.preview_id="b".repeat(64);
      return {routing};
    }
    if(path==="/api/v4/tasks" && options.method==="POST" && !lost){lost=true;throw new TypeError("offline");}
  }});
  const form=composeForm(s);await startPreview(form);await submit(form);
  await startPreview(form);await submit(form);
  const writes=()=>mutations(s).filter(call=>call.path==="/api/v4/tasks");
  assert.equal(writes().length,1);assert.ok(button(form,"生成待确认计划"));assert.equal(ids,1);
  await submit(form);
  assert.deepEqual(writes().map(({body})=>[body.client_request_id,body.steps[1].agent_id]),
    [["request-1","example-synthesis"],["request-2","alternate"]]);
});

test("unverified 2xx receipts keep the original draft and request until a deliberate read finds it",async()=>{
  for(const bad of [null,{}, {task:null}, {id:""}, {id:".."}, {id:"other/plan"}, {id:10},
    {request_id:"prior"}, {actor_id:"bob"}, {space_id:"other"}, {space_id:undefined}, {request_id:undefined}]) {
    const original=deliveryTask("awaiting_approval",{id:"original",space_id:"space-a",request_id:"try-1"});
    let ids=0,created=false;
    const s=await prepareAssignment({task:original,randomUUID:()=>`try-${++ids}`,respond:(path,options)=>{
      if(path==="/api/v4/tasks" && options.method==="POST"){
        created=true;
        return bad && Object.keys(bad).length && !("task" in bad) ? {task:{...original,...bad}} : bad;
      }
      if(path===SUMMARY)return {tasks:created ? [taskSummary(original)] : []};
    }});
    const form=composeForm(s);
    await startPreview(form);edit(form,"route_verify","保留核查原稿");await submit(form);
    assert.equal(composeForm(s),form);assert.equal(form.dataset.requestId,"try-1");
    assert.equal(form.elements.namedItem("route_verify").value,"保留核查原稿");
    assert.ok(button(form,"核对并重试"));assert.equal(s.ui.selectedTaskId,null);
    assert.equal(s.calls.at(-1).path,"/api/v4/tasks","no automatic replay or silent draft clearing");
    await click(button(form,"只查原计划"));
    assert.equal(s.ui.selectedTaskId,"original");assert.ok(button(taskDetail(s),"批准并派发"));
    assert.notEqual(composeForm(s),form);
    assert.equal(ids,1);assert.deepEqual(mutations(s).map(c=>c.path),[PREVIEW,"/api/v4/tasks"]);
  }
});

test("read-only recovery needs no new preview, preserves later edits and never resends or accepts a foreign receipt",async()=>{
  const original=deliveryTask("awaiting_approval",{id:"original",request_id:"same",space_id:"space-a"});
  let queue={tasks:[]};
  const s=await prepareAssignment({task:original,randomUUID:()=>"same",respond:(path,options)=>{
    if(path===SUMMARY)return queue;
    if(path==="/api/v4/tasks" && options.method==="POST")throw new TypeError("lost");
  }});
  const form=composeForm(s);
  await startPreview(form);await submit(form);
  queue={};await submit(form);
  assert.equal(mutations(s).length,2,"an invalid list is not proof the task is absent");
  queue={tasks:[{...original,actor_id:"bob"},{...original,space_id:"other"},{...original,id:"."},{...original,space_id:null}]};
  await click(button(form,"只查原计划"));
  assert.equal(s.ui.selectedTaskId,null);assert.match(s.notices.at(-1)[0],/未重新提交/);
  edit(form,"title","查回后保留");change(form,"max_cost","low");
  assert.ok(button(form,"核对并重试").disabled);
  queue={tasks:[taskSummary(original)]};
  await click(button(form,"只查原计划"));
  assert.equal(s.ui.selectedTaskId,"original");
  assert.equal(composeForm(s).elements.namedItem("title").value,"查回后保留");
  assert.ok(button(form,"生成待确认计划"));
  await s.ui.openTask("original");
  assert.deepEqual(mutations(s).map(call=>call.path),[PREVIEW,"/api/v4/tasks"]);
});

test("a live projected step reads progress from its own summary, with no eager timeline page",async()=>{
  const full=deliveryTask("running"),summary=taskSummary(full);
  summary.steps[0].progress_text="已完成本轮采集";
  const s=setup({task:full,respond:path=>path===SUMMARY?{tasks:[summary]}:undefined});
  await s.ui.loadTasks();await s.ui.openTask(full.id);
  assert.match(taskDetail(s).textContent,/已完成本轮采集/);
  assert.equal(s.calls.some(call=>call.path.includes("/events")),false);
  summary.steps[0].attempt.id="another";await s.ui.loadTasks(true);
  assert.doesNotMatch(taskDetail(s).textContent,/已完成本轮采集/);
});

const seatAgents=()=>[
  ...agentsFixture().map(agent=>({...agent,generation:2})),
  {id:"final",name:"汇总助手",kind:"muse",generation:2,owner_id:"alice",state:"active"},
];
const swarmForm=async options=>prepareAssignment({kind:"swarm",agents:seatAgents(),...options});
const control=(form,name)=>form.elements.namedItem(name);
const previewForm=form=>click(control(form,"preview"));

test("Swarm previews send seat choices alone, then submit independent work and all accepted inputs to synthesis",async()=>{
  const s=await swarmForm(),form=composeForm(s);
  assert.notEqual(control(form,"route_member_1").value,control(form,"route_member_2").value);
  change(form,"seat_member_2","muse-a");change(form,"role_member_2","review");change(form,"seat_synthesis","final");
  edit(form,"route_member_1","核实样本");edit(form,"route_member_2","独立质疑");edit(form,"route_synthesis","只汇总已通过的内容");
  assert.deepEqual(mutations(s),[]);
  await previewForm(form);
  const policy={task_kind:"swarm",max_cost:"any",visibility:"private",require_recent:false,seats:[
    {id:"member_1",role:"general",agent_id:"auto"},{id:"member_2",role:"review",agent_id:"muse-a"},{id:"synthesis",role:"synthesis",agent_id:"final"}]};
  assert.deepEqual(mutations(s),[{path:PREVIEW,method:"POST",body:policy}]);
  assert.match(form.textContent,/未声明专长/);assert.match(form.textContent,/已指定/);
  edit(form,"route_member_2","复核所有疑点");await submit(form);
  const [,write]=mutations(s);
  assert.equal(write.path,ROUTED);
  assert.ok(composeForm(s)!==form);
  assert.deepEqual(write.body.routing,{...policy,preview_id:"b".repeat(64)});
  assert.deepEqual(write.body.steps.map(step=>[step.id,step.agent_id,step.depends_on,step.required]),[
    ["member_1","match-member_1",[],true],["member_2","muse-a",[],true],["synthesis","final",["member_1","member_2"],true],
  ]);
  assert.deepEqual(write.body.steps.map(step=>step.prompt.split("\n").at(-1)),["核实样本","复核所有疑点","只汇总已通过的内容"]);
  assert.equal(mutations(s).length,2);
});

test("two to five parallel seats keep their own instructions when renumbered, including a temporarily omitted synthesizer",async()=>{
  const s=await swarmForm(),form=composeForm(s);
  assert.equal(control(form,"remove_member_1"),null);
  for(let i=0;i<3;i++)await click(control(form,"add_member"));
  assert.equal(control(form,"add_member").disabled,true);
  assert.equal(new Set([1,2,3,4,5].map(i=>control(form,`route_member_${i}`).value)).size,5);
  await previewForm(form);
  assert.equal(mutations(s)[0].body.seats.length,6);
  change(form,"seat_member_3","grok-a");change(form,"role_member_3","research");
  edit(form,"route_member_3","独有稿件");edit(form,"route_synthesis","汇总草稿");
  assert.equal(button(form,"生成待确认计划").disabled,true);
  await click(control(form,"remove_member_2"));
  assert.deepEqual(["seat_member_2","role_member_2","route_member_2"].map(key=>control(form,key).value),["grok-a","research","独有稿件"]);
  change(form,"self_synthesis",true);assert.equal(control(form,"seat_synthesis"),null);
  change(form,"self_synthesis",false);assert.equal(control(form,"route_synthesis").value,"汇总草稿");
  change(form,"self_synthesis",true);
  await previewForm(form);await submit(form);
  const write=mutations(s).at(-1).body;
  assert.deepEqual(write.routing.seats.map(seat=>seat.id),["member_1","member_2","member_3","member_4"]);
  assert.ok(write.steps.every(step=>step.depends_on.length===0));
});

test("single uses an explicit connection, disambiguates duplicate names and never offers an offline or revoked choice",async()=>{
  const agents=seatAgents();
  agents[0].name=agents[1].name="同名";agents[2].availability="offline";
  agents.push({...agents[2],id:"old",state:"revoked",availability:"online"});
  const s=await prepareAssignment({kind:"single",agents}),form=composeForm(s);
  const options=find(control(form,"seat_single"),"option");
  assert.deepEqual(options.map(item=>item.value),["","grok-a","muse-a"]);
  assert.ok(options[1].textContent.includes("grok-a"));assert.ok(options[2].textContent.includes("muse-a"));
  await previewForm(form);await submit(form);assert.deepEqual(mutations(s),[]);
  change(form,"seat_single","grok-a");change(form,"role_single","research");
  await previewForm(form);await submit(form);
  assert.deepEqual(mutations(s)[0].body.seats,[{id:"single",role:"research",agent_id:"grok-a"}]);
  const write=mutations(s).at(-1).body;
  assert.equal(write.steps.length,1);assert.equal(write.steps[0].id,"single");
  assert.deepEqual(write.steps[0].depends_on,[]);
});

test("each built-in workflow accepts a pinned seat without changing its original roles or edges",async()=>{
  for(const kind of ["research_synthesis_verify","research_synthesis_review","independent_review"]){
    const s=await prepareAssignment({kind,agents:seatAgents()}),form=composeForm(s);
    const roles=kind==="independent_review"?["draft","review"]:kind.split("_");
    change(form,`seat_${roles[1]}`,"muse-a");
    await previewForm(form);await submit(form);
    assert.equal(mutations(s)[1].path,ROUTED);
    assert.deepEqual(mutations(s)[0].body.seats,roles.map((id,i)=>({id,role:id,agent_id:i===1?"muse-a":"auto"})));
    assert.deepEqual(mutations(s)[1].body.steps.map(x=>x.depends_on),roles.map((_,i)=>i?[roles[i-1]]:[]));
  }
});

test("duplicate pins, changed assignments, mismatched generations and widened dependencies never produce a task",async()=>{
  for(const mutate of [
    route=>route.steps[0].agent_id="alternate",route=>route.steps[0].pinned=false,
    route=>route.steps[0].agent_generation=12,route=>route.seats[0].agent_id="auto",
    route=>route.steps[1].depends_on=["member_1"],route=>route.steps[2].depends_on=["member_2"],
    route=>route.steps[1].role="coding",route=>delete route.seats,
  ]){
    const s=await swarmForm({respond:(path,options)=>{
      if(path===PREVIEW){const routing=routePreview(options.body);mutate(routing);return {routing};}
    }});
    const form=composeForm(s);
    change(form,"seat_member_1","muse-a");change(form,"seat_member_2","muse-a");
    await previewForm(form);assert.deepEqual(mutations(s),[]);assert.match(form.textContent,/不同的连接/);
    change(form,"seat_member_2","auto");await previewForm(form);await submit(form);
    assert.equal(mutations(s).length,1);assert.equal(button(form,"生成待确认计划").disabled,true);
  }
});

test("a missing routed endpoint preserves the draft, invalidates the preview and never falls back to ordinary creation",async()=>{
  for(const status of [404,405])for(const kind of ["single","swarm","independent_review"]){
    const s=await swarmForm({kind,respond:path=>{
      if(path===ROUTED)throw Object.assign(new Error("unsupported"),{status});
    }});
    const form=composeForm(s);
    change(form,kind==="single"?"seat_single":kind==="swarm"?"seat_member_1":"seat_review","muse-a");
    await previewForm(form);await submit(form);await submit(form);
    assert.deepEqual(mutations(s).map(call=>call.path),[PREVIEW,ROUTED]);
    assert.match(form.textContent,/刷新后核对/);
    assert.equal(control(form,"prompt").value.trim(),"仅使用合成样本");
    assert.equal(button(form,"生成待确认计划").disabled,true);
  }
});

test("a matching request id cannot bless a downgraded or altered team, including on recovery",async()=>{
  for(const mutate of [
    task=>delete task.swarm,task=>task.steps[1].agent_generation++,task=>task.steps[1].agent_id="other",
    task=>task.steps[2].depends_on.pop(),task=>task.swarm.members[0].pinned=false,
    task=>task.swarm.members[1].role="verify",task=>task.visibility="space",
  ]){
    let saved, listed;
    const s=await swarmForm({respond:(path,options)=>{
      if(path===ROUTED){saved=assignmentReceipt(options.body);listed=structuredClone(saved);mutate(listed);return {task:listed};}
      if(path===SUMMARY && saved)return {tasks:listed?[taskSummary(listed)]:[]};
    }});
    const form=composeForm(s);change(form,"seat_member_1","muse-a");await previewForm(form);await submit(form);
    assert.match(s.notices.at(-1)[0],/回执与预览/);assert.equal(control(form,"lookup").hidden,false);
    await click(control(form,"lookup"));assert.match(s.notices.at(-1)[0],/回执与预览/);
    listed=null;await submit(form);assert.equal(composeForm(s),form);
    listed=saved;await click(control(form,"lookup"));
    assert.notEqual(composeForm(s),form);
    assert.deepEqual(mutations(s).map(call=>call.path),[PREVIEW,ROUTED]);
  }
});

const seatButton=(root,id)=>find(root,"button").find(el=>el.dataset.stepId===id);
const teamAgents=()=>["agent-1","agent-2","final"].map((id,i)=>({...seatAgents()[i],id}));
async function openSwarm(task=swarmTask(),extra={}) {
  const s=setup({task,agents:teamAgents(),...extra});
  await s.ui.loadTasks();await s.ui.openTask(task.id);
  return s;
}

test("team progress links to the actual receipt without taking a decision, and owner review is separate from parallel work",async()=>{
  for(const self of [false,true]){
    const s=await openSwarm(swarmTask({self})),root=taskDetail(s);
    const first=seatButton(root,"member_1");
    assert.match(root.textContent,/成功回报 1\/2 · 已验收 0\/2/);
    assert.match(first.textContent,/下一步 · 去验收/);assert.match(seatButton(root,"member_2").textContent,/执行中/);
    if(self)assert.equal(seatButton(root,"synthesis"),undefined);
    else assert.match(seatButton(root,"synthesis").textContent,/等待成员成果验收/);
    await click(first);
    assert.equal(s.document.activeElement.tagName,"SUMMARY");
    assert.match(s.document.activeElement.parentElement.className,/or-evidence/);
    assert.equal(s.document.activeElement.parentElement.open,true);
    await click(seatButton(root,"member_2"));assert.match(s.document.activeElement.textContent,/独立检查/);
    assert.deepEqual(mutations(s),[]);
  }
});

test("busy synthesis waits for capacity while a failed member holds new pickups and cannot be accepted",async()=>{
  const busy=swarmTask({phase:"synthesis"});
  Object.assign(busy.swarm,{synthesis_unlocked:true,synthesis_ready:false,blocking_step_ids:[],blocked_reason:"agent_busy"});
  Object.assign(busy.delivery,{stage:"unclaimed",next_action:"wait",needs_you:false});
  busy.steps.at(-1).delivery_stage="unclaimed";
  const s=await openSwarm(busy);
  assert.match(seatButton(taskDetail(s),"synthesis").textContent,/等待助手空闲/);
  assert.doesNotMatch(taskDetail(s).textContent,/可领取汇总任务/);
  const task=swarmTask({phase:"blocked"});
  Object.assign(task.swarm,{blocked_reason:"member_failed",received_step_ids:[]});
  task.delivery.evidence[0].outcome=task.steps[0].attempt.result.outcome="failed";
  task.steps[1].delivery_stage="blocked";
  const failed=await openSwarm(task),root=taskDetail(failed);
  assert.match(root.textContent,/已暂停领取新任务/);
  assert.match(seatButton(root,"member_2").textContent,/等待处理失败结果/);
  assert.match(seatButton(root,"member_1").textContent,/处理失败结果/);
  assert.equal(button(root,"验收通过"),undefined);
  assert.deepEqual(mutations(failed),[]);
});

test("a damaged projection keeps evidence, hides team shortcuts and cannot be approved",async()=>{
  for(const phase of ["parallel","awaiting_approval"])for(const broken of [
    task=>task.swarm.members=[],task=>task.swarm.blocked_reason="incomplete_plan",
    task=>task.swarm.members[0].agent_id="other",task=>task.steps.at(-1).depends_on=["member_2"],
  ]){
    const task=swarmTask({phase});broken(task);
    const s=await openSwarm(task),root=taskDetail(s);
    assert.equal(button(root,"复用阵容"),undefined);
    assert.equal(seatButton(root,"member_1"),undefined);
    assert.equal(button(root,"批准并派发"),undefined);
    if(phase==="parallel")assert.match(root.textContent,/已按来源整理样本/);
    assert.deepEqual(mutations(s),[]);
  }
});

test("reusing a team starts a private, unpreviewed draft with former recipients pinned and no copied content",async()=>{
  for(const self of [false,true]){
    const task=swarmTask({self,visibility:"space",title:"不要复制",request_id:"original-id"});
    const s=await openSwarm(task);
    await click(button(taskDetail(s),"复用阵容"));
    const form=composeForm(s);
    assert.equal(control(form,"task_kind").value,"swarm");
    for(const name of ["title","prompt","acceptance"])assert.equal(control(form,name).value,"");
    assert.equal(control(form,"space_visibility").checked,false);assert.equal(control(form,"max_cost").value,"any");
    assert.equal(control(form,"require_recent").checked,false);assert.equal(control(form,"self_synthesis").checked,self);
    assert.equal(control(form,"seat_member_1").value,"agent-1");assert.equal(control(form,"seat_member_2").value,"agent-2");
    assert.equal(control(form,"role_member_1").value,"research");assert.equal(control(form,"seat_synthesis")?.value,self?undefined:"final");
    assert.ok(!form.dataset.requestId);
    assert.doesNotMatch(form.elements.map(el=>el.value).join("\n"),/不要复制|原始任务|原始验收标准|original-id/);
    assert.equal(button(form,"生成待确认计划").disabled,true);assert.deepEqual(mutations(s),[]);
  }
});

test("team reuse respects the actor, space, permission, existing draft and missing connections",async()=>{
  for(const [task,role] of [[swarmTask(),"viewer"],[swarmTask({actor_id:"bob"}),"member"],[swarmTask({space_id:"other"}),"owner"],[swarmTask({can_manage:false}),"member"]]){
    const s=await openSwarm(task,{role});assert.equal(button(taskDetail(s),"复用阵容"),undefined);
    if(role==="viewer")assert.doesNotMatch(seatButton(taskDetail(s),"member_1").textContent,/去验收/);
  }
  const s=await openSwarm(swarmTask(),{confirm:false});
  const current=composeForm(s);edit(current,"prompt","原草稿");
  await click(button(taskDetail(s),"复用阵容"));
  assert.equal(composeForm(s),current);assert.equal(control(current,"prompt").value,"原草稿");
  const missing=await openSwarm(swarmTask(),{agents:teamAgents().slice(1)});
  await click(button(taskDetail(missing),"复用阵容"));
  const form=composeForm(missing);
  assert.equal(control(form,"seat_member_1").getAttribute("aria-invalid"),"true");
  assert.equal(control(form,"preview").disabled,true);await previewForm(form);assert.deepEqual(mutations(missing),[]);
  change(form,"seat_member_1","auto");assert.equal(control(form,"preview").disabled,false);
});

function chatDraft({text="给我核对一组样本",files=0,confirm=true,respond,language="zh-CN"}={}){
  const s=setup({documentExtras:{defaultView:{navigator:{language}}}});
  const doc=s.document;doc.body=doc.createElement("body");
  const context={...s.context.me,space_id:s.context.space},input={text,files},created=[],notices=[],calls=[];
  const api=async(path,options={})=>{
    const body=options.json;calls.push({path,method:options.method||"GET",body});
    const response=respond?.(path,body);if(response!==undefined)return await response;
    if(path==="/api/v4/agents")return {agents:teamAgents()};
    if(path==="/api/v3/members")return {members:[]};
    if(path===PREVIEW)return {routing:routePreview(body)};
    if(path===ROUTED)return {task:assignmentReceipt(body)};
    throw Error("Unexpected request");
  };
  const view=createChatAssignments({document:doc,api,read:()=>input,randomUUID:()=>"chat-request",confirm:()=>confirm,
    onCreated:(task,details)=>created.push({task,details}),onNotice:msg=>notices.push(msg)});
  const start=kind=>click(find(view.element,"button").find(el=>el.name===kind));
  const dialog=()=>find(doc.body,"dialog")[0],form=()=>find(doc.body,"form")[0];
  return {view,doc,context,input,created,notices,calls,start,dialog,form};
}

test("chat assignment takes text only, guards against accidental submission and requires a second approval",async()=>{
  const s=chatDraft({files:1});
  assert.equal(s.view.element.hidden,true);await s.start("single");assert.equal(s.dialog(),undefined);
  s.view.setContext(s.context);s.input.busy=true;await s.start("swarm");assert.equal(s.dialog(),undefined);
  s.input.busy=false;await s.start("swarm");
  const form=s.form();
  assert.ok(s.dialog().open);assert.match(s.dialog().textContent,/只带入文字/);
  assert.equal(control(form,"prompt").value,s.input.text);
  edit(form,"route_member_2","独立复查");change(form,"seat_member_2","agent-2");
  assert.equal(s.view.hasDraft(),true);s.dialog().close();assert.equal(s.doc.activeElement.name,"swarm");
  s.input.text="另一份对话";await s.start("single");assert.equal(control(form,"task_kind").value,"single");
  change(form,"task_kind","swarm");assert.equal(control(form,"route_member_2").value,"独立复查");
  assert.equal(control(form,"seat_member_2").value,"agent-2");
  await previewForm(form);assert.doesNotMatch(JSON.stringify(s.calls),/给我核对|独立复查|另一份对话/);
  await submit(form);
  assert.equal(s.created.length,1);assert.equal(s.created[0].details.source,"给我核对一组样本");
  assert.equal(s.created[0].task.state,"planned");assert.equal(s.view.hasDraft(),false);assert.equal(s.dialog().open,false);
  assert.deepEqual(mutations(s).map(c=>c.path),[PREVIEW,ROUTED]);
});

test("single and shared brief labels follow the current mode without replacing draft text",async()=>{
  for(const [language,solo,shared] of [
    ["zh-CN","任务目标与资料","发给每位助手的目标与资料"],
    ["zh-TW","任務目標與資料","傳給每位助手的目標與資料"],
    ["en","Task goal and context","Brief shared with each assistant"],
    ["ja","タスクの目標と資料","各担当に渡す目標と資料"],
  ]){
    const s=chatDraft({language});s.view.setContext(s.context);await s.start("single");
    const form=s.form(),prompt=control(form,"prompt");
    for(const kind of ["single","swarm","independent_review","single","manual"]){
      if(control(form,"task_kind").value!==kind)change(form,"task_kind",kind);
      assert.equal(prompt.parentElement.textContent,kind==="single"?solo:shared);
      assert.equal(prompt.value,s.input.text);
    }
    assert.deepEqual(mutations(s),[]);
  }
});

test("member buttons locate secondary questions and eligible wake checks independently of a pending result",async()=>{
  const task=swarmTask(),second=task.steps[1];
  second.delivery_stage=second.state=second.attempt.state="waiting_input";
  const ask={step_id:second.id,attempt_id:second.attempt.id,id:"follow-up",text:"请指定样本",state:"open",can_answer:true,choices:[]};
  task.questions.push(ask);
  Object.assign(task.swarm.members[1],{next_action:"answer",stage:"waiting_input",question_ids:[ask.id]});
  const s=await openSwarm(task);await click(seatButton(taskDetail(s),second.id));
  assert.equal(s.document.activeElement.className,"task-question");
  assert.match(s.document.activeElement.textContent,/独立检查.*请指定样本/);assert.deepEqual(mutations(s),[]);
  const failed=swarmTask({phase:"blocked"});
  failed.swarm.blocked_reason="member_failed";failed.delivery.evidence[0].outcome=failed.steps[0].attempt.result.outcome="failed";
  Object.assign(failed.steps[1],{state:"queued",attempt:null,current_attempt:null,delivery_stage:"blocked"});
  Object.assign(failed.swarm.members[1],{next_action:"verify_wake",waiting_for:"verification",stage:"blocked"});
  failed.wakes.push({id:"pending",step_id:"member_2",agent_id:"agent-2",state:"sent",claimed_at:null,can_confirm_stopped:true});
  const w=await openSwarm(failed),wake=seatButton(taskDetail(w),"member_2");
  assert.match(wake.textContent,/核查触发/);await click(wake);
  assert.equal(w.document.activeElement.textContent,"确认触发已结束");
  assert.equal(w.document.activeElement.parentElement.open,true);assert.deepEqual(mutations(w),[]);
  const v=await openSwarm(failed,{role:"viewer"});
  assert.doesNotMatch(seatButton(taskDetail(v),"member_2").textContent,/核查触发/);
  assert.deepEqual(mutations(v),[]);
});

test("ambiguous connection labels survive case, whitespace, invisible formatting and NFC normalization",async()=>{
  for(const [first,second] of [["M\u200Buse","  MUSE  "],["E\u0301quipe","équipe"],["样本\n 核验","样本 核验"]]){
    const agents=seatAgents();agents[0].name=first;agents[1].name=second;
    const s=await prepareAssignment({kind:"single",agents}),form=composeForm(s);
    const select=control(form,"seat_single");change(form,"seat_single","muse-a");
    assert.ok(find(select,"option").find(option=>option.value==="muse-a").textContent.includes("muse-a"));
    const id=select.getAttribute("aria-describedby");
    const label=elements(form).find(node=>node.id===id);
    assert.equal(label.hidden,false);assert.equal(label.textContent,"muse-a");
    await previewForm(form);
    assert.match(elements(form).find(item=>item.className==="or-route-steps").textContent,/muse-a/);
    change(form,"seat_single","final");assert.equal(label.hidden,true);
  }
});

test("chat never consumes an original message when the brief changes, and carries an empty draft forward safely",async()=>{
  const s=chatDraft({text:""});s.view.setContext(s.context);
  await s.start("swarm");s.dialog().close();s.input.text="准备保留的原文";await s.start("single");
  const form=s.form();assert.equal(control(form,"prompt").value,s.input.text);
  edit(form,"prompt","单独分配的新任务");change(form,"seat_single","agent-1");
  await previewForm(form);await submit(form);
  assert.equal(s.created[0].details.source,"");assert.equal(s.created[0].task.steps[0].prompt,"单独分配的新任务");
  const long=chatDraft({text:"a".repeat(12001)});long.view.setContext(long.context);await long.start("single");
  assert.equal(long.dialog(),undefined);assert.ok(long.notices.length);assert.deepEqual(long.calls,[]);
});

test("a pinned recipient cannot be silently substituted on refresh and renaming a team cannot open another user's draft",async()=>{
  const s=await swarmForm();let form=composeForm(s);
  change(form,"seat_member_2","muse-a");edit(form,"route_member_2","保留编辑内容");await previewForm(form);
  s.agents[1].availability="offline";await s.ui.loadTasks();form=composeForm(s);
  assert.equal(control(form,"seat_member_2").value,"muse-a");
  assert.equal(control(form,"seat_member_2").getAttribute("aria-invalid"),"true");
  assert.equal(control(form,"route_member_2").value,"保留编辑内容");
  assert.equal(control(form,"preview").disabled,true);
  assert.equal(button(form,"生成待确认计划").disabled,true);
  await submit(form);assert.deepEqual(mutations(s).map(c=>c.path),[PREVIEW]);
  const c=chatDraft();c.context.principal.authz_version=1;c.view.setContext(c.context);
  await c.start("swarm");c.view.account({...c.context,principal:{id:"alice",authz_version:2}});
  assert.equal(c.form(),undefined);assert.equal(c.view.element.hidden,true);
});

test("every existing locale has named seats, handoff, review and reuse controls",async()=>{
  for(const [language,fresh,add,preview,reuse] of [
    ["zh-TW","指定助手","新增成員","預覽分工","沿用陣容"],
    ["ja","担当を指定","メンバーを追加","分担を確認","編成を再利用"],
    ["en","Choose assistant","Add member","Preview assignments","Reuse team"]]){
    const c=chatDraft({language});c.view.setContext(c.context);await c.start("swarm");
    const form=c.form();
    assert.equal(find(c.view.element,"button")[0].textContent,fresh);
    assert.equal(control(form,"add_member").textContent,add);
    assert.equal(control(form,"preview").textContent,preview);
    for(const field of ["seat_member_1","role_member_2","route_member_1","seat_synthesis","route_synthesis"]){
      const label=control(form,field).getAttribute("aria-label");assert.ok(label && label.trim().length>3);
    }
    const s=await openSwarm(swarmTask(),{documentExtras:{defaultView:{navigator:{language}}}});
    assert.ok(button(taskDetail(s),reuse));
  }
});

test("chat assignment clears on role, principal and space changes, including late agent reads",async()=>{
  for(const change of [{role:"viewer"},{space_id:"different"},{principal:{id:"bob"}}]){
    const s=chatDraft();s.view.setContext(s.context);await s.start("swarm");const old=s.form();
    s.view.account({...s.context,...change});
    assert.equal(s.view.element.hidden,true);assert.equal(s.dialog().open,false);assert.equal(s.form(),undefined);
    await previewForm(old);await submit(old);assert.deepEqual(mutations(s),[]);
    s.view.destroy();assert.equal(s.dialog(),undefined);
  }
  let release;
  const s=chatDraft({respond:path=>path==="/api/v4/agents"?new Promise(resolve=>{release=resolve;}):undefined});
  s.view.setContext(s.context);const pending=s.start("single");s.view.setContext(null);release({agents:teamAgents()});await pending;
  assert.equal(s.dialog().open,false);assert.equal(s.form(),undefined);
});

test("chat recovery never replaces an unconfirmed proposal, even if another team or mode is selected",async()=>{
  let saved;
  const s=chatDraft({respond:(path,body)=>{
    if(path===ROUTED){saved=assignmentReceipt(body);throw new TypeError("lost");}
    if(path===SUMMARY)return {tasks:[taskSummary(saved)]};
  }});
  s.view.setContext(s.context);await s.start("swarm");const form=s.form();
  await previewForm(form);await submit(form);s.dialog().close();
  await s.view.reuse(swarmTask(),s.view.element);assert.equal(s.form(),form);assert.equal(control(form,"lookup").hidden,false);
  await click(control(s.dialog(),"discard_draft"));assert.ok(s.dialog().open);assert.equal(s.view.hasDraft(),true);
  s.dialog().close();await s.start("single");assert.equal(control(s.form(),"task_kind").value,"swarm");
  await click(control(s.form(),"lookup"));
  assert.equal(s.created[0].details.found,true);assert.equal(s.created[0].details.source,s.input.text);
  assert.deepEqual(mutations(s).map(c=>c.path),[PREVIEW,ROUTED]);
});

const searchField=root=>find(root,"input").find(el=>el.type==="search");
function typeSearch(el,value) {
  el.value=value;el.listeners.get("input")({target:el});
}
function press(el,key,extra={}) {
  const event={key,preventDefault(){this.defaultPrevented=true;},stopPropagation(){this.stopped=true;},...extra};
  el.listeners.get("keydown")(event);return event;
}

test("task search keeps its field and focused row through refresh, with no request for a search term",async()=>{
  let tasks=[deliveryTask("running",{title:"季度数据"}),deliveryTask("waiting_input",{title:"补充季度材料"}),deliveryTask("succeeded",{title:"完成项目"})];
  const s=setup({respond:path=>path===SUMMARY?{tasks}:undefined});
  assert.equal(s.ui.focusSearch("tasks"),false);
  await s.ui.loadTasks();
  const list=s.get("collaboration-list"),filter=s.get("thread-filter"),search=searchField(filter);
  const count=s.calls.length;
  assert.equal(s.ui.focusSearch("tasks"),true);assert.equal(s.document.activeElement,search);
  typeSearch(search,"季度　ＭＵＳＥ");assert.deepEqual(titles(list),["补充季度材料","季度数据"]);
  assert.equal(press(search,"Enter",{isComposing:true}).defaultPrevented,undefined);
  press(search,"ArrowDown");assert.equal(s.document.activeElement,row(list,"补充季度材料"));
  press(s.document.activeElement,"ArrowDown");assert.equal(s.document.activeElement,row(list,"季度数据"));
  assert.equal(s.calls.length,count);
  tasks=[...tasks].reverse();await s.ui.loadTasks();
  assert.equal(s.document.activeElement,row(list,"季度数据"));assert.equal(searchField(filter),search);
  typeSearch(search,"按来源整理样本");assert.deepEqual(titles(list),[],"do not search prompts or results even with a legacy full list");
  assert.match(list.textContent,/没有匹配项/);
  const event=press(search,"Escape");assert.ok(event.defaultPrevented && event.stopped);
  assert.equal(titles(list).length,3);assert.deepEqual(mutations(s),[]);
  typeSearch(search,"某个检索词");s.ui.clear();await s.ui.loadTasks();
  assert.equal(searchField(filter).value,"");assert.doesNotMatch(JSON.stringify(s.calls),/某个检索词/);
});

test("directory lookup is local, correctly handles repeated names and hands off only the chosen connection",async()=>{
  const agents=seatAgents();agents[0].name=agents[1].name="检查组";agents[2].availability="offline";
  const s=setup({agents,onOpenTasks:()=>s.ui.loadTasks()});
  await s.ui.loadAgents();
  const list=s.get("agents-list"),search=searchField(list);
  assert.equal(s.ui.focusSearch("agents"),true);
  typeSearch(search,"检查组 muse-a");
  const visible=()=>find(list,"article").filter(item=>!item.hidden);
  assert.equal(visible().length,1);assert.match(visible()[0].textContent,/muse-a/);
  await s.ui.loadAgents();assert.equal(visible().length,1);assert.equal(searchField(list),search);
  typeSearch(search,"final");
  assert.equal(button(visible()[0],"交办").disabled,true);assert.match(visible()[0].textContent,/执行端离线/);
  typeSearch(search,"muse-a");await click(button(visible()[0],"交办"));
  const form=composeForm(s);
  assert.equal(control(form,"task_kind").value,"single");assert.equal(control(form,"seat_single").value,"muse-a");
  assert.equal(s.document.activeElement,control(form,"prompt"));assert.ok(s.get("collaboration-compose").open);
  assert.deepEqual(mutations(s),[]);
  const viewer=setup({role:"viewer",onOpenTasks:()=>assert.fail("a viewer cannot assign")});
  await viewer.ui.loadAgents();assert.equal(button(viewer.get("agents-list"),"交办"),undefined);
  assert.equal(await viewer.ui.openComposer("single"),false);
});

test("direct assignment refuses revoked, stale or transferred recipients and never replaces a draft on cancel",async()=>{
  for(const change of [{state:"revoked"},{generation:3},{owner_id:"bob"},{availability:"offline"}]) {
    const agents=seatAgents();
    const s=setup({agents,onOpenTasks:async()=>{agents[0]={...agents[0],...change};await s.ui.loadTasks();}});
    await s.ui.loadAgents();await click(button(s.get("agents-list"),"交办"));
    assert.ok(s.notices.at(-1)[1]);assert.equal(s.get("collaboration-compose").open,undefined);
    assert.equal(control(composeForm(s),"seat_single"),null);assert.deepEqual(mutations(s),[]);
  }
  const s=setup({agents:seatAgents(),confirm:false,onOpenTasks:()=>s.ui.loadTasks()});
  await s.ui.loadTasks();await s.ui.openComposer("swarm");const form=composeForm(s);
  edit(form,"prompt","保留这份草稿");await s.ui.loadAgents();await click(button(s.get("agents-list"),"交办"));
  assert.equal(composeForm(s),form);assert.equal(control(form,"task_kind").value,"swarm");
  assert.equal(control(form,"prompt").value,"保留这份草稿");assert.deepEqual(mutations(s),[]);
});

test("the goal drives a default name while a chosen title survives refresh and hides no scope change",async()=>{
  const agents=seatAgents();
  const s=setup({agents,respond:(path,request)=>path===PREVIEW?{routing:routePreview(request.body)}:undefined});
  await s.ui.loadTasks();await s.ui.openComposer("single");
  let form=composeForm(s);
  edit(form,"prompt","  交付进度表  \n按周排列");assert.equal(control(form,"title").value,"交付进度表");
  edit(form,"title","本周进度");edit(form,"prompt","完全不同的目标");
  change(form,"space_visibility",true);change(form,"timeout_s","21600");change(form,"max_cost","low");
  assert.match(part(form,"or-setting-value")[0].textContent,/项目.*6.*低/);
  assert.equal(button(form,"生成待确认计划").hidden,true);
  agents[0].generation++;await s.ui.loadTasks();form=composeForm(s);edit(form,"prompt","整理合同目录");
  assert.equal(control(form,"title").value,"本周进度");
  change(form,"seat_single","muse-a");await previewForm(form);
  assert.equal(button(form,"生成待确认计划").hidden,false);await submit(form);
  assert.equal(mutations(s).at(-1).body.title,"本周进度");
  assert.equal(mutations(s).at(-1).body.visibility,"space");
});

test("the seat finder explains unavailable connections and keeps the picker separate from the plan",async()=>{
  const agents=seatAgents();agents[0].name=agents[1].name="核查";
  agents.push({...agents[0],id:"offline",availability:"offline"},{...agents[1],id:"retired",state:"revoked"});
  const s=await swarmForm({agents}),form=composeForm(s);
  change(form,"seat_member_1","grok-a");await previewForm(form);
  const trigger=control(form,"pick_member_2");await click(trigger);
  const panel=part(form,"or-picker").find(item=>!item.hidden);
  const search=searchField(panel),option=id=>find(panel,"button").find(item=>item.value===id);
  assert.equal(s.document.activeElement,search);assert.equal(trigger.getAttribute("aria-expanded"),"true");
  for(const [id,why] of [["grok-a","已在其他席位"],["offline","执行端离线"],["retired","授权已撤销"]]) {
    assert.ok(option(id).disabled);assert.ok(option(id).textContent.includes(why));
  }
  typeSearch(search,"核查 muse-a");assert.ok(option("muse-a"));assert.equal(option("grok-a"),undefined);
  assert.equal(press(search,"Enter").defaultPrevented,true);assert.equal(s.document.activeElement,option("muse-a"));
  assert.equal(button(form,"生成待确认计划").disabled,false,"searching alone does not change a preview");
  press(search,"Escape");assert.equal(search.value,"");assert.equal(panel.hidden,false);
  press(search,"Escape");assert.equal(s.document.activeElement,trigger);assert.equal(panel.hidden,true);
  await click(trigger);await click(option("muse-a"));
  assert.equal(control(form,"seat_member_2").value,"muse-a");assert.equal(s.document.activeElement,control(form,"seat_member_2"));
  assert.equal(button(form,"生成待确认计划").disabled,true);assert.deepEqual(mutations(s).map(c=>c.path),[PREVIEW]);
  await previewForm(form);assert.equal(mutations(s).at(-1).body.seats[1].agent_id,"muse-a");
  assert.equal(part(form,"or-instruction").length,3);
});

test("an answer follows the original question and attempt when switching queue rows, even with identical question IDs",async()=>{
  const tasks=["first","second"].map(id=>deliveryTask("waiting_input",{id,title:id}));
  const s=setup({confirm:false,respond:path=>path===SUMMARY ? {tasks:tasks.map(taskSummary)}
    : {task:structuredClone(tasks.find(task=>path.endsWith("/"+task.id)) || tasks[0])}});
  const form=()=>button(taskDetail(s),"发送补充回答").closest("form");
  await s.ui.loadTasks();await s.ui.openTask("first");
  const earlier=form();edit(earlier,"answer","第一份");
  assert.equal(await s.ui.openTask("second"),true);assert.equal(control(form(),"answer").value,"");
  edit(form(),"answer","第二份");
  await submit(earlier);assert.deepEqual(mutations(s),[]);
  await s.ui.openTask("first");assert.equal(control(form(),"answer").value,"第一份");
  await s.ui.openTask("second");assert.equal(control(form(),"answer").value,"第二份");
  await submit(form());assert.deepEqual(mutations(s).map(item=>[item.path,item.body.answer]),[["/api/v4/tasks/second/questions/qa/answer","第二份"]]);
  assert.equal(control(form(),"answer").value,"");
  await s.ui.openTask("first");assert.equal(control(form(),"answer").value,"第一份");
});

test("a stale answer never crosses a new execution, authorization, question, revision or principal",async()=>{
  for(const transition of ["generation","agent","revision","question","revoked","principal","plan","attempt"]) {
    const task=deliveryTask("waiting_input");
    const s=setup({respond:path=>path===SUMMARY ? {tasks:[taskSummary(task)]} : path.endsWith("/waiting_input") ? {task:structuredClone(task)} : undefined});
    await s.ui.loadTasks();await s.ui.openTask(task.id);
    const old=button(taskDetail(s),"发送补充回答").closest("form");
    edit(old,"answer","上次的草稿");
    const step=task.steps[0];
    if(transition==="generation")step.attempt.generation=++step.generation;
    if(transition==="agent")step.attempt.agent_generation=++step.agent_generation;
    if(transition==="revision")task.revision++;
    if(transition==="plan")task.plan_hash="another-plan";
    if(transition==="attempt")step.attempt.id=step.current_attempt=task.questions[0].attempt_id="another-run";
    if(transition==="principal"){s.context.epoch++;s.ui.clear();}
    if(transition==="question"){task.questions[0].text="新问题";await click(button(taskDetail(s),"返回列表"));}
    if(transition==="revoked"){
      task.questions[0].can_answer=false;await s.ui.loadTasks();
      assert.equal(button(taskDetail(s),"发送补充回答"),undefined);
      task.questions[0].can_answer=true;
    }
    await s.ui.loadTasks();
    if(!s.ui.selectedTaskId)await s.ui.openTask(task.id);
    const fresh=button(taskDetail(s),"发送补充回答").closest("form");
    assert.equal(control(fresh,"answer").value,"",transition);
    await submit(old);assert.deepEqual(mutations(s),[],transition);
  }
});

test("formatted evidence uses safe markup and preserves the exact full report for verification and copy",async()=>{
  const task=deliveryTask("awaiting_acceptance"),copied=[];
  const source="**12 处引用**\n\n<img src=x onerror=attack()>\n\n"+"核查内容".repeat(200)+"末尾证据";
  task.steps[0].attempt.result.text=source;
  const s=setup({task,documentExtras:{defaultView:{navigator:{clipboard:{writeText:text=>copied.push(text)}}}}});
  s.document.body=s.document.createElement("body");
  await s.ui.loadTasks();await s.ui.openTask(task.id);
  const root=taskDetail(s),body=part(root,"or-result or-prose")[0];
  assert.match(toHtml(body),/<strong>12 处引用<\/strong>/);assert.doesNotMatch(body.textContent,/末尾证据/);
  assert.equal(find(body,"img").length,0);assert.match(body.textContent,/核查内容/);
  const old=button(root,"复制全文");await click(old);assert.deepEqual(copied,[source]);
  const open=button(root,"展开全文");await click(open);
  const dialog=find(s.document.body,"dialog")[0];
  assert.ok(dialog.open);assert.match(dialog.textContent,/末尾证据/);
  assert.equal(button(dialog,"验收通过"),undefined);assert.equal(button(dialog,"确认不通过"),undefined);
  await click(button(dialog,"查看原文"));assert.equal(find(dialog,"pre")[0].textContent,source);
  await click(button(dialog,"排版阅读"));assert.equal(find(dialog,"img").length,0);
  dialog.close();assert.equal(s.document.activeElement,open);
  assert.equal(button(root,"验收通过").disabled,false);assert.deepEqual(mutations(s),[]);
  await click(open);s.ui.clear();assert.equal(find(s.document.body,"dialog").length,0);
  await click(old);assert.equal(copied.length,1);
});

test("empty single assignment offers at most four real, eligible recipients in one tap, then returns to preview",async()=>{
  const agents=seatAgents();agents[0].name=agents[1].name="合成检查";agents[0].last_seen_at=Date.now()/1000;
  agents.unshift({...agents[0],id:"offline",availability:"offline"},{...agents[0],id:"revoked",state:"revoked"});
  agents.push({...agents[2],id:"four"},{...agents[2],id:"five"});
  const s=setup({agents});await s.ui.openComposer("single","核查资料");
  const form=composeForm(s),seat=control(form,"seat_single"),choices=()=>find(form,"button").filter(item=>item.name==="choose_single");
  assert.equal(seat.value,"");assert.equal(seat.hidden,true);
  assert.deepEqual(choices().map(el=>el.value),["grok-a","muse-a","final","four"]);
  assert.match(choices()[0].textContent,/grok-a.*近期有响应/);
  const previous=choices()[0];
  await click(choices()[1]);assert.equal(seat.value,"muse-a");assert.equal(seat.hidden,false);
  assert.equal(choices().length,0);assert.equal(s.document.activeElement,control(form,"preview"));
  await click(previous);assert.equal(seat.value,"muse-a");
  change(form,"seat_single","");assert.equal(choices().length,4);
  assert.deepEqual(mutations(s),[]);
});

test("the compact decision roster is reversible, shows failure warnings, and never replaces a plan review",async()=>{
  const task=swarmTask({phase:"blocked"});
  Object.assign(task.swarm,{blocked_reason:"member_failed",received_step_ids:[]});
  task.delivery.evidence[0].outcome=task.steps[0].attempt.result.outcome="failed";
  const s=await openSwarm(task),root=taskDetail(s),topology=part(root,"swarm-topology")[0];
  const toggle=part(root,"swarm-toggle")[0],warning=part(root,"swarm-alert")[0];
  assert.ok(topology.hidden);assert.equal(toggle.getAttribute("aria-expanded"),"false");
  assert.match(toggle.getAttribute("aria-label"),/每日研究.*独立检查/);
  assert.ok(warning && !topology.contains(warning));
  await click(toggle);assert.equal(topology.hidden,false);
  await click(seatButton(root,"member_1"));assert.equal(s.document.activeElement.tagName,"SUMMARY");
  await click(toggle);assert.equal(topology.hidden,true);assert.deepEqual(mutations(s),[]);
  const plan=await openSwarm(swarmTask({phase:"awaiting_approval"}));
  assert.equal(part(taskDetail(plan),"swarm-toggle").length,0);
  assert.equal(find(taskDetail(plan),"button").filter(el=>el.dataset.stepId).length,3);
  const viewer=await openSwarm(swarmTask(),{role:"viewer"});
  assert.equal(part(taskDetail(viewer),"swarm-toggle").length,0);
});

test("only the explicit attention queue advances to the next named task and a detached action cannot decide it",async()=>{
  for(const filtered of [false,true]) {
    const tasks=["one","two"].map(id=>deliveryTask("awaiting_acceptance",{id,title:id}));
    const s=setup({respond:(path,request)=>{
      if(path===SUMMARY)return {tasks:tasks.map(taskSummary)};
      if(path.endsWith("/one/accept") && request.method==="POST"){
        tasks[0]=deliveryTask("succeeded",{id:"one",title:"one"});return {};
      }
      return {task:structuredClone(tasks.find(t=>path.endsWith("/"+t.id)))};
    }});
    await s.ui.loadTasks();if(filtered)await click(button(s.get("thread-filter"),"等你处理 2"));
    await s.ui.openTask("one");
    const old=button(taskDetail(s),"验收通过");await click(old);
    assert.equal(s.ui.selectedTaskId,filtered?"two":"one");
    if(filtered){
      assert.equal(s.document.activeElement.tagName,"H2");assert.equal(s.document.activeElement.textContent,"two");
    }
    await click(old);
    assert.deepEqual(mutations(s).map(c=>c.path),["/api/v4/tasks/one/accept"]);
  }
});

test("a report reader survives unrelated progress, but clearing access or changing the attempt removes its contents",async()=>{
  const task=deliveryTask("awaiting_acceptance");
  task.steps[0].attempt.result.text="原代次的证据".repeat(120);
  const s=setup({task,respond:path=>path===SUMMARY ? {tasks:[taskSummary(task)]} :
    path.endsWith("/"+task.id)?{task:structuredClone(task)}:undefined});
  s.document.body=s.document.createElement("body");
  await s.ui.loadTasks();await s.ui.openTask(task.id);await click(button(taskDetail(s),"展开全文"));
  const dialog=find(s.document.body,"dialog")[0];task.updated_at++;
  await s.ui.loadTasks();assert.ok(dialog.open);assert.match(dialog.textContent,/原代次的证据/);
  task.steps[0].attempt.id=task.steps[0].current_attempt=task.delivery.evidence[0].attempt_id="new";
  task.steps[0].attempt.result.text="新回报";
  await s.ui.loadTasks();
  assert.equal(dialog.open,false);assert.equal(find(s.document.body,"dialog").length,0);
  assert.doesNotMatch(taskDetail(s).textContent,/原代次的证据/);assert.match(taskDetail(s).textContent,/新回报/);
});

test("manual connection search filters locally, distinguishes names and cannot assign an offline endpoint",async()=>{
  const agents=seatAgents();
  agents[0].name=agents[1].name="核查";agents[1].availability="offline";
  agents.push({...agents[2],id:"four"},{...agents[2],id:"five"});
  const s=setup({agents});await s.ui.loadTasks();const form=composeForm(s);
  const choices=form.elements.filter(el=>el.name==="selected_agent");
  const selected=choices[0],offline=choices[1];
  assert.ok(offline.disabled);assert.match(offline.parentElement.textContent,/muse-a.*执行端离线/);
  typeSearch(searchField(form),"grok-a");
  assert.equal(selected.parentElement.hidden,false);assert.equal(offline.parentElement.hidden,true);
  press(searchField(form),"Enter");assert.equal(s.document.activeElement,selected);
  edit(form,"prompt","只做这一件事");selected.checked=true;selected.listeners.get("change")();
  agents[0].availability="offline";await submit(form);
  assert.deepEqual(mutations(s),[]);assert.ok(s.notices.at(-1)[1]);
});

test("sharing choices are opt-in and disclose their count before a connection is saved",async()=>{
  const s=setup();await s.ui.loadAgents();
  const form=find(s.get("agent-create-content"),"form")[0],grant=control(form,"allowed_actor_ids");
  const settings=part(form,"or-options")[0],summary=part(settings,"or-setting-value")[0];
  assert.equal(settings.open,false);assert.match(summary.textContent,/仅自己使用/);
  grant.checked=true;grant.listeners.get("change")();
  assert.match(summary.textContent,/已授权 1 位成员使用/);assert.equal(summary.dataset.shared,"true");
  grant.checked=false;grant.listeners.get("change")();assert.equal(summary.dataset.shared,"false");
  assert.deepEqual(mutations(s),[]);
});

test("contact labels distinguish recent communication from a stale, future or unavailable observation",()=>{
  assert.equal(connectionStatus({last_seen_at:101},100),"等待下次响应");
  for(const locale of ["zh-TW","en","ja"]) {
    assert.notEqual(connectionStatus({last_seen_at:99},100,locale),"刚有响应");
    assert.notEqual(connectionStatus({availability:"offline"},100,locale),connectionStatus({},100,locale));
    assert.notEqual(connectionStatus({state:"revoked"},100,locale),connectionStatus({last_seen_at:99},100,locale));
  }
});

test("narrow Japanese connection button keeps its accessible name through edit, cancel and reset",async()=>{
  const s=setup({documentExtras:{defaultView:{navigator:{language:"ja-JP"}}}});
  await s.ui.loadAgents();
  const caption=s.get("agent-create-summary");
  function checkCreate(){
    assert.equal(caption.lang,"ja");
    assert.equal(caption.getAttribute("aria-label"),"アシスタントを接続");
    assert.equal(part(caption,"or-connect-full")[0].textContent,"アシスタントを接続");
    assert.equal(part(caption,"or-connect-short")[0].textContent,"接続");
    assert.doesNotMatch(caption.textContent,/Grok/);
  }
  checkCreate();
  for(const reset of ["cancel","space"]){
    await click(button(s.get("agents-list"),"接続を編集する"));
    assert.equal(caption.getAttribute("aria-label"),"接続を編集する · Grok 研究");
    assert.equal(caption.textContent,caption.getAttribute("aria-label"));
    assert.equal(part(caption,"or-connect-short").length,0);
    if(reset==="cancel")await click(button(s.get("agent-create-content"),"取消编辑"));
    else {s.context.epoch++;s.context.space="space-b";s.ui.clear();}
    assert.equal(s.get("agent-create").open,false);
    checkCreate();
  }
  assert.deepEqual(mutations(s),[]);
});

test("the directory connection caption stays unchanged in Chinese and English",async()=>{
  for(const [language,label] of [["zh-CN","连接助手"],["zh-TW","連接助手"],["en","Connect an assistant"]]){
    const s=setup({documentExtras:{defaultView:{navigator:{language}}}});
    await s.ui.loadAgents();
    const caption=s.get("agent-create-summary");
    assert.equal(caption.textContent,label);
    assert.equal(caption.getAttribute("aria-label"),label);
    assert.equal(part(caption,"or-connect-short").length,0);
  }
});

test("Swarm sheet keeps the whole checkbox label clear of the approval bar on Tab and Shift+Tab",async()=>{
  const s=chatDraft({language:"en-US"});s.view.setContext(s.context);await s.start("swarm");
  const form=s.form(),box=control(form,"self_synthesis"),preview=control(form,"preview");
  const body=part(s.dialog(),"sheet-body")[0],footer=part(form,"or-plan-end")[0],frames=[];
  form.parentElement.closest=selector=>selector===".sheet-body" ? body : null;
  s.doc.defaultView.requestAnimationFrame=draw=>frames.push(draw);
  let edge=440,top=458,labelHeight=44;
  body.scrollTop=100;
  body.getBoundingClientRect=()=>({top:129,bottom:568});
  footer.getBoundingClientRect=()=>({top:edge});
  box.getBoundingClientRect=()=>({top,bottom:top+19,height:19});
  const label=box.closest("label");
  label.getBoundingClientRect=()=>({top:top-11.21875,bottom:top-11.21875+labelHeight,height:labelHeight});
  const focus=target=>{target.focus();form.listeners.get("focusin")({target});};
  focus(box);frames.shift()();
  assert.equal(body.scrollTop,159,"a fully covered checkbox and its label both scroll into view");
  body.scrollTop=100;edge=441;top=413;focus(box);frames.shift()();
  assert.equal(body.scrollTop,113,"the checkbox clears the bar but the bottom of its 44px label needs 13px more");
  assert.equal(s.doc.activeElement,box);
  edge=493;focus(box);frames.shift()();
  assert.equal(body.scrollTop,113,"a shorter notice already clears the label");
  top=141;focus(box);frames.shift()();
  assert.equal(body.scrollTop,105,"reverse navigation leaves room above the label");
  top=470;labelHeight=400;focus(box);frames.shift()();
  assert.equal(body.scrollTop,109,"a label taller than the pane falls back to the checkbox and its ring");
  top=474;focus(box);focus(preview);frames.shift()();
  assert.equal(frames.length,0);assert.equal(body.scrollTop,109);
  assert.equal(s.doc.activeElement,preview);assert.deepEqual(mutations(s),[]);
});
