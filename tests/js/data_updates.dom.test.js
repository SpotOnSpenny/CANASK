// The Data Updates page's behaviour in data_viz/static/js/main.js: History narrows the run log
// through its own Source filter (and takes you to it), "Show all runs" undoes that, a run's
// Details open and close, and Compare's settled / recent switch chooses which changed values are listed.
// What the server answers for a filter is covered by tests/routes/test_data_updates_routes.py.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { loadPage } = require("./dom");

const PAGE = `
  <div id="content-div">
  <table><tbody>
    <tr><td><button type="button" data-run-history="bcDrugSense" id="history-bc">History</button></td></tr>
    <tr><td><button type="button" data-run-history="onODPRN" id="history-on"><i class="bi"></i> History</button></td></tr>
  </tbody></table>
  <div class="card" id="run-log-card" tabindex="-1">
    <form id="run-filters">
      <select id="run-filter-source" name="source">
        <option value="">All sources</option>
        <option value="bcDrugSense">BC DrugSense</option>
        <option value="onODPRN">Ontario ODPRN</option>
      </select>
      <select id="run-filter-status" name="status">
        <option value="">Any outcome</option>
        <option value="held">Held for review</option>
      </select>
      <button type="button" id="run-filter-clear" data-run-filter-clear hidden>Show all runs</button>
    </form>
    <div id="run-log">
      <table><tbody id="run-7">
        <tr><td><button type="button" data-run-details aria-expanded="false" aria-controls="run-detail-7">Details</button></td></tr>
        <tr id="run-detail-7" hidden><td>checks</td></tr>
      </tbody></table>
    </div>
  </div>
  </div>`;

async function page() {
    const loaded = await loadPage(PAGE, ["main.js"]);
    const { document } = loaded;
    const changes = [];
    // htmx reloads the log on a `change` from either filter; record what it would have sent.
    document.getElementById("run-filters").addEventListener("change", (event) => {
        changes.push({ from: event.target.id, source: document.getElementById("run-filter-source").value,
                       status: document.getElementById("run-filter-status").value });
    });
    return { ...loaded, changes, el: (id) => document.getElementById(id) };
}

test("History sets the Source filter to that source and reloads the log through it", async () => {
    const { el, changes } = await page();
    el("history-bc").click();
    assert.equal(el("run-filter-source").value, "bcDrugSense");
    assert.deepEqual(changes, [{ from: "run-filter-source", source: "bcDrugSense", status: "" }]);
});

test("History takes you to the run log: scrolled to, marked, and focused", async () => {
    const { el, recorded, document } = await page();
    el("history-on").querySelector("i").click();               // a click on the icon counts
    // Only the page's own scroll region moves. scrollIntoView would also slide the page frame
    // (#page-container) up, which is what brought the feedback form into view.
    assert.equal(recorded.scrolledIntoView, 0);
    assert.equal(recorded.scrolledTo.length, 1);
    assert.equal(recorded.scrolledTo[0].id, "content-div");
    assert.ok(el("run-log-card").classList.contains("is-flagged"));
    assert.equal(document.activeElement, el("run-log-card"));
    assert.equal(el("run-filter-source").value, "onODPRN");
});

test("History drops an outcome filter, so the source's whole history is shown", async () => {
    const { el, changes } = await page();
    el("run-filter-status").value = "held";
    el("history-bc").click();
    assert.equal(el("run-filter-status").value, "");
    assert.equal(changes.length, 1);                           // one reload, with both filters final
    assert.deepEqual(changes[0], { from: "run-filter-status", source: "bcDrugSense", status: "" });
});

test("History for the source already shown still reloads the log", async () => {
    const { el, changes } = await page();
    el("history-bc").click();
    el("history-bc").click();
    assert.equal(changes.length, 2);
});

test("'Show all runs' is offered only while a filter narrows the log, and clears both", async () => {
    const { el, changes, window } = await page();
    assert.equal(el("run-filter-clear").hidden, true);
    el("history-bc").click();
    assert.equal(el("run-filter-clear").hidden, false);
    el("run-filter-clear").click();
    assert.equal(el("run-filter-source").value, "");
    assert.equal(el("run-filter-clear").hidden, true);
    assert.deepEqual(changes.at(-1), { from: "run-filter-source", source: "", status: "" });

    // Choosing a filter by hand offers it too.
    el("run-filter-status").value = "held";
    el("run-filter-status").dispatchEvent(new window.Event("change", { bubbles: true }));
    assert.equal(el("run-filter-clear").hidden, false);
});

