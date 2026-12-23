# What a new version of a source changes, for the person deciding whether to publish it.
#
# Two questions, two halves:
#   file_changes(spec, old_path, new_path)  -- what differs in the spreadsheet itself, cell by cell
#   site_effect(spec, run, store, active_run) -- what publishing it would change on the site, chart
#                                              by chart (a dry run of the cleaners; nothing is written)
#
# "Settled" is the word tier 2 uses in its warning ("26% of settled values changed"): a source's
# newest few periods are expected to move as late reports arrive, so only changes in OLDER periods are
# counted there. file_changes() reports the same split, with the actual values, so the warning can be
# read: which periods, which rows, from what to what.

import math
import os
import shutil
import tempfile

from data_scraping import registry
from data_scraping.contracts import read_frames
from data_scraping.values import as_number, as_text, same_value, show

MAX_LISTED = 100          # changes shown on the page; the CSV download carries all of them
EXAMPLES_PER_CHART = 4
PREVIEW_ROWS = 12         # file_summary: rows shown per table ...
PREVIEW_COLUMNS = 6       # ... and columns (the newest periods of a table keyed by period)


def _relative(old, new):
    a, b = as_number(old), as_number(new)
    if a is None or b is None:
        return math.inf          # a value appearing, vanishing or turning into text sorts first
    return abs(b - a) / abs(a) if a else (math.inf if b else 0.0)


# --------------------------------------------------------------------------- the file --------

def file_tables(spec, path):
    """{table name: {"cells": {(row, column): value}, "settled": set of settled columns or None}} for
    a source file, or None when the source has no cell-by-cell reading (row-level DAS workbooks).

    A sheet with a RevisionConfig is keyed the way tier 2 keys it: row = its key columns, column =
    the period. A sheet without one has no stable key, so each whole row is its own key and the diff
    can only say which rows appeared or disappeared."""
    contract = spec.contract
    if contract is None:
        return None
    if contract.cells is not None:
        return {name: {"cells": dict(cells), "settled": None} for name, cells in contract.cells(path).items()}
    if contract.custom is not None:
        return None
    tables = {}
    frames = read_frames(path, contract)
    for name, sheet in contract.sheets.items():
        frame = frames.get(name)
        if frame is None:
            continue
        label = "The file" if name is None else str(name)
        rev = sheet.revision
        cells = {}
        if rev is not None and rev.period_column in frame.columns and rev.value_column in frame.columns:
            keys = [k for k in rev.key_columns if k in frame.columns]
            for record in frame.to_dict("records"):
                # The whole key, blanks included, so two rows that differ only in WHICH key is blank
                # stay two rows; row_label() drops the blanks for display.
                cells[(tuple(as_text(record[k]) for k in keys), as_text(record[rev.period_column]))] = record[rev.value_column]
            # A row with no period is not one of the periods (tier 2 leaves it out the same way):
            # counted as one, the blank sorts first and pushes a real period out of "settled".
            periods = sorted({column for _, column in cells if column != ""})
            settled = set(periods[:-rev.recent_periods]) if rev.recent_periods else set(periods)
            tables[label] = {"cells": cells, "settled": settled, "recent_periods": rev.recent_periods}
        else:
            columns = [c for c in frame.columns if not str(c).startswith("Unnamed")]
            for record in frame.to_dict("records"):
                cells[(tuple(as_text(record[c]) for c in columns), "")] = "present"
            tables[label] = {"cells": cells, "settled": None, "whole_rows": True, "columns": [str(c) for c in columns]}
    return tables


def _raw_sheets(path, ext):
    """[(sheet name, rows as lists)] exactly as the file has them, header row included. For a file
    the pipeline reads row by row (DAS), which has no table of values to summarise."""
    import pandas
    if ext == "csv":
        frames = {"The file": pandas.read_csv(path, header=None, dtype=object)}
    else:
        frames = pandas.read_excel(path, engine="calamine", sheet_name=None, header=None, dtype=object)
    return [(str(name), frame.values.tolist()) for name, frame in frames.items()]


