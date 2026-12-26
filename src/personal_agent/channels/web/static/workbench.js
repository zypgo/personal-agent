import { RequestScope, buildTaskRequest, buildStepRequest, buildAnswerRequest } from "./query.js";
import { boundAPI } from "./api.js";
import { canManageMemory, createAgentMark, createProductIcon, createProductShell, createTaskGlyph } from "./product-shell.js";
import { parsePairingLink, agoLabel } from "./format.js";
import { executionThread, taskLocale, taskText, toneOf } from "./task-model.js";
// API boundaries are documented in workbench.d.ts. No credential is stored in browser storage.
// API 边界记录在 workbench.d.ts 里。浏览器存储里不保存任何凭据。
/** @typedef {{id:string, display_name:string, is_admin:boolean, authz_version?:number}} Principal */
/** @typedef {{id:string,name:string,kind:'personal'|'project',owner_id?:string}} Space */
/** @typedef {import('./workbench').IdentityResponse} Me */
/** @typedef {import('./workbench').Task} Task */

/** @typedef {{space_name:string,role:string,invited_by:string,expires_at:number,already_member:boolean}} InvitePreview */
/** @typedef {{ok:boolean,recovery_code:string|null,created:boolean,joined:boolean,space:Space,role:string}} Enrollment */
const hostLocale = taskLocale(document);
const hostLabel = (zh,tw,en,ja) => ({"zh-TW":tw,en,ja})[hostLocale] || zh;
const WORKSPACE_TABS = {
  tasks:hostLabel("任务","任務","Tasks","タスク"),knowledge:hostLabel("知识库","知識庫","Knowledge","ナレッジ"),
  agents:hostLabel("助手与连接","助手與連線","Assistants & connections","アシスタントと接続"),
  spaces:"项目与成员",devices:"设备与账号",
};
const viewLabels = {
  collaboration:hostLabel("助手协作","助手協作","Assistant tasks","アシスタント"),
  computer:hostLabel("电脑任务","電腦任務","Computer tasks","コンピュータ"),
};
const knowledgeLabels = {
  notes:hostLabel("笔记","筆記","Notes","ノート"),
  memory:hostLabel("记忆","記憶","Memory","メモリ"),
};
const newNoteLabel = hostLabel("新建笔记","新增筆記","New note","新規ノート");
const memoryCopy = {
  find:hostLabel("搜索记忆","搜尋記憶","Search memories","メモリを検索"),
  loading:hostLabel("正在读取记忆…","正在讀取記憶…","Loading memory…","メモリを読み込んでいます…"),
  failed:hostLabel("无法读取记忆，请刷新重试。","無法讀取記憶，請重新整理。","Refresh to try loading memory again.","メモリを読み込めません。更新してください。"),
  reload:hostLabel("刷新后重新查看记忆。","重新整理後查看記憶。","Refresh to view your memories again.","更新してメモリを表示してください。"),
  held:hostLabel("请先完成编辑或核对上次写入，再刷新。","請先完成編輯或核對上次寫入，再重新整理。","Finish editing or check your last save before refreshing.","編集を終えるか、前回の保存結果を確認してから更新してください。"),
  verify:hostLabel("请联网后刷新，重新确认账号。","請連線後重新整理，重新確認帳號。","Reconnect and refresh to verify your account.","接続後に更新し、アカウントを確認してください。"),
  leave:hostLabel("离开会清除本页未保存的记忆草稿。写入结果不明时，请先重读核对。","離開會清除未儲存的記憶草稿。寫入結果不明時，請先重新讀取核對。","Leaving discards your memory draft. If a save is unconfirmed, read it again first.","このページを離れると下書きが消えます。保存結果が不明な場合は先に再読み込みしてください。"),
  discard:hostLabel("放弃草稿","捨棄草稿","Discard draft","下書きを破棄"),
  switch:hostLabel("切换空间会清除尚未提交的内容。","切換空間會清除尚未送出的內容。","Switching spaces discards unsaved changes.","スペースを切り替えると未保存の内容が消えます。"),
  switchAction:hostLabel("切换空间","切換空間","Switch space","スペースを切り替える"),
};
function routeFromLocation(href = location.href) {
  const params = new URL(href).searchParams;
  const requested = params.get("tab");
  const space = params.get("space") || "";
  const memory = requested === "knowledge" && params.get("view") === "memory" &&
    params.getAll("tab").length === 1 && params.getAll("view").length === 1 &&
    (!params.has("space") || (space.trim() && params.getAll("space").length === 1));
  return {
    space,tab:Object.hasOwn(WORKSPACE_TABS,requested) ? requested : "tasks",
    taskView:params.get("view") === "computer" ? "computer" : "collaboration",
    knowledgeView:memory ? "memory" : "notes",
  };
}
/** @type {{me:Me|null,space:string,tab:string,taskView:string,knowledgeView:string,epoch:number,pendingInvite:string,invite:InvitePreview|{unavailable:true}|null,taskId:string|null}} */
const state = {me:null,...routeFromLocation(),epoch:0,pendingInvite:"",invite:null,taskId:null};
const $ = (id) => /** @type {HTMLElement} */ (document.getElementById(id));
const input = (id) => /** @type {HTMLInputElement} */ (document.getElementById(id));
const form = (id) => /** @type {HTMLFormElement} */ (document.getElementById(id));
const field = (f, name) => /** @type {HTMLInputElement|HTMLTextAreaElement|HTMLSelectElement} */ (f.elements.namedItem(name));
const statuses = {awaiting_approval:"等待审批",queued:"等待执行设备",submitting:"正在交接",admitted:"设备已接收",running:"正在执行",collecting:"正在收集成果",succeeded:"已完成",failed:"执行失败",cancel_requested:"取消待确认",cancelled:"已取消",uncertain:"执行结果待核查",expired:"已过期",rejected:"已拒绝",waiting_for_runner:"等待设备上线",waiting_input:"等待补充信息"};
const terminal = new Set(["succeeded","failed","cancelled","expired","rejected"]);
let refreshing = false;
let resuming = false;
let productShell = null;
let refreshSerial = 0;
const reads = {tasks:0,members:0,devices:0,reviews:0};
const signatures = new Map();
let taskItems = [], taskFilter = false, memberItems = [];
const reviewableTasks = new Map();
let taskEdits = 0;
let pendingDecision = null;
let panelReady = Promise.resolve();
const canWrite = () => ["member","owner"].includes(state.me?.role);
const activeSpace = () => state.me?.spaces?.find(space => space.id === state.space);
const managesMembers = () => state.me?.role === "owner" && activeSpace()?.kind === "project";
function hasPrivateVault() {
  const me = state.me, space = activeSpace();
  return me?.principal?.id === "owner" && me.principal.is_admin === true && me.role === "owner" &&
    state.space === "personal-owner" && me.space_id === state.space && space?.kind === "personal" &&
    (space.owner_id === undefined || space.owner_id === me.principal.id);
}
const identity = () => [state.epoch,state.space,state.me?.principal?.id,state.me?.principal?.authz_version,state.me?.role,state.me?.principal?.is_admin].join(":");
let pageExpired = false;
let transfer = null;
const openLogAttempts = new Set();
let orchestration = null;
let orchestrationLoading = null;
let vault = null;
let vaultLoading = null;
let obsidian = null;
let openingObsidian = null;
let memoryVisit = null;
let mcpRead = null;
let privatePending = false;
let heldRequests = null;
let windowBlurred = false;
let suspension = 0;
let viewGeneration = 0;
const memorySelected = () => state.tab === "knowledge" && state.knowledgeView === "memory";
const visibleOnline = () => !document.hidden && globalThis.navigator?.onLine !== false;
const privateReady = () => !privatePending && visibleOnline();
const canReadMcp = () => state.tab === "agents" && hasPrivateVault() && canManageMemory(state);
const privateWriting = () => Boolean(obsidian?.isWriting?.() || memoryVisit?.ui?.isWriting());
const artifactUrls = new Set();

// Consume the fragment before doing any network work. It never enters storage or an API URL.
// 在做任何网络工作之前，先把 URL 片段取走。它绝不进入存储或 API 的 URL。
const fragment = new URLSearchParams(location.hash.slice(1));
state.pendingInvite = fragment.get("invite") || "";
// The fragment never goes to the server. Re-select only after the space's authorized list is loaded.
// 片段不会发送给服务端，只在对应空间已加载授权列表后定位。
let linkedTask = !state.pendingInvite && state.tab==="tasks" && state.taskView==="collaboration" && fragment.get("task")
  ? {id:fragment.get("task"),space:state.space,timeline:fragment.get("timeline")==="1"} : null;
// Pairing belongs to the chat's login route. Do not silently erase its one-time credential
// when a copied link was opened from the workspace instead of the home page.
// 配对属于聊天页的登录流程。复制来的链接如果是在工作台、而不是首页打开的，不能悄悄把里面那个
// 一次性凭据抹掉。
function forwardPairingLink() {
  if (!new URLSearchParams(location.hash.slice(1)).has("pair")) return false;
  const target = "/" + location.hash;
  history.replaceState(null,"",location.pathname + location.search);
  location.replace(target);
  return true;
}
const pairingRedirect = forwardPairingLink();
if (!pairingRedirect && location.hash) history.replaceState(null,"",location.pathname + location.search);

