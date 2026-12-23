// CSRF token handling for htmx requests
document.body.addEventListener('htmx:configRequest', (event) => {
    event.detail.headers['X-CSRFToken'] = document.querySelector('meta[name="csrf-token"]').getAttribute('content');
});

// The server rotates the CSRF token at privilege change (login clears the session), but the login
// response is an HTMX partial swap that never re-renders base.jinja's meta tag. It hands the fresh
// token over via an HX-Trigger event instead; keep the meta tag current so configRequest above
// sends a token that matches the new session.
document.body.addEventListener('csrfTokenRefresh', (event) => {
    document.querySelector('meta[name="csrf-token"]').setAttribute('content', event.detail.token);
});

// Client-side flash, same markup the server's after_request hook injects OOB (base.jinja owns the
// #flashed-messages-container). Text goes in via textContent, never innerHTML.
function showFlash(text, category) {
  let container = document.getElementById("flashed-messages-container");
  if (!container) return;
  let wrap = document.createElement("div");
  wrap.className = "position-fixed top-0 start-50 translate-middle-x pt-3";
  wrap.style.cssText = "z-index: 1050; width: 50%;";
  let alert = document.createElement("div");
  alert.className = `alert alert-${category} alert-dismissible fade show`;
  alert.setAttribute("role", "alert");
  alert.textContent = text;
  let close = document.createElement("button");
  close.type = "button";
  close.className = "btn-close";
  close.setAttribute("data-bs-dismiss", "alert");
  alert.appendChild(close);
  wrap.appendChild(alert);
  container.replaceChildren(wrap);
}

// htmx 1.9 does not swap 4xx/5xx responses, so a failed hx-* request is a silent no-op unless the
// page handles it. Pages whose actions can answer an error status opt in with data-hx-flash-errors
// on an ancestor: the Feedback inbox (a card another admin already deleted -> 404, a failed commit
// -> 500) and My account / confirm-email (rate-limited forms -> 429). Everything else keeps its
// own existing error handling.
document.body.addEventListener("htmx:responseError", (event) => {
  let elt = event.detail.elt;
  if (!elt || !elt.closest("[data-hx-flash-errors]")) return;
  let status = event.detail.xhr ? event.detail.xhr.status : 0;
  let text;
  if (status === 404) {
    text = "That item no longer exists. Reload the page to refresh the list.";
  } else if (status === 403) {
    text = "You don't have permission to do that.";
  } else if (status === 429) {
    text = "Too many attempts. Please wait a few minutes and try again.";
  } else {
    text = `That action failed (${status || "network error"}). Please try again.`;
  }
  showFlash(text, "danger");
});

// --- reCAPTCHA v3 -----------------------------------------------------------------------------
// The site key is rendered into a <meta> only when reCAPTCHA is enabled (see base.jinja); when it's
// absent (dev, RECAPTCHA_ENABLED=false) every helper below no-ops and the server verifier returns
// ok, so forms submit normally.
function recaptchaSiteKey() {
  let meta = document.querySelector('meta[name="recaptcha-site-key"]');
  return meta ? meta.getAttribute("content") : "";
}

// Resolve to a fresh v3 token for `action`, or "" when reCAPTCHA is disabled / unavailable (the
// server fails closed on an empty token when enabled, so "" is safe to submit). Never rejects, so
// callers don't have to guard the promise. Fetched per-submit because v3 tokens expire in ~2 min.
function recaptchaToken(action) {
  return new Promise((resolve) => {
    let siteKey = recaptchaSiteKey();
    if (!siteKey || typeof grecaptcha === "undefined") {
      resolve("");
      return;
    }
    grecaptcha.ready(() => {
      grecaptcha.execute(siteKey, { action: action }).then(resolve, () => resolve(""));
    });
  });
}

function setHiddenField(form, name, value) {
  let input = form.querySelector('input[name="' + name + '"]');
  if (!input) {
    input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    form.appendChild(input);
  }
  input.value = value;
}

