// Browser requests share one typed, in-memory Query Core adapter. No private state is persisted.
// 浏览器的请求共用一个有类型的、只在内存里的 Query Core 适配器。不持久化任何私有状态。
import { ApiError, RequestScope } from "./query.js";
export { ApiError };

let accessLost = () => {};
const requests = new RequestScope({ resolve: scopedURL, onAccessLost: status => accessLost(status) });
export function invalidateRequests() { requests.clear(); }
export function setRequestContext(principal) { requests.setContext(String(principal ?? "owner")); }
export function onAccessLost(callback) { accessLost = callback; }

export function scopedURL(path) {
  if (typeof location === "undefined") return path;
  const space = new URLSearchParams(location.search).get("space");
  if (!space) return path;
  const url = new URL(path, location.origin);
  url.searchParams.set("space", space);
  return url.pathname + url.search;
}

/**
 * GET requests share in-flight work. Writes are sent once and never enter a cache.
 *
 * GET 请求共享进行中的工作。写请求只发一次，也从不进入缓存。
 */
export function api(path, options = {}) { return requests.request(path, options); }

/**
 * Who is this browser signed in as, and where? The answer is the account (`/api/v3/me`), or the
 * status that came back instead (0: nothing did). It is asked for the account on its own, or for
 * one `space`, and never through the request scope: the page asks it *because* some request was
 * refused (401 or 403), and that must not start the same alarm again.
 *
 * 这个浏览器以谁的身份登录，登录在哪里？答案是账号（`/api/v3/me`），或者返回来的状态码（0：什么都没有
 * 返回）。它可以单独问账号，也可以问某一个 `space`，而且从不经过请求范围：页面问它，正是*因为*某个请求
 * 被拒绝了（401 或 403），而这不能再次触发同样的警报。
 */
export async function whoAmI(space = "") {
  try {
    const response = await fetch(`/api/v3/me${space ? `?space=${encodeURIComponent(space)}` : ""}`, {
      credentials: "same-origin", cache: "no-store", headers: { "X-PA": "1", Accept: "application/json" },
    });
    return response.ok ? await response.json() : response.status;
  } catch { return 0; }
}

/**
 * Immutable downloads are authenticated, cancellable and kept outside the query cache.
 *
 * 不可变的下载经过身份验证、可以取消，并且放在查询缓存之外。
 */
export async function artifactBlob(id) {
  if (typeof id !== "string" || !/^[0-9a-f]{32}$/.test(id)) throw new ApiError(400, "文件引用无效，请刷新后重试。");
  try { return await requests.blob(`/api/artifacts/${id}`); }
  catch (error) {
    if (error?.name === "AbortError" || error.status === 0) throw error;
    const messages = {
      401: "请重新连接此浏览器后下载文件。",
      404: "此文件已不可用。",
      410: "此文件已过期，请让助理重新生成。",
    };
    throw new ApiError(error.status || 0, messages[error.status] ?? "文件下载失败，请稍后重试。");
  }
}

/**
 * Agent result files use the same session and selected-space checks as chat files.
 *
 * 智能体的结果文件，和聊天文件使用同样的会话和所选空间检查。
 */
export async function scopedArtifactBlob(path) {
  if (typeof path !== "string" || !/^\/api\/v4\/artifacts\/[0-9a-f]{32}$/.test(path)) {
    throw new ApiError(400, "文件引用无效，请刷新后重试。");
  }
  try { return await requests.blob(path); }
  catch (error) {
    if (error?.name === "AbortError" || error.status === 0) throw error;
    const messages = {
      401: "请重新连接此浏览器后下载文件。",
      403: "你目前没有权限下载此文件。",
      404: "此文件已不可用。",
    };
    throw new ApiError(error.status || 0, messages[error.status] ?? "文件下载失败，请稍后重试。");
  }
}

/**
 * Download only the two first-party connection files, under the current space.
 *
 * 只下载那两个官方的连接文件，在当前空间之下。
 */
