import assert from "node:assert/strict";
import { test } from "node:test";
import { deliveryTask } from "./delivery-fixtures.mjs";
import {
  deliveryOf, evidenceOf, nextAction, canAnswer, canReview, taskLocale, taskText, AGENT_KINDS, askerOf, byUrgency, currentAttempt, executionThread, isLong, latestProgress, planFacts, progressOf, rejectImpact,
  labelMatcher, resultText, spanLabel, statusLabel, stepLabel, stepTone, threadFor, threadOf, titleFromGoal, toneOf, visibilityLabel, whoOf,
} from "../../src/personal_agent/channels/web/static/task-model.js";

// A task of the given steps, each step as { id, state, ... }.  由若干步骤组成的任务，每个步骤是 { id, state, ... }。
const steps = (...list) => list.map(([id, state, extra = {}]) => ({ id, state, depends_on: [], ...extra }));

test("label search handles IME width, case, formatting and word order without indexing objects",()=>{
  const matches=labelMatcher("  编程 ＭＵＳＥ  ");
  assert.equal(matches("M\u200Buse","编程"),true);
  assert.equal(matches({name:"Muse",secret_env:{id:"编程"}}),false);
  assert.equal(matches("Muse","研究"),false);
  assert.equal(labelMatcher("Équipe")("e\u0301quipe"),true);
  assert.equal(labelMatcher("   ")(),true);
  assert.equal(labelMatcher("^(.*)$")("all"),false);
});

test("the automatic title is the first nonempty line, bounded by code points",()=>{
  assert.equal(titleFromGoal(" \r\n 核实周报  \r\n 不进入名称的附件说明"),"核实周报");
  assert.equal(titleFromGoal(" \n "), "");
  assert.equal(titleFromGoal("𠀀".repeat(61)),"𠀀".repeat(60));
});

test("directory, composer and evidence actions are named in every task language",()=>{
  for(const locale of ["zh-CN","zh-TW","en","ja"])for(const key of ["findTasks","findAgents","assign","taskOptions","copyFull","original","formatted","pickAssistant","assignedElsewhere","noResults","finished","inProgress"]) {
    assert.ok(taskText(key,locale,"A").trim(),locale+" "+key);
    assert.doesNotMatch(taskText(key,locale,"A"),/\{\d\}/);
  }
});

test("a state is named in words a person would use, and an unknown one is not made up", () => {
  assert.equal(statusLabel("running"), "正在处理");
  assert.equal(statusLabel("accepted"), "已验收");
  assert.equal(statusLabel("result_reported"), "成果待验收");
  assert.equal(statusLabel("something_new"), "等待状态更新");
  assert.equal(statusLabel(undefined), "等待状态更新");
});

test("a thread is what the server says, or worked out from the state when it says nothing", () => {
  const said = { phase: "needs_you", label: "等你验收", need: "accept", archived: false };
  assert.equal(threadOf({ state: "running", thread: said }), said);
  assert.deepEqual(threadOf({ state: "running" }), { phase: "running", label: "正在处理", need: null, archived: false, snoozed_until: null, note: null });
  assert.equal(threadOf({ state: "succeeded" }).phase, "done");
  for (const state of ["failed", "cancelled", "expired", "revoked", "rejected"]) assert.equal(threadOf({ state }).phase, "closed", state);
});

test("a computer task is the person's turn while it waits for an approval or an answer", () => {
  const at = state => executionThread({ state });
  assert.deepEqual([at("awaiting_approval").phase, at("awaiting_approval").need, at("awaiting_approval").label], ["needs_you", "approve", "等你批准执行"]);
  assert.deepEqual([at("waiting_input").phase, at("waiting_input").need, at("waiting_input").label], ["needs_you", "answer", "等你回答"]);
  assert.deepEqual([at("succeeded").phase, at("succeeded").label], ["done", "已完成"]);
  assert.deepEqual(["failed", "rejected", "expired", "cancelled"].map(state => [at(state).phase, at(state).label]), [["closed", "没做成"], ["closed", "已拒绝"], ["closed", "已超时"], ["closed", "已取消"]]);
  assert.deepEqual(["queued", "running", "cancel_requested", "uncertain"].map(state => [at(state).phase, at(state).label]), [["running", "等电脑领取"], ["running", "正在运行"], ["running", "正在取消"], ["running", "原执行待核查"]]);
  assert.ok(["awaiting_approval", "running", "succeeded"].every(state => at(state).need !== "check"), "a computer task never asks for a check");
});

