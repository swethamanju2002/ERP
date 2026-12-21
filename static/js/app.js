(function () {
  "use strict";
  // Mobile drawer: hamburger / bottom "Menu" tab open it; backdrop, close button, Esc, swipe-left or choosing a page close it.
  var sidebar = document.getElementById("sidebar"), body = document.body;
  function drawer(open) { if (!sidebar) return; sidebar.classList.toggle("open", open); body.classList.toggle("drawer-open", open); }
  if (sidebar) {
    ["sidebarToggle", "bottomMenu"].forEach(function (id) { var b = document.getElementById(id); if (b) b.addEventListener("click", function () { drawer(!sidebar.classList.contains("open")); }); });
    ["drawerBackdrop", "drawerClose"].forEach(function (id) { var b = document.getElementById(id); if (b) b.addEventListener("click", function () { drawer(false); }); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") drawer(false); });
    window.addEventListener("resize", function () { if (window.innerWidth >= 992) drawer(false); });
    window.addEventListener("pageshow", function () { drawer(false); });
    var sx = null;
    sidebar.addEventListener("touchstart", function (e) { sx = e.touches[0].clientX; }, { passive: true });
    sidebar.addEventListener("touchend", function (e) { if (sx !== null && sx - e.changedTouches[0].clientX > 70) drawer(false); sx = null; }, { passive: true });
  }
  // Phones: every simple data table becomes one card per row (the column title is shown beside each value).
  // Skipped: tables marked .no-stack, tables with merged header cells, and wide matrices (more than 9 columns) - those scroll sideways.
  window.e2eStackTables = function (root) {
    (root || document).querySelectorAll("table.table:not(.no-stack):not(.table-stack)").forEach(function (t) {
      var hr = t.tHead && t.tHead.rows.length === 1 ? t.tHead.rows[0] : null;
      if (!hr || hr.cells.length > 9 || t.querySelector("th[colspan], th[rowspan], .cal-cell") || t.style.minWidth || t.style.tableLayout) return;
      var labels = Array.prototype.map.call(hr.cells, function (th) { return th.textContent.replace(/\s+/g, " ").trim(); });
      Array.prototype.forEach.call(t.tBodies, function (tb) {
        Array.prototype.forEach.call(tb.rows, function (tr) {
          Array.prototype.forEach.call(tr.cells, function (td, i) {
            if (td.colSpan > 1) { td.classList.add("stack-span"); return; }
            td.setAttribute("data-label", labels[i] || "");
            if (!labels[i] && td.querySelector(".btn, form, button")) td.classList.add("stack-actions");
          });
        });
      });
      t.classList.add("table-stack");
      if (t.parentElement && t.parentElement.classList.contains("table-responsive")) t.parentElement.classList.add("stackable");
    });
  };
  window.e2eStackTables();
  // Toast notifications for Django messages
  document.querySelectorAll(".toast").forEach(function (el) { new bootstrap.Toast(el, { delay: el.classList.contains("text-bg-danger") ? 9000 : 5000 }).show(); });
  // Confirmation dialog for destructive / irreversible actions: <form data-confirm="Are you sure?">
  // Designed confirmation popup (Bootstrap modal). Optional attributes on the form: data-confirm-title, data-confirm-ok (button text),
  // data-confirm-icon (bootstrap-icons name), data-confirm-tone (warning | danger | success | primary).
  function e2eConfirmModal() {
    var el = document.getElementById("e2eConfirm");
    if (el) return el;
    el = document.createElement("div");
    el.id = "e2eConfirm"; el.className = "modal fade e2e-confirm"; el.tabIndex = -1; el.setAttribute("aria-hidden", "true");
    el.innerHTML = '<div class="modal-dialog modal-dialog-centered"><div class="modal-content"><div class="modal-body text-center">' +
      '<div class="e2e-confirm-icon"><i class="bi"></i></div><h5 class="e2e-confirm-title"></h5><p class="e2e-confirm-text text-muted mb-0"></p></div>' +
      '<div class="modal-footer justify-content-center"><button type="button" class="btn btn-outline-secondary e2e-confirm-no" data-bs-dismiss="modal">Cancel</button>' +
      '<button type="button" class="btn e2e-confirm-yes"></button></div></div></div>';
    document.body.appendChild(el);
    return el;
  }
  function e2eAskConfirm(f, submitter) {
    var el = e2eConfirmModal(), tone = f.getAttribute("data-confirm-tone") || (/delete|remove|reject|purge|permanent/i.test(f.getAttribute("data-confirm")) ? "danger" : "warning");
    el.querySelector(".e2e-confirm-icon").className = "e2e-confirm-icon tone-" + tone;
    el.querySelector(".e2e-confirm-icon i").className = "bi bi-" + (f.getAttribute("data-confirm-icon") || (tone === "danger" ? "exclamation-octagon" : "question-circle"));
    el.querySelector(".e2e-confirm-title").textContent = f.getAttribute("data-confirm-title") || "Please confirm";
    el.querySelector(".e2e-confirm-text").textContent = f.getAttribute("data-confirm");
    var yes = el.querySelector(".e2e-confirm-yes");
    yes.className = "btn e2e-confirm-yes btn-" + (tone === "danger" ? "danger" : tone === "success" ? "success" : tone === "primary" ? "primary" : "warning");
    yes.textContent = f.getAttribute("data-confirm-ok") || "Yes, continue";
    var modal = bootstrap.Modal.getOrCreateInstance(el);
    yes.onclick = function () {
      f.setAttribute("data-confirmed", "1"); modal.hide();
      if (f.requestSubmit) { try { f.requestSubmit(submitter || undefined); return; } catch (err) { /* fall through */ } }
      f.submit();
    };
    modal.show();
  }
  document.addEventListener("submit", function (e) {
    var f = e.target, msg = f.getAttribute("data-confirm");
    if (msg && f.getAttribute("data-confirmed") !== "1") { e.preventDefault(); e2eAskConfirm(f, e.submitter); return; }
    // loading state + double-submit protection
    var btn = e.submitter || f.querySelector("button[type=submit]");
    if (btn && !f.hasAttribute("data-no-loading")) {
      setTimeout(function () { btn.classList.add("is-loading"); btn.setAttribute("aria-busy", "true"); }, 0);
      f.querySelectorAll("button[type=submit]").forEach(function (b) { if (b !== btn) b.style.pointerEvents = "none"; });
    }
  });
  window.addEventListener("pageshow", function (e) { if (e.persisted) document.querySelectorAll(".is-loading").forEach(function (b) { b.classList.remove("is-loading"); }); });
  // Animations (light touch)
  if (window.AOS) AOS.init({ duration: 350, once: true, disable: window.matchMedia("(prefers-reduced-motion: reduce)").matches });

  // Chart.js helpers: window.e2eChart(id, config)
  var RED = "#c8102e", GREEN = "#1b9e5a", INK = "#3b4658", PAL = ["#1b9e5a", "#c8102e", "#3b82c4", "#e9a23b", "#7c5cc4", "#14a3a3", "#8a8f99", "#d8588a"];
  window.E2E_COLORS = { red: RED, green: GREEN, ink: INK, palette: PAL };
  if (window.Chart) { Chart.defaults.font.family = getComputedStyle(document.body).fontFamily; Chart.defaults.color = "#5b6470"; Chart.defaults.maintainAspectRatio = false; }
  window.e2eChart = function (id, cfg) { var el = document.getElementById(id); if (!el || !window.Chart) return null; return new Chart(el, cfg); };
  window.rupee = function (v) { return "Rs. " + Number(v).toLocaleString("en-IN", { maximumFractionDigits: 0 }); };
})();

/* ---- HR: live work clock (check-in widget + dashboard). base = closed seconds today, since = ISO time of the open session ---- */
(function () {
  function fmt(sec, long) {
    sec = Math.max(0, Math.floor(sec));
    var h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60, p = function (n) { return (n < 10 ? "0" : "") + n; };
    return long ? p(h) + ":" + p(m) + ":" + p(s) : h + "h " + p(m) + "m";
  }
  function tick() {
    document.querySelectorAll("[data-att-clock]").forEach(function (el) {
      var base = parseInt(el.getAttribute("data-base") || "0", 10), since = el.getAttribute("data-since");
      var live = since ? (Date.now() - new Date(since).getTime()) / 1000 : 0;
      el.textContent = fmt(base + live, el.hasAttribute("data-long"));
    });
  }
  tick();
  setInterval(tick, 1000);
})();

/* ---- HR: lunch countdown (counts down from the allowed minutes, turns red when over) ---- */
(function () {
  function tick() {
    document.querySelectorAll("[data-lunch-clock]").forEach(function (el) {
      var since = el.getAttribute("data-since"), limit = parseInt(el.getAttribute("data-limit") || "3600", 10);
      if (!since) return;
      var left = limit - (Date.now() - new Date(since).getTime()) / 1000, over = left < 0, a = Math.abs(Math.floor(left));
      var p = function (n) { return (n < 10 ? "0" : "") + n; };
      el.textContent = (over ? "+" : "") + p(Math.floor(a / 60)) + ":" + p(a % 60);
      el.classList.toggle("text-danger", over);
    });
  }
  tick(); setInterval(tick, 1000);
})();

/* ---- Voice-note recorder (MediaRecorder -> fills the voice_note file input). Pause / resume keeps one single recording. Needs HTTPS or localhost. ---- */
(function () {
  document.querySelectorAll("[data-voice-recorder]").forEach(function (box) {
    var start = box.querySelector("[data-rec-start]"), stop = box.querySelector("[data-rec-stop]"), discard = box.querySelector("[data-rec-discard]"), pause = box.querySelector("[data-rec-pause]"),
        pauseLabel = box.querySelector("[data-rec-pause-label]"), live = box.querySelector("[data-rec-live]"), state = box.querySelector("[data-rec-state]"),
        preview = box.querySelector("[data-rec-preview]"), timer = box.querySelector("[data-rec-timer]"), hint = box.querySelector("[data-rec-hint]"),
        input = box.querySelector("input[type=file]"), rec = null, chunks = [], iv = null, stream = null, elapsed = 0, since = 0, MAX = 300;
    if (!navigator.mediaDevices || !window.MediaRecorder || !window.isSecureContext) { start.disabled = true; hint.textContent = "Recording is not available here (needs HTTPS/localhost and a modern browser). Choose an audio file below instead."; return; }
    function secs() { return Math.floor((elapsed + (since ? Date.now() - since : 0)) / 1000); }  // time spoken so far - paused time is not counted
    function show() { var s2 = secs(); timer.textContent = Math.floor(s2 / 60) + ":" + (s2 % 60 < 10 ? "0" : "") + (s2 % 60); return s2; }
    function reset() { elapsed = 0; since = 0; clearInterval(iv); timer.textContent = "0:00"; }
    start.addEventListener("click", function () {
      navigator.mediaDevices.getUserMedia({ audio: true }).then(function (s) {
        stream = s; chunks = []; rec = new MediaRecorder(s); reset();
        rec.ondataavailable = function (e) { if (e.data.size) chunks.push(e.data); };
        rec.onstop = function () {
          clearInterval(iv); stream.getTracks().forEach(function (t) { t.stop(); });
          var type = rec.mimeType || "audio/webm", ext = type.indexOf("mp4") > -1 ? "m4a" : type.indexOf("ogg") > -1 ? "ogg" : "webm";
          var file = new File(chunks, "voice-note." + ext, { type: type }), dt = new DataTransfer(); dt.items.add(file); input.files = dt.files;
          preview.src = URL.createObjectURL(file); preview.classList.remove("d-none"); discard.classList.remove("d-none");
          stop.classList.add("d-none"); pause.classList.add("d-none"); live.classList.add("d-none"); start.classList.remove("d-none");
          show(); hint.textContent = "Voice note ready (" + timer.textContent + ") - it is sent when you save.";
        };
        rec.start(); since = Date.now(); start.classList.add("d-none"); stop.classList.remove("d-none"); pause.classList.remove("d-none"); live.classList.remove("d-none"); preview.classList.add("d-none");
        pauseLabel.textContent = "Pause"; state.textContent = "Recording"; hint.textContent = "Recording... (max 5 min of speaking). Use Pause if you need a break.";
        iv = setInterval(function () { if (show() >= MAX && rec.state !== "inactive") { elapsed = MAX * 1000; since = 0; rec.stop(); } }, 400);
      }).catch(function () { hint.textContent = "Microphone permission was denied. Choose an audio file below instead."; });
    });
    pause.addEventListener("click", function () {
      if (!rec) return;
      if (rec.state === "recording") { rec.pause(); elapsed += Date.now() - since; since = 0; pauseLabel.textContent = "Resume"; state.textContent = "Paused"; live.classList.replace("bg-danger", "bg-secondary"); hint.textContent = "Paused - tap Resume to continue the same voice note."; show(); }
      else if (rec.state === "paused") { rec.resume(); since = Date.now(); pauseLabel.textContent = "Pause"; state.textContent = "Recording"; live.classList.replace("bg-secondary", "bg-danger"); hint.textContent = "Recording..."; }
    });
    stop.addEventListener("click", function () { if (rec && rec.state !== "inactive") { if (since) { elapsed += Date.now() - since; since = 0; } rec.stop(); } });
    discard.addEventListener("click", function () { input.value = ""; preview.classList.add("d-none"); preview.removeAttribute("src"); discard.classList.add("d-none"); reset(); hint.textContent = "Discarded."; });
  });
})();

/* ---- Attendance location: forms marked data-geo send the browser position (lat, lng, accuracy) with check-in / check-out ---- */
(function () {
  document.querySelectorAll("form[data-geo]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (form.dataset.geoDone) return;
      if (form.getAttribute("data-confirm") && form.getAttribute("data-confirmed") !== "1") return; // the confirmation popup runs first, then this handler re-runs
      e.preventDefault();
      var btn = form.querySelector("button[type=submit]"), label = btn ? btn.innerHTML : "";
      function go() { form.dataset.geoDone = "1"; if (btn) btn.innerHTML = label; HTMLFormElement.prototype.submit.call(form); }
      if (!navigator.geolocation) { go(); return; }
      if (btn) { btn.disabled = true; btn.innerHTML = "Getting location..."; }
      navigator.geolocation.getCurrentPosition(function (p) {
        form.querySelector("[name=lat]").value = p.coords.latitude; form.querySelector("[name=lng]").value = p.coords.longitude; form.querySelector("[name=acc]").value = p.coords.accuracy; go();
      }, function () { go(); }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 10000 });
    });
  });
  /* live distance to the office on the attendance page */
  var box = document.querySelector("[data-office-distance]");
  if (box && navigator.geolocation) {
    var lat = parseFloat(box.dataset.lat), lng = parseFloat(box.dataset.lng), radius = parseFloat(box.dataset.radius), msg = box.querySelector("[data-office-msg]");
    function hav(a, b, c, d) { var R = 6371000, r = Math.PI / 180, dp = (c - a) * r, dl = (d - b) * r, x = Math.sin(dp / 2) * Math.sin(dp / 2) + Math.cos(a * r) * Math.cos(c * r) * Math.sin(dl / 2) * Math.sin(dl / 2); return 2 * R * Math.asin(Math.sqrt(x)); }
    navigator.geolocation.watchPosition(function (p) {
      var dist = Math.round(hav(p.coords.latitude, p.coords.longitude, lat, lng));
      msg.innerHTML = dist <= radius ? '<span class="text-success">You are inside the office area (' + dist + ' m).</span>' : '<span class="text-danger">You are ' + dist + ' m from the office - check-in works within ' + radius + ' m.</span>';
    }, function () { msg.textContent = "Location unavailable (allow location access; HTTPS is required)."; }, { enableHighAccuracy: true, maximumAge: 15000 });
  }
})();