function node(tag, text = "", className = "") {
  const result = document.createElement(tag);
  if (text) result.textContent = text;
  if (className) result.className = className;
  return result;
}
function icon(name) { return createProductIcon(document,name); }
function workButton(text, className = "ghost") {
  const button = node("button",text,className);
  button.type = "button";
  return button;
}
function ask(detail, action = "继续", destructive = true) {
  if (pendingDecision || pageExpired || (state.me && !privateReady())) return false;
  const dialog = $("workspace-confirm");
  if (dialog?.tagName !== "DIALOG" || !dialog.showModal) return Boolean(globalThis.confirm?.(detail));
  const where = identity();
  const accept = $("confirm-accept"), cancel = $("confirm-cancel");
  $("confirm-title").textContent = action + (hostLocale === "en" ? "?" : "？");
  $("confirm-detail").textContent = detail;
  accept.textContent = action;
  accept.className = destructive ? "danger" : "primary";
  return new Promise(resolve => {
    const finish = approved => {
      if (pendingDecision !== finish) return;
      pendingDecision = null;
      dialog.oncancel = dialog.onclose = accept.onclick = cancel.onclick = null;
      if (dialog.open) dialog.close();
      $("confirm-detail").textContent = $("confirm-title").textContent = "";
      resolve(approved && where === identity());
    };
    pendingDecision = finish;
    cancel.onclick = () => finish(false);
    accept.onclick = () => finish(true);
    dialog.oncancel = event => { event.preventDefault(); finish(false); };
    dialog.onclose = () => { if (!dialog.open) finish(false); };
    dialog.showModal();
    cancel.focus();
  });
}
function unchanged(id, data) {
  const next = JSON.stringify(data);
  if (signatures.get(id) === next) return true;
  signatures.set(id,next);
  return false;
}
function focusControl(control) {
  if (!control || control.disabled || control.closest?.("[hidden]") || control.getClientRects?.().length === 0) return false;
  control.focus?.({preventScroll:true});
  control.scrollIntoView?.({block:"nearest"});
  return true;
}
let noticeTimer = 0;
function notice(text, error = false) {
  if(typeof clearTimeout === "function") clearTimeout(noticeTimer);
  $("notice").textContent = text;
  $("notice").className = error ? "notice error" : "notice";
  $("notice").hidden = !text;
  $("notice-bar").hidden = !text;
  // Good news says its piece and leaves; anything that went wrong stays until it is dealt with.
  // 好消息说完就走；出了问题的，一直留着，直到处理掉。
  if(text && !error && typeof setTimeout === "function") noticeTimer = setTimeout(() => notice(""), 6000);
}
// The server answers a dead invitation or recovery code with one plain sentence, whatever the
// reason (it must not tell a guesser which part was wrong). Here it is put in the person's words.
// 对一个失效的邀请或恢复码，服务器不管原因是什么，都只回答一句平实的话（它不能告诉猜的人，是哪一部
// 分错了）。这里把它换成这个人自己的话。
const DEAD_CODE = "Invitation is unavailable.";
const TOO_MANY_INVITES = "Too many unused invitations; use or revoke an existing invitation.";
function readable(error) {
  if(error?.message === "Keep at least one active project owner.") return "项目至少要有一名负责人。请先指定另一位负责人。";
  if(error?.status === 0 || error instanceof TypeError) return "没收到服务器的回复，操作可能已经生效，请刷新看看。";
  if(error?.status === 409) return "内容已经变化，请刷新后再试。填写的内容还在。";
  if(error?.status === 422) return "请检查填写的内容后再提交。";
  if(error?.status === 429) return "试得有点频繁了，过一分钟再试。";
  if(error?.status === 403 && error.about === "pairing") return "这条配对链接无效、已过期或已经使用。请重新生成本人设备配对链接。";
  if(error?.status === 400 && error.message === DEAD_CODE) return error.about === "recovery" ? "恢复码不对，或者已经用过了。" : "这条邀请已经失效：用过了，或者超过 24 小时。请让邀请你的人重新发一条。";
  if(error?.status === 400 && error.message === TOO_MANY_INVITES) return "还没用的邀请太多了。等对方用掉，或者到“项目与成员”页点“撤销还没用的邀请”，再生成新的。";
  if(error?.status === 401 || error?.status === 403) return "没有权限，请重新登录或换个空间。";
  return error instanceof Error ? error.message : "操作未完成，请重试。";
}
function run(action) { Promise.resolve().then(action).catch(error => {
  if (error?.name === "AbortError") return;
  notice(readable(error),true);
}); }
function date(value) {
  if (!value) return "";
  const result = new Date(Number(value) > 1e12 ? Number(value) : Number(value) * 1000);
  return Number.isNaN(result.getTime()) ? "" : result.toLocaleString("zh-CN",{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});
}
function badge(value) {
  const result = node("span",statuses[value] || value || "等待处理","badge");
  if (value === "succeeded") result.classList.add("good");
  if (value === "awaiting_approval") result.classList.add("wait");
  if (["failed","uncertain","rejected"].includes(value)) result.classList.add("bad");
  return result;
}
function empty(container, text) { container.replaceChildren(node("p",text,"empty")); }
async function openWorkspace() {
  $("workspace-loading").hidden=false;$("workspace-error").hidden=true;notice("");
  try {if(await loadMe()) await refresh();}
  catch(error) {if(error?.name!=="AbortError" && !state.me) $("workspace-error").hidden=false;throw error;}
  finally {$("workspace-loading").hidden=true;}
}
function scopedUrl(path) {
  const url = new URL(path,location.origin);
  for (const key of ["page_context","chat_generation","switch_to"]) url.searchParams.delete(key);
  if (state.space) url.searchParams.set("space",state.space);
  return url.pathname + url.search + url.hash;
}
function workspaceUrl() {
  const url=new URL(scopedUrl("/workspace"),location.origin);
  url.searchParams.set("tab",state.tab);
  if(state.tab==="tasks" && state.taskView==="computer") url.searchParams.set("view","computer");
  if(memorySelected()) url.searchParams.set("view","memory");
  return url.pathname + url.search;
}
function updateRoute(mode="replace") {
  const path=workspaceUrl();
  if(mode==="push" && location.pathname + location.search !== path) history.pushState(null,"",path);
  else history.replaceState(null,"",path);
}
function hasDrafts(except=null) {
  return Boolean(privateWriting() || memoryVisit?.ui?.hasDraft() || obsidian?.hasDraft() ||
    [...$("workspace").querySelectorAll('form[data-dirty="1"],form[data-busy="1"]')].some(item=>item!==except));
}
const forms = {
  "space-create": ["space-form", "space-form", "name", "space-cancel"],
  "invite-member": ["member-invite-card", "invite-form", "role", "invite-cancel"],
  "pair-device": ["device-pair-form", "device-pair-form", "label", "pair-cancel"],
  "computer-create": ["task-compose", "task-form", "title", "computer-cancel"],
};
function showForm(id, open, moveFocus = true) {
  const [container, formId, first] = forms[id];
  const trigger = $(id);
  if (open && (!state.me || trigger.hidden || trigger.disabled)) return false;
  $(container).hidden = !open;
  trigger.setAttribute("aria-expanded",String(open));
  if (moveFocus) focusControl(open ? field(form(formId),first) : trigger);
  return true;
}
async function discardForm(id) {
  const editor = form(forms[id][1]);
  if (editor.dataset.busy) return;
  if (editor.dataset.dirty && !await ask("尚未提交的内容将被清除。","放弃填写")) return;
  editor.reset();
  delete editor.dataset.dirty;
  delete editor.dataset.requestId;
  for (const details of editor.querySelectorAll("details")) details.open = false;
  showForm(id,false);
}
function wireForm(id) {
  const [container, formId,, cancel] = forms[id];
  $(id).addEventListener("click", () => showForm(id,$(container).hidden));
  $(cancel).addEventListener("click", () => run(() => discardForm(id)));
  form(formId).addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing || event.defaultPrevented || event.keyCode === 229) return;
    if (event.target?.tagName === "SELECT") return;
    event.preventDefault();
    showForm(id,false);
  });
}
function maskPrivateFields() {
  for (const control of $("channel-bindings-list").querySelectorAll("button")) {
    if (control.getAttribute("aria-expanded") === "true") control.click();
  }
  $("vault-howto").open = false;
  $("vault-howto-body").querySelector('[aria-expanded="true"]')?.click();
  if ($("secret-dialog").open) showSecretValue(false);
}
function renderSpaces() {
  const others = (state.me?.spaces || []).filter(item => item.id !== state.space);
  $("other-spaces").hidden = !others.length;
  const rows = others.map(space => {
    const control = workButton("","space-row");
    control.append(icon(space.kind === "project" ? "spaces" : "lock"),node("span",spaceLabel(space)),icon("chevron"));
    const where = identity();
    control.addEventListener("click", () => {
      if (where === identity() && state.me?.spaces?.some(item => item.id === space.id)) run(() => switchSpace(space.id));
    });
    return control;
  });
  $("spaces-list").replaceChildren(...rows);
}
function labelTaskNavigation() {
  const chat = $("header-chat-link");
  const resume = hostLabel("继续对话","繼續對話","Back to chat","チャットに戻る");
  chat.lang = hostLocale;
  chat.querySelector("span").textContent = chat.title = resume;
  chat.setAttribute("aria-label",resume);
  for (const tab of ["tasks","agents"]) {
    const title = $("panel-" + tab).querySelector("h1");
    title.lang = hostLocale;
    title.textContent = WORKSPACE_TABS[tab];
    if (tab === "agents" && hostLocale === "ja") {
      title.setAttribute("aria-label",WORKSPACE_TABS[tab]);
      title.replaceChildren("アシスタント",node("span","と接続","agent-title-extra"));
    }
    const refresh = $("refresh-" + tab);
    refresh.lang = hostLocale;
    refresh.title = tab === "tasks" ? taskText("refresh",hostLocale) :
      hostLabel("刷新助手","重新整理助手","Refresh assistants","アシスタントを更新");
    refresh.setAttribute("aria-label",refresh.title);
  }
  const group = document.querySelector(".task-switch");
  group.lang = hostLocale;
  group.setAttribute("aria-label",hostLabel("任务类型","任務類型","Task types","タスクの種類"));
  for (const [view,label] of Object.entries(viewLabels)) $("task-view-" + view).textContent = label;
}
function labelPrivateViews() {
  $("confirm-cancel").textContent = hostLabel("取消","取消","Cancel","キャンセル");
  $("knowledge-title").textContent = WORKSPACE_TABS.knowledge;
  $("knowledge-new").textContent = newNoteLabel;
  $("knowledge-switch").setAttribute("aria-label",WORKSPACE_TABS.knowledge);
  for (const [name,label] of Object.entries(knowledgeLabels)) $("knowledge-view-" + name).textContent = label;
  for (const id of ["knowledge-title","knowledge-switch","memory-load","knowledge-new","mcp-panel","confirm-cancel"]) $(id).lang = hostLocale;
  for (const [id,label] of [
    ["refresh-knowledge",hostLabel("刷新知识库","重新整理知識庫","Refresh knowledge","ナレッジを更新")],
    ["mcp-refresh",hostLabel("重新读取 MCP 状态","重新讀取 MCP 狀態","Reload MCP status","MCP の状態を再読み込み")],
  ]) {
    $(id).lang = hostLocale;
    $(id).title = label;
    $(id).setAttribute("aria-label",label);
  }
  $("mcp-label").textContent = mcpCopy.label;
}
function paintPrivateViews() {
  const allowed = canManageMemory(state);
  const selected = memorySelected() && allowed;
  $("panel-knowledge").dataset.knowledgeView = selected ? "memory" : "notes";
  $("knowledge-switch").hidden = !allowed;
  for (const name of Object.keys(knowledgeLabels)) {
    const tab = $("knowledge-view-" + name);
    const active = (name === "memory") === selected;
    tab.setAttribute("aria-selected",String(active));
    tab.tabIndex = active ? 0 : -1;
  }
  $("knowledge-notes").hidden = selected;
  $("knowledge-memory").hidden = !selected || !privateReady();
  if (!selected) memoryMessage("");
  else if (!privateReady()) memoryMessage(memoryCopy.verify);
  $("open-obsidian").hidden = selected || !hasPrivateVault();
  $("knowledge-new").hidden = selected || !canWrite() || vault?.state.status?.enabled === false;
  $("mcp-panel").hidden = !canReadMcp();
}
let shownPanel="";
function showPanel({focus=false}={}) {
  const epoch = state.epoch;
  const apply=()=>{
    if (epoch !== state.epoch) return;
    for(const name of Object.keys(WORKSPACE_TABS)) $("panel-" + name).hidden=name!==state.tab;
    paintPrivateViews();
    for(const name of ["collaboration","computer"]) {
      const active=state.taskView===name;
      $(name + "-tasks").hidden=!active;
      const tab = $("task-view-" + name);
      tab.classList.toggle("selected",active);
      tab.setAttribute("aria-selected",String(active));
      tab.tabIndex = active ? 0 : -1;
    }
    document.title=`${WORKSPACE_TABS[state.tab]} · 栖序`;
    $("masthead-title").textContent=WORKSPACE_TABS[state.tab];
    productShell?.setActive(state.tab);
    if(focus) {
      globalThis.scrollTo?.({top:0,behavior:"instant"});
      $("panel-" + state.tab).querySelector("h1")?.focus({preventScroll:true});
    }
  };
  // Changing page cross-fades where the browser can do it; everywhere else, and for people who
  // asked for less motion, the switch is immediate exactly as before.
  // 页面切换时，在浏览器能做的地方用交叉淡入淡出；其他地方，以及要求减少动效的人，切换像以前一样立
  // 刻完成。
  const key=state.tab + ":" + (state.tab==="tasks" ? state.taskView : "");
  const animate=shownPanel && shownPanel!==key && typeof document.startViewTransition==="function" && !(typeof matchMedia==="function" && matchMedia("(prefers-reduced-motion: reduce)").matches);
  shownPanel=key;
  if(!animate) {apply();panelReady=Promise.resolve();return;}
  const transition=document.startViewTransition(apply);
  panelReady=transition?.updateCallbackDone?.catch?.(()=>{}) || Promise.resolve();
  for(const name of ["ready","finished","updateCallbackDone"]) transition?.[name]?.catch?.(()=>{});
}
// Navigation carries the destination only. API calls belong to the first verified page,
// including callers in lazy modules and the independent memory request scope.
// 链接只带目的地。所有接口固定到首次核准的页面，包括按需模块与记忆的独立请求域。
const signInPaths = new Set(["/api/v3/me","/api/pair","/api/v3/recover","/api/v3/enroll","/api/v3/invites/preview"]);
const interrupted = () => new DOMException("Inactive workspace","AbortError");
const switchPath = target => "/api/v3/me?switch_to=" + encodeURIComponent(target);
function requestUrl(path) {
  if (pageExpired) throw interrupted();
  if (transfer) {
    if (path !== "/api/v3/me") throw interrupted();
    const {from,target} = transfer;
    return boundAPI(from.space_id === target ? path : switchPath(target),from.space_id,from.page_context);
  }
  if (!state.me) {
    if (!signInPaths.has(path)) throw interrupted();
    return scopedUrl(path);
  }
  if (state.me.space_id !== state.space || (path !== "/api/v3/me" && !privateReady())) throw interrupted();
  const url = new URL(path,location.origin);
  if (url.searchParams.has("chat_generation") ||
      (url.searchParams.has("switch_to") && url.pathname !== "/api/v3/me")) throw interrupted();
  return boundAPI(path,state.space,state.me.page_context);
}
const requestOptions = {
  resolve: requestUrl,
  fetcher: (...args) => fetch(...args),
  onAccessLost: status => {
    if (!state.me && !transfer) return;
    if (status === 401) showLogin(); else expirePage();
  },
};
const requests = new RequestScope(requestOptions);
// A POST settling in the old view must not cancel the GET used to verify the visible page.
// 原视图写请求的收尾不能取消前台核验身份的 GET。
const identityRequests = new RequestScope(requestOptions);
async function api(path, options = {}) {
  if (state.me && !privateReady()) throw interrupted();
  const epoch = state.epoch;
  let result, failure;
  try {
    result = await requests.request(path, {method:options.method, json:options.body, signal:options.signal});
  } catch (error) {
    if (error?.name === "AbortError" || error?.status === 401 || error?.status === 403) throw error;
    failure = error;
  }
  while (heldRequests && epoch === state.epoch) await heldRequests.ready;
  if (epoch !== state.epoch || options.signal?.aborted) throw interrupted();
  if (failure) throw failure;
  return result;
}
function cancelRequests() {
  state.epoch += 1;
  identityRequests.clear();
  requests.clear();
  memoryVisit?.scope.clear();
  releaseRequests();
}
function memoryMessage(text) {
  $("memory-load").textContent = text;
  $("memory-load").hidden = !text;
}
function releaseMemory(visit) {
  if (!visit?.paused) return;
  if (visit === memoryVisit) $("knowledge-memory").replaceChildren(...visit.content);
  visit.content = null;
  visit.paused = null;
  visit.resume();
  visit.resume = null;
}
function clearMemory() {
  const visit = memoryVisit;
  memoryVisit = null;
  releaseMemory(visit);
  visit?.scope.dispose();
  visit?.ui?.clear();
  const root = $("knowledge-memory");
  root.replaceChildren();
  root.hidden = true;
  root.removeAttribute("aria-busy");
  memoryMessage("");
}
// Each visit owns its requests. Finishing a memory POST cannot cancel a new panel's GET or /me.
// 每次进入记忆页独立管理请求，记忆查询结束不会取消新页面或身份核验的读取。
async function loadMemory(force) {
  if (!memorySelected() || !canManageMemory(state)) return;
  if (!privateReady()) { memoryMessage(memoryCopy.verify); return; }
  if (memoryVisit?.loading || memoryVisit?.ui?.isWriting() || (memoryVisit?.ui && !force)) return;
  if (memoryVisit?.ui?.hasDraft()) { notice(memoryCopy.held); return; }
  const where = identity();
  const root = $("knowledge-memory");
  if (!memoryVisit) {
    const scope = new RequestScope(requestOptions);
    scope.setContext(where);
    memoryVisit = {scope,ui:null,loading:false};
  }
  const visit = memoryVisit;
  const current = () => visit === memoryVisit && where === identity() && memorySelected() &&
    canManageMemory(state) && privateReady();
  const getContext = () => current() ? {me:state.me,space:state.space,epoch:state.epoch} : null;
  // Keep a late result behind the identity check. Never retry a write on reconnect.
  // 等重新核验身份后再交付晚回执。恢复联网不重发写入。
  const verified = async work => {
    try { return await work; }
    finally { while (visit.paused) await visit.paused; }
  };
  const confirm = async (...args) => {
    if (!current()) return false;
    const generation = viewGeneration;
    return await verified(ask(...args)) && generation === viewGeneration && current();
  };
  const memoryApi = async (path,{method="GET",body,signal}={}) => {
    if (!current()) throw new DOMException("Inactive view","AbortError");
    const query = path === "/api/v3/memory/query" && ["list","open"].includes(body?.action);
    const write = path === "/api/v3/memory/write" &&
      ["preference","create","correct","pause","delete"].includes(body?.action) && !Object.hasOwn(body,"source");
    if (!(method === "GET" && path === "/api/v3/memory" && body === undefined) &&
        !(method === "POST" && (query || write))) {
      throw new Error(memoryCopy.failed);
    }
    // Another tab can change an entry while a read is pending. Resolve an outstanding
    // write once, but don't surface an old list or detail after coming back.
    // 别页可能已改动记忆。写回执只处理一次，恢复时不回填旧列表或详情。
    const started = suspension;
    const result = await verified(visit.scope.request(path,{method,json:body,signal}));
    if (!current() || (!write && started !== suspension)) throw interrupted();
    return result;
  };
  visit.loading = true;
  root.setAttribute("aria-busy","true");
  memoryMessage(visit.ui ? "" : memoryCopy.loading);
  try {
    if (!visit.ui) {
      const {createMemoryUI} = await verified(import("./memory.js"));
      if (!current()) return;
      visit.ui = createMemoryUI({document,root,api:memoryApi,getContext,confirm});
    }
    memoryMessage("");
    await visit.ui.load();
  } catch (error) {
    if (current() && error?.name !== "AbortError") memoryMessage(memoryCopy.failed);
  } finally {
    visit.loading = false;
    if (visit === memoryVisit) root.removeAttribute("aria-busy");
  }
}
const mcpCopy = {
  label:hostLabel("MCP 连接","MCP 連線","MCP connections","MCP 接続"),
  loading:hostLabel("读取中…","讀取中…","Loading…","読み込み中…"),
  unknown:hostLabel("状态未知","狀態未知","Status unknown","状態不明"),
  retry:hostLabel("暂时无法读取状态，请稍后重试。","暫時無法讀取狀態，請稍後再試。","Couldn’t read the status. Try again later.","状態を取得できません。しばらくしてから再試行してください。"),
  capabilities:hostLabel("已授权能力","已授權能力","Authorized capabilities","許可済みの機能"),
  states:{
    unconfigured:hostLabel("未配置","未設定","Not configured","未設定"),
    review:hostLabel("待复核","待複核","Review needed","要確認"),
    login:hostLabel("需登录","需登入","Sign-in needed","ログインが必要"),
    stale:hostLabel("已过期","已過期","Expired","期限切れ"),
    unavailable:hostLabel("暂不可用","暫時無法使用","Unavailable","利用不可"),
    available:hostLabel("可用","可用","Available","利用可能"),
    unchecked:hostLabel("未检查","未檢查","Not checked","未確認"),
    disabled:hostLabel("已停用","已停用","Disabled","無効"),
  },
  next:{
    unconfigured:hostLabel("用 pa mcp add 添加连接。","用 pa mcp add 新增連線。","Add a connection with pa mcp add.","pa mcp add で接続を追加してください。"),
    review:hostLabel("用 pa mcp trust 逐项复核后再授权。","用 pa mcp trust 逐項複核後再授權。","Review each definition with pa mcp trust before granting access.","pa mcp trust で定義を確認してから許可してください。"),
    login:hostLabel("用 pa mcp login 登录。","用 pa mcp login 登入。","Sign in with pa mcp login.","pa mcp login でログインしてください。"),
    stale:hostLabel("上次检查已过期。请重新核对连接和授权。","上次檢查已過期。請重新核對連線與授權。","Check the connection and permissions again.","接続と権限を再確認してください。"),
    unavailable:hostLabel("检查连接配置后再读取。","檢查連線設定後再讀取。","Check the connection settings, then reload.","接続設定を確認して再読み込みしてください。"),
    unchecked:hostLabel("还没有检查结果。可用 pa mcp info 主动连接检查。","尚無檢查結果。可用 pa mcp info 主動連線檢查。","No check recorded. Use pa mcp info to connect and inspect.","確認結果がありません。pa mcp info で接続して確認できます。"),
    disabled:hostLabel("请在配置中启用需要的连接。","請在設定中啟用需要的連線。","Enable the connections you need in settings.","設定で必要な接続を有効にしてください。"),
  },
  kinds:{
    tools:hostLabel("工具","工具","Tools","ツール"),
    resources:hostLabel("资源","資源","Resources","リソース"),
    templates:hostLabel("资源模板","資源範本","Resource templates","リソーステンプレート"),
    prompts:hostLabel("提示词","提示詞","Prompts","プロンプト"),
    completions:hostLabel("参数补全","參數補全","Argument completion","引数補完"),
    tasks:hostLabel("异步任务","非同步任務","Async tasks","非同期タスク"),
  },
};
const mcpStates = ["review","login","stale","unavailable","available","unchecked","disabled"];
function validMcp(value) {
  const exact = (obj,keys) => obj && typeof obj === "object" && !Array.isArray(obj) &&
    Object.keys(obj).length === keys.length && keys.every(key => Object.hasOwn(obj,key));
  if (!exact(value,["status","counts","capabilities"])) return false;
  const {status,counts,capabilities} = value;
  if (!exact(counts,["configured",...mcpStates]) || !exact(capabilities,Object.keys(mcpCopy.kinds)) ||
      !Object.values(counts).every(n => Number.isInteger(n) && n >= 0 && n <= 999) ||
      !Object.values(capabilities).every(flag => typeof flag === "boolean")) return false;
  const total = mcpStates.reduce((n,key) => n + counts[key],0);
  const granted = Object.values(capabilities).some(Boolean);
  return counts.configured === Math.min(999,total) &&
    status === (mcpStates.find(key => counts[key]) || "unconfigured") &&
    (!counts.available || granted) &&
    (!granted || counts.available > 0 || counts.review > 0 || counts.unavailable > 0);
}
function closeMcp() {
  mcpRead?.abort();
  mcpRead = null;
  $("mcp-toggle").setAttribute("aria-expanded","false");
  $("mcp-refresh").hidden = $("mcp-overview").hidden = true;
  $("mcp-refresh").removeAttribute("aria-disabled");
  $("mcp-overview").removeAttribute("aria-busy");
  $("mcp-overview").replaceChildren();
  $("mcp-state").textContent = "";
  delete $("mcp-panel").dataset.status;
}
// Only render static labels for validated aggregates. Neither a connection probe nor a directory.
// 只展示通过校验的汇总和固定译名，不探测连接，也不读取服务目录。
function renderMcp(value) {
  const panel = $("mcp-panel"), overview = $("mcp-overview");
  overview.replaceChildren();
  if (!validMcp(value)) {
    panel.dataset.status = "unknown";
    $("mcp-state").textContent = mcpCopy.unknown;
    overview.append(node("p",privateReady() ? mcpCopy.retry : memoryCopy.verify));
    return;
  }
  const {status,counts,capabilities} = value;
  const label = key => mcpCopy.states[key] + (counts[key] ? " · " + counts[key] + (counts[key] === 999 ? "+" : "") : "");
  panel.dataset.status = status;
  $("mcp-state").textContent = label(status);
  const others = mcpStates.filter(key => key !== status && counts[key]);
  if (others.length) {
    const list = node("ul","","mcp-counts");
    list.append(...others.map(key => node("li",label(key))));
    overview.append(list);
  }
  if (mcpCopy.next[status]) overview.append(node("p",mcpCopy.next[status]));
  const available = Object.keys(mcpCopy.kinds).filter(key => capabilities[key]);
  if (available.length) {
    if (status !== "available") {
      const label = node("span",mcpCopy.capabilities);
      label.setAttribute("aria-hidden","true");
      overview.append(label);
    }
    const list = node("ul","","mcp-capabilities");
    list.setAttribute("aria-label",mcpCopy.capabilities);
    list.append(...available.map(key => {
      const item = node("li");
      item.append(icon("check"),node("span",mcpCopy.kinds[key]));
      return item;
    }));
    overview.append(list);
  }
}
async function readMcp() {
  if (!canReadMcp() || mcpRead) return false;
  const overview = $("mcp-overview");
  $("mcp-toggle").setAttribute("aria-expanded","true");
  $("mcp-refresh").hidden = overview.hidden = false;
  const request = new AbortController(), where = identity();
  const current = () => mcpRead === request && where === identity() && canReadMcp();
  mcpRead = request;
  // Keep focus on the button. mcpRead rejects duplicate clicks while this request is pending.
  // 保留键盘焦点，重复按键由 mcpRead 拦截。
  $("mcp-refresh").setAttribute("aria-disabled","true");
  $("mcp-state").textContent = mcpCopy.loading;
  delete $("mcp-panel").dataset.status;
  overview.setAttribute("aria-busy","true");
  overview.replaceChildren();
  try {
    if (privatePending && visibleOnline()) await resumeWorkspace({verifyOnly:true});
    if (!current()) return false;
    if (!privateReady()) { renderMcp(null); return false; }
    const data = await api("/api/v3/mcp",{signal:request.signal});
    if (current()) renderMcp(privateReady() ? data : null);
  } catch {
    if (current()) renderMcp(null);
  } finally {
    if (mcpRead === request) {
      mcpRead = null;
      $("mcp-refresh").removeAttribute("aria-disabled");
      overview.removeAttribute("aria-busy");
    }
  }
}
function clearObsidian() {
  openingObsidian = null;
  obsidian?.clear();
  $("open-obsidian").disabled = false;
  $("open-obsidian").removeAttribute("aria-busy");
}
function clearSpace() {
  viewGeneration++;
  clearMemory();
  closeMcp();
  $("mcp-panel").hidden = $("knowledge-switch").hidden = true;
  $("knowledge-new").hidden = true;
  taskEdits++;
  document.title = "栖序";
  $("masthead-title").textContent = "";
  productShell?.setRecent([]);
  linkedTask=null;
  pendingDecision?.(false);
  notice("");
  state.taskId = null;
  taskItems = [];
  reviewableTasks.clear();
  memberItems = [];
  taskFilter = false;
  signatures.clear();
  input("computer-search").value = input("members-search").value = "";
  $("computer-filter").hidden = $("members-search-box").hidden = true;
  $("computer-filter").setAttribute("aria-pressed","false");
  $("members-heading").textContent = "当前成员";
  $("workspace-context").textContent = "栖序";
  $("space-role").textContent = "";
  $("space-select").replaceChildren();
  for (const id of ["header-chat-link","device-chat-link","knowledge-chat-link"]) $(id).setAttribute("href","/");
  for(const name of Object.keys(reads)) reads[name]++;
  openLogAttempts.clear();
  orchestration?.clear();
  vault?.clear();
  clearObsidian();
  $("open-obsidian").hidden = true;
  for(const url of artifactUrls) URL.revokeObjectURL(url);
  artifactUrls.clear();
  for(const id of ["task-form","space-form","invite-form","device-pair-form","node-invite-form"]) {
    form(id).reset();delete form(id).dataset.requestId;delete form(id).dataset.dirty;
  }
  for (const id of ["tasks-list","task-detail","task-diagnostics","device-diagnostics","members-list","spaces-list","nodes-list","devices-list","channel-bindings-list","review-list"]) $(id).replaceChildren();
  for (const id of Object.keys(forms)) showForm(id,false,false);
  $("node-invite-details").open = false;
  $("other-spaces").hidden = $("review-card").hidden = true;
  $("computer-search").disabled = false;
  $("task-detail").hidden = true;
  closeSecret();
}
function leaveWorkspace() {
  const signedIn = Boolean(state.me || transfer);
  cancelRequests();
  transfer = null;
  privatePending = windowBlurred = false;
  state.me = null;
  state.space = "";
  state.knowledgeView = "notes";
  clearSpace();
  if (signedIn || pageExpired) {
    form("enroll-form").reset();
    form("recover-form").reset();
    updateRoute();
  }
  $("workspace").hidden = true;
  $("workspace-loading").hidden = true;
  productShell?.setEnabled(false);
  productShell?.setContext({name:"",space:"",role:""});
}
function expirePage() {
  if (pageExpired) return false;
  pageExpired = true;
  leaveWorkspace();
  state.pendingInvite = "";
  state.invite = null;
  renderInvite();
  $("login").hidden = true;
  $("workspace-error").hidden = false;
  const title = $("workspace-error-title");
  title.textContent = hostLabel("登录或空间权限已变化","登入或空間權限已變更","Your sign-in or space access changed","ログイン状態またはスペースの権限が変わりました");
  $("retry-workspace").textContent = hostLabel("重新打开工作台","重新開啟工作台","Reopen workspace","ワークスペースを開き直す");
  focusControl(title);
  return false;
}
function showLogin() {
  leaveWorkspace();
  $("workspace-error").hidden = true;
  $("login").hidden = false;
  document.title = "进入空间 · 栖序";
  const image = $("login-swifts");
  if (!image.hasAttribute("src")) {
    image.addEventListener("load",() => { image.hidden = false; });
    image.addEventListener("error",() => { image.hidden = true; });
    image.setAttribute("src","/static/pairing-swifts.webp");
  }
  input("enroll-code").value = state.pendingInvite;
  renderInvite();void loadInvite();
}
const spaceLabel = space => space?.kind === "personal" ? "个人空间" : space?.name || "项目空间";
const ROLE_WORDS = {owner:"负责人",member:"成员",viewer:"访客"};
// The instance owner is stored as "Owner" until they are given another name; to other people that
// reads better as what it is.
// 实例的主人在被取一个别的名字之前，存的是 "Owner"；对别人来说，显示成它实际是什么，读起来更好。
const personName = name => name === "Owner" ? "负责人" : name || "成员";
const DEAD_INVITE = "用过了，或者超过 24 小时。请让邀请你的人重新发一条。";
let inviteLoading = "";
/**
 * Ask what the link is for, so the page can name the project and the person who sent it.
 *
 * 问这个链接是做什么用的，这样页面就能说出项目名和发它的人。
 */
