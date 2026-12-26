// The page. It draws what the server's database says and sends what the owner types; it keeps
// nothing of its own that the server does not also have, so closing it, losing the connection or
// opening it on another phone costs nothing.
//
// Everything is built with DOM calls and `textContent`. There is no innerHTML anywhere in this
// file, and none may be added: the page's policy forbids inline code, and the answers it shows can
// repeat text that someone else wrote.
// 页面。它绘制服务器数据库里的内容，并发送主人输入的内容；它自己不保存任何服务器没有的东西，所以关
// 掉它、断了网，或者在另一部手机上打开它，都不会有任何损失。
//
// 一切都用 DOM 调用和 `textContent` 构建。这个文件里没有任何 innerHTML，也不能加：页面的策略禁止内
// 联代码，而它显示的回答里，可能重复别人写的文字。

import { Live, api, artifactBlob, scopedArtifactBlob, agentSetupBlob, scopedURL, invalidateRequests, setRequestContext, onAccessLost, whoAmI } from "./api.js";
import { createAssistantCards, createAssistantWelcome, createChatAssignments } from "./assistant.js";
import { createChatLayout, createConversationSearch, recentQuestions } from "./chat-layout.js";
import { applyProductTheme, createAgentMark, createProductIcon, createProductShell } from "./product-shell.js";
import { activityLabel, connectionLabel, toolLabel, toolProgress } from "./activity.js";
import { taskLocale } from "./task-model.js";
import { audioDuration } from "./audio-metadata.js";
import {
  clockTime,
  commandHints,
  dayKey,
  dayLabel,
  durationLabel,
  expiresIn,
  newClientId,
  pageTitle,
  parsePairing,
} from "./format.js";
import { canRecord, record, shrinkImage } from "./media.js";
import { renderMarkdown } from "./md.js";
import { presentSheet, dismissSheet } from "./sheet.js";
import { Store } from "./store.js";

const PAGE_VERSION = new URL(import.meta.url).searchParams.get("v") ?? "";
const STICK_PX = 56;
const composing = event => event.isComposing || event.keyCode === 229;
// A path such as /reports or an unknown slash word is still a direct message.
// 只有本地快捷操作和服务端命令例外，路径等以斜线起头的正文仍然可以跳过记忆。
function assignmentShortcut(value) {
  const text = value.trim();
  const prefix = /^\/(single|swarm)(?:\s+([\s\S]*))?$/i.exec(text);
  if (prefix) return { kind: prefix[1].toLowerCase(), text: prefix[2] || "" };
  const suffix = /\s+\/(single|swarm)$/i.exec(text);
  return suffix ? { kind: suffix[1].toLowerCase(), text: text.slice(0, suffix.index) } : null;
}
const chatCommand = text => Boolean(assignmentShortcut(text)) ||
  /^\/(?:help|start|new|status|approvals|approve|deny)(?:@[\p{L}\p{N}_]+)?(?:\s|$)/iu.test(text.trimStart());
const chatMarker = value => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
const KEPT_NOTHING =
  "配对已完成，但浏览器没有保留登录状态。请允许此网站使用 Cookie，并确认使用的是同一个访问地址。";
const INCOMPLETE_PAIRING = "配对链接不完整，或不是当前助理的链接。请重新复制完整链接或代码。";
const THEMES = ["auto", "light", "dark"];

const root = document.getElementById("app");
const store = new Store();
let session = null;
let live = null;
let ui = null; // the chat's elements, once it is built / 聊天的各个元素，构建出来之后才有
let unread = 0;
let pinned = true; // the log was at its end the last time it moved / 上一次移动时，日志停在末尾
// 第一屏历史已经在页面上：从这里起，新的东西带着一点动画出现
let settled = false; // the first screenful of history is on the page: from here on, new things arrive with a flourish
// 已经完成过入场的节点的键
const entered = new Set(); // keys of nodes that have already made their entrance
const rendered = new Map(); // key -> { node, signature } / 键 -> { 节点, 签名 }
const nowSeconds = () => Date.now() / 1000;
onAccessLost(status => { if (ui) lostAccess(status); });
// 主体 id -> 名字，用于正在显示的项目里的人
const people = new Map(); // principal id -> name, for the people in the project being shown
// `people` 一变它就动，这样提到某个人的消息会被重新绘制
let peopleSeen = 0; // moves when `people` does, so the messages that name someone are drawn again
const ROLE_WORDS = { owner: "负责人", member: "成员", viewer: "访客" };
const spaceLabel = space => (space?.kind === "personal" ? "个人空间" : space?.name || "项目空间");
// The instance owner is stored as "Owner" until they are given another name; to other people that
// reads better as what it is.
// 实例的主人在被取一个别的名字之前，存的是 "Owner"；对别人来说，显示成它实际是什么，读起来更好。
const personName = name => (name === "Owner" ? "负责人" : name || "成员");

// ---- small helpers --------------------------------------------------------------------------
// ---- 小工具函数 ----
function h(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return node;
}

function icon(name) {
  const glyph = createProductIcon(document, name);
  glyph.setAttribute("class", "product-icon icon icon-" + name);
  return glyph;
}

function iconButton(name, label, onclick, extra = "") {
  return h("button", { type: "button", class: `icon-button ${extra}`.trim(), "aria-label": label, title: label, onclick }, icon(name));
}

function toast(message, { error = false } = {}) {
  if (!ui) return;
  const view = ui;
  const node = h("div", { class: `toast${error ? " error" : ""}`, role: error ? "alert" : "status", text: message });
  const leave = () => {
    if (node.dataset.leaving) return;
    node.dataset.leaving = "true";
    node.className = `${node.className} leaving`;
    setTimeout(() => node.remove(), 280);
  };
  node.addEventListener("click", leave);
  // Three at once is already too many to read: the oldest makes way.
  // 同时出现三条就已经多得读不过来：最旧的让位。
  while (view.toasts.children.length >= 3) view.toasts.children[0].remove();
  view.toasts.append(node);
  setTimeout(leave, error ? 7000 : 3500);
}

/**
 * True the first time a node is asked, once the opening screenful is on the page. A node that was
 * drawn with the opening screenful counts as having entered: when it is drawn again later (an
 * approval was answered, a message came in after it) it stays where it is, and does not arrive a
 * second time.
 *
 * 第一次被问到某个节点时返回 true，前提是第一屏内容已经在页面上。随第一屏画出来的节点，算已经入过场：
 * 它之后被重画（审批有了回答，后面来了一条消息）时，留在原处，不会再入场一次。
 */
function entrance(key) {
  if (entered.has(key)) return false;
  entered.add(key);
  return settled;
}

function reducedMotion() {
  return matchMedia("(prefers-reduced-motion: reduce)").matches;
}

// ---- theme ----------------------------------------------------------------------------------
function theme() {
  const selected = document.documentElement.dataset.theme;
  if (THEMES.includes(selected)) return selected;
  try {
    const stored = localStorage.getItem("pa-theme");
    return THEMES.includes(stored) ? stored : "auto";
  } catch { return "auto"; }
}

function applyTheme(value) {
  applyProductTheme(document, value);
}

// ---- boot -----------------------------------------------------------------------------------
async function main() {
  applyTheme(theme());
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => applyTheme(theme()));
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js", { updateViaCache: "none" }).catch(() => {});
  }
  await start();
}

let starting = null;
let startingCode = "";
function hasPairingFragment() { return new URLSearchParams(location.hash.slice(1)).has("pair"); }

// A hash change or a repeated click must not redeem the same one-time link twice. A different
// fragment arriving during sign-in is left in the address until the current request finishes.
// 地址里的片段变了，或者重复点击，都不能把同一条一次性链接兑换两次。登录过程中又来了一个不同的
// 片段，就先留在地址栏里，等当前这次请求结束再处理。
function start(notice = "", options = {}) {
  if (starting) return options.code && options.code !== startingCode ? starting.then(() => start(notice, options)) : starting;
  startingCode = options.code || parsePairing(location.hash, location.origin) || "";
  starting = startOnce(notice, options).finally(() => {
    const completedCode = startingCode;
    startingCode = "";
    starting = null;
    if (hasPairingFragment()) {
      if (parsePairing(location.hash, location.origin) === completedCode) takePairingCode();
      else void start();
    }
  });
  return starting;
}

async function startOnce(notice = "", { paired = false, code: suppliedCode = "" } = {}) {
  const hadPairing = hasPairingFragment();
  const code = suppliedCode || takePairingCode();
  if (suppliedCode && parsePairing(location.hash, location.origin) === suppliedCode) takePairingCode();
  let problem = hadPairing && !code ? INCOMPLETE_PAIRING : notice;
  if (code || hadPairing) {
    // This may replace an existing account. Stop its stream and cancel every old response before
    // changing the cookie; otherwise equal turn IDs in two personal spaces can reveal old text.
    // 这可能会换掉一个已有的账号。先停掉它的事件流、取消所有旧的响应，再去改 cookie；否则两个个人
    // 空间里相同的 turn id，可能让旧的文字露出来。
    teardownChat();
    root.replaceChildren(h("main", { class: "pair" }, h("p", { role: "status", text: "正在连接你的账号…" })));
  }
  if (code) {
    try {
      await api("/api/pair", { method: "POST", json: { code } });
      paired = true;
    } catch (error) {
      problem = error.message;
    }
  }
  try {
    session = await api("/api/session");
  } catch (error) {
    // Signed in, but the project in the address is not theirs (or no longer is): say so, rather
    // than asking them to pair again.
    // 已登录，但地址里的项目不是他们的（或者不再是了）：直接说明，而不是让他们重新配对。
    if (error.status === 403 && new URLSearchParams(location.search).get("space")) return showLeft("");
    if (error.status !== 401) return showOffline(error.message);
    return showPairing(paired ? KEPT_NOTHING : problem);
  }
  document.title = pageTitle(session.agent);
  // A bad/used link must not pretend that an existing login is the identity from that link.
  // 一条坏掉的、或者已经用过的链接，不能让人以为当前已有的登录，就是那条链接所代表的身份。
  await showChat(problem ? `当前设备已有登录。${problem} 请在菜单中核对当前账号。` : "");
}

// API checks never belong to a navigation, including a pasted URL.
// 即使地址是粘贴来的，也不把接口校验值留在导航记录里。
const requestOnly = ["page_context", "chat_generation", "switch_to"];
function cleanAddress(params) {
  for (const key of requestOnly) params.delete(key);
  const rest = params.toString(), inbox = location.hash === "#assistant-inbox" ? location.hash : "";
  history.replaceState(null, "", location.pathname + (rest ? `?${rest}` : "") + inbox);
}

// Remove the one-time pairing code from the address and history immediately.
// 立刻从地址栏和历史记录里取走一次性配对码。
function takePairingCode() {
  const code = parsePairing(location.hash, location.origin);
  const params = new URLSearchParams(location.search);
  if ((location.hash && location.hash !== "#assistant-inbox") || requestOnly.some(key => params.has(key))) cleanAddress(params);
  return code;
}

// ---- pairing --------------------------------------------------------------------------------
function showPairing(problem = "") {
  teardownChat();
  const input = h("input", {
    type: "password",
    name: "code",
    autocomplete: "off",
    autocapitalize: "off",
    spellcheck: "false",
    placeholder: "粘贴配对链接或代码",
    "aria-label": "配对链接或代码", "aria-describedby": "pair-note pair-error",
  });
  const error = h("p", { id: "pair-error", class: "form-error", role: "alert", text: problem });
  const button = h("button", { type: "submit", class: "primary", text: "连接我的助理" });
  const form = h("form", { class: "pair-form" }, input, button);
  input.addEventListener("input", () => {
    if (input.getAttribute("aria-invalid") !== "true") return;
    input.removeAttribute("aria-invalid");
    error.textContent = "";
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (button.disabled || form.isConnected === false || event.isComposing) return;
    const code = parsePairing(input.value, location.origin);
    if (!code) {
      error.textContent = INCOMPLETE_PAIRING;
      input.setAttribute("aria-invalid", "true");
      input.focus();
      return;
    }
    button.disabled = true;
    error.textContent = "";
    input.value = "";
    try {
      await start("", { code });
    } catch (failure) {
      error.textContent = failure.message;
      button.disabled = false;
    }
  });
  const brand = h("div", { class: "pair-wordmark" },
    createAgentMark(document, "pair-brand-mark tile", "idle"), h("strong", { text: "栖序" }));
  const art = h("img", { class: "pair-art", alt: "", decoding: "async", src: "/static/pairing-swifts.webp" });
  art.addEventListener("error", () => { art.hidden = true; });
  const login = h("section", { class: "pair-login", "aria-labelledby": "pair-title" },
    h("h1", { id: "pair-title", text: "连接你的个人助理" }),
    h("p", { class: "lede", text: "在已登录设备的「设备与账号」生成一次性配对链接。" }),
    form, error,
    h("p", { id: "pair-note", class: "fine-print" }, icon("lock"), "配对后，本设备可访问你的账号。"),
    h("div", { class: "pair-options" },
      h("a", { href: "/workspace" }, "恢复账号或接受项目邀请", icon("arrowRight"))),
    h("details", {}, h("summary", { text: "首次连接自己的助理" }),
      h("p", {}, "在运行助理的电脑上执行 ", h("code", { text: "pa web pair" }), "，将生成的链接粘贴到上方。")));
  root.replaceChildren(h("main", { class: "pair pair-start" }, brand, art, login));
  if (!problem && !matchMedia("(pointer: coarse)").matches) input.focus({ preventScroll: true });
}

function showOffline(message) {
  teardownChat();
  root.replaceChildren(
    h(
      "main",
      { class: "pair" },
      createAgentMark(document, "pair-brand-mark tile", "offline"),
      h("h1", { text: "栖序" }),
      h("p", { class: "lede", text: message }),
      h("button", { type: "button", class: "primary", text: "重新连接", onclick: () => start() }),
    ),
  );
}

function signedOut() {
  showPairing("当前设备已退出，请重新配对后继续。");
}

/**
 * A project this person is not in (any more). Their own space is a click away.
 *
 * 这个人不在的项目（不再在了）。他们自己的空间，一点就到。
 */
function showLeft(name) {
  teardownChat();
  root.replaceChildren(
    h(
      "main",
      { class: "pair" },
      createAgentMark(document, "pair-brand-mark tile", "offline"),
      h("h1", { text: name ? `你已不在「${name}」里了` : "你不在这个项目里" }),
      h("p", { class: "lede", text: "负责人把你移出了项目，或者项目已经关闭。你自己的对话不受影响。" }),
      h("button", { type: "button", class: "primary", text: "回到我的对话", onclick: () => location.assign("/") }),
    ),
  );
}

// Temporarily suspend edits during a permission check. A bound refusal clears
// the whole page in lostAccess before another session can be selected.
// 权限核对期间暂停编辑。已绑定的请求被拒绝时，由 lostAccess 先清空旧页面。
function suspendContext(view, retry = false) {
  clearHistoryTools(view);
  view.checkingAccess = true;
  view.account = null;
  const hadMemory = Boolean(view.memory);
  clearChatMemory(view);
  store.setMcpProgress?.(null);
  view.accessEpoch = (view.accessEpoch || 0) + 1;
  view.shell?.setEnabled?.(false);
  view.composer.assignments.setContext(null);
  view.composer.setReadOnly(true, sendText(retry ? "unavailable" : "verifying"));
  if (view.accessRetry) view.accessRetry.hidden = !retry;
  if (view.page) {
    view.page.dataset.readonly = "true";
    if (hadMemory || store.approvals.size) renderLog();
    renderStatus();
  }
  unread = 0;
  setBadge(0);
}

function lostAccess(status) {
  const view = ui;
  if (!view) return;
  if (status === 401) return signedOut();
  // A bound 403 can be a new login in another tab. Erase the previous view
  // synchronously and let the user initiate the next, unbound session check.
  // 绑定请求被拒绝时，另一个标签页可能已换号。立即清屏，用户主动重新连接才核准新身份。
  if (status === 403 && session?.page_context) return showOffline("此页的登录状态或权限已变化。");
  if (view.rechecking) return;
  suspendContext(view);
  view.rechecking = recheckAccess().finally(() => { view.rechecking = null; });
}

