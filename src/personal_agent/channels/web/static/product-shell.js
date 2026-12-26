// Chat and workspace share navigation. Only layout and appearance survive this page.
// 对话和工作台共用导航，只保留布局与外观偏好。
import { taskLocale } from "./task-model.js";

export const PRODUCT_PAGES = Object.freeze([
  { id: "chat", label: "对话", path: "/", icon: "chat" },
  { id: "tasks", label: "任务", path: "/workspace?tab=tasks", icon: "tasks" },
  { id: "knowledge", label: "知识库", path: "/workspace?tab=knowledge", icon: "knowledge" },
  { id: "agents", label: "助手与连接", path: "/workspace?tab=agents", icon: "agents" },
  { id: "spaces", label: "项目与成员", path: "/workspace?tab=spaces", icon: "spaces" },
  { id: "devices", label: "设备与账号", path: "/workspace?tab=devices", icon: "devices" },
]);

const validPageMarker = value => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);

// Both hosts check the same selected personal space before loading the private UI.
// 对话与工作台都先核对当前个人空间的本人身份。服务端仍会逐次复查权限。
export function canManageMemory(context) {
  const { me, space } = context || {};
  const owner = me?.principal?.id;
  if (typeof owner !== "string" || !owner.trim() || typeof space !== "string" || !space.trim() ||
      me.space_id !== space || me.role !== "owner" || !Array.isArray(me.spaces) ||
      !validPageMarker(me.page_context) || !validPageMarker(me.chat_generation)) return false;
  const matches = me.spaces.filter(item => item?.id === space);
  return matches.length === 1 && matches[0].kind === "personal" && matches[0].owner_id === owner;
}

const APPEARANCE = ["auto", "light", "dark"];

export function applyProductTheme(doc, value) {
  const mode = APPEARANCE.includes(value) ? value : "auto";
  doc.documentElement.dataset.theme = mode;
  for (const meta of doc.querySelectorAll?.('meta[name="theme-color"]') || []) {
    meta.dataset.original ||= meta.content;
    meta.content = mode === "auto" ? meta.dataset.original : mode === "dark" ? "#12141C" : "#FFFFFF";
  }
  for (const item of doc.querySelectorAll?.("[data-product-theme]") || []) {
    item.setAttribute("aria-pressed", String(item.dataset.productTheme === mode));
  }
}