def file_summary(spec, path):
    """What one version of a source file holds, for a version there is nothing to compare with (the
    first one through the pipeline): one entry per table the pipeline reads,

    {name, rows, values, blank, periods, first_period, last_period,
     preview: {columns: [...], rows: [[label, value, ...]], label: heading of the first column or None}}

    `values` / `blank` / `periods` are None for a table with no period columns (it is counted in rows
    only). The preview is the first PREVIEW_ROWS rows and, where the columns are periods, the newest
    PREVIEW_COLUMNS of them: enough to see that the file is the right one and reads the right way."""
    tables = file_tables(spec, path) if spec.contract is not None else None
    out = []
    if tables is None:
        for name, rows in _raw_sheets(path, spec.contract.ext if spec.contract else os.path.splitext(path)[1].lstrip(".")):
            header = [show(v) for v in rows[0][:PREVIEW_COLUMNS + 1]] if rows else []
            body = [[show(v) for v in row[:PREVIEW_COLUMNS + 1]] for row in rows[1:PREVIEW_ROWS + 1]]
            out.append({"name": name, "rows": max(len(rows) - 1, 0), "values": None, "blank": None, "periods": None,
                        "first_period": None, "last_period": None, "width": len(rows[0]) if rows else 0,
                        "preview": {"label": header[0] if header else None, "columns": header[1:], "rows": body}})
        return out
    for name, table in tables.items():
        cells = table["cells"]
        rows = list(dict.fromkeys(row for row, _ in cells))          # in the file's own order
        if table.get("whole_rows"):
            columns = table.get("columns") or []
            body = [list(row)[:PREVIEW_COLUMNS + 1] for row in rows[:PREVIEW_ROWS]]
            out.append({"name": name, "rows": len(rows), "values": None, "blank": None, "periods": None,
                        "first_period": None, "last_period": None, "width": len(columns),
                        "preview": {"label": columns[0] if columns else None, "columns": columns[1:PREVIEW_COLUMNS + 1],
                                    "rows": body}})
            continue
        columns = sorted({column for _, column in cells})
        shown = columns[-PREVIEW_COLUMNS:]
        blank = sum(1 for value in cells.values() if show(value) == "")
        out.append({"name": name, "rows": len(rows), "values": len(cells) - blank, "blank": blank,
                    "periods": len(columns), "first_period": columns[0] if columns else None,
                    "last_period": columns[-1] if columns else None, "width": len(columns),
                    "preview": {"label": None, "columns": shown,
                                "rows": [[row_label(row)] + [show(cells.get((row, column))) for column in shown]
                                         for row in rows[:PREVIEW_ROWS]]}})
    return out


def difference(old, new):
    """How far a number moved, as text for the page: "+12 (+3.4%)". "" when either side is not a number."""
    a, b = as_number(old), as_number(new)
    if a is None or b is None:
        return ""
    moved = f"{b - a:+.10g}"
    return f"{moved} ({(b - a) / abs(a) * 100:+.1f}%)" if a else moved


def row_label(row):
    if isinstance(row, tuple):
        return " · ".join(part for part in row if part) or "All rows"
    return str(row)