// reCAPTCHA-gated HTMX forms opt in via data-recaptcha-action="<action>" (login, forgot_password, ...):
// hold the request through htmx:confirm, fetch a token for that action, inject it as recaptcha-token,
// then resume via issueRequest (which re-serializes the form, picking up the injected field). When
// reCAPTCHA is disabled we don't intercept and the form posts as-is.
document.body.addEventListener("htmx:confirm", (event) => {
  let elt = event.detail.elt;
  let action = elt && elt.getAttribute && elt.getAttribute("data-recaptcha-action");
  if (!action) return;
  if (!recaptchaSiteKey()) return;            // disabled -> let HTMX proceed normally
  event.preventDefault();
  recaptchaToken(action).then((token) => {
    setHiddenField(elt, "recaptcha-token", token);
    event.detail.issueRequest(true);          // resume; true skips re-firing this confirm
  });
});

// --- Bootstrap-modal replacement for hx-confirm ------------------------------------------------
// Intercepts every hx-confirm'd request (event.detail.question is only set when hx-confirm is
// present, so the login/reCAPTCHA gate above and plain requests pass through untouched), holds the
// request, and shows the static #confirmActionModal from base.jinja. Confirm resumes the request
// via issueRequest(true); Cancel/X/backdrop/Esc just hide and drop it.
// Optional per-trigger attributes: data-confirm-title, data-confirm-button, data-confirm-class.
(function () {
  let pendingIssueRequest = null;
  let modalEl = document.getElementById("confirmActionModal");
  let okBtn = document.getElementById("confirm-action-ok");
  if (!modalEl || !okBtn) return;

  document.body.addEventListener("htmx:confirm", (event) => {
    if (!event.detail.question) return;
    event.preventDefault();

    let elt = event.detail.elt;
    // textContent throughout: confirm strings contain user-supplied values (invite emails)
    document.getElementById("confirm-action-title").textContent =
      elt.getAttribute("data-confirm-title") || "Please Confirm";
    document.getElementById("confirm-action-message").textContent = event.detail.question;
    okBtn.textContent = elt.getAttribute("data-confirm-button") || "Confirm";
    okBtn.className = "btn " + (elt.getAttribute("data-confirm-class") || "btn-primary");

    pendingIssueRequest = event.detail.issueRequest;
    bootstrap.Modal.getOrCreateInstance(modalEl).show();
  });

  // Wired once; the pending request is captured-and-cleared per open, so nothing stacks.
  okBtn.addEventListener("click", () => {
    let issue = pendingIssueRequest;
    pendingIssueRequest = null;
    okBtn.blur(); // avoid Chrome's aria-hidden-on-focused-element warning on hide
    bootstrap.Modal.getOrCreateInstance(modalEl).hide();
    if (issue) issue(true);
  });

  // Any dismissal path (Cancel, X, backdrop, Esc) drops the held request.
  modalEl.addEventListener("hidden.bs.modal", () => {
    pendingIssueRequest = null;
  });
})();

//HTMX config to exclude history cache and require server request on back/forward
htmx.config.historyCacheSize = 0;
htmx.config.refreshOnHistoryMiss = true;
// Parse swap responses with <template> tags. Without this, a response whose main
// content is a bare <tr> (e.g. the group/user/invite row partials) is parsed in a
// table context that foster-parents the appended out-of-band flash <div>, throwing
// "querySelectorAll is not a function" and wiping out the swapped row.
htmx.config.useTemplateFragments = true;


// Initiate the mobile nav when it's present on the page
function toggleHamburger(e, navToggle, bars) {
    bars.forEach((bar) => bar.classList.toggle("x"));
    navToggle.classList.toggle("menu-active");
    navLinks.forEach((link) => link.classList.toggle("visible"));
    navLinkContainer.classList.toggle("expanded");
    mobileTitle.classList.toggle("visible");
}

function initMobileNav(){
  let navToggle = document.querySelector(".nav-toggle");
  let navLinks = document.querySelectorAll(".nav-title, .mobile-nav-link");
  let mobileTitle = document.querySelector(".mobile-title");
  let navLinkContainer = document.querySelector("#mobile-nav-link-container");
  let bars = document.querySelectorAll(".bar");

  // Helper: toggle the hamburger state
  function toggleHamburger() {
    navToggle.classList.toggle("active");
    bars.forEach((bar) => bar.classList.toggle("x"));
  }

  // Click handler for the mobile title
  mobileTitle.addEventListener("click", () => {
    if (navLinkContainer.classList.contains("expanded")) {
      toggleHamburger();
    }
  });

  // Example: toggle menu open/close
  navToggle.addEventListener("click", () => {
    navLinkContainer.classList.toggle("expanded");
    toggleHamburger();
  });

  // Optional: close menu when a link is clicked
  navLinks.forEach((link) => {
    link.addEventListener("click", () => {
      if (navLinkContainer.classList.contains("expanded")) {
        navLinkContainer.classList.remove("expanded");
        toggleHamburger();
      }
    });
  });
}

