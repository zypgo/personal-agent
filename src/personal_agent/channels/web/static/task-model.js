// What a task says about itself, worked out from the task the server sent: where it stands, who has
// it, how far it has got, what a decision would cost. The chat's task panel, its decision cards and
// the Tasks page all read it, so they say the same thing in the same words. Nothing here touches the
// page, so Node can test it.
// 一个任务对自己的说法，由服务器发来的任务推算出来：它处在哪、谁在做、做到哪了、做一个决定要付出什么。
// 聊天里的任务面板、决定卡片和「任务」页都读它，所以它们用同样的话说同一件事。这里没有任何东西碰页面，
// 所以 Node 能测试它。

export const AGENT_KINDS = Object.freeze({ grok: "Grok", muse: "Meta Muse", personal_agent: "栖序", codex: "Codex", cursor: "Cursor" });

const STATES = Object.freeze({
  planned: "待确认计划", draft: "待确认计划", awaiting_approval: "待确认计划", waiting_approval: "等待批准", approved: "已批准",
  pending: "等待前序验收", blocked: "等待前序验收", ready: "等待领取", queued: "等待领取", waiting_claim: "等待领取",
  claimed: "已领取", running: "正在处理", waiting_input: "等待你的回答", result_reported: "成果待验收",
  reported: "成果待验收", awaiting_acceptance: "成果待验收", accepted: "已验收", succeeded: "已完成",
  failed: "执行失败", rejected: "成果未通过", cancel_requested: "取消待确认", cancelling: "取消待确认", cancelled: "已取消",
  uncertain: "原执行待核查", stopped: "已确认停止", expired: "已过期", revoked: "授权已撤销", skipped: "前序未通过，已跳过",
});
export const TASK_TERMINAL = new Set(["succeeded", "failed", "cancelled", "expired", "revoked", "rejected"]);
export const REVIEW_STATES = new Set(["result_reported", "reported", "awaiting_acceptance"]);
export const PLAN_STATES = new Set(["planned", "draft", "awaiting_approval"]);
export const statusLabel = state => STATES[state] || "等待状态更新";

// Every task is a thread: it stands somewhere (needs you, running, done, over, put away), and the
// ones that need you come first. A server that does not say gets it worked out from the state.
// 每个任务都是一条线索：它处在某个位置（需要你、运行中、完成、结束、收起），需要你的排在最前。服务
// 器没说时，由状态推算出来。
export function threadOf(task) {
  if (task.thread?.phase) return task.thread;
  const over = TASK_TERMINAL.has(task.state);
  return { phase: over ? (task.state === "succeeded" ? "done" : "closed") : "running", label: statusLabel(task.state), need: null, archived: false, snoozed_until: null, note: null };
}

/**
 * The thread of a computer task. The server does not decorate those, so it is worked out from the
 * state: a task waiting for an approval or an answer is the person's turn.
 *
 * 电脑任务的线索。服务器不替这类任务加这一层，所以由状态推算：在等一次批准或一个回答的任务，
 * 就是轮到这个人。
 */
export function executionThread(task) {
  const base = { archived: false, need: null, snoozed_until: null, note: null };
  const state = task.state;
  if (state === "awaiting_approval") return { ...base, phase: "needs_you", label: "等你批准执行", need: "approve" };
  if (state === "waiting_input") return { ...base, phase: "needs_you", label: "等你回答", need: "answer" };
  if (state === "succeeded") return { ...base, phase: "done", label: "已完成" };
  const over = { failed: "没做成", rejected: "已拒绝", expired: "已超时", cancelled: "已取消" }[state];
  if (over) return { ...base, phase: "closed", label: over };
  return { ...base, phase: "running", label: { queued: "等电脑领取", running: "正在运行", cancel_requested: "正在取消", uncertain: "原执行待核查" }[state] || statusLabel(state) };
}

/** The thread of a task of either kind.  两种任务里任何一种的线索。 */
export const threadFor = (task, kind = "agent") => kind === "execution" ? executionThread(task) : threadOf(task);

