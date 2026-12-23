// The drug checking charts' geography picker (data_viz/static/js/visualGeneration.js). Their facts
// are added up per province on the server, so the picker offers provinces and nothing narrower:
// there is no Site / Organization filter, by design (a site-level figure can point at the people
// who brought the samples in).
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { loadPage } = require("./dom");

async function page() {
    const loaded = await loadPage(`<div id="viz-card"></div>`, ["main.js", "visualGeneration.js"]);
    return { ...loaded, call: (code) => JSON.parse(loaded.run(`JSON.stringify(${code})`) || "null") };
}

test("the picker offers the provinces in the facts, under the manifest's label", async () => {
    const { call } = await page();
    const options = call(`geoPickerOptions(
        [{prov: "Quebec"}, {prov: "Alberta"}, {prov: "Quebec"}, {prov: ""}], {geo_levels: ["Province"]})`);
    assert.deepEqual(options, { provinces: ["Alberta", "Quebec"], label: "Province" });
    assert.equal(call(`geoPickerOptions([{prov: "Alberta"}], {}).label`), "Province");
});

test("the picker has no level below the province", async () => {
    const { call } = await page();
    // An old manifest that still names a second level gets no second picker.
    const options = call(`Object.keys(geoPickerOptions([{prov: "Alberta"}], {geo_levels: ["Province", "Site/Organization"]}))`);
    assert.deepEqual(options.sort(), ["label", "provinces"]);
});

test("neither self-contained renderer reads or writes a site selection", () => {
    const source = fs.readFileSync(
        path.join(__dirname, "..", "..", "data_viz", "static", "js", "visualGeneration.js"), "utf8");
    for (const leftover of ["sitesFor", "sel.site", `"ea.s"`, `"fs.s"`, "ea-site-select", "found-site-select"]) {
        assert.ok(!source.includes(leftover), `visualGeneration.js still mentions ${leftover}`);
    }
});
