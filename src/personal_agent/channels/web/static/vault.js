// The knowledge base page: the notes you and every agent keep in one folder (an Obsidian vault).
// Look through them, read one, write one, and see what changed. The folder is the truth: this
// page only reads it and writes to it through the server, the same way Obsidian does on disk.
// 知识库页面：你和每个智能体放在同一个文件夹里的笔记（一个 Obsidian 知识库）。浏览它们、读一条、写
// 一条，并看看有什么变了。文件夹才是真相：这个页面只通过服务器读它、写它，就像 Obsidian 在磁盘上做
// 的那样。
import { MAX_CHARS, renderMarkdown } from "./md.js";
import { createProductIcon } from "./product-shell.js";
import { agoLabel } from "./format.js";

/** The four places notes live, and what each is for.  笔记所在的四个地方，以及各自的用途。 */
export const AREAS = Object.freeze({ wiki: "笔记", raw: "外部资料", threads: "任务线索", daily: "日记" });
const PINNED = Object.freeze([["wiki/index.md", "目录"], ["wiki/log.md", "记录"]]);
const TYPES = Object.freeze({ thread: "任务线索", daily: "日记", index: "目录", log: "记录", result: "成果" });
const WHO = Object.freeze({ user: "你", agent: "助手", dream: "夜里整理", system: "系统" });
const WHAT = Object.freeze({ create: "新建", append: "追加", replace: "改写", section: "改了一节", restore: "恢复", revert: "撤销" });
const CARE = Object.freeze({
  uncompiled: "外部来的，还没整理进笔记",
  broken_link: "链到了还不存在的笔记",
  orphan: "没有别的笔记链到它",
  duplicate: "标题重复",
  properties: "属性写得不对",
  large: "太长，只看了前面一部分",
  skipped: "笔记太多，有些没看",
});
const MAX_TEXT = 400000;
const SEARCH_LIMIT = 40;
const SEARCH_DELAY = 360;