const PATHS = {
  menu: "M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM9 4v16",
  search: "M17.5 10.5a7 7 0 1 1-14 0 7 7 0 1 1 14 0ZM16 16l5 5",
  command: "M9 9V6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3Z",
  send: "M12 20V4M5 11l7-7 7 7",
  clip: "M21 11l-9 9a5.7 5.7 0 0 1-8-8l9-9a3.9 3.9 0 0 1 5.5 5.5l-9.1 9.1a2 2 0 0 1-2.8-2.8L15 6.4",
  mic: "M9 5.5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0ZM5 11a7 7 0 0 0 14 0M12 18v3M9 21h6",
  stop: "M7 5h10q2 0 2 2v10q0 2-2 2H7q-2 0-2-2V7q0-2 2-2Z",
  pause: "M8.5 5v14M15.5 5v14",
  lock: "M8 10V7a4 4 0 0 1 8 0v3M6.5 10h11q1.5 0 1.5 1.5v8q0 1.5-1.5 1.5h-11Q5 21 5 19.5v-8Q5 10 6.5 10ZM12 14v3",
  more: "M5.5 12a.65.65 0 1 1-1.3 0 .65.65 0 1 1 1.3 0ZM12.65 12a.65.65 0 1 1-1.3 0 .65.65 0 1 1 1.3 0ZM19.8 12a.65.65 0 1 1-1.3 0 .65.65 0 1 1 1.3 0Z",
  arrowRight: "M4 12h16M13 5l7 7-7 7",
  arrowDown: "M12 4v16M5 13l7 7 7-7",
  quote: "M4 13h5v6H3v-5q0-7 6-9M15 13h5v6h-6v-5q0-7 6-9",
  edit: "M16 4l4 4M4 16 17 3q1-1 2 0l2 2q1 1 0 2L8 20l-5 1Z",
  history: "M3 5v5h5M3.4 10a9 9 0 1 1 1.3 7M12 7v5l3 2",
  folder: "M3 7V5q0-1 1-1h5l2 3h9q1 0 1 1v10q0 2-2 2H5q-2 0-2-2ZM3 10h18",
  eye: "M2 12Q6 5 12 5t10 7Q18 19 12 19T2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z",
  eyeOff: "M3 3l18 18M6.5 6.5A16 16 0 0 0 2 12q4 7 10 7 3 0 5.5-1.5M10 5.2Q11 5 12 5q6 0 10 7a17 17 0 0 1-2.3 3.3M10 10a3 3 0 0 0 4 4",
  users: "M13 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM2 20q.5-5 7-5t7 5M16 4.5a3.5 3.5 0 0 1 0 7M18 15q3.5 1 4 5",
  file: "M6 3h8l5 5v12q0 1-1 1H6q-1 0-1-1V4q0-1 1-1ZM14 3v6h5",
  filter: "M3 6h18M6 12h12M9 18h6",
  switch: "M7.5 9l4.5-4.5L16.5 9M7.5 15l4.5 4.5 4.5-4.5",
  auto: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 3v18M15 4v16M18 6v12",
  light: "M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M5 19l1.5-1.5M17.5 6.5 19 5",
  dark: "M20.7 14.5A9 9 0 0 1 9.5 3.3a8.8 8.8 0 0 0 11.2 11.2Z",
  enter: "M20 5v9H4M9 9l-5 5 5 5",
  cursor: "M4 4L21 10L14 12L20 18L18 20L12 14L10 21Z",
  muse: "M3.5 10v4M7.75 7v10M12 3v18M16.25 6v12M20.5 10v4",
  grok: "M21 12a9 9 0 1 1-9-9M16 12a4 4 0 1 1-4-4M12 12l7.5-7.5",
  close: "M6 6l12 12M18 6L6 18",
  chat: "M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-6 3V6a2 2 0 0 1 2-2zM7 9h10M7 13h6",
  tasks: "M9 5h11M9 12h11M9 19h11M3 5l1 1 2-2M3 12l1 1 2-2M3 19l1 1 2-2",
  knowledge: "M3 4h4v16H3ZM7 5h4v15H7ZM14 5l3.7-1 4 15-3.7 1ZM3 8h4M7 16h4",
  single: "M13.5 7.5a4 4 0 1 1-8 0 4 4 0 0 1 8 0M2.5 20c.5-4 3-6 7-6 1.5 0 2.7.3 3.7.8M14 18l2.5 2.5L22 14",
  swarm: "M6.5 6h11M6 8l4.5 7.5M18 8l-4.5 7.5M6.5 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0M22.5 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0M14.5 18a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0",
  agents: "M9 15l6-6M8 10l-2 2a4 4 0 0 0 6 6l2-2M10 8l2-2a4 4 0 0 1 6 6l-2 2",
  spaces: "M3 5q0-1 1-1h5l2 3h9q1 0 1 1v10q0 2-2 2H5q-2 0-2-2Z",
  devices: "M3 4h14v11H3zM8 15v5M5 20h6M18 9h4v12h-7v-4",
  chevron: "M9 6l6 6-6 6",
  refresh: "M21 12a9 9 0 1 1-9-9c2.5 0 4.9 1 6.7 2.7L21 8M21 3v5h-5",
  settings: "M4 8h9M17 8h3M4 16h3M11 16h9M15 5v6M9 13v6",
  remind: "M6 17h12l-1.5-2v-4a4.5 4.5 0 0 0-9 0v4zM10 20a2 2 0 0 0 4 0",
  collect: "M4 14l2-8h12l2 8M4 14v5h16v-5M4 14h5l1 2h4l1-2h5",
  begin: "M5 21V4M5 5h12l-2 4 2 4H5",
  // What the decision cards and the task panel draw. / 决定卡片和任务面板用到的图形。
  check: "M5 12.5l4.5 4.5L19 7",
  back: "M15 6l-6 6 6 6",
  down: "M6 9l6 6 6-6",
  up: "M6 15l6-6 6 6",
  plus: "M12 5v14M5 12h14",
  copy: "M9 9h11v11H9zM5 15V4h11",
  progress: "M12 3a9 9 0 1 1-9 9M3.6 8.8l.8-1.4M7.3 4.3l1.5-.8M10 8.5l5.5 3.5-5.5 3.5Z",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2",
  download: "M12 4v11M7.5 11l4.5 4.5 4.5-4.5M5 20h14",
  alert: "M12 4l9 16H3zM12 10v4M12 17h.01",
  shield: "M12 3l7 3v5.5c0 4.2-2.8 7.6-7 9.5-4.2-1.9-7-5.3-7-9.5V6zM9 12l2 2 4-4",
  question: "M12 21a9 9 0 1 0-9-9c0 1.5.4 3 1.1 4.2L3 21l4.8-1.1A9 9 0 0 0 12 21zM9.7 9.6a2.4 2.4 0 1 1 3.5 2.1c-.7.4-1.2 1-1.2 1.8M12 16.8h.01",
  result: "M4 8l8-4 8 4v8l-8 4-8-4zM4 8l8 4 8-4M12 12v8",
  terminal: "M4 5h16v14H4zM8 10l3 2-3 2M13 15h3",
  spark: "M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9zM18 16l.8 2.2L21 19l-2.2.8L18 22l-.8-2.2L15 19l2.2-.8z",
};

// Shared Q and leaf. State is conveyed by the adjacent status text.
// 共用的 Q 和叶尾，状态由旁边的文字表达。
const SVG_NS = "http://www.w3.org/2000/svg";
const MARK_PARTS = [
  ["mark-orbit", "M379 275C388 206 337 151 268 151C203 151 152 200 152 265C152 330 200 372 252 376C274 378 277 404 259 409C170 435 84 359 84 257C84 161 157 88 254 88C356 88 435 172 422 262C420 277 415 286 406 292C394 300 377 291 379 275Z"],
  ["mark-leaf", "M207 238C270 208 314 230 346 292C372 342 395 352 435 344C409 397 348 412 305 373C267 340 263 275 207 238Z"],
];

