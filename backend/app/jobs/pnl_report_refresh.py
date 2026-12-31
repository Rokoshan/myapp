"""Recompute the stored P&L reports (pnl_report_cache) after an import job changed their data, so the first
viewer does not wait for the computation. Best effort: failures are logged and never fail the import."""

import logging
from collections.abc import Iterable

logger = logging.getLogger("app.jobs.pnl_report_refresh")


def refresh_pnl_report(years: Iterable[int]) -> None:
    years = sorted({year for year in years if year})
    if not years:
        return
    try:
        from app.pnl_report_api import refresh_report_cache

        refresh_report_cache(years)
    except Exception:
        logger.exception("P&L report refresh after import failed years=%s", years)
