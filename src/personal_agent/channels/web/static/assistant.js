// Cards for the assistant. They show state kept by the server. The model can only propose a named
// action; the buttons and forms here are what carry it out.
// 助理的卡片。状态由服务器保存；模型只能提出一个具名操作，真正执行的是这里的按钮和表单。
//
// Two places show them. The chat keeps only the cards that wait for a decision (approve, accept,
// answer, fill in). Progress, results and history live in the task board, which the page docks
// beside the chat or puts behind a tab.
// 两个位置：对话里只放需要你做决定的卡片（批准、验收、回答、填写）；进展、成果和历史放进任务面板，
// 由页面停靠在对话旁边，窄屏则放到标签页里。
import { buildTaskRequest, buildStepRequest, buildAnswerRequest } from "./query.js";
import { createOrchestrationUI, swarmPanel, wakeDescription, createDescription, secretReferences, artifactPath, agentDeclarations } from "./orchestration.js";
import { AGENT_KINDS, statusLabel, currentAttempt, threadFor, toneOf, stepTone, stepLabel, progressOf, whoOf, latestProgress, byUrgency, planFacts, rejectImpact, spanLabel, askerOf, resultText, isLong, visibilityLabel,
  taskLocale, taskText, swarmOf, swarmLabel, canReuseSwarm, stepConnection, actionLabel, deliveryOf, taskForRole, nextAction, decisionOpen, matchesAttempt, canAnswer, canReview, evidenceOf, reportLabel, failurePending } from "./task-model.js";
import { createAgentMark, createAgentAvatar, createProductIcon, createTaskGlyph, createStepBar } from "./product-shell.js";
import { agoLabel, expiresIn } from "./format.js";
import { MAX_CHARS, renderMarkdown } from "./md.js";
import { dismissSheet, presentSheet } from "./sheet.js";

const CLOSED = new Set(["completed", "dismissed", "stale", "executing", "uncertain", "succeeded", "failed", "expired", "revoked", "cancelled", "cancel_requested", "cancelling", "accepted", "rejected", "stopped"]);
// What each waiting card asks of the person, in the words the task panel's list uses.
// 每种等待中的卡片要你做什么，用任务面板列表里的说法。
const NEED_LABEL = { execution_approval: "等你批准执行", agent_plan: "等你批准计划", agent_result: "等你验收", execution_question: "等你回答", agent_question: "等你回答", workspace_action: "等你填写" };
// The picture and the name each kind of card wears in its header.
// 每种卡片在页头里戴的图形和名字。
const KINDS = {
  execution_approval: ["shield", "批准执行"], agent_plan: ["begin", "批准计划"], agent_result: ["result", "验收成果"],
  execution_question: ["question", "需要你回答"], agent_question: ["question", "需要你回答"], workspace_action: ["spark", "待你填写"],
};
// What a card says once the person has decided: a receipt for what was done, not a promise.
// 一张卡片在这个人做了决定之后说的话：是对已经做了的事的回执，不是承诺。
const RECEIPT = {
  "execution_approval:approve": "已批准，等电脑领取并执行。", "execution_approval:deny": "已拒绝，不会执行。",
  "agent_plan:approve": "已批准，开始派发。", "agent_plan:cancel": "已取消这份计划。",
  "agent_result:accept": "已验收通过。", "agent_result:reject": "已记为不通过。",
  "execution_question:answer": "已回答，对方会接着做。", "agent_question:answer": "已回答，对方会接着做。",
};
const BOARD_SECTIONS = ["needs", "active", "done"];
// The reasons a person gives most often for turning a result down: one tap puts the words in.
// 人拒绝一个成果时最常给的理由：点一下，就把这句话写进去。
const REASONS = ["incompleteWork", "errors", "format", "offTarget"];
const CARD_STAGE = { agent_result: "awaiting_acceptance", agent_question: "waiting_input", agent_plan: "awaiting_approval" };
const RECEIPT_MS = 2600, LEAVE_MS = 180;
// Local navigation and chat prompts. Task terminology still comes from task-model.
// 本地导航与对话草稿。任务术语继续复用 task-model。
const CHAT_COPY = {
  shortcuts: ["快捷操作", "快速操作", "Quick actions", "クイック操作"],
  organize: ["看看待办", "查看待辦", "Check tasks", "タスク確認"],
  collect: ["记笔记", "記筆記", "Take notes", "メモを書く"],
  remind: ["设提醒", "設提醒", "Remind me", "リマインド"],
  begin: ["交办任务", "交辦任務", "Plan a task", "計画を立てる"],
  organizePrompt: ["帮我看看现在有哪些需要我处理的事情。", "幫我看看現在有哪些需要我處理的事情。", "What needs my attention now?", "今、私の対応が必要なことを教えてください。"],
  collectPrompt: ["帮我记一篇笔记：", "幫我記一篇筆記：", "Take a note about ", "次の内容をメモしてください。\n"],
  remindPrompt: ["帮我安排一个提醒：", "幫我安排一個提醒：", "Remind me to ", "リマインダーを設定してください。\n"],
  beginPrompt: ["我想交办一项任务，请先帮我拟好计划：", "請先幫我擬好任務計畫：", "Draft a plan for this task first. ", "まずタスクの計画を作成してください。\n"],
  previousItem: ["上一条", "上一則", "Previous item", "前の項目"],
  nextItem: ["下一条", "下一則", "Next item", "次の項目"],
  switchItem: ["切换待办", "切換待辦", "Switch items", "項目を切り替える"],
  viewProgress: ["查看进度", "查看進度", "View progress", "進捗を見る"],
  returnToItem: ["返回待办", "返回待辦", "Back to item", "項目に戻る"],
  fullPlan: ["查看完整派发内容", "檢視完整派發內容", "Show all instructions", "依頼内容をすべて表示"],
  updates: ["任务动态", "任務動態", "Task updates", "タスクの状況"],
  waiting: ["等待确认", "等待確認", "Pending confirmation", "確認待ち"],
  otherSpace: ["来自其他空间", "來自其他空間", "From another space", "別のスペースから"],
  loading: ["正在查看任务…", "正在讀取任務…", "Loading tasks…", "タスクを読み込み中…"],
  noTasks: ["还没有任务", "還沒有任務", "No tasks yet", "タスクはまだありません"],
  noTasksHint: ["在对话里交办任务。", "在對話中交辦任務。", "Start a task in chat.", "チャットからタスクを依頼できます。"],
  refreshFailed: ["任务暂时无法更新。", "任務暫時無法更新。", "Couldn’t refresh tasks.", "タスクを更新できません。"],
  checkNetwork: ["请检查网络，再试一次。", "請檢查網路，再試一次。", "Check your connection and try again.", "接続を確認して再試行してください。"],
  readFailed: ["待办暂时无法更新，请稍后重试。", "暫時無法更新待辦，請稍後再試。", "Couldn’t update tasks. Try again later.", "タスクを更新できません。あとでやり直してください。"],
  tryAgain: ["重试", "重試", "Retry", "再試行"],
};
const chatText = (key, locale) => CHAT_COPY[key][{ "zh-CN": 0, "zh-TW": 1, en: 2, ja: 3 }[locale] ?? 0];
const composing = event => event.isComposing || event.keyCode === 229;
const ROLES = [["member", "成员 · 交办任务、编辑笔记"], ["viewer", "访客 · 查看项目内容"], ["owner", "负责人 · 管理项目与成员"]];
const txt = value => typeof value === "string" ? value : "";
const lines = value => Array.isArray(value) ? value.join("\n") : txt(value);
const splitLines = value => txt(value).split(/\r?\n/).map(item => item.trim()).filter(Boolean);
const identifier = value => {
  if ((typeof value !== "string" && typeof value !== "number") || !String(value)) throw new Error("操作对象已失效，请刷新待办。");
  return encodeURIComponent(String(value));
};
const post = (path, json, method = "POST") => ({ path, method, json });
// Older card feeds may still include a question or a result after its decision window closed.
// 旧版卡片流可能在可操作时段结束后仍带有提问或回报。
const DECISIONS = new Set(["agent_result", "agent_question", "agent_plan"]);
const CHAT_ACTIONS = {
  agent_plan: ["approve", "cancel"], agent_result: ["accept", "reject"], agent_question: ["answer"],
  execution_approval: ["approve", "deny"], execution_question: ["answer"], workspace_action: ["open"],
};
function eligible(card, action) {
  const { task, step, attempt, question, job, job_id, plan_hash, revision } = card.data || {};
  if (card.kind === "execution_approval") return (!job?.id || job.id === job_id)
    && (!job?.plan_hash || job.plan_hash === plan_hash) && (!job?.state || job.state === "awaiting_approval");
  if (card.kind === "execution_question") return (!question?.state || question.state === "open")
    && question?.can_answer !== false && (question?.task_revision == null || question.task_revision === (revision ?? task?.revision))
    && (revision == null || task?.revision == null || revision === task.revision);
  if (!DECISIONS.has(card.kind)) return true;
  if (task?.delivery == null) {
    const seat = task?.steps?.find(item => item.id === (step?.id || question?.step_id));
    const active = seat?.current_attempt?.id ?? seat?.current_attempt ?? (seat && currentAttempt(seat)?.id);
    const requested = attempt?.id ?? question?.attempt_id;
    return (!task || decisionOpen(task)) && task?.can_manage !== false
      && step?.[`can_${action}`] !== false && seat?.[`can_${action}`] !== false && task?.[`can_${action}`] !== false
      && question?.can_answer !== false && (!question?.state || question.state === "open")
      && (!active || !requested || active === requested)
      && (seat?.generation == null || attempt?.generation == null || seat.generation === attempt.generation)
      && (seat?.agent_generation == null || attempt?.agent_generation == null || seat.agent_generation === attempt.agent_generation);
  }
  if (!decisionOpen(task) || task.can_manage === false) return false;
  if (card.kind === "agent_plan") return nextAction(task) === "approve" && task.can_approve === true && ["approve", "cancel"].includes(action);
  const current = task.steps?.find(item => item.id === (step?.id || question?.step_id));
  if (!current || !matchesAttempt(task, current)) return false;
  const run = currentAttempt(current);
  if (card.kind === "agent_question") return action === "answer" && canAnswer(task, question)
    && task.questions?.some(item => item.id === question.id && item.step_id === current.id && canAnswer(task, item));
  const report = attempt || (step && currentAttempt(step));
  return Boolean(step && run.id === report?.id && step[`can_${action}`] !== false
    && canReview(task, current, action, report) && canReview(task, current, action));
}
const can = (card, action) => !CLOSED.has(card.status) && Array.isArray(card.actions) && card.actions.some(item => item?.id === action) && eligible(card, action);
const actionable = card => Object.hasOwn(CHAT_ACTIONS, card.kind) && CHAT_ACTIONS[card.kind].some(action => can(card, action));

function currentCards(feed, role) {
  const projected = new Map(feed.filter(card => card.kind === "task_status" && card.data?.task?.delivery)
    .map(card => [card.data.task.id, card.data.task]));
  const cards = [];
  for (const card of feed) {
    const original = card.data?.task, task = taskForRole(projected.get(original?.id) || original, role);
    if (!DECISIONS.has(card.kind) || task?.delivery == null) {
      if (card.kind === "task_status" && task?.thread?.archived) continue;
      if (role === "viewer" && DECISIONS.has(card.kind)) continue;
      cards.push(card.kind === "task_status" && task !== original ? { ...card, data: { ...card.data, task } } : card);
      continue;
    }
    if (task.thread?.archived || original.revision !== task.revision || original.plan_hash !== task.plan_hash) continue;
    const check = { ...card, data: { ...card.data, task } };
    const actions = role === "viewer" || !Array.isArray(card.actions) ? [] : card.actions.filter(item => item && can(check, item.id));
    if (actions.length) {
      // Validate the card's original attempt first. Then show exactly what the current task permits.
      // 先核对卡片原有的执行代次，再只展示当前任务允许操作的内容。
      if (card.kind === "agent_result") {
        check.data.step = task.steps.find(step => step.id === card.data.step.id);
        check.data.attempt = currentAttempt(check.data.step);
      } else if (card.kind === "agent_question") {
        check.data.question = task.questions.find(item => item.id === card.data.question.id);
      }
      cards.push({ ...check, actions });
    } else if (card.kind === "agent_plan" && !projected.has(task.id)) {
      cards.push({ ...card, kind: "task_status", actions: [], data: { task, execution_kind: "agent" } });
    }
  }
  return cards;
}
function cardSignature(card) {
  if (!["execution_question", "agent_question", "agent_result"].includes(card.kind)) return JSON.stringify(card);
  const data = card.data || {}, task = data.task || {};
  // Progress in an unrelated parallel step must not erase an answer being typed.
  // The operation's own version, state, permissions and frozen content still invalidate it.
  // 一个无关的并行步骤里的进展，不能抹掉正在输入的回答。这次操作自己的版本、状态、权限和冻结的内容，
  // 仍然会让它失效。
  const step = task.steps?.find(item => item.id === data.question?.step_id);
  const run = step && currentAttempt(step);
  return JSON.stringify({ ...card, data: { ...data, task: {
    id: task.id, title: task.title, revision: task.revision, plan_hash: task.plan_hash,
    actor_id: task.actor_id, space_id: task.space_id, visibility: task.visibility,
    asker: step && [step.id, step.agent_id, step.agent_name, step.agent_generation, step.generation,
      step.current_attempt?.id ?? step.current_attempt, run?.id, run?.generation, run?.agent_generation],
  } } });
}

// A successful response belongs to one revision and one execution. Navigation and changing
// progress do not identify a new decision. Keep only identifiers, never the submitted text.
// 成功回执只对应原来的版本和执行代次。切换待办与进度更新不改变操作，仅保留标识，不保存提交内容。
function operationKey(card) {
  const { task, step, attempt, question, job_id, revision, plan_hash } = card.data || {};
  const seat = step || task?.steps?.find(item => item.id === question?.step_id);
  const run = attempt || (seat && currentAttempt(seat));
  return JSON.stringify([card.kind, card.id, card.data?.space_id, task?.id, task?.revision ?? revision, task?.plan_hash ?? plan_hash,
    seat?.id ?? question?.step_id, run?.id ?? question?.attempt_id ?? seat?.current_attempt,
    run?.generation ?? seat?.generation, run?.agent_generation ?? seat?.agent_generation, question?.id, job_id]);
}

/**
 * No URL, verb, or extra request field supplied by a model is interpreted here.
 *
 * 这里不会解释模型提供的任何 URL、动词或额外的请求字段。
 */
export function workspaceRequest(action, target, payload, routing = {}) {
  switch (action) {
    case "create_space": return post("/api/v3/spaces", payload);
    case "invite_member": return post("/api/v3/invites", payload);
    case "accept_project_invite": return post("/api/v3/enroll", payload);
    case "change_member": return post("/api/v3/members", payload);
    case "pair_device": return post("/api/v3/devices/pair", payload);
    case "revoke_device": return post(`/api/v3/devices/${identifier(target)}/revoke`, payload);
    case "create_recovery_code": return post("/api/v3/recovery-code", payload);
    case "bind_channel": return post("/api/v3/channel-binding", payload);
    case "revoke_channel": return post("/api/v3/channel-bindings/revoke", payload);
    case "invite_node": return post("/api/v3/node-invites", payload);
    case "revoke_node": return post(`/api/v3/nodes/${identifier(target)}/revoke`, payload);
    case "write_knowledge": return post("/api/v3/knowledge", payload);
    case "create_execution_task": return post("/api/v3/tasks", payload);
    case "revise_execution_task": return post(`/api/v3/tasks/${identifier(target)}/revise`, payload);
    case "add_execution_step": return post(`/api/v3/tasks/${identifier(target)}/steps`, payload);
    case "cancel_execution_task": return post(`/api/v3/tasks/${identifier(target)}/cancel`, payload);
    case "create_agent": return post("/api/v4/agents", payload);
    case "edit_agent": return post(`/api/v4/agents/${identifier(target)}`, payload, "PATCH");
    case "rotate_agent_token": return post(`/api/v4/agents/${identifier(target)}/token`, payload);
    case "revoke_agent": return post(`/api/v4/agents/${identifier(target)}/revoke`, payload);
    case "create_agent_task": return post("/api/v4/tasks", payload);
    case "cancel_agent_task": return post(`/api/v4/tasks/${identifier(target)}/cancel`, payload);
    case "confirm_agent_stopped": return post(`/api/v4/tasks/${identifier(target)}/stopped`, payload);
    case "confirm_wake_stopped": return post(`/api/v4/tasks/${identifier(target)}/wakes/${identifier(routing.wake_id)}/stopped`, { note: payload.note });
    default: throw new Error("这项操作暂不支持，请说明你要完成的事情。");
  }
}

/**
 * Native approvals retain the precise revision/hash/attempt the person actually reviewed.
 *
 * 原生审批保留这个人实际审阅过的确切修订版本、哈希和尝试。
 */