export function createAgentMark(doc, className = "", state = "") {
  const mark = doc.createElement("span");
  mark.className = `product-mark ${className}`.trim();
  mark.setAttribute("aria-hidden", "true");
  if (state) mark.setAttribute("data-state", state);
  const svg = doc.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "64 64 384 384"); svg.setAttribute("focusable", "false");
  for (const [part, path] of MARK_PARTS) {
    const shape = doc.createElementNS(SVG_NS, "path");
    shape.setAttribute("class", part); shape.setAttribute("d", path); svg.append(shape);
  }
  mark.append(svg);
  return mark;
}

export function createProductIcon(doc, name) {
  const svg = doc.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", "product-icon");
  svg.setAttribute("focusable", "false");
  const path = doc.createElementNS(SVG_NS, "path");
  const key = name === "chevronRight" ? "chevron" : name === "chevronDown" ? "down" : name;
  path.setAttribute("d", Object.hasOwn(PATHS, key) ? PATHS[key] : PATHS.chat);
  svg.append(path);
  return svg;
}

// Type is decorative. The adjacent name and status come from the current connection.
// 类型图形只作装饰。名称和状态由旁边的真实连接提供。
const AGENT_ICONS = { cursor: "cursor", muse: "muse", grok: "grok", codex: "terminal" };
export function createAgentAvatar(doc, kind, className = "") {
  const avatar = doc.createElement("span");
  avatar.className = `product-agent-avatar ${className}`.trim();
  avatar.setAttribute("aria-hidden", "true");
  if (kind === "personal_agent") avatar.append(createAgentMark(doc));
  else avatar.append(createProductIcon(doc, Object.hasOwn(AGENT_ICONS, kind) ? AGENT_ICONS[kind] : "agents"));
  return avatar;
}

/**
 * The small round sign at the head of a task row, in the colour of the task's tone. Its picture and
 * the words beside it say the same thing: colour is never the only signal.
 *
 * 任务行开头的小圆标，颜色就是这个任务的色调。它的图形和旁边的文字说的是同一件事：颜色从来不是唯一的信号。
 */
export function createTaskGlyph(doc, tone) {
  const sign = doc.createElement("span");
  sign.className = "task-glyph"; sign.dataset.tone = tone; sign.setAttribute("aria-hidden", "true");
  const symbols = { needs: "remind", good: "check", bad: "alert", idle: "clock", live: "progress" };
  if (Object.hasOwn(symbols, tone)) sign.append(createProductIcon(doc, symbols[tone]));
  return sign;
}

/**
 * One small block per step, in the colour of how that step stands, with a label for screen readers.
 *
 * 每个步骤一小块，颜色就是这一步现在的样子，并带一个给读屏软件用的标签。
 */
export function createStepBar(doc, progress, verb, locale = "zh-CN") {
  const bar = doc.createElement("span");
  bar.className = "task-steps"; bar.setAttribute("role", "img");
  const unit = locale === "en" ? "steps" : locale === "ja" ? "件" : "步";
  bar.setAttribute("aria-label", `${verb} ${progress.finished} / ${progress.total} ${unit}`);
  for (const tone of progress.tones.slice(0, 16)) {
    const part = doc.createElement("i");
    part.dataset.tone = tone; bar.append(part);
  }
  return bar;
}