def file_changes(spec, old_path, new_path):
    """The differences between two versions of a source file, ready for the page:

    {"tables": [{name, changed, added, removed, new_columns, whole_rows, by_column: [(column, n, settled)]}],
     "changes": [{table, row, column, old, new, difference, kind, settled}]   -- every difference, most telling first
     "settled": {changed, total, percent, recent_periods} or None}

    or None when the source has no cell-by-cell reading. `kind` is "changed", "added" or "removed".
    Cells in a column the old file does not have at all are new periods: counted in `new_columns`,
    not listed one by one -- they are the new data, not a change to look into."""
    old_tables, new_tables = file_tables(spec, old_path), file_tables(spec, new_path)
    if old_tables is None or new_tables is None:
        return None
    tables, changes = [], []
    settled_changed = settled_total = 0
    recent_periods = None
    for name in list(old_tables) + [n for n in new_tables if n not in old_tables]:
        old = old_tables.get(name, {"cells": {}, "settled": None})
        new = new_tables.get(name, {"cells": {}, "settled": None})
        old_cells, new_cells, settled = old["cells"], new["cells"], old.get("settled")
        old_columns = {column for _, column in old_cells}
        new_columns = sorted({column for _, column in new_cells} - old_columns) if old_cells else []
        summary = {"name": name, "changed": 0, "added": 0, "removed": 0, "new_columns": new_columns,
                   "new_column_cells": 0, "whole_rows": bool(old.get("whole_rows") or new.get("whole_rows")),
                   "missing": name not in new_tables, "new_table": name not in old_tables}
        by_column = {}
        if settled is not None:
            recent_periods = old.get("recent_periods")
            settled_total += sum(1 for _, column in old_cells if column in settled)
        for key, old_value in old_cells.items():
            row, column = key
            is_settled = None if settled is None else column in settled
            if key not in new_cells:
                kind, new_value = "removed", None
            elif not same_value(old_value, new_cells[key]):
                kind, new_value = "changed", new_cells[key]
            else:
                continue
            summary[kind] += 1
            by_column[column] = by_column.get(column, 0) + 1
            if is_settled:
                settled_changed += 1
            changes.append({"table": name, "row": row_label(row), "column": column, "old": show(old_value),
                            "new": show(new_value), "kind": kind, "settled": is_settled,
                            "difference": difference(old_value, new_value),
                            "_size": _relative(old_value, new_value)})
        for key, new_value in new_cells.items():
            if key in old_cells:
                continue
            row, column = key
            if column in new_columns:
                summary["new_column_cells"] += 1
                continue
            summary["added"] += 1
            by_column[column] = by_column.get(column, 0) + 1
            changes.append({"table": name, "row": row_label(row), "column": column, "old": "", "new": show(new_value),
                            "kind": "added", "settled": None if settled is None else column in settled,
                            "difference": "", "_size": math.inf})
        summary["by_column"] = [(column, count, None if settled is None else column in settled)
                                for column, count in sorted(by_column.items())]
        tables.append(summary)
    # Most telling first: history that was rewritten, then the biggest relative moves.
    changes.sort(key=lambda c: (not c["settled"], c["kind"] != "changed", -min(c["_size"], 1e18), c["table"], c["column"], c["row"]))
    for change in changes:
        del change["_size"]
    settled_summary = None
    if recent_periods is not None and settled_total:
        settled_summary = {"changed": settled_changed, "total": settled_total,
                           "percent": settled_changed / settled_total * 100, "recent_periods": recent_periods}
    return {"tables": tables, "changes": changes, "settled": settled_summary}


# --------------------------------------------------------------------------- the site --------

def materialize_for(spec, run, store, work_dir, active_run):
    """Put every file the cleaners for `spec`'s rebuild targets read into work_dir: `run`'s own file
    for this source, the live version of each of the others. Returns the targets. Raises
    FileNotFoundError naming a source that has no live version, unless the targets can be built
    without it (generate_visuals.may_be_missing), as a publish would."""
    from data_viz import generate_visuals as gv
    from data_scraping import storage as storage_mod
    targets = registry.rebuild_targets(spec)
    for source in gv.sources_for_targets(targets):
        version = run if source == spec.key else active_run(source)
        if version is None or not version.s3_key:
            if gv.may_be_missing(source, targets):
                continue
            raise FileNotFoundError(f"no active version of {source} (needed by {', '.join(targets)})")
        store.get_to(version.s3_key, os.path.join(work_dir, storage_mod.materialized_name(version.s3_key)))
    return targets


def _fact_value(point):
    return point.data_value_text if point.data_value_text is not None else point.data_value


def _live_facts(territory):
    """{fact key: value} for every fact now in the database inside `territory`, a set of
    (data_source_id, geo) pairs -- the same scope FactWriter.finish() would delete and rewrite."""
    from data_viz.database import db
    from data_viz.database.models import DataPoints as P
    source_ids = {source_id for source_id, _ in territory}
    if not source_ids:
        return {}
    rows = db.session.query(P.data_source_id, P.geo_type, P.geo, P.time_frame, P.data_metric, P.data_type,
                            P.dimension_type, P.dimension_value, P.dimension2_type, P.dimension2_value,
                            P.data_value, P.data_value_text).filter(P.data_source_id.in_(source_ids))
    return {(row[0], row[1], row[2], str(row[3])) + tuple(row[4:10]): (row[11] if row[11] is not None else row[10])
            for row in rows if (row[0], row[2]) in territory}