test("Details opens and closes the panel under its run and says so to assistive tech", async () => {
    const { el, document } = await page();
    const button = document.querySelector("[data-run-details]");
    button.click();
    assert.equal(el("run-detail-7").hidden, false);
    assert.equal(button.getAttribute("aria-expanded"), "true");
    button.click();
    assert.equal(el("run-detail-7").hidden, true);
    assert.equal(button.getAttribute("aria-expanded"), "false");
});

const COMPARE = `
  <div class="btn-group">
    <button type="button" class="btn btn-primary" data-changes-show="settled" aria-pressed="true" id="show-settled">In settled periods · 1</button>
    <button type="button" class="btn btn-outline-primary" data-changes-show="recent" aria-pressed="false" id="show-recent">In recent periods · 1</button>
  </div>
  <table id="compare-changes" data-show="settled"><tbody>
    <tr data-settled="1"><td>a</td></tr><tr data-settled="0"><td>b</td></tr>
  </tbody></table>`;

test("the settled / recent switch marks the table and the pressed button", async () => {
    const { document } = await loadPage(COMPARE, ["main.js"]);
    const table = document.getElementById("compare-changes");
    const settled = document.getElementById("show-settled"), recent = document.getElementById("show-recent");
    recent.click();
    assert.equal(table.dataset.show, "recent");                // the stylesheet hides the other kind's rows
    assert.equal(recent.getAttribute("aria-pressed"), "true");
    assert.equal(settled.getAttribute("aria-pressed"), "false");
    assert.ok(recent.classList.contains("btn-primary") && !recent.classList.contains("btn-outline-primary"));
    assert.ok(settled.classList.contains("btn-outline-primary"));
    settled.click();
    assert.equal(table.dataset.show, "settled");
    assert.equal(settled.getAttribute("aria-pressed"), "true");
});

test("a details panel the reader opened is opened again when the log is re-fetched", async (t) => {
    const { window, document } = await page();
    document.querySelector("[data-run-details]").click();
    assert.equal(document.getElementById("run-detail-7").hidden, false);
    // The watcher reloads the log: the same run arrives closed, as the server renders it.
    const fresh = () => {
        document.getElementById("run-log").innerHTML = `<table><tbody id="run-7">
          <tr><td><button type="button" data-run-details aria-expanded="false" aria-controls="run-detail-7">Details</button></td></tr>
          <tr id="run-detail-7" hidden><td>checks</td></tr></tbody>
          <tbody id="run-8"><tr><td><button type="button" data-run-details aria-expanded="false" aria-controls="run-detail-8">Details</button></td></tr>
          <tr id="run-detail-8" hidden><td>checks</td></tr></tbody></table>`;
        document.body.dispatchEvent(new window.CustomEvent("htmx:afterSwap", { bubbles: true, detail: {} }));
    };
    fresh();
    assert.equal(document.getElementById("run-detail-7").hidden, false);
    assert.equal(document.querySelector("[aria-controls='run-detail-7']").getAttribute("aria-expanded"), "true");
    assert.equal(document.getElementById("run-detail-8").hidden, true);    // one nobody opened stays closed
    document.querySelector("[aria-controls='run-detail-7']").click();      // closed by the reader: stays closed
    fresh();
    assert.equal(document.getElementById("run-detail-7").hidden, true);
});

test("Run now says the scrape is queued until the watcher brings the row back", async (t) => {
    const { window, document } = await loadPage(PAGE + `
      <table><tbody><tr id="source-row-x"><td data-last-run><span class="badge">Published</span></td>
        <td><button id="run-now" data-run-queued>Run now</button><button id="other">Upload</button></td></tr></tbody></table>`, ["main.js"]);
    const after = (id, successful) => document.getElementById(id).dispatchEvent(
        new window.CustomEvent("htmx:afterRequest", { bubbles: true, detail: { elt: document.getElementById(id), successful } }));
    const cell = document.querySelector("[data-last-run]");
    after("other", true);
    after("run-now", false);                                   // a refused request changes nothing
    assert.match(cell.textContent, /Published/);
    after("run-now", true);
    assert.match(cell.textContent, /Queued/);
    assert.ok(cell.querySelector(".spinner-border"));
});

// ---------------------------------------------------------------- the watcher ----------
// #du-watch asks the server whether anything changed when it hears "du-check". main.js decides
// when: quickly while a run is in flight or the reader has just started one, slowly otherwise,
// never in a hidden tab. The intervals here are a few hundredths of a second so the tests are quick.
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function watched(attrs) {
    const loaded = await loadPage(`<div id="du-watch" ${attrs}></div><button id="act">act</button>`, ["main.js"]);
    const { window, document } = loaded;
    let asked = 0;
    document.getElementById("du-watch").addEventListener("du-check", () => { asked += 1; });
    const posted = (path, successful = true) => document.getElementById("act").dispatchEvent(
        new window.CustomEvent("htmx:afterRequest", { bubbles: true,
            detail: { elt: document.getElementById("act"), successful, requestConfig: { verb: "post", path } } }));
    const visible = (state) => {
        Object.defineProperty(document, "visibilityState", { value: state, configurable: true });
        document.dispatchEvent(new window.Event("visibilitychange"));
    };
    return { ...loaded, asked: () => asked, posted, visible };
}

