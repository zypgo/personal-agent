// Personal notes are read only when requested. The workspace and chat share this controller,
// including the version checks and recovery UI. No text is put in routing or persistent state.
// 个人记忆只按需读取。工作台和对话共用版本核验与保稿逻辑，正文不进入路由和持久存储。
import { canManageMemory, createProductIcon } from "./product-shell.js";
import { taskLocale } from "./task-model.js";
import { newClientId } from "./format.js";

export { canManageMemory };

const API = "/api/v3/memory";
const PAGE = 20;
const COPY = {
  memory: ["记忆", "記憶", "Memory", "メモリ"],
  search: ["搜索记忆", "搜尋記憶", "Search memories", "メモリを検索"],
  clear: ["清除搜索", "清除搜尋", "Clear search", "検索をクリア"],
  include: ["含已停用", "含已停用", "Include paused", "停止中も含める"],
  new: ["新建记忆", "新增記憶", "New memory", "メモリを作成"],
  save: ["保存记忆", "儲存記憶", "Save memory", "メモリを保存"],
  auto: ["自动查找", "自動查找", "Auto lookup", "自動検索"],
  enable: ["开启自动查找", "開啟自動查找", "Turn on auto lookup", "自動検索をオンにする"],
  privacy: [
    "在个人空间的网页对话中，匹配的记忆片段将随消息发给你配置的对话模型。可在发送前跳过本次查找。",
    "在個人空間的網頁對話中，符合的記憶片段會隨訊息傳給你設定的對話模型。可在傳送前略過本次查找。",
    "In personal web chats, matching excerpts will be sent with your message to your configured chat model. You can skip lookup before sending.",
    "個人スペースの Web チャットでは、該当するメモリの抜粋をメッセージと共に設定済みの対話モデルへ送信します。送信前に今回の検索をスキップできます。",
  ],
  off: ["已关闭自动查找，现有记忆仍保留。", "已關閉自動查找，現有記憶仍會保留。", "Auto lookup is off. Existing memories are kept.", "自動検索をオフにしました。保存したメモリは残ります。"],
  retrySetting: ["重读查找设置", "重新讀取查找設定", "Reload lookup setting", "検索設定を再読み込み"],
  empty: ["暂无记忆", "尚無記憶", "No memories yet", "メモリはまだありません"],
  noMatch: ["未找到相关记忆", "找不到相關記憶", "No matching memories", "一致するメモリがありません"],
  partial: ["仅显示部分结果", "僅顯示部分結果", "Partial results", "一部の結果のみ表示"],
  more: ["加载更多", "載入更多", "Load more", "さらに表示"],
  stalePage: ["列表已变化，请重新查找。", "清單已變更，請重新查找。", "The list changed. Search again.", "一覧が変わりました。再検索してください。"],
  list: ["记忆列表", "記憶清單", "Memories", "メモリ一覧"],
  title: ["标题", "標題", "Title", "タイトル"],
  text: ["内容", "內容", "Content", "内容"],
  version: ["修订 {n}", "修訂 {n}", "Revision {n}", "改訂 {n}"],
  manual: ["手动保存", "手動儲存", "Saved manually", "手動で保存"],
  chat: ["来自对话", "來自對話", "From chat", "チャットから"],
  agent: ["助手记录", "助手記錄", "Saved by assistant", "アシスタントが記録"],
  dream: ["夜间整理", "夜間整理", "Nightly review", "夜間の整理"],
  external: ["外部文件", "外部檔案", "External file", "外部ファイル"],
  unknown: ["来源未知", "來源不明", "Unknown source", "出典不明"],
  original: ["回到原消息", "回到原訊息", "Go to message", "元のメッセージへ"],
  phrase: ["原文匹配", "原文相符", "Phrase match", "語句が一致"],
  terms: ["关键词匹配", "關鍵字相符", "Keyword match", "キーワードが一致"],
  titleHit: ["标题匹配", "標題相符", "Title match", "タイトルが一致"],
  back: ["返回", "返回", "Back", "戻る"],
  close: ["关闭", "關閉", "Close", "閉じる"],
  cancel: ["取消", "取消", "Cancel", "キャンセル"],
  discard: ["放弃草稿", "捨棄草稿", "Discard draft", "下書きを破棄"],
  leaving: ["离开会清除未保存的内容。", "離開會清除尚未儲存的內容。", "Leaving will discard unsaved changes.", "移動すると未保存の内容が失われます。"],
  edit: ["更正", "更正", "Correct", "訂正"],
  editText: ["更正内容", "更正內容", "Correction", "訂正内容"],
  confirmEdit: ["确认更正", "確認更正", "Save correction", "訂正を保存"],
  confirmText: ["将替换所选行，其他内容保留。", "將取代所選行，保留其他內容。", "Replace the selected lines and keep the rest of the memory.", "選択した行だけを置き換えます。"],
  lines: ["第 {n} 行", "第 {n} 行", "Lines {n}", "{n} 行目"],
  line: ["第 {n} 行", "第 {n} 行", "Line {n}", "{n} 行目"],
  from: ["起始行", "起始行", "First line", "開始行"],
  to: ["结束行", "結束行", "Last line", "終了行"],
  set: ["选取原文", "選取原文", "Select lines", "原文を選択"],
  before: ["原文", "原文", "Original", "原文"],
  range: ["请选择正文内的连续行。", "請選擇內文中的連續行。", "Choose consecutive lines within the text.", "本文内の連続する行を選んでください。"],
  reset: ["改选原文会清除刚才的修改。", "改選原文會清除剛才的修改。", "Changing the selection will discard your edits.", "範囲を変更すると編集中の内容が失われます。"],
  noChange: ["内容没有变化", "內容未變更", "No changes", "変更はありません"],
  pause: ["停用推荐", "停用推薦", "Pause suggestions", "候補から外す"],
  paused: ["已停用", "已停用", "Paused", "停止中"],
  resume: ["恢复推荐", "恢復推薦", "Resume suggestions", "候補に戻す"],
  expired: ["已过期", "已過期", "Expired", "期限切れ"],
  delete: ["删除记忆", "刪除記憶", "Delete memory", "メモリを削除"],
  deleteScope: [
    "将从当前记忆库删除整篇内容。对话、历史版本和其他副本仍可能保留。",
    "將從目前記憶庫刪除整篇內容。對話、歷史版本與其他副本仍可能保留。",
    "Delete this entire memory from the current library. Chats, earlier versions and other copies may remain.",
    "現在のメモリ一覧からこの記録を全文削除します。チャット、変更履歴、その他のコピーは残ることがあります。",
  ],
  removed: ["已删除这篇记忆", "已刪除這篇記憶", "Memory deleted", "メモリを削除しました"],
  saved: ["已保存", "已儲存", "Saved", "保存しました"],
  corrected: ["已更正", "已更正", "Correction saved", "訂正を保存しました"],
  readOnly: ["只读", "唯讀", "Read only", "読み取り専用"],
  load: ["正在读取…", "正在讀取…", "Loading…", "読み込み中…"],
  unlinked: [
    "草稿已与原消息解除关联。",
    "草稿已與原訊息解除關聯。",
    "This draft is no longer linked to the original message.",
    "下書きと元のメッセージの関連付けを解除しました。",
  ],
  recheck: ["核对原记忆", "核對原記憶", "Check original memory", "元のメモリを確認"],
  saveAs: ["另存为新记忆", "另存為新記憶", "Save as new memory", "新しいメモリとして保存"],
  checkLibrary: [
    "写入结果未确认。请在「记忆」中核对。",
    "寫入結果未確認。請在「記憶」中核對。",
    "The write is unconfirmed. Check your memories.",
    "書き込み結果は不明です。メモリ一覧で確認してください。",
  ],
  checking: ["正在核对访问权限…", "正在核對存取權限…", "Checking access…", "アクセス権を確認中…"],
  closePending: [
    "写入结果未确认。关闭会清除本地草稿，已提交的更改仍可能生效。",
    "寫入結果未確認。關閉會清除本機草稿，已提交的變更仍可能生效。",
    "The write is unconfirmed. Closing discards the local draft. Submitted changes may still take effect.",
    "書き込み結果は不明です。閉じると下書きは消えますが、送信済みの変更が反映される場合があります。",
  ],
  writing: ["正在保存…", "正在儲存…", "Saving…", "保存中…"],
  retry: ["重新读取", "重新讀取", "Reload", "再読み込み"],
  failure: ["暂时无法读取记忆", "暫時無法讀取記憶", "Cannot load memories", "メモリを読み込めません"],
  outdated: ["这条记录已变化或不可用。", "這筆記錄已變更或無法使用。", "This memory changed or is unavailable.", "記録が変わったか利用できません。"],
  invalid: ["请检查标题和内容。", "請檢查標題與內容。", "Check the title and content.", "タイトルと内容を確認してください。"],
  tooLong: ["搜索最多 256 个字符。", "搜尋最多 256 個字元。", "Search is limited to 256 characters.", "検索は 256 文字までです。"],
  tooLarge: ["内容超过保存上限，请缩短后再试。", "內容超過儲存上限，請縮短後再試。", "Content exceeds the limit. Shorten it and try again.", "保存上限を超えています。内容を短くしてください。"],
  titleLimit: ["标题须为 1 到 120 个字符的单行文本。", "標題須為 1 到 120 個字元的單行文字。", "Enter a single-line title of 1–120 characters.", "タイトルは 1～120 文字の 1 行で入力してください。"],
  check: ["重读核对", "重新讀取核對", "Reload to check", "再読して確認"],
  conflict: ["版本已变化。请重读核对，草稿已保留。", "版本已變更。請重新讀取核對，草稿已保留。", "The version changed. Reload to compare with your draft.", "版が変わりました。下書きは保持されています。再読して確認してください。"],
  uncertain: ["写入结果未确认。请先重读核对，避免重复操作。", "寫入結果未確認。請先重新讀取核對，避免重複操作。", "The write is unconfirmed. Reload to check before acting again.", "書き込み結果は不明です。重複を避けるため再読して確認してください。"],
  missing: ["这页没有原记录，无法确认写入结果。", "本頁沒有原記錄，無法確認寫入結果。", "The original is not on this page. The write remains unconfirmed.", "このページに元の記録がないため書き込み結果は不明です。"],
  latest: ["当前版本", "目前版本", "Current version", "現在の版"],
  prior: ["上次草稿", "上次草稿", "Previous draft", "前の下書き"],
  restart: ["基于新版更正", "依新版更正", "Correct current version", "現在の版を訂正"],
  useDraft: ["使用上次草稿", "使用上次草稿", "Use previous draft", "前の下書きを使う"],
};