// Initiate the feedback form when it's present on the page
function initFeedback() {
  let feedbackToggle = document.querySelector(".feedback-toggle");
  let feedbackContent = document.querySelector(".feedback-content-container");
  let feedbackClose = document.querySelector(".feedback-close");

  function toggleFeedback() {
    feedbackContent.classList.toggle("feedback-visible");
    feedbackToggle.classList.toggle("feedback-toggle-invisible");
  }

  feedbackToggle.addEventListener("click", toggleFeedback);
  feedbackClose.addEventListener("click", toggleFeedback);

  // reCAPTCHA v3 is invisible (no widget callback like v2), so intercept the submit, fetch a token,
  // then run the existing validate+fetch path. Guarded so re-init doesn't stack listeners.
  let feedbackForm = document.getElementById("feedback-form");
  if (feedbackForm && !feedbackForm.dataset.recaptchaWired) {
    feedbackForm.dataset.recaptchaWired = "true";
    feedbackForm.addEventListener("submit", (e) => {
      e.preventDefault();
      recaptchaToken("feedback").then((token) => feedbackSubmit(token));
    });
  }

  // Character countdown: the textarea's maxlength silently stops input at the limit, so once the
  // message is within data-warn-within characters of data-max (both rendered by the server from
  // MAX_FEEDBACK_BODY) show an amber countdown, turning red when the limit is reached. Same re-init guard.
  let feedbackMessage = document.getElementById("feedback-message");
  let charCount = document.getElementById("feedback-char-count");
  if (feedbackForm && feedbackMessage && charCount && !feedbackMessage.dataset.countWired) {
    feedbackMessage.dataset.countWired = "true";
    let max = parseInt(feedbackMessage.dataset.max, 10) || parseInt(feedbackMessage.getAttribute("maxlength"), 10);
    let warnWithin = parseInt(feedbackMessage.dataset.warnWithin, 10) || 100;
    let updateCount = () => {
      let left = max - feedbackMessage.value.length;
      if (left > warnWithin) {
        charCount.hidden = true;
        charCount.textContent = "";
        return;
      }
      charCount.hidden = false;
      charCount.classList.toggle("at-limit", left <= 0);
      charCount.textContent = left <= 0
        ? `${max} character limit reached`
        : `Approaching ${max} character limit: ${left} character${left === 1 ? "" : "s"} left`;
    };
    feedbackMessage.addEventListener("input", updateCount);
    // form.reset() (after a successful submit) clears the value AFTER the reset event fires.
    feedbackForm.addEventListener("reset", () => setTimeout(updateCount, 0));
    updateCount();
  }
}

const GENERIC_FEEDBACK_ERROR = "There was an error submitting your feedback. Please try again later.";

// Render an error alert into the feedback widget. The message is built with textContent so a
// server-supplied string is never parsed as HTML.
function showFeedbackError(alertContainer, message) {
  let alert = document.createElement("div");
  alert.className = "alert alert-danger alert-dismissible fade show";
  alert.setAttribute("role", "alert");
  let p = document.createElement("p");
  p.style.marginBottom = "0";
  let strong = document.createElement("strong");
  strong.style.marginRight = "2px";
  strong.textContent = "Error! ";
  p.appendChild(strong);
  p.appendChild(document.createTextNode(message));
  let close = document.createElement("button");
  close.type = "button";
  close.className = "btn-close";
  close.setAttribute("data-bs-dismiss", "alert");
  close.setAttribute("aria-label", "Close");
  alert.appendChild(p);
  alert.appendChild(close);
  alertContainer.replaceChildren(alert);
}

