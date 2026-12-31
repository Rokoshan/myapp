import io
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from app.jobs import pos_stockonly_job as job


class StockOnlyJobTests(unittest.TestCase):
    def test_default_month_is_yesterday_in_bangkok(self):
        with patch.object(job, "datetime") as fake_datetime:
            fake_datetime.now.return_value = datetime(2027, 1, 1, 0, 30, tzinfo=job.BANGKOK)
            self.assertEqual(job.default_month_year(), (12, 2026))
        fake_datetime.now.assert_called_once_with(job.BANGKOK)

    def test_cli_forwards_arguments(self):
        with patch.object(job, "main", new=MagicMock()) as main, patch.object(job.asyncio, "run") as run:
            job.cli(["--month", "11", "--year", "2026", "--concurrency", "4", "--attempts", "2"])
        main.assert_called_once_with(month=11, year=2026, max_concurrency=4, max_attempts=2)
        run.assert_called_once_with(main.return_value)

    def test_invalid_cli_arguments_fail_before_job(self):
        for argv in (["--month", "13"], ["--concurrency", "0"], ["--attempts", "0"]):
            with self.subTest(argv=argv), patch.object(job, "main") as main, \
                 patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
                job.cli(argv)
            main.assert_not_called()


class StockOnlyJobMainTests(unittest.IsolatedAsyncioTestCase):
    async def test_defaults_logging_and_cleanup_on_success_and_failure(self):
        for error in (None, RuntimeError("Stock-only request failed")):
            with self.subTest(error=error):
                scraper = MagicMock()
                scraper.import_stockonly = AsyncMock(side_effect=error, return_value={"2": [{}, {}], "3": [{}]})
                scraper.close = AsyncMock()
                fake_module = types.ModuleType("app.engines.pos_scraper")
                fake_module.POSScraper = MagicMock(return_value=scraper)
                with patch.dict("sys.modules", {"app.engines.pos_scraper": fake_module}), \
                     patch.object(job, "default_month_year", return_value=(12, 2026)), \
                     patch.object(job, "configure_logging", return_value=Path("test.log")) as configure, \
                     patch.object(job, "refresh_pnl_report") as refresh, \
                     self.assertLogs(job.logger.name, level="INFO") as logs:
                    if error is None:
                        await job.main()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "Stock-only request failed"):
                            await job.main()
                configure.assert_called_once_with(log_file="pos-stockonly.log")
                fake_module.POSScraper.assert_called_once_with(headless=True, import_location='backoffice')
                scraper.import_stockonly.assert_awaited_once_with(year=2026, month=12, max_concurrency=5, max_attempts=3)
                scraper.close.assert_awaited_once()
                refresh.assert_called_once_with([2026])
                self.assertEqual(any("branches=2 rows=3" in line for line in logs.output), error is None)
                self.assertEqual(any("job failed" in line for line in logs.output), error is not None)
