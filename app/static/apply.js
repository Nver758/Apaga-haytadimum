/* ԱՊԱԳԱ — քայլային հայտ․ ավտոմատ պահպանում սերվերում, պայմանական դաշտեր, կցորդներ։ */
(function () {
  "use strict";
  var cfgEl = document.getElementById("apply-config");
  if (!cfgEl) return;
  var cfg = JSON.parse(cfgEl.textContent);
  var csrf = document.querySelector('meta[name="csrf-token"]').content;
  var form = document.getElementById("apply-form") || document.getElementById("ir-form");
  if (!form) return;
  var appId = form.getAttribute("data-app");
  var infoRequest = cfg.infoRequest || null;
  var fieldsByKey = {};
  (cfg.fields || []).forEach(function (f) { fieldsByKey[f.field_key] = f; });
  var seq = cfg.seq || 0;
  var dirty = false, saving = false, touched = {};
  var stateEl = document.getElementById("save-state");

  function setState(s, text) { if (!stateEl) return; stateEl.setAttribute("data-s", s); stateEl.textContent = text; }
  function fmtSize(b) { return b > 1048576 ? (b / 1048576).toFixed(1) + " MB" : Math.round(b / 1024) + " KB"; }
  function timeNow() { var d = new Date(); return ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2); }

  // ---------- արժեքների հավաքում ----------
  function valueOf(key) {
    var w = document.getElementById("w-" + key);
    if (!w) return undefined;
    var t = w.getAttribute("data-type");
    if (t === "file") return undefined;
    if (t === "consent") { var c = w.querySelector("input[type=checkbox]"); return !!(c && c.checked); }
    if (t === "university") {
      var sel = w.querySelector("select"), oth = w.querySelector("input[type=text]");
      var id = sel.value === "other" ? null : (sel.value || null);
      return { id: id, other: sel.value === "other" ? (oth.value || "") : "" };
    }
    var boxes = w.querySelectorAll("input[type=checkbox]");
    if (boxes.length && (t === "multiselect" || t === "specialty")) {
      return Array.prototype.filter.call(boxes, function (b) { return b.checked; }).map(function (b) { return b.value; });
    }
    var el = w.querySelector("input, select, textarea");
    return el ? el.value : undefined;
  }
  function collect() {
    var out = {};
    Object.keys(fieldsByKey).forEach(function (k) { var v = valueOf(k); if (v !== undefined) out[k] = v; });
    return out;
  }

  // ---------- պայմանական ցուցադրում ----------
  function visible(f, answers) {
    var c = f.condition || {};
    if (!c.field) return true;
    var v = answers[c.field];
    var vs = Array.isArray(v) ? v.map(String) : (v === undefined || v === null || v === "" ? [] : [String(v)]);
    if (c.op === "neq") return vs.indexOf(String(c.value)) === -1;
    if (c.op === "in") { var a = String(c.value).split(",").map(function (s) { return s.trim(); }); return vs.some(function (x) { return a.indexOf(x) !== -1; }); }
    if (c.op === "filled") return vs.length > 0 && vs[0] !== "false";
    return vs.indexOf(String(c.value)) !== -1;
  }
  function applyConditions() {
    var ans = collect();
    (cfg.fields || []).forEach(function (f) {
      var w = document.getElementById("w-" + f.field_key);
      if (w) w.classList.toggle("hidden", !visible(f, ans));
    });
    document.querySelectorAll("[data-other]").forEach(function (box) {
      var k = box.getAttribute("data-other");
      var sel = document.querySelector('select[name="' + k + '__id"]');
      if (sel) box.classList.toggle("hidden", sel.value !== "other");
    });
  }

  // ---------- պահպանում ----------
  var timer = null;
  function schedule() { dirty = true; setState("pending", "Կան չպահպանված փոփոխություններ…"); clearTimeout(timer); timer = setTimeout(save, 800); }
  function save(retry) {
    if (infoRequest) return Promise.resolve();
    if (saving) { clearTimeout(timer); timer = setTimeout(save, 400); return Promise.resolve(); }
    saving = true; dirty = false; seq += 1;
    setState("saving", "Պահպանվում է…");
    return fetch("/apply/api/save", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "Accept": "application/json" },
      body: JSON.stringify({ seq: seq, answers: collect() })
    }).then(function (r) { return r.json().then(function (j) { return { r: r, j: j }; }); })
      .then(function (x) {
        saving = false;
        if (!x.r.ok || !x.j.ok) {
          if (x.j && x.j.submitted) { window.location = "/me"; return; }
          throw new Error(x.j && x.j.error || "error");
        }
        setState("saved", "Պահպանված է " + timeNow());
        showErrors(x.j.errors || {});
        if (dirty) schedule();
      }).catch(function () {
        saving = false; dirty = true;
        setState("error", "Չհաջողվեց պահպանել։ Կփորձենք կրկին․ ստուգիր ինտերնետ կապը։");
        clearTimeout(timer); timer = setTimeout(save, Math.min(30000, (retry || 2000) * 2));
      });
  }
  function showErrors(errs) {
    Object.keys(fieldsByKey).forEach(function (k) {
      var p = document.getElementById("err-" + k);
      if (!p) return;
      var msg = touched[k] ? (errs[k] || "") : "";
      p.textContent = msg;
      var input = document.getElementById("f-" + k);
      if (input) input.setAttribute("aria-invalid", msg ? "true" : "false");
    });
  }
  window.addEventListener("beforeunload", function (e) { if (dirty || saving) { e.preventDefault(); e.returnValue = ""; } });

  form.addEventListener("input", function (e) {
    var w = e.target.closest("[data-key]");
    if (w && w.getAttribute("data-type") !== "file") { touched[w.getAttribute("data-key")] = true; }
    var cnt = e.target.name && document.querySelector('[data-count="' + e.target.name + '"]');
    if (cnt) cnt.textContent = e.target.value.length;
    applyConditions();
    if (w && w.getAttribute("data-type") !== "file") schedule();
  });
  form.addEventListener("change", function (e) {
    var w = e.target.closest("[data-key]");
    if (!w || w.getAttribute("data-type") === "file") return;
    touched[w.getAttribute("data-key")] = true; applyConditions(); schedule();
  });

  // ---------- քայլեր ----------
  var steps = Array.prototype.slice.call(document.querySelectorAll("fieldset[data-step]"));
  var tabs = Array.prototype.slice.call(document.querySelectorAll("[data-step-tab]"));
  function go(i, focus) {
    if (!steps.length) return;
    i = Math.max(0, Math.min(steps.length - 1, i));
    steps.forEach(function (s, j) { s.classList.toggle("hidden", j !== i); });
    tabs.forEach(function (t, j) { if (j === i) t.setAttribute("aria-current", "step"); else t.removeAttribute("aria-current"); t.classList.toggle("done", j < i); });
    var p = document.getElementById("progress"); if (p) p.style.width = Math.round((i / steps.length) * 100) + "%";
    if (focus) { var lg = steps[i].querySelector("legend"); steps[i].setAttribute("tabindex", "-1"); steps[i].focus(); window.scrollTo(0, steps[i].offsetTop - 70); }
    history.replaceState(null, "", "#step-" + i);
  }
  var cur = 0;
  var m = /#step-(\d+)/.exec(location.hash);
  if (m) cur = parseInt(m[1], 10);
  form.addEventListener("click", function (e) {
    if (e.target.matches("[data-next]")) { Object.keys(fieldsByKey).forEach(function (k) { if (steps[cur].querySelector("#w-" + k)) touched[k] = true; }); save(); cur += 1; go(cur, true); }
    if (e.target.matches("[data-prev]")) { cur -= 1; go(cur, true); }
    if (e.target.matches("[data-review]")) { e.preventDefault(); var href = e.target.href; save().then(function () { window.location = href; }); }
  });
  tabs.forEach(function (t) { t.addEventListener("click", function () { cur = parseInt(t.getAttribute("data-step-tab"), 10); go(cur, true); }); });
  go(cur, false);
  applyConditions();

  // ---------- կցորդներ ----------
  var atts = (cfg.attachments || []).slice();
  var lim = cfg.limits || {};
  function policy(k) { return (cfg.policies || {})[k] || { exts: ["jpg", "jpeg", "png", "webp", "pdf"], label: "JPG, JPEG, PNG, WebP կամ PDF" }; }
  document.querySelectorAll("[data-limits]").forEach(function (p) {
    var k = p.getAttribute("data-limits"), pol = policy(k);
    p.textContent = "Ձևաչափեր՝ " + pol.label + "։ Մինչև " + (k === "cv_file" ? 1 : lim.max_files) + " ֆայլ, յուրաքանչյուրը մինչև " + lim.max_file_mb +
      " MB, ընդհանուրը մինչև " + lim.max_total_mb + " MB" + (pol.exts.indexOf("pdf") !== -1 ? ", PDF-ը՝ մինչև " + lim.max_pdf_pages + " էջ" : "") + "։";
    var inp = document.querySelector('input[data-upload="' + k + '"]:not([capture])');
    if (inp) inp.setAttribute("accept", pol.exts.map(function (e) { return "." + e; }).join(","));
  });
  var scanLabel = { pending: "ստուգվում է", clean: "ստուգված", dev_unscanned: "փորձնական միջավայր", infected: "վտանգավոր", error: "ստուգման սխալ" };
  function render(k) {
    var ul = document.querySelector('[data-list="' + k + '"]');
    if (!ul) return;
    ul.innerHTML = "";
    var list = atts.filter(function (a) { return a.field_key === k; }).sort(function (a, b) { return a.ordinal - b.ordinal; });
    list.forEach(function (a, idx) {
      var li = document.createElement("li");
      if (a.preview_url) { var img = document.createElement("img"); img.src = a.preview_url; img.alt = a.orig_name + " նախադիտում"; li.appendChild(img); }
      var meta = document.createElement("div"); meta.className = "meta";
      meta.textContent = (idx + 1) + ". " + a.orig_name;
      var sm = document.createElement("div"); sm.className = "small muted";
      sm.textContent = fmtSize(a.size) + (a.kind === "pdf" && a.pages ? " · " + a.pages + " էջ" : "") + " · Վերբեռնված է · " + (scanLabel[a.scan_status] || a.scan_status);
      meta.appendChild(sm); li.appendChild(meta);
      if (a.preview_url) { var v = document.createElement("a"); v.href = a.preview_url; v.target = "_blank"; v.rel = "noopener"; v.className = "btn secondary small"; v.textContent = "Մեծացնել"; li.appendChild(v); }
      if (idx > 0) { var up = document.createElement("button"); up.type = "button"; up.className = "btn secondary small"; up.textContent = "↑"; up.setAttribute("aria-label", "Տեղափոխել վերև"); up.onclick = function () { move(k, idx, -1); }; li.appendChild(up); }
      var del = document.createElement("button"); del.type = "button"; del.className = "btn secondary small"; del.textContent = "Հեռացնել";
      del.onclick = function () { remove(a); }; li.appendChild(del);
      ul.appendChild(li);
    });
  }
  function move(k, idx, d) {
    var list = atts.filter(function (a) { return a.field_key === k; }).sort(function (a, b) { return a.ordinal - b.ordinal; });
    var t = list[idx]; list[idx] = list[idx + d]; list[idx + d] = t;
    list.forEach(function (a, i) { a.ordinal = i; });
    render(k);
    fetch("/apply/api/attachments/reorder", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({ ids: list.map(function (a) { return a.id; }) }) });
  }
  function remove(a) {
    fetch("/apply/api/attachments/" + a.id + "/delete", { method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": csrf, "Accept": "application/json" } })
      .then(function (r) { return r.json(); }).then(function (j) {
        if (j.ok) { atts = atts.filter(function (x) { return x.id !== a.id; }); render(a.field_key); }
        else alert(j.error || "Չհաջողվեց հեռացնել");
      });
  }
  function upload(k, file) {
    var err = document.getElementById("err-" + k);
    var ext = (file.name.split(".").pop() || "").toLowerCase(), pol = policy(k);
    if (pol.exts.indexOf(ext) === -1 && !(file.type === "image/jpeg" && pol.exts.indexOf("jpg") !== -1)) {
      err.textContent = file.name + "․ ձևաչափը չի ընդունվում։ Թույլատրված է՝ " + pol.label + (ext === "heic" || ext === "heif" ? "։ HEIC-ը պահիր JPG ձևաչափով։" : "։"); return;
    }
    if (file.size > lim.max_file_mb * 1048576) { err.textContent = file.name + "․ ֆայլը մեծ է " + lim.max_file_mb + " MB-ից։"; return; }
    err.textContent = "";
    var ul = document.querySelector('[data-list="' + k + '"]');
    var li = document.createElement("li");
    li.innerHTML = '<div class="meta"></div><div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><span></span></div>';
    li.querySelector(".meta").textContent = file.name + " — բեռնվում է…";
    ul.appendChild(li);
    var fd = new FormData();
    fd.append("application_id", appId); fd.append("field_key", k); fd.append("file", file, file.name);
    if (infoRequest) fd.append("info_request_id", infoRequest);
    var xhr = new XMLHttpRequest();
    xhr.open("POST", "/apply/api/upload");
    xhr.setRequestHeader("X-CSRF-Token", csrf); xhr.setRequestHeader("Accept", "application/json");
    xhr.upload.onprogress = function (e) { if (e.lengthComputable) { var p = Math.round(e.loaded / e.total * 100); li.querySelector(".bar span").style.width = p + "%"; li.querySelector(".bar").setAttribute("aria-valuenow", p); } };
    xhr.onload = function () {
      var j = {}; try { j = JSON.parse(xhr.responseText); } catch (e) { }
      li.remove();
      if (xhr.status === 200 && j.ok) { atts.push(j.attachment); render(k); touched[k] = true; if (!infoRequest) save(); }
      else { err.textContent = file.name + "․ " + (j.error || ("Չհաջողվեց վերբեռնել (" + xhr.status + ")")) + " Մնացած պատասխանները պահպանված են։"; }
    };
    xhr.onerror = function () { li.remove(); err.textContent = file.name + "․ ցանցային սխալ։ Փորձիր կրկին․ լրացված պատասխանները պահպանված են։"; };
    xhr.send(fd);
  }
  document.querySelectorAll("input[data-upload]").forEach(function (inp) {
    inp.addEventListener("change", function () {
      var k = inp.getAttribute("data-upload");
      Array.prototype.forEach.call(inp.files, function (f) { upload(k, f); });
      inp.value = "";
    });
  });
  Object.keys(cfg.policies || {}).forEach(render);
  document.querySelectorAll("[data-list]").forEach(function (ul) { render(ul.getAttribute("data-list")); });
})();