export function currentAttempt(step) {
  if (step.current_attempt && typeof step.current_attempt === "object") return step.current_attempt;
  return step.attempt || step.attempts?.find(item => item.id === step.current_attempt) || null;
}

// ---- tone: how a state looks ------------------------------------------------------------------
// ---- 色调：一个状态看上去是什么样 ----
// "needs" is the person's turn, "live" is somebody working, "good" is done, "bad" went wrong,
// "idle" is waiting or over without harm. Colour is never the only signal: the words and the
// glyph beside it say the same.
// "needs" 轮到这个人，"live" 有人在做，"good" 做完了，"bad" 出了问题，"idle" 在等或者平静地结束了。
// 颜色从来不是唯一的信号：旁边的文字和图形说的是同一件事。

/** The tone of a whole task.  整个任务的色调。 */
export function toneOf(task, thread = threadOf(task)) {
  if (thread.archived) return "idle";
  if (thread.phase === "needs_you") return "needs";
  if (task.state === "uncertain") return "bad";
  if (thread.phase === "running") return "live";
  if (thread.phase === "done") return "good";
  return ["failed", "rejected", "uncertain", "revoked"].includes(task.state) ? "bad" : "idle";
}

/** True when a step is still queued behind a step that is not accepted yet.  一个步骤是否还排在没验收的步骤后面。 */
function blockedBy(step, task) {
  return ["queued", "ready", "waiting_claim", "pending", "blocked"].includes(step.state)
    && (step.depends_on || []).some(id => (task.steps || []).find(prior => prior.id === id)?.state !== "accepted");
}

/** The tone of one step.  一个步骤的色调。 */
export function stepTone(step, task) {
  if (blockedBy(step, task)) return "idle";
  if (["accepted", "succeeded"].includes(step.state)) return "good";
  if (REVIEW_STATES.has(step.state)) return "needs";
  if (step.state === "waiting_input") return (task.questions || []).some(question => question.step_id === step.id && question.state === "open") ? "needs" : "live";
  if (["running", "claimed"].includes(step.state)) return "live";
  if (["failed", "rejected", "uncertain", "revoked"].includes(step.state)) return "bad";
  return "idle";
}

/** What a step is called when the person reads it.  人读到一个步骤时，它叫什么。 */
export function stepLabel(step, task) {
  if (blockedBy(step, task)) return statusLabel("blocked");
  if (step.state === "waiting_input" && !(task.questions || []).some(question => question.step_id === step.id && question.state === "open")) return "等待助手继续";
  return statusLabel(step.state);
}

// ---- progress and who ------------------------------------------------------------------------
// ---- 进度和谁在做 ----

/**
 * How far a task has got: one tone per step (or per execution job), and how many are finished.
 *
 * 一个任务做到哪了：每个步骤（或每个执行任务）一个色调，以及完成了几个。
 */
export function progressOf(task, kind = "agent") {
  const parts = kind === "agent" ? (Array.isArray(task.steps) ? task.steps : []) : (Array.isArray(task.jobs) ? task.jobs : []);
  const tones = parts.map(part => kind === "agent" ? stepTone(part, task) : ({ succeeded: "good", running: "live", awaiting_approval: "needs", failed: "bad", rejected: "bad", denied: "bad", expired: "bad" })[part.state] || "idle");
  const finished = parts.filter(part => ["accepted", "succeeded"].includes(part.state)).length;
  return { total: parts.length, finished, tones };
}

/**
 * How the person would say who is doing a task: "Codex", "Codex、Cursor", "Codex 等 3 位".
 *
 * 人会怎样说一个任务是谁在做：「Codex」「Codex、Cursor」「Codex 等 3 位」。
 */
export function whoOf(task, kind = "agent") {
  if (kind !== "agent") return { names: [], label: "电脑任务" };
  const names = [...new Set((task.steps || []).map(step => step.agent_name || AGENT_KINDS[step.agent_kind]).filter(Boolean))];
  return { names, label: names.length > 2 ? `${names[0]} 等 ${names.length} 位` : names.join("、") };
}