/* ---- Lunch alerts: while on a lunch break, ask the server for the live used / remaining time (it also records the 45-minute warning once) ---- */
(function () {
  var box = document.getElementById("lunch-alert");
  if (!box) return;
  function poll() {
    fetch(box.getAttribute("data-url"), { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (s) {
      if (!s.on_lunch || !s.message) { box.classList.add("d-none"); return; }
      box.textContent = s.message;
      box.className = "alert " + (s.level === "EXCEEDED" ? "alert-danger" : "alert-warning");
    }).catch(function () {});
  }
  poll(); setInterval(poll, 20000);
})();


/* ---- Mobile "native app" buttons: float each form's Save / Submit bar above the bottom tabs, and give a tiny haptic tap ---- */
(function () {
  var mq = window.matchMedia("(max-width: 991.98px)");
  function isBtn(el) { return el.nodeType === 1 && (el.classList.contains("btn") || el.tagName === "BUTTON"); }
  function actionbars() {
    if (!mq.matches) return;
    document.querySelectorAll(".content form[method=post], .content form[method=POST]").forEach(function (form) {
      if (form.dataset.mActionbar || form.closest(".modal, table, .att-widget, .dropdown-menu, .table-stack")) return;
      var fields = form.querySelectorAll("input:not([type=hidden]):not([type=submit]):not([type=checkbox]):not([type=radio]), select, textarea");
      if (fields.length < 2) return;
      var submit = form.querySelector("button[type=submit].btn-primary, button[type=submit].btn-success, input[type=submit].btn-primary, button.btn-primary:not([type])");
      if (!submit) return;
      var bar = submit.parentElement;
      var onlyButtons = bar !== form && Array.prototype.every.call(bar.children, isBtn);
      if (!onlyButtons) {
        if (bar !== form) return;               // buttons mixed with other content: leave as is
        bar = document.createElement("div");
        submit.parentNode.insertBefore(bar, submit);
        bar.appendChild(submit);
      }
      bar.classList.add("m-actionbar");
      form.dataset.mActionbar = "1";
    });
  }
  document.addEventListener("click", function (e) {
    if (mq.matches && navigator.vibrate && e.target.closest && e.target.closest(".btn, .bottom-nav a, .bottom-nav button")) { try { navigator.vibrate(8); } catch (x) {} }
  }, { passive: true });
  actionbars();
  if (mq.addEventListener) mq.addEventListener("change", actionbars);
})();


/* ---- Required-field markers: every required input gets a red * on its label (also usable for conditional fields: e2eReqStar(el, on)) ---- */
(function () {
  function label(el) { return el.id ? document.querySelector('label[for="' + el.id + '"]') : null; }
  window.e2eReqStar = function (el, on) {
    var l = el && label(el); if (!l) return;
    var star = l.querySelector(".req-star, .text-danger");
    if (on && !star) { star = document.createElement("span"); star.className = "req-star text-danger"; star.textContent = " *"; l.appendChild(star); }
    else if (!on && star && star.classList.contains("req-star")) star.remove();
    else if (!on && star && star.textContent.trim() === "*") star.remove();
  };
  document.querySelectorAll("input[required], select[required], textarea[required]").forEach(function (el) {
    if (el.type === "hidden" || el.type === "checkbox" || el.type === "radio") return;
    var l = label(el); if (l && l.textContent.indexOf("*") === -1) window.e2eReqStar(el, true);
  });
})();


/* ---- "My status" forms: the Update button stays disabled until the status or the note actually differs from what is saved ---- */
(function () {
  document.querySelectorAll("form[data-presence-form]").forEach(function (form) {
    var status = form.querySelector("[name=status]"), note = form.querySelector("[name=note]"), btn = form.querySelector("button[type=submit]");
    if (!status || !note || !btn) return;
    var s0 = status.value, n0 = (note.value || "").trim();
    function sync() { btn.disabled = status.value === s0 && (note.value || "").trim() === n0; }
    status.addEventListener("change", function () { if (status.value !== s0 && (note.value || "").trim() === n0) note.value = ""; else if (status.value === s0) note.value = n0; sync(); });
    note.addEventListener("input", sync);
    sync();
  });
})();


/* ---- Notification sound: the header bell polls for new notifications; a new one plays a chime, vibrates (phones), shows a pop-up and updates the badge ---- */
(function () {
  var root = document.querySelector("[data-notif-poll]");
  if (!root) return;
  var url = root.getAttribute("data-notif-poll"), lastId = null, baseTitle = document.title, ctx = null, busy = false;
  function store(k, v) { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { return null; } }
  function soundOn() { return store("e2eNotifSound") !== "off"; }
  function paintToggle() {
    var b = root.querySelector(".notif-sound-toggle i"); if (b) b.className = "bi " + (soundOn() ? "bi-volume-up" : "bi-volume-mute");
  }
  paintToggle();
  var tg = root.querySelector(".notif-sound-toggle");
  if (tg) tg.addEventListener("click", function (e) {
    e.stopPropagation(); store("e2eNotifSound", soundOn() ? "off" : "on"); paintToggle(); if (soundOn()) chime(true);
  });
  // Browsers only allow sound after the person has touched the page once; unlock on the first tap / key press.
  function unlock() {
    try { ctx = ctx || new (window.AudioContext || window.webkitAudioContext)(); if (ctx.state === "suspended") ctx.resume(); } catch (e) { ctx = null; }
  }
  ["pointerdown", "keydown", "touchstart"].forEach(function (ev) { document.addEventListener(ev, unlock, { once: false, passive: true }); });
  function tone(freq, start, dur, vol) {
    var o = ctx.createOscillator(), g = ctx.createGain();
    o.type = "sine"; o.frequency.value = freq; o.connect(g); g.connect(ctx.destination);
    var t = ctx.currentTime + start;
    g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(vol, t + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    o.start(t); o.stop(t + dur + 0.05);
  }
  var pending = false;
  function chime(force) {
    if (!force && !soundOn()) return;
    unlock();
    if (!ctx || ctx.state !== "running") { pending = true; return; }   // browser still blocks sound: play it on the very next tap / key press
    pending = false;
    tone(880, 0, 0.35, 0.35); tone(1318.5, 0.16, 0.5, 0.3);   // soft two-note "ding-ding", like a phone app
  }
  ["pointerdown", "keydown", "touchstart"].forEach(function (ev) {
    document.addEventListener(ev, function () { if (pending) setTimeout(function () { chime(); }, 60); }, { passive: true });
  });
  window.e2eTestChime = function () { chime(true); return ctx ? ctx.state : "no-audio"; };
  function setBadge(n) {
    var btn = root.querySelector(".bell-btn"), dot = btn.querySelector(".bell-dot");
    if (!n) { if (dot) dot.remove(); document.title = baseTitle; return; }
    if (!dot) { dot = document.createElement("span"); dot.className = "bell-dot"; btn.appendChild(dot); }
    dot.textContent = n > 9 ? "9+" : n;
    if (document.hidden) document.title = "(" + n + ") " + baseTitle;
  }
  function esc(t) { var d = document.createElement("div"); d.textContent = t || ""; return d.innerHTML; }
  function popup(it) {
    var host = document.getElementById("e2eNotifStack");
    if (!host) { host = document.createElement("div"); host.id = "e2eNotifStack"; document.body.appendChild(host); }
    var a = document.createElement("a"); a.className = "e2e-notif-pop"; a.href = it.url;
    a.innerHTML = '<i class="bi bi-bell-fill"></i><div><b>' + esc(it.title) + '</b><span>' + esc(it.message) + '</span></div>';
    host.appendChild(a);
    setTimeout(function () { a.classList.add("show"); }, 20);
    setTimeout(function () { a.classList.remove("show"); setTimeout(function () { a.remove(); }, 400); }, 7000);
    var menu = root.querySelector(".notif-menu"), first = menu && menu.querySelector(".notif-item");
    if (menu) {
      var item = document.createElement("a"); item.className = "dropdown-item notif-item"; item.href = it.url;
      item.innerHTML = '<div class="fw-semibold small">' + esc(it.title) + '</div><div class="small text-muted text-wrap">' + esc(it.message) + '</div><div class="text-muted" style="font-size:.68rem">just now</div>';
      var empty = menu.querySelector(".px-3.py-3"); if (empty) empty.remove();
      var head = menu.firstElementChild; head.insertAdjacentElement("afterend", item);
    }
  }
  function poll() {
    if (busy) return; busy = true;
    fetch(url + (lastId === null ? "" : "?after=" + lastId), { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        busy = false; if (!d) return;
        if (lastId !== null && d.items && d.items.length) {
          d.items.forEach(popup); chime();
          if (navigator.vibrate) { try { navigator.vibrate([120, 60, 120]); } catch (e) { /* ignore */ } }
        }
        lastId = d.latest; setBadge(d.unread);
      }).catch(function () { busy = false; });
  }
  // ---- Push alerts: sound + notification on this phone / computer even when the site or app is closed ----
  (function () {
    var btn = root.querySelector(".notif-push-btn");
    if (!btn) return;
    var label = btn.querySelector("span"), keyB64 = "", reg = null;
    function csrf() { var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/); return m ? decodeURIComponent(m[1]) : ""; }
    function key(b64) { var p = "=".repeat((4 - b64.length % 4) % 4), raw = atob((b64 + p).replace(/-/g, "+").replace(/_/g, "/")), a = new Uint8Array(raw.length); for (var i = 0; i < raw.length; i++) a[i] = raw.charCodeAt(i); return a; }
    function post(path, body) { return fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() }, body: JSON.stringify(body) }); }
    function say(text) { btn.classList.remove("d-none"); label.textContent = text; }
    function paint(on) {
      say(on ? "Alerts on for this device (turn off)" : (Notification.permission === "denied" ? "Alerts blocked - allow notifications for this site in browser settings" : "Enable alerts on this device"));
      btn.dataset.on = on ? "1" : "";
    }
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      say("Alerts not supported in this browser" + (window.isSecureContext ? "" : " (needs https)")); return;
    }
    fetch(url.replace("notifications/poll/", "push/key/"), { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (d) {
      if (!d.enabled) { say("Alerts are not set up on the server yet (VAPID keys missing)"); return; }
      keyB64 = d.key; paint(false);   // button is visible straight away
      return navigator.serviceWorker.register("/sw.js", { scope: "/" }).then(function (r) { reg = r; return navigator.serviceWorker.ready; })
        .then(function () { return reg.pushManager.getSubscription(); }).then(function (sub) { paint(!!sub && Notification.permission === "granted"); });
    }).catch(function (e) { say("Alerts unavailable: " + ((e && e.message) || e)); });
    btn.addEventListener("click", function () {
      if (!reg) { say("Alerts are still starting - try again in a few seconds"); return; }
      reg.pushManager.getSubscription().then(function (sub) {
        if (sub && btn.dataset.on) { return post("/push/unsubscribe/", { endpoint: sub.endpoint }).then(function () { return sub.unsubscribe(); }).then(function () { paint(false); }); }
        return Notification.requestPermission().then(function (perm) {
          if (perm !== "granted") { paint(false); return; }
          return reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key(keyB64) }).then(function (s) { return post("/push/subscribe/", s.toJSON()); })
            .then(function () { paint(true); reg.showNotification("Alerts are on", { body: "You will now get Errors2Experts ERP notifications on this device, even when the site is closed.", icon: "/static/pwa/icon-192.png" }); });
        });
      }).catch(function (e) { say("Could not turn on alerts: " + ((e && e.message) || e)); });
    });
  })();

  poll();
  setInterval(function () { if (!document.hidden) poll(); }, 8000);
  setInterval(function () { if (document.hidden) poll(); }, 45000);   // slower in a background tab (browsers throttle it anyway)
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { document.title = baseTitle; poll(); } });
  window.addEventListener("focus", poll);
})();

