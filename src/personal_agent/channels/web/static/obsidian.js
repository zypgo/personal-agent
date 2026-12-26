// Private workspace only. The service owns credentials, path policy and conditional writes.
// 仅本人空间。凭据、路径策略和条件写由服务端处理。正文与搜索词只留在本次面板。
import { createProductIcon } from "./product-shell.js";
import { taskLocale } from "./task-model.js";
import { MAX_CHARS, renderMarkdown } from "./md.js";
import { bodyOf } from "./vault.js";

const API = "/api/v3/obsidian";
const SOURCES = ["local", "remote"];
const REMOTE_SETTINGS = ["PA_OBSIDIAN_REMOTE_URL", "PA_OBSIDIAN_REMOTE_FOLDER", "PA_OBSIDIAN_REMOTE_TOKEN"];
const PAGES = ["list", "search", "backlinks", "tags", "tasks"];
const COPY = {
  owner: ["仅自己", "僅自己", "Only me", "自分のみ"],
  close: ["关闭", "關閉", "Close", "閉じる"],
  back: ["返回", "返回", "Back", "戻る"],
  source: ["笔记来源", "筆記來源", "Note source", "ノートの保存先"],
  local: ["服务器笔记库", "伺服器筆記庫", "Server vault", "サーバー保管庫"],
  remote: ["远程共享目录", "遠端共用目錄", "Remote folder", "リモート共有先"],
  configured: ["已配置", "已設定", "Configured", "設定済み"],
  unconfigured: ["未配置", "未設定", "Not configured", "未設定"],
  incomplete: ["配置不完整", "設定不完整", "Setup incomplete", "設定が不完全です"],
  disabled: ["未启用", "未啟用", "Disabled", "無効"],
  readOnly: ["只读", "唯讀", "Read only", "読み取り専用"],
  checked: ["读取成功", "讀取成功", "Read check passed", "読み取り成功"],
  how: ["如何连接", "如何連線", "How to connect", "接続方法"],
  enable: ["如何启用", "如何啟用", "How to enable", "有効にする方法"],
  serverSetup: ["在服务器上启用 [vault]，将 Markdown 笔记库指向持久化目录。", "在伺服器啟用 [vault]，將 Markdown 筆記庫指向持久化目錄。", "Enable [vault] on the server and point it to a persistent Markdown folder.", "サーバーで [vault] を有効にし、Markdown 用の永続ディレクトリを指定します。"],
  remoteSetup: ["在部署端设置受信任的 HTTPS 网关、独立共享目录和令牌。默认只读。请勿在网页粘贴凭据。", "在部署端設定信任的 HTTPS 閘道、獨立共用目錄和權杖。預設唯讀。請勿在網頁貼上憑證。", "On the server, set a trusted HTTPS gateway, a dedicated shared folder and a token. Access is read only by default. Never paste credentials into this page.", "デプロイ先で信頼できる HTTPS ゲートウェイ、専用共有フォルダー、トークンを設定します。初期設定は読み取り専用です。この画面に認証情報を貼り付けないでください。"],
  loading: ["正在读取…", "正在讀取…", "Reading…", "読み取り中…"],
  setup: ["正在查看配置…", "正在查看設定…", "Loading settings…", "設定を確認中…"],
  reload: ["刷新配置", "重新整理設定", "Refresh settings", "設定を更新"],
  check: ["检查连接", "檢查連線", "Check access", "接続を確認"],
  list: ["浏览笔记", "瀏覽筆記", "Browse notes", "ノートを探す"],
  search: ["搜索", "搜尋", "Search", "検索"],
  next: ["下一页", "下一頁", "Next page", "次のページ"],
  tags: ["标签", "標籤", "Tags", "タグ"],
  tasks: ["待办", "待辦", "Tasks", "タスク"],
  daily: ["每日笔记", "每日筆記", "Daily note", "デイリーノート"],
  links: ["内链", "內部連結", "Links", "リンク"],
  reading: ["阅读", "閱讀", "Read", "閲覧"],
  raw: ["原文", "原文", "Source", "原文"],
  remainder: ["在原文中查看其余内容", "在原文中查看其餘內容", "See the rest in source", "残りを原文で表示"],
  code: ["代码", "程式碼", "Code", "コード"],
  table: ["数据表", "資料表", "Table", "表"],
  copy: ["复制代码", "複製程式碼", "Copy code", "コードをコピー"],
  copied: ["已复制", "已複製", "Copied", "コピーしました"],
  copyFailed: ["复制失败", "複製失敗", "Copy failed", "コピーできません"],
  backlinks: ["反向链接", "反向連結", "Backlinks", "バックリンク"],
  done: ["已完成", "已完成", "Done", "完了"],
  newVault: ["服务器笔记库尚未创建。", "伺服器筆記庫尚未建立。", "The server vault has not been created yet.", "サーバー保管庫はまだ作成されていません。"],
  missingParent: ["请填写已有目录中的路径。", "請填寫現有目錄中的路徑。", "Use a path in an existing folder.", "既存フォルダー内のパスを指定してください。"],
  missingFolder: ["找不到共享目录。", "找不到共用目錄。", "Shared folder not found.", "共有フォルダーが見つかりません。"],
  empty: ["没有匹配的内容", "沒有符合的內容", "No results", "該当なし"],
  end: ["只显示部分结果，请缩小范围。", "僅顯示部分結果，請縮小範圍。", "Partial results. Narrow your search.", "一部のみ表示。範囲を絞ってください。"],
  truncated: ["只显示部分正文", "僅顯示部分正文", "Partial note", "本文の一部のみ表示"],
  create: ["新建笔记", "新增筆記", "New note", "ノートを作成"],
  append: ["追加内容", "追加內容", "Append text", "末尾に追記"],
  path: ["标题或相对路径", "標題或相對路徑", "Title or relative path", "タイトルまたは相対パス"],
  example: ["读书笔记", "讀書筆記", "Reading notes", "読書メモ"],
  text: ["正文", "正文", "Note text", "本文"],
  view: ["查看笔记", "檢視筆記", "View note", "ノートを表示"],
  reread: ["重新读取", "重新讀取", "Read again", "再読み込み"],
  original: ["当前正文", "目前正文", "Current text", "現在の本文"],
  confirmCreate: ["确认新建", "確認新增", "Create note", "作成する"],
  confirmAppend: ["确认追加", "確認追加", "Append to note", "追記する"],
  creates: ["将在此位置新建笔记，同名文件不会被覆盖。", "將在此位置新增筆記，不會覆寫同名檔案。", "Creates a note here. Existing files are never replaced.", "ここに新規作成します。同名ファイルは上書きしません。"],
  appends: ["将把这段内容写入笔记末尾，保留原文。", "將把這段內容寫入筆記末尾，保留原文。", "Adds this text at the end of the note and keeps the original.", "元の本文を残して末尾に追記します。"],
  discard: ["放弃草稿", "捨棄草稿", "Discard draft", "下書きを破棄"],
  leaving: ["离开此页会清除尚未保存的内容。", "離開此頁會清除尚未儲存的內容。", "Leaving clears your unsaved text.", "この画面を離れると未保存の内容が消えます。"],
  writing: ["正在写入…", "正在寫入…", "Saving…", "書き込み中…"],
  created: ["已新建笔记", "已新增筆記", "Note created", "ノートを作成しました"],
  appended: ["已追加内容", "已追加內容", "Text appended", "追記しました"],
  edit: ["按新版继续编辑", "按新版繼續編輯", "Edit against latest version", "最新版に合わせて編集"],
  rename: ["更换文件名", "更換檔名", "Choose another name", "別の名前で作成"],
  invalid_request: ["请检查相对路径和输入内容。", "請檢查相對路徑和輸入內容。", "Check the relative path and your input.", "相対パスと入力内容を確認してください。"],
  badPath: ["请填写以 .md 结尾的相对路径。", "請填寫以 .md 結尾的相對路徑。", "Enter a relative path ending in .md.", ".md で終わる相対パスを入力してください。"],
  size: ["正文最多 64 KiB。", "正文最多 64 KiB。", "Limit text to 64 KiB.", "本文は 64 KiB までです。"],
  not_found: ["找不到这条笔记。", "找不到這則筆記。", "Note not found.", "ノートが見つかりません。"],
  read_only: ["这里不支持写入。", "此處不支援寫入。", "This location is read only.", "ここには書き込めません。"],
  conflict: ["笔记已变化或同名文件已存在。请重读后核对。", "筆記已變更或同名檔案已存在。請重新讀取核對。", "The note changed or already exists. Read it again to compare.", "内容の変更または同名ファイルがあります。再読み込みして確認してください。"],
  too_large: ["内容超过大小限制。", "內容超過大小限制。", "Content exceeds the size limit.", "サイズの上限を超えています。"],
  unsafe: ["无法安全处理这条笔记。", "無法安全處理這則筆記。", "This note cannot be processed safely.", "このノートは安全に処理できません。"],
  unsupported: ["此来源不支持此操作。", "此來源不支援此操作。", "Unavailable for this source.", "この保存先では利用できません。"],
  unavailable: ["此来源暂时不可用。", "此來源暫時無法使用。", "Source unavailable.", "保存先を利用できません。"],
  timeout: ["读取超时。", "讀取逾時。", "Read timed out.", "読み取りがタイムアウトしました。"],
  write_unknown: ["写入结果未知。请重读核对，避免重复写入。", "寫入結果未知。請重新讀取核對，避免重複寫入。", "Save unconfirmed. Read the note before writing again.", "書き込み結果は不明です。重複を避けるため再読み込みしてください。"],
};

