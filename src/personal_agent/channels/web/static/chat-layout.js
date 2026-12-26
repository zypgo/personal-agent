// How the chat and the task board share the page.
//
//   wide    the board is docked beside the chat, and a button in the header folds it away
//   narrow  the board is the second of two tabs under the header: 对话 | 任务
//
// "Wide" is about the room the chat itself has, not the screen: the same window is wide with the
// navigation folded and narrow with it open. Only the person's own choice to open or fold the
// board is remembered; which tab they are on is not.
//
// 对话和任务面板怎样分享页面。
//
//   宽   面板停靠在对话旁边，标题栏上的按钮可以把它收起来
//   窄   面板是标题栏下两个标签里的第二个：对话 | 任务
//
// 「宽」说的是对话自己有多少地方，不是屏幕多大：同一个窗口，导航收起时算宽，展开时算窄。
// 只记住人自己对面板的展开或收起，不记住停在哪个标签。

import { createProductIcon } from "./product-shell.js";

/**
 * The chat must be at least this wide (px) for the board to sit beside it.
 *
 * 聊天至少要有这么宽（px），看板才能放在它旁边。
 */
export const DOCK_MIN_PX = 960;
const STORE_KEY = "pa-tasks-panel";

/**
 * @param {object} options
 * @param {Document} [options.document]
 * @param {HTMLElement} options.main    the chat's column: header, notices, the conversation
 * @param {HTMLElement} options.chat    the part of `main` the tabs switch away from (log + composer)
 * @param {HTMLElement} options.board   what the board shows
 * @param {string} [options.href]       where the full task page is
 */
