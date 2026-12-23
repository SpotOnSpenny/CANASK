// A page for the DOM tests: jsdom, with the site's own scripts evaluated in it the way the
// browser's bundle does (one shared global scope, in bundle order). Needs `npm ci` (jsdom is
// the one dev dependency in package.json).
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { JSDOM, VirtualConsole } = require("jsdom");

const JS_DIR = path.join(__dirname, "..", "..", "data_viz", "static", "js");

// `body` is the page's HTML. `scripts` are file names under data_viz/static/js, evaluated in
// order once the document has finished loading (as for a script at the end of the page), so
// "run now or wait for DOMContentLoaded" code takes its run-now path. Resolves to the jsdom
// window plus what the stubs recorded.
async function loadPage(body, scripts, { url = "http://localhost/" } = {}) {
    const dom = new JSDOM(
        `<!doctype html><html><head><meta name="csrf-token" content="csrf-token-value"></head>
         <body><div id="flashed-messages-container"></div>${body}</body></html>`,
        // A VirtualConsole that goes nowhere: the code under test logs its handled failures
        // with console.error, which would otherwise be printed into the test run.
        { url, runScripts: "outside-only", pretendToBeVisual: true, virtualConsole: new VirtualConsole() });
    const { window } = dom;
    if (window.document.readyState !== "complete") {
        await new Promise((resolve) => window.addEventListener("load", resolve, { once: true }));
    }
    const recorded = { fetches: [], scrolledIntoView: 0, scrolledTo: [] };

    // What the bundle expects from the libraries loaded before it, and what jsdom lacks.
    window.htmx = { config: {} };
    window.bootstrap = { Modal: { getOrCreateInstance: () => ({ show() {}, hide() {} }) } };
    window.CSS = window.CSS || {};
    window.CSS.escape = window.CSS.escape || ((value) => String(value).replace(/["\\]/g, "\\$&"));
    window.Element.prototype.scrollIntoView = function () { recorded.scrolledIntoView += 1; };
    window.Element.prototype.scrollTo = function (options) { recorded.scrolledTo.push({ id: this.id, ...options }); };
    window.matchMedia = window.matchMedia || ((query) => ({ matches: false, media: query }));
    window.AbortSignal.timeout = window.AbortSignal.timeout || (() => new window.AbortController().signal);
    window.fetch = async (...args) => {
        recorded.fetches.push(args);
        if (!recorded.respond) throw new Error("no fetch expected");
        return recorded.respond(...args);
    };

    // Run as SCRIPTS in the page's global scope, not through window.eval: a script's top-level
    // `let` / `const` (the bundle's page state: province, landingChoice, visuals...) are then
    // shared with every later script, as in the browser. An eval would keep them to itself.
    const context = dom.getInternalVMContext();
    const run = (code, filename = "test-setup.js") => new vm.Script(code, { filename }).runInContext(context);
    for (const name of scripts) {
        run(fs.readFileSync(path.join(JS_DIR, name), "utf8"), name);
    }
    return { window, document: window.document, recorded, run };
}

// What htmx does after swapping new content in: fire htmx:load on it.
function htmxLoad(window, element) {
    element.dispatchEvent(new window.CustomEvent("htmx:load", { bubbles: true, detail: { elt: element } }));
}

function flashes(document) {
    return Array.from(document.querySelectorAll("#flashed-messages-container .alert"))
        .map((alert) => ({ text: alert.textContent, level: alert.className.match(/alert-(\w+)/)[1] }));
}

module.exports = { loadPage, htmxLoad, flashes };
