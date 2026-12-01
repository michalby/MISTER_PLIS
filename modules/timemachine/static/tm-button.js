// Time Machine on the base's pages: "Add to Time Machine" above every finished result (MP.hooks.resultActions),
// and the galaxy mark on kept jobs in the job list (MP.hooks.jobMarks). Loaded on every page by the module.
(function () {
  const MP = window.MP;
  MP.hooks = MP.hooks || { resultActions: [], jobMarks: [] };

  MP.addToTM = async function (job, task = null) {
    const d = await MP.api(`/api/jobs/${job.id}/timemachine`, { json: task ? { task: task.id } : {} });
    job.in_tm = true;
    MP.toast(task ? MP.t("Added to Time Machine for the task “{title}”", { title: task.title })
      : d.already ? MP.t("Already in Time Machine") : d.entry && d.entry.version_of ? MP.t("Added to Time Machine as a new version") : MP.t("Copied to Time Machine"), 2600);
    document.dispatchEvent(new CustomEvent("mp:tm", { detail: job.id }));
    return d;
  };

  // A small menu under a button (the tasks a result could be for; on a client, the projects).
  function openMenu(btn, children) {
    MP.$$(".tm-menu").forEach((m) => m.remove());
    const menu = MP.el("div", { class: "tm-menu tm-task-menu", role: "menu" }, ...children(() => menu.remove()));
    document.body.append(menu);
    const r = btn.getBoundingClientRect();
    menu.style.left = `${Math.max(12, Math.min(innerWidth - menu.offsetWidth - 12, r.left))}px`;
    menu.style.top = `${r.bottom + 6}px`;
    setTimeout(() => document.addEventListener("click", function close(ev) {
      if (!menu.contains(ev.target)) { menu.remove(); document.removeEventListener("click", close); }
    }), 0);
  }

  // On a client (role = "client"): Time Machine is on the lab's server. "Add to Time Machine" asks which project, and
  // the addition waits in the sync queue until the server has the job (modules/timemachine/sync.py).
  function clientButton(job) {
    const draw = (btn) => {
      const state = job.in_tm ? "in" : job.tm_refused ? "refused" : job.tm_waiting ? "waiting" : "";
      btn.className = `btn btn-small tm-btn${state === "in" ? " is-in" : ""}${state === "waiting" || state === "refused" ? " is-waiting" : ""}`;
      btn.title = state === "in" ? MP.t("Kept in Time Machine on the lab's server")
        : state === "refused" ? MP.t("The lab's server didn't add it: {why}", { why: MP.t(job.tm_refused) })
        : state === "waiting" ? MP.t("Goes to Time Machine at the next sync with the lab's server")
        : MP.t("Add to Time Machine — keep this result for good, as the basis of a study");
      btn.replaceChildren(MP.icon("galaxy", 14), MP.el("span", {}, state === "in" ? MP.t("In Time Machine")
        : state === "refused" ? MP.t("Not added to Time Machine") : state === "waiting" ? MP.t("Waiting for Time Machine") : MP.t("Add to Time Machine")));
    };
    const btn = MP.el("button", { type: "button", onclick: async (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (job.in_tm) return;
      const send = async (projects) => {
        btn.disabled = true;
        try {
          const d = await MP.api(`/api/jobs/${job.id}/timemachine`, { json: { projects } });
          if (d.already) { job.in_tm = true; MP.toast(MP.t("Already in Time Machine")); }
          else { job.tm_waiting = true; job.tm_refused = ""; MP.toast(MP.t("Waits in the sync queue: it goes to Time Machine when this computer reaches the lab's server."), 3600); btn.classList.add("tm-pop"); }
          document.dispatchEvent(new CustomEvent("mp:tm", { detail: job.id }));
        } catch (err) { MP.toast(err.message, 4000); }
        btn.disabled = false;
        draw(btn);
      };
      if (job.tm_waiting || job.tm_refused) {
        openMenu(btn, (close) => [
          MP.el("button", { type: "button", role: "menuitem", onclick: async () => {
            close();
            try { await MP.api(`/api/jobs/${job.id}/timemachine`, { method: "DELETE" }); job.tm_waiting = false; job.tm_refused = ""; draw(btn); MP.toast(MP.t("Taken out of the queue")); }
            catch (err) { MP.toast(err.message, 4000); }
          } }, MP.icon("x", 14), MP.t("Don't add it to Time Machine"))]);
        return;
      }
      let projects = [];
      btn.disabled = true;
      try { projects = (await MP.api("/api/tm/projects")).projects; } catch (_) { }
      btn.disabled = false;
      openMenu(btn, (close) => [
        MP.el("div", { class: "tm-menu-label" }, MP.t("Into which project?")),
        ...projects.map((p) => MP.el("button", { type: "button", role: "menuitem", onclick: () => { close(); send([p.id]); } },
          MP.el("span", { class: "tm-dot", style: p.color ? `background:${p.color}` : "" }), MP.el("span", {}, p.name))),
        projects.length ? null : MP.el("div", { class: "tm-menu-label" }, MP.t("The lab has no projects yet (or this computer hasn't synced).")),
        MP.el("button", { type: "button", role: "menuitem", onclick: () => { close(); send([]); } }, MP.icon("galaxy", 14), MP.t("Without a project")),
      ]);
    } });
    draw(btn);
    return btn;
  }

  // "Add to Time Machine" above a finished result; once it's there, a link to its copy.
  MP.tmButton = function (job) {
    if (job.status !== "done") return null;
    if (job.tm_client) return clientButton(job);
    const draw = (btn) => {
      const inTm = !!job.in_tm;
      btn.className = `btn btn-small tm-btn${inTm ? " is-in" : ""}`;
      const asVersion = !inTm && job.tm_root;  // a re-run of something kept: it becomes that result's next version
      btn.title = inTm ? MP.t("In Time Machine — open its copy")
        : asVersion ? MP.t("This is a re-run of a result kept in Time Machine — add it there as its next version")
        : MP.t("Add to Time Machine — keep this result for good, as the basis of a study");
      btn.replaceChildren(MP.icon("galaxy", 14), MP.el("span", {}, inTm ? MP.t("In Time Machine") : asVersion ? MP.t("Add as a new version") : MP.t("Add to Time Machine")));
    };
    const btn = MP.el("button", { type: "button", onclick: async (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (job.in_tm) { location.href = `/timemachine/${job.id}`; return; }
      const add = async (task) => {
        btn.disabled = true;
        try { await MP.addToTM(job, task); btn.classList.add("tm-pop"); } catch (err) { MP.toast(err.message, 4000); }
        btn.disabled = false;
        draw(btn);
      };
      // open tasks this result could be for: ask which (or none). A re-run joins its result as before.
      let tasks = [];
      if (!job.tm_root) {
        btn.disabled = true;
        try { tasks = (await MP.api("/api/tm/tasks")).tasks; } catch (_) { }
        btn.disabled = false;
      }
      if (!tasks.length) { add(null); return; }
      const me = MP.fold(MP.prefs.name || "");
      const mine = (t) => !!me && MP.fold(t.assignee) === me;
      tasks.sort((a, b) => mine(b) - mine(a));  // mine first
      openMenu(btn, (close) => [
        MP.el("button", { type: "button", role: "menuitem", onclick: () => { close(); add(null); } }, MP.icon("galaxy", 14), MP.t("Keep it on its own")),
        MP.el("div", { class: "tm-menu-label" }, MP.t("…or as what a task asked for:")),
        ...tasks.map((t) => MP.el("button", { type: "button", role: "menuitem", onclick: () => { close(); add(t); } }, MP.icon("clock", 14),
          MP.el("span", {}, t.title, t.assignee ? MP.el("span", { class: "tm-menu-who" }, ` · ${t.assignee}`) : null)))]);
    } });
    draw(btn);
    return btn;
  };


  MP.hooks.resultActions.push((job) => MP.tmButton(job));
  MP.hooks.jobMarks.push((job) => job.in_tm ? MP.el("span", { class: "jtm-mark", title: MP.t("In Time Machine") }, MP.icon("galaxy", 13))
    : job.tm_waiting ? MP.el("span", { class: "jtm-mark is-waiting", title: MP.t("Waiting for Time Machine") }, MP.icon("galaxy", 13)) : null);
})();
