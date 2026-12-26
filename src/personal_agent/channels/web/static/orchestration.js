// Cloud collaboration UI: connected agents, tasks, steps and their results.
// 云端协作界面：已连接的智能体、任务、步骤和它们的结果。
/** @typedef {import('./orchestration').Agent} Agent */
/** @typedef {import('./orchestration').Task} Task */

import {AGENT_KINDS,MEMBER_ROLES,TASK_TERMINAL,REVIEW_STATES,PLAN_STATES,statusLabel,threadOf,currentAttempt,toneOf,progressOf,whoOf,latestProgress,rejectImpact,
  taskLocale,taskText,swarmOf,failurePending,actionLabel,swarmLabel,seatName,canReuseSwarm,shortAgentName,duplicateConnections,stepConnection,deliveryOf,taskForRole,nextAction,planFacts,stepLabel,stepTone,decisionOpen,canAnswer,canReview,matchesAttempt,evidenceOf,reportLabel} from "./task-model.js";
import {isLong,labelMatcher,titleFromGoal} from "./task-model.js";
import {MAX_CHARS,renderMarkdown} from "./md.js";
import {createAgentAvatar,createProductIcon,createTaskGlyph,createStepBar} from "./product-shell.js";
import {agoLabel,expiresIn} from "./format.js";
// The words for states, tasks and agents live in task-model.js, which the chat reads as well; they are
// exported from here too, because this is where the other pages have always found them.
// 状态、任务和智能体的用词放在 task-model.js 里，聊天也读它；这里也照样导出，因为其他页面一直是来这里找的。
export {AGENT_KINDS,statusLabel,threadOf,currentAttempt};

// Codex and Cursor do their work on the person's own computer, through `pa agents host`. The page
// can fill in everything except the credential. That is shown once and must not land in a command
// line or the shell's history, so `setup` reads it from the keyboard instead.
// Codex 和 Cursor 在这个人自己的电脑上做它们的工作，通过 `pa agents host`。页面可以填好除了凭据之外
// 的一切。凭据只显示一次，而且不能落在命令行或 shell 的历史里，所以 `setup` 改为从键盘读取它。
const HOST_KINDS = new Set(["codex","cursor"]);
const HOST_ID = /^[A-Za-z0-9_-]{1,80}$/;
const LOOPBACK = new Set(["127.0.0.1","localhost","[::1]"]);
const HOST_NOTES = Object.freeze({
  codex:"这台电脑要装好 Codex，并且登录过。终端找不到 codex 时，在 host 那一行末尾加上 --executable 和 codex 的完整路径。",
  cursor:"这台电脑要装好 Cursor CLI，并且先在终端运行一次 agent login。",
});
const HOST_INSTALL = "这台电脑还要装好 pa 命令行，步骤见文档「Codex / Cursor / 栖序 Host」。";
const NO_COMMAND = "现在生成不了连接命令：这个服务的对外地址不是 https，或者还没设置。设置好以后，在这个连接的「接入指引与地址」里就能看到。";

/**
 * What to type on the computer that will do the work: the first time (connect, then start) and
 * every time after that (start). Null for any other kind of agent, and when the server's address
 * is one a computer would not connect to (https, or this very computer), or one of the ids is
 * not made of plain characters: the text is meant to be pasted into a terminal.
 *
 * 在要干活的那台电脑上输入什么：第一次（连接，然后启动）和之后每一次（启动）。对其他种类的智能体，以及
 * 服务器的地址是电脑不会去连接的那种（https，或者这台电脑本身），或者某个 id 不是由普通字符组成的时候，
 * 为 null：这段文字是要粘贴进终端的。
 * @param {string} kind
 * @param {{base_url?: unknown, agent_id?: unknown, space_id?: unknown}|null|undefined} connection
 * @returns {{first: string, again: string}|null}
 */
export function hostCommands(kind, connection) {
  if (!HOST_KINDS.has(kind) || !connection) return null;
  const {base_url:base,agent_id:agent,space_id:space}=connection;
  if (typeof base !== "string" || typeof agent !== "string" || typeof space !== "string") return null;
  if (!HOST_ID.test(agent) || !HOST_ID.test(space)) return null;
  let url;
  try { url=new URL(base); } catch { return null; }
  const secure=url.protocol === "https:" || (url.protocol === "http:" && LOOPBACK.has(url.hostname));
  if (!secure || url.username || url.password || url.pathname !== "/" || url.search || url.hash) return null;
  const home=`~/.qixu/${kind}-${agent.replace(/^ag_?/,"").slice(0,8)}`;
  const start=`pa agents --home ${home} host --provider ${kind} --cwd "$PWD" --watch`;
  const connect=`pa agents --home ${home} setup --token-stdin \\\n  --url ${url.origin} --agent ${agent} --space ${space}`;
  return {first:`${connect} \\\n  && ${start}`,again:start};
}

const ENV_NAME = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/;
const STOPPED_NOTE = "已确认停止";

const THREAD_FILTERS = ["all","needs","archived"];
const EVENT_LABELS = Object.freeze({
  "task.created":"created", "task.approved":"approved", "task.cancel_requested":"cancelledRequest",
  "task.deadline_elapsed":"elapsed", "task.revoked":"revoked", "attempt.claimed":"claimed",
  "attempt.result_reported":"reported", "attempt.cancelled":"cancelled", "attempt.uncertain":"execution_risk",
  "attempt.stop_confirmed":"stopRecorded", "result.accepted":"accepted", "result.rejected":"rejected",
  "question.asked":"asked", "question.answered":"answered", "wake.reserved":"wake",
  "wake.uncertain":"wakeRisk", "wake.stop_confirmed":"wakeStopped",
  "worker.progress":"progressText", "worker.started":"running", "worker.checkpoint":"progressText",
});
const PHASE_RANK = Object.freeze({needs_you:0,running:1,done:2,closed:2,archived:3});
/**
 * What the list shows for a filter, and how many tasks each filter would show.
 *
 * 一个筛选器下，列表显示什么，以及每个筛选器会显示多少个任务。
 */
export function arrangeThreads(tasks,filter="all") {
  const counts={all:0,needs:0,archived:0},shown=[];
  for(const task of tasks) {
    const thread=threadOf(task);
    if(thread.archived) {counts.archived++;if(filter==="archived")shown.push(task);continue;}
    counts.all++;if(thread.phase==="needs_you")counts.needs++;
    if(filter==="all" || (filter==="needs" && thread.phase==="needs_you"))shown.push(task);
  }
  if(filter!=="archived")shown.sort((a,b)=>(PHASE_RANK[threadOf(a).phase] ?? 1)-(PHASE_RANK[threadOf(b).phase] ?? 1));
  return {shown,counts};
}

export function connectionStatus(agent, now=Date.now()/1000,locale="zh-CN") {
  if(agent.revoked_at || agent.state==="revoked")return taskText("disconnected",locale);
  if(agent.availability==="offline")return taskText("offline",locale);
  const elapsed=now-Number(agent.last_seen_at);
  if(agent.last_seen_at)return taskText(elapsed>=0 && elapsed<120 ? "recentResponse" : "lastContact",locale);
  return taskText("firstContact",locale);
}

export function wakeStatus(wake) {
  if(wake.claimed_at!=null)return {label:"已领取",message:"Agent 已领取任务。",attention:false};
  if(wake.state==="stopped")return {label:"已确认触发结束",message:"你已确认这次触发结束。这个任务不会再派一遍。",attention:false};
  if(wake.state==="uncertain")return {label:"触发待核查",message:"未确认 Routine 是否收到触发，请先到 Grok 里看看。不会自动重复触发。",attention:true};
  if(wake.state==="failed")return {label:"触发未成功",message:"Routine 触发未能完成。请检查连接配置和服务器环境变量，也可在远端手动领取。",attention:true};
  if(wake.state==="sent")return {label:"已触发，等待领取",message:"Routine 触发请求已送达，仍在等待 Agent 领取。",attention:false};
  return {label:"正在交接触发",message:"正在交接 Routine 触发，尚未确认领取。",attention:false};
}

const WAKE_LABELS={manual:"routeManual",native_schedule:"routeNative",grok_routine:"routeRoutine"};

export function wakeDescription(agent) {
  if (agent.kind === "muse") return ["native_schedule","muse_task"].includes(agent.wake_mode)
    ? "原生定时领取 · 先在 Muse 里配好定时任务。"
    : "手动领取 · 在 Muse 里启动后领取任务。";
  if (agent.kind === "grok") return ["grok_routine","verified_hook"].includes(agent.wake_mode)
    ? "Routine 触发 · 通过你配置的 Grok Routine 通知它来领取。"
    : "手动领取 · 在 Grok 启动已连接的任务工具后领取。";
  if (HOST_KINDS.has(agent.kind)) return "自有电脑执行 · 要在你的电脑上运行 pa 命令行，才会领取任务。";
  return "由你自己的栖序执行端领取任务并回传结果。";
}

/**
 * The same sentence, for a connection that is about to be made.
 *
 * 同样的一句话，用于一个即将建立的连接。
 */
export function createDescription(agent) {
  return HOST_KINDS.has(agent.kind) ? `${wakeDescription(agent)}保存后，页面会给出连接用的命令。` : wakeDescription(agent);
}

const ASSIGNMENTS=Object.freeze({
  research_synthesis_verify:["research","synthesis","verify"],
  research_synthesis_review:["research","synthesis","review"],
  independent_review:["draft","review"],
});
const MEMBER_HINTS=["sourceHint","challengeHint","optionsHint","feasibilityHint","checksHint"];
const COST_TIERS=["included","low","standard","high"];
const ROUTE_REASONS=new Set(["pinned_agent_unavailable","specialty_unconfirmed","budget_exhausted","no_authorized_agent","distinct_agents_required","private_shared_environment",
  "execution_occupied","unclaimed_wake","offline","no_recent_contact","unsupported_wake_mode","unknown_cost","cost_over_limit",
  "missing_required_capability","specialty_not_declared","preferred_no_recent_contact","prefer_own_connection","lower_cost","rank_or_distinct_recipient","no_authorized_preferred_provider"]);

// Calculate direct dependencies independently of the preview. Swarm members cannot
// see one another's reports. Only the optional final seat receives every accepted result.
// 独立核对直接依赖。并行成员不能互读，只有可选的汇总席能接收全部已验收成果。
function dependencies(kind,seats,index) {
  if(kind==="swarm")return seats[index].id==="synthesis" ? seats.slice(0,index).map(seat=>seat.id) : [];
  return index ? [seats[index-1].id] : [];
}
function seatsFor(policy) {
  return policy.seats || ASSIGNMENTS[policy.task_kind]?.map(id=>({id,role:id,agent_id:"auto"})) || [];
}
function samePolicy(a,b) {
  return a && b && ["task_kind","max_cost","require_recent","visibility"].every(key=>a[key]===b[key])
    && (!b.seats || (Array.isArray(a.seats) && a.seats.length===b.seats.length
      && b.seats.every((seat,i)=>["id","role","agent_id"].every(key=>seat[key]===a.seats[i]?.[key]))));
}
function matchesPreview(preview,policy,agents) {
  if(preview?.requires_human_approval!==true || !samePolicy(preview,policy)
    || typeof preview.preview_id!=="string" || !/^[a-f0-9]{64}$/.test(preview.preview_id)
    || !Array.isArray(preview.steps) || preview.reasons?.length)return false;
  const expected=seatsFor(policy),seen=new Set();
  return expected.length>0 && preview.steps.length===expected.length && preview.steps.every((step,index)=>{
    const seat=expected[index],pinned=seat.agent_id!=="auto",upstream=dependencies(policy.task_kind,expected,index);
    if(!step || step.id!==seat.id || step.role!==seat.role || !resourceId(step.agent_id) || step.agent_id==="auto" || seen.has(step.agent_id)
      || !Number.isSafeInteger(step.agent_generation) || step.agent_generation<1 || typeof step.agent_name!=="string" || !step.agent_name.trim()
      || !Array.isArray(step.depends_on) || step.depends_on.length!==upstream.length || upstream.some((id,i)=>step.depends_on[i]!==id))return false;
    if((policy.seats || step.pinned!=null) && step.pinned!==pinned)return false;
    if(pinned) {
      const agent=agents.find(item=>item.id===seat.agent_id);
      if(step.agent_id!==seat.agent_id || !agent || agent.revoked_at || agent.state==="revoked"
        || agent.availability==="offline" || (agent.generation!=null && agent.generation!==step.agent_generation))return false;
    }
    if(step.contact==="offline" || (policy.require_recent && step.contact!=="recent"))return false;
    if(!["manual","native_schedule","grok_routine"].includes(step.wake_mode))return false;
    if(policy.max_cost!=="any" && (!COST_TIERS.includes(step.cost) || COST_TIERS.indexOf(step.cost)>COST_TIERS.indexOf(policy.max_cost)))return false;
    seen.add(step.agent_id);
    return true;
  });
}

// A downgraded server may know ordinary tasks without understanding an explicit assignment.
// Check both the first receipt and later lookups against the reviewed connections and their generations.
// 回退后的服务可能只认识普通任务。直接回执和后续查找都必须和预览时的连接及其代次一致。
function matchesAssignment(task,body,generations) {
  if(!body.routing?.seats)return true;
  const swarm=swarmOf(task), team=body.routing.task_kind==="swarm";
  if(team ? !swarm : task.swarm!=null)return false;
  const seats=team ? [...swarm.members,swarm.synthesis] : [];
  return task.visibility===body.visibility && task.steps?.length===body.steps.length && body.steps.every((expected,i)=>{
    const step=task.steps[i],choice=body.routing.seats[i],seat=seats[i];
    return step?.id===expected.id && step.agent_id===expected.agent_id && step.agent_generation===generations[i]
      && step.required===true && Array.isArray(step.depends_on) && step.depends_on.length===expected.depends_on.length
      && expected.depends_on.every((id,index)=>step.depends_on[index]===id)
      && (!team || (seat.role===choice.role && seat.pinned===(choice.agent_id!=="auto")));
  });
}

/** Build the task from the form fields.  由表单字段构建任务。 */
export function buildCollaborationTask({title,prompt,acceptance,mode,steps,visibility="private",timeout_s=3600,locale}, requestId) {
  if (!title?.trim() || !prompt?.trim()) throw new Error(taskText("needBrief",locale));
  if (!steps?.length || steps.length > 16) throw new Error(taskText("needAssistant",locale));
  if(mode==="research_then_synthesis" && steps.length<2)throw new Error(taskText("needSynthesis",locale));
  const ids = steps.map((_,index)=>`s${index + 1}`);
  return {
    client_request_id:requestId,title:title.trim(),visibility,timeout_s:Number(timeout_s),
    steps:steps.map((step,index)=>{
      const synthesis=mode==="research_then_synthesis" && index===steps.length-1;
      const instructions=[synthesis ? (locale && locale!=="zh-CN" ? taskText("handoffAll",locale) : "汇总全部已验收的前序成果。") : "",step.instruction?.trim() || ""].filter(Boolean).join("\n");
      const text=instructions ? `${prompt.trim()}\n\n${taskText("instruction",locale)}${locale==="en" ? "" : "："}\n${instructions}` : prompt.trim();
      const criteria=step.acceptance?.trim() || acceptance?.trim() || "";
      if(text.length>16000 || criteria.length>4000)throw new Error(taskText("instructionLimit",locale));
      return {id:ids[index],agent_id:step.agent_id,prompt:text,acceptance:criteria,depends_on:synthesis ? ids.slice(0,index) : mode === "sequential" && index > 0 ? [ids[index - 1]] : [],required:true};
    }),
  };
}

export function secretReferences(urlName, keyName) {
  const result = {};
  for (const [key,value] of [["webhook_url",urlName],["webhook_key",keyName]]) {
    const name = value?.trim();
    if (!name) continue;
    if (!ENV_NAME.test(name)) throw new Error("这里填环境变量名，例如 GROK_ROUTINE_URL，不是网址或密钥。");
    result[key] = name;
  }
  return result;
}

// Both forms edit only what the owner declared. Provider kinds and worker observations are not grants.
// 两处表单只编辑所有者的声明，不根据提供方或执行端的自报预勾选。
export function agentDeclarations(doc,existing=[],register=control=>control) {
  const roles=["research","synthesis","verify","review","coding"],tiers=COST_TIERS;
  const values=Array.isArray(existing) ? existing.filter(value=>typeof value==="string") : [];
  const costs=values.filter(value=>value.startsWith("cost:"));
  const known=costs.length===1 && tiers.includes(costs[0].slice(5));
  const locale=taskLocale(doc), t=key=>taskText(key,locale);
  const make=(tag,text="",className="")=>{
    const el=doc.createElement(tag);if(text)el.textContent=text;if(className)el.className=className;return el;
  };
  const element=make("details","","assistant-disclosure agent-declarations");
  element.lang=locale;
  const group=make("fieldset");group.append(make("legend",t("specialty"),"sr-only"));
  const choices=roles.map(role=>{
    const line=make("label","","assistant-check"),control=register(make("input"));
    Object.assign(control,{type:"checkbox",name:"specialty",value:role,checked:values.includes(role)});
    line.append(control,make("span",t(`specialty_${role}`)));group.append(line);return control;
  });
  const costLabel=make("label",t("cost"),"assistant-field"),cost=register(make("select"));
  cost.name="cost_tier";
  const options=[["","undeclared"],...tiers.map(tier=>[`cost:${tier}`,tier])];
  if(costs.length && !known)options.push(["keep","keepCost"]);
  for(const [value,key] of options){
    const option=make("option",t(key));option.value=value;cost.append(option);
  }
  cost.value=known ? costs[0] : costs.length ? "keep" : "";
  costLabel.append(cost);
  const extraLabel=make("label",t("otherSkills"),"assistant-field"),extra=register(make("textarea"));
  Object.assign(extra,{name:"capabilities",rows:2,maxLength:32*129,spellcheck:false,
    value:values.filter(value=>!roles.includes(value) && !value.startsWith("cost:")).join("\n")});
  extraLabel.append(extra);
  element.append(make("summary",t("declared")),group,costLabel,extraLabel);
  function read() {
    const custom=extra.value.split(/\r?\n/).map(value=>value.trim()).filter(Boolean);
    const fee=cost.value==="keep" ? costs : cost.value ? [cost.value] : [];
    const selected=choices.filter(control=>control.checked).map(control=>control.value);
    const all=new Set([...selected,...fee,...custom]);
    if(all.size>32 || custom.some(value=>value.startsWith("cost:") || !/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(value))) {
      element.open=true;extra.focus?.();throw new Error(t("invalidSkills"));
    }
    // Preserve order and unfamiliar names on edits, even for a formerly ambiguous cost.
    // 编辑时保留原顺序和未识别的能力名，包括原先含糊的费用声明。
    return [...values.filter(value=>all.has(value)),...[...all].filter(value=>!values.includes(value))];
  }
  return {element,read};
}

function resourceId(id) {
  return typeof id === "string" && id !== "." && id !== ".." && /^[A-Za-z0-9_.:-]{1,128}$/.test(id);
}

/** Download path for an artifact id.  一个产物 id 的下载路径。 */
export function artifactPath(artifact) {
  const id = artifact?.id || artifact?.artifact_id;
  if (!resourceId(id)) return null;
  return `/api/v4/artifacts/${encodeURIComponent(id)}`;
}

