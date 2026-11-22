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
  fold.append(closeIcon(doc));
  const reread = make("button", "icon-button tasks-reread");
  reread.type = "button"; reread.title = "刷新任务"; reread.setAttribute("aria-label", "刷新任务");
  reread.append(refreshIcon(doc));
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
  toggle.append(taskIcon(doc), toggleLabel, toggleBadge);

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
    if (!next) return;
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

function svg(doc, path) {
  const icon = doc.createElementNS("http://www.w3.org/2000/svg", "svg");
  icon.setAttribute("viewBox", "0 0 24 24"); icon.setAttribute("aria-hidden", "true"); icon.setAttribute("focusable", "false");
  icon.setAttribute("class", "icon");
  const shape = doc.createElementNS("http://www.w3.org/2000/svg", "path");
  shape.setAttribute("d", path);
  icon.append(shape);
  return icon;
}
const closeIcon = doc => svg(doc, "M6 6l12 12M18 6L6 18");
const refreshIcon = doc => svg(doc, "M21 12a9 9 0 1 1-9-9c2.5 0 4.9 1 6.7 2.7L21 8M21 3v5h-5");
const taskIcon = doc => svg(doc, "M9 5h11M9 12h11M9 19h11M3 5l1 1 2-2M3 12l1 1 2-2M3 19l1 1 2-2");