async function recheckAccess() {
  const view = ui, here = new URLSearchParams(location.search).get("space") || "";
  const account = await whoAmI();
  if (!ui || ui !== view) return;
  if (account === 403 && session?.page_context) return lostAccess(403);
  if (account === 401 || account === 403 || (account?.principal?.id && account.principal.id !== session?.principal_id)) return signedOut();
  if (!account || typeof account !== "object") {
    if (view.accessRetry) suspendContext(view, true);
    else toast("暂时连不上，稍后再试。", { error: true });
  }
  else if (here && !account.spaces?.some(space => space.id === here)) return showLeft(session?.agent || "");
  // Still in: what they may do here may have changed, so read it again.
  // 仍然在里面：他们在这里能做的事可能变了，所以再读一遍。
  else await loadAssistantSpaces();
  // A stream the server ended (it does that when a role changes) opens again with what they are allowed now.
  // 服务器结束的一条流（角色变化时它会这样做），会带着他们现在被允许的内容，重新打开。
  if (ui === view && live?.state === "closed") live.start();
}

// ---- the chat -------------------------------------------------------------------------------
// ---- 聊天 ----
function teardownChat() {
  session = null;
  if (ui) clearChatMemory(ui);
  invalidateRequests();
  clearTimeout(bannerTimer);
  ui?.search?.destroy();
  ui?.shell?.setRecent?.([]);
  ui?.shell?.setEnabled?.(false);
  ui?.log?.removeEventListener?.("scroll", onScroll);
  ui?.shell?.destroy();
  ui?.cards?.destroy();
  ui?.layout?.destroy();
  ui?.composer?.destroy();
  ui?.resizeObserver?.disconnect();
  ui?.frameObserver?.disconnect();
  ui?.viewportCleanup?.();
  // These overlays live outside #app. A revoked session must not leave old task or image
  // content visible above the sign-in screen, even if a request is still settling.
  // 这些浮层在 #app 之外。被撤销的会话，不能让旧的任务或图片内容，留在登录界面之上看得见，即使还有
  // 请求没处理完。
  for (const dialog of document.querySelectorAll("dialog")) {
    dialog.close();
    dialog.replaceChildren();
    dialog.remove();
  }
  for (const entry of store.pending) releasePreviews(entry.files);
  store.principalId = null;
  if (live) live.stop();
  live = null;
  ui = null;
  rendered.clear();
  entered.clear();
  settled = false;
  store.turns.clear();
  store.order = [];
  store.pending = [];
  store.approvals.clear();
  store.drafts.clear();
  store.completedRuns.clear();
  store.more = false;
  store.setWorking(false);
  people.clear();
  peopleSeen = 0;
  setBadge(0);
  unread = 0;
}

async function showChat(notice) {
  try { setRequestContext(session.principal_id, session); } catch { return showOffline("无法核对页面身份。"); }
  store.principalId = session.principal_id;
  buildChat();
  const view = ui;
  view.chatGeneration = session.chat_generation;
  view.checkingAccess = true;
  view.composer.setReadOnly(true, sendText("verifying"));
  if (notice) toast(notice, { error: true });
  else welcomeJoin();
  try {
    const page = await api("/api/history?limit=40");
    if (ui !== view) return;
    store.addTurns(page.turns);
    store.more = page.more;
  } catch (error) {
    if (ui !== view || error?.name === "AbortError") return;
    view.historyFailed = true;
    if (error.status === 401) return lostAccess(401);
    if (error.status === 403) {
      lostAccess(403);
      await view.rechecking;
      if (ui !== view) return;
    }
    if (view.historyNotice) view.historyNotice.textContent = "暂时无法读取对话。";
  }
  renderLog();
  if (store.timeline.length) scrollToBottom(false);
  else ui.log.scrollTo({ top: 0, behavior: "auto" });
  settled = true;
  void ui.cards.refresh().then(() => { if (ui === view && location.hash === "#assistant-inbox") ui.cards.focus(); });
  if (!view.spaceId && view.accessRetry?.hidden !== false) void loadAssistantSpaces();
  live = new Live({
    after: () => store.lastId,
    onHello: onHello,
    onTurn: turn => { if (ui === view) onTurn(turn); },
    onActivity: (data) => {
      store.setWorking(data.working, data.tool);
      renderStatus();
    },
    onMcpProgress: value => {
      if (ui !== view) return;
      const context = live?.state === "open" && !view.memoryHeld && !document.hidden ? chatContext(view) : null;
      if (store.setMcpProgress?.(value, context)) renderProgress();
    },
    onMemoryInvalidated: () => {
      if (ui !== view) return;
      holdChatMemory(view, true);
      retireChatSources(view, null);
      renderLog();
      renderStatus();
      void resumeChatMemory(view);
    },
    onApprovals: (data) => {
      store.setApprovals(data.approvals);
      renderLog();
      renderStatus();
    },
    onDrafts: (data) => {
      const stick = pinned && !view.paused;
      store.replaceDrafts(data.drafts);
      renderLog();
      renderStatus();
      if (stick) scrollToBottom(false);
    },
    onAssistantChanged: () => ui?.cards?.refresh(),
    // 已登出，或者不再在这个项目里：检查之后才知道是哪种
    onSignout: () => lostAccess(403),
    onState: onStreamState,
  });
  live.start();
  if (PAGE_VERSION && session.version !== PAGE_VERSION) showUpdate();
}

/**
 * Arriving from an invitation (`?joined=<role>`): say where you are once, then clean the address.
 *
 * 从邀请进来（`?joined=<role>`）：说一次你在哪里，然后清理地址。
 */
function welcomeJoin() {
  const params = new URLSearchParams(location.search), role = params.get("joined");
  if (role === null) return;
  params.delete("joined");
  cleanAddress(params);
  const name = session.agent;
  toast(role === "viewer" ? `已加入「${name}」。你是访客：能看对话，不能发言。` : `已加入「${name}」。这里说的话，项目里的人都看得到。`);
}

// A navigation callback is valid only in the page and membership that supplied its title.
// 只有生成标题的原页面、原授权仍然有效时，导航回调才能定位原文。
function clearHistoryTools(view) {
  view.historyOwner = null;
  view.recentKey = null;
  view.recentEpoch = (view.recentEpoch || 0) + 1;
  view.shell?.setRecent?.([]);
  view.search?.close(false);
}

function refreshRecents(view) {
  if (!view.historyOwner || ui !== view || !view.shell?.setRecent) return;
  const key = [store.firstId, store.lastId, store.order.length].join("/");
  if (view.recentKey === key) return;
  view.recentKey = key;
  const epoch = ++view.recentEpoch;
  const items = recentQuestions(store, view.historyOwner);
  view.shell.setRecent(items.map(({ id, label }) => ({
    id: String(id), label,
    run() {
      if (ui !== view || view.recentEpoch !== epoch || view.historyOwner !== session?.principal_id) return;
      const node = rendered.get("t" + id)?.node;
      if (!node || !view.log.contains(node)) return;
      view.search.close(false);
      locateTurn(node, true);
    },
  })));
}

function locateTurn(node, focus, range) {
  if (!ui || !ui.log.contains(node)) return;
  ui.layout.show("chat");
  pauseFollowing();
  if (range?.getBoundingClientRect) {
    const hit = range.getBoundingClientRect(), bounds = ui.log.getBoundingClientRect();
    ui.log.scrollTop += hit.top + hit.height / 2 - bounds.top - bounds.height / 2;
  } else node.scrollIntoView({ block: "center", behavior: "auto" });
  if (focus) {
    node.focus({ preventScroll: true });
    node.classList.add("located");
    setTimeout(() => node.classList.remove("located"), 1400);
  }
}

function appCommands(view) {
  if (ui !== view || view.checkingAccess) return [];
  const commands = [], epoch = view.accessEpoch;
  const add = (id, label, icon, run, keywords = "") => commands.push({
    id, label, icon, keywords, run: opener => {
      if (view === ui && !view.checkingAccess && view.accessEpoch === epoch) return run(opener);
    },
  });
  if (!view.composer.readOnly && !view.composer.voice) {
    add("compose", "聚焦输入框", "edit", () => {
      view.layout.show("chat");
      view.search.close(false);
      view.composer.input.focus({ preventScroll: true });
    }, "提问 写消息");
  }
  if (store.order.length) add("find", "查找对话", "search", view.openSearch, "搜索消息 历史 记录");
  if (view.composer.canAssign()) {
    add("assign", "指定助手", "single", opener => view.composer.assign("single", opener), "交办 任务");
    add("swarm", "Swarm 并行协作", "swarm", opener => view.composer.assign("swarm", opener), "组队 并行");
  }
  if (!view.waiting.hidden) add("inbox", "查看待处理", "tasks", showFirstWaiting, "批准 验收");
  if (!view.jump.hidden) add("latest", sendText("latest"), "arrowDown", () => goLatest(true), sendText("bottom"));
  return commands;
}

// Each card/assignment keeps its original page even across a multi-step action.
// 异步交办和审批的后续步骤也只能在发起它们的页面上继续。
function chatRequest(view, path, options) {
  if (!view || view !== ui || ((view.memoryHeld || view.checkingAccess) && (options?.method || "GET") !== "GET")) {
    return Promise.reject(new DOMException("Cancelled", "AbortError"));
  }
  return api(path, options);
}

function buildChat() {
  const name = h("h1", { text: session.agent === "栖序" ? "对话" : session.agent });
  const state = h("span", { class: "state", "aria-live": "polite" });
  const waiting = h("button", { type: "button", class: "waiting", hidden: true, onclick: showFirstWaiting });
  const menu = iconButton("settings", "设置", openSettings, "chat-settings");
  const find = iconButton("search", "查找对话", () => view.openSearch(find), "find-chat");
  find.setAttribute("aria-controls", "history-search");
  find.hidden = true;
  const pause = iconButton("pause", sendText("pauseFollow"), () => {
    if (ui === view) { pauseFollowing(); jump.focus({ preventScroll: true }); }
  }, "pause-follow");
  pause.hidden = true;
  const banner = h("div", { class: "banner", role: "status", hidden: true });
  const accessRetry = h("button", { type: "button", class: "update", text: sendText("accessRetry"), hidden: true,
    onclick: () => {
      if (ui !== view || accessRetry.hidden) return;
      accessRetry.hidden = true;
      if (view.memoryHeld) return void resumeChatMemory(view);
      void loadAssistantSpaces();
    },
  });
  const update = h("button", { type: "button", class: "update", hidden: true, text: "有新版本可用，点击更新。", onclick: () => location.reload() });
  const historyNotice = h("p", { class: "history-notice", id: "history-notice", role: "alert" });
  const loadMore = h("button", { type: "button", class: "earlier", hidden: true, text: "查看更早的对话", "aria-describedby": historyNotice.id, onclick: loadEarlier });
  const workingLabel = h("span", { class: "working-label" });
  const progressTrack = h("progress", { class: "working-progress", hidden: true });
  const working = h("div", { class: "working", hidden: true, "aria-hidden": "true" },
    createAgentMark(document, "", "busy"), h("span", { class: "working-text" }, workingLabel, progressTrack));
  const log = h("main", { class: "log", id: "log", role: "log", "aria-live": "polite", "aria-label": "对话", tabindex: "-1" }, historyNotice, loadMore, working);
  const jump = h("button", { type: "button", class: "jump", hidden: true, "aria-controls": "log",
    onclick: () => { if (ui === view) goLatest(true); } }, icon("arrowDown"), h("span", { class: "jump-count" }));
  const toasts = h("div", { class: "toasts" });
  const mark = createAgentMark(document, "chat-brand-mark", "idle");
  ui = { name, state, mark, waiting, pause, find, banner, update, accessRetry, log, historyNotice, loadMore,
    working, workingLabel, progressTrack, jump, toasts, composer: buildComposer() };
  const view = ui;
  const onPrompt = text => { if (ui === view) setAssistantPrompt(text); };
  ui.welcome = createAssistantWelcome({ document, onPrompt, onAssign: ui.composer.assign });
  ui.intents = ui.welcome.querySelector(".assistant-shortcuts");
  ui.composer.element.append(ui.intents);
  ui.search = createConversationSearch({
    document,
    rows: () => store.order.slice().reverse().map(id => ({ id, node: rendered.get("t" + id)?.node })),
    hasMore: () => Boolean(store.more || view.historyFailed),
    loadMore: () => ui === view && loadEarlier(),
    locate: (node, focus, range) => { if (ui === view) locateTurn(node, focus, range); },
  });
  ui.openSearch = origin => {
    if (ui !== view || !store.order.length || view.checkingAccess) return;
    ui.layout.show("chat");
    ui.search.open(origin || find);
  };
  ui.cardCount = 0;
  ui.cards = createAssistantCards({
    document, api: (path, options) => chatRequest(view, path, options), onPrompt, taskHref: scopedURL("/workspace?tab=tasks"),
    onReuseSwarm: ui.composer.assignments.reuse,
    onAccount: account => {
      if (ui !== view) return;
      const space = view.spaceId || session?.space_id;
      if (account && (account.principal?.id !== session?.principal_id || (space && account.space_id !== space))) return signedOut();
      view.composer.assignments.account(account);
      const changed = !account || account.role !== view.role ||
        (account.principal?.authz_version != null && view.authVersion != null && account.principal.authz_version !== view.authVersion);
      if (view.spaceId && changed && !view.checkingAccess) {
        suspendContext(view);
        void loadAssistantSpaces();
      }
    },
    onContextChanged: change => {
      if (ui !== view) return;
      if (change?.leftSpace) return location.assign("/");
      // Took an invitation: carry on in that project, the way the invitation page does.
      // 接受了邀请：接着在那个项目里继续，就像邀请页面做的那样。
      if (change?.joinedSpace) {
        const url = new URL("/", location.origin);
        url.searchParams.set("space", change.joinedSpace.id);
        if (change.joined !== false) url.searchParams.set("joined", change.role || "member");
        return location.assign(url.pathname + url.search);
      }
      void loadAssistantSpaces();
    },
    // `count` is what waits for this person; `detail.total` is what the chat itself shows of it.
    // A failed read has no detail: the board keeps what it last showed.
    // `count` 是等这个人处理的数量；`detail.total` 是聊天自己显示出来的数量。读取失败时没有 detail：
    // 看板保持它上次显示的。
    onChange: (count, detail) => {
      if (ui !== view) return;
      ui.cardCount = count; ui.cardTotal = detail?.total || 0;
      if (detail) ui.layout?.update(detail);
      renderChatLayout(); renderStatus();
    },
    onShow: (place) => ui?.layout?.show(place),
    onNotice: (message, error = false) => toast(message, { error }),
    downloadConnection: async (agentId, kind) => {
      if (ui !== view || view.checkingAccess || view.memoryHeld) return;
      const blob = await agentSetupBlob(agentId, kind);
      if (!ui || ui !== view) return;
      const name = kind === "openapi" ? "personal-agent-openapi.json" : "pa-agent-bridge.py";
      const url = URL.createObjectURL(blob), link = h("a", { href: url, download: name, hidden: true });
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    },
    downloadArtifact: async (path, name) => {
      if (ui !== view || view.checkingAccess || view.memoryHeld) return;
      const match = /^\/api\/artifacts\/([0-9a-f]{32})$/.exec(path);
      const blob = await (match ? artifactBlob(match[1]) : scopedArtifactBlob(path));
      if (!ui || ui !== view) return;
      const url = URL.createObjectURL(blob), link = h("a", { href: url, download: name, hidden: true });
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    },
  });
  ui.spaceSelect = h("select", { "aria-label": "当前空间", class: "assistant-space-select", hidden: true });
  ui.spaceSelect.addEventListener("change", () => {
    if (ui !== view || view.checkingAccess) return;
    // The browser can cancel navigation to keep a draft. The current workspace owns
    // the view and its permissions until the new page actually opens.
    // 浏览器可能为保留草稿而取消跳转。新页面真正打开前，选择值、权限仍属于当前空间。
    const next = view.spaceSelect.value;
    view.spaceSelect.value = view.spaceId;
    if (!next || next === view.spaceId) return;
    const url = new URL("/", location.origin);
    url.searchParams.set("space", next);
    location.assign(url.pathname + url.search);
  });
  pinned = true;
  ui.log.addEventListener("scroll", onScroll, { passive: true });
  ui.log.addEventListener("click", onLogClick);
  // A picture makes its message taller once it has loaded: if the log was at its end, stay there.
  // 一张图片加载完之后，会让它所在的消息变高：如果日志原来停在末尾，就保持在那里。
  ui.log.addEventListener("load", event => {
    if (ui === view && pinned && !event.target.closest(".turn.pending .picture")) scrollToBottom(false);
  }, true);
  // So does anything that makes the log itself shorter (a banner, the phone's keyboard).
  // 任何让日志本身变矮的东西（一个横幅、手机的键盘）也一样。
  if (typeof ResizeObserver === "function") {
    const view = ui;
    ui.resizeObserver = new ResizeObserver(() => ui === view && pinned && scrollToBottom(false));
    ui.resizeObserver.observe(ui.log);
  }
  const barActions = h("div", { class: "bar-actions" }, waiting, find, menu);
  const who = h("div", { class: "who" }, mark, h("div", { class: "who-copy" }, name, state));
  const header = h("header", { class: "bar" }, who, barActions);
  // The conversation and its composer are one thing the tabs switch away from; the header, the
  // notices and the toasts stay. The task board sits beside all of it, or behind the second tab.
  // 对话和它的输入框是一个整体，标签页会把它们一起切走；页头、通知和提示条留着。任务看板在这一切的
  // 旁边，或者在第二个标签页的后面。
  const conversation = h("div", { class: "chat-view" }, ui.search.element,
    h("div", { class: "stage" }, log, pause, jump), ui.composer.element);
  const column = h("div", { class: "chat-main" }, header, banner, accessRetry, update, conversation, toasts);
  ui.layout = createChatLayout({ document, main: column, chat: conversation, board: ui.cards.tasks.element, href: scopedURL("/workspace?tab=tasks"), onRefresh: () => ui?.cards?.refresh() });
  barActions.insertBefore(ui.layout.toggle, find);
  header.append(ui.layout.tabs);
  ui.page = ui.layout.element;
  // On small screens the task tab starts exactly below the measured header.
  // 窄屏的任务标签页从实际页头下沿开始。
  if (typeof ResizeObserver === "function") {
    const view = ui, page = ui.page, composer = ui.composer.element;
    const measure = entries => {
      if (ui !== view) return;
      // Buttons and tabs can change the grid cell without resizing the header.
      // 按钮与标签页可改变这一格的宽度，页头本身却不变。
      const width = entries?.find(entry => entry.target === who)?.contentRect?.width;
      if (width != null && width !== view.readingWidth) {
        view.readingWidth = width;
        if (store.mcpProgress) renderProgress();
      }
      if (entries?.length === 1 && entries[0].target === who) return;
      page.style.setProperty("--bar-h", `${header.offsetHeight}px`);
      page.style.setProperty("--composer-h", `${composer.offsetHeight}px`);
      if (pinned) scrollToBottom(false);
    };
    ui.frameObserver = new ResizeObserver(measure);
    ui.frameObserver.observe(who);
    ui.frameObserver.observe(header);
    ui.frameObserver.observe(composer);
  }
  ui.shell = createProductShell({ document, content: ui.page, current: "chat", resolve: scopedURL,
    spaceControl: ui.spaceSelect, onSettings: openSettings, commands: () => appCommands(view) });
  barActions.insertBefore(ui.shell.commandButton, menu);
  header.prepend(ui.shell.toggle);
  root.replaceChildren(ui.shell.element);
  // 现在它已经在页面上，可以测量了
  ui.composer.refresh(); // now that it is on the page it can be measured
  renderStatus();
  ui.viewportCleanup = watchViewport();
}

