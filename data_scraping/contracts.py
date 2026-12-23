# File contracts: what a source file must contain for its cleaner to work. Tier-1 validation
# (data_scraping/checks.py) reads files through here so the check sees what the cleaner will see.

from dataclasses import dataclass, field
from typing import Callable

import pandas


@dataclass(frozen=True)
class RevisionConfig:
    period_column: str
    value_column: str
    key_columns: tuple
    recent_periods: int   # the newest N distinct periods are "unsettled"; older ones are compared


@dataclass(frozen=True)
class SheetContract:
    required: dict                       # column -> kind: "text" | "number" | "date" | "any"
    known_values: dict = field(default_factory=dict)   # column -> frozenset of values the cleaner maps
    markers: frozenset = frozenset()     # non-numeric sentinels allowed in "number" columns ("Suppr.")
    min_rows: int = 1
    header_row: int = 0
    revision: RevisionConfig | None = None
    # Columns the file is known to carry that nothing reads. They are not required and, unlike a
    # column nobody has seen before, raise no "new column" notice on every run.
    ignored: frozenset = frozenset()


@dataclass(frozen=True)
class FileContract:
    ext: str                              # "csv" | "xlsx"
    sheets: dict = field(default_factory=dict)   # sheet name -> SheetContract; None = the CSV itself
    normalize: Callable | None = None     # frame -> frame, applied before column checks (header renames)
    custom: Callable | None = None        # path -> None, raises ValueError on a structural problem (DAS)
    # (path, data_until) -> None, raises on a structural problem: the check for a file uploaded as
    # HISTORY (older than the live version), which may be in an older layout for its month. None =
    # the source takes no history uploads. Replaces `custom` for such a file.
    history: Callable | None = None
    # (active path, candidate path) -> [problem, ...]: what the candidate would lose against the live
    # version. Tier 2 HOLDS a candidate with any (BC Coroners: accumulated monthly history).
    compare: Callable | None = None
    # path -> {table name: {(row label, column): value}}: a cell-by-cell reading of a `custom` file,
    # for the Compare view (data_scraping/compare.py). Column-keyed sheets need none.
    cells: Callable | None = None


def read_frames(path, contract):
    if contract.ext == "csv":
        sheet = contract.sheets.get(None)
        frames = {None: pandas.read_csv(path, header=sheet.header_row if sheet else 0)}
    else:
        frames = {}
        for name in pandas.ExcelFile(path, engine="calamine").sheet_names:
            sheet = contract.sheets.get(name)
            frames[name] = pandas.read_excel(path, engine="calamine", sheet_name=name,
                                             header=sheet.header_row if sheet else 0)
    if contract.normalize:
        frames = {name: contract.normalize(frame) for name, frame in frames.items()}
    return frames
