// A pipe to the in-process ASGI test in tests/test_swarm_v2_browser.py. No network or storage.
import assert from "node:assert/strict";
import { createInterface } from "node:readline";
import { FakeElement, elements, find } from "../tests/js/fake_dom.mjs";
import { createOrchestrationUI } from "../src/personal_agent/channels/web/static/orchestration.js";
import { nativeCardRequest } from "../src/personal_agent/channels/web/static/assistant.js";

const { mode, space, ids, now } = JSON.parse(process.argv[2]);
Date.now = () => now * 1000;
globalThis.fetch = () => assert.fail("offline test");
const replies = createInterface({input: process.stdin});
const pending = new Map();
let requests = 0, creates = 0, serial = 0, firstTask;
replies.on("line", line => {
  const {id, data, lost, status} = JSON.parse(line);
  const {resolve, reject} = pending.get(id);
  pending.delete(id);
  firstTask ??= data?.tasks?.[0]?.id;
  if (lost) reject(new TypeError("Unconfirmed response"));
  else if (status) reject(Object.assign(new Error("Route unavailable"), {status}));
  else resolve(data);
});
function api(path, {method = "GET", body} = {}) {
  if (method === "POST" && path === "/api/v4/routing/tasks") ++creates;
  return new Promise((resolve, reject) => {
    const id = ++requests;
    pending.set(id, {resolve, reject});
    process.stdout.write(JSON.stringify({id, method, path, body}) + "\n");
  });
}

