// Small pure helpers: times, labels, ids. Nothing here touches the page, so Node can test it.
// 一些小的纯函数：时间、标签、id。这里没有任何东西碰页面，所以 Node 能测试它。

const pad2 = (n) => String(n).padStart(2, "0");

/**
 * Chinese display by default; callers can select another locale. `seconds` is a Unix time.
 *
 * 默认用中文显示；调用方可以选择别的区域设置。`seconds` 是 Unix 时间。
 */
export function clockTime(seconds, locale = "zh-CN") {
  return new Intl.DateTimeFormat(locale, { hour: "numeric", minute: "2-digit" }).format(
    new Date(seconds * 1000),
  );
}

/**
 * The local calendar day of a Unix time, as "2026-11-15": the key days are grouped by.
 *
 * 一个 Unix 时间所在的本地日历日，形如 "2026-11-15"：日期分组用的键。
 */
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

/** m:ss for a length of time.  一段时长，写成 m:ss。 */
export function durationLabel(seconds) {
  const whole = Math.max(0, Math.floor(seconds));
  return `${Math.floor(whole / 60)}:${pad2(whole % 60)}`;
}

/** "1.4 MB".  形如 "1.4 MB"。 */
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

/**
 * How long ago something happened, as a person would say it: "刚刚", "5 分钟前", "3 小时前",
 * "2 天前". Anything older than a month (or a time that has not come yet) gets no label at all.
 * 一件事过去多久，按人说话的方式：「刚刚」「5 分钟前」「3 小时前」「2 天前」；
 * 超过一个月或还没到的时间不给标签。
 */
export function agoLabel(seconds, nowSeconds) {
  if (!Number.isFinite(seconds) || !Number.isFinite(nowSeconds)) return "";
  const passed = nowSeconds - seconds;
  if (passed < -60 || passed > 86400 * 30) return "";
  if (passed < 60) return "刚刚";
  if (passed < 3600) return `${Math.floor(passed / 60)} 分钟前`;
  if (passed < 86400) return `${Math.floor(passed / 3600)} 小时前`;
  return `${Math.floor(passed / 86400)} 天前`;
}

/** The product's name, as the pages show it.  产品的名字，按页面显示的样子。 */
export const PRODUCT_NAME = "栖序";

/**
 * The tab's title: the product, with the agent's own name in front when it has one.
 *
 * 标签页的标题：产品名，智能体有自己的名字时，放在前面。
 */
export function pageTitle(agent, unread = 0) {
  const name = !agent || agent === PRODUCT_NAME ? PRODUCT_NAME : `${agent} · ${PRODUCT_NAME}`;
  return (unread ? `(${unread}) ` : "") + name;
}

// The two server-issued formats: legacy browser links and identity-bound device links.
// 服务器签发的两种格式：旧的浏览器链接，和绑定了身份的设备链接。
const PAIRING_CODE = /^(?:[A-Za-z0-9_-]{32}|[A-Za-z0-9_-]{43})$/;

/**
 * A complete pairing link, never a recovery code or a partial token from a wrapped URL.
 *
 * 一个完整的配对链接；恢复码，或者被换行折断的网址里的半截令牌，都不算。
 */
export function parsePairingLink(text, origin = "") {
  // A terminal may wrap a long URL onto another line. Validate the complete rejoined URL;
  // spaces, encoded whitespace and a missing tail still fail, instead of sending a prefix.
  // 终端可能把很长的网址折到下一行。这里校验拼回去的完整网址；
  // 有空格、编码过的空白、或者缺了结尾，仍然不通过，而不是把一个前缀发出去。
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

/**
 * A complete link for this instance, or a bare pairing code.
 *
 * 属于这个实例的完整链接，或者一个单独的配对码。
 */
export function parsePairing(text, origin = "") {
  const value = String(text ?? "").trim();
  return parsePairingLink(value, origin) || (PAIRING_CODE.test(value) ? value : null);
}

/**
 * An id the server will accept (`[A-Za-z0-9_-]{8,64}`), so that sending twice is safe.
 *
 * 服务器会接受的一个 id（`[A-Za-z0-9_-]{8,64}`），这样发两次也是安全的。
 */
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

/**
 * The commands that start with what has been typed, while it is still just a command word.
 *
 * 以已经输入的内容开头的命令，前提是它还只是一个命令词。
 */
export function commandHints(text, commands = COMMANDS) {
  if (!text.startsWith("/") || /\s/.test(text)) return [];
  const typed = text.toLowerCase();
  return commands.filter(([name]) => name.startsWith(typed) && name !== typed);
}

/**
 * Cut a long text for a label, on a word if there is one near the end.
 *
 * 把一段长文字截短，用作标签，如果结尾附近有词边界，就在词上截。
 */
export function clip(text, limit) {
  if (text.length <= limit) return text;
  const cut = text.slice(0, limit);
  const space = cut.lastIndexOf(" ");
  return (space > limit * 0.6 ? cut.slice(0, space) : cut).trimEnd() + "…";
}