/* ---- "Select all" for multi-checkbox fields (e.g. platforms): the box follows the individual ticks, and ticking it ticks / clears them all ---- */
(function () {
  document.querySelectorAll("[data-multi-check]").forEach(function (box) {
    var all = box.querySelector("[data-select-all]");
    var items = Array.prototype.slice.call(box.querySelectorAll("input[type=checkbox]")).filter(function (c) { return c !== all; });
    if (!all || !items.length) return;
    function sync() {
      var n = items.filter(function (c) { return c.checked; }).length;
      all.checked = n === items.length; all.indeterminate = n > 0 && n < items.length;
    }
    all.addEventListener("change", function () { items.forEach(function (c) { c.checked = all.checked; }); all.indeterminate = false; });
    items.forEach(function (c) { c.addEventListener("change", sync); });
    sync();
  });
})();


/* ---- form helpers: date/time pickers open on a click anywhere in the field, a password eye that always works, and "save only when something changed" ---- */
(function () {
  "use strict";
  var PICKER = "input[type=date],input[type=time],input[type=datetime-local],input[type=month],input[type=week]";

  // 1. Date / time pickers: open the native picker when the field is clicked, not only the little icon.
  document.addEventListener("click", function (e) {
    var el = e.target.closest ? e.target.closest(PICKER) : null;
    if (!el || el.disabled || el.readOnly || typeof el.showPicker !== "function") return;
    try { el.showPicker(); } catch (err) { /* already open, or the browser refuses outside a user gesture */ }
  });

  // 2. Password fields get their own eye button (the browser's built-in one only shows while the field is focused).
  function addEye(input) {
    if (input.dataset.eye || input.closest(".pw-wrap")) return;
    input.dataset.eye = "1";
    var wrap = document.createElement("span");
    wrap.className = "pw-wrap";
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    var b = document.createElement("button");
    b.type = "button"; b.className = "pw-eye"; b.tabIndex = 0;
    b.setAttribute("aria-label", "Show password"); b.setAttribute("aria-pressed", "false");
    b.innerHTML = '<i class="bi bi-eye"></i>';
    b.addEventListener("mousedown", function (e) { e.preventDefault(); });  // keep focus where it is
    b.addEventListener("click", function () {
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      b.setAttribute("aria-label", show ? "Hide password" : "Show password");
      b.setAttribute("aria-pressed", show ? "true" : "false");
      b.firstChild.className = "bi " + (show ? "bi-eye-slash" : "bi-eye");
    });
    wrap.appendChild(b);
  }
  function eyes(root) { (root || document).querySelectorAll("input[type=password]").forEach(addEye); }
  document.addEventListener("DOMContentLoaded", function () { eyes(); });

  // 3. Edit forms: the save button stays disabled until a value really differs from what was loaded.
  function snap(form) {
    var parts = [];
    form.querySelectorAll("input,select,textarea").forEach(function (f) {
      if (!f.name || f.disabled || f.type === "submit" || f.type === "button" || f.name === "csrfmiddlewaretoken" || f.name === "next") return;
      if (f.type === "file") { parts.push(f.name + "=" + (f.files && f.files.length ? "FILE:" + Array.prototype.map.call(f.files, function (x) { return x.name + x.size; }).join("|") : "")); return; }
      if (f.type === "checkbox" || f.type === "radio") { parts.push(f.name + "[" + f.value + "]=" + f.checked); return; }
      if (f.tagName === "SELECT" && f.multiple) { parts.push(f.name + "=" + Array.prototype.filter.call(f.options, function (o) { return o.selected; }).map(function (o) { return o.value; }).join(",")); return; }
      parts.push(f.name + "=" + f.value);
    });
    return parts.join("\u0001");
  }
  function guard(form) {
    if (form.dataset.dirtyReady) return;
    var buttons = Array.prototype.filter.call(form.querySelectorAll("button[type=submit],button:not([type]),input[type=submit]"), function (b) { return !b.name && !b.hasAttribute("data-keep-enabled"); });
    if (!buttons.length) return;
    form.dataset.dirtyReady = "1";
    var base = snap(form);
    function refresh() {
      var dirty = snap(form) !== base;
      buttons.forEach(function (b) { b.disabled = !dirty; b.title = dirty ? "" : "Change something to enable saving"; });
    }
    form.addEventListener("input", refresh); form.addEventListener("change", refresh);
    setInterval(refresh, 500);  // also catches values a script filled in without firing an event
    refresh();
    window.addEventListener("pageshow", function () { setTimeout(function () { base = snap(form); refresh(); }, 50); });
  }
  window.addEventListener("load", function () {
    var editPage = /\/(edit|update)\/?$/.test(location.pathname);
    setTimeout(function () {
      document.querySelectorAll("form[data-dirty-only]").forEach(guard);
      if (editPage) document.querySelectorAll("main form[method=post], .content form[method=post]").forEach(function (f) {
        var a = f.getAttribute("action");
        if (!a || a === location.pathname) guard(f);  // pages whose own template draws the form
      });
    }, 250);  // let page scripts finish filling dependent fields first
  });
})();