function ownerKey(state) {
  const { me, space, epoch, tab } = state || {};
  const person = me?.principal;
  const active = Array.isArray(me?.spaces) && me.spaces.find(item => item?.id === space);
  if (person?.id !== "owner" || person.is_admin !== true || me.role !== "owner" ||
      space !== "personal-owner" || me.space_id !== space || active?.kind !== "personal" ||
      (active.owner_id !== undefined && active.owner_id !== "owner") || tab !== "knowledge") return null;
  return JSON.stringify([epoch, person.authz_version]);
}

// Only the extension can be inferred. Never guess, change or create a parent directory.
// 只补普通标题的扩展名，不猜测笔记所在的目录。
function destination(value) {
  const path = value.normalize("NFC");
  const name = path.split("/").at(-1);
  return name && name === name.trim() && !name.normalize("NFKC").includes(".") ? path + ".md" : path;
}

const byteLength = value => new TextEncoder().encode(value).length;
function validPath(path, folder = false) {
  if (typeof path !== "string" || !path || path.length > 1024 || (!folder && !/\.md$/i.test(path))) return false;
  const parts = path.split("/");
  return parts.length <= 16 && parts.every(part => {
    const name = part.normalize("NFKC");
    return name && name === name.trim() && !name.startsWith(".") && !name.endsWith(".") &&
      !/[\\/%<>:"|?*#^\[\]\p{C}\u2028\u2029]/u.test(name) && byteLength(part) <= 200;
  });
}

function usableRevision(note) {
  return note?.writable === true && note.truncated === false && typeof note.rev === "string" &&
    note.rev.trim() && note.rev.length <= 256 && !/\p{C}/u.test(note.rev);
}

// A reply must describe the exact operation. Never turn a mismatched write receipt into a retry.
// 回执必须与本次来源、动作和目标一致。无法确认的写入不得重放。
function matches(request, result) {
  const { source, action, path } = request;
  if (result?.source !== source || result.action !== action) return false;
  if (action === "check") return result.readable === true && ["off", "ask"].includes(result.write);
  if (PAGES.includes(action)) return Array.isArray(result.items) && result.items.length <= 50 &&
    typeof result.truncated === "boolean";
  if (action === "read" || action === "daily") {
    return validPath(result.path) && (action === "daily" || result.path === path) && typeof result.text === "string";
  }
  return path === result.path && result.created === (action === "create") && typeof result.rev === "string";
}

const ERRORS = new Set([
  "invalid_request", "unconfigured", "incomplete", "disabled", "not_found", "read_only",
  "conflict", "too_large", "unsafe", "unsupported", "unavailable", "timeout", "write_unknown",
]);

export function createObsidianUI({ api, getContext, document: doc, confirm }) {
  const lang = taskLocale(doc);
  const column = ["zh-CN", "zh-TW", "en", "ja"].indexOf(lang);
  const t = key => COPY[key][column];
  const icon = name => createProductIcon(doc, name);
  let active = null;

  function el(tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (typeof text === "string") node.textContent = text;
    return node;
  }
  function valid(s) {
    if (active !== s) return false;
    if (s.key !== ownerKey(getContext())) { clear(); return false; }
    return true;
  }
  function hasDraft() {
    const editor = active?.editor;
    return Boolean(editor && (editor.text.value || editor.path?.value || active.writing || active.asking));
  }
  function abort(s) {
    const previous = s.pending;
    s.pending = null;
    previous?.abort();
    s.body.inert = false;
    s.body.removeAttribute("aria-busy");
  }
  function clear() {
    const s = active;
    if (!s) return;
    active = null;
    abort(s);
    s.detach();
    s.history.length = 0;
    s.page = s.editor = s.search = null;
    wipe(s.body);
    wipe(s.dialog);
    if (s.dialog.open) s.dialog.close();
    s.dialog.remove();
  }
  function wipe(root) {
    for (const field of root.querySelectorAll("input,textarea")) field.value = "";
    root.replaceChildren();
  }
  function message(s, text = "", error = false) {
    s.status.textContent = text;
    s.status.className = error ? "obs-status obs-error" : "obs-status";
    if (text) s.status.scrollIntoView?.({ block: "nearest" });
  }
  function button(s, label, run, glyph, className = "", nameOnly = false) {
    const control = el("button", className);
    control.type = "button";
    if (glyph) control.append(icon(glyph));
    if (nameOnly) {
      control.setAttribute("aria-label", label);
      control.title = label;
    } else if (label) control.append(label);
    control.addEventListener("click", () => {
      if (valid(s) && s.dialog.contains(control) && !control.disabled && !s.asking && !s.writing &&
          (!s.pending || !s.body.contains(control))) return run();
    });
    return control;
  }
  async function ask(s, detail, action, destructive) {
    if (s.asking || s.writing || !valid(s)) return false;
    s.asking = true;
    try {
      const approved = await confirm(detail, action, destructive);
      return valid(s) && approved === true;
    } finally { s.asking = false; }
  }
  async function leave(s, next) {
    if (!valid(s) || s.writing || s.asking) return;
    const warning = s.editor?.lock === "write_unknown" ? t("write_unknown") + "\n" : "";
    if (hasDraft() && !await ask(s, warning + t("leaving"), t("discard"), true)) return;
    abort(s);
    next();
  }
  function close(s) {
    return leave(s, () => {
      clear();
      if (s.opener?.isConnected) s.opener.focus({ preventScroll: true });
    });
  }
  function supports(s, action) {
    const info = s.sources[s.source];
    return info.state === "configured" && info.actions.includes(action);
  }
  function canWrite(s) {
    return supports(s, "read") && s.sources[s.source].write === "ask" && s.checked !== "off";
  }

  // Switching sources invalidates the entire read, including its finally handler.
  // 切换来源使原请求整体失效，迟到的成功、失败或清理动作都不能影响新来源。
  async function request(s, body, receive, writing = false) {
    if (!valid(s) || s.pending || s.asking) return;
    const controller = new AbortController();
    const current = () => valid(s) && s.pending === controller;
    s.pending = controller;
    s.writing = writing;
    if (writing) setWriteLock(s, true);
    s.body.inert = true;
    s.body.setAttribute("aria-busy", "true");
    if (!writing) message(s, t(body ? "loading" : "setup"));
    const timer = setTimeout(() => controller.abort(), 20000);
    controller.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });
    let result, failure;
    try {
      const options = { signal: controller.signal };
      if (body) { options.method = "POST"; options.body = body; }
      result = await api(body ? API + (writing ? "/write" : "/query") : API, options);
      if (body && !matches(body, result)) failure = writing ? "write_unknown" : "unavailable";
    } catch (error) {
      const code = error?.data?.error;
      if (!current()) return;
      if (error?.status === 401 || error?.status === 403 || code === "forbidden") { clear(); return; }
      failure = ERRORS.has(code) ? code : controller.signal.aborted ? "timeout" : "unavailable";
      if (writing && ["timeout", "unavailable"].includes(failure)) failure = "write_unknown";
    } finally {
      clearTimeout(timer);
    }
    if (!current()) return;
    s.pending = null;
    s.writing = false;
    if (writing) setWriteLock(s, false);
    s.body.inert = false;
    s.body.removeAttribute("aria-busy");
    message(s);
    if (failure) {
      if (body?.action === "check") {
        s.checked = null;
        show(s, null);
        if (failure === "not_found") {
          const local = s.source === "local";
          message(s, t(local ? "newVault" : "missingFolder"), !local);
          return;
        }
      }
      if (writing) {
        if (body.action === "create" && failure === "not_found") failure = "missingParent";
        writeFailed(s, failure, body.path);
        s.editor.actions.scrollIntoView?.({ block: "nearest" });
        return;
      }
      if (!body) showReload(s);
      message(s, t(failure), true);
      return;
    }
    receive(result);
  }

  function setWriteLock(s, locked) {
    // Announce progress outside the inert form without scrolling away from the submit button.
    // 写入时表单会暂停交互。用外部状态栏朗读进度，视口仍留在提交处。
    if (locked) {
      s.editor.warning.textContent = "";
      s.status.className = "sr-only";
      s.status.textContent = t("writing");
    }
    s.editor.submit.textContent = locked ? t("writing") : s.editor.label;
    s.exit.disabled = locked;
    for (const control of s.switcher.children) control.disabled = locked;
  }
  function showReload(s, help = false) {
    s.body.replaceChildren();
    if (help) {
      const remote = s.source === "remote";
      const how = el("details", "obs-setup");
      how.append(el("summary", "", t(remote ? "how" : "enable")), el("p", "", t(remote ? "remoteSetup" : "serverSetup")));
      if (remote) {
        for (const name of REMOTE_SETTINGS) how.append(el("code", "", name));
      }
      how.append(el("code", "", "docs/OBSIDIAN.md"));
      s.body.append(how);
    }
    s.body.append(button(s, t("reload"), () => load(s), "refresh"));
  }
  function load(s) {
    return request(s, null, result => {
      const sources = result?.sources;
      if (!Array.isArray(sources) || sources.length !== 2 || !SOURCES.every(source => sources.some(item =>
        item?.source === source && ["configured", "disabled", "unconfigured", "incomplete"].includes(item.state) &&
        ["ask", "off"].includes(item.write) && Array.isArray(item.actions)))) {
        showReload(s);
        message(s, t("unavailable"), true);
        return;
      }
      s.sources = Object.fromEntries(sources.map(item => [item.source, item]));
      selectSource(s, s.source);
    });
  }

  function selectSource(s, source) {
    s.source = source;
    s.checked = null;
    s.history.length = 0;
    s.switcher.replaceChildren();
    for (const name of SOURCES) {
      const info = s.sources[name];
      const select = button(s, "", () => {
        if (s.source !== name) return leave(s, () => selectSource(s, name));
      }, null, "obs-source");
      select.setAttribute("aria-pressed", String(source === name));
      const status = info.state === "configured" && info.write === "off" ? t("readOnly") : "";
      select.append(el("strong", "", t(name)), el("span", "", [t(info.state), status].filter(Boolean).join(" · ")));
      s.switcher.append(select);
      if (source === name) s.selected = select;
    }
    show(s, null);
  }

  function query(s, action, params = {}) {
    if (!supports(s, action)) return;
    const body = { source: s.source, action, ...params };
    return request(s, body, result => {
      if (action === "check") {
        s.checked = result.write;
        show(s, null);
        const limited = result.write === "off" && s.sources[s.source].write === "ask";
        message(s, t("checked") + (limited ? " · " + t("readOnly") : ""));
        return;
      }
      if (s.page) {
        s.history.push(s.page);
        if (s.history.length > 16) s.history.shift();
      }
      show(s, { body, result });
    });
  }
  function back(s) {
    return leave(s, () => show(s, s.history.pop() || null));
  }
  function show(s, page) {
    message(s);
    wipe(s.body);
    s.page = page;
    s.editor = null;
    s.search = null;
    s.scroll.scrollTop = 0;
    if (page) {
      const nav = el("div", "obs-bar");
      const previous = button(s, t("back"), () => back(s), "back", "obs-quiet");
      nav.append(previous);
      s.body.append(nav);
      const { body, result } = page;
      if (PAGES.includes(body.action)) results(s, nav, body, result);
      else if (["read", "daily"].includes(body.action)) note(s, nav, result);
      else receipt(s, result);
      previous.focus({ preventScroll: true });
    } else {
      home(s);
      s.selected.focus({ preventScroll: true });
    }
  }
  function searchBox(s, path = "") {
    if (!supports(s, "search")) return;
    const form = el("form", "obs-search");
    form.setAttribute("role", "search");
    form.autocomplete = "off";
    const search = el("input");
    s.search = search;
    search.type = "search";
    search.spellcheck = false;
    search.maxLength = 200;
    search.autocomplete = "off";
    search.placeholder = t("search") + " · " + (path || t(s.source));
    search.setAttribute("aria-label", search.placeholder);
    search.setAttribute("enterkeyhint", "search");
    const submit = el("button", "obs-quiet");
    submit.setAttribute("aria-label", t("search"));
    submit.append(icon("search"));
    submit.type = "submit";
    form.append(search, submit);
    form.addEventListener("submit", event => {
      event.preventDefault();
      if (!valid(s) || s.search !== search || !s.body.contains(form) || s.asking || s.pending) return;
      const value = search.value.trim();
      if (!value) { search.focus(); return; }
      if (value.length > 200) { message(s, t("invalid_request"), true); return; }
      return query(s, "search", path ? { path, query: value } : { query: value });
    });
    s.body.append(form);
  }
  function home(s) {
    if (s.sources[s.source].state !== "configured") { showReload(s, true); return; }
    searchBox(s);
    const actions = el("div", "obs-tools");
    for (const [key, glyph] of [["list","folder"], ["check","refresh"], ["daily","clock"], ["tags","filter"], ["tasks","tasks"]]) {
      if (supports(s, key)) actions.append(button(s, t(key), () => query(s, key), glyph));
    }
    if (canWrite(s) && (s.source === "local" || s.checked === "ask")) {
      actions.append(button(s, t("create"), () => edit(s), "plus", "obs-primary"));
    }
    s.body.append(actions);
  }

  function results(s, nav, body, data) {
    const title = body.query || body.path || t(body.action);
    nav.append(el("h3", "", title));
    if (body.action === "list" && body.path) searchBox(s, body.path);
    const list = el("ul", "obs-list");
    let omitted = false;
    for (const item of data.items) {
      const row = resultRow(s, item);
      if (!row) { omitted = true; continue; }
      const line = el("li");
      line.append(row);
      list.append(line);
    }
    if (list.children.length) s.body.append(list);
    else if (!omitted && !data.truncated) s.body.append(el("p", "obs-caption", t("empty")));
    const next = data.next_offset;
    if (Number.isInteger(next) && next > (body.offset || 0) && next <= 5000) {
      s.body.append(button(s, t("next"), () => query(s, body.action, { ...body, offset: next }), "chevron"));
    } else if (data.truncated || omitted) s.body.append(el("p", "obs-caption", t("end")));
  }
  function resultRow(s, item) {
    if (typeof item?.title !== "string" || !item.title) return null;
    const { kind, path, title } = item;
    const folder = kind === "folder", task = kind === "task";
    if (kind === "tag") {
      if (!supports(s, "search") || title.length >= 200) return null;
      const search = button(s, "#" + title, () => query(s, "search", { query: "#" + title }), null, "obs-row");
      if (Number.isInteger(item.count)) search.append(el("span", "obs-caption", String(item.count)));
      return search;
    }
    if (!["folder", "task", "note"].includes(kind) || !validPath(path, folder)) return null;
    const action = folder ? "list" : "read";
    if (!supports(s, action)) return null;
    const glyph = folder ? "folder" : task ? (item.done ? "check" : "tasks") : "file";
    const row = button(s, "", () => query(s, action, { path }), glyph, "obs-row");
    const text = el("span", "obs-result");
    if (task) text.append(el("span", "sr-only", t(item.done ? "done" : "tasks")));
    text.append(el("strong", "", title));
    if (typeof item.snippet === "string" && item.snippet) text.append(el("span", "obs-snippet", item.snippet));
    if (path !== title) {
      const line = task && Number.isInteger(item.line) ? " · " + item.line : "";
      text.append(el("span", "obs-caption", path + line));
    }
    row.append(text, icon("chevron"));
    return row;
  }
  function formatted(s, target, source, showRaw) {
    const fragment = renderMarkdown(doc, source, { plainLinks: true });
    // Never mount a navigable note, even if a cached renderer predates plainLinks.
    // 即使缓存中的旧渲染器不认识纯文本链接模式，也绝不把可导航内容挂上页面。
    if (fragment.querySelector?.("a,img,iframe,video,audio,object,embed,form")) {
      target.className = "obs-text";
      target.textContent = source;
      return;
    }
    for (const table of fragment.querySelectorAll(".table-wrap")) table.setAttribute("aria-label", t("table"));
    for (const code of fragment.querySelectorAll(".code")) {
      const copy = code.querySelector("[data-copy]");
      const pre = code.querySelector("pre");
      const clipboard = doc.defaultView?.navigator?.clipboard;
      pre?.setAttribute("aria-label", t("code"));
      if (!copy) continue;
      if (!pre || !clipboard?.writeText) { copy.remove(); continue; }
      copy.textContent = t("copy");
      copy.setAttribute("aria-label", t("copy"));
      copy.setAttribute("aria-live", "polite");
      copy.addEventListener("click", async () => {
        if (!valid(s) || !s.dialog.contains(copy) || copy.disabled) return;
        copy.disabled = true;
        let label;
        try { await clipboard.writeText(pre.textContent); label = t("copied"); }
        catch { label = t("copyFailed"); }
        if (valid(s) && s.dialog.contains(copy)) { copy.disabled = false; copy.textContent = label; }
      });
    }
    if (source.length > MAX_CHARS) {
      fragment.querySelector(".cut")?.remove();
      fragment.append(button(s, t("remainder"), showRaw, "file"));
    }
    target.replaceChildren(fragment);
  }
  function article(s, data, compare = false) {
    const prose = el("article", "obs-article");
    const header = el("div", "obs-article-head");
    const title = el("h3", "", data.title);
    const body = el("div");
    const content = bodyOf(data.text);
    const heading = /^(?:[ \t]*\r?\n)* {0,3}#[ \t]+([^\r\n]+)(?:\r?\n|$)/.exec(content);
    const sameHeading = Boolean(heading && heading[1].trim() === data.title);
    const modes = el("div", "obs-modes");
    const read = button(s, t("reading"), () => draw(false));
    const raw = button(s, t("raw"), () => draw(true));
    modes.append(read, raw);
    header.append(title, modes);
    prose.append(header);
    if (!compare) prose.append(el("p", "obs-caption", data.path));
    prose.append(body);
    function draw(original) {
      read.setAttribute("aria-pressed", String(!original));
      raw.setAttribute("aria-pressed", String(original));
      title.hidden = !title.textContent || data.title === data.path || (original && sameHeading);
      body.className = original ? "obs-text" : "obs-prose or-prose";
      if (original) body.textContent = data.text;
      else formatted(s, body, sameHeading ? content.slice(heading[0].length) : content, () => {
        draw(true);
        raw.focus();
      });
    }
    draw(compare);
    return prose;
  }
  function note(s, nav, data) {
    if (canWrite(s) && usableRevision(data)) {
      nav.append(button(s, t("append"), () => edit(s, data), "edit", "obs-primary"));
    } else nav.append(el("span", "obs-caption", data.truncated ? t("truncated") : t("readOnly")));
    s.body.append(article(s, data));
    const related = el("div", "obs-related");
    for (const key of ["tags", "links", "backlinks"]) {
      if (key === "backlinks" && supports(s, "backlinks")) {
        related.append(button(s, t(key), () => query(s, key, { path: data.path }), "history"));
        continue;
      }
      const tags = key === "tags";
      if (!Array.isArray(data[key]) || !supports(s, tags ? "search" : "read")) continue;
      const entries = [...new Set(data[key])].filter(entry => tags
        ? typeof entry === "string" && entry && entry.length < 200
        : validPath(entry) && entry !== data.path);
      if (!entries.length) continue;
      const group = el("details", "obs-group");
      const summary = el("summary", "", t(key) + " · " + entries.length);
      group.append(summary);
      const actions = el("div", "obs-actions");
      for (const entry of entries) {
        actions.append(tags
          ? button(s, "#" + entry, () => query(s, "search", { query: "#" + entry }))
          : button(s, entry, () => query(s, "read", { path: entry }), "file"));
      }
      group.append(actions);
      group.addEventListener("toggle", () => {
        if (!group.open || !valid(s) || s.pending || !s.body.contains(group)) return;
        // A full-width group can wrap to a new row. Reveal just its heading and first action.
        // 展开后标题可能另起一行。只在笔记面板内滚到标题和首项可见，保留焦点。
        const pane = s.scroll.getBoundingClientRect();
        const top = summary.getBoundingClientRect().top - pane.top;
        const bottom = actions.children[0].getBoundingClientRect().bottom - pane.bottom;
        if (top >= 0 && bottom <= 0) return;
        const margin = Math.min(8, Math.max(0, (top - bottom) / 2));
        s.scroll.scrollTop += top < 0 ? top - margin : Math.min(top, bottom + margin);
      });
      related.append(group);
    }
    if (related.children.length) s.body.append(related);
  }

  function field(form, label, textarea = false) {
    const wrapper = el("label", "", label);
    const control = el(textarea ? "textarea" : "input");
    control.autocomplete = "off";
    control.spellcheck = false;
    control.required = true;
    control.setAttribute("autocapitalize", "off");
    if (textarea) control.rows = 7;
    wrapper.append(control);
    form.append(wrapper);
    return control;
  }
  function edit(s, original, draft = "") {
    if (!canWrite(s) || (original && !usableRevision(original))) return;
    wipe(s.body);
    s.search = null;
    s.scroll.scrollTop = 0;
    message(s);
    const action = original ? "append" : "create";
    const nav = el("div", "obs-bar");
    const previous = button(s, t("back"), () => leave(s, () => show(s, s.page)), "back", "obs-quiet");
    nav.append(previous, el("h3", "", t(action)));
    const form = el("form", "obs-edit");
    form.autocomplete = "off";
    if (original) form.append(el("p", "obs-caption", original.path));
    const path = original ? null : field(form, t("path"));
    if (path) {
      path.maxLength = 1024;
      path.placeholder = t("example");
      path.setAttribute("enterkeyhint", "next");
      const preview = el("output", "obs-destination");
      preview.id = "obs-destination";
      path.setAttribute("aria-describedby", preview.id);
      path.addEventListener("input", () => {
        if (!valid(s) || !s.body.contains(form) || path.readOnly) return;
        const target = destination(path.value);
        preview.textContent = validPath(target) ? t(s.source) + " · " + target : "";
      });
      form.append(preview);
    }
    const text = field(form, t("text"), true);
    text.value = draft;
    const label = t(original ? "confirmAppend" : "confirmCreate");
    const submit = el("button", "obs-primary", label);
    submit.type = "submit";
    const actions = el("div", "obs-actions");
    const warning = el("p", "obs-caption obs-error");
    warning.setAttribute("role", "alert");
    actions.append(warning, submit);
    form.append(actions);
    s.body.append(nav, form);
    const editor = { action, label, original, path, text, actions, submit, warning, lock: null };
    s.editor = editor;
    form.addEventListener("input", () => {
      if (valid(s) && editor === s.editor && !editor.lock) warning.textContent = "";
    });
    form.addEventListener("submit", event => {
      event.preventDefault();
      if (valid(s) && editor === s.editor && !editor.lock && !s.pending && !s.asking) return save(s, editor);
    });
    (path || text).focus();
  }

  async function save(s, editor) {
    const { original, action, label } = editor;
    const name = editor.path?.value;
    const path = original?.path ?? destination(name);
    const text = editor.text.value;
    if (!validPath(path)) { message(s, t("badPath"), true); editor.path?.focus(); return; }
    if (!text.trim() || byteLength(text) > 65536) {
      message(s, t(text.trim() ? "size" : "invalid_request"), true);
      editor.text.focus();
      return;
    }
    const body = { source: s.source, action, path, text, confirm: true };
    if (original) body.rev = original.rev;
    const prompt = [t(body.source), path, t(original ? "appends" : "creates")].join("\n");
    if (!await ask(s, prompt, label, false)) return;
    if (editor !== s.editor || editor.lock || s.pending || !canWrite(s) || body.source !== s.source ||
        text !== editor.text.value || name !== editor.path?.value ||
        (original && (!usableRevision(original) || body.rev !== original.rev))) return;
    return request(s, body, result => {
      s.history.length = 0;
      show(s, { body: { action }, result });
    }, true);
  }
  function writeFailed(s, failure, path) {
    const editor = s.editor;
    editor.warning.textContent = t(failure);
    if (!["conflict", "write_unknown", "read_only", "not_found", "unsupported"].includes(failure)) return;
    if (failure === "read_only") s.checked = "off";
    s.page = null;
    s.history.length = 0;
    editor.lock = failure;
    editor.text.readOnly = true;
    if (editor.path) editor.path.readOnly = true;
    const comparison = el("section", "obs-compare");
    const reread = button(s, t("reread"), () => {
      // Rechecking invalidates the previous comparison, even if the next read fails.
      // 重新核对时先撤下上次的对照和版本，即使本次读取失败也不能沿用旧结果。
      comparison.replaceChildren();
      return request(s, { source: s.source, action: "read", path }, latest => {
        comparison.append(el("h3", "", t("original")), article(s, latest, true));
        if (failure === "conflict" && editor.original && usableRevision(latest) && canWrite(s)) {
          comparison.append(button(s, t("edit"), () => edit(s, latest, editor.text.value), "edit"));
        }
        comparison.tabIndex = -1;
        comparison.focus();
      });
    }, "refresh");
    editor.actions.replaceChildren(editor.warning, reread);
    if (!editor.original && failure === "conflict") {
      editor.actions.append(button(s, t("rename"), () => edit(s, null, editor.text.value), "edit"));
    }
    s.body.append(comparison);
  }
  function receipt(s, data) {
    const title = el("h3", "obs-confirmed", t(data.created ? "created" : "appended"));
    const view = button(s, t("view"), () => query(s, "read", { path: data.path }), "file");
    s.body.append(title, el("p", "obs-caption", data.path), view);
  }

  async function open(opener) {
    const key = ownerKey(getContext());
    if (active && valid(active)) return;
    if (!key) return;
    const dialog = el("dialog", "obsidian-panel");
    dialog.lang = lang;
    dialog.setAttribute("aria-label", "Obsidian");
    const header = el("header", "obs-header");
    const scroll = el("div", "obs-scroll");
    const switcher = el("div", "obs-switch");
    switcher.setAttribute("role", "group");
    switcher.setAttribute("aria-label", t("source"));
    const status = el("p", "obs-status");
    status.setAttribute("role", "status");
    status.setAttribute("aria-atomic", "true");
    const body = el("div", "obs-body");
    const s = { key, opener, dialog, scroll, switcher, status, body, history: [], source: "local" };
    active = s;
    const exit = button(s, t("close"), () => close(s), "close", "obs-quiet", true);
    s.exit = exit;
    const privacy = el("span", "obs-caption");
    privacy.append(icon("lock"), t("owner"));
    header.append(el("h2", "", "Obsidian"), privacy, exit);
    scroll.append(switcher, status, body);
    dialog.append(header, scroll);
    dialog.addEventListener("cancel", event => { event.preventDefault(); return close(s); });
    dialog.addEventListener("close", () => { if (active === s && !dialog.open) clear(); });
    dialog.addEventListener("keydown", event => {
      if (event.isComposing || event.keyCode === 229 || event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey) return;
      if (event.key === "/" && s.search && !s.pending && !event.target?.closest?.("input,textarea")) {
        event.preventDefault();
        s.search.focus();
      }
    });
    const win = doc.defaultView;
    const viewport = win?.visualViewport;
    const fit = () => {
      if (!viewport || !valid(s)) return;
      if (viewport.scale > 1) {
        dialog.style.removeProperty("--obs-height");
        dialog.style.removeProperty("--obs-top");
        return;
      }
      dialog.style.setProperty("--obs-height", viewport.height + "px");
      dialog.style.setProperty("--obs-top", viewport.offsetTop + "px");
    };
    const hide = () => { if (active === s) clear(); };
    win?.addEventListener?.("pagehide", hide);
    viewport?.addEventListener("resize", fit);
    viewport?.addEventListener("scroll", fit);
    s.detach = () => {
      win?.removeEventListener?.("pagehide", hide);
      viewport?.removeEventListener("resize", fit);
      viewport?.removeEventListener("scroll", fit);
    };
    doc.body.append(dialog);
    fit();
    dialog.showModal();
    return load(s);
  }
  return { open, clear, hasDraft, isWriting: () => Boolean(active?.writing) };
}