export async function agentSetupBlob(agentId, kind) {
  if (typeof agentId !== "string" || !/^[A-Za-z0-9][A-Za-z0-9_:-]{0,127}$/.test(agentId) || !["openapi", "bridge"].includes(kind)) {
    throw new ApiError(400, "连接文件引用无效。");
  }
  const path = kind === "openapi" ? `/api/v4/agents/${encodeURIComponent(agentId)}/openapi.json` : "/api/v4/bridge.py";
  try { return await requests.blob(path); }
  catch (error) {
    if (error?.name === "AbortError" || error.status === 0) throw error;
    throw new ApiError(error.status || 0, error.status === 401 ? "请重新连接此浏览器后下载文件。" : "连接文件暂时下载不了，请稍后重试。");
  }
}

/**
 * The live stream. The browser's EventSource already reconnects by itself and says where it left
 * off (the server numbers turns), so this adds only what it does not do:
 *  - telling a dead session (401: stop and sign in again) from a dropped network (try again);
 *  - noticing a stream that a sleeping phone left half-open: `reconnect()` starts a fresh one.
 * Whatever is missed is replayed from the database, so a late or lost nudge costs nothing.
 *
 * 实时流。浏览器的 EventSource 已经会自己重连，并且会说出它读到哪里了（服务器给轮次编号），所以这里只
 * 补它不做的事：
 * - 区分已经失效的会话（401：停下来，重新登录）和断掉的网络（重试）；
 * - 发现被休眠的手机留下的、半开着的流：`reconnect()` 会开一个新的。
 * 漏掉的内容会从数据库重放，所以一次迟到或丢失的提醒，不会造成任何损失。
 */
export class Live {
  constructor({ after, onHello, onTurn, onActivity, onApprovals, onDrafts = () => {}, onAssistantChanged = () => {}, onSignout, onState }) {
    this.after = after;
    this.on = { onHello, onTurn, onActivity, onApprovals, onDrafts, onAssistantChanged, onSignout, onState };
    this.source = null;
    this.state = "closed";
    this.retryTimer = null;
    this.failures = 0;
  }

  start() {
    this.stop();
    const url = `/api/stream?after=${encodeURIComponent(this.after())}`;
    const source = new EventSource(scopedURL(url));
    this.source = source;
    this._set("connecting");
    source.addEventListener("hello", (e) => {
      if (this.source !== source) return;
      this.failures = 0;
      this._set("open");
      this.on.onHello(JSON.parse(e.data));
    });
    for (const [event, callback] of [["turn", "onTurn"], ["activity", "onActivity"], ["approvals", "onApprovals"], ["drafts", "onDrafts"], ["assistant_changed", "onAssistantChanged"]]) {
      source.addEventListener(event, (e) => {
        if (this.source === source) this.on[callback](JSON.parse(e.data));
      });
    }
    source.addEventListener("signout", () => {
      if (this.source !== source) return;
      this.stop();
      this.on.onSignout();
    });
    source.onerror = () => {
      if (this.source !== source) return;
      this._set("down");
      if (source.readyState === EventSource.CLOSED) this._check(source);
    };
  }

  /**
   * Close the stream and open a new one that picks up after the last turn this page has.
   *
   * 关闭这条流，再打开一条新的，从这个页面已有的最后一轮之后接着读。
   */
  reconnect() {
    if (this.state === "closed" && !this.retryTimer) return;
    this.start();
  }

  stop() {
    clearTimeout(this.retryTimer);
    this.retryTimer = null;
    if (this.source) {
      this.source.onerror = null;
      this.source.close();
      this.source = null;
    }
    this._set("closed");
  }

  async _check(source) {
    // the browser gave up on this stream: was it the session, or only the network?
    // 浏览器放弃了这条流：是会话的问题，还是只是网络的问题？
    try {
      await api("/api/session");
    } catch (error) {
      if (this.source !== source) return;
      if ([401, 403].includes(error.status)) {
        this.stop();
        this.on.onSignout();
        return;
      }
    }
    if (this.source !== source) return;
    this.failures += 1;
    const wait = Math.min(30_000, 1500 * 2 ** Math.min(this.failures, 5));
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      this.start();
    }, wait);
  }

  _set(state) {
    if (state === this.state) return;
    this.state = state;
    this.on.onState(state);
  }
}