async function loadInvite() {
  const code = state.pendingInvite;
  if (!code || state.invite || inviteLoading === code) return;
  inviteLoading = code;
  try {
    const seen = await api("/api/v3/invites/preview",{method:"POST",body:{code}});
    if (code === state.pendingInvite) state.invite = seen;
  } catch (error) {
    // Only a plain "no" is worth saying; when the answer did not arrive, accepting still works.
    // 只有一个明确的“不”才值得说；回答没到的时候，接受仍然可以用。
    if (error?.status === 400 && code === state.pendingInvite) state.invite = {unavailable:true};
  } finally { if (inviteLoading === code) inviteLoading = ""; }
  if (code === state.pendingInvite) renderInvite();
}
/**
 * What the invitation says, on the sign-in page and on the banner for someone already in.
 *
 * 邀请说了什么，显示在登录页面上，以及已经在里面的人看到的横幅上。
 */
function renderInvite() {
  const code = state.pendingInvite, seen = state.invite;
  const dead = Boolean(code && seen?.unavailable), known = Boolean(code && seen && !seen.unavailable);
  const inside = known && seen.already_member;
  const lead = known ? `${personName(seen.invited_by)} 邀请你以${ROLE_WORDS[seen.role] || "成员"}加入${seen.role === "viewer" ? "：能看，不能发言" : ""}。` : "";
  $("login-title").textContent = known ? `加入「${seen.space_name}」` : "进入你的空间";
  $("login-intro").textContent = known ? lead : dead ? `这条邀请已经失效：${DEAD_INVITE}` : "";
  $("enroll-title").textContent = known ? "起个昵称" : "接受项目邀请";
  // The code came with the link and is already filled in: there is nothing to type.
  // 码是随链接来的，已经填好了：没有什么需要输入的。
  $("enroll-code-field").hidden = Boolean(code) && !dead;
  $("enroll-submit").textContent = known ? "加入并开始对话" : "创建账号并加入";
  $("recover-hint").textContent = known ? "登录后将用原账号加入这个项目。" : "可在已登录设备的「设备与账号」中生成配对链接。";
  if (dead) input("enroll-code").value = "";
  $("join-banner").hidden = !code;
  $("join-title").textContent = dead ? "这条邀请已经失效" : inside ? `你已经在「${seen.space_name}」里了` : known ? `加入「${seen.space_name}」` : "加入新的项目";
  $("join-lead").textContent = dead ? DEAD_INVITE : inside ? "这条邀请没有被用掉，还可以发给别人。" : known ? lead : "用当前账号接受邀请。";
  $("accept-invite").textContent = dead ? "知道了" : inside ? "进入对话" : known ? "加入并进入对话" : "接受邀请";
}
/**
 * The shared project's conversation: where an invitation is for.
 *
 * 共享项目的对话：邀请是为它而发的。
 */
function enterProject(joined) {
  const url = new URL("/",location.origin);
  url.searchParams.set("space",joined.space.id);
  if (joined.joined) url.searchParams.set("joined",joined.role);
  location.assign(url.pathname + url.search);
}
/**
 * Accept the invitation in memory as the person who is signed in, and go to the project.
 *
 * 以已登录的这个人的身份，在内存里接受邀请，然后进入项目。
 */
