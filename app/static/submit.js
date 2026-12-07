/* Հայտի ուղարկում․ կրկնակի սեղմման կանխում և պատասխան չստանալու դեպքում արդյունքի ստուգում։ */
(function () {
  "use strict";
  var form = document.getElementById("submit-form");
  if (!form || !window.fetch) return;
  var btn = form.querySelector("button[type=submit]");
  var st = document.getElementById("submit-state");
  var busy = false;
  function show(cls, text) { st.className = "note " + cls; st.textContent = text; }
  function poll(n) {
    var key = form.submit_key.value, app = form.application_id.value;
    show("warn", "Ստուգում ենք հայտի ուղարկման արդյունքը…");
    fetch("/apply/api/submit-status?key=" + encodeURIComponent(key) + "&application_id=" + app, { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (j.state === "submitted") { window.location = j.url; return; }
        if (j.state === "draft") { busy = false; btn.disabled = false; show("warn", "Հայտը դեռ ուղարկված չէ։ Կարող ես կրկին սեղմել «Ուղարկել հայտը»․ երկրորդ հայտ չի ստեղծվի։"); return; }
        throw new Error();
      }).catch(function () {
        if (n < 15) setTimeout(function () { poll(n + 1); }, 2000 * Math.min(n + 1, 5));
        else { busy = false; btn.disabled = false; show("err", "Կապ չկա սերվերի հետ։ Քո պատասխանները պահպանված են։ Ստուգիր կապը և կրկին բացիր այս էջը։"); }
      });
  }
  form.addEventListener("submit", function (e) {
    e.preventDefault();
    if (busy) return;
    if (!form.final_confirm.checked) { show("err", "Հաստատիր, որ ստուգել ես հայտը։"); form.final_confirm.focus(); return; }
    busy = true; btn.disabled = true; show("warn", "Ուղարկվում է…");
    var ctrl = window.AbortController ? new AbortController() : null;
    var to = setTimeout(function () { if (ctrl) ctrl.abort(); }, 30000);
    fetch(form.action, { method: "POST", body: new FormData(form), credentials: "same-origin", headers: { "Accept": "application/json" }, signal: ctrl ? ctrl.signal : undefined })
      .then(function (r) { clearTimeout(to); return r.json().then(function (j) { return { r: r, j: j }; }); })
      .then(function (x) {
        if (x.r.ok && x.j.ok) { show("ok", "Հայտը ստացվել է։ Համար՝ " + x.j.number); window.location = x.j.url; return; }
        busy = false; btn.disabled = false;
        var extra = x.j.errors ? Object.keys(x.j.errors).map(function (k) { return x.j.errors[k]; }).join(" ") : "";
        show("err", (x.j.error || "Սխալ") + (extra ? " " + extra : ""));
      })
      .catch(function () { clearTimeout(to); poll(0); });
  });
})();
