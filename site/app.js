/* SG Food Hunt website. Reads live/data.json (written by `sgfh site` after every run) and renders
   the lists, the map and the venue drawer. No build step, no framework. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  /* Everything in data.json was read off a web page or written by a model, so none of it is trusted: every
     value printed into HTML goes through esc() (numbers too: one rule, nothing to judge), and a link is
     only used when web() passes it. scripts/site_check.py feeds the page a hostile place to prove both. */
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  // A web address or nothing. The scrapers also hand over "tel:" numbers and bare paths as a "website"
  // (125 of 1,557 on 2027-01-01), and a "javascript:" address would run in this page when pressed.
  const web = (u) => (/^https?:\/\//i.test(u || "") ? u : "");
  const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
  const DAY_LABEL = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };
  const PAGE = 30;
  const DARK = matchMedia("(prefers-color-scheme: dark)");
  const ATTRIB = '<a href="https://www.onemap.gov.sg/" target="_blank" rel="noopener">OneMap</a> &copy; <a href="https://www.sla.gov.sg/" target="_blank" rel="noopener">Singapore Land Authority</a>';

  let D = null; // data.json
  let rankIndex = {}; // venue id -> [{rank, cat, label}]
  const state = { group: null, cat: null, by: "category", view: "list", shown: PAGE, q: "", near: null, picking: false, big: false };
  const NEAR_KEY = "sgfh-near";
  const km = (a, b, c, d) => {
    const r = Math.PI / 180;
    const x = Math.sin((c - a) * r / 2) ** 2 + Math.cos(a * r) * Math.cos(c * r) * Math.sin((d - b) * r / 2) ** 2;
    return 12742 * Math.asin(Math.sqrt(x));
  };
  const fmtKm = (d) => (d < 1 ? `${Math.max(50, Math.round(d * 20) * 50)} m` : `${d.toFixed(1)} km`);
  // Esri World Imagery: free with attribution. Labels come from Esri's reference layer on top.
  const SAT = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}";
  const SAT_LABELS = "https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}";
  const SAT_ATTRIB = 'Imagery &copy; <a href="https://www.esri.com/" target="_blank" rel="noopener">Esri</a>, Maxar, Earthstar Geographics';
  let map, markers = {}, layer, pins, markersKey = "";

  // ------------------------------------------------------------ boot
  fetch("live/data.json", { cache: "no-cache" })
    .then((r) => { if (!r.ok) throw new Error("data.json " + r.status); return r.json(); })
    .then(setup)
    .catch((e) => {
      $("rows").innerHTML = `<li class="empty"><b>The data file is missing</b>Run <code>sgfh site</code> once and reload.</li>`;
      document.body.classList.add("loaded");
      console.error(e);
    });

  function setup(data) {
    D = data;
    for (const [key, c] of Object.entries(D.categories)) {
      for (const r of c.ranked) (rankIndex[r.id] ||= []).push({ rank: r.rank, cat: key, label: c.label });
    }
    for (const list of Object.values(rankIndex)) list.sort((a, b) => a.rank - b.rank);
    // All: every place on the site in one list (built after rankIndex so it never shows as a rank chip).
    // Worth going first, then the best rank in any list, then the number of lists, then the name.
    const everyone = Object.values(D.venues).sort((a, b) =>
      (b.worth - a.worth) ||
      ((rankIndex[a.id]?.[0]?.rank ?? 999) - (rankIndex[b.id]?.[0]?.rank ?? 999)) ||
      ((rankIndex[b.id]?.length ?? 0) - (rankIndex[a.id]?.length ?? 0)) ||
      a.name.localeCompare(b.name));
    // website labels: zi char reads oddly in English, so it is shown in Chinese
    const LABELS = { zichar: "煮炒", zichar_family: "Best 煮炒 for a family meal", new_zichar: "Newly opened 煮炒", hawker_family: "Best hawker stalls" };
    for (const g of D.groups) if (LABELS[g.key]) g.label = LABELS[g.key];
    for (const [k, c] of Object.entries(D.categories)) if (LABELS[k]) c.label = LABELS[k];
    for (const list of Object.values(rankIndex)) for (const r of list) if (LABELS[r.cat]) r.label = LABELS[r.cat];
    D.categories.all = { key: "all", label: "All places", ranked: everyone.map((v, i) => ({ id: v.id, rank: i + 1, score: 0, components: {}, adjustments: {} })) };
    // The sidebar shows either the lists (by: "category") or one entry per cuisine (by: "cuisine"),
    // each in the All order. sgfoodhunt/site.py works out v.cuisines from each place's own words; the
    // cuisine lists are built here (derived) so they never show as a rank chip.
    for (const g of D.groups) g.by = "category";
    for (const c of D.cuisines || []) {
      const ranked = everyone.filter((v) => (v.cuisines || []).includes(c))
        .map((v, i) => ({ id: v.id, rank: i + 1, score: 0, components: {}, adjustments: {} }));
      if (!ranked.length) continue;
      const slug = c.toLowerCase().replace(/[^a-z]+/g, "_");
      D.categories["cuisine_" + slug] = { key: "cuisine_" + slug, label: c, derived: true, ranked };
      D.groups.push({ key: "cuisine-" + slug, label: c, icon: CUISINE_ICONS[c] || "fork-knife", categories: ["cuisine_" + slug], by: "cuisine" });
    }
    D.groups.unshift({ key: "all", label: "All", icon: "squares-four", categories: ["all"] });
    renderFoot();
    renderGroups();
    renderChanges();
    renderPromosView();
    initMap();
    wireFilters();
    wireNear();
    // motion kit: a list/tab/promos change gets the page-change transition; opening or closing a venue drawer does not
    addEventListener("hashchange", (e) => {
      const venue = (u) => (u.split("#")[1] || "").split("/")[2];
      route();
      if (venue(e.oldURL) || venue(e.newURL) || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      // Page change: the new list rises in on its own. document.startViewTransition snapshots the whole
      // page (map included) and was 60% of the freeze on every list switch (302 ms against 121 ms at
      // phone speed, measured 2026-12-27), then played for 0.8 s before the list could be used.
      $(state.view === "promos" ? "promos-view" : "list-view").animate(
        [{ opacity: 0, transform: "translateY(18px)" }, { opacity: 1, transform: "none" }],
        { duration: 260, easing: "cubic-bezier(0.22, 1, 0.36, 1)" });
    });
    route();
    document.body.classList.add("loaded"); // the list column leaves its loading state (styles.css)
    window.SGFH = D; // read by motion.js (totals, freshness)
    document.dispatchEvent(new Event("sgfh:ready"));
  }

  // ------------------------------------------------------------ routing
  function route() {
    const parts = location.hash.replace(/^#/, "").split("/").filter(Boolean);
    if (parts[0] === "promos") { // the map shows what the page lists: here, the places with a deal
      state.view = "promos";
      showView(); renderGroups(); closeDrawer(false);
      renderMarkers(Object.values(D.venues).filter((v) => v.promo));
      return;
    }
    state.view = "list";
    const groups = D.groups;
    const g = groups.find((x) => x.key === parts[0]) || groups[0];
    state.group = g.key;
    if (g.by) state.by = g.by; // a cuisine link opens the sidebar in cuisine mode
    state.cat = g.categories.includes(parts[1]) ? parts[1] : g.categories[0];
    state.shown = PAGE;
    showView();
    renderGroups();
    renderTabs();
    renderList();
    if (parts[2] && D.venues[parts[2]]) openVenue(parts[2], false);
    else closeDrawer(false);
  }
  const setHash = (h) => { if (location.hash !== "#" + h) location.hash = h; else route(); };
  // "all/all": no list has been opened yet (the page was loaded on #promos), so a way back to the list is the All list
  const listHash = () => (state.cat ? `${state.group}/${state.cat}` : "all/all");

  function showView() {
    $("list-view").hidden = state.view !== "list";
    $("promos-view").hidden = state.view !== "promos";
    $("changes").hidden = state.view !== "list" || !($("changes-list").children.length);
    $("promos-link").setAttribute("aria-current", state.view === "promos" ? "page" : "false");
  }

  // ------------------------------------------------------------ footer and the promos count
  function renderFoot() {
    $("promos-link").dataset.count = String(D.promos.count || 0);
    $("foot").innerHTML =
      `<span>Basemap ${ATTRIB}, ${SAT_ATTRIB}</span>` +
      `<span>Blog and review data, not a booking. Check hours before you go.</span>` +
      `<span>Run <code>${esc(D.run_id)}</code></span>`;
  }

  const CUISINE_ICONS = {
    Japanese: "fish", Chinese: "bowl-steam", Korean: "fire", Thai: "pepper", Vietnamese: "bowl-food",
    Indian: "flame", "Malay & Indonesian": "tree-palm", Peranakan: "flower-lotus", "Local & hawker": "storefront",
    Italian: "pizza", French: "bread", Spanish: "sun", Mexican: "avocado",
    "Mediterranean & Middle Eastern": "globe-hemisphere-west", Western: "hamburger", Seafood: "shrimp", Desserts: "cake",
  };
  let groupsBy = null; // the mode the sidebar was last built for
  function renderGroups() {
    // Same mode as last time: only the pressed button changes. Rebuilding the whole sidebar on every
    // list switch re-counted every list and restyled the page (part of the lag on phones, 2026-12-27).
    if (groupsBy === state.by) {
      $("groups").querySelectorAll("button[data-g]").forEach((b) =>
        b.setAttribute("aria-pressed", String(b.dataset.g === state.group && state.view === "list")));
      return;
    }
    groupsBy = state.by;
    const modes = D.groups.some((g) => g.by === "cuisine")
      ? `<li class="by" aria-label="Browse by">` + [["category", "Category"], ["cuisine", "Cuisine"]].map(([m, label]) =>
        `<button type="button" data-by="${m}" aria-pressed="${state.by === m}">${label}</button>`).join("") + `</li>`
      : "";
    $("groups").innerHTML = modes + D.groups.filter((g) => !g.by || g.by === state.by).map((g) => {
      const n = new Set(g.categories.flatMap((c) => D.categories[c].ranked.map((r) => r.id))).size;
      return `<li><button type="button" data-g="${esc(g.key)}" aria-pressed="${g.key === state.group && state.view === "list"}">` +
        `<i class="ph ph-${esc(g.icon)}" aria-hidden="true"></i><span class="t">${esc(g.label)}</span> <span class="n">${n}</span></button></li>`;
    }).join("");
    $("groups").querySelectorAll("button[data-g]").forEach((b) => b.onclick = () => { $("q").value = ""; state.q = ""; setHash(b.dataset.g); });
    $("groups").querySelectorAll("button[data-by]").forEach((b) => b.onclick = () => { state.by = b.dataset.by; renderGroups(); });
  }

  function renderChanges() {
    const items = [];
    for (const e of D.changes.entered) {
      const v = D.venues[e.id];
      items.push({ id: e.id, name: v.name, sub: `#${e.rank} on ${D.categories[e.category]?.label || e.label}` });
    }
    for (const id of D.changes.new_venues) {
      if (items.some((i) => i.id === id)) continue;
      const v = D.venues[id];
      items.push({ id, name: v.name, sub: "New to the lists" });
    }
    $("changes-list").innerHTML = items.slice(0, 12).map((i) =>
      `<li><button type="button" data-v="${esc(i.id)}"><b>${esc(i.name)}</b><small>${esc(i.sub)}</small></button></li>`).join("");
    $("changes-list").querySelectorAll("button").forEach((b) => b.onclick = () => openVenue(b.dataset.v));
  }

  // ------------------------------------------------------------ list
  function renderTabs() {
    const g = D.groups.find((x) => x.key === state.group);
    $("list-title").textContent = state.q ? "Search results" : g.key === "all" ? "All places" : g.label;
    // "Cheap eats (about S$15 a person)": the name, then the bracket as a quieter note. The full label is the tooltip.
    const tabs = g.categories.map((c) => {
      const [, name, note] = cap(shortLabel(c)).match(/^(.*?)(?:\s*\((.*)\))?$/);
      return `<li role="presentation"><button type="button" role="tab" data-c="${esc(c)}" aria-selected="${c === state.cat}" title="${esc(D.categories[c].label)}">` +
        `${esc(name)}${note ? `<small>${esc(note)}</small>` : ""}</button></li>`;
    });
    $("tabs").innerHTML = g.categories.length > 1 && !state.q ? tabs.join("") : ""; // a search covers every list: its tabs would do nothing
    $("tabs").querySelectorAll("button").forEach((b) => b.onclick = () => setHash(`${state.group}/${b.dataset.c}`));
  }

  function filters() {
    return {
      worth: $("f-worth").checked, region: $("f-region").value, price: $("f-price").value,
      halal: $("f-halal").checked, weekend: $("f-weekend").checked, michelin: $("f-michelin").checked, fresh: $("f-new").checked,
    };
  }
  function passes(v, f) {
    if (f.worth && !v.worth) return false;
    if (f.region && v.region !== f.region) return false;
    if (f.price && v.price_level && v.price_level > Number(f.price)) return false;
    if (f.halal && !v.halal) return false;
    if (f.weekend && v.open_weekends === false) return false;
    if (f.michelin && !v.michelin) return false;
    if (f.fresh && !v.new) return false;
    return true;
  }
  function matches(v, q) {
    const hay = [v.name, v.name_zh, ...(v.cuisine || []), ...(v.cuisines || []), v.mrt, v.district, v.region, v.address, ...(v.tags || [])].join(" ").toLowerCase();
    return q.split(/\s+/).every((w) => hay.includes(w));
  }

  // What the list or the search covers, before the filters and Near me.
  function scope() {
    if (!state.q) return D.categories[state.cat].ranked.map((r) => ({ v: D.venues[r.id], rank: { rank: r.rank, cat: state.cat }, scored: r }));
    const q = state.q.toLowerCase();
    return Object.values(D.venues).filter((v) => matches(v, q))
      .map((v) => ({ v, rank: best(v) }))
      .sort((a, b) => (a.rank?.rank ?? 999) - (b.rank?.rank ?? 999));
  }
  // Near me: keep places with coordinates inside the radius, closest first
  function nearSort(items) {
    if (!state.near) return items;
    const rad = Number($("near-radius").value) || Infinity;
    return items.filter((x) => x.v.lat != null && x.v.lng != null)
      .map((x) => ({ ...x, dist: km(state.near.lat, state.near.lng, x.v.lat, x.v.lng) }))
      .filter((x) => x.dist <= rad)
      .sort((a, b) => a.dist - b.dist);
  }

  function renderList() {
    const all = scope(), f = filters();
    const items = nearSort(all.filter((x) => passes(x.v, f)));
    const total = state.q ? Object.keys(D.venues).length : all.length;
    $("list-count").textContent = items.length === total ? `${items.length} places` : `${items.length} of ${total} places`;
    // The chip counts within the list or the search, and stays in view while its filter is on: it was
    // hidden during a search, where the filter went on applying with nothing on screen to say so.
    $("worth-chip").hidden = !all.length && !f.worth;
    $("worth-chip").setAttribute("aria-pressed", String(f.worth));
    $("worth-chip").innerHTML = `<i class="ph ph-check-circle"></i>${all.filter((x) => x.v.worth).length} worth going`;
    $("f-reset").hidden = !Object.values(filters()).some(Boolean); // beside the count, so it is in view on a phone too
    // a menu chip names what it filters ("Region") until a value is chosen, then shows the value and looks selected
    $("filters").querySelectorAll("select").forEach((s) => {
      s.parentElement.classList.toggle("set", !!s.value);
      s.previousElementSibling.textContent = s.value ? s.selectedOptions[0].text : s.dataset.label;
    });
    $("rows").dataset.mode = inOrder() ? "ranked" : "plain"; // a search or Near me re-sorts the list: no rank column
    const page = items.slice(0, state.shown);
    $("rows").innerHTML = page.length ? page.map((x) => rowHtml(x)).join("") :
      `<li class="empty"><b>Nothing matches</b>Loosen a filter or clear the search.</li>`;
    $("rows").querySelectorAll(".row").forEach((b) => {
      b.onclick = () => openVenue(b.dataset.v);
      b.onmouseenter = () => hot(b.dataset.v, true);
      b.onmouseleave = () => hot(b.dataset.v, false);
    });
    $("more").hidden = items.length <= state.shown;
    $("more").textContent = `Show ${Math.min(PAGE, items.length - state.shown)} more`;
    renderMarkers(items.map((x) => x.v));
  }

  /* One row, the same shape in every list: rank | name, one line of facts, two lines of summary, what to
     order | the verdict. Facts are plain text (no icon per fact) and each thing is said once. Everything
     inside the <button> is a <span>: a button may only hold phrasing content. */
  const inOrder = () => !state.q && !state.near; // the list is shown in rank order
  function rowHtml({ v, rank, dist }) {
    const r = rank && inOrder() ? rank.rank : null;
    const cuisine = cuisineOf(v).filter((c) => c !== "Halal").slice(0, 3); // Halal has its own fact below
    const price = v.price_level
      ? "$".repeat(v.price_level) + (v.per_pax ? ` ${v.price_est ? "est." : "about"} S$${Math.round(v.per_pax)}` : "")
      : priceNote(v).length <= 28 ? priceNote(v) : ""; // a whole menu of prices is for the drawer, not a row
    const facts = [
      dist != null ? `<span class="dist">${fmtKm(dist)}</span>` : "",
      cuisine.length ? `<span>${esc(cuisine.join(", "))}</span>` : "",
      price ? `<span>${esc(price)}</span>` : "",
      v.mrt ? `<span>${esc(v.mrt)} MRT</span>` : (v.region ? `<span>${esc(v.region)}</span>` : ""),
      v.michelin && v.michelin !== v.why ? `<span>${esc(v.michelin)}</span>` : "", // the verdict already names the award
      v.halal ? `<span>Halal</span>` : "",
      v.buffet ? `<span>Buffet</span>` : "",
    ].filter(Boolean).join("");
    const flags = (v.new ? `<span class="tag new">New</span>` : "") + (v.promo ? `<span class="tag">Promo</span>` : "");
    return `<li data-p><button type="button" class="row" data-v="${esc(v.id)}" data-rank="${esc(r)}">` +
      `<span class="rank">${esc(r)}</span>` +
      `<span class="text"><span class="head"><span class="name">${esc(v.name)}${v.name_zh ? ` <span class="zh">${esc(v.name_zh)}</span>` : ""}</span>${flags}</span>` +
      (facts ? `<span class="meta">${facts}</span>` : "") +
      (v.summary ? `<span class="summary">${esc(v.summary)}</span>` : "") +
      (v.dishes.length ? `<span class="dishes"><b>Try</b> ${esc(v.dishes.slice(0, 5).join(", "))}</span>` : "") +
      `</span><span class="side">${verdictHtml(v)}</span></button></li>`;
  }
  const best = (v) => (rankIndex[v.id] || [])[0];
  /* verdict() in sgfoodhunt/diff.py gives "#2 on its list" without naming the list. The page names it when
     one of its lists has the place at that rank. It cannot always: the number is a rank on a scraped list,
     and site.py replaces some of those with a hand-picked list (ice cream, izakaya) where the place sits
     lower or not at all. Those keep the words as they came (28 of 100 on 2027-01-01); never print a rank
     from another list under the verdict's name. */
  const RANK_WHY = /^#(\d+) on its list$/, UNPROVEN = "too little proof yet";
  const inList = (b) => `#${b.rank} in ${shortLabel(b.cat).replace(/(:| \().*$/, "")}`;
  const whyList = (v) => { const m = RANK_WHY.exec(v.why); return m && (rankIndex[v.id] || []).find((r) => r.rank === Number(m[1])); };
  const reason = (v) => { const b = whyList(v); return b ? inList(b) : v.why; };
  /* Beside a row: a mark only when there is a verdict to give. Three places in four are "too little proof
     yet", so that is the silent default (the drawer still says it); those rows show where else they rank. */
  function verdictHtml(v) {
    const b = best(v), here = (r) => !!r && inOrder() && r.cat === state.cat; // the row's own number already says it
    const mark = v.worth ? `<span class="verdict good"><i class="ph ph-check-circle"></i>Worth going</span>`
      : v.why === UNPROVEN ? "" : `<span class="verdict skip">Skip</span>`;
    const line = v.why === UNPROVEN ? (b && !here(b) ? inList(b) : "") : here(whyList(v)) ? "" : reason(v);
    return mark + (line ? `<small class="why">${esc(line)}</small>` : "");
  }
  const cuisineOf = (v) => (v.cuisine.length ? v.cuisine : v.cuisines || []);
  const shortLabel = (cat) => D.categories[cat]?.label.replace(/^Best /, "") || cat;
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  // price_text is free text from the blogs: "$$" again (the price level already says it), "Not specified", or a real note
  const priceNote = (v) => { const t = (v.price_text || "").trim(); return /specified/i.test(t) || (v.price_level && /^\$+$/.test(t)) ? "" : t; };

  function wireFilters() {
    $("filters").querySelectorAll("input,select").forEach((el) => el.onchange = () => { state.shown = PAGE; renderList(); });
    $("f-reset").onclick = () => { $("filters").querySelectorAll("input").forEach((i) => i.checked = false); $("filters").querySelectorAll("select").forEach((s) => s.value = ""); state.shown = PAGE; renderList(); };
    $("more").onclick = () => { state.shown += PAGE; renderList(); };
    $("worth-chip").onclick = () => { $("f-worth").checked = !$("f-worth").checked; state.shown = PAGE; renderList(); };
    let t;
    $("q").oninput = () => { clearTimeout(t); t = setTimeout(() => { state.q = $("q").value.trim(); state.shown = PAGE; if (state.view !== "list") return setHash(listHash()); renderTabs(); renderList(); }, 120); }; // typed on the promos page: route() opens the list and draws the results
    $("close").onclick = () => closeDrawer();
    $("scrim").onclick = () => closeDrawer();
    addEventListener("keydown", (e) => { if (e.key !== "Escape") return; if (state.big) expandMap(false); else closeDrawer(); });
  }

  // ------------------------------------------------------------ map
  function initMap() {
    map = L.map("map", { zoomControl: true, attributionControl: true, scrollWheelZoom: true, wheelPxPerZoomLevel: 90 }).setView([1.3521, 103.8198], 11);
    const satellite = L.layerGroup([
      L.tileLayer(SAT, { attribution: SAT_ATTRIB, maxZoom: 19, minZoom: 11 }),
      L.tileLayer(SAT_LABELS, { maxZoom: 19, minZoom: 11 }),
    ]).addTo(map);
    // Even on both sides of the island (103.82 E). A map wider than these bounds (full screen) is centred on
    // them, and the old east edge, 104.502, pushed Singapore to the left of the screen.
    map.setMaxBounds([[1.144, 103.535], [1.494, 104.105]]);
    layer = L.layerGroup().addTo(map);
    // Pins are drawn on one canvas, not one DOM element per place: with 750+ places, DOM pins made every
    // list switch, filter and keystroke rebuild and re-composite hundreds of layers (the lag on phones).
    // tolerance widens the tap target. ponytail: no pop-in or ping animation on canvas pins.
    pins = L.canvas({ padding: 0.5, tolerance: 6 });
    map.on("zoomend", () => { const r = pinR(); for (const m of Object.values(markers)) m.setRadius(r); });
    map.on("click", (e) => {
      if (state.picking) return setNear(e.latlng.lat, e.latlng.lng, "the spot you tapped");
      if (!state.big) expandMap(true);
    });
    L.DomEvent.disableClickPropagation(document.querySelector(".map-tools"));
    $("expand-btn").onclick = () => expandMap(!state.big);
    $("near-btn").onclick = () => nearMe();
    NARROW.addEventListener("change", mapTouch);
    mapTouch();
  }
  // Where the map is a block in the page and fingers do the scrolling (a phone, and a touch tablet below the
  // three-column width) the small map is a preview: a finger dragged across it scrolls the page (it used to
  // pan the map and trap the scroll), and a tap opens it full screen, where it pans and zooms as usual. A
  // mouse at the same width keeps dragging: its wheel scrolls the page.
  const NARROW = matchMedia("(max-width: 899px), (max-width: 1179px) and (pointer: coarse)");
  function mapTouch() {
    const on = state.big || !NARROW.matches;
    for (const h of ["dragging", "touchZoom"]) map[h][on ? "enable" : "disable"]();
  }
  function expandMap(on) {
    state.big = on;
    mapTouch();
    document.querySelector(".map-wrap").classList.toggle("expanded", on);
    document.body.classList.toggle("map-open", on);
    $("expand-btn").setAttribute("aria-pressed", String(on));
    $("expand-btn").setAttribute("aria-label", on ? "Close full-screen map" : "Expand map");
    $("expand-btn").innerHTML = `<i class="ph ph-${on ? "x" : "arrows-out"}" aria-hidden="true"></i>`;
    setTimeout(() => map.invalidateSize(), 60);
  }
  function nearMe() {
    closeDrawer(); // on a wide screen the drawer lies over the list that is about to be re-sorted
    const ask = (why) => {
      state.picking = true;
      map.getContainer().classList.add("picking");
      if (state.view !== "list") setHash(listHash());
      $("near-form").hidden = false;
      $("near-hint").textContent = why;
      if (!state.big) $("near-q").focus();
    };
    if (!navigator.geolocation || !window.isSecureContext) {
      return ask("Browsers only share GPS with https sites, so type where you are or tap the map.");
    }
    $("near-btn").disabled = true;
    navigator.geolocation.getCurrentPosition(
      (p) => { $("near-btn").disabled = false; setNear(p.coords.latitude, p.coords.longitude, "your location"); },
      () => { $("near-btn").disabled = false; ask("Location is off. Type where you are or tap the map."); },
      { enableHighAccuracy: false, timeout: 8000, maximumAge: 300000 });
  }
  function setNear(lat, lng, label, save = true) {
    state.near = { lat, lng, label };
    state.picking = false;
    state.shown = PAGE;
    map.getContainer().classList.remove("picking");
    $("near-form").hidden = true;
    $("near-results").innerHTML = "";
    $("near-bar").hidden = false;
    $("near-label").textContent = `Near ${label}`;
    if (save) { try { localStorage.setItem(NEAR_KEY, JSON.stringify(state.near)); } catch (_) { /* private mode */ } }
    // Pressed on the promos page: open the list, and route() draws it sorted (drawing the hidden list here
    // threw when no list had been opened yet, and put the list's pins on the promos map).
    if (state.view !== "list") setHash(listHash());
    else if (state.cat) renderList(); // no list yet = the saved place restored at start-up: the first route() draws it
  }
  function clearNear() {
    state.near = null;
    state.picking = false;
    map.getContainer().classList.remove("picking");
    $("near-bar").hidden = true;
    $("near-form").hidden = true;
    try { localStorage.removeItem(NEAR_KEY); } catch (_) { /* private mode */ }
    renderList();
  }
  /* "Where are you?" is answered from the page's own places: an MRT station (the middle of the places
     beside it, about half a km out at most), then any place whose name or address has the words (a mall,
     a street, a postal code). OneMap's search did this until it began to refuse calls without a token
     (401 "Unauthorized", seen 2027-01-01), which the page reported as "Nothing found" for every query.
     ponytail: finds only what a listed place has; an exact address needs a OneMap token kept on a server. */
  function findPlace(q) {
    const words = q.toLowerCase().split(/\s+/), has = (s) => words.every((w) => (s || "").toLowerCase().includes(w));
    const geo = Object.values(D.venues).filter((v) => v.lat != null && v.lng != null);
    const mid = (vs, k) => vs.reduce((s, v) => s + v[k], 0) / vs.length;
    const stations = [...new Set(geo.map((v) => v.mrt).filter(has))].sort((a, b) => a.length - b.length) // "Bedok" before "Bedok North"
      .map((m) => { const vs = geo.filter((v) => v.mrt === m); return [`${m} MRT`, mid(vs, "lat"), mid(vs, "lng")]; });
    return [...stations, ...geo.filter((v) => has(v.name) || has(v.address)).map((v) => [v.name, v.lat, v.lng])].slice(0, 5);
  }
  function wireNear() {
    $("near-form").onsubmit = (e) => {
      e.preventDefault();
      const q = $("near-q").value.trim();
      if (!q) return;
      const res = findPlace(q);
      $("near-results").innerHTML = res.length
        ? res.map(([label], i) => `<li><button type="button" data-i="${i}">${esc(label)}</button></li>`).join("")
        : "<li><small>No place on these lists matches. Try an MRT station, or tap the map.</small></li>";
      $("near-results").querySelectorAll("button").forEach((b) => {
        b.onclick = () => { const [label, lat, lng] = res[b.dataset.i]; setNear(lat, lng, label); };
      });
    };
    $("near-cancel").onclick = () => { state.picking = false; map.getContainer().classList.remove("picking"); $("near-form").hidden = true; };
    $("near-change").onclick = () => nearMe();
    $("near-clear").onclick = clearNear;
    $("near-radius").onchange = () => { state.shown = PAGE; renderList(); };
    try {
      const saved = JSON.parse(localStorage.getItem(NEAR_KEY) || "null");
      if (saved && typeof saved.lat === "number") setNear(saved.lat, saved.lng, saved.label, false);
    } catch (_) { /* bad saved value */ }
  }
  /* Pins sit on the same satellite picture in both themes, so their colours are fixed here (no CSS
     lookup, nothing to recolour on a theme switch). Small with a hairline edge, and they grow as the map
     zooms in: at island zoom a list can hold 1,700 pins, and 19 px discs merged into one blob. */
  const PIN = { weight: 1, color: "#14122e", fillOpacity: 1, bubblingMouseEvents: false };
  const PIN_FILL = { worth: "#ff6a3d", dim: "#d7d5e6", hot: "#ffffff" };
  const pinR = () => { const z = map.getZoom(); return z <= 11 ? 3.5 : z === 12 ? 4.5 : z === 13 ? 5.5 : 7; };
  const HOVER = matchMedia("(hover: hover)").matches;
  function renderMarkers(venues) {
    // same places as last time (Show more, a re-render): keep the pins and the map where the user left it
    const key = venues.map((v) => v.id).join() + (state.near ? `|${state.near.lat},${state.near.lng},${$("near-radius").value}` : "");
    if (key === markersKey) return;
    markersKey = key;
    layer.clearLayers(); markers = {};
    const pts = [], radius = pinR();
    // worth-going pins are added last so they are drawn on top of the others
    for (const v of [...venues].sort((a, b) => a.worth - b.worth)) {
      if (v.lat == null || v.lng == null) continue;
      const m = L.circleMarker([v.lat, v.lng], { ...PIN, radius, renderer: pins, fillColor: v.worth ? PIN_FILL.worth : PIN_FILL.dim }).addTo(layer);
      m.worth = v.worth;
      if (HOVER) m.bindTooltip(esc(v.name), { direction: "top", offset: [0, -8] }); // Leaflet puts a string in as HTML
      m.bindPopup(`<b>${esc(v.name)}</b><br>${esc(v.mrt ? v.mrt + " MRT" : v.region || "")}<br><a href="#" data-open="${esc(v.id)}">Details</a>`);
      m.on("popupopen", (e) => { e.popup.getElement().querySelector("[data-open]").onclick = (ev) => { ev.preventDefault(); openVenue(v.id); }; });
      markers[v.id] = m;
      pts.push([v.lat, v.lng]);
    }
    // an empty list (a search with no match) gets no note at all: styles.css hides the empty box
    $("map-note").textContent = pts.length ? `${pts.length} on the map` : state.near ? "Nothing in range" : venues.length ? "No coordinates yet" : "";
    if (state.near) {
      const me = [state.near.lat, state.near.lng];
      L.marker(me, { icon: L.divIcon({ className: "", html: `<div class="pin me"></div>`, iconSize: [18, 18], iconAnchor: [9, 9] }), keyboard: false, title: state.near.label, zIndexOffset: 1000 }).addTo(layer);
      const rad = Number($("near-radius").value);
      if (rad) L.circle(me, { radius: rad * 1000, color: "#2f7de1", weight: 1, fillOpacity: 0.06, interactive: false }).addTo(layer);
      pts.push(me);
    }
    if (pts.length > 1) map.fitBounds(pts, { padding: [24, 24], maxZoom: 15, animate: false });
    else if (pts.length) map.setView(pts[0], 15, { animate: false });
  }
  function hot(id, on) {
    const m = markers[id];
    if (!m) return;
    m.setStyle(on ? { radius: pinR() + 5, weight: 3, color: PIN_FILL.worth, fillColor: PIN_FILL.hot }
      : { radius: pinR(), weight: PIN.weight, color: PIN.color, fillColor: m.worth ? PIN_FILL.worth : PIN_FILL.dim });
    if (on) m.bringToFront();
  }

  // ------------------------------------------------------------ drawer
  function openVenue(id, push = true) {
    const v = D.venues[id];
    if (!v) return;
    if (state.big) expandMap(false);
    if (push) setHash(`${listHash()}/${id}`);
    $("drawer-body").innerHTML = drawerHtml(v);
    $("drawer").setAttribute("open", "");
    $("scrim").classList.add("on");
    $("drawer").scrollTop = 0;
    $("drawer-body").querySelectorAll("[data-copy]").forEach((b) => b.onclick = () => navigator.clipboard?.writeText(b.dataset.copy).then(() => { b.textContent = "Copied"; setTimeout(() => (b.textContent = "Copy"), 1200); }));
    const m = markers[id];
    if (m) m.openPopup();
  }
  function closeDrawer(push = true) {
    if (!$("drawer").hasAttribute("open") && !push) return;
    $("drawer").removeAttribute("open");
    $("scrim").classList.remove("on");
    if (push && location.hash.split("/").length > 2) history.replaceState(null, "", "#" + listHash());
  }

  // A YouTube source the venue already has wins; otherwise a search for the place.
  // ponytail: search link, not an embedded video; embed needs a yt-dlp lookup per venue at site build.
  function ytUrl(v) {
    const src = v.sources.find((s) => /^https?:\/\/[^/]*(youtube\.com\/watch|youtu\.be\/)/i.test(s.url));
    return src ? src.url : `https://www.youtube.com/results?search_query=${encodeURIComponent(v.name + " Singapore")}`;
  }

  /* Reading order: what it is, whether to go, what to do about it (book, directions), then the detail.
     The first button is the primary one: Book a table when the place takes bookings, else Directions. */
  function drawerHtml(v) {
    const ranks = rankIndex[v.id] || [];
    const scored = ranks.find((r) => r.cat === state.cat) || ranks[0];
    const entry = scored && D.categories[scored.cat].ranked.find((r) => r.id === v.id);
    const la = Number(v.lat).toFixed(6), lo = Number(v.lng).toFixed(6); // public OneMap static map, no token
    const img = v.lat != null ? `https://www.onemap.gov.sg/api/staticmap/getStaticImage?layerchosen=${document.documentElement.dataset.theme === "dark" ? "night" : "default"}&latitude=${la}&longitude=${lo}&zoom=16&height=320&width=512&points=[${la},${lo},%22196,58,38%22,%22%22]` : null;
    const gmaps = `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent([v.name, v.address || v.region || "Singapore"].join(" "))}`;
    const book = web(v.booking_url), site = web(v.website), deal = v.promo && web(v.promo.url);
    const acts = [
      book ? [book, "calendar-check", "Book a table"] : null,
      [gmaps, "navigation-arrow", "Directions"],
      site && site !== book ? [site, "globe", "Website"] : null,
      [ytUrl(v), "youtube-logo", "YouTube"],
    ].filter(Boolean);
    const facts = [
      v.address ? `<li class="wide"><i class="ph ph-map-pin"></i><span>${esc(v.address)} <button type="button" class="copy" data-copy="${esc(v.address)}">Copy</button></span></li>` : "",
      v.mrt ? `<li><i class="ph ph-train"></i><span>${esc(v.mrt)} MRT${v.mrt_lines.length ? ` <small>${esc(v.mrt_lines.join(", "))}</small>` : ""}</span></li>` : "",
      v.district ? `<li><i class="ph ph-compass"></i><span>${esc(v.district)}</span></li>` : "",
      cuisineOf(v).length ? `<li><i class="ph ph-fork-knife"></i><span>${esc(cuisineOf(v).join(", "))}</span></li>` : "",
      v.price_level || priceNote(v) ? `<li><i class="ph ph-coins"></i><span>${v.price_level ? "$".repeat(v.price_level) : ""}${v.per_pax ? ` about S$${Math.round(v.per_pax)} a person` : ""}${v.price_est ? " (estimate)" : ""}${priceNote(v) ? ` <small>${esc(priceNote(v))}</small>` : ""}</span></li>` : "",
      v.rating ? `<li><i class="ph ph-star"></i><span>${esc(v.rating)} from ${esc(v.reviews ?? "?")} Google reviews${v.trend ? `, ${esc(v.trend)}` : ""}</span></li>` : "",
      v.phone ? `<li><i class="ph ph-phone"></i><span><a href="tel:${esc(v.phone.replace(/\s/g, ""))}">${esc(v.phone)}</a></span></li>` : "",
      v.hygiene ? `<li><i class="ph ph-shield-check"></i><span>SFA hygiene grade ${esc(v.hygiene)}</span></li>` : "",
      v.best_for && v.best_for !== "not ranked yet" ? `<li class="wide"><i class="ph ph-heart"></i><span>Best for ${esc(v.best_for)}</span></li>` : "",
    ].filter(Boolean).join("");
    const chips = [v.new ? "New" : "", v.michelin, v.buffet ? "Buffet" : "", v.halal ? "Halal" : "", v.kids ? "Kid friendly" : "", v.private_room ? "Private room" : "", v.noise ? `${v.noise} noise` : "", ...(v.tags || [])].filter(Boolean);
    return `<div class="body">` +
      `<h2>${esc(v.name)}${v.name_zh ? `<span class="zh">${esc(v.name_zh)}</span>` : ""}</h2>` +
      `<p class="verdict ${v.worth ? "good" : "bad"}"><i class="ph ${v.worth ? "ph-check-circle" : "ph-minus-circle"}"></i><b>${v.worth ? "Worth going" : "Not worth going yet"}</b><span>${esc(reason(v))}</span></p>` +
      (v.promo ? `<div class="promo-box"><b><i class="ph ph-gift"></i> ${esc(v.promo.deal)}</b>${v.promo.ends ? ` <small>until ${esc(v.promo.ends)}</small>` : ""}${deal ? ` <a href="${esc(deal)}" target="_blank" rel="noopener">source</a>` : ""}</div>` : "") +
      (v.summary ? `<p class="about">${esc(v.summary)}</p>` : "") +
      `<div class="actions">${acts.map(([href, icon, label], i) =>
        `<a${i ? "" : ` class="primary"`} href="${esc(href)}" target="_blank" rel="noopener"><i class="ph ph-${icon}"></i>${label}</a>`).join("")}</div>` +
      (facts ? `<ul class="facts">${facts}</ul>` : "") +
      (img ? `<figure class="street"><img src="${img}" alt="Street map around ${esc(v.name)}" loading="lazy" width="512" height="320"><figcaption>Street map: ${ATTRIB}</figcaption></figure>` : "") +
      (ranks.length ? `<h3>Where it ranks</h3><ul class="ranks">${ranks.map((r) => `<li><b>#${esc(r.rank)}</b>${esc(cap(shortLabel(r.cat)))}</li>`).join("")}</ul>` : "") +
      (v.dishes.length ? `<h3>Popular dishes</h3><div class="chips">${v.dishes.map((d) => `<span>${esc(d)}</span>`).join("")}</div>` : "") +
      (chips.length ? `<h3>Good to know</h3><div class="chips">${chips.map((d) => `<span>${esc(d)}</span>`).join("")}</div>` : "") +
      `<h3>Opening hours</h3>${hoursHtml(v.hours)}` +
      (entry && Object.keys(entry.components).length ? `<h3>Why it ranks #${esc(entry.rank)} on ${esc(shortLabel(scored.cat))}</h3>${scoreHtml(entry)}` : "") +
      (v.sources.length ? `<h3>Where it was recommended</h3><ul class="sources">${v.sources.map((s) => `<li>${web(s.url) ? `<a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.title)}</a>` : esc(s.title)}<small>${esc(s.source)}${s.date ? ` ${esc(String(s.date).slice(0, 7))}` : ""}</small></li>`).join("")}</ul>` : "") +
      `<p class="note">Checked ${esc((D.generated_at || "").slice(0, 10))}. Closed, moved or wrong? <a href="${esc(reportUrl(v))}" target="_blank" rel="noopener">Report it</a></p>` +
      `</div>`;
  }

  /* A report is a prefilled GitHub issue on the app's repo: no server needed, and it reaches the owner. */
  function reportUrl(v) {
    const body = `Venue: ${v.name}\nId: ${v.id}\nAddress: ${v.address || ""}\n\nWhat is wrong (closed, moved, wrong dish or price)?\n`;
    return "https://github.com/gcjk768/sg-food-hunt/issues/new?labels=data&title=" + encodeURIComponent("Report: " + v.name) + "&body=" + encodeURIComponent(body);
  }

  function hoursHtml(h) {
    if (!h || !Object.keys(h).length) return `<p class="note">Not known. Check before you go.</p>`;
    const today = DAYS[(new Date().getDay() + 6) % 7];
    return `<table class="hours">${DAYS.map((d) => {
      const slots = h[d];
      const txt = slots && slots.length ? slots.map((s) => `${s[0]} to ${s[1]}`).join(", ") : "Closed";
      return `<tr class="${d === today ? "today" : ""}"><td>${DAY_LABEL[d]}</td><td>${esc(txt)}</td></tr>`;
    }).join("")}</table>`;
  }
  function scoreHtml(entry) {
    const parts = Object.entries(entry.components).sort((a, b) => b[1] - a[1]);
    const max = parts[0][1] || 1;
    const adj = Object.entries(entry.adjustments || {}).map(([k, v]) => `${k.replace(/_/g, " ")} ${v > 0 ? "+" : ""}${v}`);
    return `<div class="score">${parts.map(([k, v]) => `<div><span>${esc(k.replace(/_/g, " "))}</span><i style="transform:scaleX(${(v / max).toFixed(3)})"></i><span>${v.toFixed(2)}</span></div>`).join("")}</div>` +
      `<p class="note">Score ${esc(entry.score)}${adj.length ? `, with ${esc(adj.join(", "))}` : ""}. Weights per list are in config/categories.yaml.</p>`;
  }

  // ------------------------------------------------------------ promos view
  function renderPromosView() {
    const deals = Object.values(D.venues).filter((v) => v.promo).sort((a, b) => a.name.localeCompare(b.name));
    $("promos-count").textContent = deals.length ? `${deals.length} deals${D.promos.found_at ? `, found ${fmtDate(D.promos.found_at)}` : ""}` : "";
    $("deals").innerHTML = deals.length ? deals.map((v) =>
      `<li data-p><button type="button" class="deal" data-v="${esc(v.id)}"><b>${esc(v.name)}</b><span class="what"><i class="ph ph-${v.promo.festive ? "tree-evergreen" : "gift"}"></i> ${esc(v.promo.deal)}</span>` +
      `<small>${v.promo.ends ? `Until ${esc(v.promo.ends)}` : "End date not stated"}${v.mrt ? ` · ${esc(v.mrt)} MRT` : ""}</small></button></li>`).join("") :
      `<li class="empty"><b>No current deals</b>The weekly search found none for the places on these lists. It looks again next week.</li>`;
    $("deals").querySelectorAll("button").forEach((b) => b.onclick = () => openVenue(b.dataset.v));
  }

  // ------------------------------------------------------------ helpers
  function fmtDate(iso) {
    const d = new Date(iso);
    return isNaN(d) ? iso : d.toLocaleString("en-SG", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Singapore" });
  }
})();
