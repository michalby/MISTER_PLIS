// Notifications (mister_plis/notify.py), on every page: the count on the bell in the sidebar; on the lab's server, the
// computer's own notification for a new one, when this browser was allowed to (Settings → You; a client's are shown by
// the MISTER PLIS app instead); the Notifications page (/notifications: the list, deleting); the choices on Settings.
(function () {
  const MP = window.MP;
  const { $, el, api } = MP;
  const SEEN = "mp:notify-seen";  // the newest this browser has shown as a notification
  const ON = "mp:notify-browser";  // "on": this browser shows them (Settings → You)
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (_) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (_) { } },
  };
  const supported = () => !MP.client && "Notification" in window && window.isSecureContext;
  const browserOn = () => supported() && Notification.permission === "granted" && store.get(ON) === "on";

  // ---- the bell's count, and the computer's own notification for what is new ----
  async function poll() {
    let d;
    try { d = await api(`/api/notifications?since=${Number(store.get(SEEN)) || 0}&limit=20`); } catch (_) { return; }
    const badge = $("#notify-count");
    if (badge) { badge.hidden = !d.unread; badge.textContent = d.unread > 99 ? "99+" : d.unread; }
    const seen = Number(store.get(SEEN));
    if (!Number.isFinite(seen) || store.get(SEEN) === null) { store.set(SEEN, d.seq); return; }  // not what came before
    if (d.seq <= seen) return;
    store.set(SEEN, d.seq);  // first, so that another tab doesn't show them too
    if (!browserOn()) return;
    const fresh = d.items.filter((i) => i.id > seen && Date.now() / 1000 - i.at < 3600).reverse();
    for (const i of fresh.slice(-5)) {
      try {
        const n = new Notification(i.title, { body: i.body, tag: `mp-${i.id}`, icon: "/static/icons/icon-192.png" });
        n.onclick = () => { window.focus(); if (i.link) location.href = i.link; n.close(); };
      } catch (_) { /* a browser that allows them only from its service worker */ }
    }
  }
  poll();
  setInterval(poll, 30000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });

  // ---- the Notifications page ----
  const list = $("#notify-list");
  async function load() {
    let d;
    try { d = await api("/api/notifications?limit=300"); } catch (e) { list.replaceChildren(el("div", { class: "notify-empty", text: e.message })); return; }
    $("#notify-clear").hidden = !d.items.length;
    if (!d.items.length) {
      list.replaceChildren(el("div", { class: "notify-empty", text: MP.t("No notifications.") }));
    } else {
      list.replaceChildren(...d.items.map((i) => el("div", { class: `notify-item${i.level === "error" ? " notify-error" : ""}${i.id > d.read ? " notify-new" : ""}` },
        MP.icon(i.level === "error" ? "alert" : "bell", 18),
        el("div", { class: "notify-text" },
          i.link ? el("a", { class: "notify-title link", href: i.link, text: i.title }) : el("div", { class: "notify-title", text: i.title }),
          i.body ? el("div", { class: "notify-body", text: i.body }) : null,
          el("div", { class: "notify-when muted", text: MP.datetime(i.at), title: MP.ago(i.at) })),
        el("button", { type: "button", class: "icon-btn", title: MP.t("Delete"), "aria-label": MP.t("Delete"),
          onclick: async () => { await api("/api/notifications/delete", { json: { ids: [i.id] } }); load(); } }, MP.icon("x", 16)))));
    }
    if (d.unread) {
      await api("/api/notifications/read", { method: "POST" }).catch(() => {});
      const badge = $("#notify-count");
      if (badge) badge.hidden = true;
    }
  }
  if (list) {
    load();
    $("#notify-clear").addEventListener("click", async () => {
      if (!confirm(MP.t("Delete all your notifications?"))) return;
      await api("/api/notifications/delete", { json: { all: true } });
      load();
    });
  }

  // ---- Settings: which ones (You: yours; Server & updates: the server's own screen) ----
  function switches(node, kinds, url) {
    node.replaceChildren(...kinds.map((k) => {
      const box = el("input", { type: "checkbox" });
      box.checked = k.on;
      box.addEventListener("change", async () => {
        try { await api(url, { json: { [k.id]: box.checked } }); MP.toast(MP.t("Saved")); } catch (e) { box.checked = !box.checked; MP.toast(e.message, 4000); }
      });
      return el("div", { class: "setting notify-kind" },
        el("label", { class: "switch" }, box, el("span", { class: "track" }), el("span", { text: k.label })),
        el("div", { class: "setting-help", text: k.hint }));
    }));
  }
  const mine = document.querySelector('[data-notify-kinds="mine"]');
  const desk = document.querySelector('[data-notify-kinds="desktop"]');
  if (mine || desk) {
    MP.whenShown(mine || desk, async () => {
      let d;
      try { d = await api("/api/notifications/prefs"); } catch (_) { return; }
      if (mine) switches(mine, d.kinds, "/api/notifications/prefs");
      if (desk && d.desktop) {
        switches(desk, d.desktop.kinds, "/api/notifications/prefs/desktop");
        $("#notify-desktop-none").hidden = d.desktop.available;
      }
    });
  }
  const state = $("#notify-browser-state");
  function showState() {
    if (!state) return;
    state.textContent = !("Notification" in window) ? MP.t("This browser can't show notifications.")
      : !window.isSecureContext ? MP.t("Browsers show notifications only over HTTPS: ask your admin for the server's HTTPS address.")
      : Notification.permission === "denied" ? MP.t("Blocked in this browser: allow notifications for this site in its settings.")
      : browserOn() ? MP.t("On in this browser.") : MP.t("Off in this browser.");
    $("#notify-browser-on").classList.toggle("active", browserOn());
    $("#notify-browser-off").classList.toggle("active", !browserOn());
  }
  if (state) {
    showState();
    $("#notify-browser-on").addEventListener("click", async () => {
      if (!supported()) { showState(); return; }
      const p = Notification.permission === "granted" ? "granted" : await Notification.requestPermission();
      if (p === "granted") { store.set(ON, "on"); new Notification("MISTER PLIS", { body: MP.t("Notifications are on in this browser.") }); }
      showState();
    });
    $("#notify-browser-off").addEventListener("click", () => { store.set(ON, "off"); showState(); });
  }
})();
