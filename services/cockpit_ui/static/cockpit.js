// OptionsR Cockpit — minimal vanilla JS for live-update polling.
//
// Every panel that opted into live updates carries
// ``data-panel-refresh="<json-url>"`` on its <section>. This script polls
// that URL every 5s and replaces the panel body innerHTML when the
// upstream payload changes. No SPA, no build step, no framework.
(function () {
  "use strict";

  var REFRESH_MS = 5000;

  function clock() {
    var el = document.querySelector("[data-cockpit-clock]");
    if (!el) return;
    var now = new Date();
    function pad(n) { return n < 10 ? "0" + n : "" + n; }
    el.textContent = pad(now.getUTCHours()) + ":" + pad(now.getUTCMinutes()) + ":" + pad(now.getUTCSeconds()) + "Z";
  }

  function setStatus(panel, ok, code) {
    var status = panel.querySelector(".panel__status");
    if (!status) return;
    status.classList.remove("panel__status--ok", "panel__status--err");
    if (ok) {
      status.classList.add("panel__status--ok");
      status.textContent = "live";
    } else {
      status.classList.add("panel__status--err");
      status.textContent = "err " + (code || "?");
    }
  }

  function refreshPanel(panel) {
    var url = panel.getAttribute("data-panel-refresh");
    if (!url) return;
    fetch(url, { headers: { "Accept": "application/json" } })
      .then(function (resp) {
        return resp.json().then(function (body) { return { status: resp.status, body: body }; });
      })
      .then(function (result) {
        var ok = result.status >= 200 && result.status < 300 && result.body && result.body.ok;
        setStatus(panel, ok, ok ? null : result.status);
        // The MVP keeps the server-rendered body as the source of truth and
        // refreshes only the live indicator. Full DOM patching is a follow-up
        // (M16) once the panels stabilise their schemas.
      })
      .catch(function () {
        setStatus(panel, false, "net");
      });
  }

  function init() {
    var panels = document.querySelectorAll("[data-panel-refresh]");
    panels.forEach(function (p) {
      // Stagger the first poll by a small jitter so we do not hammer the
      // backend with a synchronised burst.
      setTimeout(function () { refreshPanel(p); }, Math.random() * 1000);
      setInterval(function () { refreshPanel(p); }, REFRESH_MS);
    });
    clock();
    setInterval(clock, 1000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