test("a task of either kind has its thread worked out the way that kind needs", () => {
  assert.equal(threadFor({ state: "awaiting_approval" }, "execution").phase, "needs_you");
  assert.equal(threadFor({ state: "awaiting_approval" }, "agent").phase, "running", "an agent task's phase is the server's to say");
  assert.equal(threadFor({ state: "awaiting_approval" }).phase, "running", "and a task of no stated kind is an agent task");
  const said = { phase: "needs_you", need: "check", label: "等你确认", archived: false };
  assert.equal(threadFor({ state: "running", thread: said }, "agent"), said);
  assert.equal(threadFor({ state: "running", thread: said }, "execution").phase, "running", "a computer task ignores a thread it was never given");
});

test("a task is told by its tone: whose turn it is, who is working, done, wrong, or at rest", () => {
  assert.equal(toneOf({ state: "running", thread: { phase: "needs_you", archived: false } }), "needs");
  assert.equal(toneOf({ state: "running" }), "live");
  assert.equal(toneOf({ state: "succeeded" }), "good");
  assert.equal(toneOf({ state: "failed" }), "bad");
  assert.equal(toneOf({ state: "revoked" }), "bad");
  assert.equal(toneOf({ state: "cancelled" }), "idle");
  assert.equal(toneOf({ state: "uncertain" }), "bad", "not knowing whether it ran is a problem, even while it is listed as running");
  assert.equal(toneOf({ state: "failed", thread: { phase: "closed", archived: true } }), "idle", "a task put away is at rest");
  assert.equal(toneOf({ state: "awaiting_approval" }, executionThread({ state: "awaiting_approval" })), "needs");
});

test("a step is told by its tone and its words, and a step queued behind another is at rest", () => {
  const task = { steps: steps(["a", "planned"], ["b", "queued", { depends_on: ["a"] }], ["c", "queued", { depends_on: [] }]) };
  const [a, b, c] = task.steps;
  assert.equal(stepTone(b, task), "idle"); assert.equal(stepLabel(b, task), "等待前序验收");
  assert.equal(stepTone(c, task), "idle"); assert.equal(stepLabel(c, task), "等待领取", "nothing stands in the way of this one");
  assert.equal(stepTone(a, task), "idle");
  const accepted = { steps: steps(["a", "accepted"], ["b", "queued", { depends_on: ["a"] }]) };
  assert.equal(stepTone(accepted.steps[1], accepted), "idle"); assert.equal(stepLabel(accepted.steps[1], accepted), "等待领取", "once the one before it is accepted, it is only waiting for a claim");
  const at = state => stepTone({ id: "x", state }, { steps: [] });
  assert.deepEqual(["accepted", "succeeded", "result_reported", "running", "claimed", "failed", "rejected", "uncertain", "planned"].map(at), ["good", "good", "needs", "live", "live", "bad", "bad", "bad", "idle"]);
});

test("a step that waits for an answer is the person's turn only if a question is open for it", () => {
  const step = { id: "s1", state: "waiting_input", depends_on: [] };
  const open = { steps: [step], questions: [{ step_id: "s1", state: "open" }] }, closed = { steps: [step], questions: [{ step_id: "s1", state: "answered" }] };
  assert.equal(stepTone(step, open), "needs"); assert.equal(stepLabel(step, open), "等待你的回答");
  assert.equal(stepTone(step, closed), "live"); assert.equal(stepLabel(step, closed), "等待助手继续", "answered: now it is the assistant's turn");
  assert.equal(stepTone(step, { steps: [step] }), "live");
});