const positive = n => Number.isSafeInteger(n) && n > 0;
const count = value => [...value].length;
const withinLimit = value => typeof value === "string" && value.length <= 65536 &&
  !/[\uD800-\uDFFF]/u.test(value) && new TextEncoder().encode(value).length <= 65536;
const validTitle = title => typeof title === "string" && !!title.trim() && count(title) <= 120 &&
  !/[\0\r\n\u2028\u2029\uD800-\uDFFF]/u.test(title);
const preference = data => typeof data?.enabled === "boolean" && Number.isSafeInteger(data.version) && data.version >= 0;
const ref = ({ id, generation, revision }) => ({ id, generation, revision });
const validRef = value => typeof value?.id === "string" && /^[0-9a-f]{32}$/.test(value.id) &&
  positive(value.generation) && positive(value.revision);
const same = (a, b) => validRef(a) && a.id === b.id && a.generation === b.generation && a.revision === b.revision;
const range = (part, limit = 65536) => positive(part?.line_start) && positive(part.line_end) &&
  part.line_start <= part.line_end && part.line_end <= limit;
const sourceKinds = ["manual", "chat", "agent", "dream", "external", "unknown"];
function summary(item) {
  const source = item?.source, hit = item?.hit;
  return validRef(item) && validTitle(item.title) && typeof item.paused === "boolean" &&
    typeof item.expired === "boolean" && Number.isFinite(item.updated_at) && Math.abs(item.updated_at) <= 8.64e12 &&
    sourceKinds.includes(source?.kind) && (source.turn_id === undefined || positive(source.turn_id)) &&
    (hit == null || (range(hit) && ["phrase", "title", "terms"].includes(hit.reason) &&
      typeof hit.excerpt === "string" && count(hit.excerpt) <= 240));
}
function page(data) {
  const cursor = data?.next_cursor;
  return Array.isArray(data?.items) && data.items.length <= PAGE && data.items.every(summary) &&
    new Set(data.items.map(item => item.id)).size === data.items.length &&
    (cursor === null || (typeof cursor === "string" && cursor && count(cursor) <= 512)) &&
    typeof data.partial === "boolean";
}
const detail = data => summary(data) && withinLimit(data.text) && !!data.text.trim() && !/[\r\0]/.test(data.text) &&
  typeof data.can_edit === "boolean";
const listQuery = (query = "", cursor = null, include_paused = false) =>
  ({ action: "list", query, cursor, limit: PAGE, include_paused });

// Match memory.store.lines_of exactly, including a final empty line before the last LF.
// 与服务端按 LF 编号。只去除最后一个分隔符，保留连续空行和行内的其他 Unicode 字符。
function linesOf(text) {
  if (!text) return [];
  return (text.endsWith("\n") ? text.slice(0, -1) : text).split("\n");
}
function extract(lines, part) {
  return lines.slice(part.line_start - 1, part.line_end).join("\n");
}
function revised(text, change) {
  const lines = linesOf(text);
  return [...lines.slice(0, change.line_start - 1), change.replacement, ...lines.slice(change.line_end)].join("\n") +
    (text.endsWith("\n") ? "\n" : "");
}

function owner(context) {
  if (!canManageMemory(context)) return null;
  const { space, me, epoch } = context;
  return JSON.stringify([space, me.principal.id, me.principal.authz_version, me.page_context, epoch]);
}