const COPY = {
  chat: ["对话", "對話", "Chat", "チャット"],
  tasks: ["任务", "任務", "Tasks", "タスク"],
  knowledge: ["知识库", "知識庫", "Knowledge", "ナレッジ"],
  agents: ["助手与连接", "助手與連線", "Assistants & connections", "アシスタントと接続"],
  spaces: ["项目与成员", "專案與成員", "Projects & members", "プロジェクトとメンバー"],
  devices: ["设备与账号", "裝置與帳號", "Devices & account", "デバイスとアカウント"],
  drawer: ["栖序导航", "栖序導覽", "Qixu navigation", "栖序のナビゲーション"],
  nav: ["主导航", "主導覽", "Main navigation", "メインナビゲーション"],
  show: ["打开菜单", "開啟選單", "Open menu", "メニューを開く"],
  hide: ["收起菜单", "收合選單", "Close menu", "メニューを閉じる"],
  space: ["当前空间", "目前空間", "Current space", "現在のスペース"],
  recent: ["最近提问", "最近提問", "Recent questions", "最近の質問"],
  settings: ["偏好与设置", "偏好與設定", "Settings", "設定"],
  theme: ["外观", "外觀", "Appearance", "外観"],
  auto: ["跟随系统", "跟隨系統", "System", "システム"],
  light: ["浅色", "淺色", "Light", "ライト"],
  dark: ["深色", "深色", "Dark", "ダーク"],
  search: ["搜索命令", "搜尋指令", "Search commands", "コマンドを検索"],
  placeholder: ["搜索操作或页面", "搜尋操作或頁面", "Find an action or page", "操作やページを検索"],
  action: ["操作", "操作", "Actions", "操作"],
  go: ["前往", "前往", "Go to", "移動"],
  empty: ["没有匹配的命令", "找不到相符的指令", "No matching commands", "該当するコマンドはありません"],
  unavailable: ["此操作当前不可用", "此操作目前無法使用", "Action unavailable", "現在この操作はできません"],
  close: ["关闭", "關閉", "Close", "閉じる"],
};
const composing = event => event.isComposing || event.keyCode === 229;
const shortcut = event => (event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key?.toLowerCase() === "k";
const normalize = text => text.normalize("NFKC").toLowerCase().trim();

function filterCommands(items, value) {
  const query = normalize(value);
  if (!query) return items;
  const terms = query.split(/\s+/);
  return items.filter(item => {
    const haystack = normalize(`${item.label} ${item.keywords || ""}`);
    return terms.every(term => haystack.includes(term));
  }).sort((a, b) => Number(normalize(b.label) === query) - Number(normalize(a.label) === query));
}

// A modal combobox keeps input focus while its active option moves. A query exists only while open.
// 命令搜索时焦点留在输入框，用活动选项跟随键盘。关闭后清除查询和选项。
function createPalette({ doc, locale, t, node, icon, control, catalog, execute, focusTarget }) {
  const dialog = node("dialog", "", "product-commands");
  dialog.lang = locale;
  dialog.setAttribute("aria-label", t("search"));
  const field = node("div", "", "product-command-field");
  const input = node("input");
  input.type = "text"; input.autocomplete = "off"; input.spellcheck = false;
  input.setAttribute("autocapitalize", "off");
  input.setAttribute("enterkeyhint", "go");
  input.placeholder = t("placeholder");
  input.setAttribute("role", "combobox"); input.setAttribute("aria-label", t("search"));
  input.setAttribute("aria-autocomplete", "list"); input.setAttribute("aria-expanded", "true");
  const list = node("div", "", "product-command-list");
  list.id = "product-command-list"; list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", t("search")); input.setAttribute("aria-controls", list.id);
  const status = node("div", "", "product-command-status");
  status.setAttribute("role", "status"); status.hidden = true;
  const close = control(t("close"), "close", "product-command-close");
  close.setAttribute("aria-keyshortcuts", "Escape");
  field.append(icon("search"), input, close); dialog.append(field, status, list);
  const viewport = doc.defaultView?.visualViewport;
  let origin = null, rows = [], selected = -1;

  function fit() {
    if (!viewport || viewport.scale > 1) {
      dialog.style.removeProperty("--commands-height");
      dialog.style.removeProperty("--commands-top");
      return;
    }
    dialog.style.setProperty("--commands-height", `${viewport.height}px`);
    dialog.style.setProperty("--commands-top", `${viewport.offsetTop}px`);
  }

  function select(index, scroll = true) {
    if (!rows.length || index === selected) return;
    rows[selected]?.setAttribute("aria-selected", "false");
    selected = (index + rows.length) % rows.length;
    const row = rows[selected];
    row.setAttribute("aria-selected", "true");
    input.setAttribute("aria-activedescendant", row.id);
    if (scroll) row.scrollIntoView?.({ block: "nearest" });
  }

  function render(message = "") {
    const items = filterCommands(catalog(), input.value);
    rows = []; selected = -1; list.replaceChildren(); list.scrollTop = 0;
    input.removeAttribute("aria-activedescendant");
    status.textContent = message || (items.length ? "" : t("empty"));
    status.hidden = !status.textContent;
    let group, section;
    for (const { id, label, icon: symbol, group: kind } of items) {
      if (kind !== section) {
        section = kind;
        group = node("div", "", "product-command-group");
        group.setAttribute("role", "group"); group.setAttribute("aria-label", t(kind));
        const heading = node("div", t(kind), "product-command-caption");
        heading.setAttribute("aria-hidden", "true");
        group.append(heading); list.append(group);
      }
      const row = node("button", "", "product-command-row");
      row.type = "button"; row.tabIndex = -1; row.id = `product-command-${rows.length}`;
      row.setAttribute("role", "option"); row.setAttribute("aria-selected", "false");
      row.append(icon(symbol), node("span", label), icon("enter"));
      const index = rows.length;
      row.addEventListener("mousedown", event => event.preventDefault());
      row.addEventListener("pointermove", event => {
        if (event.pointerType === "mouse" && rows[index] === row) select(index, false);
      });
      row.addEventListener("click", () => {
        if (!dialog.open || rows[index] !== row) return;
        // A role or action can change between typing and pressing Enter. Resolve it again.
        // 打字和按下回车之间，权限或操作可能已变更，执行时重新查找。
        const current = catalog().find(item => item.id === id && item.label === label);
        if (!current) { render(t("unavailable")); input.focus(); return; }
        const opener = origin;
        hide(false);
        execute(current.run, opener);
      });
      rows.push(row); group.append(row);
    }
    select(0, false);
  }

  function hide(restore = true) {
    if (!origin && !dialog.open) return;
    const opener = origin;
    origin = null;
    viewport?.removeEventListener("resize", fit);
    viewport?.removeEventListener("scroll", fit);
    if (dialog.open) dialog.close();
    input.value = ""; rows = []; selected = -1;
    input.removeAttribute("aria-activedescendant");
    list.replaceChildren(); status.textContent = "";
    if (restore) focusTarget(opener).focus({ preventScroll: true });
  }

  close.addEventListener("click", () => hide());
  dialog.addEventListener("cancel", event => { event.preventDefault(); hide(); });
  // A native close event is queued, so the palette may already have been reopened.
  // 浏览器异步触发 close，同一个面板可能已重新打开。
  dialog.addEventListener("close", () => { if (!dialog.open) hide(); });
  dialog.addEventListener("click", event => {
    if (event.target !== dialog) return;
    const box = dialog.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) hide();
  });
  input.addEventListener("input", () => { if (dialog.open) render(); });
  dialog.addEventListener("keydown", event => {
    event.stopPropagation();
    if (event.defaultPrevented || composing(event)) return;
    if (event.key === "Escape" || shortcut(event)) {
      event.preventDefault(); if (!event.repeat) hide(); return;
    }
    if (event.key === "Tab") {
      event.preventDefault();
      (doc.activeElement === close ? input : close).focus(); return;
    }
    if (event.target !== input || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault(); select(selected + (event.key === "ArrowDown" ? 1 : -1));
    } else if (event.key === "Enter") {
      event.preventDefault(); if (!event.repeat) rows[selected]?.click();
    }
  });
  function show(opener) {
    if (dialog.open) return;
    origin = opener;
    input.value = ""; render(); fit();
    viewport?.addEventListener("resize", fit);
    viewport?.addEventListener("scroll", fit);
    dialog.showModal(); input.focus({ preventScroll: true });
  }
  return { dialog, show, hide };
}

