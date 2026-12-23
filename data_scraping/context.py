# What a scraper gets (ScrapeContext) and returns (ScrapeResult). Scrapers write into work_dir only;
# the orchestrator owns validation, archiving, and publishing.

import datetime
import logging
from dataclasses import dataclass


@dataclass(frozen=True)
class ActiveMeta:
    data_until: object
    scraped_on: object
    s3_key: str


@dataclass(frozen=True)
class ScrapeResult:
    kind: str                 # "new_data" | "no_new_data"
    path: str | None = None
    data_until: object = None
    scraped_on: object = None
    reason: str | None = None

    def __post_init__(self):
        # Checked here, where the scraper builds it: a missing date would otherwise fail later, in
        # the archive's key, as a TypeError that says nothing about the scraper.
        if self.kind not in ("new_data", "no_new_data"):
            raise ValueError(f"unknown ScrapeResult kind {self.kind!r}")
        if self.kind == "new_data":
            if not self.path:
                raise ValueError("a new_data result needs the path of the file it wrote")
            for name in ("data_until", "scraped_on"):
                if not isinstance(getattr(self, name), datetime.date):
                    raise ValueError(f"a new_data result needs {name} as a date, got {getattr(self, name)!r}")

    @classmethod
    def new_data(cls, path, data_until, scraped_on):
        return cls("new_data", path=path, data_until=data_until, scraped_on=scraped_on)

    @classmethod
    def no_new_data(cls, reason):
        return cls("no_new_data", reason=reason)


def _start_driver(download_dir):
    from data_scraping.scraping_utilities.driver import start_driver
    return start_driver(headless=True, download_dir=download_dir)


class ScrapeContext:
    def __init__(self, work_dir, active, log, fetch_active=None):
        self.work_dir = work_dir
        self.active = active
        self.log = log or logging.getLogger("data_scraping")
        self._fetch_active = fetch_active   # injected (s3_key, dest_path) callable; no storage handle here
        self._driver = None

    def fetch_active(self, dest_path):
        """Download the live version's archived file to dest_path (a scraper that merges history into
        the new file starts from it). Raises when there is no active version or no fetcher is wired."""
        if self.active is None:
            raise RuntimeError("no active version to fetch")
        if self._fetch_active is None:
            raise RuntimeError("this context has no fetcher for the active version")
        self._fetch_active(self.active.s3_key, dest_path)

    @property
    def driver(self):
        if self._driver is None:
            self._driver = _start_driver(self.work_dir)
        return self._driver

    def close(self):
        if self._driver is not None:
            try:
                self._driver.quit()
            finally:
                self._driver = None