// A server path is meaningful only for the desktop browser on the same machine.
// 只有实际从本机访问时，桌面端才可能打开服务返回的本地路径。
function localBrowser(doc) {
  const origin = doc.location?.origin;
  if (!origin) return false;
  try {
    const url = new URL(origin);
    return ["http:","https:"].includes(url.protocol) && ["localhost","127.0.0.1","[::1]"].includes(url.hostname);
  } catch { return false; }
}
function localNoteLink(root, note) {
  if (!root || typeof note.obsidian !== "string" || !/^obsidian:\/\/open\?path=[^\s&#]+$/.test(note.obsidian)) return null;
  if (/[\\\u0000-\u001f]/.test(note.path) || note.path.split("/").some(part => !part || part === "." || part === "..")) return null;
  try {
    const path = decodeURIComponent(note.obsidian.slice("obsidian://open?path=".length)).replaceAll("\\","/");
    const expected = root.replaceAll("\\","/").replace(/\/$/,"") + "/" + note.path;
    return path === expected ? note.obsidian : null;
  } catch { return null; }
}

/** A note's text without the properties block at the top.  一条笔记的文本，去掉了顶部的属性块。 */
export function bodyOf(text) {
  const value = String(text || "");
  const match = /^---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*(?:\r?\n|$)/.exec(value);
  return match ? value.slice(match[0].length) : value;
}

/** `[[张三|老张]]` reads as 「老张」: a link by name, which the list below the note makes usable. */
export function withLinksShown(text) {
  // No class below takes a `[`: text with many unclosed `[[` would otherwise be rescanned to its end from each one.
  // 下面的任何字符类都不接受 `[`：一段有很多没闭合的 `[[` 的文本，否则会从每一个 `[[` 处，各自重新
  // 扫描到末尾。
  return String(text || "").replace(/!?\[\[([^[\]\n|#]+)(?:#[^[\]\n|]*)?(?:\|([^[\]\n]+))?\]\]/g, (_all, target, alias) => `「${(alias || target).trim()}」`);
}

// Render aliases only in prose. A code sample and its copy action must agree with the file.
// 仅在正文里展开双链别名。代码示例和复制结果保持原样。
function showAliases(root) {
  for (const child of root.childNodes || root.children) {
    if (child.nodeType === 3) {
      if (child.data.includes("[[")) child.data = withLinksShown(child.data);
    } else if (child.nodeType === 1 && !["PRE", "CODE", "BUTTON"].includes(child.tagName)) showAliases(child);
  }
}

/**
 * Where a new note goes: a bare name lands in `wiki/`, a path is taken as written.
 *
 * 一条新笔记放在哪里：只有名字，就放进 `wiki/`；是路径，就按写的样子用。
 */
export function notePath(input) {
  let value = String(input || "").trim().replaceAll("\\", "/").replace(/^\/+/, "");
  if (!value) throw new Error("给这篇笔记起个名字。");
  if (value.split("/").some(part => !part || part.startsWith(".")) || /[\[\]#^]/.test(value)) {
    throw new Error("请填写有效的笔记名。文件夹用 / 分隔，名称不能以点开头或包含 [ ] # ^。");
  }
  if (!value.includes("/")) value = `wiki/${value}`;
  return /\.md$/i.test(value) ? value : `${value}.md`;
}

/**
 * The folders on the way to `folder`, for the line above the list.
 *
 * 通往 `folder` 路上的各级文件夹，用于列表上面的那一行。
 */
export function trailOf(folder) {
  const parts = String(folder || "").split("/").filter(Boolean);
  return parts.map((name, index) => ({ name: index === 0 ? AREAS[name] || name : name, folder: parts.slice(0, index + 1).join("/") }));
}

export function areaLabel(name) {
  return AREAS[name] || name;
}

/** One calm sentence about what is in the folder.  一句平静的话，说明文件夹里有什么。 */
export function statusLine(status) {
  if (!status?.enabled) return "知识库没有打开。";
  if (!status.notes) return "知识库还是空的。";
  const parts = [`${status.notes} 篇笔记`];
  if (status.backlog) parts.push(`${status.backlog} 篇外部来的资料等着整理`);
  return parts.join(" · ");
}

export function issueCount(status) {
  return Object.entries(status?.issues || {}).filter(([kind]) => kind !== "skipped").reduce((sum, [, count]) => sum + count, 0);
}

export const careLabel = (kind) => CARE[kind] || kind;
export const whoLabel = (actor) => WHO[actor] || "系统";
export const whatLabel = (action) => WHAT[action] || "改了";

export function kindLabel(note) {
  if (TYPES[note.type]) return TYPES[note.type];
  const area = String(note.path || "").split("/")[0];
  return area === "wiki" ? "" : AREAS[area] || "";
}

const stamp = (value) => {
  const seconds = Number(value);
  if (!seconds) return "";
  const date = new Date(seconds > 1e12 ? seconds : seconds * 1000);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString("zh-CN", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
};

export function createVaultUI({ api, getContext, notice, describe = (error) => error?.message || "没做成，再试一次。", document: doc = globalThis.document, confirm: ask = globalThis.confirm, copy = (text) => globalThis.navigator?.clipboard?.writeText(text) }) {
  const get = (id) => doc.getElementById(id);
  const context = () => getContext() || {};
  const canWrite = () => ["owner", "member"].includes(context().me?.role) && state.status?.enabled !== false;
  const visible = () => !context().tab || context().tab === "knowledge";
  const key = () => [context().epoch, context().space, context().me?.principal?.id, context().me?.role,
    context().me?.principal?.authz_version, state.generation].join(":");
  const state = {
    folder: "", query: "", returnFolder: "", status: null, note: null, mode: "empty",
    listing: "", location: "", reads: 0, noteReads: 0, careReads: 0, historyReads: 0,
    generation: 0, care: null, previous: [], opener: null, emptyRoot: false,
  };
  const searchField = get("knowledge-search");
  const list = get("knowledge-list");
  const panel = get("vault-note");
  let typing = 0, composing = false, pendingSearch = null;
  const icon = name => createProductIcon(doc, name);

  const node = (tag, text = "", className = "") => {
    const element = doc.createElement(tag);
    if (text) element.textContent = String(text);
    if (className) element.className = className;
    return element;
  };
  const button = (text, className = "ghost", type = "button") => {
    const element = node("button", text, className);
    element.type = type;
    return element;
  };
  const act = action => {
    const where = key();
    return Promise.resolve().then(() => where === key() && action()).catch(error => {
      if (where === key() && error?.name !== "AbortError") notice(describe(error), true);
    });
  };
  const onClick = (control, action) => {
    const where = key();
    control.addEventListener("click", event => {
      if (where === key() && control.isConnected !== false && !control.disabled) action(event);
    });
  };
  const focus = (item, scroll = false) => {
    if (!visible()) return;
    item?.focus?.({ preventScroll: true });
    if (scroll) item?.scrollIntoView?.({ block: "nearest" });
  };
  function message(text = "", retry = false) {
    const box = get("vault-message");
    if (!retry && box.textContent === text && box.hidden === !text) return;
    box.hidden = !text;
    box.classList.toggle("error", retry);
    box.textContent = text;
    if (retry) {
      const again = button("重试");
      onClick(again, () => act(() => load()));
      box.append(again);
    }
  }
  async function copyText(value, control) {
    const result = copy(value);
    if (!result) throw new Error("无法访问剪贴板，请选中文字手动复制。");
    await result;
    control.textContent = "已复制";
  }
  const params = (values) => Object.entries(values).filter(([, value]) => value).map(([name, value]) => `${name}=${encodeURIComponent(value)}`).join("&");

  // ---- the page around the note ---------------------------------------------------------
  // ---- 笔记周围的页面 ----
  function showOff() {
    clear();
    state.status = { enabled: false };
    get("vault-status").textContent = statusLine({ enabled: false });
    get("knowledge-list").replaceChildren(node("p", "在设置里把 [vault] 的 enabled 打开，就能用。", "empty"));
    get("vault-trail").replaceChildren();
    get("vault-care").hidden = true;
    get("vault-howto").hidden = true;
    get("knowledge-new").disabled = true;
    get("knowledge-new").hidden = true;
    get("knowledge-search-form").hidden = true;
    get("knowledge-empty-editor").hidden = true;
  }

  function renderStatus(status) {
    if (!localBrowser(doc)) status = { ...status, root: null };
    const same = state.status?.enabled && state.status.root === status.root;
    state.status = status;
    const statusNode = get("vault-status");
    const line = statusLine(status);
    if (statusNode.textContent !== line) statusNode.textContent = line;
    statusNode.hidden = !status.notes || Boolean(state.query || state.folder);
    get("knowledge-new").disabled = !canWrite();
    get("knowledge-new").hidden = !canWrite();
    get("knowledge-search-form").hidden = false;
    const care = get("vault-care");
    const count = issueCount(status);
    care.hidden = !count;
    get("vault-care-summary").textContent = count ? `整理建议（${count}）` : "整理建议";
    if (!count) { care.open = false; state.care = null; get("vault-care-list").replaceChildren(); }
    const howto = get("vault-howto");
    howto.hidden = false;
    if (same) return;
    howto.open = false;
    get("vault-howto-summary").textContent = status.root ? "在 Obsidian 里打开" : "存储位置";
    const body = get("vault-howto-body");
    const lines = [node("p", status.root
      ? "在 Obsidian 里选择「打开文件夹作为仓库」，使用下面的 Obsidian 仓库路径。"
      : "这个空间的笔记放在服务器上。", "muted")];
    if (status.root) {
      const path = node("code", status.root, "vault-path");
      const toggle = button("显示路径");
      path.hidden = true;
      toggle.setAttribute("aria-expanded", "false");
      onClick(toggle, () => {
        path.hidden = !path.hidden;
        toggle.textContent = path.hidden ? "显示路径" : "隐藏路径";
        toggle.setAttribute("aria-expanded", String(!path.hidden));
      });
      const copyButton = button("复制路径", "ghost");
      onClick(copyButton, () => act(() => copyText(status.root, copyButton)));
      const actions = node("div", "", "actions");
      actions.append(toggle, copyButton);
      lines.push(path, actions);
    }
    body.replaceChildren(...lines);
  }

  function renderTrail() {
    const trail = get("vault-trail");
    const items = [];
    if (state.query) {
      items.push(node("span", `搜索「${state.query}」`, "vault-here"));
      const clear = button("清除", "ghost vault-step");
      onClick(clear, () => act(() => search("")));
      items.push(clear);
    } else {
      const steps = [{ name: "全部", folder: "" }, ...trailOf(state.folder)];
      for (const [index, step] of steps.entries()) {
        if (index) items.push(icon("chevron"));
        if (index === steps.length - 1) {
          const here = node("span", step.name, "vault-here");
          here.setAttribute("aria-current", "location");
          items.push(here);
        } else {
          const item = button(step.name, "ghost vault-step");
          onClick(item, () => act(() => browse(step.folder)));
          items.push(item);
        }
      }
      if (state.status?.notes && !state.folder) {
        const pinned = node("span", "", "vault-pinned");
        for (const [path, name] of PINNED) {
          const item = button(name, "ghost vault-step");
          item.dataset.path = path;
          onClick(item, () => act(() => open(path, { opener: item })));
          pinned.append(item);
        }
        items.push(pinned);
      }
    }
    trail.replaceChildren(...items);
  }

  function excerpt(tag, value, className) {
    const target = node(tag, "", className);
    const text = String(value || "");
    const term = state.query.startsWith("#") ? "" : state.query.split(/\s+/)[0];
    const index = term ? text.toLowerCase().indexOf(term.toLowerCase()) : -1;
    if (index < 0) target.textContent = text;
    else target.append(text.slice(0, index), node("mark", text.slice(index, index + term.length)), text.slice(index + term.length));
    return target;
  }

  function renderList(listing) {
    const signature = JSON.stringify([state.folder, state.query, state.status?.notes, listing.folders, listing.notes]);
    const isSearch = Boolean(state.query);
    const count = listing.notes?.length || 0;
    const empty = !count && !listing.folders?.length;
    state.emptyRoot = empty && !isSearch && !state.folder;
    get("knowledge-empty-editor").hidden = !state.emptyRoot || state.mode !== "empty";
    get("vault-status").hidden = !state.status?.notes || Boolean(isSearch || state.folder);
    message(isSearch && count ? count >= SEARCH_LIMIT ? `仅显示前 ${SEARCH_LIMIT} 篇` : `${count} 篇匹配` : "");
    if (signature === state.listing) {
      for (const time of list.querySelectorAll?.("time") || []) {
        const label = agoLabel(Number(time.dataset.updated), Date.now() / 1000) || time.title;
        if (time.textContent !== label) time.textContent = label;
      }
      highlight();
      return;
    }
    const location = JSON.stringify([state.folder, state.query, Boolean(state.status?.notes)]);
    if (state.location !== location) renderTrail();
    state.location = location;
    state.listing = signature;
    const focused = list.contains?.(doc.activeElement) ? doc.activeElement?.dataset : null;
    const rows = [];
    for (const folder of listing.folders || []) {
      const row = button("", "document-link vault-folder");
      const name = state.folder ? folder.name : areaLabel(folder.name);
      row.dataset.folder = `${state.folder ? `${state.folder}/` : ""}${folder.name}`;
      row.setAttribute("aria-label", `${name}，文件夹，${folder.count} 篇`);
      row.append(icon("folder"), node("span", name, "vault-name"), node("span", String(folder.count), "vault-count"), icon("chevron"));
      onClick(row, () => act(() => browse(row.dataset.folder)));
      rows.push(row);
    }
    for (const entry of listing.notes || []) {
      const row = button("", "document-link vault-row");
      row.dataset.path = entry.path;
      row.title = entry.path;
      const head = node("span", "", "vault-line");
      head.append(excerpt("span", entry.title || entry.path, "vault-name"));
      const kind = kindLabel(entry);
      if (kind) head.append(node("span", kind, "badge"));
      if (entry.outside) head.append(node("span", "外部来的", "badge"));
      if (entry.private) head.append(node("span", "私密", "badge"));
      const copy = node("span", "", "vault-copy");
      copy.append(head);
      if (entry.summary) copy.append(excerpt("span", entry.summary, "vault-summary"));
      if (isSearch) copy.append(node("span", entry.path, "vault-result-path"));
      row.append(icon(entry.private ? "lock" : "file"), copy);
      if (entry.updated) {
        const when = node("time", agoLabel(Number(entry.updated), Date.now() / 1000) || stamp(entry.updated));
        when.dataset.updated = String(entry.updated);
        when.title = stamp(entry.updated);
        row.append(when);
      }
      onClick(row, () => act(() => open(entry.path, { opener: row })));
      rows.push(row);
    }
    if (empty) {
      const box = node("div", "", "empty vault-empty");
      box.append(icon(isSearch ? "search" : state.folder ? "folder" : "knowledge"));
      box.append(node("h3", isSearch ? "没有找到匹配的笔记" : state.folder ? "这个文件夹里还没有笔记" : "还没有笔记"));
      if (isSearch) {
        const edit = button("修改搜索词");
        onClick(edit, focusSearch);
        box.append(edit);
      }
      rows.push(box);
    }
    list.replaceChildren(...rows);
    highlight();
    if (focused) focus(rows.find(row => focused.path ? row.dataset.path === focused.path : row.dataset.folder === focused.folder));
  }

  function highlight() {
    const path = state.note?.path || "";
    for (const row of list.children) {
      if (!row.dataset?.path) continue;
      const selected = row.dataset.path === path;
      row.classList.toggle("selected", selected);
      if (selected) row.setAttribute("aria-current", "true"); else row.removeAttribute("aria-current");
    }
  }

  async function load({ listingOnly = false } = {}) {
    const serial = ++state.reads;
    const where = key();
    const current = () => serial === state.reads && where === key();
    pendingSearch?.abort();
    pendingSearch = listingOnly ? new AbortController() : null;
    const signal = pendingSearch?.signal;
    const changed = state.location !== JSON.stringify([state.folder, state.query, Boolean(state.status?.notes)]);
    if (changed || !state.listing) {
      list.replaceChildren();
      state.listing = "";
      state.emptyRoot = false;
      get("knowledge-empty-editor").hidden = true;
      message(state.query ? "正在搜索…" : "正在读取笔记…");
    }
    list.setAttribute("aria-busy", "true");
    try {
      if (!listingOnly || !state.status?.enabled) {
        const status = await api("/api/v3/vault", { signal });
        if (!current()) return;
        if (!status.enabled) { showOff(); return; }
        renderStatus(status);
      }
      const tag = state.query.startsWith("#") ? state.query.slice(1) : "";
      const listing = await api(`/api/v3/vault/notes?${params({ folder: state.folder, q: tag ? "" : state.query, tag })}`, { signal });
      if (!current()) return;
      renderList(listing);
    } catch (error) {
      if (!current() || error?.name === "AbortError") return;
      message(state.query ? "搜索失败" : "暂时无法更新笔记", true);
      throw error;
    } finally {
      if (current()) {
        list.removeAttribute("aria-busy");
        pendingSearch = null;
      }
    }
    if (!listingOnly) {
      if (get("vault-care").open) await loadCare();
      if (current()) await refreshNote();
    }
  }

  /**
   * What an agent wrote into the open note a moment ago shows without reopening it.
   *
   * 一个智能体刚才写进当前打开的笔记里的内容，不用重新打开就能显示出来。
   */
  async function refreshNote() {
    const note = state.note;
    if (!note || state.mode !== "view") return;
    const serial = state.noteReads;
    const where = key();
    let data;
    try {
      data = await api(`/api/v3/vault/note?${params({ path: note.path })}`);
    } catch (error) {
      if (error?.status !== 404) throw error;
      if (serial === state.noteReads && where === key() && state.note === note && state.mode === "view") {
        notice("这篇笔记已经不在了。");
        emptyPane(true);
      }
      return;
    }
    if (serial !== state.noteReads || where !== key() || state.note !== note || state.mode !== "view") return;
    if (data?.note?.path !== note.path || typeof data.note.text !== "string") throw new Error("未能核对这篇笔记。");
    if (data.note.rev !== note.rev || data.note.generated !== note.generated ||
        localNoteLink(state.status?.root, data.note) !== note.obsidian) show(data.note, { quiet: true });
  }

  function clearTyping() {
    if (typing) clearTimeout(typing);
    typing = 0;
  }

  async function browse(folder) {
    clearTyping();
    const from = state.folder;
    state.query = state.returnFolder = searchField.value = "";
    state.folder = folder;
    await load({ listingOnly: true });
    if (folder === state.folder && !state.query) {
      focus([...list.children].find(row => row.dataset.folder === from) || list.children[0] || searchField, true);
    }
  }

  async function search(query) {
    clearTyping();
    const phrase = String(query || "").trim();
    if (phrase && !state.query) state.returnFolder = state.folder;
    if (!phrase && state.query) state.folder = state.returnFolder;
    if (phrase) state.folder = "";
    state.query = phrase;
    if (!phrase || searchField.value.trim() !== phrase) searchField.value = phrase;
    await load({ listingOnly: true });
  }

  function queueSearch(event) {
    clearTyping();
    if (event?.isComposing || composing || !visible()) return;
    const where = key();
    const text = searchField.value;
    if (text.trim() === state.query) return;
    typing = setTimeout(() => {
      typing = 0;
      if (where === key() && visible() && !composing && text === searchField.value) act(() => search(text));
    }, SEARCH_DELAY);
  }

  function focusSearch() {
    if (!visible() || state.status?.enabled === false) return false;
    // A phone shows one pane at a time. Keep an active editor until its owner closes it.
    // 手机上一次只显示一个面板。编辑中的笔记留到本人主动关闭。
    if (searchField.getClientRects?.().length === 0) {
      if (editor()) return false;
      if (state.mode === "view") emptyPane();
    }
    focus(searchField, true);
    searchField.select?.();
    return true;
  }

  function navigateRows(event) {
    if (event.isComposing || event.keyCode === 229 || event.defaultPrevented || composing ||
        event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const fromField = event.target === searchField;
    if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key) ||
        (fromField && (["Home", "End"].includes(event.key) || state.query !== searchField.value.trim()))) return;
    const rows = [...list.children].filter(row => row.tagName === "BUTTON");
    if (!rows.length) return;
    const current = rows.indexOf(event.target);
    if (!fromField && current < 0) return;
    event.preventDefault();
    if (!fromField && current === 0 && event.key === "ArrowUp") { focus(searchField, true); return; }
    const index = event.key === "Home" ? 0 : event.key === "End" ? rows.length - 1 :
      event.key === "ArrowDown" ? current + 1 : fromField ? rows.length - 1 : current - 1;
    focus(rows[Math.min(rows.length - 1, index)], true);
  }

  async function loadCare() {
    const where = key();
    const serial = ++state.careReads;
    const data = await api("/api/v3/vault/lint");
    if (where !== key() || serial !== state.careReads || !get("vault-care").open) return;
    if (JSON.stringify(data) === JSON.stringify(state.care)) return;
    const rows = [];
    for (const issue of data.issues || []) {
      const row = issue.path ? button("", "document-link vault-issue") : node("div", "", "vault-issue");
      row.append(node("span", issue.path || "整个知识库", "vault-name"), node("span", `${careLabel(issue.kind)}${issue.detail && issue.kind !== "orphan" && issue.kind !== "uncompiled" ? `：${issue.detail}` : ""}`, "vault-summary"));
      if (issue.path) onClick(row, () => act(() => open(issue.path, { opener: row })));
      rows.push(row);
    }
    if (!rows.length) rows.push(node("p", "没有待整理的笔记。", "empty"));
    get("vault-care-list").replaceChildren(...rows);
    state.care = data;
  }

  // ---- one note ---------------------------------------------------------------------------
  // ---- 一条笔记 ----
  const editor = () => get("vault-note").querySelector?.("form") || null;

  /**
   * True when it is fine to put something else where the note is being written.
   *
   * 当可以在正在写的笔记所在的位置放别的东西时，返回 true。
   */
  async function mayLeave() {
    const form = editor();
    if (!form) return true;
    if (form.dataset.busy) { notice("正在保存，等保存完再切换。"); return false; }
    if (!form.dataset.dirty) return true;
    const where = key();
    const discard = await ask("这篇有还没保存的修改，继续会放弃它们。", "放弃修改");
    return discard && where === key() && form === editor() && !form.dataset.busy;
  }

  function emptyPane(restore = false) {
    const path = state.note?.path;
    const opener = state.opener;
    state.noteReads++;
    state.note = state.opener = null;
    state.previous = [];
    state.mode = "empty";
    panel.hidden = true;
    panel.removeAttribute("aria-busy");
    panel.replaceChildren();
    get("knowledge-empty-editor").hidden = !state.emptyRoot;
    get("panel-knowledge").dataset.mode = "empty";
    highlight();
    if (restore) {
      const row = [...list.children].find(item => item.dataset?.path === (opener?.dataset?.path || path));
      focus(row || (opener?.isConnected ? opener : null) || searchField, true);
    }
  }

  function pane(children, { quiet = false } = {}) {
    const active = panel.contains(doc.activeElement) ? doc.activeElement : null;
    const scroll = panel.scrollTop;
    panel.replaceChildren(...children.filter(Boolean));
    panel.hidden = false;
    panel.removeAttribute("aria-busy");
    get("panel-knowledge").dataset.mode = state.mode;
    get("knowledge-empty-editor").hidden = true;
    if (quiet) {
      panel.scrollTop = scroll;
      if (active) {
        const target = [...(panel.querySelectorAll?.("button, a") || [])].find(item => item.textContent === active.textContent);
        focus(target || panel.querySelector("h2"));
      }
      return;
    }
    panel.scrollTop = 0;
    focus(panel.querySelector("h2"));
    if (visible() && panel.getBoundingClientRect?.().top < 64) panel.scrollIntoView?.({ block: "start" });
  }

  function heading(title, path, ...actions) {
    const head = node("div", "", "editor-heading");
    const copy = node("div", "", "vault-title");
    const name = node("h2", title);
    name.tabIndex = -1;
    copy.append(name);
    if (path) copy.append(node("p", path, "muted vault-where"));
    const bar = node("div", "", "vault-actions");
    bar.append(...actions);
    head.append(copy, bar);
    return head;
  }

  function backToList() {
    if (editor()) return;
    emptyPane(true);
  }

  function chips(title, items, onPick) {
    if (!items.length) return null;
    const section = node("section", "", "vault-links");
    section.append(node("h3", title));
    const row = node("div", "", "vault-chips");
    for (const item of items) {
      const chip = onPick ? button(item.title, "ghost vault-chip") : node("span", item.title, "muted");
      if (item.path) chip.title = item.path;
      if (onPick) onClick(chip, () => act(() => onPick(item)));
      row.append(chip);
    }
    section.append(row);
    return section;
  }

  function markdown(source, title = "") {
    const body = node("div", "", "vault-body md");
    const text = bodyOf(source).trim();
    const first = /^#\s+([^\r\n]+)(?:\r?\n|$)/.exec(text);
    const content = first && first[1].trim() === title ? text.slice(first[0].length).trim() : text;
    if (content) {
      const rendered = renderMarkdown(doc, content);
      if (content.includes("[[")) showAliases(rendered);
      if (!/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u.test(content)) {
        body.dataset.width = "latin";
      }
      body.append(rendered);
    } else body.append(node("p", "还没有正文。", "muted"));
    for (const control of body.querySelectorAll?.("[data-copy]") || []) {
      onClick(control, () => act(() => {
        const code = control.closest(".code")?.querySelector("pre code");
        if (code) return copyText(code.textContent, control);
      }));
    }
    if (content.length > MAX_CHARS) {
      const raw = node("details", "", "inline-compose");
      raw.append(node("summary", "查看完整 Markdown"), node("pre", source));
      body.append(raw);
    }
    return body;
  }

  function show(note, { quiet = false } = {}) {
    note = { ...note, obsidian: localNoteLink(state.status?.root, note) };
    state.note = note;
    state.mode = "view";
    const actions = [];
    const close = button("关闭", "ghost vault-close");
    close.setAttribute("aria-label", "关闭这篇笔记，返回笔记列表");
    onClick(close, backToList);
    actions.push(close);
    if (state.previous.length) {
      const previous = button("返回上篇");
      onClick(previous, () => act(() => open(state.previous.at(-1), { back: true })));
      actions.push(previous);
    }
    if (note.obsidian) {
      const link = node("a", "在 Obsidian 打开", "button ghost");
      link.setAttribute("href", note.obsidian);
      actions.push(link);
    }
    const history = button("历史");
    onClick(history, () => act(showHistory));
    actions.push(history);
    if (canWrite() && !note.generated && note.rev) {
      const edit = button("编辑", "primary");
      onClick(edit, startEdit);
      actions.push(edit);
    }
    const badges = node("div", "", "vault-badges");
    for (const text of [kindLabel(note), note.outside ? "外部来的" : "", note.generated ? "自动生成 · 只读" : !canWrite() ? "只读" : "", note.status]) {
      if (text) badges.append(node("span", text, "badge"));
    }
    for (const tag of note.tags || []) {
      const link = button(`#${tag}`, "ghost vault-tag");
      link.setAttribute("aria-label", `查找标签 #${tag}`);
      onClick(link, () => act(async () => {
        focusSearch();
        await search(`#${tag}`);
      }));
      badges.append(link);
    }
    if (note.updated) badges.append(node("time", stamp(note.updated)));
    const follow = item => open(item.path, { follow: true });
    const missing = (note.missing || []).map(name => ({ title: name }));
    pane([
      heading(note.title || note.path, note.path, ...actions),
      badges,
      markdown(note.text, note.title),
      chips("相关笔记", note.outgoing || [], follow),
      chips("待创建", missing, canWrite() ? item => startNew(item.title) : null),
      chips("引用这篇笔记", note.backlinks || [], follow),
    ], { quiet });
    highlight();
  }

  async function open(path, { force = false, opener = null, follow = false, back = false } = {}) {
    if (!path || !context().me || state.status?.enabled === false) return;
    const where = key();
    if (!force && !await mayLeave()) return;
    if (where !== key()) return;
    const serial = ++state.noteReads;
    const previous = state.note?.path;
    const current = () => serial === state.noteReads && where === key();
    panel.setAttribute("aria-busy", "true");
    try {
      const data = await api(`/api/v3/vault/note?${params({ path })}`);
      if (!current()) return;
      if (data?.note?.path !== path.normalize("NFC") || typeof data.note.text !== "string") throw new Error("无法核对这篇笔记，请重试。");
      if (back) state.previous.pop();
      else if (follow && previous && previous !== data.note.path) state.previous = [...state.previous.slice(-19), previous];
      else if (!force && !follow) { state.previous = []; state.opener = opener; }
      show(data.note);
    } catch (error) {
      if (!current() || error?.name === "AbortError") return;
      throw error;
    } finally {
      if (current()) panel.removeAttribute("aria-busy");
    }
  }

  // ---- writing ----------------------------------------------------------------------------
  function writer({ isNew, note, text, name }) {
    const element = node("form", "", "vault-form");
    const where = key();
    const current = () => key() === where && element === editor() && canWrite();
    element.autocomplete = "off";
    const fields = [];
    let nameInput = null;
    if (isNew) {
      nameInput = node("input");
      Object.assign(nameInput, { name: "name", type: "text", required: true, maxLength: 200, value: name || "", placeholder: "笔记名或文件夹/笔记名" });
      const label = node("label", "名称");
      label.append(nameInput);
      fields.push(label);
    }
    const area = node("textarea");
    Object.assign(area, { name: "text", rows: 16, maxLength: MAX_TEXT, value: text, placeholder: "写点什么… 支持 Markdown 和 [[双链]]" });
    area.required = true;
    area.setAttribute("aria-keyshortcuts", "Meta+S Control+S");
    const label = node("label", isNew ? "正文" : "Markdown 全文", "vault-content");
    label.append(area);
    const preview = node("div", "", "vault-preview");
    preview.hidden = true;
    fields.push(label, preview);
    const hint = node("p", "", "hint vault-conflict");
    hint.setAttribute("role", "alert");
    hint.hidden = true;
    const save = button("保存", "primary", "submit");
    save.title = "保存 (⌘ / Ctrl S)";
    const cancel = button("放弃", "ghost");
    const fresh = button("载入最新", "ghost");
    fresh.hidden = true;
    const copyDraft = button("复制草稿");
    copyDraft.hidden = true;
    const draft = node("span", "", "vault-draft");
    const toggle = button("预览");
    toggle.setAttribute("aria-pressed", "false");
    const actions = node("div", "", "actions vault-write-actions");
    actions.append(draft, toggle, cancel, save);
    const conflicts = node("div", "", "actions vault-conflict-actions");
    conflicts.append(copyDraft, fresh);
    element.append(actions, hint, conflicts, ...fields);

    function paintDraft() {
      const dirty = area.value !== text || (isNew && nameInput.value !== (name || ""));
      if (dirty) element.dataset.dirty = "1"; else delete element.dataset.dirty;
      draft.textContent = dirty ? "未保存" : "";
      copyDraft.textContent = "复制草稿";
    }

    function showPreview(on) {
      if (!current() || element.dataset.busy) return;
      toggle.textContent = on ? "继续编辑" : "预览";
      toggle.setAttribute("aria-pressed", String(on));
      label.hidden = on;
      preview.hidden = !on;
      if (on) {
        preview.replaceChildren(markdown(area.value));
        preview.tabIndex = -1;
        focus(preview, true);
      } else {
        preview.replaceChildren();
        focus(area, true);
      }
    }

    const discard = async () => {
      if (!await mayLeave() || !current()) return;
      state.noteReads++;
      if (note) show(note); else emptyPane(true);
    };
    onClick(toggle, () => showPreview(preview.hidden));
    onClick(copyDraft, () => act(() => copyText(area.value, copyDraft)));
    area.addEventListener("invalid", () => { if (!preview.hidden) showPreview(false); });
    element.addEventListener("input", () => {
      // A later keystroke protects the new text from an earlier navigation request.
      // 确认切换后继续编辑时，迟到的读取不能覆盖新增的文字。
      state.noteReads++;
      panel.removeAttribute("aria-busy");
      paintDraft();
    });
    element.addEventListener("keydown", event => {
      if (event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "s") {
        event.preventDefault();
        if (!element.dataset.busy) element.requestSubmit?.(save);
      } else if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation?.();
        if (!preview.hidden) showPreview(false); else act(discard);
      }
    });
    onClick(cancel, () => act(discard));
    onClick(fresh, () => act(async () => {
      if (!current() || !note || element.dataset.busy) return;
      if (!await ask("载入最新版本会丢弃当前草稿。", "载入最新") || !current()) return;
      await open(note.path, { force: true });
    }));
    element.addEventListener("submit", event => {
      event.preventDefault();
      if (!current() || element.dataset.busy) return;
      state.noteReads++;
      element.dataset.busy = "1";
      element.setAttribute("aria-busy", "true");
      draft.textContent = "正在保存…";
      const controls = [save, cancel, fresh, copyDraft, toggle, area, ...(nameInput ? [nameInput] : [])];
      for (const control of controls) control.disabled = true;
      act(async () => {
        try {
          const path = isNew ? notePath(nameInput.value) : note.path;
          if (!area.value.trim()) throw new Error("请先填写正文。");
          if (!isNew && (!note.rev || note.generated)) throw new Error("无法确认笔记版本，请重新打开。");
          const body = isNew ? { path, text: area.value, mode: "create" } : { path, text: area.value, mode: "replace", rev: note.rev };
          const saved = await api("/api/v3/vault/note", { method: "POST", body });
          if (!current()) return;
          if (!saved?.note?.rev || saved.note.path !== path.normalize("NFC") || typeof saved.note.text !== "string") {
            throw new Error("尚未确认保存结果。草稿已保留，请先刷新核对。");
          }
          delete element.dataset.dirty;
          notice(saved.notice || "保存好了。");
          show(saved.note);
        } catch (error) {
          if (!current()) return;
          if (error?.status === 409) {
            hint.textContent = isNew ? "该名称已被使用，请修改名称再保存。" : "这篇刚刚在别处被改过。载入最新版本前可先复制草稿。";
            hint.hidden = false;
            fresh.hidden = isNew;
            copyDraft.hidden = false;
            hint.tabIndex = -1;
            focus(hint, true);
            return;
          }
          throw error;
        } finally {
          delete element.dataset.busy;
          element.removeAttribute("aria-busy");
          for (const control of controls) control.disabled = false;
          if (current()) paintDraft();
        }
        await load();
      });
    });
    return element;
  }

  function startEdit() {
    const note = state.note;
    if (!note || state.mode !== "view" || !canWrite() || note.generated || !note.rev) return;
    state.noteReads++;
    state.mode = "edit";
    pane([heading(note.title || note.path, note.path), writer({ isNew: false, note, text: note.text })]);
    focus(panel.querySelector("textarea"), true);
  }

  async function startNew(name = "") {
    const where = key();
    if (!canWrite() || !await mayLeave() || !canWrite() || where !== key()) return;
    state.noteReads++;
    state.previous = [];
    state.opener = get("knowledge-new");
    state.note = null;
    state.mode = "new";
    const initial = name || (state.folder ? state.folder + "/" : "");
    pane([heading("新笔记", ""), writer({ isNew: true, text: "", name: initial })]);
    const field = panel.querySelector("input");
    focus(field, true);
    field?.setSelectionRange?.(initial.length, initial.length);
    highlight();
  }

  // ---- looking back -----------------------------------------------------------------------
  // ---- 回顾 ----
  function closeHistory() {
    state.historyReads++;
    const dialog = get("knowledge-history-dialog");
    if (dialog.open) dialog.close();
    get("knowledge-history-list").replaceChildren();
    get("knowledge-history-title").textContent = "笔记历史";
  }

  async function showHistory() {
    const note = state.note;
    if (!note || state.mode !== "view") return;
    const where = key(), serial = ++state.historyReads;
    const current = () => key() === where && serial === state.historyReads && state.mode === "view" && state.note?.path === note.path;
    const dialog = get("knowledge-history-dialog");
    const history = get("knowledge-history-list");
    const data = await api(`/api/v3/vault/history?${params({ path: note.path })}`);
    if (!current() || !visible()) return;
    if (data.path && data.path !== note.path) throw new Error("无法确认历史记录所属的笔记。");
    get("knowledge-history-title").textContent = `「${note.title || note.path}」的历史`;
    const rows = [];
    for (const version of data.versions || []) {
      const details = node("details");
      const when = new Date(version.created_at * 1000).toLocaleString("zh-CN");
      details.append(node("summary", `${when} · ${whoLabel(version.actor)}${whatLabel(version.action)}`));
      details.append(node("pre", version.restorable ? version.text || "（改之前是空的）" : "（这是新建的，之前没有内容）"));
      if (version.truncated) details.append(node("p", "仅显示开头部分。恢复会使用整个版本。", "hint"));
      if (version.restorable && canWrite() && !note.generated && note.rev && Number.isSafeInteger(version.id) && version.id > 0) {
        const restore = button("恢复到改之前", "ghost");
        const feedback = node("p", "", "hint vault-conflict");
        feedback.setAttribute("role", "alert");
        feedback.hidden = true;
        onClick(restore, () => {
          if (restore.disabled || !current() || !dialog.open || !canWrite()) return;
          restore.disabled = true;
          act(async () => {
            try {
              if (!await ask(`将「${note.title || note.path}」替换为 ${when} 改动前的全文。当前内容将保留在历史里。`, "恢复笔记")) return;
              if (!current() || !dialog.open || !canWrite()) return;
              // Restore accepts only a version id. Re-read before replacing a changed note.
              // 恢复接口只接收版本号，操作前重新核对当前笔记，避免覆盖已知的新内容。
              const latest = await api(`/api/v3/vault/note?${params({ path: note.path })}`);
              if (!current() || !dialog.open || !canWrite()) return;
              if (latest.note?.path !== note.path || latest.note.rev !== note.rev || latest.note.generated || state.note.rev !== note.rev) {
                feedback.textContent = "笔记已变化，未恢复。请先关闭历史并刷新笔记。";
                feedback.hidden = false;
                return;
              }
              const result = await api("/api/v3/vault/restore", { method: "POST", body: { version_id: version.id } });
              if (!current()) return;
              if (result?.path !== note.path) throw new Error("未确认恢复结果，请刷新核对。");
              closeHistory();
              notice("已经恢复。");
              await open(note.path, { force: true });
              await load();
            } catch (error) {
              if (!current()) throw error;
              feedback.textContent = describe(error);
              feedback.hidden = false;
            } finally {
              restore.disabled = false;
            }
          });
        });
        details.append(restore, feedback);
      }
      rows.push(details);
    }
    if (!rows.length) rows.push(node("p", "还没有改动记录。", "empty"));
    if (rows.length === 20) rows.push(node("p", "仅显示最近 20 次改动。", "hint"));
    history.replaceChildren(...rows);
    if (!dialog.open) dialog.showModal();
  }

  function clear() {
    clearTyping();
    pendingSearch?.abort();
    pendingSearch = null;
    composing = false;
    state.generation++;
    state.reads++;
    state.careReads++;
    state.folder = state.returnFolder = state.query = "";
    state.status = state.care = null;
    state.emptyRoot = false;
    state.listing = state.location = "";
    searchField.value = "";
    list.replaceChildren();
    list.removeAttribute("aria-busy");
    for (const id of ["vault-trail", "vault-care-list", "vault-howto-body"]) get(id).replaceChildren();
    for (const id of ["vault-care", "vault-howto"]) {
      get(id).open = false;
      get(id).hidden = true;
    }
    get("vault-care-summary").textContent = "整理建议";
    get("vault-status").textContent = "";
    get("vault-status").hidden = false;
    get("knowledge-new").disabled = true;
    message();
    emptyPane();
    closeHistory();
  }

  function escape(event) {
    if (event.key !== "Escape" || event.isComposing || event.keyCode === 229 || composing || event.defaultPrevented) return;
    if (event.target === searchField || list.contains(event.target)) {
      event.preventDefault();
      if (searchField.value || state.query) {
        act(() => search(""));
        focus(searchField);
      } else if (event.target === searchField) searchField.blur?.();
      else if (state.folder) act(() => browse(state.folder.split("/").slice(0, -1).join("/")));
      else focus(searchField);
    } else if (state.mode === "view") {
      event.preventDefault();
      if (state.previous.length) act(() => open(state.previous.at(-1), { back: true }));
      else backToList();
    }
  }

  // ---- wiring -----------------------------------------------------------------------------
  get("knowledge-search-form").addEventListener("submit", event => {
    event.preventDefault();
    if (composing || event.isComposing || event.keyCode === 229) return;
    clearTyping();
    const query = searchField.value;
    act(async () => {
      await search(query);
      if (searchField.value.trim() !== query.trim() || doc.activeElement !== searchField) return;
      const first = [...list.children].find(row => row.tagName === "BUTTON");
      if (query.trim() && first) focus(first, true);
    });
  });
  searchField.addEventListener("compositionstart", () => { composing = true; clearTyping(); });
  searchField.addEventListener("compositionend", () => { composing = false; queueSearch(); });
  searchField.addEventListener("input", queueSearch);
  searchField.addEventListener("search", () => {
    if (!composing && !searchField.value && state.query) act(() => search(""));
  });
  searchField.addEventListener("keydown", navigateRows);
  list.addEventListener("keydown", navigateRows);
  get("panel-knowledge").addEventListener("keydown", escape);
  get("knowledge-new").addEventListener("click", () => act(() => startNew()));
  get("knowledge-history-close").addEventListener("click", closeHistory);
  get("knowledge-history-dialog").addEventListener("close", () => {
    if (!get("knowledge-history-dialog").open) {
      state.historyReads++;
      get("knowledge-history-list").replaceChildren();
      get("knowledge-history-title").textContent = "笔记历史";
    }
  });
  get("vault-care").addEventListener("toggle", () => { if (get("vault-care").open) act(loadCare); });

  return {
    load, open, search, startNew, startEdit, showHistory, focusSearch, backToList, state, closeHistory, clear,
    hasDraft() {
      const form = editor();
      return Boolean(form && (form.dataset.dirty || form.dataset.busy));
    },
  };
}