export function createChatLayout({ document: doc = globalThis.document, main, chat, board, href = "", onRefresh = () => {} }) {
  const view = doc.defaultView || globalThis;
  const make = (tag, className = "", text = "") => {
    const element = doc.createElement(tag);
    if (className) element.className = className;
    if (text) element.textContent = text;
    return element;
  };
  const remembered = () => { try { return view.localStorage?.getItem(STORE_KEY) || ""; } catch { return ""; } };
  const remember = value => { try { view.localStorage?.setItem(STORE_KEY, value); } catch { /* the board still works without storage / 没有存储，看板照样能用 */ } };

  let mode = "tabs", tab = "chat", stored = remembered(), borrowed = false, alive = true;
  let content = { needs: 0, active: 0, tasks: 0 };

  main.id ||= "chat-main";
  chat.id ||= "chat-view";
  const element = make("div", "chat");

  // ---- the board's own frame (docked: a column; narrow: the whole area under the header) --------
  // ---- 看板自己的外框（停靠时：一列；窄屏时：页头下面的整个区域） ----
  const panel = make("aside", "tasks-panel");
  panel.id = "tasks-panel";
  panel.setAttribute("aria-labelledby", "tasks-panel-title");
  const title = make("h2", "", "任务");
  title.id = "tasks-panel-title";
  const fold = make("button", "icon-button tasks-fold");
  fold.type = "button"; fold.title = "收起任务面板"; fold.setAttribute("aria-label", "收起任务面板");
  fold.append(createProductIcon(doc, "close"));
  const reread = make("button", "icon-button tasks-reread");
  reread.type = "button"; reread.title = "刷新任务"; reread.setAttribute("aria-label", "刷新任务");
  reread.append(createProductIcon(doc, "refresh"));
  reread.addEventListener("click", () => onRefresh());
  const head = make("div", "tasks-panel-head"), tools = make("div", "tasks-panel-tools");
  tools.append(reread, fold);
  head.append(title, tools);
  const body = make("div", "tasks-panel-body");
  body.append(board);
  // The way to the full page is the last thing in the list, not a bar that takes room from it.
  // 通往完整页面的入口是列表里的最后一项，而不是一条从列表里占地方的栏。
  if (href) {
    const more = make("a", "tasks-panel-link", "打开完整的任务页");
    more.href = href;
    const foot = make("div", "tasks-panel-foot");
    foot.append(more);
    body.append(foot);
  }
  panel.append(head, body);
  element.append(main, panel);

  // ---- the header's part: a button when docked, tabs when narrow ------------------------------
  // ---- 页头的部分：停靠时是一个按钮，窄屏时是标签页 ----
  const toggle = make("button", "tasks-toggle");
  toggle.type = "button";
  toggle.setAttribute("aria-controls", panel.id);
  const toggleLabel = make("span", "tasks-toggle-label", "任务"), toggleBadge = make("span", "tasks-badge");
  toggleBadge.setAttribute("aria-hidden", "true");
  toggle.append(createProductIcon(doc, "tasks"), toggleLabel, toggleBadge);

  const tabs = make("div", "chat-tabs");
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "对话和任务");
  const tabButtons = {};
  for (const [key, label, controls] of [["chat", "对话", chat.id], ["tasks", "任务", panel.id]]) {
    const button = make("button", "chat-tab");
    button.type = "button"; button.id = `chat-tab-${key}`; button.dataset.view = key;
    button.setAttribute("role", "tab"); button.setAttribute("aria-controls", controls);
    button.append(make("span", "chat-tab-label", label));
    // Only the board's tab counts anything.
    // 只有看板的标签页会计数。
    let badge = null;
    if (key === "tasks") {
      badge = make("span", "tasks-badge");
      badge.setAttribute("aria-hidden", "true");
      button.append(badge);
    }
    button.addEventListener("click", () => show(key));
    tabButtons[key] = { button, badge };
    tabs.append(button);
  }
  tabs.addEventListener("keydown", event => {
    const order = ["chat", "tasks"], at = order.indexOf(tab);
    const next = { ArrowRight: order[(at + 1) % 2], ArrowLeft: order[(at + 1) % 2], Home: "chat", End: "tasks" }[event.key];
    if (!next || event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
    event.preventDefault();
    show(next);
    tabButtons[next].button.focus();
  });

  const has = () => content.needs + content.tasks > 0;
  const opened = () => mode === "docked" && has() && (borrowed || stored !== "closed");
  const label = () => {
    const parts = [];
    if (content.needs) parts.push(`${content.needs} 件等你处理`);
    if (content.active) parts.push(`${content.active} 件进行中`);
    return parts.length ? `任务，${parts.join("，")}` : "任务";
  };

  function render() {
    if (!alive) return;
    const exists = has(), shown = mode === "docked" ? opened() : exists && tab === "tasks";
    if (!exists && tab === "tasks") tab = "chat";
    element.dataset.layout = mode;
    element.dataset.has = String(exists);
    element.dataset.tasks = opened() ? "open" : "closed";
    element.dataset.view = tab;
    // What is out of sight is also out of reach: no focus, no reading, no taps.
    // 看不见的东西，也够不着：不能聚焦、不能读、不能点。
    panel.inert = !shown;
    chat.inert = mode === "tabs" && exists && tab === "tasks";
    if (mode === "tabs" && exists) {
      panel.setAttribute("role", "tabpanel"); panel.setAttribute("aria-labelledby", tabButtons.tasks.button.id);
      chat.setAttribute("role", "tabpanel"); chat.setAttribute("aria-labelledby", tabButtons.chat.button.id);
    } else {
      panel.removeAttribute("role"); panel.setAttribute("aria-labelledby", title.id);
      chat.removeAttribute("role"); chat.removeAttribute("aria-labelledby");
    }
    toggle.hidden = mode !== "docked" || !exists;
    toggle.setAttribute("aria-expanded", String(opened()));
    toggle.setAttribute("aria-label", label());
    tabs.hidden = mode !== "tabs" || !exists;
    // The badge counts what is going. What waits for the person already has the header's capsule.
    // 角标数的是正在进行的。等着这个人处理的，页头的胶囊已经说了。
    const badge = content.active ? String(content.active) : "";
    for (const target of [toggleBadge, tabButtons.tasks.badge]) {
      target.textContent = badge; target.hidden = !badge;
    }
    tabButtons.tasks.button.setAttribute("aria-label", label());
    for (const [key, { button }] of Object.entries(tabButtons)) {
      button.setAttribute("aria-selected", String(key === tab));
      button.tabIndex = key === tab ? 0 : -1;
    }
    fold.hidden = mode !== "docked";
  }

  function setOpen(value, { keep = true } = {}) {
    if (keep) { stored = value ? "open" : "closed"; borrowed = false; remember(stored); } else borrowed = value;
    const inside = panel.contains(doc.activeElement);
    render();
    if (!value && inside) toggle.focus?.();
  }

  /**
   * Bring one of the two into view. Docked, "tasks" opens the board for now without deciding for the person.
   *
   * 把两者之一带到视野里。停靠时，“tasks” 会暂时打开看板，而不替这个人做决定。
   */
  function show(next) {
    if (!alive || !["chat", "tasks"].includes(next)) return;
    if (mode === "docked") {
      if (next === "tasks" && !opened() && has()) setOpen(true, { keep: false });
      return;
    }
    if (!has() && next === "tasks") return;
    tab = next;
    render();
  }

  /** What the board has to show, as the cards report it.  看板要显示什么，由各张卡片报告。 */
  function update(next = {}) {
    content = { needs: Number(next.needs) || 0, active: Number(next.active) || 0, tasks: Number(next.tasks) || 0 };
    render();
  }

  /**
   * Called with the width the chat has now; picks wide or narrow.
   *
   * 用聊天现在的宽度调用；选择宽或窄的布局。
   */
  function resize(width) {
    if (!alive || !Number.isFinite(width) || width <= 0) return;
    const next = width >= DOCK_MIN_PX ? "docked" : "tabs";
    if (next === mode && element.dataset.layout) return;
    mode = next;
    // Whatever was borrowed for a moment, or a tab, does not carry across the two layouts.
    // 暂时借用的东西、或者一个标签页，不会带到另一种布局里去。
    borrowed = false;
    render();
  }

  toggle.addEventListener("click", () => setOpen(!opened()));
  fold.addEventListener("click", () => setOpen(false));
  let observer = null;
  if (typeof view.ResizeObserver === "function") {
    observer = new view.ResizeObserver(entries => {
      const width = entries[entries.length - 1]?.contentRect?.width;
      if (width) resize(width);
    });
    observer.observe(element);
  }
  render();

  return {
    element, toggle, tabs, panel,
    update, show, resize, setOpen,
    get mode() { return mode; },
    get view() { return tab; },
    get open() { return opened(); },
    destroy() { alive = false; observer?.disconnect(); },
  };
}

