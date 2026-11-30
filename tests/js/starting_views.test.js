// The client half of deep links and saved starting views (data_viz/static/js/dasExplorer.js,
// shared by the DAS Explorer and Confluence pages). The Python suite cannot see any of this:
// which settings a page opens on, when the address may be written, and when "Saved" may be said.
//
// Run with `make test-js` (node --test tests/js). tests/unit/test_js_units.py runs the same
// files inside pytest wherever node is installed (CI), and skips where it is not.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SOURCE = fs.readFileSync(
    path.join(__dirname, "..", "..", "data_viz", "static", "js", "dasExplorer.js"), "utf8");
const PAGE = "/v1/national/das-explorer";
const ROOT = "das-explorer-page";

// A browser reduced to what these functions touch. `page` describes the document: `root` is the
// page's root element being present, `startingView` its data-starting-view attribute.
function browser({ pathname = PAGE, search = "", root = true, startingView = "", fetch } = {}) {
    const flashes = [], warnings = [], timers = [], replaced = [];
    const location = { pathname, search };
    const context = {
        URLSearchParams, FormData, AbortSignal, encodeURIComponent,
        console: { warn: (...args) => warnings.push(args.join(" ")), error: () => {}, log: () => {} },
        setTimeout: (fn) => { timers.push(fn); return timers.length; },
        clearTimeout: () => {},
        showFlash: (text, level) => flashes.push({ text, level }),
        fetch: fetch || (async () => { throw new Error("no fetch expected"); }),
        document: {
            getElementById: (id) => (id === ROOT && root ? { dataset: { startingView } } : null),
            querySelector: () => ({ getAttribute: () => "csrf-token-value" }),
        },
    };
    context.window = {
        location,
        history: { state: null, replaceState: (state, title, url) => replaced.push(url) },
        addEventListener: () => {},
    };
    vm.createContext(context);
    vm.runInContext(SOURCE, context);
    return {
        context, location, flashes, warnings, replaced,
        // Fire the pending timers once (what a 250 ms tick does), returning how many ran.
        tick() { const due = timers.splice(0); due.forEach(fn => fn()); return due.length; },
    };
}

function jsonResponse(status, body, { redirected = false } = {}) {
    return { ok: status >= 200 && status < 300, status, redirected, json: async () => body };
}

// ---------------------------------------------------------------------------------------------
// pageStartingParams: what a page opens on
// ---------------------------------------------------------------------------------------------

test("a link's own settings win over the saved starting view", () => {
    const b = browser({ search: "?ds=quant&rows=province", startingView: "ds=id_all&chart=bar" });
    assert.equal(b.context.pageStartingParams(ROOT, PAGE).toString(), "ds=quant&rows=province");
});

test("the saved view applies when the page is opened with a bare address", () => {
    const b = browser({ search: "", startingView: "ds=id_all&chart=bar" });
    assert.equal(b.context.pageStartingParams(ROOT, PAGE).toString(), "ds=id_all&chart=bar");
});

test("a bare '?' counts as no settings", () => {
    const b = browser({ search: "?", startingView: "ds=id_all" });
    assert.equal(b.context.pageStartingParams(ROOT, PAGE).toString(), "ds=id_all");
});

test("nothing saved and nothing linked means no settings", () => {
    const b = browser();
    assert.equal(b.context.pageStartingParams(ROOT, PAGE).toString(), "");
});

test("arriving from another page, that page's query string is not this page's", () => {
    // The side menu swaps the page in before htmx pushes the new URL: the address still shows
    // the page being left, query string and all.
    const b = browser({ pathname: "/v1/national/confluence", search: "?province=ontario&visual=x",
                        startingView: "ds=id_all" });
    assert.equal(b.context.pageStartingParams(ROOT, PAGE).toString(), "ds=id_all");
});

test("arriving from another page with nothing saved opens on nothing, not on its settings", () => {
    const b = browser({ pathname: "/v1/province/ontario", search: "?grain=month" });
    assert.equal(b.context.pageStartingParams(ROOT, PAGE).toString(), "");
});

// ---------------------------------------------------------------------------------------------
// writePageQuery: when the address may be written
// ---------------------------------------------------------------------------------------------

test("settings are written to the page's own address", () => {
    const b = browser();
    b.context.writePageQuery(ROOT, PAGE, () => "ds=quant");
    assert.deepEqual(b.replaced, [`${PAGE}?ds=quant`]);
});

test("an empty query writes the bare path, and null writes nothing", () => {
    const b = browser({ search: "?ds=quant" });
    b.context.writePageQuery(ROOT, PAGE, () => "");
    b.context.writePageQuery(ROOT, PAGE, () => null);
    assert.deepEqual(b.replaced, [PAGE]);
});

