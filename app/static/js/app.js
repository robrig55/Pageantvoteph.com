// Small behaviours on top of htmx. Everything initialises through htmx.onLoad, so it also
// runs on content htmx swaps in (boosted navigation, in-place votes, filtered lists).
(function () {
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const once = (el, key) => (el.dataset[key] ? false : (el.dataset[key] = "1"));

  // <video data-lazy-autoplay preload="none">: start only when scrolled near, so it doesn't load with the page
  const lazyVideoIO = "IntersectionObserver" in window && new IntersectionObserver((entries) => {
    entries.forEach((e) => { if (e.isIntersecting) { lazyVideoIO.unobserve(e.target); playVideo(e.target); } });
  }, { rootMargin: "200px" });
  function playVideo(v) { v.preload = "auto"; v.autoplay = true; const p = v.play(); if (p && p.catch) p.catch(() => {}); }

  // ---- Boost window: country / currency picker, as on vantle.com ----
  // <div data-cur-picker data-base="USD" data-input="#cur-boost-modal" data-flags=".." data-data="..currency-data.js">
  // Picking a country re-prices every package ([data-price]) in that country's currency at the highest
  // rate of the snapshot, rounded up; then the payment methods are re-quoted by the server (PayPal
  // charges in that currency, the others show an estimate). Rates: window.PV_CURRENCY, loaded on demand.
  let curData = null;
  function loadCurrencyData(src) {
    if (window.PV_CURRENCY) return Promise.resolve(window.PV_CURRENCY);
    if (!curData) curData = new Promise((ok, fail) => {
      const s = document.createElement("script");
      s.src = src; s.onload = () => (window.PV_CURRENCY ? ok(window.PV_CURRENCY) : fail());
      s.onerror = () => { curData = null; fail(); };
      document.head.appendChild(s);
    });
    return curData;
  }
  const curDecimals = (cur) => {
    try { return new Intl.NumberFormat("en", { style: "currency", currency: cur }).resolvedOptions().maximumFractionDigits; }
    catch (e) { return 2; }
  };
  const escHtml = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const geoCache = {};   // /api/geo/*.json promises, shared by every location box on the page

  function currencyPicker(wrap, DATA) {
    const form = wrap.closest("form"), base = wrap.dataset.base, input = form.querySelector(wrap.dataset.input);
    if (!DATA.rates[base] || !input) return;
    const flag = (code) => `<img class="cur-flag" alt="" src="${wrap.dataset.flags}${code.toLowerCase()}.svg">`;
    const fmt = (v, cur) => { const d = curDecimals(cur); return v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }); };
    const convert = (amount, cur) => {
      if (cur === base) return amount;
      const to = DATA.rates[cur], from = DATA.rates[base];
      if (!to || !from) return null;
      const f = Math.pow(10, curDecimals(cur));
      return Math.ceil(amount * (to.max / from.min) * f - 1e-7) / f;   // same rule as app/services/fx.py
    };
    const countries = DATA.countries.filter((c) => DATA.rates[c.cur]);
    const defCode = DATA.defaults[base];
    const def = countries.find((c) => c.c === defCode) || (DATA.extra && DATA.extra[defCode] && { c: defCode, n: DATA.extra[defCode], cur: base }) ||
      countries.find((c) => c.cur === base) || { c: "", n: base, cur: base };
    const note = form.querySelector("[data-cur-note]");

    wrap.innerHTML =
      '<button type="button" class="cur-btn" aria-haspopup="listbox" aria-expanded="false"></button>' +
      '<div class="cur-panel" hidden>' +
      '<input type="text" class="cur-search" placeholder="Search country or currency" aria-label="Search country or currency" autocomplete="off">' +
      '<ul class="cur-list" role="listbox"></ul>' +
      `<div class="cur-asof">Rates as of ${escHtml(DATA.asOfLabel)}</div></div>`;
    const btn = wrap.querySelector(".cur-btn"), panel = wrap.querySelector(".cur-panel");
    const search = wrap.querySelector(".cur-search"), list = wrap.querySelector(".cur-list");
    let current = def, active = -1, shown = [];

    function paintButton() {
      const label = `Currency: ${current.n} (${current.cur})`;
      btn.setAttribute("aria-label", label); btn.title = label;
      btn.innerHTML = (current.c ? flag(current.c) : "") + `<span class="cur-code">${current.cur}</span>` +
        '<svg class="cur-caret" viewBox="0 0 12 8" aria-hidden="true"><path d="M1 1l5 5 5-5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    }
    function reprice() {
      $$("[data-price]", form).forEach((s) => {
        const v = convert(parseFloat(s.dataset.price), current.cur);
        if (v == null) return;
        s.querySelector("[data-cur]").textContent = current.cur;
        s.querySelector("[data-amt]").textContent = fmt(v, current.cur);
      });
      input.value = current.cur === base ? "" : current.cur;
      if (note) {
        note.hidden = current.cur === base;
        note.textContent = `Prices in ${current.cur} are converted from ${base} at rates as of ${DATA.asOfLabel}. ` +
          "PayPal and Tazapay charge in your currency when they can; other methods may charge in another currency.";
      }
    }
    function requote() {  // re-render the payment methods for the selected package in the new currency
      const pkg = form.querySelector("input[name=package]:checked");
      if (pkg && window.htmx) htmx.trigger(pkg, "change");
    }
    function renderList() {
      const q = search.value.trim().toLowerCase();
      shown = countries.filter((c) => !q || c.n.toLowerCase().includes(q) || c.cur.toLowerCase().includes(q) || c.c.toLowerCase() === q);
      if (q) {  // names/currencies that START with the text come first ("zam" -> Zambia before Mozambique)
        const rank = (c) => {
          const n = c.n.toLowerCase();
          return n.startsWith(q) ? 0 : c.cur.toLowerCase().startsWith(q) || c.c.toLowerCase() === q ? 1 : n.includes(" " + q) ? 2 : 3;
        };
        shown = shown.map((c, i) => [rank(c), i, c]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map((x) => x[2]);
      }
      list.innerHTML = shown.length ? shown.map((c, i) => {
        const sel = c.c === current.c && c.cur === current.cur;
        return `<li role="option" data-i="${i}" aria-selected="${sel}" class="cur-opt${sel ? " is-selected" : ""}${i === active ? " is-active" : ""}">` +
          `${flag(c.c)}<span class="cur-name">${escHtml(c.n)}</span><span class="cur-code">${c.cur}</span></li>`;
      }).join("") : '<li class="cur-empty">No matching country</li>';
    }
    const open = () => {
      panel.hidden = false; btn.setAttribute("aria-expanded", "true");
      search.value = ""; active = -1; renderList();
      list.querySelector(".is-selected")?.scrollIntoView({ block: "nearest" });
      search.focus();
    };
    const close = () => { panel.hidden = true; btn.setAttribute("aria-expanded", "false"); };
    const choose = (c) => {
      const changed = c.cur !== current.cur;
      current = c; paintButton(); reprice(); close(); btn.focus();
      if (changed) requote();
    };

    btn.addEventListener("click", () => (panel.hidden ? open() : close()));
    search.addEventListener("input", () => { active = shown.length ? 0 : -1; renderList(); });
    search.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        active = Math.max(0, Math.min(shown.length - 1, active + (e.key === "ArrowDown" ? 1 : -1)));
        renderList();
        list.querySelector(".is-active")?.scrollIntoView({ block: "nearest" });
      } else if (e.key === "Enter") {
        e.preventDefault(); if (shown[active]) choose(shown[active]);
      } else if (e.key === "Escape") {
        e.preventDefault(); e.stopPropagation(); close(); btn.focus();   // closes the list, not the dialog
      }
    });
    list.addEventListener("click", (e) => { const li = e.target.closest(".cur-opt"); if (li) choose(shown[+li.dataset.i]); });
    document.addEventListener("click", (e) => { if (!panel.hidden && !wrap.contains(e.target)) close(); });
    wrap.closest("dialog")?.addEventListener("cancel", (e) => { if (!panel.hidden) { e.preventDefault(); close(); btn.focus(); } });

    paintButton();
    reprice();
  }

  function init(root) {
    // "Thank you for voting / like our Facebook page" pop-up: the vote panel carries [data-fb-thanks] right after a
    // vote is counted (full page load or the htmx swap after voting). Facebook's box loads only then.
    $$("[data-fb-thanks]", root).forEach((m) => {
      if (!once(m, "fbThanksShown")) return;   // not "fbThanks": that is the data-fb-thanks attribute itself
      const dlg = document.querySelector(m.dataset.fbThanks);
      if (!dlg || !dlg.showModal || dlg.open) return;
      const frame = dlg.querySelector("iframe[data-src]");
      if (frame && !frame.src) frame.src = frame.dataset.src;
      dlg.showModal();
    });

    $$("[data-cur-picker]", root).forEach((wrap) => {
      if (!once(wrap, "curInit")) return;
      loadCurrencyData(wrap.dataset.data).then((d) => currencyPicker(wrap, d), () => {});
    });

    $$("video[data-lazy-autoplay]", root).forEach((v) => {
      if (!once(v, "lazyInit")) return;
      lazyVideoIO ? lazyVideoIO.observe(v) : playVideo(v);
    });

    // countdowns: <div data-countdown="123" data-reload>
    $$("[data-countdown]", root).forEach((el) => {
      if (!once(el, "cdInit")) return;
      const end = Date.now() + Number(el.dataset.countdown) * 1000;
      const parts = ["d", "h", "m", "s"].map((k) => el.querySelector(`[data-${k}]`));
      const tick = () => {
        if (!el.isConnected) return clearInterval(t);
        const s = Math.max(0, Math.round((end - Date.now()) / 1000));
        const v = [Math.floor(s / 86400), Math.floor((s % 86400) / 3600), Math.floor((s % 3600) / 60), s % 60];
        parts.forEach((p, i) => p && (p.textContent = String(v[i]).padStart(2, "0")));
        if (s <= 0) { clearInterval(t); if (el.hasAttribute("data-reload")) setTimeout(() => location.reload(), 1500); }
      };
      tick();
      const t = setInterval(tick, 1000);
    });

    // live clocks: <div data-clock="Asia/Manila" [data-clock-pad]> containing any of
    //   [data-clock-hm] [data-clock-s] [data-clock-ap]                      digital parts (data-clock-pad → "07:29")
    //   [data-clock-date]  or  [data-clock-weekday] + [data-clock-rest]      "Tuesday, December 1, 2026"
    //   [data-hand=h|m|s]                                                   analog SVG hands (rotated about 100,100)
    //   [data-clock-local-time] [data-clock-local-diff]                     the visitor's own time + offset
    //   [data-local-ts=<epoch ms>] (hidden)                                 "Your time: …" when the zones differ
    $$("[data-clock]", root).forEach((el) => {
      if (!once(el, "clkInit")) return;
      const tz = el.dataset.clock;
      const pad = "clockPad" in el.dataset;
      const q = (s) => el.querySelector(s);
      const fmt = new Intl.DateTimeFormat("en-US", { timeZone: tz, hour12: true, year: "numeric", month: "numeric", day: "numeric",
                                                     hour: "numeric", minute: "2-digit", second: "2-digit" });
      const day = new Intl.DateTimeFormat("en-US", { timeZone: tz, weekday: "long", month: "long", day: "numeric", year: "numeric" });
      const wkday = new Intl.DateTimeFormat("en-US", { timeZone: tz, weekday: "long" });
      const rest = new Intl.DateTimeFormat("en-US", { timeZone: tz, month: "long", day: "numeric", year: "numeric" });
      const mine = new Intl.DateTimeFormat("en-US", { weekday: "short", hour: "numeric", minute: "2-digit" });
      const mineFull = new Intl.DateTimeFormat("en-US", { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
      const hands = { h: q('[data-hand="h"]'), m: q('[data-hand="m"]'), s: q('[data-hand="s"]') };
      const local = q("[data-clock-local-time]");
      const stamps = $$("[data-local-ts]", el);
      const set = (sel, v) => { const n = q(sel); if (n && n.textContent !== v) n.textContent = v; };
      const rot = (n, deg) => n && n.setAttribute("transform", `rotate(${deg} 100 100)`);
      const tick = () => {
        if (!el.isConnected) return clearInterval(t);
        const now = new Date();
        const p = Object.fromEntries(fmt.formatToParts(now).map((x) => [x.type, x.value]));
        const h12 = Number(p.hour), m = Number(p.minute), s = Number(p.second);
        set("[data-clock-hm]", `${pad ? String(h12).padStart(2, "0") : h12}:${p.minute}`);
        set("[data-clock-s]", p.second);
        set("[data-clock-ap]", p.dayPeriod || "");
        set("[data-clock-date]", day.format(now));
        set("[data-clock-weekday]", wkday.format(now));
        set("[data-clock-rest]", `, ${rest.format(now)}`);
        rot(hands.h, (h12 % 12) * 30 + m * 0.5);
        rot(hands.m, m * 6 + s * 0.1);
        rot(hands.s, s * 6);
        if (local) {
          const h24 = (h12 % 12) + (/PM/i.test(p.dayPeriod) ? 12 : 0);
          const zoneMin = Math.round((Date.UTC(+p.year, +p.month - 1, +p.day, h24, m, s) - now.getTime()) / 60000);
          const diff = -now.getTimezoneOffset() - zoneMin;   // minutes the visitor is ahead of the clock's zone
          const abs = Math.abs(diff), hh = Math.floor(abs / 60), mm = abs % 60;
          const span = (hh ? `${hh}h` : "") + (mm ? ` ${mm}m` : "");
          set("[data-clock-local-time]", mine.format(now).replace(",", ""));
          set("[data-clock-local-diff]", diff ? `This clock is ${span.trim()} ${diff > 0 ? "behind" : "ahead of"} you` : "Same time zone as you");
          stamps.forEach((n) => {
            n.hidden = !diff;
            const v = `Your time: ${mineFull.format(new Date(Number(n.dataset.localTs)))}`;
            if (diff && n.textContent !== v) n.textContent = v;
          });
        }
      };
      tick();
      const t = setInterval(tick, 1000);
    });

    // count-up numbers: <b data-count="1234">
    $$("[data-count]", root).forEach((el) => {
      if (!once(el, "cntInit")) return;
      const target = Number(el.dataset.count) || 0;
      const io = new IntersectionObserver((entries) => {
        if (!entries[0].isIntersecting) return;
        io.disconnect();
        const start = performance.now();
        const step = (now) => {
          const p = Math.min(1, (now - start) / 1400);
          el.textContent = Math.round(target * (1 - Math.pow(1 - p, 3))).toLocaleString();
          if (p < 1) requestAnimationFrame(step);
        };
        requestAnimationFrame(step);
      });
      io.observe(el);
    });

    // carousel: <div data-carousel> with children [data-slide]
    $$("[data-carousel]", root).forEach((el) => {
      if (!once(el, "carInit")) return;
      const slides = $$("[data-slide]", el);
      if (slides.length < 2) return;
      let i = 0;
      const t = setInterval(() => {
        if (!el.isConnected) return clearInterval(t);
        slides[i].classList.replace("opacity-100", "opacity-0");
        i = (i + 1) % slides.length;
        slides[i].classList.replace("opacity-0", "opacity-100");
      }, 5500);
    });

    // toasts fade out on their own
    $$("[data-toast]", root).forEach((el) => {
      if (!once(el, "toastInit")) return;
      setTimeout(() => {
        el.style.transition = "opacity .4s";
        el.style.opacity = "0";
        setTimeout(() => el.parentNode && el.parentNode.removeChild(el), 400);
      }, 6000);
    });

    // contestant gallery: thumbnails swap the main photo, and <div data-gallery="5000"> cycles through them
    // every 5 s (paused while the mouse is over the thumbnails or the tab is hidden; a click restarts the timer).
    const showPhoto = (btn, thumbs) => {
      const m = document.getElementById("main-photo");
      thumbs.forEach((b) => ["outline-2", "outline-offset-2", "outline-gold-400"].forEach((c) => b.classList.toggle(c, b === btn)));
      if (!m || m.getAttribute("src") === btn.dataset.photo) return;
      m.style.opacity = "0";
      setTimeout(() => {
        const pre = new Image();
        pre.onload = pre.onerror = () => { m.src = btn.dataset.photo; m.style.opacity = "1"; };
        pre.src = btn.dataset.photo;
      }, 250);
    };
    $$("[data-gallery]", root).forEach((g) => {
      if (!once(g, "galInit")) return;
      const thumbs = $$("[data-photo]", g);
      if (thumbs.length < 2) return;
      const m = document.getElementById("main-photo");
      const every = +g.dataset.gallery || 5000;
      let i = Math.max(0, thumbs.findIndex((b) => m && m.getAttribute("src") === b.dataset.photo));
      thumbs[i].classList.add("outline-2", "outline-offset-2", "outline-gold-400");
      thumbs.forEach((b) => { new Image().src = b.dataset.photo; }); // preload so swaps are instant
      let paused = false;
      g.addEventListener("mouseenter", () => { paused = true; });
      g.addEventListener("mouseleave", () => { paused = false; });
      const tick = () => {
        if (!g.isConnected) return clearInterval(t);
        if (paused || document.hidden) return;
        i = (i + 1) % thumbs.length;
        showPhoto(thumbs[i], thumbs);
      };
      let t = setInterval(tick, every);
      thumbs.forEach((b, k) => b.addEventListener("click", () => {
        i = k;
        showPhoto(b, thumbs);
        clearInterval(t);
        t = setInterval(tick, every);
      }));
    });
    $$("[data-photo]", root).forEach((el) => {
      if (!once(el, "phInit") || el.closest("[data-gallery]")) return;
      el.addEventListener("click", () => { const m = document.getElementById("main-photo"); if (m) m.src = el.dataset.photo; });
    });

    // country select fills the state select: <select data-country-select="#state">
    $$("[data-country-select]", root).forEach((sel) => {
      if (!once(sel, "ctyInit")) return;
      const target = document.querySelector(sel.dataset.countrySelect);
      const load = async () => {
        if (!target) return;
        const keep = target.dataset.value || target.value;
        const r = await fetch(`/api/regions?country=${encodeURIComponent(sel.value)}`);
        const list = r.ok ? await r.json() : [];
        target.replaceChildren(new Option("", ""), ...list.map((s) => new Option(s, s, false, s === keep)));
      };
      sel.addEventListener("change", () => { if (target) target.dataset.value = ""; load(); });
      if (sel.value) load();
    });

    // Pageant timezone (as on Vantle): a new pageant starts in the organizer's own zone. Typed start/end
    // times stay as wall-clock times in whichever zone is chosen.
    $$("[data-tz-select]", root).forEach((sel) => {
      if (!once(sel, "tzInit")) return;
      if ("tzAuto" in sel.dataset) {
        let mine = "";
        try { mine = Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { /* old browser */ }
        if (mine && [...sel.options].some((o) => o.value === mine)) sel.value = mine;
      }
      const note = sel.form && sel.form.querySelector("[data-tz-note]");
      const paint = () => { if (note) note.textContent = `Times are in ${sel.value.replace(/_/g, " ")}. Visitors see them in their own time zone. Free votes reset at midnight there.`; };
      sel.addEventListener("change", paint);
      paint();
    });

    // Pageant location (as on Vantle): Country / State / City boxes. Type to filter, then pick a
    // suggestion; anything typed is kept, so places missing from the lists still work. A recognised
    // country loads its states, a recognised state its cities. Lists: /api/geo/*.json (dr5hn, ODbL-1.0).
    $$("[data-place]", root).forEach((box) => {
      if (!once(box, "placeInit")) return;
      const cIn = box.querySelector("[name=country]"), sIn = box.querySelector("[name=state]"), tIn = box.querySelector("[name=city]");
      const cList = document.getElementById(cIn.getAttribute("list")), sList = document.getElementById(sIn.getAttribute("list"));
      const tList = document.getElementById(tIn.getAttribute("list"));
      const low = (s) => (s || "").trim().toLowerCase();
      const options = (list, names) => { list.innerHTML = names.map((n) => `<option value="${escHtml(n)}"></option>`).join(""); };
      const geo = (file) => (geoCache[file] ||= fetch(`/api/geo/${file}`).then((r) => { if (!r.ok) throw new Error(); return r.json(); }));
      let countries = [], iso = "", lastIso = "", states = [], stateName = null;
      const findCountry = (text) => { const t = low(text); return countries.find((c) => low(c[1]) === t || low(c[0]) === t) || null; };
      // Cities follow the state when it matches one in the list; otherwise no suggestions.
      const stateChanged = () => {
        const t = low(sIn.value), hit = states.find((s) => low(s[0]) === t) || null;
        if (hit && hit[0] !== sIn.value) sIn.value = hit[0];   // tidy the case of a typed match
        const name = hit ? hit[0] : null;
        if (name === stateName) return;
        stateName = name;
        options(tList, hit ? hit[1] : []);
        tIn.placeholder = hit && !hit[1].length ? "City (type it)" : "City";
      };
      // A recognised country loads its states; a different country clears the state and city.
      const countryChanged = async (keep) => {
        const hit = findCountry(cIn.value), code = hit ? hit[0] : "";
        if (hit && hit[1] !== cIn.value) cIn.value = hit[1];
        if (code === iso) return;
        iso = code; states = []; stateName = null;
        options(sList, []); options(tList, []);
        if (!keep && code && lastIso && code !== lastIso) { sIn.value = ""; tIn.value = ""; }
        if (code) lastIso = code;
        if (!code) return;
        try {
          const list = (await geo(`${code}.json`)).states || [];
          if (iso !== code) return;
          states = list;
          options(sList, list.map((s) => s[0]));
          sIn.placeholder = list.length ? "State / Province" : "State / Province (type it)";
          stateChanged();
        } catch (e) { /* no suggestions; typing still works */ }
      };
      cIn.addEventListener("input", () => countryChanged(false));
      sIn.addEventListener("input", stateChanged);
      geo("countries.json").then((d) => {
        countries = d.countries || [];
        options(cList, countries.map((c) => c[1]));
        countryChanged(true);
      }, () => { /* lists unavailable: the boxes still take typed text */ });
    });
  }

  // Escape closes the "Message us" panel
  document.addEventListener("keydown", (e) => {
    const fab = document.querySelector("[data-contact].is-open");
    if (e.key === "Escape" && fab) { fab.querySelector("[data-contact-toggle]").click(); fab.querySelector("[data-contact-toggle]").focus(); }
  });

  // delegated clicks: dialogs, toggles, dismiss
  document.addEventListener("click", (e) => {
    const fab = document.querySelector("[data-contact]");
    if (fab) {
      const btn = fab.querySelector("[data-contact-toggle]"), panel = fab.querySelector(".contact-panel");
      const setOpen = (on) => { panel.hidden = !on; fab.classList.toggle("is-open", on); btn.setAttribute("aria-expanded", on); };
      if (e.target.closest("[data-contact-toggle]")) { setOpen(panel.hidden); return; }
      if (!panel.hidden && !e.target.closest("[data-contact]")) setOpen(false);
    }
    const open = e.target.closest("[data-open]");
    if (open) { e.preventDefault(); document.querySelector(open.dataset.open)?.showModal(); return; }
    const close = e.target.closest("[data-close]");
    if (close) { e.preventDefault(); close.closest("dialog")?.close(); return; }
    const copy = e.target.closest("[data-copy]");
    if (copy) {
      e.preventDefault();
      const msg = copy.dataset.copyMsg || "Link copied.";
      const done = () => alert(msg);
      if (navigator.clipboard) navigator.clipboard.writeText(copy.dataset.copy).then(done, () => prompt("Copy this link:", copy.dataset.copy));
      else prompt("Copy this link:", copy.dataset.copy);
      return;
    }
    const toggle = e.target.closest("[data-toggle]");
    if (toggle) {
      const el = document.querySelector(toggle.dataset.toggle);
      if (el) { el.classList.toggle("hidden"); if (toggle.dataset.toggleClass) el.classList.toggle(toggle.dataset.toggleClass); }
      return;
    }
    const dismiss = e.target.closest("[data-dismiss]");
    if (dismiss) { const box = dismiss.parentElement; box.parentNode && box.parentNode.removeChild(box); return; }
    if (e.target.tagName === "DIALOG") e.target.close(); // click on the backdrop
  });

  // Boost window: the name + email block is only for Tazapay. Disabled inputs aren't required or submitted.
  function syncTazapay(f) {
    const box = f.querySelector("[data-tazapay-fields]");
    if (!box) return;
    const on = !!f.querySelector("input[name=method][value=tazapay]:checked");
    box.hidden = !on;
    box.querySelectorAll("input").forEach((i) => { i.disabled = !on; i.required = on; });
  }
  // Boost window: with PayPal selected, PayPal's own Smart Buttons (PayPal / Debit or Credit Card) replace
  // "Continue to payment". The server only offers them ([data-paypal-slot]) when the gateway gave it a
  // PayPal client id; if PayPal's script can't load, the plain button comes back (redirect to PayPal).
  const paypalSdk = {};   // currency -> Promise of that currency's SDK (each loads under its own namespace)
  function loadPayPal(clientId, currency) {
    const ns = "paypal_" + currency;
    if (!paypalSdk[currency]) paypalSdk[currency] = new Promise((ok, fail) => {
      const tag = document.createElement("script");
      tag.src = "https://www.paypal.com/sdk/js?" + new URLSearchParams({
        "client-id": clientId, currency, intent: "capture", components: "buttons", "disable-funding": "paylater,venmo" });
      tag.setAttribute("data-namespace", ns);
      tag.onload = () => (window[ns] ? ok(window[ns]) : fail(new Error("PayPal didn't load")));
      tag.onerror = () => { delete paypalSdk[currency]; tag.parentNode && tag.parentNode.removeChild(tag); fail(new Error("PayPal didn't load")); };
      document.head.appendChild(tag);
    });
    return paypalSdk[currency];
  }
  function syncPayPal(f) {
    const slot = f.querySelector("[data-paypal-slot]");
    const submit = f.querySelector("button[type=submit]");
    const on = !!(slot && !slot.dataset.failed && f.querySelector("input[name=method][value=paypal]:checked"));
    if (submit) submit.hidden = on;
    if (!slot) return;
    slot.hidden = !on;
    const dlg = f.closest("dialog");
    if (!on || slot.dataset.rendered || (dlg && !dlg.open)) return;   // draw once, and only once it's visible
    slot.dataset.rendered = "1";
    const box = slot.querySelector("[data-paypal-buttons]"), err = slot.querySelector("[data-paypal-error]");
    const showErr = (msg) => { err.textContent = msg || ""; err.hidden = !msg; };
    let returnUrl = null;
    loadPayPal(slot.dataset.clientId, slot.dataset.currency).then((pp) => {
      if (!slot.isConnected) return;
      return pp.Buttons({
        style: { layout: "vertical", shape: "pill", color: "gold", label: "paypal", height: 48 },
        createOrder: async () => {
          showErr("");
          const r = await fetch("/checkout/paypal-order", { method: "POST", body: new FormData(f), credentials: "same-origin",
                                                             headers: { Accept: "application/json" } });
          const j = await r.json().catch(() => ({}));
          if (!r.ok || !j.order_id) {
            if (j.redirect) location.href = j.redirect;
            throw new Error(j.error || "We couldn't start the payment. Please try again.");
          }
          returnUrl = j.return_url;
          return j.order_id;
        },
        // Approved in PayPal's window: our return page has the gateway confirm and capture it with PayPal.
        onApprove: () => { showErr(""); box.style.opacity = ".4"; location.href = returnUrl; },
        onCancel: () => showErr(""),
        onError: (e) => showErr((e && e.message && !/^[A-Z_]+$/.test(e.message) && e.message.length < 200)
                                ? e.message : "PayPal couldn't start the payment. Please try again or choose another method."),
      }).render(box);
    }).catch(() => {   // script blocked/offline: fall back to the redirect checkout
      slot.dataset.failed = "1";
      syncPayPal(f);
    });
  }
  const syncMethodExtras = (f) => { syncTazapay(f); syncPayPal(f); };
  document.addEventListener("change", (e) => {
    const f = e.target.closest && e.target.closest("form[data-checkout]");
    if (f && e.target.name === "method") syncMethodExtras(f);
  });
  document.addEventListener("htmx:afterSwap", (e) => {  // methods re-rendered: the checked one may have changed
    const t = e.detail && e.detail.target;
    const f = t && t.closest && t.closest("form[data-checkout]");
    if (f) syncMethodExtras(f);
  });
  document.addEventListener("DOMContentLoaded", () => $$("form[data-checkout]").forEach(syncMethodExtras));
  // The window is opened from several places; draw PayPal's buttons once it's actually open.
  document.addEventListener("click", () => setTimeout(() => $$("dialog[open] form[data-checkout]").forEach(syncPayPal)));

  // checkout needs a payment method; buttons with data-busy show progress
  document.addEventListener("submit", (e) => {
    const f = e.target;
    if (f.matches("[data-checkout]") && !f.querySelector("input[name=method]:checked")) {
      e.preventDefault();
      alert("Choose a payment method.");
      return;
    }
    const btn = f.querySelector("[data-busy]");
    if (btn) { btn.disabled = true; btn.textContent = btn.dataset.busy; }
  });

  // ---- "Log in" window (vantle.com options: Gmail, Facebook, LinkedIn/X greyed out, or email) ----
  // Links with data-login open #login-modal instead of going to /login; their ?next= is carried over.
  // "Set Up Voting" links (href=/pageants/new) open it too when logged out, so login lands on the setup form.
  // Capture phase, so it runs before htmx's boosted-link handler.
  const loginErr = (box, msg) => { const e = box && box.querySelector(".pv-login-error"); if (e) { e.textContent = msg || ""; e.hidden = !msg; } };
  document.addEventListener("click", (e) => {
    const t = e.target.closest && e.target.closest('[data-login], a[href="/pageants/new"], .pv-login-btn.is-disabled, .pv-login-btn[data-unavailable]');
    if (!t) return;
    if (t.matches(".is-disabled")) { e.preventDefault(); e.stopPropagation(); return; }
    if (t.hasAttribute("data-unavailable")) { e.preventDefault(); e.stopPropagation(); loginErr(t.closest(".pv-login"), t.dataset.unavailable); return; }
    const dlg = document.getElementById("login-modal");
    if (!dlg || e.metaKey || e.ctrlKey || e.shiftKey) return;   // no window on this page / new tab: plain link
    e.preventDefault(); e.stopPropagation();
    const url = new URL(t.href, location.href);
    const next = url.searchParams.get("next") || (t.hasAttribute("data-login") ? location.pathname : url.pathname);
    const nextInput = dlg.querySelector("input[name=next]");   // absent while email sign-in is greyed out
    if (nextInput) nextInput.value = next;
    $$(".pv-login-btn[data-provider]", dlg).forEach((a) => { a.href = `/auth/${a.dataset.provider}?next=${encodeURIComponent(next)}`; });
    loginErr(dlg, "");
    dlg.showModal();
  }, true);

  // reCAPTCHA Enterprise (invisible). Forms marked data-recaptcha="ACTION" get a fresh token in a hidden
  // "recaptcha_token" field just before they're sent; the server checks it (services/captcha.py).
  // Resolves to "" when reCAPTCHA isn't configured or didn't load (the server decides what that means).
  const recaptchaKey = () => (document.querySelector('meta[name="recaptcha-key"]') || {}).content || "";
  function recaptchaToken(action) {
    const key = recaptchaKey();
    if (!key || !window.grecaptcha || !grecaptcha.enterprise) return Promise.resolve("");
    return new Promise((resolve) => {
      const timer = setTimeout(() => resolve(""), 8000);
      grecaptcha.enterprise.ready(async () => {
        try { resolve(await grecaptcha.enterprise.execute(key, { action })); }
        catch (err) { resolve(""); }
        finally { clearTimeout(timer); }
      });
    });
  }
  function setRecaptchaField(f, token) {
    let input = f.querySelector('input[name="recaptcha_token"]');
    if (!input) { input = document.createElement("input"); input.type = "hidden"; input.name = "recaptcha_token"; f.appendChild(input); }
    input.value = token;
  }
  // Runs in the capture phase, before htmx sees the submit: hold it, fetch the token, then submit again.
  document.addEventListener("submit", async (e) => {
    const f = e.target;
    if (!f.matches || !f.matches("[data-recaptcha]") || f.matches("[data-login-form]") || !recaptchaKey()) return;
    if (f.dataset.recaptchaReady === "1") { delete f.dataset.recaptchaReady; return; }  // token is in, let it go
    e.preventDefault(); e.stopImmediatePropagation();
    if (f.dataset.recaptchaBusy === "1") return;
    f.dataset.recaptchaBusy = "1";
    const submitter = e.submitter;
    try { setRecaptchaField(f, await recaptchaToken(f.dataset.recaptcha)); }
    finally { delete f.dataset.recaptchaBusy; }
    f.dataset.recaptchaReady = "1";
    if (submitter && submitter.form === f) f.requestSubmit(submitter); else f.requestSubmit();
  }, true);

  // "Continue with email": signs in, or creates the account if the email is new (POST /auth/email).
  document.addEventListener("submit", async (e) => {
    const f = e.target;
    if (!f.matches("[data-login-form]")) return;
    e.preventDefault(); e.stopPropagation();
    const box = f.closest(".pv-login"), btn = f.querySelector("button[type=submit]");
    const em = f.elements.email, pw = f.elements.password;
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(em.value.trim())) { em.classList.add("is-invalid"); em.focus(); return loginErr(box, "Please enter a valid email address."); }
    if (!pw.value) { pw.classList.add("is-invalid"); pw.focus(); return loginErr(box, "Please enter your password."); }
    if (btn.classList.contains("is-busy")) return;
    loginErr(box, ""); btn.classList.add("is-busy"); btn.setAttribute("aria-busy", "true");
    try {
      if (f.dataset.recaptcha) setRecaptchaField(f, await recaptchaToken(f.dataset.recaptcha));
      const r = await fetch(f.action, { method: "POST", body: new FormData(f), credentials: "same-origin",
                                        headers: { Accept: "application/json" } });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j.ok) throw new Error(j.error || j.detail || "Something went wrong. Please try again.");
      pw.value = "";
      location.href = j.next || "/";   // full load, so the menu, CSRF token and buttons reflect the new session
    } catch (err) {
      loginErr(box, err.message);
      btn.classList.remove("is-busy"); btn.removeAttribute("aria-busy");
    }
  }, true);
  document.addEventListener("input", (e) => e.target.classList && e.target.classList.remove("is-invalid"));

  // close open dialogs before htmx swaps page content in, but not for swaps inside a dialog
  // (the Boost window re-renders its payment methods when the package or currency changes)
  document.addEventListener("htmx:beforeSwap", (e) => {
    const t = e.detail && e.detail.target;
    if (t && t.closest && t.closest("dialog")) return;
    $$("dialog[open]").forEach((d) => d.close());
  });
  // <dialog data-autoshow> opens once htmx has loaded its content (e.g. the Account tab's vote/premium details)
  document.addEventListener("htmx:afterSwap", (e) => {
    const t = e.detail && e.detail.target;
    if (t && t.matches && t.matches("dialog[data-autoshow]") && !t.open) t.showModal();
  });

  document.addEventListener("DOMContentLoaded", () => {
    if (window.htmx) htmx.onLoad(init); else init(document);
  });
})();
