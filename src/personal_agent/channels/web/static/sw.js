// Keeps the page's own files, so the page opens when the connection does not.
//
// It never touches /api/: the conversation, the pictures and the live events always come from the
// server, fresh, or not at all. A page that opened offline says it cannot reach the agent; it does
// not show an old copy of anything private. The cache holds only what is public anyway: the page,
// its script and style, and its icons.
// 保存页面自己的文件，这样连接不上时，页面也能打开。
//
// 它从不碰 /api/：对话、图片和实时事件，永远来自服务器，要么是新鲜的，要么就没有。离线打开的页面会
// 说连不上智能体；它不会显示任何私有内容的旧副本。缓存里只有本来就公开的东西：页面、它的脚本和样式，
// 以及它的图标。

const VERSION = "{{version}}";
const CACHE = `pa-shell-${VERSION}`;
const SHELL = [
  "/",
  "/workspace",
  "/static/workbench.js",
  "/static/workbench.css",
  "/static/orchestration.js",
  "/static/task-model.js",
  "/static/orchestration.css",
  "/static/vault.js",
  "/static/obsidian.js",
  "/static/obsidian.css",
  "/static/chat-memory.js",
  "/static/memory.js",
  "/static/memory.css",
  "/static/assistant.js",
  "/static/assistant.css",
  "/static/chat-layout.js",
  "/static/product-shell.js",
  "/static/product-shell.css",
  "/static/sheet.js",
  `/static/tokens.css?v=${VERSION}`,
  "/static/tokens.css",
  `/static/style.css?v=${VERSION}`,
  `/static/app.js?v=${VERSION}`,
  "/static/api.js",
  "/static/query.js",
  "/static/markdown-parser.js",
  "/static/activity.js",
  "/static/audio-metadata.js",
  "/static/format.js",
  "/static/md.js",
  "/static/media.js",
  "/static/store.js",
  "/static/icon.svg",
  "/static/icon-192.png",
  "/static/icon-512.png",
  "/static/icon-maskable-512.png",
  "/static/apple-touch-icon.png",
  "/manifest.webmanifest",
];
// Only explicitly public shell paths may enter storage. A blacklist of /api/ misses encoded
// forms such as /%61pi/history, which the server decodes into an authenticated API route.
// 只有明确公开的外壳路径，才可以进入存储。对 /api/ 的黑名单，会漏掉像 /%61pi/history 这样的编码形式，
// 服务器会把它解码成一个需要认证的 API 路由。
const SHELL_PATHS = new Set(SHELL.map((path) => new URL(path, self.location.origin).pathname));

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(SHELL.map((url) => new Request(url, { cache: "reload" }))))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) =>
        Promise.all(names.filter((name) => name.startsWith("pa-shell-") && name !== CACHE).map((name) => caches.delete(name))),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  // 私有的、未知的和编码过的路径：只走网络
  if (!SHELL_PATHS.has(url.pathname)) return; // private, unknown and encoded paths: network only
  const key = url.pathname + url.search;
  const publicKey = SHELL.includes(key) ? key : null;
  const network = fetch(request);
  // A space, invitation or other query never becomes a cache key. Writing the public file
  // is independent of returning it, including when the browser has no room left.
  // 空间、邀请等查询参数不进入缓存。写入公开文件独立于返回响应，磁盘空间不足也不妨碍打开。
  if (publicKey) event.waitUntil(network.then(fresh => remember(publicKey, fresh)).catch(() => {}));
  event.respondWith(network.catch(() => offline(request, url, publicKey)));
});

async function remember(key, fresh) {
  if (!fresh.ok || fresh.redirected || /\b(private|no-store)\b/i.test(fresh.headers.get("Cache-Control"))) return;
  const copy = fresh.clone();
  const cache = await caches.open(CACHE);
  await cache.put(key, copy);
}

async function offline(request, url, key) {
  const page = request.mode === "navigate" && (url.pathname === "/" || url.pathname === "/workspace");
  // The workspace precaches the same public styles without the chat's version query.
  // 工作台预存同一份公共样式，仅当前版本的聊天页可复用。
  const sharedStyle = url.search === `?v=${VERSION}` && url.pathname.endsWith(".css") && SHELL.includes(url.pathname);
  try {
    const cache = await caches.open(CACHE);
    const kept =
      (key ? await cache.match(key) : undefined) ??
      (sharedStyle || (page && !key) ? await cache.match(url.pathname) : undefined) ??
      (page && url.pathname !== "/" ? await cache.match("/") : undefined);
    if (kept) return kept;
  } catch { /* The browser can deny storage. / 浏览器可能禁用存储。 */ }
  return new Response("Offline", { status: 503, headers: { "Content-Type": "text/plain" } });
}