def _describe_fact(key, name_measure=False):
    """A fact as a short label: where, when, and which slice. `name_measure` adds what was
    counted, for a page whose one entry draws many measures (a municipal report): a chart's own
    name says it everywhere else."""
    _, geo_type, geo, time_frame, metric, data_type, _, dim, _, dim2 = key
    where = f"neighbourhood {geo}" if geo_type == "ons_neighbourhood" else str(geo)
    parts = [where, str(time_frame)] + [str(d) for d in (dim, dim2) if d is not None]
    if name_measure and metric:
        parts.append(str(metric).replace("_", " "))
    if data_type not in ("counts", None):
        parts.append(str(data_type).replace("_", " "))
    return " · ".join(parts)


def _one_entry_page(target):
    from data_viz.municipal import CITIES
    return target in CITIES


def _dry_run_writer():
    """A FactWriter that never writes and remembers which chart emitted each fact."""
    from data_viz import generate_visuals as gv
    from data_viz.database import db
    from data_viz.database.models import DataPoints, DataSources, VisualQuery, Visuals

    class RecordingVisualWriter(gv.VisualWriter):
        def fact(self, *args, **kwargs):
            self.writer.current = self.visual
            try:
                return super().fact(*args, **kwargs)
            finally:
                self.writer.current = None

        def additional(self, *args, **kwargs):
            self.writer.current = self.visual
            try:
                return super().additional(*args, **kwargs)
            finally:
                self.writer.current = None

        def measure(self, *args, **kwargs):
            self.writer.current = self.visual
            try:
                return super().measure(*args, **kwargs)
            finally:
                self.writer.current = None

    class DryRunWriter(gv.FactWriter):
        def __init__(self):
            super().__init__(db, (DataSources, DataPoints, Visuals, VisualQuery))
            self.current = None
            self.emitted_by = {}     # fact key -> {Visuals row, ...}

        def visual(self, province, visual_id):
            row = self.Visuals.query.filter_by(province=province, name=visual_id).first()
            return RecordingVisualWriter(self, row) if row is not None else None

        def point(self, source_id, geo_type, geo, time_frame, metric, data_type,
                  dim_type=None, dim_val=None, dim2_type=None, dim2_val=None, value=None, **kwargs):
            super().point(source_id, geo_type, geo, time_frame, metric, data_type,
                          dim_type, dim_val, dim2_type, dim2_val, value, **kwargs)
            if self.current is not None:
                key = (source_id, geo_type, geo, str(time_frame), metric, data_type, dim_type, dim_val, dim2_type, dim2_val)
                self.emitted_by.setdefault(key, set()).add(self.current)

        def finish(self):
            raise RuntimeError("a dry run never writes")

    return DryRunWriter()


def page_for_scope(scope):
    """(label, in-site path) of the page that shows a Visuals.province scope / rebuild target. The
    path is None for a scope with no page of its own (a province that is not switched on)."""
    from data_viz.main import NATIONAL_DASHBOARDS, active_provinces   # lazy: main imports a lot
    from data_viz.provinces import PROVINCE_LABELS
    if scope == "canada-das":
        return "DAS Explorer", "/v1/national/das-explorer"
    from data_viz.municipal import CITIES
    if scope in CITIES:
        return f"{CITIES[scope].name} municipal report", f"/v1/municipal/{scope}"
    for slug, dashboard in NATIONAL_DASHBOARDS.items():
        if dashboard["scope"] == scope:
            return dashboard["title"], f"/v1/national/{slug}"
    label = PROVINCE_LABELS.get(scope, scope.replace("-", " ").title())
    return label, (f"/v1/province/{scope}" if scope in active_provinces else None)


