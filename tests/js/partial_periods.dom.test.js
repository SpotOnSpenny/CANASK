// Incomplete periods on the charts (the "Incomplete periods" helpers in
// data_viz/static/js/visualGeneration.js): the province API names the periods of a chart that are
// not complete yet, and every renderer draws them apart through these helpers.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { loadPage } = require("./dom");

// A page with the helpers loaded and `partial` as the chart's incomplete periods. `call(code)`
// evaluates an expression in the page and brings the result back as plain data.
async function page(partial) {
    const loaded = await loadPage(
        `<div id="viz-card"><h3 id="vis-title"></h3><p id="vis-partial-note" class="vis-partial-note d-none"></p></div>`,
        ["main.js", "visualGeneration.js"]);
    loaded.window.__partial = partial;
    loaded.run(`currentPartial = new Set(window.__partial);`);
    return { ...loaded, call: (code) => JSON.parse(loaded.run(`JSON.stringify(${code})`) || "null") };
}

test("the sentence under the title names the periods and the source's date", async () => {
    const { call, document, run } = await page(["2026"]);
    assert.equal(call(`partialNoteText([], {data_until: "April 01, 2026"})`), "");
    assert.equal(call(`partialNoteText(["2026"], {data_until: "April 01, 2026"})`),
        "2026 is not complete yet (this source has data up until April 01, 2026). " +
        "It may change as more data for the period becomes available, so take care when comparing it with complete periods.");
    assert.match(call(`partialNoteText(["2026", "2026-06", "2026-Q2"], null)`),
        /^2026, 2026-06 and 2026-Q2 are not complete yet\. They may change as more data for those periods becomes available/);

    const note = document.getElementById("vis-partial-note");
    run(`setPartialNote(partialAmong(["2024", "2025", "2026"]), {data_until: "April 01, 2026"})`);
    assert.ok(!note.classList.contains("d-none"));
    assert.match(note.textContent, /^2026 is not complete yet/);
    // The PNG export carries the same sentence.
    assert.match(call(`visualExportInfo().note`), /^2026 is not complete yet/);
    run(`setPartialNote([], null)`);
    assert.ok(note.classList.contains("d-none"));
    assert.equal(call(`visualExportInfo().note === undefined`), true);
});

test("a line leaves the incomplete period to a dotted segment with a hollow point", async () => {
    const { call } = await page(["2026"]);
    const split = call(`partialLineSplit(["2024", "2025", "2026"], [10, 12, 4],
        { name: "Deaths", line: { width: 2, color: "#123" }, marker: { symbol: "square", color: "#123" } })`);
    assert.deepEqual(split.solid, [10, 12, null]);
    assert.deepEqual(split.dotted.x, ["2025", "2026"]);          // starts from the last complete point
    assert.deepEqual(split.dotted.y, [12, 4]);
    assert.equal(split.dotted.line.dash, "dot");
    assert.equal(split.dotted.marker.symbol, "square-open");
    assert.deepEqual(split.dotted.marker.size, [0, 9]);          // no second marker on 2025
    assert.deepEqual(split.dotted.hoverinfo, ["skip", "all"]);   // and no second hover line
    assert.equal(split.dotted.name, "Deaths (incomplete)");
    assert.equal(split.dotted.showlegend, false);
});

test("a line with nothing incomplete, or no value there, is left alone", async () => {
    const { call } = await page(["2026"]);
    assert.equal(call(`partialLineSplit(["2024", "2025"], [10, 12], { name: "a", marker: {}, line: {} })`), null);
    assert.equal(call(`partialLineSplit(["2025", "2026"], [10, null], { name: "a", marker: {}, line: {} })`), null);
});

test("a line whose earlier points are all missing starts at the incomplete point", async () => {
    const { call } = await page(["2026"]);
    const split = call(`partialLineSplit(["2025", "2026"], [null, 7], { name: "a", marker: { symbol: "circle-open" }, line: {} })`);
    assert.deepEqual(split.dotted.x, ["2026"]);
    assert.equal(split.dotted.marker.symbol, "circle-open");     // already hollow: not "-open-open"
});