// Only authored messages already delivered to this space can leave the log as a title.
// Commands, machine-looking strings and unknown metadata stay out of navigation.
// 只有本空间已经送达、明确由本人撰写的文字才可做标题。指令、疑似凭据和未知元数据不进导航。
const AUTHOR_FIELDS = new Set(["principal_id", "client_request_id", "membership_version", "principal_version"]);
const PRIVATE_TERMS = /密[钥碼码]|口令|验证码|私钥|配对|令牌|凭据|授权码|邀请码|证件号|身份证|手机号|银行卡|密码|token|pass(?:code|word)|secret|bearer|cookie|credential|api[\s_-]*key|授权链接|恢复码|恢復碼|備援碼|recovery\s+code|(?:^|\s)pin\b/i;

export function recentQuestions(store, principalId) {
  const items = [];
  if (!principalId || store.principalId !== principalId) return items;
  for (let i = store.order.length - 1; i >= 0 && items.length < 5; i--) {
    const turn = store.turns.get(store.order[i]);
    if (turn?.direction !== "in" || turn.channel !== "web" || turn.kind !== "message" ||
        turn.hidden || turn.private || turn.forwarded || turn.attachments?.length ||
        turn.meta?.principal_id !== principalId || turn.approvals?.length ||
        Object.keys(turn.meta).some(key => !AUTHOR_FIELDS.has(key))) continue;
    const text = turn.text;
    if (typeof text !== "string" || !text.trim() || text.length > 256 ||
        !/^[\p{L}\p{M}\p{N}\p{Zs}，、。！？；“”‘’《》（）,.!?()-]+$/u.test(text)) continue;
    const normalized = text.normalize("NFKC");
    if (PRIVATE_TERMS.test(normalized) || /[a-z\d-]{16,}|(?:\d[ -]*){5,}|\b[a-z\d-]+\.[a-z]{2,}\b/i.test(normalized)) continue;
    const chars = Array.from(text.trim().replace(/\s+/g, " "));
    items.push({ id: turn.id, label: chars.slice(0, 30).join("") + (chars.length > 30 ? "…" : "") });
  }
  return items;
}

