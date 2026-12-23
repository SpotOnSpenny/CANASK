// The Municipal Reports page script (data_viz/static/js/municipal.js) in jsdom: it draws from
// the map geometry file and the report API, so these tests hand it both and look at the page it
// builds, in the states that are awkward to reach by hand: a reader without access to the
// seized-drug data, a city whose sources are not all published yet, and a failed load.
// The figures here are invented. What the server sends is covered by
// tests/integration/test_municipal_db.py and tests/routes/test_municipal_routes.py.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { loadPage } = require("./dom");

const ROOT = path.join(__dirname, "..", "..", "data_viz");
// The page's own frame, without the Jinja comment and the boot script.
const FRAME = fs.readFileSync(path.join(ROOT, "templates", "v1", "municipal.jinja"), "utf8")
    .replace(/\{#[\s\S]*?#\}/g, "").replace(/<script[\s\S]*<\/script>/, "");
const GEO = JSON.parse(fs.readFileSync(path.join(ROOT, "static", "assets", "municipal_geo.json"), "utf8"));
// Every city's report as the server describes it (measures, tabs, sources, wording), written from
// data_viz/municipal_cities.py by tests/js_fixtures.py and pinned by a Python test.
const PAGES = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures", "municipal_pages.json"), "utf8"));
const HOODS = Object.fromEntries(Object.keys(GEO.hoods).map((city) => [city, GEO.hoods[city].slice(0, 6).map((n) => n.id)]));

function pad(n) { return String(n).padStart(2, "0"); }
function weeks(count, value) {            // `count` Mondays ending 2026-11-16
    const out = [], end = Date.UTC(2026, 10, 16);
    for (let i = count - 1; i >= 0; i--) {
        const d = new Date(end - i * 7 * 86400000);
        out.push([`${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`, value(count - 1 - i)]);
    }
    return out;
}
function months(count, lastYear, lastMonth, value) {
    const out = [];
    for (let i = count - 1; i >= 0; i--) {
        const index = lastYear * 12 + (lastMonth - 1) - i;
        out.push([`${Math.floor(index / 12)}-${pad(index % 12 + 1)}`, value(count - 1 - i)]);
    }
    return out;
}
function quarters(count, value) {
    const out = [];
    for (let i = 0; i < count; i++) out.push([`${2018 + Math.floor(i / 4)}-Q${i % 4 + 1}`, value(i)]);
    return out;
}
const PERIODS = [["last12", "Dec 2025 to Nov 2026", "Latest 12 months"], ["2026", "Jan 2026 to Nov 2026", "2026 so far"], ["2025", "2025", "2025"]];

// A ready report for `city`: its real description with invented figures behind every series,
// layer and breakdown it names.
// `floor` gives the city's monthly layers a floor, which no city has today: the page still supports one.
function report(city = "ottawa", { das = true, floor = 0 } = {}) {
    const page = PAGES[city], hoods = HOODS[city];
    const series = {};
    Object.entries(page.series).forEach(([key, grain], n) => {
        series[key] = grain === "week" ? weeks(key === "paramedic_weekly" ? 51 : 120, (i) => 50 + n + (i * 5) % 30)
            : grain === "month" ? months(30, 2026, 6, (i) => 400 + n + 37 * (i % 9))
                : quarters(33, (i) => 10 + n + i % 8);
    });
    const hood_months = {};
    const layers = page.layers.map((layer, n) => {
        const block = { key: layer.key, label: layer.label, short: layer.short, src: layer.src, note: layer.note,
            domain: layer.domain, bases: layer.bases, period: null, values: {} };
        const held = layer.floor || (layer.timed ? floor : 0);
        if (held) {                   // added up on the server: a count under the floor arrives as null
            Object.assign(block, { timed: true, floor: held, periods: PERIODS.map(([key, label, option], p) => ({
                key, label, option, values: Object.fromEntries(hoods.slice(0, 4).map((id, i) => [id, [i === 0 ? null : 20 * i + p + n]])) })) });
        } else if (layer.timed) {     // added up on the page, from every month
            block.timed = true;
            hood_months[layer.key] = Object.fromEntries(months(30, 2026, 6, () => 0).map(([month], i) => [month, hoods.map((id, j) => [id, (i + j) % 7])]));
        } else {                      // the one window the source publishes
            block.period = "2021 to 2025";
            block.values = Object.fromEntries(hoods.map((id, i) => [id, layer.bases.map((b, k) => (i === 0 ? null : 10.5 * i + k))]));
        }
        return block;
    });
    const breakdowns = page.breakdowns.map((b, n) => ({ ...b, periods: PERIODS.map(([key, label, option], p) => ({
        key, label, option, unknown: 7 + p, cells: b.rows.map((_, r) => b.cols.map((__, c) => 10 * (r + 1) + c + p + n)) })) }));
    const checked = (key) => (key === "das" ? "2026-09-08" : "2026-11-23");
    const sources = Object.fromEntries(Object.entries(page.sources).filter(([key]) => das || key !== "das")
        .map(([key, source]) => [key, { ...source, checked: checked(key) }]));
    const payload = { city, name: page.name, ready: true, series, layers, hood_months, breakdowns, sources, das: null,
        ...(das ? page.with_das : page.without_das) };
    if (das) {
        payload.series.das_monthly = months(19, 2026, 5, (i) => 60 + (i * 11) % 50);
        payload.das = { window: ["2025-06-01", "2026-05-31"], samples: 1216, top: [["Cocaine", 471], ["Fentanyl", 75]] };
    }
    return payload;
}

const json = (body, status = 200) => ({ ok: status === 200, status, json: async () => body });

// Loads the page at `place` ("" = the map). `answer` is the report API's body or a status code for
// every city, or {city: body} to give each city its own.
async function open(place, answer, { arriving = false } = {}) {
    const bodies = answer && typeof answer === "object" && !("city" in answer) ? answer : null;
    const cities = bodies ? Object.keys(bodies) : ["ottawa"];
    const url = arriving ? "http://localhost/v1/province/ontario?grain=month"
        : "http://localhost/v1/municipal" + (place ? "/" + place : "");
    const loaded = await loadPage(`<div id="content-div">${FRAME}</div>`, [], { url });
    const { window, recorded, run } = loaded;
    const errors = [];
    window.addEventListener("error", (event) => errors.push(event.error || event.message));
    window.ResizeObserver = class { observe() {} disconnect() {} };
    recorded.respond = async (address) => {
        if (address.endsWith("municipal_geo.json")) return json(GEO);
        if (bodies) return json(bodies[/municipal\/([a-z-]+)\/data$/.exec(address)[1]]);
        return typeof answer === "number" ? json({}, answer) : json(answer);
    };
    run(fs.readFileSync(path.join(ROOT, "static", "js", "municipal.js"), "utf8"), "municipal.js");
    run(`initMunicipal(${JSON.stringify({
        place: place || null, base: "/v1/municipal", geo: "/static/assets/municipal_geo.json",
        cities: Object.fromEntries(cities.map((city) => [city, `/api/v1/municipal/${city}/data`])) })})`);
    await new Promise((resolve) => setTimeout(resolve, 30));   // the two fetches, then the first draw
    const $ = (selector) => window.document.querySelector(selector);
    const all = (selector) => Array.from(window.document.querySelectorAll(selector));
    const tab = (key) => { $(`.tab[data-tab="${key}"]`).click(); return $("#muni-tabpanel").textContent; };
    return { ...loaded, $, all, tab, errors, level: () => $("#muni-stage").dataset.level };
}

test("a city report opens on its overview, with a tab for each part", async () => {
    const page = await open("ottawa", report());
    assert.equal(page.level(), "city");
    assert.deepEqual(page.all(".tab").map((t) => t.dataset.tab),
        ["overview", "surveillance", "harms", "interventions", "timeline", "about"]);
    assert.equal(page.$('.tab[aria-selected="true"]').dataset.tab, "overview");
    assert.match(page.$("#muni-tabpanel").textContent, /Seized drug exhibits/);
    assert.equal(page.$("#muni-map-title").textContent, "Ottawa neighbourhoods");
    assert.deepEqual(page.errors, []);
});

test("every tab draws from the payload without an error", async () => {
    const page = await open("ottawa", report());
    for (const key of ["surveillance", "harms", "interventions", "timeline", "about", "overview"]) {
        assert.ok(page.tab(key).length > 100, `${key} is empty`);
    }
    assert.match(page.tab("surveillance"), /Cocaine/);
    assert.deepEqual(page.errors, []);
});

test("the map offers each neighbourhood layer and marks what is not published", async () => {
    const page = await open("ottawa", report());
    assert.deepEqual(page.all("#muni-layer option").map((o) => o.value), ["", "paramedic", "ed", "deaths", "needles"]);
    assert.equal(page.all("#muni-hoods path.hood").length, GEO.hoods.ottawa.length);
    const fills = page.all("#muni-hoods path.hood").map((p) => p.getAttribute("fill"));
    assert.ok(fills.includes("url(#muni-hatch)"), "a neighbourhood with no figure is hatched");
    assert.ok(fills.some((f) => f.startsWith("var(--rh-")), "a neighbourhood with a figure takes its class colour");
    assert.match(page.$("#muni-legend").textContent, /Not published/);
    assert.deepEqual(page.errors, []);
});

test("choosing a neighbourhood lists its figure on every layer", async () => {
    const page = await open("ottawa", report());
    page.all("#muni-hoods path.hood")[1].dispatchEvent(new page.window.MouseEvent("click", { bubbles: true }));
    const picked = page.$("#muni-picked").textContent;
    assert.match(picked, new RegExp(GEO.hoods.ottawa[1].name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
    for (const short of ["Paramedic calls", "ED visits (confirmed)", "Deaths (confirmed)", "Needles recovered"]) {
        assert.match(picked, new RegExp(short.replace(/[()]/g, "\\$&")));
    }
    assert.deepEqual(page.errors, []);
});

test("without the seized-drug data the report has no trace of it", async () => {
    const page = await open("ottawa", report("ottawa", { das: false }));
    assert.equal(page.level(), "city");
    assert.doesNotMatch(page.$("#muni-tabpanel").textContent, /Seized drug|Health Canada/);
    assert.match(page.tab("surveillance"), /Not available for Ottawa yet/);
    assert.doesNotMatch(page.tab("surveillance"), /Cocaine/);
    for (const key of ["harms", "interventions", "timeline", "about"]) {
        assert.doesNotMatch(page.tab(key), /Seized drug|Drug Analysis Service/, key);
    }
    assert.deepEqual(page.errors, []);
});

test("a city whose sources are not all published is listed as not ready and cannot be opened", async () => {
    const waiting = { city: "ottawa", name: "Ottawa", ready: false, waiting: ["Ottawa Paramedic Service (overdose calls)"] };
    const page = await open("ottawa", waiting);
    assert.equal(page.level(), "canada");
    const row = page.all(".place").find((b) => /Ottawa/.test(b.textContent));
    assert.ok(row.disabled);
    assert.match(row.textContent, /Not ready yet\. Waiting for Ottawa Paramedic Service \(overdose calls\)\./);
    assert.equal(page.all(".tab").length, 0);
    assert.deepEqual(page.errors, []);
});

test("moving between the map, a province and a city changes the address, and Back retraces it", async () => {
    const page = await open("", report());
    const { window } = page;
    assert.equal(page.level(), "canada");
    assert.equal(window.history.state.muni, true, "the entry is marked as this page's, so htmx leaves it alone");
    const ontario = page.all("#muni-provs path.prov.has")
        .find((p) => p.getAttribute("d") === GEO.provinces.find((g) => g.code === "ON").d);
    ontario.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
    assert.equal(window.location.pathname, "/v1/municipal/ontario");
    assert.equal(page.level(), "province");
    page.all(".place").find((b) => !b.disabled).click();
    assert.equal(window.location.pathname, "/v1/municipal/ottawa");
    assert.equal(page.level(), "city");
    window.history.back();
    await new Promise((resolve) => setTimeout(resolve, 30));
    assert.equal(window.location.pathname, "/v1/municipal/ontario");
    assert.equal(page.level(), "province");
    assert.deepEqual(page.errors, []);
});

test("arriving through the side menu, the place comes from the server until the address is this page's", async () => {
    // htmx swaps the page in about a second before it changes the address, so the address still
    // shows the page being left, query string included.
    const page = await open("ottawa", report(), { arriving: true });
    assert.equal(page.level(), "city");
    assert.equal(page.window.location.pathname, "/v1/province/ontario");
    assert.equal(page.window.history.state, null, "the page being left keeps its own history entry");
    page.$(".crumbs button").click();                       // "Canada", pressed before the address changed
    assert.equal(page.window.location.pathname, "/v1/province/ontario", "nothing is written yet");
    page.window.history.pushState({ htmx: true }, "", "/v1/municipal/ottawa");   // htmx catches up
    await new Promise((resolve) => setTimeout(resolve, 250));
    assert.equal(page.window.location.pathname, "/v1/municipal", "the queued move is made once the address is ours");
    assert.equal(page.level(), "canada");
    assert.deepEqual(page.errors, []);
});

test("a failed load says so in place of the page", async () => {
    const page = await open("ottawa", 500);
    assert.match(page.$("#municipal-page").textContent, /could not be loaded/);
    assert.equal(page.$("#muni-stage"), null);
});

// ---- more than one city ----

test("each city's report is drawn from its own description", async () => {
    const page = await open("winnipeg", { ottawa: report("ottawa"), winnipeg: report("winnipeg") });
    assert.equal(page.level(), "city");
    assert.equal(page.$("#muni-map-title").textContent, "Winnipeg neighbourhoods");
    assert.deepEqual(page.all("#muni-layer option").map((o) => o.value), ["", "opioids", "naloxone", "meth", "alcohol"]);
    assert.match(page.$("#muni-tabpanel").textContent, /Opioid patients/);
    assert.doesNotMatch(page.$("#muni-tabpanel").textContent, /Ottawa/);
    for (const key of ["surveillance", "harms", "interventions", "timeline", "about", "overview"]) {
        const text = page.tab(key);
        assert.ok(text.length > 100, `${key} is empty`);
        assert.doesNotMatch(text, /Ottawa|Needle Hunters/, `${key} shows another city's words`);
    }
    assert.match(page.tab("harms"), /Across Manitoba/);
    assert.match(page.tab("about"), /Open Government Licence - Winnipeg/);
    assert.equal(page.all("#muni-hoods path.hood").length, GEO.hoods.ottawa.length + GEO.hoods.winnipeg.length);
    assert.deepEqual(page.errors, []);
});

test("moving from one city to another swaps the whole report and the map's layers", async () => {
    const page = await open("ottawa", { ottawa: report("ottawa"), winnipeg: report("winnipeg") });
    page.tab("harms");
    page.$(".crumbs button").click();                                   // Canada
    await new Promise((resolve) => setTimeout(resolve, 450));           // the report gives way to the list of places
    page.all(".place").find((b) => /Winnipeg/.test(b.textContent)).click();
    await new Promise((resolve) => setTimeout(resolve, 1500));          // through Manitoba, as Back would retrace it
    assert.equal(page.window.location.pathname, "/v1/municipal/winnipeg");
    assert.equal(page.$('.tab[aria-selected="true"]').dataset.tab, "overview", "a city opens on its overview");
    assert.equal(page.$("#muni-layer").value, "opioids");
    assert.match(page.$("#muni-tabpanel").textContent, /Naloxone given/);
    assert.doesNotMatch(page.$("#muni-legend").textContent, /calls/);
    assert.deepEqual(page.errors, []);
});

test("a rolling window is named for what it is, not by dates", async () => {
    const ready = report();
    ready.layers.find((l) => l.key === "paramedic").period = "latest 12 months";
    const page = await open("ottawa", ready);
    const select = page.$("#muni-layer"); select.value = "paramedic";
    select.dispatchEvent(new page.window.Event("change", { bubbles: true }));
    assert.match(page.$("#muni-periodfixed").textContent, /^Latest 12 months/, "on its own it starts with a capital");
    assert.match(page.$("#muni-legend").textContent, /, latest 12 months/, "inside a sentence it does not");
    assert.deepEqual(page.errors, []);
});

test("a monthly layer with no floor shows every count, however small", async () => {
    // Winnipeg as it is: the source publishes each patient row, so the map holds nothing back.
    const page = await open("winnipeg", { winnipeg: report("winnipeg") });
    const hoods = page.all("#muni-hoods path.hood");
    assert.equal(hoods.filter((p) => p.getAttribute("fill") === "url(#muni-hatch)").length, 0, "nothing is hatched as held back");
    assert.doesNotMatch(page.$("#muni-legend").textContent, /Fewer than/);
    assert.equal(page.all("#muni-period option")[0].textContent, "Latest 12 months");
    hoods[0].dispatchEvent(new page.window.MouseEvent("click", { bubbles: true }));
    assert.doesNotMatch(page.$("#muni-picked").textContent, /Fewer than|Not published/);
    assert.deepEqual(page.errors, []);
});

test("on an average-per-month basis only a neighbourhood with nothing recorded is shown as none", async () => {
    // Ottawa's needles: 5 in a year is 0.4 a month, which is not "none".
    const ready = report();
    const ids = HOODS.ottawa, keys = Object.keys(ready.hood_months.needles);
    keys.forEach((month, i) => {
        ready.hood_months.needles[month] = [[ids[0], 0], [ids[1], i === keys.length - 1 ? 5 : 0], [ids[2], 0],
            [ids[3], 30], [ids[4], 60], [ids[5], 90]];
    });
    const page = await open("ottawa", ready);
    const select = page.$("#muni-layer"); select.value = "needles";
    select.dispatchEvent(new page.window.Event("change", { bubbles: true }));
    page.all("#muni-basis button").find((b) => b.textContent === "Per month").click();
    const fill = (index) => page.all("#muni-hoods path.hood")[index].getAttribute("fill");   // drawn in the map's order
    assert.equal(fill(0), fill(2), "two neighbourhoods with none share the lowest shade");
    assert.notEqual(fill(1), fill(0), "0.4 a month is not shaded as none");
    const cells = page.all("#muni-legend .scale div").map((cell) => cell.textContent);
    assert.equal(cells[0], "none");
    assert.match(cells[1], /^under /, "the class above zero says what it runs up to");
    // The same layer as a count keeps its whole-number classes.
    page.all("#muni-basis button").find((b) => b.textContent === "Total").click();
    assert.equal(page.all("#muni-legend .scale div")[0].textContent, "none");
    assert.doesNotMatch(page.$("#muni-legend .scale").textContent, /to under/);
    assert.deepEqual(page.errors, []);
});

test("a latest figure above a recent average of zero reads as above it, with no percentage", async () => {
    const ready = report();
    ready.series.deaths_weekly = weeks(120, (i) => (i === 119 ? 2 : i >= 115 ? 0 : 3));
    const page = await open("ottawa", ready);
    page.$(".toolbar [data-value='recent']").click();
    const row = page.all("#muni-tabpanel table.glance tbody tr")[0];
    assert.match(row.querySelector("td.cmp").textContent, /^Above the recent average/);
    assert.doesNotMatch(row.querySelector("td.cmp").textContent, /%|Close to/);
    assert.equal(row.querySelector("td.cmp .vs").className, "vs vs-above");
    // Zero after a run of zeros is still close to it.
    const flat = report();
    flat.series.deaths_weekly = weeks(120, (i) => (i >= 115 ? 0 : 3));
    const same = await open("ottawa", flat);
    same.$(".toolbar [data-value='recent']").click();
    assert.match(same.all("#muni-tabpanel table.glance tbody tr")[0].querySelector("td.cmp").textContent, /^Close to the recent average/);
    assert.deepEqual(page.errors.concat(same.errors), []);
});

test("a layer's periods are cut from every month it covers, and only the newest year is 'so far'", async () => {
    // Winnipeg's layers belong to no monthly measure, so the server sends the months they cover.
    const ready = report("winnipeg");
    const layer = ready.layers.find((l) => l.key === "opioids");
    const all = Object.keys(ready.hood_months.opioids);            // Jan 2024 to Jun 2026
    layer.months = all.slice(2);                                    // the layer starts in Mar 2024
    delete ready.hood_months.opioids["2025-10"];                    // a month in which no neighbourhood had any
    delete ready.hood_months.opioids["2024-01"]; delete ready.hood_months.opioids["2024-02"];
    const page = await open("winnipeg", { winnipeg: ready });
    assert.deepEqual(page.all("#muni-period option").map((o) => o.textContent),
        ["Latest 12 months", "Latest 3 months", "Latest month", "2026 so far", "2025", "2024, in part"]);
    assert.match(page.$("#muni-legend").textContent, /Jul 2025 to Jun 2026/, "the empty month is still one of the twelve");
    // Without the list (an older payload) the months are those with a figure, as before.
    delete layer.months;
    const older = await open("winnipeg", { winnipeg: ready });
    assert.match(older.$("#muni-legend").textContent, /Jun 2025 to Jun 2026/);
    assert.deepEqual(page.errors.concat(older.errors), []);
});

test("a layer with a floor shows a small count as held back, and a place with none as zero", async () => {
    const page = await open("winnipeg", { winnipeg: report("winnipeg", { floor: 5 }) });
    const hoods = page.all("#muni-hoods path.hood"), fills = hoods.map((p) => p.getAttribute("fill"));
    assert.equal(fills.filter((f) => f === "url(#muni-hatch)").length, 1, "only the count under the floor is hatched");
    assert.match(page.$("#muni-legend").textContent, /Fewer than 5/);
    assert.match(page.$("#muni-legend").textContent, /Dec 2025 to Nov 2026/);
    assert.deepEqual(page.all("#muni-period option").map((o) => o.textContent), ["Latest 12 months", "2026 so far", "2025"]);
    assert.equal(page.$("#muni-period").hidden, false);
    hoods[5].dispatchEvent(new page.window.MouseEvent("click", { bubbles: true }));   // not in any period's list
    assert.match(page.$("#muni-picked").textContent, /None recorded/);
    hoods[0].dispatchEvent(new page.window.MouseEvent("click", { bubbles: true }));
    assert.match(page.$("#muni-picked").textContent, /Fewer than 5/);
    const select = page.$("#muni-period"); select.value = "2025";
    select.dispatchEvent(new page.window.Event("change", { bubbles: true }));
    assert.match(page.$("#muni-legend").textContent, /, 2025/);
    assert.deepEqual(page.errors, []);
});

test("the age and gender chart follows the measure and the period chosen, and has a table", async () => {
    const page = await open("winnipeg", { winnipeg: report("winnipeg") });
    page.tab("harms");
    const block = page.$(".bd"), selects = Array.from(block.querySelectorAll("select"));
    assert.deepEqual(Array.from(selects[0].options).map((o) => o.textContent),
        ["Opioids", "Naloxone given", "Crystal meth", "Cocaine", "Alcohol", "Cannabis"]);
    assert.equal(block.querySelectorAll("rect.bd-bar").length, 2 + 12 * 2, "a key and a bar for each gender in each age group");
    assert.match(block.querySelector("svg").getAttribute("aria-label"), /Opioids by age group and gender, Dec 2025 to Nov 2026/);
    const before = block.querySelector(".chart-foot").textContent;
    assert.match(before, /Not shown: 7 with no age or gender recorded/);
    selects[1].value = "2025"; selects[1].dispatchEvent(new page.window.Event("change", { bubbles: true }));
    assert.notEqual(block.querySelector(".chart-foot").textContent, before);
    assert.match(block.querySelector(".chart-foot").textContent, /, 2025\. Not shown: 9/);
    Array.from(block.querySelectorAll("button")).find((b) => /table/.test(b.textContent)).click();
    assert.equal(block.querySelectorAll(".datatable tbody tr").length, 12);
    assert.deepEqual(Array.from(block.querySelectorAll(".datatable th")).map((th) => th.textContent), ["Age", "Female", "Male", "Total"]);
    assert.deepEqual(page.errors, []);
});

test("a city without breakdowns or a pyramid simply has none", async () => {
    const ottawa = await open("ottawa", report("ottawa"));
    ottawa.tab("harms");
    assert.equal(ottawa.$(".bd"), null);
    assert.ok(ottawa.$(".pyr"));
    const winnipeg = await open("winnipeg", { winnipeg: report("winnipeg") });
    winnipeg.tab("harms");
    assert.equal(winnipeg.$(".pyr"), null);
    assert.deepEqual(ottawa.errors.concat(winnipeg.errors), []);
});