// This summary only moves focus. Decisions remain in each step's existing guarded form.
// 进度区域只负责定位。所有变更仍由步骤内原有的授权表单执行。
export function swarmPanel(doc,task,locale,jump,reuse,compact=null) {
  const swarm=swarmOf(task);
  if(!task.swarm)return null;
  const t=(key,...args)=>taskText(key,locale,...args);
  const el=(tag,text,cls)=>{const n=doc.createElement(tag);n.className=cls;if(text)n.textContent=text;return n;};
  const root=el("section","","swarm-summary"),head=el("div","","swarm-head");
  if(!swarm){root.append(el("p",t("incompletePlan"),"swarm-alert"));return root;}
  const members=swarm.members,total=members.length;
  const selected=ids=>members.filter(seat=>Array.isArray(ids) && ids.includes(seat.id));
  const received=selected(swarm.received_step_ids),accepted=selected(swarm.accepted_step_ids);
  root.setAttribute("aria-label",swarmLabel(task,locale));
  const count=el("strong",`Swarm · ${t("memberCount",total)}`,"swarm-count");
  const progress=t("memberProgress",received.length,total,accepted.length);
  const topology=compact ? el("div","","swarm-topology") : root;
  if(compact) {
    const toggle=el("button","","swarm-toggle"),faces=el("span","","swarm-faces");
    toggle.type="button";toggle.name="team_details";
    const team=swarm.synthesis ? [...members,swarm.synthesis] : members;
    const participants=team.map(seat=>seatName(task,seat)).join(locale==="en" ? ", " : "、");
    toggle.title=participants;
    toggle.setAttribute("aria-label",[count.textContent,progress,participants].join(" · "));
    for(const seat of team) {
      const step=task.steps.find(item=>item.id===seat.id);
      faces.append(createAgentAvatar(doc,step.agent_kind,"or-avatar"));
    }
    const words=el("span","","swarm-totals");
    words.append(count,el("span",progress,"swarm-counts"));
    toggle.append(faces,words,createProductIcon(doc,"chevronDown"));
    const expand=open=>{
      topology.hidden=!open;toggle.setAttribute("aria-expanded",String(open));
    };
    expand(compact.open);
    toggle.addEventListener("click",()=>{
      const open=topology.hidden;expand(open);compact.onChange(open);
    });
    head.append(toggle);
  } else head.append(count);
  if(reuse) {
    const button=el("button",t("reuseSwarm"),"swarm-reuse");
    button.type="button";button.name="reuse_swarm";
    button.addEventListener("click",()=>reuse(button));
    head.append(button);
  }
  root.append(head);
  if(compact)root.append(topology);
  const gated=swarm.blocked_reason,blocked=selected(swarm.blocking_step_ids);
  const ended=TASK_TERMINAL.has(task.state) || TASK_TERMINAL.has(swarm.phase);
  const plan=swarm.phase==="awaiting_approval";
  const issue={agent_busy:"agentBusy",member_failed:failurePending(task) ? "claimsPaused" : "memberFailed",execution_risk:"seatAlert",cancel_requested:"cancelPending"};
  const problem=Object.hasOwn(issue,gated) ? t(issue[gated]) : "";
  if(!plan && !compact)root.append(el("p",progress,"swarm-counts"));
  function item(seat,lead=false) {
    const step=task.steps.find(value=>value.id===seat.id);
    const button=el("button","","swarm-seat");
    button.type="button";button.dataset.stepId=step.id;button.dataset.tone=stepTone(step,task);
    const name=seatName(task,seat);
    const role=lead ? t("gatherer") : MEMBER_ROLES.includes(seat.role) ? t(`specialty_${seat.role}`) : "";
    const status=lead && gated==="agent_busy" ? t("agentBusy")
      : lead && !ended && !plan && !problem && swarm.synthesis_ready ? t("handoffReady")
      : lead && !ended && !plan && !problem && !swarm.synthesis_unlocked ? t("gated") : stepLabel(step,task,locale);
    const evidence=evidenceOf(task,step);
    // Multiple reports can await a decision at the same time. Each hint must reflect its own grants.
    // 多份结果可同时待处理。各席位的下一步单独核对权限。
    const action=seat.next_action;
    const mine=(action==="review_result" && (canReview(task,step,"accept") || canReview(task,step,"reject")))
      || (action==="answer" && task.questions?.some(q=>q.step_id===seat.id && canAnswer(task,q)))
      || (task.delivery?.needs_you && !task.thread?.archived && (
        (action==="verify_execution" && step.can_confirm_stopped===true)
        || (action==="verify_wake" && task.wakes?.some(w=>w.step_id===seat.id && w.can_confirm_stopped===true
          && w.claimed_at==null && ["sent","uncertain"].includes(w.state)))));
    const next=action==="review_result" && evidence?.outcome==="failed" ? "handleFailure" : action;
    const info=[role,seat.pinned && t("pinned"),status].filter(Boolean);
    button.append(createAgentAvatar(doc,step.agent_kind,"or-avatar"),el("strong",name,"swarm-name"),el("span",info.join(" · "),"swarm-status"));
    if(mine || evidence)button.append(el("span",mine ? t("nextForYou",t(next)) : t("view_evidence"),"swarm-link"));
    button.addEventListener("click",()=>jump(seat.id,mine ? action : ""));
    return button;
  }
  const group=el("div","","swarm-members");
  for(const seat of members)group.append(item(seat));
  topology.append(group);
  const waiting=blocked.map(seat=>seatName(task,seat)).join(locale==="en" ? ", " : "、");
  const next=(gated!=="agent_busy" && problem) || (!ended && !plan && blocked.length
    ? (waiting.length>48 ? t("pendingCount",blocked.length) : t("waitingOn",waiting)) : "");
  if(next)(problem ? root : topology).append(el("p",next,problem ? "swarm-alert" : "swarm-blockers"));
  if(swarm.synthesis) {
    const gather=item(swarm.synthesis,true);gather.classList.add("swarm-gather");
    topology.append(gather);
  } else topology.append(el("p",t("noGatherer"),"swarm-owner"));
  return root;
}