function memory({ document: doc, root, api, getContext, confirm, confirmDiscard = confirm, canOpenSource, onSource, onChange }, chat) {
  const lang = taskLocale(doc);
  const column = ["zh-CN", "zh-TW", "en", "ja"].indexOf(lang);
  const t = (key, n = "") => COPY[key][column].replace("{n}", n);
  const fmt = new Intl.DateTimeFormat(lang, { month: "short", day: "numeric", year: "numeric" });
  const win = doc.defaultView;
  // A cleared controller can reopen only for its original page. A new sign-in or space
  // requires a new host and request scope, even when the account name is unchanged.
  // 同一人重登或切换空间也需重建宿主，旧组件不能随刷新改绑。
  const pageBinding = getContext()?.me?.page_context;
  let active = null;

  function el(tag, cls, text) {
    const node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function wipe(node) {
    for (const control of node.querySelectorAll("input,textarea")) control.value = "";
    node.replaceChildren();
  }
  function stopRead(s) {
    s.pending?.abort();
    s.pending = null;
    s.panel.removeAttribute("aria-busy");
  }
  function clear() {
    const s = active;
    if (!s) return;
    active = null;
    stopRead(s);
    s.detach?.();
    s.suspension?.release();
    s.suspension = s.asking = null;
    s.entries.length = s.buttons.length = 0;
    s.cursors.clear();
    s.query = "";
    s.next = s.editor = s.draft = s.item = s.origin = s.lock = s.opener = null;
    s.heading = s.actions = s.feedback = null;
    if (s.rows) wipe(s.rows);
    wipe(s.detail);
    wipe(s.panel);
    if (chat && s.panel.open) s.panel.close();
    s.panel.remove();
  }
  function current(s) {
    if (!s || active !== s || s.suspension) return false;
    const context = getContext();
    if (s.panel.isConnected === false || owner(context) !== s.key) { clear(); return false; }
    // A host can notice the new chat before the invalidation event. Retire the old
    // target without treating a conversation reset as a change of account.
    // 换代标记可能先于通知到达。立即解除旧目标，同一页面上保留本人未提交的草稿。
    if (chat && context.me.chat_generation !== s.generation) {
      if (suspend({ invalidated: true })) resume();
      return false;
    }
    return true;
  }
  function canAct(s, control) {
    if (active === s && s.suspension) return control === s.close && !s.asking;
    return current(s) && !s.initializing && !s.writing && !s.asking && s.panel.contains(control) &&
      (!s.lock || chat || s.detail.contains(control)) && !control.disabled;
  }
  function button(s, label, run, cls = "", icon, iconOnly = false) {
    const node = el("button", cls);
    node.type = "button";
    if (icon) node.append(createProductIcon(doc, icon));
    if (iconOnly) {
      node.setAttribute("aria-label", label);
      node.title = label;
    } else if (label) node.append(label);
    node.addEventListener("click", () => {
      if (canAct(s, node)) return run();
    });
    return node;
  }
  function status() {
    const node = el("p", "mem-status");
    node.setAttribute("role", "status");
    node.setAttribute("aria-live", "polite");
    return node;
  }
  function tell(node, key, error = false) {
    node.className = "mem-status" + (error ? " mem-error" : "");
    node.textContent = key ? t(key) : "";
    if (error) node.scrollIntoView?.({ block: "nearest" });
  }
  function reveal(node) {
    node.focus({ preventScroll: true });
    node.scrollIntoView?.({ block: "nearest" });
  }
  async function ask(s, message, action, destructive = true) {
    if (!current(s) || s.asking || s.writing) return false;
    const ticket = s.asking = {};
    try {
      const result = await confirm(message, t(action), destructive);
      return s.asking === ticket && current(s) && result === true;
    } catch {
      return false;
    } finally { if (s.asking === ticket) s.asking = null; }
  }
  function hasDraft() {
    const s = active, editor = s?.editor;
    return Boolean(s?.writing || s?.lock === "uncertain" || s?.draft || editor?.prior !== undefined ||
      (editor && (editor.title ? editor.title.value || editor.text.value : editor.text.value !== editor.expected)));
  }
  const isWriting = () => Boolean(active?.writing || active?.asking);
  async function leave(s, next) {
    if (!current(s) || isWriting()) return;
    const warning = s.lock === "uncertain" ? t(s.editor || s.draft ? "closePending" : "uncertain") : t("leaving");
    if (hasDraft() && !await ask(s, warning, s.editor || s.draft ? "discard" : "close")) return;
    if (current(s)) {
      stopRead(s);
      return next();
    }
  }

  // A late read cannot replace another selection. An ambiguous write is never replayed.
  // 切换目标后丢弃旧响应。写入结果不明时只允许重新读取。
  async function request(s, body, validate, done, write = false) {
    if (!current(s) || isWriting()) return;
    stopRead(s);
    const controller = new AbortController();
    s.pending = controller;
    s.writing = write;
    s.panel.setAttribute("aria-busy", "true");
    const path = body ? API + (write ? "/write" : "/query") : API;
    const options = { method: body ? "POST" : "GET", signal: controller.signal };
    if (body) options.body = body;
    let result = null, failure = write ? "uncertain" : "failure";
    try {
      const data = await api(path, options);
      if (!controller.signal.aborted && validate(data)) result = data;
    } catch (error) {
      if (controller.signal.aborted || active !== s || s.pending !== controller) return;
      if (error?.status === 401 || error?.status === 403) { clear(); return; }
      const reason = error?.data?.error;
      if (error?.status === 409 && reason === "conflict") failure = "conflict";
      if (error?.status === 404 && reason === "not_found") failure = "outdated";
      if (error?.status === 400 && reason === "invalid") failure = "invalid";
      if (error?.status === 413 && reason === "too_large") failure = "tooLarge";
    }
    while (s.suspension && !controller.signal.aborted) await s.suspension.ready;
    if (controller.signal.aborted || s.pending !== controller || !current(s)) return;
    s.pending = null;
    s.writing = false;
    s.panel.removeAttribute("aria-busy");
    return done(result, result ? null : failure);
  }

  function drawSetting(s, value, error, focus = false) {
    wipe(s.setting);
    if (!value) {
      const retry = button(s, t("retrySetting"), () => readSetting(s), "mem-quiet", "refresh");
      s.setting.append(retry);
      if (error) tell(s.notice, error, true);
      if (focus) retry.focus();
      return;
    }
    const toggle = button(s, t("auto"), async () => {
      if (s.lock || s.editor || s.pending) return;
      if (!value.enabled && !await ask(s, t("privacy"), "enable", false)) return;
      if (!canAct(s, toggle)) return;
      const body = { action: "preference", enabled: !value.enabled, version: value.version };
      toggle.disabled = true;
      tell(s.notice, "writing");
      return request(s, body, data => preference(data) && data.enabled === body.enabled && data.version === value.version + 1,
        (next, failure) => {
          tell(s.notice, next && !next.enabled ? "off" : "");
          drawSetting(s, next, failure === "uncertain" ? failure : failure ? "outdated" : null, true);
        }, true);
    }, "mem-switch");
    toggle.setAttribute("role", "switch");
    toggle.setAttribute("aria-checked", String(value.enabled));
    const track = el("span", "mem-track");
    track.setAttribute("aria-hidden", "true");
    toggle.append(track);
    s.setting.append(toggle);
    if (focus) toggle.focus({ preventScroll: true });
  }
  function readSetting(s, initial = false) {
    return request(s, null, preference, data => {
      tell(s.notice, "");
      drawSetting(s, data, null, !initial);
      if (initial) return search(s);
    });
  }
  function toolbar(s) {
    const tools = el("div", "mem-tools");
    const searchBox = el("form", "mem-search");
    searchBox.setAttribute("role", "search");
    const input = s.input = el("input");
    input.type = "search";
    input.placeholder = t("search");
    input.setAttribute("aria-label", t("search"));
    input.autocomplete = "off";
    input.spellcheck = false;
    input.setAttribute("enterkeyhint", "search");
    const submit = s.searchButton = el("button", "mem-quiet");
    submit.type = "submit";
    submit.setAttribute("aria-label", t("search"));
    submit.append(createProductIcon(doc, "search"));
    searchBox.append(input, submit);
    searchBox.addEventListener("submit", event => {
      event.preventDefault();
      if (canAct(s, searchBox) && !event.isComposing) return leave(s, () => search(s));
    });
    s.setting = el("div", "mem-setting");
    s.add = button(s, t("new"), () => leave(s, () => editor(s)), "mem-main", "plus");
    tools.append(searchBox, s.setting, s.add);
    return tools;
  }

  function search(s, cursor = null) {
    const query = cursor ? s.query : s.input.value.trim();
    if (count(query) > 256) {
      tell(s.notice, "tooLong", true);
      s.input.focus();
      return;
    }
    if (!cursor) {
      resetDetail(s);
      s.entries.length = 0;
      s.cursors.clear();
      s.partial = false;
      s.next = null;
      s.retry = true;
      s.buttons = [];
      if (query !== s.query) s.include = false;
      s.query = query;
      s.rows.scrollTop = 0;
      wipe(s.rows);
    }
    const body = listQuery(query, cursor, s.include);
    tell(s.notice, "load");
    return request(s, body, page, (data, failure) => {
      tell(s.notice, "");
      if (!data || (data.next_cursor && (data.next_cursor === cursor || s.cursors.has(data.next_cursor))) ||
          data.items.some(item => s.entries.some(row => row.id === item.id))) {
        // A conflict invalidates the whole search snapshot, unlike a transient read failure.
        // 列表版本失效时撤下所有旧摘录，临时网络失败则保留已读取的页面。
        const stale = data || failure === "conflict" || failure === "outdated" || (cursor && failure === "invalid");
        if (stale) {
          s.entries.length = 0;
          s.cursors.clear();
          s.rows.scrollTop = 0;
          s.partial = false;
        }
        tell(s.notice, stale ? "stalePage" : "failure", true);
        s.next = null;
        s.retry = true;
      } else {
        if (cursor) s.cursors.add(cursor);
        s.next = data.next_cursor;
        s.partial = data.partial;
        s.retry = false;
        s.entries.push(...data.items);
      }
      renderRows(s, cursor && data?.items[0]?.id);
      if (cursor && s.retry) reveal(s.rows.querySelector(".mem-more"));
    });
  }
  function labelOf(hit) {
    return t(hit.reason === "title" ? "titleHit" : hit.reason);
  }
  function row(s, item, run, selected) {
    const control = button(s, "", run, "mem-row");
    if (selected) control.setAttribute("aria-current", "true");
    control.append(el("span", "mem-name", item.title));
    if (item.hit) control.append(el("span", "mem-snippet", item.hit.excerpt));
    const meta = el("span", "mem-meta");
    if (item.hit) meta.append(el("span", "mem-reason", labelOf(item.hit)));
    if (item.paused) meta.append(el("span", "mem-paused", t("paused")));
    if (item.expired) meta.append(el("span", "mem-paused", t("expired")));
    if (!item.hit) meta.append(el("span", "", t(item.source.kind)));
    meta.append(el("span", "", fmt.format(item.updated_at * 1000)));
    control.append(meta);
    return control;
  }
  function renderRows(s, focusId) {
    const position = s.rows.scrollTop;
    wipe(s.rows);
    s.buttons = [];
    if (s.query && (!s.retry || s.entries.length)) {
      const filters = el("div", "mem-filters");
      const include = button(s, t("include"), () => leave(s, () => {
        s.input.value = s.query;
        s.include = !s.include;
        return search(s);
      }), "mem-quiet", "filter");
      include.setAttribute("aria-pressed", String(s.include));
      filters.append(include, button(s, t("clear"), () => leave(s, () => {
        s.input.value = "";
        return search(s);
      }), "mem-quiet", "close"));
      s.rows.append(filters);
    }
    const items = el("ul", "mem-list");
    items.setAttribute("aria-label", t("list"));
    for (const [i, item] of s.entries.entries()) {
      const line = el("li");
      const control = row(s, item, () => leave(s, () => openRow(s, item, i)), s.item?.id === item.id);
      line.append(control);
      items.append(line);
      s.buttons.push(control);
    }
    s.rows.append(items);
    if (!s.entries.length && !s.partial && !s.next && !s.retry) {
      s.rows.append(el("p", "mem-empty", t(s.query ? "noMatch" : "empty")));
    }
    if (s.partial) s.rows.append(el("p", "mem-meta", t("partial")));
    if (s.retry || s.next) {
      const more = button(s, t(s.retry ? "retry" : "more"), () => leave(s, () => {
        if (s.retry) return search(s);
        resetDetail(s);
        return search(s, s.next);
      }), "mem-more", s.retry ? "refresh" : "down");
      s.rows.append(more);
    }
    s.rows.scrollTop = position;
    if (focusId) {
      const i = s.entries.findIndex(item => item.id === focusId);
      if (s.buttons[i]) reveal(s.buttons[i]);
    }
  }
  // A mutation invalidates server cursors. Only a new search can establish a new hit.
  // 写入使旧分页游标失效。只有重新搜索后才能认定新版仍然命中。
  function updateListing(s, id, data, uncertain = false) {
    if (chat) return;
    const index = s.entries.findIndex(entry => entry.id === id);
    if (s.query || !data) {
      if (index >= 0) s.entries.splice(index, 1);
    } else {
      const { text, can_edit, hit, ...entry } = data;
      if (index >= 0) s.entries[index] = entry;
      else s.entries.unshift(entry);
    }
    if (s.query || s.next || s.partial || uncertain) {
      s.retry = true;
      s.partial = false;
      s.next = null;
      s.cursors.clear();
    }
    renderRows(s);
  }
  function lockDirectory(s, locked) {
    if (chat) return;
    for (const control of [s.input, s.searchButton, s.add, ...s.rows.querySelectorAll("button")]) {
      control.disabled = locked;
    }
  }
  function resetDetail(s) {
    s.view++;
    if (s.lock) lockDirectory(s, false);
    s.heading = s.actions = s.feedback = null;
    s.editor = s.lock = s.item = s.origin = null;
    s.detail.hidden = true;
    wipe(s.detail);
    if (chat) return;
    s.panel.removeAttribute("data-detail");
    for (const control of s.buttons) control.removeAttribute("aria-current");
    for (const setting of s.setting.querySelectorAll("button")) setting.disabled = false;
  }
  function beginDetail(s, item, index) {
    s.view++;
    if (!chat && !s.origin) s.origin = { id: item?.id, index, top: win?.scrollY, list: s.rows.scrollTop };
    if (s.lock) lockDirectory(s, false);
    s.heading = s.actions = s.feedback = null;
    s.editor = s.lock = s.draft = null;
    s.item = item;
    s.panel.setAttribute("data-detail", "");
    s.detail.hidden = false;
    s.detail.scrollTop = 0;
    wipe(s.detail);
    if (!chat) {
      tell(s.notice, "");
      for (const setting of s.setting.querySelectorAll("button")) setting.disabled = false;
      for (const [i, control] of s.buttons.entries()) {
        if (item && s.entries[i]?.id === item.id) control.setAttribute("aria-current", "true");
        else control.removeAttribute("aria-current");
      }
      if (s.retry && !s.rows.children.length) renderRows(s);
      s.detail.append(button(s, t("back"), () => leave(s, () => back(s)), "mem-back mem-quiet", "back"));
    }
  }
  function back(s) {
    if (chat) {
      const opener = s.opener;
      clear();
      if (opener?.isConnected !== false && !opener?.disabled) opener?.focus({ preventScroll: true });
      return;
    }
    const origin = s.origin;
    const index = s.entries.findIndex(entry => entry.id === origin?.id);
    const focus = origin?.index == null ? s.add :
      s.buttons[index] || s.buttons[origin.index] || s.buttons.at(-1) || s.input;
    resetDetail(s);
    if (origin) {
      s.rows.scrollTop = origin.list;
      if (origin.top != null) win?.scrollTo?.({ top: origin.top, behavior: "instant" });
    }
    reveal(focus);
  }

  function openRow(s, item, index) {
    s.origin = null;
    beginDetail(s, item, index);
    return readNote(s, item, item.hit);
  }
  function readNote(s, item, part) {
    const progress = status();
    tell(progress, "load");
    s.detail.append(progress);
    let changed = false;
    return request(s, { action: "open", ...ref(item) }, data => {
      changed = validRef(data) && !same(data, item);
      return !changed && same(data, item) && detail(data);
    }, (data, error) => {
      if (changed) error = "outdated";
      if (!data || (chat && (data.paused || data.expired || !range(part, linesOf(data.text).length)))) {
        tell(progress, error === "failure" ? "failure" : "outdated", true);
        if (error === "failure") {
          const retry = button(s, t("retry"), () => {
            retry.remove();
            progress.remove();
            return readNote(s, item, part);
          }, "", "refresh");
          s.detail.append(retry);
          reveal(retry);
        } else if (!chat) {
          updateListing(s, item.id, null, true);
          const retry = button(s, t("retry"), () => search(s), "", "refresh");
          s.detail.append(retry);
          reveal(retry);
        }
        return;
      }
      showNote(s, data, part);
    });
  }
  function linesLabel(part) {
    const { line_start: start, line_end: end } = part;
    return start === end ? t("line", start) : t("lines", start + "–" + end);
  }
  function sourceButton(s, source) {
    const id = source.turn_id;
    if (!chat || s.unlinked || source.kind !== "chat" || !positive(id) || !onSource || !canOpenSource) return;
    const available = () => {
      try { return canOpenSource(id) === true; } catch { return false; }
    };
    if (!available()) return;
    const go = button(s, t("original"), () => {
      // The original message is inert while the modal is open.
      // 先解除弹层对聊天页面的焦点限制，原消息失效时留在当前详情。
      if (available() && current(s)) {
        s.transferring = true;
        s.panel.close();
        let located = false;
        try { located = current(s) && onSource(id) === true; } catch { /* Unavailable. */ }
        s.transferring = false;
        if (!current(s)) return;
        if (located) { clear(); return; }
        s.panel.showModal();
      }
      go.remove();
      s.heading.focus({ preventScroll: true });
    }, "mem-quiet", "quote");
    return go;
  }
  function article(data, part) {
    const text = el("div", "mem-text");
    const lines = linesOf(data.text);
    if (range(part, lines.length)) {
      const start = lines.slice(0, part.line_start - 1).reduce((n, line) => n + line.length + 1, 0);
      const selected = extract(lines, part);
      const mark = el("mark", "", selected);
      text.append(data.text.slice(0, start), mark, data.text.slice(start + selected.length));
    } else text.textContent = data.text;
    return text;
  }
  function showNote(s, data, part, feedback) {
    beginDetail(s, data);
    const heading = s.heading = el("h2", "mem-heading", data.title);
    heading.tabIndex = -1;
    const meta = el("div", "mem-meta");
    meta.append(el("span", "", t(data.source.kind)), el("span", "", fmt.format(data.updated_at * 1000)),
      el("span", "", t("version", data.revision)));
    if (data.paused) meta.append(el("span", "mem-paused", t("paused")));
    if (data.expired) meta.append(el("span", "mem-paused", t("expired")));
    if (part) meta.append(el("span", "mem-reason", linesLabel(part)));
    if (!data.can_edit) meta.append(el("span", "", t("readOnly")));
    const source = sourceButton(s, data.source);
    if (source) meta.append(source);
    const text = article(data, part);
    const actions = el("div", "mem-actions");
    if (data.can_edit) actions.append(button(s, t("edit"), () => editor(s, data, part), "mem-main", "edit"));
    if (!data.expired) {
      actions.append(button(s, t(data.paused ? "resume" : "pause"), () =>
        save(s, { action: "pause", ...ref(data), paused: !data.paused }), "", data.paused ? "begin" : "pause"));
    }
    actions.append(button(s, t("delete"), async () => {
      if (await ask(s, t("deleteScope"), "delete") && s.item === data) {
        return save(s, { action: "delete", ...ref(data), confirm: true });
      }
    }, "mem-danger"));
    s.feedback = status();
    s.actions = actions;
    s.detail.append(heading, meta, actions, s.feedback, text);
    if (feedback) tell(s.feedback, feedback);
    reveal(heading);
    text.querySelector("mark")?.scrollIntoView?.({ block: "nearest" });
  }

  function field(parent, label, type, value = "") {
    const wrapper = el("label", "mem-field", label);
    const input = el(type === "textarea" ? "textarea" : "input");
    if (type !== "textarea") input.type = type;
    input.value = value;
    input.autocomplete = "off";
    input.spellcheck = false;
    input.setAttribute("autocapitalize", "off");
    wrapper.append(input);
    parent.append(wrapper);
    return input;
  }
  function editor(s, data, part, seed = {}, prior) {
    beginDetail(s, data);
    if (!chat) {
      for (const setting of s.setting.querySelectorAll("button")) setting.disabled = true;
    }
    const form = el("form", "mem-editor");
    form.noValidate = true;
    form.autocomplete = "off";
    const edit = s.editor = { form, data, part, prior };
    if (seed.source) edit.source = { turn_id: seed.source.turn_id, text: seed.text };
    const title = el("h2", "mem-heading", data ? data.title : t("new"));
    form.append(title);
    if (data) {
      const lines = linesOf(data.text);
      const initial = range(part, lines.length) ? part : { line_start: 1, line_end: lines.length };
      // Never apply an old excerpt to an entire newer document by default.
      // 新版有多行时需重新选段，不能默认用旧摘录覆盖全文。
      edit.needsRange = prior !== undefined && lines.length > 1 && !range(part, lines.length);
      edit.start = initial.line_start;
      edit.end = initial.line_end;
      edit.expected = extract(lines, initial);
      if (lines.length > 1) linePicker(s, edit, lines);
      const original = el("details", "mem-original");
      original.append(el("summary", "", t("before")), el("div", "mem-text", edit.expected));
      form.append(original);
      edit.original = original.querySelector(".mem-text");
    } else edit.title = field(form, t("title"), "text", seed.title || "");
    edit.text = field(form, t(data ? "editText" : "text"), "textarea", data ? edit.expected : seed.text || "");
    edit.text.rows = 6;
    if (prior !== undefined) {
      const draft = el("details", "mem-original");
      draft.open = true;
      edit.useDraft = button(s, t("useDraft"), async () => {
        if (edit.needsRange) return;
        if (edit.text.value !== edit.expected && !await ask(s, t("reset"), "useDraft")) return;
        if (current(s) && s.editor === edit) { edit.text.value = prior; reveal(edit.text); }
      });
      draft.append(el("summary", "", t("prior")), el("div", "mem-text", prior), edit.useDraft);
      form.append(draft);
    }
    const actions = s.actions = el("div", "mem-actions mem-save");
    const submit = edit.submit = el("button", "mem-main", t(data ? "confirmEdit" : "save"));
    submit.type = "submit";
    if (data) {
      actions.append(button(s, t("cancel"), () => leave(s, () => showNote(s, data, part)), "mem-quiet"));
    } else if (!chat) {
      actions.append(button(s, t("cancel"), () => leave(s, () => back(s)), "mem-quiet"));
    }
    actions.append(submit);
    s.feedback = status();
    form.append(s.feedback, actions);
    form.addEventListener("submit", event => {
      event.preventDefault();
      if (canAct(s, form) && s.editor === edit && !s.lock && !event.isComposing) return submitEdit(s, edit);
    });
    s.detail.append(form);
    if (edit.needsRange) {
      edit.text.readOnly = edit.useDraft.disabled = submit.disabled = true;
      reveal(edit.range.querySelector("input"));
    } else reveal(edit.title || edit.text);
  }

  function linePicker(s, edit, lines) {
    const selection = el("div", "mem-selection");
    const label = () => linesLabel({ line_start: edit.start, line_end: edit.end });
    const fields = el("div", "mem-range");
    fields.hidden = !edit.needsRange;
    const from = field(fields, t("from"), "number", String(edit.start));
    const to = field(fields, t("to"), "number", String(edit.end));
    for (const input of [from, to]) { input.min = "1"; input.max = String(lines.length); input.inputMode = "numeric"; }
    const toggle = edit.toggle = button(s, label(), () => {
      fields.hidden = !fields.hidden;
      toggle.setAttribute("aria-expanded", String(!fields.hidden));
      if (!fields.hidden) reveal(from);
    }, "mem-quiet", "down");
    toggle.setAttribute("aria-expanded", String(!fields.hidden));
    const choose = async () => {
      if (s.lock) return;
      const next = { line_start: Number(from.value), line_end: Number(to.value) };
      if (!range(next, lines.length)) { tell(s.feedback, "range", true); return; }
      if (edit.text.value !== edit.expected && !await ask(s, t("reset"), "set")) return;
      if (!current(s) || s.editor !== edit) return;
      if (edit.needsRange) {
        edit.needsRange = edit.text.readOnly = edit.useDraft.disabled = edit.submit.disabled = false;
      }
      edit.start = next.line_start;
      edit.end = next.line_end;
      edit.expected = edit.text.value = edit.original.textContent = extract(lines, next);
      toggle.replaceChildren(createProductIcon(doc, "down"), label());
      toggle.setAttribute("aria-expanded", "false");
      fields.hidden = true;
      tell(s.feedback, "");
      reveal(edit.text);
    };
    fields.append(button(s, t("set"), choose));
    fields.addEventListener("keydown", event => {
      if (event.key === "Enter" && event.target?.tagName === "INPUT" && !event.isComposing) {
        event.preventDefault();
        if (canAct(s, fields)) return choose();
      }
    });
    selection.append(toggle, fields);
    edit.form.append(selection);
    edit.range = fields;
  }

  async function submitEdit(s, edit) {
    const value = edit.text.value;
    if (!withinLimit(value)) { tell(s.feedback, "tooLarge", true); return; }
    if (/[\r\0]/.test(value)) { tell(s.feedback, "invalid", true); return; }
    let body;
    if (!edit.data) {
      const title = edit.title.value;
      if (!validTitle(title)) { tell(s.feedback, "titleLimit", true); return; }
      if (!value.trim()) { tell(s.feedback, "invalid", true); return; }
      const request_id = newClientId();
      body = { action: "create", title, text: value, request_id };
      if (edit.source?.text === value) body.source = { turn_id: edit.source.turn_id };
    } else {
      if (edit.needsRange || (edit.range && !edit.range.hidden)) {
        edit.range.hidden = false;
        edit.toggle.setAttribute("aria-expanded", "true");
        tell(s.feedback, "range", true);
        reveal(edit.range.querySelector("input"));
        return;
      }
      if (edit.expected === value) { tell(s.feedback, "noChange", true); return; }
      body = { action: "correct", ...ref(edit.data), line_start: edit.start, line_end: edit.end,
        expected: edit.expected, replacement: value };
      const next = revised(edit.data.text, body);
      if (!next.trim()) { tell(s.feedback, "invalid", true); return; }
      if (!withinLimit(next)) { tell(s.feedback, "tooLarge", true); return; }
      if (!await ask(s, linesLabel(body) + " · " + t("confirmText"), "confirmEdit", false) ||
          s.editor !== edit || value !== edit.text.value) return;
    }
    return save(s, body);
  }

  function confirmed(data, body, original) {
    if (body.action === "delete") return same(data, body) && data.status === "removed";
    if (!detail(data)) return false;
    if (body.action === "create") {
      return data.title === body.title && data.text === body.text &&
        (data.source.turn_id === undefined || data.source.turn_id === body.source?.turn_id);
    }
    if (data.id !== body.id || data.title !== original.title) return false;
    if (body.action === "pause") {
      return data.generation === body.generation + 1 && data.revision === body.revision &&
        data.paused === body.paused && data.text === original.text;
    }
    return data.generation === body.generation && data.revision > body.revision &&
      data.text === revised(original.text, body);
  }

  function freezeEditor(s, locked) {
    for (const field of s.detail.querySelectorAll("input,textarea")) field.readOnly = locked;
    for (const control of s.detail.querySelectorAll("button")) {
      if (!control.className.includes("mem-back")) control.disabled = locked;
    }
  }
  function save(s, body) {
    if (s.lock || s.pending || isWriting() || !current(s)) return;
    const original = s.item;
    s.interrupted = false;
    freezeEditor(s, true);
    tell(s.feedback, "writing");
    return request(s, body, data => confirmed(data, body, original), (data, failure) => {
      if (failure === "invalid" || failure === "tooLarge") {
        if (s.interrupted && (s.editor?.data || s.editor?.source)) return detachDraft(s);
        freezeEditor(s, false);
        tell(s.feedback, failure, true);
        s.actions.scrollIntoView?.({ block: "nearest" });
        return;
      }
      onChange?.();
      if (!current(s)) return;
      if (!data) {
        recover(s, body, failure);
        return;
      }
      const deleted = body.action === "delete";
      updateListing(s, data.id, deleted ? null : data);
      if (deleted) {
        if (chat) {
          beginDetail(s, null);
          const message = status();
          tell(message, "removed");
          s.detail.append(message);
          s.close.focus();
        } else {
          back(s);
          tell(s.notice, "removed");
        }
      } else {
        showNote(s, data, null, body.action === "correct" ? "corrected" : "saved");
      }
    }, true);
  }

  function recover(s, body, failure) {
    s.view++;
    s.lock = failure;
    updateListing(s, body.id, null, true);
    lockDirectory(s, true);
    if (!chat) for (const setting of s.setting.querySelectorAll("button")) setting.disabled = true;
    const conflict = failure === "conflict" && s.editor;
    tell(s.feedback, failure === "uncertain" ? "uncertain" : conflict ? "conflict" : "outdated", true);
    if (!s.editor) {
      // A failed change can mean the original no longer exists. Hide the unverified copy.
      // 删除或停用后旧正文可能已失效，确认前不再展示。
      s.detail.querySelector(".mem-text")?.remove();
    }
    s.actions.hidden = true;
    const review = el("div", "mem-review");
    const check = button(s, t("check"), () => inspect(s, body, review), "", "refresh");
    s.detail.append(check, review);
    reveal(check);
  }

  // Find an updated reference by identity only. A missing item, duplicate title or similar text
  // cannot establish that a write succeeded. Read one page at a time at the user's request.
  // 只用原编号核对新版本，列表缺项或同名同文都不能当作成功凭据。每页由本人主动读取。
  function inspect(s, body, review, cursor = null, seen = new Set()) {
    wipe(review);
    const progress = status();
    review.append(progress);
    tell(progress, "load");
    return request(s, listQuery("", cursor), page, data => {
      if (!data || (data.next_cursor && (seen.has(data.next_cursor) || data.next_cursor === cursor))) {
        tell(progress, "failure", true);
        return;
      }
      if (cursor) seen.add(cursor);
      const target = data.items.find(item => item.id === body.id);
      if (target) return compare(s, body, target, review);
      tell(progress, body.id ? "missing" : data.items.length ? "latest" : "empty");
      if (!body.id) {
        for (const item of data.items) {
          review.append(row(s, item, () => compare(s, body, item, review), false));
        }
      }
      if (data.next_cursor) {
        review.append(button(s, t("more"), () => inspect(s, body, review, data.next_cursor, seen), "", "down"));
      }
      progress.scrollIntoView?.({ block: "nearest" });
    });
  }
  function compare(s, body, target, review) {
    wipe(review);
    const progress = status();
    review.append(progress);
    tell(progress, "load");
    return request(s, { action: "open", ...ref(target) }, data => same(data, target) && detail(data), (data, error) => {
      if (!data) { tell(progress, error === "failure" ? "failure" : "outdated", true); return; }
      tell(progress, "latest");
      review.append(el("h3", "mem-heading", data.title), article(data));
      if (s.lock === "conflict" && body.action === "correct" && body.id === data.id && data.can_edit) {
        review.append(button(s, t("restart"), () => editor(s, data, null, {}, s.editor.text.value), "mem-main", "edit"));
      }
      progress.scrollIntoView?.({ block: "nearest" });
    });
  }

  // Reconnecting never relinks a source. Only an explicit read of the same version can
  // restore a correction. A conversation reset also removes that option.
  // 重连后不再关联原消息。本人重读核对同一版本后才能继续更正，换代后只保留本人草稿。
  function detachDraft(s, invalidated = false) {
    const edit = s.editor;
    const unknown = s.writing || s.lock === "uncertain";
    const keepPrior = edit?.prior !== undefined && edit.text.value === edit.expected;
    const draft = s.draft || {
      text: keepPrior ? edit.prior : edit?.text.value, title: edit?.title?.value,
      prior: keepPrior ? undefined : edit?.prior, needsRange: keepPrior,
      target: edit?.data && { ...ref(edit.data), title: edit.data.title, text: edit.data.text },
      part: { line_start: edit?.start, line_end: edit?.end },
    };
    if (invalidated || unknown) delete draft.target;
    stopRead(s);
    s.writing = false;
    beginDetail(s, null);
    if (unknown) s.lock = "uncertain";
    const progress = status();
    if (draft.text === undefined) {
      s.detail.append(progress);
      tell(progress, "checkLibrary");
      return;
    }
    s.draft = draft;
    const heading = s.heading = el("h2", "mem-heading", t("prior"));
    heading.tabIndex = -1;
    s.detail.append(heading, progress);
    tell(progress, unknown ? "checkLibrary" : "unlinked");
    if (!unknown) {
      const actions = el("div", "mem-actions");
      const original = draft.target;
      if (original) {
        const check = button(s, t("recheck"), () => {
          check.disabled = true;
          tell(progress, "load");
          return request(s, { action: "open", ...ref(original) }, data =>
            same(data, original) && detail(data) && data.can_edit && !data.paused && !data.expired &&
            data.text === original.text && data.title === original.title, data => {
            if (!data) { check.disabled = false; tell(progress, "outdated", true); return; }
            if (draft.needsRange) editor(s, data, null, {}, draft.text);
            else {
              editor(s, data, draft.part, {}, draft.prior);
              s.editor.text.value = draft.text;
            }
          });
        }, "mem-main", "refresh");
        actions.append(check);
      }
      actions.append(button(s, t("saveAs"), () => {
        stopRead(s);
        editor(s, null, null, { title: draft.title, text: draft.text }, draft.prior);
      }, original ? "" : "mem-main", "plus"));
      s.detail.append(actions);
    }
    if (draft.title) s.detail.append(el("h3", "mem-heading", draft.title));
    if (draft.text) s.detail.append(el("div", "mem-text", draft.text));
    if (draft.prior !== undefined) {
      const previous = el("details", "mem-original");
      previous.append(el("summary", "", t("prior")), el("div", "mem-text", draft.prior));
      s.detail.append(previous);
    }
  }

  // Keep the editor out of the document until revalidated. A queued confirmation cannot
  // authorize a new write. A submitted operation is never replayed.
  // 核权前将编辑器移出页面。旧确认失效，不重发已提交的操作。
  function suspend({ invalidated = false } = {}) {
    const s = active;
    if (!s) return false;
    if (s.suspension) {
      if (invalidated) {
        s.suspension.focus = null;
        s.suspension.top = 0;
        detachDraft(s, true);
      }
      return true;
    }
    if (!hasDraft()) { clear(); return false; }
    s.asking = null;
    s.unlinked = true;
    s.interrupted = s.writing;
    if (!s.writing) stopRead(s);
    s.panel.removeAttribute("aria-busy");
    const gate = el("div", "mem-detail");
    const progress = status();
    gate.append(progress);
    const state = s.suspension = { gate, focus: doc.activeElement, top: s.detail.scrollTop };
    state.ready = new Promise(resolve => { state.release = resolve; });
    s.detail.remove();
    s.detail.querySelector(".mem-review")?.replaceChildren();
    if (invalidated || (!s.writing && !s.lock && (s.editor?.data || s.editor?.source || s.draft))) {
      detachDraft(s, invalidated);
      state.focus = null;
      state.top = 0;
    }
    s.panel.append(gate);
    tell(progress, "checking");
    s.close.focus({ preventScroll: true });
    return true;
  }
  function resume() {
    const s = active;
    if (!s?.suspension) return false;
    const context = getContext();
    if (s.panel.isConnected === false || owner(context) !== s.key) { clear(); return false; }
    if (context.me.chat_generation !== s.generation) {
      s.generation = context.me.chat_generation;
      suspend({ invalidated: true });
    }
    const { gate, focus, top, release } = s.suspension;
    s.suspension = s.asking = null;
    release();
    gate.remove();
    s.panel.append(s.detail);
    s.detail.scrollTop = top;
    if (s.pending) s.panel.setAttribute("aria-busy", "true");
    if (s.draft) reveal(s.heading);
    else if (focus && s.detail.contains(focus) && !focus.disabled) focus.focus({ preventScroll: true });
    return true;
  }
  async function closeSuspended(s) {
    if (s !== active || s.asking || !s.suspension) return;
    const ticket = s.asking = {};
    try {
      if (hasDraft() && await confirmDiscard(t(s.writing || s.lock === "uncertain" ? "closePending" : "leaving"),
        t(s.editor || s.draft ? "discard" : "close"), true) !== true) return;
      if (active === s && s.asking === ticket) back(s);
    } catch { /* Keep the draft if confirmation is unavailable. 保留未确认舍弃的草稿。 */ }
    finally { if (s.asking === ticket) s.asking = null; }
  }

  // A keyboard may shrink only the visual viewport. Wait for layout and preserve the
  // user's own scroll, zoom and focus. Never focus a control again on resize.
  // 键盘可能只缩短可视区域。等布局稳定后按需露出原输入框，手动滚动、缩放或移焦优先。
  function watchEditorSize(s) {
    if (!win?.requestAnimationFrame) return;
    const viewport = win.visualViewport;
    const height = () => Math.min(win.innerHeight || Infinity, viewport?.height || Infinity);
    let previous = height(), frame;
    const cancel = () => {
      if (frame != null) win.cancelAnimationFrame?.(frame);
      frame = null;
    };
    const resize = () => {
      const old = previous;
      previous = height();
      if (old === previous) return;
      cancel();
      const edit = s.editor, field = doc.activeElement;
      if (previous > old || viewport?.scale > 1 || !edit || !field || field.readOnly ||
          !(field === edit.text || field === edit.title || (field.tagName === "INPUT" && edit.range?.contains(field)))) return;
      const pageTop = win.scrollY, paneTop = s.detail.scrollTop, offset = viewport?.offsetTop;
      frame = win.requestAnimationFrame(() => {
        frame = null;
        if (active !== s || s.editor !== edit || s.suspension || isWriting() || s.lock || !field.isConnected ||
            doc.hidden || doc.activeElement !== field || viewport?.scale > 1 || viewport?.offsetTop !== offset ||
            win.scrollY !== pageTop || s.detail.scrollTop !== paneTop) return;
        const context = getContext();
        if (owner(context) !== s.key || (chat && context.me.chat_generation !== s.generation)) return;
        const top = offset || 0;
        const pane = chat || s.detail.scrollHeight > s.detail.clientHeight ? s.detail.getBoundingClientRect() : null;
        const bottom = Math.min(top + height(), pane?.bottom ?? Infinity);
        const box = field.getBoundingClientRect();
        if (!box.height || box.bottom <= bottom - 4 || box.top < top || box.top >= top + old) return;
        const room = bottom - Math.max(top, pane?.top ?? top);
        const action = field === edit.text && edit.submit.getBoundingClientRect();
        const style = win.getComputedStyle(field);
        const margins = (parseFloat(style.scrollMarginTop) || 0) + (parseFloat(style.scrollMarginBottom) || 0);
        const together = action && action.bottom >= box.bottom && action.bottom - box.top + margins <= room;
        (together ? edit.submit : field).scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
      });
    };
    win.addEventListener("resize", resize);
    viewport?.addEventListener("resize", resize);
    return () => {
      cancel();
      win.removeEventListener("resize", resize);
      viewport?.removeEventListener("resize", resize);
    };
  }

  function mount(opener) {
    if (chat && active) {
      current(active);
      if (active) return;
    }
    const context = getContext();
    const key = owner(context);
    clear();
    if (!key || context.me.page_context !== pageBinding) return;
    const panel = el(chat ? "dialog" : "section", chat ? "memory-dialog" : "memory-panel");
    panel.lang = lang;
    panel.setAttribute("aria-label", t("memory"));
    const s = active = { panel, key, opener, generation: context.me.chat_generation,
      view: 0, entries: [], buttons: [], cursors: new Set(),
      detail: el("section", "mem-detail"), notice: status() };
    const hide = () => { if (s === active) clear(); };
    win?.addEventListener?.("pagehide", hide);
    const viewport = chat ? win?.visualViewport : null;
    const fit = () => {
      if (!viewport || (s.suspension ? active !== s : !current(s))) return;
      if (viewport.scale > 1) {
        panel.style.removeProperty("--mem-height");
        panel.style.removeProperty("--mem-top");
        return;
      }
      panel.style.setProperty("--mem-height", viewport.height + "px");
      panel.style.setProperty("--mem-top", viewport.offsetTop + "px");
    };
    const unwatch = watchEditorSize(s);
    s.detach = () => {
      unwatch?.();
      win?.removeEventListener?.("pagehide", hide);
      viewport?.removeEventListener?.("resize", fit);
      viewport?.removeEventListener?.("scroll", fit);
    };
    const dismiss = () => s.suspension ? closeSuspended(s) : leave(s, () => back(s));
    const escape = () => {
      const edit = s.editor;
      if (s.suspension || s.lock || !edit?.data) return dismiss();
      if (!current(s) || isWriting()) return;
      if (edit.range && !edit.range.hidden) {
        edit.range.hidden = true;
        edit.toggle.setAttribute("aria-expanded", "false");
        tell(s.feedback, "");
        reveal(edit.toggle);
        return;
      }
      return leave(s, () => showNote(s, edit.data, edit.part));
    };
    panel.addEventListener("keydown", event => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
          event.ctrlKey || event.metaKey || event.altKey || s.detail.hidden) return;
      event.preventDefault();
      event.stopPropagation();
      return escape();
    });
    if (chat) {
      const head = el("div", "mem-dialog-head");
      s.close = button(s, t("close"), dismiss, "mem-quiet", "close", true);
      head.append(el("span", "", t("memory")), s.close);
      panel.append(head, s.detail);
      panel.addEventListener("cancel", event => { event.preventDefault(); return escape(); });
      panel.addEventListener("close", () => { if (!panel.open && !s.transferring) hide(); });
      let outside = false;
      const backdrop = event => {
        if (event.target !== panel) return false;
        const box = panel.getBoundingClientRect();
        return event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom;
      };
      panel.addEventListener("pointerdown", event => { outside = backdrop(event); });
      panel.addEventListener("click", event => {
        if (outside && backdrop(event)) { outside = false; return dismiss(); }
        outside = false;
      });
      doc.body.append(panel);
      viewport?.addEventListener?.("resize", fit);
      viewport?.addEventListener?.("scroll", fit);
      fit();
      panel.showModal();
    } else {
      const layout = el("div", "mem-layout");
      s.rows = el("div", "mem-directory");
      s.detail.hidden = true;
      layout.append(s.rows, s.detail);
      panel.append(toolbar(s), s.notice, layout);
      root.replaceChildren(panel);
    }
    return s;
  }

  async function load() {
    const s = active && current(active) ? active : mount();
    if (!s || s.initializing || s.editor || hasDraft() || isWriting()) return;
    stopRead(s);
    tell(s.notice, "load");
    s.initializing = s.input.disabled = s.searchButton.disabled = s.add.disabled = true;
    try { await readSetting(s, true); }
    finally { s.initializing = s.input.disabled = s.searchButton.disabled = s.add.disabled = false; }
  }
  function focusSearch() {
    const s = active;
    if (!current(s) || s.lock || s.initializing || isWriting() || s.input.getClientRects?.().length === 0) return false;
    reveal(s.input);
    s.input.select?.();
    return true;
  }
  function commands() {
    const s = active;
    if (!current(s) || s.initializing || isWriting()) return [];
    const view = s.view, result = [];
    const add = (id, label, icon, action) => result.push({
      id: "memory-" + id, label: t(label), icon, keywords: COPY[label].join(" "),
      run: () => current(s) && s.view === view && !s.initializing && !isWriting() ? action() : false,
    });
    if (!s.editor && !s.lock) add("new", "new", "plus", () => leave(s, () => editor(s)));
    if (!s.detail.hidden) add("back", "back", "back", () => leave(s, () => back(s)));
    return result;
  }
  function open(item, opener) {
    if (!validRef(item) || !range(item) || (item.status !== undefined && item.status !== "current")) return false;
    const s = mount(opener);
    if (!s) return false;
    const { line_start, line_end } = item;
    return readNote(s, ref(item), { line_start, line_end });
  }
  function create(seed, opener) {
    if (typeof seed?.text !== "string" || (seed.title !== undefined && typeof seed.title !== "string") ||
        (seed.source !== undefined && !positive(seed.source?.turn_id))) return false;
    const s = mount(opener);
    if (!s) return false;
    editor(s, null, null, seed);
    return true;
  }
  const lifecycle = { clear, hasDraft, isWriting };
  return chat ? { ...lifecycle, open, create, suspend, resume } : { ...lifecycle, load, focusSearch, commands };
}

export function createMemoryUI(options) { return memory(options, false); }
export function createMemoryDialog(options) { return memory(options, true); }