test("with nothing happening the page asks at the slow pace, not every few seconds", async (t) => {
    const { asked, window } = await watched(`data-busy="0" data-fast="0.02" data-idle="0.15"`);
    t.after(() => window.close());
    await wait(100);
    assert.equal(asked(), 0);                                  // five fast intervals have gone by
    await wait(120);
    assert.equal(asked(), 1);
});

test("an idle pace of 0 means the page asks nothing until something is expected", async (t) => {
    const { asked, window } = await watched(`data-busy="0" data-fast="0.02" data-idle="0"`);
    t.after(() => window.close());
    await wait(120);
    assert.equal(asked(), 0);
});

test("while a run is in flight the page asks at the fast pace", async (t) => {
    const { asked, window } = await watched(`data-busy="1" data-fast="0.02" data-idle="0"`);
    t.after(() => window.close());
    await wait(150);
    assert.ok(asked() >= 3, `asked ${asked()} times`);
});

test("starting work (Run now, Upload, Publish, Roll back) switches to the fast pace", async (t) => {
    const { asked, posted, window } = await watched(`data-busy="0" data-fast="0.02" data-idle="0"`);
    t.after(() => window.close());
    posted("/v1/admin/data-updates/sources/onODPRN/settings");   // a switch starts nothing
    posted("/v1/admin/data-updates/runs/7/discard");             // done by the time it answers
    posted("/v1/admin/data-updates/sources/onODPRN/run", false); // refused
    await wait(100);
    assert.equal(asked(), 0);
    posted("/v1/admin/data-updates/runs/7/publish");
    await wait(120);
    assert.ok(asked() >= 2, `asked ${asked()} times`);
});

test("a hidden tab asks nothing, and asks once straight away when it is looked at again", async (t) => {
    const { asked, visible, window } = await watched(`data-busy="1" data-fast="0.03" data-idle="0"`);
    t.after(() => window.close());
    visible("hidden");
    const before = asked();
    await wait(120);
    assert.equal(asked(), before);
    visible("visible");
    assert.equal(asked(), before + 1);
});

// ---------------------------------------------------------------- upload ----------
const UPLOAD = `<input type="file" id="upload-file"><input type="date" id="upload-until"><div id="upload-until-hint"></div>`;

async function chooser() {
    const loaded = await loadPage(UPLOAD, ["main.js"]);
    const { window, document } = loaded;
    const choose = (name) => {
        const input = document.getElementById("upload-file");
        Object.defineProperty(input, "files", { value: name ? [{ name }] : [], configurable: true });
        input.dispatchEvent(new window.Event("change", { bubbles: true }));
    };
    return { ...loaded, choose, until: document.getElementById("upload-until"), hint: document.getElementById("upload-until-hint") };
}

test("the data-until date is read from a file named the pipeline's way", async () => {
    const { run } = await chooser();
    const read = (name) => run(`dataUntilFromFilename(${JSON.stringify(name)})`);
    assert.equal(read("20260908_20260813_drugChecking.xlsx"), "2026-08-13");
    assert.equal(read("41_20261027_20260901_bcCoronersReport.xlsx"), "2026-09-01");   // from the archive
    assert.equal(read("C:\\fakepath\\20260908_20260813_drugChecking.xlsx"), "2026-08-13");
    assert.equal(read("20260908_x.xlsx"), "");
    assert.equal(read("drug checking cycle 9.xlsx"), "");
    assert.equal(read("20260908_20261340_drugChecking.xlsx"), "");                    // not a date
    assert.equal(read("1234567890_20260813_drugChecking.xlsx"), "");
});

test("choosing a file fills the date and says where it came from; a typed date is left alone", async () => {
    const { choose, until, hint } = await chooser();
    choose("20260908_20260813_drugChecking.xlsx");
    assert.equal(until.value, "2026-08-13");
    assert.match(hint.textContent, /file's name/);
    choose("20261008_20260913_drugChecking.xlsx");             // another file: the date follows it
    assert.equal(until.value, "2026-09-13");
    choose("cycle 9.xlsx");                                    // a name with no dates: nothing is kept from the last one
    assert.equal(until.value, "");
    assert.equal(hint.textContent, "");
    until.value = "2026-07-01";                                // typed by the uploader
    choose("20260908_20260813_drugChecking.xlsx");
    assert.equal(until.value, "2026-07-01");
});