function feedbackSubmit(token) {
  // validate the form has required fields
  let feedbackForm = document.getElementById("feedback-form")
  let feedbackData = new FormData(feedbackForm);
  let feedbackMessage = document.getElementById("feedback-message");
  let emailField = document.getElementById("feedback-email");
  // Email is OPTIONAL (the server accepts a blank one). When given, defer to the browser's
  // type="email" constraint -- the old hand-rolled regex rejected blank emails, "+" addresses, and
  // TLDs longer than three letters, so those submissions never reached the server at all. The
  // server re-validates with email_validator either way.
  let email = (feedbackData.get("email") || "").trim();
  if (email && !emailField.checkValidity()) {
    emailField.classList.add("is-invalid");
    emailField.value = "";
    emailField.placeholder = `"${email}"  is not a valid email address!`;
  } else if ((feedbackData.get("feedback") || "").trim() == "") {
    feedbackMessage.classList.add("is-invalid");
    feedbackMessage.value = "";
    feedbackMessage.placeholder = "This field cannot be blank";
  } else {
    try {
      emailField.classList.remove("is-invalid");
      feedbackMessage.classList.remove("is-invalid");
    } catch {}
    // submit the form data with the recaptcha token and the page the user is looking at
    // (hx-push-url keeps window.location current as the SPA navigates). The server validates it
    // and includes it in the stored row + the notification email.
    feedbackData.append("recaptcha-token", token);
    feedbackData.append("page", window.location.pathname + window.location.search);
    let alertContainer = document.getElementById("form-alerts");
    fetch("/feedback", {
      method: "POST",
      headers:{
        "X-CSRFToken": document.querySelector("meta[name='csrf-token']").getAttribute("content")
      },
      body: feedbackData,
    })
      .then((response) =>
        // Every reply is JSON. A 4xx carries an actionable message from the server (over-length
        // text, bad email, reCAPTCHA, rate limit) that the submitter can act on; "try again later"
        // is only right for a 5xx / network failure.
        response.json().catch(() => ({})).then((data) => {
          if (response.ok) return data;
          let message = (response.status < 500 && data && data.message) ? data.message : GENERIC_FEEDBACK_ERROR;
          return Promise.reject(new Error(message));
        }))
      .then((data) => {
        if (data["status"] == "success") {
          let feedbackAlert = `<div class="alert alert-success alert-dismissible fade show" role="alert">
          <p style="margin-bottom:0;"><strong style="margin-right: 2px;">Success! </strong> Your feedback has been submitted. Thank you for your input. </p>
          <button type="button" class="btn-close" data-bs-dismiss="alert" aria-label="Close"></button>
          </div>`;
          alertContainer.innerHTML = feedbackAlert;
          feedbackForm.reset();
        } else {
          showFeedbackError(alertContainer, GENERIC_FEEDBACK_ERROR);
        }
      })
      .catch((error) => {
        showFeedbackError(alertContainer, (error && error.message) || GENERIC_FEEDBACK_ERROR);
      });
  }
}

// --- Show / hide password ---------------------------------------------------------------------
// Every password-type field on the site (sign-in, invite, reset, the account page, and the
// "your password" / "site admin key" confirmations in the admin modals) gets an eye button that
// reveals what was typed. It is added here, once, rather than in each template: a field added
// later gets it for free, including fields that arrive in an HTMX swap (modals, account tabs).
function enhancePasswordFields(root) {
  const scope = root && root.querySelectorAll ? root : document;
  const fields = Array.from(scope.querySelectorAll('input[type="password"]'));
  if (scope.matches && scope.matches('input[type="password"]')) fields.unshift(scope);
  fields.forEach((input) => {
    if (input.dataset.passwordToggle) return;
    input.dataset.passwordToggle = "on";

    // The button sits in an input group with the field. A Bootstrap ".invalid-feedback" message
    // only shows as a LATER SIBLING of its field, so one that followed the field moves in too.
    let group = input.parentElement;
    if (!group.classList.contains("input-group")) {
      const feedback = input.nextElementSibling;
      group = document.createElement("div");
      group.className = "input-group password-toggle-group";
      input.parentElement.insertBefore(group, input);
      group.appendChild(input);
      if (feedback && feedback.classList.contains("invalid-feedback")) {
        group.classList.add("has-validation");
        group.appendChild(feedback);
      }
    }

    // Name the button after the field's own label ("Show site admin key"), not just "password".
    const label = input.id ? document.querySelector(`label[for="${CSS.escape(input.id)}"]`) : null;
    const what = (label ? label.textContent.trim().toLowerCase() : "") || "password";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-outline-secondary password-toggle"
      + (input.classList.contains("form-control-sm") ? " btn-sm" : "");
    const icon = document.createElement("i");
    icon.className = "bi bi-eye";
    icon.setAttribute("aria-hidden", "true");
    button.appendChild(icon);
    const show = (visible) => {
      input.type = visible ? "text" : "password";
      icon.className = visible ? "bi bi-eye-slash" : "bi bi-eye";
      button.setAttribute("aria-pressed", visible ? "true" : "false");
      button.setAttribute("aria-label", `${visible ? "Hide" : "Show"} ${what}`);
      button.title = `${visible ? "Hide" : "Show"} ${what}`;
    };
    show(false);
    button.addEventListener("click", () => show(input.type === "password"));
    input.insertAdjacentElement("afterend", button);
    input._hidePassword = () => show(false);
  });
}

