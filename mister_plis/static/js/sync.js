// A laptop's page about its lab server (templates/sync.html, role = "client"): the sync's state, connecting to the
// server, how much the laptop keeps, and the person's jobs on the server (/api/client/*, mister_plis/sync/client.py).
(function () {
  const { $, api } = MP;
  if (!$("#sync-status")) return;
  let scope = "mine";

  function line(st) {
    if (!st.paired) return MP.t("Not connected to a lab server yet.");
    const parts = [MP.t("{lab} at {address}, as {person} on {device}.",
      { lab: st.lab_name || MP.t("The lab's server"), address: st.server, person: st.person, device: st.device })];
    if (st.to_send) parts.push(MP.tn(st.to_send, "{n} job to send.", "{n} jobs to send."));
    if (st.waiting) parts.push(MP.tn(st.waiting, "{n} job waiting for the server.", "{n} jobs waiting for the server."));
    if (!st.to_send && !st.waiting) parts.push(MP.t("Everything is sent."));
    return parts.join(" ");
  }

  function show(st) {
    $("#sync-line").textContent = line(st);
    const err = $("#sync-error");
    err.hidden = !st.last_error;
    err.textContent = st.last_error ? MP.t(st.last_error) : "";
    $("#sync-when").textContent = st.last_ok ? MP.t("Last reached {when}", { when: MP.ago(st.last_ok) }) : "";
    $("#sync-pair").hidden = st.paired;
    $("#sync-unpair").hidden = !st.paired;
    $("#sync-now").hidden = !st.paired;
    $("#sync-jobs").hidden = !st.paired;
  }

  async function refresh() {
    const st = await api("/api/client/status");
    show(st);
    return st;
  }

  async function listJobs() {
    const box = $("#sync-job-list");
    try {
      const d = await api(`/api/client/server-jobs?scope=${scope}`);
      if (!d.jobs.length) { box.replaceChildren(MP.el("div", { class: "muted" }, MP.t("No jobs on the server yet."))); return; }
      box.replaceChildren(...d.jobs.slice(0, 200).map((j) => {
        const name = MP.t(j.tool_name) + (j.title ? ` — ${j.title}` : "");
        const right = j.here
          ? MP.el("a", { class: "btn btn-small btn-ghost", href: `/tool/${encodeURIComponent(j.tool_id)}?job=${encodeURIComponent(j.id)}` }, MP.t("Open"))
          : scope === "mine"
            ? MP.el("button", { type: "button", class: "btn btn-small", onclick: async (ev) => {
                ev.target.disabled = true;
                try { await api("/api/client/bring", { json: { id: j.id } }); MP.toast(MP.t("Brought to this computer.")); listJobs(); }
                catch (e) { MP.toast(e.message, 4000); ev.target.disabled = false; }
              } }, MP.t("Bring here"))
            : MP.el("span", { class: "muted" }, j.user || "");
        return MP.el("div", { class: "sync-job" },
          MP.el("span", { class: "sync-job-name" }, name),
          MP.el("span", { class: "muted" }, MP.datetime(j.created)), right);
      }));
    } catch (e) {
      box.replaceChildren(MP.el("div", { class: "muted" }, e.message));
    }
  }

  $("#sync-now").addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    try {
      const r = await api("/api/client/sync", { json: {} });
      show(r.status);
      if (r.ok) MP.toast(MP.t("Synced."));
      listJobs();
    } catch (e) { MP.toast(e.message, 4000); }
    ev.target.disabled = false;
  });

  $("#sync-unpair").addEventListener("click", async () => {
    if (!confirm(MP.t("Stop syncing with this server? The jobs on this computer stay."))) return;
    show(await api("/api/client/unpair", { json: {} }));
  });

  $("#pair-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = new FormData(ev.target);
    const btn = ev.target.querySelector("button");
    btn.disabled = true;
    try {
      show(await api("/api/client/pair", { json: Object.fromEntries(f.entries()) }));
      MP.toast(MP.t("Connected."));
      listJobs();
    } catch (e) { MP.toast(e.message, 5000); }
    btn.disabled = false;
  });

  $("#keep-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = new FormData(ev.target);
    try {
      await api("/api/client/settings", { json: { keep_jobs: f.get("keep_jobs"), keep_gb: f.get("keep_gb") } });
      MP.toast(MP.t("Saved"));
    } catch (e) { MP.toast(e.message, 4000); }
  });

  for (const b of document.querySelectorAll("#sync-scope button")) {
    b.addEventListener("click", () => {
      scope = b.dataset.scope;
      for (const o of document.querySelectorAll("#sync-scope button")) {
        o.classList.toggle("active", o === b);
        o.setAttribute("aria-checked", o === b ? "true" : "false");
      }
      listJobs();
    });
  }

  refresh().then((st) => { if (st.paired) listJobs(); });
  setInterval(refresh, 15000);
})();
