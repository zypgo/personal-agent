// What the page knows: the conversation, what is being sent, and what is waiting for an answer.
//
// The server's database is the source of truth; this is a cache of it that the page can draw from.
// Turns never change once written, so a turn that is already here is simply skipped. What does
// change is the state of an approval, and that is kept apart from the turns that mention it.
// 页面知道什么：对话、正在发送什么、什么在等待回答。
//
// 服务器的数据库是事实的来源；这是它的一份缓存，页面可以从中绘制。轮次一旦写下就不会变，所以已经在
// 这里的轮次直接跳过。会变的是审批的状态，它和提到它的那些轮次分开存放。

import * as activity from "./activity.js";

export class Store {
  constructor() {
    this.principalId = null;
    this.turns = new Map(); // id -> turn / id -> 轮次
    this.order = []; // ids, oldest first / id 列表，最旧的在前
    // 在这里输入、但服务器还没确认的消息
    this.pending = []; // messages typed here that the server has not confirmed yet
    this.approvals = new Map(); // id -> approval / id -> 审批
    // run_id -> 有界的、临时的回答预览
    this.drafts = new Map(); // run_id -> bounded, temporary answer preview
    // 最终回复会压制来自旧流的延迟快照
    this.completedRuns = new Set(); // final replies suppress a delayed snapshot from an old stream
    this.more = false; // are there older turns on the server? / 服务器上还有更早的轮次吗？
    this.working = false;
    this.tool = null;
    this.mcpProgress = null;
  }

  get firstId() {
    return this.order.length ? this.order[0] : 0;
  }

  get lastId() {
    return this.order.length ? this.order[this.order.length - 1] : 0;
  }

  /**
   * Take in turns, in any order. Returns the ones that were new, oldest first.
   *
   * 接收一批轮次，顺序不限。返回其中新的那些，最旧的在前。
   */
  addTurns(list) {
    const fresh = [];
    for (const turn of list) {
      if (this.turns.has(turn.id)) continue;
      this.turns.set(turn.id, turn);
      if (turn.direction === "out" && turn.meta?.run_id && turn.meta.final_response === true) {
        this.completedRuns.add(turn.meta.run_id);
        this.drafts.delete(turn.meta.run_id);
      }
      fresh.push(turn);
      for (const approval of turn.approvals ?? []) {
        // what a turn carried is a snapshot: it may fill a gap, never overwrite something newer
        // 一个轮次带来的内容是一份快照：它可以填补空缺，绝不覆盖更新的东西
        if (!this.approvals.has(approval.id)) this.approvals.set(approval.id, approval);
      }
    }
    if (fresh.length) {
      this.order = [...this.turns.keys()].sort((a, b) => a - b);
      fresh.sort((a, b) => a.id - b.id);
    }
    return fresh;
  }

  /**
   * Newer word on approvals (from the stream, or from answering one).
   *
   * 审批的较新消息（来自流，或者来自回答某一个审批）。
   */
  setApprovals(list) {
    for (const approval of list) this.approvals.set(approval.id, approval);
  }

  approval(snapshot) {
    return this.approvals.get(snapshot.id) ?? snapshot;
  }

  get waiting() {
    return [...this.approvals.values()]
      .filter((a) => a.status === "pending")
      .sort((a, b) => a.id - b.id);
  }

  setWorking(working, tool = null) {
    this.working = Boolean(working);
    this.tool = this.working ? tool : null;
    this.mcpProgress = null;
  }

  setMcpProgress(value, context) {
    const allowed = value && this.working && (!this.tool || this.tool === "mcp") && activity.canShowMcpProgress?.(context);
    const next = allowed ? activity.mcpMeasurement(value) : null;
    const old = this.mcpProgress;
    if (next && old && (next.progress < old.progress ||
        (next.progress === old.progress && next.total === old.total))) return false;
    if (!next && !old) return false;
    if (next) this.tool = "mcp";
    this.mcpProgress = next;
    return true;
  }