// A revealed field goes back to hidden when its form is sent, so the browser treats it as a
// password again (autofill, "save password") and it is not left readable on screen.
document.addEventListener("submit", (event) => {
  if (!event.target || !event.target.querySelectorAll) return;
  event.target.querySelectorAll("input[data-password-toggle]").forEach((input) => {
    if (input._hidePassword) input._hidePassword();
  });
}, true);

// --- "Manage data sources" modal (v1/partials/group_data_sources_modal.jinja) ----------------
// Removing a data source from a group is two-step. The first Save that would detach one is held
// here: the modal's warning lists what is about to go and the button becomes the confirmation.
// The second press sends confirm_remove=1, which the route requires for any removal. Changing
// a checkbox after the warning appeared is a new decision, so it asks again. A Save with nothing
// changed is held too, with a notice. Locked (disabled) boxes are never counted as removals:
// the server keeps those attached whatever is sent.
function initSourceRemovalConfirm(root) {
  if (!root || !root.querySelector) return;
  const form = root.id === "group-sources-form" ? root : root.querySelector("#group-sources-form");
  if (!form || form.dataset.removalConfirm) return;
  form.dataset.removalConfirm = "on";

  const checks = Array.from(form.querySelectorAll(".source-check"));
  // Initial state so we can block a no-op submit and tell a removal from an addition
  const initial = {};
  checks.forEach((cb) => { initial[cb.value] = cb.checked; });

  const warning = form.querySelector("#source-remove-warning");
  const removeList = form.querySelector("#source-remove-list");
  const submit = form.querySelector('button[type="submit"]');
  const submitLabel = submit.textContent;
  let armed = false;   // the removal warning is showing: the next submit is the confirmation

  function disarm() {
    armed = false;
    if (warning) warning.classList.add("d-none");
    submit.textContent = submitLabel;
    submit.classList.remove("btn-danger");
    submit.classList.add("btn-primary");
  }
  // Any change after the warning appeared is a new decision: ask again.
  checks.forEach((cb) => cb.addEventListener("change", disarm));

  form.addEventListener("htmx:configRequest", (event) => {
    const changed = checks.some((cb) => cb.checked !== initial[cb.value]);
    if (!changed) {
      event.preventDefault();
      const modalBody = form.querySelector(".modal-body");
      if (!modalBody.querySelector(".no-change-alert")) {
        const alert = document.createElement("div");
        alert.className = "alert alert-warning alert-dismissible fade show no-change-alert";
        alert.innerHTML = `No changes were made. <button type="button" class="btn-close" data-bs-dismiss="alert"></button>`;
        modalBody.insertBefore(alert, modalBody.firstChild);
      }
      return;
    }

    const removing = checks.filter((cb) => initial[cb.value] && !cb.checked && !cb.disabled);
    if (!removing.length || !warning) return;   // additions only: nothing to confirm
    if (!armed) {
      // First press: hold the request and show what is about to be removed.
      event.preventDefault();
      removeList.innerHTML = "";
      removing.forEach((cb) => {
        const li = document.createElement("li");
        li.textContent = cb.dataset.sourceName;   // textContent: names are data
        removeList.appendChild(li);
      });
      warning.classList.remove("d-none");
      submit.textContent = removing.length === 1
        ? "Yes, remove it" : `Yes, remove ${removing.length} data sources`;
      submit.classList.remove("btn-primary");
      submit.classList.add("btn-danger");
      armed = true;
      warning.scrollIntoView({ block: "nearest" });
      return;
    }
    // Second press: this is the confirmation the route requires.
    event.detail.parameters["confirm_remove"] = "1";
  });
}

// ---------------------------------------------------------------- Data Updates ----------
// All delegated from the document, so content htmx swaps in later needs no wiring.