function setAssistantPrompt(text) {
  if (!ui || ui.composer.readOnly || ui.composer.disposed || ui.composer.voice) return;
  ui.layout?.show("chat");
  ui.search?.close(false);
  const input = ui.composer.input;
  // Shortcuts prepare a normal message. They never send it or overwrite a drafted message.
  // 快捷方式只准备一条普通消息。它们从不发送它，也不覆盖已经起草的消息。
  const next = input.value.trim() ? input.value + "\n" + text : text;
  if (next.length > 20000) return toast("内容太长，请先缩短草稿或选取部分原文。", { error: true });
  input.value = next;
  ui.composer.refresh(); input.focus();
}

function chatContext(view) {
  if (ui !== view || view.checkingAccess || view.composer.readOnly || !view.account) return null;
  const me = view.account, space = view.spaceId;
  const selected = new URLSearchParams(location.search).getAll("space");
  if (selected.length > 1 || (selected.length && selected[0] !== space) ||
      !space || space !== me.space_id || (session?.space_id && session.space_id !== space) ||
      (session?.page_context && me.page_context !== session.page_context) ||
      me.principal?.id !== session?.principal_id || me.principal.authz_version !== view.authVersion ||
      view.role !== me.role) return null;
  return { me, space, epoch: view.accessEpoch || 0 };
}

function clearChatMemory(view) {
  view.cancelRetryFocus?.();
  view.memoryEpoch = (view.memoryEpoch || 0) + 1;
  view.memoryHeld = null;
  if (view.page) delete view.page.dataset.memoryHeld;
  view.pendingMemory?.clear();
  view.memory?.clear();
  view.pendingMemory = view.memory = null;
}

function holdChatMemory(view, invalidated = false) {
  if (!view || !chatContext(view)) return;
  if (store.setMcpProgress?.(null)) renderProgress();
  if (view.memoryHeld && !invalidated && !view.memoryHeld.checking) return;
  if (!session?.page_context && !view.memory) return;
  const follow = pendingEnd(view);
  view.memoryHeld = {};
  view.page.dataset.memoryHeld = "true";
  view.pendingMemory?.clear();
  view.pendingMemory = null;
  view.memory?.disconnected({ invalidated });
  view.composer.epoch = (view.composer.epoch || 0) + 1;
  view.composer.voice?.cancel();
  view.composer.refresh();
  if (store.approvals.size || store.pending.length) renderLog();
  follow?.();
}

// A reconnect can miss the invalidation event entirely, even when the stream's
// last delivered turn has not changed. Only equality can restore old references.
// 断线可能错过另开对话的通知。即使最后一条消息相同，也必须核对代次。
function retireChatSources(view, next) {
  view.chatGeneration = next;
  view.memoryGeneration = (view.memoryGeneration || 0) + 1;
  store.clearMemoryReceipts?.();
  store.replaceDrafts([]);
}

function checkChatGeneration(view, next) {
  if (!session?.page_context || (chatMarker(next) && next === view.chatGeneration)) return false;
  retireChatSources(view, chatMarker(next) ? next : null);
  view.memory?.disconnected({ invalidated: true });
  return true;
}

async function resumeChatMemory(view) {
  const hold = view?.memoryHeld;
  if (!hold || hold.checking || document.hidden || live?.state !== "open") return;
  hold.checking = true;
  const account = await whoAmI(view.spaceId);
  if (ui !== view || hold !== view.memoryHeld) return;
  hold.checking = false;
  if (account === 401 || account === 403) return lostAccess(account);
  if (!account?.principal?.id) { view.accessRetry.hidden = false; return; }
  if (account.principal.id !== session?.principal_id || account.space_id !== view.spaceId ||
      account.page_context !== session.page_context) return signedOut();
  if (account.role !== view.role || account.principal.authz_version !== view.authVersion) return lostAccess(403);
  const changed = checkChatGeneration(view, account.chat_generation);
  if (!chatMarker(account.chat_generation) && view.memory) {
    if (view.memory.hasDraft()) { view.accessRetry.hidden = false; renderLog(); return; }
    clearChatMemory(view);
  }
  view.account = account;
  if (!chatContext(view) || (view.memory && !view.memory.resume())) return lostAccess(403);
  const follow = pendingEnd(view);
  view.memoryHeld = null;
  delete view.page.dataset.memoryHeld;
  view.accessRetry.hidden = true;
  view.composer.refresh();
  const settledPending = reconcileDeliveries(view, store.pending.map(p => sentFrom.get(p)?.deferred).filter(Boolean));
  if (changed || settledPending || store.approvals.size || store.pending.length) renderLog();
  if (view.waiting) renderStatus();
  follow?.();
  if (view.memory) void view.memory.load();
  else void loadChatMemory(view);
}

async function loadChatMemory(view) {
  const context = chatContext(view);
  if (!store.clearMemoryReceipts || !context || !chatMarker(session?.page_context) || !chatMarker(context.me.chat_generation) ||
      context.me.chat_generation !== view.chatGeneration || context.me.role !== "owner" || view.memoryHeld || view.memory || view.pendingMemory ||
      (view.memoryDenied && view.memoryDenied.version === view.authVersion) ||
      !Array.isArray(context.me.spaces) || !context.me.spaces.some(item => item?.id === context.space && item.kind === "personal" &&
        item.owner_id === context.me.principal.id)) return;
  const epoch = view.memoryEpoch = (view.memoryEpoch || 0) + 1;
  const getContext = () => view.memoryEpoch === epoch ? chatContext(view) : null;
  // A partially updated or older client can still chat without this optional module.
  // 未更新完的旧客户端仍可正常对话。这里不加载记忆正文和编辑器。
  let module;
  try { module = await import("./chat-memory.js"); } catch { return; }
  if (!getContext() || view.memoryHeld) return;
  const memory = module.createChatMemory({
    document, getContext, resolve: scopedURL, log: view.log,
    lookup(id) {
      const node = rendered.get("t" + id)?.node;
      return node && view.log.contains(node) ? { turn: store.turns.get(id), node } : null;
    },
    locate(node) { view.search?.close(false); locateTurn(node, true); },
    notice(text) { if (getContext()) toast(text, { error: true }); },
    onAccessLost(status) {
      if (ui !== view || view.memoryEpoch !== epoch) return;
      // A refused optional endpoint must not start an infinite /me → preference loop.
      if (status === 403 && view.pendingMemory) view.memoryDenied = { version: view.authVersion };
      lostAccess(status);
    },
  });
  if (!memory) return;
  view.pendingMemory = memory;
  const loaded = await memory.load();
  if (view.pendingMemory === memory) view.pendingMemory = null;
  if (!loaded || !getContext()) return memory.clear();
  view.memory = memory;
  const stick = pinned && !view.paused;
  const tools = view.composer.tools;
  tools.insertBefore(memory.control, tools.firstChild);
  view.composer.refresh();
  renderLog();
  if (stick) scrollToBottom(false);
}

async function loadAssistantSpaces() {
  const view = ui;
  if (!view) return;
  clearHistoryTools(view);
  const epoch = view.recentEpoch, generation = view.memoryGeneration;
  try {
    const context = await api("/api/v3/me");
    if (ui !== view || view.recentEpoch !== epoch) return;
    if (generation !== view.memoryGeneration && view.chatGeneration !== context?.chat_generation) return loadAssistantSpaces();
    const scope = new URLSearchParams(location.search).get("space");
    if (!context?.principal?.id || !context.space_id || !Object.hasOwn(ROLE_WORDS, context.role)) return suspendContext(view, true);
    const matches = context.principal.id === session?.principal_id &&
      (!session.page_context || session.page_context === context.page_context) &&
      (!scope || scope === context.space_id) && (!session.space_id || session.space_id === context.space_id) &&
      (!view.spaceId || view.spaceId === context.space_id);
    if (!matches) return signedOut();
    const changed = checkChatGeneration(view, context.chat_generation);
    view.checkingAccess = false;
    if (view.accessRetry) view.accessRetry.hidden = true;
    view.shell.setEnabled?.(true);
    setBadge(unread);
    const choices = (context.spaces || []).map(space => h("option", { value: space.id, text: spaceLabel(space) }));
    ui.spaceSelect.replaceChildren(...choices); ui.spaceSelect.value = context.space_id;
    ui.spaceSelect.hidden = choices.length === 0;
    const space = (context.spaces || []).find(item => item.id === context.space_id);
    ui.shell.setContext({ name: context.principal?.display_name, space: spaceLabel(space), role: space?.kind === "personal" ? "仅自己可见" : ROLE_WORDS[context.role] });
    ui.composer.assignments.setContext(context);
    view.spaceId = context.space_id;
    view.authVersion = context.principal.authz_version;
    view.historyOwner = context.principal.id;
    view.account = context;
    applyRole(context.role);
    if (changed && view.memory && !view.memoryHeld) {
      if (view.memory.resume()) void view.memory.load();
      else clearChatMemory(view);
    }
    if (view.page) {
      if (changed || store.approvals.size) renderLog();
      renderStatus();
    }
    refreshRecents(view);
    if (document.hidden || live?.state === "down") holdChatMemory(view);
    else void loadChatMemory(view);
    if (space?.kind === "project") void loadPeople();
  } catch (error) {
    if (ui !== view || view.recentEpoch !== epoch || error?.name === "AbortError") return;
    view.spaceSelect.hidden = true;
    suspendContext(view, true);
  }
}

/**
 * What this person may do here: the composer follows it. A change they did not make is said once.
 *
 * 这个人在这里能做什么：输入框跟着它走。不是他们自己造成的变化，会说一次。
 */
function applyRole(role) {
  if (!ui) return;
  const before = ui.role;
  ui.role = role;
  if (ui.page) ui.page.dataset.readonly = String(role === "viewer");
  ui.composer.setReadOnly(role === "viewer");
  if (before && before !== role) toast(`你在这个项目里的权限变了：现在是${ROLE_WORDS[role] || "成员"}${role === "viewer" ? "，能看，不能发言" : ""}。`);
}

/**
 * The names of the people in this project, for the messages that are not mine.
 *
 * 这个项目里的人的名字，用于不是我发的消息。
 */
async function loadPeople() {
  const view = ui;
  if (!view || view.checkingAccess || view.loadingPeople) return;
  const epoch = view.accessEpoch;
  view.loadingPeople = true;
  try {
    const { members } = await api("/api/v3/members");
    if (ui !== view || view.accessEpoch !== epoch) return;
    people.clear();
    for (const member of members || []) people.set(member.principal_id, personName(member.display_name));
    peopleSeen += 1;
    renderLog();
  } catch { /* the names are a courtesy: without them a message says 项目成员 */ }
  finally { view.loadingPeople = false; }
}

// ---- the stream's events ----------------------------------------------------------------------
// ---- 流里的事件 ----
function onHello(data) {
  // A handshake can overtake a previous stream's /me. Replace its check before accepting the new marker.
  // 新连接可能赶在前一条连接的核验响应前到达。先让旧核验失效。
  if (ui.receivedHello || ui.memoryHeld || (session?.page_context && data.chat_generation !== ui.chatGeneration)) holdChatMemory(ui);
  checkChatGeneration(ui, data.chat_generation);
  ui.receivedHello = true;
  store.setWorking(data.working);
  store.setApprovals(data.approvals ?? []);
  store.replaceDrafts(data.drafts);
  renderLog();
  renderStatus();
  void resumeChatMemory(ui);
  void ui?.cards?.refresh();
}

// A history page can advance the next stream's cursor beyond a lost response.
// Only the original posting context can match a request. Neither the text nor
// the numeric turn ID establishes its author or conversation.
// 补读可能已经推进重连游标。只按原发送页核对，不能靠同文或轮次号猜测送达。
const sentFrom = new WeakMap();
function deliveryScope(view) {
  const context = chatContext(view);
  if (!context || !chatMarker(session.page_context) || session.space_id !== context.space ||
      !session.principal_id || session.principal_id !== store.principalId ||
      !["owner", "member"].includes(view.role) || !Number.isSafeInteger(view.authVersion) ||
      !chatMarker(view.chatGeneration) || view.chatGeneration !== context.me.chat_generation) return null;
  return { view, principal: session.principal_id, space: context.space, page: session.page_context,
    chat: view.chatGeneration, role: view.role, version: view.authVersion,
    access: context.epoch, generation: view.memoryGeneration };
}

function reconcileDeliveries(view, turns, requested) {
  if (!turns.length || !store.pending.length) return false;
  const scope = deliveryScope(view);
  if (!scope) return false;
  const matches = origin => origin && Object.keys(scope).every(key => origin[key] === scope[key]);
  if (requested !== undefined && !matches(requested)) return false;
  // Public turns do not need additional markers. A conflicting field cannot
  // override the page and stream that supplied the record.
  // 回合本身不要求附加标记。若有矛盾，不能覆盖原页面与连接的核验结果。
  const consistent = data => (!Object.hasOwn(data, "space_id") || data.space_id === scope.space) &&
    (!Object.hasOwn(data, "page_context") || data.page_context === scope.page) &&
    (!Object.hasOwn(data, "chat_generation") || data.chat_generation === scope.chat);
  const confirms = (row, id) => row?.direction === "in" && row.channel === "web" &&
    row.meta?.principal_id === scope.principal && row.meta.client_request_id === id &&
    (!Object.hasOwn(row.meta, "principal_version") || row.meta.principal_version === scope.version) &&
    consistent(row) && consistent(row.meta);
  let matched = false;
  for (const turn of turns) {
    const id = turn?.meta?.client_request_id;
    if (!Number.isSafeInteger(turn?.id) || turn.id <= 0 || typeof id !== "string" || !id ||
        !confirms(turn, id) || !confirms(store.turns.get(turn.id), id)) continue;
    const entry = store.findPending(id);
    const proof = sentFrom.get(entry);
    if (!matches(proof?.scope)) continue;
    matched = true;
    // A reconnect may stream a receipt before its existing /me check finishes.
    // 重连期间的回执等正在进行的身份复核结束后再处理。
    if (view.memoryHeld) { proof.deferred = turn; continue; }
    store.dropPending(id);
    releasePreviews(entry.files);
    if (view.discardEntry === entry) view.discardDialog?.close();
  }
  return matched;
}

