{% load static static_versioning %}
const CACHE_PREFIX = "lunora-pwa";
const CACHE_VERSION = "{% static_version 'yfserver/yf-components.css' 'yfserver/yf-components.js' 'yfserver/yfserver.css' 'yfserver/yfserver.js' 'css/base.css' 'css/phone.css' 'css/offline.css' 'js/base.js' 'js/offline.js' %}";
const STATIC_CACHE = `${CACHE_PREFIX}-static-${CACHE_VERSION}`;
const PAGES_CACHE = `${CACHE_PREFIX}-pages-${CACHE_VERSION}`;
const MAX_CACHED_PAGES = 60;
const OFFLINE_URL = "{% url 'offline' %}";
const LOGIN_URL = "{% url 'login' %}";
const LOGOUT_URL = "{% url 'logout' %}";
const SHARE_URL = "{% url 'share_target' %}";
const APP_SHELL_URLS = [
  OFFLINE_URL,
  "{% versioned_static 'yfserver/yf-components.css' %}",
  "{% versioned_static 'yfserver/yf-components.js' %}",
  "{% versioned_static 'yfserver/yfserver.css' %}",
  "{% versioned_static 'yfserver/yfserver.js' %}",
  "{% static 'yfserver/fonts/geist-latin.woff2' %}",
  "{% static 'yfserver/logo.svg' %}",
  "{% versioned_static 'css/base.css' %}",
  "{% versioned_static 'css/phone.css' %}",
  "{% versioned_static 'css/offline.css' %}",
  "{% versioned_static 'js/base.js' %}",
  "{% versioned_static 'js/offline.js' %}",
  "{% static 'img/lunora_logo.svg' %}?v=brand-4",
  "{% app_icon 'icon-192.png' %}?v=brand-4",
  "{% app_icon 'icon-512.png' %}?v=brand-4",
  "{% app_icon 'icon-maskable-512.png' %}?v=brand-4",
  "{% app_icon 'favicon-32.png' %}?v=brand-4",
  "{% app_icon 'apple-touch-icon.png' %}?v=brand-4",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(STATIC_CACHE)
      .then((cache) => cache.addAll(APP_SHELL_URLS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  const keepCaches = new Set([STATIC_CACHE, PAGES_CACHE]);
  event.waitUntil(
    caches.keys()
      .then((cacheNames) => Promise.all(
        cacheNames
          .filter((cacheName) => cacheName.startsWith(CACHE_PREFIX) && !keepCaches.has(cacheName))
          .map((cacheName) => caches.delete(cacheName))
      ))
      .then(() => self.clients.claim())
  );
});

async function serveStaticAsset(request) {
  const cachedResponse = await caches.match(request);
  if (cachedResponse) return cachedResponse;

  const networkResponse = await fetch(request);
  if (networkResponse.ok) {
    const cache = await caches.open(STATIC_CACHE);
    await cache.put(request, networkResponse.clone());
  }
  return networkResponse;
}

async function trimPagesCache(cache) {
  const keys = await cache.keys();
  const overflow = keys.length - MAX_CACHED_PAGES;
  if (overflow <= 0) return;
  await Promise.all(keys.slice(0, overflow).map((key) => cache.delete(key)));
}

// A page reached through a redirect (an expired session landing on the login page) must not be
// stored under the address that was asked for, and login or no-store pages are never kept.
function isCacheablePage(request, response) {
  if (!response.ok || response.redirected) return false;
  const { pathname } = new URL(response.url || request.url);
  if (pathname.startsWith(LOGIN_URL) || pathname.startsWith(LOGOUT_URL)) return false;
  return !(response.headers.get("Cache-Control") || "").includes("no-store");
}

// Network-first so a signed-in user always sees live content when online; the last
// successfully rendered copy of each page is kept so it can still open while offline.
async function servePage(request) {
  try {
    const networkResponse = await fetch(request);
    if (isCacheablePage(request, networkResponse)) {
      const cache = await caches.open(PAGES_CACHE);
      await cache.put(request, networkResponse.clone());
      await trimPagesCache(cache);
    }
    return networkResponse;
  } catch (_error) {
    const cachedResponse = await caches.match(request, { cacheName: PAGES_CACHE });
    return cachedResponse || caches.match(OFFLINE_URL);
  }
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const requestUrl = new URL(request.url);
  if (requestUrl.origin !== self.location.origin) return;

  // Logging out ends the session, so any pages cached for it must not outlive it
  // on a shared device.
  if (request.method === "POST" && requestUrl.pathname === LOGOUT_URL) {
    event.respondWith(
      fetch(request).then((response) => {
        event.waitUntil(caches.delete(PAGES_CACHE));
        return response;
      })
    );
    return;
  }

  // The installed app's share sheet POSTs here (manifest share_target). That POST carries no
  // CSRF token, so hand what was shared to the share page in its URL fragment instead, which
  // also keeps it out of server logs until the user decides what to make of it.
  if (request.method === "POST" && requestUrl.pathname === SHARE_URL) {
    event.respondWith(
      request.formData().then((data) => {
        const shared = new URLSearchParams();
        for (const name of ["title", "text", "url"]) {
          const value = data.get(name);
          if (typeof value === "string" && value) shared.set(name, value);
        }
        return Response.redirect(`${SHARE_URL}#${shared}`, 303);
      })
    );
    return;
  }

  if (request.method !== "GET") return;

  if (request.mode === "navigate") {
    event.respondWith(servePage(request));
    return;
  }

  if (requestUrl.pathname.startsWith("/static/")) {
    event.respondWith(serveStaticAsset(request));
  }
});

self.addEventListener("push", (event) => {
  let payload = {};
  try {
    payload = event.data ? event.data.json() : {};
  } catch (error) {
    payload = { body: event.data ? event.data.text() : "" };
  }

  const title = payload.title || "Lunora";
  const options = {
    body: payload.body || "Du hast eine neue Benachrichtigung.",
    icon: "{% app_icon 'icon-192.png' %}?v=brand-4",
    badge: "{% app_icon 'favicon-32.png' %}?v=brand-4",
    tag: payload.tag || "lunora-notification",
    data: {
      url: typeof payload.url === "string" && payload.url.startsWith("/")
        ? payload.url
        : "/notifications/",
    },
  };
  // A plain badge (no number) until the app opens and sets the real unread count (base.js).
  const badge = "setAppBadge" in self.navigator ? self.navigator.setAppBadge().catch(() => {}) : null;
  event.waitUntil(Promise.all([self.registration.showNotification(title, options), badge]));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const requestedPath = event.notification.data?.url || "/notifications/";
  let targetUrl = new URL("/notifications/", self.location.origin);
  try {
    const candidate = new URL(requestedPath, self.location.origin);
    if (candidate.origin === self.location.origin) targetUrl = candidate;
  } catch (error) {
    // Keep the safe notification-center fallback for malformed payload URLs.
  }

  event.waitUntil(
    clients.matchAll({ type: "window", includeUncontrolled: true }).then(async (windowClients) => {
      const existingClient = windowClients.find((client) => new URL(client.url).origin === self.location.origin);
      if (existingClient) {
        await existingClient.focus();
        if ("navigate" in existingClient) await existingClient.navigate(targetUrl.href);
        return;
      }
      if (clients.openWindow) await clients.openWindow(targetUrl.href);
    })
  );
});
