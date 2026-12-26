// Chat owns receipt counts, not a copy of the memory library. Only an explicit
// action loads the editor or requests the references for one delivered reply.
// 对话只持有已送达回复的计数。点开才查这一条的引用，主动查看或保存才加载弹层。
import { canManageMemory, createProductIcon } from "./product-shell.js";
import { boundAPI } from "./api.js";
import { RequestScope } from "./query.js";
import { taskLocale } from "./task-model.js";

const API = "/api/v3/memory";
const COPY = {
  skip: ["本次不自动查找记忆", "本次不自動查找記憶", "Skip memory recall once", "今回は記憶を自動検索しない"],
  save: ["存为记忆", "存為記憶", "Save as memory", "記憶として保存"],
  receipt: ["本次带入 {n} 条记忆", "本次帶入 {n} 條記憶", "{n} memories included", "今回の記憶 {n} 件"],
  one: ["本次带入 1 条记忆", "本次帶入 1 條記憶", "1 memory included", "今回の記憶 1 件"],
  phrase: ["原文匹配", "原文符合", "Phrase match", "フレーズ一致"],
  title: ["标题匹配", "標題符合", "Title match", "タイトル一致"],
  terms: ["关键词匹配", "關鍵字符合", "Keyword match", "キーワード一致"],
  lines: ["第 {n} 行", "第 {n} 行", "Lines {n}", "{n} 行目"],
  line: ["第 {n} 行", "第 {n} 行", "Line {n}", "{n} 行目"],
  updated: ["已更新", "已更新", "Updated", "更新済み"],
  paused: ["已停用", "已停用", "Paused", "停止中"],
  expired: ["已过期", "已過期", "Expired", "期限切れ"],
  removed: ["已删除", "已刪除", "Deleted", "削除済み"],
  unavailable: ["不可用", "無法使用", "Unavailable", "利用不可"],
  loading: ["正在核对…", "正在核對…", "Checking…", "確認中…"],
  stale: ["这份记录已失效。", "這份記錄已失效。", "This record is no longer available.", "この記録は無効です。"],
  error: ["暂时无法核对，请稍后重试。", "暫時無法核對，請稍後重試。", "Couldn’t verify this. Try again later.", "確認できません。後でもう一度お試しください。"],
  shorter: ["请选择较短的一段。", "請選取較短的一段。", "Select a shorter passage.", "より短い範囲を選んでください。"],
  mixed: ["请在同一条消息内选择原文。", "請在同一則訊息內選取原文。", "Select text inside one message.", "一つのメッセージ内で選んでください。"],
};

const positive = n => Number.isSafeInteger(n) && n > 0;
const exact = (value, keys) => value && typeof value === "object" && !Array.isArray(value) &&
  Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
const past = ["updated", "paused", "expired", "removed", "unavailable"];
function validItem(item) {
  if (!["phrase", "title", "terms"].includes(item?.reason)) return false;
  if (past.includes(item.status)) return exact(item, ["status", "reason"]);
  return item.status === "current" &&
    exact(item, ["status", "reason", "id", "generation", "revision", "line_start", "line_end"]) &&
    typeof item.id === "string" && /^[a-f0-9]{32}$/.test(item.id) &&
    positive(item.generation) && positive(item.revision) && positive(item.line_start) &&
    positive(item.line_end) && item.line_start <= item.line_end && item.line_end <= 65536;
}

function ownMessage(turn, principal) {
  if (!positive(turn?.id) || turn.kind !== "message" || turn.channel !== "web" ||
      turn.approvals?.length || turn.meta?.forwarded || turn.meta?.voice || turn.meta?.attachments?.length ||
      typeof turn.text !== "string" || !turn.text.trim()) return false;
  if (turn.direction === "in") return turn.meta?.principal_id === principal && !turn.text.trimStart().startsWith("/");
  return turn.direction === "out" && turn.meta?.final_response === true &&
    (turn.meta.principal_id == null || turn.meta.principal_id === principal);
}