function onTurn(turn) {
  const stick = nearBottom();
  const fresh = store.addTurns([turn]);
  const legacy = session && !Object.hasOwn(session, "page_context") && !Object.hasOwn(session, "chat_generation") &&
    !ui.account?.page_context && !ui.chatGeneration;
  const earlier = legacy && store.matchIncoming(turn);
  if (earlier) releasePreviews(earlier.files);
  const delivered = earlier || (!legacy && reconcileDeliveries(ui, [turn]));
  if (delivered) {
    renderLog();
    if (fresh.length && stick) scrollToBottom(!document.hidden);
    return;
  }
  if (!fresh.length) return;
  if (turn.direction === "out" && turn.meta?.final_response === true && store.setMcpProgress?.(null)) renderProgress();
  const other = fromOther(turn);
  // 在这个页面打开之后才加入的人
  if (other && !people.has(saidBy(turn))) void loadPeople(); // someone who joined after this page opened
  renderLog();
  if (stick) scrollToBottom(!document.hidden);
  else bumpJump();
  if ((turn.direction === "out" || other) && document.hidden) {
    unread += 1;
    setBadge(unread);
  }
  if (turn.direction === "out") void ui?.cards?.refresh();
}

let bannerTimer = null;
function onStreamState(state) {
  const view = ui;
  if (!view) return;
  if (state !== "open") {
    store.setMcpProgress?.(null);
    if (state !== "connecting") holdChatMemory(view);
  }
  renderStatus();
  clearTimeout(bannerTimer);
  if (state === "open") {
    view.banner.hidden = true;
  } else if (state === "down") {
    bannerTimer = setTimeout(() => {
      if (ui !== view || live?.state !== "down") return;
      view.banner.textContent = navigator.onLine === false ? "当前离线，等待网络恢复…" : "连接中断，正在重连…";
      view.banner.hidden = false;
    }, 2500);
  }
}

// Shorten only a clipped visual reading. Never infer a total, or turn a tiny
// nonzero fraction or a nearly full track into an endpoint.
// 只压缩放不下的可见读数。总量未知时保留数量，接近两端时不舍入为端点。
function compactProgress({ progress, total }) {
  if (total == null) {
    const rounded = String(Number(progress.toPrecision(7)));
    return rounded.length <= 7 ? rounded : progress.toExponential(2).replace(/\.?0+e/, "e").replace("e+", "e");
  }
  if (!progress) return "0%";
  if (progress === total) return "100%";
  const percent = progress / total * 100;
  if (percent < 0.1) return "<0.1%";
  if (percent > 99.9) return ">99.9%";
  return Math.round(percent * 100) / 100 + "%";
}

// A progress frame never refreshes history, task cards or the durable activity snapshot.
// 数值变化只更新当前状态，不刷新历史、任务卡或持久活动列表。
function renderProgress() {
  const running = store.working && live?.state !== "down";
  const point = running && store.mcpProgress;
  const streaming = running && !point && [...store.drafts.values()].some(draft => draft.text);
  const locale = store.tool === "mcp" ? taskLocale(document) : undefined;
  const progress = streaming ? "正在回复…" : running ? toolProgress(store.tool, point, locale) : "";
  // Refit on a new measurement or a changed header, never on an identical
  // activity notification or an input-height change.
  // 数值或页头空间改变时才重新排版，重复通知和输入框增高不触发测量。
  if (point && ui.reading === progress && ui.readingAt === ui.readingWidth) return;
  ui.reading = point ? progress : null;
  ui.readingAt = ui.readingWidth;
  ui.state.setAttribute("aria-live", point ? "off" : "polite");
  if (point || ui.state.textContent !== progress) {
    const split = point ? progress.indexOf(" · ") : -1;
    if (split > 0) {
      const raw = progress.slice(split);
      const action = h("span", { class: "progress-action", text: progress.slice(0, split) });
      const amount = h("span", { class: "progress-amount", text: raw });
      ui.state.replaceChildren(action, amount);
      // Integer widths can tie even when the last glyph is clipped.
      // 整数宽度相同时末字仍可能被截断。只在此时测量原文，不碰用户选区。
      let range;
      const clipped = node => {
        const text = node.scrollWidth, box = node.clientWidth;
        if (text !== box || !box || !document.createRange) return text > box;
        range ??= document.createRange();
        range.selectNodeContents(node);
        return range.getBoundingClientRect().width > node.getBoundingClientRect().width;
      };
      if (clipped(action) || clipped(amount)) {
        const short = raw.length > 8 ? compactProgress(point) : raw.slice(3);
        amount.textContent = " · " + short;
        if (clipped(action) || clipped(amount)) {
          action.className = "sr-only progress-action";
          amount.textContent = short;
        }
        amount.setAttribute("aria-hidden", "true");
        amount.setAttribute("title", progress);
        ui.state.append(h("span", { class: "sr-only progress-exact", text: raw }));
      }
    } else ui.state.textContent = progress;
  }
  const showActivity = running && !streaming;
  const stick = ui.working.hidden && showActivity && nearBottom();
  ui.working.hidden = !showActivity;
  // Keep a single readable measurement in the sticky header. The log's
  // aria-hidden marker never infers a total or treats a full track as delivery.
  // 顶栏保留唯一可读的数值。尾部不推算总量，也不把满格当成交付。
  const row = ui.working.querySelector(".working-text");
  const label = ui.workingLabel || row;
  label.textContent = showActivity ? progress : "";
  if (ui.progressTrack) {
    const meter = showActivity && store.tool === "mcp";
    const ratio = meter && point && Number.isFinite(point.total) && point.total > 0 &&
      Number.isFinite(point.progress) && point.progress >= 0 && point.progress <= point.total;
    label.hidden = meter;
    if (meter) row.dataset.meter = ratio ? "ratio" : "active";
    else delete row.dataset.meter;
    const track = ui.progressTrack;
    track.hidden = !ratio;
    if (ratio) {
      track.max = point.total;
      track.value = point.progress;
    } else {
      track.removeAttribute("value");
      track.removeAttribute("max");
    }
  }
  if (stick) scrollToBottom(false);
}

function renderStatus() {
  if (!ui) return;
  const offline = live?.state === "down";
  const waiting = (canDecide() ? store.waiting.length : 0) + (ui.cardCount || 0);
  ui.mark.setAttribute("data-state", offline ? "offline" : store.working ? "busy" : waiting ? "attention" : "idle");
  ui.waiting.hidden = waiting === 0;
  ui.waiting.textContent = waiting + " 项待处理";
  ui.waiting.setAttribute("aria-label", "查看 " + waiting + " 项待处理");
  renderChatLayout();
  renderProgress();
  renderFollowing();
}

function renderChatLayout() {
  if (!ui?.page) return;
  const empty = !store.order.length && !store.pending.length && !store.drafts.size && !store.working &&
    !ui.historyFailed && !ui.extraApprovals && ui.cards.element.hidden;
  ui.page.classList.toggle("chat-empty", empty);
  ui.page.classList.toggle("chat-history-error", Boolean(ui.historyFailed && !store.order.length && !store.pending.length && !store.working && ui.cards.element.hidden));
  ui.empty = empty;
  ui.welcome.hidden = !empty;
  ui.intents.hidden = !empty || ui.composer.readOnly || Boolean(ui.composer.voice);
  ui.find.hidden = !store.order.length || Boolean(ui.checkingAccess);
}

function showUpdate() {
  ui.update.hidden = false;
}

// A reader can leave the live edge deliberately. Neither a resize nor a partial reply
// should pull them away from a search result or the line they paused on.
// 阅读时可以主动暂停跟随。窗口尺寸变化、回复增量都不能把用户从查找结果或停留的文字拉走。
function nearBottom() {
  const log = ui.log;
  const gap = log.scrollHeight - log.scrollTop - log.clientHeight;
  // A small manual scroll during delivery must survive delayed keyboard and focus checks.
  // 待发送时即使只上滑一小段，迟到的键盘或焦点检查也不应拉回。
  return !ui.paused && (store.pending.length ? gap <= 1 : gap < STICK_PX);
}

// The near-bottom tolerance can hide a whole retry button. Sample the actual
// end before replacing the sending row or hiding/restoring earlier receipts.
// 跟随阈值足以挡住整行重试操作。在切换发送状态或收放旧回执前先确认实际贴底。
function pendingEnd(view) {
  const entry = store.pending.at(-1), log = view.log;
  view.pendingFrame = null;
  if (!entry || entry.state === "sending" || !pinned || !log?.clientHeight || !nearBottom()) return;
  return () => {
    const align = () => {
      if (ui !== view || !pinned || view.paused || !log.clientHeight ||
          store.pending.at(-1) !== entry || entry.state === "sending") return;
      if (log.scrollHeight - log.clientHeight - log.scrollTop > 1) log.scrollTop = log.scrollHeight;
    };
    align();
    // Allow one late wrap. A reader who has already scrolled up owns the position.
    // 只补一次迟到的换行。手动上滑后不再拉回。
    const frame = view.pendingFrame = { top: log.scrollTop };
    requestAnimationFrame(() => {
      if (view.pendingFrame === frame && log.scrollTop >= frame.top - 1) align();
    });
  };
}

function renderFollowing() {
  if (!ui?.jump) return;
  const following = pinned && !ui.paused;
  ui.pause.hidden = !following || !store.working || live?.state === "down";
  ui.jump.hidden = following || !(store.order.length || store.drafts.size || store.working || store.pending.length);
  if (following) ui.jump.dataset.count = "0";
  const count = Number(ui.jump.dataset.count || 0);
  const lang = sendLocale(), latest = sendText("latest", lang);
  const text = count ? sendText(count === 1 ? "oneUnread" : "manyUnread", lang).replace("{n}", count) : latest;
  const label = ui.jump.querySelector(".jump-count");
  if (label.textContent !== text || ui.jump.lang !== lang) {
    ui.jump.lang = lang;
    label.textContent = text;
    ui.jump.title = count ? text + " · " + latest : latest;
    ui.jump.setAttribute?.("aria-label", ui.jump.title);
    ui.jump.dataset.badge = count > 999 ? "999+" : count ? String(count) : "";
  }
}

function pauseFollowing() {
  if (!ui) return;
  ui.paused = true;
  pinned = false;
  renderFollowing();
}

function goLatest(smooth) {
  if (!ui) return;
  ui.layout.show("chat");
  ui.search.close(false);
  if (document.activeElement === ui.jump) ui.log.focus({ preventScroll: true });
  // Skip long animations only on an explicit jump. Only the remaining distance matters.
  // 主动返回时只看剩余距离，超过两屏直接到达。
  const height = ui.log.clientHeight;
  const far = height > 0 && ui.log.scrollHeight - ui.log.scrollTop - height > 2 * height;
  scrollToBottom(smooth && !far);
}

function scrollToBottom(smooth) {
  if (!ui) return;
  const log = ui.log;
  pinned = true;
  ui.paused = false;
  log.scrollTo({ top: log.scrollHeight, behavior: smooth && !reducedMotion() ? "smooth" : "auto" });
  renderFollowing();
}

function bumpJump() {
  pinned = false;
  ui.jump.dataset.count = String(Number(ui.jump.dataset.count || 0) + 1);
  renderFollowing();
}

function onScroll() {
  if (!ui) return;
  const follow = nearBottom();
  if (!follow) ui.cancelRetryFocus?.();
  if (pinned !== follow) { pinned = follow; renderFollowing(); }
}

async function loadEarlier(event) {
  const view = ui, first = store.firstId;
  if (!view || view.historyBusy || view.checkingAccess || (!first && !view.historyFailed)) return;
  const retry = view.historyFailed, epoch = view.accessEpoch, generation = view.memoryGeneration;
  const requested = deliveryScope(view);
  const button = view.loadMore, wake = view.composer?.epoch;
  const focused = () => document.activeElement === button && view.loadMore === button &&
    !document.hidden && document.hasFocus() && !document.querySelector("dialog[open]") &&
    !view.memoryHeld && !button.closest("[inert], [hidden]") && view.log.clientHeight > 0;
  const keyboard = event?.isTrusted && event.detail === 0 && event.currentTarget === button && focused();
  view.historyBusy = true;
  // Native disabled drops keyboard focus. historyBusy already blocks repeated activation.
  // 原生禁用会使键盘失焦。重复操作已由 historyBusy 拦截。
  if (keyboard) button.setAttribute("aria-disabled", "true");
  else button.disabled = true;
  // Keep the previous error's height until the old first row has been measured.
  // 重试期间先保留原提示占位，否则读取锚点前旧消息已向上移动。
  const prior = view.historyNotice?.textContent ? view.historyNotice : null;
  if (prior) prior.style.visibility = "hidden";
  button.textContent = "正在加载…";
  try {
    const page = await api("/api/history?limit=40" + (first && !retry ? "&before=" + first : ""));
    if (ui !== view || view.checkingAccess || view.accessEpoch !== epoch || view.memoryGeneration !== generation) return;
    const before = view.log.scrollHeight, top = view.log.scrollTop, follow = nearBottom();
    const firstTop = () => rendered.get("t" + first)?.node.getBoundingClientRect?.().top;
    const anchor = firstTop();
    if (prior) prior.textContent = "";
    store.more = page.more;
    view.historyFailed = false;
    store.addTurns(page.turns);
    reconcileDeliveries(view, page.turns, requested);
    // Transfer before render hides the button, never by reclaiming focus from body.
    // 仅在按钮即将消失且仍持有焦点时交给对话区。
    if (keyboard && !store.more && wake === view.composer?.epoch && focused()) view.log.focus({ preventScroll: true });
    const wasSettled = settled;
    settled = false;
    try { renderLog(); } finally { settled = wasSettled; }
    // Removing a pending item at the end must not change the prepend adjustment.
    // 补读时尾部可能同步移除了待发项。只补偿旧首条上方新增的高度。
    const position = firstTop();
    if (retry && follow) scrollToBottom(false);
    else if (Number.isFinite(anchor) && Number.isFinite(position)) view.log.scrollTop += position - anchor;
    else if (!retry) view.log.scrollTop = top + view.log.scrollHeight - before;
    return true;
  } catch (error) {
    if (ui !== view || view.accessEpoch !== epoch || error?.name === "AbortError") return;
    if ([401, 403].includes(error.status)) return lostAccess(error.status);
    if (view.historyNotice) view.historyNotice.textContent = retry ? "暂时无法读取对话。" : "暂时无法加载更早的对话。";
    return false;
  } finally {
    view.historyBusy = false;
    if (prior) prior.style.visibility = "";
    if (keyboard) button.removeAttribute("aria-disabled");
    else button.disabled = false;
    button.textContent = view.historyFailed ? "重新加载对话" : "查看更早的对话";
  }
}

// ---- who is speaking: lines from the same person, close together, make one group ------------------
// ---- 谁在说话：同一个人、挨得近的几行，合成一组 ----
const GROUP_SECONDS = 300;
const timeOf = (entry) => (entry.turn ? entry.turn.at : entry.pending.at);
/**
 * Whose line this is: mine, someone else in the project, or the agent's.
 *
 * 这一行是谁的：我的、项目里别人的，还是智能体的。
 */
function speakerOf(entry) {
  if (entry.pending) return { side: "mine", who: "", at: entry.pending.at };
  const turn = entry.turn, other = fromOther(turn);
  return { side: turn.direction !== "in" ? "agent" : other ? "other" : "mine", who: other ? saidBy(turn) : "", at: turn.at };
}
const sameGroup = (a, b) => Boolean(a && b) && a.side === b.side && a.who === b.who && Math.abs(b.at - a.at) < GROUP_SECONDS;

