// One navigation for the assistant and its tools. Only a layout preference is persisted;
// account, space, credentials and unfinished work remain in their existing owners.
// 给助手和它的工具用的同一套导航。只持久化布局偏好；账号、空间、凭据和未完成的工作，仍然留在它们原
// 来的持有者那里。
export const PRODUCT_PAGES = Object.freeze([
  { id: "chat", label: "对话", path: "/", icon: "chat" },
  { id: "tasks", label: "任务", path: "/workspace?tab=tasks", icon: "tasks" },
  { id: "knowledge", label: "知识库", path: "/workspace?tab=knowledge", icon: "knowledge" },
  { id: "agents", label: "助手与连接", path: "/workspace?tab=agents", icon: "agents" },
  { id: "spaces", label: "项目与成员", path: "/workspace?tab=spaces", icon: "spaces" },
  { id: "devices", label: "设备与账号", path: "/workspace?tab=devices", icon: "devices" },
]);

const PATHS = {
  menu: "M4 5h16v14H4zM9 5v14",
  close: "M6 6l12 12M18 6L6 18",
  chat: "M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-6 3V6a2 2 0 0 1 2-2zM7 9h10M7 13h6",
  tasks: "M9 5h11M9 12h11M9 19h11M3 5l1 1 2-2M3 12l1 1 2-2M3 19l1 1 2-2",
  knowledge: "M5 3h10l4 4v14H5zM14 3v5h5M8 12h8M8 16h6",
  single: "M13.5 7.5a4 4 0 1 1-8 0 4 4 0 0 1 8 0M2.5 20c.5-4 3-6 7-6 1.5 0 2.7.3 3.7.8M14 18l2.5 2.5L22 14",
  swarm: "M6.5 6h11M6 8l4.5 7.5M18 8l-4.5 7.5M6.5 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0M22.5 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0M14.5 18a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0",
  agents: "M9 15l6-6M8 10l-2 2a4 4 0 0 0 6 6l2-2M10 8l2-2a4 4 0 0 1 6 6l-2 2",
  spaces: "M3 7V5h7l2 2h9v13H3z",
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
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2",
  download: "M12 4v11M7.5 11l4.5 4.5 4.5-4.5M5 20h14",
  alert: "M12 4l9 16H3zM12 10v4M12 17h.01",
  shield: "M12 3l7 3v5.5c0 4.2-2.8 7.6-7 9.5-4.2-1.9-7-5.3-7-9.5V6zM9 12l2 2 4-4",
  question: "M12 21a9 9 0 1 0-9-9c0 1.5.4 3 1.1 4.2L3 21l4.8-1.1A9 9 0 0 0 12 21zM9.7 9.6a2.4 2.4 0 1 1 3.5 2.1c-.7.4-1.2 1-1.2 1.8M12 16.8h.01",
  result: "M4 8l8-4 8 4v8l-8 4-8-4zM4 8l8 4 8-4M12 12v8",
  terminal: "M4 5h16v14H4zM8 10l3 2-3 2M13 15h3",
  spark: "M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9zM18 16l.8 2.2L21 19l-2.2.8L18 22l-.8-2.2L15 19l2.2-.8z",
};

// The icon's Q, cut in two so the pieces can move on their own: the arc, and the leaf that is its
// tail. Decorative in every context. A state ("idle", "busy", "attention", "offline") lets the
// same mark show how the assistant is doing.
// 图标里的 Q，切成两半，让这两块可以各自动：圆弧，和作为它尾巴的那片叶子。在任何场合都只是装饰。一
// 个状态（"idle"、"busy"、"attention"、"offline"）让同一个标记显示助手的情况。
const SVG_NS = "http://www.w3.org/2000/svg";
const MARK_PARTS = [
  ["mark-orbit", "M354 258C379 216 361 164 317 139C264 109 184 125 143 181C99 242 116 319 170 355C203 378 245 385 279 370C287 366 285 359 277 361C242 370 207 355 183 332C145 295 145 238 175 198C203 161 254 149 295 166C330 181 348 217 343 251C342 260 349 266 354 258Z"],
  ["mark-leaf", "M230 240C263 236 286 256 306 287C327 320 352 340 388 329C373 351 351 369 325 366C286 361 273 305 245 275C235 264 224 257 224 248C224 244 226 241 230 240Z"],
];

