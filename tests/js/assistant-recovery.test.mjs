import assert from "node:assert/strict";
import { test } from "node:test";
import { FakeElement, FakeText, elements, find } from "./fake_dom.mjs";
import { createAssistantCards } from "../../src/personal_agent/channels/web/static/assistant.js";

class Element extends FakeElement {
  constructor(tag) { super(tag); this.value = ""; this.disabled = false; this.checked = false; this.dataset = {}; }
  append(...nodes) { for (const node of nodes) node?.remove?.(); super.append(...nodes); for (const child of this.children) child.parentElement = this; }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  insertBefore(node, reference) { node.remove?.(); const index = this.children.indexOf(reference); this.children.splice(index < 0 ? this.children.length : index, 0, node); node.parentElement = this; }
  remove() { if (this.parentElement) this.parentElement.children = this.parentElement.children.filter(item => item !== this); this.parentElement = null; }
  reportValidity() { return true; }
  get classList() {
    const names = () => this.className.split(" ").filter(Boolean);
    return { add: name => { if (!names().includes(name)) this.className = [...names(), name].join(" "); }, remove: name => { this.className = names().filter(item => item !== name).join(" "); }, contains: name => names().includes(name) };
  }
}
const clone = value => JSON.parse(JSON.stringify(value));
const click = control => control.listeners.get("click")?.({ preventDefault() {} });
const button = (ui, text) => find(ui.element, "button").find(item => item.textContent === text);
const failure = () => Object.assign(new Error("connection lost"), { status: 0 });
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
const plan = () => ({ id: "plan-a", kind: "agent_plan", title: "整理研究", status: "planned", data: { task: { id: "task-a", revision: 1, plan_hash: "a".repeat(64), state: "planned", visibility: "private", steps: [] } }, actions: [{ id: "approve" }, { id: "cancel" }] });
const proposal = () => ({ id: "ac-a", kind: "workspace_action", title: "创建项目", status: "proposed", data: { action: "create_space", target_id: "", draft: { name: "读书" } }, actions: [{ id: "open" }, { id: "dismiss" }] });
function setup(card = plan()) {
  const state = { cards: [card], read: null, write: null }, calls = [];
  // The board has icon buttons (drawn as svg) and sets results as Markdown (text nodes, fragments).
  // 看板上有图标按钮（画成 svg），结果用 Markdown 排版（文本节点、片段）。
  const document = { createElement: tag => new Element(tag), createElementNS: (_namespace, tag) => new Element(tag), createTextNode: text => new FakeText(text), createDocumentFragment: () => new FakeElement("#fragment", 11), hidden: false };
  const ui = createAssistantCards({ document, pollMs: 0, api: async (path, options = {}) => {
    calls.push({ path, options });
    if (path === "/api/assistant/cards") return state.read ? await state.read() : { cards: clone(state.cards) };
    if (path === "/api/v3/members") return { members: [] };
    if (path === "/api/v3/me") return { principal: { id: "me" }, role: "owner", space_id: "space-a", spaces: [] };
    if (options.method === "POST" && state.write) return await state.write(path, options);
    return {};
  } });
  const writes = () => calls.filter(call => call.options.method === "POST");
  return { ui, state, calls, writes };
}

test("a failed native decision becomes reviewable after a fresh authorized read without resending it", async () => {
  const s = setup(); s.state.write = () => { throw failure(); };
  await s.ui.refresh();
  const old = button(s.ui, "批准并派发"); await click(old);
  assert.equal(old.disabled, true);
  await s.ui.refresh();
  const refreshed = button(s.ui, "批准并派发");
  assert.equal(refreshed.disabled, false);
  assert.equal(s.writes().length, 1, "a read never repeats a decision");
  await click(old);
  assert.equal(s.writes().length, 1, "an old handler stays inert");
  s.state.write = () => ({}); await click(refreshed);
  assert.equal(s.writes().length, 2);
});

test("refresh failure and recovery cannot unlock a native decision that is still in flight", async () => {
  const pending = deferred(), s = setup(); s.state.write = () => pending.promise;
  await s.ui.refresh();
  const deciding = click(button(s.ui, "批准并派发"));
  s.state.read = () => { throw failure(); }; await s.ui.refresh();
  s.state.read = null; await s.ui.refresh();
  const refreshed = button(s.ui, "批准并派发");
  assert.equal(refreshed.disabled, true);
  await click(refreshed);
  assert.equal(s.writes().length, 1);
  pending.resolve({}); await deciding;
});