test("progress is one tone per step, and how many are finished", () => {
  const task = { steps: steps(["a", "accepted"], ["b", "running"], ["c", "planned"]) };
  assert.deepEqual(progressOf(task), { total: 3, finished: 1, tones: ["good", "live", "idle"] });
  assert.deepEqual(progressOf({ jobs: [{ state: "succeeded" }, { state: "awaiting_approval" }, { state: "failed" }, { state: "whatever" }] }, "execution"), { total: 4, finished: 1, tones: ["good", "needs", "bad", "idle"] });
  assert.deepEqual(progressOf({}), { total: 0, finished: 0, tones: [] });
  assert.deepEqual(progressOf({ steps: "none" }), { total: 0, finished: 0, tones: [] }, "something that is not a list is nothing, not a crash");
});

test("who is doing a task is said the way a person would", () => {
  const named = (...names) => ({ steps: names.map((name, index) => ({ id: String(index), agent_name: name })) });
  assert.deepEqual(whoOf(named("Codex")), { names: ["Codex"], label: "Codex" });
  assert.equal(whoOf(named("Codex", "Cursor")).label, "Codex、Cursor");
  assert.equal(whoOf(named("Codex", "Cursor", "资料员")).label, "Codex 等 3 位");
  assert.deepEqual(whoOf(named("Codex", "Codex", "Codex")), { names: ["Codex"], label: "Codex" }, "the same one three times is one");
  assert.equal(whoOf({ steps: [{ agent_kind: "cursor" }, { agent_kind: "grok" }] }).label, `${AGENT_KINDS.cursor}、${AGENT_KINDS.grok}`, "the kind stands in for a missing name");
  assert.deepEqual(whoOf({ steps: [{}] }), { names: [], label: "" });
  assert.deepEqual(whoOf({}, "execution"), { names: [], label: "电脑任务" });
});

test("what a running task last said about itself is one line, from the latest step that is still going", () => {
  const task = { steps: steps(["a", "running", { progress_text: "第一步  读文件" }], ["b", "running", { progress_text: "  正在\n核对第 3 条 " }]) };
  assert.equal(latestProgress(task), "正在 核对第 3 条");
  const finished = { steps: steps(["a", "running", { progress_text: "还在读" }], ["b", "accepted", { progress_text: "已经做完" }]) };
  assert.equal(latestProgress(finished), "还在读", "what a finished step said is old news");
  const attempt = { steps: [{ id: "a", state: "running", progress_text: "旧", current_attempt: { id: "x", progress_text: "新" } }] };
  assert.equal(latestProgress(attempt), "新", "the current attempt speaks for the step");
  assert.equal(latestProgress({ steps: steps(["a", "running"]) }), ""); assert.equal(latestProgress({}), "");
});

test("what waits for the person comes first, and the rest newest first", () => {
  const needs = { id: "needs", updated_at: 10, thread: { phase: "needs_you" } }, fresh = { id: "fresh", updated_at: 90 }, stale = { id: "stale", updated_at: 50 }, undated = { id: "undated" };
  assert.deepEqual([stale, undated, fresh, needs].sort(byUrgency).map(task => task.id), ["needs", "fresh", "stale", "undated"]);
});

test("a plan is a few words: how many steps, who does them and in what order", () => {
  const plan = (...list) => planFacts({ steps: list.map(([id, depends_on, name = "助手"]) => ({ id, depends_on, agent_name: name })) });
  assert.deepEqual(plan(["a", []]), { count: 1, names: ["助手"], order: "" }, "one step has no order");
  assert.equal(plan(["a", []], ["b", []]).order, "同时进行");
  assert.equal(plan(["a", []], ["b", ["a"]], ["c", ["b"]]).order, "按顺序接力");
  assert.equal(plan(["a", []], ["b", []], ["c", ["a", "b"]]).order, "并行后汇总");
  assert.equal(plan(["a", []], ["b", ["a"]], ["c", ["a"]]).order, "分阶段进行");
  assert.deepEqual(planFacts({}), { count: 0, names: [], order: "" });
});

test("what turning a result down does is said in the words of that step", () => {
  const task = { steps: [{ id: "a" }, { id: "b", depends_on: ["a"] }] };
  assert.match(rejectImpact(task, { id: "a" }), /必须通过.*任务会就此结束/, "a required step ends the task");
  assert.match(rejectImpact(task, { id: "a", required: true }), /必须通过/);
  assert.match(rejectImpact(task, { id: "a", required: false }), /依赖这一步的后续步骤不会开始/);
  assert.match(rejectImpact(task, { id: "b", required: false }), /只记下这一步没通过/);
  assert.match(rejectImpact({}, { id: "z", required: false }), /只记下这一步没通过/);
});

