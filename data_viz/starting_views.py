###########################################################################################
#                Saved "starting views" for pages whose view lives in the address          #
# Confluence and the DAS Explorer have no list of charts to pick a starting chart from:    #
# what they show is a set of settings carried in the query string (a deep link). A user    #
# can save one such set per page; the page applies it when opened with an empty address.   #
# This module only knows the pages and how to reduce a pasted link / query string to a     #
# page's recognised settings. Pure: no models, no request.                                 #
###########################################################################################

from urllib.parse import parse_qsl, urlencode, urlsplit

from data_viz.errors import UserFacingError

# page key -> label, path, the settings its deep link may carry -- exact `keys`, plus any key
# starting with one of `prefixes` (the DAS Explorer's per-column filters are f_<field>) -- and who
# may open the page, read by auth_helpers.can_open_view_page: `gate_scope` is a Visuals scope the
# user must be able to see something in, `needs_province` whether they also need at least one
# province page. Every entry must state both: a new page does not inherit another page's rule.
# (`keys` repeat the parameter names the two page scripts read and write; keep them in step.)
PAGES = {
    "confluence": {
        "label": "Confluence",
        "path": "/v1/national/confluence",
        "keys": ("province", "visual", "measure", "grain", "groups", "level", "basis", "expr", "period"),
        "prefixes": (),
        "gate_scope": "canada-das",
        "needs_province": True,
    },
    "das-explorer": {
        "label": "DAS Explorer",
        "path": "/v1/national/das-explorer",
        "keys": ("ds", "sort", "rows", "cols", "measure", "chart", "period"),
        "prefixes": ("f_",),
        "gate_scope": "canada-das",
        "needs_province": False,
    },
}

MAX_VALUE = 400     # one setting's value (a filter expression is capped at 300 by its own parser)
MAX_QUERY = 2000    # the whole stored query string


def clean_view_query(page, raw):
    """Reduce `raw` -- a query string ("a=b&c=d", with or without the leading "?") or a link to
    the page (absolute, scheme-less or site-relative) -- to `page`'s recognised settings, as a
    canonical query string. Order and repeated keys are kept (a multi-value filter repeats its
    key); a link's "#fragment" is dropped. Raises UserFacingError (a ValueError whose message is
    fit to show the user) when the page is unknown, `raw` is empty, the link is for a different page, nothing
    recognised is left, a kept setting contains control characters, or it is too long.

    The result is stored, handed back to the page's own script as settings, appended to the
    page's own fixed path for the "Open it" link on the account page, and quoted in the activity
    row. It is never a redirect target, so the link's host is irrelevant and is discarded with
    everything else that is not a recognised setting."""
    spec = PAGES.get(page)
    if spec is None:
        raise UserFacingError("That page doesn't have a starting view.")
    raw = (raw or "").strip()
    if not raw:
        raise UserFacingError("There is nothing to save yet.")
    # A pasted link may end in "#section". It is not part of the query: left on, it would be
    # stored inside the last setting's value ("ds=id_all%23top").
    raw = raw.split("#", 1)[0]

    head, question, tail = raw.partition("?")
    if question and head:
        # A link: whatever came before the "?" must be this page.
        if "://" in head:
            path = urlsplit(head).path
        elif head.startswith("/"):
            path = head
        else:
            path = urlsplit("//" + head).path     # "host/path" with no scheme
        if path.rstrip("/") != spec["path"]:
            raise UserFacingError(f"That link isn't for the {spec['label']} page.")
        query = tail
    elif question:
        query = tail
    elif "=" in raw and not set(raw.split("=", 1)[0]) & set("/:"):
        # No "?": a bare query string starts with a setting name (a link would start with a
        # scheme, host or path). Values may well contain slashes or colons.
        query = raw
    else:
        raise UserFacingError(f"That link doesn't carry any {spec['label']} settings.")

    kept = []
    for key, value in parse_qsl(query, keep_blank_values=False):
        if key not in spec["keys"] and not any(key.startswith(p) and len(key) > len(p)
                                               for p in spec["prefixes"]):
            continue
        if len(key) > 80 or len(value) > MAX_VALUE:
            raise UserFacingError("That link is too long to save.")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in key + value):
            raise UserFacingError("That link contains characters that can't be saved.")
        kept.append((key, value))
    if not kept:
        raise UserFacingError(f"That link doesn't carry any {spec['label']} settings.")
    cleaned = urlencode(kept)
    if len(cleaned) > MAX_QUERY:
        raise UserFacingError("That link is too long to save.")
    return cleaned