function renderLog() {
  if (!ui) return;
  const wanted = [];
  const seen = new Set();
  let lastDay = null;
  const line = store.timeline, voices = line.map(speakerOf);
  let changed = ui.turnCount !== store.order.length || ui.hasEarlier !== store.more;
  for (const [index, entry] of line.entries()) {
    const at = timeOf(entry);
    const day = dayKey(at);
    if (day !== lastDay) {
      wanted.push(cached(`d${day}`, day, () => daySeparator(at)));
      seen.add(`d${day}`);
      lastDay = day;
    }
    // A new day, a new speaker or a long silence starts a new group. Its first line carries the
    // face and the name, its last line the time and the tail of the bubble.
    // 新的一天、新的说话人或者长时间的沉默，会开始新的一组。它的第一行带着头像和名字，最后一行带着
    // 时间和气泡的尾巴。
    const before = index > 0 && dayKey(timeOf(line[index - 1])) === day ? voices[index - 1] : null;
    const after = index + 1 < line.length && dayKey(timeOf(line[index + 1])) === day ? voices[index + 1] : null;
    const first = !sameGroup(before, voices[index]), last = !sameGroup(voices[index], after);
    const previous = rendered.get(entry.key)?.node;
    const node = entry.turn
      ? cached(entry.key, turnSignature(entry.turn, first, last), () => turnNode(entry.turn, first, last))
      : cached(entry.key, pendingSignature(entry.pending, first, last), () => pendingNode(entry.pending, first, last));
    if (entry.turn && node !== previous) changed = true;
    wanted.push(node);
    seen.add(entry.key);
  }
  for (const draft of store.drafts.values()) {
    if (!draft.text) continue;
    const key = `draft:${draft.run_id}`;
    wanted.push(draftView(key, draft));
    seen.add(key);
  }
  // The stream can know about a pending request older than the loaded history. Show it
  // just once, and let the original message take its place after paging.
  // 流里可能有首屏历史之前的待确认项。先显示一次，翻到原消息时交还给原消息。
  ui.extraApprovals = false;
  if (canDecide() && store.approvals.size) {
    const included = new Set(line.flatMap(entry => (entry.turn?.approvals || []).map(item => item.id)));
    for (const item of store.waiting) {
      if (included.has(item.id) || !item.tool || !Number.isFinite(item.expires_at)) continue;
      const key = "waiting:" + item.id;
      wanted.push(cached(key, item.expires_at, () => approvalNode(item)));
      seen.add(key);
      ui.extraApprovals = true;
    }
  }
  if (!wanted.length && ui.welcome) wanted.push(ui.welcome);
  if (ui.cards) wanted.push(ui.cards.element);
  let ref = ui.loadMore.nextSibling;
  for (const node of wanted) {
    if (node === ref) ref = ref.nextSibling;
    else ui.log.insertBefore(node, ref);
  }
  while (ref && ref !== ui.working) {
    const next = ref.nextSibling;
    ref.remove();
    ref = next;
  }
  for (const key of rendered.keys()) if (!seen.has(key)) rendered.delete(key);
  gateApprovals(ui);
  ui.memory?.reconcile();
  ui.loadMore.hidden = !store.more && !ui.historyFailed;
  if (ui.historyFailed && !ui.historyBusy) ui.loadMore.textContent = "重新加载对话";
  renderChatLayout();
  if (changed) {
    ui.turnCount = store.order.length;
    ui.hasEarlier = store.more;
    refreshRecents(ui);
    ui.search?.update();
  }
}

function cached(key, signature, build) {
  const known = rendered.get(key);
  if (known && known.signature === signature) return known.node;
  const node = build();
  rendered.set(key, { node, signature });
  return node;
}

function daySeparator(at) {
  return h("div", { class: "day", role: "separator" }, h("span", { text: dayLabel(at, nowSeconds()) }));
}

// A reply being written keeps one node for its whole life and is typeset again as words arrive:
// it is never plain text that suddenly turns into a document, never replays its entrance, and
// never loses a selection or a scroll position because a new word came in.
// 正在写的回复，从头到尾只用一个节点，随着文字到来重新排版：它从不先是一段纯文本，然后突然变成一份
// 文档，从不重放入场动画，也从不因为来了一个新词，就丢掉选区或滚动位置。
function draftView(key, draft) {
  let known = rendered.get(key);
  if (!known) {
    known = { node: draftNode(entrance(key)), signature: "" };
    rendered.set(key, known);
  }
  const signature = `${draft.sequence}|${draft.text.length}|${draft.truncated ? 1 : 0}`;
  if (known.signature !== signature) {
    known.signature = signature;
    known.node.querySelector(".body").replaceChildren(renderMarkdown(document, draft.text));
    known.node.querySelector(".tag").textContent = draft.truncated ? "正在整理完整回复…" : "正在回复…";
  }
  return known.node;
}

function draftNode(fresh) {
  return h("article", { class: `turn agent first last streaming${fresh ? " fresh" : ""}`, "aria-busy": "true" },
    h("span", { class: "avatar", "aria-hidden": "true" }, createAgentMark(document, "", "busy")),
    h("div", { class: "speaker", text: session.agent }),
    h("div", { class: "body" }),
    h("div", { class: "meta" }, h("span", { class: "tag" })),
  );
}

// A face for someone else in the project: their initial on one of a few quiet tints, the same
// tint every time for the same name. The name is always beside it, so the tint carries nothing.
// 项目里别人的头像：他们的首字，放在几种安静的色调之一上，同一个名字每次都是同一种色调。名字始终在
// 旁边，所以色调本身不携带任何信息。
const avatarTone = (name) => [...name].reduce((sum, ch) => (sum * 31 + ch.codePointAt(0)) % 4, 0);
function avatarFor(name) {
  if (!name) return h("span", { class: "avatar", "aria-hidden": "true" }, createAgentMark(document));
  const initial = (Array.from(name.trim())[0] || "?").toUpperCase();
  return h("span", { class: "avatar person", "aria-hidden": "true", dataset: { tone: String(avatarTone(name)) }, text: initial });
}

const canDecide = () => !ui?.checkingAccess && !ui?.composer?.readOnly && (!ui?.role || ui.role === "owner");
const approvalState = (turn) => (turn.approvals ?? []).map((a) => `${a.id}:${store.approval(a).status}:${canDecide()}`).join(",");
// In a shared project the log holds what several people said. The server records who said each
// message; one with nobody recorded is, as it always was, the person looking.
// 在共享的项目里，日志里是好几个人说的话。服务器记录了每条消息是谁说的；没有记录的那一条，和过去一
// 样，是正在看的这个人说的。
const saidBy = (turn) => (turn.direction === "in" ? turn.meta?.principal_id || "" : "");
const fromOther = (turn) => { const who = saidBy(turn); return Boolean(who) && who !== session?.principal_id; };
const groupMarks = (first, last) => `${first ? "f" : ""}${last ? "l" : ""}`;
const turnSignature = (turn, first, last) =>
  `${turn.id}|${groupMarks(first, last)}|${approvalState(turn)}|${fromOther(turn) ? peopleSeen : ""}|${ui?.memory ? ui.memoryEpoch : ""}|${Boolean(turn.memory_receipt)}`;
const pendingSignature = (p, first, last) => `${p.state}|${p.error ?? ""}|${groupMarks(first, last)}|${Boolean(ui?.memoryHeld || ui?.checkingAccess)}`;

function turnNode(turn, first, last) {
  const inbound = turn.direction === "in", other = fromOther(turn), mine = inbound && !other;
  // What I send already made its entrance as a pending bubble; only the answer arrives anew.
  // 我发的消息已经作为待发气泡完成过入场；只有回答是新到的。
  const fresh = !mine && entrance(`t${turn.id}`);
  const side = mine ? "mine" : other ? "other" : "agent";
  const node = h("article", { tabindex: "-1", class: `turn ${side}${first ? " first" : ""}${last ? " last" : ""}${fresh ? " fresh" : ""}`, dataset: { id: String(turn.id), kind: turn.kind } });
  // The first line of a group of the agent's, or of one other person's, carries a face and a name.
  // 智能体或另一个人的一组消息的第一行，带着头像和名字。
  if (!mine && first) {
    const who = other ? people.get(saidBy(turn)) || "项目成员" : session.agent;
    node.append(avatarFor(other ? who : ""), h("div", { class: "speaker", text: who }));
  }
  const body = h("div", { class: "body" });
  const pictures = (turn.meta?.attachments ?? []).filter((a) => a.kind === "image" && /^[0-9a-f]{64}$/.test(a.id));
  if (pictures.length) body.append(h("div", { class: `pictures n${Math.min(pictures.length, 4)}` }, pictures.map((a) => pictureNode(a.id))));
  if (inbound) {
    if (turn.text) body.append(h("p", { class: turn.text.startsWith("/") ? "words command" : "words", text: turn.text }));
  } else if (!(turn.kind === "approval_request" && (turn.approvals ?? []).length)) {
    // An approval's text is the fallback for chat apps that cannot show buttons ("Reply /approve 1").
    // Here the card below carries the same request with the buttons themselves.
    // 审批的文字，是给不能显示按钮的聊天应用用的退路（"Reply /approve 1"）。这里下面的卡片，带着同
    // 样的请求和按钮本身。
    body.append(renderMarkdown(document, turn.text));
  }
  if (!inbound && Array.isArray(turn.meta?.artifacts)) {
    for (const file of turn.meta.artifacts.slice(0, 10)) {
      if (file && /^[0-9a-f]{32}$/.test(file.id) && typeof file.name === "string") body.append(artifactNode(file));
    }
  }
  for (const approval of turn.approvals ?? []) body.append(approvalNode(approval));
  const line = metaLine(turn);
  ui?.memory?.decorate(turn, line, line.querySelector(".turn-actions"), body);
  node.append(body, line);
  return node;
}

function artifactNode(file) {
  const view = ui;
  const name = file.name.slice(0, 240);
  const expired = Number.isFinite(file.expires_at) && file.expires_at <= nowSeconds();
  const size = Number.isSafeInteger(file.size) && file.size >= 0
    ? (file.size < 1024 ? `${file.size} B` : `${Math.ceil(file.size / 1024)} KB`)
    : "文件";
  const status = h("span", { class: "artifact-status", role: "status", text: expired ? "文件已过期，可以请助理重新生成" : size });
  const button = h("button", {
    type: "button", class: "artifact-download", disabled: expired, text: `下载 ${name}`,
    onclick: async () => {
      if (!view || ui !== view) return;
      button.disabled = true;
      status.textContent = "正在下载…";
      let url;
      try {
        const blob = await artifactBlob(file.id);
        if (ui !== view) return;
        url = URL.createObjectURL(blob);
        const link = h("a", { href: url, download: name });
        document.body.append(link);
        link.click();
        link.remove();
        status.textContent = size;
      } catch (error) {
        if (ui !== view || error?.name === "AbortError") return;
        status.textContent = error.message;
        if ([401, 403].includes(error.status)) lostAccess(error.status);
      } finally {
        button.disabled = false;
        // Safari needs the blob to survive the click's task before its download starts.
        // Safari 需要这个 blob 在点击所在的任务之后继续存在，下载才会开始。
        if (url) setTimeout(() => URL.revokeObjectURL(url), 30000);
      }
    },
  });
  return h("section", { class: "artifact" }, button, status);
}

function pictureNode(id) {
  const image = h("img", { src: scopedURL(`/api/media/${id}`), alt: "对话中的图片", loading: "lazy", decoding: "async" });
  return h("button", { type: "button", class: "picture", "aria-label": "查看图片", dataset: { media: id } }, image);
}

function metaLine(turn) {
  const bits = [clockTime(turn.at)];
  if (turn.channel && turn.channel !== "web") bits.push((turn.direction === "in" ? "来自 " : "已发至 ") + turn.channel);
  if (turn.meta?.voice) bits.push("语音");
  if (turn.meta?.forwarded) bits.push("转发");
  const line = h("div", { class: "meta" }, bits.map((bit, i) => h("span", { text: bit, class: i === 0 ? "time" : "tag" })));
  if (!turn.text || turn.kind === "approval_request" || turn.approvals?.length) return line;
  const copy = iconButton("copy", "复制这条消息", null, "copy-turn");
  copy.dataset.copyTurn = String(turn.id);
  const actions = h("div", { class: "turn-actions" }, copy);
  if (!turn.text.trimStart().startsWith("/")) {
    const quote = iconButton("quote", "引用到输入框", null, "write-action");
    quote.dataset.quoteTurn = String(turn.id);
    actions.append(quote);
    if (canReuse(turn)) {
      const reuse = iconButton("edit", "再次使用这条提问", null, "write-action");
      reuse.dataset.reuseTurn = String(turn.id);
      actions.append(reuse);
    }
  }
  line.append(actions);
  return line;
}

function canReuse(turn) {
  return turn.direction === "in" && turn.channel === "web" && turn.kind === "message" &&
    Boolean(session?.principal_id) && saidBy(turn) === session.principal_id &&
    !turn.meta?.forwarded && !turn.meta?.voice && !turn.meta?.attachments?.length;
}

// Quote just the selection when it belongs to this message. Neither action sends a request.
// 仅当选区属于该条消息时才引用选区。引用和复用都只改草稿。
function writeTurn(node, turn, quote) {
  if (!ui || ui.checkingAccess || ui.composer.readOnly || !ui.log.contains(node) || !turn?.text ||
      turn.kind === "approval_request" || turn.approvals?.length || turn.text.trimStart().startsWith("/")) return;
  if (!quote) {
    if (canReuse(turn)) setAssistantPrompt(turn.text);
    return;
  }
  const body = node.closest(".turn")?.querySelector(".body");
  const selection = document.getSelection?.();
  const selected = selection && !selection.isCollapsed && body?.contains(selection.anchorNode) && body.contains(selection.focusNode)
    ? selection.toString().trim() : "";
  const text = selected || turn.text;
  setAssistantPrompt(text.split(/\r?\n/).map(line => "> " + line).join("\n") + "\n\n");
}

const sendCopy = {
  latest: ["回到最新", "回到最新", "Jump to latest", "最新に戻る"],
  bottom: ["底部", "底部", "Bottom", "一番下"],
  pauseFollow: ["暂停跟随回复", "暫停跟隨回覆", "Pause auto-scroll", "自動スクロールを一時停止"],
  oneUnread: ["1 条新消息", "1 則新訊息", "1 new message", "新着メッセージ 1 件"],
  manyUnread: ["{n} 条新消息", "{n} 則新訊息", "{n} new messages", "新着メッセージ {n} 件"],
  placeholder: ["说说你想做的事…", "說說你想做的事…", "What would you like to do?", "やりたいことを入力…"],
  message: ["给{name}发消息", "傳訊息給{name}", "Message {name}", "{name} にメッセージを送信"],
  send: ["发送", "傳送", "Send", "送信"],
  sending: ["正在发送…", "正在傳送…", "Sending…", "送信中…"],
  unknown: [
    "发送结果未知。确认时沿用原请求编号，未送达的消息会发出。",
    "傳送結果不明。確認時沿用原請求編號，未送達的訊息會送出。",
    "Delivery unknown. Checking uses the original request ID and sends the message if it wasn’t delivered.",
    "送信結果は不明です。確認には元のリクエスト ID を使い、未達の場合は送信します。",
  ],
  retry: ["重新发送", "重新傳送", "Retry", "再送信"],
  check: ["确认发送结果", "確認傳送結果", "Check and send if needed", "送信結果を確認"],
  edit: ["修改消息", "修改訊息", "Edit message", "メッセージを編集"],
  remove: ["移除", "移除", "Remove", "削除"],
  cancel: ["取消", "取消", "Cancel", "キャンセル"],
  discard: ["移除这条草稿？", "移除這則草稿？", "Remove this draft?", "この下書きを削除しますか？"],
  consequence: [
    "将丢失这条消息的本地草稿和附件。已发出的请求仍可能送达，移除不会撤回消息。",
    "將遺失這則訊息的本機草稿和附件。已送出的請求仍可能送達，移除不會收回訊息。",
    "You’ll lose this local draft and its attachments. Removing it won’t recall the message. It may still be delivered.",
    "この端末の下書きと添付ファイルを削除します。送信済みのメッセージは取り消せません。送信中の場合は後から届くことがあります。",
  ],
  unsent: ["尚未发送。", "尚未傳送。", "Message not sent.", "未送信です。"],
  rejected: ["请检查消息和附件。", "請檢查訊息和附件。", "Check your message and attachments.", "メッセージと添付ファイルを確認してください。"],
  denied: ["你现在不能在这个项目里发言，消息没有发出。", "你目前無法在這個專案中發言，訊息未送出。", "You can’t post in this project. The message wasn’t sent.", "このプロジェクトには投稿できないため、送信されませんでした。"],
  blocked: ["请先发送或清空当前草稿，再编辑这条消息。", "請先傳送或清空目前的草稿，再編輯這則訊息。", "Send or clear the current draft before editing this message.", "編集中の下書きを送信または消去してから、このメッセージを編集してください。"],
  viewer: ["你是访客：能看对话，不能发言", "你是訪客，只能閱讀對話", "Guests can read but can’t send messages.", "ゲストは閲覧のみ可能です。"],
  verifying: ["正在核对空间权限…", "正在核對空間權限…", "Checking workspace access…", "スペースの権限を確認中…"],
  accessRetry: ["重新检查空间权限", "重新檢查空間權限", "Recheck workspace access", "スペースの権限を再確認"],
  unavailable: ["暂时无法确认权限", "暫時無法確認權限", "Can’t verify access yet", "権限を確認できません"],
  image: ["待发送的图片", "待傳送的圖片", "Pending image", "送信待ちの画像"],
  attach: ["添加图片", "加入圖片", "Add image", "画像を追加"],
  removeImage: ["移除图片", "移除圖片", "Remove image", "画像を削除"],
  tooMany: ["这条消息的图片超过当前限制，请重新选择图片。", "這則訊息的圖片超過目前上限，請重新選擇。", "Too many images. Select fewer to continue.", "画像の上限を超えています。選び直してください。"],
  imageLimit: ["每条消息最多添加 {n} 张图片。", "每則訊息最多可加入 {n} 張圖片。", "Add up to {n} images per message.", "1 件のメッセージに添付できる画像は {n} 枚までです。"],
  imageFailed: ["图片暂时无法添加，请重试。", "暫時無法加入圖片，請重試。", "Couldn’t add the image. Try again.", "画像を追加できません。もう一度お試しください。"],
  transcribing: ["语音转写中…", "語音轉錄中…", "Transcribing…", "文字起こし中…"],
  voice: ["语音消息", "語音訊息", "Voice message", "音声メッセージ"],
  voiceFile: ["发送语音文件", "傳送語音檔", "Send audio file", "音声ファイルを送信"],
  record: ["录制语音", "錄製語音", "Record voice", "音声を録音"],
  recording: ["发送录音", "傳送錄音", "Send recording", "録音を送信"],
  cancelRecording: ["放弃录音", "捨棄錄音", "Discard recording", "録音を破棄"],
  voiceLarge: ["语音文件太大，请选择更短的录音。", "語音檔太大，請選擇較短的錄音。", "File too large. Choose a shorter recording.", "ファイルが大きすぎます。短い録音を選んでください。"],
  micDenied: ["请在浏览器设置中允许此页面使用麦克风。", "請在瀏覽器設定中允許此頁面使用麥克風。", "Allow microphone access for this page in your browser settings.", "ブラウザの設定でこのページのマイクの使用を許可してください。"],
  micFailed: ["麦克风暂时无法启动，请重试。", "麥克風暫時無法啟動，請重試。", "Couldn’t start the microphone. Try again.", "マイクを起動できません。もう一度お試しください。"],
  recordingFailed: ["录音未完成，请重试。", "錄音未完成，請重試。", "Recording incomplete. Try again.", "録音できませんでした。もう一度お試しください。"],
};
const sendLocale = () => typeof taskLocale === "function" ? taskLocale(document) : "zh-CN";
function sendText(key, lang = sendLocale()) {
  const index = ["zh-CN","zh-TW","en","ja"].indexOf(lang);
  return sendCopy[key][index] ?? sendCopy[key][0];
}

