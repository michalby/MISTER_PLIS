// Time Machine on the base's pages: "Add to Time Machine" above every finished result (MP.hooks.resultActions),
// and the galaxy mark on kept jobs in the job list (MP.hooks.jobMarks). Loaded on every page by the module.
(function () {
  const MP = window.MP;
  MP.hooks = MP.hooks || { resultActions: [], jobMarks: [] };

  MP.addToTM = async function (job, task = null, into = {}) {
    const d = await MP.api(`/api/jobs/${job.id}/timemachine`, { json: task ? { task: task.id } : into });
    job.in_tm = true;
    MP.toast(task ? MP.t("Added to Time Machine for the task “{title}”", { title: task.title })
      : d.already ? MP.t("Already in Time Machine") : d.entry && d.entry.version_of ? MP.t("Added to Time Machine as a new version") : MP.t("Copied to Time Machine"), 2600);
    document.dispatchEvent(new CustomEvent("mp:tm", { detail: job.id }));
    return d;
  };

  // "Add to Time Machine": a dialog that asks which project — one of the lab's, a new one named here, or none — and,
  // on the server, whether the result is what an open task asked for. → {projects: [id]} | {new_project: name} |
  // {task} | {} (no project), or null on Cancel. The choice made last is ticked the next time.
  const LAST = "mp.tm.lastProject";
  MP.tmPickProject = function ({ projects = [], tasks = [], client = false }) {
    return new Promise((resolve) => {
      let last = "";
      try { last = localStorage.getItem(LAST) || ""; } catch (_) { }
      const option = (value, ...label) => MP.el("label", { class: "tm-pick-opt" }, MP.el("input", { type: "radio", name: "tm-into", value }), ...label);
      const name = MP.el("input", { type: "text", maxlength: 80, placeholder: MP.t("Name of the new project"), "aria-label": MP.t("Name of the new project") });
      const dlg = MP.el("dialog", { class: "dialog dialog-ask tm-pick" });
      const form = MP.el("form", { method: "dialog" },
        MP.el("h3", {}, MP.t("Add to Time Machine")),
        MP.el("div", { class: "field-label" }, MP.t("Into which project?")),
        MP.el("div", { class: "dialog-list tm-pick-list" },
          ...projects.map((p) => option(`p:${p.id}`, MP.el("span", { class: "tm-dot", style: p.color ? `background:${p.color}` : "" }),
            MP.el("span", {}, p.name), p.waiting ? MP.el("span", { class: "muted tm-pick-note" }, MP.t("made at the next sync")) : null)),
          option("new", MP.icon("tag", 14), MP.el("span", {}, MP.t("New project:")), name),
          option("", MP.icon("galaxy", 14), MP.el("span", {}, MP.t("Without a project")))),
        client && !projects.length ? MP.el("p", { class: "muted tm-pick-note" }, MP.t("The lab has no projects yet (or this computer hasn't synced).")) : null,
        tasks.length ? MP.el("div", { class: "field-label tm-pick-tasks" }, MP.t("…or as what a task asked for:")) : null,
        tasks.length ? MP.el("div", { class: "dialog-list tm-pick-list" }, ...tasks.map((t) => option(`t:${t.id}`, MP.icon("clock", 14),
          MP.el("span", {}, t.title, t.assignee ? MP.el("span", { class: "tm-menu-who" }, ` · ${t.assignee}`) : null)))) : null,
        client ? MP.el("p", { class: "muted tm-pick-note" }, MP.t("It waits in the sync queue and goes to Time Machine when this computer reaches the lab's server.")) : null,
        MP.el("div", { class: "dialog-actions" },
          MP.el("button", { type: "button", class: "btn", onclick: () => dlg.close("cancel") }, MP.t("Cancel")),
          MP.el("button", { type: "submit", class: "btn btn-primary", value: "ok" }, MP.t("Add to Time Machine"))));
      const radios = () => MP.$$("input[name=tm-into]", form);
      const chosen = () => radios().find((r) => r.checked)?.value ?? "";
      const tick = (value) => radios().forEach((r) => { r.checked = r.value === value; });
      tick(projects.some((p) => `p:${p.id}` === last) ? last : "");
      name.addEventListener("focus", () => tick("new"));
      name.addEventListener("input", () => tick("new"));
      form.addEventListener("submit", (e) => {  // a new project needs its name
        if (chosen() === "new" && !name.value.trim()) { e.preventDefault(); name.focus(); MP.toast(MP.t("Give the project a name.")); }
      });
      dlg.append(form);
      document.body.append(dlg);
      dlg.addEventListener("close", () => {
        const v = chosen();
        dlg.remove();
        if (dlg.returnValue !== "ok") { resolve(null); return; }
        if (v.startsWith("p:") || v === "") { try { localStorage.setItem(LAST, v); } catch (_) { } }
        resolve(v.startsWith("p:") ? { projects: [v.slice(2)] } : v.startsWith("t:") ? { task: tasks.find((t) => `t:${t.id}` === v) }
          : v === "new" ? { new_project: name.value.trim() } : {});
      });
      dlg.showModal();
      (radios().find((r) => r.checked) || radios()[0])?.focus();
    });
  };

  // A small menu under a button (on a client: take a waiting addition out of the queue).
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

  // On a client (role = "client"): Time Machine is on the lab's server. "Add to Time Machine" asks which project (one
  // of the lab's, or a new one the server makes), and the addition waits in the sync queue until the server has the
  // job (modules/timemachine/sync.py).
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
      const send = async (into) => {
        btn.disabled = true;
        try {
          const d = await MP.api(`/api/jobs/${job.id}/timemachine`, { json: into });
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
      const into = await MP.tmPickProject({ projects, client: true });
      if (into) send(into);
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
      const add = async (task, into = {}) => {
        btn.disabled = true;
        try { await MP.addToTM(job, task, into); btn.classList.add("tm-pop"); } catch (err) { MP.toast(err.message, 4000); }
        btn.disabled = false;
        draw(btn);
      };
      if (job.tm_root) { add(null); return; }  // a re-run joins its result (and that result's projects) as before
      // which project (one of the lab's, a new one, or none) — or which open task it is for
      let projects = [], tasks = [];
      btn.disabled = true;
      try {
        [projects, tasks] = await Promise.all([MP.api("/api/tm/projects").then((d) => d.projects || []),
          MP.api("/api/tm/tasks").then((d) => d.tasks || []).catch(() => [])]);
      } catch (_) { }
      btn.disabled = false;
      const me = MP.fold(MP.prefs.name || "");
      const mine = (t) => !!me && MP.fold(t.assignee) === me;
      tasks.sort((a, b) => mine(b) - mine(a));  // mine first
      const into = await MP.tmPickProject({ projects, tasks });
      if (into) add(into.task || null, into.task ? {} : into);
    } });
    draw(btn);
    return btn;
  };


  MP.hooks.resultActions.push((job) => MP.tmButton(job));
  MP.hooks.jobMarks.push((job) => job.in_tm ? MP.el("span", { class: "jtm-mark", title: MP.t("In Time Machine") }, MP.icon("galaxy", 13))
    : job.tm_waiting ? MP.el("span", { class: "jtm-mark is-waiting", title: MP.t("Waiting for Time Machine") }, MP.icon("galaxy", 13)) : null);
})();