export function createChatMemory({
  document: doc, log, getContext, lookup, locate, notice, onAccessLost, resolve, fetcher,
  loadDialog = () => import("./memory.js"),
}) {
  const initial = getContext();
  if (!canManageMemory(initial)) return null;
  const { space, epoch, me: { page_context: page } } = initial;
  const { id: principal, authz_version: version } = initial.me.principal;
  const lang = taskLocale(doc), index = ["zh-CN", "zh-TW", "en", "ja"].indexOf(lang);
  const t = (key, n) => COPY[key][index].replace("{n}", n);
  let stopped = false, supported = false, enabled = false, eligible = true;
  let preferenceVersion = null, preferenceRead = null, preferenceSequence = 0;
  let receipt = null, dialog = null, opening = false, sequence = 0;
  let connection = 0, openedAt = 0, openedFor, invalidatedAt = 0, paused = null, release;
  const expired = new WeakSet();
  const scope = new RequestScope({ resolve: path => boundAPI(resolve ? resolve(path) : path, space, page), fetcher, onAccessLost: status => {
    if (!current()) return;
    clear();
    onAccessLost(status);
  } });
  scope.setContext(principal);
  function current() {
    if (stopped) return null;
    const next = getContext();
    return canManageMemory(next) && next.space === space && next.epoch === epoch && next.me.page_context === page &&
      next.me.principal.id === principal && next.me.principal.authz_version === version ? next : null;
  }
  const generation = () => current()?.me.chat_generation;
  const sameOpening = () => connection === openedAt && generation() === openedFor;
  function element(tag, cls, text) {
    const node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (tag === "button") node.type = "button";
    if (text !== undefined) node.textContent = text;
    return node;
  }

  const control = element("label", "memory-skip");
  control.lang = lang;
  control.hidden = true;
  const skip = element("input");
  skip.type = "checkbox";
  skip.autocomplete = "off";
  skip.setAttribute("aria-label", t("skip"));
  control.append(skip, element("span", "", t("skip")));
  function setEligible(value) {
    eligible = value;
    control.hidden = !eligible || !current() || (!enabled && !skip.checked);
  }
  function recallVersion() {
    if (!positive(preferenceVersion) || !enabled || !eligible || skip.checked || skip.disabled ||
        !control.isConnected || control.hidden || doc.hidden || paused || !current() ||
        control.checkVisibility?.({ visibilityProperty: true, checkVisibilityCSS: true }) === false) return null;
    return preferenceVersion;
  }
  function takeSkip() {
    const chosen = !control.hidden && Boolean(current()) && skip.checked;
    skip.checked = false;
    setEligible(eligible);
    return chosen;
  }
  function restoreSkip(chosen) {
    if (chosen && current()) skip.checked = true;
    setEligible(eligible);
  }
  skip.addEventListener("change", () => setEligible(eligible));

  function cancelPreference() {
    preferenceSequence++;
    preferenceVersion = null;
    preferenceRead?.abort();
    preferenceRead = null;
  }
  async function load() {
    if (paused || !current()) return false;
    // A new check must not share a GET already in flight. The sequence also
    // rejects a transport that delivered an old answer despite cancellation.
    // 每次核对独立读取。即使旧响应在取消后才到达，也只接受最新序号。
    cancelPreference();
    const sequence = preferenceSequence, original = generation();
    const controller = preferenceRead = new AbortController();
    try {
      const pref = await scope.request(API, { signal: controller.signal });
      if (sequence !== preferenceSequence || original !== generation() ||
          !exact(pref, ["enabled", "version"]) || typeof pref.enabled !== "boolean" ||
          !Number.isSafeInteger(pref.version) || pref.version < 0) return false;
      supported = true;
      enabled = pref.enabled && positive(pref.version);
      preferenceVersion = enabled ? pref.version : null;
      setEligible(eligible);
      return true;
    } catch {
      // Older servers have no preference endpoint. Ordinary messages still work.
      // 旧服务端没有这个端点，保留普通对话。
      return false;
    } finally {
      if (sequence === preferenceSequence) {
        preferenceRead = null;
        if (preferenceVersion === null && enabled) { enabled = false; setEligible(eligible); }
      }
    }
  }

  function source(id) {
    if (paused || !current() || !positive(id)) return null;
    const row = lookup(id);
    if (row?.turn?.id !== id || !ownMessage(row.turn, principal) || !row.node?.isConnected ||
        row.node.hidden || !row.node.getClientRects().length ||
        row.node.checkVisibility?.({ visibilityProperty: true, checkVisibilityCSS: true }) === false) return null;
    return row;
  }
  function collapse(refocus = false) {
    if (!receipt) return;
    const { trigger, detail, controller } = receipt;
    receipt = null;
    controller.abort();
    detail.replaceChildren();
    detail.hidden = true;
    trigger.setAttribute("aria-expanded", "false");
    if (refocus && trigger.isConnected) trigger.focus({ preventScroll: true });
  }
  function clear() {
    if (stopped) return;
    stopped = true;
    cancelPreference();
    enabled = supported = skip.checked = false;
    control.hidden = true;
    control.remove();
    collapse();
    release?.();
    paused = release = null;
    scope.dispose();
    dialog?.clear();
    dialog = null;
  }
  function disconnected({ invalidated = false } = {}) {
    if (stopped) return;
    connection++;
    cancelPreference();
    if (invalidated) invalidatedAt = connection;
    collapse();
    if (dialog?.suspend) dialog.suspend({ invalidated });
    else if (!dialog?.hasDraft() && !dialog?.isWriting()) dialog?.clear();
    paused ||= new Promise(resolve => { release = resolve; });
  }
  function resume() {
    if (!current()) return false;
    if (paused) {
      release();
      paused = release = null;
      dialog?.resume?.();
    }
    return true;
  }
  // Hold even failed responses behind the fresh identity check. Never replay a write.
  // 重连先重新核权。即使早先的写入失败，也保留回执等待核验，不自动重发。
  async function verified(work) {
    try { return await work; }
    finally { while (paused) await paused; }
  }
  async function dialogApi(path, { method, body, signal }) {
    const create = body?.action === "create";
    const query = path === API + "/query" && ["list", "open"].includes(body?.action);
    const write = path === API + "/write" && ["create", "correct", "pause", "delete"].includes(body?.action);
    if (!current() || paused || method !== "POST" || !(query || write) ||
        (!create && (openedAt < invalidatedAt || openedFor !== generation())) || (body.source && (!create || !sameOpening()))) {
      throw new DOMException("Cancelled", "AbortError");
    }
    if (create && body.source && !source(body.source.turn_id)) {
      body = { ...body };
      delete body.source;
    }
    const started = connection, original = generation();
    const data = await verified(scope.request(path, { method, json: body, signal }));
    if (!current() || started < invalidatedAt || original !== generation()) throw new DOMException("Cancelled", "AbortError");
    if (create && !body.source && started === connection) { openedAt = started; openedFor = original; }
    return data;
  }
  async function confirm(detail) {
    if (!current() || paused) return false;
    const start = connection, original = generation();
    return await verified(doc.defaultView.confirm(detail)) && start === connection && original === generation();
  }
  function changed() {
    const trigger = receipt?.trigger;
    collapse();
    // The original detail button disappeared after the write. Restore its parent on exit.
    // 修改后明细失效。退出弹层时把焦点还给同一条回复的入口。
    if (trigger) doc.querySelector?.("dialog.memory-dialog[open]")?.addEventListener("close", () => {
      if (current() && trigger.isConnected && doc.activeElement === doc.body) trigger.focus({ preventScroll: true });
    }, { once: true });
  }

  async function show(method, payload, opener, stillHere) {
    if (opening || paused || !current() || !stillHere() || !opener.isConnected ||
        doc.querySelector?.("dialog.memory-dialog[open]")) return;
    opening = true;
    openedAt = connection;
    openedFor = generation();
    opener.setAttribute("aria-busy", "true");
    try {
      if (!dialog) {
        const module = await loadDialog();
        if (!sameOpening() || !opener.isConnected || !stillHere()) return;
        dialog = module.createMemoryDialog({
          document: doc, getContext: () => paused ? null : current(), confirm, api: dialogApi,
          confirmDiscard: detail => Boolean(current()) && doc.defaultView.confirm(detail),
          canOpenSource: id => sameOpening() && Boolean(source(id)),
          onSource: id => {
            if (!sameOpening()) return false;
            const row = source(id);
            if (!row) return false;
            locate(row.node);
            return true;
          },
          onChange: changed,
        });
      }
      const result = dialog[method](payload, opener);
      opening = false;
      const opened = await result;
      if (opened === false && current() && stillHere()) notice(t("stale"));
    } catch {
      if (current() && stillHere()) notice(t("error"));
    } finally {
      opening = false;
      opener.removeAttribute("aria-busy");
    }
  }

  function saveButton(turn, actions, body) {
    const save = element("button", "icon-button write-action save-memory");
    save.lang = lang;
    save.title = t("save");
    save.setAttribute("aria-label", save.title);
    save.append(createProductIcon(doc, "knowledge"));
    // Keep the selection when a pointer transfers focus to the button.
    save.addEventListener("mousedown", event => event.preventDefault());
    save.addEventListener("click", () => {
      const here = () => source(turn.id)?.turn === turn && save.isConnected;
      if (!here()) return;
      const selection = doc.getSelection?.();
      let text = turn.text;
      if (selection && !selection.isCollapsed) {
        if (!body.contains(selection.anchorNode) || !body.contains(selection.focusNode) ||
            selection.rangeCount > 1) return notice(t("mixed"));
        text = selection.toString();
        if (!text.trim()) return notice(t("mixed"));
      }
      if (/[\uD800-\uDFFF]/u.test(text)) return notice(t("mixed"));
      if (text.length > 65536 || new TextEncoder().encode(text).length > 65536) return notice(t("shorter"));
      // Rendered Markdown can differ from the original. Do not claim an exact
      // source when the selected passage isn't present verbatim.
      const seed = { text };
      if (turn.text.includes(text)) seed.source = { turn_id: turn.id };
      return show("create", seed, save, here);
    });
    actions.append(save);
  }

  function rowFor(item, index, active) {
    const opens = item.status === "current";
    const row = element(opens ? "button" : "div", opens ? "memory-match memory-open" : "memory-match");
    row.append(element("span", "", `${index + 1}. ${t(item.reason)}`));
    if (!opens) row.append(element("span", "", t(item.status)));
    else {
      const { id, generation, revision, line_start, line_end } = item;
      const lines = line_start === line_end ? t("line", line_start) : t("lines", `${line_start}–${line_end}`);
      row.append(element("span", "", lines), createProductIcon(doc, "chevron"));
      row.addEventListener("click", () => show("open", { id, generation, revision, line_start, line_end }, row, active));
    }
    return row;
  }

  // Expanding the final reply can put every match underneath the composer.
  // Move only this log, once, and leave the reader's focus and viewport alone.
  // 末条消息的明细可能被输入框挡住。只在用户仍停留此处时挪动对话记录。
  function revealMatches(trigger, detail, top, focus) {
    if (!log?.contains(trigger) || doc.hidden || doc.activeElement !== focus || log.scrollTop !== top) return;
    const frame = log.getBoundingClientRect();
    const anchor = trigger.getBoundingClientRect();
    const height = frame.bottom - frame.top;
    if (height <= 0 || anchor.top >= frame.bottom || anchor.bottom <= frame.top) return;
    const first = detail.querySelector(".memory-match").getBoundingClientRect();
    const action = detail.querySelector(".memory-open")?.getBoundingClientRect();
    const end = action && action.bottom - anchor.top <= height ? action.bottom : first.bottom;
    const room = Math.max(0, height - (end - anchor.top));
    const inset = Math.min(8, room / 2);
    // The floating jump button can appear as soon as the expanded list grows.
    // Reuse the log's keyboard scroll padding when there is content below.
    const padding = parseFloat(doc.defaultView?.getComputedStyle?.(log).scrollPaddingBottom) || 0;
    const remaining = log.scrollHeight - log.clientHeight - top - Math.max(0, end - frame.bottom);
    const bottom = remaining > 0 ? Math.max(inset, Math.min(padding, remaining, room - inset)) : inset;
    const start = Math.max(anchor.top, end - height);
    const by = Math.max(end - frame.bottom + bottom, Math.min(0, start - frame.top - inset));
    if (by) log.scrollTop += by;
  }

  function receiptButton(turn, line, count) {
    const original = generation();
    const trigger = element("button", "memory-receipt");
    trigger.lang = lang;
    trigger.setAttribute("aria-expanded", "false");
    trigger.append(t(count === 1 ? "one" : "receipt", count), createProductIcon(doc, "down"));
    const detail = element("div", "memory-matches");
    detail.lang = lang;
    detail.hidden = true;
    detail.id = "chat-memory-" + ++sequence;
    trigger.setAttribute("aria-controls", detail.id);
    trigger.addEventListener("click", async () => {
      if (receipt?.trigger === trigger) return collapse();
      if (generation() !== original || source(turn.id)?.turn !== turn || !trigger.isConnected) return;
      collapse();
      const top = log?.scrollTop, focus = doc.activeElement;
      const controller = new AbortController();
      receipt = { trigger, detail, controller };
      const active = () => receipt?.trigger === trigger && !controller.signal.aborted &&
        trigger.isConnected && generation() === original && source(turn.id)?.turn === turn;
      trigger.setAttribute("aria-expanded", "true");
      const message = element("div", "memory-notice", t("loading"));
      message.setAttribute("role", "status");
      detail.replaceChildren(message);
      detail.hidden = false;
      try {
        const data = await scope.request(API + "/query", {
          method: "POST", json: { action: "receipt", turn_id: turn.id }, signal: controller.signal,
        });
        if (!active()) { if (receipt?.controller === controller) collapse(); return; }
        if (!exact(data, ["count", "items"]) || data.count !== count || !Array.isArray(data.items) ||
            data.items.length !== count || !data.items.every(validItem)) {
          message.textContent = t("error");
          return;
        }
        detail.replaceChildren(...data.items.map((item, index) => rowFor(item, index, active)));
        revealMatches(trigger, detail, top, focus);
      } catch (error) {
        if (!active()) { if (receipt?.controller === controller) collapse(); return; }
        if (error?.status === 404) {
          expired.add(turn);
          receipt = null;
          trigger.remove();
          message.textContent = t("stale");
          if (!doc.hidden && focus === trigger && (doc.activeElement === trigger || doc.activeElement === doc.body)) {
            line.closest?.(".turn")?.focus({ preventScroll: true });
          }
        } else message.textContent = t("error");
      }
    });
    line.addEventListener("keydown", event => {
      if (receipt?.trigger !== trigger || event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
      event.preventDefault();
      event.stopPropagation();
      collapse(true);
    });
    line.append(trigger, detail);
  }

  function decorate(turn, line, actions, body) {
    if (!supported || !current() || !ownMessage(turn, principal)) return;
    if (actions) saveButton(turn, actions, body);
    const summary = turn.memory_receipt;
    if (turn.direction === "out" && !expired.has(turn) && exact(summary, ["count"]) && positive(summary.count) && summary.count <= 3) {
      receiptButton(turn, line, summary.count);
    }
  }
  function reconcile() {
    if (receipt && (!receipt.trigger.isConnected || !current())) collapse();
  }
  return {
    control, load, setEligible, recallVersion, takeSkip, restoreSkip, decorate, reconcile, disconnected, resume, clear,
    hasDraft: () => Boolean(dialog?.hasDraft()), isWriting: () => Boolean(dialog?.isWriting()),
  };
}