// Dispatches a real "change" on a run-log filter: htmx is listening for it and reloads the log.
function changeRunFilters(values) {
  let changed = null;
  for (const [id, value] of Object.entries(values)) {
    const select = document.getElementById(id);
    if (select && select.value !== value) {
      select.value = value;
      changed = select;
    }
  }
  if (changed) changed.dispatchEvent(new Event("change", { bubbles: true }));
  return changed;
}

// Bring `el` to the top of the page's scroll region (#content-div) and move nothing else. Not
// el.scrollIntoView(): that also scrolls every ancestor that CAN scroll, and #page-container can
// (overflow hidden, but taller than the window: the feedback panel waits below its bottom edge). When
// the region itself could not scroll far enough, the page frame slid up instead and the feedback
// form came into view.
function scrollContentTo(el) {
  const region = el.closest("#content-div");
  if (!region) return;
  const margin = parseFloat(getComputedStyle(el).scrollMarginTop) || 0;
  const top = el.getBoundingClientRect().top - region.getBoundingClientRect().top + region.scrollTop - margin;
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  region.scrollTo({ top: Math.max(0, top), behavior: calm ? "auto" : "smooth" });
}

// "Show all runs" is only on offer while a filter is narrowing the log.
function syncRunFilterClear() {
  const clear = document.getElementById("run-filter-clear");
  if (!clear) return;
  const source = document.getElementById("run-filter-source");
  const status = document.getElementById("run-filter-status");
  clear.hidden = !((source && source.value) || (status && status.value));
}

document.addEventListener("click", (event) => {
  // "History" on a source row: narrow the run log to that source THROUGH its own Source filter
  // (so the filter says what is shown, and "All sources" brings the rest back), then bring the
  // log into view and mark it for a moment -- it is below the fold on a long source list.
  const history = event.target.closest("[data-run-history]");
  if (history) {
    const card = document.getElementById("run-log-card");
    const source = document.getElementById("run-filter-source");
    if (!card || !source) return;
    if (!changeRunFilters({ "run-filter-source": history.dataset.runHistory, "run-filter-status": "" })) {
      // Already showing exactly this: reload anyway, the user asked to see it.
      source.dispatchEvent(new Event("change", { bubbles: true }));
    }
    syncRunFilterClear();
    scrollContentTo(card);
    card.classList.remove("is-flagged");
    void card.offsetWidth;   // restart the animation when History is pressed twice
    card.classList.add("is-flagged");
    setTimeout(() => card.classList.remove("is-flagged"), 1600);
    card.focus({ preventScroll: true });   // keyboard and screen-reader users land on the log too
    return;
  }

  if (event.target.closest("[data-run-filter-clear]")) {
    changeRunFilters({ "run-filter-source": "", "run-filter-status": "" });
    syncRunFilterClear();
    return;
  }

  // "Details" on a run: open or close the panel row under it. Which panels are open is remembered
  // (openRunDetails), because the log and its in-flight rows are re-fetched while the page is open.
  const details = event.target.closest("[data-run-details]");
  if (details) {
    const id = details.getAttribute("aria-controls");
    const open = details.getAttribute("aria-expanded") !== "true";
    if (open) openRunDetails.add(id); else openRunDetails.delete(id);
    setRunDetails(details, open);
    return;
  }

  // Compare: which changed values are listed, those in settled periods or those in recent ones
  // (the stylesheet hides the other rows from the table's data-show).
  const show = event.target.closest("[data-changes-show]");
  if (show) {
    const table = document.getElementById("compare-changes");
    if (!table) return;
    table.dataset.show = show.dataset.changesShow;
    for (const button of show.parentElement.querySelectorAll("[data-changes-show]")) {
      const on = button === show;
      button.classList.toggle("btn-primary", on);
      button.classList.toggle("btn-outline-primary", !on);
      button.setAttribute("aria-pressed", String(on));
    }
  }
});

document.addEventListener("change", (event) => {
  if (event.target.id === "run-filter-source" || event.target.id === "run-filter-status") syncRunFilterClear();
  if (event.target.id === "upload-file") fillUploadDataUntil(event.target);
});

