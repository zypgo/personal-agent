// Small pure helpers: times, labels, ids. Nothing here touches the page, so Node can test it.

const pad2 = (n) => String(n).padStart(2, "0");

/** Chinese display by default; callers can select another locale. `seconds` is a Unix time. */
export function clockTime(seconds, locale = "zh-CN") {
  return new Intl.DateTimeFormat(locale, { hour: "numeric", minute: "2-digit" }).format(
    new Date(seconds * 1000),
  );
}

/** The local calendar day of a Unix time, as "2026-11-15": the key days are grouped by. */
export function dayKey(seconds) {
  const d = new Date(seconds * 1000);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

/** "今天", "昨天", or a short date. Days are calendar days (a night's sleep is not 24 h). */
export function dayLabel(seconds, nowSeconds, locale = "zh-CN") {
  const key = dayKey(seconds);
  const now = new Date(nowSeconds * 1000);
  if (key === dayKey(nowSeconds)) return "今天";
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (key === dayKey(yesterday.getTime() / 1000)) return "昨天";
  const then = new Date(seconds * 1000);
  const options = { weekday: "short", day: "numeric", month: "short" };
  if (then.getFullYear() !== now.getFullYear()) options.year = "numeric";
  return new Intl.DateTimeFormat(locale, options).format(then);
}

/** m:ss for a length of time. */
export function durationLabel(seconds) {
  const whole = Math.max(0, Math.floor(seconds));
  return `${Math.floor(whole / 60)}:${pad2(whole % 60)}`;
}

/** "1.4 MB". */
export function bytesLabel(bytes) {
  if (bytes < 1000) return `${bytes} B`;
  if (bytes < 1_000_000) return `${Math.round(bytes / 1000)} kB`;
  return `${(bytes / 1_000_000).toFixed(1)} MB`;
}

/** How long until something that expires at `expiresAt` does: "9 分钟", "2 小时", or "已过期". */
export function expiresIn(expiresAt, nowSeconds) {
  const left = Math.floor(expiresAt - nowSeconds);
  if (left <= 0) return "已过期";
  if (left < 90) return `${left} 秒`;
  if (left < 5400) return `${Math.round(left / 60)} 分钟`;
  if (left < 86400 * 2) return `${Math.round(left / 3600)} 小时`;
  return `${Math.round(left / 86400)} 天`;
}

/** The product's name, as the pages show it. */
export const PRODUCT_NAME = "栖序";

/** The tab's title: the product, with the agent's own name in front when it has one. */
export function pageTitle(agent, unread = 0) {
  const name = !agent || agent === PRODUCT_NAME ? PRODUCT_NAME : `${agent} · ${PRODUCT_NAME}`;
  return (unread ? `(${unread}) ` : "") + name;
}

// The two server-issued formats: legacy browser links and identity-bound device links.
const PAIRING_CODE = /^(?:[A-Za-z0-9_-]{32}|[A-Za-z0-9_-]{43})$/;

/** A complete pairing link, never a recovery code or a partial token from a wrapped URL. */
export function parsePairingLink(text, origin = "") {
  // A terminal may wrap a long URL onto another line. Validate the complete rejoined URL;
  // spaces, encoded whitespace and a missing tail still fail, instead of sending a prefix.
  const value = String(text ?? "").trim().replace(/[\r\n]/g, "");
  if (!value || /\s/.test(value)) return null;
  let hash = value;
  if (!value.startsWith("#")) {
    try {
      const url = new URL(value);
      if (!["https:", "http:"].includes(url.protocol) || url.username || url.password || (origin && url.origin !== origin)) return null;
      hash = url.hash;
    } catch { return null; }
  }
  const codes = new URLSearchParams(hash.slice(1)).getAll("pair");
  return codes.length === 1 && PAIRING_CODE.test(codes[0]) ? codes[0] : null;
}

/** A complete link for this instance, or a bare pairing code. */
export function parsePairing(text, origin = "") {
  const value = String(text ?? "").trim();
  return parsePairingLink(value, origin) || (PAIRING_CODE.test(value) ? value : null);
}

/** An id the server will accept (`[A-Za-z0-9_-]{8,64}`), so that sending twice is safe. */
export function newClientId(random = globalThis.crypto) {
  const bytes = new Uint8Array(12);
  random.getRandomValues(bytes);
  return Array.from(bytes, (b) => pad2(b.toString(16))).join("");
}

export const COMMANDS = [
  ["/new", "开始新的对话"],
  ["/status", "查看当前进度与今日花费"],
  ["/approvals", "查看等待你确认的操作"],
  ["/approve", "允许一项待确认的操作"],
  ["/deny", "拒绝一项待确认的操作"],
  ["/help", "查看全部命令"],
];

/** The commands that start with what has been typed, while it is still just a command word. */
export function commandHints(text, commands = COMMANDS) {
  if (!text.startsWith("/") || /\s/.test(text)) return [];
  const typed = text.toLowerCase();
  return commands.filter(([name]) => name.startsWith(typed) && name !== typed);
}

/** Cut a long text for a label, on a word if there is one near the end. */
export function clip(text, limit) {
  if (text.length <= limit) return text;
  const cut = text.slice(0, limit);
  const space = cut.lastIndexOf(" ");
  return (space > limit * 0.6 ? cut.slice(0, space) : cut).trimEnd() + "…";
}