test("a span of time is said in the unit that fits it", () => {
  assert.deepEqual([0, -5, NaN, undefined, "x"].map(spanLabel), ["", "", "", "", ""]);
  assert.deepEqual([45, 89, 90, 900, 5399, 5400, 7200].map(spanLabel), ["45 秒", "89 秒", "2 分钟", "15 分钟", "90 分钟", "2 小时", "2 小时"]);
});

test("the asker of a question is the agent of the step it came from", () => {
  const task = { steps: [{ id: "a", agent_name: "研究助手" }, { id: "b", agent_kind: "codex" }, { id: "c" }] };
  assert.equal(askerOf(task, { step_id: "a" }), "研究助手");
  assert.equal(askerOf(task, { step_id: "b" }), AGENT_KINDS.codex);
  assert.equal(askerOf(task, { step_id: "c" }), ""); assert.equal(askerOf(task, { step_id: "none" }), ""); assert.equal(askerOf(task, undefined), ""); assert.equal(askerOf({}, {}), "");
  assert.equal(askerOf({ steps: [{ agent_name: "没有编号的步骤" }] }, {}), "", "a question that names no step is not pinned on a step that has no number");
});

test("the words of a result are found whichever shape it came in", () => {
  assert.equal(resultText("直接一段话"), "直接一段话");
  assert.equal(resultText({ text: "正文", summary: "摘要" }), "正文");
  assert.equal(resultText({ text: "", summary: "摘要" }), "摘要");
  assert.equal(resultText({ outcome: "succeeded" }), "");
  assert.equal(resultText({ text: 5 }), ""); assert.equal(resultText(null), ""); assert.equal(resultText(undefined), "");
});

test("a text is long when it is long in characters or in lines", () => {
  assert.equal(isLong("短"), false);
  assert.equal(isLong("字".repeat(420)), false); assert.equal(isLong("字".repeat(421)), true);
  assert.equal(isLong("行\n".repeat(8) + "行"), false, "nine lines still fit"); assert.equal(isLong("行\n".repeat(9) + "行"), true);
  assert.equal(isLong("一二三四五六", { chars: 5 }), true); assert.equal(isLong("a\nb\nc", { lines: 2 }), true);
  assert.equal(isLong(undefined), false); assert.equal(isLong(42), false);
});

test("who can see a task is said for an agent task only", () => {
  assert.equal(visibilityLabel({ visibility: "space" }), "项目可见");
  assert.equal(visibilityLabel({ visibility: "private" }), "仅自己");
  assert.equal(visibilityLabel({}), "仅自己");
  assert.equal(visibilityLabel({ visibility: "space" }, "execution"), "");
});

test("the current attempt of a step is found whichever way the server named it", () => {
  const attempt = { id: "x", progress_text: "在做" };
  assert.equal(currentAttempt({ current_attempt: attempt }), attempt);
  assert.equal(currentAttempt({ attempt }), attempt);
  assert.equal(currentAttempt({ current_attempt: "x", attempts: [{ id: "w" }, attempt] }), attempt);
  assert.equal(currentAttempt({ current_attempt: "x", attempts: [] }), null);
  assert.equal(currentAttempt({}), null);
});

test("a personalized projection replaces stale thread labels and keeps archives, notes and snoozes", () => {
  const task = deliveryTask("acceptance_timeout");
  task.thread = { phase: "needs_you", need: "accept", label: "等你验收", note: "threads/sample.md", snoozed_until: 600 };
  assert.deepEqual(threadOf(task), { phase: "closed", need: null, label: "验收超时", archived: false, note: "threads/sample.md", snoozed_until: 600 });
  assert.equal(toneOf(task), "idle");
  assert.equal(nextAction(task), "view_evidence");
  const review = deliveryTask("awaiting_acceptance");
  assert.deepEqual([threadOf(review).phase, threadOf(review).need, toneOf(review)], ["needs_you", "accept", "needs"]);
  review.thread.archived = true;
  assert.deepEqual([threadOf(review).phase, threadOf(review).need, toneOf(review)], ["archived", null, "idle"]);
  assert.equal(nextAction(review), "view_evidence");
  const unknown = { ...task, delivery: { stage: "__proto__", needs_you: true, next_action: "constructor" } };
  assert.equal(deliveryOf(unknown), null);
  assert.equal(canReview(unknown, review.steps[0], "accept"), false);
  assert.equal(statusLabel("constructor"), "等待状态更新");
});