export function createAgentMark(doc, className = "", state = "") {
  const mark = doc.createElement("span");
  mark.className = `product-mark ${className}`.trim();
  mark.setAttribute("aria-hidden", "true");
  if (state) mark.setAttribute("data-state", state);
  const svg = doc.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "83 91 312 312"); svg.setAttribute("focusable", "false");
  for (const [part, path] of MARK_PARTS) {
    const shape = doc.createElementNS(SVG_NS, "path");
    shape.setAttribute("class", part); shape.setAttribute("d", path); svg.append(shape);
  }
  mark.append(svg);
  return mark;
}

export function createProductIcon(doc, name) {
  const svg = doc.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", "product-icon");
  const path = doc.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", PATHS[name] || PATHS.chat); svg.append(path);
  return svg;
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
  const symbol = { needs: "remind", good: "check", bad: "alert", idle: "clock" }[tone];
  if (symbol) sign.append(createProductIcon(doc, symbol));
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

export function createProductShell({ document: doc = globalThis.document, content, current = "chat", resolve = path => path, onNavigate, spaceControl, onSettings }) {
  const view = doc.defaultView || globalThis;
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
  try {
    desktopOpen = view.localStorage?.getItem("pa-navigation") !== "collapsed";
    const theme = view.localStorage?.getItem("pa-theme");
    if (["auto", "light", "dark"].includes(theme)) doc.documentElement.dataset.theme = theme;
  } catch { /* Layout still works when browser storage is unavailable. / 浏览器存储不可用时，布局照样能用。 */ }
  let open = !narrow && desktopOpen;
  const element = node("div", "", "product-layout");
  const drawer = node("aside", "", "product-drawer");
  drawer.id = "product-drawer"; drawer.setAttribute("aria-label", "栖序导航");
  const toggle = control("打开菜单", "menu", "product-menu-toggle");
  toggle.setAttribute("aria-controls", drawer.id);
  const close = control("收起菜单", "menu", "product-drawer-close");
  const brand = node("a", "", "product-brand");
  brand.append(createAgentMark(doc), node("span", "栖序", "product-brand-name"), node("span", "Qixu", "product-brand-latin"));
  brand.setAttribute("href", resolve("/"));
  const head = node("div", "", "product-drawer-head"); head.append(brand, close);
  drawer.append(head);
  if (spaceControl) {
    const context = node("div", "", "product-space");
    const label = node("label", "当前空间", "product-space-label");
    if (!spaceControl.id) spaceControl.id = "product-space-select";
    label.setAttribute("for", spaceControl.id);
    spaceControl.classList.add("product-space-select");
    context.append(label, spaceControl); drawer.append(context);
  }
  const nav = node("nav", "", "product-nav"); nav.setAttribute("aria-label", "主导航");
  const links = new Map();
  for (const page of PRODUCT_PAGES) {
    const link = node("a", "", "product-nav-link");
    link.dataset.page = page.id;
    link.setAttribute("href", resolve(page.path));
    const symbol = node("span", "", "product-nav-symbol");
    symbol.append(icon(page.icon));
    link.append(symbol, node("span", page.label));
    link.addEventListener("click", event => {
      if (event.defaultPrevented || event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (onNavigate && page.id !== "chat") {
        event.preventDefault();
        if (narrow) setOpen(false);
        onNavigate(page.id);
      }
    });
    links.set(page.id, link); nav.append(link);
  }
  drawer.append(nav);
  const foot = node("div", "", "product-drawer-foot");
  if (onSettings) {
    const settings = node("button", "", "product-settings"); settings.type = "button";
    settings.append(icon("settings"), node("span", "偏好与设置"));
    settings.addEventListener("click", () => { if (narrow) setOpen(false); onSettings(); }); foot.append(settings);
  }
  const identity = node("div", "", "product-identity");
  const avatar = node("span", "栖", "product-avatar"); avatar.setAttribute("aria-hidden", "true");
  const identityCopy = node("div", "", "product-identity-copy");
  const name = node("strong", "栖序"), contextName = node("span", "从一句话开始");
  identityCopy.append(name, contextName); identity.append(avatar, identityCopy); foot.append(identity); drawer.append(foot);
  const overlay = node("div", "", "product-drawer-overlay"); overlay.setAttribute("aria-hidden", "true");
  if (content.parentNode) content.before(element);
  content.classList.add("product-main"); element.append(drawer, overlay, content);

  function paint() {
    element.dataset.drawerOpen = String(open);
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-label", open ? "收起菜单" : "打开菜单"); toggle.title = open ? "收起菜单" : "打开菜单";
    drawer.inert = !open;
    drawer.setAttribute("aria-hidden", String(!open));
    content.inert = narrow && open;
    doc.body.classList.toggle("product-menu-open", narrow && open);
    overlay.hidden = !narrow || !open;
    if (narrow && open) { drawer.setAttribute("role", "dialog"); drawer.setAttribute("aria-modal", "true"); }
    else { drawer.removeAttribute("role"); drawer.removeAttribute("aria-modal"); }
  }
  function setOpen(value, restore = true, byTouch = false) {
    if (!alive) return;
    resetSwipe();
    const wasOpen = open; open = Boolean(value);
    if (!narrow) {
      desktopOpen = open;
      try { view.localStorage?.setItem("pa-navigation", open ? "expanded" : "collapsed"); } catch { /* Optional preference. / 可选的偏好。 */ }
    }
    paint();
    // A finger that dragged the drawer open or shut needs no focus ring to find its way back.
    // 一根手指把抽屉拖开或拖合之后，不需要焦点环来找回路。
    if (byTouch) return;
    if (open && !wasOpen) close.focus();
    else if (wasOpen && !open && restore) toggle.focus();
  }
  function setActive(key) {
    current = PRODUCT_PAGES.some(page => page.id === key) ? key : "chat";
    for (const page of PRODUCT_PAGES) {
      const link = links.get(page.id), active = page.id === current;
      link.classList.toggle("selected", active);
      link.setAttribute("href", resolve(page.path));
      if (active) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
    }
    brand.setAttribute("href", resolve("/"));
  }
  function setContext(context = {}) {
    name.textContent = context.name || "栖序";
    avatar.textContent = Array.from(context.name || "栖")[0];
    contextName.textContent = [context.space, context.role].filter(Boolean).join(" · ") || "从一句话开始";
    setActive(current);
  }
  const onKey = event => {
    if (!open) return;
    if (event.key === "Escape" && (narrow || drawer.contains(doc.activeElement))) {
      event.preventDefault(); setOpen(false); return;
    }
    if (event.key !== "Tab" || !narrow) return;
    const focusable = [...drawer.querySelectorAll("a[href],button,select,input,[tabindex]")].filter(item => !item.disabled && !item.hidden && !item.closest("[hidden]") && item.getAttribute("tabindex") !== "-1");
    const first = focusable[0], last = focusable[focusable.length - 1];
    if (!first) return;
    if (event.shiftKey && (doc.activeElement === first || !drawer.contains(doc.activeElement))) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && (doc.activeElement === last || !drawer.contains(doc.activeElement))) { event.preventDefault(); first.focus(); }
  };
  const onResize = () => {
    const focusedInside = drawer.contains(doc.activeElement);
    resetSwipe();
    narrow = Boolean(media?.matches); open = !narrow && desktopOpen; paint();
    if (!open && focusedInside) toggle.focus();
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
    if (!narrow || event.pointerType !== "touch" || event.isPrimary === false || swipe.id !== null) return;
    const target = event.target;
    if (!open && (event.clientX < 24 || target?.closest?.("textarea,input,select,dialog,.code,.table-wrap,[data-no-swipe]"))) return;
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
    settle(Math.abs(swipe.speed) > 0.45 ? swipe.speed > 0 : progress > 0.5);
  };
  const onCancel = event => { if (event.pointerId === swipe.id && swipe.mode === "drag") settle(open); else if (event.pointerId === swipe.id) { swipe.id = null; swipe.mode = "idle"; } };
  toggle.addEventListener("click", () => setOpen(!open));
  close.addEventListener("click", () => setOpen(false));
  overlay.addEventListener("click", () => setOpen(false));
  doc.addEventListener("keydown", onKey); media?.addEventListener("change", onResize);
  const touch = [["pointerdown", onDown], ["pointermove", onMove], ["pointerup", onUp], ["pointercancel", onCancel]];
  for (const [type, callback] of touch) doc.addEventListener(type, callback, { passive: true });
  setActive(current); paint();
  return { element, toggle, setActive, setContext, destroy() {
    alive = false; resetSwipe(); content.inert = false; doc.body.classList.remove("product-menu-open");
    doc.removeEventListener("keydown", onKey); media?.removeEventListener("change", onResize);
    for (const [type, callback] of touch) doc.removeEventListener(type, callback);
  } };
}
