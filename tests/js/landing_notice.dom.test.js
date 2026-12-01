// The one-time "which chart do you want to see first?" notice on a province page
// (renderLandingNotice / chooseLanding in data_viz/static/js/visualGeneration.js): shown to
// someone whose groups picked different starting charts and who has not chosen their own yet.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { loadPage, flashes } = require("./dom");

const PICKS = {
    options: [
        { group: "Team A", visual: "alpha", visual_id: 11, label: "Alpha chart" },
        { group: "Team <b>B</b>", visual: "beta", visual_id: 12, label: "Beta chart" },
    ],
    active: "alpha",
};

// A province page with the notice's host element, on `scope`, showing "alpha".
async function provincePage({ scope = "yukon", picks = PICKS } = {}) {
    const page = await loadPage(`<div id="vis-landing-notice" class="d-none"></div>`,
        ["main.js", "visualGeneration.js"], { url: `http://localhost/v1/province/${scope}` });
    const { window } = page;
    window.__picks = picks;
    window.__scope = scope;
    // The page's own globals (top-level `let`s in the bundle), as fetchRegionData leaves them.
    page.run(`
        province = window.__scope;
        landingChoice = window.__picks;
        currentVisual = "alpha";
        visuals = { "default-visuals": { [window.__scope]: "alpha" },
                    [window.__scope]: { alpha: { type: "line" }, beta: { type: "line" } } };
        window.__redraws = 0;
        masterLoop = function () { window.__redraws += 1; };
        resetVisualControl = function () {};
    `);
    window.renderLandingNotice();
    const host = page.document.getElementById("vis-landing-notice");
    return {
        ...page, host,
        buttons: () => Array.from(host.querySelectorAll(".landing-notice-actions button")),
        shown: () => !host.classList.contains("d-none") && host.children.length > 0,
        state: () => ({
            current: page.run("currentVisual"),
            opensOn: page.run("visuals['default-visuals'][window.__scope]"),
            stillAsking: page.run("landingChoice !== null"),
            redraws: window.__redraws,
        }),
        // Let the click's fetch and what follows it finish.
        settle: () => new Promise((resolve) => setTimeout(resolve, 0)),
    };
}

function answer(status, body) {
    return async () => ({ ok: status >= 200 && status < 300, status, json: async () => body });
}

test("it offers every pick, and marks the one showing now", async () => {
    const page = await provincePage();
    assert.equal(page.shown(), true);
    assert.deepEqual(page.buttons().map(b => b.textContent),
                     ["Alpha chart (Team A, showing now)", "Beta chart (Team <b>B</b>)"]);
});

test("group and chart names go in as text, never as markup", async () => {
    const page = await provincePage();
    assert.equal(page.host.querySelector("b"), null);
});

test("there is no notice without a disagreement to ask about", async () => {
    for (const picks of [null, { options: [PICKS.options[0]], active: "alpha" }, { active: "alpha" }]) {
        const page = await provincePage({ picks });
        assert.equal(page.shown(), false);
        assert.equal(page.buttons().length, 0);
    }
});

test("the x hides it for this browser session, on this page only", async () => {
    const page = await provincePage();
    page.host.querySelector(".landing-notice-close").click();
    assert.equal(page.shown(), false);
    page.window.renderLandingNotice();                     // e.g. the menu is rebuilt
    assert.equal(page.shown(), false);
    page.run(`province = "ontario"`);              // another page is asked on its own
    page.window.renderLandingNotice();
    assert.equal(page.shown(), true);
    assert.equal(page.state().stillAsking, true);          // dismissing is not choosing
});

test("choosing another chart saves it as theirs and switches to it", async () => {
    const page = await provincePage();
    page.recorded.respond = answer(200, { default: "beta" });
    page.buttons()[1].click();
    await page.settle();
    const [[url, options]] = page.recorded.fetches;
    assert.equal(url, "/v1/landing-choice/yukon");
    assert.equal(options.method, "POST");
    assert.equal(options.body.get("visual_id"), "12");
    assert.equal(options.headers["X-CSRFToken"], "csrf-token-value");
    assert.deepEqual(page.state(), { current: "beta", opensOn: "beta", stillAsking: false, redraws: 1 });
    assert.equal(page.shown(), false);
    assert.equal(flashes(page.document)[0].level, "success");
});

test("choosing the chart already showing still saves it, without redrawing", async () => {
    // That is what stops the notice coming back.
    const page = await provincePage();
    page.recorded.respond = answer(200, { default: "alpha" });
    page.buttons()[0].click();
    await page.settle();
    assert.equal(page.recorded.fetches[0][1].body.get("visual_id"), "11");
    assert.deepEqual(page.state(), { current: "alpha", opensOn: "alpha", stillAsking: false, redraws: 0 });
    assert.equal(page.shown(), false);
});

test("a refusal shows the server's reason and leaves the page as it was", async () => {
    const page = await provincePage();
    page.recorded.respond = answer(400, { error: "That isn't a chart you can start this page on." });
    page.buttons()[1].click();
    await page.settle();
    assert.deepEqual(flashes(page.document),
                     [{ text: "That isn't a chart you can start this page on.", level: "danger" }]);
    assert.deepEqual(page.state(), { current: "alpha", opensOn: "alpha", stillAsking: true, redraws: 0 });
    assert.equal(page.shown(), true);
});

test("a failed request says it could not be confirmed and changes nothing", async () => {
    const page = await provincePage();
    page.recorded.respond = async () => { throw new Error("offline"); };
    page.buttons()[1].click();
    await page.settle();
    assert.match(flashes(page.document)[0].text, /couldn't confirm/);
    assert.deepEqual(page.state(), { current: "alpha", opensOn: "alpha", stillAsking: true, redraws: 0 });
});

test("a 200 that is not the server's own answer is not treated as saved", async () => {
    // e.g. a redirect to the sign-in page, followed to a 200 HTML document.
    const page = await provincePage();
    page.recorded.respond = async () => ({ ok: true, status: 200, json: async () => { throw new Error("not JSON"); } });
    page.buttons()[1].click();
    await page.settle();
    assert.match(flashes(page.document)[0].text, /couldn't confirm/);
    assert.equal(page.state().stillAsking, true);
});

test("if they moved to another page while it was saving, that page is not touched", async () => {
    const page = await provincePage();
    page.recorded.respond = async () => {
        // An HTMX navigation replaces the page's globals before the answer arrives.
        page.run(`
            province = "ontario"; window.__scope = "ontario"; landingChoice = null; currentVisual = "gamma";
            visuals = { "default-visuals": { ontario: "gamma" }, ontario: { gamma: { type: "line" } } };`);
        return { ok: true, status: 200, json: async () => ({ default: "beta" }) };
    };
    page.buttons()[1].click();
    await page.settle();
    assert.deepEqual(page.state(), { current: "gamma", opensOn: "gamma", stillAsking: false, redraws: 0 });
    assert.deepEqual(flashes(page.document), []);
});