// Keep text offsets so a hit in a long reply can scroll to its line, even across emphasis.
// 记录正文偏移，长回复能直接定位到匹配行，词语跨过加粗标记也可查找。
function indexBody(root) {
  let text = "";
  const pieces = [];
  function visit(node) {
    if (node.nodeType === 3) {
      const value = node.textContent.toLowerCase();
      if (value) pieces.push({ node, start: text.length, end: text.length + value.length });
      text += value;
      return;
    }
    if (node.hidden || ["BUTTON", "INPUT", "TEXTAREA", "SELECT"].includes(node.tagName) ||
        node.getAttribute("aria-hidden") === "true" || /\b(?:code-bar|cut|approval|artifact)\b/.test(node.className)) return;
    for (const child of node.childNodes) visit(child);
    if (/^(?:BR|P|LI|TR|PRE|TD|TH|H[1-6])$/.test(node.tagName)) text += "\n";
  }
  visit(root);
  return { text, pieces };
}

function matchRange(doc, hit, length) {
  if (!hit || !doc.createRange) return null;
  const start = hit.offset, end = start + length;
  const first = hit.pieces.find(piece => piece.end > start);
  const last = hit.pieces.find(piece => piece.end >= end);
  if (!first || !last) return null;
  const range = doc.createRange();
  range.setStart(first.node, Math.min(start - first.start, first.node.textContent.length));
  range.setEnd(last.node, Math.min(end - last.start, last.node.textContent.length));
  return range;
}

/**
 * One match per message, newest first. Earlier history is user-paged, not fetched per keystroke.
 * The transient text index belongs to one open search in one authenticated page.
 *
 * 每条消息计一次，最近的在前。由用户翻页，看更早的消息，键入时不联网。
 * 临时文字索引只在这一个已登录页面的本次查找中使用。
 */