  clearMemoryReceipts() {
    // A reset does not remove the conversation history. It retires its old references.
    // 另开对话保留历史，但不让旧代际的回执继续出现在已加载消息中。
    for (const [key, turn] of this.turns) {
      if (!turn.memory_receipt) continue;
      const copy = { ...turn };
      delete copy.memory_receipt;
      this.turns.set(key, copy);
    }
  }

  /**
   * Replace all previews, including on reconnect. They never enter history or local storage.
   *
   * 替换所有预览，包括重连的时候。它们绝不进入历史记录或本地存储。
   */
  replaceDrafts(list) {
    this.drafts.clear();
    for (const draft of (Array.isArray(list) ? list : []).slice(0, 16)) {
      if (!draft || typeof draft !== "object") continue;
      if (typeof draft.run_id !== "string" || !draft.run_id || draft.run_id.length > 100) continue;
      if (this.completedRuns.has(draft.run_id)) continue;
      if (typeof draft.text !== "string" || !Number.isSafeInteger(draft.sequence)) continue;
      this.drafts.set(draft.run_id, { ...draft, text: draft.text.slice(0, 32000) });
    }
  }

  // ---- messages on their way ---------------------------------------------------------------
  // ---- 正在路上的消息 ----
  addPending({ clientId, text, files = [], voice = null, at, skipMemory = false, memoryVersion }) {
    const entry = { clientId, text, files, voice, at, skipMemory: skipMemory === true, state: "sending", error: null };
    // The same client ID must never pick up a preference from a later attempt.
    // 沿用原请求编号时保留首次发送的偏好版本，不能重新读取后替换。
    if (!entry.skipMemory && !files.length && !voice && Number.isSafeInteger(memoryVersion) && memoryVersion > 0) {
      entry.memoryVersion = memoryVersion;
    }
    this.pending.push(entry);
    return entry;
  }

  findPending(clientId) {
    return this.pending.find((p) => p.clientId === clientId) ?? null;
  }

  dropPending(clientId) {
    const before = this.pending.length;
    this.pending = this.pending.filter((p) => p.clientId !== clientId);
    return this.pending.length !== before;
  }

  /**
   * The server answered: the message is a turn now. Returns it if it was not here already.
   *
   * 服务器回答了：这条消息现在是一个轮次了。如果它之前不在这里，就返回它。
   */
  settle(clientId, turn) {
    this.dropPending(clientId);
    return turn ? this.addTurns([turn]) : [];
  }

  /**
   * A turn arrived on the stream. If it is the message this page is still waiting to hear
   * about, the stream got there before the reply to the request did: drop the waiting copy.
   *
   * 流上到了一个轮次。如果它就是这个页面还在等着听到的那条消息，说明流比请求的回复先到：丢掉等待中的那份
   * 副本。
   */
  matchIncoming(turn) {
    if (turn.direction !== "in" || turn.channel !== "web") return null;
    if (turn.meta?.client_request_id) {
      if (this.principalId && turn.meta.principal_id !== this.principalId) return null;
      const match = this.pending.find(p => p.clientId === turn.meta.client_request_id);
      if (!match) return null;
      this.dropPending(match.clientId);
      return match;
    }
    // A legacy server lacks request IDs; retain its single-user compatibility path.
    // 旧版服务器没有请求 ID；保留它的单用户兼容路径。
    const count = turn.meta?.attachments?.length ?? 0;
    const spoken = Boolean(turn.meta?.voice);
    const match = this.pending.find(
      (p) =>
        p.state === "sending" &&
        p.files.length === count &&
        Boolean(p.voice) === spoken &&
        (spoken || p.text === turn.text),
    );
    if (!match) return null;
    this.dropPending(match.clientId);
    return match;
  }

  /**
   * The turns in order, then the messages still on their way.
   *
   * 按顺序排好的轮次，然后是还在路上的消息。
   */
  get timeline() {
    return [
      ...this.order.map((id) => ({ key: `t${id}`, turn: this.turns.get(id) })),
      ...this.pending.map((p) => ({ key: `p${p.clientId}`, pending: p })),
    ];
  }
}
