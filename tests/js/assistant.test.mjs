import assert from "node:assert/strict";
import { test } from "node:test";
import { deliveryTask, reviewCard, statusCard, swarmTask } from "./delivery-fixtures.mjs";
import { FakeElement, FakeText, elements, find, toHtml } from "./fake_dom.mjs";
import { createAssistantCards, createAssistantWelcome, createChatAssignments, greeting, nativeCardRequest, workspaceRequest } from "../../src/personal_agent/channels/web/static/assistant.js";

class Element extends FakeElement {
  constructor(tag) { super(tag); this.value = ""; this.disabled = false; this.checked = false; this.hidden = false; this.dataset = {}; }
  append(...kids) {
    for (const kid of kids) if (kid?.parentElement) kid.remove();
    super.append(...kids); for (const child of this.children) child.parentElement = this;
  }
  replaceChildren(...kids) { for (const child of [...this.children]) { if (child.remove) child.remove(); else child.parentElement = null; } this.children = []; this.append(...kids); }
  prepend(...kids) { for (const kid of kids) kid.remove?.(); this.children.unshift(...kids); for (const kid of kids) kid.parentElement = this; }
  insertBefore(child, reference) { child.remove?.(); const at = this.children.indexOf(reference); this.children.splice(at < 0 ? this.children.length : at, 0, child); child.parentElement = this; }
  remove() {
    if (this.ownerDocument?.activeElement && (this === this.ownerDocument.activeElement || elements(this).includes(this.ownerDocument.activeElement))) this.ownerDocument.activeElement = null;
    if (this.parentElement) { this.parentElement.children = this.parentElement.children.filter(child => child !== this); this.parentElement = null; }
  }
  focus() { if (this.ownerDocument) this.ownerDocument.activeElement = this; }
  contains(other) { return other === this || elements(this).includes(other); }
  dispatchEvent(event) { this.listeners.get(event.type)?.(event); }
  querySelector(selector) {
    if (selector === ".or-suggestions button") {
      const group = elements(this).find(item => item.className === "or-suggestions");
      return group && find(group, "button")[0];
    }
    return this.querySelectorAll(selector)[0] || null;
  }
  querySelectorAll(selector) {
    if (selector.includes("data-dirty")) return find(this, "form").filter(item => item.dataset.dirty === "1" || item.dataset.busy === "1");
    return selector === "form" ? find(this, "form") : [];
  }
  closest(selector) {
    for (let node = this; node; node = node.parentElement) {
      if (node.tagName === selector.toUpperCase() || (selector.includes("[hidden]") && node.hidden) || (selector.includes("[inert]") && node.inert)) return node;
    }
    return null;
  }
  get classList() {
    const names = () => this.className.split(" ").filter(Boolean);
    return {
      add: name => { if (!names().includes(name)) this.className = [...names(), name].join(" "); },
      toggle: (name, show) => show ? this.classList.add(name) : this.classList.remove(name),
      remove: name => { this.className = names().filter(item => item !== name).join(" "); },
      contains: name => names().includes(name),
    };
  }
  showModal() { this.open = true; }
  close() { if (!this.open) return; this.open = false; this.listeners.get("close")?.(); }
  reportValidity() { return true; }
  get elements() { const controls = elements(this).filter(item => ["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(item.tagName)); controls.namedItem = name => controls.find(item => item.name === name); return controls; }
}
const documentFixture = () => {
  const doc = { hidden: false, activeElement: null };
  doc.createElement = tag => {
    const element = new Element(tag); element.ownerDocument = doc;
    // As in a browser, a textarea's type cannot be assigned; in a module that throws.
    // 和浏览器里一样，textarea 的 type 不能赋值；在模块里这会抛出异常。
    if (tag === "textarea") Object.defineProperty(element, "type", { get: () => "textarea" });
    return element;
  };
  doc.createElementNS = (_namespace, tag) => doc.createElement(tag);
  // Results are set as Markdown, which builds text nodes and fragments.
  // 结果用 Markdown 排版，它构建文本节点和片段。
  doc.createTextNode = text => new FakeText(text);
  doc.createDocumentFragment = () => new FakeElement("#fragment", 11);
  doc.body = doc.createElement("body"); return doc;
};
const button = (root, label) => find(root, "button").find(item => item.textContent === label);
const click = async control => { assert.ok(control, "button exists"); return control.listeners.get("click")?.({ preventDefault() {} }); };
const submit = async form => form.listeners.get("submit")({ preventDefault() {} });
const field = (root, name) => elements(root).find(item => item.name === name);
const clone = value => JSON.parse(JSON.stringify(value));
const task = () => ({ id: "task-a", title: "整理研究", revision: 3, plan_hash: "f".repeat(64), state: "planned", visibility: "private", steps: [{ id: "s1", agent_id: "agent-a", agent_name: "研究助手", agent_kind: "grok", shared_environment: true, prompt: "只使用这些资料", acceptance: "注明出处", depends_on: [], state: "planned" }] });
const planCard = () => ({ id: "plan-a", kind: "agent_plan", title: "整理研究", status: "planned", data: { task: task() }, actions: [{ id: "approve" }, { id: "cancel" }] });
const proposal = (action = "create_space", draft = { name: "读书项目" }, target = "") => ({ id: "ac_example", kind: "workspace_action", title: "核对这项操作", status: "proposed", data: { action, target_id: target, draft }, actions: [{ id: "open" }] });
const agents = [{ id: "agent-a", name: "研究助手", kind: "grok", state: "active", owner_id: "alice", allowed_actor_ids: [], shared_environment: true, wake_mode: "manual", secret_env: {} }, { id: "agent-b", name: "整理助手", kind: "muse", state: "active", owner_id: "alice", shared_environment: true, wake_mode: "manual" }];
const connectionFixture = () => ({ agent_id: "agent-a", mcp_url: "https://example.invalid/mcp?space=current", openapi_url: "https://example.invalid/worker/openapi.json?space=current", openapi_download_path: "/api/v4/agents/agent-a/openapi.json", bridge_url: "https://example.invalid/api/v4/bridge.py", instructions: "<script>not executable</script> Claim first; report a result." });

function setup({ cards = [], respond, admin = false, role = "owner", now, taskHref, language, onReuseSwarm, onAccount } = {}) {
  const document = documentFixture(), state = { cards: clone(cards) }, calls = [], notices = [], prompts = [], downloads = [], setupDownloads = [], contextChanges = [], changes = [], shown = [];
  if (language) document.defaultView = { navigator: { language } };
  const api = async (path, options = {}) => {
    const call = { path, method: options.method || "GET", json: options.json }; calls.push(call);
    const override = respond?.(path, options, state); if (override !== undefined) return await override;
    if (path === "/api/assistant/cards") return { space_id: "space-a", cards: clone(state.cards) };
    if (path === "/api/v3/me") return { principal: { id: "alice", display_name: "我的账号", is_admin: admin }, role, space_id: "space-a", spaces: [{ id: "space-a", name: "个人空间", kind: "personal" }] };
    if (path === "/api/v3/members") return { members: [{ principal_id: "alice", display_name: "我", role: "owner" }, { principal_id: "bob", display_name: "合作者", role: "member" }] };
    if (path === "/api/v4/agents") return options.method ? { agent: agents[0], worker_token: "one-display-token" } : { agents };
    if (path === "/api/v4/agents/agent-a") return { agent: agents[0] };
    if (path === "/api/v3/devices") return { devices: [{ id: 12, label: "我的手机" }] };
    if (path === "/api/v3/nodes") return { nodes: [{ id: "node-a", label: "我的电脑" }] };
    if (path === "/api/v3/channel-bindings") return { bindings: [{ channel: "test", account_id: "account", sender_id: "sender" }] };
    if (path.endsWith("/begin")) {
      const record = state.cards.find(item => path.includes(item.id));
      if (record.status !== "proposed") throw Object.assign(new Error("already begun"), { status: 409 });
      record.status = "executing"; record.actions = [];
      return { execution_id: "execution-a", action: record.data.action, target_id: record.data.target_id, payload: options.json.payload, routing: record.data.action === "confirm_wake_stopped" ? { wake_id: record.data.draft.wake_id } : {} };
    }
    if (path.endsWith("/complete")) { state.cards = state.cards.filter(item => !path.includes(item.id)); return { ok: true }; }
    return { ok: true };
  };
  const ui = createAssistantCards({ document, api, onReuseSwarm, onAccount, onNotice: (...args) => notices.push(args), onPrompt: prompt => prompts.push(prompt), onContextChanged: change => contextChanges.push(change), onChange: (...args) => changes.push(args), onShow: view => shown.push(view), downloadArtifact: (...args) => downloads.push(args), downloadConnection: (...args) => setupDownloads.push(args), pollMs: 0, ...(now ? { now } : {}), ...(taskHref ? { taskHref } : {}) });
  document.body.append(ui.element);
  return { ui, document, state, calls, notices, prompts, downloads, setupDownloads, contextChanges, changes, shown };
}

test("welcome shortcuts prepare messages without sending or creating work", async () => {
  const document = documentFixture(), prompts = [];
  const welcome = createAssistantWelcome({ document, onPrompt: value => prompts.push(value) });
  await click(find(welcome, "button")[0]);
  assert.deepEqual(prompts, ["帮我看看现在有哪些需要我处理的事情。"]);
  assert.equal(find(welcome, "button").length, 4);
});

test("the welcome greets by the hour it is opened and never invents one", () => {
  const at = hour => createAssistantWelcome({ document: documentFixture(), onPrompt() {}, now: () => ({ getHours: () => hour }) });
  const eyebrow = welcome => find(welcome, "p").find(item => item.className === "assistant-eyebrow").textContent;
  assert.deepEqual([0, 4, 5, 10, 11, 12, 13, 17, 18, 23].map(hour => eyebrow(at(hour))),
    ["夜深了", "夜深了", "早上好", "早上好", "中午好", "中午好", "下午好", "下午好", "晚上好", "晚上好"]);
  for (const odd of [-1, 24, 7.5, NaN, undefined, "9"]) assert.equal(greeting(odd), "你好");
});

test("native decisions keep the reviewed revision, hash, attempt and cross-space review route", () => {
  const card = planCard();
  assert.deepEqual(nativeCardRequest(card, "approve"), { path: "/api/v4/tasks/task-a/approve", method: "POST", json: { revision: 3, plan_hash: "f".repeat(64) } });
  const review = { kind: "execution_approval", status: "awaiting_approval", actions: [{ id: "approve" }], data: { space_id: "another-private-space", job_id: "job-a", plan_hash: "job-hash", url: "https://evil.invalid" } };
  assert.deepEqual(nativeCardRequest(review, "approve"), { path: "/api/v3/review-jobs", method: "POST", json: { space_id: "another-private-space", job_id: "job-a", plan_hash: "job-hash", allowed: true } });
  const result = { ...card, kind: "agent_result", status: "result_reported", actions: [{ id: "reject" }], data: { task: task(), step: { id: "s1" }, attempt: { id: "attempt-a" } } };
  assert.deepEqual(nativeCardRequest(result, "reject", { reason: " 缺少出处 " }).json, { step_id: "s1", attempt_id: "attempt-a", revision: 3, plan_hash: "f".repeat(64), reason: "缺少出处" });
  assert.throws(() => nativeCardRequest(result, "accept"), /变化/);
  assert.throws(() => nativeCardRequest({ ...card, status: "completed" }, "approve"), /变化/);
  assert.throws(() => nativeCardRequest({ ...card, status: "revoked" }, "approve"), /变化/);
});

test("a delivered result carries its reason box, and one card never takes the whole inbox down", async () => {
  const card = { ...planCard(), id: "result-a", kind: "agent_result", status: "result_reported", actions: [{ id: "accept" }, { id: "reject" }], data: { task: task(), step: { id: "s1", acceptance: "每条都有出处" }, attempt: { id: "attempt-a", result: { text: "摘要写好了。" } } } };
  const s = setup({ cards: [card, planCard()] }); await s.ui.refresh();
  assert.ok(field(s.ui.element, "reason"), "the form for turning a result down is there");
  assert.ok(button(s.ui.element, "验收通过"));
  assert.ok(button(s.ui.element, "批准并派发"), "the other card is still shown");
  assert.doesNotMatch(toHtml(s.ui.element), /暂时无法更新/);
});

test("fixed workspace routes cover all 24 actions without interpreting model URLs", () => {
  const paths = new Map([
    ["create_space", "/api/v3/spaces"], ["invite_member", "/api/v3/invites"], ["change_member", "/api/v3/members"],
    ["pair_device", "/api/v3/devices/pair"], ["revoke_device", "/api/v3/devices/target/revoke"], ["create_recovery_code", "/api/v3/recovery-code"],
    ["bind_channel", "/api/v3/channel-binding"], ["revoke_channel", "/api/v3/channel-bindings/revoke"], ["invite_node", "/api/v3/node-invites"],
    ["accept_project_invite", "/api/v3/enroll"],
    ["revoke_node", "/api/v3/nodes/target/revoke"], ["write_knowledge", "/api/v3/knowledge"], ["create_execution_task", "/api/v3/tasks"],
    ["revise_execution_task", "/api/v3/tasks/target/revise"], ["add_execution_step", "/api/v3/tasks/target/steps"], ["cancel_execution_task", "/api/v3/tasks/target/cancel"],
    ["create_agent", "/api/v4/agents"], ["edit_agent", "/api/v4/agents/target"], ["rotate_agent_token", "/api/v4/agents/target/token"], ["revoke_agent", "/api/v4/agents/target/revoke"],
    ["create_agent_task", "/api/v4/tasks"], ["cancel_agent_task", "/api/v4/tasks/target/cancel"], ["confirm_agent_stopped", "/api/v4/tasks/target/stopped"],
    ["confirm_wake_stopped", "/api/v4/tasks/target/wakes/frozen-wake/stopped"],
  ]);
  assert.equal(paths.size, 24);
  for (const [action, path] of paths) assert.equal(workspaceRequest(action, "target", { note: "checked" }, { wake_id: "frozen-wake" }).path, path);
  assert.equal(workspaceRequest("edit_agent", "a", {}).method, "PATCH");
  for (const action of ["https://evil.invalid", "constructor", "__proto__", "fetch"]) assert.throws(() => workspaceRequest(action, "target", {}), /暂不支持/);
});

test("concurrent clicks on a plan send one mutation", async () => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  const s = setup({ cards: [planCard()], respond: path => path.endsWith("/approve") ? pending : undefined });
  await s.ui.refresh(); const approve = button(s.ui.element, "批准并派发");
  const first = click(approve); await click(approve);
  assert.equal(s.calls.filter(item => item.path.endsWith("/approve")).length, 1);
  release({ ok: true }); await first;
  assert.equal(button(s.ui.element, "批准并派发"), undefined);
});

test("a stale or removed card cannot submit, including a retained old click handler", async () => {
  const s = setup({ cards: [planCard()] }); await s.ui.refresh();
  const old = button(s.ui.element, "批准并派发");
  s.state.cards[0].data.task.revision = 4; s.state.cards[0].data.task.plan_hash = "e".repeat(64); await s.ui.refresh();
  await click(old); assert.equal(s.calls.filter(item => item.method === "POST").length, 0);
  const newer = button(s.ui.element, "批准并派发");
  s.state.cards = []; await s.ui.refresh(); await click(newer);
  assert.equal(s.calls.filter(item => item.method === "POST").length, 0);
});

test("read-only and unknown cards never gain invented action buttons; remote text stays text", async () => {
  const card = planCard(); card.actions = []; card.title = "<img src=x onerror=alert(1)>"; card.data.task.steps[0].prompt = "<script>run()</script>";
  const s = setup({ cards: [card, { id: "alien", kind: "arbitrary", title: "Other", actions: [{ id: "open", url: "https://evil.invalid" }] }], role: "viewer" });
  await s.ui.refresh(); assert.equal(find(s.ui.element, "button").length, 1);
  assert.match(toHtml(s.ui.element), /&lt;script&gt;run\(\)&lt;\/script&gt;/);
  assert.equal(find(s.ui.element, "img").length, 0);
});

test("question inputs survive unchanged polling and answers use each API's revision contract", async () => {
  for (const kind of ["execution_question", "agent_question"]) {
    const card = { id: "q-a", kind, title: "需要补充", status: "waiting_input", data: { task: task(), question: { id: "question-a", question: "哪种格式？", text: "哪种格式？" }, revision: 3 }, actions: [{ id: "answer" }] };
    const s = setup({ cards: [card] }); await s.ui.refresh();
    const answer = field(s.ui.element, "answer"); answer.value = " 使用 Markdown "; answer.focus(); await s.ui.refresh();
    assert.equal(field(s.ui.element, "answer"), answer); assert.equal(s.document.activeElement, answer);
    s.state.cards[0].data.task.steps[0].progress_text = "其他步骤仍在执行"; await s.ui.refresh();
    assert.equal(field(s.ui.element, "answer"), answer); assert.equal(s.document.activeElement, answer);
    await submit(find(s.ui.element, "form")[0]);
    const request = s.calls.find(item => item.path.endsWith("/answer"));
    assert.deepEqual(request.json, kind === "execution_question" ? { answer: "使用 Markdown", expected_revision: 3 } : { answer: "使用 Markdown" });
    assert.equal(request.path, `/api/${kind === "execution_question" ? "v3" : "v4"}/tasks/task-a/questions/question-a/answer`);
  }
});

test("workspace submit begins once and executes only the server-frozen action payload", async () => {
  const s = setup({ cards: [proposal()], respond: (path, options) => path.endsWith("/begin") ? { execution_id: "frozen", action: "create_space", target_id: "", payload: { name: "规范后的项目名" } } : undefined });
  await s.ui.refresh(); await click(button(s.ui.element, "填写"));
  field(s.ui.element, "name").value = "用户核对的名称";
  await submit(find(s.ui.element, "form")[0]);
  assert.deepEqual(s.calls.filter(item => item.method === "POST").map(item => [item.path, item.json]), [
    ["/api/assistant/cards/ac_example/begin", { payload: { name: "用户核对的名称" } }],
    ["/api/v3/spaces", { name: "规范后的项目名" }],
    ["/api/assistant/cards/ac_example/complete", { execution_id: "frozen", outcome: "succeeded" }],
  ]);
  assert.equal(s.prompts.length, 0);
});

test("an unknown response never retries an operation, including after a new page reads persisted state", async () => {
  const s = setup({ cards: [proposal()], respond: path => path === "/api/v3/spaces" ? Promise.reject(Object.assign(new Error("connection lost"), { status: 0 })) : path.endsWith("/complete") ? { ok: true } : undefined });
  await s.ui.refresh(); await click(button(s.ui.element, "填写")); const form = find(s.ui.element, "form")[0]; await submit(form); await submit(form);
  assert.equal(s.calls.filter(item => item.path === "/api/v3/spaces").length, 1);
  assert.deepEqual(s.calls.find(item => item.path.endsWith("/complete")).json, { execution_id: "execution-a", outcome: "uncertain" });
  await s.ui.refresh(); assert.equal(button(s.ui.element, "填写"), undefined);
  const resumed = setup({ cards: s.state.cards }); await resumed.ui.refresh(); assert.equal(button(resumed.ui.element, "填写"), undefined);
  assert.match(resumed.ui.element.textContent, /结果还没确认/);
});

test("a lost begin response does not call the native endpoint or allow another begin", async () => {
  const s = setup({ cards: [proposal()], respond: (path, options, state) => {
    if (path.endsWith("/begin")) { state.cards[0].status = "executing"; state.cards[0].actions = []; return Promise.reject(Object.assign(new Error("lost response"), { status: 0 })); }
  } });
  await s.ui.refresh(); await click(button(s.ui.element, "填写")); const form = find(s.ui.element, "form")[0]; await submit(form); await submit(form); await s.ui.refresh();
  assert.equal(s.calls.filter(item => item.path.endsWith("/begin")).length, 1);
  assert.equal(s.calls.filter(item => item.path === "/api/v3/spaces").length, 0);
  assert.equal(button(s.ui.element, "填写"), undefined);
});

test("credentials only appear in the dedicated dialog and complete never contains the secret", async () => {
  const s = setup({ cards: [proposal("create_recovery_code", {})], respond: path => path === "/api/v3/recovery-code" ? { code: "single-display-recovery" } : undefined });
  await s.ui.refresh(); await click(button(s.ui.element, "填写"));
  await submit(find(s.ui.element, "form")[0]);
  const dialog = find(s.document.body, "dialog")[0], value = find(dialog, "textarea")[0];
  assert.equal(value.value, "single-display-recovery"); assert.doesNotMatch(s.ui.element.textContent, /single-display-recovery/);
  assert.doesNotMatch(JSON.stringify(s.calls), /single-display-recovery/); assert.equal(s.prompts.length, 0);
  await click(button(dialog, "已保存，关闭")); assert.equal(value.value, ""); assert.equal(find(s.document.body, "dialog").length, 0);
});

test("existing-account invite codes reach only enrollment, never begin, complete, prompts or storage", async () => {
  const code = "invitation_code_for_my_account";
  const s = setup({ cards: [proposal("accept_project_invite", { code: "model_must_not_prefill" })] });
  await s.ui.refresh(); await click(button(s.ui.element, "填写"));
  const control = field(s.ui.element, "invite_code"); assert.equal(control.value, ""); assert.equal(control.type, "password");
  control.value = `https://example.invalid/workspace#invite=${code}`;
  await submit(find(s.ui.element, "form")[0]);
  assert.equal(control.value, "");
  assert.deepEqual(s.calls.find(item => item.path.endsWith("/begin")).json, { payload: {} });
  assert.deepEqual(s.calls.find(item => item.path === "/api/v3/enroll").json, { code, display_name: "我的账号", require_existing_session: true });
  assert.deepEqual(s.calls.find(item => item.path.endsWith("/complete")).json, { execution_id: "execution-a", outcome: "succeeded" });
  assert.equal(s.prompts.length, 0);
  assert.doesNotMatch(JSON.stringify(s.calls.filter(item => item.path !== "/api/v3/enroll")), /invitation_code_for_my_account/);
});

const PROJECT_JOINED = { id: "space-p", name: "产品研究", kind: "project" };
const enrolled = (extra = {}) => ({ ok: true, recovery_code: null, created: false, joined: true, role: "member", space: PROJECT_JOINED, ...extra });

test("taking an invitation through the assistant says which project it joined and goes on into it", async () => {
  const s = setup({ cards: [proposal("accept_project_invite", {})], respond: path => path === "/api/v3/enroll" ? enrolled() : undefined });
  await s.ui.refresh(); await click(button(s.ui.element, "填写"));
  field(s.ui.element, "invite_code").value = "invitation_code_for_my_account";
  await submit(find(s.ui.element, "form")[0]);
  assert.deepEqual(s.contextChanges, [{ joinedSpace: PROJECT_JOINED, role: "member", joined: true }]);
  assert.deepEqual(s.notices.map(([text]) => text), ["已加入「产品研究」。"]);
});

test("an invitation to a project the person is already in says so, and still takes them there", async () => {
  const s = setup({ cards: [proposal("accept_project_invite", {})], respond: path => path === "/api/v3/enroll" ? enrolled({ joined: false, role: "owner" }) : undefined });
  await s.ui.refresh(); await click(button(s.ui.element, "填写"));
  field(s.ui.element, "invite_code").value = "invitation_code_for_my_account";
  await submit(find(s.ui.element, "form")[0]);
  assert.deepEqual(s.contextChanges, [{ joinedSpace: PROJECT_JOINED, role: "owner", joined: false }]);
  assert.deepEqual(s.notices.map(([text]) => text), ["你已经在「产品研究」里了。"]);
});

test("other actions still report only that they are done and do not move the page", async () => {
  const s = setup({ cards: [proposal("create_space", { name: "读书项目" })], respond: path => path === "/api/v3/spaces" ? { space: PROJECT_JOINED } : undefined });
  await s.ui.refresh(); await click(button(s.ui.element, "填写"));
  await submit(find(s.ui.element, "form")[0]);
  assert.deepEqual(s.contextChanges, [undefined]);
  assert.deepEqual(s.notices.map(([text]) => text), ["操作已完成。"]);
});

test("the node invitation form names a personal space 个人空间 whatever it is stored as", async () => {
  const s = setup({ cards: [proposal("invite_node", { label: "我的电脑" })], respond: path => path === "/api/v3/me" ? { principal: { id: "alice", display_name: "我", is_admin: false }, role: "owner", space_id: "space-a", spaces: [{ id: "space-a", name: "Personal", kind: "personal" }, PROJECT_JOINED] } : undefined });
  await s.ui.refresh(); await click(button(s.ui.element, "填写"));
  const labels = find(s.ui.element, "label").map(item => item.textContent);
  assert.ok(labels.includes("个人空间")); assert.ok(labels.includes("产品研究")); assert.ok(!labels.includes("Personal"));
});

test("revoked or destroyed invite cards clear unsubmitted private input", async () => {
  for (const destroy of [false, true]) {
    const s = setup({ cards: [proposal("accept_project_invite", {})] }); await s.ui.refresh(); await click(button(s.ui.element, "填写"));
    const control = field(s.ui.element, "invite_code"); control.value = "private_invitation_code";
    if (destroy) s.ui.destroy(); else { s.state.cards = []; await s.ui.refresh(); }
    assert.equal(control.value, ""); assert.equal(s.calls.filter(item => item.method === "POST").length, 0);
  }
});

test("destroying the session clears credentials and ignores late private responses", async () => {
  let resolve; const deferred = new Promise(done => { resolve = done; });
  const s = setup({ respond: path => path === "/api/assistant/cards" ? deferred : undefined });
  const pending = s.ui.refresh(); s.ui.destroy(); resolve({ cards: [planCard()] }); await pending;
  assert.equal(find(s.ui.element, "article").length, 0);
  const t = setup({ cards: [proposal("pair_device", { label: "我的手机" })], respond: path => path === "/api/v3/devices/pair" ? { code: "device-code" } : undefined });
  await t.ui.refresh(); await click(button(t.ui.element, "填写")); await submit(find(t.ui.element, "form")[0]);
  const secret = find(t.document.body, "dialog")[0], value = find(secret, "textarea")[0]; t.ui.destroy(); assert.equal(value.value, ""); assert.equal(find(t.document.body, "dialog").length, 0);
});

test("stop confirmations ignore model proof text and wake routing uses the immutable returned reference", async () => {
  const card = proposal("confirm_wake_stopped", { wake_id: "wake-fixed", note: "model claims stopped" }, "task-a");
  const s = setup({ cards: [card] }); await s.ui.refresh(); await click(button(s.ui.element, "填写"));
  assert.equal(field(s.ui.element, "note"), undefined);
  await submit(find(s.ui.element, "form")[0]);
  assert.deepEqual(s.calls.find(item => item.path.endsWith("/begin")).json, { payload: { note: "已确认停止" } });
  assert.deepEqual(s.calls.find(item => item.path.endsWith("/stopped")), { path: "/api/v4/tasks/task-a/wakes/wake-fixed/stopped", method: "POST", json: { note: "已确认停止" } });
});

test("member updates use the strict DTO without the legacy extra action field", async () => {
  for (const revoke of [false, true]) {
    const s = setup({ cards: [proposal("change_member", { role: "viewer", revoke }, "bob")] }); await s.ui.refresh(); await click(button(s.ui.element, "填写")); await submit(find(s.ui.element, "form")[0]);
    assert.deepEqual(s.calls.find(item => item.path.endsWith("/begin")).json.payload, revoke ? { principal_id: "bob", revoke: true } : { principal_id: "bob", role: "viewer" });
  }
});

test("leaving the current project stops scoped reads before navigation; self-demotion skips forbidden completion", async () => {
  for (const revoke of [true, false]) {
    const s = setup({ cards: [proposal("change_member", { role: "viewer", revoke }, "alice")] });
    await s.ui.refresh(); await click(button(s.ui.element, "填写"));
    await submit(find(s.ui.element, "form")[0]);
    const actionAt = s.calls.findIndex(item => item.path === "/api/v3/members" && item.method === "POST");
    assert.ok(actionAt > 0); assert.equal(s.calls.some(item => item.path.endsWith("/complete")), false);
    assert.deepEqual(s.contextChanges, [revoke ? { leftSpace: true } : { roleChanged: true }]);
    if (revoke) { await s.ui.refresh(); assert.equal(s.calls.length, actionAt + 1); }
  }
});

test("agent connection forms ignore model secret references and validate only user-entered names", async () => {
  const card = proposal("create_agent", { name: "我的 Grok", kind: "grok", wake_mode: "grok_routine", secret_env: { webhook_url: "MODEL_SUPPLIED", webhook_key: "MODEL_KEY" } });
  const s = setup({ cards: [card], admin: true }); await s.ui.refresh(); await click(button(s.ui.element, "填写"));
  assert.equal(field(s.ui.element, "webhook_url_env").value, "");
  field(s.ui.element, "webhook_url_env").value = "https://example.invalid/private"; field(s.ui.element, "webhook_key_env").value = "GROK_KEY";
  const form = find(s.ui.element, "form")[0]; await submit(form); assert.equal(s.calls.filter(item => item.path.endsWith("/begin")).length, 0);
  field(s.ui.element, "webhook_url_env").value = "GROK_URL"; await submit(form);
  assert.deepEqual(s.calls.find(item => item.path.endsWith("/begin")).json.payload.secret_env, { webhook_url: "GROK_URL", webhook_key: "GROK_KEY" });
  assert.equal(s.prompts.length, 0);
});

test("new and rotated credentials include setup guidance and two fixed download choices only in the safe dialog", async () => {
  for (const action of ["create_agent", "rotate_agent_token"]) {
    const s = setup({ cards: [proposal(action, action === "create_agent" ? { name: "研究助手", kind: "grok" } : {}, action === "create_agent" ? "" : "agent-a")], respond: (path, options) => {
      if ((path === "/api/v4/agents" || path === "/api/v4/agents/agent-a/token") && options.method === "POST") return { agent: agents[0], worker_token: "private-setup-token", connection: connectionFixture() };
    } });
    await s.ui.refresh(); await click(button(s.ui.element, "填写"));
    await submit(find(s.ui.element, "form")[0]);
    const dialog = find(s.document.body, "dialog")[0];
    assert.ok(dialog); assert.match(dialog.textContent, /接入指引与文件/);
    assert.ok(find(dialog, "textarea").some(control => control.value === connectionFixture().mcp_url));
    assert.ok(find(dialog, "textarea").some(control => control.value === connectionFixture().openapi_url));
    assert.ok(find(dialog, "textarea").some(control => control.value === connectionFixture().bridge_url));
    assert.match(toHtml(dialog), /&lt;script&gt;not executable&lt;\/script&gt;/); assert.equal(find(dialog, "script").length, 0);
    assert.equal(find(dialog, "a").length, 0);
    const openapi = button(dialog, "下载 OpenAPI 定义"), bridge = button(dialog, "下载 Python Bridge");
    await click(openapi); await click(bridge);
    assert.deepEqual(s.setupDownloads, [["agent-a", "openapi"], ["agent-a", "bridge"]]);
    assert.doesNotMatch(JSON.stringify(s.calls), /private-setup-token/); assert.equal(s.prompts.length, 0);
    const addresses = find(dialog, "textarea"); await click(button(dialog, "已保存，关闭"));
    assert.ok(addresses.every(control => control.value === ""));
    await click(bridge); assert.equal(s.setupDownloads.length, 2);
  }
});

test("editing an existing connection reads its real guide without creating or rotating a credential", async () => {
  const s = setup({ cards: [proposal("edit_agent", { name: "研究助手", connection: { openapi_url: "https://model.invalid/unsafe" } }, "agent-a")], respond: path => path === "/api/v4/agents/agent-a" ? { agent: agents[0], connection: connectionFixture() } : undefined });
  await s.ui.refresh(); await click(button(s.ui.element, "填写"));
  const guide = find(s.ui.element, "details").find(item => find(item, "summary")[0]?.textContent === "接入指引与文件");
  assert.ok(guide); assert.equal(Boolean(guide.open), false);
  assert.ok(find(guide, "textarea").some(control => control.value === connectionFixture().openapi_url));
  assert.equal(find(guide, "textarea").some(control => control.value.includes("model.invalid")), false);
  await click(button(guide, "下载 OpenAPI 定义")); await click(button(guide, "下载 Python Bridge"));
  assert.deepEqual(s.setupDownloads, [["agent-a", "openapi"], ["agent-a", "bridge"]]);
  assert.equal(s.calls.some(call => call.method !== "GET"), false);
  assert.equal(s.prompts.length, 0); assert.equal(find(s.document.body, "dialog").length, 0);
});

test("setup links remain text and unrecognized download paths never become a request", async () => {
  const connection = { ...connectionFixture(), openapi_download_path: "https://outside.invalid/export", bridge_url: "javascript:alert(1)" };
  const s = setup({ cards: [proposal("edit_agent", {}, "agent-a")], respond: path => path === "/api/v4/agents/agent-a" ? { agent: agents[0], connection } : undefined });
  await s.ui.refresh(); await click(button(s.ui.element, "填写"));
  assert.equal(button(s.ui.element, "下载 OpenAPI 定义"), undefined);
  assert.equal(find(s.ui.element, "a").length, 0);
  const bridge = button(s.ui.element, "下载 Python Bridge"); await click(bridge);
  assert.deepEqual(s.setupDownloads, [["agent-a", "bridge"]]);
  assert.equal(s.calls.some(call => /outside.invalid|javascript:/.test(call.path)), false);
  s.state.cards = []; await s.ui.refresh(); await click(bridge); assert.equal(s.setupDownloads.length, 1);
});

test("task forms preserve forward dependencies and never treat creation as approval", async () => {
  const s = setup({ cards: [proposal("create_agent_task", { title: "两步计划", steps: [{ id: "summary", agent_id: "agent-b", prompt: "汇总", acceptance: "有出处", depends_on: ["research"], required: true }, { id: "research", agent_id: "agent-a", prompt: "研究", acceptance: "有来源", depends_on: [], required: true }] })] });
  await s.ui.refresh(); await click(button(s.ui.element, "填写")); await submit(find(s.ui.element, "form")[0]);
  const body = s.calls.find(item => item.path === "/api/v4/tasks").json;
  assert.deepEqual(body.steps.map(step => step.depends_on), [["research"], []]); assert.equal(body.client_request_id, "assistant:ac_example");
  assert.equal(s.calls.filter(item => item.path.endsWith("/approve")).length, 0);
});

test("a plan may leave the expected result empty: nothing is required, shown or invented for it", async () => {
  const bare = planCard(); bare.data.task.steps[0].acceptance = "";
  const s = setup({ cards: [bare] }); await s.ui.refresh();
  assert.ok(button(s.ui.element, "批准并派发"));
  assert.doesNotMatch(toHtml(s.ui.element), /预期|验收标准/);
  const form = setup({ cards: [proposal("create_agent_task", { title: "查一下", steps: [{ id: "only", agent_id: "agent-a", prompt: "查一下构建为什么慢", acceptance: "", depends_on: [], required: true }] })] });
  await form.ui.refresh(); await click(button(form.ui.element, "填写"));
  assert.equal(field(form.ui.element, "acceptance_0").required, false, "the box is optional");
  await submit(find(form.ui.element, "form")[0]);
  const body = form.calls.find(item => item.path === "/api/v4/tasks").json;
  assert.equal(body.steps[0].acceptance, "");
  const done = { id: "result-b", kind: "agent_result", title: "查一下", status: "result_reported", actions: [{ id: "accept" }, { id: "reject" }], data: { task: task(), step: { id: "s1" }, attempt: { id: "attempt-a", result: { outcome: "succeeded", text: "是缓存没命中。" } } } };
  const r = setup({ cards: [done] }); await r.ui.refresh();
  assert.doesNotMatch(toHtml(r.ui.element), /预期结果|未写/); assert.match(toHtml(r.ui.element), /是缓存没命中/);
});

test("failed refresh disables the previous view until server state is verified again", async () => {
  let fail = false;
  const s = setup({ cards: [planCard()], respond: path => path === "/api/assistant/cards" && fail ? Promise.reject(new Error("offline")) : undefined });
  await s.ui.refresh(); const old = button(s.ui.element, "批准并派发");
  fail = true; await s.ui.refresh(); await click(old); assert.equal(s.calls.filter(item => item.method === "POST").length, 0);
  fail = false; await s.ui.refresh(); assert.notEqual(button(s.ui.element, "批准并派发"), old);
});

// ---- the task board: where the page keeps tasks, so the chat keeps only what waits for a decision ----
// ---- 任务看板：页面把任务放在哪里，这样聊天里只剩等待决定的东西 ----

const agentTask = (id, over = {}) => ({ id, title: `任务 ${id}`, revision: 2, plan_hash: "a".repeat(64), state: "running", visibility: "private", updated_at: 999_700, steps: [{ id: `${id}-s1`, agent_id: "agent-a", agent_name: "家里的 Codex", agent_kind: "codex", prompt: "查一下", acceptance: "写明出处", depends_on: [], state: "running" }], ...over });
const taskCard = (id, over = {}) => { const value = agentTask(id, over); return { id: `agent-task:${id}`, kind: "task_status", title: value.title, status: value.state, data: { execution_kind: "agent", task: value }, actions: [] }; };
const section = (s, key) => elements(s.ui.tasks.element).find(item => item.dataset?.section === key);
const titles = root => find(root, "strong").filter(item => item.className === "task-title").map(item => item.textContent);
const taskRows = s => elements(s.ui.tasks.element).filter(item => item.tagName === "LI" && item.dataset.kind === "task_status");
/**
 * Hold back what the page schedules for later (a flash that fades, a label that resets), and run it on demand.
 *
 * 把页面安排在以后执行的事（一个会淡出的闪现、一个会复位的标签）拦住，需要时再手动运行。
 */
function heldTimers(t) {
  const real = globalThis.setTimeout, queue = [];
  globalThis.setTimeout = callback => queue.push(callback);
  t.after(() => { globalThis.setTimeout = real; });
  return { flush() { while (queue.length) queue.shift()(); } };
}

test("the chat keeps the cards that wait for a decision, and the tasks go to the board", async () => {
  const s = setup({ cards: [planCard(), taskCard("run"), taskCard("ok", { state: "succeeded" })], now: () => 1_000_000 });
  await s.ui.refresh();
  assert.ok(button(s.ui.element, "批准并派发"), "the plan is decided in the chat");
  assert.deepEqual(titles(s.ui.element), [], "no task row is left in the chat");
  assert.equal(s.ui.element.dataset.empty, "false");
  assert.deepEqual(titles(s.ui.tasks.element), ["整理研究", "任务 run", "任务 ok"], "a short list of what needs the person, then the tasks");
  assert.equal(button(s.ui.tasks.element, "批准并派发"), undefined, "the board never carries a form: the decision is made in the chat");
  assert.deepEqual(s.changes.at(-1), [1, { total: 1, tasks: 2, active: 1, needs: 1 }]);
});

test("with nothing in it the chat shows no inbox and the board says what it is for", async () => {
  const s = setup({ cards: [] }); await s.ui.refresh();
  assert.equal(s.ui.element.dataset.empty, "true");
  const board = s.ui.tasks.element;
  assert.equal(board.className, "task-board"); assert.equal(board.dataset.empty, "true"); assert.equal(board.dataset.loading, "false");
  assert.match(toHtml(s.ui.tasks.element), /还没有任务/);
  for (const key of ["needs", "active", "done"]) assert.equal(section(s, key).hidden, true);
  assert.deepEqual(s.changes.at(-1), [0, { total: 0, tasks: 0, active: 0, needs: 0 }]);
});

test("tasks are told apart by phase, the newest first, with how long ago in the row", async () => {
  const s = setup({ cards: [taskCard("old", { updated_at: 992_800 }), taskCard("new", { updated_at: 999_500 }), taskCard("ok", { state: "succeeded", updated_at: 900_000 }), taskCard("bad", { state: "failed", updated_at: 950_000 })], now: () => 1_000_000 });
  await s.ui.refresh();
  assert.deepEqual(titles(section(s, "active")), ["任务 new", "任务 old"]);
  assert.deepEqual(titles(section(s, "done")), ["任务 bad", "任务 ok"]);
  assert.equal(section(s, "needs").hidden, true);
  assert.equal(section(s, "active").hidden, false);
  assert.match(toHtml(section(s, "active")), /8 分钟前/); assert.match(toHtml(section(s, "active")), /2 小时前/);
  assert.equal(section(s, "done").tagName, "DETAILS", "the tasks that are over fold away, as they pile up");
  assert.notEqual(section(s, "done").open, true);
  assert.equal(elements(section(s, "active")).find(item => item.className === "task-count").textContent, "2");
  assert.deepEqual(s.changes.at(-1), [0, { total: 0, tasks: 4, active: 2, needs: 0 }]);
});

test("a task the server marks as needing the person counts as going, and comes before the others", async () => {
  const waiting = taskCard("wait", { updated_at: 990_000, thread: { phase: "needs_you", label: "等你确认", need: "check", archived: false } });
  const running = taskCard("busy", { updated_at: 999_000 });
  const closed = taskCard("shut", { thread: { phase: "closed", label: "已取消", need: null, archived: false } });
  const s = setup({ cards: [running, waiting, closed], now: () => 1_000_000 }); await s.ui.refresh();
  assert.deepEqual(titles(section(s, "active")), ["任务 wait", "任务 busy"], "older, but it is waiting for the person");
  assert.deepEqual(titles(section(s, "done")), ["任务 shut"]);
  assert.match(toHtml(section(s, "active")), /等你确认/, "in the server's words, the same as the Tasks page");
  assert.equal(taskRows(s)[0].dataset.phase, "needs_you");
});

// ---- the pieces of the panel and the cards, as the tests below read them ----
// ---- 下面的测试用来读取面板和卡片各个部件的小工具 ----
const part = (root, className) => elements(root).filter(item => item.className === className);
const words = (root, className) => part(root, className).map(item => item.textContent);
const openTask = (s, title) => find(s.ui.tasks.element, "button").find(item => item.className === "task-open" && item.textContent.includes(title));
const waitRows = s => find(s.ui.tasks.element, "button").filter(item => item.className === "task-open" && item.dataset.card);
const detail = s => elements(s.ui.tasks.element).find(item => item.className === "task-view");
const cardOf = (s, kind) => elements(s.ui.element).find(item => item.tagName === "ARTICLE" && item.dataset.kind === kind);
const folds = root => elements(root).filter(item => item.className.split(" ").includes("fold"));
const goButton = row => find(row, "button").find(item => item.className === "task-go");
const posted = s => s.calls.filter(item => item.method === "POST");
const press = (target, key, extra = {}) => { const event = { key, target, preventDefault() { event.defaultPrevented = true; }, ...extra }; target.listeners.get("keydown")?.(event); return event; };
const question = (over = {}) => ({ id: "q-a", kind: "agent_question", title: "需要补充", status: "waiting_input", data: { task: task(), question: { id: "question-a", question: "哪天交付？", choices: ["周五", "周六"], step_id: "s1" } }, actions: [{ id: "answer" }], ...over });
const resultCard = (over = {}) => ({ id: "result-a", kind: "agent_result", title: "整理研究", status: "result_reported", data: { task: task(), step: { id: "s1", agent_name: "研究助手", acceptance: "每条都有出处" }, attempt: { id: "attempt-a", result: { outcome: "succeeded", text: "摘要写好了。" } } }, actions: [{ id: "accept" }, { id: "reject" }], ...over });
const approval = (over = {}) => ({ id: "job:j1", kind: "execution_approval", title: "备份笔记目录", status: "awaiting_approval", data: { space_id: "space-a", job_id: "j1", plan_hash: "h".repeat(64), command: "rsync -a ~/notes /Volumes/backup/notes", timeout_s: 900, network: "none", input_manifest: [{ path: "~/notes" }], output_paths: ["/Volumes/backup/notes"], job: { task_id: "wait" } }, actions: [{ id: "approve" }, { id: "deny" }], ...over });
const computerTask = (id, state, over = {}) => ({ id: `task:${id}`, kind: "task_status", title: `电脑 ${id}`, status: state, data: { execution_kind: "execution", task: { id, title: `电脑 ${id}`, state, updated_at: 999_990, jobs: [{ id: `${id}-j`, state: state === "awaiting_approval" ? "awaiting_approval" : state, plan: { command: "git push" } }], ...over } }, actions: [] });

test("each card that waits for the person, with no task of its own, is a row that leads to it", async t => {
  const timers = heldTimers(t);
  const s = setup({ cards: [planCard(), taskCard("run")] }); await s.ui.refresh();
  const row = openTask(s, "整理研究");
  assert.ok(row, "the needs-you list has a row"); assert.equal(row.dataset.kind, "agent_plan");
  assert.match(row.textContent, /整理研究/); assert.match(row.textContent, /等你批准计划/); assert.match(row.textContent, /去处理/);
  assert.equal(section(s, "needs").hidden, false);
  await click(row);
  assert.deepEqual(s.shown, ["chat"], "the page is asked to show the conversation");
  const card = cardOf(s, "agent_plan");
  assert.equal(s.document.activeElement, card, "focus is on the card to decide");
  assert.match(card.className, /flash/, "and it is pointed out for a moment");
  timers.flush();
  assert.doesNotMatch(card.className, /flash/);
  assert.equal(s.ui.reveal("agent-task:run"), false, "a task has no card to go to"); assert.equal(s.ui.reveal("nothing"), false);
});

test("a card is dropped from the needs-you list once it is decided", async () => {
  const s = setup({ cards: [planCard()] }); await s.ui.refresh();
  assert.equal(waitRows(s).length, 1);
  s.state.cards = []; await s.ui.refresh();
  assert.equal(waitRows(s).length, 0);
  assert.equal(section(s, "needs").hidden, true);
  assert.equal(s.ui.reveal("plan-a"), false, "and cannot be gone to");
});

test("a task that waits on the person is one row, however many things it waits on, and the row leads to them", async t => {
  const timers = heldTimers(t);
  const waiting = taskCard("task-a", { thread: { phase: "needs_you", label: "等你批准", need: "approve", archived: false } });
  const s = setup({ cards: [planCard(), question(), waiting] }); await s.ui.refresh();
  assert.deepEqual(titles(section(s, "needs")), ["任务 task-a"], "one row for the task, not one per card");
  assert.equal(waitRows(s).length, 0, "and no second row for what it waits on");
  const [row] = taskRows(s), go = goButton(row);
  assert.equal(go.textContent, "去处理2", "the row says how many things wait");
  assert.equal(go.dataset.card, "plan-a", "the first of them is where the press goes");
  assert.equal(row.dataset.tone, "needs");
  await click(go);
  assert.deepEqual(s.shown, ["chat"]);
  assert.equal(s.document.activeElement, cardOf(s, "agent_plan"));
  timers.flush();
  await click(openTask(s, "任务 task-a"));
  const lines = part(detail(s), "task-need-line");
  assert.deepEqual(lines.map(item => item.textContent), ["等你批准计划去处理", "等你回答去处理"], "the opened task lists each, with its own way");
  await click(button(lines[1], "去处理"));
  assert.equal(s.document.activeElement, cardOf(s, "agent_question"));
  assert.deepEqual(s.shown, ["chat", "chat"]);
});

test("a task that waits on a check with no card to decide it sends the person to the Tasks page", async () => {
  const check = taskCard("chk", { thread: { phase: "needs_you", label: "等你确认", need: "check", archived: false } });
  const linked = setup({ cards: [check], taskHref: "/workspace?tab=tasks" }); await linked.ui.refresh();
  const link = find(section(linked, "needs"), "a")[0];
  assert.ok(link, "it is among what needs the person"); assert.equal(link.textContent, "去确认"); assert.equal(link.href, "/workspace?tab=tasks");
  assert.equal(linked.ui.element.dataset.empty, "true", "and nothing is put in the chat for it");
  assert.deepEqual(linked.changes.at(-1), [0, { total: 0, tasks: 1, active: 0, needs: 1 }]);
  await click(openTask(linked, "任务 chk"));
  assert.equal(find(detail(linked), "a").find(item => item.textContent === "去任务页确认").href, "/workspace?tab=tasks");
  const bare = setup({ cards: [check] }); await bare.ui.refresh();
  assert.equal(section(bare, "needs").hidden, true, "without a page to go to it is just a task that is going");
  assert.deepEqual(titles(section(bare, "active")), ["任务 chk"]); assert.equal(find(bare.ui.tasks.element, "a").length, 0);
});

test("a computer task is read from its own state: waiting for an approval is the person's turn", async () => {
  const cards = [computerTask("wait", "awaiting_approval"), approval(), computerTask("run", "running"), computerTask("done", "succeeded"), computerTask("bad", "failed")];
  const s = setup({ cards, now: () => 1_000_000 }); await s.ui.refresh();
  assert.deepEqual(titles(section(s, "needs")), ["电脑 wait"]); assert.deepEqual(titles(section(s, "active")), ["电脑 run"]); assert.deepEqual(titles(section(s, "done")), ["电脑 done", "电脑 bad"]);
  assert.deepEqual(taskRows(s).map(row => [row.dataset.state, row.dataset.tone]), [["awaiting_approval", "needs"], ["running", "live"], ["succeeded", "good"], ["failed", "bad"]]);
  assert.deepEqual(words(s.ui.tasks.element, "task-state"), ["等你批准执行", "正在运行", "已完成", "没做成"], "in words that a person would use");
  assert.equal(waitRows(s).length, 0, "the approval is the task's own, so it is not a row of its own");
  assert.equal(goButton(taskRows(s)[0]).dataset.card, "job:j1");
  assert.ok(button(cardOf(s, "execution_approval"), "批准执行"), "and it is decided in the chat");
});

test("an approval for a computer task shows what will run, what it may touch and for how long", async () => {
  const s = setup({ cards: [approval()] }); await s.ui.refresh();
  const card = cardOf(s, "execution_approval");
  assert.deepEqual(words(card, "assistant-command"), ["rsync -a ~/notes /Volumes/backup/notes"]);
  assert.deepEqual(find(card, "li").map(item => item.textContent), ["读取~/notes", "保留/Volumes/backup/notes", "最长15 分钟", "网络不联网"]);
  assert.match(toHtml(card), /批准之后，才会在电脑上运行/);
  assert.ok(button(card, "复制"), "the command can be copied to be read elsewhere");
  assert.ok(button(card, "拒绝"));
  await click(button(card, "批准执行"));
  assert.deepEqual(posted(s).map(item => [item.path, item.json.allowed]), [["/api/v3/review-jobs", true]]);
  assert.match(toHtml(card), /已批准，等电脑领取并执行/);
});

test("a task opens in place: its steps, a way back, and it stays open while its progress is read again", async () => {
  const s = setup({ cards: [taskCard("t1")], now: () => 1_000_000 }); await s.ui.refresh();
  const board = s.ui.tasks.element, row = openTask(s, "任务 t1");
  assert.equal(board.dataset.pane, "list"); assert.equal(detail(s), undefined);
  await click(row);
  assert.equal(board.dataset.pane, "detail");
  assert.equal(s.document.activeElement.className, "task-detail-title", "focus moves to the title of what was opened");
  const first = detail(s);
  assert.match(toHtml(first), /家里的 Codex/); assert.match(toHtml(first), /交办内容与预期结果/);
  assert.match(toHtml(first), /仅自己 · 更新于 5 分钟前/);
  s.state.cards[0].data.task.steps[0].progress_text = "读到第三章";
  await s.ui.refresh();
  const second = detail(s);
  assert.ok(second !== first, "built again with the new progress");
  assert.equal(board.dataset.pane, "detail", "and still open");
  assert.match(toHtml(second), /读到第三章/);
  assert.equal(s.document.activeElement.className, "task-detail-title", "focus that was inside the old view lands on the new one");
  await s.ui.refresh();
  assert.ok(detail(s) === second, "nothing changed: nothing is built again");
  await click(button(board, "全部任务"));
  assert.equal(board.dataset.pane, "list"); assert.equal(detail(s), undefined);
  assert.ok(s.document.activeElement === openTask(s, "任务 t1"), "focus goes back to the row of that task, as it is on the page now");
  assert.ok(openTask(s, "任务 t1") !== row, "which is not the one that was clicked: it was built again with the progress");
});

test("Esc closes an opened task, and a task that is gone from the list closes its view with a word", async () => {
  const s = setup({ cards: [taskCard("t1")] }); await s.ui.refresh();
  const board = s.ui.tasks.element;
  await click(openTask(s, "任务 t1"));
  assert.equal(press(board, "a").defaultPrevented, undefined); assert.equal(board.dataset.pane, "detail", "another key does nothing");
  assert.equal(press(board, "Escape").defaultPrevented, true); assert.equal(board.dataset.pane, "list");
  assert.equal(press(board, "Escape").defaultPrevented, undefined, "and with nothing open, Esc is left alone");
  await click(openTask(s, "任务 t1"));
  s.state.cards = []; await s.ui.refresh();
  assert.equal(board.dataset.pane, "list"); assert.equal(detail(s), undefined);
  assert.deepEqual(s.notices.at(-1), ["这个任务已经不在列表里了。"]);
});

test("the row of a running task says what it is doing and how far it has got", async () => {
  const running = taskCard("busy"); running.data.task.steps[0].progress_text = "  正在\n核对第 3 条  ";
  const two = taskCard("two", { state: "running" }); two.data.task.steps = [{ ...two.data.task.steps[0], state: "accepted" }, { ...two.data.task.steps[0], id: "two-s2", depends_on: ["two-s1"], state: "running" }, { ...two.data.task.steps[0], id: "two-s3", depends_on: ["two-s2"], state: "planned" }];
  const s = setup({ cards: [running, two] }); await s.ui.refresh();
  assert.deepEqual(words(s.ui.tasks.element, "task-progress"), ["正在 核对第 3 条"], "one line, whitespace squeezed");
  const bars = part(s.ui.tasks.element, "task-steps");
  assert.equal(bars.length, 1, "a task of one step needs no bar"); assert.equal(bars[0].getAttribute("aria-label"), "已验收 1 / 3 步");
  assert.deepEqual(find(bars[0], "i").map(item => item.dataset.tone), ["good", "live", "idle"]);
  await click(openTask(s, "任务 two"));
  assert.equal(part(detail(s), "task-detail-count")[0].textContent, "1 / 3 步已验收");
  assert.deepEqual(part(detail(s), "tl-step").map(item => item.dataset.tone), ["good", "live", "idle"]);
});

test("a result in words is set as Markdown and copied in one press", async t => {
  const timers = heldTimers(t);
  const copied = [], original = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  Object.defineProperty(globalThis, "navigator", { value: { clipboard: { writeText: async text => { copied.push(text); } } }, configurable: true });
  t.after(() => { if (original) Object.defineProperty(globalThis, "navigator", original); else delete globalThis.navigator; });
  const done = taskCard("words", { state: "succeeded" }); done.data.task.steps[0].state = "accepted"; done.data.task.steps[0].result = { outcome: "succeeded", text: "**三家**都不错。" };
  const s = setup({ cards: [done] }); await s.ui.refresh();
  assert.equal(button(section(s, "done"), "复制"), undefined, "the row is a line: the words are in the task");
  await click(openTask(s, "任务 words"));
  assert.ok(find(detail(s), "strong").some(item => item.textContent === "三家"), "set as Markdown, not as raw asterisks");
  assert.doesNotMatch(toHtml(detail(s)), /\*\*/);
  const copy = button(detail(s), "复制"); await click(copy);
  assert.deepEqual(copied, ["**三家**都不错。"], "what is copied is the words as the assistant wrote them");
  assert.equal(copy.textContent, "已复制");
  timers.flush(); assert.equal(copy.textContent, "复制");
});

test("a result with no words says so, and a file-only result says that a file came", async () => {
  const quiet = taskCard("quiet", { state: "succeeded" }); quiet.data.task.steps[0].result = { outcome: "succeeded" };
  const filed = taskCard("filed", { state: "succeeded" }); filed.data.task.steps[0].result = { outcome: "succeeded", artifacts: [{ id: "artifact-1", name: "表.csv", size: 12 }] };
  const s = setup({ cards: [quiet, filed] }); await s.ui.refresh();
  await click(openTask(s, "任务 quiet"));
  assert.match(toHtml(detail(s)), /助手没有写说明/); assert.equal(button(detail(s), "复制"), undefined, "nothing to copy where there is nothing written");
  await click(button(s.ui.tasks.element, "全部任务")); await click(openTask(s, "任务 filed"));
  assert.match(toHtml(detail(s)), /已提交成果文件/); assert.doesNotMatch(toHtml(detail(s)), /助手没有写说明/);
});

test("a long result folds in an opened task, and what the person unfolded stays unfolded when it is read again", async () => {
  const done = taskCard("long", { state: "succeeded" }); done.data.task.steps[0].state = "accepted"; done.data.task.steps[0].result = { outcome: "succeeded", text: "一行\n".repeat(30) };
  const s = setup({ cards: [done], now: () => 1_000_000 }); await s.ui.refresh();
  await click(openTask(s, "任务 long"));
  assert.equal(folds(detail(s))[0].dataset.clamped, "true", "a long text is folded at first");
  const toggle = button(detail(s), "展开全文"); await click(toggle);
  assert.equal(folds(detail(s))[0].dataset.clamped, "false"); assert.equal(toggle.textContent, "收起"); assert.equal(toggle.getAttribute("aria-expanded"), "true");
  const first = detail(s);
  s.state.cards[0].data.task.updated_at += 20; await s.ui.refresh();
  assert.notEqual(detail(s), first, "the view was built again");
  assert.equal(folds(detail(s))[0].dataset.clamped, "false", "and what was unfolded is still unfolded");
  await click(button(detail(s), "收起")); assert.equal(folds(detail(s))[0].dataset.clamped, "true");
});

test("the panel is read again by hand, and says so when it cannot be read", async () => {
  let fail = false;
  const s = setup({ cards: [planCard(), taskCard("t1")], respond: path => path === "/api/assistant/cards" && fail ? Promise.reject(new Error("offline")) : undefined });
  await s.ui.refresh();
  const reread = find(s.ui.tasks.element, "button").find(item => item.getAttribute("aria-label") === "刷新任务");
  assert.ok(reread, "a refresh button is on the panel");
  const before = s.calls.filter(item => item.path === "/api/assistant/cards").length;
  await click(reread); assert.equal(s.calls.filter(item => item.path === "/api/assistant/cards").length, before + 1);
  fail = true; await s.ui.refresh();
  const status = find(s.ui.tasks.element, "p").find(item => item.className.includes("task-status"));
  assert.match(status.textContent, /任务暂时无法更新/);
  assert.equal(part(s.ui.tasks.element, "task-failure")[0].hidden, true, "a list that did load keeps what it had, with one line above it");
  assert.equal(s.changes.at(-1)[0], 0, "the page is told there is nothing it can count on");
  const retry = button(s.ui.element, "重试"); assert.equal(retry.hidden, false);
  fail = false; await click(retry);
  assert.equal(retry.hidden, true);
  assert.equal(status.textContent, "1 件等你处理 · 1 件进行中", "and says what it holds, once it can read again");
  assert.deepEqual(titles(section(s, "active")), ["任务 t1"]);
});

test("a panel that never loaded says so once, as an alert, and the notice goes away when it loads", async () => {
  let fail = true;
  const s = setup({ cards: [taskCard("t1")], respond: path => path === "/api/assistant/cards" && fail ? Promise.reject(new Error("offline")) : undefined });
  const board = s.ui.tasks.element, skeleton = part(board, "task-skeleton")[0], failure = part(board, "task-failure")[0];
  assert.equal(board.dataset.loading, "true"); assert.equal(skeleton.hidden, false); assert.equal(failure.hidden, true);
  await s.ui.refresh();
  assert.equal(board.dataset.loading, "false"); assert.equal(skeleton.hidden, true);
  assert.equal(failure.hidden, false); assert.equal(failure.getAttribute("role"), "alert");
  assert.equal(find(board, "p").find(item => item.className.includes("task-status")).textContent, "", "it is not said a second time above");
  fail = false; await click(button(failure, "重试"));
  assert.equal(failure.hidden, true); assert.deepEqual(titles(section(s, "active")), ["任务 t1"]);
});

test("polling leaves what did not change alone, and renews a task's age once a minute", async () => {
  let clock = 1_000_020;
  const s = setup({ cards: [planCard(), taskCard("t1", { updated_at: 1_000_000 })], now: () => clock });
  await s.ui.refresh();
  const need = waitRows(s)[0].parentElement.parentElement;
  const card = cardOf(s, "agent_plan"), [row] = taskRows(s);
  clock += 30; await s.ui.refresh();
  assert.equal(taskRows(s)[0], row, "the same minute: the same row");
  assert.equal(cardOf(s, "agent_plan"), card, "the card being read is not rebuilt");
  assert.equal(waitRows(s)[0].parentElement.parentElement, need);
  assert.match(toHtml(row), /刚刚/);
  clock += 120; await s.ui.refresh();
  assert.notEqual(taskRows(s)[0], row, "a new minute: the age is written again");
  assert.match(toHtml(taskRows(s)[0]), /2 分钟前/);
  assert.equal(cardOf(s, "agent_plan"), card, "and still not the card");
});

test("the panel shows who is doing a task, and an opened task says what each step waits for", async () => {
  const two = taskCard("two"); two.data.task.steps.push({ id: "two-s2", agent_id: "agent-b", agent_name: "Cursor", agent_kind: "cursor", prompt: "再查", acceptance: "有出处", depends_on: ["two-s1"], state: "planned" });
  const three = taskCard("three"); three.data.task.steps = ["家里的 Codex", "Cursor", "资料员"].map((name, index) => ({ id: `three-s${index}`, agent_name: name, agent_kind: "codex", prompt: "做", acceptance: "好", depends_on: [], state: "planned" }));
  const old = computerTask("old", "running", { title: "备份目录" }); old.title = "备份目录";
  const s = setup({ cards: [two, three, old], now: () => 1_000_000 }); await s.ui.refresh();
  assert.deepEqual(words(s.ui.tasks.element, "task-who").sort(), ["电脑任务", "家里的 Codex、Cursor", "家里的 Codex 等 3 位"].sort());
  await click(openTask(s, "任务 two"));
  assert.match(toHtml(detail(s)), /等第 1 步验收通过后继续。/); assert.match(toHtml(detail(s)), /家里的 Codex、Cursor · 仅自己/);
  await click(button(s.ui.tasks.element, "全部任务")); await click(openTask(s, "备份目录"));
  assert.match(toHtml(detail(s)), /git push/); assert.match(toHtml(detail(s)), /第 1 步/); assert.match(toHtml(detail(s)), /电脑任务 · 更新于 刚刚/);
});

test("a plan is read as numbered steps, who does each and what to hand back, with how long it has waited", async () => {
  const plan = planCard(); plan.data.task.created_at = 999_400; plan.data.task.deadline_at = 1_003_000;
  plan.data.task.steps.push({ id: "s2", agent_id: "agent-b", agent_name: "整理助手", agent_kind: "muse", prompt: "整理成表", acceptance: "每行一个来源", depends_on: ["s1"], state: "planned" });
  const s = setup({ cards: [plan], now: () => 1_000_000 }); await s.ui.refresh();
  const card = cardOf(s, "agent_plan"), html = toHtml(card);
  assert.deepEqual(words(card, "plan-num"), ["1", "2"]);
  assert.match(html, /2 步 · 研究助手、整理助手 · 按顺序接力/);
  assert.match(html, /等第 1 步验收通过后开始/);
  for (const text of ["只使用这些资料", "注明出处", "整理成表", "每行一个来源"]) assert.match(html, new RegExp(text));
  assert.deepEqual(words(card, "card-when"), ["10 分钟前"]);
  assert.match(html, /任务期限还剩 50 分钟/);
  assert.ok(button(card, "批准并派发")); assert.ok(button(card, "取消计划"));
});

test("cancelling a plan asks first, says what it means, and Esc goes back", async () => {
  const s = setup({ cards: [planCard()] }); await s.ui.refresh();
  const card = cardOf(s, "agent_plan"), panel = find(card, "div").find(item => item.className.includes("card-confirm"));
  assert.equal(card.dataset.stage, "main"); assert.equal(panel.hidden, true);
  await click(button(card, "取消计划"));
  assert.equal(card.dataset.stage, "confirm"); assert.equal(panel.hidden, false);
  assert.match(toHtml(card), /这份计划不会派发，也不能恢复/);
  assert.equal(s.document.activeElement, button(card, "先不"), "the safe choice is the one under the cursor");
  assert.equal(posted(s).length, 0, "the first press sends nothing");
  press(card, "Escape"); assert.equal(card.dataset.stage, "main");
  assert.ok(s.document.activeElement === button(card, "取消计划"), "Esc puts focus back on the button that asked, not on the page");
  await click(button(card, "取消计划")); await click(button(card, "先不"));
  assert.equal(card.dataset.stage, "main"); assert.equal(posted(s).length, 0);
  assert.ok(s.document.activeElement === button(card, "取消计划"), "so does the safe choice");
  await click(button(card, "取消计划")); await click(button(card, "确定取消"));
  assert.deepEqual(posted(s).map(item => item.path), ["/api/v4/tasks/task-a/cancel"]);
  assert.match(toHtml(card), /已取消这份计划/);
});

test("turning a result down needs a reason, says what it will do first, and the usual reasons are one tap", async () => {
  const s = setup({ cards: [resultCard()] }); await s.ui.refresh();
  const card = cardOf(s, "agent_result");
  assert.match(toHtml(card), /每条都有出处/); assert.match(toHtml(card), /摘要写好了/); assert.match(toHtml(card), /研究助手 交回了结果/);
  await click(button(card, "不通过…"));
  assert.equal(card.dataset.stage, "reject");
  assert.match(toHtml(card), /这一步是必须通过的：不通过的话，任务会就此结束/, "the consequence is said before it is done");
  const reason = field(card, "reason");
  assert.equal(s.document.activeElement, reason, "the cursor is in the reason box");
  await click(button(card, "没做完")); assert.equal(reason.value, "没做完");
  await click(button(card, "没做完")); assert.equal(reason.value, "没做完", "the same words are not written twice");
  await click(button(card, "有错误")); assert.equal(reason.value, "没做完；有错误");
  reason.value = "  "; await submit(find(card, "form")[0]);
  assert.equal(posted(s).length, 0, "without a reason nothing is sent"); assert.match(toHtml(card), /请说明哪里没做到位/);
  reason.value = "没做完；有错误"; await submit(find(card, "form")[0]);
  assert.deepEqual(posted(s).map(item => [item.path, item.json]), [["/api/v4/tasks/task-a/reject", { step_id: "s1", attempt_id: "attempt-a", revision: 3, plan_hash: "f".repeat(64), reason: "没做完；有错误" }]]);
  assert.match(toHtml(card), /已记为不通过/);
});

test("leaving the reason box, by Esc or by the way back, puts focus on the button that opened it", async () => {
  const s = setup({ cards: [resultCard()] }); await s.ui.refresh();
  const card = cardOf(s, "agent_result"), no = button(card, "不通过…");
  await click(no); assert.equal(card.dataset.stage, "reject");
  press(card, "Escape"); assert.equal(card.dataset.stage, "main");
  assert.ok(s.document.activeElement === no, "Esc: focus is on the button, not dropped to the page");
  await click(no); await click(button(card, "返回")); assert.equal(card.dataset.stage, "main");
  assert.ok(s.document.activeElement === no, "the way back: the same");
  assert.equal(posted(s).length, 0, "and nothing was sent");
});

test("a retry restores the same unfinished rejection, never a hidden approval or a different attempt", async () => {
  let offline = false;
  const model = deliveryTask("awaiting_acceptance");
  const s = setup({ cards: [reviewCard(model), statusCard(model)],
    respond: path => offline && path === "/api/assistant/cards" ? Promise.reject(new Error("offline")) : undefined });
  await s.ui.refresh();
  const first = cardOf(s, "agent_result"), detail = button(first, "查看证据");
  await click(button(first, "不通过…"));
  field(first, "reason").value = "缺少第二条来源";
  offline = true; await s.ui.refresh();
  assert.equal(s.ui.element.dataset.waiting, "false");
  assert.equal(detail.disabled, true);
  await click(detail);
  assert.deepEqual(s.shown, []);
  const elsewhere = s.document.createElement("textarea");
  elsewhere.focus();
  offline = false; await s.ui.refresh();
  const recovered = cardOf(s, "agent_result");
  assert.notEqual(recovered, first);
  assert.equal(s.document.activeElement, elsewhere);
  assert.equal(recovered.dataset.stage, "reject");
  assert.equal(field(recovered, "reason").value, "缺少第二条来源");
  assert.equal(button(recovered, "查看证据").disabled, false);
  await click(button(recovered, "验收通过"));
  await submit(find(first, "form")[0]);
  press(recovered, "Escape");
  assert.equal(s.document.activeElement, button(recovered, "不通过…"));
  assert.equal(recovered.dataset.stage, "main");
  offline = true; await s.ui.refresh();
  offline = false; await s.ui.refresh();
  assert.equal(cardOf(s, "agent_result").dataset.stage, "main");
  const next = resultCard({ id: s.state.cards[0].id });
  next.data.attempt.id = "another-attempt";
  s.state.cards = [next]; await s.ui.refresh();
  assert.equal(field(cardOf(s, "agent_result"), "reason").value, "");
  assert.deepEqual(posted(s), []);
  s.ui.destroy();
});

test("what turning a result down does is said in the words of that step", async () => {
  const optional = resultCard(); optional.data.step.required = false;
  const solo = setup({ cards: [optional] }); await solo.ui.refresh();
  assert.match(toHtml(cardOf(solo, "agent_result")), /只记下这一步没通过，其余的不受影响/);
  const gate = resultCard(); gate.data.step.required = false; gate.data.task.steps.push({ id: "s2", depends_on: ["s1"], state: "planned" });
  const chain = setup({ cards: [gate] }); await chain.ui.refresh();
  assert.match(toHtml(cardOf(chain, "agent_result")), /依赖这一步的后续步骤不会开始/);
});

test("a question with choices is answered by picking one: a click, a number or an arrow, then send", async () => {
  const s = setup({ cards: [question()] }); await s.ui.refresh();
  const card = cardOf(s, "agent_question"), send = button(card, "发送回答");
  const options = find(card, "button").filter(item => item.className === "choice"), checked = () => options.map(item => item.getAttribute("aria-checked"));
  assert.deepEqual(options.map(item => item.getAttribute("role")), ["radio", "radio"]); assert.deepEqual(words(card, "choice-key"), ["1", "2"]);
  assert.match(toHtml(card), /研究助手 想先确认一件事/); assert.match(toHtml(card), /哪天交付/);
  assert.equal(send.disabled, true, "nothing is chosen, so nothing can be sent");
  press(card, "2");
  assert.deepEqual(checked(), ["false", "true"]); assert.equal(send.disabled, false); assert.equal(s.document.activeElement, options[1]);
  press(part(card, "choice-list")[0], "ArrowUp"); assert.deepEqual(checked(), ["true", "false"], "the arrows move the choice");
  press(card, "9"); assert.deepEqual(checked(), ["true", "false"], "a number with no choice behind it does nothing");
  await click(options[1]); assert.deepEqual(checked(), ["false", "true"]);
  assert.equal(posted(s).length, 0, "choosing sends nothing");
  await submit(find(card, "form")[0]);
  assert.deepEqual(posted(s).map(item => [item.path, item.json]), [["/api/v4/tasks/task-a/questions/question-a/answer", { answer: "周六" }]]);
  assert.match(toHtml(card), /已回答，对方会接着做/);
});

test("a free-text answer is sent with ⌘/Ctrl+Enter, never with a plain Enter, and not while empty", async () => {
  const free = question(); delete free.data.question.choices;
  const s = setup({ cards: [free] }); await s.ui.refresh();
  const card = cardOf(s, "agent_question"), box = field(card, "answer"), send = button(card, "发送回答");
  assert.equal(send.disabled, true);
  press(box, "Enter", { metaKey: true }); assert.equal(posted(s).length, 0, "an empty answer is not sent"); assert.match(toHtml(card), /请填写回答/);
  box.value = "  周五  "; box.listeners.get("input")(); assert.equal(send.disabled, false);
  press(box, "Enter"); assert.equal(posted(s).length, 0, "a plain Enter is a line break");
  press(box, "5", { target: box }); assert.equal(posted(s).length, 0, "typing a digit in the box picks nothing");
  press(box, "Enter", { ctrlKey: true });
  assert.deepEqual(posted(s).map(item => [item.path, item.json]), [["/api/v4/tasks/task-a/questions/question-a/answer", { answer: "周五" }]]);
});

test("a decided card says what was done, then steps aside, and the chat empties", async t => {
  const timers = heldTimers(t);
  const s = setup({ cards: [planCard()] }); await s.ui.refresh();
  const card = cardOf(s, "agent_plan"); await click(button(card, "批准并派发"));
  assert.deepEqual(posted(s).map(item => item.path), ["/api/v4/tasks/task-a/approve"]);
  assert.equal(card.dataset.done, "true"); assert.equal(button(card, "批准并派发"), undefined, "the buttons are gone");
  assert.match(toHtml(card), /已批准，开始派发/); assert.equal(find(card, "p").find(item => item.className === "card-receipt").getAttribute("role"), "status");
  assert.equal(s.ui.element.dataset.empty, "false", "the receipt still holds its place");
  await s.ui.refresh();
  assert.equal(cardOf(s, "agent_plan"), card, "a read does not take it away, or bring it back");
  assert.equal(s.ui.reveal("plan-a"), false, "and there is nothing left to decide there");
  timers.flush();
  assert.equal(s.ui.element.dataset.empty, "true"); assert.equal(cardOf(s, "agent_plan"), undefined);
  await s.ui.refresh(); assert.equal(cardOf(s, "agent_plan"), undefined, "and it stays decided");
});

test("expired deliveries suppress stale review cards and link directly to read-only evidence in the task panel", async () => {
  const expired = deliveryTask("acceptance_timeout"), stale = deliveryTask("awaiting_acceptance", { id: expired.id });
  expired.thread = { phase: "needs_you", need: "accept", label: "等你验收" };
  const s = setup({ cards: [statusCard(expired), reviewCard(stale)], taskHref: "/workspace?tab=tasks&space=demo" });
  await s.ui.refresh();
  assert.equal(section(s, "needs").hidden, true);
  assert.equal(cardOf(s,"agent_result"), undefined);
  assert.equal(taskRows(s).length, 1);
  assert.match(section(s,"done").textContent, /验收超时/);
  const go = button(section(s,"done"),"查看证据");
  await click(go);
  assert.equal(s.document.activeElement.className, "tl-receipt");
  assert.match(detail(s).textContent, /只读证据.*执行端报告成功.*已按来源整理样本/);
  assert.doesNotMatch(detail(s).textContent, /验收通过|不通过…/);
  assert.equal(find(detail(s),"a").find(link=>link.textContent==="查看时间线").href,"/workspace?tab=tasks&space=demo#task=acceptance_timeout&timeline=1");
  s.ui.tasks.element.listeners.get("keydown")({key:"Escape",preventDefault(){}});
  assert.equal(s.document.activeElement, go);
  assert.ok(s.calls.every(call=>call.method==="GET"));
});

test("projected result and question operations cannot outlive a grant, attempt or viewer's role", async () => {
  const active = deliveryTask("awaiting_acceptance"), valid = reviewCard(active);
  assert.deepEqual(nativeCardRequest(valid,"accept").json, {step_id:"s1", attempt_id:"run-awaiting_acceptance", revision:3, plan_hash:"demo-plan"});
  for(const patch of [{ can_accept:false }, { can_reject:false }, { generation:8 }]) {
    const task=deliveryTask("awaiting_acceptance");
    Object.assign(task.steps[0],patch);
    assert.throws(()=>nativeCardRequest(reviewCard(task),patch.can_reject===false?"reject":"accept",{reason:"原因"}),/变化/);
  }
  const task = deliveryTask("waiting_input");
  const ask = { id:"q-decision", kind:"agent_question", status:"waiting_input", data:{ task, question:task.questions[0] }, actions:[{id:"answer"}] };
  assert.deepEqual(nativeCardRequest(ask,"answer",{answer:"第一组"}).json,{answer:"第一组"});
  task.delivery.needs_you=false;
  assert.throws(()=>nativeCardRequest(ask,"answer",{answer:"第二组"}),/变化/);
  const viewer = setup({taskHref:"/workspace?tab=tasks",respond:path=>path==="/api/assistant/cards" ? {role:"viewer",cards:[valid,statusCard(active)]}:undefined});
  await viewer.ui.refresh();
  assert.equal(cardOf(viewer,"agent_result"),undefined);
  assert.equal(section(viewer,"needs").hidden,true);
  assert.ok(button(section(viewer,"active"),"查看证据"));
  assert.ok(viewer.calls.every(call=>call.method==="GET"));
});

test("a newly expired decision is removed even while its former result button is retained by the caller",async()=>{
  const active=deliveryTask("awaiting_acceptance");
  const s=setup({cards:[reviewCard(active),statusCard(active)]});
  await s.ui.refresh();
  const old=button(s.ui.element,"验收通过");
  assert.ok(old);
  const ended=deliveryTask("acceptance_timeout",{id:active.id});
  s.state.cards=[reviewCard(active),statusCard(ended)];await s.ui.refresh();
  await click(old);
  assert.equal(cardOf(s,"agent_result"),undefined);
  assert.equal(section(s,"needs").hidden,true);
  assert.ok(s.calls.every(call=>call.method==="GET"));
});

test("a check without a chat decision targets exactly the scoped task, while archives stay out of chat",async()=>{
  const task=deliveryTask("execution_timeout",{id:"check two"});
  const archived=deliveryTask("succeeded",{thread:{phase:"archived",archived:true}});
  const s=setup({cards:[statusCard(archived),statusCard(task)],taskHref:"/workspace?space=demo&tab=tasks"});
  await s.ui.refresh();
  assert.equal(taskRows(s).length,1);assert.match(section(s,"needs").textContent,/执行超时.*核查执行/);
  const link=find(section(s,"needs"),"a")[0];
  assert.equal(link.href,"/workspace?space=demo&tab=tasks#task=check%20two");
  assert.equal(find(s.ui.tasks.element,"form").length,0);
  assert.ok(s.calls.every(call=>call.method==="GET"));
});

test("chat respects answer permissions on the authoritative task even when its card is stale",async()=>{
  const active=deliveryTask("waiting_input"),denied=clone(active);
  const card={id:"question",kind:"agent_question",status:"waiting_input",data:{task:active,question:active.questions[0]},actions:[{id:"answer"}]};
  denied.questions[0].can_answer=false;
  const s=setup({cards:[card,statusCard(denied)]});await s.ui.refresh();
  assert.equal(cardOf(s,"agent_question"),undefined);
  assert.throws(()=>nativeCardRequest({...card,data:{...card.data,task:denied}},"answer",{answer:"第一组"}),/变化/);
  assert.ok(s.calls.every(call=>call.method==="GET"));
});

test("a matching receipt uses the current report and localized review controls, never a stale card payload",async()=>{
  for(const [language,accept,reject,copy,more] of [["en","Accept result","Reject…","Copy","Show full text"],
    ["ja","検収する","却下…","コピー","全文を表示"],["zh-TW","驗收通過","不通過…","複製","展開全文"]]) {
    const stale=deliveryTask("awaiting_acceptance"),active=clone(stale);
    stale.steps[0].attempt.result.text="不应出现的旧回报";
    active.steps[0].attempt.result.text="最新回报\n".repeat(30);
    const s=setup({language,cards:[reviewCard(stale),statusCard(active)]});await s.ui.refresh();
    const card=cardOf(s,"agent_result");
    assert.match(card.textContent,/最新回报/);assert.doesNotMatch(card.textContent,/不应出现的旧回报/);
    for(const text of [accept,reject,copy,more])assert.ok(button(card,text),text);
    await click(button(card,reject));assert.equal(s.document.activeElement.name,"reason");
    const changed=clone(active);
    changed.steps[0].attempt.result_eligible=false;
    s.state.cards=[reviewCard(stale),statusCard(changed)];await s.ui.refresh();
    await click(button(card,accept));
    assert.equal(cardOf(s,"agent_result"),undefined);
    assert.ok(s.calls.every(call=>call.method==="GET"));
  }
});

test("authoritative questions replace old text and IME composition cannot submit an answer",async()=>{
  const stale=deliveryTask("waiting_input"),active=clone(stale);
  active.questions[0].text="最新问题";
  const card={id:"question",kind:"agent_question",status:"waiting_input",data:{task:stale,question:stale.questions[0]},actions:[{id:"answer"}]};
  const s=setup({language:"en",cards:[card,statusCard(active)]});await s.ui.refresh();
  const current=cardOf(s,"agent_question"),answer=field(current,"answer");
  assert.match(current.textContent,/最新问题/);assert.ok(button(current,"Send answer"));
  answer.value="草稿";answer.listeners.get("input")();
  answer.listeners.get("keydown")({key:"Enter",isComposing:true,ctrlKey:true,preventDefault(){assert.fail("IME owns this key");}});
  assert.equal(answer.value,"草稿");assert.ok(s.calls.every(call=>call.method==="GET"));
  delete active.questions[0].can_answer;
  s.state.cards=[card,statusCard(active)];await s.ui.refresh();
  assert.equal(cardOf(s,"agent_question"),undefined);
});

test("the chat connection form accepts only owner choices, with previous custom and cost values preserved",async()=>{
  for(const action of ["create_agent","edit_agent"]) {
    const editing=action==="edit_agent";
    const saved={...agents[0],capabilities:["tag:own","research","cost:standard"],observed_capabilities:["coding"]};
    const card=proposal(action,{name:"示例助手",capabilities:["cost:low","coding"]},editing?saved.id:"");
    const s=setup({cards:[card],respond:(path,options)=>path==="/api/v4/agents/agent-a" && !options.method ? {agent:saved} : undefined});
    await s.ui.refresh();await click(button(s.ui.element,"填写"));
    const form=find(s.ui.element,"form")[0],choices=form.elements.filter(item=>item.name==="specialty");
    const advanced=find(form,"details").find(el=>el.className.includes("agent-declarations"));
    assert.equal(Boolean(advanced.open),false);
    assert.deepEqual(choices.filter(c=>c.checked).map(c=>c.value),editing?["research"]:[]);
    assert.equal(field(form,"cost_tier").value,editing?"cost:standard":"");
    assert.equal(field(form,"capabilities").value,editing?"tag:own":"");
    if(editing)assert.match(form.textContent,/旧计划会失效/);
    else {
      choices.find(c=>c.value==="synthesis").checked=true;
      field(form,"cost_tier").value="cost:high";
      field(form,"capabilities").value="cost:low";await submit(form);
      assert.equal(advanced.open,true);assert.ok(!s.calls.some(c=>c.path.endsWith("/begin")));
      field(form,"capabilities").value="custom";
    }
    await submit(form);
    const actual=s.calls.find(call=>call.path.endsWith("/begin")).json.payload;
    assert.deepEqual(actual.capabilities,editing?saved.capabilities:["synthesis","cost:high","custom"]);
  }
});

test("chat opens the requested Swarm receipt and removes reuse when the current actor loses eligibility", async () => {
  const task = swarmTask(), reused = [], accounts = [];
  const account = { principal: { id: "alice" }, role: "member", space_id: "space-a" };
  const s = setup({
    respond: path => path === "/api/assistant/cards" ? { ...account, cards: [statusCard(task), reviewCard(task)] } : undefined,
    onReuseSwarm: (task, from) => reused.push([task.id, from]), onAccount: value => accounts.push(value),
  });
  await s.ui.refresh(); await click(openTask(s, task.title));
  const seat = id => find(detail(s), "button").find(item => item.dataset.stepId === id);
  await click(seat("member_1")); assert.equal(s.document.activeElement.className, "tl-receipt");
  assert.match(detail(s).textContent, /成功回报 1\/2/);
  await click(seat("member_2")); assert.match(s.document.activeElement.textContent, /独立检查/);
  const old = button(detail(s), "复用阵容");
  await click(old); assert.deepEqual(reused, [[task.id, old]]);
  account.role = "viewer"; await s.ui.refresh();
  assert.equal(accounts.at(-1).role, "viewer"); assert.equal(button(detail(s), "复用阵容"), undefined);
  assert.doesNotMatch(seat("member_1").textContent, /去验收/);
  await click(old); assert.equal(reused.length, 1);
  assert.ok(s.calls.every(call => call.method === "GET"));
});

test("an open Swarm detail keeps evidence offline and rebinds navigation and reuse on recovery", async () => {
  const task = swarmTask(), reused = [];
  const account = { principal: { id: "alice" }, role: "member", space_id: "space-a" };
  let offline = false;
  const s = setup({
    respond(path) {
      if (path !== "/api/assistant/cards") return;
      if (offline) throw new Error("offline");
      return { ...account, cards: [statusCard(task), reviewCard(task), planCard()] };
    },
    onReuseSwarm: (task, opener) => reused.push([task.id, opener]),
  });
  const seat = () => find(detail(s), "button").find(item => item.dataset.stepId === "member_1");
  await s.ui.refresh();
  await click(button(cardOf(s, "agent_result"), "查看证据"));
  const old = button(detail(s), "复用阵容");
  assert.ok(old);
  offline = true; await s.ui.refresh();
  assert.equal(button(detail(s), "复用阵容"), undefined);
  assert.equal(inClass(detail(s), "task-needs"), undefined);
  assert.ok(part(section(s, "needs"), "task-go").find(item => item.tagName === "BUTTON").disabled);
  assert.ok(find(section(s, "needs"), "button").find(item => item.dataset.card === "plan-a").disabled);
  await click(old); assert.deepEqual(reused, []);
  assert.doesNotMatch(seat().textContent, /去验收/);
  await click(seat());
  assert.equal(s.document.activeElement.className, "tl-receipt");
  offline = false; await s.ui.refresh();
  const current = button(detail(s), "复用阵容");
  assert.notEqual(current, old);
  assert.equal(find(section(s, "needs"), "button").find(item => item.dataset.card === "plan-a").disabled, false);
  await click(old); await click(current);
  assert.deepEqual(reused, [[task.id, current]]);
  await click(seat());
  assert.equal(s.document.activeElement.className, "tl-receipt");
  press(s.ui.tasks.element, "Escape");
  assert.equal(s.document.activeElement, button(cardOf(s, "agent_result"), "查看证据"));
  assert.equal(s.shown.at(-1), "chat");
  assert.deepEqual(posted(s), []);
  s.ui.destroy();
});

test("the chat team opens a member's own question while leaving the parallel review untouched", async () => {
  const task = swarmTask(), step = task.steps[1];
  step.delivery_stage = step.state = step.attempt.state = "waiting_input";
  task.questions = [{ id: "question", step_id: step.id, attempt_id: step.attempt.id, text: "哪份资料？", state: "open", can_answer: true, choices: [] }];
  Object.assign(task.swarm.members[1], { stage: "waiting_input", next_action: "answer", question_ids: ["question"] });
  const question = { id: "question", kind: "agent_question", status: "waiting_input", data: { task, question: task.questions[0] }, actions: [{ id: "answer" }] };
  const s = setup({ cards: [statusCard(task), question, reviewCard(task)] });
  await s.ui.refresh(); await click(openTask(s, task.title));
  await click(find(detail(s), "button").find(item => item.dataset.stepId === step.id));
  assert.equal(s.document.activeElement, cardOf(s, "agent_question"));
  assert.ok(button(cardOf(s, "agent_result"), "验收通过"));
  assert.ok(s.calls.every(call => call.method === "GET"));
});

test("a Swarm approval identifies the exact recipients and handoff, and a missing team cannot keep its old approval", async () => {
  const task = swarmTask({ phase: "awaiting_approval" });
  task.steps[0].agent_name = "研\u200B究组"; task.steps[1].agent_name = " 研究组 ";
  const plan = { ...planCard(), data: { task } };
  const s = setup({ cards: [plan, statusCard(task)] });
  await s.ui.refresh();
  const card = cardOf(s, "agent_plan"), approve = button(card, "批准并派发");
  assert.match(card.textContent, /研究组 · agent-1/);
  assert.match(card.textContent, /研究组 · agent-2/);
  assert.match(card.textContent, /成员 1 · 已指定/);
  assert.match(card.textContent, /全部前序验收通过/);
  assert.doesNotMatch(card.textContent, /\u200B/);
  task.swarm.members = []; task.swarm.blocked_reason = "incomplete_plan";
  s.state.cards = [plan, statusCard(task)]; await s.ui.refresh();
  await click(approve); assert.equal(cardOf(s, "agent_plan"), undefined);
  assert.ok(s.calls.every(call => call.method === "GET"));
});

test("a failure pauses other seats without a stale accept action or a loss of evidence", async () => {
  const task = swarmTask({ phase: "blocked" });
  task.swarm.blocked_reason = "member_failed"; task.swarm.received_step_ids = [];
  task.steps[0].attempt.result.outcome = task.delivery.evidence[0].outcome = "failed";
  const s = setup({ cards: [statusCard(task), reviewCard(task)] });
  await s.ui.refresh();
  const card = cardOf(s, "agent_result");
  assert.equal(button(card, "验收通过"), undefined); assert.ok(button(card, "不通过…"));
  await click(openTask(s, task.title));
  assert.match(detail(s).textContent, /已暂停领取新任务/); assert.match(detail(s).textContent, /执行端报告失败/);
  assert.ok(s.calls.every(call => call.method === "GET"));
});

// The welcome, composer and inbox share one page. Only an explicit action submits a decision.
// 欢迎、输入和待办共用一页，只有明确操作才提交决定。
const showing = s => find(s.ui.element, "article").filter(item => !item.hidden);
const inClass = (root, name) => elements(root).find(item => item.className?.split(" ").includes(name));
const navigation = (s, label) => find(s.ui.element, "button").find(item => item.getAttribute("aria-label") === label);
const freeQuestion = (id, taskId) => {
  const item = question({ id, title: taskId });
  item.data.task.id = taskId;
  item.data.question.id = id;
  delete item.data.question.choices;
  return item;
};

test("welcome places the Q beside the brand and routes each authorized action once across all four locales", async () => {
  for (const language of ["zh-CN", "zh-TW", "ja", "en"]) {
    const document = documentFixture(), compose = document.createElement("footer");
    document.defaultView = { navigator: { language } };
    const drafts = [], opened = [];
    const welcome = createAssistantWelcome({ document, onPrompt: text => drafts.push(text), onAssign: (...args) => opened.push(args) });
    const group = inClass(welcome, "assistant-shortcuts");
    assert.ok(inClass(welcome, "product-mark"));
    assert.equal(inClass(welcome, "assistant-brand").textContent, "栖序");
    assert.equal(group.lang, language);
    assert.equal(find(welcome, "p").length, 0);
    assert.ok(group.getAttribute("aria-label"));
    compose.append(group);
    assert.deepEqual(group.children.map(item => item.dataset.kind), ["organize", "collect", "remind"]);
    welcome.setAvailable(true);
    const [single, swarm, note, reminder] = group.children;
    assert.deepEqual(group.children.map(item => item.dataset.kind), ["single", "swarm", "collect", "remind"]);
    assert.ok(group.children.every(item => item.type === "button" && item.textContent && !item.disabled));
    await click(single); await click(swarm);
    assert.deepEqual(opened, [["single", single], ["swarm", swarm]]);
    assert.equal(drafts.length, 0);
    await click(note); await click(reminder);
    assert.ok(drafts[0] && drafts[1] && drafts[0] !== drafts[1]);
    welcome.setAvailable(true, false, true);
    assert.equal(group.children[0], single);
    assert.ok(group.children.every(item => item.disabled));
    await click(single); await click(reminder);
    welcome.setAvailable(false, true);
    assert.equal(group.hidden, true);
    await click(swarm); await click(note);
    welcome.setAvailable(false);
    assert.equal(group.hidden, false);
    await click(single);
    assert.equal(opened.length, 2, "a detached assignment button cannot start an assignment");
    assert.equal(drafts.length, 2);
    assert.equal(group.children[1], note, "a reused button still writes to the live composer");
    await click(note);
    assert.equal(drafts[2], drafts[0]);
  }
});

test("the queue keeps one item visible, preserves focused text on reorder and refuses background submissions", async () => {
  const a = freeQuestion("question-one", "first"), b = freeQuestion("question-two", "second");
  const s = setup({ cards: [a, b] });
  assert.equal(s.ui.element.hidden, true);
  await s.ui.refresh();
  const first = showing(s)[0], box = field(first, "answer"), pager = inClass(s.ui.element, "assistant-pager");
  assert.equal(showing(s).length, 1);
  assert.equal(inClass(s.ui.element, "assistant-position").textContent, "1 / 2");
  box.value = "第一项的草稿"; box.focus(); box.listeners.get("input")();
  for (const extra of [{ keyCode: 229 }, { isComposing: true }, { defaultPrevented: true }, { repeat: true }]) {
    press(box, "Enter", { metaKey: true, ...extra });
  }
  s.state.cards = [planCard(), b, a];
  await s.ui.refresh();
  assert.equal(showing(s)[0], first);
  assert.equal(s.document.activeElement, box);
  assert.equal(inClass(s.ui.element, "assistant-position").textContent, "3 / 3");
  assert.equal(press(pager, "Home", { keyCode: 229 }).defaultPrevented, undefined);
  assert.equal(press(pager, "Home", { shiftKey: true }).defaultPrevented, undefined);
  assert.equal(showing(s)[0], first);
  assert.equal(press(pager, "Home").defaultPrevented, true);
  const approve = button(showing(s)[0], "批准并派发");
  assert.ok(approve);
  assert.ok(first.hidden && first.inert);
  await submit(find(first, "form")[0]); press(box, "Enter", { ctrlKey: true });
  await click(navigation(s, "下一条"));
  const second = showing(s)[0], other = field(second, "answer");
  assert.equal(other.value, "");
  other.value = "第二项的草稿"; other.listeners.get("input")();
  await click(approve);
  assert.equal(posted(s).length, 0);
  assert.equal(press(second, "ArrowRight").defaultPrevented, true);
  assert.equal(showing(s)[0], first);
  assert.equal(field(first, "answer").value, "第一项的草稿");
  assert.equal(press(pager, "ArrowRight").defaultPrevented, true);
  assert.equal(showing(s)[0].dataset.kind, "agent_plan");
  await click(navigation(s, "上一条"));
  assert.equal(showing(s)[0], first);
  press(pager, "ArrowLeft");
  assert.equal(showing(s)[0], second);
  assert.equal(field(second, "answer").value, "第二项的草稿");
  await submit(find(second, "form")[0]);
  assert.deepEqual(posted(s).map(({ path, json }) => [path, json]), [
    ["/api/v4/tasks/second/questions/question-two/answer", { answer: "第二项的草稿" }],
  ]);
});

test("new work takes priority over a passive update, but a person can still inspect that update", async () => {
  const quiet = proposal(); quiet.status = "uncertain"; quiet.actions = [];
  const s = setup({ cards: [quiet] });
  await s.ui.refresh();
  assert.equal(s.changes.at(-1)[0], 0);
  assert.equal(inClass(s.ui.element, "card-kind").textContent, "等待确认");
  assert.match(showing(s)[0].getAttribute("aria-label"), /等待确认/);
  s.state.cards = [quiet, planCard()];
  await s.ui.refresh();
  assert.equal(showing(s)[0].dataset.kind, "agent_plan");
  assert.equal(s.changes.at(-1)[0], 1);
  await click(navigation(s, "下一条"));
  await s.ui.refresh();
  assert.equal(showing(s)[0].dataset.kind, "workspace_action");
  assert.equal(find(showing(s)[0], "button").length, 0);
  s.ui.focus();
  assert.equal(showing(s)[0].dataset.kind, "agent_plan");
  assert.equal(posted(s).length, 0);
});

test("a receipt releases focus to the following article without arming its approval", async t => {
  const timers = heldTimers(t), first = planCard(), second = approval();
  const s = setup({ cards: [first, second] }); await s.ui.refresh();
  const approve = button(showing(s)[0], "批准并派发"), next = button(cardOf(s, "execution_approval"), "批准执行");
  approve.focus(); await click(approve);
  const done = showing(s)[0];
  assert.equal(done.dataset.done, "true"); assert.equal(s.document.activeElement, done);
  await click(next); press(done, "Enter", { repeat: true });
  assert.equal(posted(s).length, 1);
  timers.flush();
  assert.equal(showing(s).length, 1);
  assert.equal(s.document.activeElement, showing(s)[0]);
  assert.equal(inClass(s.ui.element, "assistant-pager"), undefined);
  press(showing(s)[0], "Enter", { repeat: true });
  await click(approve);
  assert.equal(posted(s).length, 1);
  assert.equal(next.disabled, false);
});

test("a deferred reveal cannot move focus to the wrong decision or a previously authorized page", async () => {
  const s = setup({ cards: [planCard(), question()] }), frames = [];
  s.document.defaultView = { requestAnimationFrame: draw => frames.push(draw) };
  await s.ui.refresh();
  assert.equal(s.ui.reveal("plan-a"), true);
  assert.equal(s.ui.reveal("q-a"), true);
  frames.shift()();
  assert.equal(s.document.activeElement, null);
  frames.shift()();
  assert.equal(s.document.activeElement, showing(s)[0]);
  assert.equal(showing(s)[0].dataset.kind, "agent_question");
  s.ui.reveal("plan-a");
  s.state.cards = [question()]; await s.ui.refresh();
  frames.shift()();
  assert.equal(showing(s)[0].dataset.kind, "agent_question");
  assert.equal(s.ui.reveal("plan-a"), false);
  assert.equal(posted(s).length, 0);
});

test("the plan preview shows each recipient and handoff while the full view preserves every frozen instruction", async () => {
  const model = swarmTask({ phase: "awaiting_approval", count: 3, deadline_at: 1200 });
  const goal = "比较本月调研与上月记录\n只用已公开的数据。";
  for (const [index, step] of model.steps.entries()) {
    step.prompt = goal + "\n\n本步骤要求：\n" + "只给成员 " + (index + 1) + " 的任务。\n" + "  <script>保持为文字</script>\n".repeat(8);
    step.acceptance = "复核 " + step.id;
  }
  const s = setup({ cards: [{ ...planCard(), data: { task: model }, title: model.title }], now: () => 1000 });
  await s.ui.refresh();
  const card = showing(s)[0], preview = inClass(card, "plan-review");
  assert.equal(inClass(card, "plan-goal").textContent, goal);
  assert.equal(part(preview, "plan-step").length, 4);
  assert.ok(part(preview, "plan-lines").every(item => item.hidden));
  assert.ok(part(preview, "plan-excerpt").every((item, i) => item.textContent.startsWith("只给成员 " + (i + 1))));
  assert.equal(find(card, "script").length, 0);
  const effect = inClass(card, "card-notice");
  assert.match(effect.textContent, /批准后将按计划把内容发给对应助手/);
  assert.match(effect.textContent, /任务期限/);
  assert.match(preview.textContent, /全部前序验收通过/);
  const toggle = button(preview, "查看完整派发内容");
  await click(toggle);
  assert.equal(toggle.getAttribute("aria-expanded"), "true");
  assert.ok(inClass(card, "plan-goal").hidden);
  assert.ok(part(preview, "plan-excerpt").every(item => item.hidden));
  for (const [i, line] of part(preview, "plan-lines").entries()) {
    assert.equal(line.hidden, false);
    assert.deepEqual(words(line, "assistant-prewrap"), [model.steps[i].prompt, model.steps[i].acceptance]);
  }
  await s.ui.refresh();
  assert.equal(showing(s)[0], card); assert.equal(toggle.getAttribute("aria-expanded"), "true");
  await click(toggle);
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  assert.equal(effect.hidden, false);
  assert.equal(posted(s).length, 0);
  await click(button(card, "批准并派发"));
  assert.deepEqual(posted(s).map(c => c.json), [{ revision: model.revision, plan_hash: model.plan_hash }]);
});

test("a parallel review follows its own evidence and preserves the rejection while another member advances", async () => {
  const model = swarmTask(), first = model.steps[0], second = model.steps[1];
  Object.assign(second, { state: first.state, delivery_stage: first.delivery_stage, can_accept: true, can_reject: true });
  Object.assign(second.attempt, {
    state: first.attempt.state, result_eligible: true, result_received_at: 120,
    result: { text: "第二份回报", outcome: "succeeded", artifacts: [] },
  });
  Object.assign(model.swarm.members[1], { stage: "awaiting_acceptance", next_action: "review_result", waiting_for: "acceptance" });
  model.swarm.received_step_ids.push(second.id); model.swarm.running_step_ids = [];
  model.delivery.evidence.push({ step_id: second.id, attempt_id: second.attempt.id, outcome: "succeeded", received_at: 120, late: false, artifact_count: 0 });
  const secondCard = { ...reviewCard(model), id: "review-b", data: { task: model, step: second, attempt: second.attempt } };
  const s = setup({ cards: [secondCard, statusCard(model), reviewCard(model)] });
  await s.ui.refresh();
  assert.equal(showing(s).length, 1);
  assert.match(showing(s)[0].textContent, /每日研究/);
  await click(navigation(s, "下一条"));
  const card = showing(s)[0], view = button(card, "查看证据");
  assert.match(card.textContent, /独立检查/);
  assert.match(card.textContent, /成功回报 2\/2 · 已验收 0\/2/);
  await click(view);
  assert.equal(s.shown.at(-1), "tasks");
  assert.equal(s.document.activeElement.className, "tl-receipt");
  assert.match(s.document.activeElement.parentElement.textContent, /第二份回报/);
  assert.ok(button(s.ui.tasks.element, "返回待办"));
  press(s.ui.tasks.element, "Escape");
  assert.equal(s.shown.at(-1), "chat");
  assert.equal(s.document.activeElement, view);
  await click(button(card, "不通过…"));
  const reason = field(card, "reason");
  reason.value = "第二位成员的表格需要补来源";
  first.state = first.delivery_stage = "accepted";
  first.can_accept = first.can_reject = false;
  model.swarm.accepted_step_ids = [first.id];
  model.delivery.step_id = second.id;
  s.state.cards = [statusCard(model), secondCard]; await s.ui.refresh();
  assert.equal(showing(s)[0], card);
  assert.match(card.textContent, /成功回报 2\/2 · 已验收 1\/2/);
  assert.equal(s.document.activeElement, reason);
  await submit(find(card, "form")[0]);
  assert.deepEqual(posted(s).map(c => c.json), [{ step_id: second.id, attempt_id: second.attempt.id,
    revision: model.revision, plan_hash: model.plan_hash, reason: "第二位成员的表格需要补来源" }]);
});

test("long evidence hides all clipped link targets and retains exact source and independent downloads", async () => {
  const model = deliveryTask("awaiting_acceptance"), result = model.steps[0].attempt.result;
  const text = "**结论** 本周已复核\n\n" + "详见本段\n".repeat(30) + "\n[链接](https://example.invalid/receipt) <img src=x>";
  result.text = text;
  const s = setup({ cards: [reviewCard(model), statusCard(model)] });
  await s.ui.refresh();
  const card = showing(s)[0], body = inClass(card, "assistant-result"), preview = inClass(card, "fold-preview");
  assert.ok(body.hidden); assert.equal(preview.hidden, false); assert.match(preview.textContent, /本周已复核/);
  assert.equal(find(body, "a").length, 0);
  await click(button(card, "展开全文"));
  assert.equal(s.document.activeElement, body);
  assert.ok(!body.hidden && preview.hidden); assert.equal(find(body, "a").length, 1);
  await click(button(card, "查看原文"));
  assert.equal(inClass(card, "assistant-original").textContent, text);
  assert.equal(find(body, "a").length, 0); assert.equal(find(body, "img").length, 0);
  await click(button(card, "排版阅读"));
  assert.equal(find(body, "a").length, 1);
  await click(button(card, "收起"));
  assert.equal(find(body, "a").length, 0);
  await click(inClass(card, "file"));
  assert.equal(s.downloads.length, 1);
  assert.equal(s.downloads[0][1], "核对表.csv");
  assert.equal(posted(s).length, 0);
});

test("the evidence preview keeps table cell and row boundaries without adding a second set of links", async () => {
  const model = deliveryTask("awaiting_acceptance");
  model.steps[0].attempt.result.text = "| 计数 | 差异 |\n| --- | --- |\n| 12 | 34 |\n| 56 | 78 |\n\n" + "证据说明\n".repeat(25);
  const s = setup({ cards: [reviewCard(model)] });
  await s.ui.refresh();
  const preview = inClass(showing(s)[0], "fold-preview");
  assert.match(preview.textContent, /计数 · 差异\n12 · 34\n56 · 78/);
  assert.doesNotMatch(preview.textContent, /12345678/);
});

test("an approval opened in another locale still shows the distinct instructions and shared environment", async () => {
  const model = swarmTask({ phase: "awaiting_approval" });
  for (const step of model.steps) step.prompt = "同一份目标\n\n本步骤要求：\n" + step.id + " 的独立要求";
  model.steps[0].shared_environment = true;
  const s = setup({ cards: [{ ...planCard(), data: { task: model } }], language: "en" });
  await s.ui.refresh();
  const card = showing(s)[0];
  assert.equal(inClass(card, "plan-goal").textContent, "同一份目标");
  assert.deepEqual(words(card, "plan-excerpt"), model.steps.map(step => step.id + " 的独立要求"));
  assert.match(card.textContent, /Shared environment/);
  await click(button(card, "Show all instructions"));
  assert.equal(s.document.activeElement, inClass(card, "plan-steps"));
  assert.deepEqual(part(card, "plan-lines").map(line => words(line, "assistant-prewrap")[0]), model.steps.map(step => step.prompt));
});

test("the mobile welcome takes two taps to bind a distinct connection, preserves text and attachments and confirms discard", async () => {
  const doc = documentFixture(), calls = [], questions = [];
  doc.defaultView = { navigator: { language: "zh-CN" }, matchMedia: () => ({ matches: true }) };
  const input = { text: "核对本周差异\n列出来源", files: 2, busy: false };
  const context = { principal: { id: "alice", authz_version: 1 }, space_id: "space-a", role: "member" };
  let confirmed = false;
  const api = async (path, options) => {
    calls.push([path, options?.method || "GET"]);
    if (path === "/api/v4/agents") return { agents: [
      ...agents.map(a => ({ ...a, name: "校对" })), { ...agents[0], id: "unavailable", availability: "offline" },
    ] };
    if (path === "/api/v3/members") return { members: [] };
    assert.fail(path);
  };
  const assignments = createChatAssignments({ document: doc, api, read: () => input,
    confirm: message => { questions.push(message); return confirmed; } });
  const welcome = createAssistantWelcome({ document: doc, onAssign: assignments.open, onPrompt: assert.fail });
  const group = inClass(welcome, "assistant-shortcuts");
  assignments.setContext(context); welcome.setAvailable(assignments.available());
  const open = group.children[0];
  await click(open);
  const dialog = find(doc.body, "dialog")[0], form = find(dialog, "form")[0];
  assert.ok(dialog.open && form);
  const suggestions = find(form, "button").filter(item => item.name === "choose_single");
  assert.deepEqual(suggestions.map(item => item.value), ["agent-a", "agent-b"]);
  assert.equal(doc.activeElement, suggestions[0]);
  assert.match(suggestions[1].textContent, /agent-b/);
  assert.equal(field(form, "prompt").value, input.text);
  assert.equal(inClass(dialog, "assignment-media").hidden, false);
  assert.match(inClass(dialog, "assignment-media").textContent, /只带入文字/);
  await click(suggestions[1]);
  assert.equal(field(form, "seat_single").value, "agent-b");
  assert.equal(doc.activeElement, field(form, "preview"));
  assert.equal(find(form, "button").filter(item => item.name === "choose_single").length, 0);
  assert.deepEqual(calls, [["/api/v4/agents", "GET"], ["/api/v3/members", "GET"]]);
  const discard = field(dialog, "discard_draft");
  await click(discard);
  assert.match(questions[0], /丢弃.*未提交/); assert.ok(dialog.open && assignments.hasDraft());
  confirmed = true; await click(discard);
  assert.equal(dialog.open, false); assert.equal(assignments.hasDraft(), false);
  assert.equal(doc.activeElement, open);
  assert.deepEqual(input, { text: "核对本周差异\n列出来源", files: 2, busy: false });
  assignments.destroy();
});

test("assignment retry reuses the live draft and an authorization loss disables every detached opener", async () => {
  const doc = documentFixture(), calls = [], input = { text: "第一行\n第二行", files: 0 };
  const context = { principal: { id: "alice", authz_version: 1 }, space_id: "space-a", role: "member" };
  let failed = true;
  const api = async (path, opts) => {
    calls.push([path, opts?.method || "GET"]);
    if (path === "/api/v4/agents" && failed) throw Error("offline");
    return path === "/api/v4/agents" ? { agents } : { members: [] };
  };
  const assignments = createChatAssignments({ document: doc, api, read: () => input, confirm: () => false });
  const opener = doc.createElement("button");
  await assignments.open("swarm", opener);
  assignments.setContext(context);
  await assignments.open("invalid", opener);
  assert.equal(calls.length, 0);
  await assignments.open("swarm", opener);
  const dialog = find(doc.body, "dialog")[0], retry = button(dialog, "重试");
  assert.equal(doc.activeElement, retry);
  assert.equal(retry.hidden, false); assert.equal(find(dialog, "form").length, 0);
  failed = false; await click(retry);
  const form = find(dialog, "form")[0];
  assert.equal(field(form, "prompt").value, input.text);
  assert.equal(field(form, "task_kind").value, "swarm");
  assert.ok(retry.hidden);
  assignments.account({ ...context, principal: { id: "alice", authz_version: 2 } });
  assert.equal(assignments.available(), false); assert.equal(dialog.open, false);
  assert.equal(find(dialog, "form").length, 0);
  await click(retry); await assignments.open("single", opener);
  assert.equal(calls.length, 4);
  assert.ok(calls.every(([, method]) => method === "GET"));
  assignments.destroy();
});

test("a private cross-space computer review never attaches to a local task with a matching id", async () => {
  const card = approval();
  card.data.space_id = "other-space";
  card.data.job.approver_id = "alice";
  const local = computerTask("wait", "running");
  const foreign = taskCard("foreign-task"); foreign.data.task.space_id = "other-space";
  const s = setup({ respond: path => path === "/api/assistant/cards" ? {
    principal: { id: "alice", is_admin: true }, space_id: "space-a", role: "owner", cards: [local, card, foreign],
  } : undefined });
  await s.ui.refresh();
  assert.deepEqual(titles(section(s, "active")), [local.title]);
  assert.deepEqual(titles(section(s, "needs")), [card.title]);
  assert.match(section(s, "needs").textContent, /来自其他空间/);
  assert.match(showing(s)[0].textContent, /来自其他空间 · other-space/);
  assert.equal(s.calls.some(c => c.path === "/api/v3/members"), false);
  await click(button(showing(s)[0], "批准执行"));
  assert.deepEqual(posted(s).map(item => item.json), [{
    space_id: "other-space", job_id: "j1", plan_hash: card.data.plan_hash, allowed: true,
  }]);
});

test("contradictory legacy job, question and generation fields never authorize a decision", async () => {
  const staleJob = approval();
  staleJob.data.job.id = "another-job";
  const staleQuestion = freeQuestion("execution-q", "computer");
  staleQuestion.kind = "execution_question";
  staleQuestion.data.question.task_revision = staleQuestion.data.task.revision - 1;
  const staleReview = resultCard();
  staleReview.data.task.steps[0].current_attempt = "new-attempt";
  const staleAnswer = freeQuestion("agent-q", "agent");
  staleAnswer.data.question.attempt_id = "stale";
  staleAnswer.data.task.steps[0].current_attempt = "current";
  for (const [card, action] of [[staleJob, "approve"], [staleQuestion, "answer"], [staleReview, "accept"], [staleAnswer, "answer"]]) {
    assert.throws(() => nativeCardRequest(card, action, { answer: "A" }), /变化/);
    const s = setup({ cards: [card] }); await s.ui.refresh();
    assert.equal(s.changes.at(-1)[0], 0);
    assert.equal(inClass(showing(s)[0], "primary"), undefined);
    assert.equal(posted(s).length, 0);
  }
});
