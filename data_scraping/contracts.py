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


COLUMN_KINDS = ("text", "number", "date", "any")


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

    def __post_init__(self):
        # Checked when the contract is written, not when a file arrives: a mistake here would
        # otherwise raise in the middle of a run and be counted as the scraper failing.
        unknown = {column: kind for column, kind in self.required.items() if kind not in COLUMN_KINDS}
        if unknown:
            raise ValueError(f"unknown column kind(s) {unknown}: expected one of {', '.join(COLUMN_KINDS)}")
        if self.revision is not None:
            columns = (self.revision.period_column, self.revision.value_column, *self.revision.key_columns)
            missing = [column for column in columns if column not in self.required]
            if missing:
                raise ValueError(f"revision column(s) not among the required columns: {', '.join(missing)}")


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

    def __post_init__(self):
        # A file is checked EITHER by `custom` or column by column through `sheets`: tier 1 returns
        # after `custom`, so sheets (or a normalize) beside it would never be read, and a contract
        # with neither would pass any readable file.
        if (self.custom is None) == (not self.sheets):
            raise ValueError("a FileContract needs exactly one of `custom` and a non-empty `sheets`")
        if self.normalize is not None and self.custom is not None:
            raise ValueError("`normalize` only applies to a contract checked through `sheets`")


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
