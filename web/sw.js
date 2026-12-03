// 最小 Service Worker：仅缓存应用壳，保证「添加到主屏幕」后断网也能打开界面
const SHELL = "medqa-shell-v1";
const ASSETS = ["/", "/app", "/manifest.json", "/icon.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== SHELL).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

// 接口请求（/ask、/health）不缓存，永远走网络；壳资源网络优先，失败回落到缓存
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.pathname.startsWith("/admin/") ||
      ["/ask", "/health", "/demo/cases"].includes(url.pathname)) return;
  e.respondWith(fetch(e.request).catch(() => caches.match(e.request).then((r) => r || caches.match("/"))));
});