export function createConversationSearch({ document: doc, rows, hasMore, loadMore, locate }) {
  const make = (tag, cls) => {
    const node = doc.createElement(tag);
    node.className = cls;
    return node;
  };
  const button = (name, label, action) => {
    const node = make("button", "icon-button");
    node.type = "button";
    node.title = label;
    node.setAttribute("aria-label", label);
    node.append(createProductIcon(doc, name));
    node.addEventListener("click", action);
    return node;
  };
  let live = true, matches = [], current = -1, active = null, opener = null, revision = 0;
  let cache = new WeakMap(), range = null, markedTerm = "";
  const view = doc.defaultView;
  const highlights = view?.CSS?.highlights;
  const element = make("div", "history-search");
  element.id = "history-search";
  element.hidden = true;
  element.setAttribute("role", "search");
  element.setAttribute("aria-label", "查找对话");
  const field = make("input", "history-query");
  field.type = "search";
  field.maxLength = 180;
  field.autocomplete = "off";
  field.spellcheck = false;
  field.placeholder = "查找对话";
  field.setAttribute("aria-label", "查找对话正文");
  const count = make("span", "history-count");
  count.setAttribute("role", "status");
  const previous = button("up", "上一条匹配", () => step(-1));
  const next = button("down", "下一条匹配", () => step(1));
  const dismiss = button("close", "关闭查找", () => close());
  const older = make("button", "history-more");
  older.type = "button";
  older.textContent = "加载更早的对话";
  const metrics = make("div", "history-meta");
  metrics.append(count, older);
  element.append(field, previous, next, dismiss, metrics);

  function mark(hit) {
    const term = field.value.trim().toLowerCase();
    if (active && active === hit?.node && markedTerm === term) return;
    if (active) active.classList.remove("search-match");
    highlights?.delete("conversation-match");
    active = hit?.node || null;
    markedTerm = active ? term : "";
    range = matchRange(doc, hit, term.length);
    if (active) active.classList.add("search-match");
    if (range && highlights && view.Highlight) highlights.set("conversation-match", new view.Highlight(range));
  }

  function paint(jump) {
    const hit = matches[current];
    mark(hit);
    count.textContent = !field.value.trim() ? "已加载的对话" :
      hit ? "第 " + (current + 1) + " 条，共 " + matches.length + " 条" :
        hasMore() ? "已加载的对话中未找到" : "没有匹配的消息";
    older.hidden = !hasMore();
    previous.disabled = next.disabled = matches.length < 2;
    if (jump && hit) locate(hit.node, false, range);
  }

  function update({ select = false, before = null } = {}) {
    if (!live || element.hidden) return;
    const term = field.value.trim().toLowerCase();
    const prior = matches[current]?.id;
    matches = [];
    if (term) {
      for (const { id, node } of rows()) {
        if (!node || node.hidden) continue;
        const body = node.querySelector(".body");
        if (!body) continue;
        if (!cache.has(body)) cache.set(body, indexBody(body));
        const { text, pieces } = cache.get(body);
        const offset = text.indexOf(term);
        if (offset >= 0) matches.push({ id, node, pieces, offset });
      }
    }
    const earlier = before === null ? -1 : matches.findIndex(row => row.id < before);
    const existing = matches.findIndex(row => row.id === prior);
    current = earlier >= 0 ? earlier : !select && existing >= 0 ? existing : 0;
    paint(select || earlier >= 0);
  }

  function step(delta) {
    if (!live || element.hidden || !matches.length) return;
    current = (current + matches.length + delta) % matches.length;
    paint(true);
  }

  function open(origin) {
    if (!live) return;
    opener = origin;
    element.hidden = false;
    update();
    field.focus({ preventScroll: true });
    field.select();
  }

  function close(restore = true) {
    if (element.hidden) return;
    const target = active, location = range;
    mark(null);
    revision++;
    element.hidden = true;
    field.value = "";
    count.textContent = "";
    matches = [];
    cache = new WeakMap();
    if (restore && live) {
      if (target?.isConnected) locate(target, true, location);
      else opener?.focus({ preventScroll: true });
    }
    opener = null;
  }

  field.addEventListener("input", () => { revision++; update({ select: true }); });
  element.addEventListener("keydown", event => {
    if (!live || element.hidden || event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
    if (event.key === "Escape") { event.preventDefault(); close(); }
    else if (event.key === "Enter" && event.target === field) {
      event.preventDefault();
      if (!event.repeat) step(event.shiftKey ? -1 : 1);
    }
  });
  older.addEventListener("click", async () => {
    if (!live || element.hidden || older.disabled || !hasMore()) return;
    const request = revision, before = rows().at(-1)?.id ?? null;
    older.disabled = true;
    older.textContent = "正在加载…";
    try {
      const loaded = await loadMore();
      if (live && !element.hidden && request === revision) {
        if (loaded === false) { count.textContent = "加载失败，请重试"; return; }
        update({ before });
        if (older.hidden && doc.activeElement === older) field.focus({ preventScroll: true });
      }
    } finally {
      older.disabled = false;
      older.textContent = "加载更早的对话";
    }
  });
  return { element, open, close, update, destroy() { live = false; close(false); } };
}
