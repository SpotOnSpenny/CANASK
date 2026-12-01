// Behaviour in data_viz/static/js/main.js that only exists in the browser: the show / hide
// button on password fields, and the client half of two-step data source removal. Their server
// halves are covered by the Python suite.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { loadPage, htmxLoad } = require("./dom");

// ---------------------------------------------------------------------------------------------
// enhancePasswordFields
// ---------------------------------------------------------------------------------------------

const LOGIN = `
  <form id="login">
    <label for="pw">Password</label>
    <input type="password" class="form-control" id="pw" name="password">
    <div class="invalid-feedback">Required.</div>
    <button type="submit">Sign in</button>
  </form>`;

function toggleOf(document, id) {
    return document.getElementById(id).parentElement.querySelector("button.password-toggle");
}

test("every password field gets a show button named after its label", async () => {
    const { document } = await loadPage(LOGIN + `
      <label for="key">Site admin key</label><input type="password" id="key">`, ["main.js"]);
    assert.equal(toggleOf(document, "pw").getAttribute("aria-label"), "Show password");
    assert.equal(toggleOf(document, "key").getAttribute("aria-label"), "Show site admin key");
    assert.equal(toggleOf(document, "pw").type, "button");          // never submits the form
});

test("the button reveals the field and hides it again", async () => {
    const { document } = await loadPage(LOGIN, ["main.js"]);
    const input = document.getElementById("pw"), button = toggleOf(document, "pw");
    button.click();
    assert.equal(input.type, "text");
    assert.equal(button.getAttribute("aria-pressed"), "true");
    assert.equal(button.getAttribute("aria-label"), "Hide password");
    button.click();
    assert.equal(input.type, "password");
    assert.equal(button.getAttribute("aria-pressed"), "false");
});

test("a revealed field is hidden again when its form is sent", async () => {
    const { window, document } = await loadPage(LOGIN, ["main.js"]);
    const input = document.getElementById("pw");
    toggleOf(document, "pw").click();
    assert.equal(input.type, "text");
    document.getElementById("login").dispatchEvent(new window.Event("submit", { bubbles: true, cancelable: true }));
    assert.equal(input.type, "password");
    assert.equal(toggleOf(document, "pw").getAttribute("aria-label"), "Show password");
});

test("the field's error message moves in with it, so Bootstrap can still show it", async () => {
    const { document } = await loadPage(LOGIN, ["main.js"]);
    const group = document.getElementById("pw").parentElement;
    assert.ok(group.classList.contains("input-group"));
    assert.ok(group.classList.contains("has-validation"));
    assert.equal(group.querySelector(".invalid-feedback").textContent, "Required.");
});

test("a field already in an input group keeps that group", async () => {
    const { document } = await loadPage(`
      <div class="input-group" id="existing"><span class="input-group-text">Key</span>
        <input type="password" id="pw" class="form-control form-control-sm"></div>`, ["main.js"]);
    assert.equal(document.getElementById("pw").parentElement.id, "existing");
    assert.ok(toggleOf(document, "pw").classList.contains("btn-sm"));
});

test("a field is never given two buttons", async () => {
    const { window, document } = await loadPage(LOGIN, ["main.js"]);
    window.enhancePasswordFields(document);
    htmxLoad(window, document.getElementById("login"));
    assert.equal(document.querySelectorAll("button.password-toggle").length, 1);
});

test("a field swapped in later by htmx gets its button too", async () => {
    const { window, document } = await loadPage(`<div id="modal-container"></div>`, ["main.js"]);
    const host = document.getElementById("modal-container");
    host.innerHTML = `<form><label for="own">Your password</label><input type="password" id="own"></form>`;
    assert.equal(document.querySelectorAll("button.password-toggle").length, 0);
    htmxLoad(window, host.firstElementChild);
    assert.equal(toggleOf(document, "own").getAttribute("aria-label"), "Show your password");
});

test("other kinds of field are left alone", async () => {
    const { document } = await loadPage(`<input type="text" id="name"><input type="email" id="mail">`, ["main.js"]);
    assert.equal(document.querySelectorAll("button.password-toggle").length, 0);
});

// ---------------------------------------------------------------------------------------------
// initSourceRemovalConfirm: the "Manage data sources" modal
// ---------------------------------------------------------------------------------------------

// The modal as group_data_sources_modal.jinja renders it: Alpha and Beta attached, Gamma not,
// Locked attached but not this person's to change.
const SOURCES_MODAL = `
  <form id="group-sources-form">
    <div class="modal-body">
      <input class="source-check" type="checkbox" name="source_ids" value="1" data-source-name="Alpha" checked>
      <input class="source-check" type="checkbox" name="source_ids" value="2" data-source-name="Beta &amp; <b>Co</b>" checked>
      <input class="source-check" type="checkbox" name="source_ids" value="3" data-source-name="Gamma">
      <input class="source-check" type="checkbox" name="source_ids" value="4" data-source-name="Locked" checked disabled>
      <div id="source-remove-warning" class="alert alert-danger d-none"><ul id="source-remove-list"></ul></div>
    </div>
    <button type="submit" class="btn btn-primary">Save Changes</button>
  </form>`;

