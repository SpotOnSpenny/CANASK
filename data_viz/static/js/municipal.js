/* Municipal Reports (/v1/municipal). One SVG map in one projection; "zooming" is a tween of the
   frame {cx, cy, w, h, rot} it shows. The same map is the Canada index, the province view and the
   city report's companion panel. The place is in the address: /v1/municipal, then /<province> or
   /<city>.

   templates/v1/municipal.jinja calls initMunicipal(config) each time the page arrives (a full load
   or an HTMX swap). config = {place, base, geo, cities: {slug: data URL}}. It loads the map
   geometry (a static file built by data_viz/build_municipal_geo.py) and the report of every city
   this reader may open (data_viz/municipal.py), then draws.

   This script knows no city. A report's payload describes itself: its sources, measures, tabs,
   map layers and breakdowns are written on the server (data_viz/municipal_cities.py) and drawn
   here as they come, so any number of cities can have a report. useCity() points the report code
   at the city being opened. */
var initMunicipal = (function () {
  "use strict";
  var running = null;   // the page now on screen: {root, route, stop}

  // Back and Forward. This page's own history entries are marked {muni: true}, which HTMX leaves
  // alone. If the page is no longer on screen (the reader went to another page and came back), the
  // address is already the right one, so loading it is all that is needed.
  window.addEventListener("popstate", function (evt) {
    if (!evt.state || !evt.state.muni) return;
    if (running && running.root.isConnected) running.route(false); else window.location.reload();
  });

  function fetchJson(url) {
    return fetch(url, { credentials: "same-origin" }).then(function (r) {
      if (!r.ok) throw new Error(url + " answered " + r.status);
      return r.json();
    });
  }
  function showState(root, title, text) {
    var box = document.createElement("div"), h = document.createElement("h1"), p = document.createElement("p");
    box.className = "muni-state"; h.textContent = title; p.textContent = text;
    box.appendChild(h); box.appendChild(p);
    root.textContent = ""; root.appendChild(box);
  }
  function init(config) {
    if (running) running.stop();
    running = null;
    var root = document.getElementById("municipal-page");
    if (!root) return;
    var slugs = Object.keys(config.cities);
    Promise.all([fetchJson(config.geo)].concat(slugs.map(function (slug) { return fetchJson(config.cities[slug]); }))).then(function (got) {
      if (!root.isConnected) return;
      var reports = {};
      slugs.forEach(function (slug, i) { reports[slug] = got[i + 1]; });
      running = start(root, config, got[0], reports);
    }).catch(function (err) {
      console.error("Municipal Reports could not load:", err);
      if (root.isConnected) showState(root, "This page could not be loaded", "Refresh the page to try again.");
    });
  }

  /* What the page draws from: the geometry (canada, provinces, cities, each city's
     neighbourhoods) and the report of every city that is ready. A city the geometry lists as
     having a report is shown only to a reader who may open it, and is marked "waiting" until its
     sources are all published. */
  function assemble(config, geo, reports) {
    var D = { canada: geo.canada, provinces: geo.provinces, hoods: geo.hoods || {}, cities: [], reports: {} };
    geo.cities.forEach(function (c) {
      var city = Object.assign({}, c), report = reports[c.id];
      if (c.status === "report") {
        if (!report) return;
        if (report.ready) D.reports[c.id] = report;
        else { city.status = "waiting"; city.waiting = report.waiting || []; }
      }
      D.cities.push(city);
    });
    return D;
  }

  function start(root, config, geo, reports) {
  var D = assemble(config, geo, reports);
  var $ = function (id) { return root.querySelector("#muni-" + id); };
  var gone = new AbortController(), listen = { signal: gone.signal }, observers = [];
  function observe(node, fn) { var o = new ResizeObserver(fn); o.observe(node); observers.push(o); return o; }
  var NS = "http://www.w3.org/2000/svg";
  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var nf = new Intl.NumberFormat("en-CA");
  var nf1 = new Intl.NumberFormat("en-CA", { maximumFractionDigits: 1 });
  function fmt(v) { return v == null ? "" : (Math.abs(v) < 100 && v % 1 !== 0 ? nf1.format(v) : nf.format(Math.round(v))); }
  function el(tag, attrs, text) {
    var node = document.createElement(tag);
    for (var k in attrs || {}) { if (attrs[k] != null) node.setAttribute(k, attrs[k]); }
    if (text != null) node.textContent = text;
    return node;
  }
  function svg(tag, attrs) {
    var node = document.createElementNS(NS, tag);
    for (var k in attrs || {}) { if (attrs[k] != null) node.setAttribute(k, attrs[k]); }
    return node;
  }

  var provinceByCode = {}, provinceBySlug = {}, cityById = {};
  D.provinces.forEach(function (p) { provinceByCode[p.code] = p; provinceBySlug[p.slug] = p; p.cities = []; });
  D.cities.forEach(function (c) { cityById[c.id] = c; provinceByCode[c.province].cities.push(c); });
  var withCities = D.provinces.filter(function (p) { return p.cities.length; })
    .sort(function (a, b) { return a.name.localeCompare(b.name); });

  /* ------------------------------------------------------------------ time series ------------- */
  var DAY = 86400000;
  function parsePeriod(key) {
    var m;
    if ((m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(key))) return { t: Date.UTC(+m[1], +m[2] - 1, +m[3]), grain: "week" };
    if ((m = /^(\d{4})-(\d{2})$/.exec(key))) return { t: Date.UTC(+m[1], +m[2] - 1, 1), grain: "month" };
    if ((m = /^(\d{4})-Q([1-4])$/.exec(key))) return { t: Date.UTC(+m[1], (+m[2] - 1) * 3, 1), grain: "quarter" };
    return null;
  }
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var MONTHS_FULL = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  function monthKey(t) { var d = new Date(t); return d.getUTCFullYear() + "-" + ("0" + (d.getUTCMonth() + 1)).slice(-2); }
  function isoT(iso) { var p = iso.split("-"); return Date.UTC(+p[0], +p[1] - 1, +p[2]); }
  function longDate(iso) { var p = iso.split("-"); return MONTHS[+p[1] - 1] + " " + (+p[2]) + ", " + p[0]; }
  function ordinal(n) { var s = ["th", "st", "nd", "rd"], v = n % 100; return n + (s[(v - 20) % 10] || s[v] || s[0]); }
  function periodLabel(t, grain) {
    var d = new Date(t), y = d.getUTCFullYear(), mo = d.getUTCMonth();
    if (grain === "week") return "Week of " + MONTHS[mo] + " " + d.getUTCDate() + ", " + y;
    if (grain === "quarter") return "Q" + (Math.floor(mo / 3) + 1) + " " + y;
    return MONTHS[mo] + " " + y;
  }
  function periodEnd(t, grain) {
    var d = new Date(t);
    if (grain === "week") return t + 7 * DAY;
    return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + (grain === "quarter" ? 3 : 1), 1);
  }
  /* ------------------------------------------------------------------ the city on show -------- */
  /* Everything below reads the report of ONE city at a time through these. useCity() sets them
     when a city is opened; nothing is read from them before that. */
  var R = null;          // the city's report payload
  var SRC = {};          // where every figure comes from: {who, what, via, url, cadence, checked}.
                         // `checked` is when we last pulled it; the data itself runs to its own
                         // date (the last period in the series), and the two are shown separately.
  var M = {};            // its measures, each with its series: {name, short, unit, domain, color, data, bars, src, layer, sub}
  var KEYS = [];         // the measures of the overview and the aligned timeline, in order
  var HOODS = [];        // its neighbourhoods on the map: {id, name, d, c}
  var TABS = [], TAB_LAYER = {}, RANGE = null, latestWeek = 0;
  var monthsBy = {};     // {layer key: {month: {neighbourhood id: value}}} for a layer added up here
  function series(key) {
    var raw = R.series[key] || [];
    if (!raw.length) return { grain: null, pts: [] };
    return { grain: parsePeriod(raw[0][0]).grain, pts: raw.map(function (r) { return [parsePeriod(r[0]).t, r[1]]; }) };
  }
  function sourceLink(src, text) {
    var a = el("a", { href: src.url, target: "_blank", rel: "noopener", "class": "srclink" }, text || (src.who + (src.via && src.via !== src.who ? ", " + src.via : "")));
    a.appendChild(el("span", { "class": "sr-only" }, " (opens the source in a new tab)"));
    return a;
  }

  /* The three domains of a report. Each has one hue; a measure is a shade of its domain's hue
     and keeps that shade wherever it is drawn (its own tab, the pyramid, the aligned timeline). */
  var DOMAIN = {
    supply: { name: "Supply signals", color: "var(--d-supply)", ramp: null },
    harm: { name: "Harms", color: "var(--d-harm)", ramp: "rh" },
    int: { name: "Interventions", color: "var(--d-int)", ramp: "ri" }
  };
  function useCity(city) {
    if (R === D.reports[city.id]) return;
    R = D.reports[city.id]; SRC = R.sources; M = {};
    Object.keys(R.measures).forEach(function (key) {
      var m = R.measures[key];
      M[key] = { key: key, name: m.name, short: m.short, unit: m.unit, domain: m.domain, color: "var(--s-" + m.color + ")",
        data: series(m.series), bars: m.bars, src: m.src, layer: m.layer, sub: m.sub };
    });
    KEYS = R.lead.filter(function (key) { return M[key]; });
    RANGE = M[R.range_measure];
    latestWeek = RANGE.data.pts[RANGE.data.pts.length - 1][0];
    HOODS = D.hoods[city.id] || [];
    TABS = [["overview", "Overview"]].concat(R.tabs.map(function (t) { return [t.key, t.label, t.domain]; }), [["timeline", "Aligned timeline"], ["about", "About these data"]]);
    // What the map shows for each tab while it follows the report ("" = nothing on that tab is
    // published by neighbourhood; a tab that is not listed leaves the map as it is). The overview
    // opens on the first layer any tab names.
    TAB_LAYER = {};
    R.tabs.forEach(function (t) { if (t.layer != null) TAB_LAYER[t.key] = t.layer; });
    TAB_LAYER.overview = (R.tabs.filter(function (t) { return t.layer; })[0] || { layer: "" }).layer;
    monthsBy = {}; periodCache = {}; classCache = {};
    Object.keys(R.hood_months).forEach(function (layer) {
      monthsBy[layer] = {};
      Object.keys(R.hood_months[layer]).forEach(function (mk) {
        monthsBy[layer][mk] = {}; R.hood_months[layer][mk].forEach(function (r) { monthsBy[layer][mk][r[0]] = r[1]; });
      });
    });
    state.tab = "overview"; state.layer = TAB_LAYER.overview; state.basis = {}; state.period = "last12";
    state.hoverMonth = null; state.picked = null; state.breakdown = null;
    hoodSel.removeAttribute("d");
    var pickLayer = $("layer"); pickLayer.textContent = "";
    pickLayer.appendChild(el("option", { value: "" }, "Boundaries only"));
    R.layers.forEach(function (l) { pickLayer.appendChild(el("option", { value: l.key }, l.label)); });
  }

  /* How current one measure is: the last period it has, and how far that is behind our last pull. */
  function freshness(m) {
    var pts = m.data.pts, g = m.data.grain, last = pts[pts.length - 1][0], src = SRC[m.src];
    var lagDays = (isoT(src.checked) - periodEnd(last, g)) / DAY, months = Math.round(lagDays / 30.44);
    return { to: periodLabel(last, g).replace("Week of", "week of"), checked: longDate(src.checked), months: lagDays > 45 ? months : 0, src: src };
  }

  /* ------------------------------------------------------------------ what is typical --------- */
  /* Three plain ways of saying what a measure usually does, each computed for every point from the
     points before it. None is a statistical test. The rule for each is short enough to print as
     the chart key (KEY), and it holds for weekly, monthly and quarterly figures alike. */
  var TYPICAL = [["off", "Off"], ["recent", "Recent average"], ["year", "Past 12 months"], ["season", "Same time of year"]];
  var WINDOW = { week: { recent: 4, year: 52, noun: "weeks" }, month: { recent: 4, year: 12, noun: "months" }, quarter: { recent: 4, year: 4, noun: "quarters" } };
  var KEY = {
    off: [],
    recent: [["mid", "Average of the previous 4 weeks, months or quarters"]],
    year: [["band", "Usual range over the previous 12 months"], ["mid", "Middle value"]],
    season: [["band", "Lowest to highest at this time of year in other years"], ["mid", "Middle value"]]
  };
  /* How the usual range is worked out, shown only when asked for. */
  var HOW = { year: "The previous 12 months are ranked from lowest to highest. The usual range leaves out the lowest quarter and the highest quarter of them." };
  function quantile(sorted, q) {
    var p = (sorted.length - 1) * q, f = Math.floor(p);
    return sorted[f] + (sorted[Math.min(f + 1, sorted.length - 1)] - sorted[f]) * (p - f);
  }
  function back(t, grain, n) {
    var d = new Date(t);
    if (grain === "week") return t - n * 7 * DAY;
    return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() - n * (grain === "quarter" ? 3 : 1), 1);
  }
  function dayOfYear(t) { var d = new Date(t); return (t - Date.UTC(d.getUTCFullYear(), 0, 1)) / DAY; }
  /* -> one entry per point: null, or {mid, lo, hi, n, below, years} */
  function baseline(m, mode) {
    if (mode === "off") return null;
    m.cache = m.cache || {};
    if (m.cache[mode]) return m.cache[mode];
    var pts = m.data.pts, g = m.data.grain, w = WINDOW[g];
    var out = pts.map(function (p, i) {
      var t = p[0], vals = [], years = {};
      if (mode === "season") {
        var doy = dayOfYear(t), y = new Date(t).getUTCFullYear(), mo = new Date(t).getUTCMonth();
        pts.forEach(function (q) {
          var qd = new Date(q[0]);
          if (g === "week") {
            var gap = Math.abs(dayOfYear(q[0]) - doy); gap = Math.min(gap, 365 - gap);
            if (Math.abs(q[0] - t) > 180 * DAY && gap <= 10) { vals.push(q[1]); years[Math.round((q[0] - t) / (365.25 * DAY))] = 1; }
          } else if (qd.getUTCFullYear() !== y && qd.getUTCMonth() === mo) { vals.push(q[1]); years[qd.getUTCFullYear()] = 1; }
        });
        if (Object.keys(years).length < 2) return null;
      } else {
        var from = back(t, g, w[mode]);
        for (var j = i - 1; j >= 0 && pts[j][0] >= from; j--) vals.push(pts[j][1]);
        if (vals.length < (mode === "recent" ? Math.ceil(w.recent / 2) : Math.max(4, Math.ceil(w.year / 4)))) return null;
      }
      var sorted = vals.slice().sort(function (a, b) { return a - b; });
      var b = { n: vals.length, years: Object.keys(years).length };
      if (mode === "recent") { b.mid = vals.reduce(function (a, v) { return a + v; }, 0) / vals.length; b.lo = b.hi = null; }
      else if (mode === "season") { b.mid = quantile(sorted, 0.5); b.lo = sorted[0]; b.hi = sorted[sorted.length - 1]; }
      else { b.mid = quantile(sorted, 0.5); b.lo = quantile(sorted, 0.25); b.hi = quantile(sorted, 0.75); }
      return b;
    });
    m.cache[mode] = out;
    return out;
  }
  function slotName(t, grain) {
    var d = new Date(t);
    return grain === "week" ? "The same weeks" : grain === "quarter" ? "Q" + (Math.floor(d.getUTCMonth() / 3) + 1) : MONTHS_FULL[d.getUTCMonth()];
  }
  /* A typical value is a summary of counts, so it is shown rounded: whole numbers from 10 up. */
  function tidy(v) { return fmt(v >= 10 ? Math.round(v) : Math.round(v * 10) / 10); }
  function rangeText(b) { return b.lo == null ? tidy(b.mid) : tidy(b.lo) + " to " + tidy(b.hi); }
  /* The latest point against what is typical: {tone, tag, text}, or null with the comparison off. */
  function compareLatest(m, mode) {
    if (mode === "off") return null;
    var pts = m.data.pts, i = pts.length - 1, v = pts[i][1], g = m.data.grain, b = baseline(m, mode)[i], noun = WINDOW[g].noun;
    if (!b) return { tone: "none", tag: "No comparison yet", text: mode === "season" ? "This needs the same time of year in two other years." : "There is not enough history yet." };
    if (mode === "recent") {
      var said = "Previous " + b.n + " " + noun + " averaged " + tidy(b.mid) + ".";
      // An average of zero has no percentage to give: anything above it is simply above.
      if (!b.mid) return v > 0 ? { tone: "above", tag: "Above the recent average", text: said } : { tone: "within", tag: "Close to the recent average", text: said };
      var diff = (v - b.mid) / b.mid, pct = Math.round(Math.abs(diff) * 100), tone = pct < 10 ? "within" : diff > 0 ? "above" : "below";
      return { tone: tone, tag: tone === "within" ? "Close to the recent average" : pct + "% " + tone + " the recent average", text: said };
    }
    var t2 = v > b.hi ? "above" : v < b.lo ? "below" : "within";
    if (mode === "year") return { tone: t2, tag: { above: "Above the usual range", within: "Within the usual range", below: "Below the usual range" }[t2],
      text: rangeText(b) + " over the previous " + b.n + " " + noun + "." };
    return { tone: t2, tag: { above: "Above every other year", within: "Within the range for this time of year", below: "Below every other year" }[t2],
      text: slotName(pts[i][0], g) + " in " + b.years + " other years: " + rangeText(b) + "." };
  }
  /* Plain words with a small mark in front: a triangle pointing up or down, a level bar for
     "within". Shape and words carry it; the colour of the mark only repeats them. */
  var VS_MARK = { above: "M4 1 7.5 7H.5Z", below: "M.5 1H7.5L4 7Z", within: "M1 3.25h6v1.5H1Z" };
  function tagNode(c) {
    var span = el("span", { "class": "vs vs-" + c.tone });
    var mark = svg("svg", { width: 8, height: 8, viewBox: "0 0 8 8", "class": "vs-mark", "aria-hidden": "true" });
    if (VS_MARK[c.tone]) mark.appendChild(svg("path", { d: VS_MARK[c.tone] }));
    span.appendChild(mark);
    span.appendChild(document.createTextNode(c.tag));
    return span;
  }

  function niceMax(v) {
    if (v <= 0) return 1;
    var pow = Math.pow(10, Math.floor(Math.log10(v))), n = v / pow;
    var step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10;
    return step * pow;
  }

  /* Month ticks for a time span: every month start, with a label on those far enough apart. */
  function monthTicks(dom, pxPerMs) {
    var out = [], d0 = new Date(dom[0]), cursor = Date.UTC(d0.getUTCFullYear(), d0.getUTCMonth(), 1);
    var pxMonth = 30.44 * DAY * pxPerMs;
    var every = [1, 2, 3, 6, 12, 24].filter(function (n) { return n * pxMonth >= 48; })[0] || 24, first = true;
    while (cursor < dom[1]) {
      var cd = new Date(cursor), mo = cd.getUTCMonth(), y = cd.getUTCFullYear();
      if (cursor >= dom[0]) {
        var labelled = every === 24 ? mo === 0 && y % 2 === 0 : mo % every === 0;
        out.push({ t: cursor, year: mo === 0, minor: !labelled, show: labelled || pxMonth >= 12,
          label: !labelled ? null : every >= 12 || mo === 0 ? String(y) : first ? MONTHS[mo] + " " + y : MONTHS[mo] });
        if (labelled) first = false;
      }
      cursor = Date.UTC(y, mo + 1, 1);
    }
    return out;
  }

  /* One time chart.
     opts: {height, domain:[t0,t1], showX: true|false|"top", group, typical: mode, onHover(p), onLeave()}
     -> {setHover(t, showTip), clear(), measure} */
  function timeChart(host, m, opts) {
    opts = opts || {};
    host.textContent = ""; host.classList.remove("hovering");
    var W = Math.max(260, host.clientWidth), H = opts.height || 150, topAxis = opts.showX === "top";
    var mg = { l: 40, r: 58, t: topAxis ? 26 : 12, b: opts.showX === false || topAxis ? 6 : 24 };
    var pts = m.data.pts, grain = m.data.grain, src = SRC[m.src];
    // A chart on its own runs to the day its source was last checked, so a measure that is months
    // behind shows that as an empty stretch instead of looking current.
    var ownEnd = Math.max(periodEnd(pts[pts.length - 1][0], grain), src ? isoT(src.checked) : 0);
    var dom = opts.domain || [pts[0][0], ownEnd];
    var mode = opts.typical || "off", base = baseline(m, mode);
    var shown = [];
    pts.forEach(function (p, i) { if (p[0] >= dom[0] && p[0] < dom[1]) shown.push({ t: p[0], v: p[1], b: base ? base[i] : null }); });
    var tops = [1];
    shown.forEach(function (p) { tops.push(p.v); if (p.b) tops.push(p.b.hi == null ? p.b.mid : p.b.hi); });
    var ymax = niceMax(Math.max.apply(null, tops));
    var x = function (t) { return mg.l + (t - dom[0]) / (dom[1] - dom[0]) * (W - mg.l - mg.r); };
    var y = function (v) { return H - mg.b - v / ymax * (H - mg.t - mg.b); };
    var x1of = function (p) { return x(Math.min(periodEnd(p.t, grain), dom[1])); };
    var s = svg("svg", { viewBox: "0 0 " + W + " " + H, height: H, role: "img", "aria-label": m.name + ". " + shown.length + " periods shown. The table view lists every value." });

    // 1. the usual range, behind everything
    if (base && mode !== "recent") {
      if (m.bars) {
        shown.forEach(function (p) { if (p.b) s.appendChild(svg("rect", { x: x(p.t), y: y(p.b.hi), width: Math.max(1, x1of(p) - x(p.t)), height: Math.max(1, y(p.b.lo) - y(p.b.hi)), "class": "band" })); });
      } else {
        var run = [], flush = function () {
          if (run.length > 1) {
            var d = "M" + run.map(function (p) { return x(p.t).toFixed(1) + "," + y(p.b.hi).toFixed(1); }).join("L") +
              "L" + run.slice().reverse().map(function (p) { return x(p.t).toFixed(1) + "," + y(p.b.lo).toFixed(1); }).join("L") + "Z";
            s.appendChild(svg("path", { d: d, "class": "band" }));
          }
          run = [];
        };
        shown.forEach(function (p) { if (p.b) run.push(p); else flush(); });
        flush();
      }
    }
    // 2. grid: value lines, then month lines (a year start is stronger)
    [0, 0.5, 1].forEach(function (f) {
      var yy = y(ymax * f);
      s.appendChild(svg("line", { x1: mg.l, x2: W - mg.r, y1: yy, y2: yy, "class": f === 0 ? "axis" : "grid" }));
      var label = svg("text", { x: mg.l - 6, y: yy + 4, "text-anchor": "end" });
      label.textContent = fmt(ymax * f); s.appendChild(label);
    });
    var ticks = monthTicks(dom, (W - mg.l - mg.r) / (dom[1] - dom[0]));
    var yearXs = ticks.filter(function (k) { return k.year && k.label; }).map(function (k) { return x(k.t); });
    ticks.forEach(function (tick) {
      var tx = x(tick.t);
      if (tick.label && !tick.year && yearXs.some(function (yx) { return Math.abs(yx - tx) < 40; })) tick.label = null;
      if (tick.show && tx > mg.l + 1) s.appendChild(svg("line", { x1: tx, x2: tx, y1: mg.t, y2: H - mg.b, "class": "gridx" + (tick.year ? " year" : tick.minor ? " minor" : "") }));
      if (!tick.label || opts.showX === false) return;
      var ly = topAxis ? 12 : H - mg.b + 16;
      if (!topAxis) s.appendChild(svg("line", { x1: tx, x2: tx, y1: H - mg.b, y2: H - mg.b + 4, "class": "axis" }));
      var tl = svg("text", { x: tx, y: ly, "text-anchor": "middle", "class": tick.year ? "yearlabel" : null });
      tl.textContent = tick.label; s.appendChild(tl);
    });
    // 3. what has not been published yet
    var last = shown[shown.length - 1];
    if (last) {
      var endX = x1of(last), gapPeriods = (dom[1] - periodEnd(last.t, grain)) / (periodEnd(last.t, grain) - last.t);
      if (gapPeriods > 1.5 && W - mg.r - endX > 6) {
        s.appendChild(svg("rect", { x: endX, y: mg.t, width: W - mg.r - endX, height: H - mg.b - mg.t, fill: "url(#muni-pending-hatch)", "class": "pendingzone" }));
        if (W - mg.r - endX > 104) {
          var pl = svg("text", { x: (endX + W - mg.r) / 2, y: mg.t + 14, "text-anchor": "middle", "class": "pendinglabel" });
          pl.textContent = "Not published yet"; s.appendChild(pl);
        }
      }
    }
    // 4. the measure itself
    if (m.bars) {
      shown.forEach(function (p) {
        var x0 = x(p.t), w = Math.max(1, x1of(p) - x0 - 2), top = y(p.v);
        s.appendChild(svg("rect", { x: x0 + 1, y: top, width: w, height: Math.max(0, H - mg.b - top), rx: Math.min(2, w / 2), fill: m.color }));
      });
    } else {
      var step = grain === "week" ? 7 * DAY : 31 * DAY, dpath = "", prev = null;
      shown.forEach(function (p) {
        dpath += (prev === null || p.t - prev > step * 1.5 ? "M" : "L") + x(p.t).toFixed(1) + "," + y(p.v).toFixed(1);
        prev = p.t;
      });
      s.appendChild(svg("path", { d: dpath, fill: "none", stroke: m.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }));
    }
    // 5. the typical value, on top so it reads over bars
    if (base) {
      if (m.bars) {
        shown.forEach(function (p) {
          if (!p.b) return;
          var cx = (x(p.t) + x1of(p)) / 2, half = Math.max(2, Math.min(7, (x1of(p) - x(p.t)) / 2 - 1));
          s.appendChild(svg("line", { x1: cx - half, x2: cx + half, y1: y(p.b.mid), y2: y(p.b.mid), "class": "midtick" }));
        });
      } else {
        var mp = "", open = false;
        shown.forEach(function (p) { if (!p.b) { open = false; return; } mp += (open ? "L" : "M") + x(p.t).toFixed(1) + "," + y(p.b.mid).toFixed(1); open = true; });
        if (mp) s.appendChild(svg("path", { d: mp, "class": "midline" }));
      }
    }
    if (last) {
      var lx = m.bars ? (x(last.t) + x1of(last)) / 2 : x(last.t);
      if (!m.bars) s.appendChild(svg("circle", { cx: lx, cy: y(last.v), r: 4, fill: m.color, stroke: "var(--c-surface)", "stroke-width": 2 }));
      var labelX = m.bars ? x1of(last) + 5 : lx + 9;
      var endl = svg("text", { x: Math.min(labelX, W - mg.r + 8), y: Math.max(mg.t + 4, y(last.v) + 4), "class": "endlabel" });
      endl.textContent = fmt(last.v); s.appendChild(endl);
    }
    var rule = svg("line", { y1: mg.t - 4, y2: H - mg.b, "class": "rule" });
    var hdot = svg("circle", { r: 4.5, fill: m.color, "class": "hoverdot" });
    s.appendChild(rule); s.appendChild(hdot);
    var hit = svg("rect", { x: mg.l, y: 0, width: W - mg.l - mg.r, height: H, fill: "transparent" });
    s.appendChild(hit);
    host.classList.add("plot"); host.appendChild(s);
    var tip = el("div", { "class": "tip" }); host.appendChild(tip);

    function nearest(t) {
      var best = null;
      shown.forEach(function (p) {
        var mid = m.bars ? (p.t + periodEnd(p.t, grain)) / 2 : p.t;
        if (best === null || Math.abs(mid - t) < Math.abs(best.mid - t)) best = { p: p, mid: mid };
      });
      return best;
    }
    var api = {
      measure: m,
      setHover: function (t, showTip) {
        var n = nearest(t);
        if (!n) { api.clear(); return null; }
        var px = m.bars ? x(Math.min(n.mid, dom[1])) : x(n.p.t);
        rule.setAttribute("x1", px); rule.setAttribute("x2", px);
        hdot.setAttribute("cx", px); hdot.setAttribute("cy", y(n.p.v));
        host.classList.add("hovering");
        if (showTip) {
          tip.textContent = "";
          var line = el("div"); line.appendChild(el("b", null, fmt(n.p.v) + " " + m.unit)); line.appendChild(document.createTextNode(" · " + periodLabel(n.p.t, grain)));
          tip.appendChild(line);
          if (n.p.b) tip.appendChild(el("div", { "class": "tip-typ" }, (mode === "recent" ? "Recent average " : mode === "year" ? "Usual range " : "Usual at this time of year ") + rangeText(n.p.b)));
          var left = px / W * host.clientWidth;
          tip.style.left = Math.min(Math.max(left + 10, 0), host.clientWidth - 230) + "px";
          tip.style.top = "0px";
          tip.classList.add("on");
        }
        return [n.p.t, n.p.v];
      },
      clear: function () { host.classList.remove("hovering"); tip.classList.remove("on"); }
    };
    function toT(evt) { var r = hit.getBoundingClientRect(); return dom[0] + (evt.clientX - r.left) / r.width * (dom[1] - dom[0]); }
    hit.addEventListener("pointermove", function (evt) {
      var t = toT(evt), p;
      if (opts.group) opts.group.hover(t, api); else p = api.setHover(t, true);
      if (opts.onHover && p) opts.onHover(p);
    });
    hit.addEventListener("pointerleave", function () {
      if (opts.group) opts.group.leave(); else api.clear();
      if (opts.onLeave) opts.onLeave();
    });
    return api;
  }

  /* A titled chart block: what it is, how the latest figure compares, the chart, then the date it
     runs to and where it comes from. Returns a function that (re)draws it. */
  function chartBlock(parent, m, getOpts) {
    var block = el("div", { "class": "chart" });
    var head = el("div", { "class": "chart-head" });
    var title = el("div", { "class": "chart-title" });
    title.appendChild(el("span", { "class": "dot", style: "background:" + m.color })); title.appendChild(document.createTextNode(m.name));
    var actions = el("div", { "class": "chart-actions" });
    if (m.layer) {
      var mapBtn = el("button", { type: "button", "class": "linkbtn mapbtn", "data-maplayer": m.layer, "aria-pressed": "false" }, "Show on the map");
      mapBtn.addEventListener("click", function () { setLayer(m.layer); });
      actions.appendChild(mapBtn);
    }
    var toggle = el("button", { type: "button", "class": "linkbtn", "aria-expanded": "false" }, "View as table");
    actions.appendChild(toggle); head.appendChild(title); head.appendChild(actions);
    var verdict = el("p", { "class": "verdict" }), plot = el("div"), table = el("div", { "class": "datatable", hidden: "" });
    block.appendChild(head);
    if (m.sub) block.appendChild(el("p", { "class": "chart-sub" }, m.sub));
    block.appendChild(verdict); block.appendChild(plot);
    if (m.src) {
      var f = freshness(m), foot = el("p", { "class": "chart-foot" });
      foot.appendChild(document.createTextNode("Data to ")); foot.appendChild(el("b", null, f.to));
      foot.appendChild(document.createTextNode(f.months ? ", " + f.months + " months before the source was last checked (" + f.checked + "). " : ". Source last checked " + f.checked + ". "));
      foot.appendChild(document.createTextNode("Source: ")); foot.appendChild(sourceLink(f.src));
      block.appendChild(foot);
    }
    block.appendChild(table); parent.appendChild(block);
    function fillTable() {
      var mode = state.typical, base = baseline(m, mode);
      table.textContent = "";
      var t = el("table"), thead = el("thead"), hr = el("tr"), tb = el("tbody");
      hr.appendChild(el("th", { scope: "col" }, "Period")); hr.appendChild(el("th", { scope: "col" }, m.unit.charAt(0).toUpperCase() + m.unit.slice(1)));
      if (base) hr.appendChild(el("th", { scope: "col" }, mode === "recent" ? "Recent average" : mode === "year" ? "Usual range" : "Usual at this time of year"));
      thead.appendChild(hr); t.appendChild(thead);
      m.data.pts.map(function (p, i) { return [p, base ? base[i] : null]; }).reverse().forEach(function (r) {
        var tr = el("tr"); tr.appendChild(el("td", null, periodLabel(r[0][0], m.data.grain))); tr.appendChild(el("td", { "class": "num" }, fmt(r[0][1])));
        if (base) tr.appendChild(el("td", { "class": "num" }, r[1] ? rangeText(r[1]) : "none yet"));
        tb.appendChild(tr);
      });
      t.appendChild(tb); table.appendChild(t);
    }
    toggle.addEventListener("click", function () {
      var open = table.hasAttribute("hidden");
      if (open) { fillTable(); table.removeAttribute("hidden"); } else table.setAttribute("hidden", "");
      toggle.setAttribute("aria-expanded", String(open)); toggle.textContent = open ? "Hide table" : "View as table";
    });
    return function () {
      var opts = getOpts ? getOpts() : {}, c = compareLatest(m, state.typical);
      opts.typical = state.typical;
      verdict.textContent = ""; verdict.hidden = !c;
      if (c) { verdict.appendChild(tagNode(c)); verdict.appendChild(el("span", null, c.text)); }
      if (!table.hasAttribute("hidden")) fillTable();
      return timeChart(plot, m, opts);
    };
  }

  function sparkline(m, n) {
    var pts = m.data.pts.slice(-n), W = 112, H = 30, pad = 4;
    var vals = pts.map(function (p) { return p[1]; }), lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    var x = function (i) { return pad + i / (pts.length - 1) * (W - 2 * pad); };
    var y = function (v) { return H - pad - (hi === lo ? 0.5 : (v - lo) / (hi - lo)) * (H - 2 * pad); };
    var s = svg("svg", { width: W, height: H, "class": "spark", role: "img", "aria-label": "Past " + n + " periods: lowest " + fmt(lo) + ", highest " + fmt(hi) });
    s.appendChild(svg("path", { d: pts.map(function (p, i) { return (i ? "L" : "M") + x(i).toFixed(1) + "," + y(p[1]).toFixed(1); }).join(""), fill: "none", stroke: m.color, "stroke-width": 1.5, "stroke-linejoin": "round" }));
    s.appendChild(svg("circle", { cx: x(pts.length - 1), cy: y(vals[vals.length - 1]), r: 3, fill: m.color, stroke: "var(--c-surface)", "stroke-width": 1.5 }));
    return { node: s, lo: lo, hi: hi };
  }

  /* ------------------------------------------------------------------ report ------------------ */
  function swatch(domain) { return el("span", { "class": "swatch", style: "background:" + DOMAIN[domain].color, "aria-hidden": "true" }); }
  var state = { level: "canada", province: null, city: null, tab: "overview", range: "2y", typical: "year",
    layer: "", follow: true, basis: {}, period: "last12", hoverMonth: null, picked: null, extent: "central", breakdown: null };
  var redraws = [];

  function rangeDomain() {
    var end = latestWeek + 7 * DAY, span = state.range === "1y" ? 365 : state.range === "2y" ? 730 : null;
    return span ? [end - span * DAY, end] : [RANGE.data.pts[0][0], end];
  }
  function rangeWords() {
    var dom = rangeDomain();
    return periodLabel(dom[0], "month") + " to " + periodLabel(dom[1] - DAY, "month");
  }
  function segment(label, options, current, onPick) {
    var seg = el("div", { "class": "seg", role: "group", "aria-label": label });
    options.forEach(function (o) {
      var b = el("button", { type: "button", "aria-pressed": String(current === o[0]), "data-value": o[0] }, o[1]);
      b.addEventListener("click", function () {
        seg.querySelectorAll("button").forEach(function (other) { other.setAttribute("aria-pressed", String(other === b)); });
        onPick(o[0]);
      });
      seg.appendChild(b);
    });
    return seg;
  }
  /* The controls every data tab starts with: how to judge "typical", and (where the charts share
     one time span) how far back to look. Both are remembered from tab to tab. */
  function toolbar(panel, withRange) {
    var tools = el("div", { "class": "tools" }), bar = el("div", { "class": "toolbar" });
    var typ = el("div", { "class": "tool" });
    typ.appendChild(el("span", { "class": "tool-label" }, "Compare with what is typical"));
    var ex = el("div", { "class": "explain" });
    function explain() {
      // The band and the dashed line are drawn on charts. The overview has none, so it gets no key.
      var keys = state.tab === "overview" ? [] : KEY[state.typical], how = HOW[state.typical];
      ex.textContent = ""; ex.hidden = !keys.length && !how;
      keys.forEach(function (k) {
        var item = el("span", { "class": "key" });
        item.appendChild(el("i", { "class": "key-" + k[0], "aria-hidden": "true" })); item.appendChild(document.createTextNode(k[1]));
        ex.appendChild(item);
      });
      if (!how) return;
      var ask = el("button", { type: "button", "class": "linkbtn", "aria-expanded": "false" }, "What is the usual range?"), text = el("p", { "class": "how", hidden: "" }, how);
      ask.addEventListener("click", function () { text.hidden = !text.hidden; ask.setAttribute("aria-expanded", String(!text.hidden)); });
      ex.appendChild(ask); ex.appendChild(text);
    }
    typ.appendChild(segment("Compare with what is typical", TYPICAL, state.typical, function (v) {
      state.typical = v;
      // The charts redraw in place (an open table stays open); only the overview's table is rebuilt.
      if (state.tab === "overview") refreshTab(".toolbar [data-value='" + v + "']"); else { explain(); drawAll(); }
    }));
    bar.appendChild(typ);
    if (withRange) {
      var rng = el("div", { "class": "tool" });
      rng.appendChild(el("span", { "class": "tool-label" }, "Time span"));
      rng.appendChild(segment("Time span", [["1y", "1 year"], ["2y", "2 years"], ["all", "Since " + new Date(RANGE.data.pts[0][0]).getUTCFullYear()]], state.range, function (v) { state.range = v; drawAll(); }));
      bar.appendChild(rng);
    }
    tools.appendChild(bar);
    explain(); tools.appendChild(ex); panel.appendChild(tools);
  }
  function section(parent, heading, sub, right) {
    var sec = el("div", { "class": "sec" }), head = el("div", { "class": "sec-head" }), left = el("div");
    left.appendChild(el("h2", null, heading));
    if (sub) left.appendChild(el("p", { "class": "sub" }, sub));
    head.appendChild(left); if (right) head.appendChild(right);
    sec.appendChild(head); parent.appendChild(sec);
    return sec;
  }
  function pendingList(parent, rows) {
    var ul = el("ul", { "class": "pending" });
    rows.forEach(function (r) { var li = el("li"); li.appendChild(el("b", null, r[0])); li.appendChild(el("span", null, r[1])); ul.appendChild(li); });
    parent.appendChild(ul);
  }
  function tabLink(label, tab) {
    var b = el("button", { type: "button", "class": "linkbtn" }, label);
    b.addEventListener("click", function () { showTab(tab); $("pane").scrollTop = 0; $("tab-" + tab).focus(); });
    return b;
  }

  /* A measure by age group and gender for one period: two sets of bars growing out from the age
     labels on one shared scale, so the two sides can be compared by length. The measure and the
     period chosen are kept while the city is open. */
  function breakdownBlock(sec, item) {
    var offered = item.keys.map(function (key) { return R.breakdowns.filter(function (b) { return b.key === key; })[0]; }).filter(Boolean);
    if (!offered.length) return;
    var chosen = state.breakdown || (state.breakdown = { key: offered[0].key, period: offered[0].periods[0].key });
    var block = el("div", { "class": "chart bd" }), tools = el("div", { "class": "bd-tools" });
    function chooser(label, options, value, onPick) {
      var box = el("label", { "class": "bd-pick" }, label), select = el("select");
      options.forEach(function (o) { select.appendChild(el("option", { value: o[0] }, o[1])); });
      select.value = value;
      select.addEventListener("change", function () { onPick(select.value); draw(); });
      box.appendChild(select); return box;
    }
    tools.appendChild(chooser("Show", offered.map(function (b) { return [b.key, b.label]; }), chosen.key, function (v) { chosen.key = v; }));
    tools.appendChild(chooser("Period", offered[0].periods.map(function (q) { return [q.key, q.option]; }), chosen.period, function (v) { chosen.period = v; }));
    var toggle = el("button", { type: "button", "class": "linkbtn", "aria-expanded": "false" }, "View as table");
    tools.appendChild(toggle);
    var plot = el("div"), foot = el("p", { "class": "chart-foot" }), table = el("div", { "class": "datatable", hidden: "" });
    block.appendChild(tools); block.appendChild(plot); block.appendChild(foot); block.appendChild(table); sec.appendChild(block);
    function current() {
      var b = offered.filter(function (o) { return o.key === chosen.key; })[0] || offered[0];
      return { b: b, q: b.periods.filter(function (o) { return o.key === chosen.period; })[0] || b.periods[0] };
    }
    function fillTable(b, q) {
      table.textContent = "";
      var t = el("table"), thead = el("thead"), hr = el("tr"), tb = el("tbody");
      ["Age"].concat(b.cols, ["Total"]).forEach(function (h) { hr.appendChild(el("th", { scope: "col" }, h)); });
      thead.appendChild(hr); t.appendChild(thead);
      b.rows.forEach(function (age, i) {
        var tr = el("tr"); tr.appendChild(el("td", null, age));
        q.cells[i].forEach(function (v) { tr.appendChild(el("td", { "class": "num" }, fmt(v))); });
        tr.appendChild(el("td", { "class": "num" }, fmt(q.cells[i].reduce(function (a, v) { return a + v; }, 0))));
        tb.appendChild(tr);
      });
      t.appendChild(tb); table.appendChild(t);
    }
    function draw() {
      var now = current(), b = now.b, q = now.q, W = Math.max(260, plot.clientWidth);
      var rowH = 22, top = 26, labelW = 86, valW = 46, H = top + b.rows.length * rowH + 2, mid = W / 2;
      var edge = [mid - labelW / 2, mid + labelW / 2], reach = edge[0] - valW;
      var shown = 0, most = 1;
      q.cells.forEach(function (row) { row.forEach(function (v) { shown += v; most = Math.max(most, v); }); });
      var s = svg("svg", { viewBox: "0 0 " + W + " " + H, height: H, role: "img",
        "aria-label": b.label + " by age group and gender, " + q.label + ". The table view lists every value." });
      // Which side is which: a swatch and the name over each set of bars, so colour is not the only key.
      b.cols.forEach(function (name, side) {
        var right = side === 1, x = right ? edge[1] : edge[0];
        s.appendChild(svg("rect", { x: right ? x : x - 10, y: 5, width: 10, height: 10, rx: 2, "class": "bd-bar bd-" + side }));
        var label = svg("text", { x: right ? x + 15 : x - 15, y: 14, "class": "bd-head", "text-anchor": right ? "start" : "end" }); label.textContent = name;
        s.appendChild(label);
      });
      b.rows.forEach(function (age, i) {
        var y = top + i * rowH, name = svg("text", { x: mid, y: y + 15, "class": "bd-age", "text-anchor": "middle" }); name.textContent = age;
        s.appendChild(name);
        q.cells[i].forEach(function (v, side) {
          var right = side === 1, w = v / most * reach, x = right ? edge[1] : edge[0] - w;
          if (v) {
            var bar = svg("rect", { x: x.toFixed(1), y: y + 3, width: Math.max(1, w).toFixed(1), height: rowH - 6, rx: 2, "class": "bd-bar bd-" + side });
            var title = svg("title"); title.textContent = b.cols[side] + ", " + age + ": " + fmt(v) + " " + b.unit + " (" + Math.round(v / shown * 100) + "% of those shown)";
            bar.appendChild(title); s.appendChild(bar);
          }
          var num = svg("text", { x: (right ? edge[1] + w + 5 : edge[0] - w - 5).toFixed(1), y: y + 15, "class": "bd-val", "text-anchor": right ? "start" : "end" });
          num.textContent = fmt(v) || "0"; s.appendChild(num);
        });
      });
      plot.textContent = ""; plot.appendChild(s);
      foot.textContent = "";
      foot.appendChild(el("b", null, fmt(shown) + " " + b.unit)); foot.appendChild(document.createTextNode(", " + q.label + ". "));
      if (q.unknown) foot.appendChild(document.createTextNode("Not shown: " + fmt(q.unknown) + " with no age or gender recorded. "));
      foot.appendChild(document.createTextNode("Source: ")); foot.appendChild(sourceLink(SRC[b.src]));
      if (!table.hasAttribute("hidden")) fillTable(b, q);
    }
    toggle.addEventListener("click", function () {
      var open = table.hasAttribute("hidden"), now = current();
      if (open) { fillTable(now.b, now.q); table.removeAttribute("hidden"); } else table.setAttribute("hidden", "");
      toggle.setAttribute("aria-expanded", String(open)); toggle.textContent = open ? "Hide table" : "View as table";
    });
    redraws.push(draw);
  }

  function setSub(sec, text) {
    var sub = sec.querySelector(".sub");
    if (!sub) { sub = el("p", { "class": "sub" }); sec.querySelector(".sec-head > div").appendChild(sub); }
    sub.textContent = text;
  }
  var GRAIN = { week: { per: "per week", whole: "week starting", every: "weekly", spark: 52 },
    month: { per: "per month", whole: "whole month", every: "monthly", spark: 12 },
    quarter: { per: "per quarter", whole: "whole quarter", every: "quarterly", spark: 8 } };

  /* What a section of a data tab can hold. The server lists the items (municipal_spec.py); each
     kind is drawn here. */
  var ITEMS = {
    chart: function (sec, item) {
      var m = M[item.measure]; if (!m) return;
      redraws.push(chartBlock(sec, m, function () {
        var opts = { height: item.height };
        if (item.ranged) opts.domain = rangeDomain();
        if (item.scrub) {   // the map shows the month under the pointer
          opts.onHover = function (p) { var k = monthKey(p[0]); if (state.layer === item.scrub && state.hoverMonth !== k) { state.hoverMonth = k; paintLayer(true); } };
          opts.onLeave = function () { if (state.hoverMonth) { state.hoverMonth = null; paintLayer(true); } };
        }
        return opts;
      }));
    },
    /* The selected neighbourhood's own monthly count, as a measure the charts can draw. */
    hood_chart: function (sec, item) {
      var n = pickedHood(), base = M[item.measure], by = monthsBy[item.layer] || {};
      if (!n) { sec.appendChild(el("p", { "class": "hint wide" }, item.hint)); return; }
      var own = { name: item.name.replace("{name}", n.name), unit: base.unit, color: base.color, bars: true, src: base.src, sub: item.sub,
        data: { grain: "month", pts: base.data.pts.map(function (p) { return [p[0], (by[monthKey(p[0])] || {})[n.id] || 0]; }) } };
      redraws.push(chartBlock(sec, own, function () { return { height: item.height }; }));
    },
    /* The surveillance pyramid, drawn to scale: each level's bar is as wide as its count over the
       weeks every counted level has. Only counted levels are drawn. A level with no number would
       need a made-up width, and that reads as an estimate. */
    pyramid: function (sec, item) {
      var levels = item.levels.map(function (lv) { return { name: lv[0], m: M[lv[1]] }; });
      var from = Math.max.apply(null, levels.map(function (lv) { return lv.m.data.pts[0][0]; }));
      var to = Math.min.apply(null, levels.map(function (lv) { return lv.m.data.pts[lv.m.data.pts.length - 1][0]; }));
      var weeks = Math.round((to - from) / (7 * DAY)) + 1;
      levels.forEach(function (lv) { lv.total = lv.m.data.pts.reduce(function (a, p) { return p[0] >= from && p[0] <= to ? a + p[1] : a; }, 0); });
      var top = Math.max.apply(null, levels.map(function (lv) { return lv.total; }));
      setSub(sec, "Each level counts only the events that reach it. Bar width is the count over the same " + weeks + " weeks, to " + longDate(new Date(to + 6 * DAY).toISOString().slice(0, 10)) + ".");
      var list = el("ol", { "class": "pyr" });
      levels.forEach(function (lv) {
        var row = el("li", { "class": "pyr-row" }), cell = el("div", { "class": "pyr-cell", "aria-hidden": "true" });
        cell.appendChild(el("i", { "class": "pyr-bar", style: "width:" + (lv.total / top * 100).toFixed(1) + "%;background:" + lv.m.color }));
        var txt = el("div", { "class": "pyr-text" });
        txt.appendChild(el("b", null, lv.name));
        txt.appendChild(el("span", { "class": "num" }, fmt(lv.total)));
        row.appendChild(cell); row.appendChild(txt); list.appendChild(row);
      });
      sec.appendChild(list);
      item.notes.forEach(function (text) { sec.appendChild(el("p", { "class": "hint wide" }, text)); });
    },
    /* What was identified most often in the seized-drug exhibits. */
    ranking: function (sec) {
      if (!R.das) return;
      setSub(sec, "Share of the " + nf.format(R.das.samples) + " exhibits received from " + periodLabel(parsePeriod(R.das.window[0].slice(0, 7)).t, "month") + " to " + periodLabel(parsePeriod(R.das.window[1].slice(0, 7)).t, "month") + ". An exhibit can contain several substances.");
      var ol = el("ol", { "class": "rank" });
      R.das.top.forEach(function (r) {
        var li = el("li"), bar = el("div", { "class": "bar" }), fill = el("i", { style: "width:" + (r[1] / R.das.top[0][1] * 100).toFixed(1) + "%" });
        bar.appendChild(fill); li.appendChild(el("span", null, r[0])); li.appendChild(bar);
        li.appendChild(el("span", { "class": "val num" }, nf.format(r[1]) + " (" + Math.round(r[1] / R.das.samples * 100) + "%)")); ol.appendChild(li);
      });
      sec.appendChild(ol);
    },
    breakdown: function (sec, item) { breakdownBlock(sec, item); },
    note: function (sec, item) {
      var p = el("p", { "class": "note" });
      p.appendChild(el("strong", null, item.strong)); p.appendChild(document.createTextNode(item.text));
      sec.appendChild(p);
    },
    hint: function (sec, item) { sec.appendChild(el("p", { "class": "hint wide" }, item.text)); },
    pending: function (sec, item) { pendingList(sec, item.rows); }
  };
  function tabOf(key) { return R.tabs.filter(function (t) { return t.key === key; })[0] || null; }
  function tabHolds(key, type) {
    var tab = tabOf(key);
    return !!tab && tab.sections.some(function (sec) { return sec.items.some(function (item) { return item.type === type; }); });
  }
  /* A data tab as the server describes it: a toolbar when it has charts, then its sections. */
  function dataTab(tab, panel) {
    if (tabHolds(tab.key, "chart") || tabHolds(tab.key, "hood_chart")) toolbar(panel, tab.ranged);
    tab.sections.forEach(function (described) {
      var sec = section(panel, described.heading, described.sub), dot = described.dot && M[described.dot];
      if (dot) { var h = sec.querySelector("h2"); h.insertBefore(el("span", { "class": "dot", style: "background:" + dot.color, "aria-hidden": "true" }), h.firstChild); }
      described.items.forEach(function (item) { if (ITEMS[item.type]) ITEMS[item.type](sec, item); });
    });
  }

  var builders = {
    overview: function (panel) {
      toolbar(panel, false);
      var mode = state.typical;
      var sec = section(panel, "Where things stand", "Each measure is published on its own schedule, so each row has its own date.");
      var wrap = el("div", { "class": "tablewrap" }), table = el("table", { "class": "glance" }), hr = el("tr");
      ["Measure", "Latest"].concat(mode === "off" ? [] : ["Compared with what is typical"]).concat(["Past year", "Data to"]).forEach(function (h) { hr.appendChild(el("th", { scope: "col", "class": h.indexOf("Compared") === 0 ? "left" : null }, h)); });
      var thead = el("thead"); thead.appendChild(hr); table.appendChild(thead);
      var tb = el("tbody");
      KEYS.forEach(function (key) {
        var m = M[key], pts = m.data.pts, last = pts[pts.length - 1], g = GRAIN[m.data.grain], f = freshness(m);
        var sp = sparkline(m, Math.min(g.spark, pts.length));
        var tr = el("tr"), name = el("td"), box = el("div", { "class": "measure" }), txt = el("div"), from = el("small");
        box.appendChild(el("span", { "class": "dot", style: "background:" + m.color }));
        txt.appendChild(document.createTextNode(m.short));
        from.appendChild(sourceLink(f.src, f.src.who));
        txt.appendChild(from); box.appendChild(txt); name.appendChild(box); tr.appendChild(name);
        var latest = el("td", { "class": "num" }); latest.appendChild(el("span", { "class": "latest" }, fmt(last[1])));
        latest.appendChild(el("small", null, g.per)); tr.appendChild(latest);
        if (mode !== "off") {
          var c = compareLatest(m, mode), cmp = el("td", { "class": "cmp" });
          cmp.appendChild(tagNode(c)); cmp.appendChild(el("small", null, c.text)); tr.appendChild(cmp);
        }
        var spark = el("td"); spark.appendChild(sp.node); spark.appendChild(el("small", { "class": "num" }, "low " + fmt(sp.lo) + ", high " + fmt(sp.hi))); tr.appendChild(spark);
        var thr = el("td", null, f.to.replace("week of ", ""));
        thr.appendChild(el("small", null, f.months ? f.months + " months behind" : g.whole)); tr.appendChild(thr);
        tb.appendChild(tr);
      });
      table.appendChild(tb); wrap.appendChild(table); sec.appendChild(wrap);
      ITEMS.note(sec, { strong: R.overview_note[0], text: R.overview_note[1] });
      section(panel, "Where this comes from", R.credits + " Each chart links to its source.", tabLink("About these data", "about"));
    },
    timeline: function (panel) {
      toolbar(panel, true);
      var sec = section(panel, "Everything on one time axis", " ");
      var span = sec.querySelector(".sub");
      // One cell per measure, always present, so the strip is also the key to the rows and does
      // not change height when the pointer arrives.
      var readout = el("div", { "class": "readout", "aria-live": "off" }), when = el("span", { "class": "when" });
      readout.appendChild(when); sec.appendChild(readout);
      var rows = el("div", { "class": "rows" }); sec.appendChild(rows);
      var keys = KEYS, hosts = keys.map(function () { return el("div"); }), vals = {};
      keys.forEach(function (k, i) {
        var m = M[k], f = freshness(m), cell = el("div", { "class": "ro-cell" }), name = el("span", { "class": "ro-label" });
        name.appendChild(el("span", { "class": "dot", style: "background:" + m.color })); name.appendChild(document.createTextNode(m.short.replace(" (suspected)", "")));
        vals[k] = el("span", { "class": "ro-val num" }); cell.appendChild(name); cell.appendChild(vals[k]); readout.appendChild(cell);
        if (i === 0 || M[keys[i - 1]].domain !== m.domain) {
          var group = el("div", { "class": "rowgroup" }); group.appendChild(swatch(m.domain)); group.appendChild(document.createTextNode(DOMAIN[m.domain].name)); rows.appendChild(group);
        }
        var label = el("div", { "class": "chart-title rowlabel" }), left = el("span", { "class": "rowname" }), meta = el("span", { "class": "rowmeta" });
        left.appendChild(el("span", { "class": "dot", style: "background:" + m.color })); left.appendChild(document.createTextNode(m.short + ", " + GRAIN[m.data.grain].every));
        meta.appendChild(document.createTextNode("Data to " + f.to + " · ")); meta.appendChild(sourceLink(f.src, f.src.who));
        label.appendChild(left); label.appendChild(meta);
        rows.appendChild(label); rows.appendChild(hosts[i]);
      });
      function idle() {
        when.textContent = "Point at a chart to read every measure for that date."; when.classList.add("idle");
        keys.forEach(function (k) { vals[k].textContent = ""; });
      }
      redraws.push(function () {
        span.textContent = rangeWords() + ".";
        var charts = [], group = {
          hover: function (t) {
            var day = Math.floor(t / DAY) * DAY;
            when.textContent = periodLabel(day - ((new Date(day).getUTCDay() + 6) % 7) * DAY, "week"); when.classList.remove("idle");
            charts.forEach(function (c, i) {
              var p = c.setHover(t, false), v = vals[keys[i]]; v.textContent = "";
              if (!p) return;
              v.appendChild(document.createTextNode(fmt(p[1])));
              if (c.measure.data.grain !== "week") v.appendChild(el("small", null, " in " + periodLabel(p[0], c.measure.data.grain)));
            });
          },
          leave: function () { charts.forEach(function (c) { c.clear(); }); idle(); }
        };
        keys.forEach(function (k, i) {
          var end = i === keys.length - 1;
          charts.push(timeChart(hosts[i], M[k], { height: i === 0 ? 108 : end ? 112 : 88, domain: rangeDomain(), showX: i === 0 ? "top" : end, group: group, typical: state.typical }));
        });
        idle();
      });
      var pend = section(panel, "Events", null);
      pendingList(pend, [["None recorded yet", "Site openings and policy changes will be marked here once they are collected."]]);
    },
    about: function (panel) {
      var sec = section(panel, "About these data", "The organizations below published everything in this report. CANASK collects it on a schedule and shows it unchanged.");
      // [what it is used for, a measure or {src, to: the one period a neighbourhood table covers}]
      var used = R.about.map(function (u) {
        return [u.label, u.measure ? M[u.measure] : { src: u.src, to: capital((layerOf(u.layer) || {}).period) }];
      }).filter(function (u) { return u[1]; });
      var wrap = el("div", { "class": "tablewrap" }), table = el("table", { "class": "about" }), hr = el("tr");
      ["Used for", "Published by", "How often", "Data to", "Last checked"].forEach(function (h) { hr.appendChild(el("th", { scope: "col" }, h)); });
      var thead = el("thead"); thead.appendChild(hr); table.appendChild(thead);
      var tb = el("tbody");
      used.forEach(function (u) {
        var src = SRC[u[1].src], tr = el("tr"), pub = el("td");
        tr.appendChild(el("td", null, u[0]));
        pub.appendChild(el("b", null, src.who)); pub.appendChild(sourceLink(src, src.what));
        if (src.via && src.via !== src.who) pub.appendChild(el("small", null, "on " + src.via)); tr.appendChild(pub);
        tr.appendChild(el("td", null, src.cadence));
        tr.appendChild(el("td", { "class": "nowrap" }, u[1].to || freshness(u[1]).to.replace("week of ", "")));
        tr.appendChild(el("td", { "class": "nowrap" }, longDate(src.checked)));
        tb.appendChild(tr);
      });
      table.appendChild(tb); wrap.appendChild(table); sec.appendChild(wrap);
      sec.appendChild(el("p", { "class": "hint wide" }, '"Data to" is the last period the source has published. "Last checked" is when we last looked for something newer.'));

      var cite = section(panel, "How to cite", "If you use a figure from this report, cite the organization that published it.");
      var ul = el("ul", { "class": "cites" }), seen = {};
      used.forEach(function (u) {
        var src = SRC[u[1].src]; if (seen[src.url]) return; seen[src.url] = 1;
        var li = el("li");
        li.appendChild(document.createTextNode(src.who + ". "));
        li.appendChild(el("i", null, src.what));
        li.appendChild(document.createTextNode(" [data set]. " + (src.via && src.via !== src.who ? src.via + ". " : "") + "Retrieved " + longDate(src.checked) + ", from "));
        li.appendChild(sourceLink(src, src.url.replace(/^https:\/\//, ""))); ul.appendChild(li);
      });
      cite.appendChild(ul);
      ITEMS.note(cite, { strong: "Disclaimer. ", text: R.disclaimer });
    }
  };

  function drawAll() { redraws.forEach(function (fn) { fn(); }); }
  function showTab(key) {
    state.tab = key; redraws = []; state.hoverMonth = null;
    root.querySelectorAll(".tab").forEach(function (t) { var on = t.dataset.tab === key; t.setAttribute("aria-selected", String(on)); t.tabIndex = on ? 0 : -1; });
    var panel = $("tabpanel"); panel.textContent = ""; panel.setAttribute("aria-labelledby", "muni-tab-" + key);
    if (builders[key]) builders[key](panel); else dataTab(tabOf(key), panel);
    drawAll();
    if (state.follow && TAB_LAYER[key] != null && TAB_LAYER[key] !== state.layer) setLayer(TAB_LAYER[key]);
    syncMapButtons();
  }
  /* Rebuild the open tab in place (a control changed what it says), keeping the reader's position. */
  function refreshTab(focusSelector) {
    // On a narrow screen the page itself scrolls (the site's #content-div), not the pane.
    var pane = $("pane"), top = pane.scrollTop, page = document.getElementById("content-div"), pageTop = page ? page.scrollTop : 0;
    showTab(state.tab);
    pane.scrollTop = top; if (page) page.scrollTop = pageTop;
    var node = focusSelector && $("tabpanel").querySelector(focusSelector);
    if (node) node.focus({ preventScroll: true });
  }
  function syncMapButtons() {
    root.querySelectorAll(".mapbtn").forEach(function (b) {
      var on = b.dataset.maplayer === state.layer;
      b.setAttribute("aria-pressed", String(on)); b.textContent = on ? "On the map" : "Show on the map";
    });
  }

  function crumbs() {
    var nav = el("nav", { "class": "crumbs", "aria-label": "Where you are" });
    function add(label, key, current) {
      if (nav.childNodes.length) nav.appendChild(el("span", { "aria-hidden": "true" }, "›"));
      if (current) nav.appendChild(el("span", { "aria-current": "page" }, label));
      else { var b = el("button", { type: "button" }, label); b.addEventListener("click", function () { go(key); }); nav.appendChild(b); }
    }
    add("Canada", "map", state.level === "canada");
    if (state.province) add(state.province.name, state.province.slug, state.level === "province");
    if (state.city) add(state.city.name, state.city.id, true);
    return nav;
  }
  function listOf(names) { return names.length < 2 ? names.join("") : names.slice(0, -1).join(", ") + " and " + names[names.length - 1]; }
  function placeRow(city) {
    var planned = city.status !== "report";
    var b = el("button", { type: "button", "class": "place" }); if (planned) b.setAttribute("disabled", "");
    var left = el("div"); left.appendChild(el("strong", null, city.name));
    // "waiting": this reader may open the report, but not all of its sources are published yet.
    var line = city.status === "waiting" ? "Not ready yet." + (city.waiting.length ? " Waiting for " + listOf(city.waiting) + "." : "")
      : planned ? "Planned. We have not collected any data yet." : D.reports[city.id].summary;
    left.appendChild(el("span", { style: "display:block" }, line));
    b.appendChild(left); if (!planned) b.appendChild(el("span", { "class": "go" }, "Open report"));
    b.addEventListener("click", function () { goCity(city); });
    return b;
  }
  var headWatch = null;
  function renderPane() {
    var inner = $("pane-inner"); inner.textContent = ""; redraws = [];
    if (state.level === "city") {
      var head = el("header", { "class": "report-head" });
      head.appendChild(crumbs()); head.appendChild(el("h1", null, state.city.name));
      var tabs = el("div", { "class": "tabs", role: "tablist", "aria-label": "Report sections" });
      TABS.forEach(function (t) {
        var b = el("button", { type: "button", "class": "tab", role: "tab", id: "muni-tab-" + t[0], "data-tab": t[0], "aria-controls": "muni-tabpanel" });
        if (t[2]) b.appendChild(swatch(t[2]));
        b.appendChild(document.createTextNode(t[1]));
        b.addEventListener("click", function () { showTab(t[0]); });
        tabs.appendChild(b);
      });
      tabs.addEventListener("keydown", function (evt) {
        var i = TABS.findIndex(function (t) { return t[0] === state.tab; });
        if (evt.key === "ArrowRight") i = (i + 1) % TABS.length; else if (evt.key === "ArrowLeft") i = (i + TABS.length - 1) % TABS.length; else return;
        showTab(TABS[i][0]); $("tab-" + TABS[i][0]).focus();
      });
      head.appendChild(tabs); inner.appendChild(head);
      if (headWatch) headWatch.disconnect();
      headWatch = observe(head, function () { $("pane").style.setProperty("--head-h", head.offsetHeight + "px"); });
      inner.appendChild(el("div", { "class": "panel", id: "muni-tabpanel", role: "tabpanel", tabindex: "0" }));
      showTab(state.tab);
      return;
    }
    var box = el("div", { "class": "index" });
    box.appendChild(crumbs());
    if (state.level === "canada") {
      box.appendChild(el("h1", null, "Municipal reports"));
      box.appendChild(el("p", { "class": "lede" }, "Each city report puts the published figures on the drug supply, overdose harms and the local response on one page. Choose a province on the map, or a city below."));
      withCities.forEach(function (p) {
        var g = el("div", { "class": "place-group" }), h = el("h2", null, p.name), ul = el("ul", { "class": "place-list" });
        p.cities.forEach(function (c) { var li = el("li"); li.appendChild(placeRow(c)); ul.appendChild(li); });
        g.appendChild(h); g.appendChild(ul); box.appendChild(g);
      });
      box.appendChild(el("p", { "class": "hint" }, "Provinces without a city report are shown in a lighter shade and cannot be selected."));
    } else {
      box.appendChild(el("h1", null, state.province.name));
      box.appendChild(el("p", { "class": "lede" }, state.province.cities.length === 1 ? "One city in " + state.province.name + " has a report." : state.province.cities.length + " cities in " + state.province.name + " have a report."));
      var ul = el("ul", { "class": "place-list" });
      state.province.cities.forEach(function (c) { var li = el("li"); li.appendChild(placeRow(c)); ul.appendChild(li); });
      box.appendChild(ul);
    }
    inner.appendChild(box);
  }

  /* ------------------------------------------------------------------ map --------------------- */
  var mapbox = $("mapbox"), mapSvg = $("map"), world = $("world"), provsG = $("provs"), hoodsG = $("hoods"), markersBox = $("markers"), lastTurn = "";
  mapSvg.setAttribute("preserveAspectRatio", "none");
  var cur = Object.assign({}, D.canada), anim = null, hoodEls = {}, provEls = {};
  D.provinces.forEach(function (p) {
    var node = svg("path", { d: p.d, "class": "prov" + (p.cities.length ? " has" : "") });
    if (p.cities.length) {
      node.addEventListener("click", function () { if (state.level !== "city") go(p.slug); });
      node.addEventListener("pointerenter", function () { if (state.level !== "city") provHover.setAttribute("d", p.d); });
      node.addEventListener("pointerleave", function () { provHover.removeAttribute("d"); });
    }
    provsG.appendChild(node); provEls[p.code] = node;
  });
  // Neighbouring provinces share a border, and whichever is drawn later paints over it. The
  // outline of the current province and of the one under the pointer are therefore separate
  // paths drawn on top of every province, so the whole outline shows.
  var provCurrent = svg("path", { "class": "prov-line current" }), provHover = svg("path", { "class": "prov-line hover" });
  provsG.appendChild(provCurrent); provsG.appendChild(provHover);
  Object.keys(D.reports).forEach(function (cityId) {
    function here() { return state.level === "city" && state.city.id === cityId; }
    hoodEls[cityId] = {};
    (D.hoods[cityId] || []).forEach(function (n) {
      var node = svg("path", { d: n.d, "class": "hood" });
      node.addEventListener("pointermove", function (evt) { if (here()) hoodTip(n, evt); });
      node.addEventListener("pointerenter", function () { if (here()) hoodHover.setAttribute("d", n.d); });
      node.addEventListener("pointerleave", function () { hoodHover.removeAttribute("d"); $("maptip").classList.remove("on"); });
      node.addEventListener("click", function () { if (here() && !dragged) pick(n.id); });
      hoodsG.appendChild(node); hoodEls[cityId][n.id] = node;
    });
  });
  function els() { return hoodEls[state.city.id] || {}; }
  // The same for neighbourhoods: the selected one and the one under the pointer get their outline
  // from a path drawn above all of them, so no neighbour covers part of it.
  var hoodSel = svg("path", { "class": "hood-line sel" }), hoodHover = svg("path", { "class": "hood-line hover" });
  hoodsG.appendChild(hoodSel); hoodsG.appendChild(hoodHover);
  var plabelEls = {};
  D.provinces.forEach(function (p) {
    if (!p.cities.length) return;
    var node = el("span", { "class": "plabel", "aria-hidden": "true" }, p.name); markersBox.appendChild(node); plabelEls[p.code] = node;
  });
  var markerEls = {};
  D.cities.forEach(function (c) {
    var planned = c.status !== "report", why = c.status === "waiting" ? "not ready yet" : "planned";
    var b = el("button", { type: "button", "class": "marker" + (planned ? " planned" : ""), "aria-label": planned ? c.name + ", " + why : "Open the " + c.name + " report" });
    if (planned) b.setAttribute("aria-disabled", "true");
    b.appendChild(el("i")); b.appendChild(el("span", null, planned ? c.name + " · " + why : c.name));
    b.addEventListener("click", function () { if (!planned) goCity(c); });
    markersBox.appendChild(b); markerEls[c.id] = b;
  });

  function size() { return { W: mapbox.clientWidth || 1, H: mapbox.clientHeight || 1 }; }
  function scale(v, s) { return Math.min(s.W / v.w, s.H / v.h); }
  function render() {
    var s = size(), k = scale(cur, s), a = cur.rot * Math.PI / 180, cos = Math.cos(a), sin = Math.sin(a);
    // The camera is the SVG's viewBox, and the rotation is a CSS rotation of the whole SVG element,
    // which is drawn large enough to still cover the box when turned. Nothing inside the SVG has a
    // transform that changes. A scale() or rotate() that changed on a group made Firefox treat the
    // group as an animated layer: it drew the map small, stretched it, and only redrew it sharp
    // some time after the movement stopped.
    var bw = s.W * Math.abs(cos) + s.H * Math.abs(sin), bh = s.W * Math.abs(sin) + s.H * Math.abs(cos);
    mapSvg.setAttribute("viewBox", (cur.cx - bw / (2 * k)) + " " + (cur.cy - bh / (2 * k)) + " " + bw / k + " " + bh / k);
    mapSvg.style.width = bw + "px"; mapSvg.style.height = bh + "px";
    mapSvg.style.left = (s.W - bw) / 2 + "px"; mapSvg.style.top = (s.H - bh) / 2 + "px";
    var turn = cur.rot ? "rotate(" + cur.rot + "deg)" : "";
    if (turn !== lastTurn) { mapSvg.style.transform = turn; lastTurn = turn; }
    $("hatch").setAttribute("patternTransform", "rotate(" + (-cur.rot) + ") scale(" + 1 / k + ")");
    var near = Math.max(0, Math.min(1, (700 - cur.w) / 450));          // 0 far away, 1 once the city fills the view
    hoodsG.setAttribute("opacity", near.toFixed(3));
    hoodsG.style.pointerEvents = near > 0.9 ? "auto" : "none";
    provsG.style.strokeOpacity = (1 - near).toFixed(3);
    D.provinces.forEach(function (p) {
      var node = plabelEls[p.code]; if (!node) return;
      var px = p.view.cx - cur.cx, py = p.view.cy - cur.cy;
      node.style.left = (s.W / 2 + k * (px * cos - py * sin)) + "px"; node.style.top = (s.H / 2 + k * (px * sin + py * cos)) + "px";
      node.hidden = cur.w < 3200;
    });
    D.cities.forEach(function (c) {
      var dx = c.xy[0] - cur.cx, dy = c.xy[1] - cur.cy, node = markerEls[c.id];
      node.style.left = (s.W / 2 + k * (dx * cos - dy * sin)) + "px"; node.style.top = (s.H / 2 + k * (dx * sin + dy * cos)) + "px";
      node.hidden = near > 0.5;
      node.classList.toggle("dotonly", cur.w > 3200);
    });
  }
  function ease(t) { return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; }
  function flyTo(target, ms, done) {
    if (anim) cancelAnimationFrame(anim);
    if (reduceMotion || !ms) { cur = Object.assign({}, target); render(); if (done) done(); return; }
    var from = Object.assign({}, cur), t0 = performance.now();
    (function frame(now) {
      var u = Math.min(1, (now - t0) / ms), e = ease(u);
      var w = from.w * Math.pow(target.w / from.w, e), h = from.h * Math.pow(target.h / from.h, e);
      // move the centre in step with the zoom, so the destination stays put on screen as it grows
      var f = Math.abs(from.w - target.w) > 1e-6 ? (w - target.w) / (from.w - target.w) : 1 - e;
      cur = { w: w, h: h, cx: target.cx + (from.cx - target.cx) * f, cy: target.cy + (from.cy - target.cy) * f, rot: from.rot + (target.rot - from.rot) * e };
      render();
      if (u < 1) anim = requestAnimationFrame(frame); else { anim = null; if (done) done(); }
    })(t0);
  }
  observe(mapbox, function () { render(); });

  /* ---- neighbourhood layers. A layer is read through a "basis" (rate or count, where the source
     gives both) and, for a layer that is a monthly series, a period. ---- */
  var periodCache = {}, classCache = {};
  function monthName(mk) { return periodLabel(parsePeriod(mk).t, "month"); }
  /* The months a layer added up here covers: those of the monthly measure it belongs to, else the
     list the layer came with (every month it covers, also one in which no neighbourhood had any). */
  function layerMonths(l) {
    var own = Object.keys(M).map(function (k) { return M[k]; }).filter(function (m) { return m.layer === l.key && m.data.grain === "month"; })[0];
    return own ? own.data.pts.map(function (p) { return monthKey(p[0]); }) : l.months || Object.keys(monthsBy[l.key] || {}).sort();
  }
  /* The periods a timed layer can be read for. A layer the server adds up (one with a floor, so
     its small counts never reach the page) comes with them, each with its values; otherwise they
     are cut from the layer's months here. The keys are the same either way. */
  function periodsOf(l) {
    if (l.periods) return l.periods;
    if (periodCache[l.key]) return periodCache[l.key];
    var months = layerMonths(l), years = {};
    var list = [12, 3, 1].map(function (n) {
      var ms = months.slice(-n);
      return { key: "last" + n, months: ms, label: n === 1 ? monthName(ms[0]) : monthName(ms[0]) + " to " + monthName(ms[ms.length - 1]), option: n === 1 ? "Latest month" : "Latest " + n + " months" };
    });
    months.forEach(function (mk) { (years[mk.slice(0, 4)] = years[mk.slice(0, 4)] || []).push(mk); });
    // Only the newest year is still filling up; an earlier year with months missing is "in part"
    // (the same words as the server's, municipal._periods).
    var newest = months.length ? months[months.length - 1].slice(0, 4) : "";
    Object.keys(years).sort().reverse().forEach(function (y) {
      var ms = years[y], part = ms.length < 12;
      list.push({ key: y, months: ms, label: part ? (ms.length === 1 ? monthName(ms[0]) : monthName(ms[0]) + " to " + monthName(ms[ms.length - 1])) : y,
        option: part ? (y === newest ? y + " so far" : y + ", in part") : y });
    });
    return (periodCache[l.key] = list);
  }
  function periodNow(l) {
    if (state.hoverMonth && !l.periods) return { months: [state.hoverMonth], label: monthName(state.hoverMonth), hover: true };
    var list = periodsOf(l);
    return list.filter(function (p) { return p.key === state.period; })[0] || list[0];
  }
  function layerOf(key) { return R.layers.filter(function (l) { return l.key === key; })[0] || null; }
  function basisOf(l) { return l.bases[state.basis[l.key] || 0]; }
  function layerPeriod(l) { return l.timed ? periodNow(l).label : l.period; }
  /* A period shown on its own, not inside a sentence ("latest 12 months" -> "Latest 12 months"). */
  function capital(text) { return text ? text.charAt(0).toUpperCase() + text.slice(1) : text; }
  /* A figure that is held back: by the source, or by this page for a layer with a floor. */
  function heldBack(l) { return l.floor ? "Fewer than " + l.floor : "Not published"; }
  /* {neighbourhood id: value or null} for a layer as it is being read now */
  function layerValues(l) {
    var out = {}, bi = state.basis[l.key] || 0;
    if (l.periods) {
      var given = periodNow(l).values;   // a neighbourhood that is not listed had none
      HOODS.forEach(function (n) { out[n.id] = given[n.id] === undefined ? 0 : given[n.id][bi]; });
    } else if (l.timed) {
      var by = monthsBy[l.key] || {}, months = periodNow(l).months, per = basisOf(l).key === "permonth" ? months.length : 1;
      HOODS.forEach(function (n) {
        var sum = months.reduce(function (a, mk) { return a + ((by[mk] || {})[n.id] || 0); }, 0);
        out[n.id] = per === 1 ? sum : Math.round(sum / per * 10) / 10;
      });
    } else {
      Object.keys(l.values).forEach(function (id) { out[id] = l.values[id][bi]; });
    }
    return out;
  }
  function rampOf(l) { var r = DOMAIN[l.domain].ramp; return [1, 2, 3, 4, 5].map(function (i) { return "var(--" + r + "-" + i + ")"; }); }
  function classify(list, RAMP) {
    var vals = list.filter(function (v) { return v != null; }).sort(function (a, b) { return a - b; });
    // Counts with many zeros get a class of their own for zero, then quartiles of the rest;
    // otherwise quintiles. Either way: five classes at most, breaks on whole numbers.
    var zeros = vals[0] === 0 && vals.filter(function (v) { return v === 0; }).length > vals.length * 0.1;
    var pool = zeros ? vals.filter(function (v) { return v > 0; }) : vals;
    // The class for zero ends at 1 for counts. Where a figure can lie between 0 and 1 (an average
    // per month), it ends at the smallest figure above zero, so that only a true zero is "none".
    var fine = zeros && pool.length > 0 && pool[0] < 1;
    var breaks = zeros ? [fine ? pool[0] : 1] : [];
    if (pool.length) (zeros ? [0.25, 0.5, 0.75] : [0.2, 0.4, 0.6, 0.8]).forEach(function (q) {
      var b = Math.round(pool[Math.floor(q * (pool.length - 1))]);
      if (b > pool[0] && breaks.indexOf(b) < 0) breaks.push(b);
    });
    var n = breaks.length + 1;
    var colors = breaks.concat([0]).map(function (_, i) { return RAMP[n === 1 ? 2 : Math.round(i * 4 / (n - 1))]; });
    // `none`: the lowest class holds the zeros and nothing else, so it can be called "none".
    var none = breaks.length > 0 && vals[0] === 0 && !vals.some(function (v) { return v > 0 && v < breaks[0]; });
    return { breaks: breaks, colors: colors, none: none, fine: fine, of: function (v) { var i = 0; while (i < breaks.length && v >= breaks[i]) i++; return i; } };
  }
  /* What a class of the scale is called. Counts are whole, so a class is "3 to 5"; on a scale
     with figures between 0 and 1 (`fine`) a class runs up to its upper break: "1 to under 3". */
  function classLabel(c, i, lo, hi) {
    if (lo === null) return hi === null ? "all" : c.none ? "none" : "under " + fmt(hi);
    if (c.fine) return i === 1 ? (hi === null ? "more than 0" : "under " + fmt(hi)) : hi === null ? fmt(lo) + "+" : fmt(lo) + " to under " + fmt(hi);
    return hi === null ? fmt(lo) + "+" : hi - 1 === lo ? fmt(lo) : fmt(lo) + " to " + fmt(hi - 1);
  }
  // One scale for every single month, so the colours mean the same thing as the chart is scrubbed.
  function monthClassesOf(l) {
    if (classCache[l.key]) return classCache[l.key];
    var all = [], by = monthsBy[l.key] || {};
    layerMonths(l).forEach(function (mk) { HOODS.forEach(function (n) { all.push((by[mk] || {})[n.id] || 0); }); });
    return (classCache[l.key] = classify(all, rampOf(l)));
  }
  function valuesList(vals) { return HOODS.map(function (n) { return vals[n.id] == null ? null : vals[n.id]; }); }

  /* light = only the fills and the legend changed (a month under the pointer), not the lists. */
  function paintLayer(light) {
    var l = layerOf(state.layer), legend = $("legend");
    $("layer").value = state.layer;
    legend.textContent = "";
    $("basis").textContent = ""; $("mapopts").hidden = !l;
    if (!l) {
      HOODS.forEach(function (n) { els()[n.id].setAttribute("fill", "var(--c-hood-plain)"); });
      legend.appendChild(el("div", { "class": "legend-title" }, "Nothing on this tab is published by neighbourhood. The figures are for " + state.city.name + " as a whole."));
      $("ranked").hidden = true; showPicked(); return;
    }
    // The period is a choice only where the source publishes more than one; otherwise it is stated.
    $("period").hidden = !l.timed; $("periodfixed").hidden = !!l.timed;
    if (l.timed && !light) {   // the legend states the dates
      var select = $("period"), now = periodNow(l).key; select.textContent = "";
      periodsOf(l).forEach(function (p) { select.appendChild(el("option", { value: p.key }, p.option)); });
      select.value = now;
    }
    if (!l.timed) {
      var fixed = $("periodfixed"); fixed.textContent = "";
      fixed.appendChild(document.createTextNode(capital(l.period))); fixed.appendChild(el("small", null, "the only period published"));
    }
    $("basisbox").hidden = l.bases.length < 2;
    if (l.bases.length > 1) $("basis").appendChild(segment("Show as", l.bases.map(function (b, i) { return [String(i), b.label]; }), String(state.basis[l.key] || 0), function (v) { state.basis[l.key] = +v; paintLayer(); }));
    var single = l.timed && !l.periods && state.hoverMonth && basisOf(l).key !== "permonth";
    var vals = layerValues(l), c = single ? monthClassesOf(l) : classify(valuesList(vals), rampOf(l)), unit = basisOf(l).unit;
    HOODS.forEach(function (n) { var v = vals[n.id]; els()[n.id].setAttribute("fill", v != null ? c.colors[c.of(v)] : "url(#muni-hatch)"); });
    var title = el("div", { "class": "legend-title" });
    title.appendChild(el("b", null, unit.charAt(0).toUpperCase() + unit.slice(1))); title.appendChild(document.createTextNode(", " + layerPeriod(l)));
    if (state.hoverMonth) title.appendChild(el("span", { "class": "muted" }, " (the month under the pointer)"));
    legend.appendChild(title);
    var bar = el("div", { "class": "scale" });
    c.colors.forEach(function (col, i) {
      var cell = el("div"), lo = i === 0 ? null : c.breaks[i - 1], hi = i < c.breaks.length ? c.breaks[i] : null;
      if (lo === 1 && l.floor) lo = l.floor;   // nothing between 1 and the floor is ever shown
      cell.appendChild(el("i", { style: "background:" + col }));
      cell.appendChild(document.createTextNode(classLabel(c, i, lo, hi)));
      bar.appendChild(cell);
    });
    legend.appendChild(bar);
    if (HOODS.some(function (n) { return vals[n.id] == null; })) {
      var none = el("div", { "class": "legend-none" }); none.appendChild(el("span", { "class": "sw hatch" })); none.appendChild(document.createTextNode(heldBack(l)));
      legend.appendChild(none);
    }
    var src = el("div", { "class": "legend-src" });
    src.appendChild(document.createTextNode("Source: ")); src.appendChild(sourceLink(SRC[l.src])); src.appendChild(document.createTextNode(". Last checked " + longDate(SRC[l.src].checked) + "."));
    legend.appendChild(src);
    if (light) return;
    var ranked = HOODS.map(function (n) { return { n: n, v: vals[n.id] }; }).filter(function (r) { return r.v != null; }).sort(function (a, b) { return b.v - a.v; });
    var ol = $("ranklist"); ol.textContent = "";
    ranked.forEach(function (r) {
      var li = el("li"), b = el("button", { type: "button" });
      b.appendChild(el("span", null, r.n.name)); b.appendChild(el("span", { "class": "num muted" }, fmt(r.v)));
      b.addEventListener("click", function () { pick(r.n.id, true); }); li.appendChild(b); ol.appendChild(li);
    });
    $("ranked").hidden = false;
    $("ranked").querySelector("summary").textContent = "All " + ranked.length + " neighbourhoods with a figure, highest first";
    showPicked();
  }
  function setLayer(key) { state.layer = key; state.hoverMonth = null; paintLayer(); syncMapButtons(); }
  function pickedHood() { return HOODS.filter(function (o) { return o.id === state.picked; })[0] || null; }
  function hoodTip(n, evt) {
    var tip = $("maptip"), l = layerOf(state.layer), r = mapbox.getBoundingClientRect();
    tip.textContent = ""; tip.appendChild(el("b", null, n.name));
    if (l) { var v = layerValues(l)[n.id]; tip.appendChild(document.createTextNode(v == null ? heldBack(l) + (l.floor ? " " + basisOf(l).unit + ", " + layerPeriod(l) + "." : " for this neighbourhood.") : fmt(v) + " " + basisOf(l).unit + ", " + layerPeriod(l) + ".")); }
    else tip.appendChild(document.createTextNode("Select to see its figures."));
    var x = evt.clientX - r.left + 14, y = evt.clientY - r.top + 14;
    tip.style.left = Math.min(x, r.width - 250) + "px"; tip.style.top = Math.min(y, r.height - 70) + "px";
    tip.classList.add("on");
  }
  /* The selected neighbourhood, read through every layer at once: its figure and where it ranks. */
  function showPicked() {
    var box = $("picked"), cur = layerOf(state.layer), n = pickedHood(); box.textContent = "";
    if (!n) { box.appendChild(el("span", { "class": "muted" }, "Select a neighbourhood to see all of its figures. " + (cur ? cur.note : ""))); return; }
    var head = el("div", { "class": "picked-head" }); head.appendChild(el("b", null, n.name));
    var clear = el("button", { type: "button", "class": "linkbtn" }, "Clear"); clear.addEventListener("click", function () { pick(n.id); });
    head.appendChild(clear); box.appendChild(head);
    var dl = el("dl", { "class": "profile" });
    R.layers.forEach(function (l) {
      var vals = layerValues(l), v = vals[n.id], dt = el("dt", l === cur ? { "class": "current" } : null, l.short), dd = el("dd");
      if (v == null) dd.appendChild(el("span", { "class": "muted" }, heldBack(l)));
      else {
        var higher = HOODS.filter(function (o) { return vals[o.id] != null && vals[o.id] > v; }).length, total = HOODS.filter(function (o) { return vals[o.id] != null; }).length;
        dd.appendChild(el("b", { "class": "num" }, fmt(v))); dd.appendChild(document.createTextNode(" " + basisOf(l).unit));
        dd.appendChild(el("small", null, (v === 0 && l.timed ? "None recorded" : ordinal(higher + 1) + " highest of " + total) + " \u00b7 " + layerPeriod(l)));
      }
      dl.appendChild(dt); dl.appendChild(dd);
    });
    box.appendChild(dl);
  }
  function pick(id, center) {
    state.picked = state.picked === id && !center ? null : id;
    if (state.picked != null && els()[state.picked]) hoodSel.setAttribute("d", els()[state.picked].getAttribute("d")); else hoodSel.removeAttribute("d");
    if (state.picked != null) {
      if (center) { var n = pickedHood(); flyTo(Object.assign({}, cur, { cx: n.c[0], cy: n.c[1] }), 450); }
    }
    showPicked();
    if (state.level === "city" && tabHolds(state.tab, "hood_chart")) refreshTab();   // its neighbourhood chart follows the selection
  }
  $("layer").addEventListener("change", function () { setLayer(this.value); });
  $("period").addEventListener("change", function () { state.period = this.value; paintLayer(); });
  $("follow").addEventListener("change", function () {
    state.follow = this.checked;
    if (state.follow && TAB_LAYER[state.tab] != null) setLayer(TAB_LAYER[state.tab]);
  });

  function setExtentButtons(which) { root.querySelectorAll("[data-extent]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.extent === which)); }); }
  function setExtent(which, ms) {
    state.extent = which; setExtentButtons(which);
    flyTo(state.city.views[which], ms == null ? 600 : ms);
  }
  root.querySelectorAll("[data-extent]").forEach(function (b) { b.addEventListener("click", function () { setExtent(b.dataset.extent); }); });
  function offPreset() { root.querySelectorAll("[data-extent]").forEach(function (b) { b.setAttribute("aria-pressed", "false"); }); }
  function zoomBy(f) {
    offPreset();
    var whole = state.city.views.whole, w = Math.max(3, Math.min(whole.w * 1.4, cur.w * f));
    flyTo(Object.assign({}, cur, { w: w, h: cur.h * (w / cur.w) }), 260);
  }
  $("zin").addEventListener("click", function () { zoomBy(1 / 1.6); });
  $("zout").addEventListener("click", function () { zoomBy(1.6); });
  var drag = null, dragged = false;
  mapbox.addEventListener("pointerdown", function (evt) {
    if (state.level !== "city" || evt.target.closest("button, .legend, .mapctl")) return;
    drag = { x: evt.clientX, y: evt.clientY }; dragged = false;
  });
  window.addEventListener("pointermove", function (evt) {
    if (!drag) return;
    if (!root.isConnected) { stop(); return; }
    var sx = evt.clientX - drag.x, sy = evt.clientY - drag.y;
    if (!dragged && Math.abs(sx) + Math.abs(sy) < 4) return;
    if (!dragged) offPreset();
    dragged = true; drag = { x: evt.clientX, y: evt.clientY };
    var k = scale(cur, size()), a = cur.rot * Math.PI / 180, cos = Math.cos(a), sin = Math.sin(a), rx = sx / k, ry = sy / k;
    cur.cx -= rx * cos + ry * sin; cur.cy -= -rx * sin + ry * cos; render();
  }, listen);
  window.addEventListener("pointerup", function () { drag = null; setTimeout(function () { dragged = false; }, 0); }, listen);

  /* ------------------------------------------------------------------ routing ----------------- */
  function mapWidth() {
    var stage = $("stage"), w = stage.clientWidth - 28;
    if (getComputedStyle(stage).flexDirection !== "row") return null;   // stacked (narrow screens): the stylesheet sizes the map
    return state.level === "city" ? Math.round(Math.max(340, Math.min(480, w * 0.34))) : Math.round(Math.max(360, w - 356));
  }
  function applyLayout() {
    var w = mapWidth(), card = root.querySelector(".mapcard");
    if (w === null) card.style.removeProperty("--mapw"); else card.style.setProperty("--mapw", w + "px");
  }
  window.addEventListener("resize", function () {
    if (!root.isConnected) { stop(); return; }
    applyLayout(); clearTimeout(applyLayout.t); applyLayout.t = setTimeout(drawAll, 160);
  }, listen);

  function setLevel(next, instant) {
    var was = state.level, deeper = { canada: 0, province: 1, city: 2 };
    state.level = next.level; state.province = next.province || null; state.city = next.city || null;
    if (state.city) useCity(state.city);
    $("stage").dataset.level = state.level;
    $("map").setAttribute("class", "lvl-" + state.level);
    if (state.province && state.level !== "city") provCurrent.setAttribute("d", state.province.d); else provCurrent.removeAttribute("d");
    provHover.removeAttribute("d");
    var city = state.level === "city";
    $("map-title").textContent = city ? state.city.name + " neighbourhoods" : state.level === "province" ? state.province.name : "Canada";
    $("map").setAttribute("aria-label", city ? "Map of " + state.city.name + " by neighbourhood. The ranked list under the map gives the same figures." : "Map of " + (state.province ? state.province.name : "Canada") + ". Use the list beside the map to choose a place.");
    ["layerpick", "followbox", "mapopts", "mapctl", "map-foot"].forEach(function (id) { if (city) $(id).removeAttribute("hidden"); else $(id).setAttribute("hidden", ""); });
    var paneSwap = (was === "city") !== city, pane = $("pane");
    if (paneSwap && !instant && !reduceMotion) {
      pane.classList.add("swapping");
      setTimeout(function () { renderPane(); pane.scrollTop = 0; pane.classList.remove("swapping"); }, 380);
    } else { renderPane(); pane.scrollTop = 0; }
    applyLayout();
    if (city) { paintLayer(); setExtentButtons(state.extent); }
    var target = city ? state.city.views[state.extent] : state.level === "province" ? state.province.view : D.canada;
    var far = Math.abs(deeper[was] - deeper[state.level]) > 1;
    flyTo(target, instant ? 0 : far ? 1300 : city || was === "city" ? 1000 : 800);
  }
  /* The address. An HTMX arrival runs this script about a second before HTMX changes the address
     (the menu links swap with a delay), so until the address is this page's the place comes from
     the server's config and nothing is written. claim() then marks the entry as ours: HTMX only
     restores entries it made itself, so Back and Forward between places stay with this script. */
  var claimed = false, queued = null;
  function pathOf(key) { return key === "map" ? config.base : config.base + "/" + key; }
  function placeKey() {
    if (!claimed) return config.place || "map";
    return window.location.pathname.slice(config.base.length).replace(/^\/+|\/+$/g, "") || "map";
  }
  function markNav() { if (typeof highlightActiveNav === "function") highlightActiveNav(); }
  function claim() {
    if (claimed || gone.signal.aborted || !root.isConnected) return;
    if (window.location.pathname.indexOf(config.base) !== 0) { setTimeout(claim, 100); return; }
    window.history.replaceState({ muni: true }, "", window.location.pathname + window.location.search);
    claimed = true; markNav();
    if (queued) { var key = queued; queued = null; go(key); }
  }
  function go(key) {
    if (!claimed) { queued = key; return; }
    if (placeKey() === key) return;
    window.history.pushState({ muni: true }, "", pathOf(key)); markNav();
    route(false);
  }
  function route(instant) {
    var key = placeKey();
    if (cityById[key] && cityById[key].status === "report") setLevel({ level: "city", province: provinceByCode[cityById[key].province], city: cityById[key] }, instant);
    else if (provinceBySlug[key] && provinceBySlug[key].cities.length) setLevel({ level: "province", province: provinceBySlug[key] }, instant);
    else setLevel({ level: "canada" }, instant);
  }
  /* Opening a city from further out passes through its province, so Back retraces the zoom. */
  function goCity(city) {
    if (city.status !== "report") return;
    var p = provinceByCode[city.province];
    if (state.level === "canada" && !reduceMotion) {
      go(p.slug);
      setTimeout(function () { if (root.isConnected) go(city.id); }, 900);
    } else go(city.id);
  }
  function stop() {
    gone.abort(); if (anim) cancelAnimationFrame(anim);
    observers.forEach(function (o) { o.disconnect(); });
  }
  applyLayout(); route(true); claim();
  // Nothing animates while the page loads: the map card takes its width at once (see .booting).
  requestAnimationFrame(function () { requestAnimationFrame(function () { root.classList.remove("booting"); }); });
  // Charts depend on the pane's width only; a change in its height (a table opening, the readout
  // filling in) must not redraw them, or a hover would reset itself.
  var paneW = $("pane").clientWidth;
  observe($("pane"), function () {
    var w = $("pane").clientWidth; if (w === paneW) return;
    paneW = w; clearTimeout(drawAll.t); drawAll.t = setTimeout(drawAll, 200);
  });
  return { root: root, route: route, stop: stop };
  }

  return init;
})();