async function acceptInvite() {
  if (!state.me || !privateReady()) return;
  const joined = await api("/api/v3/enroll",{method:"POST",body:{code:state.pendingInvite,display_name:state.me?.principal.display_name || "",require_existing_session:true}});
  state.pendingInvite = "";state.invite = null;
  enterProject(joined);
}
function matchesPage(me,from,target) {
  if (typeof me?.page_context !== "string" || !/^[0-9a-f]{32}$/.test(me.page_context) ||
      typeof me.space_id !== "string" || !me.space_id.trim() || (target && target !== me.space_id) ||
      !Array.isArray(me.spaces) || me.spaces.filter(item=>item?.id===me.space_id).length !== 1 ||
      !["owner","member","viewer"].includes(me.role) || typeof me.principal?.id !== "string" || !me.principal.id.trim()) return false;
  if (!from) return true;
  if (from.principal.id !== me.principal.id || from.principal.authz_version !== me.principal.authz_version ||
      from.principal.is_admin !== me.principal.is_admin) return false;
  return from.space_id === me.space_id
    ? from.page_context === me.page_context && from.role === me.role
    : from.page_context !== me.page_context;
}
async function loadMe() {
  if (pageExpired) return false;
  const check = suspension;
  const previous = state.me;
  const from = transfer?.from || previous;
  const target = transfer?.target || state.space;
  const ownerAccess = hasPrivateVault();
  const memoryAccess = canManageMemory(state);
  const epoch = state.epoch;
  let me;
  try { me = await identityRequests.request("/api/v3/me"); }
  catch (error) {
    if (epoch !== state.epoch) return false;
    if (error.status === 401) {showLogin();return false;}
    if (error.status === 403 && !from && state.space) {
      cancelRequests();clearSpace();state.space="";state.knowledgeView="notes";
      return loadMe();
    } else throw error;
  }
  if (epoch !== state.epoch || (previous && check !== suspension)) return false;
  if (!matchesPage(me,from,target)) {
    expirePage();
    if (!me?.principal?.id || !Array.isArray(me.spaces) || !me.spaces.length) throw new Error("账号信息暂时不可用。");
    return false;
  }
  transfer = null;
  state.me = Object.freeze({...me,principal:Object.freeze({...me.principal})});
  state.space = me.space_id;
  if (previous && (ownerAccess !== hasPrivateVault() || memoryAccess !== canManageMemory(state))) {
    cancelRequests();
    clearSpace();
    state.knowledgeView = "notes";
    productShell?.setEnabled(false);
  }
  if (!canManageMemory(state)) state.knowledgeView = "notes";
  privatePending = check !== suspension || !visibleOnline();
  if (!privatePending) { releaseRequests();releaseMemory(memoryVisit); }
  else showPageCheck();
  requests.setContext(`${me.principal.id}:${state.space}:${me.role}:${me.principal.authz_version ?? 0}`);
  const select = /** @type {HTMLSelectElement} */ ($("space-select"));
  select.replaceChildren();
  for (const space of me.spaces) {
    const option = document.createElement("option");
    option.value = space.id;
    option.textContent = spaceLabel(space);
    select.append(option);
  }
  select.value = state.space;
  const space=me.spaces.find(item=>item.id===state.space);
  const role={owner:"负责人",member:"成员",viewer:"访客"}[me.role] || "";
  $("workspace-context").textContent=spaceLabel(space);
  $("space-role").textContent=space?.kind==="personal" ? "仅自己" : role;
  productShell?.setEnabled(true);
  productShell?.setContext({name:personName(me.principal.display_name),space:spaceLabel(space),role:space?.kind==="personal" ? "个人空间" : role});
  for(const id of ["header-chat-link","device-chat-link","knowledge-chat-link"]) $(id).setAttribute("href",scopedUrl("/"));
  $("invite-member").hidden = !managesMembers();
  if (!managesMembers()) showForm("invite-member",false,false);
  $("node-invite-form").hidden = !me.principal.is_admin;
  $("node-invite-details").hidden = !me.principal.is_admin;
  input("knowledge-new").disabled = !canWrite() || !vault?.state.status?.enabled;
  $("channel-pair-button").hidden = !canWrite();
  $("computer-create").hidden = !canWrite();
  if(!canWrite()) showForm("computer-create",false,false);
  renderSpaces();
  renderInvite();void loadInvite();
  $("login").hidden = true;
  $("workspace-error").hidden = true;
  $("workspace").hidden = false;
  $("workspace-loading").hidden=true;
  showPanel();
  updateRoute();
  return true;
}
// A different tab may have signed out or changed accounts while this one was hidden.
// 页面在后台时，其他标签页可能已退出或切换账号。
function releaseRequests() {
  heldRequests?.release();
  heldRequests = null;
  const dialog = $("workspace-check");
  if (dialog.open) dialog.close();
}
function showPageCheck(failed=false) {
  if (!state.me || !privatePending) return;
  const dialog = $("workspace-check"), retry = $("verify-workspace");
  dialog.lang = hostLocale;
  $("workspace-check-label").textContent = globalThis.navigator?.onLine === false
    ? hostLabel("联网后将重新核验账号","連線後將重新核對帳號","Your account will be checked when you reconnect.","再接続後にアカウントを確認します")
    : failed ? hostLabel("暂时无法核验账号","暫時無法核對帳號","Unable to verify your account.","アカウントを確認できません")
    : hostLabel("正在核验账号…","正在核對帳號…","Verifying your account…","アカウントを確認しています…");
  retry.hidden = !failed;
  retry.textContent = hostLabel("重试","重試","Retry","再試行");
  if (!dialog.open && !document.hidden) dialog.showModal();
  if (failed) focusControl(retry);
}
function suspendPrivateViews() {
  if (!state.me) return;
  privatePending = true;
  suspension++;
  viewGeneration++;
  pendingDecision?.(false);
  maskPrivateFields();
  if (!heldRequests) {
    let release;
    const ready = new Promise(resolve=>{release=resolve;});
    heldRequests = {ready,release};
  }
  showPageCheck();
  closeMcp();
  if (memorySelected()) {
    const visit = memoryVisit;
    const root = $("knowledge-memory");
    root.hidden = true;
    // Keep drafts off the document until the same owner is verified.
    // 身份核验期间将草稿移出文档，只在同一账号通过后恢复。
    if (visit && !visit.paused) {
      visit.content = [...root.childNodes];
      root.replaceChildren();
      visit.paused = new Promise(resolve => { visit.resume = resolve; });
    }
    memoryMessage(memoryCopy.verify);
  }
}
async function resumeWorkspace({verifyOnly=false}={}) {
  showPageCheck();
  if (!state.me || !visibleOnline() || resuming || pageExpired) return;
  const check = suspension;
  const where = identity();
  resuming = true;
  try {
    if (!await loadMe() || !privateReady() || pendingDecision || document.querySelector("dialog[open]")) return;
    if (memorySelected()) {
      paintPrivateViews();
      if (memoryVisit?.ui) memoryMessage("");
      else if (!memoryVisit) memoryMessage(memoryCopy.reload);
      else if (!memoryVisit.loading) memoryMessage(memoryCopy.failed);
    } else if (!verifyOnly || where !== identity()) {
      if (canReadMcp() && $("mcp-panel").dataset.status === "unknown") renderMcp(null);
      await refresh();
    }
  } catch (error) {
    if (!privatePending) throw error;
    if (check === suspension) showPageCheck(true);
    if (memorySelected()) memoryMessage(memoryCopy.verify);
  } finally {
    resuming = false;
    if (check !== suspension && privatePending && visibleOnline()) run(resumeWorkspace);
  }
}
const personalSpace = () => state.me?.spaces.find(s=>s.kind==="personal" && s.owner_id===state.me.principal.id)?.id;
async function switchSpace(space, {discard=false,historyMode="push",knowledgeView="notes",from=state.me}={}) {
  if (!state.me || !from || transfer || !privateReady()) return false;
  if (!space) space = personalSpace();
  if (!space) return false;
  const where = identity();
  if(!discard && space===state.space) return true;
  if (!discard && (pendingDecision || privateWriting())) {
    input("space-select").value=state.space;
    return false;
  }
  if(!discard && hasDrafts() && !await ask(memoryCopy.switch,memoryCopy.switchAction)) {
    input("space-select").value=state.space;return false;
  }
  if (where !== identity() || !privateReady()) return false;
  cancelRequests();
  transfer = {from,target:space};
  state.me = null;
  state.space = space;
  state.knowledgeView = knowledgeView;
  productShell?.setEnabled(false);
  $("workspace").hidden=true;
  clearSpace();
  notice("");
  updateRoute(historyMode);
  await openWorkspace();
  return Boolean(state.me && state.space===space);
}
async function leavePanel() {
  if (pendingDecision) return false;
  if (state.tab === "knowledge") {
    if (privateWriting()) return false;
    const where = identity();
    if (memoryVisit?.ui?.hasDraft() && !await ask(memoryCopy.leave,memoryCopy.discard)) return false;
    if (obsidian?.hasDraft() && !await ask("离开将清除 Obsidian 中未保存的草稿。若写入回执不明，请先重读核对。","放弃草稿")) return false;
    if (where !== identity() || privateWriting()) return false;
    clearMemory();
    clearObsidian();
    vault?.closeHistory();
  }
  if (state.tab === "agents") closeMcp();
  viewGeneration++;
  maskPrivateFields();
  return true;
}
async function selectTab(tab, {historyMode="push",focus=true,knowledgeView="notes"}={}) {
  if(!state.me || !Object.hasOwn(WORKSPACE_TABS,tab)) return false;
  if (knowledgeView === "memory" && (tab !== "knowledge" || !canManageMemory(state))) return false;
  const where = identity();
  const changed=state.tab!==tab || state.knowledgeView!==knowledgeView;
  if(changed && !await leavePanel()) return false;
  if (where !== identity()) return false;
  state.tab=tab;
  state.knowledgeView=knowledgeView;
  showPanel({focus:focus && changed});
  updateRoute(historyMode);
  if(changed) notice("");
  await Promise.all([refresh(),panelReady]);
  return true;
}
async function followLocation() {
  if (!state.me) {
    if (!state.space) updateRoute();
    return;
  }
  const where = identity();
  const route=routeFromLocation();
  const changedSpace=route.space!==state.space;
  if (!changedSpace && route.knowledgeView === "memory" && !canManageMemory(state)) route.knowledgeView = "notes";
  if (changedSpace) {
    if (pendingDecision || privateWriting() || (hasDrafts() && !await ask(memoryCopy.switch,memoryCopy.switchAction))) {
      updateRoute();
      return;
    }
  } else if ((route.tab !== state.tab || route.knowledgeView !== state.knowledgeView) && !await leavePanel()) {
    updateRoute();
    return;
  }
  if (where !== identity()) return;
  state.tab=route.tab;
  state.taskView=route.taskView;
  state.knowledgeView=route.knowledgeView;
  if(changedSpace) await switchSpace(route.space,{discard:true,historyMode:"replace",knowledgeView:route.knowledgeView});
  else {showPanel({focus:true});updateRoute();await refresh();}
}
async function downloadArtifact(path,name) {
  if (!state.me || !privateReady()) return;
  const where=identity(),generation=viewGeneration;
  const blob=await requests.blob(path);
  if (where!==identity() || generation!==viewGeneration || !privateReady()) return;
  const url=URL.createObjectURL(blob);
  artifactUrls.add(url);
  const link=node("a");
  link.href=url;
  link.download=String(name || "result").replace(/[\\/\u0000-\u001f]/g,"_");
  try {
    document.body.append(link);
    link.click();
  } finally {
    link.remove();
    setTimeout(()=>{if(artifactUrls.delete(url)) URL.revokeObjectURL(url);},1000);
  }
}
async function agentUI() {
  if(!orchestrationLoading) orchestrationLoading=import("./orchestration.js").then(module=>{
    orchestration=module.createOrchestrationUI({api,getContext:()=>state,notice,showSecret,
      onOpenAgents:()=>selectTab("agents"),
      onOpenTasks:async ()=>{
        const where=identity();
        state.taskView="collaboration";
        await selectTab("tasks");
        return where===identity() && state.tab==="tasks" && state.taskView==="collaboration" && canWrite();
      },
      onOpenNote:async path=>{
        const where=identity();
        await selectTab("knowledge");
        if(where===identity() && state.tab==="knowledge" && !memorySelected() && vault?.state.status?.enabled) await vault.open(path);
      },
      downloadArtifact,
    });return orchestration;
  }).catch(error=>{orchestrationLoading=null;throw error;});
  return await orchestrationLoading;
}
async function vaultUI() {
  if(!vaultLoading) vaultLoading=import("./vault.js").then(module=>{
    vault=module.createVaultUI({api,getContext:()=>memorySelected() ? {...state,tab:"memory"} : state,notice,describe:readable,document,confirm:ask});
    return vault;
  }).catch(error=>{vaultLoading=null;throw error;});
  return await vaultLoading;
}
// A different, owner-only surface. Never probe a source while refreshing the shared knowledge list.
// 主人的双来源面板独立打开。刷新空间知识库不会探测其他来源。
async function openObsidian() {
  const control = $("open-obsidian");
  if (openingObsidian || !privateReady() || state.tab !== "knowledge" || memorySelected() || !hasPrivateVault()) return false;
  const where = identity();
  const request = {};
  const current = () => openingObsidian === request && where === identity() && privateReady() && state.tab === "knowledge" && !memorySelected() && hasPrivateVault();
  openingObsidian = request;
  control.disabled = true;
  control.setAttribute("aria-busy","true");
  try {
    if (!obsidian) {
      const module = await import("./obsidian.js");
      if (!current()) return false;
      obsidian = module.createObsidianUI({api,getContext:()=>state,document,confirm:ask});
    }
    if (!current()) return false;
    return await obsidian.open(control);
  } catch (error) {
    if (current() && error?.name !== "AbortError") notice("无法打开 Obsidian，请稍后重试。",true);
    return false;
  } finally {
    if (openingObsidian === request) {
      openingObsidian = null;
      control.disabled = false;
      control.removeAttribute("aria-busy");
    }
  }
}
async function selectTaskView(view) {
  if(!["collaboration","computer"].includes(view)) return;
  state.taskView=view;
  showPanel();updateRoute("push");
  await Promise.all([refresh(),panelReady]);
}
function canFind() {
  if (memorySelected()) return Boolean(privateReady() && canManageMemory(state) && memoryVisit?.ui && !privateWriting() &&
    $("knowledge-memory").querySelector('input[type="search"]')?.getClientRects?.().length);
  if (state.tab === "knowledge") {
    return vault?.state.status?.enabled && (!["edit","new"].includes(vault.state.mode) || input("knowledge-search").getClientRects?.().length !== 0);
  }
  if (state.tab === "spaces") return !$("members-search-box").hidden;
  if (state.tab === "tasks" && state.taskView === "computer") return input("computer-search").getClientRects?.().length !== 0;
  if (state.tab === "tasks" || state.tab === "agents") {
    const root = $(state.tab === "tasks" ? "collaboration-tasks" : "agents-list");
    return [...root.querySelectorAll('input[type="search"]')].some(item => item.getClientRects?.().length);
  }
  return false;
}
function findInPanel() {
  if (!state.me) return false;
  if (memorySelected()) return privateReady() && canManageMemory(state) && memoryVisit?.ui?.focusSearch();
  if (state.tab === "knowledge") return vault?.focusSearch();
  if (state.tab === "spaces" || (state.tab === "tasks" && state.taskView === "computer")) {
    const search = input(state.tab === "spaces" ? "members-search" : "computer-search");
    if (!focusControl(search)) return false;
    search.select?.();
    return true;
  }
  if (state.tab === "agents" || state.tab === "tasks") return orchestration?.focusSearch(state.tab);
  return false;
}
function workspaceCommands() {
  if (!state.me) return [];
  const {tab, taskView} = state;
  const where = identity();
  const generation = viewGeneration;
  const catalog = [];
  const t = name => taskText(name,taskLocale(document));
  const add = (id,label,icon,action,keywords="") => catalog.push({
    id,label,icon,keywords,run:opener => {
      if (generation !== viewGeneration || where !== identity() || state.tab !== tab || state.taskView !== taskView) return false;
      return action(opener);
    },
  });
  const computer = tab === "tasks" && taskView === "computer";
  if (canManageMemory(state) && !memorySelected()) {
    add("memory",knowledgeLabels.memory,"knowledge",() => selectTab("knowledge",{knowledgeView:"memory"}),"记忆 記憶 memory");
  }
  if (memorySelected()) {
    add("notes",knowledgeLabels.notes,"knowledge",() => selectTab("knowledge"),"笔记 筆記 notes");
    if (canManageMemory(state) && privateReady() && memoryVisit?.ui) {
      for (const command of memoryVisit.ui.commands()) {
        add(command.id,command.label,command.icon,opener => {
          if (!privateReady() || !canManageMemory(state) || !memorySelected()) return false;
          return command.run(opener);
        },command.keywords);
      }
    }
  } else if (tab === "knowledge" && hasPrivateVault()) {
    add("obsidian",hostLabel("打开 Obsidian","開啟 Obsidian","Open Obsidian","Obsidian を開く"),"knowledge",openObsidian,"笔记 来源 remote");
  }
  if (canReadMcp()) add("mcp",mcpCopy.label,"agents",() => {
    if (!canReadMcp()) return false;
    focusControl($("mcp-toggle"));
    return $("mcp-overview").hidden ? readMcp() : true;
  },"mcp");
  if (canFind()) {
    const label = {knowledge:memorySelected() ? memoryCopy.find : hostLabel("搜索笔记","搜尋筆記","Search notes","ノートを検索"),agents:t("findAgents"),tasks:computer ? "查找电脑任务" : t("findTasks"),spaces:"查找成员"}[tab];
    add("find",label,"search",findInPanel,"查找 搜索 find search /");
  }
  if (tab === "tasks") {
    if (computer) {
      if (canWrite() && $("computer-create").getClientRects?.().length !== 0) {
        add("computer-create","新建电脑任务","plus",() => showForm("computer-create",true),"terminal");
      }
      if (state.taskId) add("computer-back","返回电脑任务列表","back",closeComputerTask);
      add("collaboration",viewLabels.collaboration,"swarm",() => selectTaskView("collaboration"));
    } else {
      if (canWrite() && orchestration && !$("collaboration-compose").hidden) {
        for (const kind of ["single","swarm"]) add(kind,t(kind),kind,() => orchestration.openComposer(kind),"交办 新任务 assign");
      }
      add("computer",viewLabels.computer,"terminal",() => selectTaskView("computer"));
    }
  } else if (tab === "knowledge" && !memorySelected() && vault?.state.status?.enabled) {
    const {mode, note} = vault.state;
    if (canWrite() && !["edit","new"].includes(mode)) add("new-note",newNoteLabel,"plus",() => vault.startNew(),"new note");
    if (mode === "view" && note) {
      if (canWrite() && note.rev && !note.generated) add("edit-note",hostLabel("编辑笔记","編輯筆記","Edit note","ノートを編集"),"edit",vault.startEdit,"edit");
      add("note-history",hostLabel("查看笔记历史","查看筆記歷史","Note history","ノートの履歴"),"history",vault.showHistory,"history");
      add("note-back",hostLabel("返回笔记列表","返回筆記清單","Back to notes","ノート一覧に戻る"),"back",vault.backToList);
    }
  } else if (tab === "agents" && canWrite() && !$("agent-create").hidden) {
    add("connect",t("connect"),"agents",() => {
      $("agent-create").open=true;
      return focusControl($("agent-create-content").querySelector("input,select"));
    });
  } else if (tab === "spaces") {
    if (managesMembers()) add("invite","邀请成员","users",() => showForm("invite-member",true),"invite");
    add("new-project","新建项目","plus",() => showForm("space-create",true),"project");
  } else if (tab === "devices") {
    add("pair","登录新设备","devices",() => showForm("pair-device",true),"配对 pair");
    if (state.me.principal.is_admin) add("node","连接一台电脑","terminal",() => {
      $("node-invite-details").open = true;
      return focusControl(field(form("node-invite-form"),"label"));
    });
  }
  add("refresh",hostLabel("刷新当前页","重新整理目前頁面","Refresh this page","このページを更新"),"refresh",() => refresh(true),"更新 reload");
  return catalog;
}
function switchTaskTab(event) {
  if (event.isComposing || event.keyCode === 229 || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
  const views = ["collaboration","computer"];
  let next;
  if (event.key === "Home") next = views[0];
  else if (event.key === "End") next = views[1];
  else if (["ArrowLeft","ArrowRight"].includes(event.key)) next = views.find(view => view !== state.taskView);
  if (!next) return;
  event.preventDefault();
  $("task-view-" + next).focus();
  if(next !== state.taskView) run(() => selectTaskView(next));
}
function focusKnowledgeTab(event) {
  if (event.isComposing || event.keyCode === 229 || event.defaultPrevented || event.ctrlKey ||
      event.altKey || event.metaKey || event.shiftKey || !canManageMemory(state)) return;
  let next;
  if (event.key === "Home") next = "notes";
  else if (event.key === "End") next = "memory";
  else if (["ArrowLeft","ArrowRight"].includes(event.key)) next = event.target === $("knowledge-view-notes") ? "memory" : "notes";
  if (next) {
    event.preventDefault();
    $("knowledge-view-" + next).focus();
  }
}
function workspaceKey(event) {
  if (!state.me || event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
      event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.repeat ||
      document.querySelector("dialog[open]") || document.body.classList.contains("product-menu-open")) return;
  const field = event.target?.closest?.("input,textarea,select,[contenteditable]");
  if (event.key === "/" && !field && canFind() && findInPanel()) event.preventDefault();
  if (event.key !== "Escape" || field || !document.querySelector(".shell").contains(event.target)) return;
  if (state.tab === "tasks" && state.taskView === "computer" && state.taskId) {
    event.preventDefault();
    run(closeComputerTask);
  }
}
async function refresh(force = false) {
  if (!state.me) return;
  if (memorySelected() && privatePending && force) {
    await resumeWorkspace();
    if (!memorySelected() || !privateReady()) return;
  }
  const epoch=state.epoch,tab=state.tab,view=state.taskView,serial=++refreshSerial;
  const panel=$("panel-" + tab),button=$("refresh-" + tab);
  panel.setAttribute("aria-busy","true");
  if(button && force) {button.disabled=true;button.setAttribute("aria-busy","true");}
  try {
    if(tab==="agents" || (tab==="tasks" && view==="collaboration")) {
      const ui=await agentUI();
      if(epoch!==state.epoch || tab!==state.tab || view!==state.taskView || !state.me) return;
      if(tab==="agents") await ui.loadAgents();
      else {
        await ui.refreshTasks(force);
        if(linkedTask && epoch===state.epoch && tab===state.tab && view===state.taskView && serial===refreshSerial) {
          const link=linkedTask;linkedTask=null;
          if(!link.space || link.space===state.space)await ui.openTask(link.id,{timeline:link.timeline});
        }
      }
    } else if(tab==="tasks") await loadTasks(force && !editingTask());
    else if(tab==="spaces") await loadMembers();
    else if(memorySelected()) await loadMemory(force);
    else if(tab==="knowledge") {
      const ui=await vaultUI();
      if(epoch!==state.epoch || tab!==state.tab || memorySelected() || !state.me) return;
      await ui.load();
    }
    else if(tab==="devices") await loadDevices();
  } finally {
    if(serial===refreshSerial || tab!==state.tab) {
      panel.removeAttribute("aria-busy");
      if(button) {button.disabled=false;button.removeAttribute("aria-busy");}
    }
  }
}
function editingTask() {
  const panel=$("task-detail");
  return Boolean(panel.querySelector('form[data-dirty="1"],form[data-busy="1"]') ||
    (panel.contains(document.activeElement) && document.activeElement?.closest("form")));
}
function computerRow(id) {
  return [...$("tasks-list").querySelectorAll("button")].find(item => item.dataset.taskId === id);
}
function computerListKey(event) {
  if (event.isComposing || event.keyCode === 229 || event.defaultPrevented || event.altKey ||
      event.ctrlKey || event.metaKey || event.shiftKey) return;
  const search = input("computer-search");
  const fromField = event.target === search;
  if (fromField && event.key === "Escape" && search.value) {
    event.preventDefault();
    search.value = "";
    renderComputerList();
    return;
  }
  if (!["ArrowDown","ArrowUp","Home","End"].includes(event.key) ||
      (fromField && ["Home","End"].includes(event.key))) return;
  const rows = [...$("tasks-list").querySelectorAll("button")].filter(row => row.dataset.taskId);
  const index = rows.indexOf(event.target);
  if (!rows.length || (!fromField && index < 0)) return;
  const next = event.key === "Home" ? 0 : event.key === "End" ? rows.length - 1 :
    event.key === "ArrowDown" ? Math.min(rows.length - 1,index + 1) : fromField ? rows.length - 1 : index - 1;
  if (focusControl(next < 0 ? search : rows[next])) event.preventDefault();
}
function computerThread(task) {
  const phase = task.state || task.status;
  const result = executionThread({...task,state:phase});
  if (phase === "waiting_input" && !canWrite()) return {...result,phase:"waiting",need:null,label:"等待回答"};
  const actionable = !terminal.has(phase) && phase !== "cancel_requested" && canWrite() && state.me?.principal.is_admin &&
    (task.jobs?.some(job => canApproveTask(task,job)) ||
      (Number.isInteger(task.revision) && reviewableTasks.get(task.id) === task.revision));
  if (actionable && phase !== "waiting_input") return executionThread({state:"awaiting_approval"});
  if (phase === "awaiting_approval") return {...result,phase:"waiting",need:null,label:"等待审批"};
  return result;
}
function renderComputerList() {
  const list = $("tasks-list");
  const query = input("computer-search").value.trim().toLowerCase();
  const items = taskItems.map(task => ({task,thread:computerThread(task)}));
  const count = items.filter(item => item.thread.phase === "needs_you").length;
  const filter = $("computer-filter");
  if (!count) taskFilter = false;
  filter.hidden = !count;
  filter.textContent = "待处理 " + count;
  filter.setAttribute("aria-pressed",String(taskFilter));
  const shown = items.filter(({task,thread}) =>
    (!taskFilter || thread.phase === "needs_you") &&
    (!query || [task.title,thread.label,statuses[task.state]].some(text => text?.toLowerCase().includes(query))));
  shown.sort((a,b) => Number(b.thread.phase === "needs_you") - Number(a.thread.phase === "needs_you"));
  const now = Date.now()/1000;
  const models = shown.map(({task,thread}) => {
    const stamp = task.updated_at || task.created_at;
    return {task,thread,ago:agoLabel(Number(stamp),now) || date(stamp)};
  });
  if (unchanged("tasks-list",[query,taskFilter,state.taskId,models])) return;
  const focused = list.contains(document.activeElement) ? document.activeElement?.closest("button")?.dataset.taskId : null;
  const rows = [];
  for (const {task,thread,ago} of models) {
    const tone = toneOf(task, thread);
    const button = workButton("","task-card");
    button.dataset.taskId = task.id;
    button.dataset.tone = tone;
    button.classList.toggle("selected",state.taskId === task.id);
    button.setAttribute("aria-controls","task-detail");
    if (state.taskId === task.id) button.setAttribute("aria-current","true");
    const copy = node("span","","task-copy"), sub = node("span","","task-sub");
    sub.append(node("span",thread.label,"task-state"),node("span","电脑任务","task-who"));
    if (ago) sub.append(node("span",ago,"task-when"));
    copy.append(node("strong",task.title || "未命名任务","task-title"),sub);
    button.append(createTaskGlyph(document,tone),copy,icon("chevron"));
    const where = identity();
    button.addEventListener("click",() => run(() => {
      if (where === identity() && button.isConnected) return openComputerTask(task.id);
    }));
    rows.push(button);
  }
  if (!rows.length) {
    const box = node("div","","empty");
    box.append(icon(query ? "search" : "terminal"),node("h3",query ? "没有匹配的电脑任务" : "还没有电脑任务"));
    if (query) {
      const clear = workButton("清除搜索");
      clear.addEventListener("click", () => {
        input("computer-search").value = "";
        renderComputerList();
        focusControl(input("computer-search"));
      });
      box.append(clear);
    }
    rows.push(box);
  }
  list.replaceChildren(...rows);
  if (focused) computerRow(focused)?.focus?.({preventScroll:true});
}
async function mayReplaceTask() {
  const detail = $("task-detail");
  if (detail.querySelector('form[data-busy="1"]')) {
    notice("正在提交，请稍候。");
    return false;
  }
  return !detail.querySelector('form[data-dirty="1"]') || await ask("任务中尚未提交的内容会被清除。","放弃修改");
}
async function closeComputerTask() {
  const id = state.taskId;
  if (!id || !await mayReplaceTask() || id !== state.taskId) return;
  ++reads.tasks;
  state.taskId = null;
  $("task-detail").hidden = true;
  $("task-detail").replaceChildren();
  signatures.delete("task-detail");
  openLogAttempts.clear();
  renderComputerList();
  focusControl(computerRow(id) || input("computer-search"));
}
async function openComputerTask(taskId) {
  if (!taskItems.some(task => task.id === taskId) || state.taskId === taskId && editingTask()) return;
  const where = identity(), change = taskEdits;
  if (state.taskId !== taskId && !await mayReplaceTask()) return;
  if (where !== identity() || change !== taskEdits) return;
  const serial = ++reads.tasks;
  const panel = $("task-detail");
  const row = computerRow(taskId);
  row?.setAttribute("aria-busy","true");
  try {
    const data = await api(`/api/v3/tasks/${encodeURIComponent(taskId)}`);
    if (serial !== reads.tasks || where !== identity() || change !== taskEdits ||
        state.tab !== "tasks" || state.taskView !== "computer" || panel.querySelector('form[data-busy="1"]')) return;
    if ((data.task || data).id !== taskId) throw new Error("无法确认任务，请刷新列表。");
    if (state.taskId !== taskId) openLogAttempts.clear();
    state.taskId = taskId;
    renderComputerList();
    renderTask(data.task || data,data.jobs);
    focusControl(panel.querySelector("h2"));
    if (panel.getBoundingClientRect?.().top < 56) panel.scrollIntoView?.({block:"start"});
  } finally {
    row?.removeAttribute("aria-busy");
  }
}
async function loadTasks(force = false, submitted = null) {
  const serial = ++reads.tasks;
  const canReplace = () => !editingTask() || (force &&
    ![...$("task-detail").querySelectorAll('form[data-dirty="1"],form[data-busy="1"]')].some(item => item !== submitted));
  const [data,diagnostics] = await Promise.all([api("/api/v3/tasks"),api("/api/v3/diagnostics")]);
  if (serial !== reads.tasks) return;
  renderDiagnostics(diagnostics);
  taskItems = data.tasks || [];
  renderComputerList();
  if (state.taskId && canReplace()) {
    const taskId = state.taskId;
    let data;
    try {
      data = await api(`/api/v3/tasks/${encodeURIComponent(taskId)}`);
    } catch (error) {
      if (error?.status !== 404) throw error;
      if (serial === reads.tasks && state.taskId === taskId && !editingTask()) {
        await closeComputerTask();
        notice("这项任务已不在当前空间。");
      }
    }
    if (data && taskId === state.taskId && serial === reads.tasks && canReplace()) {
      const task = data.task || data;
      if (task.id !== taskId) throw new Error("无法确认任务，请刷新列表。");
      const detail = $("task-detail");
      if (force || signatures.get("task-detail") !== JSON.stringify([task,data.jobs])) {
        const hadFocus = detail.contains(document.activeElement);
        renderTask(task,data.jobs);
        if (hadFocus) detail.querySelector("h2")?.focus({preventScroll:true});
      }
    }
  }
  if (serial === reads.tasks && state.me?.principal.is_admin) await loadReviews();
}
function renderDiagnostics(data) {
  const money = value => typeof value === "number" && Number.isFinite(value) ?
    new Intl.NumberFormat("zh-CN",{style:"currency",currency:"USD",maximumFractionDigits:3}).format(value) : "—";
  const budget = data.budget || {}, counts = data.tasks || {}, devices = data.nodes || [];
  const connected = devices.filter(device => device.online && !device.revoked_at).length;
  const waiting = Number(counts.queued || 0);
  for (const id of ["task-diagnostics","device-diagnostics"]) {
    if (unchanged(id,[budget,connected,devices.length,waiting,data.cleanup_pending])) continue;
    const box = $(id);
    const details = node("details","","inline-compose");
    details.open = Boolean(box.querySelector("details")?.open);
    const summary = node("summary",id === "task-diagnostics" ? "电脑与额度" : "今日用量");
    if (id === "task-diagnostics") summary.append(node("span",`${connected} 台在线`,"hint"));
    const grid = node("div","","diagnostics-grid");
    for (const [label,value] of [["当前空间今日花费",money(budget.space_spent_usd)],["今日可用额度",money(budget.instance_remaining_usd)],["在线电脑",`${connected} / ${devices.length}`],["等待执行的任务",String(waiting)]]) {
      const metric = node("div","","metric");
      metric.append(node("span",label),node("strong",value));
      grid.append(metric);
    }
    details.append(summary,grid);
    box.replaceChildren(details);
    if (!connected && waiting) box.append(node("p","执行电脑离线，任务会等设备连接。","hint"));
    if (data.cleanup_pending) box.append(node("p",`${data.cleanup_pending} 项执行正在等设备清理。`,"hint"));
  }
}

function canReview(job) {
  return state.me?.principal?.is_admin === true && job?.id && job.plan_hash &&
    job.approver_id === state.me.principal.id &&
    job.desired_state !== "cancel" && (!job.deadline_at || Number(job.deadline_at) > Date.now()/1000) &&
    Boolean((job.plan?.command || job.command)?.trim()) &&
    (job.state || job.status) === "awaiting_approval";
}
function canApproveTask(task,job) {
  const state = task.state || task.status;
  return canWrite() && !terminal.has(state) && state !== "cancel_requested" && canReview(job) &&
    Number.isInteger(task.revision) && job.task_revision === task.revision && job.task_id === task.id;
}
function reviewActions(job, title, reviewSpace = "") {
  const where = identity();
  const actions = node("div","","actions");
  const path = reviewSpace ? "/api/v3/review-jobs" : `/api/v3/jobs/${encodeURIComponent(job.id)}/approve`;
  const scope = reviewSpace ? {space_id:reviewSpace, job_id:job.id} : {};
  const valid = () => where === identity() && actions.isConnected && canReview(job) && (reviewSpace || canWrite());
  let busy = false;
  for (const [allowed,label] of [[true,"批准执行"],[false,"拒绝"]]) {
    const button = workButton(label,allowed ? "primary" : "ghost danger");
    button.addEventListener("click",() => {
      if (busy || !valid()) return;
      busy = true;
      const controls = actions.querySelectorAll("button");
      for (const item of controls) item.disabled = true;
      run(async () => {
        try {
          const warning = allowed ? "批准后，已授权的电脑可以执行这条命令并读取计划中的输入文件。" : "拒绝后，这份执行计划将不会启动。";
          const command = job.plan?.command || job.command;
          if (!await ask(`「${title}」\n${command}\n\n${warning}`,label,!allowed) || !valid()) return;
          const result = await api(path,{method:"POST",body:{...scope,plan_hash:job.plan_hash,allowed}});
          if (where !== identity()) return;
          const confirmed = result.job?.id === job.id && result.job?.plan_hash === job.plan_hash &&
            (allowed ? result.job.state && !["awaiting_approval","rejected"].includes(result.job.state) : result.job.state === "rejected");
          if (confirmed) notice(allowed ? "已批准执行。" : "已拒绝执行。");
          else notice("未能确认审批结果，请先核对最新状态。",true);
          await loadTasks();
        } finally {
          busy = false;
          for (const item of controls) item.disabled = false;
        }
      });
    });
    actions.append(button);
  }
  return actions;
}
async function loadReviews() {
  const serial = ++reads.reviews;
  const data = await api("/api/v3/review-jobs");
  if (serial !== reads.reviews || !state.me?.principal.is_admin) return;
  // Task summaries omit plans. Use the one authorized review queue to identify actionable rows.
  // 任务摘要不含计划。用同一份授权审批队列标记可操作的行，保留其他空间及列表外的待审批项。
  const index = new Map(taskItems.map(task => [task.id,task]));
  const entries = [];
  reviewableTasks.clear();
  for (const entry of data.pending || data.jobs || []) {
    const job = entry.job || entry;
    const task = entry.space_id === state.space && index.get(job.task_id);
    if (task && canWrite()) {
      if (canApproveTask(task,job)) reviewableTasks.set(task.id,task.revision);
      continue;
    }
    entries.push(entry);
  }
  renderComputerList();
  if (unchanged("review-list",entries)) return;
  const list = $("review-list");
  list.replaceChildren();
  $("review-card").hidden = !entries.length;
  for (const entry of entries) {
    const job = entry.job || entry;
    const card = node("section","","review-item");
    const title = entry.title || entry.space_name || "待批准的执行计划";
    const space = state.me.spaces.find(item => item.id === entry.space_id);
    const plan = job.plan || {};
    card.append(node("h3",title),node("p",space ? spaceLabel(space) : "其他空间 · 仅查看执行计划","hint"));
    card.append(node("pre",plan.command || job.command || ""));
    card.append(node("p",`最长 ${plan.timeout_s || 900} 秒 · ${plan.network === "none" ? "不连接网络" : "按计划连接网络"}`,"hint"));
    const paths = [...(plan.input_manifest || []).map(item => `输入：${item.path}（${item.size} 字节）`),...(plan.output_paths || []).map(path => `输出：${path}`)];
    if (paths.length) card.append(node("pre",paths.join("\n")));
    if (entry.space_id && canReview(job)) card.append(reviewActions(job,title,entry.space_id));
    else card.append(node("p","无法确认这份计划的审批权限，请刷新。","hint"));
    list.append(card);
  }
}
function taskEditor(parent, title, handler) {
  const details=node("details","","task-editor");
  details.append(node("summary",title));
  const editor=node("form");
  editor.autocomplete="off";
  editor.addEventListener("input",()=>{taskEdits++;editor.dataset.dirty="1";if(!editor.dataset.busy) delete editor.dataset.requestId;});
  details.append(editor);parent.append(details);
  bindFormElement(editor,handler);
  return editor;
}
function taskField(editor, name, label, {kind="input",value="",placeholder="",required=true,maxLength=0} = {}) {
  const wrapper=node("label",label),control=node(kind);
  control.name=name;control.value=value;control.required=required;
  if (kind !== "select") control.defaultValue = value;
  if (name === "command") {control.spellcheck=false;control.autocapitalize="off";}
  if(placeholder) control.placeholder=placeholder;
  if(maxLength) control.maxLength=maxLength;
  if(kind==="textarea") control.rows=3;
  wrapper.append(control);editor.append(wrapper);
  return control;
}
function submitButton(editor, text) {
  const actions=node("div","","actions");
  const button=node("button",text,"primary");button.type="submit";
  const discard=node("button","放弃修改","ghost");discard.type="button";
  discard.addEventListener("click",()=>run(async()=>{
    if (editor.dataset.busy || (editor.dataset.dirty && !await ask("将清除这份表单中尚未提交的内容。","放弃修改"))) return;
    editor.reset();
    delete editor.dataset.dirty;
    delete editor.dataset.requestId;
    const details = editor.closest("details");
    if (details) {details.open = false;focusControl(details.querySelector("summary"));}
  }));
  actions.append(button,discard);editor.append(actions);
}
function taskPaths(editor, name) { return field(editor,name).value.split(/\r?\n/).map(value=>value.trim()).filter(Boolean); }
function planFields(editor) {
  return Object.fromEntries(["command","input_paths","output_paths","timeout_s"].map(name=>[name,field(editor,name).value]));
}
async function finishTaskEdit(editor, message) {
  delete editor.dataset.dirty;delete editor.dataset.requestId;
  notice(message);
  const others = [...$("task-detail").querySelectorAll('form[data-dirty="1"],form[data-busy="1"]')].some(item => item !== editor);
  if (!others) await loadTasks(true,editor);
  else notice(message + " 另有未提交的修改，已保留。");
}
function renderQuestions(panel, task, canWrite) {
  for(const question of task.questions || []) {
    const current=question.task_revision===task.revision;
    const section=node("section","","task-question");
    section.append(node("h3",question.state==="open" && current ? "需要补充的信息" : "补充信息记录"));
    section.append(node("p",question.question));
    if(question.state==="answered") {
      section.append(node("pre",question.answer || ""));
      section.append(node("p",`${current ? "已回答" : "旧版本的回答"} · ${date(question.answered_at)}`,"hint"));
    } else if(question.state==="open" && current && canWrite) {
      const editor=node("form");
      editor.addEventListener("input",()=>{taskEdits++;editor.dataset.dirty="1";});
      const choices=question.choices || [];
      const control=taskField(editor,"answer","你的回答",{kind:choices.length ? "select" : "textarea",maxLength:4000});
      if(choices.length) {
        const placeholder=node("option","请选择");placeholder.value="";placeholder.disabled=true;placeholder.selected=true;control.append(placeholder);
        for(const choice of choices) {const option=node("option",choice);option.value=choice;control.append(option);}
      }
      editor.append(node("p","回答会解除等待。执行内容如需调整，请另存一份计划并审批。","hint"));
      submitButton(editor,"提交回答");
      bindFormElement(editor,async f=>{
        await api(`/api/v3/tasks/${encodeURIComponent(task.id)}/questions/${encodeURIComponent(question.id)}/answer`,{
          method:"POST",body:buildAnswerRequest(field(f,"answer").value,task.revision),
        });
        await finishTaskEdit(f,"回答已保存，任务可以继续。");
      });section.append(editor);
    } else section.append(node("p",question.state==="open" ? "等待有编辑权限的成员回答。" : "这条问题已关闭。","hint"));
    panel.append(section);
  }
}
function renderTaskEditors(panel, task, jobs) {
  const currentJobs=jobs.filter(job=>job.task_revision===task.revision);
  const active=jobs.some(job=>["submitting","admitted","running","collecting","uncertain"].includes(job.state));
  const canContinue=!["failed","cancelled","cancel_requested","expired","rejected"].includes(task.state);
  const openQuestion=(task.questions || []).some(question=>question.state==="open" && question.task_revision===task.revision);
  if(canContinue && !active && !openQuestion) {
    const editor=taskEditor(panel,"＋ 等待成员补充信息",async f=>{
      if(!f.dataset.requestId) f.dataset.requestId=crypto.randomUUID();
      await api(`/api/v3/tasks/${encodeURIComponent(task.id)}/questions`,{method:"POST",body:{
        expected_revision:task.revision,request_id:f.dataset.requestId,
        question:field(f,"question").value.trim(),choices:taskPaths(f,"choices"),
      }});await finishTaskEdit(f,"问题已保存，后续执行等待回答。");
    });
    taskField(editor,"question","需要确认什么？",{kind:"textarea",maxLength:1000});
    taskField(editor,"choices","可选答案",{kind:"textarea",required:false,placeholder:"每行一个，最多十项；留空允许填写文字"});
    editor.append(node("p","暂停尚未开始的执行，直到当前空间的成员回答。","hint"));
    submitButton(editor,"保存问题并等待");
  }
  if(canContinue && currentJobs.length<8) {
    const step=String(currentJobs.reduce((maximum,job)=>Math.max(maximum,Number(job.step_id)||0),0)+1);
    const editor=taskEditor(panel,`＋ 添加第 ${step} 步`,async f=>{
      await api(`/api/v3/tasks/${encodeURIComponent(task.id)}/steps`,{method:"POST",body:buildStepRequest(planFields(f),task.revision,step)});
      await finishTaskEdit(f,"新步骤已保存，等待审批；前一步成功后才会执行。");
    });
    taskField(editor,"command","执行命令",{kind:"textarea",maxLength:16000});
    taskField(editor,"input_paths","输入文件",{kind:"textarea",required:false,placeholder:"当前工作区的相对路径，每行一个"});
    taskField(editor,"output_paths","需要保留的输出文件",{kind:"textarea",required:false,placeholder:"例如：report.md"});
    const timeout=taskField(editor,"timeout_s","最长执行时间（秒）",{value:"900"});timeout.type="number";timeout.min="1";timeout.max="3600";
    editor.append(node("p","每一步单独批准。","hint"));
    submitButton(editor,"保存步骤并申请审批");
  }
  const revise=taskEditor(panel,"修改任务目标，建立新版本",async f=>{
    if(!await ask("未完成的旧计划将收到取消请求。新版本需要重新添加步骤并审批。","建立新版本")) return false;
    await api(`/api/v3/tasks/${encodeURIComponent(task.id)}/revise`,{method:"POST",body:{revision:task.revision,title:field(f,"title").value.trim()}});
    await finishTaskEdit(f,"已建立新版本。请添加并审批新的执行计划。");
  });
  taskField(revise,"title","新的任务目标",{value:task.title,maxLength:200});
  revise.append(node("p","未完成的旧计划会收到取消请求，旧结果仍可查看。新版本需要重新添加步骤并审批。","hint"));
  submitButton(revise,"建立新版本");
}
function renderLogs(section, task, job) {
  if(!job.current_attempt) return;
  const details=node("details","","task-logs");details.append(node("summary","执行日志"));
  const output=node("pre","展开查看最近的执行输出。");
  const update=node("button","刷新日志","ghost");update.type="button";
  details.append(output,update);section.append(details);
  let loading=false;
  const load=async()=>{
    if(loading) return;loading=true;update.disabled=true;
    try {
      const response=await api(`/api/v3/attempts/${encodeURIComponent(job.current_attempt)}/logs`);
      if(!output.isConnected || state.taskId!==task.id) return;
      const snapshots=response.logs || [];
      output.textContent=snapshots.length ? snapshots[snapshots.length-1].text || "暂无日志内容。" : "设备尚未报告日志。";
    } finally {loading=false;update.disabled=false;}
  };
  details.addEventListener("toggle",()=>{
    if(details.open) {openLogAttempts.add(job.current_attempt);run(load);}
    else openLogAttempts.delete(job.current_attempt);
  });
  update.addEventListener("click",()=>run(load));
  details.open=openLogAttempts.has(job.current_attempt);
}
function renderTask(task, jobs) {
  const panel = $("task-detail");
  signatures.set("task-detail",JSON.stringify([task,jobs]));
  const where = identity();
  panel.replaceChildren();
  panel.hidden = false;
  const heading=node("div","","detail-heading"),close=node("button","返回列表","ghost detail-close");close.type="button";
  close.addEventListener("click",()=>run(closeComputerTask));
  const title = node("h2",task.title || "任务详情");
  title.id = "computer-title";title.tabIndex = -1;
  heading.append(title,close);panel.append(heading);
  const taskState = task.state || task.status;
  const canManage=canWrite() && (state.me?.role==="owner" || state.me?.principal.id===task.actor_id);
  const steps=jobs || task.jobs || [];
  const meta=node("div","","task-meta");meta.append(badge(taskState),node("span",`第 ${task.revision} 版`));panel.append(meta);
  if (taskState === "uncertain") panel.append(node("p","设备状态暂时确认不了，会继续查。","hint"));
  if (!terminal.has(taskState) && canManage) {
    const cancel = node("button",taskState === "cancel_requested" ? "取消待确认" : "取消任务","ghost danger");
    cancel.disabled = taskState === "cancel_requested";
    cancel.addEventListener("click",() => run(async () => {
      if (cancel.disabled || !cancel.isConnected) return;
      cancel.disabled=true;
      try {
        if (!await ask(`「${task.title || "电脑任务"}」未执行的步骤将停止，已执行的操作不能撤回。`,"取消任务")) return;
        if (where !== identity() || !cancel.isConnected || state.taskId !== task.id || !canWrite()) return;
        await api(`/api/v3/tasks/${encodeURIComponent(task.id)}/cancel`,{method:"POST",body:{}});
        notice("已提交取消请求。");
        await loadTasks();
      } finally {cancel.disabled=false;}
    }));
    meta.append(cancel);
  }
  renderQuestions(panel,task,canWrite());
  for (const job of steps) {
    const section=node("section");
    section.append(node("h3",`第 ${job.step_id} 步${job.task_revision!==task.revision ? ` · 旧版本 ${job.task_revision}` : ""}`));
    if (steps.length > 1 || (job.state || job.status) !== taskState) section.append(badge(job.state || job.status));
    section.append(node("pre",job.plan?.command || job.command || ""));
    const plan=job.plan || {};
    const inputs=(plan.input_manifest || []).map(item => `${item.path}（${item.size} 字节）`).join("\n");
    const outputs=(plan.output_paths || []).join("、");
    section.append(node("p",`最长 ${plan.timeout_s || 900} 秒 · ${plan.network === "none" ? "不连接网络" : "按批准的网络范围执行"}`,"hint"));
    if (inputs) {
      const files=node("details");files.open = (job.state || job.status)==="awaiting_approval";
      files.append(node("summary","输入文件"),node("pre",inputs));section.append(files);
    }
    if (outputs) section.append(node("p",`保留成果：${outputs}`,"hint"));
    if ((job.state || job.status) === "awaiting_approval") {
      if (canApproveTask(task,job)) {
        section.append(reviewActions(job,task.title || "电脑任务"));
      } else section.append(node("p",job.task_revision !== task.revision ? "旧计划不能在当前版本批准。" : "等待电脑负责人批准。","hint"));
    }
    renderLogs(section,task,job);
    const result=job.result;
    if (result) {
      section.append(node("h3","执行结果"));
      if (result.stale_revision) section.append(node("p","这是旧版本任务的成果，未推进当前任务。","hint"));
      if (result.stdout) section.append(node("pre",String(result.stdout)));
      if (result.stderr) section.append(node("pre",String(result.stderr)));
      if (result.error) section.append(node("p",String(result.error),"hint"));
      if (result.exit_code !== undefined && result.exit_code !== null) section.append(node("p",`退出状态：${result.exit_code}`,"hint"));
      for (const artifact of result.artifacts || []) {
        const id=typeof artifact === "string" ? artifact : artifact.id || artifact.artifact_id;
        if (!id) continue;
        const name=artifact.name || artifact.filename;
        const download=workButton(name || "下载成果","button");
        download.addEventListener("click",()=>run(async()=>{
          if (!download.isConnected || where!==identity() || download.hasAttribute("aria-busy")) return;
          download.setAttribute("aria-busy","true");
          try { await downloadArtifact("/api/artifacts/"+encodeURIComponent(id),name); }
          finally { download.removeAttribute("aria-busy"); }
        }));
        section.append(download);
      }
    }
    panel.append(section);
  }
  if(canManage) renderTaskEditors(panel,task,steps);
}
async function loadMembers() {
  const serial = ++reads.members;
  const data = await api("/api/v3/members");
  if (serial !== reads.members) return;
  memberItems = data.members || [];
  $("members-search-box").hidden = memberItems.length < 2;
  if (memberItems.length < 2) input("members-search").value = "";
  $("members-heading").textContent = memberItems.length ? `当前成员 · ${memberItems.length}` : "当前成员";
  renderMembers();
}

function renderMembers() {
  const list = $("members-list");
  const query = input("members-search").value.trim().toLowerCase();
  const where = identity();
  if (unchanged("members",[memberItems,query,where])) return;
  const rows = [];
  for (const member of memberItems) {
    const name = personName(member.display_name || member.name);
    const role = ROLE_WORDS[member.role] || "成员";
    const principalId = member.principal_id || member.id;
    const own = principalId === state.me?.principal.id;
    if (query && ![name,role,own ? "我" : ""].some(text => text.toLowerCase().includes(query))) continue;
    const manageable = managesMembers() && principalId;
    const row = node(manageable ? "summary" : "div","","row member-row");
    const copy = node("div","","row-copy");
    copy.append(node("strong",name));
    if (own) copy.append(node("span","我"));
    const avatar = node("span",Array.from(name)[0],"member-avatar");
    avatar.setAttribute("aria-hidden","true");
    row.append(avatar,copy);
    if (manageable) {
      const record = node("details","","member-record");
      record.name = "member-management";
      row.setAttribute("aria-label",`${name}${own ? "（我）" : ""}，${role}，管理成员`);
      row.append(node("span",role,"member-role"),icon("chevron"));
      const actions = node("div","","actions member-actions"), select = node("select");
      select.setAttribute("aria-label",`设置 ${name} 的角色`);
      for (const [value,label] of Object.entries(ROLE_WORDS)) {
        const option = node("option",label);
        option.value = value;
        select.append(option);
      }
      select.value = member.role;
      const revoke = workButton(own ? "退出项目" : "移除","ghost danger");
      revoke.setAttribute("aria-label",own ? "退出当前项目" : `从项目移除 ${name}`);
      const valid = () => where === identity() && row.isConnected && managesMembers();
      async function change(remove) {
        if (!valid() || select.disabled) return;
        const target = select.value;
        if (!remove && (!Object.hasOwn(ROLE_WORDS,target) || target === member.role)) return;
        select.disabled = revoke.disabled = true;
        try {
          const detail = remove ? `${own ? "你" : name}将无法访问当前项目，个人空间不受影响。` :
            `「${name}」将从${role}变为${ROLE_WORDS[target]}。${target === "owner" ? "负责人能管理成员和项目规则。" : ""}`;
          const drafts = own && hasDrafts() ? "当前空间未提交的内容会被清除。" : "";
          if (!await ask(detail + "该成员未结束的电脑任务会收到取消请求。" + drafts,remove ? (own ? "退出项目" : "移除成员") : "更改角色") || !valid()) return;
          const data = await api("/api/v3/members");
          const latest = data.members?.find(item => (item.principal_id || item.id) === principalId);
          if (!valid()) return;
          if (!latest || latest.role !== member.role || latest.version !== member.version) {
            await loadMembers();
            notice("成员权限已变化，请重新核对。",true);
            return;
          }
          // Leaving revokes this page's project membership. Verify its personal destination first.
          // 主动退项后原绑定失效，先用原绑定核准本人的个人空间。
          let home = null;
          if (remove && own) {
            const space = personalSpace();
            if (!space) return expirePage();
            home = await identityRequests.request(switchPath(space));
            if (!valid()) return;
            if (!matchesPage(home,state.me,space)) return expirePage();
          }
          const body = remove ? {principal_id:principalId,revoke:true} : {principal_id:principalId,role:target};
          await api("/api/v3/members",{method:"POST",body});
          if (home) {
            if (await switchSpace(home.space_id,{discard:true,from:home})) notice("已离开该项目，已切换到可访问的空间。");
            return;
          }
          if (await loadMe()) {
            await loadMembers();
            notice(remove ? "成员已移除。" : "角色已更新。");
          }
        } finally {
          select.value = member.role;
          select.disabled = revoke.disabled = false;
        }
      }
      select.addEventListener("change",() => run(() => change(false)));
      revoke.addEventListener("click",() => run(() => change(true)));
      actions.append(select,revoke);
      record.append(row,actions);
      rows.push(record);
    } else {
      row.append(node("span",role,"member-role"));
      rows.push(row);
    }
  }
  list.replaceChildren(...rows);
  if (!rows.length) empty(list,query ? "没有匹配的成员。" : "此空间没有其他成员。");
}

function deviceRow(symbol, label, description) {
  const row = node("div","","row device-row"), copy = node("div","","row-copy");
  copy.append(node("strong",label));
  if (description) copy.append(node("span",description));
  row.append(icon(symbol),copy);
  return row;
}

function removeControl(label, description, action, check = () => true) {
  const where = identity();
  const control = workButton(label,"ghost danger");
  control.addEventListener("click",() => {
    if (control.disabled || !control.isConnected || where !== identity()) return;
    control.disabled = true;
    run(async () => {
      try {
        if (await ask(description,label) && where === identity() && control.isConnected && check()) await action();
      } finally {control.disabled = false;}
    });
  });
  return control;
}

function renderNodes(items, observations) {
  const byId = new Map(observations.filter(item => item.id).map(item => [item.id,item.online]));
  const statuses = items.map(item => byId.get(item.id) ?? item.online);
  if (unchanged("nodes-list",[items,statuses,identity()])) return;
  const list = $("nodes-list");
  list.replaceChildren();
  for (const [index,device] of items.entries()) {
    const label = device.label || device.name || "执行电脑";
    const row = deviceRow("terminal",label,device.last_seen_at ? `最近连接 ${date(device.last_seen_at)}` : "");
    const live = statuses[index] === true && !device.revoked_at;
    const inactive = !device.last_seen_at ? "等待连接" : statuses[index] === false ? "离线" : "状态未知";
    row.append(node("span",device.revoked_at ? "已撤销" : live ? "在线" : inactive,live ? "badge good" : "badge"));
    if (state.me?.principal.is_admin && device.id && !device.revoked_at) {
      row.append(removeControl("撤销",`「${label}」将失去所有空间的执行权限。已在电脑上执行的操作无法撤回。`,async () => {
        const result = await api(`/api/v3/nodes/${encodeURIComponent(device.id)}/revoke`,{method:"POST",body:{}});
        notice(result.ok ? "已撤销执行电脑。" : "未确认撤销，请核对电脑状态。",!result.ok);
        await loadDevices();
      },() => state.me?.principal.is_admin));
    }
    list.append(row);
  }
  if (!items.length) empty(list,"还没有执行电脑。");
}

function renderSessions(items) {
  if (unchanged("devices-list",items)) return;
  const sessions = $("devices-list");
  sessions.replaceChildren();
  for (const device of items) {
    const label = device.label || device.agent || "浏览器设备";
    const row = deviceRow("devices",label,device.last_seen_at ? `最近使用 ${date(device.last_seen_at)}` : "");
    if (device.id != null) {
      const revoke = removeControl("撤销",`「${label}」将立即退出账号。若是当前设备，未保存的内容会丢失。`,async () => {
        await api(`/api/v3/devices/${encodeURIComponent(device.id)}/revoke`,{method:"POST",body:{}});
        if (await loadMe()) {
          await loadDevices();
          notice("已撤销登录设备。");
        }
      });
      revoke.setAttribute("aria-label",`撤销登录设备 ${label}`);
      row.append(revoke);
    }
    sessions.append(row);
  }
  if (!items.length) empty(sessions,"没有活动登录设备。");
}

function renderBindings(items) {
  if (unchanged("channel-bindings-list",items)) return;
  const bindings = $("channel-bindings-list");
  bindings.replaceChildren();
  for (const binding of items) {
    const label = {telegram:"Telegram",dingtalk:"钉钉"}[binding.channel] || binding.channel;
    const account = String(binding.sender_id || "");
    const masked = account.length > 6 ? `••••${account.slice(-4)}` : "••••";
    const detail = [binding.bound_at && `绑定于 ${date(binding.bound_at)}`,binding.active === false && "权限已变化，请重新绑定"].filter(Boolean).join(" · ");
    const row = deviceRow("chat",label,detail);
    const value = node("span",masked,"binding-account");
    const reveal = workButton("","ghost reveal-account");
    const paint = visible => {
      value.textContent = visible ? account : masked;
      reveal.replaceChildren(icon(visible ? "eyeOff" : "eye"));
      const action = visible ? "隐藏账号" : "显示账号";
      reveal.title = action;
      reveal.setAttribute("aria-label",`${action} · ${label}`);
      reveal.setAttribute("aria-expanded",String(visible));
    };
    paint(false);
    reveal.addEventListener("click",() => paint(reveal.getAttribute("aria-expanded") !== "true"));
    const group = node("div","","binding-identity");
    group.append(value,reveal);
    const remove = removeControl("解除绑定",`${label} 账号 ${masked} 将无法通过聊天继续访问当前空间。`,async () => {
      await api("/api/v3/channel-bindings/revoke",{method:"POST",body:{channel:binding.channel,account_id:binding.account_id,sender_id:binding.sender_id}});
      notice("已解除聊天账号绑定。");
      await loadDevices();
    });
    row.append(group,remove);
    bindings.append(row);
  }
  if (!items.length) empty(bindings,"当前空间没有绑定聊天账号。");
}

async function loadDevices() {
  const serial = ++reads.devices;
  const [nodes,devices,diagnostics,channels] = await Promise.all([
    api("/api/v3/nodes"),api("/api/v3/devices"),api("/api/v3/diagnostics"),api("/api/v3/channel-bindings"),
  ]);
  if (serial !== reads.devices) return;
  renderDiagnostics(diagnostics);
  renderNodes(nodes.nodes || [],diagnostics.nodes || []);
  renderSessions(devices.devices || []);
  renderBindings(channels.bindings || []);
}
// What is to happen once the person has read and closed the dialog (`then`), e.g. going on into
// a project after saving the recovery code. Closing it from the program never runs it.
// 这个人读完并关掉对话框之后要发生什么（`then`），比如保存了恢复码之后，继续进入一个项目。从程序里
// 关闭它，绝不会运行它。
let afterSecret = null;
let secretGeneration = 0;
function showSecretValue(visible) {
  $("secret-mask").hidden = visible;
  input("secret-value").hidden = !visible;
  $("secret-toggle").textContent = visible ? "隐藏" : "显示";
  $("secret-toggle").setAttribute("aria-expanded",String(visible));
}
// `command` is something to paste into a terminal, shown below the code with a button of its own:
// connecting a computer to an assistant takes both, the command first and the code when it asks.
// `command` 是要粘贴进终端的东西，显示在码的下面，带着它自己的按钮：把一台电脑连接到助手，两样都要，
// 先是命令，等它问的时候再给码。
function showSecret(title,value,description,extra="",{done="完成",then=null,command=null}={}) {
  secretGeneration++;
  showSecretValue(false);
  $("secret-title").textContent=title;$("secret-description").textContent=description;
  input("secret-value").value=value;$("secret-extra").textContent=extra;
  $("secret-command-box").hidden=!command;
  $("secret-command-label").textContent=command?.label || "";$("secret-command").textContent=command?.text || "";
  $("secret-copy").textContent="复制";$("secret-copy-command").textContent="复制命令";$("secret-close").textContent=done;
  afterSecret=then;
  const dialog = /** @type {HTMLDialogElement} */ ($("secret-dialog"));
  if (!dialog.open) dialog.showModal();
}
function forgetSecret() {
  secretGeneration++;
  showSecretValue(false);
  $("secret-title").textContent=$("secret-description").textContent="";
  input("secret-value").value="";$("secret-extra").textContent="";
  $("secret-command-box").hidden=true;$("secret-command-label").textContent="";$("secret-command").textContent="";
}
/**
 * Select a block of text, so it can be copied by hand on a page that has no clipboard.
 *
 * 选中一段文字，这样在没有剪贴板的页面上，也可以手动复制。
 */
function selectText(el) {
  const selection=getSelection();if(!selection)return;
  const range=document.createRange();range.selectNodeContents(el);selection.removeAllRanges();selection.addRange(range);
}
async function copySecret(command) {
  const generation = secretGeneration;
  const value = command ? $("secret-command").textContent : input("secret-value").value;
  if (!value || !$("secret-dialog").open) return;
  try {
    await navigator.clipboard.writeText(value);
    if (generation !== secretGeneration) return;
    $("secret-copy").textContent = command ? "复制" : "已复制";
    $("secret-copy-command").textContent = command ? "已复制" : "复制命令";
  } catch {
    if (generation !== secretGeneration || document.hidden || !$("secret-dialog").open) return;
    if (command) selectText($("secret-command"));
    else {
      showSecretValue(true);
      input("secret-value").focus();
      input("secret-value").select();
    }
  }
}
function closeSecret() {
  afterSecret=null;
  const dialog=/** @type {HTMLDialogElement} */ ($("secret-dialog"));
  if (dialog.open) dialog.close();
  forgetSecret();
}
function finishSecret() { const next=afterSecret;closeSecret();next?.(); }
/**
 * Where this page can be reached from another device, and whether only this computer can open it.
 *
 * 从另一台设备，可以在哪里访问这个页面，以及是不是只有这台电脑能打开它。
 */
async function reachable() {
  const here = new URL(location.origin);
  if (!["127.0.0.1","localhost","[::1]"].includes(here.hostname)) return {origin:here.origin,local:false};
  try {
    const { connection } = await api("/api/session");
    if (connection?.address && connection.via !== "local") return {origin:new URL(connection.address).origin,local:false};
  } catch (error) { if (error?.name === "AbortError") throw error; }
  return {origin:here.origin,local:true};
}
const LOCAL_ONLY = "这个地址只有这台电脑打得开。要让别人用，先设置对外访问地址，见「手机连接」文档。";
async function inviteLink(code,kind) {
  const { origin, local } = await reachable();
  const url=new URL(kind === "pair" ? "/" : "/workspace",origin);url.hash=`${kind}=${encodeURIComponent(code)}`;
  return {link:url.toString(),local};
}
function bindFormElement(f,handler) {
  f.addEventListener("submit",event => {
    event.preventDefault();
    if (f.dataset.busy || f.isConnected === false) return;
    const where = identity();
    f.dataset.busy="1";f.setAttribute("aria-busy","true");
    const controls=[...f.elements].filter(item=>"disabled" in item);
    const disabled=controls.map(item=>item.disabled);
    for(const item of controls) item.disabled=true;
    run(async () => {try {
      if (where !== identity() || f.isConnected === false) return;
      if (await handler(f) !== false) delete f.dataset.dirty;
    } finally {
      delete f.dataset.busy;f.removeAttribute("aria-busy");
      controls.forEach((item,index)=>{item.disabled=disabled[index];});
    }});
  });
}
function bindForm(id,handler) { bindFormElement(form(id),handler); }
function bindButton(id,handler) {
  const button=$(id);
  button.addEventListener("click",()=>{
    if(button.disabled) return;
    button.disabled=true;
    run(async()=>{try {await handler();} finally {button.disabled=false;}});
  });
}

bindForm("enroll-form",async f => {
  const joined=await api("/api/v3/enroll",{method:"POST",body:{code:field(f,"code").value.trim(),display_name:field(f,"display_name").value.trim()}});
  state.pendingInvite="";state.invite=null;f.reset();state.space="";
  // The recovery code is shown once. Whoever has read it goes on into the project they came for.
  // 恢复码只显示一次。读过的人，继续进入他们为之而来的项目。
  if(joined.recovery_code) showSecret("保存你的恢复码",joined.recovery_code,"只显示这一次。所有设备都登不进去时，用它恢复账号。","",{done:"我已保存，进入对话",then:()=>enterProject(joined)});
  else enterProject(joined);
});
bindForm("recover-form",async f => {
  const value = field(f,"code").value.trim();
  const pairing = parsePairingLink(value, location.origin);
  if (!pairing && (/^(?:#|[a-z][a-z\d+.-]*:)/i.test(value) || /[#&?]pair=/.test(value))) {
    throw new Error("配对链接不完整，或不是当前助理的链接。请重新复制完整链接；恢复码只需粘贴代码本身。");
  }
  try {await api(pairing ? "/api/pair" : "/api/v3/recover",{method:"POST",body:{code:pairing || value}});}
  catch(error) {error.about=pairing ? "pairing" : "recovery";throw error;}
  state.space="";
  // A successful exchange does not prove that this browser retained its new session cookie.
  // Keep the entered link and invitation until the authenticated follow-up confirms access.
  // 兑换成功，并不能证明这个浏览器保留了新的会话 cookie。输入的链接和邀请先留着，等带登录态的
  // 后续请求确认能访问了，再清掉。
  if (!await loadMe()) throw new Error("浏览器没有保留登录状态。请允许此网站使用 Cookie，并使用同一个访问地址后重新生成登录链接或恢复码。");
  f.reset();
  // They came with an invitation and have just shown who they are: go on into the project.
  // 他们是带着邀请来的，刚刚证明了自己是谁：继续进入项目。
  if(state.pendingInvite) {
    try {await acceptInvite();return;}
    catch(error) {
      if (!await loadMe()) throw new Error("当前设备的登录状态已丢失，尚未加入项目。请重新登录后再接受邀请。");
      state.pendingInvite="";state.invite=null;renderInvite();await refresh();notice(`已恢复访问，但没能加入项目：${readable(error)}`,true);return;
    }
  }
  await refresh();notice(pairing ? "已登录原账号。" : "已恢复访问。请在设备页撤销丢失设备，并生成新的恢复码。");
});
bindButton("accept-invite",async () => {
  if(state.invite?.unavailable) {state.pendingInvite="";state.invite=null;renderInvite();return;}
  await acceptInvite();
});
bindForm("space-form",async f => {
  if (!state.me) return false;
  if (hasDrafts(f) && !await ask("创建后会进入新项目，其他页面尚未提交的内容会清除。","创建并进入",false)) return false;
  const data = await api("/api/v3/spaces",{method:"POST",body:{name:field(f,"name").value.trim()}});
  const space = data.space?.id || data.id;
  if (!space) throw new Error("未能确认新项目，请先刷新项目列表。");
  f.reset();
  showForm("space-create",false,false);
  if (await switchSpace(space,{discard:true}) && state.tab !== "spaces") await selectTab("spaces");
});
bindForm("invite-form",async f => {
  const where = identity();
  const role = field(f,"role").value;
  if (!managesMembers() || !Object.hasOwn(ROLE_WORDS,role)) return false;
  if (role === "owner" && !await ask("对方加入后能更改项目规则、授予权限和移除其他成员。","邀请负责人",false)) return false;
  if (where !== identity() || !managesMembers()) return false;
  const data = await api("/api/v3/invites",{method:"POST",body:{role,label:field(f,"label").value.trim()}});
  const {link,local} = await inviteLink(data.code,"invite");
  if (where !== identity() || !managesMembers()) return false;
  f.reset();
  showForm("invite-member",false);
  showSecret("项目邀请",link,`仅发给受邀人。对方将以${ROLE_WORDS[role]}身份加入当前项目。`,`${local ? LOCAL_ONLY + " " : ""}只能用一次，有效期至 ${date(data.expires_at)}。`);
});
bindButton("revoke-invites",async () => {
  if (!managesMembers() || !await ask("当前项目所有未使用的邀请链接将立即失效。已加入的成员不受影响。","撤销邀请")) return;
  const { revoked } = await api("/api/v3/invites/revoke",{method:"POST",body:{}});
  notice(revoked ? `已收回 ${revoked} 条还没用的邀请。` : "没有还没用的邀请。");
});
bindForm("task-form",async f => {
  const where = identity();
  const change = taskEdits;
  if (!canWrite() || !await mayReplaceTask() || where !== identity()) return false;
  if (!f.dataset.requestId) f.dataset.requestId = crypto.randomUUID();
  const body = buildTaskRequest({...planFields(f),title:field(f,"title").value},f.dataset.requestId);
  const data = await api("/api/v3/tasks",{method:"POST",body});
  const id = data.task?.id || data.id;
  if (!id) throw new Error("未能确认提交结果，请先刷新电脑任务。");
  f.reset();
  delete f.dataset.requestId;
  showForm("computer-create",false,false);
  if (change !== taskEdits || $("task-detail").querySelector('form[data-busy="1"]')) {
    notice("任务已提交审批，原任务中未提交的内容已保留。");
    await loadTasks();
    return;
  }
  state.taskId = id;
  openLogAttempts.clear();
  $("task-detail").replaceChildren();
  $("task-detail").hidden = true;
  signatures.delete("task-detail");
  input("computer-search").value = "";
  taskFilter = false;
  notice("已提交审批。");
  await loadTasks();
  if (state.taskId === id) focusControl($("task-detail").querySelector("h2"));
});
form("task-form").addEventListener("input",()=>{if(!form("task-form").dataset.busy) delete form("task-form").dataset.requestId;});
bindForm("device-pair-form",async f => {
  if (!state.me) return false;
  const where = identity();
  const data = await api("/api/v3/devices/pair",{method:"POST",body:{label:field(f,"label").value.trim()}});
  const {link,local} = await inviteLink(data.code,"pair");
  if (where !== identity()) return false;
  f.reset();
  showForm("pair-device",false);
  showSecret("本人设备配对",link,"拿到链接的人能登录你的账号。只在自己的新设备上打开。",`${local ? LOCAL_ONLY + " " : ""}有效期至 ${date(data.expires_at)}。`);
});
bindForm("node-invite-form",async f => {
  if (!state.me?.principal.is_admin) return false;
  const data = await api("/api/v3/node-invites",{method:"POST",body:{label:field(f,"label").value.trim(),space_ids:[state.space]}});
  f.reset();
  $("node-invite-details").open = false;
  focusControl($("node-invite-details").querySelector("summary"));
  showSecret("连接执行电脑",data.code,"在这台电脑的终端运行命令，按提示粘贴代码。",`配对后运行 pa node run。代码有效期至 ${date(data.expires_at)}。`,{
    command:{label:"配对命令",text:`pa node pair --url ${location.origin}`},
  });
});
bindButton("channel-pair-button",async () => {
  if (!canWrite()) return;
  const data = await api("/api/v3/channel-binding",{method:"POST",body:{}});
  showSecret("绑定聊天账号",`/bind ${data.code}`,"请在 Telegram 或钉钉里私聊机器人发送命令。",`仅能使用一次，有效期至 ${date(data.expires_at)}。`);
});
bindButton("recovery-button",async () => {
  if (!state.me || !await ask("旧恢复码会立即失效。新恢复码只显示一次，请在关闭前保存。","生成新恢复码")) return;
  const data = await api("/api/v3/recovery-code",{method:"POST",body:{}});
  showSecret("保存新的恢复码",data.code,"旧恢复码已失效。请在关闭前保存新码。");
});
bindButton("retry-workspace",() => pageExpired ? location.replace("/workspace") : openWorkspace());
bindButton("logout-button",async () => {
  if (!state.me || !await ask("此设备将退出账号，未提交的内容会被清除。再次登录需要配对链接或恢复码。","退出当前设备")) return;
  await api("/api/logout",{method:"POST",body:{}});
  showLogin();
  notice("已退出当前设备。");
});
$("space-select").addEventListener("change",event=>run(()=>switchSpace(event.target.value)));
$("open-obsidian").addEventListener("click",() => run(openObsidian));
for (const name of Object.keys(knowledgeLabels)) {
  const tab = $("knowledge-view-" + name);
  tab.addEventListener("keydown",focusKnowledgeTab);
  tab.addEventListener("click",() => run(async () => {
    if (state.tab !== "knowledge" || !canManageMemory(state) || name === state.knowledgeView) return;
    if (!await selectTab("knowledge",{knowledgeView:name,focus:false})) {
      focusControl($("knowledge-view-" + state.knowledgeView));
    }
  }));
}
// Vault navigation listens on the outer panel. Keep Escape local to the selected memory view.
// 笔记的返回键监听外层面板，记忆页的 Esc 只交给当前视图处理。
for (const control of [$("knowledge-memory"),$("knowledge-switch"),$("knowledge-title").parentElement]) control.addEventListener("keydown",event => {
  if (memorySelected() && event.key === "Escape") event.stopPropagation();
});
$("mcp-toggle").addEventListener("click",() => {
  if ($("mcp-overview").hidden) run(readMcp);
  else closeMcp();
});
$("mcp-refresh").addEventListener("click",() => { if (!$("mcp-overview").hidden) run(readMcp); });
$("mcp-panel").addEventListener("keydown",event => {
  if (event.key !== "Escape" || event.isComposing || event.keyCode === 229 || event.defaultPrevented || $("mcp-overview").hidden) return;
  event.preventDefault();
  closeMcp();
  focusControl($("mcp-toggle"));
});

for (const id of Object.keys(forms)) wireForm(id);
for (const tab of Object.keys(WORKSPACE_TABS)) $("refresh-" + tab).addEventListener("click",() => run(() => refresh(true)));
for (const view of ["collaboration","computer"]) {
  const tab = $("task-view-" + view);
  tab.addEventListener("click",() => run(() => selectTaskView(view)));
  tab.addEventListener("keydown",switchTaskTab);
}
for (const [id,render] of [["members-search",renderMembers],["computer-search",renderComputerList]]) {
  const search = input(id);
  search.addEventListener("input",event => { if (!event.isComposing) render(); });
  search.addEventListener("compositionend",() => render());
}
$("computer-filter").addEventListener("click",() => {
  taskFilter = !taskFilter;
  renderComputerList();
});
input("computer-search").addEventListener("keydown",computerListKey);
$("tasks-list").addEventListener("keydown",computerListKey);
$("secret-close").addEventListener("click",finishSecret);
$("secret-dialog").addEventListener("close",() => {
  const dialog = /** @type {HTMLDialogElement} */ ($("secret-dialog"));
  if (dialog.open) return;
  forgetSecret();
  const next = afterSecret;
  afterSecret = null;
  next?.();
});
$("secret-toggle").addEventListener("click",() => showSecretValue(input("secret-value").hidden));
$("secret-copy").addEventListener("click",() => run(() => copySecret(false)));
$("secret-copy-command").addEventListener("click",() => run(() => copySecret(true)));
document.addEventListener("visibilitychange",() => {
  windowBlurred = false;
  if (document.hidden) suspendPrivateViews();
  else run(resumeWorkspace);
});
$("workspace-check").addEventListener("cancel",event=>event.preventDefault());
$("verify-workspace").addEventListener("click",()=>run(resumeWorkspace));
window.addEventListener("blur",()=>{
  windowBlurred = Boolean(state.me && !document.hidden);
  if (windowBlurred) maskPrivateFields();
});
window.addEventListener("focus",()=>{
  if (!windowBlurred || !state.me || document.hidden) return;
  windowBlurred = false;
  if (!privatePending) suspendPrivateViews();
  run(resumeWorkspace);
});
window.addEventListener("offline",suspendPrivateViews);
window.addEventListener("online",() => run(resumeWorkspace));
window.addEventListener("pagehide",() => { suspendPrivateViews(); clearMemory(); });
window.addEventListener("pageshow",event => { if (event.persisted) run(resumeWorkspace); });
// Avoid replacing a member selector or a pending decision during a background refresh.
// 后台刷新时保留正在选择的角色和等待确认的操作。
setInterval(() => {
  if (!state.me || !privateReady() || memorySelected() || refreshing || resuming || pendingDecision || document.querySelector("dialog[open]")) return;
  if ($("panel-" + state.tab).getAttribute("aria-busy") === "true") return;
  if (state.tab === "spaces" && $("members-list").contains(document.activeElement)) return;
  if (state.tab === "tasks" && $("tasks-list").querySelector('[aria-busy="true"]')) return;
  refreshing = true;
  run(async () => {try {await refresh();} finally {refreshing = false;}});
},8000);
labelTaskNavigation();
labelPrivateViews();
for (const element of document.querySelectorAll("[data-work-icon]")) element.prepend(icon(element.dataset.workIcon));
$("login-mark").prepend(createAgentMark(document,"tile"));
productShell = createProductShell({
  document,content:document.querySelector(".shell"),current:state.tab,resolve:scopedUrl,
  onNavigate:tab => run(() => selectTab(tab)),spaceControl:$("space-select"),
  commands:workspaceCommands,enabled:false,
});
document.querySelector(".masthead").prepend(productShell.toggle);
$("header-chat-link").before(productShell.commandButton);
$("space-control-source").remove();
$("notice-close").addEventListener("click",() => notice(""));
document.addEventListener("keydown",workspaceKey);
window.addEventListener("popstate",()=>run(followLocation));
window.addEventListener("hashchange",forwardPairingLink);
window.addEventListener("beforeunload",event=>{if(hasDrafts()){event.preventDefault();event.returnValue="";}});
for(const id of ["task-form","space-form","invite-form","device-pair-form","node-invite-form"]) form(id).addEventListener("input",()=>{form(id).dataset.dirty="1";});
showPanel();
const syncScrolled=()=>{const scrolled=String(window.scrollY>64);if(document.documentElement.dataset.scrolled!==scrolled) document.documentElement.dataset.scrolled=scrolled;};
window.addEventListener("scroll",syncScrolled,{passive:true});
syncScrolled();
if (!pairingRedirect) run(openWorkspace);
