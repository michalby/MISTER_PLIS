// The sign-in page (templates/login.html): sign in ("Remember me": for 30 days, else until the browser closes), choose
// one's own password after an admin's reset, or, on a server without an account yet, make the first one (an admin).
(function () {
  const data = JSON.parse(document.getElementById("login-data").textContent);
  // where to go after signing in: a page of this server only (the server checks too: routes/accounts.py next_page)
  data.next = (function (next) {
    try {
      if (typeof next !== "string" || !next.startsWith("/") || /[\u0000-\u0020\u007f\\]/.test(next)) return "/";
      const u = new URL(next, location.origin);
      return u.origin === location.origin ? u.pathname + u.search + u.hash : "/";
    } catch (_) { return "/"; }
  })(data.next);
  const error = document.getElementById("error");
  const show = (text) => { error.textContent = text; error.hidden = !text; };

  async function post(url, body) {
    const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    let d = {};
    try { d = await res.json(); } catch (_) { /* not JSON */ }
    if (!res.ok) throw new Error(d.error || d.detail || data.failed);
    return d;
  }

  const login = document.getElementById("login-form");
  if (login) login.addEventListener("submit", async (e) => {
    e.preventDefault();
    show("");
    try {
      const d = await post("/api/login", { name: login.querySelector("#name").value, password: login.querySelector("#password").value,
                                           remember: login.querySelector("#remember").checked });
      location.href = d.change ? "/login?change=1&next=" + encodeURIComponent(data.next) : data.next;
    } catch (err) { show(err.message); login.querySelector("#password").select(); }
  });

  // A server without an account yet: its first one, an admin (mister_plis/access.py first_account_needed)
  const first = document.getElementById("first-form");
  if (first) first.addEventListener("submit", async (e) => {
    e.preventDefault();
    const password = first.querySelector("#new").value;
    if (password !== first.querySelector("#repeat").value) { show(data.differ); return; }
    show("");
    const code = first.querySelector("#code");
    try {
      await post("/api/accounts/first", { name: first.querySelector("#name").value, password, repeat: password,
                                          code: code ? code.value : "", remember: first.querySelector("#remember").checked });
      location.href = data.next;
    } catch (err) { show(err.message); }
  });

  const change = document.getElementById("change-form");
  if (change) change.addEventListener("submit", async (e) => {
    e.preventDefault();
    const nw = change.querySelector("#new").value;
    if (nw !== change.querySelector("#repeat").value) { show(data.differ); return; }
    show("");
    try { await post("/api/account/password", { new: nw }); location.href = data.next; } catch (err) { show(err.message); }
  });

  document.querySelectorAll(".login-lang [data-lang]").forEach((b) => b.addEventListener("click", () => {
    document.cookie = `lang=${b.dataset.lang}; path=/; max-age=63072000; samesite=lax${location.protocol === "https:" ? "; secure" : ""}`;
    location.reload();
  }));
})();