/* ---- WFO: while checked in at the office, keep reading the position; two readings in a row outside the radius end the day (the server decides) ---- */
(function () {
  var w = document.querySelector("[data-geo-watch]");
  if (!w || !navigator.geolocation) return;
  var url = w.getAttribute("data-geo-watch"), strikes = 0, busy = false;
  var isMobile = (navigator.userAgentData && navigator.userAgentData.mobile) || /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent);  // only a phone has a real GPS
  if (!isMobile) return;
  function csrf() { var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/); return m ? decodeURIComponent(m[1]) : ""; }
  function ping() {
    if (busy) return; busy = true;
    navigator.geolocation.getCurrentPosition(function (p) {
      var body = new URLSearchParams({ lat: p.coords.latitude, lng: p.coords.longitude, acc: p.coords.accuracy, strikes: strikes + 1, mobile: isMobile ? "1" : "0" });
      fetch(url, { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf(), "Content-Type": "application/x-www-form-urlencoded" }, body: body })
        .then(function (r) { return r.json(); })
        .then(function (j) {
          busy = false;
          if (j.result === "OUT") { location.reload(); return; }
          strikes = j.result === "OUTSIDE" ? strikes + 1 : 0;
        }).catch(function () { busy = false; });
    }, function () { busy = false; }, { enableHighAccuracy: true, timeout: 20000, maximumAge: 20000 });
  }
  setInterval(ping, 60000);
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") ping(); });
  setTimeout(ping, 5000);
})();

/* New user form: choosing Employee / Intern fills the (locked) Employee ID straight away. */
(function () {
  var sel = document.getElementById("id_staff_type"), box = document.getElementById("id_employee_code");
  if (!sel || !box || !sel.dataset.codeUrl) return;
  function load() {
    fetch(sel.dataset.codeUrl + "?type=" + encodeURIComponent(sel.value), { credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (d) { if (d && d.code) box.value = d.code; })
      .catch(function () {});
  }
  sel.addEventListener("change", load);
  load();
})();

/* New user form: the internship start / end dates only show (and are required) when "Intern" is chosen. */
(function () {
  var sel = document.getElementById("id_staff_type");
  var fields = document.querySelectorAll("[data-intern-only]");
  if (!sel || !fields.length) return;
  function sync() {
    var on = sel.value === "INTERN";
    fields.forEach(function (el) {
      var col = el.closest("[class*='col-']") || el.parentElement;
      col.style.display = on ? "" : "none";
      el.required = on;
      if (!on) el.value = "";
    });
  }
  sel.addEventListener("change", sync);
  sync();
})();