test("bars of an incomplete period are hatched, the others untouched", async () => {
    const { call } = await page(["2026"]);
    const same = call(`partialBarMarker({ color: "#123" }, [false, false])`);
    assert.deepEqual(same, { color: "#123" });
    const marked = call(`partialBarMarker({ color: "#123" }, ["2025", "2026"].map(isPartialPeriod))`);
    assert.deepEqual(marked.pattern.shape, ["", "/"]);
    assert.equal(marked.pattern.fillmode, "replace");
    assert.equal(marked.color, "#123");
});

test("the axis writes 'incomplete' under the period, and only then takes over the ticks", async () => {
    const { call } = await page(["2026", "2026-06", "2026-Q2"]);
    assert.deepEqual(call(`partialXAxis("year", ["2024", "2025"])`), {});
    assert.deepEqual(call(`partialXAxis("year", ["2025", "2026"])`),
        { tickmode: "array", tickvals: [2025, 2026], ticktext: ["2025", "2026<br><i>incomplete</i>"] });
    const quarters = call(`partialXAxis("quarter", ["2025-Q4", "2026-Q1", "2026-Q2"])`);
    // The complete neighbour gives way so the two-line label has room.
    assert.deepEqual(quarters.tickvals, ["2025-Q4", "2026-Q2"]);
    assert.equal(quarters.ticktext[1], "2026-Q2<br><i>incomplete</i>");
    const months = call(`partialXAxis("month", ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"])`);
    assert.deepEqual(months.tickvals, ["2026-01", "2026-04", "2026-06"]);
});

test("incomplete periods side by side share one label, at the first of them", async () => {
    const { call } = await page([]);
    const axis = call(`partialXAxis("month", ["2026-03", "2026-04", "2026-05", "2026-06", "2026-07"], partialTest(["2026-06", "2026-07"]))`);
    assert.deepEqual(axis.tickvals, ["2026-04", "2026-06"]);
    assert.deepEqual(axis.ticktext, ["2026-04", "2026-06 on<br><i>incomplete</i>"]);
});

test("another page's list of incomplete periods goes through the same helpers", async () => {
    const { call } = await page([]);
    assert.equal(call(`partialLabel("2026", partialTest(["2026"]))`), "2026 (incomplete)");
    assert.equal(call(`partialLabel("2026")`), "2026");
    assert.equal(call(`partialLineSplit(["2025", "2026"], [3, 1], { name: "a", marker: {}, line: {} }, partialTest(["2026"])).solid[1]`), null);
    assert.deepEqual(call(`["2026", "2026-Q3", "2026-09", "Unknown"].map(periodGrain)`), ["year", "quarter", "month", null]);
});

test("a table's incomplete column is tagged in its header and marked down the column", async () => {
    const { document, run, window } = await page(["2026"]);
    const table = document.createElement("table");
    table.innerHTML = `<tr><th></th><th>2025</th><th>2026</th></tr><tr><td>Deaths</td><td>12</td><td>4</td></tr>`;
    document.body.appendChild(table);
    window.__table = table;
    run(`flagPartialColumns(window.__table)`);
    const [blank, complete, partial] = table.rows[0].cells;
    assert.equal(partial.querySelector(".partial-tag").textContent, "incomplete");
    assert.equal(complete.querySelector(".partial-tag"), null);
    assert.equal(blank.querySelector(".partial-tag"), null);
    assert.ok(table.rows[1].cells[2].classList.contains("partial-col"));
    assert.ok(!table.rows[1].cells[1].classList.contains("partial-col"));
    assert.equal(table.rows[1].cells[2].textContent, "4");       // the value itself is untouched (sorting reads it)
});

test("a slider over years or months says when the one showing is incomplete", async () => {
    const { call } = await page(["2026", "2026-06"]);
    assert.equal(call(`bucketReadout({ value: "2026", label: "2026" }, "year")`), "2026 (incomplete)");
    assert.equal(call(`bucketReadout({ value: "2026-06", label: "June 2026" }, "month")`), "June 2026 (incomplete)");
    assert.equal(call(`bucketReadout({ value: "06", label: "June" }, "seasonal")`), "June");
    assert.deepEqual(call(`partialBucket("year", "2026")`), ["2026"]);
    assert.deepEqual(call(`partialBucket("all", null)`), []);
    assert.deepEqual(call(`partialBucket("year", "2025")`), []);
});