test("stale decision hints cannot promote a closed review or a question with no explicit grant",()=>{
  const expired=deliveryTask("acceptance_timeout");
  Object.assign(expired.delivery,{needs_you:true,next_action:"review_result"});
  assert.equal(nextAction(expired),"view_evidence");
  assert.equal(threadOf(expired).phase,"closed");
  const risk=deliveryTask("execution_timeout");
  assert.equal(nextAction(risk),"verify_execution");
  assert.equal(threadOf(risk).need,"check");
  const active=deliveryTask("waiting_input");
  delete active.questions[0].can_answer;
  assert.equal(canAnswer(active,active.questions[0]),false);
  assert.equal(stepTone(active.steps[0],active),"live");
  delete active.delivery;
  assert.equal(canAnswer(active,active.questions[0]),true);
});

test("all four expiry stages, unclaimed work and recovery have separate localized labels", () => {
  const stages = ["approval_timeout", "claim_timeout", "execution_timeout", "acceptance_timeout", "unclaimed", "execution_risk"];
  for (const [tag, locale] of [["zh-Hans", "zh-CN"], ["zh-Hant-HK", "zh-TW"], ["en-GB", "en"], ["ja-JP", "ja"], ["de", "zh-CN"]]) {
    assert.equal(taskLocale({ defaultView: { navigator: { language: tag } } }), locale);
    const labels = stages.map(stage => {
      const task = deliveryTask(stage);
      assert.equal(stepLabel(task.steps[0], task, locale), threadOf(task, locale).label);
      return threadOf(task, locale).label;
    });
    assert.equal(new Set(labels).size, stages.length);
    assert.ok(labels.every(Boolean));
    assert.match(taskText("progress", locale, 1, 4), /1 \/ 4/);
  }
  assert.equal(threadOf(deliveryTask("claim_timeout"), "en").label, "Claim timed out");
  assert.equal(threadOf(deliveryTask("acceptance_timeout"), "zh-TW").label, "驗收逾時");
  assert.equal(threadOf(deliveryTask("execution_timeout"), "ja").label, "実行期限切れ");
});

test("a review needs this exact attempt, a timely result and separate accept or reject permission", () => {
  const task = deliveryTask("awaiting_acceptance"), step = task.steps[0], run = step.attempt;
  assert.equal(evidenceOf(task, step), task.delivery.evidence[0]);
  assert.equal(canReview(task, step, "accept"), true);
  assert.equal(canReview(task, step, "reject"), true);
  for (const patch of [{ id: "earlier" }, { task_id: "other" }, { step_id: "other" }, { agent_id: "other" }, { generation: 1 }, { agent_generation: 1 }, { result_eligible: false }, { state: "expired" }]) {
    assert.equal(canReview(task, step, "accept", { ...run, ...patch }), false, JSON.stringify(patch));
    assert.equal(canReview(task, step, "reject", { ...run, ...patch }), false, JSON.stringify(patch));
  }
  for (const action of ["accept", "reject"]) {
    assert.equal(canReview(task, { ...step, [`can_${action}`]: false }, action), false);
    assert.equal(canReview(task, { ...step, [`can_${action}`]: undefined }, action), false);
  }
  task.delivery.evidence[0].late = true;
  assert.equal(canReview(task, step, "accept"), false);
  task.delivery.evidence[0].late = null;
  assert.equal(canReview(task, step, "accept"), true, "an old receipt with no timestamp relies on the explicit grant");
  task.delivery.needs_you = false;
  assert.equal(canReview(task, step, "reject"), false);
  assert.equal(stepTone(step, task), "idle");
});
