// Settings → Tools & GitHub, on MISTER PLIS on its own (role "standalone": templates/settings/github.html): the tool
// sources downloaded from GitHub and the GitHub tokens (routes/standalone.py).
(function () {
  const { $, el, api } = MP;
  const list = $("#sa-tool-list"), tokens = $("#sa-token-list");
  if (!list) return;
  const put = (node, ...kids) => node.replaceChildren(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  const errorBox = (err) => el("div", { class: "alert alert-error" }, MP.icon("alert", 16), el("span", {}, err.message || String(err)));

  async function act(btn, fn) {
    btn.disabled = true;
    try { await fn(); } catch (err) { MP.toast(err.message, 6000); }
    btn.disabled = false;
  }

  function drawTools(sources) {
    put(list, sources.length ? sources.map((s) => {
      const on = el("input", { type: "checkbox", "aria-label": MP.t("On") }); on.checked = s.on;
      on.addEventListener("change", () => act(on, async () => {
        drawTools((await api(`/api/standalone/tools/${encodeURIComponent(s.name)}/on`, { json: { on: on.checked } })).sources);
        MP.toast(MP.t("Saved. Reload the page to see the tools."));
      }));
      const update = el("button", { type: "button", class: "btn btn-small" }, MP.icon("sync", 14), MP.t("Update"));
      update.addEventListener("click", () => act(update, async () => {
        drawTools((await api(`/api/standalone/tools/${encodeURIComponent(s.name)}/update`, { method: "POST" })).sources);
        MP.toast(MP.t("Updated. Reload the page to see the tools."));
      }));
      const remove = s.bundled ? null : el("button", { type: "button", class: "btn btn-small" }, MP.icon("trash", 14), MP.t("Remove"));
      if (remove) remove.addEventListener("click", () => act(remove, async () => {
        if (!confirm(MP.t("Remove {name}? Its tools leave this computer; your results stay.", { name: s.name }))) return;
        drawTools((await api(`/api/standalone/tools/${encodeURIComponent(s.name)}`, { method: "DELETE" })).sources);
      }));
      return el("div", { class: "ts-item" },
        el("div", { class: "ts-head" },
          el("label", { class: "tool-pick-item" }, on, el("b", {}, s.name)),
          s.bundled ? el("span", { class: "badge" }, MP.t("comes with MISTER PLIS")) : null,
          el("span", { class: "muted small" }, " ", s.url, " · ", s.ref, s.commit ? ` · ${s.commit.slice(0, 7)}` : ""),
          el("span", { class: "sync-actions" }, update, remove)),
        s.error ? el("div", { class: "alert alert-error" }, MP.icon("alert", 16), el("span", {}, s.error))
          : !s.commit ? el("div", { class: "muted small" }, MP.t("not downloaded yet: it is downloaded when this computer reaches GitHub")) : null);
    }) : el("div", { class: "muted pad" }, MP.t("No tool sources yet.")));
  }

  function drawTokens(items) {
    put(tokens, items.length ? el("ul", { class: "plain-list" }, items.map((t) => {
      const rm = el("button", { type: "button", class: "btn btn-small" }, MP.icon("trash", 14), MP.t("Remove"));
      rm.addEventListener("click", () => act(rm, async () => {
        drawTokens((await api("/api/standalone/tokens/remove", { json: { host: t.host, owner: t.owner, repo: t.repo } })).tokens);
      }));
      return el("li", {}, el("code", {}, [t.host, t.owner, t.repo].filter(Boolean).join("/")), " ", el("span", { class: "muted" }, `…${t.last4} · ${t.added}`), " ", rm);
    })) : el("div", { class: "muted pad" }, MP.t("No tokens yet: only public repositories can be used.")));
  }

  async function load() {
    try { drawTools((await api("/api/standalone/tools")).sources); } catch (err) { put(list, errorBox(err)); }
    try { drawTokens((await api("/api/standalone/tokens")).tokens); } catch (err) { put(tokens, errorBox(err)); }
  }

  $("#sa-tool-add").addEventListener("click", (e) => act(e.currentTarget, async () => {
    const url = $("#sa-tool-url").value.trim();
    if (!url) return;
    MP.toast(MP.t("Downloading…"));
    drawTools((await api("/api/standalone/tools", { json: { url, ref: $("#sa-tool-ref").value.trim() || "main" } })).sources);
    $("#sa-tool-url").value = "";
    MP.toast(MP.t("Added. Reload the page to see the tools."));
  }));
  $("#sa-token-add").addEventListener("click", (e) => act(e.currentTarget, async () => {
    const where = $("#sa-token-for").value.trim(), token = $("#sa-token").value.trim();
    if (!where || !token) return;
    drawTokens((await api("/api/standalone/tokens", { json: { for: where, token } })).tokens);
    $("#sa-token").value = "";
    MP.toast(MP.t("Saved"));
  }));
  MP.whenShown(list, load);
})();