async function sourcesModal() {
    const page = await loadPage(`<div id="modal-container"></div>`, ["main.js"]);
    const host = page.document.getElementById("modal-container");
    host.innerHTML = SOURCES_MODAL;
    const form = host.querySelector("form");
    htmxLoad(page.window, form);                      // htmx loading the modal wires it up
    const box = (value) => form.querySelector(`.source-check[value="${value}"]`);
    return {
        ...page, form, box,
        warning: form.querySelector("#source-remove-warning"),
        button: form.querySelector("button[type='submit']"),
        // The user toggles a box.
        toggle(value) {
            box(value).checked = !box(value).checked;
            box(value).dispatchEvent(new page.window.Event("change", { bubbles: true }));
        },
        // Pressing Save: htmx asks the form to configure the request. Returns whether the
        // request would go out, and the parameters it would carry.
        save() {
            const event = new page.window.CustomEvent("htmx:configRequest",
                { bubbles: true, cancelable: true, detail: { parameters: {}, headers: {} } });
            form.dispatchEvent(event);
            return { sent: !event.defaultPrevented, parameters: event.detail.parameters };
        },
    };
}

test("the first Save that would remove a source is held, and says what would go", async () => {
    const modal = await sourcesModal();
    modal.toggle("1");
    const first = modal.save();
    assert.equal(first.sent, false);
    assert.equal(modal.warning.classList.contains("d-none"), false);
    assert.deepEqual(Array.from(modal.form.querySelectorAll("#source-remove-list li")).map(li => li.textContent), ["Alpha"]);
    assert.equal(modal.button.textContent, "Yes, remove it");
    assert.ok(modal.button.classList.contains("btn-danger"));
});

test("the second press goes out carrying the confirmation the route requires", async () => {
    const modal = await sourcesModal();
    modal.toggle("1");
    modal.save();
    const second = modal.save();
    assert.equal(second.sent, true);
    assert.deepEqual(second.parameters, { confirm_remove: "1" });
});

test("several removals are listed and counted, with names shown as text", async () => {
    const modal = await sourcesModal();
    modal.toggle("1");
    modal.toggle("2");
    modal.save();
    const items = Array.from(modal.form.querySelectorAll("#source-remove-list li"));
    assert.deepEqual(items.map(li => li.textContent), ["Alpha", "Beta & <b>Co</b>"]);
    assert.equal(modal.form.querySelector("#source-remove-list b"), null);       // not parsed as HTML
    assert.equal(modal.button.textContent, "Yes, remove 2 data sources");
});

test("changing a box after the warning is a new decision: it asks again", async () => {
    const modal = await sourcesModal();
    modal.toggle("1");
    modal.save();
    modal.toggle("3");                               // also add Gamma
    assert.ok(modal.warning.classList.contains("d-none"));
    assert.equal(modal.button.textContent, "Save Changes");
    assert.ok(modal.button.classList.contains("btn-primary"));
    const again = modal.save();
    assert.equal(again.sent, false);                 // held again, not sent as confirmed
    assert.deepEqual(again.parameters, {});
});

test("putting the source back withdraws the warning and nothing is sent as a removal", async () => {
    const modal = await sourcesModal();
    modal.toggle("1");
    modal.save();
    modal.toggle("1");                               // tick it again: back where it started
    assert.ok(modal.warning.classList.contains("d-none"));
    const result = modal.save();
    assert.equal(result.sent, false);                // nothing changed at all
    assert.ok(modal.form.querySelector(".no-change-alert"));
});

test("additions alone go straight out, with no confirmation", async () => {
    const modal = await sourcesModal();
    modal.toggle("3");
    const result = modal.save();
    assert.equal(result.sent, true);
    assert.deepEqual(result.parameters, {});
    assert.ok(modal.warning.classList.contains("d-none"));
});

test("a Save with nothing changed is held, with one notice however often it is pressed", async () => {
    const modal = await sourcesModal();
    assert.equal(modal.save().sent, false);
    assert.equal(modal.save().sent, false);
    assert.equal(modal.form.querySelectorAll(".no-change-alert").length, 1);
});

test("a locked box is never treated as a removal", async () => {
    // The server keeps a locked source attached whatever is sent, so warning about it would lie.
    const modal = await sourcesModal();
    modal.box("4").checked = false;                  // not reachable by a click: the box is disabled
    modal.toggle("3");
    const result = modal.save();
    assert.equal(result.sent, true);
    assert.deepEqual(result.parameters, {});
    assert.ok(modal.warning.classList.contains("d-none"));
});

test("loading the modal twice does not wire it up twice", async () => {
    const modal = await sourcesModal();
    htmxLoad(modal.window, modal.form);
    modal.toggle("1");
    assert.equal(modal.save().sent, false);          // one handler arms...
    assert.deepEqual(modal.save().parameters, { confirm_remove: "1" });   // ...and the next press confirms
});

test("a page without the modal is left alone", async () => {
    const { window, document } = await loadPage(`<div id="other"></div>`, ["main.js"]);
    htmxLoad(window, document.getElementById("other"));   // must not throw
});
