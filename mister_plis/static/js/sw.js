// The service worker (registered by boot.js, over HTTPS only): it lets a phone or a computer install MISTER PLIS on its
// home screen, and shows a page of its own when the server can't be reached (/offline: the lab's Wi-Fi doesn't reach
// every room). It keeps nothing of the lab's: every page, result and file still comes from the server, never from a
// copy on the device. Its address carries the version and the language (?v=…&lang=…), so a new version or another
// language installs it again, with /offline kept anew in that language.
var CACHE = "mister-plis-offline";
var OFFLINE = "/offline";

self.addEventListener("install", function (event) {
  event.waitUntil(caches.open(CACHE)
    .then(function (cache) { return cache.add(new Request(OFFLINE, { cache: "reload" })); })
    .then(function () { return self.skipWaiting(); }));
});

self.addEventListener("activate", function (event) {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", function (event) {
  var request = event.request;
  // only opening a page; the API, downloads and everything a page loads go to the server as they would without it
  if (request.mode !== "navigate" || request.method !== "GET" || new URL(request.url).pathname.indexOf("/api/") === 0) {
    return;
  }
  event.respondWith(fetch(request).catch(function () {
    return caches.match(OFFLINE).then(function (page) { return page || Response.error(); });
  }));
});