// Extend the project's safe DOM with the form and focus operations used by this editor.
class Control extends FakeElement {
  constructor(tag) {
    super(tag);
    Object.assign(this, {dataset: {}, value: "", checked: false, hidden: false, disabled: false});
    this.classList = {
      add: name => this.classList.toggle(name, true),
      toggle: (name, on) => {
        const names = new Set(this.className.split(/\s+/).filter(Boolean));
        if (on) names.add(name);
        else names.delete(name);
        this.className = [...names].join(" ");
      },
    };
  }
  append(...children) {
    super.append(...children);
    for (const child of this.children) child.parentElement = this;
  }
  replaceChildren(...children) {
    for (const child of this.children) child.parentElement = null;
    this.children = [];
    this.append(...children);
  }
  contains(el) { return el === this || elements(this).includes(el); }
  focus() { document.activeElement = this; }
  closest(tag) { return this.tagName === tag.toUpperCase() ? this : this.parentElement?.closest(tag); }
  querySelectorAll(selector) {
    const forms = find(this, "form");
    if (selector.includes("data-dirty")) return forms.filter(f => f.dataset.dirty || f.dataset.busy);
    return selector === "form" ? forms : [];
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  get elements() {
    const fields = elements(this).filter(el => ["INPUT","SELECT","TEXTAREA","BUTTON"].includes(el.tagName));
    fields.namedItem = name => fields.find(el => el.name === name);
    return fields;
  }
}

const roots = new Map();
const get = id => {
  if (!roots.has(id)) roots.set(id, new Control("div"));
  return roots.get(id);
};
const create = tag => Object.assign(new Control(tag), {ownerDocument: document});
const document = {createElement: create, createElementNS: (_, tag) => create(tag), getElementById: get};
const context = {space, epoch: 0, me: {principal: {id: "owner"}, role: "owner", spaces: [{id: space, kind: "personal"}]}};
const notices = [];
let consent = true;
const ui = createOrchestrationUI({
  api, document, getContext: () => context, confirm: () => consent,
  notice: message => notices.push(message), randomUUID: () => "synthetic-" + (++serial),
});
const current = () => find(get("collaboration-compose-content"), "form")[0];
const field = name => {
  const el = current().elements.namedItem(name);
  assert.ok(el, "Missing field " + name);
  return el;
};
const button = (root, text) => find(root,"button").find(el => el.textContent === text);
const click = async el => {
  assert.ok(el && !el.disabled && !el.hidden, "Action unavailable");
  await el.listeners.get("click")();
};
const edit = (name, value, event = "change") => {
  const el = field(name);
  if (el.tagName === "SELECT") assert.ok(el.children.some(option => option.value === value), name);
  if (typeof value === "boolean") el.checked = value;
  else el.value = value;
  el.listeners.get(event)?.();
};
const submit = form => form.listeners.get("submit")({preventDefault() {}});

async function reuse(detail) {
  const reuseButton = button(detail, "复用阵容");
  const draft = current();
  edit("title", "Unsent", "input");
  consent = false;
  await click(reuseButton);
  assert.ok(current() === draft && field("title").value === "Unsent");
  consent = true;
  await click(reuseButton);
  assert.equal(field("task_kind").value, "swarm");
  assert.equal(field("self_synthesis").checked, mode === "self");
  assert.equal(field("seat_member_1").value, ids[0]);
  assert.equal(field("seat_member_2").value, ids[1], "reuse must pin the original automatic choice");
  if (mode !== "self") assert.equal(field("seat_synthesis").value, ids[2]);
  assert.equal(field("role_member_1").value, "review");
  assert.equal(field("role_member_2").value, "research");
  for (const name of ["title", "prompt", "acceptance"]) assert.equal(field(name).value, "");
  assert.equal(current().dataset.requestId, undefined);
  for (const el of current().elements) assert.doesNotMatch(el.value, /Prior|Previous|Only this/);
  assert.equal(creates, 1);
  if (mode === "unavailable") {
    assert.equal(field("seat_member_2").getAttribute("aria-invalid"), "true");
    assert.ok(field("preview").disabled);
    return;
  }
  edit("title", "Fresh plan", "input");
  edit("prompt", "New sample", "input");
  await submit(current());
  assert.equal(creates, 1, "a fresh preview is mandatory");
  await click(field("preview"));
  await submit(current());
  assert.equal(creates, 2, notices.join(" "));
}

async function run() {
  await ui.loadTasks();
  const kind = mode === "single" ? "single" : mode === "preset" ? "research_synthesis_verify" : "swarm";
  edit("title", "Previous title", "input");
  edit("prompt", mode === "wide" ? "合成样本".repeat(1500) : "Only this sample <script>text</script>", "input");
  edit("acceptance", "Previous criteria", "input");
  edit("task_kind", kind);
  edit("max_cost", "low");
  edit("require_recent", true);
  if (kind === "single") {
    const choices = field("seat_single").children.filter(option => /checker/i.test(option.textContent));
    assert.equal(choices.length, 2);
    for (const choice of choices) assert.ok(choice.textContent.includes(choice.value));
    edit("seat_single", ids[0]);
    edit("role_single", "review");
  } else if (kind === "swarm") {
    assert.notEqual(field("route_member_1").value, field("route_member_2").value);
    await click(field("add_member"));
    assert.ok(field("remove_member_3").getAttribute("aria-label"));
    await click(field("remove_member_3"));
    edit("seat_member_1", ids[0]);
    edit("role_member_1", "review");
    edit("role_member_2", "research");
    edit("seat_member_2", ids[0]);
    assert.ok(field("preview").disabled, "duplicate assignment");
    edit("seat_member_2", "auto");
    if (mode === "wide") {
      for (let i = 3; i <= 5; i++) {
        await click(field("add_member"));
        edit("seat_member_" + i, ids[i - 1]);
      }
      assert.ok(field("add_member").disabled);
    }
    if (mode === "self") edit("self_synthesis", true);
    else edit("seat_synthesis", ids.at(-1));
    for (const id of ["member_1", "member_2"]) {
      assert.ok(field("seat_" + id).getAttribute("aria-label"));
      edit("route_" + id, "Prior brief " + id, "input");
    }
  } else {
    edit("seat_verify", ids[0]);
  }
  await click(field("preview"));
  assert.equal(creates, 0);
  const form = current();
  if (kind === "single") {
    assert.ok(find(form, "h3").some(heading => heading.textContent.includes(ids[0])));
  }
  await submit(form);
  if (mode === "tampered") {
    assert.equal(creates, 0);
    assert.equal(current(), form);
    return;
  }
  assert.equal(creates, 1, notices.join(" "));
  if (mode === "old404" || mode === "old405") {
    assert.ok(current() === form && field("title").value === "Previous title");
    assert.ok(!ui.selectedTaskId && notices.some(message => /刷新|升级|版本/.test(message)));
    return;
  }
  const detail = get("collaboration-detail");
  if (mode === "swarm" || mode === "unverified") {
    assert.equal(current(), form, "lost acknowledgement destroyed the draft");
    await ui.loadTasks(true);
    await ui.openTask(firstTask);
    await click(button(detail, "复用阵容"));
    assert.ok(current() === form && field("title").value === "Previous title");
    await click(button(form, "只查原计划"));
    assert.equal(creates, 1);
  }
  assert.ok(ui.selectedTaskId, notices.join(" "));
  assert.equal(find(detail, "script").length, 0);
  if (mode === "unavailable") return reuse(detail);
  const approval = find(detail,"form").find(f => button(f,"批准并派发"));
  assert.ok(approval && approval.textContent.includes("批准后"), "missing explicit approval or effect");
  assert.ok(detail.textContent.includes(ids[0]), "approval must identify the exact connection");
  if (mode === "self") return reuse(detail);
  if (!["swarm", "failed", "cards"].includes(mode)) return;
  await submit(approval);
  await ui.loadTasks(true);
  assert.ok(detail.textContent.includes("Checker") && detail.textContent.includes("Research"));
  const seats = find(detail, "button").filter(el => el.dataset.stepId);
  assert.deepEqual(seats.map(el => el.dataset.stepId), ["member_1", "member_2", "synthesis"]);
  if (mode === "cards") {
    const feed = async () => (await api("/api/assistant/cards")).cards.filter(c => c.kind === "agent_result");
    const cards = await feed();
    assert.equal(cards.length, 2);
    const passed = cards.find(c => c.data.step.id === "member_1");
    const failed = cards.find(c => c.data.step.id === "member_2");
    assert.deepEqual(failed.actions.map(a => a.id), ["reject"]);
    assert.throws(() => nativeCardRequest({...failed, actions: passed.actions}, "accept"));
    const request = nativeCardRequest(passed, "accept");
    assert.equal(request.json.attempt_id, passed.data.attempt.id);
    await api(request.path, {method: request.method, body: request.json});
    const remaining = await feed();
    assert.deepEqual(remaining.map(c => c.id), [failed.id]);
    assert.equal(nativeCardRequest(remaining[0], "reject", {reason: "Review"}).json.attempt_id, failed.data.attempt.id);
    return;
  }
  if (mode === "failed") {
    assert.match(detail.textContent, /等待处理失败结果/);
    assert.match(detail.textContent, /已暂停领取新任务/);
    assert.ok(!button(detail, "验收通过"));
    const rejectForm = find(detail, "form").find(f => button(f, "确认不通过"));
    assert.ok(rejectForm && rejectForm.textContent.includes("任务会就此结束"));
    await click(seats[0]);
    assert.ok(document.activeElement?.parentElement?.textContent.includes("Review failed"));
    rejectForm.elements.namedItem("reason").value = "Missing proof";
    await submit(rejectForm);
    assert.ok(!button(detail, "验收通过") && !button(detail, "确认不通过"));
    return;
  }
  await click(seats[1]);
  assert.ok(document.activeElement?.parentElement?.textContent.includes("Prior result member_2"));
  await reuse(detail);
}

try { await run(); }
finally { replies.close(); }