// Upload: the pipeline's own files carry their dates in the name,
// <YYYYMMDD scraped>_<YYYYMMDD data until>_<source>.<ext> (with a run number in front when the file
// was downloaded from the archive). Returns the second date as YYYY-MM-DD, or "" for any other name.
// The server reads a name the same way (data_updates.until_from_filename).
function dataUntilFromFilename(name) {
  const match = /(?:^|\D)(\d{8})_(\d{4})(\d{2})(\d{2})_/.exec(String(name || ""));
  if (!match) return "";
  const [, , year, month, day] = match;
  const date = new Date(Date.UTC(Number(year), Number(month) - 1, Number(day)));
  const real = date.getUTCFullYear() === Number(year) && date.getUTCMonth() === Number(month) - 1 && date.getUTCDate() === Number(day);
  return real ? `${year}-${month}-${day}` : "";
}
// Choosing a file fills "Data until" from its name, and says so. A date the uploader typed is
// never replaced; one this filled in earlier follows the newly chosen file.
function fillUploadDataUntil(input) {
  const until = document.getElementById("upload-until");
  const hint = document.getElementById("upload-until-hint");
  if (!until) return;
  const ours = !until.value || until.dataset.fromName === until.value;
  if (!ours) return;
  const found = dataUntilFromFilename(input.files && input.files[0] ? input.files[0].name : "");
  until.value = found;
  until.dataset.fromName = found;
  if (hint) hint.textContent = found ? "Read from the file's name. Change it if it is wrong." : "";
}

// The watcher. #du-watch asks the server "did anything change?" when it hears "du-check", and the
// answer re-fetches a changed source's row and reloads the run log. This block decides WHEN to ask,
// so an open page is not a steady stream of requests:
//   - every data-fast seconds while a run is in flight (data-busy, from the server) or for
//     DU_EXPECT_MS after this reader started something (Run now, Upload, Publish, Roll back: the work
//     is queued, so nothing is in flight yet when the request returns);
//   - every data-idle seconds otherwise (the nightly schedule, another admin), or not at all when
//     data-idle is 0;
//   - once on coming back to the tab or the window;
//   - never while the tab is hidden.
const DU_EXPECT_MS = 2 * 60 * 1000;
const DU_EXPECT_KEY = "du-expect-until";   // sessionStorage: Publish from the Compare page reloads the page
const DU_STARTS_WORK = /\/v1\/admin\/data-updates\/(sources\/[^/]+\/(run|upload)|runs\/\d+\/(publish|rollback))$/;
let duTimer = null;
let duAsked = 0;
function duExpecting() {
  try { return Date.now() < Number(window.sessionStorage.getItem(DU_EXPECT_KEY) || 0); } catch (e) { return false; }
}
function duDelay(watch) {
  const busy = watch.dataset.busy === "1" || duExpecting();
  const seconds = Number(busy ? watch.dataset.fast : watch.dataset.idle);
  return seconds > 0 ? seconds * 1000 : null;
}
function duSchedule() {
  clearTimeout(duTimer);
  duTimer = null;
  const watch = document.getElementById("du-watch");
  if (!watch || document.visibilityState !== "visible") return;
  const delay = duDelay(watch);
  if (delay !== null) duTimer = setTimeout(duAsk, delay);
}
function duAsk() {
  const watch = document.getElementById("du-watch");
  if (!watch) return;
  duAsked = Date.now();
  watch.dispatchEvent(new CustomEvent("du-check"));   // htmx listens for it (the element's hx-trigger)
  duSchedule();
}
// Back on the tab or the window: ask at once (unless it was only just asked), then carry on.
function duWake() {
  const watch = document.getElementById("du-watch");
  if (!watch || document.visibilityState !== "visible") { duSchedule(); return; }
  if (Date.now() - duAsked >= Number(watch.dataset.fast) * 1000) duAsk(); else duSchedule();
}
document.addEventListener("visibilitychange", duWake);
window.addEventListener("focus", duWake);
document.body.addEventListener("htmx:afterRequest", (event) => {
  const config = event.detail.requestConfig;
  if (!event.detail.successful || !config || String(config.verb).toLowerCase() !== "post") return;
  if (!DU_STARTS_WORK.test(String(config.path || "").split("?")[0])) return;
  try { window.sessionStorage.setItem(DU_EXPECT_KEY, String(Date.now() + DU_EXPECT_MS)); } catch (e) { /* private mode */ }
  duSchedule();
});

