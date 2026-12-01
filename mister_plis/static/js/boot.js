// The first script of every page, in <head> (templates/base.html, login.html): MP with what the server put in the page
// (#mp-boot, JSON), and the theme before the first paint ("auto" follows the computer's light / dark mode). In a file of
// its own, not inline, so the pages can forbid inline scripts (Content-Security-Policy, mister_plis/serving.py).
(function () {
  var boot = document.getElementById("mp-boot");
  window.MP = Object.assign({ prefs: { theme: "auto" }, i18n: {}, dark: false }, boot ? JSON.parse(boot.textContent) : {});
  document.documentElement.classList.add("js");  // tabs inside a page show only the active one (app.css)
  // in the Mac app (mister-plis-client) the window has no title bar: the page draws under the window buttons (app.css)
  if (window.__TAURI_INTERNALS__ && /Mac/.test(navigator.platform)) document.documentElement.classList.add("mac-shell");
  var mq = window.matchMedia("(prefers-color-scheme: dark)");
  MP.applyTheme = function () {
    var p = MP.dark ? "dark" : MP.prefs.theme;  // a page that is always dark (Time Machine)
    document.documentElement.dataset.theme = p === "auto" ? (mq.matches ? "dark" : "light") : p;
    document.dispatchEvent(new Event("mp:theme"));
  };
  MP.applyTheme();
  mq.addEventListener("change", function () { if (MP.prefs.theme === "auto") MP.applyTheme(); });
  // MISTER PLIS on a home screen (static/js/sw.js): browsers allow a service worker over HTTPS (or on localhost) only
  if (MP.sw && window.isSecureContext && "serviceWorker" in navigator) {
    window.addEventListener("load", function () {
      navigator.serviceWorker.register(MP.sw, { scope: "/" }).catch(function () {});
    });
  }
})();