test("a read started before the failed decision does not unlock it when that old read arrives late", async () => {
  const pending = deferred(), read = deferred(), s = setup(); s.state.write = () => pending.promise;
  await s.ui.refresh();
  const deciding = click(button(s.ui, "批准并派发"));
  s.state.read = () => read.promise; const refreshing = s.ui.refresh();
  pending.reject(failure()); await deciding;
  read.resolve({ cards: clone(s.state.cards) }); await refreshing;
  assert.equal(button(s.ui, "批准并派发").disabled, true);
  s.state.read = null; await s.ui.refresh();
  assert.equal(button(s.ui, "批准并派发").disabled, false);
});

test("fresh reads cannot restore an action whose server permission was removed", async () => {
  const s = setup(); s.state.write = () => { throw failure(); };
  await s.ui.refresh(); await click(button(s.ui, "批准并派发"));
  s.state.cards[0].actions = []; await s.ui.refresh();
  assert.equal(button(s.ui, "批准并派发"), undefined);
  assert.equal(s.writes().length, 1);
});

test("a failed dismiss can be reconsidered after refresh but never retries on its own", async () => {
  const s = setup(proposal()); s.state.write = () => { throw failure(); };
  await s.ui.refresh(); await click(button(s.ui, "暂不处理"));
  await s.ui.refresh();
  assert.equal(button(s.ui, "暂不处理").disabled, false);
  assert.equal(s.writes().length, 1);
});

test("refresh does not reopen a workspace execution whose begin response is uncertain", async () => {
  const s = setup(proposal()); s.state.write = () => { throw failure(); };
  await s.ui.refresh(); await click(button(s.ui, "填写"));
  const form = find(s.ui.element, "form")[0];
  await form.listeners.get("submit")({ preventDefault() {} });
  await s.ui.refresh();
  assert.equal(button(s.ui, "填写").disabled, true);
  assert.equal(s.writes().length, 1);
  assert.ok(elements(s.ui.element).every(item => !item.name || item.disabled));
});

const textQuestion = (attempt = "attempt-a") => ({
  id: "q", kind: "agent_question", title: "选择材料", status: "waiting_input",
  data: {
    task: { id: "task-a", revision: 3, plan_hash: "plan-a", state: "waiting_input",
      steps: [{ id: "step-a", agent_id: "agent-a", current_attempt: attempt, agent_generation: 1 }] },
    question: { id: "qa", step_id: "step-a", question: "使用哪一份资料？" },
  },
  actions: [{ id: "answer" }],
});
const answer = s => find(s.ui.element, "textarea").find(control => control.name === "answer");
const sendForm = form => form.listeners.get("submit")({ preventDefault() {} });
const feed = (s, patch = {}) => ({
  space_id: "space-a", principal: { id: "me", authz_version: 1 }, role: "owner", cards: clone(s.state.cards), ...patch,
});

test("a read failure disables the stale question and retry restores an answer only to an identical attempt and grant", async () => {
  const s = setup(textQuestion());
  s.state.read = () => feed(s);
  await s.ui.refresh();
  const initial = answer(s), oldForm = find(s.ui.element, "form")[0];
  initial.value = "使用已复核的第二份"; initial.listeners.get("input")();
  s.state.read = () => { throw failure(); };
  await s.ui.refresh();
  assert.equal(initial.disabled, true);
  assert.equal(button(s.ui, "重试").hidden, false);
  await sendForm(oldForm);
  assert.equal(s.writes().length, 0);
  s.state.read = () => feed(s);
  await click(button(s.ui, "重试"));
  assert.notEqual(answer(s), initial);
  assert.equal(answer(s).value, "使用已复核的第二份");
  assert.equal(button(s.ui, "发送回答").disabled, false);
  await sendForm(oldForm);
  assert.equal(s.writes().length, 0);
  s.state.cards = [textQuestion("attempt-b")]; await s.ui.refresh();
  assert.equal(answer(s).value, "");
  answer(s).value = "仅原授权可见的草稿";
  s.state.read = () => feed(s, { principal: { id: "me", authz_version: 2 } });
  await s.ui.refresh();
  assert.equal(answer(s).value, "");
  assert.equal(button(s.ui, "发送回答").disabled, true);
  assert.equal(s.writes().length, 0);
});