/**
 * The last thing a running task said about itself, one line of it.
 *
 * 一个正在运行的任务，关于它自己说的最后一句话，取其中一行。
 */
export function latestProgress(task) {
  for (const step of [...(task.steps || [])].reverse()) {
    const said = currentAttempt(step)?.progress_text || step.progress_text;
    if (said && !["succeeded", "failed", "accepted", "rejected", "cancelled", "skipped"].includes(step.state)) return String(said).replace(/\s+/g, " ").trim();
  }
  return "";
}

/** Newest first, with what waits for the person ahead of the rest.  最近的在前，等着这个人的排在其余的前面。 */
export function byUrgency(a, b) {
  const waiting = task => threadOf(task).phase === "needs_you" ? 0 : 1;
  return waiting(a) - waiting(b) || (Number(b.updated_at) || 0) - (Number(a.updated_at) || 0);
}

// ---- what a decision says --------------------------------------------------------------------
// ---- 一个决定说了什么 ----

/**
 * A plan in a few words: how many steps, who does them, and in what order.
 *
 * 用几个词说一份计划：几步、谁来做、什么顺序。
 */
export function planFacts(task) {
  const steps = Array.isArray(task.steps) ? task.steps : [];
  const { names } = whoOf(task);
  const deps = step => Array.isArray(step.depends_on) ? step.depends_on : [];
  let order = "";
  if (steps.length > 1) {
    if (steps.every(step => deps(step).length === 0)) order = "同时进行";
    else if (steps.every((step, index) => index === 0 ? deps(step).length === 0 : deps(step).length === 1 && deps(step)[0] === steps[index - 1].id)) order = "按顺序接力";
    else if (deps(steps[steps.length - 1]).length === steps.length - 1 && steps.slice(0, -1).every(step => deps(step).length === 0)) order = "并行后汇总";
    else order = "分阶段进行";
  }
  return { count: steps.length, names, order };
}

/**
 * What marking a result "not passed" does, said before the person does it.
 *
 * 把一个成果记为「不通过」会怎样，在这个人动手之前就说清楚。
 */
export function rejectImpact(task, step) {
  const later = (task.steps || []).filter(other => other.id !== step.id && (other.depends_on || []).includes(step.id));
  if (step.required !== false) return "这一步是必须通过的：不通过的话，任务会就此结束，还没开始的步骤不再执行。";
  if (later.length) return "依赖这一步的后续步骤不会开始，其余的不受影响。";
  return "只记下这一步没通过，其余的不受影响。";
}

/** "90 秒", "15 分钟", "2 小时".  */
export function spanLabel(seconds) {
  const total = Number(seconds);
  if (!Number.isFinite(total) || total <= 0) return "";
  if (total < 90) return `${Math.round(total)} 秒`;
  if (total < 5400) return `${Math.round(total / 60)} 分钟`;
  return `${Math.round(total / 3600)} 小时`;
}

/** The agent that asked a question.  提出一个问题的助手。 */
export function askerOf(task, question) {
  const id = question?.step_id;
  const step = id ? (task.steps || []).find(item => item.id === id) : undefined;
  return step?.agent_name || AGENT_KINDS[step?.agent_kind] || "";
}

/** The words of a result, whichever shape it came in.  一个成果的文字，不管它是什么形状。 */
export function resultText(result) {
  return typeof result === "string" ? result : typeof result?.text === "string" && result.text ? result.text : typeof result?.summary === "string" ? result.summary : "";
}

/** Whether a text is long enough to be folded until the person asks for all of it.  一段文字是否长到要先折起来，等这个人要看全文。 */
export function isLong(text, { chars = 420, lines = 9 } = {}) {
  const value = typeof text === "string" ? text : "";
  return value.length > chars || value.split(/\r?\n/).length > lines;
}

/** A visibility word for a task.  一个任务的可见范围用词。 */
export function visibilityLabel(task, kind = "agent") {
  if (kind !== "agent") return "";
  return task.visibility === "space" ? "项目可见" : "仅自己";
}