export function createProductShell({
  document: doc = globalThis.document, content, current = "chat", resolve = path => path,
  onNavigate, spaceControl, onSettings, commands, enabled = true,
}) {
  const view = doc.defaultView || globalThis;
  const locale = taskLocale(doc);
  const column = ["zh-CN", "zh-TW", "en", "ja"].indexOf(locale);
  const t = key => COPY[key][column] || COPY[key][0];
  const node = (tag, text = "", className = "") => {
    const element = doc.createElement(tag);
    if (text) element.textContent = text;
    if (className) element.className = className;
    return element;
  };
  const icon = name => createProductIcon(doc, name);
  const control = (label, symbol, className) => {
    const button = node("button", "", className);
    button.type = "button"; button.setAttribute("aria-label", label); button.title = label;
    button.append(icon(symbol)); return button;
  };
  const media = view.matchMedia?.("(max-width: 820px)");
  let narrow = Boolean(media?.matches), desktopOpen = true, alive = true;
  let theme = doc.documentElement.dataset.theme;
  try {
    desktopOpen = view.localStorage?.getItem("pa-navigation") !== "collapsed";
    theme ||= view.localStorage?.getItem("pa-theme");
  } catch { /* Layout and appearance still work without storage. / 禁用存储时布局和外观仍可用。 */ }
  applyProductTheme(doc, theme);
  let open = enabled && !narrow && desktopOpen;
  const element = node("div", "", "product-layout");
  const drawer = node("aside", "", "product-drawer");
  drawer.lang = locale; drawer.id = "product-drawer"; drawer.setAttribute("aria-label", t("drawer"));
  const toggle = control(t("show"), "menu", "product-menu-toggle");
  toggle.lang = locale; toggle.setAttribute("aria-controls", drawer.id);
  const close = control(t("hide"), "menu", "product-drawer-close");
  const brand = node("a", "", "product-brand");
  brand.append(createAgentMark(doc), node("span", "栖序", "product-brand-name"));
  brand.setAttribute("aria-label", `栖序 Qixu · ${t("chat")}`);
  const head = node("div", "", "product-drawer-head"); head.append(brand, close);
  drawer.append(head);
  if (spaceControl) {
    const context = node("div", "", "product-space");
    const label = node("label", t("space"), "sr-only");
    if (!spaceControl.id) spaceControl.id = "product-space-select";
    label.setAttribute("for", spaceControl.id);
    spaceControl.classList.add("product-space-select");
    context.append(label, spaceControl, icon("switch")); drawer.append(context);
  }
  const shortcutHint = /Mac|iP(hone|ad|od)/.test(view.navigator?.platform) ? "⌘ K" : "Ctrl K";
  const commandButton = control(t("search"), "command", "product-command-button");
  commandButton.lang = locale;
  const search = control(t("search"), "search", "product-find");
  const keycap = node("kbd", shortcutHint); keycap.setAttribute("aria-hidden", "true");
  search.append(node("span", t("search")), keycap);
  drawer.append(search);
  for (const button of [commandButton, search]) {
    button.title = `${t("search")} (${shortcutHint})`;
    button.setAttribute("aria-haspopup", "dialog");
    button.setAttribute("aria-keyshortcuts", "Meta+K Control+K");
    button.addEventListener("click", () => openCommands(button));
  }
  const nav = node("nav", "", "product-nav"); nav.setAttribute("aria-label", t("nav"));
  const links = new Map();
  for (const page of PRODUCT_PAGES) {
    const link = node("a", "", "product-nav-link");
    link.dataset.page = page.id;
    link.append(icon(page.icon), node("span", t(page.id)));
    link.addEventListener("click", event => {
      if (!alive || !enabled) { event.preventDefault(); return; }
      if (event.defaultPrevented || event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (narrow) setOpen(false);
      if (onNavigate && page.id !== "chat") {
        event.preventDefault();
        onNavigate(page.id);
      }
    });
    links.set(page.id, link); nav.append(link);
  }
  drawer.append(nav);

  // The chat supplies only eligible, already loaded questions. Never index or cache them.
  // 这里只接收对话区筛过的本人提问，不进入搜索或缓存。
  const recent = node("details", "", "product-recent"), summary = node("summary", t("recent"));
  summary.append(icon("chevron"));
  const questions = node("div", "", "product-questions");
  recent.hidden = true; recent.append(summary, questions); drawer.append(recent);
  let entries = [];
  function paintRecent() {
    if (!recent.open) {
      for (const entry of entries) entry.button = null;
      questions.replaceChildren();
      return;
    }
    for (const entry of entries) {
      const button = node("button"); button.type = "button";
      button.append(node("span", entry.label));
      button.addEventListener("click", () => {
        if (!alive || !enabled || !open || !recent.open || !entries.includes(entry) || entry.button !== button) return;
        execute(entry.run, button);
      });
      entry.button = button;
    }
    questions.replaceChildren(...entries.map(item => item.button));
  }
  function setRecent(items = []) {
    const next = [], seen = new Set();
    if (alive && enabled) for (const item of items) {
      const label = typeof item?.label === "string" ? item.label.trim() : "";
      if (!label || !item.id || seen.has(item.id) || typeof item.run !== "function") continue;
      seen.add(item.id);
      next.push({ id: item.id, label, run: item.run });
      if (next.length === 6) break;
    }
    if (entries.length === next.length && entries.every((entry, i) => entry.id === next[i].id && entry.label === next[i].label)) {
      entries.forEach((entry, i) => { entry.run = next[i].run; });
      return;
    }
    const focused = entries.find(item => item.button === doc.activeElement);
    const restore = recent.contains(doc.activeElement) && !next.length;
    entries = next;
    recent.hidden = !entries.length;
    if (recent.hidden) recent.open = false;
    paintRecent();
    if (restore && alive && enabled) search.focus({ preventScroll: true });
    else if (focused && recent.open) (entries.find(item => item.id === focused.id)?.button || summary).focus({ preventScroll: true });
  }
  recent.addEventListener("toggle", paintRecent);

  const foot = node("div", "", "product-drawer-foot");
  const appearance = node("div", "", "product-appearance");
  appearance.setAttribute("role", "group"); appearance.setAttribute("aria-label", t("theme"));
  const themes = node("div", "", "product-theme-options");
  appearance.append(node("span", t("theme")), themes);
  function chooseTheme(value) {
    if (!alive || !enabled) return;
    applyProductTheme(doc, value);
    try { view.localStorage?.setItem("pa-theme", value); } catch { /* Session only. / 仅在本页生效。 */ }
  }
  for (const mode of APPEARANCE) {
    const button = control(t(mode), mode, "product-theme");
    button.dataset.productTheme = mode;
    button.setAttribute("aria-pressed", String(doc.documentElement.dataset.theme === mode));
    button.addEventListener("click", () => chooseTheme(mode));
    themes.append(button);
  }
  foot.append(appearance);
  const identity = node("div", "", "product-identity");
  const avatar = node("span", "栖", "product-avatar"); avatar.setAttribute("aria-hidden", "true");
  const identityCopy = node("div", "", "product-identity-copy");
  const name = node("strong", "栖序"), contextName = node("span");
  identityCopy.append(name, contextName); identity.append(avatar, identityCopy);
  const settingsName = node("span", t("settings"), "product-settings-name");
  function showIdentity(known) {
    identity.hidden = !known && !onSettings;
    avatar.hidden = identityCopy.hidden = !known;
    settingsName.hidden = known;
    identity.dataset.known = String(known);
  }
  showIdentity(false);
  if (onSettings) {
    const settings = control(t("settings"), "settings", "product-settings");
    settings.append(settingsName);
    settings.addEventListener("click", () => execute(onSettings, settings));
    identity.append(settings);
  }
  foot.append(identity); drawer.append(foot);
  const overlay = node("div", "", "product-drawer-overlay"); overlay.setAttribute("aria-hidden", "true");
  if (content.parentNode) content.before(element);
  content.classList.add("product-main"); element.append(drawer, overlay, content);

  let palette, contextKey = "", generation = 0, noticeTimer;
  const notice = node("div", "", "product-command-notice");
  notice.setAttribute("role", "status"); notice.lang = locale; notice.hidden = true;
  element.append(notice);
  function clearNotice() {
    view.clearTimeout?.(noticeTimer);
    notice.hidden = true; notice.textContent = "";
  }
  function invalidate() {
    generation++;
    clearNotice();
    palette?.hide(false);
    setRecent([]);
  }
  // The breakpoint or a re-render may have hidden the original control while searching.
  // 搜索期间可能跨过断点或重绘，返回到当前可见的控件。
  function focusTarget(opener) {
    const visible = item => item && item.isConnected !== false && !item.disabled &&
      !item.closest?.("[hidden], [inert]") && item.getClientRects?.().length !== 0;
    if (opener !== doc.body && visible(opener)) return opener;
    if (open) return search;
    return visible(commandButton) ? commandButton : toggle;
  }
  function execute(run, opener) {
    if (!alive || !enabled) return;
    const closeDrawer = narrow && open;
    if (closeDrawer) setOpen(false);
    const epoch = generation;
    const failed = () => {
      if (!alive || !enabled || epoch !== generation) return;
      clearNotice();
      notice.hidden = false; notice.textContent = t("unavailable");
      noticeTimer = view.setTimeout?.(clearNotice, 3200);
    };
    try {
      const result = run(closeDrawer ? toggle : focusTarget(opener));
      Promise.resolve(result).then(value => { if (value === false) failed(); }, failed);
    } catch { failed(); }
  }
  function catalog() {
    if (!enabled || !alive) return [];
    const items = [], seen = new Set();
    for (const action of commands?.() || []) {
      if (!action?.id || !action.label || typeof action.run !== "function" || seen.has(action.id)) continue;
      seen.add(action.id);
      items.push({ ...action, group: "action", id: `action/${action.id}` });
    }
    if (onSettings) items.push({ id: "settings", group: "action", label: t("settings"), keywords: COPY.settings.join(" "), icon: "settings", run: onSettings });
    for (const page of PRODUCT_PAGES) {
      if (page.id === current) continue;
      items.push({ id: page.id, group: "go", label: t(page.id), keywords: COPY[page.id].join(" "), icon: page.icon, run: () => links.get(page.id).click() });
    }
    for (const mode of APPEARANCE) {
      if (doc.documentElement.dataset.theme === mode) continue;
      items.push({ id: mode, group: "theme", label: t(mode), keywords: [t("theme"), ...COPY[mode]].join(" "), icon: mode, run: () => chooseTheme(mode) });
    }
    return items;
  }
  function openCommands(opener = doc.activeElement) {
    if (!alive || !enabled || doc.querySelector?.("dialog[open]")) return false;
    if (!palette) {
      palette = createPalette({ doc, locale, t, node, icon, control, catalog, execute, focusTarget });
      element.append(palette.dialog);
    }
    resetSwipe(); clearNotice();
    palette.show(focusTarget(opener));
    return true;
  }
  function paint() {
    element.dataset.drawerOpen = String(open);
    toggle.hidden = commandButton.hidden = !enabled;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.title = open ? t("hide") : t("show");
    toggle.setAttribute("aria-label", toggle.title);
    if (!open && recent.open) { recent.open = false; paintRecent(); }
    drawer.inert = !open;
    drawer.setAttribute("aria-hidden", String(!open));
    content.inert = narrow && open;
    doc.body.classList.toggle("product-menu-open", narrow && open);
    overlay.hidden = !narrow || !open;
    if (narrow && open) { drawer.setAttribute("role", "dialog"); drawer.setAttribute("aria-modal", "true"); }
    else { drawer.removeAttribute("role"); drawer.removeAttribute("aria-modal"); }
  }
  function setOpen(value, restore = true, byTouch = false) {
    if (!alive || !enabled) return;
    resetSwipe();
    const wasOpen = open; open = Boolean(value);
    if (!narrow) {
      desktopOpen = open;
      try { view.localStorage?.setItem("pa-navigation", open ? "expanded" : "collapsed"); } catch { /* Optional preference. / 可选的偏好。 */ }
    }
    paint();
    if (byTouch) return;
    if (open && !wasOpen) close.focus();
    else if (wasOpen && !open && restore) toggle.focus();
  }
  function setActive(key) {
    if (!alive) return;
    const next = PRODUCT_PAGES.some(page => page.id === key) ? key : "chat";
    if (current !== next) invalidate();
    current = next;
    for (const page of PRODUCT_PAGES) {
      const link = links.get(page.id), active = page.id === current;
      link.classList.toggle("selected", active);
      if (enabled) link.setAttribute("href", resolve(page.path)); else link.removeAttribute("href");
      if (active) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
    }
    if (enabled) brand.setAttribute("href", resolve("/")); else brand.removeAttribute("href");
  }
  function setContext(context = {}) {
    if (!alive) return;
    const key = JSON.stringify([context.name, context.space, context.role]);
    if (key !== contextKey) invalidate();
    contextKey = key;
    showIdentity(Boolean(context.name || context.role));
    name.textContent = context.name || "栖序";
    avatar.textContent = Array.from(context.name || "栖")[0];
    contextName.textContent = [!spaceControl && context.space, context.role].filter(Boolean).join(" · ");
    contextName.hidden = !contextName.textContent;
    setActive(current);
  }
  function setEnabled(value) {
    if (!alive || enabled === Boolean(value)) return;
    enabled = Boolean(value);
    resetSwipe();
    open = enabled && !narrow && desktopOpen;
    if (!enabled) { invalidate(); setContext(); }
    else setActive(current);
    paint();
  }
  const onKey = event => {
    if (!alive || !enabled || event.defaultPrevented || composing(event) || doc.querySelector?.("dialog[open]")) return;
    if (shortcut(event)) {
      event.preventDefault();
      if (!event.repeat) openCommands();
      return;
    }
    if (!open) return;
    if (event.key === "Escape" && (narrow || drawer.contains(doc.activeElement))) {
      event.preventDefault(); if (!event.repeat) setOpen(false); return;
    }
    if (event.key !== "Tab" || !narrow) return;
    const focusable = [...drawer.querySelectorAll("a[href],button,select,input,summary,[tabindex]")].filter(item =>
      !item.disabled && !item.hidden && !item.closest("[hidden]") && item.getAttribute("tabindex") !== "-1" &&
      (item.tagName === "SUMMARY" || !item.closest("details:not([open])")) && item.getClientRects?.().length !== 0);
    const first = focusable[0], last = focusable.at(-1);
    if (!first) return;
    if (event.shiftKey && (doc.activeElement === first || !drawer.contains(doc.activeElement))) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && (doc.activeElement === last || !drawer.contains(doc.activeElement))) { event.preventDefault(); first.focus(); }
  };
  const onResize = () => {
    const focusedInside = drawer.contains(doc.activeElement);
    const focusedOutside = doc.activeElement === commandButton || doc.activeElement === toggle;
    resetSwipe();
    narrow = Boolean(media?.matches); open = enabled && !narrow && desktopOpen; paint();
    if (!open && focusedInside) toggle.focus();
    else if (open && focusedOutside) search.focus();
  };
  // On a phone the drawer follows the finger: a horizontal drag anywhere (clear of horizontal
  // scrollers and fields, and of the screen edge the browser keeps for going back) pulls it open,
  // and a drag toward the edge pushes it shut. The release decides by position and speed.
  // 在手机上，抽屉跟着手指走：在任何地方的一次横向拖动（避开横向滚动区和输入框，也避开浏览器留给“返
  // 回”的屏幕边缘）会把它拉开，朝边缘的拖动会把它推合。松手时由位置和速度决定。
  const swipe = { id: null, x: 0, y: 0, t: 0, lastX: 0, lastT: 0, speed: 0, mode: "idle", width: 320 };
  const style = (name, value) => { if (value === null) element.style?.removeProperty?.(name); else element.style?.setProperty?.(name, String(value)); };
  function resetSwipe() {
    swipe.id = null; swipe.mode = "idle";
    delete element.dataset.dragging; style("--drawer-p", null);
  }
  const settle = value => setOpen(value, false, true);
  const onDown = event => {
    if (!enabled || !narrow || doc.querySelector?.("dialog[open]") || event.pointerType !== "touch" || event.isPrimary === false || swipe.id !== null) return;
    const target = event.target;
    if ((!open && event.clientX < 24) || target?.closest?.("textarea,input,select,dialog,button,a,summary,[contenteditable],.code,.table-wrap,[data-no-swipe]")) return;
    Object.assign(swipe, { id: event.pointerId, x: event.clientX, y: event.clientY, t: event.timeStamp, lastX: event.clientX, lastT: event.timeStamp, speed: 0, mode: "idle", width: drawer.offsetWidth || 320 });
  };
  const onMove = event => {
    if (event.pointerId !== swipe.id || swipe.mode === "ignore") return;
    const dx = event.clientX - swipe.x, dy = event.clientY - swipe.y;
    if (swipe.mode === "idle") {
      if (Math.abs(dx) < 10 && Math.abs(dy) < 10) return;
      if (Math.abs(dy) > Math.abs(dx) * 0.7 || (open ? dx > 0 : dx < 0)) { swipe.mode = "ignore"; return; }
      swipe.mode = "drag"; element.dataset.dragging = "true"; overlay.hidden = false;
    }
    const dt = event.timeStamp - swipe.lastT;
    if (dt > 0) swipe.speed = (event.clientX - swipe.lastX) / dt;
    swipe.lastX = event.clientX; swipe.lastT = event.timeStamp;
    style("--drawer-p", Math.min(1, Math.max(0, (open ? 1 : 0) + dx / swipe.width)).toFixed(3));
  };
  const onUp = event => {
    if (event.pointerId !== swipe.id) return;
    if (swipe.mode !== "drag") { swipe.id = null; swipe.mode = "idle"; return; }
    const dx = event.clientX - swipe.x, progress = Math.min(1, Math.max(0, (open ? 1 : 0) + dx / swipe.width));
    const flick = event.timeStamp - swipe.lastT < 100 && Math.abs(dx) > 24 && Math.abs(swipe.speed) > 0.45;
    settle(flick ? swipe.speed > 0 : progress > 0.5);
  };
  const onCancel = event => { if (event.pointerId === swipe.id && swipe.mode === "drag") settle(open); else if (event.pointerId === swipe.id) { swipe.id = null; swipe.mode = "idle"; } };
  toggle.addEventListener("click", () => setOpen(!open));
  close.addEventListener("click", () => setOpen(false));
  overlay.addEventListener("click", () => setOpen(false));
  doc.addEventListener("keydown", onKey); media?.addEventListener("change", onResize);
  const touch = [["pointerdown", onDown], ["pointermove", onMove], ["pointerup", onUp], ["pointercancel", onCancel]];
  for (const [type, callback] of touch) doc.addEventListener(type, callback, { passive: true });
  setActive(current); paint();
  return { element, toggle, commandButton, openCommands, setActive, setContext, setRecent, setEnabled, destroy() {
    if (!alive) return;
    setEnabled(false);
    alive = false; resetSwipe(); content.inert = false; doc.body.classList.remove("product-menu-open");
    doc.removeEventListener("keydown", onKey); media?.removeEventListener("change", onResize);
    for (const [type, callback] of touch) doc.removeEventListener(type, callback);
  } };
}
