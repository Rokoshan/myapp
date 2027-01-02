import io
import types
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from app.jobs import job_period, pos_document_transactions_job as document_job, pos_sales_job as sales_job


class JobPeriodTests(unittest.TestCase):
    def test_run_on_first_uses_previous_month_across_year(self):
        self.assertEqual(job_period.job_period(run_date=date(2027, 1, 1)), (12, 2026))
        self.assertEqual(job_period.job_period(run_date=date(2027, 3, 1)), (2, 2027))
        self.assertEqual(job_period.job_period(run_date=date(2027, 1, 2)), (1, 2027))

    def test_default_run_date_is_today_in_bangkok(self):
        with patch.object(job_period, "datetime") as fake_datetime:
            # 17:30 UTC on 31 December is already 1 January in Bangkok.
            fake_datetime.now.return_value = datetime(2027, 1, 1, 0, 30, tzinfo=job_period.BANGKOK)
            self.assertEqual(job_period.job_period(), (12, 2026))
        fake_datetime.now.assert_called_once_with(job_period.BANGKOK)

    def test_explicit_month_and_year_win(self):
        self.assertEqual(job_period.job_period(11, 2026, date(2027, 1, 1)), (11, 2026))
        for month, year in ((1, None), (None, 2027)):
            with self.subTest(month=month, year=year), self.assertRaises(ValueError):
                job_period.job_period(month, year, date(2027, 1, 1))

    def test_cli_forwards_date_and_rejects_date_with_month(self):
        with patch.object(sales_job, "main", new=MagicMock()) as main, patch.object(sales_job.asyncio, "run"):
            sales_job.cli(["--date", "2027-01-01"])
        main.assert_called_once_with(headless=True, import_location='backoffice', month=None, year=None,
                                     force=False, run_date=date(2027, 1, 1))
        with patch.object(document_job, "main", new=MagicMock()) as main, patch.object(document_job.asyncio, "run"):
            document_job.cli(["--date", "2027-01-01", "--concurrency", "4"])
        main.assert_called_once_with(month=None, year=None, max_concurrency=4, run_date=date(2027, 1, 1))
        for module in (sales_job, document_job):
            for argv in (["--date", "2027-01-01", "--month", "1", "--year", "2027"], ["--date", "2027-13-01"],
                         ["--month", "1"], ["--year", "2027"]):
                with self.subTest(module=module.__name__, argv=argv), patch.object(module, "main") as main, \
                     patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
                    module.cli(argv)
                main.assert_not_called()


class JobMainPeriodTests(unittest.IsolatedAsyncioTestCase):
    def _scraper_module(self, **methods):
        scraper = MagicMock(close=AsyncMock(), **{name: AsyncMock() for name in methods})
        module = types.ModuleType("app.engines.pos_scraper")
        module.POSScraper = MagicMock(return_value=scraper)
        return module, scraper

    async def test_sales_job_on_first_of_january_imports_december(self):
        module, scraper = self._scraper_module(import_update_sales=True)
        with patch.dict("sys.modules", {"app.engines.pos_scraper": module}), \
             patch.object(sales_job, "configure_logging", return_value=Path("test.log")), \
             patch.object(sales_job, "refresh_pnl_report") as refresh:
            await sales_job.main(run_date=date(2027, 1, 1))
        scraper.import_update_sales.assert_awaited_once_with(month=12, year=2026, force=False)
        refresh.assert_called_once_with([2026])

    async def test_document_job_on_first_of_january_imports_and_prices_december(self):
        module, scraper = self._scraper_module(import_documents_transactions_V2=True)
        ingredient_prices = types.ModuleType("app.services.update_ingredient_prices")
        ingredient_prices.update_month = MagicMock(return_value=MagicMock(prices=[], errors=[]))
        with patch.dict("sys.modules", {"app.engines.pos_scraper": module,
                                        "app.services.update_ingredient_prices": ingredient_prices}), \
             patch("app.services.update_ingredient_prices", ingredient_prices, create=True), \
             patch.object(document_job, "configure_logging", return_value=Path("test.log")), \
             patch.object(document_job.update_document_prices, "update_month",
                          return_value=MagicMock(updated=0, issues=[])) as document_prices, \
             patch.object(document_job, "refresh_pnl_report") as refresh:
            await document_job.main(run_date=date(2027, 1, 1))
        scraper.import_documents_transactions_V2.assert_awaited_once_with(month=12, year=2026, max_concurrency=10)
        ingredient_prices.update_month.assert_called_once_with(12, 2026)
        document_prices.assert_called_once_with(12, 2026)
        refresh.assert_called_once_with([2026, 2027])