// Two more small things for a page that re-fetches itself.
// 1. A re-fetched log or run row arrives with every details panel closed: open again the ones the
//    reader had open.
const openRunDetails = new Set();
function setRunDetails(button, open) {
  const panel = document.getElementById(button.getAttribute("aria-controls"));
  if (!panel) return;
  button.setAttribute("aria-expanded", String(open));
  panel.hidden = !open;
}
document.body.addEventListener("htmx:afterSwap", (event) => {
  const log = document.getElementById("run-log");
  if (!log || !openRunDetails.size) return;
  for (const button of log.querySelectorAll("[data-run-details][aria-expanded='false']")) {
    if (openRunDetails.has(button.getAttribute("aria-controls"))) setRunDetails(button, true);
  }
});
// 2. "Run now" hands the scrape to a background worker and answers at once; the run itself only
//    exists once the worker picks it up. Until the watcher brings the row back, say it is queued.
document.body.addEventListener("htmx:afterRequest", (event) => {
  const button = event.detail.elt && event.detail.elt.closest && event.detail.elt.closest("[data-run-queued]");
  if (!button || !event.detail.successful) return;
  const row = button.closest("tr");
  const cell = row && row.querySelector("[data-last-run]");
  if (!cell) return;
  cell.textContent = "";
  const waiting = document.createElement("span");
  waiting.className = "du-inflight";
  const spinner = document.createElement("span");
  spinner.className = "spinner-border spinner-border-sm";
  spinner.setAttribute("aria-hidden", "true");
  waiting.append(spinner, " Queued\u2026");
  cell.append(waiting);
});

// htmx:load fires for the page itself and for every piece of content swapped in afterwards.
document.body.addEventListener("htmx:load", (event) => {
  enhancePasswordFields(event.detail.elt);
  initSourceRemovalConfirm(event.detail.elt);
  // The watcher arrived (the page opened, or its answer replaced it with a new state): pace it.
  const loaded = event.detail.elt;
  if (loaded && (loaded.id === "du-watch" || (loaded.querySelector && loaded.querySelector("#du-watch")))) duSchedule();
});
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => { enhancePasswordFields(document); duSchedule(); });
} else {
  enhancePasswordFields(document);
  duSchedule();
}

// Watch for HTMX signals to know when to run the mobile nav and feedback init functions
document.body.addEventListener("htmx:afterSettle", (event) => {
  if (event.detail.target && event.detail.target.id == "page-container") {
    let scriptContainer = document.querySelector("#template-scripts-signal");
    if (scriptContainer.classList.contains("initialized")) {
      return; 
    } else {
      initMobileNav();
      initFeedback();
      scriptContainer.classList.add("initialized");
    }
  }
});

document.addEventListener("DOMContentLoaded", (event) => {
  let scriptContainer = document.querySelector("#template-scripts-signal");
  if (scriptContainer && !scriptContainer.classList.contains("initialized")) {
    initMobileNav();
    initFeedback();
    scriptContainer.classList.add("initialized");
  }
});

// Highlight the side-nav (and mobile-nav) link for the page currently shown.
// The nav persists across HTMX swaps, so this runs on load and after every
// navigation, matching window.location against each link's hx-push-url.
function highlightActiveNav() {
  function normalize(p) { return (p || "").replace(/\/+$/, "") || "/"; }
  let current = normalize(window.location.pathname);
  let links = document.querySelectorAll(
    "#desktop-nav .nav-link, #mobile-nav .mobile-nav-link"
  );
  links.forEach((link) => {
    let target = normalize(link.getAttribute("hx-push-url") || link.getAttribute("hx-get"));
    let isCurrent = target === current;
    link.classList.toggle("nav-current", isCurrent);
    // Announce the current page to assistive tech (replaces the static
    // aria-current that used to sit on every link).
    if (isCurrent) {
      link.setAttribute("aria-current", "page");
    } else {
      link.removeAttribute("aria-current");
    }
  });
  // A group inside a section (a province's cities) opens when it holds the current page.
  document.querySelectorAll(".nav-group").forEach((group) => {
    if (!group.querySelector(".nav-current")) return;
    group.classList.add("show");
    let toggle = document.querySelector('[data-bs-target="#' + group.id + '"]');
    if (toggle) {
      toggle.classList.remove("collapsed");
      toggle.setAttribute("aria-expanded", "true");
    }
  });
}

document.addEventListener("DOMContentLoaded", highlightActiveNav);
// Fires when HTMX pushes a new URL (province click) and on back/forward restore
document.body.addEventListener("htmx:pushedIntoHistory", highlightActiveNav);
document.body.addEventListener("htmx:historyRestore", highlightActiveNav);
