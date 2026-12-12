"use strict";
// Netz zuerst, Zwischenspeicher nur als Rückfall ohne Verbindung. Die API wird nie zwischengespeichert.
const CACHE = "zeitapp-shell";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (ev) => ev.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (ev) => {
  const url = new URL(ev.request.url);
  if (ev.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  ev.respondWith((async () => {
    try {
      const res = await fetch(ev.request);
      if (res.ok) {
        const copy = res.clone();
        // Seite immer unter „/“ ablegen, egal mit welchem #-Anker oder Pfad sie geöffnet wurde
        const key = ev.request.mode === "navigate" ? "/" : ev.request;
        caches.open(CACHE).then(async (c) => {
          // ältere Fassungen derselben Datei (app.js?v=alt) entfernen, damit der Speicher nicht wächst
          for (const old of await c.keys()) {
            const u = new URL(old.url);
            if (u.pathname === url.pathname && u.search !== url.search && key !== "/") await c.delete(old);
          }
          await c.put(key, copy);
        }).catch(() => {});
      }
      return res;
    } catch (e) {
      const hit = await caches.match(ev.request.mode === "navigate" ? "/" : ev.request);
      if (hit) return hit;
      throw e;
    }
  })());
});