function pendingNode(p, first, last) {
  const lang = sendLocale(), t = key => sendText(key,lang);
  const words = p.voice ? t(p.state === "sending" ? "transcribing" : "voice") : p.text;
  const node = h("article", { class: `turn mine pending ${p.state}${first ? " first" : ""}${last ? " last" : ""}${entrance(`p${p.clientId}`) ? " fresh" : ""}`, dataset: { client: p.clientId } });
  const body = h("div", { class: "body" });
  if (p.files.length) {
    const images = pendingPictures.get(p.files);
    for (const { children: [img] } of images ?? []) if (img.getAttribute("alt") !== t("image")) img.setAttribute("alt", t("image"));
    body.append(
      h(
        "div",
        { class: `pictures n${Math.min(p.files.length, 4)}` },
        images ?? p.files.map((file) => h("span", { class: "picture" }, h("img", { src: previewUrl(file), alt: t("image") }))),
      ),
    );
  }
  if (words) body.append(h("p", { class: p.voice ? "words voice-note" : "words", text: words }));
  node.append(body);
  if (p.state === "sending") {
    node.append(h("div", { class: "meta", lang }, h("span", { class: "tag", text: t("sending") })));
  } else {
    const actions = h("div", { class: "pending-actions" });
    const disabled = Boolean(ui?.memoryHeld || ui?.checkingAccess || ui?.composer?.readOnly);
    const id = "pending-warning-" + p.clientId;
    if (p.state === "failed") actions.append(h("button", { type: "button", class: "link retry", disabled,
      text: t(p.unknown ? "check" : "retry"), "aria-describedby": id, onclick: event => retryPending(p, event) }));
    else if (!p.voice) actions.append(h("button", { type: "button", class: "link retry", disabled,
      text: t("edit"), "aria-describedby": id, onclick: () => editPending(p) }));
    actions.append(h("button", { type: "button", class: "link pending-remove", text: t("remove"),
      onclick: event => discardPending(p,event.currentTarget) }));
    node.append(h("div", { class: "meta error", lang }, h("span", { class: "tag", id, text: p.error || t("unsent") }), actions));
  }
  return node;
}

const previews = new WeakMap();
const pendingPictures = new WeakMap();
function previewUrl(file) {
  if (!previews.has(file)) previews.set(file, URL.createObjectURL(file));
  return previews.get(file);
}

function releasePreviews(files) {
  pendingPictures.delete(files);
  for (const file of files) {
    if (previews.has(file)) URL.revokeObjectURL(previews.get(file));
    previews.delete(file);
  }
}

// ---- approvals ------------------------------------------------------------------------------
// A connectivity check is temporary. Replacing the card would discard an answer
// being typed. Keep its node and never re-enable an already submitted decision.
// 网络重核只暂停按钮，保留正在填写的回答，也不解锁已提交的决定。
function gateApprovals(view) {
  if (!view?.memoryHeld) {
    for (const button of view?.heldButtons || []) if (button.isConnected) button.disabled = false;
    if (view) view.heldButtons = null;
    return;
  }
  for (const button of view.log?.querySelectorAll?.(".approval.pending button:enabled") || []) {
    button.disabled = true;
    (view.heldButtons ||= new Set()).add(button);
  }
}

function approvalNode(snapshot) {
  const approval = store.approval(snapshot);
  const card = h("section", { class: `approval ${approval.status}${approval.inline ? " question" : ""}`, dataset: { approval: String(approval.id) } });
  // A question from a tool has no action to name: it is the tool that is asking.
  // 工具提的问题没有“操作”可言：提问的就是这个工具本身。
  const action = h("div", { class: "tool", title: approval.tool, text: approval.inline ? approval.tool : toolLabel(approval.tool) });
  const summary = h("pre", { class: "approval-summary", text: approval.summary, tabindex: "0", "aria-label": "请求详情" });
  if (approval.status !== "pending") {
    const label = { approved: approval.inline ? "已回答" : "已批准", denied: "已拒绝", expired: "已过期", superseded: "已被新消息取代" }[approval.status] ?? approval.status;
    card.append(h("div", { class: "approval-head" }, action, h("span", { class: "stamp", text: label })), summary);
    return card;
  }
  if (!canDecide()) {
    const state = ui?.checkingAccess ? "等待权限确认" : "由项目负责人处理";
    card.append(h("div", { class: "approval-head" }, action, h("span", { class: "stamp", text: state })), summary);
    return card;
  }
  if (approval.inline) return questionNode(approval, card, action, summary);
  card.append(
    h("div", { class: "approval-head" }, h("span", { class: "approval-kind" }, icon("lock"), "需要你确认"), h("span", { class: "ticket", text: `#${approval.id}` })),
    action,
    summary,
  );
  const note = h("input", { type: "text", class: "note", placeholder: "告诉助理原因（可选）", "aria-label": "拒绝的原因", maxlength: "300", hidden: true });
  const view = ui;
  const allow = h("button", { type: "button", class: "primary allow", text: "批准执行", onclick: () => {
    if (ui === view && !allow.disabled && card.isConnected !== false) void decide(approval, "approve", card);
  } });
  const decline = h("button", { type: "button", class: "decline", text: "拒绝", onclick: () => {
    if (ui !== view || decline.disabled || card.isConnected === false) return;
    if (note.hidden) {
      note.hidden = false;
      note.focus();
      decline.textContent = "确认拒绝";
    } else {
      decide(approval, "deny", card, note.value.trim());
    }
  } });
  card.append(
    h("div", { class: "approval-actions" }, allow, decline),
    note,
    h("div", { class: "expires", dataset: { expires: String(approval.expires_at) }, text: expiryText(approval.expires_at) }),
  );
  return card;
}

// A tool is waiting for an answer while it runs: type it here (a field value, or name=value for
// several), or leave it empty to accept the defaults or say yes.
// 一个工具在运行中等着一个回答：写在这里（一个字段的值，多个字段就写 名称=值），留空表示接受默认值或同意。
function questionNode(approval, card, action, summary) {
  card.append(
    h("div", { class: "approval-head" }, h("span", { class: "approval-kind" }, icon("lock"), "有问题问你"), h("span", { class: "ticket", text: `#${approval.id}` })),
    action,
    summary,
  );
  // The way to write several fields is said under the box, in full, and not as a placeholder that
  // is cut off on a narrow screen and gone as soon as there is a letter in the box.
  // 多个字段怎么写，在框的下面说完整，而不是写成占位符：窄屏上它会被截断，框里一有字就没了。
  const hint = `answer-hint-${approval.id}`;
  const answer = h("input", { type: "text", class: "note answer", placeholder: "你的回答", "aria-label": "你的回答", "aria-describedby": hint, maxlength: "500" });
  const view = ui;
  const active = () => ui === view && card.isConnected !== false && !send.disabled && !decline.disabled;
  const send = h("button", { type: "button", class: "primary allow", text: "提交回答", onclick: () => {
    if (active()) return decide(approval, "approve", card, answer.value.trim());
  } });
  const decline = h("button", { type: "button", class: "decline", text: "拒绝", onclick: () => {
    if (active()) return decide(approval, "deny", card);
  } });
  answer.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.defaultPrevented || event.repeat || composing(event) || !active()) return;
    event.preventDefault();
    send.click();
  });
  card.append(
    answer,
    h("p", { class: "answer-hint", id: hint, text: "多个字段写成 名称=值，用分号隔开；留空表示同意。" }),
    h("div", { class: "approval-actions" }, send, decline),
    h("div", { class: "expires", dataset: { expires: String(approval.expires_at), question: "1" }, text: expiryText(approval.expires_at, true) }),
  );
  return card;
}

// A question that is not answered in time is let go; an action that is not confirmed is not run.
// 没人回答的问题，到时就作罢；没人确认的操作，就不执行。
function expiryText(expiresAt, question = false) {
  const left = expiresIn(expiresAt, nowSeconds());
  if (question) return expiresAt <= nowSeconds() ? "这个问题已过期，不会再等你回答。" : `${left}内未回答，这个问题将被忽略。`;
  return expiresAt <= nowSeconds() ? "确认已过期，这次操作不会执行。" : `${left}内未确认，本次操作将过期。`;
}

async function decide(approval, decision, card, note = "") {
  const view = ui, current = store.approval(approval);
  if (view?.memoryHeld || !canDecide() || (current.status && current.status !== "pending")) return;
  if (current.expires_at <= nowSeconds()) {
    toast(expiryText(current.expires_at, current.inline), { error: true });
    return;
  }
  for (const button of card.querySelectorAll("button")) button.disabled = true;
  try {
    const result = await api(`/api/approvals/${approval.id}`, { method: "POST", json: { decision, ...(note ? { note } : {}) } });
    if (ui !== view) return;
    if (result.approval) store.setApprovals([result.approval]);
    if (!result.ok) toast(result.message, { error: false });
  } catch (error) {
    if (ui !== view || error?.name === "AbortError") return;
    if (error.status === 401) return lostAccess(401);
    // A 403 is the server saying this person may not decide that, not that they are signed out.
    // 403 是服务器在说这个人不能做这个决定，而不是说他们已经登出了。
    toast(error.status === 403 ? "你在这个项目里不能处理这条请求。" : error.message, { error: true });
    for (const button of card.querySelectorAll("button")) button.disabled = false;
    if (view?.memoryHeld) gateApprovals(view);
    if (error.status === 403) lostAccess(403);
    return;
  }
  renderLog();
  renderStatus();
}

function showFirstWaiting() {
  const first = canDecide() ? store.waiting[0] : null;
  ui?.search?.close(false);
  if (!first) return ui?.cards?.focus();
  // 卡片在对话里，对话可能在另一个标签页的后面
  ui.layout?.show("chat"); // the card is in the conversation, which may be behind the other tab
  const card = ui.log.querySelector(`[data-approval="${first.id}"]`);
  if (!card) return ui.cards?.focus();
  pauseFollowing();
  card.scrollIntoView({ block: "center", behavior: reducedMotion() ? "auto" : "smooth" });
  card.setAttribute("tabindex", "-1");
  card.focus({ preventScroll: true });
  card.classList.add("flash");
  setTimeout(() => card.classList.remove("flash"), 1600);
}

setInterval(() => {
  if (!ui) return;
  for (const node of ui.log.querySelectorAll(".expires[data-expires]")) {
    node.textContent = expiryText(Number(node.dataset.expires), node.dataset.question === "1");
  }
}, 30_000);

// ---- clicks inside the conversation -------------------------------------------------------------
// ---- 对话里的点击 ----
function onLogClick(event) {
  if (!ui || event.currentTarget !== ui.log || !ui.log.contains(event.target)) return;
  const write = event.target.closest("[data-quote-turn], [data-reuse-turn]");
  if (write) {
    const { quoteTurn, reuseTurn } = write.dataset;
    writeTurn(write, store.turns.get(Number(quoteTurn || reuseTurn)), Boolean(quoteTurn));
    return;
  }
  const copy = event.target.closest("[data-copy]");
  if (copy) {
    const code = copy.closest(".code")?.querySelector("pre code");
    if (code) copyText(code.textContent, copy);
    return;
  }
  const whole = event.target.closest("[data-copy-turn]");
  if (whole) {
    const said = store.turns.get(Number(whole.dataset.copyTurn));
    if (said?.text) copyText(said.text, whole);
    return;
  }
  const picture = event.target.closest("[data-media]");
  if (picture) openPicture(picture.dataset.media);
}

async function copyText(text, button) {
  const view = ui;
  if (!view || button.dataset.copying || view.checkingAccess) return;
  const label = button.getAttribute("aria-label");
  const whole = Boolean(button.dataset.copyTurn);
  button.dataset.copying = "true";
  let ok = false;
  try {
    await navigator.clipboard.writeText(text);
    ok = true;
  } catch { /* Permission can be denied by the browser. / 浏览器可能拒绝剪贴板权限。 */ }
  if (ui !== view || !button.isConnected) return;
  const result = ok ? "已复制" : "复制失败";
  button.setAttribute("aria-label", result);
  if (whole) button.replaceChildren(icon(ok ? "check" : "alert"));
  else button.textContent = result;
  if (!ok) toast("无法访问剪贴板，请选中文字后复制。", { error: true });
  setTimeout(() => {
    if (ui !== view || !button.isConnected) return;
    if (whole) button.replaceChildren(icon("copy"));
    else button.textContent = "复制";
    button.setAttribute("aria-label", label);
    delete button.dataset.copying;
  }, 1400);
}

function openPicture(id) {
  const dialog = h("dialog", { class: "lightbox", "aria-label": "查看图片" }, h("img", { src: scopedURL(`/api/media/${id}`), alt: "对话中的图片" }), iconButton("close", "关闭", () => dismissSheet(dialog), "close"));
  dialog.addEventListener("close", () => dialog.remove());
  presentSheet(dialog, { document });
}