test("a retry restores the selected radio but a changed choice list clears the old decision", async () => {
  const card = textQuestion(); card.data.question.choices = ["原件", "复印件"];
  const s = setup(card);
  const options = () => find(s.ui.element, "button").filter(item => item.getAttribute("role") === "radio");
  await s.ui.refresh();
  const original = options()[1];
  await click(original);
  s.state.read = () => ({ cards: null }); await s.ui.refresh();
  assert.equal(original.disabled, true);
  s.state.read = null; await s.ui.refresh();
  assert.notEqual(options()[1], original);
  assert.equal(options()[1].getAttribute("aria-checked"), "true");
  assert.equal(options()[1].tabIndex, 0);
  s.state.cards[0].data.question.choices = ["复印件", "原件"]; await s.ui.refresh();
  await click(original);
  assert.ok(options().every(choice => choice.getAttribute("aria-checked") === "false"));
  assert.equal(button(s.ui, "发送回答").disabled, true);
  assert.equal(s.writes().length, 0);
});

test("a late successful write replaces the matching recovered form, never its subsequent revision", async () => {
  const pending = deferred(), s = setup(); s.state.write = () => pending.promise;
  await s.ui.refresh();
  const send = click(button(s.ui, "批准并派发"));
  s.state.read = () => { throw failure(); }; await s.ui.refresh();
  s.state.read = null; await s.ui.refresh();
  const recovered = button(s.ui, "批准并派发");
  assert.ok(recovered.disabled);
  pending.resolve({}); await send;
  assert.equal(button(s.ui, "批准并派发"), undefined);
  assert.match(s.ui.element.textContent, /已批准/);
  s.state.cards[0].data.task.revision = 2; s.state.cards[0].data.task.plan_hash = "b".repeat(64);
  await s.ui.refresh();
  assert.equal(button(s.ui, "批准并派发").disabled, false);
  await click(recovered);
  assert.equal(s.writes().length, 1);
});

test("a replacement revision arriving during approval unlocks only after the write and a fresh read", async () => {
  const pending = deferred(), s = setup(); s.state.write = () => pending.promise;
  await s.ui.refresh();
  const send = click(button(s.ui, "批准并派发"));
  s.state.cards[0].data.task.revision = 2; s.state.cards[0].data.task.plan_hash = "b".repeat(64);
  await s.ui.refresh();
  const waiting = button(s.ui, "批准并派发");
  assert.ok(waiting.disabled);
  pending.resolve({}); await send;
  const fresh = button(s.ui, "批准并派发");
  assert.notEqual(fresh, waiting); assert.equal(fresh.disabled, false);
  await click(waiting);
  assert.equal(s.writes().length, 1);
  await click(fresh);
  assert.deepEqual(s.writes().map(item => item.options.json.revision), [1, 2]);
});

test("a delayed response from a previous actor cannot hide or unlock a new actor's identically named work", async () => {
  const old = deferred(), fresh = deferred(), s = setup();
  s.state.read = () => feed(s);
  await s.ui.refresh();
  s.state.write = () => old.promise; const first = click(button(s.ui, "批准并派发"));
  s.state.read = () => feed(s, { principal: { id: "another" } }); await s.ui.refresh();
  const current = button(s.ui, "批准并派发");
  assert.equal(current.disabled, false);
  s.state.write = () => fresh.promise; const second = click(current);
  old.resolve({}); await first;
  await s.ui.refresh();
  assert.equal(button(s.ui, "批准并派发"), current); assert.equal(current.disabled, true);
  await click(current); assert.equal(s.writes().length, 2);
  fresh.resolve({}); await second;
  assert.equal(button(s.ui, "批准并派发"), undefined);
});

test("disconnecting while a workspace begin is uncertain cannot revive a second begin", async () => {
  const pending = deferred(), s = setup(proposal()); s.state.write = () => pending.promise;
  await s.ui.refresh(); await click(button(s.ui, "填写"));
  const form = find(s.ui.element, "form")[0], sent = sendForm(form);
  s.state.read = () => { throw failure(); }; await s.ui.refresh();
  s.state.read = null; await s.ui.refresh();
  assert.equal(button(s.ui, "填写").disabled, true);
  pending.reject(failure()); await sent;
  s.state.read = () => { throw failure(); }; await s.ui.refresh();
  s.state.read = null; await s.ui.refresh();
  await click(button(s.ui, "填写")); await sendForm(form);
  assert.equal(button(s.ui, "填写").disabled, true);
  assert.equal(s.writes().length, 1);
  assert.match(s.ui.element.textContent, /结果还没确认/);
});