test("nothing is written onto another page's address; it waits for this page's", () => {
    const b = browser({ pathname: "/v1/national/confluence", search: "?province=ontario" });
    b.context.writePageQuery(ROOT, PAGE, () => "ds=quant");
    assert.deepEqual(b.replaced, []);
    b.location.pathname = PAGE;          // htmx pushed the new URL
    assert.equal(b.tick(), 1);
    assert.deepEqual(b.replaced, [`${PAGE}?ds=quant`]);
});

test("the query is built when it is written, not when it was asked for", () => {
    const b = browser({ pathname: "/elsewhere" });
    let dataset = "id_all";
    b.context.writePageQuery(ROOT, PAGE, () => `ds=${dataset}`);
    dataset = "quant";
    b.location.pathname = PAGE;
    b.tick();
    assert.deepEqual(b.replaced, [`${PAGE}?ds=quant`]);
});

test("it gives up, with a warning, if the address never becomes this page's", () => {
    const b = browser({ pathname: "/elsewhere" });
    b.context.writePageQuery(ROOT, PAGE, () => "ds=quant");
    let ticks = 0;
    while (b.tick()) ticks += 1;
    assert.equal(ticks, 16);
    assert.deepEqual(b.replaced, []);
    assert.equal(b.warnings.length, 1);
});

test("it stops quietly once the page has been left", () => {
    const b = browser({ pathname: "/elsewhere", root: false });
    b.context.writePageQuery(ROOT, PAGE, () => "ds=quant");
    assert.equal(b.tick(), 0);
    assert.deepEqual(b.replaced, []);
    assert.deepEqual(b.warnings, []);
});

// ---------------------------------------------------------------------------------------------
// saveStartingView: only the server's acknowledgement is "Saved"
// ---------------------------------------------------------------------------------------------

test("a save the server acknowledges is reported as saved", async () => {
    let sent;
    const b = browser({ search: "?ds=quant&rows=province", fetch: async (url, options) => {
        sent = { url, query: options.body.get("query"), token: options.headers["X-CSRFToken"] };
        return jsonResponse(200, { saved: true });
    } });
    await b.context.saveStartingView("das-explorer", PAGE);
    assert.deepEqual(sent, { url: "/v1/starting-view/das-explorer", query: "ds=quant&rows=province",
                             token: "csrf-token-value" });
    assert.equal(b.flashes.length, 1);
    assert.equal(b.flashes[0].level, "success");
});

test("a redirect to the sign-in page is not a save", async () => {
    // Signed out elsewhere: require_auth answers 302, fetch follows it to a 200 HTML page.
    const b = browser({ search: "?ds=quant", fetch: async () => ({
        ok: true, status: 200, redirected: true, json: async () => { throw new Error("not JSON"); } }) });
    await b.context.saveStartingView("das-explorer", PAGE);
    assert.equal(b.flashes.length, 1);
    assert.equal(b.flashes[0].level, "danger");
    assert.match(b.flashes[0].text, /signed out/);
});

test("a 200 without the server's acknowledgement is not a save", async () => {
    const b = browser({ search: "?ds=quant", fetch: async () => jsonResponse(200, {}) });
    await b.context.saveStartingView("das-explorer", PAGE);
    assert.equal(b.flashes[0].level, "danger");
    assert.doesNotMatch(b.flashes[0].text, /^Saved/);
});

test("a refusal shows the server's own reason", async () => {
    const b = browser({ search: "?ds=quant", fetch: async () =>
        jsonResponse(403, { error: "You don't have access to the DAS Explorer page." }) });
    await b.context.saveStartingView("das-explorer", PAGE);
    assert.deepEqual(b.flashes, [{ text: "You don't have access to the DAS Explorer page.", level: "danger" }]);
});

test("a network failure says it could not be confirmed", async () => {
    const b = browser({ search: "?ds=quant", fetch: async () => { throw new Error("offline"); } });
    await b.context.saveStartingView("das-explorer", PAGE);
    assert.equal(b.flashes[0].level, "danger");
    assert.match(b.flashes[0].text, /couldn't confirm/);
});

test("nothing in the address means nothing to save, and no request", async () => {
    const b = browser({ search: "" });
    await b.context.saveStartingView("das-explorer", PAGE);
    assert.equal(b.flashes[0].level, "warning");
});

test("while the address still shows another page, its settings are not saved as this page's", async () => {
    const b = browser({ pathname: "/v1/national/confluence", search: "?province=ontario" });
    await b.context.saveStartingView("das-explorer", PAGE);
    assert.equal(b.flashes.length, 1);
    assert.equal(b.flashes[0].level, "warning");
});