// ---- the composer ---------------------------------------------------------------------------
// ---- 输入框 ----
function buildComposer() {
  const features = session.features;
  const lang = sendLocale(), t = key => sendText(key,lang);
  const files = [];
  const input = h("textarea", {
    class: "input",
    rows: "1",
    enterkeyhint: "send",
    lang, placeholder: t("placeholder"),
    "aria-label": t("message").replace("{name}", () => session?.agent || "栖序"),
    autocomplete: "off",
    autocapitalize: "sentences",
    maxlength: "20000",
  });
  const chips = h("div", { class: "chips", hidden: true, "data-no-swipe": true });
  const hints = h("div", { class: "hints", hidden: true, role: "group", "aria-label": "快捷指令" });
  const picker = h("input", { type: "file", accept: "image/*", multiple: true, hidden: true });
  const attach = features.images ? iconButton("clip", t("attach"), () => writable() && picker.click(), "attach") : null;
  const send = iconButton("send", t("send"), () => writable() && submit(), "send primary");
  const mic = features.voice && canRecord() ? iconButton("mic", t("record"), () => writable() && startVoice(), "mic") : null;
  const voicePicker = h("input", { type: "file", accept: "audio/*", hidden: true });
  const audio = features.voice && !canRecord() ? iconButton("mic", t("voiceFile"), () => writable() && voicePicker.click(), "mic") : null;
  const actions = h("div", { class: "row-actions", lang }, mic, audio, send);
  const recording = h("div", { class: "recording", hidden: true });
  const assignments = createChatAssignments({
    document, api: (path, options) => chatRequest(current() ? ui : null, path, options),
    randomUUID: () => newClientId(), agentsHref: scopedURL("/workspace?tab=agents"),
    read: () => writable() ? { text: input.value, files: files.length,
      busy: composer.pendingImages || composer.pendingAudio || composer.voiceStarting || composer.voice } : null,
    onNotice: (message, error) => current() && toast(message, { error }),
    onCreated: async (task, { source, keepDraft }) => {
      if (!writable()) return;
      if (!keepDraft && source && input.value === source) { input.value = ""; refresh(); }
      // Give the plan focus before a composer resize can jump past it.
      // 新计划优先，避免输入框高度变化把审批卡片滚出视口。
      pinned = false;
      await ui.cards.refresh();
      if (current() && !ui.cards.reveal(`agent-plan:${task.id}`)) toast("计划已保存，可在任务页查看。");
    },
  });
  const tools = h("div", { class: "composer-tools" }, attach, assignments.element, actions);
  const row = h("div", { class: "row" }, chips, input, tools);
  const element = h("footer", { class: "composer" }, hints, row, recording, picker, voicePicker);
  const composer = { element, assignments, input, files, chips, hints, send, mic, row, tools, recording, picker, voice: null, voiceStarting: false, pendingImages: 0, pendingAudio: 0, disposed: false, readOnly: false, epoch: 0 };
  const current = () => !composer.disposed && ui?.composer === composer;
  const writable = () => current() && !composer.readOnly && !ui.memoryHeld && !ui.checkingAccess;
  const writing = input.getAttribute("placeholder");
  const mediaBusy = () => Boolean(composer.pendingImages || composer.pendingAudio || composer.voice || composer.voiceStarting);
  composer.canAssign = () => writable() && !mediaBusy() && assignments.available();
  composer.assign = (kind, opener) => {
    if (composer.canAssign()) return assignments.open(kind, opener);
  };
  // A visitor to a project can read it, and cannot add to it: the field says so, instead of
  // letting them write something that would only be refused.
  // 项目的访客可以读它，但不能往里添加：输入框会这么说，而不是让他们写一条只会被拒绝的内容。
  composer.setReadOnly = (on, reason = t("viewer")) => {
    if (on && !composer.readOnly) {
      // Invalidates unfinished media work even if write access is restored before it resolves.
      // 即使在媒体处理完之前重新获得写权限，也不能自动发出失权时的录音或附件。
      composer.epoch++;
      composer.voice?.cancel();
    }
    composer.readOnly = on;
    input.disabled = on;
    input.setAttribute("placeholder", on ? reason : writing);
    for (const control of [attach, audio]) if (control) control.disabled = on;
    row.className = on ? "row readonly" : "row";
    refresh();
  };

  let menu = [], choice = 0, dismissed = null, ime = false;
  hints.id = "composer-hints";
  hints.setAttribute("role", "listbox");
  input.setAttribute("aria-controls", hints.id);
  input.setAttribute("aria-autocomplete", "list");
  const selectHint = index => {
    choice = (index + menu.length) % menu.length;
    for (const [i, option] of Array.from(hints.children).entries()) option.setAttribute("aria-selected", String(i === choice));
    const active = hints.children[choice];
    input.setAttribute("aria-activedescendant", active.id);
    active.scrollIntoView?.({ block: "nearest" });
  };
  const pick = item => {
    if (!writable() || !menu.includes(item) || ime) return;
    const [name, , action] = item;
    if (action && !composer.canAssign()) return;
    input.value = action ? input.value.replace(/\/\w*$/, "").trimEnd() : name + " ";
    dismissed = null;
    refresh();
    if (action) composer.assign(action, input);
    else input.focus({ preventScroll: true });
  };
  const suggest = () => {
    const value = input.value.toLowerCase();
    const token = /(?:^|\s)(\/[a-z]*)$/.exec(value)?.[1];
    const canShow = Boolean(token) && !ime && value !== dismissed && !composer.readOnly && !mediaBusy();
    const local = canShow && composer.canAssign() ? [
      ["/single", "指定助手", "single"], ["/swarm", "Swarm 并行协作", "swarm"],
    ].filter(([name]) => name.startsWith(token)) : [];
    const commands = canShow && value === token ? commandHints(value).filter(([name]) =>
      canDecide() || !["/approve", "/deny"].includes(name)) : [];
    menu = [...local, ...commands];
    hints.hidden = !menu.length;
    hints.replaceChildren(...menu.map((item, index) => h("button", {
      type: "button", class: "hint", role: "option", id: "hint-" + index, tabindex: "-1",
      onmousedown: event => event.preventDefault(), onclick: () => pick(item),
    }, h("b", { text: item[0] }), h("span", { text: item[1] }))));
    if (menu.length) selectHint(0);
    else input.removeAttribute?.("aria-activedescendant");
  };
  const refresh = () => {
    input.style.height = "auto";
    // A box that is not on the page yet measures as 0: leave it to CSS until it is. The border is
    // outside scrollHeight, and without it the box would scroll by those few pixels.
    // 还不在页面上的盒子，测量出来是 0：在它出现之前，交给 CSS。边框在 scrollHeight 之外，没有它，
    // 这个盒子会多滚出那么几个像素。
    if (input.isConnected) {
      const border = input.offsetHeight - input.clientHeight;
      input.style.height = `${Math.min(input.scrollHeight + border, 168)}px`;
    }
    const ready = input.value.trim() !== "" || files.length > 0;
    const blocked = composer.readOnly || Boolean(current() && (ui.memoryHeld || ui.checkingAccess));
    send.disabled = blocked || !ready || mediaBusy();
    if (attach) attach.disabled = blocked;
    send.hidden = !ready && Boolean(mic || audio);
    if (mic) { mic.hidden = ready; mic.disabled = blocked || mediaBusy(); }
    if (audio) { audio.hidden = ready; audio.disabled = blocked || mediaBusy(); }
    for (const button of assignments.element.children) button.disabled = blocked || mediaBusy();
    if (current()) {
      ui.memory?.setEligible(!composer.readOnly && !mediaBusy() && !files.length && !chatCommand(input.value));
      ui.welcome?.setAvailable(assignments.available(), blocked, mediaBusy());
      if (ui.intents) ui.intents.hidden = !ui.empty || composer.readOnly || Boolean(composer.voice);
    }
    suggest();
  };
  composer.refresh = refresh;
  input.addEventListener("input", () => { if (current()) { dismissed = null; refresh(); } });
  input.addEventListener("compositionstart", () => { ime = true; suggest(); });
  input.addEventListener("compositionend", () => { ime = false; if (current()) suggest(); });
  input.addEventListener("keydown", event => {
    if (!writable() || ime || event.defaultPrevented || composing(event)) return;
    if (menu.length && !event.shiftKey && !event.altKey && !event.ctrlKey && !event.metaKey) {
      if (event.key === "Escape") {
        event.preventDefault();
        dismissed = input.value.toLowerCase();
        suggest();
        return;
      }
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        selectHint(choice + (event.key === "ArrowDown" ? 1 : -1));
        return;
      }
      if (event.key === "Enter") {
        event.preventDefault();
        if (!event.repeat) pick(menu[choice]);
        return;
      }
    }
    if (event.key === "Enter" && !event.shiftKey && !event.altKey &&
        (!matchMedia("(pointer: coarse)").matches || event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      if (!event.repeat) submit();
    }
  });
  input.addEventListener("focus", () => setTimeout(() => current() && nearBottom() && scrollToBottom(false), 300));
  input.addEventListener("paste", (event) => {
    const pasted = [...(event.clipboardData?.files ?? [])].filter((f) => f.type.startsWith("image/"));
    if (writable() && pasted.length && features.images) {
      event.preventDefault();
      addFiles(pasted);
    }
  });
  picker.addEventListener("change", () => {
    if (writable()) addFiles([...picker.files]);
    picker.value = "";
  });
  voicePicker.addEventListener("change", async () => {
    const epoch = composer.epoch;
    const file = voicePicker.files[0];
    voicePicker.value = "";
    if (!file || !writable() || mediaBusy()) return;
    if (file.size > features.max_voice_bytes) return toast(t("voiceLarge"), { error: true });
    composer.pendingAudio += 1;
    refresh();
    let seconds;
    try { seconds = await audioDuration(file); }
    finally { composer.pendingAudio = Math.max(0, composer.pendingAudio - 1); if (current()) refresh(); }
    if (!writable() || epoch !== composer.epoch) return;
    const entry = store.addPending({ clientId: newClientId(), text: "", voice: { blob: file, name: file.name, seconds }, at: nowSeconds() });
    renderLog();
    scrollToBottom(false);
    await deliver(entry);
  });
  const dragover = (event) => {
    if (current() && event.dataTransfer?.types?.includes("Files")) event.preventDefault();
  };
  const drop = (event) => {
    if (!current()) return;
    const dropped = [...(event.dataTransfer?.files ?? [])].filter((f) => f.type.startsWith("image/"));
    if (dropped.length && features.images) {
      event.preventDefault();
      addFiles(dropped);
    }
  };
  root.addEventListener("dragover", dragover);
  root.addEventListener("drop", drop);
  composer.hasDraft = () => Boolean(input.value.trim() || files.length || assignments.hasDraft() || mediaBusy() ||
    (current() && (ui.memory?.hasDraft() || ui.memory?.isWriting())));
  const beforeUnload = event => {
    if (!current()) return;
    if (composer.hasDraft() || store.pending.some(entry => entry.unknown)) {
      event.preventDefault();
      event.returnValue = "";
    }
  };
  window.addEventListener("beforeunload", beforeUnload);
  composer.destroy = () => {
    composer.disposed = true;
    assignments.destroy();
    composer.voice?.cancel();
    composer.voice = null;
    composer.voiceStarting = false;
    composer.pendingImages = 0;
    composer.pendingAudio = 0;
    root.removeEventListener("dragover", dragover);
    root.removeEventListener("drop", drop);
    window.removeEventListener("beforeunload", beforeUnload);
    releasePreviews(files);
    files.length = 0;
    input.value = ""; picker.value = ""; voicePicker.value = "";
    menu = [];
    hints.replaceChildren();
    chips.replaceChildren();
  };
  refresh();
  return composer;
}

async function addFiles(list) {
  const view = ui;
  if (!view || view.memoryHeld || view.checkingAccess) return;
  const composer = view.composer, features = session.features;
  if (composer.disposed || composer.readOnly || !features.images) return;
  const epoch = composer.epoch;
  const room = features.max_images - composer.files.length - composer.pendingImages;
  if (list.length > room) toast(sendText("imageLimit").replace("{n}", features.max_images), { error: true });
  const selected = list.slice(0, Math.max(room, 0));
  // Reserve the capacity before decoding: a second paste/drop may arrive while the first
  // batch is still being resized. Sending waits for that same reserved batch to finish.
  // 在解码之前先预留容量：第二次粘贴或拖入，可能在第一批还在缩放的时候就来了。发送会等待同一批预留
  // 好的内容完成。
  let remaining = selected.length;
  composer.pendingImages += remaining;
  composer.refresh();
  try {
    for (const original of selected) {
      const file = await shrinkImage(original, { maxBytes: features.max_image_bytes });
      if (ui !== view || composer.disposed || composer.readOnly || epoch !== composer.epoch) return;
      composer.pendingImages -= 1; remaining -= 1;
      composer.files.push(file);
    }
  } catch {
    if (ui === view) toast(sendText("imageFailed"), { error: true });
  } finally {
    composer.pendingImages = Math.max(0, composer.pendingImages - remaining);
    if (ui === view && !composer.disposed) { renderChips(); composer.refresh(); }
  }
}

function renderChips() {
  const { chips, files } = ui.composer;
  chips.hidden = files.length === 0;
  chips.replaceChildren(
    ...files.map((file) =>
      h(
        "span",
        { class: "chip" },
        h("img", { src: previewUrl(file), alt: sendText("image") }),
        h("button", { type: "button", class: "chip-remove", "aria-label": sendText("removeImage"), onclick: () => {
          if (!ui || ui.composer.files !== files || !files.includes(file)) return;
          files.splice(files.indexOf(file), 1);
          releasePreviews([file]);
          renderChips();
          ui.composer.refresh();
        } }, icon("close")),
      ),
    ),
  );
}

function clearComposer() {
  const composer = ui.composer;
  composer.input.value = "";
  composer.files.length = 0;
  renderChips();
  composer.refresh();
}

async function submit() {
  if (!ui || ui.memoryHeld || ui.checkingAccess) return;
  const composer = ui.composer;
  if (composer.disposed || composer.readOnly || composer.pendingImages || composer.pendingAudio || composer.voiceStarting || composer.voice) return;
  const text = composer.input.value.trim();
  const files = composer.files.slice();
  if (!text && files.length === 0) return;
  if (!canDecide() && !files.length && /^\/(?:approve|deny)(?:\s|$)/i.test(text)) return toast("只有项目负责人可以处理请求。", { error: true });
  const shortcut = assignmentShortcut(text);
  if (shortcut) {
    if (!composer.canAssign()) return toast("当前无法交办，请检查空间权限。", { error: true });
    const original = composer.input.value;
    composer.input.value = shortcut.text;
    composer.refresh();
    if (!composer.canAssign()) { composer.input.value = original; composer.refresh(); return; }
    return composer.assign(shortcut.kind, composer.input);
  }
  ui.search?.close(false);
  const memory = !files.length && !chatCommand(text) ? ui.memory : null;
  const memoryVersion = memory?.recallVersion?.();
  const skipMemory = memory?.takeSkip();
  // Keep known dimensions through each pending state. Reserve a frame if
  // the user sends before the image size is known, without waiting for decode.
  // 待发期间沿用原预览。尚未知尺寸的图片先占位，不等待解码或改变阅读位置。
  if (files.length && composer.chips.children.length === files.length) {
    const images = Array.from(composer.chips.children, chip => chip.children[0]);
    pendingPictures.set(files, images.map(image => h("span", {
      class: image.complete && image.naturalWidth && image.naturalHeight ? "picture" : "picture preview-slot",
    }, image)));
  }
  composer.files.length = 0; // the entry owns them now / 现在这些归这个条目所有了
  clearComposer();
  const entry = store.addPending({ clientId: newClientId(), text, files, at: nowSeconds(), skipMemory, memoryVersion });
  renderLog();
  scrollToBottom(false);
  composer.input.focus({ preventScroll: true });
  await deliver(entry);
}

// The retry button disappears during delivery. Keep Enter on a non-actionable
// target until the reader deliberately tabs to a new control.
// 重试时原按钮会消失。让焦点停在不可执行操作的节点上，直到用户主动按 Tab。
async function retryPending(entry, event) {
  const view = ui, button = event?.currentTarget;
  if (!event?.isTrusted || event.detail !== 0) return deliver(entry);
  const key = "p" + entry.clientId;
  if (!view || entry.inFlight || !button.isConnected || rendered.get(key)?.node.querySelector(".retry") !== button) return;
  const { log } = view, epoch = view.composer.epoch, scope = deliveryScope(view);
  const visible = () => !document.hidden && document.hasFocus() && !document.querySelector("dialog[open]") &&
    log.isConnected && log.clientHeight > 0 && !log.closest("[hidden], [inert]");
  if (!scope || document.activeElement !== button || view.memoryHeld || !visible()) return deliver(entry);

  const cancel = () => {
    log.removeEventListener("blur", cancel);
    if (view.cancelRetryFocus === cancel) view.cancelRetryFocus = null;
  };
  view.cancelRetryFocus?.();
  view.cancelRetryFocus = cancel;
  log.addEventListener("blur", cancel);
  try {
    log.focus({ preventScroll: true });
    if (document.activeElement !== log) cancel();
    await deliver(entry);
    if (view.cancelRetryFocus !== cancel || ui !== view || view.log !== log || document.activeElement !== log ||
        view.memoryHeld || view.composer.epoch !== epoch || store.findPending(entry.clientId) !== entry ||
        entry.state === "sending" || !visible() || !nearBottom()) return;
    const current = deliveryScope(view);
    if (!current || Object.keys(scope).some(k => current[k] !== scope[k])) return;
    const tag = rendered.get(key)?.node.querySelector(".meta.error .tag");
    if (!tag || !log.contains(tag)) return;
    const box = tag.getBoundingClientRect(), area = log.getBoundingClientRect();
    if (!box.height || box.top < area.top || box.bottom > area.bottom) return;
    tag.tabIndex = -1;
    tag.focus({ preventScroll: true });
  } finally {
    cancel();
  }
}