export function nativeCardRequest(card, action, input = {}) {
  if (!can(card, action)) throw new Error("这条待办已变化，请刷新后查看。");
  const data = card.data || {}, task = data.task || {};
  if (card.kind === "execution_approval" && ["approve", "deny"].includes(action)) {
    if (!data.space_id || !data.job_id || !data.plan_hash) throw new Error("执行计划不完整，请刷新待办。");
    return post("/api/v3/review-jobs", { space_id: data.space_id, job_id: data.job_id, plan_hash: data.plan_hash, allowed: action === "approve" });
  }
  const base = `/api/${card.kind === "execution_question" ? "v3" : "v4"}/tasks/${identifier(task.id)}`;
  if (card.kind === "agent_plan") {
    if (action === "cancel") return post(`${base}/cancel`, {});
    if (action === "approve" && task.plan_hash && Number.isInteger(task.revision)) return post(`${base}/approve`, { revision: task.revision, plan_hash: task.plan_hash });
  }
  if (card.kind === "agent_result" && ["accept", "reject"].includes(action)) {
    const step = data.step || {}, attempt = data.attempt || currentAttempt(step) || {};
    if (!step.id || !attempt.id || !task.plan_hash || !Number.isInteger(task.revision)) throw new Error("成果信息已变化，请刷新待办。");
    const body = { step_id: step.id, attempt_id: attempt.id, revision: task.revision, plan_hash: task.plan_hash };
    if (action === "reject") {
      if (!txt(input.reason).trim()) throw new Error("请说明哪里没做到位。");
      body.reason = input.reason.trim();
    }
    return post(`${base}/${action}`, body);
  }
  if (["execution_question", "agent_question"].includes(card.kind) && action === "answer") {
    const question = data.question || {};
    if (!txt(input.answer).trim()) throw new Error("请填写回答。");
    const answer = question.choices?.length ? input.answer : input.answer.trim();
    if (question.choices?.length && !question.choices.includes(answer)) throw new Error("请选择当前问题提供的选项。");
    const revision = data.revision ?? task.revision;
    if (card.kind === "execution_question" && !Number.isInteger(revision)) throw new Error("问题版本已变化，请刷新待办。");
    return post(`${base}/questions/${identifier(question.id)}/answer`, card.kind === "execution_question" ? buildAnswerRequest(answer, revision) : { answer });
  }
  throw new Error("这条待办暂不支持此操作。");
}

function makeNode(doc, tag, text = "", className = "") {
  const node = doc.createElement(tag);
  if (text) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

/**
 * A greeting that follows the clock, so the first sentence of the day sounds like a person.
 *
 * 一句跟着时钟走的问候，让一天里的第一句话，听起来像一个人说的。
 */
export function greeting(hour) {
  if (!Number.isInteger(hour) || hour < 0 || hour > 23) return "你好";
  if (hour < 5) return "夜深了";
  if (hour < 11) return "早上好";
  if (hour < 13) return "中午好";
  if (hour < 18) return "下午好";
  return "晚上好";
}

export function createAssistantWelcome({ document: doc, onPrompt, onAssign, now = () => new Date() }) {
  const locale = taskLocale(doc);
  const welcome = makeNode(doc, "section", "", "assistant-welcome");
  const brand = makeNode(doc, "h2", "", "assistant-brand");
  brand.append(createAgentMark(doc), makeNode(doc, "span", "栖序"));
  welcome.append(brand);
  // Prompt-only clients retain their short greeting and plan draft.
  // 只支持对话草稿的旧入口保留简短问候和拟计划功能。
  if (!onAssign && locale === "zh-CN") welcome.append(makeNode(doc, "p", greeting(now().getHours()), "assistant-eyebrow"));
  const prompts = makeNode(doc, "div", "", "assistant-shortcuts");
  prompts.lang = locale;
  prompts.setAttribute("role", "group");
  prompts.setAttribute("aria-label", chatText("shortcuts", locale));
  const buttons = new Map();
  function shortcut(kind) {
    if (buttons.has(kind)) return buttons.get(kind);
    const assign = kind === "single" || kind === "swarm";
    const label = assign ? taskText(kind, locale) : chatText(kind, locale);
    const button = makeNode(doc, "button", "", "assistant-shortcut");
    button.type = "button";
    button.dataset.kind = kind;
    if (assign) button.setAttribute("aria-haspopup", "dialog");
    button.append(createProductIcon(doc, kind === "organize" ? "tasks" : kind), makeNode(doc, "span", label));
    button.addEventListener("click", () => {
      if (button.disabled || prompts.hidden || button.parentElement !== prompts) return;
      if (assign) return onAssign(kind, button);
      onPrompt(chatText(`${kind}Prompt`, locale));
    });
    buttons.set(kind, button);
    return button;
  }
  // The page may put these actions below the single, live composer. Keep their nodes stable.
  // 页面可将这组操作排在同一个真实输入框下方。键入时不重建节点。
  let mode;
  welcome.setAvailable = (canAssign, readOnly = false, busy = false) => {
    const enabled = Boolean(onAssign && canAssign);
    if (mode !== enabled) {
      mode = enabled;
      const actions = enabled ? ["single", "swarm"] : [];
      if (onPrompt) {
        if (!enabled) actions.push("organize");
        actions.push("collect", "remind");
        if (!onAssign) actions.push("begin");
      }
      prompts.replaceChildren(...actions.map(shortcut));
    }
    prompts.hidden = Boolean(readOnly) || !prompts.children.length;
    for (const control of prompts.children) control.disabled = Boolean(readOnly || busy);
  };
  welcome.setAvailable(false);
  welcome.append(prompts);
  return welcome;
}

// The chat keeps one assignment draft per current page and identity. It uses the workbench
// form directly so no private text crosses a navigation boundary, a URL or browser storage.
// 聊天仅为当前页面与身份保留一份交办草稿。直接复用工作台表单，私密文字不经过跳转、地址或浏览器存储。
export function createChatAssignments({ document: doc = globalThis.document, api, read, onCreated, onNotice, agentsHref, randomUUID, confirm }) {
  const locale = taskLocale(doc), t = key => taskText(key, locale);
  const node = (tag, text = "", cls = "") => makeNode(doc, tag, text, cls);
  const strip = node("div", "", "assignment-shortcuts");
  strip.lang = locale; strip.hidden = true;
  strip.setAttribute("role", "group"); strip.setAttribute("aria-label", t("newAssignment"));
  const dialog = node("dialog", "", "sheet assignment-sheet");
  dialog.lang = locale; dialog.setAttribute("aria-labelledby", "assignment-title");
  const grip = node("span", "", "sheet-grabber"), head = node("header"), title = node("h2", t("newAssignment"));
  title.id = "assignment-title"; title.tabIndex = -1;
  const close = node("button", "", "assistant-button icon");
  close.type = "button"; close.setAttribute("aria-label", t("closeDraft")); close.title = t("closeDraft");
  close.append(createProductIcon(doc, "close"));
  close.addEventListener("click", () => dismissSheet(dialog));
  head.append(title, close);
  const body = node("div", "", "sheet-body"), status = node("p", "", "assignment-status");
  const host = node("div", "", "assignment-host"), discard = node("button", t("discardDraft"), "assistant-button ghost");
  const retry = node("button", chatText("tryAgain", locale), "assistant-button");
  retry.type = "button"; retry.hidden = true;
  const media = node("p", t("textOnly"), "assignment-media");
  status.setAttribute("role", "status"); status.hidden = media.hidden = discard.hidden = true;
  discard.type = "button"; discard.name = "discard_draft";
  body.append(media, host, retry, discard); dialog.append(grip, head, status, body);
  let me = null, origin = null, source = "", turn = 0, mounted = false, alive = true, busy = false;
  let retryLoad = null;
  const context = () => ({ me, space: me?.space_id });
  const identity = data => JSON.stringify([data?.space_id, data?.principal?.id, data?.principal?.authz_version, data?.role]);
  function notice(message, error = false) {
    status.textContent = message; status.hidden = !message;
    status.className = error ? "assignment-status assistant-error" : "assignment-status";
  }
  const editor = createOrchestrationUI({
    document: doc, composeRoot: host, getContext: context, notice, randomUUID, confirm,
    api: (path, options) => api(path, { method: options.method, json: options.body }),
    onOpenAgents: agentsHref ? () => { if (alive && me) doc.defaultView.location.assign(agentsHref); } : null,
    onPlanCreated: async (task, { found, keepDraft, prompt }) => {
      if (!alive || !me) return;
      const original = source.trim() === prompt.trim() ? source : "";
      origin = null;
      if (!keepDraft) source = "";
      if (dialog.open) dialog.close();
      await onCreated?.(task, { source: original, keepDraft, found });
    },
  });
  function clear() {
    turn++; busy = false; origin = retryLoad = null; source = "";
    if (dialog.open) dialog.close();
    editor.clear(); notice(""); media.hidden = discard.hidden = retry.hidden = true;
  }
  function setContext(next) {
    if (!alive) return;
    if (!next?.principal?.id || !next.space_id || !["member", "owner"].includes(next.role)) next = null;
    if (identity(next) !== identity(me)) clear();
    me = next; strip.hidden = !me;
  }
  discard.addEventListener("click", () => {
    if (!busy && editor.discardComposer()) { source = ""; dialog.close(); }
  });
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    if (alive && me && origin?.isConnected !== false) origin?.focus?.({ preventScroll: true });
    origin = retryLoad = null;
  });
  retry.addEventListener("click", () => {
    if (!retry.hidden && dialog.open && retryLoad) return open(retryLoad.kind, origin, retryLoad.team, true);
  });
  async function open(kind, opener, team = null, retrying = false) {
    if (!alive || !me || busy || (dialog.open && !retrying) || !["single", "swarm"].includes(kind) || (team && !canReuseSwarm(team, me))) return;
    const input = read();
    if (!input || input.busy) return;
    const text = team ? "" : input.text;
    if (text.length > 12000 && !editor.hasDraft()) { onNotice?.(t("tooLongDraft"), true); return; }
    const id = ++turn;
    origin = opener; busy = true; dialog.setAttribute("aria-busy", "true");
    notice(t("loadingAgents")); media.hidden = !input.files || Boolean(team);
    retryLoad = null; retry.hidden = discard.hidden = host.hidden = true; body.scrollTop = 0;
    if (!mounted) { presentSheet(dialog, { document: doc, handles: [grip, head] }); mounted = true; }
    else if (!dialog.open) dialog.showModal();
    title.focus?.({ preventScroll: true });
    const previous = host.querySelector("form"), hadDraft = editor.hasDraft();
    try {
      const opened = await editor.openComposer(kind, text, team);
      if (!alive || turn !== id) return;
      if (!opened) { dialog.close(); return; }
      const current = host.querySelector("form");
      if (team ? current !== previous && current.dataset.reuse : !hadDraft) source = text;
      host.hidden = discard.hidden = false;
      if (status.textContent === t("loadingAgents")) notice("");
      if (!dialog.open) return;
      const control = name => current.elements.namedItem(name);
      const prompt = control("prompt"), compact = doc.defaultView?.matchMedia?.("(max-width: 600px), (pointer: coarse)")?.matches;
      // Keep mobile candidates visible. A restored unresolved submission always takes precedence.
      // 手机首屏避免键盘遮住候选，恢复中的待核查请求始终优先。
      const target = control("lookup")?.hidden === false ? control("lookup")
        : !compact && !prompt?.value.trim() ? prompt
          : current.querySelector?.(".or-suggestions button") || control("pick_single") || control("pick_member_1")
            || control("seat_single") || control("seat_member_1") || control("task_kind") || prompt;
      target?.focus?.({ preventScroll: true });
      target?.scrollIntoView?.({ block: "nearest" });
    } catch (error) {
      if (!alive || turn !== id) return;
      if (error?.name === "AbortError") { dialog.close(); return; }
      notice(t("loadAgentsFailed"), true);
      if (dialog.open) {
        retryLoad = { kind, team };
        retry.hidden = false;
        retry.focus?.({ preventScroll: true });
      }
    } finally {
      if (turn === id) { busy = false; dialog.setAttribute("aria-busy", "false"); }
    }
  }
  for (const kind of ["single", "swarm"]) {
    const button = node("button", "", "assignment-start");
    button.type = "button"; button.name = kind; button.setAttribute("aria-haspopup", "dialog");
    button.append(createProductIcon(doc, kind), node("span", t(kind)));
    button.addEventListener("click", () => open(kind, button));
    strip.append(button);
  }
  return {
    element: strip, setContext, hasDraft: editor.hasDraft,
    available: () => alive && Boolean(me),
    open: (kind, opener) => open(kind, opener),
    account(next) {
      // A refreshed feed may withdraw access. It can never grant edit access by itself.
      // 刷新的卡片可以撤回入口，不能单凭卡片自行授权。
      if (me && (next?.space_id !== me.space_id || next.principal?.id !== me.principal.id || next.role !== me.role
        || (next.principal.authz_version != null && me.principal.authz_version != null && next.principal.authz_version !== me.principal.authz_version))) setContext(null);
    },
    reuse: (task, opener) => open("swarm", opener, task),
    destroy() { alive = false; me = null; clear(); dialog.remove(); },
  };
}