export function createOrchestrationUI({api,getContext,notice,showSecret,downloadArtifact,onOpenAgents,onOpenTasks,onOpenNote,composeRoot=null,onPlanCreated,document:doc=globalThis.document,confirm:confirmAction=globalThis.confirm,randomUUID=()=>globalThis.crypto.randomUUID()}) {
  const get = id=>doc.getElementById(id);
  const locale=taskLocale(doc), t=(key,...args)=>taskText(key,locale,...args);
  const detail=()=>get("collaboration-detail");
  const formRoot=()=>composeRoot || get("collaboration-compose-content");
  let timeline=null, focusTarget=null, titleNode=null, writing=null, renderedContext="", previousDetail="";
  let summaries=true, refreshRequired=false, unresolvedPlan=null,reader=null;
  const stepDrafts=new Map(),seatDrafts=new Map(),answers=new Map();
  const opened=new Map();
  const searches=new Map(),managed=new Set();
  const motionBehavior = ()=>(doc.defaultView || globalThis).matchMedia?.("(prefers-reduced-motion:reduce)").matches ? "auto" : "smooth";
  const state = {filter:"all",agents:[],members:[],lastTasks:[],task:null,taskId:null,steps:[],generation:0,agentsRead:0,tasksRead:0,detailRead:0,agentFormBuilt:false,taskFormBuilt:false,taskAgentsSignature:"",connections:new Map(),openConnections:new Set(),progress:new Map(),occupancies:new Map(),openOccupancies:new Set()};
  const context = ()=>getContext() || {};
  const key = ()=>{const c=context();return `${c.epoch}:${c.space}:${c.me?.principal?.id}:${c.me?.role}:${c.me?.principal?.authz_version ?? 0}:${state.generation}`;};
  const canWrite = ()=>Boolean(context().me && context().me.role !== "viewer");
  const isAdmin = ()=>Boolean(context().me?.principal?.is_admin);
  const owns = agent=>agent.owner_id === context().me?.principal?.id;
  const canManageTask = task=>canWrite() && (typeof task.can_manage === "boolean" ? task.can_manage : task.actor_id === context().me?.principal?.id);
  const canApproveTask = task=>canWrite() && decisionOpen(task) && Boolean(task.plan_hash) && Number.isInteger(task.revision)
    && (task.delivery == null ? (typeof task.can_approve === "boolean" ? task.can_approve : canManageTask(task))
      : task.can_approve === true && nextAction(task)==="approve");
  const canAcceptTask = task=>canWrite() && (typeof task.can_accept === "boolean" ? task.can_accept : canManageTask(task));
  const node = (tag,text="",className="")=>{const el=doc.createElement(tag);if(text)el.textContent=String(text);if(className)el.className=className;return el;};
  const field = (form,name)=>form.elements.namedItem(name);
  const label = (text,control)=>{const el=node("label",text);el.append(control);return el;};
  const input = (name,{type="text",value="",placeholder="",required=false,maxLength=200}={})=>{
    const el=node("input");Object.assign(el,{name,type,value,placeholder,required,maxLength});return el;
  };
  const textarea = (name,placeholder,rows=3,maxLength=8000)=>{const el=node("textarea");Object.assign(el,{name,placeholder,rows,maxLength});return el;};
  const select = (name,options)=>{const el=node("select");el.name=name;for(const [value,text] of options){const option=node("option",text);option.value=value;el.append(option);}el.value=options[0]?.[0] || "";return el;};
  const check = (name,text,checked=false)=>{const control=input(name,{type:"checkbox"});control.checked=checked;const el=label(text,control);el.className="or-check";return {el,control};};
  const badge = (value,text=statusLabel(value))=>{const el=node("span",text,"badge");if(["accepted","succeeded"].includes(value))el.classList.add("good");if(PLAN_STATES.has(value) || REVIEW_STATES.has(value) || value==="waiting_approval")el.classList.add("wait");if(["failed","uncertain","rejected","revoked","execution_risk","execution_timeout"].includes(value))el.classList.add("bad");return el;};
  const when = value=>{if(!value)return "";const date=new Date(typeof value === "string" && !/^\d+(\.\d+)?$/.test(value)?value:Number(value)*(Number(value)>1e12?1:1000));return Number.isNaN(date.getTime())?"":date.toLocaleString(locale,{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});};
  const agentName = id=>state.agents.find(agent=>agent.id===id)?.name || "已连接的 Agent";
  const agentById = id=>state.agents.find(agent=>agent.id===id);
  const agentForStep = step=>step.agent_name ? {...agentById(step.agent_id),name:step.agent_name,kind:step.agent_kind,owner_id:step.agent_owner_id,shared_environment:step.shared_environment} : agentById(step.agent_id);
  const stepAgentName = step=>agentForStep(step)?.name || "已连接的 Agent";
  const nativeShared = agent=>Boolean(agent && (agent.shared_environment || agent.kind==="grok"));
  const taskLabel = task=>deliveryOf(task) ? threadOf(task,locale).label
    : task.thread?.phase ? (task.thread.archived ? t("archived") : task.thread.label)
    : task.state==="waiting_input" && !(task.questions || []).some(question=>question.state==="open") ? "等待 Agent 继续" : statusLabel(task.state);
  const actorName = id=>id===context().me?.principal?.id ? t("me") : state.members.find(member=>(member.principal_id || member.id)===id)?.display_name || t("member");
  const choicesSignature = ()=>JSON.stringify(state.agents.map(agent=>[agent.id,agent.name,agent.kind,agent.state,agent.revoked_at,agent.shared_environment,agent.wake_mode,agent.generation,agent.capabilities,agent.availability]));
  const snoozed = task=>Number(task.thread?.snoozed_until || 0)>Date.now()/1000;
  const editing = root=>Boolean(root?.querySelector('form[data-dirty="1"],form[data-busy="1"]') || (root?.contains(doc.activeElement) && doc.activeElement?.closest("form")));
  const interrupted = ()=>new DOMException("Space changed","AbortError");
  async function request(path,options={}) {const before=key();const data=await api(path,options);if(before!==key())throw interrupted();return data;}
  function reportError(error,write=false) {
    if(error?.name === "AbortError")return;
    if(error?.status === 409)notice("任务状态已经变化，请刷新后再试。",true);
    else if(error?.status === 401 || error?.status === 403)notice("没有权限做这个操作。",true);
    else if(error?.status === 0 || error instanceof TypeError)notice(write ? "没收到服务器的回复，操作可能已经生效，请刷新看看。" : "连不上服务器，请稍后刷新。",true);
    else notice(error?.status ? "没有成功，请检查填写的内容后重试。" : error?.message || "没有成功，请稍后重试。",true);
  }
  // A detached form cannot post after a switch, and two controls cannot decide the same task at once.
  // 切换后旧表单不能再提交，同一任务的多个控件也不能同时作决定。
  async function decide(task, path, body, message,committed) {
    if (state.task!==task || state.taskId!==task.id || key()!==renderedContext || !canWrite() || writing) throw interrupted();
    if(refreshRequired){notice(t("refreshBefore"),true);return;}
    const pending={},query=searches.get("tasks");
    const position=state.filter==="needs" ? query?.visible?.indexOf(task.id) ?? -1 : -1;
    const filterText=query?.control.value;
    writing=pending;
    try {
      await request(`/api/v4/tasks/${encodeURIComponent(task.id)}/${path}`,{method:"POST",body});
      committed?.();
      timeline=null;
      notice(message);
      await loadTasks(state.task===task);
    } catch(error) {
      // A lost reply cannot safely be repeated until the current decision has been read again.
      // 回包丢失时，先重新读取当前可用的操作，不能重复发送。
      if(state.task===task && key()===renderedContext && (error?.status===0 || error instanceof TypeError || error?.status>=500)) {
        refreshRequired=true;previousDetail="";
      }
      throw error;
    } finally {
      if(writing===pending)writing=null;
    }
    // Only an explicit "Needs you" queue advances. Read the next full record and
    // focus its title so a second Enter cannot accept a different person's result.
    // 仅在用户主动筛选待处理时前进。焦点停在标题，双击或连按回车不能操作下一单。
    if(position>=0 && state.filter==="needs" && query===searches.get("tasks") && query.control.value===filterText
      && state.task?.id===task.id && state.taskId===task.id && !query.visible.includes(task.id) && query.visible.length && !editing(detail())
      && key()===renderedContext && threadOf(state.task).phase!=="needs_you") {
      const id=query.visible[Math.min(position,query.visible.length-1)];
      try {await openTask(id,{focusTitle:true});}catch(error){reportError(error);}
    }
  }
  function action(button,handler,write=true) {
    button.type="button";
    button.addEventListener("click",async()=>{
      if(button.disabled || button.isConnected===false)return;
      const before=key();button.disabled=true;
      try{await handler();}catch(error){if(before===key()){reportError(error,write);if(error?.status===409 && state.taskId)await loadTask(true).catch(()=>{});}}
      finally{button.disabled=false;}
    });return button;
  }
  function bind(form,handler,after) {
    form.addEventListener("input",event=>{if(!form.dataset.busy && event?.target?.type!=="search"){form.dataset.dirty="1";delete form.dataset.requestId;}});
    form.addEventListener("submit",async event=>{
      event.preventDefault();if(form.dataset.busy || form.isConnected===false)return;
      const before=key();form.dataset.busy="1";
      const controls=[...form.elements].filter(el=>"disabled" in el),disabled=controls.map(el=>el.disabled);
      controls.forEach(el=>el.disabled=true);
      try{await handler(form);delete form.dataset.dirty;}
      catch(error){if(before===key()){reportError(error,true);if(error?.status===409 && state.taskId)await loadTask(true).catch(()=>{});}}
      finally{delete form.dataset.busy;controls.forEach((el,i)=>el.disabled=disabled[i]);after?.();}
    });
  }
  function disclosure(title,text) {const details=node("details","","or-disclosure");details.append(node("summary",title),node("p",text,"hint"));return details;}
  /**
   * Select a block of text, so it can be copied by hand on a page that has no clipboard.
   *
   * 选中一段文字，这样在没有剪贴板的页面上，也可以手动复制。
   */
  function selectText(el) {
    const selection=(doc.defaultView || globalThis).getSelection?.(),range=doc.createRange?.();
    if(!selection || !range)return false;
    range.selectNodeContents(el);selection.removeAllRanges();selection.addRange(range);return true;
  }
  /**
   * A command to paste into a terminal: what it is for, the text itself, and a button that copies it.
   *
   * 要粘贴进终端的命令：它是做什么用的、文本本身，以及一个复制它的按钮。
   */
  function commandBox(name,about,text) {
    const row=node("div","","or-command"),control=node("pre",text,"or-command-text");
    control.tabIndex=0;control.setAttribute("aria-label",name);
    row.append(node("p",about,"hint"),control,action(node("button","复制命令","ghost"),async()=>{
      if(globalThis.navigator?.clipboard){await globalThis.navigator.clipboard.writeText(text);notice("已复制命令。");}
      else notice(selectText(control) ? "命令已选中，请复制。" : "这里复制不了，请手动选中上面的命令。");
    }));
    return row;
  }
  function secretDialog(data,agent) {
    if(!data.worker_token) {notice("连接已保存，但没有返回凭据。可以在这个 Agent 下重新生成。",true);return;}
    const connection=data.connection || {};
    if(HOST_KINDS.has(agent.kind)) {
      const commands=hostCommands(agent.kind,connection);
      const notes=[HOST_NOTES[agent.kind],HOST_INSTALL];
      if(!commands) {
        showSecret(`${agent.name} · 连接凭据`,data.worker_token,"凭据只显示这一次，请先复制。",
          [NO_COMMAND,"要换凭据，点「重新生成连接凭据」。",...notes].join("\n\n"));
        return;
      }
      showSecret(`${agent.name} · 连接凭据`,data.worker_token,"凭据只显示这一次，关掉就看不到了。按下面的命令，把你的电脑接进来。",
        [...notes,"以后重新启动，不用再连接：在这个连接的「接入指引与地址」里复制第二条命令。"].join("\n"),
        {command:{label:"在要干活的电脑上，先 cd 到你的 Git 项目（不能有没提交的改动），再运行这条。它会停下来等凭据：点最下面的「复制」，粘贴进去，按回车。",text:commands.first}});
      return;
    }
    const lines=[wakeDescription(agent)];
    lines.push("把凭据存成 Bearer Token，再用下面的地址接入。地址也能在 Agent 卡片的「接入指引」里再看。");
    for(const [name,labelText] of [["mcp_url","MCP 地址"],["openapi_url","OpenAPI 地址"],["bridge_url","Python Bridge 下载地址"]])if(typeof connection[name] === "string")lines.push(`${labelText}：${connection[name]}`);
    showSecret(`${agent.name} · 连接凭据`,data.worker_token,"只显示这一次，请先复制。",lines.join("\n\n"));
  }

  function clear() {
    dismissReader(false);
    state.generation++;state.agentsRead++;state.tasksRead++;state.detailRead++;
    searches.clear();managed.clear();answers.clear();
    timeline=null;focusTarget=null;titleNode=null;writing=null;renderedContext="";previousDetail="";summaries=true;refreshRequired=false;unresolvedPlan=null;opened.clear();stepDrafts.clear();seatDrafts.clear();
    state.filter="all";state.agents=[];state.members=[];state.lastTasks=[];state.task=null;state.taskId=null;state.steps=[];state.agentFormBuilt=false;state.taskFormBuilt=false;state.taskAgentsSignature="";state.connections.clear();state.openConnections.clear();state.progress.clear();state.occupancies.clear();state.openOccupancies.clear();
    if(composeRoot){composeRoot.replaceChildren();return;}
    for(const id of ["agents-list","agent-create-content","collaboration-compose-content","collaboration-list","collaboration-detail","thread-filter"])get(id)?.replaceChildren();
    if(detail()){detail().hidden=true;detail().onkeydown=null;}
    if(get("agent-create"))get("agent-create").open=false;
    agentFormCaption();
    if(get("collaboration-compose"))get("collaboration-compose").open=false;
  }

  // Keep the same input mounted during filtering and refresh, including IME composition.
  // 输入法组词与队列刷新期间，检索框不参与列表重绘。
  function searchBox(hint,onChange,first,close) {
    const wrap=node("label","","or-search"),control=input("",{type:"search",placeholder:hint,maxLength:120});
    control.autocomplete="off";control.spellcheck=false;
    control.setAttribute("aria-label",hint);
    wrap.append(createProductIcon(doc,"search"),control);
    control.addEventListener("input",()=>onChange(control.value));
    control.addEventListener("keydown",event=>{
      if(event.isComposing || event.defaultPrevented)return;
      if(event.key==="Escape" && (control.value || close)) {
        event.preventDefault();event.stopPropagation();
        if(control.value){control.value="";onChange("");}
        else close();
      } else if(["ArrowDown","Enter"].includes(event.key)) {
        event.preventDefault();first()?.focus?.();
      }
    });
    return {wrap,control};
  }
  function searchView(kind,root,refresh) {
    if(searches.has(kind))return searches.get(kind);
    const items=node("div","",kind==="tasks" ? "or-filters" : "or-directory");
    const result=node("span","","sr-only");
    result.setAttribute("role","status");
    const view=searchBox(t(kind==="tasks" ? "findTasks" : "findAgents"),()=>{
      if(searches.get(kind)===view)view.refresh();
    },()=>view.first);
    root.replaceChildren(view.wrap,items,result);
    Object.assign(view,{items,result,first:null,refresh});
    searches.set(kind,view);
    return view;
  }
  function focusSearch(kind) {
    const view=searches.get(kind);
    if(!view || view.wrap.hidden || view.control.isConnected===false || view.control.closest?.("[hidden]"))return false;
    view.control.focus?.();view.control.select?.();return true;
  }
  function matchesAgent(matches,agent) {
    return matches(shortAgentName(agent.name,agent.id),agent.id,AGENT_KINDS[agent.kind],actorName(agent.owner_id));
  }
  async function loadAgents() {
    const serial=++state.agentsRead;
    const [agents,members]=await Promise.all([request("/api/v4/agents"),request("/api/v3/members")]);
    if(serial!==state.agentsRead)return;
    state.agents=agents.agents || [];state.members=members.members || [];
    if(!editing(get("agents-list")))renderAgents();
    if(!state.agentFormBuilt)renderAgentForm();
  }
  function renderAgents() {
    const view=searchView("agents",get("agents-list"),filterAgents);
    const list=view.items;
    list.replaceChildren();view.wrap.hidden=!state.agents.length;
    const duplicates=duplicateConnections(state.agents),rows=[],scope=key();
    get("agent-create").hidden=!canWrite();
    for(const agent of state.agents) {
      const card=node("article","","or-agent-card");
      const head=node("div","","or-agent-head"),copy=node("div","","or-agent-copy");
      const name=shortAgentName(agent.name,agent.id);
      const identity=[AGENT_KINDS[agent.kind] || t("connection"),actorName(agent.owner_id),duplicates.has(agent.id) && agent.id];
      copy.append(node("h2",name),node("p",identity.filter(Boolean).join(" · "),"hint"));
      const availability=connectionStatus(agent,Date.now()/1000,locale);
      const presence=node("span",availability,"or-presence");
      presence.dataset.unavailable=String(!usable(agent));
      head.append(createAgentAvatar(doc,agent.kind,"or-avatar"),copy,presence);card.append(head);
      let primary=null;
      if(onOpenTasks && canWrite()) {
        primary=action(node("button",t("assign"),"ghost or-assign"),async()=>{
          if(scope!==key() || !canWrite() || !list.contains(card) || !usable(agent))return;
          const selected={id:agent.id,owner:agent.owner_id,generation:agent.generation};
          if(await onOpenTasks()===false || scope!==key() || !canWrite())return;
          const current=agentById(selected.id);
          if(!usable(current) || current.owner_id!==selected.owner || current.generation!==selected.generation) {
            notice(t("pinned_agent_unavailable"),true);return;
          }
          startAssignment("single","",current);
        },false);
        primary.disabled=!usable(agent);
        primary.setAttribute("aria-label",t("assignTo",duplicates.has(agent.id) ? `${name} · ${agent.id}` : name));
        head.append(primary);
      }
      const body=node("div","","or-agent-body");
      if(owns(agent)) {
        const manage=node("button","","ghost or-manage");manage.type="button";
        manage.setAttribute("aria-label",t("manageConnection")+" · "+name);manage.title=t("manageConnection");
        manage.append(createProductIcon(doc,"chevronDown"));
        const expand=open=>{
          body.hidden=!open;manage.setAttribute("aria-expanded",String(open));
          if(open)managed.add(agent.id);else managed.delete(agent.id);
        };
        expand(managed.has(agent.id));
        manage.addEventListener("click",()=>{if(scope===key() && list.contains(card))expand(body.hidden);});
        head.append(manage);
        if(!primary || primary.disabled)primary=manage;
      }
      card.append(body);rows.push({agent,card,primary});
      const sharing=owns(agent) ? (agent.allowed_actor_ids?.length ? t("allowedMembers",agent.allowed_actor_ids.length) : t("selfOnly")) : t("sharedToYou");
      body.append(node("p",[sharing,agent.last_seen_at && `最近响应 ${when(agent.last_seen_at)}`].filter(Boolean).join(" · "),"muted"));
      body.append(node("p",wakeDescription(agent),"or-connection-note"));
      if(owns(agent) && !agent.revoked_at && agent.state !== "revoked")body.append(connectionGuide(agent));
      if(canWrite() && owns(agent))body.append(occupancyGuide(agent));
      if(canWrite() && owns(agent) && !agent.revoked_at && agent.state !== "revoked") {
        const actions=node("div","","actions");
        if(isAdmin() || !Object.keys(agent.secret_env || {}).length)actions.append(action(node("button",t("clickToEdit"),"ghost"),async()=>{
          const data=await request(`/api/v4/agents/${encodeURIComponent(agent.id)}`);renderAgentForm(data.agent || agent);get("agent-create").open=true;get("agent-create").scrollIntoView?.({behavior:motionBehavior(),block:"start"});
        }));else body.append(node("p","此连接含实例环境配置，修改需要实例管理员权限。","hint"));
        actions.append(action(node("button","重新生成连接凭据","ghost"),async()=>{
          if(!confirmAction(`重新生成 ${agent.name} 的连接凭据？原凭据会马上失效。`))return;
          const data=await request(`/api/v4/agents/${encodeURIComponent(agent.id)}/token`,{method:"POST",body:{}});
          secretDialog(data,data.agent || agent);await loadAgents();
        }));
        actions.append(action(node("button","撤销连接","ghost danger"),async()=>{
          if(!confirmAction(`撤销 ${agent.name}？它以后不能再领任务。`))return;
          await request(`/api/v4/agents/${encodeURIComponent(agent.id)}/revoke`,{method:"POST",body:{}});notice("已撤销。");await loadAgents();
        }));body.append(actions);
      }
      list.append(card);
    }
    function filterAgents() {
      const matches=labelMatcher(view.control.value);
      let count=0;
      view.first=null;
      for(const {card,agent,primary} of rows) {
        card.hidden=!matchesAgent(matches,agent);
        if(card.hidden)continue;
        count++;
        if(primary && !primary.disabled)view.first ||= primary;
      }
      view.result.className=count || !rows.length ? "sr-only" : "empty";
      view.result.textContent=!rows.length ? "" : count ? t("resultCount",count) : t("noResults");
    }
    view.refresh=filterAgents;filterAgents();
    if(!state.agents.length) {
      const empty=node("section","","empty");empty.append(node("h3","还没有连接助手"),node("p","把你已有的 Grok、Muse 或其他 Agent 连进来，就可以把任务分给它们做。"));
      if(canWrite()) empty.append(action(node("button","连接第一个助手","primary"),async()=>{get("agent-create").open=true;get("agent-create-content").querySelector("input")?.focus?.();}));
      list.append(empty);
    }
  }
  function occupancyGuide(agent) {
    const ownerScope=key(),details=node("details","","or-disclosure"),content=node("div");details.open=state.openOccupancies.has(agent.id);
    details.append(node("summary","处理占用与失联"),content);
    async function refreshOccupancy() {
      const response=await request(`/api/v4/agents/${encodeURIComponent(agent.id)}/occupancy`);
      const keep=(record,fields)=>Object.fromEntries(fields.filter(field=>field in record).map(field=>[field,record[field]]));
      state.occupancies.set(agent.id,{
        attempts:(response.attempts || []).map(row=>keep(row,["task_id","step_id","attempt_id","state","desired_state","can_confirm_stopped"])),
        wakes:(response.wakes || []).map(row=>keep(row,["task_id","wake_id","state","can_confirm_stopped"])),
      });render();
    }
    function render() {
      const data=state.occupancies.get(agent.id);content.replaceChildren();
      content.append(node("p","这个连接正在占用的任务。到远端确认停了以后，在这里释放。","hint"));
      if(!data){content.append(node("p","正在读取占用状态…","hint"));return;}
      if(!data.attempts.length && !data.wakes.length)content.append(node("p","没有待处理的占用。","hint"));
      for(const [kind,rows] of [["attempt",data.attempts],["wake",data.wakes]])rows.forEach((row,index)=>{
        const record=node("section","","or-occupancy-record"),isWake=kind==="wake";
        const labelText=isWake ? wakeStatus(row).label : row.desired_state==="cancel" && row.state!=="uncertain" ? "取消待确认" : statusLabel(row.state);
        record.append(node("h3",`${isWake ? "触发" : "执行"} ${index+1} · ${labelText}`));
        if(!row.can_confirm_stopped || !canWrite()){record.append(node("p","暂时不能在这里释放，请先到远端确认状态。","hint"));content.append(record);return;}
        const form=node("form");
        const submit=node("button",isWake ? "确认触发已结束" : "确认执行已停止","danger");submit.type="submit";form.append(submit);
        bind(form,async()=>{
          const base=`/api/v4/tasks/${encodeURIComponent(row.task_id)}`;
          await request(isWake ? `${base}/wakes/${encodeURIComponent(row.wake_id)}/stopped` : `${base}/stopped`,{method:"POST",body:isWake ? {note:STOPPED_NOTE} : {step_id:row.step_id,attempt_id:row.attempt_id,note:STOPPED_NOTE}});
          notice("已释放占用。要继续的话，请重新建一个计划。");await refreshOccupancy();
        });record.append(form);content.append(record);
      });
      content.append(action(node("button","刷新占用状态","ghost"),refreshOccupancy));
    }
    details.addEventListener("toggle",async()=>{
      if(ownerScope!==key() || details.isConnected===false)return;
      if(!details.open){state.openOccupancies.delete(agent.id);return;}
      state.openOccupancies.add(agent.id);render();
      try{await refreshOccupancy();}catch(error){if(ownerScope===key()){content.replaceChildren(node("p","占用状态暂不可用，收起后重新打开可重试。","hint"));reportError(error);}}
    });if(details.open)render();return details;
  }
  function connectionGuide(agent) {
    const ownerScope=key();
    const details=node("details","","or-disclosure");details.open=state.openConnections.has(agent.id);
    const content=node("div");details.append(node("summary","接入指引与地址"),content);
    const render=()=>{
      const connection=state.connections.get(agent.id);content.replaceChildren();
      const host=HOST_KINDS.has(agent.kind);
      content.append(node("p",host ? "在要干活的电脑上，用 pa 命令行接入。" : "在执行环境里选一种接入方式，把凭据存成 Bearer Token。","hint"));
      if(!host)content.append(node("p",wakeDescription(agent),"hint"));
      if(!connection){content.append(node("p","正在读取接入地址…","hint"));return;}
      const addresses=["mcp_url","openapi_url","bridge_url"].some(name=>connection[name]);
      let more=content;
      if(host) {
        const commands=hostCommands(agent.kind,connection);
        if(commands)content.append(
          commandBox("第一次的命令","第一次：先 cd 到你的 Git 项目（不能有没提交的改动），再运行这条。它会停下来等凭据：粘贴进去，按回车。",commands.first),
          commandBox("以后的命令","以后：这台电脑已经连接过，直接开始接任务。",commands.again));
        else content.append(node("p",NO_COMMAND,"hint"));
        content.append(node("p",HOST_NOTES[agent.kind],"hint"),node("p","凭据只在创建时显示一次。丢了就点「重新生成连接凭据」。","hint"),node("p",HOST_INSTALL,"hint"));
        if(!addresses)return;
        more=node("details","","or-disclosure");more.append(node("summary","其他接入方式：MCP、OpenAPI、Python 脚本"));content.append(more);
      }
      const copyField=(title,text)=>{
        const row=node("div","","or-address"),control=input("",{value:text,maxLength:4000});control.readOnly=true;control.setAttribute("aria-label",title);
        row.append(label(title,control),action(node("button","复制","ghost"),async()=>{
          if(globalThis.navigator?.clipboard){await globalThis.navigator.clipboard.writeText(text);notice(`已复制${title}。`);}
          else {control.focus?.();control.select?.();notice("地址已选中，请复制。");}
        }));return row;
      };
      for(const [fieldName,title] of [["mcp_url","支持 MCP：添加此服务器"],["openapi_url","支持 HTTP 工具：导入此 OpenAPI"],["bridge_url","支持 Python：下载独立 Bridge 脚本"]]) {
        if(typeof connection[fieldName] === "string")more.append(copyField(title,connection[fieldName]));
      }
      const schemaPath=`/api/v4/agents/${encodeURIComponent(agent.id)}/openapi.json`;
      if(connection.openapi_download_path===schemaPath && downloadArtifact) {
        more.append(action(node("button","下载 OpenAPI 定义","ghost"),async()=>downloadArtifact(schemaPath,`${agent.name}-openapi.json`)));
        more.append(node("p","读取这个地址需要 Bearer 凭据。也可以下载定义文件，导入到 Muse 这类支持导入的工具里。","hint"));
      }
      if(connection.bridge_url)more.append(node("p","下载后运行 python bridge.py --help 查看用法。","hint"));
      if(typeof connection.instructions === "string") {
        const instructions=node("details","","or-disclosure");instructions.append(node("summary","给执行 Agent 的协议说明"),node("pre",connection.instructions));more.append(instructions);
      }
      if(!addresses)content.append(node("p","接入地址暂不可用，请刷新后重试。","hint"));
    };
    details.addEventListener("toggle",async()=>{
      if(ownerScope!==key() || details.isConnected===false)return;
      if(!details.open){state.openConnections.delete(agent.id);return;}
      state.openConnections.add(agent.id);render();
      if(state.connections.has(agent.id))return;
      const before=key();
      try {
        const response=await request(`/api/v4/agents/${encodeURIComponent(agent.id)}`);
        const connection={};for(const name of ["base_url","agent_id","space_id","mcp_url","openapi_url","openapi_download_path","bridge_url","instructions"])if(typeof response.connection?.[name]==="string")connection[name]=response.connection[name];
        state.connections.set(agent.id,connection);render();
      }catch(error){if(before===key()){content.replaceChildren(node("p","接入地址读取失败。收起后再打开可重试。","hint"));reportError(error);}}
    });
    if(details.open)render();return details;
  }
  function agentFormCaption(editAgent=null) {
    const summary=get("agent-create-summary");
    if(!summary)return;
    const caption=editAgent ? `${t("clickToEdit")} · ${editAgent.name}` : t("connect");
    summary.lang=locale;
    summary.setAttribute("aria-label",caption);
    if(!editAgent && caption!==t("connectCompact")) {
      summary.replaceChildren(node("span",caption,"or-connect-full"),node("span",t("connectCompact"),"or-connect-short"));
    } else summary.textContent=caption;
  }
  function renderAgentForm(editAgent=null) {
    state.agentFormBuilt=true;const root=get("agent-create-content");root.replaceChildren();
    agentFormCaption(editAgent);
    if(!canWrite())return;
    const form=node("form");form.id="agent-create-form";form.lang=locale;
    const kind=select("kind",Object.entries(AGENT_KINDS));
    const name=input("name",{required:true,maxLength:100,placeholder:"例如：我的 Grok 研究助手"});
    const profile=node("div","","or-route-filters");
    profile.append(label(t("assistantName"),name),label(t("assistantKind"),kind));
    const mode=select("wake_mode",[["manual","手动领取"]]);const modeLabel=label(t("pickupMode"),mode),guidance=node("p","","or-connection-note");
    form.append(profile,modeLabel,guidance);
    const shared=check("shared_environment","使用助手原有的运行环境",true);
    form.append(shared.el);
    const sharing=node("details","","or-options"),caption=node("summary"),summary=node("span","","or-setting-value");
    const grants=[];
    const updateSharing=()=>{
      const total=grants.filter(control=>control.checked).length;
      summary.textContent=total ? t("allowedMembers",total) : t("selfOnly");
      summary.dataset.shared=String(total>0);
    };
    caption.append(node("span",t("canUse")),summary);sharing.append(caption);
    for(const member of state.members) {
      const id=member.principal_id || member.id;
      if(id===context().me?.principal?.id || member.role==="viewer")continue;
      const choice=check("allowed_actor_ids",member.display_name || t("member"),editAgent?.allowed_actor_ids?.includes(id));
      choice.control.value=id;sharing.append(choice.el);grants.push(choice.control);
      choice.control.addEventListener("change",updateSharing);
    }
    updateSharing();
    if(grants.length)sharing.open=grants.some(control=>control.checked);
    const declarations=agentDeclarations(doc,editAgent?.capabilities);
    form.append(node("p",t("owner",context().me?.principal?.display_name || t("me")),"hint"));
    if(grants.length)form.append(sharing);
    form.append(declarations.element);
    let envDetails=null;
    if(isAdmin()) {
      envDetails=node("details","","or-disclosure");envDetails.append(node("summary","已配置 Grok Routine？填写服务器环境变量名"));
      const url=input("webhook_url_env",{placeholder:"GROK_ROUTINE_URL",maxLength:128}),secret=input("webhook_key_env",{placeholder:"GROK_ROUTINE_KEY",maxLength:128});
      url.pattern=secret.pattern="[A-Za-z_][A-Za-z0-9_]{0,127}";url.autocomplete=secret.autocomplete="off";
      envDetails.append(node("p","填服务器上已设置的环境变量名。Routine 需要网址和认证密钥两个变量。","hint"),label("Routine 网址的环境变量名",url),label("认证密钥的环境变量名",secret));form.append(envDetails);
    } else form.append(node("p","要用 Routine 触发，需要实例管理员来配置。","hint"));
    const refreshMode=()=>{
      guidance.textContent=createDescription({kind:kind.value,wake_mode:mode.value});
      if(envDetails){const required=mode.value==="grok_routine";envDetails.open=required;field(form,"webhook_url_env").required=required;field(form,"webhook_key_env").required=required;}
    };
    const refreshKind=()=>{
      const options=kind.value==="muse" ? [["manual","手动领取"],["native_schedule","使用 Muse 已有原生定时任务"]] : kind.value==="grok" && isAdmin() ? [["manual","手动领取"],["grok_routine","使用已配置的 Grok Routine"]] : [["manual","由执行端主动领取"]];
      const replacement=select("wake_mode",options);mode.replaceChildren(...replacement.children);mode.value=options[0][0];
      shared.control.checked=["grok","muse"].includes(kind.value);
      shared.control.disabled=kind.value==="grok";
      if(envDetails){envDetails.hidden=kind.value!=="grok";envDetails.open=false;field(form,"webhook_url_env").value="";field(form,"webhook_key_env").value="";}
      refreshMode();
    };
    kind.addEventListener("change",refreshKind);mode.addEventListener("change",refreshMode);refreshKind();
    if(editAgent) {
      name.value=editAgent.name;kind.value=editAgent.kind;refreshKind();kind.disabled=true;mode.value=editAgent.wake_mode || "manual";
      shared.control.checked=nativeShared(editAgent);
      if(envDetails){field(form,"webhook_url_env").value=editAgent.secret_env?.webhook_url || "";field(form,"webhook_key_env").value=editAgent.secret_env?.webhook_key || "";}refreshMode();
      form.append(node("p","保存后，这个 Agent 的旧计划会失效。","or-attention"));
    }
    const submit=node("button",editAgent ? "保存修改" : "保存连接并生成凭据","primary");submit.type="submit";form.append(submit);
    if(editAgent)form.append(action(node("button","取消编辑","ghost"),async()=>{renderAgentForm();get("agent-create").open=false;}));
    bind(form,async()=>{
      const secret_env=isAdmin() && kind.value==="grok" ? secretReferences(field(form,"webhook_url_env").value,field(form,"webhook_key_env").value) : {};
      if(mode.value==="grok_routine" && (!secret_env.webhook_url || !secret_env.webhook_key))throw new Error("请填写 Routine 网址和认证密钥对应的环境变量名，或改用手动领取。");
      const allowed_actor_ids=[...form.elements].filter(el=>el.name==="allowed_actor_ids" && el.checked).map(el=>el.value);
      const body={name:name.value.trim(),kind:kind.value,allowed_actor_ids,shared_environment:shared.control.checked,capabilities:declarations.read(),secret_env,wake_mode:mode.value};
      const data=await request(editAgent ? `/api/v4/agents/${encodeURIComponent(editAgent.id)}` : "/api/v4/agents",{method:editAgent ? "PATCH" : "POST",body});
      if(!editAgent)secretDialog(data,data.agent || body);get("agent-create").open=false;state.agentFormBuilt=false;await loadAgents();notice(editAgent ? "连接已更新，旧计划已失效。" : "连接已保存。在助手那边配好以后就能领取任务。");
    });root.append(form);
  }

  async function readQueue() {
    if(summaries) {
      try{return await request("/api/v4/tasks?view=summary");}
      catch(error) {
        // A legacy server may reject the optional parameter. Never retry access or network failures.
        // 旧版服务器可能拒绝可选参数。鉴权或网络异常不降级重试。
        if(![400,404,422].includes(error?.status))throw error;
        summaries=false;
      }
    }
    return request("/api/v4/tasks");
  }
  // Answers are memory-only. A task ID and a question ID alone can outlive an attempt.
  // 答复只留在当前界面的内存里，不能带到同一问题的新执行或新授权。
  function questionKey(task,question) {
    if(!task || !question?.id || !canManageTask(task) || !canAnswer(task,question))return "";
    const step=task.steps?.find(item=>item.id===question.step_id);
    return JSON.stringify([key(),task.id,task.revision,task.plan_hash,question.id,question.step_id,question.attempt_id,
      step?.agent_id,step?.agent_owner_id,step?.generation,step?.agent_generation,step && currentAttempt(step)?.id]);
  }
  function pruneAnswers(tasks) {
    if(!answers.size)return;
    const allowed=new Set(tasks.flatMap(task=>(task.questions || []).map(question=>questionKey(task,question))));
    for(const id of answers.keys())if(!allowed.has(id))answers.delete(id);
  }
  function wouldLoseEdits(root) {
    return [...root.querySelectorAll('form[data-dirty="1"],form[data-busy="1"]')].some(form=>
      form.dataset.busy || !form.dataset.answerSaved);
  }
  // Keep drafts across ordinary progress, but drop an obsolete decision with its old attempt.
  // 普通进展不会抹掉草稿，旧执行或权限失效时撤下对应操作。
  function lostDecision(task,listed) {
    if(!task?.delivery)return false;
    if(!deliveryOf(listed) || task.revision!==listed.revision || task.plan_hash!==listed.plan_hash
      || (decisionOpen(task) && !decisionOpen(listed)) || (task.can_manage && !listed.can_manage)
      || (task.can_approve && !listed.can_approve))return true;
    for(const step of task.steps || []) {
      const flags=["can_accept","can_reject","can_record_stop","can_confirm_stopped"].filter(key=>step[key]);
      if(!flags.length)continue;
      const current=listed.steps?.find(item=>item.id===step.id);
      if(!current || flags.some(key=>!current[key]) || step.generation!==current.generation
        || step.agent_generation!==current.agent_generation || step.agent_owner_id!==current.agent_owner_id
        || currentAttempt(step)?.id!==(currentAttempt(current)?.id || current.current_attempt))return true;
    }
    return task.questions?.some(q=>canAnswer(task,q) && !listed.questions?.some(item=>item.id===q.id
      && questionKey(task,q) && questionKey(task,q)===questionKey(listed,item)))
      || task.wakes?.some(w=>w.can_confirm_stopped && !listed.wakes?.some(item=>item.id===w.id && item.can_confirm_stopped));
  }
  async function loadTasks(force=false) {
    const serial=++state.tasksRead;
    const [tasks,agents,members]=await Promise.all([readQueue(),request("/api/v4/agents"),request("/api/v3/members")]);
    if(serial!==state.tasksRead)return;
    state.agents=agents.agents || [];state.members=members.members || [];
    const previous=state.lastTasks.find(task=>task.id===state.taskId);
    const currentList=(tasks.tasks || []).filter(task=>!task.space_id || task.space_id===context().space)
      .map(task=>taskForRole(task,context().me?.role));
    pruneAnswers(currentList);
    renderTaskList(currentList);
    get("collaboration-compose").hidden=!canWrite();
    updateForm();
    if(!state.taskId)return;
    const current=state.lastTasks.find(task=>task.id===state.taskId);
    if(!current){closeTask(false);return;}
    const stale=lostDecision(state.task,current) || Boolean(reader && reader.binding!==readingKey(current,reader.stepId));
    if(stale) {
      dismissReader(false);
      renderedContext="";
      if(!writing && editing(detail()))notice(t("decisionChanged"),true);
    }
    if(!force && !stale && !refreshRequired) {
      if(editing(detail()) || reader)return;
      // A summary is enough for an unchanged, settled task. Never substitute it for a detail.
      // 已结束任务的摘要没变时保留详情，摘要本身不替代详情。
      if(previousDetail && deliveryOf(current) && TASK_TERMINAL.has(current.state)
          && JSON.stringify(previous)===JSON.stringify(current) && renderedContext===key())return;
    }
    await loadTask(force || stale || refreshRequired);
  }
  function updateForm() {
    if(!state.taskFormBuilt)renderTaskForm();
    else if(state.taskAgentsSignature!==choicesSignature() && !formRoot().querySelector("form")?.dataset.busy) {
      const form=formRoot().querySelector("form");
      const active=form?.contains(doc.activeElement) ? doc.activeElement : null;
      const draft=form ? {
        kind:field(form,"task_kind").value,maxCost:field(form,"max_cost").value,recent:field(form,"require_recent").checked,
        title:field(form,"title").value,manualTitle:form.dataset.manualTitle,prompt:field(form,"prompt").value,
        acceptance:field(form,"acceptance").value,mode:field(form,"mode").value,timeout_s:field(form,"timeout_s").value,
        visibility:field(form,"space_visibility")?.checked,expanded:form.querySelector(".or-options")?.open,
        reuse:form.dataset.reuse,dirty:form.dataset.dirty,requestId:form.dataset.requestId,
      } : null;
      const count=state.steps.length;
      state.steps=state.steps.filter(step=>state.agents.some(agent=>agent.id===step.agent_id && !agent.revoked_at && agent.state!=="revoked"));
      if(draft && state.steps.length!==count)delete draft.requestId;
      renderTaskForm(draft);
      if(active?.name) {
        const fresh=field(activeForm(),active.name);
        fresh?.focus?.({preventScroll:true});
        if(active.selectionStart!=null)fresh?.setSelectionRange?.(active.selectionStart,active.selectionEnd);
      }
    }
  }
  function renderFilter(counts,total) {
    const bar=get("thread-filter");
    const view=searchView("tasks",bar,()=>renderTaskList(state.lastTasks));
    const focused=bar.contains(doc.activeElement) ? doc.activeElement?.dataset?.filter : null;
    bar.hidden=!total;
    const buttons=[];
    bar.setAttribute("aria-label",t("filter"));bar.lang=locale;
    const order=counts.needs && state.lastTasks.some(deliveryOf) ? ["needs","all","archived"] : THREAD_FILTERS;
    for(const id of order) {
      const text=t(id);
      if(id!=="all" && !counts[id] && state.filter!==id)continue;
      const button=node("button",id==="all" ? text : `${text} ${counts[id]}`,state.filter===id ? "selected" : "");
      button.type="button";button.dataset.filter=id;button.setAttribute("aria-pressed",String(state.filter===id));
      button.addEventListener("click",()=>{state.filter=id;renderTaskList(state.lastTasks);});
      buttons.push(button);
    }
    view.items.replaceChildren(...buttons);
    if(focused)buttons.find(button=>button.dataset.filter===focused)?.focus?.({preventScroll:true});
    return view;
  }
  function renderTaskList(tasks) {
    state.lastTasks=tasks;
    let view=arrangeThreads(tasks,state.filter);
    if(state.filter!=="all" && !view.counts[state.filter]){state.filter="all";view=arrangeThreads(tasks,"all");}
    const search=renderFilter(view.counts,tasks.length),query=search.control.value.trim();
    const matches=labelMatcher(query);
    const shown=query ? view.shown.filter(task=>matches(task.title,taskLabel(task),swarmLabel(task,locale),
      ...(task.steps || []).flatMap(step=>[step.agent_name,agentById(step.agent_id)?.name,AGENT_KINDS[step.agent_kind]]))) : view.shown;
    search.visible=shown.map(task=>task.id);
    search.result.textContent=query ? t("resultCount",shown.length) : "";
    search.first=null;
    const root=get("collaboration-list");
    const previousTop=root.scrollTop;
    const focusedTask=root.contains(doc.activeElement) ? doc.activeElement?.closest("button")?.dataset.taskId : null;
    root.replaceChildren();
    const rows=[];
    let lastGroup=0;
    const grouped=state.filter==="all" && new Set(shown.map(task=>PHASE_RANK[threadOf(task).phase] ?? 1)).size>1;
    for(const task of shown) {
      const thread=threadOf(task,locale),tone=toneOf(task,thread),progress=progressOf(task),who=whoOf(task,"agent",locale),stamp=task.updated_at || task.created_at;
      const group=PHASE_RANK[thread.phase] ?? 1;
      if(grouped && lastGroup!==group) {
        root.append(node("h3",t(["needs","inProgress","finished"][group]),"or-group-heading"));
        lastGroup=group;
      }
      const button=node("button","","task-card");button.dataset.taskId=task.id;button.dataset.tone=tone;button.classList.toggle("selected",state.taskId===task.id);
      // A row says what the chat's task panel says, in the same words: where the task stands, who has it, how long ago.
      // 一行说的，和聊天里的任务面板说的一样，用的也是同样的话：任务处在哪、谁在做、多久以前。
      const copy=node("span","","task-copy"),sub=node("span","","task-sub");
      sub.append(node("span",taskLabel(task),"task-state"));
      const team=swarmLabel(task,locale);
      if(team || who.label)sub.append(node("span",team || who.label,"task-who"));
      if(task.visibility==="space")sub.append(node("span",locale==="zh-CN" ? "项目可见" : t("space")));
      if(snoozed(task))sub.append(node("span","提醒推迟中"));
      const wake=(task.wakes || []).find(item=>item.claimed_at==null && ["failed","uncertain"].includes(item.state));if(wake)sub.append(node("span",wakeStatus(wake).label));
      const ago=(locale==="zh-CN" && agoLabel(Number(stamp),Date.now()/1000)) || when(stamp);if(ago)sub.append(node("span",ago,"task-when"));
      copy.append(node("strong",task.title || "协作任务","task-title"),sub);
      if(progress.total>1)copy.append(createStepBar(doc,progress,t("accepted"),locale));
      const said=thread.phase==="running" ? latestProgress(task) : "";if(said)copy.append(node("span",said,"task-progress"));
      button.append(createTaskGlyph(doc,tone),copy);
      button.lang=locale;
      button.setAttribute("aria-controls","collaboration-detail");
      button.setAttribute("aria-expanded",String(state.taskId===task.id));
      const intent=nextAction(task);
      if(intent)button.append(node("span",actionLabel(task,locale),"or-intent"));
      action(button,()=>openTask(task.id),false);
      const position=rows.length;
      button.addEventListener("keydown",event=>{
        if(event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey)return;
        const delta=event.key==="ArrowDown" ? 1 : event.key==="ArrowUp" ? -1 : 0;
        if(!delta)return;
        event.preventDefault();
        (rows[position+delta] || (position===0 && delta<0 ? search.control : button)).focus?.();
      });
      rows.push(button);search.first ||= button;
      root.append(button);
      if(focusedTask===task.id) button.focus?.({preventScroll:true});
    }
    if(tasks.length && !shown.length)root.append(node("p",query ? t("noResults") : "任务都收起来了，在「已收起」里能找回。","empty"));
    if(!tasks.length) {
      const empty=node("section","","empty");empty.append(node("h3","还没有协作任务"),node("p","写清楚目标，选好让谁来做。你确认计划之后，进度和结果会显示在这里。"));
      if(canWrite()) {
        const available=state.agents.some(agent=>!agent.revoked_at && agent.state!=="revoked");
        empty.append(action(node("button",available ? "交办第一项任务" : "先连接一个助手","primary"),async()=>{
          if(!available){await onOpenAgents?.();return;}
          showComposer();
        }));
      }
      root.append(empty);
    }
    if(previousTop && query===search.previous)root.scrollTop=previousTop;
    else root.scrollTop=0;
    search.previous=query;
  }
  // The draft owns the current seats. Their display positions can change when a member
  // leaves. Never transfer instructions to a different seat or silently unpin a missing agent.
  // 草稿记录各席的选择和指令。移除成员只改变显示顺序，连接失效也不能自动改选。
  function newSeat(role="general",agent_id="auto",hint="") {
    return {role,agent_id,hint,instruction:hint ? t(hint) : ""};
  }
  function seatsDraft(kind) {
    if(!seatDrafts.has(kind)) {
      const members=kind==="single" ? [newSeat("general","")] : kind==="swarm"
        ? MEMBER_HINTS.slice(0,2).map(hint=>newSeat("general","auto",hint))
        : ASSIGNMENTS[kind].map(role=>newSeat(role));
      seatDrafts.set(kind,{members,lead:newSeat("synthesis","auto","gatherHint"),self:false});
    }
    return seatDrafts.get(kind);
  }
  const usable=agent=>agent && resourceId(agent.id) && agent.id!=="auto" && (!agent.state || agent.state==="active")
    && !agent.revoked_at && agent.availability!=="offline";
  function agentOptions() {
    const active=state.agents.filter(usable),duplicates=duplicateConnections(active);
    return active.map(agent=>{
      const name=shortAgentName(agent.name,agent.id),duplicate=duplicates.has(agent.id);
      const provider=Object.hasOwn(AGENT_KINDS,agent.kind) ? AGENT_KINDS[agent.kind] : "";
      return [agent.id,[name,provider!==name && provider,duplicate && actorName(agent.owner_id),
        duplicate && agent.id!==name && agent.id].filter(Boolean).join(" · ")];
    });
  }

  function routingEditor({form,manual,visibility,submit,draft,settings,optionsLabel,timeout,brief}) {
    const scope=key(),live=()=>scope===key() && canWrite() && formRoot().contains(form);
    const flow=select("task_kind",["manual","single","swarm",...Object.keys(ASSIGNMENTS)].map(id=>[id,t(id)]));
    const limit=select("max_cost",["any",...COST_TIERS].map(id=>[id,t(id)]));
    const recent=check("require_recent",t("requireRecent"),draft?.recent);
    if(draft){flow.value=draft.kind;limit.value=draft.maxCost;}
    const panel=node("div","","or-routing"),filters=node("div","","or-route-filters");
    const footer=node("div","","or-plan-end"),buttons=node("div","","or-plan-actions");
    const slots=node("div","","or-slots"),issues=node("p","","or-route-warning");
    issues.setAttribute("role","status");
    const status=node("p","","or-preview-status"),steps=node("div","","or-route-steps");
    status.setAttribute("role","status");status.tabIndex=-1;
    const preview=node("button",t("preview"),"primary"),choose=node("button",t("manual"),"ghost");
    preview.type=choose.type="button";preview.name="preview";
    buttons.append(preview,submit);filters.append(label(t("maxCost"),limit),recent.el);
    settings.append(filters);
    panel.append(issues,status,steps,choose);
    footer.append(node("p",t("planOnly"),"hint"),buttons);
    // Keep the whole checkbox label tappable above the wrapping notice. If it cannot fit, show the control.
    // 按审批底栏实际位置露出整个复选框标签。标签过高时优先保证控件和焦点环可见。
    if(composeRoot)form.addEventListener("focusin",({target})=>{
      if(footer.contains(target))return;
      doc.defaultView?.requestAnimationFrame?.(()=>{
        if(doc.activeElement!==target || !live())return;
        const body=composeRoot.closest(".sheet-body");
        if(!body)return;
        const pane=body.getBoundingClientRect(),bar=footer.getBoundingClientRect();
        const top=pane.top+8,bottom=Math.min(pane.bottom,bar.top)-8;
        const hit=target.type==="checkbox" ? target.closest("label")?.getBoundingClientRect() : null;
        const box=hit && hit.height<=bottom-top ? hit : target.getBoundingClientRect();
        if(box.height>bottom-top)return;
        if(box.bottom>bottom)body.scrollTop+=Math.ceil(box.bottom-bottom);
        else if(box.top<top)body.scrollTop-=Math.ceil(top-box.top);
      });
    });
    form.append(slots,manual,settings,panel);
    const preset=()=>Object.hasOwn(ASSIGNMENTS,flow.value);
    const options=agentOptions(),allowed=new Set(options.map(([id])=>id)),ambiguous=duplicateConnections(state.agents);
    const automatic=()=>flow.value!=="manual";
    let serial=0,selection=null,edits=[],rows=[],loading=false,closePicker=null;
    function policy() {
      const body={task_kind:flow.value,max_cost:limit.value,require_recent:recent.control.checked,visibility:visibility()};
      const seats=rows.map(({id,role,connection,seat})=>({id,role:role?.value || seat.role,agent_id:connection.value}));
      if(!preset() || seats.some(seat=>seat.agent_id!=="auto"))body.seats=seats;
      return body;
    }
    function invalid() {
      if(!automatic())return "";
      const pinned=new Set();
      for(const {connection,role} of rows) {
        const value=connection.value;
        if(!value || (flow.value==="single" && value==="auto"))return t("selectOne");
        if(role && !MEMBER_ROLES.includes(role.value))return t("specialty_not_declared");
        if(value==="auto")continue;
        if(!allowed.has(value))return t("pinned_agent_unavailable");
        if(pinned.has(value))return t("different");
        pinned.add(value);
      }
      return "";
    }
    function sync() {
      const issue=invalid();
      submit.disabled=automatic() && (!selection || Boolean(issue));
      submit.hidden=Boolean(unresolvedPlan?.mismatch || (automatic() && !selection && !unresolvedPlan));
      preview.hidden=!automatic() || Boolean(unresolvedPlan?.mismatch);
      preview.disabled=loading || Boolean(issue);
      preview.className=selection ? "ghost" : "primary";
      preview.textContent=t(selection || status.textContent ? "retryPreview" : "preview");
      choose.hidden=!status.textContent || Boolean(selection) || loading;
      filters.hidden=!automatic();
      const duration=Number(timeout.value);
      optionsLabel.textContent=[t(visibility()),duration<604800 ? t("hours",duration/3600) : t("days",7),
        automatic() && t("costSummary",t(limit.value)),automatic() && recent.control.checked && t("requireRecent")].filter(Boolean).join(" · ");
      optionsLabel.dataset.shared=String(visibility()==="space");
      form.dataset.kind=flow.value;
      issues.hidden=!issue || (flow.value==="single" && !rows[0]?.connection.value && options.length>0);
      issues.textContent=issue;
    }
    function invalidate(message="") {
      for(const {field,key} of edits)stepDrafts.set(key,field.value);
      edits=[];selection=null;serial++;loading=false;
      steps.replaceChildren();status.textContent=message;status.hidden=!message;
      panel.setAttribute("aria-busy","false");panel.hidden=!automatic();manual.hidden=automatic();
      sync();
    }
    function changed() {
      if(!live())return;
      const outdated=selection || loading;
      delete form.dataset.requestId;form.dataset.dirty="1";
      invalidate(automatic() && outdated ? t("previewChanged") : "");
    }
    function caption(id,index) {
      if(flow.value==="single")return t("single");
      if(preset())return t(`specialty_${id}`);
      return id==="synthesis" ? t("gatherer") : t("seat",index+1);
    }
    function chooseConnection(connection,agent) {
      if(!live() || form.dataset.busy || !slots.contains(connection) || !allowed.has(agent.id) || !usable(agent))return;
      if(connection.value!==agent.id) {
        connection.value=agent.id;
        connection.dispatchEvent(new Event("change",{bubbles:true}));
      }
      closePicker?.(false);
      (flow.value==="single" ? preview : connection).focus?.({preventScroll:true});
    }
    function candidate(agent,showId) {
      const option=node("button","","or-picker-option"),copy=node("span","","or-picker-copy");
      option.type="button";option.value=agent.id;
      const name=shortAgentName(agent.name,agent.id);
      const provider=Object.hasOwn(AGENT_KINDS,agent.kind) ? AGENT_KINDS[agent.kind] : "";
      const info=[provider!==name && provider,actorName(agent.owner_id),showId && agent.id!==name && agent.id];
      copy.append(node("strong",name),node("span",info.filter(Boolean).join(" · "),"hint"));
      option.append(createAgentAvatar(doc,agent.kind,"or-avatar"),copy);
      return option;
    }
    // Offer a direct choice on first open, without inventing a default or contacting the worker.
    // 首屏只展示真实可选的连接，不替用户做选择，也不请求执行端。
    function suggestSingle(container,connection) {
      for(const agent of state.agents.filter(usable).slice(0,4)) {
        const option=candidate(agent,ambiguous.has(agent.id));
        option.name="choose_single";
        const elapsed=Date.now()/1000-Number(agent.last_seen_at);
        const recent=elapsed>=0 && elapsed<120;
        const status=node("span",t(recent ? "recentContact" : "no_recent_contact"),"or-picker-note");
        if(recent)status.dataset.recent="true";
        option.append(status);
        option.addEventListener("click",()=>{
          if(container.contains(option) && !connection.value)chooseConnection(connection,agent);
        });
        container.append(option);
      }
    }
    // Retain the native select for touch, assistive technology and type-ahead.
    // The optional search uses exactly the same connection IDs and eligibility checks.
    // 原生选择与展开搜索共用连接编号和校验规则，搜索本身不修改草稿或预览。
    function pickerFor(row,connection,title,id) {
      const trigger=node("button","","or-picker-trigger ghost"),panel=node("div","","or-picker");
      trigger.type="button";trigger.name=`pick_${id}`;
      trigger.title=t("pickAssistant",title);trigger.setAttribute("aria-label",trigger.title);
      trigger.append(createProductIcon(doc,"search"));trigger.setAttribute("aria-expanded","false");
      panel.id=`or-choices-${id}`;panel.hidden=true;
      panel.setAttribute("role","group");panel.setAttribute("aria-label",trigger.title);
      trigger.setAttribute("aria-controls",panel.id);row.append(panel);
      const active=()=>live() && slots.contains(panel) && !form.dataset.busy;
      const used=agent=>rows.some(item=>item.connection!==connection && item.connection.value===agent.id);
      function close(focus=true) {
        panel.hidden=true;panel.replaceChildren();trigger.setAttribute("aria-expanded","false");
        closePicker=null;
        if(focus)trigger.focus?.();
      }
      trigger.addEventListener("click",()=>{
        if(!active())return;
        if(!panel.hidden){close();return;}
        closePicker?.(false);closePicker=close;
        const header=node("div","","or-picker-header"),cancel=node("button","","ghost or-picker-dismiss");
        const results=node("div","","or-picker-results"),count=node("span","","sr-only");
        cancel.type="button";cancel.append(createProductIcon(doc,"close"));
        cancel.setAttribute("aria-label",t("closePicker"));cancel.addEventListener("click",()=>close());
        count.setAttribute("role","status");
        let buttons=[];
        const search=searchBox(t("findAgents"),filter,()=>buttons[0],close);
        header.append(search.wrap,cancel);panel.append(header,results,count);panel.hidden=false;
        trigger.setAttribute("aria-expanded","true");
        function filter(value) {
          const matches=labelMatcher(value);
          let total=0;
          results.replaceChildren();buttons=[];
          for(const agent of state.agents) {
            if(!matchesAgent(matches,agent))continue;
            total++;
            const option=candidate(agent,true);
            const why=agent.revoked_at || agent.state==="revoked" ? "revoked" : agent.availability==="offline" ? "offline"
              : !allowed.has(agent.id) ? "pinned_agent_unavailable" : used(agent) ? "assignedElsewhere" : "";
            const selected=connection.value===agent.id;
            option.disabled=Boolean(why);
            option.setAttribute("aria-pressed",String(selected));
            if(why || selected)option.append(node("span",t(why || "pinned"),"or-picker-note"));
            if(!why) {
              buttons.push(option);
              option.addEventListener("click",()=>{
                if(!active() || !results.contains(option) || panel.hidden || used(agent) || !usable(agent))return;
                chooseConnection(connection,agent);
              });
            }
            results.append(option);
          }
          count.className=total ? "sr-only" : "empty";
          count.textContent=total ? t("resultCount",total) : t("noResults");
        }
        results.addEventListener("keydown",event=>{
          if(!["ArrowDown","ArrowUp"].includes(event.key) || event.isComposing)return;
          event.preventDefault();
          const index=buttons.indexOf(doc.activeElement)+(event.key==="ArrowDown" ? 1 : -1);
          (index<0 ? search.control : buttons[Math.min(index,buttons.length-1)])?.focus?.();
        });
        filter("");search.control.focus?.();
      });
      panel.addEventListener("keydown",event=>{
        if(event.key!=="Escape" || event.defaultPrevented || event.isComposing)return;
        event.preventDefault();event.stopPropagation();close();
      });
      return trigger;
    }
    function paintSeats() {
      closePicker?.(false);
      brief.textContent=t(flow.value==="single" ? "soloBrief" : "brief");
      slots.replaceChildren();rows=[];
      slots.hidden=!automatic();
      if(!automatic())return;
      const kind=flow.value,draft=seatsDraft(kind),swarm=kind==="swarm";
      const list=node("div","","or-seat-list"),group=node(preset() ? "details" : "div","","or-seat-group");
      const heading=node("div","","or-seat-heading"),count=node("strong",swarm ? t("memberCount",draft.members.length) : "");
      if(preset()) {
        group.append(node("summary",t("pinPreset")));
        group.open=draft.members.some(seat=>seat.agent_id!=="auto");
      }
      if(swarm){heading.append(count);group.append(heading);}
      group.append(list);slots.append(group);
      const rebuild=index=>{
        if(!live())return;
        paintSeats();changed();
        (rows[index]?.connection || field(form,"add_member"))?.focus?.();
      };
      function renderSeat(seat,id,index) {
        const title=caption(id,index),lead=swarm && id==="synthesis";
        const row=node("fieldset","",lead?"or-seat or-gather":"or-seat"),legend=node("legend",title);
        row.dataset.seat=id;
        if(!preset())legend.className="sr-only";
        row.append(legend);
        const controls=node("div","","or-seat-controls");
        const missing=seat.agent_id && seat.agent_id!=="auto" && !allowed.has(seat.agent_id);
        const choices=kind==="single" ? [["",t("selectOne")]] : [["auto",t("automatic")]];
        if(missing)choices.push([seat.agent_id,[seat.name,t("pinned_agent_unavailable")].filter(Boolean).join(" · ")]);
        const connection=select(`seat_${id}`,[...choices,...options]);
        connection.value=seat.agent_id;
        connection.setAttribute("aria-label",`${title} · ${t("connection")}`);
        const identity=node("span","","or-seat-identity");
        identity.id=`seat-info-${id}`;identity.setAttribute("aria-live","polite");
        connection.setAttribute("aria-describedby",identity.id);
        const portrait=node("span","","or-seat-mark");
        const suggestions=kind==="single" && options.length ? node("div","","or-suggestions") : null;
        const intro=suggestions && node("strong",t("selectConnection"),"or-pick-label");
        function identify() {
          const value=connection.value;
          if(suggestions) {
            suggestions.replaceChildren();suggestions.hidden=intro.hidden=Boolean(value);
            connection.hidden=portrait.hidden=!value;
            if(!value)suggestSingle(suggestions,connection);
          }
          const gone=Boolean(value && value!=="auto" && !allowed.has(value));
          const agent=agentById(value);
          if(agent && !gone)portrait.replaceChildren(createAgentAvatar(doc,agent.kind,"or-avatar"));
          else portrait.replaceChildren(lead || !swarm ? createProductIcon(doc,lead ? "users" : "single") : node("span",index+1));
          portrait.setAttribute("aria-hidden","true");
          identity.hidden=!gone && !ambiguous.has(value);
          identity.textContent=identity.hidden ? "" : [gone && t("pinned_agent_unavailable"),value].filter(Boolean).join(" · ");
          connection.setAttribute("aria-invalid",String(gone));
        }
        connection.addEventListener("change",()=>{
          if(!live() || !slots.contains(connection))return;
          seat.agent_id=connection.value;seat.name=shortAgentName(agentById(connection.value)?.name);
          closePicker?.(false);identify();changed();
        });
        identify();
        if(intro)controls.append(intro);
        controls.append(portrait,connection);
        let role=null;
        if(!lead && !preset()) {
          role=select(`role_${id}`,MEMBER_ROLES.map(value=>[value,t(`specialty_${value}`)]));
          role.value=seat.role;role.setAttribute("aria-label",`${title} · ${t("specialty")}`);
          role.addEventListener("change",()=>{
            if(!live() || !slots.contains(role))return;
            seat.role=role.value;changed();
          });
          controls.append(role);
        }
        row.append(controls,identity);
        controls.append(pickerFor(row,connection,title,id));
        if(suggestions)row.append(suggestions);
        const edit=node("div","","or-seat-edit");
        const remove=swarm && !lead && draft.members.length>2;
        if(!preset()) {
          row.append(edit);
        }
        if(remove) {
          const button=node("button","","or-remove ghost");button.type="button";button.name=`remove_member_${index+1}`;
          button.append(createProductIcon(doc,"close"));
          button.setAttribute("aria-label",t("removeSeat",index+1));button.title=t("removeMember");
          button.addEventListener("click",()=>{
            if(!live() || !slots.contains(button) || draft.members.length<=2)return;
            if((seat.agent_id!=="auto" || seat.role!=="general" || seat.instruction!==t(seat.hint)) && !confirmAction(t("removeEdited")))return;
            draft.members.splice(index,1);rebuild(Math.min(index,draft.members.length-1));
          });
          edit.append(button);
        }
        const ref={seat,id,connection,role};
        if(!preset()) {
          const description=t(lead?"gatherBrief":swarm?"memberBrief":"singleBrief");
          const instruction=textarea(`route_${id}`,description,2,3500);
          instruction.value=seat.instruction;instruction.setAttribute("aria-label",`${title} · ${description}`);
          const fold=node("details","","or-instruction"),summary=node("summary"),snippet=node("span",seat.instruction || description);
          summary.append(snippet,createProductIcon(doc,"edit"));
          summary.setAttribute("aria-label",`${title} · ${description}`);
          fold.append(summary,instruction);
          fold.open=Boolean(seat.expanded);
          fold.addEventListener("toggle",()=>{if(live() && slots.contains(fold))seat.expanded=fold.open;});
          instruction.addEventListener("input",()=>{
            if(!live() || !slots.contains(instruction))return;
            seat.instruction=instruction.value;delete form.dataset.requestId;
            snippet.textContent=instruction.value.trim() || description;
          });
          ref.instruction=instruction;
          edit.append(fold);
        }
        rows.push(ref);
        (lead ? group : list).append(row);
      }
      draft.members.forEach((seat,index)=>renderSeat(seat,swarm ? `member_${index+1}` : kind==="single" ? kind : seat.role,index));
      if(swarm) {
        const add=node("button",t("addMember"),"ghost or-small");add.type="button";add.name="add_member";
        add.disabled=draft.members.length>=MEMBER_HINTS.length;
        add.addEventListener("click",()=>{
          if(!live() || !slots.contains(add) || draft.members.length>=MEMBER_HINTS.length)return;
          const free=MEMBER_HINTS.find(hint=>!draft.members.some(seat=>seat.hint===hint));
          draft.members.push(newSeat("general","auto",free));rebuild(draft.members.length-1);
        });
        heading.append(add);
        const self=check("self_synthesis",t("collectMyself"),draft.self);
        self.control.addEventListener("change",()=>{
          if(!live() || !slots.contains(self.control))return;
          draft.self=self.control.checked;paintSeats();changed();field(form,"self_synthesis")?.focus?.();
        });
        const handoff=node("div","","or-handoff");
        handoff.append(node("strong",t("gatherer")),self.el);group.append(handoff);
        if(!draft.self)renderSeat(draft.lead,"synthesis",draft.members.length);
      }
      if(!options.length) {
        slots.append(node("p",t("no_authorized_agent"),"hint"));
        if(onOpenAgents)slots.append(action(node("button",t("connect"),"ghost"),()=>onOpenAgents()));
      }
    }
    flow.addEventListener("change",()=>{if(live()){paintSeats();changed();}});
    timeout.addEventListener("change",sync);
    for(const control of [limit,recent.control])control.addEventListener("change",changed);
    choose.addEventListener("click",()=>{flow.value="manual";paintSeats();changed();field(form,"mode").focus?.();});
    const reasons=items=>Array.isArray(items) ? [...new Set(items.filter(id=>ROUTE_REASONS.has(id)))].map(id=>t(id)) : [];
    function blocked(routing) {
      const lines=[];
      rows.forEach(({id},index)=>{
        const why=reasons(routing.blocked_steps?.[id]);
        if(why.length)lines.push([caption(id,index),...why].join(" · "));
      });
      status.hidden=false;
      status.textContent=[t("incomplete"),...(lines.length ? [] : reasons(routing.reasons))].join(" · ");
      for(const line of lines)steps.append(node("p",line,"hint"));
    }
    function showStep(step,index,duplicates) {
      const id=step.id,row=node("section","","or-step-draft");
      const name=shortAgentName(step.agent_name,step.agent_id);
      const exact=(ambiguous.has(step.agent_id) || duplicates.has(step.agent_id)) && step.agent_id!==name;
      const heading=node("h3",`${preset()?`${index+1}. `:""}${caption(id,index)} · ${name}${exact?` · ${step.agent_id}`:""}`);
      const mode=Object.hasOwn(WAKE_LABELS,step.wake_mode) ? t(WAKE_LABELS[step.wake_mode]) : t("unsupported_wake_mode");
      const cost=COST_TIERS.includes(step.cost) ? t("costValue",t(step.cost)) : t("unknown_cost");
      const kind=Object.hasOwn(AGENT_KINDS,step.agent_kind) ? AGENT_KINDS[step.agent_kind] : "";
      const details=[kind!==step.agent_name && kind,step.pinned && t("pinned"),cost,step.contact==="recent" ? t("recentContact") : t("no_recent_contact"),mode,
        step.shared_environment && t("routeShared")];
      const recipient=node("div","","or-recipient");
      recipient.append(createAgentAvatar(doc,step.agent_kind,"or-avatar"),heading);
      row.append(recipient,node("p",details.filter(Boolean).join(" · "),"or-route-facts"));
      if(step.warnings?.includes("alternate_provider"))row.append(node("p",[t("alternate_provider"),...reasons(step.fallback_reasons)].join(" · "),"or-route-warning"));
      if(step.warnings?.includes("specialty_unconfirmed"))row.append(node("p",t("specialty_unconfirmed"),"or-route-warning"));
      if(preset()) {
        if(index)row.append(node("p",t("handoff",t("step",index)),"or-dependency"));
        const instruction=textarea(`route_${id}`,"",2,3500),key=`${flow.value}:${id}`;
        instruction.value=stepDrafts.get(key) ?? t(`${id}Hint`);
        instruction.setAttribute("aria-label",`${t(`specialty_${id}`)} · ${t("instruction")}`);
        instruction.addEventListener("input",()=>{if(live() && steps.contains(instruction))stepDrafts.set(key,instruction.value);delete form.dataset.requestId;});
        edits.push({field:instruction,key});
        row.append(label(t("instruction"),instruction));
      }
      if(flow.value==="swarm" && id==="synthesis") {
        row.classList.add("or-gather");
        row.append(node("p",t("handoffAll"),"or-dependency"));
      }
      steps.append(row);
    }
    preview.addEventListener("click",async()=>{
      if(!live() || !automatic() || preview.disabled || invalid() || form.dataset.busy)return;
      closePicker?.(false);
      delete form.dataset.requestId;
      invalidate(t("preparing"));loading=true;preview.disabled=true;panel.setAttribute("aria-busy","true");
      const turn=serial,body=policy();
      try {
        const {routing}=await request("/api/v4/routing/preview",{method:"POST",body});
        if(turn!==serial || !live())return;
        if(!samePolicy(policy(),body)){invalidate(t("previewChanged"));return;}
        if(Array.isArray(routing?.steps) && !routing.steps.length)blocked(routing);
        else if(matchesPreview(routing,body,state.agents)) {
          const duplicates=duplicateConnections(routing.steps);
          routing.steps.forEach((step,index)=>showStep(step,index,duplicates));
          selection=routing;
          status.textContent=flow.value==="swarm"
            ? [t("swarm"),t("memberCount",seatsDraft("swarm").members.length),seatsDraft("swarm").self && t("collectMyself")].filter(Boolean).join(" · ")
            : t("previewReady",routing.steps.length);
        } else status.textContent=t("previewUnavailable");
      } catch(error) {
        if(turn!==serial || !live() || error?.name==="AbortError")return;
        const unsupported=body.seats && [404,405].includes(error?.status);
        status.textContent=t(unsupported ? "upgradeRequired" : [401,403].includes(error?.status) ? "previewDenied" : "previewUnavailable");
      } finally {
        if(turn===serial && live()){
          loading=false;panel.setAttribute("aria-busy","false");sync();
          status.focus?.({preventScroll:true});status.scrollIntoView?.({block:selection ? "start" : "nearest",behavior:motionBehavior()});
        }
      }
    });
    function propose(fields,requestId) {
      if(!live())throw interrupted();
      if(!automatic()) {
        if(fields.steps.some(step=>!usable(agentById(step.agent_id))))throw new Error(t("pinned_agent_unavailable"));
        return buildCollaborationTask(fields,requestId);
      }
      const conditions=policy();
      if(!selection)throw new Error(invalid() || status.textContent || t("preview"));
      if(invalid() || !matchesPreview(selection,conditions,state.agents)){invalidate(t("previewChanged"));throw new Error(t("previewChanged"));}
      const steps=selection.steps.map((step,index)=>({
        agent_id:step.agent_id,instruction:(preset()?edits[index].field:rows[index].instruction).value,
      }));
      if(flow.value==="swarm" && steps.some(step=>!step.instruction.trim()))throw new Error(t("missingInstruction"));
      const body=buildCollaborationTask({...fields,mode:"parallel",steps},requestId);
      body.steps.forEach((step,index)=>{
        const selected=selection.steps[index];
        step.id=selected.id;step.depends_on=[...selected.depends_on];
      });
      body.routing={...conditions,preview_id:selection.preview_id};
      return body;
    }
    paintSeats();invalidate(draft?.dirty && automatic() ? t("previewChanged") : "");
    return {propose,changed,sync,flow,footer,generations:()=>selection?.steps.map(step=>step.agent_generation),
      stale(reason="previewChanged"){invalidate(t(reason));status.focus?.();}};
  }

  const eligibleToReuse=task=>canReuseSwarm(task,{...context().me,space_id:context().space});
  const activeForm=()=>formRoot()?.querySelector("form");
  const hasDraft=()=>{
    const form=activeForm();
    return Boolean(form && (form.dataset.dirty || form.dataset.busy || unresolvedPlan || state.steps.length ||
      ["title","prompt","acceptance"].some(name=>field(form,name)?.value?.trim())));
  };
  const initialDraft=(kind,prompt="")=>({kind,prompt,title:titleFromGoal(prompt),
    maxCost:"any",recent:false,acceptance:"",mode:"parallel",timeout_s:"3600",visibility:false});
  function showComposer() {
    if(!composeRoot)get("collaboration-compose").open=true;
    const form=activeForm();
    const target=unresolvedPlan ? field(form,"lookup") : field(form,"prompt");
    target?.focus?.({preventScroll:true});target?.scrollIntoView?.({block:"center",behavior:motionBehavior()});
  }
  function reuseTeam(task) {
    if(!eligibleToReuse(task) || writing || activeForm()?.dataset.busy)return false;
    if(!composeRoot && (state.task!==task || renderedContext!==key()))return false;
    if(unresolvedPlan){notice(t("resolveFirst"),true);showComposer();return false;}
    if((hasDraft() || (!composeRoot && editing(detail()))) && !confirmAction(t("newDraftConfirm")))return false;
    // Only carry seats, never copy the source task, a preview, requests or any of their contents.
    // 只复用成员和角色，不带入旧任务、预览、请求或任何正文。
    const swarm=swarmOf(task);
    state.steps=[];stepDrafts.clear();seatDrafts.clear();
    const copy=(seat,hint)=>({...newSeat(seat.role,seat.agent_id,hint),name:seatName(task,seat)});
    const lead=swarm.synthesis ? copy(swarm.synthesis,"gatherHint") : newSeat("synthesis","auto","gatherHint");
    seatDrafts.set("swarm",{members:swarm.members.map((seat,i)=>copy(seat,MEMBER_HINTS[i])),lead,self:!swarm.synthesis});
    if(!composeRoot)closeTask(false);
    renderTaskForm({...initialDraft("swarm"),reuse:"1"});
    showComposer();return true;
  }
  function startAssignment(kind,text,agent=null) {
    if(!canWrite() || activeForm()?.dataset.busy)return false;
    if(!activeForm() || !hasDraft())renderTaskForm(initialDraft(kind,text));
    else {
      updateForm();
      const form=activeForm(),choice=field(form,"task_kind");
      if(unresolvedPlan) {
        notice(t("resolveFirst"),false);
        if(!composeRoot)showComposer();
        return true;
      }
      if(agent && (choice.value!==kind || (field(form,"seat_single")?.value && field(form,"seat_single").value!==agent.id))
        && !confirmAction(t("replaceSelection")))return false;
      if(choice.value!==kind) {
        choice.value=kind;
        choice.dispatchEvent(new Event("change",{bubbles:true}));
      }
      if(field(form,"prompt").value!==text)notice(t("draftKept"),false);
    }
    if(agent) {
      const seat=field(activeForm(),"seat_single");
      if(!seat || !usable(agent))return false;
      seat.value=agent.id;seat.dispatchEvent(new Event("change",{bubbles:true}));
    }
    if(!composeRoot)showComposer();
    return Boolean(activeForm());
  }
  // Chat opens the very same form in a sheet. No text in a URL, browser storage or a poll.
  // 聊天在面板里复用同一表单。草稿不进地址、浏览器存储或轮询请求。
  async function openComposer(kind,text="",team=null) {
    if(!canWrite() || !["single","swarm"].includes(kind) || activeForm()?.dataset.busy)return false;
    if(team && !eligibleToReuse(team))return false;
    const serial=++state.agentsRead;
    const [agents,members]=await Promise.all([request("/api/v4/agents"),request("/api/v3/members")]);
    if(serial!==state.agentsRead || !canWrite())return false;
    state.agents=agents.agents || [];state.members=members.members || [];
    if(!team)return startAssignment(kind,text);
    if(!reuseTeam(team) && activeForm())updateForm();
    return Boolean(activeForm());
  }
  function discardComposer() {
    if(!composeRoot || activeForm()?.dataset.busy)return false;
    if(unresolvedPlan){notice(t("resolveFirst"),true);showComposer();return false;}
    if(hasDraft() && !confirmAction(t("discardConfirm")))return false;
    clear();return true;
  }
  function renderTaskForm(draft=null) {
    state.taskFormBuilt=true;const root=formRoot();root.replaceChildren();if(!canWrite())return;
    state.taskAgentsSignature=choicesSignature();
    const summary=!composeRoot && get("collaboration-compose").querySelector("summary > span");
    if(summary)summary.textContent=t("compose");
    const form=node("form");form.id="collaboration-task-form";form.lang=locale;
    const title=input("title",{placeholder:t("titleFromGoal"),maxLength:200});
    const prompt=textarea("prompt","",2,12000);prompt.required=true;
    prompt.addEventListener("input",()=>{if(!form.dataset.manualTitle)title.value=titleFromGoal(prompt.value);});
    title.addEventListener("input",()=>{
      if(title.value.trim())form.dataset.manualTitle="1";else delete form.dataset.manualTitle;
    });
    const acceptance=textarea("acceptance","",2,4000);
    const visibility=check("space_visibility",t("share"));
    const timeout=select("timeout_s",[["3600",t("hours",1)],["21600",t("hours",6)],["86400",t("hours",24)],["604800",t("days",7)]]);
    const mode=select("mode",[["parallel",t("parallel")],["sequential",t("sequence")],["research_then_synthesis",t("synthesis")]]);
    const manual=node("div","","or-manual"),choices=node("div","","or-agent-choices"),steps=node("div","","or-selected-steps");
    const choicesSection=node("fieldset","","or-fieldset");choicesSection.append(node("legend",t("participants")));
    const available=state.agents.filter(agent=>!agent.revoked_at && agent.state!=="revoked");
    const duplicates=duplicateConnections(available),entries=[];
    if(available.length>4) {
      const empty=node("p",t("noResults"),"hint");empty.hidden=true;empty.setAttribute("role","status");
      const filter=searchBox(t("findAgents"),value=>{
        const matches=labelMatcher(value);
        for(const {agent,selected} of entries)selected.el.hidden=!matchesAgent(matches,agent);
        empty.hidden=entries.some(({selected})=>!selected.el.hidden);
      },()=>entries.find(({selected})=>!selected.el.hidden && !selected.control.disabled)?.selected.control);
      choicesSection.append(filter.wrap,empty);
    }
    choicesSection.append(choices);
    if(!available.length) {
      choices.append(node("p",t("no_authorized_agent"),"hint"));
      if(onOpenAgents)choices.append(action(node("button",t("connect"),"ghost"),async()=>onOpenAgents()));
    }
    for(const agent of available) {
      const selected=check("selected_agent","",state.steps.some(step=>step.agent_id===agent.id));selected.control.value=agent.id;
      const disabled=!usable(agent);
      selected.control.disabled=disabled && !selected.control.checked;
      const copy=node("span","","or-member-name"),name=shortAgentName(agent.name,agent.id);
      const info=[AGENT_KINDS[agent.kind] || t("connection"),actorName(agent.owner_id),duplicates.has(agent.id) && agent.id,
        disabled && t(agent.availability==="offline" ? "offline" : "pinned_agent_unavailable")];
      copy.append(node("strong",name),node("span",info.filter(Boolean).join(" · "),"hint"));
      selected.el.append(createAgentAvatar(doc,agent.kind,"or-avatar"),copy);
      entries.push({agent,selected});
      selected.control.addEventListener("change",()=>{
        if(!root.contains(form))return;
        if(disabled){selected.control.checked=false;selected.control.disabled=true;}
        if(selected.control.checked && state.steps.length>=16){selected.control.checked=false;notice(t("tooMany"),true);return;}
        if(selected.control.checked)state.steps.push({agent_id:agent.id,instruction:""});else state.steps=state.steps.filter(step=>step.agent_id!==agent.id);
        delete form.dataset.requestId;form.dataset.dirty="1";renderSelectedSteps();
      });choices.append(selected.el);
    }
    function renderSelectedSteps() {
      steps.replaceChildren();
      state.steps.forEach((step,index)=>{
        const row=node("section","","or-step-draft"),header=node("div","","or-card-heading");
        const synthesis=mode.value==="research_then_synthesis" && index===state.steps.length-1;
        header.append(node("h3",`${index+1}. ${agentName(step.agent_id)}${synthesis ? " · "+t("specialty_synthesis") : ""}`));
        if(mode.value!=="parallel" && index>0)header.append(action(node("button",t("moveUp"),"ghost or-small"),async()=>{[state.steps[index-1],state.steps[index]]=[state.steps[index],state.steps[index-1]];delete form.dataset.requestId;renderSelectedSteps();}));
        row.append(header);
        const instruction=textarea(`instruction_${index}`,"",2,3500);instruction.value=step.instruction;
        instruction.addEventListener("input",()=>{step.instruction=instruction.value;delete form.dataset.requestId;});row.append(label(t("instruction"),instruction));
        if(mode.value==="sequential" && index>0)row.append(node("p",t("handoff",agentName(state.steps[index-1].agent_id)),"hint"));
        if(synthesis)row.append(node("p",t("handoffAll"),"hint"));
        steps.append(row);
      });
    }
    mode.addEventListener("change",()=>{delete form.dataset.requestId;renderSelectedSteps();});
    if(draft) {
      title.value=draft.title;prompt.value=draft.prompt;acceptance.value=draft.acceptance;mode.value=draft.mode;
      if(draft.manualTitle)form.dataset.manualTitle="1";
      timeout.value=draft.timeout_s;visibility.control.checked=Boolean(draft.visibility);
      if(draft.dirty || draft.reuse)form.dataset.dirty="1";
      if(draft.reuse)form.dataset.reuse="1";
      if(draft.requestId)form.dataset.requestId=draft.requestId;
    }
    renderSelectedSteps();
    const submit=node("button",t("createPlan"),"primary");submit.type="submit";
    manual.append(label(t("mode"),mode),choicesSection,steps);
    const start=node("div","","or-composer-top");
    const brief=node("span"),goal=node("label","","or-goal");
    goal.append(brief,prompt);
    form.append(start);
    const settings=node("details","","or-options"),caption=node("summary"),optionsLabel=node("span","","or-setting-value");
    const limits=node("div","","or-route-filters");
    caption.append(node("span",t("taskOptions")),optionsLabel);
    limits.append(label(t("limit"),timeout));
    if(context().me?.spaces?.find(space=>space.id===context().space)?.kind==="project")limits.append(visibility.el);
    settings.open=Boolean(draft?.expanded);
    settings.append(caption,label(t("title"),title),label(t("criteria"),acceptance),limits);
    if(draft?.reuse)form.append(node("p",t("reviewScope"),"or-preview-status"));
    const scope=()=>visibility.control.checked?"space":"private";
    const editor=routingEditor({form,manual,visibility:scope,submit,draft,brief,settings,optionsLabel,timeout});
    editor.flow.setAttribute("aria-label",t("flow"));
    start.append(goal,editor.flow);
    visibility.control.addEventListener("change",editor.changed);
    // Keep one unresolved request outside the live form. Re-previewing and rebuilding the
    // recipient list can replace controls, but cannot turn a lost reply into a second plan.
    // 只在本空间内存里保留未确认的请求，重新预览或刷新助手不能把丢包变成重复建单。
    const identity=key(),uncertain=()=>unresolvedPlan?.identity===identity ? unresolvedPlan : null;
    const warning=node("p",t("unconfirmedPlan"),"or-attention");
    warning.setAttribute("role","alert");
    const lookup=node("button",t("findPlan"),"ghost");lookup.type="button";lookup.name="lookup";
    form.append(warning,lookup,editor.footer);
    function sync() {
      const pending=uncertain();
      editor.sync();warning.hidden=lookup.hidden=!pending;
      warning.textContent=t(pending?.mismatch ? "assignmentMismatch" : "unconfirmedPlan");
      submit.textContent=t(pending ? "checkPlan" : "createPlan");
    }
    sync();
    async function saved(task,found=false,keepDraft=false) {
      unresolvedPlan=null;delete form.dataset.requestId;
      if(!keepDraft) {
        state.steps=[];stepDrafts.clear();seatDrafts.clear();state.taskFormBuilt=false;
        if(!composeRoot)get("collaboration-compose").open=false;
        root.replaceChildren();
      }
      if(onPlanCreated)return onPlanCreated(task,{found,keepDraft,prompt:prompt.value});
      state.taskId=task.id;
      notice(t(found ? "foundPlan" : "planSaved"));await loadTasks(true);
      titleNode?.focus?.({preventScroll:true});titleNode?.scrollIntoView?.({block:"start",behavior:motionBehavior()});
    }
    function proposal(id) {
      return editor.propose({title:title.value.trim() || titleFromGoal(prompt.value),prompt:prompt.value,acceptance:acceptance.value,mode:mode.value,
        steps:state.steps,visibility:scope(),timeout_s:timeout.value,locale},id);
    }
    // A successful HTTP status alone does not identify a plan. Cross-check both direct
    // receipts and list entries against the request and the active account and space.
    // HTTP 成功不代表收到本次建单的回执。直接响应和列表记录都要核对请求、本人及空间。
    const receipt=(task,id)=>resourceId(task?.id) && task.request_id===id && task.space_id===context().space
      && task.actor_id===context().me?.principal?.id;
    async function originalPlan(pending) {
      const queue=await readQueue();
      if(!root.contains(form) || key()!==identity || pending!==uncertain())throw interrupted();
      if(!Array.isArray(queue?.tasks))throw new Error(t("unconfirmedPlan"));
      const item=queue.tasks.find(task=>receipt(task,pending.id));
      if((item && !matchesAssignment(item,JSON.parse(pending.body),pending.generations)) || (!item && pending.mismatch)) {
        pending.mismatch=true;sync();
        throw new Error(t("assignmentMismatch"));
      }
      return item;
    }
    let checking=false;
    lookup.addEventListener("click",async()=>{
      const pending=uncertain();
      if(!pending || lookup.disabled || form.dataset.busy || !root.contains(form) || identity!==key())return;
      checking=lookup.disabled=true;
      try {
        const original=await originalPlan(pending);
        if(!original){notice(t("missingPlan"),true);return;}
        let changed=true;
        try{changed=JSON.stringify(proposal(pending.id))!==pending.body;}catch{/* A new preview may be required. 预览可能已失效。 */}
        await saved(original,true,changed);
      }catch(error){if(identity===key())reportError(error);}
      finally{checking=lookup.disabled=false;sync();}
    });
    bind(form,async()=>{
      if(!root.contains(form) || key()!==identity || !canWrite())throw interrupted();
      const pending=uncertain();
      form.dataset.requestId=pending?.id || form.dataset.requestId || randomUUID();
      const body=proposal(form.dataset.requestId);
      if(pending) {
        // While the lookup is pending, only its own read may settle the proposal.
        // 独立核对尚未完成时不能再提交。
        if(checking)throw interrupted();
        const original=await originalPlan(pending);
        const changed=pending.body!==JSON.stringify(body);
        if(original)return saved(original,true,changed);
        if(changed) {
          if(confirmAction(t("changedPlan"))){unresolvedPlan=null;delete form.dataset.requestId;}
          return;
        }
      }
      const assigned=Boolean(body.routing?.seats),generations=editor.generations();
      let data,mismatch=false;
      try {
        data=await request(assigned ? "/api/v4/routing/tasks" : "/api/v4/tasks",{method:"POST",body});
        if(!root.contains(form) || key()!==identity)throw interrupted();
        const task=data?.task ?? data;
        if(!receipt(task,body.client_request_id))throw Object.assign(new Error(t("unconfirmedPlan")),{status:0});
        mismatch=!matchesAssignment(task,body,generations);
        if(mismatch)throw new Error(t("assignmentMismatch"));
      }catch(error){
        if(identity!==key() || !root.contains(form))throw interrupted();
        if(body.routing && error?.status===409){editor.stale();throw new Error(t("previewChanged"));}
        if(assigned && [404,405].includes(error?.status)){editor.stale("upgradeRequired");throw new Error(t("upgradeRequired"));}
        if(mismatch || error?.status===0 || error instanceof TypeError || error?.status>=500) {
          unresolvedPlan={identity,id:body.client_request_id,body:JSON.stringify(body),generations,mismatch};
        }
        throw error;
      }
      await saved(data.task ?? data);
    },sync);root.append(form);
  }
  // A link from chat only selects a row already returned for this principal and space.
  // 对话链接只能定位当前用户、当前空间列表里已有的任务。
  async function openTask(id,{timeline:showHistory=false,focusTitle=false}={}) {
    const listed=state.lastTasks.find(task=>task.id===id);
    if(!listed || writing)return false;
    if((state.taskId===id && editing(detail())) || (wouldLoseEdits(detail()) && !confirmAction("切换任务会丢弃尚未提交的内容，继续吗？")))return false;
    if(state.taskId!==id) {
      closeTask(false);
      if(listed.thread?.archived)state.filter="archived";
      else if(state.filter==="archived")state.filter="all";
    }
    state.taskId=id;
    if(showHistory)opened.set("timeline",true);
    try {
      if(!await loadTask(true) || state.taskId!==id)return false;
    } catch(error) {
      if(state.taskId===id)closeTask(false);
      throw error;
    }
    renderTaskList(state.lastTasks);
    const target=focusTitle ? titleNode : (showHistory && detail().querySelector(".or-timeline > summary")) || focusTarget || titleNode;
    focusDetail(target,true);
    return true;
  }
  function focusDetail(target,opening=false) {
    if(!target)return;
    target.focus?.({preventScroll:true});
    const root=detail(),window=doc.defaultView;
    if(!root.getBoundingClientRect || !window)return;
    const pane=root.getBoundingClientRect(),area=target.getBoundingClientRect();
    const heading=titleNode.parentElement.getBoundingClientRect();
    const behavior=motionBehavior();
    if(window.matchMedia?.("(min-width: 761px)").matches) {
      // scrollIntoView also scrolls the page and can hide the queue and its search.
      // 桌面只滚详情，保留左侧队列和顶部搜索、新建入口。
      if(pane.top>window.innerHeight*0.6 || pane.top<0)root.scrollIntoView({block:"start",behavior});
      const top=area.top-pane.top;
      if(target===titleNode)root.scrollTop=0;
      else if(top<heading.height || top+Math.min(area.height,88)>pane.height-12) {
        const step=target.closest?.(".or-step")?.getBoundingClientRect();
        const offset=step && area.top-step.top<pane.height/2 ? step.top-pane.top : top;
        root.scrollTo({top:root.scrollTop+offset-heading.height-4,behavior});
      }
      return;
    }
    if(opening && area.top-pane.top<window.innerHeight-164)root.scrollIntoView({block:"start",behavior});
    else target.scrollIntoView?.({block:"center",behavior});
  }
  function closeTask(restore=true) {
    const root=detail(), id=state.taskId;
    if(restore && (writing || (wouldLoseEdits(root) && !confirmAction("关闭详情会放弃尚未提交的内容。继续吗？"))))return;
    dismissReader(false);
    state.detailRead++;state.taskId=null;state.task=null;
    timeline=null;focusTarget=null;titleNode=null;renderedContext="";previousDetail="";opened.clear();
    root.onkeydown=null;root.replaceChildren();root.hidden=true;
    if(!restore)return;
    renderTaskList(state.lastTasks);
    const previous=[...get("collaboration-list").children].find(button=>button.dataset.taskId===id);
    (previous || get("thread-filter").querySelector('button[aria-pressed="true"]') || get("refresh-tasks"))?.focus?.();
  }
  async function loadTask(force=false) {
    if(!state.taskId)return false;
    const id=state.taskId,serial=++state.detailRead;
    const saved=state.progress.get(id) || {cursor:0,items:[]};
    const listed=state.lastTasks.find(task=>task.id===id);
    const progress=!deliveryOf(listed);
    const [data,events]=await Promise.all([
      request(`/api/v4/tasks/${encodeURIComponent(id)}`),
      progress ? request(`/api/v4/tasks/${encodeURIComponent(id)}/events?after=${saved.cursor}`).catch(error=>{if(error?.name==="AbortError" || [401,403].includes(error?.status))throw error;return null;}) : null,
    ]);
    if(id!==state.taskId || serial!==state.detailRead || (!force && editing(detail())))return false;
    const task=taskForRole(data.task || data,context().me?.role);
    if(task.id!==id || (task.space_id && task.space_id!==context().space))throw interrupted();
    if(events) {
      const additions=(events.events || []).filter(event=>["worker.progress","worker.started","worker.checkpoint"].includes(event.event_type) && typeof event.data?.text==="string" && (!event.task_id || event.task_id===id));
      const cursor=Number.isSafeInteger(events.cursor) && events.cursor>=saved.cursor ? events.cursor : saved.cursor;
      state.progress.set(id,{cursor,items:[...saved.items,...additions].slice(-50)});
      if(state.progress.size>10)state.progress.delete(state.progress.keys().next().value);
    }
    const signature=JSON.stringify([task,state.progress.get(id)?.cursor,listed?.steps?.map(step=>step.progress_text),key(),choicesSignature(),state.members.map(member=>member.display_name)]);
    if(force || signature!==previousDetail) {
      renderTask(task);
      previousDetail=signature;
    }
    return true;
  }

  function fold(id, title, initial=false) {
    const pane=node("details","","or-disclosure"),summary=node("summary",title);
    pane.append(summary);pane.open=opened.get(id) ?? initial;
    pane.addEventListener("toggle",()=>{if(detail().contains(pane))opened.set(id,pane.open);});
    return pane;
  }
  function target(task,action,step,element) {
    if(nextAction(task)!==action || focusTarget || (step && task.delivery.step_id && task.delivery.step_id!==step.id))return;
    focusTarget=element;
    if(element.tagName!=="SUMMARY")element.tabIndex=-1;
  }
  function renderTask(task) {
    dismissReader(false);
    const root=detail(),same=state.task?.id===task.id,held=same && root.contains(doc.activeElement);
    if(!same){if(state.task)opened.clear();timeline=null;root.scrollTop=0;}
    task=taskForRole(task,context().me?.role);
    state.task=task;state.taskId=task.id;renderedContext=key();focusTarget=null;refreshRequired=false;
    root.replaceChildren();root.hidden=false;root.lang=locale;
    root.onkeydown=event=>{
      if(event.key!=="Escape" || event.defaultPrevented || event.isComposing)return;
      event.preventDefault();
      const pane=event.target?.closest?.("details");
      if(pane?.open && root.contains(pane)){pane.open=false;pane.children[0]?.focus?.();return;}
      closeTask();
    };
    const heading=node("div","","or-card-heading");
    const close=action(node("button",t("back"),"ghost detail-close"),()=>closeTask());
    titleNode=node("h2",task.title || t("task"));titleNode.id="collaboration-title";titleNode.tabIndex=-1;
    heading.append(titleNode,close);
    const info=deliveryOf(task),thread=threadOf(task,locale),nowSeconds=Date.now()/1000,who=whoOf(task,"agent",locale);
    const meta=node("p","","task-detail-meta"),chip=node("span",taskLabel(task),"task-chip");chip.dataset.tone=toneOf(task,thread);meta.append(chip);
    const updated=agoLabel(Number(task.updated_at),nowSeconds),left=Number(task.deadline_at)-nowSeconds;
    const timing=locale==="zh-CN" ? [updated && `更新于 ${updated}`,!TASK_TERMINAL.has(task.state) && left>0 ? `期限还剩 ${expiresIn(Number(task.deadline_at),nowSeconds)}` : ""] : [when(task.updated_at)];
    meta.append(node("span",[!swarmOf(task) && (!info || task.steps?.length!==1) && who.label,t(task.visibility==="space" ? "space" : "private"),...timing].filter(Boolean).join(" · ")));
    if(task.deadline_at)meta.title=when(task.deadline_at);
    root.append(heading,meta);
    const steps=task.steps || [],accepted=steps.filter(step=>step.state==="accepted").length;
    const facts=planFacts(task,locale),count=t("progress",accepted,steps.length);
    const deciding=Boolean(info?.needs_you && ["review_result","answer","verify_execution","verify_wake"].includes(nextAction(task)));
    const compact=deciding ? {open:opened.get("roster") || false,onChange:open=>{
      if(state.task===task && key()===renderedContext)opened.set("roster",open);
    }} : null;
    const jumpTargets=new Map();
    const team=swarmPanel(doc,task,locale,id=>{
      if(state.task!==task || key()!==renderedContext)return;
      const dest=jumpTargets.get(id);
      if(!dest)return;
      if(dest.tagName==="SUMMARY")dest.parentElement.open=true;
      focusDetail(dest);
    },eligibleToReuse(task) ? ()=>reuseTeam(task) : null,compact);
    if(team)root.append(team);
    else if(!info || steps.length>1) {
      root.append(node("p",[facts.order,count].filter(Boolean).join(" · "),"or-count"));
      const progress=node("progress");progress.max=Math.max(steps.length,1);progress.value=accepted;progress.setAttribute("aria-label",count);root.append(progress);
    }
    if(!info && (task.state==="uncertain" || steps.some(step=>step.state==="uncertain")))root.append(node("p","结果还没确认，请先到对应 Agent 那里看看。不会自动重派。","or-attention"));
    if(["cancel_requested","cancelling"].includes(task.state))root.append(node("p","取消请求已发出，仍在等待执行端确认停止。","or-attention"));
    if(!info && ["waiting_claim","queued","approved"].includes(task.state))root.append(node("p","等待领取。手动模式需要你在对应 Agent 里启动领取。","hint"));
    if(PLAN_STATES.has(task.state))target(task,"approve",null,titleNode);
    const timelineFirst=nextAction(task)==="view_timeline";
    if(info && timelineFirst)renderTimeline(root,task);
    for(const question of task.questions || [])if(question.state==="open") {
      const section=renderQuestion(root,task,question);
      if(canAnswer(task,question) && !jumpTargets.has(question.step_id))jumpTargets.set(question.step_id,section);
    }
    const ordered=[...steps.entries()];
    if(deciding && info.step_id)ordered.sort(([,a],[,b])=>Number(b.id===info.step_id)-Number(a.id===info.step_id));
    for(const [index,step] of ordered) {
      const target=renderStep(root,task,step,index);
      if(!jumpTargets.has(step.id))jumpTargets.set(step.id,target);
    }
    for(const question of task.questions || [])if(question.state!=="open")renderQuestion(root,task,question);
    if(PLAN_STATES.has(task.state) && decisionOpen(task))renderPlanReview(root,task);
    if(info && !timelineFirst)renderTimeline(root,task);
    if(canManageTask(task) && !TASK_TERMINAL.has(task.state) && !["cancel_requested","cancelling"].includes(task.state)
      && task.desired_state!=="cancel" && !thread.archived) {
      const actions=node("div","","actions");actions.append(action(node("button",t("cancel"),"ghost danger"),async()=>{
        if(!canManageTask(task) || !confirmAction(t("cancelEffect")))return;
        await decide(task,"cancel",{},t("cancelNotice"));
      }));root.append(actions);
    }
    renderThread(root,task);
    if(held)titleNode.focus?.({preventScroll:true});
  }

  // Read one cursor page only on demand. Events may contain arbitrary data; show known fields only.
  // 用户展开后才按游标读取一页。事件可能包含任意数据，只展示已知字段。
  function renderTimeline(root,task) {
    const direct=nextAction(task)==="view_timeline";
    const panel=fold("timeline",t("timeline"),direct);
    panel.classList.add("or-timeline");
    target(task,"view_timeline",null,panel.children[0]);
    const content=node("div");panel.append(content);root.append(panel);
    if(timeline && timeline.updated!==task.updated_at)timeline=null;
    const page=timeline ||= {updated:task.updated_at,cursors:[0],index:0,events:null,more:false,loading:false,error:false};
    function show() {
      if(!root.contains(panel))return;
      content.replaceChildren();content.setAttribute("aria-busy",String(page.loading));
      if(page.error){
        content.append(node("p",t("eventError"),"hint"),action(node("button",t("retry"),"ghost"),()=>read(page.index)));
        return;
      }
      if(page.loading || !page.events)return;
      const list=node("ol","","or-events");
      for(const event of page.events) {
        const row=node("li"),at=(task.steps || []).findIndex(step=>step.id===event.step_id);
        const type=event.event_type, label=Object.hasOwn(EVENT_LABELS,type) ? t(EVENT_LABELS[type]) : t("event");
        const time=node("span",when(event.created_at),"or-event-date");
        row.append(time,node("span",[at>=0 ? t("step",at+1) : "",label].filter(Boolean).join(" · ")));
        if(["worker.progress","worker.checkpoint","worker.started"].includes(type) && typeof event.data?.text==="string")row.append(node("p",event.data.text.slice(0,500),"or-prewrap"));
        list.append(row);
      }
      content.append(list.children.length ? list : node("p",t("noEvents"),"hint"));
      const nav=node("div","","actions");
      if(page.index>0)nav.append(action(node("button",t("previous"),"ghost"),()=>read(page.index-1)));
      if(page.more)nav.append(action(node("button",t("next"),"ghost"),()=>read(page.index+1)));
      if(nav.children.length)content.append(nav);
    }
    async function read(index) {
      if(page.loading || timeline!==page || !root.contains(panel))return;
      const after=page.cursors[index];
      if(content.contains(doc.activeElement))panel.children[0]?.focus?.({preventScroll:true});
      page.index=index;page.loading=true;page.error=false;show();
      try {
        const data=await request(`/api/v4/tasks/${encodeURIComponent(task.id)}/events?after=${after}`);
        if(timeline!==page)return;
        const events=Array.isArray(data.events) ? data.events : [];
        page.events=events.filter(event=>event && (!event.task_id || event.task_id===task.id));
        page.more=events.length>=100 && Number.isSafeInteger(data.cursor) && data.cursor>after;
        if(page.more)page.cursors[index+1]=data.cursor;
      } catch(error) {
        if(timeline===page && error?.name!=="AbortError")page.error=true;
      } finally {
        page.loading=false;
        if(timeline===page)page.show();
      }
    }
    page.show=show;
    panel.addEventListener("toggle",()=>{if(panel.open && !page.events && !page.error)void read(0);});
    if(panel.open && !page.events && !page.error)void read(0);
    else show();
  }

  /**
   * What can be done with the thread itself: read its note, put it away, bring it back, quiet it.
   *
   * 线索本身能做什么：读它的笔记、收起来、再拿回来、让它安静。
   */
  function renderThread(root,task) {
    const thread=threadOf(task,locale);
    const actions=node("div","","actions or-thread");
    if(thread.note && onOpenNote)actions.append(action(node("button","在知识库里看这条线索","ghost"),()=>onOpenNote(thread.note)));
    if(canManageTask(task)) {
      if(thread.archived)actions.append(action(node("button",t("restore"),"ghost"),()=>decide(task,"unarchive",{},"放回列表了。")));
      else if(TASK_TERMINAL.has(task.state))actions.append(action(node("button",t("hide"),"ghost"),()=>decide(task,"archive",{},"收起来了，在「已收起」里能找回。")));
      else if(thread.need && !snoozed(task))actions.append(action(node("button",t("later"),"ghost"),()=>decide(task,"snooze",{hours:24},"24 小时内不再提醒这件事。")));
    }
    if(snoozed(task))root.append(node("p",`提醒推迟到 ${when(thread.snoozed_until)}`,"hint"));
    if(actions.children.length)root.append(actions);
  }
  function renderPlanReview(root,task) {
    if(!canApproveTask(task))return;
    const review=node("section","","or-plan-review");
    const form=node("form");
    const approve=node("button",t("approveNow"),"primary");approve.type="submit";
    form.append(node("p",t("approveEffect"),"hint"),approve);
    bind(form,async()=>{
      if(!canApproveTask(task))return;
      await decide(task,"approve",{revision:task.revision,plan_hash:task.plan_hash},t("approvedNotice"));
    });
    review.append(form);root.append(review);
  }
  function renderStep(root,task,step,index) {
    const section=node("section","","or-step"),head=node("div","","or-card-heading");
    section.dataset.tone=stepTone(step,task);
    const waitingDependency=["queued","ready","waiting_claim"].includes(step.state) && step.depends_on?.some(id=>(task.steps || []).find(prior=>prior.id===id)?.state!=="accepted");
    const waitingAgent=step.state==="waiting_input" && !(task.questions || []).some(question=>question.step_id===step.id && question.state==="open");
    const label=step.delivery_stage ? stepLabel(step,task,locale) : waitingAgent ? "等待 Agent 继续" : stepLabel(step,task);
    const single=task.steps?.length===1 && deliveryOf(task);
    const active=Boolean(deliveryOf(task) && task.delivery.step_id===step.id);
    const name=deliveryOf(task) && step.agent_name ? stepConnection(task,step) : stepAgentName(step);
    head.append(node("h3",single ? name : `${index+1}. ${name}`));
    if(!(single || active) || step.delivery_stage!==task.delivery.stage)head.append(badge(step.delivery_stage || (waitingDependency ? "blocked" : step.state),label));
    section.append(head);
    const agent=agentForStep(step);
    if(agent) {
      const kind=AGENT_KINDS[agent.kind] || "Agent";
      const owner=agent.owner_id && t("owner",actorName(agent.owner_id));
      const facts=[agent.name!==kind && !(single && kind.endsWith(agent.name)) && kind,owner].filter(Boolean);
      if(facts.length)(active ? head : section).append(node("p",facts.join(" · "),"hint"));
    }
    if(task.swarm?.blocked_reason!=="agent_busy" && !waitingDependency && ["waiting_claim","queued","ready"].includes(step.state) && !TASK_TERMINAL.has(task.state)) {
      if(!task.delivery && agent)section.append(node("p",wakeDescription(agent),"hint"));
      else if(step.delivery_stage==="unclaimed") {
        const mode=step.agent_wake_mode ?? (step.agent_generation!=null && agent?.generation===step.agent_generation ? agent.wake_mode : null);
        if(Object.hasOwn(WAKE_LABELS,mode))section.append(node("p",t(WAKE_LABELS[mode]),"hint"));
      }
    }
    let checkWake;
    for(const wake of task.wakes || [])if(wake.step_id===step.id) {
      const summary=renderWake(section,task,step,wake);
      if(summary && !checkWake)checkWake=summary;
    }
    if(step.depends_on?.length) {
      const prior=step.depends_on.map(id=>(task.steps || []).findIndex(item=>item.id===id)).filter(at=>at>=0).map(at=>t("step",at+1));
      if(prior.length)section.append(node("p",t("depends",prior.join(locale==="en" ? ", " : "、")),"or-dependency"));
    }
    const plan=fold(`plan:${step.id}`,t("plan"),PLAN_STATES.has(task.state));
    plan.append(node("pre",step.prompt || ""),...(step.acceptance ? [node("p",t("expected"),"eyebrow"),node("p",step.acceptance,"or-prewrap")] : []));
    section.append(plan);
    const attempt=currentAttempt(step),receipt=evidenceOf(task,step);
    const result=deliveryOf(task) ? (matchesAttempt(task,step) && attempt.result) : step.result || attempt?.result;
    const event=state.progress.get(task.id)?.items.findLast(item=>item.step_id===step.id && item.attempt_id===attempt?.id);
    const recent=deliveryOf(task) && state.lastTasks.find(item=>item.id===task.id)?.steps?.find(item=>item.id===step.id);
    const progress=recent && attempt && currentAttempt(recent)?.id===attempt.id ? recent.progress_text : "";
    const message=progress || event?.data.text || attempt?.progress_text || attempt?.progress?.message || step.progress_text;
    if(typeof message==="string" && !result) {
      section.append(node("p",[t("progressText"),when(event?.created_at)].filter(Boolean).join(" · "),"eyebrow"),node("p",message.length>500 ? `${message.slice(0,500)}…` : message,"or-prewrap"));
      if(message.length>500){const complete=fold(`message:${step.id}`,"查看完整进展");complete.append(node("pre",message));section.append(complete);}
    }
    const report=(result || receipt) && renderResult(section,task,step,attempt,result,receipt);
    if(step.rejection_reason)section.append(node("p",t("reason"),"eyebrow"),node("p",step.rejection_reason,"or-prewrap"));
    const checkRun=matchesAttempt(task,step) && renderStop(section,task,step,attempt);
    if(!task.delivery && ["failed","rejected","revoked","expired","skipped"].includes(step.state) && !result)section.append(node("p","该步骤没有可验收成果。依赖它的后续步骤不会自动执行。","hint"));
    root.append(section);
    head.tabIndex=-1;
    return checkRun || checkWake || report || (deliveryOf(task)?.step_id===step.id && focusTarget) || head;
  }
  // The reader has no mutation controls. Keep it through progress on other seats,
  // close it if the exact source, execution generation, principal or task changes.
  // 阅读窗口不带审批和验收操作，只有同一任务和执行代次可以跨普通进展继续阅读。
  function readingKey(task,stepId) {
    const step=task.steps?.find(item=>item.id===stepId);
    if(!step)return "";
    return JSON.stringify([key(),task.id,task.revision,task.plan_hash,step.id,step.agent_id,
      step.agent_owner_id,step.agent_generation,step.generation,currentAttempt(step)?.id || step.current_attempt]);
  }
  function dismissReader(restore=true) {
    if(!reader)return;
    const {dialog,opener}=reader;reader=null;
    if(dialog.open)dialog.close();
    dialog.remove();
    if(restore && detail().contains(opener))opener.focus({preventScroll:true});
  }
  function resultBody(pane,task,step,text,heading) {
    const current=()=>state.task===task && key()===renderedContext && detail().contains(pane);
    const long=isLong(text);
    const formatted=text.length<=MAX_CHARS && Boolean(doc.createDocumentFragment && doc.createTextNode);
    const excerpt=long ? Array.from(text.slice(0,640)).slice(0,320).join("").split("\n",7).join("\n").trimEnd()+"…" : text;
    const body=node("div","","or-result or-prose"),tools=node("div","","or-result-tools");
    body.dir="auto";body.tabIndex=0;body.setAttribute("aria-label",heading);
    function draw(target,source,raw) {
      target.replaceChildren();
      if(raw)target.append(node("pre",source,"or-original"));
      else {
        target.append(renderMarkdown(doc,source));
        for(const table of target.querySelectorAll(".table-wrap"))table.tabIndex=0;
        for(const block of target.querySelectorAll(".code")) {
          const button=block.querySelector("[data-copy]"),code=block.querySelector("pre code");
          if(!button || !code)continue;
          button.textContent=t("copy");button.setAttribute("aria-live","polite");
          action(button,async()=>{
            if(!current() || !target.contains(code))return;
            const clipboard=(doc.defaultView || globalThis).navigator?.clipboard;
            if(clipboard?.writeText) {
              try {await clipboard.writeText(code.textContent);button.textContent=t("copied");return;}
              catch {if(!current() || !target.contains(code))return;}
            }
            button.textContent=t(selectText(code) ? "selectedText" : "copyFailed");
          },false);
        }
      }
      target.scrollTop=0;
    }
    function copyAction(active,showSource) {
      const copy=node("button",t(long ? "copyFull" : "copy"),"ghost");
      copy.setAttribute("aria-live","polite");
      return action(copy,async()=>{
        if(!active())return;
        const clipboard=(doc.defaultView || globalThis).navigator?.clipboard;
        if(clipboard?.writeText) {
          try {await clipboard.writeText(text);if(active())copy.textContent=t("copied");return;}
          catch {if(!active())return;}
        }
        copy.textContent=t(selectText(showSource()) ? "selectedText" : "copyFailed");
      },false);
    }
    function read(opener) {
      if(!current() || reader)return;
      const dialog=node("dialog","","or-reader");
      if(!dialog.showModal || !doc.body) {
        draw(body,text,!formatted);body.focus?.();return;
      }
      const active=()=>reader?.dialog===dialog && current();
      dialog.lang=locale;
      const bar=node("div","","or-reader-bar"),byline=node("div","","or-reader-author");
      const source=node("button",t("original"),"ghost"),close=node("button","","ghost or-reader-close");
      const content=node("div","","or-reading"),page=node("article","","or-prose"),title=node("h2",task.title || t("task"));
      const index=node("details","","or-contents"),toc=node("nav"),summary=node("summary",t("contents"));
      const report=node("div","","or-report");
      title.id="or-reader-title";title.tabIndex=-1;
      dialog.setAttribute("aria-labelledby",title.id);
      byline.append(createAgentAvatar(doc,step.agent_kind,"or-avatar"),node("span",stepConnection(task,step)));
      page.append(title,report);content.append(index,page);content.tabIndex=0;
      toc.setAttribute("aria-label",t("contents"));
      index.append(summary,toc);
      let raw=!formatted,headings=[],links=[],selected=-1;
      function markSection() {
        if(!active() || index.hidden || !headings.length)return;
        const line=content.getBoundingClientRect().top+72;
        let low=0,high=headings.length;
        while(low<high) {
          const middle=(low+high)>>1;
          if(headings[middle].getBoundingClientRect().top<=line)low=middle+1;
          else high=middle;
        }
        const end=content.scrollTop>0 && content.scrollHeight-content.scrollTop-content.clientHeight<2;
        const focused=end ? headings.length-1 : Math.max(0,low-1);
        if(focused===selected)return;
        links[selected]?.setAttribute("aria-current","false");selected=focused;
        links[selected]?.setAttribute("aria-current","location");
      }
      content.addEventListener("scroll",markSection,{passive:true});
      function render(showRaw) {
        raw=showRaw;
        draw(report,text,raw);
        source.textContent=t(raw ? "formatted" : "original");
        toc.replaceChildren();content.scrollTop=0;
        headings=[...report.querySelectorAll("h1,h2,h3,h4,h5,h6")].filter(item=>item.textContent.trim());
        links=[];selected=-1;
        index.hidden=raw || headings.length<2;
        if(!index.hidden) {
          index.open=doc.defaultView?.matchMedia?.("(min-width: 960px)").matches || false;
          for(const item of headings) {
            item.tabIndex=-1;
            const link=node("button","","or-jump"),number=node("span",String(links.length+1).padStart(2,"0"));
            number.setAttribute("aria-hidden","true");
            link.append(number,node("span",item.textContent));links.push(link);
            link.type="button";
            link.addEventListener("click",()=>{
              if(!active() || !report.contains(item))return;
              if(!doc.defaultView.matchMedia("(min-width: 960px)").matches)index.open=false;
              item.focus({preventScroll:true});item.scrollIntoView({block:"start",behavior:motionBehavior()});
            });
            toc.append(link);
          }
          markSection();
        }
        return report;
      }
      source.hidden=!formatted;
      close.setAttribute("aria-label",t("closeReading"));close.title=t("closeReading");
      close.append(createProductIcon(doc,"close"));
      bar.append(byline,action(source,()=>{if(active())render(!raw);},false),
        copyAction(active,()=>render(true)),action(close,()=>dismissReader(),false));
      dialog.append(bar,content);
      dialog.addEventListener("cancel",event=>{event.preventDefault();if(active())dismissReader();});
      dialog.addEventListener("close",()=>{if(active())dismissReader();});
      render(raw);
      doc.body.append(dialog);
      reader={dialog,opener,stepId:step.id,binding:readingKey(task,step.id)};
      dialog.showModal();title.focus({preventScroll:true});markSection();
    }
    let raw=!formatted;
    draw(body,excerpt,raw);
    const original=node("button",t("original"),"ghost");
    function inlineSource(showRaw) {
      raw=showRaw;draw(body,text,raw);
      original.textContent=t(raw ? "formatted" : "original");
      body.focus?.();return body;
    }
    if(long) {
      const full=node("button",t("full"),"ghost or-read");
      full.setAttribute("aria-haspopup","dialog");
      tools.append(action(full,()=>read(full),false));
    } else if(formatted && body.textContent!==text) {
      tools.append(action(original,()=>{if(current())inlineSource(!raw);},false));
    }
    tools.append(copyAction(current,()=>inlineSource(true)));
    pane.append(body,tools);
  }
  function renderResult(section,task,step,attempt,result,receipt) {
    const allow=action=>canManageTask(task) && canReview(task,step,action,attempt) && (action!=="accept" || canAcceptTask(task));
    const reviewing=allow("accept") || allow("reject"), info=deliveryOf(task);
    const heading=info ? t(reviewing ? "reported" : "evidence") : "提交的成果";
    const pane=fold(`result:${step.id}:${attempt?.id}`,heading,!info || (reviewing && !info.step_id) || info.step_id===step.id || task.steps.length===1);
    pane.classList.add("or-evidence");
    target(task,reviewing ? "review_result" : "view_evidence",step,pane.children[0]);
    if(info) {
      const facts=[receipt?.late===true && t("late"),reportLabel(receipt || result,locale),
        when(receipt?.received_at || attempt?.result_received_at),receipt?.artifact_count>0 && t("files",receipt.artifact_count)];
      pane.append(node("p",facts.filter(Boolean).join(" · "),"or-receipt"));
    }
    const text=typeof result==="string" ? result : result?.text || result?.summary;
    if(typeof text==="string" && text)resultBody(pane,task,step,text,heading);
    else if(!result?.artifacts?.length)pane.append(node("p",t("unavailable"),"hint"));
    if(!info && result?.outcome==="failed")pane.append(node("p","执行端报告没有完成。","or-attention"));
    if(Array.isArray(result?.artifacts) && result.artifacts.length) {
      const files=node("div","","or-files");
      for(const artifact of result.artifacts) {
        if(!artifact)continue;
        const path=artifactPath(artifact),name=artifact.name || artifact.filename || t("file");
        if(path && downloadArtifact)files.append(action(node("button",t("download",name),"ghost or-file"),async()=>{
          if(state.task===task && key()===renderedContext)await downloadArtifact(path,name);
        }));
        else files.append(node("p",`${name} · ${t("noDownload")}`,"hint"));
      }
      pane.append(files);
    }
    section.append(pane);
    if(!reviewing)return pane.children[0];
    const decision={step_id:step.id,attempt_id:attempt.id,revision:task.revision,plan_hash:task.plan_hash};
    const actions=node("div","","actions or-review");
    if(allow("accept"))actions.append(action(node("button",t("accept"),"primary"),async()=>{
      if(allow("accept"))await decide(task,"accept",decision,t("acceptedNotice"));
    }));
    if(allow("reject")) {
      const rejection=fold(`reject:${step.id}:${attempt.id}`,t("reject"));
      const form=node("form"),reason=textarea("reason","",2,2000);reason.required=true;
      const submit=node("button",t("rejectNow"),"danger");submit.type="submit";
      form.append(label(t("reason"),reason),node("p",rejectImpact(task,step,locale),"hint"),submit);
      bind(form,async()=>{
        if(!allow("reject"))return;
        if(!reason.value.trim())throw new Error(t("reason"));
        await decide(task,"reject",{...decision,reason:reason.value.trim()},t("rejectedNotice"));
      });
      rejection.append(form);actions.append(rejection);
    }
    pane.append(actions);
    return pane.children[0];
  }
  function renderStop(section,task,step,attempt) {
    const generation=Number.isSafeInteger(attempt.generation) && attempt.generation>0 ? t("generation",attempt.generation) : "";
    if(attempt.stopped_at!=null) {
      if(Number.isFinite(attempt.stopped_at) && attempt.stopped_at>0 && typeof attempt.stopped_by==="string" && attempt.stopped_by.trim()) {
        const receipt=fold(`stop:${step.id}:${attempt.id}`,t("stopReceipt"));
        receipt.append(node("p",[generation,t("recordedBy",actorName(attempt.stopped_by)),when(attempt.stopped_at)].filter(Boolean).join(" · "),"or-receipt"));
        if(attempt.stop_note)receipt.append(node("p",attempt.stop_note,"or-prewrap"));
        section.append(receipt);
      }
      return;
    }
    // An accepted attempt can have an optional owner attestation. It is never a release or a new task.
    // 已验收的执行可以由资源所有者补充证明，这个操作不会释放占用或创建新任务。
    const accepted=step.state==="accepted" || attempt.state==="accepted";
    const allowed=()=>{
      if(!canWrite() || !matchesAttempt(task,step,attempt) || attempt.stopped_at!=null)return false;
      const owner=step.agent_owner_id || agentById(step.agent_id)?.owner_id;
      if(owner && owner!==context().me.principal.id)return false;
      if(accepted)return step.can_record_stop===true && step.agent_owner_id===context().me.principal.id
        && Boolean(generation) && step.state==="accepted" && attempt.state==="accepted"
        && Number.isSafeInteger(step.agent_generation) && step.agent_generation>0 && step.agent_generation===attempt.agent_generation
        && step.current_attempt===attempt.id && step.generation===attempt.generation;
      return step.can_confirm_stopped===true;
    };
    if(!allowed())return;
    const direct=nextAction(task)==="verify_execution" && task.delivery.step_id===step.id;
    const pane=fold(`register:${step.id}:${attempt.id}`,t(accepted ? "recordStop" : "confirmStop"),direct);
    if(!accepted)target(task,"verify_execution",step,pane.children[0]);
    const form=node("form");
    if(generation)form.append(node("strong",generation));
    form.append(node("p",t(accepted ? "stopEffect" : "releaseEffect"),"hint"));
    const verify=accepted || deliveryOf(task);
    const note=textarea("note","",2,1000),checked=check("verified",t("checked"));
    if(verify) {
      checked.control.required=true;note.required=true;
      form.append(checked.el,label(t("note"),note));
    }
    const submit=node("button",t(accepted ? "submitStop" : "confirmStop"),"danger");submit.type="submit";form.append(submit);
    const attemptId=attempt.id;
    bind(form,async()=>{
      if(!allowed() || attempt.id!==attemptId)return;
      if(verify && (!checked.control.checked || !note.value.trim()))throw new Error(t("verifyNote"));
      await decide(task,"stopped",{step_id:step.id,attempt_id:attemptId,note:verify ? note.value.trim() : STOPPED_NOTE},t("stopRecorded"));
    });
    pane.append(form);section.append(pane);
    if(!accepted)return pane.children[0];
  }
  function renderQuestion(root,task,question) {
    const step=task.steps?.find(item=>item.id===question.step_id);
    const allowed=()=>canManageTask(task) && canAnswer(task,question);
    const section=node("section","","task-question");
    const title=question.state==="open" ? (allowed() ? t("waiting_input") : t("readOnly")) : question.state==="answered" ? t("answered") : t("noQuestion");
    section.tabIndex=-1;
    section.append(node("h3",task.swarm && step ? `${stepConnection(task,step)} · ${title}` : title),node("p",question.text || question.question || "","or-prewrap"));
    if(question.state!=="open"){
      if(question.answer)section.append(node("p",question.answer,"or-prewrap"));
      if(question.state==="answered" && step?.state==="waiting_input" && !TASK_TERMINAL.has(task.state))section.append(node("p","回答已发送，等待执行端读取并继续。","hint"));
    } else if(allowed()) {
      target(task,"answer",step,section);
      const form=node("form"),answer=question.choices?.length ? select("answer",[["",t("pick")],...question.choices.map(choice=>[String(choice),String(choice)])]) : textarea("answer","",3,8000);
      const binding=questionKey(task,question),draft=answers.get(binding);
      const prompt=JSON.stringify([question.text || question.question,question.choices]);
      if(draft?.prompt===prompt) {
        answer.value=draft.value;form.dataset.dirty=form.dataset.answerSaved="1";
      } else answers.delete(binding);
      answer.addEventListener("input",()=>{
        if(!binding || binding!==questionKey(task,question) || renderedContext!==key() || !root.contains(form))return;
        if(answer.value)answers.set(binding,{prompt,value:answer.value});
        else answers.delete(binding);
        form.dataset.answerSaved="1";
      });
      answer.required=true;
      const submit=node("button",t("send"),"primary");submit.type="submit";form.append(label(t("answerLabel"),answer),submit);
      answer.addEventListener("keydown",event=>{
        if(event.key==="Enter" && (event.metaKey || event.ctrlKey) && !event.isComposing){event.preventDefault();form.requestSubmit?.();}
      });
      bind(form,async()=>{
        if(!binding || binding!==questionKey(task,question) || !root.contains(form))return;
        if(!answer.value.trim())throw new Error("请填写回答。");
        if(question.choices?.length && !question.choices.includes(answer.value))throw new Error("请选择当前问题提供的选项。");
        await decide(task,`questions/${encodeURIComponent(question.id)}/answer`,{answer:question.choices?.length ? answer.value : answer.value.trim()},
          t("answerSent"),()=>answers.delete(binding));
      });
      section.append(form);
    }
    root.append(section);return section;
  }
  function renderWake(root,task,step,wake) {
    const status=wakeStatus(wake);
    if(!task.delivery || status.attention || wake.state==="stopped")root.append(node("p",status.message,status.attention ? "or-attention" : "hint"));
    const id=wake.id || wake.wake_id;
    const allowed=()=>canWrite() && id && wake.can_confirm_stopped===true && wake.claimed_at==null && ["sent","uncertain"].includes(wake.state)
      && (!step.agent_owner_id || step.agent_owner_id===context().me.principal.id);
    if(!allowed())return;
    const pane=fold(`wake:${id}`,t("wakeSubmit"),nextAction(task)==="verify_wake" && task.delivery.step_id===step.id);
    target(task,"verify_wake",step,pane.children[0]);
    const form=node("form");
    const submit=node("button",t("wakeSubmit"),"danger");submit.type="submit";
    form.append(node("p",t("wakeEffect"),"hint"),submit);
    bind(form,async()=>{
      if(allowed() && confirmAction(t("wakeEffect")))await decide(task,`wakes/${encodeURIComponent(id)}/stopped`,{note:STOPPED_NOTE},t("wakeStopped"));
    });
    pane.append(form);root.append(pane);
    return pane.children[0];
  }
  async function refreshTasks(force=false) {
    if(force && !refreshRequired && editing(get("collaboration-detail"))){notice("已保留尚未提交的内容；提交后会刷新任务详情。");await loadTasks(false);}
    else await loadTasks(force);
  }
  return {loadAgents,loadTasks,refreshTasks,openTask,openComposer,focusSearch,discardComposer,hasDraft,clear,renderTask,renderAgents,get selectedTaskId(){return state.taskId;}};
}