async function deliver(entry) {
  const view = ui;
  if (!view || view.memoryHeld || view.checkingAccess || view.composer.readOnly || entry.inFlight || store.findPending(entry.clientId) !== entry) return;
  if (!sentFrom.has(entry)) sentFrom.set(entry, { scope: deliveryScope(view) });
  entry.inFlight = true;
  entry.state = "sending";
  entry.error = null;
  renderLog();
  const form = new FormData();
  form.set("text", entry.text);
  form.set("client_id", entry.clientId);
  if (entry.skipMemory === true) form.set("skip_memory", "1");
  else if (Number.isSafeInteger(entry.memoryVersion) && entry.memoryVersion > 0) form.set("memory_version", String(entry.memoryVersion));
  for (const file of entry.files) form.append("image", file, file.name || "photo.jpg");
  if (entry.voice) {
    form.set("voice", entry.voice.blob, entry.voice.name);
    if (Number.isFinite(entry.voice.seconds)) form.set("voice_seconds", String(entry.voice.seconds));
  }
  try {
    const result = await api("/api/messages", { method: "POST", form });
    if (ui !== view) return;
    releasePreviews(entry.files);
    const fresh = store.settle(entry.clientId, result.turn);
    renderLog();
    if (fresh.length && pinned && !view.paused) scrollToBottom(true);
  } catch (error) {
    if (ui !== view) return;
    // 流已经把它显示成已送达了
    if (!store.findPending(entry.clientId)) return; // the stream already showed it as delivered
    if (error?.name === "AbortError") return;
    if (error.status === 401) return lostAccess(401);
    entry.state = error.status === 422 ? "rejected" : "failed";
    entry.unknown = !error.status || error.status >= 500;
    entry.error = entry.unknown ? sendText("unknown") : error.status === 403 ? sendText("denied")
      : sendLocale() === "zh-CN" && error.message ? error.message : sendText(error.status === 422 ? "rejected" : "unsent");
    const follow = pendingEnd(view);
    renderLog();
    follow?.();
    if (error.status === 403) lostAccess(403);
  } finally {
    entry.inFlight = false;
  }
}

function editPending(p) {
  if (!ui || ui.memoryHeld || ui.checkingAccess || ui.composer.readOnly || p.voice || store.findPending(p.clientId) !== p) return;
  const composer = ui.composer;
  if (composer.disposed || composer.input.value.trim() || composer.files.length || composer.pendingImages || composer.pendingAudio || composer.voiceStarting || composer.voice) {
    toast(sendText("blocked"));
    return;
  }
  if (p.files.length > session.features.max_images) {
    toast(sendText("tooMany"), { error: true });
    return;
  }
  composer.input.value = p.text;
  composer.files.push(...p.files);
  pendingPictures.delete(p.files);
  ui.memory?.restoreSkip(p.skipMemory);
  store.dropPending(p.clientId);
  renderChips();
  composer.refresh();
  renderLog();
  composer.input.focus();
}

function discardPending(p, opener) {
  const view = ui;
  const current = () => view && ui === view && !p.inFlight && store.findPending(p.clientId) === p;
  if (!current() || view.discardDialog || !opener?.isConnected) return;
  const lang = sendLocale(), t = key => sendText(key,lang);
  const cancel = h("button", {type:"button", class:"decline", text:t("cancel"), autofocus:true});
  const remove = h("button", {type:"button", class:"danger", text:t("remove")});
  const dialog = h("dialog", {class:"pending-discard", lang, "aria-labelledby":"discard-title", "aria-describedby":"discard-detail"},
    h("h2", {id:"discard-title", text:t("discard")}), h("p", {id:"discard-detail", text:t("consequence")}),
    h("div", {class:"discard-actions"}, cancel, remove));
  let discarded = false;
  cancel.addEventListener("click", () => dialog.close());
  remove.addEventListener("click", () => {
    // The live stream can settle a pending item while the dialog is open.
    // 对话流可能在确认期间已送达。只移除仍属于本页的那份草稿。
    if (dialog.open && current()) {
      discarded = true;
      store.dropPending(p.clientId);
      releasePreviews(p.files);
      renderLog();
    }
    dialog.close();
  });
  dialog.addEventListener("close", () => {
    dialog.remove();
    if (ui !== view || view.discardDialog !== dialog) return;
    view.discardDialog = null;
    view.discardEntry = null;
    const trigger = opener.isConnected ? opener : rendered.get("p" + p.clientId)?.node.querySelector(".pending-remove");
    const target = !discarded && current() && trigger ? trigger : view.log;
    target.focus({preventScroll:true});
  });
  view.discardDialog = dialog;
  view.discardEntry = p;
  document.body.append(dialog);
  dialog.showModal();
  cancel.focus({preventScroll:true});
}

// ---- voice ----------------------------------------------------------------------------------
async function startVoice() {
  const view = ui;
  if (!view || view.memoryHeld || view.checkingAccess) return;
  const composer = view.composer;
  if (composer.disposed || composer.readOnly || composer.voice || composer.voiceStarting || composer.pendingImages) return;
  const epoch = composer.epoch;
  const active = () => ui === view && !composer.disposed && !composer.readOnly && composer.epoch === epoch;
  const startedFromMic = document.activeElement === composer.mic;
  composer.voiceStarting = true;
  composer.refresh();
  const limit = session.features.voice_seconds;
  const clock = h("span", { class: "rec-clock", text: "0:00" });
  let cancelled = false;
  let take;
  try {
    take = await record({ maxSeconds: limit, onTick: (seconds) => { clock.textContent = `${durationLabel(seconds)} / ${durationLabel(limit)}`; } });
  } catch (error) {
    if (!active()) return;
    const denied = error?.name === "NotAllowedError";
    toast(sendText(denied ? "micDenied" : "micFailed"), { error: true });
    return;
  } finally {
    composer.voiceStarting = false;
    if (ui === view && !composer.disposed) composer.refresh();
  }
  if (!active()) {
    take.cancel();
    // Permission may finish after sign-out; consume a late recorder failure after release.
    // 权限可能在登出之后才完成；释放之后，把迟到的录音失败消耗掉。
    void take.done.catch(() => {});
    return;
  }
  composer.voice = take;
  composer.refresh();
  // Disabling the microphone while permission is pending can move focus to body.
  // Do not steal it back if the person moved on to another control in the meantime.
  // 在权限请求还没结束时禁用麦克风，可能让焦点跑到 body 上。如果这期间这个人已经转到了别的控件，就
  // 不要把焦点抢回来。
  const restoreRecordingFocus = document.activeElement === composer.input || (startedFromMic && (!document.activeElement || document.activeElement === document.body || document.activeElement === composer.mic));
  composer.row.hidden = true;
  composer.recording.hidden = false;
  const cancelRecording = iconButton("close", sendText("cancelRecording"), () => { cancelled = true; take.cancel(); }, "discard");
  const sendRecording = iconButton("send", sendText("recording"), () => take.stop(), "send primary");
  composer.recording.replaceChildren(
    cancelRecording,
    h("span", { class: "rec-dot", "aria-hidden": "true" }),
    clock,
    sendRecording,
  );
  if (restoreRecordingFocus) cancelRecording.focus({ preventScroll: true });
  try {
    const result = await take.done;
    if (cancelled || !result || !active()) return;
    const entry = store.addPending({ clientId: newClientId(), text: "", voice: result, at: nowSeconds() });
    renderLog();
    scrollToBottom(false);
    await deliver(entry);
  } catch {
    if (active()) toast(sendText("recordingFailed"), { error: true });
  } finally {
    const restore = document.activeElement === cancelRecording || document.activeElement === sendRecording;
    if (composer.voice === take) composer.voice = null;
    composer.recording.hidden = true;
    composer.row.hidden = false;
    if (ui === view && !composer.disposed) {
      composer.refresh();
      if (restore && active()) (composer.mic?.hidden === false ? composer.mic : composer.input).focus({ preventScroll: true });
    }
  }
}

// ---- settings -------------------------------------------------------------------------------
async function openSettings() {
  const view = ui;
  if (!view) return;
  const status = h("div", { class: "settings-summary", text: "正在检查连接…" });
  const activity = h("ol", { class: "activity-list", "aria-live": "polite" });
  const connection = h("p", { class: "about", text: connectionLabel(session.connection) });
  const refreshStatus = async () => {
    if (ui !== view || !dialog.open) return;
    try {
      const data = await api("/api/status");
      if (ui !== view || !dialog.open) return;
      const money = value => new Intl.NumberFormat("zh-CN", { style: "currency", currency: "USD", maximumFractionDigits: 3 }).format(value);
      status.replaceChildren(h("p", { class: "about", text: data.working ? "助理正在处理你的请求。" : "已连接，随时可以继续。" }));
      if (Number.isFinite(data.spent_today)) status.append(h("p", { class: "about", text: `今日已用 ${money(data.spent_today)}${Number.isFinite(data.daily_limit) ? ` / 每日额度 ${money(data.daily_limit)}` : ""}` }));
      if (data.pending_approvals > 0) status.append(h("p", { class: "about", text: `${data.pending_approvals} 项操作等待你确认` }));
      connection.textContent = [connectionLabel(data.connection), data.connection?.address].filter(Boolean).join(" · ");
      const items = data.activity?.items ?? [];
      activity.replaceChildren(...(items.length ? items.map((item) => h("li", {},
        h("strong", { text: item.title }),
        h("p", { class: "about", text: activityLabel(item) }),
      )) : [h("li", { class: "about", text: "还没有最近的任务。" })]));
    } catch (error) {
      if (ui === view && dialog.open && error?.name !== "AbortError") status.textContent = error.message;
    }
  };
  const choice = h("div", { class: "segments", role: "group", "aria-label": "外观" });
  let selectedTheme = theme();
  const themeButtons = new Map();
  const paint = () => {
    for (const [value, button] of themeButtons) {
      button.className = selectedTheme === value ? "on" : "";
      button.setAttribute("aria-pressed", String(selectedTheme === value));
    }
    // The thumb under the selected word glides to it (see .segments in style.css).
    // 选中的那个词下面的滑块，会滑向它（见 style.css 里的 .segments）。
    choice.style.setProperty?.("--i", String(THEMES.indexOf(selectedTheme)));
    choice.style.setProperty?.("--n", String(THEMES.length));
  };
  for (const value of THEMES) {
    const button = h("button", { type: "button", text: { auto: "跟随系统", light: "浅色", dark: "深色" }[value], onclick: () => {
      if (ui !== view || !dialog.open) return;
      selectedTheme = value;
      try { localStorage.setItem("pa-theme", value); } catch { /* The page still uses the selected theme. / 页面仍然使用所选的主题。 */ }
      applyTheme(value); paint();
    } });
    themeButtons.set(value, button); choice.append(button);
  }
  paint();
  const hints = [];
  if (!canRecord() && session.features.voice) hints.push("当前浏览器可以发送语音文件。使用加密连接后，也可以直接录音。");
  const ios = /iPhone|iPad/.test(navigator.userAgent);
  const installed = matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  if (ios && !installed) hints.push("在分享菜单中选择「添加到主屏幕」，可像 App 一样打开。首次从主屏幕进入时，需要重新配对。");
  const grabber = h("div", { class: "sheet-grabber", "aria-hidden": "true" });
  const logout = async () => {
    if (ui !== view || !dialog.open) return;
    if ((view.composer.hasDraft() || store.pending.length) &&
        !window.confirm("退出会清除本页草稿和未确认的消息。已发送的请求仍可能完成，确定退出？")) return;
    const path = scopedURL("/api/logout");
    dialog.close();
    signedOut();
    const landing = root.firstElementChild;
    try {
      await api(path, { method: "POST" });
    } catch (error) {
      if (error.status !== 401 && error.name !== "AbortError" && !ui && !starting && root.firstElementChild === landing) {
        showPairing("本页内容已清空，但退出尚未确认。请恢复网络后再次退出。");
      }
    }
  };
  const head = h("header", {}, h("h2", { text: "偏好与设置" }), iconButton("close", "关闭", () => dismissSheet(dialog), "close"));
  // Each topic is a titled group: one rounded surface, a hairline between its rows.
  // 每个主题是一个带标题的分组：一个圆角的面，行与行之间一条细线。
  const section = (title, ...rows) => h("section", {}, h("h3", { text: title }), h("div", { class: "group" }, ...rows));
  const dialog = h(
    "dialog",
    { class: "sheet", "aria-label": "偏好与设置" },
    grabber,
    head,
    h(
      "div",
      { class: "sheet-body" },
      section("外观", choice),
      section("最近的任务", activity, h("button", { type: "button", text: "刷新进展", onclick: refreshStatus })),
      section("当前状态", status, connection, !view.composer.readOnly && h("button", {
        type: "button", text: "填入 /status", onclick: () => {
          if (ui !== view || !dialog.open || view.composer.readOnly) return;
          dialog.close();
          if (view.composer.input.value.trim() || view.composer.files.length) toast("请先处理当前草稿，再输入 /status。");
          else setAssistantPrompt("/status");
        },
      })),
      section(
        "当前设备",
        h("p", { class: "about", text: session.label || "此浏览器" }),
        h("a", { href: scopedURL("/workspace?tab=devices"), class: "settings-link", text: "管理我的设备与账号" }),
        h("button", { type: "button", class: "danger", text: "退出当前设备", onclick: logout }),
      ),
      hints.length ? section("使用提示", hints.map((hint) => h("p", { class: "about", text: hint }))) : null,
    ),
  );
  dialog.addEventListener("close", () => dialog.remove());
  presentSheet(dialog, { document, handles: [grabber, head] });
  await refreshStatus();
}

// ---- the phone's keyboard, the badge, coming back from the background ---------------------------
// ---- 手机的键盘、角标、从后台回来 ----
function watchViewport() {
  const viewport = window.visualViewport;
  if (!viewport) return;
  const view = ui;
  const fit = () => {
    if (ui !== view) return;
    // Pinch zoom changes the visual viewport too; preserve the person's reading position.
    // 双指缩放也会改变可视视口；要保住这个人的阅读位置。
    const keyboard = (viewport.scale ?? 1) === 1 && window.innerHeight - viewport.height > 120;
    root.style.height = keyboard ? `${viewport.height}px` : "";
    root.style.transform = keyboard ? `translateY(${viewport.offsetTop}px)` : "";
    if (keyboard && ui && pinned) scrollToBottom(false);
  };
  viewport.addEventListener("resize", fit);
  viewport.addEventListener("scroll", fit);
  fit();
  return () => {
    viewport.removeEventListener("resize", fit);
    viewport.removeEventListener("scroll", fit);
    root.style.height = "";
    root.style.transform = "";
  };
}

function setBadge(count) {
  if (!session?.agent || ui?.checkingAccess) count = 0;
  document.title = session?.agent && !ui?.checkingAccess ? pageTitle(session.agent, count) : "栖序";
  try {
    const change = count ? navigator.setAppBadge?.(count) : navigator.clearAppBadge?.();
    change?.catch?.(() => {});
  } catch {
    // a badge is a courtesy
    // 角标只是一种体贴
  }
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) holdChatMemory(ui);
  if (document.hidden || !live) return;
  unread = 0;
  setBadge(0);
  // 睡过去的手机，可能把流留成了半开的状态
  live.reconnect(); // a phone that slept may have left the stream half open
  void ui?.cards?.refresh();
});
window.addEventListener("offline", () => holdChatMemory(ui));
window.addEventListener("focus", () => {
  const view = ui;
  if (!view || document.hidden || live?.state !== "open" || view.memoryHeld || view.checkingAccess) return;
  if (view.memory) return void view.memory.load();
  if (view.pendingMemory) {
    view.pendingMemory.clear();
    view.pendingMemory = null;
    void loadChatMemory(view);
  }
});
window.addEventListener("online", () => { live?.reconnect(); void ui?.cards?.refresh(); });
window.addEventListener("pagehide", () => {
  if (!ui) return;
  suspendContext(ui);
  live?.stop();
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted && ui) { void recheckAccess(); void ui.cards?.refresh(); }
});

window.addEventListener("hashchange", () => { if (hasPairingFragment()) void start(); });
main();