test("a changed principal or revoked session after begin never continues to a native write", async () => {
  for (const change of [{ principal: { id: "other" } }, { space_id: "other" }, { role: "viewer" }, { denied: true }]) {
    const pending = deferred(), s = setup(proposal());
    s.state.read = () => feed(s, { principal: { id: "me" } });
    s.state.write = () => pending.promise;
    await s.ui.refresh(); await click(button(s.ui, "填写"));
    const form = find(s.ui.element, "form")[0], sent = sendForm(form);
    s.state.read = () => {
      if (change.denied) throw Object.assign(failure(), { status: 403 });
      return feed(s, { ...change, cards: [] });
    };
    await s.ui.refresh();
    pending.resolve({ execution_id: "old", action: "create_space", target_id: "", payload: { name: "旧空间" } });
    await sent;
    assert.deepEqual(s.writes().map(item => item.path), ["/api/assistant/cards/ac-a/begin"]);
    assert.equal(button(s.ui, "填写"), undefined);
    await sendForm(form);
    assert.equal(s.writes().length, 1);
  }
});

test("a permission failure clears the old inbox and an empty retry is not a loading or failure state", async () => {
  const s = setup(textQuestion());
  await s.ui.refresh();
  const old = answer(s); old.value = "仅原账号可见";
  s.state.read = () => { throw Object.assign(failure(), { status: 401 }); };
  await s.ui.refresh();
  assert.equal(answer(s), undefined);
  assert.equal(old.disabled, true);
  assert.equal(s.ui.element.hidden, false);
  assert.equal(s.ui.tasks.element.dataset.loading, "false");
  assert.doesNotMatch(s.ui.element.textContent, /使用哪一份资料/);
  s.state.read = () => ({ cards: [] }); await click(button(s.ui, "重试"));
  assert.equal(s.ui.element.hidden, true);
  assert.equal(s.ui.element.dataset.empty, "true");
  assert.equal(s.ui.tasks.element.dataset.empty, "true");
  const board = elements(s.ui.tasks.element);
  assert.equal(board.find(el => el.className === "task-empty").hidden, false);
  assert.equal(board.find(el => el.className === "task-failure").hidden, true);
  assert.equal(s.writes().length, 0);
});

test("a just-created plan can be revealed after a concurrent poll and all queued callers share the next read", async () => {
  const early = deferred(), fresh = deferred(), s = setup();
  let reads = 0;
  s.state.read = () => ++reads === 1 ? early.promise : fresh.promise;
  const first = s.ui.refresh();
  const created = s.ui.refresh().then(() => s.ui.reveal("plan-a"));
  const more = [s.ui.refresh(), s.ui.refresh()];
  early.resolve({ cards: [] });
  await first;
  assert.equal(reads, 2);
  assert.equal(button(s.ui, "批准并派发"), undefined);
  fresh.resolve({ cards: [plan()] });
  assert.equal(await created, true);
  await Promise.all(more);
  assert.equal(reads, 2);
  assert.equal(button(s.ui, "批准并派发").disabled, false);
  assert.equal(s.writes().length, 0);
});

test("an identified session cannot fall back to an anonymous action feed when authorization data disappears", async () => {
  const s = setup();
  s.state.read = () => feed(s);
  await s.ui.refresh();
  const old = button(s.ui, "批准并派发");
  s.state.read = null;
  await s.ui.refresh(); await s.ui.refresh();
  assert.equal(button(s.ui, "批准并派发"), undefined);
  await click(old); assert.equal(s.writes().length, 0);
  s.state.read = () => feed(s); await s.ui.refresh();
  assert.notEqual(button(s.ui, "批准并派发"), old);
  assert.equal(button(s.ui, "批准并派发").disabled, false);
});

test("a successful answer retires only the matching attempt even when a legacy card reuses its question id", async () => {
  const s = setup(textQuestion());
  await s.ui.refresh();
  answer(s).value = "材料二";
  await sendForm(find(s.ui.element, "form")[0]);
  assert.equal(answer(s), undefined);
  s.state.cards = [textQuestion("attempt-b")]; await s.ui.refresh();
  assert.equal(answer(s).value, "");
  assert.equal(s.writes().length, 1);
});