def site_effect(spec, run, store, active_run):
    """What publishing `run` would change on the site, without changing anything:

    {"pages": [{label, url, changed, added, removed, charts: [{name, changed, added, examples}]}],
     "feeds": [{label, url, charts: [{name, values}]}]   -- every chart the file feeds, changed or not
     "removed_examples": [...], "note": str or None}

    Runs the real cleaners for the source's rebuild targets on the candidate file (and the live
    versions of the other files they read) into a writer that buffers but never writes, then compares
    the buffered facts with the ones in the database -- which is what the site shows now. The session
    is rolled back afterwards, so the cleaners' incidental touches (a source's "last updated" line, a
    chart's title options) are discarded too."""
    from data_viz import generate_visuals as gv
    from data_viz.database import db

    if spec.kind != "v1":
        return {"pages": [], "note": "The DAS Explorer reads this workbook row by row, so there is no chart-by-chart comparison."}
    targets = registry.rebuild_targets(spec)
    if not targets:
        return {"pages": [], "note": "No chart reads this source yet, so publishing changes nothing on the site."}
    work_dir = tempfile.mkdtemp(prefix=f"compare-{spec.key}-")
    try:
        try:
            materialize_for(spec, run, store, work_dir, active_run)
        except FileNotFoundError as exc:
            return {"pages": [], "note": f"Could not work this out: {exc}."}
        writer = _dry_run_writer()
        target_of = {}
        geo_target = {}     # (source id, geo) -> the target whose cleaner claimed it
        try:
            with gv.use_output_dir(work_dir):
                for target in targets:
                    before, claimed = set(writer._points), set(writer._territory)
                    gv.V1_DIRECT[target](writer, target)
                    for key in set(writer._points) - before:
                        target_of[key] = target
                    # Everything the cleaner claimed, including a geo it only retires (it writes
                    # nothing there, so no fact names its page): those facts are removed by the
                    # publish and must be counted as removed here.
                    for pair in set(writer._territory) - claimed:
                        geo_target.setdefault(pair, target)
            candidate = {key: _fact_value(point) for key, point in writer._points.items()}
            territory = set(writer._territory)
            emitted_by = {key: sorted(((v.id, v.menu_name or v.name) for v in visuals)) for key, visuals in writer.emitted_by.items()}
        finally:
            db.session.rollback()       # discard everything the dry run flushed or touched
        current = _live_facts(territory)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    pages = {}
    def page(target):
        label, url = page_for_scope(target)
        return pages.setdefault(target, {"label": label, "url": url, "changed": 0, "added": 0, "removed": 0, "charts": {}})
    for key, new_value in candidate.items():
        if key in current and same_value(current[key], new_value):
            continue
        kind = "changed" if key in current else "added"
        entry = page(target_of[key])
        entry[kind] += 1
        for visual_id, name in emitted_by.get(key, [(None, "Other values")]):
            chart = entry["charts"].setdefault(visual_id, {"name": name, "changed": 0, "added": 0, "examples": []})
            chart[kind] += 1
            if kind == "changed" and len(chart["examples"]) < EXAMPLES_PER_CHART:
                chart["examples"].append({"what": _describe_fact(key, _one_entry_page(target_of[key])),
                                          "old": show(current[key]), "new": show(new_value),
                                          "difference": difference(current[key], new_value)})
    for key, target in target_of.items():
        geo_target.setdefault((key[0], key[2]), target)
    removed_examples = []
    for key, old_value in current.items():
        if key in candidate:
            continue
        target = geo_target.get((key[0], key[2]))
        if target is None:
            continue
        page(target)["removed"] += 1
        if len(removed_examples) < EXAMPLES_PER_CHART * 2:
            removed_examples.append({"what": _describe_fact(key, _one_entry_page(target)),
                                     "old": show(old_value), "new": ""})
    ordered = []
    for target in targets:
        if target not in pages:
            continue
        entry = pages[target]
        entry["charts"] = sorted(entry["charts"].values(), key=lambda c: (-(c["changed"]), -(c["added"]), c["name"]))
        ordered.append(entry)
    unchanged = [page_for_scope(t)[0] for t in targets if t not in pages]
    # Every chart the file feeds, whether or not its values differ from the site's: what a version
    # with nothing to compare against is reviewed by.
    fed = {}
    for key in candidate:
        for visual_id, name in emitted_by.get(key, []):
            chart = fed.setdefault(target_of[key], {}).setdefault(visual_id, {"name": name, "values": 0})
            chart["values"] += 1
    feeds = []
    for target in targets:
        if target in fed:
            label, url = page_for_scope(target)
            feeds.append({"label": label, "url": url, "charts": sorted(fed[target].values(), key=lambda c: c["name"])})
    return {"pages": ordered, "unchanged": unchanged, "removed_examples": removed_examples, "feeds": feeds, "note": None}
