/* Errors2Experts ERP service worker: shows push notifications even when the site / app is closed, and opens the right page on tap. */
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) { e.waitUntil(self.clients.claim()); });

self.addEventListener("push", function (event) {
  var d = {};
  try { d = event.data ? event.data.json() : {}; } catch (e) { d = { title: "Errors2Experts ERP", body: event.data ? event.data.text() : "" }; }
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (wins) {
      // The site is open and in front: the page itself already plays the chime and shows its pop-up, so do not show a second one.
      if (wins.some(function (w) { return w.visibilityState === "visible" && w.focused; })) return;
      return self.registration.showNotification(d.title || "Errors2Experts ERP", {
        body: d.body || "", icon: "/static/pwa/icon-192.png", badge: "/static/pwa/icon-192.png", tag: d.url || "e2e",
        renotify: true, vibrate: [200, 100, 200], data: { url: d.url || "/notifications/" }
      });
    })
  );
});

self.addEventListener("notificationclick", function (event) {
  event.notification.close();
  var url = (event.notification.data && event.notification.data.url) || "/notifications/";
  event.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (wins) {
    for (var i = 0; i < wins.length; i++) {
      if ("focus" in wins[i]) { wins[i].navigate(url); return wins[i].focus(); }
    }
    return self.clients.openWindow(url);
  }));
});