export function createAssistantCards({ document: doc = globalThis.document, api, onReuseSwarm, onAccount, onChange = () => {}, onNotice = () => {}, onPrompt = () => {}, onContextChanged = () => {}, onShow = () => {}, downloadArtifact, downloadConnection, taskHref = "", pollMs = 12000, now = () => Date.now() / 1000 }) {
  const node = (tag, text = "", className = "") => makeNode(doc, tag, text, className);
  const icon = name => createProductIcon(doc, name);
  // The chat's own part: only the cards that wait for the person. Empty, it is not there at all.
  // 对话里的部分：只有等着你的卡片；没有就整块不出现。
  const locale = taskLocale(doc), t = (key, ...args) => taskText(key, locale, ...args);
  const needLabel = card => locale !== "zh-CN" && DECISIONS.has(card.kind) ? t(CARD_STAGE[card.kind]) : NEED_LABEL[card.kind] || t("needs");
  const date = at => Number.isFinite(at) && at > 0 ? new Date(at * 1000).toLocaleString(locale, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
  const root = node("section", "", "assistant-inbox");
  root.setAttribute("id", "assistant-inbox");
  root.setAttribute("aria-label", t("needs"));
  root.dataset.empty = "true"; root.hidden = true; root.lang = locale;
  const heading = node("h2", t("needs"), "card-kind"), status = node("p", "", "assistant-hint");
  status.setAttribute("role", "status");
  const list = node("div", "", "assistant-card-list"), retryButton = button(chatText("tryAgain", locale), () => refresh(), "ghost small");
  retryButton.hidden = true;
  const pager = node("div", "", "assistant-pager"), position = node("span", "", "assistant-position");
  pager.setAttribute("role", "group"); pager.setAttribute("aria-label", chatText("switchItem", locale));
  position.setAttribute("role", "status"); position.setAttribute("aria-atomic", "true");
  const previous = iconButton(chatText("previousItem", locale), "back", () => moveItem(-1));
  const next = iconButton(chatText("nextItem", locale), "chevron", () => moveItem(1));
  pager.append(previous, position, next);
  pager.addEventListener("keydown", pageKey);
  const header = node("div", "", "assistant-inbox-heading");
  header.append(heading, retryButton); root.append(header, status, list);

  // The task panel: what the page puts beside the chat. Two panes that take turns: the list (what
  // needs the person, what is going, what is over) and one task opened. Each task is a single row,
  // whatever it needs; the way to the card that decides it is on the row.
  // 任务面板：页面把它放在对话旁边。两个轮流出现的面：列表（什么需要你、什么在进行、什么已经结束）和
  // 打开的某一个任务。每个任务只有一行，不管它需要什么；通往那张做决定的卡片的路，就在这一行上。
  const taskPage = task => deliveryOf(task) ? `${taskHref}#task=${encodeURIComponent(task.id)}` : taskHref;
  const board = node("div", "", "task-board");
  board.lang = locale;
  board.dataset.empty = "true"; board.dataset.loading = "true"; board.dataset.pane = "list";
  const boardStatus = node("p", chatText("loading", locale), "assistant-hint task-status");
  boardStatus.setAttribute("role", "status");
  const back = button("", () => closeDetail(), "ghost small task-back");
  const backLabel = node("span", t("allTasks"));
  back.append(icon("back"), backLabel); back.hidden = true;
  const refreshButton = iconButton(t("refresh"), "refresh", () => refresh());
  const boardBar = node("div", "", "task-board-bar");
  boardBar.append(back, boardStatus, refreshButton);
  const listPane = node("div", "", "task-pane task-list-pane");
  const skeleton = node("div", "", "task-skeleton");
  skeleton.setAttribute("aria-hidden", "true");
  for (let index = 0; index < 3; index += 1) skeleton.append(node("span"));
  const failure = node("div", "", "task-failure");
  failure.hidden = true; failure.setAttribute("role", "alert");
  failure.append(node("strong", chatText("refreshFailed", locale)), node("p", chatText("checkNetwork", locale)), button(chatText("tryAgain", locale), () => refresh(), "small"));
  const emptyNote = node("div", "", "task-empty");
  emptyNote.hidden = true;
  emptyNote.append(node("strong", chatText("noTasks", locale)), node("p", chatText("noTasksHint", locale)));
  listPane.append(skeleton, failure);
  const sections = {};
  for (const key of BOARD_SECTIONS) {
    const title = t(key);
    // Tasks that are over pile up, so that section starts shut.
    // 已经结束的任务会越积越多，所以那一节默认是收起的。
    const folded = key === "done";
    const section = node(folded ? "details" : "section", "", "task-section");
    section.dataset.section = key; section.hidden = true;
    const head = node(folded ? "summary" : "h3", "", "task-section-title"), count = node("span", "", "task-count");
    head.append(node("span", title), count);
    const items = node("ul", "", "task-list");
    section.append(head, items); listPane.append(section);
    sections[key] = { section, count, items };
  }
  listPane.append(emptyNote);
  const detailPane = node("div", "", "task-pane task-detail-pane");
  detailPane.hidden = true;
  board.append(boardBar, listPane, detailPane);
  board.addEventListener("keydown", event => {
    if (!composing(event) && !event.defaultPrevented && !event.repeat && event.key === "Escape" && board.dataset.pane === "detail") {
      event.preventDefault?.(); event.stopPropagation?.(); closeDetail();
    }
  });

  const entries = new Map(), suppressed = new Set(), dialogs = new Set();
  const inFlight = new Map(), recheckAfter = new Map(), begun = new Set();
  // Rows for what waits for the person with no task of its own to sit in; the long texts the person
  // opened (a result, a step's brief), which a reread of the same card must not fold up again.
  // 等着这个人处理、却没有自己任务可归的事所对应的行；这个人展开过的长文字（一个成果、一个步骤的说明），
  // 再读一次同一张卡片时，不能把它们又折起来。
  const needRows = new Map(), expanded = new Set();
  let account = null, epoch = 0;
  const accountKey = data => JSON.stringify([data?.space_id, data?.principal?.id, data?.principal?.authz_version, data?.role]);
  const fenced = card => card.kind === "workspace_action" && begun.has(card.id);
  const available = card => !fenced(card) && actionable(card);
  let alive = true, reading = false, identified = false, me = null, memberNames = null, principalId = "", timer = null, serial = 0;
  const queuedReads = [];
  let openId = "", openSignature = "", listTop = 0, titleOf = null, waitingNow = new Map();
  let queue = [], selected = "", pinned = "", snapshot = null;

  function button(label, callback, className = "") {
    const value = node("button", label, `assistant-button ${className}`.trim());
    value.type = "button";
    if (callback) value.addEventListener("click", callback);
    return value;
  }
  function iconButton(label, symbol, callback) {
    const value = node("button", "", "assistant-button icon");
    value.type = "button"; value.title = label; value.setAttribute("aria-label", label);
    value.append(icon(symbol));
    if (callback) value.addEventListener("click", callback);
    return value;
  }
  // Put `nodes` in `container` in this order, moving only what is out of place: replacing even
  // identical nodes blurs a focused field in real browsers, so polling would eat what is typed.
  // 把 nodes 按顺序放进 container，只动位置不对的：换掉相同的节点也会让输入框失焦。
  function place(container, nodes) {
    for (const [index, element] of nodes.entries()) {
      const at = container.children[index];
      if (at !== element) container.insertBefore(element, at || null);
    }
    const kept = new Set(nodes);
    for (const element of [...container.children]) if (!kept.has(element)) element.remove();
  }
  const taskOf = card => card.data?.task || {};
  const isTask = card => card.kind === "task_status";
  // The task a card belongs to, when it belongs to one.
  // 一张卡片所属的任务（如果有的话）。
  // A private review may concern a job in another space. It cannot be grouped with a local
  // task, even if both spaces use the same task identifier.
  // 私人审阅中的电脑作业可能来自其他空间。即使任务编号相同，也不能归入当前空间的任务。
  const externalReview = card => card.kind === "execution_approval" && card.data?.space_id
    && account?.space_id && card.data.space_id !== account.space_id;
  const taskKey = card => externalReview(card) ? "" : taskOf(card).id || card.data?.job?.task_id || "";
  const message = (entry, text, error = false) => { entry.message.textContent = text; entry.message.className = `assistant-hint${error ? " assistant-error" : ""}`; };
  const sameAccount = entry => alive && entry.epoch === epoch;
  const current = entry => sameAccount(entry) && entry.active && entries.get(entry.card.id) === entry;
  const selectedNow = entry => current(entry) && selected === entry.card.id && !entry.node.hidden;
  function lock(entry) {
    if (doc.activeElement && entry.node.contains?.(doc.activeElement)) entry.node.focus?.({ preventScroll: true });
    entry.busy = true;
    entry.controls.forEach(control => { control.disabled = true; });
    entry.node.setAttribute("aria-busy", "true");
  }
  const register = (entry, control) => { entry.controls.push(control); return control; };
  function input(entry, name, label, value = "", options = {}) {
    const control = node(options.multiline ? "textarea" : options.options ? "select" : "input");
    control.name = name;
    if (options.options) for (const [key, title] of options.options) { const option = node("option", title); option.value = key; control.append(option); }
    else {
      // textarea 的 type 是只读的
      if (!options.multiline) control.type = options.type || "text"; // a textarea's type is read-only
      control.maxLength = options.maxLength ?? 16000; control.autocomplete = "off";
    }
    control.value = String(value ?? ""); control.required = Boolean(options.required);
    if (options.multiline) control.rows = options.rows || 3;
    if (options.min != null) control.min = options.min;
    if (options.max != null) control.max = options.max;
    if (options.placeholder) control.placeholder = options.placeholder;
    const wrapper = node("label", label, "assistant-field"); wrapper.append(control);
    register(entry, control);
    return { element: wrapper, control, read: () => control.value };
  }
  function check(entry, label, checked = false) {
    const control = register(entry, node("input")); control.type = "checkbox"; control.checked = Boolean(checked);
    const element = node("label", "", "assistant-check"); element.append(control, node("span", label));
    return { element, control };
  }
  function disclosure(label, ...content) {
    const details = node("details", "", "assistant-disclosure"); details.append(node("summary", label), ...content); return details;
  }

  // The queue owns only selection. Each entry keeps its own form, version and request lock.
  // 队列只管选中哪一条。每一项独立保管表单、版本和提交锁。
  function selectItem(id) {
    selected = id;
    const index = queue.findIndex(entry => entry.card.id === id);
    for (const entry of queue) {
      const hidden = entry.card.id !== id;
      if (entry.node.hidden !== hidden) entry.node.hidden = entry.node.inert = hidden;
    }
    const showPager = queue.length > 1;
    if (showPager) {
      if (pager.parentElement !== header) header.append(pager);
      const number = `${index + 1} / ${queue.length}`;
      if (position.textContent !== number) position.textContent = number;
    } else if (pager.parentElement) pager.remove();
    const item = queue[index];
    const waiting = item?.active && !item.receipt && available(item.card);
    const title = !item ? t("needs") : item.receipt ? chatText("updates", locale)
      : fenced(item.card) ? chatText("waiting", locale) : item.label;
    const symbol = item?.receipt ? "check" : waiting ? item.symbol : "clock";
    if (heading.textContent !== title || heading.dataset.icon !== symbol) {
      heading.dataset.icon = symbol;
      heading.replaceChildren(icon(symbol), node("span", title));
    }
    root.dataset.waiting = String(Boolean(waiting));
    const name = [position.textContent, title, !item?.receipt && item?.card.title].filter(Boolean).join(" · ");
    if (showPager && name !== position.getAttribute("aria-label")) position.setAttribute("aria-label", name);
    header.hidden = Boolean(retryButton.hidden && item?.receipt && !showPager);
    root.hidden = queue.length === 0 && retryButton.hidden;
    root.dataset.empty = String(root.hidden);
  }
  function moveItem(offset, target = "") {
    if (!alive || queue.length < 2) return;
    const index = queue.findIndex(entry => entry.card.id === selected);
    const at = target === "Home" ? 0 : target === "End" ? queue.length - 1 : (index + offset + queue.length) % queue.length;
    const held = queue[index]?.node.contains?.(doc.activeElement);
    pinned = queue[at].card.id;
    selectItem(pinned);
    if (held) queue[at].node.focus?.({ preventScroll: true });
    // Keep the navigation within reach even if the new decision is much taller.
    // 新待办更长时，切换按钮也留在视野里。
    root.scrollIntoView?.({ block: "start" });
  }
  function pageKey(event) {
    if (queue.length < 2 || composing(event) || event.defaultPrevented || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return;
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault?.(); event.stopPropagation?.();
    moveItem(event.key === "ArrowLeft" ? -1 : 1, event.key);
  }
  function syncQueue(items) {
    const index = queue.findIndex(entry => entry.card.id === selected);
    const prior = queue[index], held = prior?.node.contains?.(doc.activeElement);
    const onPager = pager.contains?.(doc.activeElement);
    // Moving a focused textarea in the DOM ends IME composition. Only the visible item matters
    // for reading order, so keep each unchanged node mounted even when the feed is reordered.
    // 移动正在组词的输入框会打断输入法。只有选中项参与阅读顺序，列表重排也不移动未变的节点。
    const kept = new Set(items.map(item => item.node));
    for (const child of [...list.children]) if (!kept.has(child)) child.remove();
    const retained = items.find(entry => entry.card.id === selected);
    const next = items[Math.min(Math.max(0, index), items.length - 1)];
    const first = items.find(entry => !entry.receipt && available(entry.card));
    const keep = retained && (retained.receipt || held || onPager || pinned === selected || available(retained.card));
    const choice = keep ? retained : next && !next.receipt && available(next.card) ? next : first || retained || next;
    if (choice !== retained) pinned = "";
    queue = items;
    selectItem(choice?.card.id || "");
    for (const entry of items) if (entry.node.parentElement !== list) list.append(entry.node);
    if (choice && ((held && prior !== choice) || (onPager && items.length < 2))) {
      choice.node.focus?.({ preventScroll: true });
    }
  }

  function disableEntry(entry) {
    if (!isTask(entry.card) && doc.activeElement && entry.node.contains?.(doc.activeElement)) entry.node.focus?.({ preventScroll: true });
    entry.active = false; entry.controls.forEach(control => { control.disabled = true; });
    if (entry.detailButton) entry.detailButton.disabled = true;
    entry.privateControls.forEach(control => { control.value = ""; });
    clearTimeout(entry.hold); clearTimeout(entry.gone); clearTimeout(entry.flash);
  }
  function requireFreshReview(entry, text) {
    if (!sameAccount(entry)) return;
    // A read already in flight may describe the state before this failed request. Only a
    // later successful read may recreate the card, with fresh state and permissions.
    // 一次已经在途中的读取，描述的可能是这次失败请求之前的状态。只有之后成功的读取，才可以重新创建
    // 卡片，带着新的状态和权限。
    recheckAfter.set(entry.card.id, serial);
    message(entries.get(entry.card.id) || entry, text, true);
    // Looking again changes nothing, so the card can mend itself without the person asking.
    // 再看一遍不会改变任何东西，所以卡片可以自己修复，不用等这个人来要。
    void refresh();
  }
  function finishWrite(entry) {
    if (inFlight.get(entry.card.id) !== entry) return;
    inFlight.delete(entry.card.id);
    entry.node.setAttribute("aria-busy", "false");
  }

  function clearScope() {
    epoch++;
    memberNames = me = account = null; principalId = ""; expanded.clear();
    for (const dialog of [...dialogs]) dialog.clearPrivate();
    for (const entry of entries.values()) disableEntry(entry);
    entries.clear(); needRows.clear(); suppressed.clear(); recheckAfter.clear(); inFlight.clear(); begun.clear();
    selected = pinned = openId = openSignature = ""; snapshot = returnTo = titleOf = null;
    waitingNow.clear(); syncQueue([]); detailPane.replaceChildren(); showPane("list");
    for (const { items, section } of Object.values(sections)) { items.replaceChildren(); section.hidden = true; }
    board.dataset.empty = "true";
    boardStatus.textContent = "";
    emptyNote.hidden = true;
  }
  async function refresh() {
    if (!alive) return;
    // A plan just created while an earlier poll is running can only be revealed after a newer
    // read. Coalesce all waiters into one follow-up read and resolve them together.
    // 新计划可能在轮询途中才创建。并发刷新共用下一次读取，等它完成后再定位审批卡片。
    if (reading) return new Promise(resolve => queuedReads.push(resolve));
    reading = true; const turn = ++serial; refreshButton.disabled = true;
    try {
      const response = await api("/api/assistant/cards");
      if (!alive || turn !== serial) return;
      const scope = accountKey(response);
      const complete = Boolean(response?.principal?.id && response?.space_id && response?.role);
      const withdraw = identified && !complete;
      const changed = account && scope !== accountKey(account);
      const reopen = changed && !withdraw && account.principal?.id && account.principal.id === response?.principal?.id
        && account.space_id === response.space_id ? openId : "";
      if (changed) clearScope();
      if (withdraw) {
        onAccount?.(null);
        throw new Error("Missing account scope");
      }
      account = { principal: response?.principal, space_id: response?.space_id, role: response?.role };
      if (complete) { identified = true; onAccount?.(account); }
      if (!Array.isArray(response?.cards)) throw new Error("Missing card feed");
      const feed = response.cards.filter(card => {
        if (!card || typeof card.id !== "string" || !card.id || !(isTask(card) || Object.hasOwn(CHAT_ACTIONS, card.kind))) return false;
        if (card.kind === "execution_approval") {
          const reviewer = card.data?.job?.approver_id;
          return response.principal?.is_admin !== false && (!reviewer || !response.principal?.id || reviewer === response.principal.id);
        }
        if (card.kind === "execution_question" && response.role === "viewer" && card.actions?.length) return false;
        const space = card.space_id || card.data?.space_id || taskOf(card).space_id;
        return !space || !response.space_id || space === response.space_id;
      });
      if (new Set(feed.map(card => card.id)).size !== feed.length) throw new Error("Duplicate card");
      principalId = response.principal?.id || principalId;
      if (memberNames === null && feed.some(card => ["agent_plan", "agent_result"].includes(card.kind) || card.data?.execution_kind === "agent")) {
        try {
          // Resolve only names visible in this same space, never the private review space.
          // 只解析在这同一个空间里看得见的名字，绝不解析私有的审阅空间。
          const members = await api("/api/v3/members");
          memberNames = new Map((members.members || []).map(member => [member.principal_id || member.id, member.display_name]));
        } catch { memberNames = new Map(); }
        if (!alive || turn !== serial) return;
      }
      const cards = currentCards(feed, response.role).filter(card => !suppressed.has(operationKey(card)));
      const wanted = new Set(cards.map(card => card.id));
      // A card the person has just decided stays as its receipt until it fades; any other that is
      // gone from the server's list is gone.
      // 这个人刚做完决定的卡片，会以回执的样子留着，直到它淡出；服务器列表里没有的其他卡片，就是没了。
      for (const [id, entry] of entries) if (!wanted.has(id) && !entry.receipt) { disableEntry(entry); entries.delete(id); }
      const nodeFor = (card, extra = "") => {
        // A task's "how long ago" is part of what it shows, so it is read again once a minute.
        // 一个任务的“多久以前”是它显示内容的一部分，所以每分钟重新读一次。
        const signature = scope + cardSignature(card) + (isTask(card) ? `|${Math.floor(now() / 60)}|${extra}` : "");
        let entry = entries.get(card.id);
        const reviewedAgain = recheckAfter.has(card.id) && turn > recheckAfter.get(card.id) && !inFlight.has(card.id);
        // Keep a form only while the server still advertises exactly the same operation.
        // 只有服务器仍然声明着完全相同的操作时，才保留一个表单。
        if (!entry || entry.signature !== signature || reviewedAgain || (!entry.active && !entry.receipt)) {
          const draft = entry?.signature === signature ? entry.saveDraft?.() : null;
          if (entry) disableEntry(entry);
          entry = { card, signature, epoch, active: true, busy: false, controls: [], privateControls: [], node: isTask(card) ? node("li", "", "task-row") : node("article", "", "assistant-card"), message: node("p", "", "assistant-hint") };
          entry.message.setAttribute("role", "status");
          // 这样“去处理它”就能把人带到它那里
          if (!isTask(card)) entry.node.tabIndex = -1; // so "go and handle it" can bring the person to it
          entries.set(card.id, entry);
          if (isTask(card)) renderRow(entry, waitingOn.get(taskOf(card).id) || []); else renderCard(entry);
          if (draft) entry.restoreDraft?.(draft);
          if (reviewedAgain) recheckAfter.delete(card.id);
          // Refresh recovery or a new signature cannot unlock a request still being sent.
          // 刷新恢复或者新的签名，都不能解锁一个仍在发送中的请求。
          if (inFlight.has(card.id) || recheckAfter.has(card.id)) lock(entry);
          if (fenced(card) && card.status === "proposed") {
            lock(entry);
            entry.node.setAttribute("aria-busy", "false");
            message(entry, "提交结果还没确认，请勿重复操作。", true);
          }
        } else entry.card = card;
        entry.syncContext?.(taskOf(card), boardByTask.get(taskKey(card)));
        return entry.node;
      };
      // The chat gets the cards that wait for a decision, the panel the tasks.
      // 聊天拿到等待决定的卡片，面板拿到任务。
      const taskCards = cards.filter(isTask), boardByTask = new Map(taskCards.map(card => [taskOf(card).id, card.id]));
      const chatCards = cards.filter(card => !isTask(card)), needy = chatCards.filter(available);
      // What waits for the person, by the task it belongs to: that task is one row, however many
      // things it waits on.
      // 等着这个人处理的事，按它们所属的任务归类：那个任务就是一行，不管它在等几件事。
      const waitingOn = new Map();
      for (const card of needy) { const key = taskKey(card); if (key) waitingOn.set(key, [...(waitingOn.get(key) || []), card]); }
      for (const item of taskCards) {
        const task = taskOf(item), info = deliveryOf(task);
        if (!info?.step_id) continue;
        const isTarget = card => (card.data.step?.id || card.data.question?.step_id) === info.step_id;
        waitingOn.get(task.id)?.sort((a, b) => Number(isTarget(b)) - Number(isTarget(a)));
      }
      const taskIds = new Set(taskCards.map(card => taskOf(card).id));
      const orphans = needy.filter(card => !taskIds.has(taskKey(card)));
      const groups = { needs: [], active: [], done: [] };
      for (const card of taskCards) {
        const task = taskOf(card), thread = threadFor(task, card.data?.execution_kind);
        // A task can wait for the person with no card to decide it: the page has the button.
        // 一个任务可以在等这个人，却没有卡片来做决定：按钮在任务页里。
        const toPage = Boolean(taskHref) && (thread.need === "check" || (deliveryOf(task) && thread.phase === "needs_you"));
        (waitingOn.has(task.id) || toPage ? groups.needs : ["running", "needs_you"].includes(thread.phase) ? groups.active : groups.done).push(card);
      }
      // What waits for the person first, then the newest, so what just happened is near the top.
      // 等着你的排最前，其余按最近更新排。
      for (const group of Object.values(groups)) group.sort((a, b) => byUrgency(taskOf(a), taskOf(b)));
      const rowFor = card => nodeFor(card, (waitingOn.get(taskOf(card).id) || []).map(item => item.id).join(","));
      for (const card of chatCards) nodeFor(card);
      // Prefer a server-designated seat. A read-only update must not bury an actual decision.
      // 优先显示服务端指定的步骤，不能让只读状态挡住可以立即处理的待办。
      const decisions = new Set(needy);
      const priority = card => {
        if (!decisions.has(card)) return 2;
        const step = deliveryOf(taskOf(card))?.step_id;
        return step && step !== (card.data?.step?.id || card.data?.question?.step_id) ? 1 : 0;
      };
      const items = chatCards.sort((a, b) => priority(a) - priority(b)).map(card => entries.get(card.id));
      // A receipt keeps its place in the list until it fades.
      // 回执在列表里保留它的位置，直到它淡出。
      for (const entry of entries.values()) if (entry.receipt && !wanted.has(entry.card.id)) items.splice(Math.min(entry.index, items.length), 0, entry);
      const rows = { needs: [...groups.needs.map(rowFor), ...orphans.map(needRow)], active: groups.active.map(rowFor), done: groups.done.map(rowFor) };
      const seenNeeds = new Set(orphans.map(card => card.id));
      for (const id of [...needRows.keys()]) if (!seenNeeds.has(id)) needRows.delete(id);
      status.textContent = ""; retryButton.hidden = true;
      syncQueue(items);
      for (const key of Object.keys(sections)) {
        place(sections[key].items, rows[key]);
        sections[key].section.hidden = rows[key].length === 0; sections[key].count.textContent = String(rows[key].length);
      }
      const count = needy.length, waiting = rows.needs.length, going = groups.active.length;
      board.dataset.empty = String(waiting + taskCards.length === 0); board.dataset.loading = "false";
      board.dataset.failed = "false";
      failure.hidden = true; skeleton.hidden = true;
      boardStatus.textContent = [waiting ? `${waiting} 件等你处理` : "", going ? `${going} 件进行中` : ""].filter(Boolean).join(" · ") || (taskCards.length ? "没有进行中的任务" : "");
      boardStatus.hidden = board.dataset.pane === "detail";
      if (locale !== "zh-CN") boardStatus.textContent = [waiting && `${t("needs")} ${waiting}`, going && `${t("active")} ${going}`].filter(Boolean).join(" · ") || t("allTasks");
      emptyNote.hidden = count + taskCards.length > 0;
      waitingNow = waitingOn;
      if (reopen && taskCards.some(card => card.id === reopen)) {
        openId = reopen; returnTo = "row"; backLabel.textContent = t("allTasks"); showPane("detail");
      }
      syncDetail();
      snapshot = [count, { total: chatCards.length, tasks: taskCards.length, active: going, needs: waiting }];
      onChange(...snapshot);
    } catch (error) {
      if (!alive || error?.name === "AbortError") return;
      if ([401, 403].includes(error?.status)) { clearScope(); onAccount?.(null); }
      board.dataset.failed = "true";
      root.dataset.empty = "false"; root.hidden = header.hidden = false; board.dataset.loading = "false";
      status.textContent = chatText("readFailed", locale);
      retryButton.hidden = false; skeleton.hidden = true;
      // The failure block only stands in for a list that never loaded (and says it itself, as an alert);
      // a list that did load stays as it was, with one line above it.
      // 失败的提示只替代一个从没加载出来的列表（并由它自己作为提醒说出来）；已经加载出来的，保持原样，上面加一行字。
      const neverLoaded = board.dataset.empty === "true";
      failure.hidden = !neverLoaded;
      emptyNote.hidden = true;
      boardStatus.textContent = neverLoaded ? "" : chatText("refreshFailed", locale);
      boardStatus.hidden = false;
      // Keep the content to review, but never allow an action on an unverified stale view.
      // 保留要审阅的内容，但绝不允许对一个未经验证的过期视图执行操作。
      for (const entry of entries.values()) if (!entry.receipt) disableEntry(entry);
      for (const row of needRows.values()) row.go.disabled = true;
      selectItem(selected);
      syncDetail();
      snapshot = null;
      onChange(0);
    } finally {
      reading = false;
      if (alive && queuedReads.length) {
        const waiters = queuedReads.splice(0), next = refresh();
        waiters.forEach(resolve => resolve(next));
      } else if (alive) refreshButton.disabled = false;
    }
  }

  // ---- the task panel: rows -------------------------------------------------------------------
  // ---- 任务面板：行 ----
  // The round sign and the step blocks are shared with the Tasks page, so a row looks the same in both.
  // 圆标和步骤小块与「任务」页共用，所以同一行在两处长得一样。
  const glyph = tone => createTaskGlyph(doc, tone);
  const stepBar = (progress, verb) => createStepBar(doc, progress, verb, locale);

  /**
   * A task as one row: where it stands, who has it, how far it has got. The row opens the task;
   * when the task waits for the person, the way to the card that decides it is on the row too.
   *
   * 一个任务就是一行：它处在哪、谁在做、做到哪了。点这一行打开这个任务；任务在等这个人时，通往那张
   * 做决定的卡片的路，也在这一行上。
   */
  function renderRow(entry, needCards) {
    const { card } = entry, data = card.data || {}, task = data.task || {}, kind = data.execution_kind;
    const thread = threadFor(task, kind, locale), tone = toneOf(task, thread), progress = progressOf(task, kind), who = whoOf(task, kind, locale);
    const title = card.title || task.title || "任务", label = thread.label || statusLabel(task.state || card.status);
    entry.node.dataset.kind = card.kind; entry.node.dataset.phase = thread.phase; entry.node.dataset.state = String(task.state || card.status || ""); entry.node.dataset.tone = tone;
    const item = node("div", "", "task-item"), open = node("button", "", "task-open");
    open.type = "button"; open.dataset.task = card.id;
    open.setAttribute("aria-label", locale === "zh-CN" ? `查看任务「${title}」，${label}` : `${title} · ${label}`);
    const copy = node("span", "", "task-copy"), sub = node("span", "", "task-sub"), when = locale === "zh-CN" ? agoLabel(Number(task.updated_at), now()) : date(task.updated_at);
    sub.append(node("span", label, "task-state"));
    const team = swarmLabel(task, locale);
    if (team || who.label) sub.append(node("span", team || who.label, "task-who"));
    if (when) sub.append(node("span", when, "task-when"));
    copy.append(node("strong", title, "task-title"), sub);
    if (progress.total > 1) copy.append(stepBar(progress, kind === "agent" ? t("accepted") : t("succeeded")));
    // What a running task last said about itself.
    // 一个正在运行的任务，最后说的一句话。
    const said = thread.phase === "running" ? latestProgress(task) : "";
    if (said) copy.append(node("span", said, "task-progress"));
    open.append(glyph(tone), copy);
    open.addEventListener("click", () => openDetail(card.id));
    entry.open = open;
    item.append(open);
    if (needCards.length && !(taskHref && deliveryOf(task) && thread.need === "check")) {
      const go = register(entry, node("button", t("handle"), "task-go"));
      go.type = "button"; go.dataset.card = needCards[0].id;
      go.setAttribute("aria-label", `去处理「${title}」${needCards.length > 1 ? `，共 ${needCards.length} 件` : ""}`);
      if (needCards.length > 1) go.append(node("span", String(needCards.length), "task-go-count"));
      if (locale !== "zh-CN") go.setAttribute("aria-label", `${t("handle")} · ${title}`);
      go.addEventListener("click", () => reveal(needCards[0].id));
      item.append(go);
    } else if (nextAction(task) === "view_evidence") {
      const go = node("button", t("view_evidence"), "task-go task-read");
      go.type = "button"; go.setAttribute("aria-label", `${t("view_evidence")} · ${title}`);
      entry.evidenceButton = go; go.addEventListener("click", () => openDetail(card.id, true));
      item.append(go);
    } else if (taskHref && deliveryOf(task) && (thread.need || nextAction(task) === "view_timeline")) {
      const go = node("a", actionLabel(task, locale), thread.need ? "task-go" : "task-go task-read");
      go.href = taskPage(task); go.setAttribute("aria-label", `${go.textContent} · ${title}`); item.append(go);
    } else if (taskHref && thread.need === "check") {
      // What the person has to do is on the Tasks page, and the link goes there.
      // 这个人要做的事在任务页里，这个链接带他去那里。
      const go = node("a", "去确认", "task-go");
      go.href = taskHref; go.setAttribute("aria-label", `去任务页确认「${title}」`);
      item.append(go);
    } else open.append(icon("chevron"));
    entry.node.append(item);
  }

  /**
   * A row for something that waits for the person but has no task of its own on the panel (the
   * review of another person's computer task, say). It carries no form: the card in the chat is the
   * only place to decide.
   *
   * 等着这个人处理、但面板上没有自己任务的事（比如审阅别人的电脑任务）所对应的一行。这里没有表单：
   * 做决定只在对话里那张卡片上。
   */
  function needRow(card) {
    const signature = JSON.stringify([card.kind, card.title, card.status, card.data?.space_id]), known = needRows.get(card.id);
    if (known && known.signature === signature) { known.go.disabled = false; return known.node; }
    const item = node("li", "", "task-row"), body = node("div", "", "task-item"), go = node("button", "", "task-open");
    item.dataset.tone = "needs"; item.dataset.kind = card.kind;
    go.type = "button"; go.dataset.kind = card.kind; go.dataset.card = card.id;
    const copy = node("span", "", "task-copy"), sub = node("span", "", "task-sub");
    sub.append(node("span", needLabel(card), "task-state"));
    if (externalReview(card)) sub.append(node("span", chatText("otherSpace", locale), "task-who"));
    copy.append(node("strong", card.title || taskOf(card).title || "待处理事项", "task-title"), sub);
    const more = node("span", t("handle"), "task-go task-go-label");
    more.setAttribute("aria-hidden", "true");
    go.append(glyph("needs"), copy, more);
    go.addEventListener("click", () => reveal(card.id));
    body.append(go); item.append(body); needRows.set(card.id, { signature, node: item, go });
    return item;
  }

  // ---- the task panel: one task opened ---------------------------------------------------------
  // ---- 任务面板：打开的某一个任务 ----
  const scroller = () => board.parentElement;
  function showPane(next) {
    board.dataset.pane = next;
    listPane.hidden = next !== "list"; detailPane.hidden = next !== "detail";
    back.hidden = next !== "detail"; boardStatus.hidden = next === "detail" && board.dataset.failed !== "true";
  }
  let returnTo = null;
  function openDetail(id, evidence = false, fromCard = null, stepId = "") {
    const entry = entries.get(id);
    if (!alive || !entry || !isTask(entry.card)) return false;
    const view = scroller();
    listTop = view?.scrollTop || 0; openId = id;
    returnTo = fromCard || (evidence ? "evidence" : "row");
    backLabel.textContent = fromCard ? chatText("returnToItem", locale) : t("allTasks");
    buildDetail(entry);
    showPane("detail");
    if (view) view.scrollTop = 0;
    const focus = entry.targets?.get(stepId) || (evidence && entry.evidence ? entry.evidence : titleOf);
    focus?.focus?.({ preventScroll: true });
    if (focus !== titleOf) focus.scrollIntoView?.({ block: "center" });
    return true;
  }
  function closeDetail() {
    if (board.dataset.pane !== "detail") return;
    // The row may have been built again while the task was open: focus goes back to the one on the page now.
    // 任务打开期间，这一行可能已经重建过：焦点回到页面上现在的这一行。
    const entry = entries.get(openId), card = typeof returnTo === "object" ? returnTo : null;
    const from = (returnTo === "evidence" && entry?.evidenceButton) || entry?.open;
    returnTo = null;
    openId = ""; openSignature = ""; titleOf = null; detailPane.replaceChildren();
    showPane("list");
    const view = scroller();
    if (view) view.scrollTop = listTop;
    if (card && card.card.id === selected && entries.get(selected) === card) {
      onShow("chat");
      (card.active ? card.detailButton || card.node : retryButton).focus?.({ preventScroll: true });
    } else from?.focus?.({ preventScroll: true });
  }
  // The person is reading a task while the board is read again: build it again only when it changed,
  // and let go of it when the task is gone.
  // 这个人正在读一个任务，面板又被读了一次：只有它变了才重建，任务没了就放手。
  function syncDetail() {
    if (!openId) return;
    if (returnTo && typeof returnTo === "object" && !selectedNow(returnTo)) {
      const replacement = entries.get(selected);
      if (replacement && !replacement.receipt && replacement.signature === returnTo.signature) returnTo = replacement;
      else { returnTo = "row"; backLabel.textContent = t("allTasks"); }
    }
    const entry = entries.get(openId);
    if (!entry || !isTask(entry.card)) { closeDetail(); onNotice("这个任务已经不在列表里了。"); return; }
    if (signatureOf(entry) !== openSignature) {
      const view = scroller(), top = view?.scrollTop || 0;
      // Focus inside the old view goes with it, so it lands on the title of the new one.
      // 旧视图里的焦点会随它一起消失，所以让它落在新视图的标题上。
      const held = Boolean(doc.activeElement && detailPane.contains?.(doc.activeElement));
      buildDetail(entry);
      if (view) view.scrollTop = top;
      if (held) titleOf?.focus?.({ preventScroll: true });
    }
  }
  const waitingOf = entry => entry.active && waitingNow.get(taskOf(entry.card).id) || [];
  const signatureOf = entry => `${entry.active}|${canReuseSwarm(taskOf(entry.card), account)}|${entry.signature}|${waitingOf(entry).map(item => item.id).join(",")}`;
  function buildDetail(entry) {
    const built = renderDetail(entry, waitingOf(entry));
    titleOf = built.title; openSignature = signatureOf(entry);
    detailPane.replaceChildren(built.element);
  }

  /**
   * Bring the person to a card in the chat: show the chat, scroll to the card, put focus on it.
   *
   * 把人带到聊天里的一张卡片：显示聊天、滚动到这张卡片、把焦点放上去。
   */
  function reveal(id) {
    const entry = entries.get(id);
    if (!entry || !current(entry) || isTask(entry.card) || entry.receipt || !queue.includes(entry)) return false;
    pinned = id;
    selectItem(id);
    onShow("chat");
    const go = () => {
      if (!selectedNow(entry) || entry.receipt) return;
      const calm = globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
      root.scrollIntoView?.({ block: "start", behavior: calm ? "auto" : "smooth" });
      entry.node.focus?.({ preventScroll: true });
      entry.node.classList.add("flash");
      clearTimeout(entry.flash);
      entry.flash = setTimeout(() => entry.node.classList.remove("flash"), 220);
    };
    // The chat may have been behind a tab a moment ago: let it take its place first.
    // 聊天刚才可能还在一个标签页的后面：先让它回到原位。
    const view = doc.defaultView;
    if (typeof view?.requestAnimationFrame === "function") view.requestAnimationFrame(go); else go();
    return true;
  }

  async function nativeAction(entry, action, values = {}) {
    if (!selectedNow(entry) || entry.busy || inFlight.has(entry.card.id) || recheckAfter.has(entry.card.id)) return;
    if (entry.stage && entry.stage !== ({ cancel: "confirm", reject: "reject" }[action] || "main")) return;
    let request;
    try { request = nativeCardRequest(entry.card, action, values); }
    catch (error) { message(entry, error.message, true); return; }
    lock(entry); inFlight.set(entry.card.id, entry); message(entry, t("sending"));
    try {
      await api(request.path, { method: request.method, json: request.json });
      if (!sameAccount(entry)) return;
      finishWrite(entry);
      const key = operationKey(entry.card), latest = entries.get(entry.card.id);
      suppressed.add(key);
      const translated = locale !== "zh-CN" && DECISIONS.has(entry.card.kind)
        && t({ approve: "approvedNotice", cancel: "cancelNotice", accept: "acceptedNotice", reject: "rejectedNotice", answer: "answerSent" }[action]);
      const done = translated || RECEIPT[`${entry.card.kind}:${action}`] || "已处理。";
      if (latest && operationKey(latest.card) === key) receipt(latest, done);
      else {
        onNotice(done);
        if (latest) recheckAfter.set(entry.card.id, serial);
      }
      await refresh();
    } catch (error) {
      if (!alive || error?.name === "AbortError") return;
      requireFreshReview(entry, error.status >= 400 && error.status < 500 ? "这条待办已经变化，正在重新读取。" : "没收到结果，正在重新读取，请先别重复操作。");
    } finally { finishWrite(entry); }
  }

  /**
   * Once decided, the card says what was done and then steps aside: a line the person can see
   * landed, instead of a card that is simply gone.
   *
   * 决定做完之后，卡片说一句做了什么，然后让开：给这个人一行看得见的落定，而不是一张突然消失的卡片。
   */
  function receipt(entry, text) {
    entry.receipt = true; entry.active = false;
    entry.node.setAttribute("aria-busy", "false");
    entry.index = Math.max(queue.indexOf(entry), 0);
    entry.controls.forEach(control => { control.disabled = true; });
    entry.privateControls.forEach(control => { control.value = ""; });
    entry.node.replaceChildren();
    entry.node.setAttribute("aria-label", text);
    entry.node.dataset.done = "true"; delete entry.node.dataset.stage;
    const line = node("p", "", "card-receipt");
    line.setAttribute("role", "status");
    line.append(icon("check"), node("span", text));
    entry.node.append(line);
    if (entry.node.hidden) onNotice(text);
    entry.hold = setTimeout(() => leave(entry), RECEIPT_MS);
    entry.hold.unref?.();
  }
  function leave(entry) {
    if (!alive) return;
    entry.node.dataset.leaving = "true";
    entry.gone = setTimeout(() => {
      if (!alive || entries.get(entry.card.id) !== entry) return;
      entries.delete(entry.card.id);
      syncQueue(queue.filter(item => item !== entry));
      if (root.hidden && snapshot) onChange(...snapshot);
    }, LEAVE_MS);
    entry.gone.unref?.();
  }

  function actionButton(entry, action, label, options = {}) {
    if (!can(entry.card, action)) return null;
    return register(entry, button(label, () => nativeAction(entry, action), options.className || ""));
  }

  // ---- decision cards: the parts ---------------------------------------------------------------
  // ---- 决定卡片：各个部分 ----
  /** Where a step has to wait: "第 1 步、第 2 步".  一个步骤要等什么："第 1 步、第 2 步"。 */
  const after = (task, step) => (step.depends_on || []).map(id => { const at = (task.steps || []).findIndex(item => item.id === id); return at < 0 ? "前序步骤" : t("step", at + 1); }).join(locale === "en" ? ", " : "、");

  /**
   * The card's head: what kind of decision it is, which task it belongs to, and how long ago it
   * began waiting.
   *
   * 卡片的页头：这是哪一种决定、属于哪个任务、等了多久。
   */
  function frame(entry, { context = "", at = 0, actor } = {}) {
    const { card } = entry, task = taskOf(card), [symbol, label] = KINDS[card.kind] || ["chat", "待处理"];
    entry.node.dataset.kind = card.kind;
    const head = node("header", "", "card-head");
    const local = locale !== "zh-CN" && DECISIONS.has(card.kind);
    if (local) entry.node.lang = locale;
    const readOnly = !available(card);
    const pending = fenced(card) || ["executing", "uncertain"].includes(card.status);
    const name = readOnly ? pending ? chatText("waiting", locale) : t("readOnly") : local ? needLabel(card) : label;
    const title = card.title || task.title || t("needs");
    entry.label = name; entry.symbol = symbol;
    entry.node.setAttribute("aria-label", [name, title].join(" · "));
    head.append(node("h3", title, "card-title"));
    const when = node("span", "", "card-when");
    if (at) head.append(when);
    entry.node.append(head);
    let line;
    if (context) {
      line = node("p", "", "card-context");
      if (actor?.agent_kind) line.append(createAgentAvatar(doc, actor.agent_kind, "card-avatar"));
      line.append(node("span", context));
      entry.node.append(line);
    }
    const updateProgress = ["agent_result", "agent_question"].includes(card.kind) ? decisionProgress(entry, line) : null;
    entry.syncContext = (latest, boardId) => {
      const ago = local ? date(at) : at ? agoLabel(Number(at), now()) : "";
      if (when.textContent !== ago) when.textContent = ago;
      updateProgress?.(latest, boardId);
      entry.updateDeadline?.();
    };
  }

  // Refresh the task summary independently. A different seat reporting progress must never
  // recreate the question field or change which attempt a rejection is about.
  // 任务摘要单独刷新。其他成员交回成果时，不重建回答输入框，也不改变拒绝绑定的执行代次。
  function decisionProgress(entry, context) {
    const line = node("div", "", "decision-progress"), summary = node("span", "", "decision-facts");
    const control = button("", () => {
      if (!selectedNow(entry) || !entry.boardId || !entries.has(entry.boardId)) return;
      onShow("tasks");
      openDetail(entry.boardId, Boolean(entry.evidenceStep), entry, entry.evidenceStep);
    }, "ghost small decision-detail");
    const label = node("span");
    control.append(label, icon("chevron"));
    line.append(summary);
    (context || line).append(control);
    entry.node.append(line);
    return (task, boardId) => {
      const parts = [], swarm = swarmOf(task);
      const step = task.steps?.find(item => item.id === entry.card.data.step?.id);
      const evidence = step && evidenceOf(task, step);
      if (swarm && Array.isArray(swarm.received_step_ids) && Array.isArray(swarm.accepted_step_ids)) {
        const count = ids => swarm.members.filter(seat => ids.includes(seat.id)).length;
        parts.push(t("memberProgress", count(swarm.received_step_ids), swarm.members.length, count(swarm.accepted_step_ids)));
      } else if (task.steps?.length > 1) {
        const progress = progressOf(task);
        parts.push(t("progress", progress.finished, progress.total));
      }
      if (evidence) parts.push(reportLabel(evidence, locale));
      const facts = parts.join(" · ");
      if (summary.textContent !== facts) summary.textContent = facts;
      summary.hidden = !facts;
      entry.boardId = boardId;
      entry.evidenceStep = evidence ? step.id : "";
      entry.detailButton = boardId ? control : null;
      const text = evidence ? t("view_evidence") : chatText("viewProgress", locale);
      if (label.textContent !== text) label.textContent = text;
      control.hidden = !boardId;
      line.hidden = !facts && (!boardId || Boolean(context));
    };
  }
  /** A labelled block of a card.  卡片里带标签的一块。 */
  function block(label, ...content) {
    const part = node("section", "", "card-block");
    part.append(node("h4", label, "card-label"), ...content);
    return part;
  }
  /** A line that is a warning or a fact the person should not miss.  一行不该被错过的警告或事实。 */
  const notice = (text, tone = "") => node("p", text, `card-notice${tone ? ` ${tone}` : ""}`);

  // A table's cell text cannot be concatenated: the amounts in adjacent cells may look like
  // one number. Retain row, list and cell boundaries even in the short preview.
  // 表格相邻列的数字直接相连会被误读。短预览也要保留行、列表和单元格的分隔。
  function previewText(item) {
    if (item.tagName === "BR") return "\n";
    if (item.tagName === "BUTTON") return "";
    if (item.className === "host") return ` (${item.textContent})`;
    const children = item.childNodes || item.children;
    if (!children?.length) return item.textContent;
    const separator = item.tagName === "TR" ? " · "
      : item.nodeType === 11 || ["TABLE", "THEAD", "TBODY", "OL", "UL", "BLOCKQUOTE"].includes(item.tagName) ? "\n" : "";
    return [...children].map(previewText).join(separator);
  }
  // Render interactive Markdown only in the open body. A clipped document would leave invisible links
  // in the tab order. The preview contains text only, and copy always uses the full source.
  // 仅在正文展开时渲染 Markdown，避免不可见链接仍可被 Tab 键选中。预览只放文字，复制始终使用完整原文。
  function foldable(key, content, long, labels = [], source = "") {
    const wrap = node("div", "", "fold"), bar = node("div", "", "fold-bar");
    const originalKey = "source:" + key;
    const format = source && source.length <= MAX_CHARS && doc.createDocumentFragment && doc.createTextNode;
    const [more = t("full"), less = t("fold")] = labels;
    let raw = !format || expanded.has(originalKey);
    let preview, toggle, switchView;
    content.tabIndex = -1;
    wrap.append(content);
    function draw(focus = false) {
      const folded = long && !expanded.has(key);
      wrap.dataset.clamped = String(folded);
      content.hidden = folded;
      if (toggle) {
        preview.hidden = !folded;
        toggle.textContent = folded ? more : less;
        toggle.setAttribute("aria-expanded", String(!folded));
      }
      if (switchView) switchView.textContent = t(raw ? "formatted" : "original");
      if (source) {
        content.replaceChildren();
        if (!folded) content.append(raw ? node("pre", source, "assistant-original") : renderMarkdown(doc, source));
      }
      if (!focus) return;
      if (folded) toggle.scrollIntoView?.({ block: "nearest" });
      else {
        content.focus?.({ preventScroll: true });
        content.scrollIntoView?.({ block: "start" });
      }
    }
    if (long) {
      const sample = Array.from((source || content.textContent).trim().slice(0, 800)).slice(0, 400).join("");
      const text = format ? previewText(renderMarkdown(doc, sample)) : sample;
      preview = node("p", (text || sample).replace(/\s*\n\s*/g, "\n").trimEnd() + "…", "fold-preview");
      wrap.append(preview);
      toggle = button("", () => {
        if (expanded.has(key)) expanded.delete(key); else expanded.add(key);
        draw(true);
      }, "ghost small fold-toggle");
      bar.append(toggle);
    }
    function showSource() {
      raw = true;
      expanded.add(originalKey); expanded.add(key); draw(true);
    }
    if (format) {
      switchView = button("", () => {
        if (!raw) return showSource();
        raw = false;
        expanded.delete(originalKey); expanded.add(key); draw(true);
      }, "ghost small source-toggle");
      bar.append(switchView);
    }
    if (source) {
      const copy = copyButton(source, () => {
        showSource();
        const selection = doc.getSelection?.();
        if (!selection || !doc.createRange) return false;
        const range = doc.createRange();
        range.selectNodeContents(content);
        selection.removeAllRanges(); selection.addRange(range);
        return true;
      });
      if (long) copy.setAttribute("aria-label", t("copyFull"));
      bar.append(copy);
    }
    if (bar.children.length) wrap.append(bar);
    draw();
    return wrap;
  }
  function copyButton(text, fallback) {
    const label = t("copy");
    const copy = button(label, async () => {
      const valid = () => alive && copy.isConnected !== false && !copy.closest?.("[hidden],[inert]");
      if (!valid()) return;
      try {
        await (doc.defaultView?.navigator || globalThis.navigator).clipboard.writeText(text);
        if (valid()) copy.textContent = t("copied");
      } catch {
        if (!valid()) return;
        if (fallback?.()) { onNotice(t("selectedText")); return; }
        copy.textContent = t("copyFailed");
      }
      setTimeout(() => { copy.textContent = label; }, 1400);
    }, "ghost small");
    return copy;
  }

  function renderResult(parent, result, key) {
    const text = resultText(result);
    if (!text) {
      parent.append(node("p", t((result?.artifacts || []).length ? "submittedFile" : "noText"), "assistant-hint"));
      return;
    }
    const body = node("div", "", "body assistant-result");
    body.dir = "auto";
    const part = foldable(key, body, isLong(text), [], text);
    part.classList.add("result");
    parent.append(part);
  }
  /** The files a result handed back, each one a button to download it.  一个成果交回的文件，每个都是一个下载按钮。 */
  function renderArtifacts(parent, artifacts, kind = "agent") {
    const files = node("div", "", "file-list");
    for (const artifact of artifacts) {
      if (!artifact) continue;
      const id = typeof artifact === "string" ? artifact : artifact.id || artifact.artifact_id;
      const path = kind === "execution" ? /^[0-9a-f]{32}$/.test(id) ? `/api/artifacts/${id}` : null : artifactPath(artifact);
      const name = artifact.name || artifact.filename || t("file");
      if (!path || !downloadArtifact) { files.append(node("p", `${name} · ${t("noDownload")}`, "assistant-hint")); continue; }
      const control = button(t("download", name), async () => {
        if (!alive || control.disabled || control.isConnected === false || control.closest?.("[hidden]")) return;
        control.disabled = true;
        try { await downloadArtifact(path, name); }
        catch { if (alive) onNotice("文件暂时无法下载，请稍后重试。", true); }
        finally { if (alive) control.disabled = false; }
      }, "file");
      control.prepend(icon("download")); files.append(control);
    }
    if (files.children.length) parent.append(files);
  }

  /**
   * The foot of a card: the choices, and the panels the choices can turn into (a confirmation, a
   * reason). Only one shows at a time, so a card never grows a second set of buttons.
   *
   * 卡片的底部：各个选择，以及选择可以变成的面板（一次确认、一个理由）。同一时间只显示一个，所以卡片
   * 不会多长出一排按钮。
   */
  function foot(entry, main, panels = {}) {
    const wrap = node("div", "", "card-foot"), choices = main.filter(Boolean);
    entry.stages = { main: node("div", "", "card-actions") };
    entry.stages.main.append(...choices);
    wrap.append(entry.stages.main);
    for (const [name, panel] of Object.entries(panels)) { panel.hidden = true; panel.classList.add("card-panel"); entry.stages[name] = panel; wrap.append(panel); }
    if (!choices.length) entry.stages.main.hidden = true;
    entry.stage = "main"; entry.node.dataset.stage = "main";
    entry.node.append(wrap);
    return wrap;
  }
  function showStage(entry, name, from) {
    // The button that opened a panel is where focus goes back to when the panel closes: the control
    // that had it is hidden by then, and a browser drops focus to the page when that happens.
    // 打开一个面板的那个按钮，就是这个面板关上时焦点要回去的地方：原来有焦点的那个控件到那时已经被
    // 藏起来了，浏览器遇到这种情况，会把焦点丢回页面。
    if (name !== "main" && from) entry.opener = from;
    entry.stage = name; entry.node.dataset.stage = name;
    for (const [key, panel] of Object.entries(entry.stages)) panel.hidden = key !== name;
  }
  function stage(entry, name, from = null) {
    if (!selectedNow(entry) || !entry.stages?.[name] || entry.busy) return;
    showStage(entry, name, from);
    (name === "main" ? entry.opener : entry.focusOn?.[name])?.focus?.();
  }
  /** A panel that asks "are you sure", with what would happen.  一个问「确定吗」的面板，附带会发生什么。 */
  function confirmPanel(entry, text, doIt, label) {
    const panel = node("div", "", "card-confirm");
    const keep = register(entry, button(t("keep"), () => stage(entry, "main")));
    const sure = register(entry, button(label, doIt, "danger"));
    const row = node("div", "", "card-actions");
    row.append(keep, sure);
    panel.append(node("p", text, "card-note"), row);
    entry.focusOn = { ...entry.focusOn, confirm: keep };
    return panel;
  }

  function planList(entry, task) {
    const review = node("div", "", "plan-review"), steps = node("ol", "", "plan-steps"), swarm = swarmOf(task);
    const briefs = task.steps || [], compact = briefs.length > 2 || briefs.some(step =>
      isLong(step.prompt, { chars: 110, lines: 3 }) || isLong(step.acceptance, { chars: 80, lines: 2 }));
    // Only remove a repeated prefix from the preview if every recipient has this exact preamble
    // from the composer. The full view always shows each unmodified server-frozen brief.
    // 仅当每位收件人的正文都包含交办编辑器写入的同一段前缀时，才在摘要中合并它。展开后逐份显示原文。
    const first = txt(briefs[0]?.prompt);
    const separator = ["zh-CN", "zh-TW", "en", "ja"].map(lang =>
      `\n\n${taskText("instruction", lang)}${lang === "en" ? "" : "："}\n`).find(value => first.includes(value));
    const boundary = separator ? first.indexOf(separator) : -1;
    const prefix = boundary > 0 ? first.slice(0, boundary + separator.length) : "";
    const shared = compact && prefix && briefs.every(step => txt(step.prompt).startsWith(prefix)) ? first.slice(0, boundary) : "";
    const previews = [], originals = [];
    if (shared && shared !== (entry.card.title || task.title)) {
      const goal = node("p", shared, "plan-excerpt plan-goal");
      previews.push(goal); review.append(goal);
    }
    for (const [index, step] of briefs.entries()) {
      const item = node("li", "", "plan-step"), name = step.agent_name ? stepConnection(task, step) : AGENT_KINDS[step.agent_kind] || "已连接的助手";
      const number = node("span", String(index + 1), "plan-num");
      number.setAttribute("aria-hidden", "true");
      const body = node("div", "", "plan-body"), head = node("p", "", "plan-head");
      head.append(node("strong", name));
      const kind = AGENT_KINDS[step.agent_kind];
      const seat = swarm?.members[index] || swarm?.synthesis;
      const facts = [kind && kind !== name && kind, seat && (seat === swarm.synthesis ? t("gatherer") : t("seat", index + 1)),
        seat?.pinned && t("pinned"), step.shared_environment && t("routeShared")];
      if (facts.some(Boolean)) head.append(node("span", facts.filter(Boolean).join(" · "), "plan-kind"));
      body.append(head);
      if (step.depends_on?.length && swarm) body.append(node("p", t("handoffAll"), "plan-after"));
      else if (step.depends_on?.length) body.append(node("p", locale === "zh-CN" ? `等${after(task, step)}验收通过后开始` : t("depends", after(task, step)), "plan-after"));
      const lines = node("div", "", "plan-lines");
      for (const [label, text] of [[locale === "zh-CN" ? "交办" : t("instructions"), step.prompt], [locale === "zh-CN" ? "预期" : t("expected"), step.acceptance]]) {
        if (!txt(text).trim()) continue;
        const line = node("p", "", "plan-line");
        line.append(node("b", label), node("span", txt(text), "assistant-prewrap"));
        lines.append(line);
      }
      if (compact && txt(step.prompt).trim()) {
        const excerpt = node("p", shared ? step.prompt.slice(prefix.length) : step.prompt, "plan-excerpt");
        previews.push(excerpt); body.append(excerpt);
      }
      if (lines.children.length) { originals.push(lines); body.append(lines); }
      item.append(number, body); steps.append(item);
    }
    review.append(steps);
    if (compact && originals.length) {
      const toggle = button("", null, "ghost small plan-toggle"), label = node("span");
      steps.tabIndex = -1;
      toggle.append(label, icon("down"));
      const update = open => {
        toggle.setAttribute("aria-expanded", String(open));
        label.textContent = open ? t("fold") : chatText("fullPlan", locale);
        for (const item of previews) item.hidden = open;
        for (const item of originals) item.hidden = !open;
      };
      toggle.addEventListener("click", () => {
        const open = toggle.getAttribute("aria-expanded") !== "true";
        update(open);
        if (open) {
          steps.focus?.({ preventScroll: true });
          steps.scrollIntoView?.({ block: "start" });
        }
        else toggle.scrollIntoView?.({ block: "nearest" });
      });
      update(false);
      review.append(toggle);
    }
    return review;
  }

  function questionForm(entry, question) {
    const choices = Array.isArray(question.choices) ? question.choices : [];
    const form = node("form", "", "answer-form");
    const submit = register(entry, button(t("sendAnswer"), null, "primary"));
    submit.type = "submit";
    let read = () => "", ready = () => false;
    const sync = () => { if (current(entry) && !entry.busy) submit.disabled = !ready(); };
    if (choices.length) {
      let picked = -1;
      const group = node("div", "", "choice-list"), options = [];
      group.setAttribute("role", "radiogroup"); group.setAttribute("aria-label", t("choices"));
      const pick = (index, focus = false, restoring = false) => {
        if ((!restoring && !selectedNow(entry)) || entry.busy || index < 0 || index >= options.length) return;
        picked = index;
        options.forEach((option, at) => { option.setAttribute("aria-checked", String(at === index)); option.tabIndex = at === index ? 0 : -1; });
        if (focus) options[index].focus?.();
        sync();
      };
      for (const [index, choice] of choices.entries()) {
        const option = register(entry, node("button", "", "choice"));
        option.type = "button"; option.setAttribute("role", "radio"); option.setAttribute("aria-checked", "false"); option.tabIndex = index === 0 ? 0 : -1;
        option.append(node("span", String(index + 1), "choice-key"), node("span", String(choice), "choice-label"), icon("check"));
        option.addEventListener("click", () => pick(index));
        options.push(option); group.append(option);
      }
      // As with any group of radio buttons, the arrows move the choice.
      // 和任何一组单选按钮一样，方向键移动选择。
      group.addEventListener("keydown", event => {
        if (composing(event) || event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey || !selectedNow(entry)) return;
        const step = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[event.key];
        if (!step && !["Home", "End"].includes(event.key)) return;
        event.preventDefault?.(); event.stopPropagation?.();
        pick(event.key === "Home" ? 0 : event.key === "End" ? options.length - 1 : (Math.max(picked, 0) + step + options.length) % options.length, true);
      });
      entry.pickChoice = index => pick(index, true);
      entry.saveDraft = () => picked < 0 ? null : { picked };
      entry.restoreDraft = draft => pick(draft.picked, false, true);
      read = () => picked < 0 ? "" : choices[picked];
      ready = () => picked >= 0;
      form.append(group);
    } else {
      const answer = input(entry, "answer", t("answerLabel"), "", { required: true, multiline: true, maxLength: entry.card.kind === "execution_question" ? 4000 : 8000, rows: 3, placeholder: locale === "zh-CN" ? "写下你的回答…" : "" });
      answer.control.addEventListener("input", sync);
      answer.control.setAttribute("aria-keyshortcuts", "Control+Enter Meta+Enter");
      // The way a message is sent in the rest of the page.
      // 和页面其余地方发送消息一样的方式。
      answer.control.addEventListener("keydown", event => {
        if (event.key === "Enter" && !composing(event) && !event.repeat && !event.defaultPrevented && (event.metaKey || event.ctrlKey)) {
          event.preventDefault?.(); event.stopPropagation?.(); void send();
        }
      });
      read = () => answer.read(); ready = () => answer.read().trim() !== "";
      entry.saveDraft = () => ({ answer: answer.read() });
      entry.restoreDraft = draft => { answer.control.value = draft.answer; sync(); };
      form.append(answer.element);
    }
    const send = () => nativeAction(entry, "answer", { answer: read() });
    form.append(submit);
    form.addEventListener("submit", event => { event.preventDefault(); return send(); });
    sync();
    return form;
  }

  function renderCard(entry) {
    const { card } = entry, data = card.data || {}, task = taskOf(card);
    if (card.kind === "workspace_action") {
      frame(entry);
      if (card.summary && card.summary !== "表单已经预填好了。改一改就能提交。") entry.node.append(node("p", card.summary, "card-summary assistant-prewrap"));
      if (["executing", "uncertain"].includes(card.status) && !card.summary) entry.node.append(notice("这项操作已经提交，结果还没确认。"));
      const open = can(card, "open") ? register(entry, button("填写", () => openWorkspaceForm(entry), "primary")) : null;
      const dismiss = can(card, "dismiss") ? register(entry, button("暂不处理", async () => {
        if (!selectedNow(entry) || entry.busy || inFlight.has(card.id) || recheckAfter.has(card.id)) return;
        lock(entry); inFlight.set(card.id, entry);
        try {
          await api(`/api/assistant/cards/${identifier(card.id)}/dismiss`, { method: "POST", json: {} });
          if (sameAccount(entry)) { suppressed.add(operationKey(card)); await refresh(); }
        } catch (error) { if (error?.name !== "AbortError") requireFreshReview(entry, "没收起来，正在重新读取。"); }
        finally { finishWrite(entry); }
      })) : null;
      entry.openButton = open;
      foot(entry, [dismiss, open]);
    } else if (card.kind === "execution_approval") {
      frame(entry, { context: "批准之后，才会在电脑上运行。" });
      if (externalReview(card)) entry.node.append(notice(`${chatText("otherSpace", locale)} · ${data.space_id}`, "warn"));
      const command = node("div", "", "command-box");
      command.append(node("pre", data.command || "", "assistant-command"), copyButton(data.command || ""));
      entry.node.append(block("将要运行", command));
      const facts = [];
      for (const item of data.input_manifest || []) facts.push(["读取", item.path]);
      for (const path of data.output_paths || []) facts.push(["保留", path]);
      if (data.timeout_s) facts.push(["最长", spanLabel(data.timeout_s)]);
      if (data.network === "none") facts.push(["网络", "不联网"]);
      if (facts.length) {
        const chips = node("ul", "", "fact-list");
        for (const [label, value] of facts) { const fact = node("li"); fact.append(node("b", label), node("span", value)); chips.append(fact); }
        entry.node.append(chips);
      }
      foot(entry, [actionButton(entry, "deny", "拒绝"), actionButton(entry, "approve", "批准执行", { className: "primary" })]);
    } else if (card.kind === "agent_plan") {
      const facts = planFacts(task, locale), team = swarmOf(task);
      const order = team ? `Swarm · ${t("memberCount", team.members.length)} → ${t(team.synthesis ? "gatherer" : "noGatherer")}`
        : [locale === "zh-CN" && facts.count > 1 && `${facts.count} 步`, facts.count === 2 && facts.names.join(locale === "en" ? ", " : "、"), facts.order].filter(Boolean).join(" · ");
      const scope = ["private", "space"].includes(task.visibility) && t(task.visibility);
      frame(entry, { context: [order, scope].filter(Boolean).join(" · "), at: task.created_at });
      entry.node.append(planList(entry, task));
      const effect = notice("");
      entry.updateDeadline = () => {
        const deadline = Number(task.deadline_at), clock = now();
        const limit = locale === "zh-CN" && deadline > clock ? `任务期限还剩 ${expiresIn(deadline, clock)}。` : date(deadline);
        const text = [t("approveEffect"), limit].filter(Boolean).join(" ");
        if (effect.textContent !== text) effect.textContent = text;
      };
      entry.node.append(effect);
      const cancel = can(card, "cancel") ? register(entry, button(t("cancelPlan"), () => stage(entry, "confirm", cancel))) : null;
      const sure = can(card, "cancel") ? confirmPanel(entry, t("cancelPlanEffect"), () => nativeAction(entry, "cancel"), t("confirmCancel")) : null;
      foot(entry, [cancel, actionButton(entry, "approve", t("approveNow"), { className: "primary" })], sure ? { confirm: sure } : {});
    } else if (card.kind === "agent_result") {
      const step = data.step || {}, attempt = data.attempt || currentAttempt(step) || {};
      const result = (deliveryOf(task) ? attempt.result : step.result || attempt.result) || {};
      const steps = task.steps || [], at = steps.findIndex(item => item.id === step.id), name = step.agent_name ? stepConnection(task, step) : AGENT_KINDS[step.agent_kind] || "助手";
      const team = swarmOf(task);
      const role = team ? step.id === team.synthesis?.id ? t("gatherer") : t("seat", at + 1)
        : steps.length > 1 && at >= 0 ? t("step", at + 1) : "";
      const context = locale === "zh-CN" && !deliveryOf(task) ? `${name} 交回了结果${role ? ` · ${role}` : ""}` : [name, role].filter(Boolean).join(" · ");
      frame(entry, { context, actor: step, at: attempt.result_received_at || attempt.finished_at });
      if (txt(step.acceptance).trim()) {
        const criteria = node("p", step.acceptance, "assistant-prewrap");
        const expected = block(t("expected"), foldable(`${card.id}:criteria`, criteria, isLong(step.acceptance, { chars: 140, lines: 3 }), [t("expand"), t("fold")]));
        expected.classList.add("review-expected");
        entry.node.append(expected);
      }
      const delivered = block(t("delivered"));
      renderResult(delivered, result, `${card.id}:${attempt.id || ""}:${attempt.generation ?? ""}:result`);
      renderArtifacts(delivered, result.artifacts || []);
      entry.node.append(delivered);
      if (result.outcome === "failed") entry.node.append(notice(failurePending(task) ? t("claimsPaused") : locale === "zh-CN" ? "执行端报告没有完成。" : t("reportFailed"), "warn"));
      const no = can(card, "reject") ? register(entry, button(t("reject"), () => stage(entry, "reject", no))) : null;
      const reject = no ? rejectPanel(entry, task, step, no) : null;
      foot(entry, [no, actionButton(entry, "accept", t("accept"), { className: "primary" })], reject ? { reject } : {});
    } else if (["execution_question", "agent_question"].includes(card.kind)) {
      const question = data.question || {}, asker = card.kind === "agent_question" ? askerOf(task, question) : "";
      frame(entry, { context: locale !== "zh-CN" || deliveryOf(task) ? asker : asker ? `${asker} 想先确认一件事` : "", actor: task.steps?.find(item => item.id === question.step_id), at: question.created_at });
      entry.node.append(node("p", question.text || question.question || "", "question-text assistant-prewrap"));
      if (can(card, "answer")) entry.node.append(questionForm(entry, question));
    }
    entry.node.append(entry.message);
    entry.node.addEventListener("keydown", event => {
      if (!selectedNow(entry) || event.defaultPrevented || composing(event) || event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.target === entry.node) pageKey(event);
      // Esc steps back out of a confirmation or a reason; a digit picks the choice with that number.
      // Esc 从一次确认或一个理由里退回来；数字键选中对应编号的选项。
      if (event.key === "Escape" && !event.repeat && entry.stage && entry.stage !== "main" && !entry.busy) {
        event.preventDefault?.(); event.stopPropagation?.(); stage(entry, "main"); return;
      }
      const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(String(event.target?.tagName || "").toUpperCase());
      if (!typing && !event.shiftKey && entry.pickChoice && /^[1-9]$/.test(event.key)) { event.preventDefault?.(); entry.pickChoice(Number(event.key) - 1); }
    });
  }

  /**
   * Turning a result down: why, in the person's own words (one tap writes the usual ones), and what
   * it will do, said before it is done.
   *
   * 拒绝一个成果：为什么，用这个人自己的话（点一下就写上常见的几种），以及它会造成什么，在做之前就说清楚。
   */
  function rejectPanel(entry, task, step, opener) {
    const form = node("form", "", "reject-form");
    const reason = input(entry, "reason", locale === "zh-CN" ? "哪里没做到位？" : t("reason"), "", { multiline: true, required: true, maxLength: 2000, rows: 3, placeholder: locale === "zh-CN" ? "写一句哪里不对，会记录下来。" : "" });
    entry.saveDraft = () => ({ reason: reason.read(), reviewing: entry.stage === "reject" });
    entry.restoreDraft = draft => {
      reason.control.value = draft.reason;
      // Put a pending reason back in view without stealing focus on reconnect.
      // 重连后显示尚未提交的理由，不抢走当前焦点。
      if (draft.reviewing && draft.reason.trim()) showStage(entry, "reject", opener);
    };
    const chips = node("div", "", "reason-chips");
    for (const key of REASONS) {
      const text = t(key);
      chips.append(register(entry, button(text, () => {
        const said = reason.control.value.trim();
        if (!said.includes(text)) reason.control.value = said ? `${said}${locale === "en" ? ", " : "；"}${text}` : text;
        reason.control.focus?.();
      }, "reason")));
    }
    const submit = register(entry, button(t("rejectNow"), null, "danger")), keep = register(entry, button(t("return"), () => stage(entry, "main")));
    submit.type = "submit";
    const row = node("div", "", "card-actions");
    row.append(keep, submit);
    form.append(reason.element, chips, node("p", rejectImpact(task, step, locale), "card-note"), row);
    form.addEventListener("submit", event => { event.preventDefault(); return nativeAction(entry, "reject", { reason: reason.read() }); });
    entry.focusOn = { ...entry.focusOn, reject: reason.control };
    return form;
  }

  // ---- the task panel: the detail --------------------------------------------------------------
  // ---- 任务面板：详情 ----
  /**
   * What the person finds when they open a task: where it stands, how far it has got, what waits
   * on them, and each step with what it said and handed back.
   *
   * 这个人打开一个任务时看到的：它处在哪、做到哪了、什么在等他、以及每一个步骤说过什么、交回了什么。
   */
  function renderDetail(entry, needCards) {
    const { card } = entry, kind = card.data?.execution_kind;
    // Offline evidence stays readable. Rebuild controls against the fresh entry on reconnect.
    // 断线时保留证据可读。重连后把操作绑定到重新核实的任务。
    const task = entry.active ? taskOf(card) : taskForRole(taskOf(card), "viewer");
    const thread = threadFor(task, kind, locale), tone = toneOf(task, thread), progress = progressOf(task, kind), who = whoOf(task, kind, locale);
    const detail = node("article", "", "task-view");
    detail.dataset.tone = tone; detail.dataset.phase = thread.phase;
    const title = node("h3", card.title || task.title || "任务", "task-detail-title");
    title.tabIndex = -1;
    const meta = node("p", "", "task-detail-meta"), chip = node("span", thread.label || statusLabel(task.state || card.status), "task-chip");
    chip.dataset.tone = tone; meta.append(chip);
    const updated = agoLabel(Number(task.updated_at), now()), left = Number(task.deadline_at) - now();
    // One run of text, so that when it wraps, the dots stay between the words.
    // 一段连续的文字，这样换行的时候，圆点还是留在词与词之间。
    const actor = swarmOf(task) || (deliveryOf(task) && task.steps?.length === 1) ? "" : who.label;
    const facts = locale !== "zh-CN" && deliveryOf(task)
      ? [actor, t(task.visibility === "space" ? "space" : "private"), date(task.updated_at)].filter(Boolean)
      : [actor, visibilityLabel(task, kind), updated && `更新于 ${updated}`, ["running", "needs_you"].includes(thread.phase) && left > 0 ? `期限还剩 ${expiresIn(Number(task.deadline_at), now())}` : ""].filter(Boolean);
    if (facts.length) meta.append(node("span", facts.join(" · ")));
    detail.append(title, meta);
    const targets = new Map();
    entry.targets = targets;
    const team = swarmPanel(doc, task, locale, (id, action) => {
      if (!sameAccount(entry) || entries.get(card.id) !== entry || openId !== card.id) return;
      if (action === "answer") {
        const card = needCards.find(item => item.kind === "agent_question" && item.data.question?.step_id === id);
        if (card && reveal(card.id)) return;
      }
      const target = targets.get(id);
      target?.focus?.({ preventScroll: true });
      target?.scrollIntoView?.({ block: "center" });
    }, entry.active && onReuseSwarm && canReuseSwarm(task, account) ? opener => {
      if (current(entry) && openId === card.id && canReuseSwarm(task, account)) onReuseSwarm(task, opener);
    } : null);
    if (team) detail.append(team);
    else if (progress.total > 1) {
      const line = node("div", "", "task-detail-progress");
      line.append(stepBar(progress, kind === "agent" ? t("accepted") : t("succeeded")), node("span", kind === "agent" ? t("progress", progress.finished, progress.total) : `${progress.finished} / ${progress.total} 步已完成`, "task-detail-count"));
      detail.append(line);
    }
    if (!deliveryOf(task) && task.state === "uncertain") detail.append(notice("不确定有没有执行成功。", "warn"));
    const toPage = entry.active && Boolean(taskHref) && (thread.need === "check" || (!needCards.length && deliveryOf(task) && thread.need));
    if (needCards.length || toPage) {
      const needs = node("section", "", "task-needs");
      needs.setAttribute("aria-label", t("needs"));
      for (const waiting of needCards) {
        const line = node("div", "", "task-need-line");
        const seat = waiting.data?.step?.id || waiting.data?.question?.step_id;
        const member = team && task.steps.find(step => step.id === seat);
        const person = member && stepConnection(task, member);
        const next = waiting === needCards[0] && !toPage;
        const go = button(t("handle"), () => reveal(waiting.id), next ? "small primary" : "small");
        const label = [person, needLabel(waiting)].filter(Boolean).join(" · ");
        go.setAttribute("aria-label", `${go.textContent} · ${label}`);
        line.append(node("span", label), go);
        needs.append(line);
      }
      if (toPage) {
        const line = node("div", "", "task-need-line"), go = node("a", "去任务页确认", "assistant-button small primary");
        go.href = taskPage(task);
        if (deliveryOf(task)) go.textContent = actionLabel(task, locale);
        line.append(node("span", thread.label || "等你确认"), go);
        needs.prepend(line);
      }
      detail.append(needs);
    }
    if (taskHref && deliveryOf(task) && !toPage) {
      const history = node("a", t("view_timeline"), "assistant-button ghost small task-history");
      history.href = `${taskPage(task)}&timeline=1`; detail.append(history);
    }
    entry.evidence = null;
    detail.append(kind === "agent" ? agentSteps(entry, task, targets) : jobSteps(entry, task));
    return { element: detail, title };
  }

  function agentSteps(entry, task, targets) {
    const timeline = node("ol", "", "tl");
    for (const [index, step] of (task.steps || []).entries()) {
      const attempt = currentAttempt(step), receipt = evidenceOf(task, step), said = attempt?.progress_text || step.progress_text;
      const result = deliveryOf(task) ? matchesAttempt(task, step) && attempt.result : step.result || attempt?.result;
      const tone = stepTone(step, task), item = node("li", "", "tl-step"), name = step.agent_name ? stepConnection(task, step) : AGENT_KINDS[step.agent_kind] || "已连接的助手";
      item.dataset.tone = tone; item.dataset.state = String(step.state || "");
      const dot = node("span", "", "tl-dot");
      dot.setAttribute("aria-hidden", "true");
      if (tone === "good") dot.append(icon("check")); else dot.textContent = String(index + 1);
      const body = node("div", "", "tl-body"), head = node("div", "", "tl-head"), state = node("span", stepLabel(step, task, locale), "tl-state");
      state.dataset.tone = tone;
      head.tabIndex = -1; targets.set(step.id, head);
      head.append(node("strong", name, "tl-name"));
      if (!deliveryOf(task) || task.steps.length > 1 || step.delivery_stage !== task.delivery.stage) head.append(state);
      body.append(head);
      const kind = AGENT_KINDS[step.agent_kind], owner = memberNames?.get(step.agent_owner_id) || (step.agent_owner_id === principalId ? t("me") : locale === "zh-CN" ? "连接所有者" : t("member"));
      if (step.agent_kind || step.agent_owner_id) body.append(node("p", [kind && kind !== name ? kind : "", step.agent_owner_id ? t("owner", owner) : ""].filter(Boolean).join(" · "), "tl-sub"));
      if (step.depends_on?.length && !["accepted", "succeeded"].includes(step.state) && !task.swarm?.synthesis_unlocked && task.swarm?.blocked_reason !== "member_failed") body.append(node("p", locale === "zh-CN" ? `等${after(task, step)}验收通过后继续。` : t("depends", after(task, step)), "tl-sub"));
      if (said && !result) body.append(node("p", said, "tl-said assistant-prewrap"));
      if (receipt) {
        const at = date(receipt.received_at);
        const facts = [!canReview(task, step, "accept") && !canReview(task, step, "reject") && t("evidence"), receipt.late && t("late"), reportLabel(receipt, locale), at, receipt.artifact_count > 0 && t("files", receipt.artifact_count)];
        const heading = node("p", facts.filter(Boolean).join(" · "), "tl-receipt");
        heading.tabIndex = -1; targets.set(step.id, heading);
        if (!entry.evidence || task.delivery.step_id === step.id) entry.evidence = heading;
        body.append(heading);
        if (!result) body.append(node("p", t("unavailable"), "tl-sub"));
      }
      if (result) {
        renderResult(body, result, `${entry.card.id}:${step.id}:${attempt?.id || ""}:${attempt?.generation ?? ""}:result`);
        renderArtifacts(body, result.artifacts || []);
      }
      if (step.rejection_reason) body.append(block(t("reason"), node("p", step.rejection_reason, "assistant-prewrap")));
      body.append(disclosure(t(txt(step.acceptance).trim() ? "plan" : "instructions"), node("p", step.prompt || "", "assistant-prewrap"), ...(txt(step.acceptance).trim() ? [node("h5", t("expected")), node("p", step.acceptance, "assistant-prewrap")] : [])));
      item.append(dot, body); timeline.append(item);
    }
    return timeline;
  }

  function jobSteps(entry, task) {
    const timeline = node("ol", "", "tl");
    for (const [index, job] of (task.jobs || []).entries()) {
      const tone = progressOf({ jobs: [job] }, "execution").tones[0], item = node("li", "", "tl-step");
      item.dataset.tone = tone; item.dataset.state = String(job.state || "");
      const dot = node("span", "", "tl-dot");
      dot.setAttribute("aria-hidden", "true");
      if (tone === "good") dot.append(icon("check")); else dot.textContent = String(index + 1);
      const body = node("div", "", "tl-body"), head = node("div", "", "tl-head"), state = node("span", statusLabel(job.state), "tl-state");
      state.dataset.tone = tone;
      head.append(node("strong", `第 ${index + 1} 步`, "tl-name"), state);
      body.append(head);
      if (job.plan?.command) body.append(foldable(`${entry.card.id}:${job.id || index}:command`, node("pre", job.plan.command, "assistant-command"), isLong(job.plan.command, { chars: 240, lines: 5 })));
      if (job.result?.stale_revision) body.append(node("p", "这是之前版本的成果。", "tl-sub"));
      for (const [part, text] of [["stdout", job.result?.stdout], ["stderr", job.result?.stderr], ["error", job.result?.error]]) {
        if (text) body.append(foldable(`${entry.card.id}:${job.id || index}:${part}`, node("pre", String(text), "assistant-command"), isLong(String(text), { chars: 320, lines: 7 })));
      }
      renderArtifacts(body, job.result?.artifacts || [], "execution");
      item.append(dot, body); timeline.append(item);
    }
    return timeline;
  }

  // Workspace forms and the execution fence follow below.
  // 工作区表单和执行栅栏在下面。
  async function context() {
    if (!me) {
      const start = epoch;
      const response = await api("/api/v3/me");
      if (!alive || start !== epoch) throw new DOMException("身份已变化", "AbortError");
      if (account?.space_id && response.space_id !== account.space_id
        || account?.principal?.id && response.principal?.id !== account.principal.id
        || account?.role && account.role !== response.role
        || account?.principal?.authz_version != null && response.principal?.authz_version !== account.principal.authz_version) {
        throw new Error("身份已变化，请刷新。");
      }
      me = response;
    }
    if (!alive) throw new DOMException("页面已关闭", "AbortError");
    return me;
  }

  function connectionGuide(agentId, connection, { entry = null, available = () => true } = {}) {
    const section = disclosure("接入指引与文件"), controls = [];
    const valid = () => alive && available() && (!entry || current(entry));
    const remember = control => { controls.push(control); if (entry) register(entry, control); return control; };
    section.append(node("p", "在执行环境里选一种接入方式，把凭据存成 Bearer Token。", "assistant-hint"));
    for (const [key, label] of [["mcp_url", "MCP 服务器地址"], ["openapi_url", "HTTP 工具定义地址（OpenAPI）"], ["bridge_url", "Python 连接脚本地址"]]) {
      const address = connection?.[key];
      if (typeof address !== "string" || !address) continue;
      const value = remember(node("textarea")); value.readOnly = true; value.rows = 2; value.value = address; value.setAttribute("aria-label", label);
      const field = node("label", label, "assistant-field"); field.append(value);
      const feedback = node("p", "", "assistant-hint");
      const copy = remember(button("复制地址", async () => {
        if (!valid() || copy.disabled) return;
        try { await globalThis.navigator.clipboard.writeText(value.value); if (valid()) feedback.textContent = "地址已复制。"; }
        catch { if (valid()) { value.focus?.(); value.select?.(); feedback.textContent = "请选中地址后手动复制。"; } }
      })); section.append(field, copy, feedback);
    }
    const download = (kind, label) => {
      const control = remember(button(label, async () => {
        if (!valid() || control.disabled) return;
        control.disabled = true;
        try { await downloadConnection(agentId, kind); }
        catch { if (valid()) feedback.textContent = "文件暂时无法下载，请稍后重试。"; }
        finally { if (valid()) control.disabled = false; }
      }));
      const feedback = node("p", "", "assistant-hint"); section.append(control, feedback);
    };
    if (agentId && downloadConnection && connection?.openapi_download_path === `/api/v4/agents/${encodeURIComponent(agentId)}/openapi.json`) {
      download("openapi", "下载 OpenAPI 定义");
      section.append(node("p", "可导入支持 HTTP 工具的执行环境。", "assistant-hint"));
    }
    if (agentId && downloadConnection && typeof connection?.bridge_url === "string" && connection.bridge_url) {
      download("bridge", "下载 Python Bridge");
      section.append(node("p", "下载后运行 python bridge.py --help 查看用法。", "assistant-hint"));
    }
    if (typeof connection?.instructions === "string" && connection.instructions) section.append(disclosure("给执行助手的协议说明", node("pre", connection.instructions, "assistant-command")));
    if (!["mcp_url", "openapi_url", "bridge_url"].some(key => typeof connection?.[key] === "string" && connection[key])) section.append(node("p", "暂时没有接入信息，请稍后再打开。", "assistant-hint"));
    return { element: section, clear() { controls.forEach(control => { control.disabled = true; if ("value" in control) control.value = ""; }); section.replaceChildren(); } };
  }

  function showSecret(action, response) {
    const code = response.worker_token || response.code;
    if (!alive || typeof code !== "string" || !code) return;
    const dialog = node("dialog", "", "assistant-secret-dialog");
    const title = node("h2", response.worker_token ? "保存连接凭据" : "保存一次性代码");
    const value = node("textarea"); value.readOnly = true; value.autocomplete = "off"; value.rows = 4;
    value.setAttribute("aria-label", response.worker_token ? "连接凭据" : "一次性代码");
    value.value = action === "bind_channel" ? `/bind ${code}` : code;
    dialog.append(title, node("p", "只显示这一次，请先复制。", "assistant-hint"), value);
    const extra = [];
    for (const [label, address] of [["设备配对地址", response.url || response.pairing_url]]) {
      if (typeof address === "string" && address) { const field = node("textarea"); field.readOnly = true; field.value = address; field.rows = 2; field.setAttribute("aria-label", label); extra.push(field); dialog.append(node("p", label, "assistant-hint"), field); }
    }
    let visible = true, guide = null;
    if (response.worker_token && response.connection) {
      guide = connectionGuide(response.agent?.id || response.connection.agent_id, response.connection, { available: () => visible });
      dialog.append(guide.element);
    }
    const feedback = node("p", "", "assistant-hint");
    const copy = button("复制代码", async () => {
      try { await globalThis.navigator.clipboard.writeText(value.value); feedback.textContent = "已复制。"; }
      catch { feedback.textContent = "请选中代码后手动复制。"; value.focus?.(); value.select?.(); }
    });
    const clear = () => { visible = false; value.value = ""; extra.forEach(field => { field.value = ""; }); guide?.clear(); dialog.close?.(); dialog.remove(); dialogs.delete(dialog); };
    dialog.addEventListener("cancel", event => { event.preventDefault(); clear(); });
    dialog.addEventListener("close", () => { visible = false; value.value = ""; extra.forEach(field => { field.value = ""; }); guide?.clear(); dialog.remove(); dialogs.delete(dialog); });
    dialog.append(feedback, copy, button("已保存，关闭", clear));
    dialog.clearPrivate = clear; dialogs.add(dialog); doc.body.append(dialog); dialog.showModal();
  }

  async function executeWorkspace(entry, payload, privateFields = null) {
    if (!selectedNow(entry) || entry.busy || fenced(entry.card) || !can(entry.card, "open")) return;
    const base = `/api/assistant/cards/${identifier(entry.card.id)}`;
    // Do not issue another begin if polling drops the form during an uncertain write.
    // 提交期间轮询可能丢失表单。结果未知时不能因此再次发起执行。
    begun.add(entry.card.id);
    lock(entry); message(entry, "正在提交…");
    let execution = null, received = false;
    try {
      execution = await api(`${base}/begin`, { method: "POST", json: { payload } });
      if (!sameAccount(entry)) return;
      if (!execution.execution_id || execution.action !== entry.card.data.action || (execution.target_id || "") !== (entry.card.data.target_id || "")) throw new Error("操作确认已变化。");
      const request = workspaceRequest(execution.action, execution.target_id, execution.payload, execution.routing);
      if (execution.action === "accept_project_invite") {
        if (!privateFields?.code) throw new Error("请重新填写邀请码。");
        request.json = { code: privateFields.code, display_name: privateFields.display_name, require_existing_session: true };
      }
      const response = await api(request.path, { method: request.method, json: request.json });
      received = true;
      if (!sameAccount(entry)) return;
      const changedOwnMembership = execution.action === "change_member" && execution.payload.principal_id === me?.principal?.id;
      // Taking an invitation lands them in a project: say which, and (below) go there.
      // 接受一个邀请，会把他们带进一个项目：说明是哪个，并且（在下面）去那里。
      const project = execution.action === "accept_project_invite" && response?.space?.id ? response : null;
      const done = project ? (project.joined === false ? `你已经在「${project.space.name}」里了。` : `已加入「${project.space.name}」。`) : "操作已完成。";
      // The response may contain credentials. They are never included in complete or chat.
      // 响应里可能含有凭据。它们绝不会被放进 complete 或 chat。
      showSecret(execution.action, response || {});
      me = null; memberNames = null;
      const latest = entries.get(entry.card.id);
      if (latest && latest.card.kind === "workspace_action") receipt(latest, done);
      onNotice(done);
      // The old proposal's membership snapshot is intentionally no longer authorized.
      // Do not issue a guaranteed forbidden complete/read from a space the user has left.
      // 旧提议的成员快照，有意不再被授权。不要从用户已经离开的空间，发出一个注定被禁止的 complete
      // 或读取。
      if (changedOwnMembership) {
        suppressed.add(operationKey(entry.card));
        if (execution.payload.revoke) { destroy(); onContextChanged({ leftSpace: true }); }
        else { onContextChanged({ roleChanged: true }); await refresh(); }
        return;
      }
      try { await api(`${base}/complete`, { method: "POST", json: { execution_id: execution.execution_id, outcome: "succeeded" } }); }
      catch { if (sameAccount(entry)) onNotice("操作已经完成，待办列表还没更新，刷新一下就行。"); }
      if (sameAccount(entry)) {
        suppressed.add(operationKey(entry.card));
        onContextChanged(project ? { joinedSpace: project.space, role: project.role, joined: project.joined } : undefined);
        await refresh();
      }
    } catch (error) {
      if (!sameAccount(entry) || error?.name === "AbortError") return;
      const definite = !received && error.status >= 400 && error.status < 500;
      if (execution?.execution_id) {
        try { await api(`${base}/complete`, { method: "POST", json: { execution_id: execution.execution_id, outcome: definite ? "failed" : "uncertain" } }); } catch { /* The persisted begin still prevents a second execution. / 已经持久化的 begin，仍然会阻止第二次执行。 */ }
      }
      if (sameAccount(entry)) message(entry, definite ? "没有完成，请刷新看看。要改的话，告诉助理重新准备。" : "没收到结果，请刷新看看。", true);
    } finally {
      if (privateFields) { privateFields.code = ""; privateFields.display_name = ""; }
      entry.privateControls.forEach(control => { control.value = ""; });
      entry.node.setAttribute("aria-busy", "false");
    }
  }

  async function openWorkspaceForm(entry) {
    if (!selectedNow(entry) || entry.busy || entry.opened || fenced(entry.card) || !can(entry.card, "open")) return;
    entry.opened = true; message(entry, "正在打开表单…");
    try {
      const form = await workspaceForm(entry);
      if (!current(entry)) return;
      entry.node.insertBefore(form, entry.message); message(entry, "");
      // The form takes over from the button that opened it, and the person starts typing in it.
      // 表单接替打开它的那个按钮，这个人直接在里面开始输入。
      if (entry.openButton) entry.openButton.hidden = true;
      if (selectedNow(entry)) entry.controls.find(control => control.tagName !== "BUTTON" && !control.disabled)?.focus?.();
    } catch (error) { if (current(entry)) { entry.opened = false; message(entry, error?.name === "AbortError" ? "" : "表单暂时打不开，请刷新后再试。", true); } }
  }

  async function workspaceForm(entry) {
    const { action, target_id: target, draft = {} } = entry.card.data;
    const ctx = await context(), form = node("form", "", "assistant-form");
    let read = () => ({}), readPrivate = () => null, label = "提交";
    const field = (name, title, value, options = {}) => { const item = input(entry, name, title, value, options); form.append(item.element); return item; };
    const note = text => form.append(node("p", text, "assistant-impact"));
    const required = { required: true };
    switch (action) {
      case "create_space": {
        const name = field("name", "项目名称", draft.name, { ...required, maxLength: 60 });
        read = () => ({ name: name.read().trim() }); label = "创建项目"; break;
      }
      case "invite_member": {
        const remark = field("label", "邀请备注", draft.label, { maxLength: 60 }), role = field("role", "项目角色", draft.role || "member", { options: ROLES });
        note("会生成一次性邀请码，发给对方就能加入。");
        read = () => ({ label: remark.read().trim(), role: role.read() }); label = "生成邀请"; break;
      }
      case "accept_project_invite": {
        const code = field("invite_code", "邀请代码或邀请链接", "", { ...required, type: "password", maxLength: 2000 }); entry.privateControls.push(code.control);
        readPrivate = () => {
          const raw = code.read().trim(), linked = /[#&?]invite=([A-Za-z0-9_-]{16,128})(?![A-Za-z0-9_-])/.exec(raw);
          const value = linked ? linked[1] : raw;
          if (!/^[A-Za-z0-9_-]{16,128}$/.test(value)) throw new Error("请填写完整的一次性邀请代码或链接。");
          code.control.value = "";
          return { code: value, display_name: ctx.principal?.display_name || "" };
        };
        label = "接受邀请"; break;
      }
      case "change_member": {
        const members = await api("/api/v3/members"), member = (members.members || []).find(item => (item.principal_id || item.id) === target);
        if (!member) throw new Error("成员已变化。");
        note(`变更将立即影响「${member.display_name || "当前项目成员"}」的权限。移出后对方将无法访问此项目。`);
        const mode = field("mode", "调整方式", draft.revoke ? "revoke" : "role", { options: [["role", "修改角色"], ["revoke", "移出当前项目"]] });
        const role = field("role", "新的项目角色", draft.role || member.role || "member", { options: ROLES });
        read = () => mode.read() === "revoke" ? { principal_id: target, revoke: true } : { principal_id: target, role: role.read() }; label = "保存"; break;
      }
      case "pair_device": {
        const remark = field("label", "设备名称", draft.label, { maxLength: 60 }); read = () => ({ label: remark.read().trim() }); label = "生成配对代码"; break;
      }
      case "create_recovery_code": note("会生成新的恢复码，旧的失效。"); label = "生成恢复码"; break;
      case "bind_channel": note("会生成绑定码，在要绑定的聊天里发给机器人。"); label = "生成绑定码"; break;
      case "revoke_channel": {
        const data = await api("/api/v3/channel-bindings"), bindings = data.bindings || data.channel_bindings || [];
        const binding = bindings.find(item => item.channel === draft.channel && item.account_id === draft.account_id && item.sender_id === draft.sender_id);
        if (!binding) throw new Error("绑定已变化。");
        note(`解除 ${binding.channel} 的绑定。`);
        read = () => ({ channel: binding.channel, account_id: binding.account_id, sender_id: binding.sender_id }); label = "解除绑定"; break;
      }
      case "invite_node": {
        const remark = field("label", "电脑名称", draft.label, { ...required, maxLength: 60 });
        const choices = [];
        for (const space of ctx.spaces || []) { const choice = check(entry, space.kind === "personal" ? "个人空间" : space.name || "当前空间", (draft.space_ids || [ctx.space_id]).includes(space.id)); form.append(choice.element); choices.push([space.id, choice.control]); }
        read = () => { const space_ids = choices.filter(([, control]) => control.checked).map(([id]) => id); if (!space_ids.length) throw new Error("请选择至少一个空间。"); return { label: remark.read().trim(), space_ids }; }; label = "生成电脑邀请"; break;
      }
      case "revoke_device": case "revoke_node": case "revoke_agent": case "rotate_agent_token": {
        const isAgent = ["revoke_agent", "rotate_agent_token"].includes(action);
        const response = await api(isAgent ? `/api/v4/agents/${identifier(target)}` : action === "revoke_device" ? "/api/v3/devices" : "/api/v3/nodes");
        const item = isAgent ? response.agent || response : (response[action === "revoke_device" ? "devices" : "nodes"] || []).find(value => String(value.id) === String(target));
        if (!item) throw new Error("对象已变化。");
        note(`${item.name || item.label || (isAgent ? "已连接的助手" : "已登录的设备")}`);
        note(action === "rotate_agent_token" ? "旧凭据会立即失效。" : "撤销后不能再使用。");
        label = action === "rotate_agent_token" ? "更换凭据" : "撤销"; break;
      }
      case "write_knowledge": {
        const path = field("path", "笔记名称", draft.path || target || "", { ...required, maxLength: 100, placeholder: "例如：项目笔记.md" });
        const body = field("text", "笔记内容", draft.text || "", { ...required, multiline: true, rows: 8, maxLength: 30000 });
        read = () => ({ path: path.read().trim(), text: body.read(), ...(draft.revision == null ? {} : { revision: draft.revision }) }); label = "保存笔记"; break;
      }
      case "create_execution_task": case "add_execution_step": {
        const title = action === "create_execution_task" ? field("title", "任务名称", draft.title, { ...required, maxLength: 200 }) : null;
        const command = field("command", "执行内容", draft.command, { ...required, multiline: true, rows: 4 });
        const inputs = field("input_paths", "读取的文件 · 每行一个路径", lines(draft.input_paths), { multiline: true }), outputs = field("output_paths", "保留的成果文件 · 每行一个路径", lines(draft.output_paths), { multiline: true });
        const timeout = field("timeout_s", "最长执行时间（秒）", draft.timeout_s || 900, { ...required, type: "number", min: 1, max: 3600 });
        note("提交后，要批准才会执行。");
        read = () => { const fields = { command: command.read(), input_paths: inputs.read(), output_paths: outputs.read(), timeout_s: timeout.read() }; return title ? buildTaskRequest({ ...fields, title: title.read() }, `assistant:${entry.card.id}`) : buildStepRequest(fields, draft.expected_revision, draft.step_id); }; label = title ? "提交待批准计划" : "补充执行步骤"; break;
      }
      case "revise_execution_task": {
        const title = field("title", "新的任务名称", draft.title, { ...required, maxLength: 200 }); note("修改后需要重新批准。"); read = () => ({ revision: draft.revision, title: title.read().trim() }); label = "保存修改"; break;
      }
      case "cancel_execution_task": case "cancel_agent_task": {
        note("将请求取消这项任务。已执行的操作无法撤销，正在运行的步骤可能仍需核查。");
        label = "取消任务"; break;
      }
      case "confirm_agent_stopped": case "confirm_wake_stopped": {
        note(t(action === "confirm_wake_stopped" ? "wakeEffect" : "releaseEffect"));
        read = () => action === "confirm_wake_stopped" ? { note: "已确认停止" } : { step_id: draft.step_id, attempt_id: draft.attempt_id, note: "已确认停止" }; label = "确认已停止"; break;
      }
      case "create_agent": case "edit_agent": read = await agentForm(entry, form, ctx, draft, target); label = action === "create_agent" ? "保存连接并生成凭据" : "保存连接修改"; break;
      case "create_agent_task": read = await agentTaskForm(entry, form, draft); label = "生成待确认计划"; break;
      default: throw new Error("未知操作。");
    }
    const submit = register(entry, button(label, null, "primary")); submit.type = "submit"; form.append(submit);
    form.addEventListener("submit", event => {
      event.preventDefault();
      if (!selectedNow(entry) || entry.busy) return;
      if (typeof form.reportValidity === "function" && !form.reportValidity()) return;
      try { const payload = read(); return executeWorkspace(entry, payload, readPrivate()); } catch (error) { message(entry, error.message, true); }
    });
    return form;
  }

  async function agentForm(entry, form, ctx, draft, target) {
    const editing = entry.card.data.action === "edit_agent";
    const existing = editing ? await api(`/api/v4/agents/${identifier(target)}`) : null;
    const previous = existing?.agent || null;
    if (editing && !previous) throw new Error("连接已变化。");
    if (editing) form.append(connectionGuide(target, existing.connection, { entry }).element);
    const initial = { ...(previous || {}), ...draft };
    const members = (await api("/api/v3/members")).members || [];
    const add = (name, label, value, options = {}) => { const field = input(entry, name, label, value, options); form.append(field.element); return field; };
    const name = add("name", "助手名称", initial.name || "", { required: true, maxLength: 100 });
    const kind = add("kind", "运行在哪里", initial.kind || "grok", { options: Object.entries(AGENT_KINDS) }); kind.control.disabled = editing;
    const wake = add("wake_mode", "如何领取任务", "manual", { options: [["manual", "手动领取"]] });
    const guidance = node("p", "", "assistant-hint"); form.append(guidance);
    const shared = check(entry, "使用助手原有的运行环境", initial.shared_environment); form.append(shared.element);
    const grants = [];
    form.append(node("h4", "谁可以交办任务"));
    for (const member of members) {
      const id = member.principal_id || member.id;
      if (id === ctx.principal?.id || member.role === "viewer") continue;
      const choice = check(entry, member.display_name || "项目成员", initial.allowed_actor_ids?.includes(id)); grants.push([id, choice.control]); form.append(choice.element);
    }
    const declarations = agentDeclarations(doc, previous?.capabilities, control => register(entry, control));
    form.append(declarations.element);
    let url = null, key = null, advanced = null;
    if (ctx.principal?.is_admin) {
      url = input(entry, "webhook_url_env", "Routine 网址的环境变量名", previous?.secret_env?.webhook_url || "", { maxLength: 128 });
      key = input(entry, "webhook_key_env", "认证密钥的环境变量名", previous?.secret_env?.webhook_key || "", { maxLength: 128 });
      advanced = disclosure("已配置 Grok Routine？", node("p", "填环境变量名，不是网址或密钥。", "assistant-hint"), url.element, key.element); form.append(advanced);
    }
    const updateMode = () => { guidance.textContent = createDescription({ kind: kind.read(), wake_mode: wake.read() }); if (url) { const required = kind.read() === "grok" && wake.read() === "grok_routine"; url.control.required = key.control.required = required; advanced.hidden = kind.read() !== "grok"; advanced.open = required; } };
    const updateKind = (first = false) => {
      const options = kind.read() === "muse" ? [["manual", "手动领取"], ["native_schedule", "使用 Muse 已有的原生定时任务"]] : kind.read() === "grok" && ctx.principal?.is_admin ? [["manual", "手动领取"], ["grok_routine", "使用已配置的 Grok Routine"]] : [["manual", "由执行端主动领取"]];
      wake.control.replaceChildren(...options.map(([value, label]) => { const option = node("option", label); option.value = value; return option; }));
      wake.control.value = first && options.some(([value]) => value === initial.wake_mode) ? initial.wake_mode : "manual";
      shared.control.checked = kind.read() === "grok" || (first ? Boolean(initial.shared_environment) : kind.read() === "muse"); shared.control.disabled = kind.read() === "grok"; updateMode();
    };
    kind.control.addEventListener("change", () => updateKind()); wake.control.addEventListener("change", updateMode); updateKind(true);
    form.append(node("p", editing ? "保存后，旧计划会失效。" : "保存后，还要在助手那边完成配置。", "assistant-impact"));
    return () => {
      const secret_env = url && kind.read() === "grok" ? secretReferences(url.read(), key.read()) : {};
      if (wake.read() === "grok_routine" && (!secret_env.webhook_url || !secret_env.webhook_key)) throw new Error("请填写已配置的环境变量名，或选择手动领取。");
      return { name: name.read().trim(), kind: kind.read(), wake_mode: wake.read(), allowed_actor_ids: grants.filter(([, control]) => control.checked).map(([id]) => id), capabilities: declarations.read(), shared_environment: kind.read() === "grok" || shared.control.checked, secret_env };
    };
  }

  async function agentTaskForm(entry, form, draft) {
    const agents = ((await api("/api/v4/agents")).agents || []).filter(agent => !agent.revoked_at && agent.state !== "revoked");
    if (!agents.length) {
      const prompt = register(entry, button("先连接一个助手", () => onPrompt("我想连接一个已有的助手，请准备连接表单。")));
      form.append(node("p", "当前空间还没有可用的助手。"), prompt);
      return () => { throw new Error("请先连接一个可用的助手，再准备任务。"); };
    }
    const add = (name, label, value, options = {}) => { const field = input(entry, name, label, value, options); form.append(field.element); return field; };
    const title = add("title", "任务名称", draft.title || "", { required: true, maxLength: 200 });
    const visibility = add("visibility", "谁可以查看", draft.visibility || "private", { options: [["private", "仅自己"], ["space", "当前项目成员"]] });
    const timeout = add("timeout_s", "任务期限（秒）", draft.timeout_s || 3600, { type: "number", min: 60, max: 604800, required: true });
    const steps = [], host = node("div", "", "assistant-plan-editor"); form.append(host);
    const updateDependencies = () => {
      for (const step of steps) {
        const selected = new Map(step.dependencies.map(([id, control]) => [id, control.checked]));
        step.dependencyHost.replaceChildren(); step.dependencies = [];
        for (const prior of steps) {
          if (prior === step) continue;
          const choice = check(entry, `等待第 ${prior.index + 1} 步验收后继续`, selected.has(prior.id) ? selected.get(prior.id) : step.seedDependencies.includes(prior.id));
          step.dependencies.push([prior.id, choice.control]); step.dependencyHost.append(choice.element);
        }
      }
    };
    const addStep = (seed = {}, update = true) => {
      if (steps.length >= 16) return;
      const index = steps.length; let generated = index + 1;
      while (steps.some(step => step.id === `s${generated}`)) generated += 1;
      const id = seed.id || `s${generated}`, section = node("fieldset", "", "assistant-step-editor"); section.append(node("legend", `第 ${index + 1} 步`));
      const agent = input(entry, `agent_${index}`, "交给谁", seed.agent_id || agents[0].id, { options: agents.map(item => [item.id, item.name || AGENT_KINDS[item.kind] || "已连接的助手"]), required: true });
      const prompt = input(entry, `prompt_${index}`, "实际发给此助手的内容", seed.prompt || "", { required: true, multiline: true, rows: 4, maxLength: 16000 });
      const acceptance = input(entry, `acceptance_${index}`, "预期结果（选填）", seed.acceptance || "", { multiline: true, maxLength: 4000 });
      section.append(agent.element, prompt.element, acceptance.element);
      const dependencyHost = node("div", "", "assistant-dependencies"); section.append(dependencyHost);
      const required = check(entry, "这是完成任务必须通过的步骤", seed.required !== false); section.append(required.element);
      const scope = node("p", "", "assistant-hint"); const updateScope = () => { const selected = agents.find(item => item.id === agent.read()); scope.textContent = selected ? wakeDescription(selected) : "请选择可用助手。"; }; agent.control.addEventListener("change", updateScope); updateScope(); section.append(scope);
      steps.push({ id, index, agent, prompt, acceptance, dependencies: [], dependencyHost, seedDependencies: seed.depends_on || [], required }); host.append(section);
      if (update) updateDependencies();
    };
    const seeds = draft.steps?.length ? draft.steps : [{}]; seeds.forEach(seed => addStep(seed, false)); updateDependencies();
    const more = register(entry, button("添加一步", () => { addStep(); more.disabled = steps.length >= 16; })); form.append(more);
    form.append(node("p", "提交后会生成一张待确认的计划。", "assistant-impact"));
    return () => {
      const proposed = steps.map(step => ({ id: step.id, agent_id: step.agent.read(), prompt: step.prompt.read().trim(), acceptance: step.acceptance.read().trim(), required: step.required.control.checked, depends_on: step.dependencies.filter(([, control]) => control.checked).map(([id]) => id) }));
      const ids = new Set(proposed.map(step => step.id));
      if (ids.size !== proposed.length || steps.some(step => step.seedDependencies.some(id => !ids.has(id)))) throw new Error("计划中的步骤依赖不完整，请让助理重新准备。");
      const done = new Set(), visiting = new Set();
      const visit = id => {
        if (visiting.has(id)) throw new Error("步骤不能互相等待，请调整前后顺序。");
        if (done.has(id)) return;
        visiting.add(id); proposed.find(step => step.id === id).depends_on.forEach(visit); visiting.delete(id); done.add(id);
      };
      proposed.forEach(step => visit(step.id));
      return { client_request_id: `assistant:${entry.card.id}`, title: title.read().trim(), visibility: visibility.read(), timeout_s: Number(timeout.read()), steps: proposed };
    };
  }

  if (pollMs > 0) timer = setInterval(() => { if (!doc.hidden) void refresh(); }, pollMs);
  function destroy() {
    alive = false; serial += 1; clearInterval(timer); clearScope();
    queuedReads.splice(0).forEach(resolve => resolve());
    root.dataset.empty = "true"; root.hidden = true;
    onChange(0);
  }
  // Deep links ("/#assistant-inbox") and "go and see": the waiting cards when there are some,
  // otherwise the board.
  // 深链接（「/#assistant-inbox」）和「去看看」：有等你处理的卡片就去卡片，否则去任务面板。
  function focus() {
    if (!alive) return;
    if (root.dataset.empty === "true") return onShow("tasks");
    if (!retryButton.hidden) { onShow("chat"); retryButton.focus?.(); return; }
    const entry = queue.find(item => item.card.id === selected && !item.receipt && available(item.card))
      || queue.find(item => !item.receipt && available(item.card)) || queue.find(item => !item.receipt);
    if (entry) return reveal(entry.card.id);
    onShow("chat");
    root.scrollIntoView?.({ block: "start", behavior: globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ? "auto" : "smooth" });
  }
  return { element: root, tasks: { element: board }, refresh, reveal, focus, destroy };
}
