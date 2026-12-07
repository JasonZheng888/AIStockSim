"""Persistence, migrations and failure boundaries using project-local fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from trading_core.storage import MarketDatabase


def sample_rows(source="fixture", start=1):
    return [{"date": f"2025-01-{day:02d}", "open": 10.0, "high": 11.0,
             "low": 9.0, "close": 10.5, "volume": 100.0, "source": source}
            for day in range(start, start + 2)]


class MarketDatabaseTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / "build" / "market-database-tests"
        root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "market.sqlite3"
        self.db = MarketDatabase(self.path)

    def test_restart_restores_complete_dataset_and_metadata(self):
        rows = sample_rows()
        original = deepcopy(rows)
        self.assertEqual(self.db.save_bars("sh600000", rows), 2)
        self.assertEqual(rows, original)
        restarted = MarketDatabase(self.path)
        self.assertEqual(len(restarted.load_bars("sh600000")), 2)
        overview = restarted.overview()[0]
        self.assertEqual((overview["code"], overview["count"], overview["first"], overview["last"], overview["source"], overview["adjustment"]), ("sh600000", 2, "2025-01-01", "2025-01-02", "fixture", "qfq"))
        self.assertTrue(overview["update"])

    def test_invalid_late_row_cannot_destroy_existing_dataset(self):
        self.db.save_bars("sh600000", sample_rows())
        original = self.db.load_bars("sh600000")
        for key, invalid in (("date", "2025-1-3"), ("high", 1), ("volume", -1), ("close", float("nan"))):
            rows = sample_rows("replacement", start=3)
            rows[-1][key] = invalid
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.db.save_bars("sh600000", rows)
            self.assertEqual(self.db.load_bars("sh600000"), original)
        for rows in (list(reversed(sample_rows())), sample_rows() + [sample_rows()[-1]]):
            with self.assertRaises(ValueError):
                self.db.save_bars("sh600000", rows)

    def test_real_sql_failure_rolls_back_delete_insert_and_metadata(self):
        self.db.save_bars("sh600000", sample_rows())
        before, metadata = self.db.load_bars("sh600000"), self.db.overview()
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("CREATE TRIGGER fail_second BEFORE INSERT ON bars WHEN NEW.date='2025-01-04' BEGIN SELECT RAISE(ABORT, 'fixture disk/write failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.save_bars("sh600000", sample_rows("new-source", start=3), adjustment="hfq")
        self.assertEqual(self.db.load_bars("sh600000"), before)
        self.assertEqual(self.db.overview(), metadata)

    def test_replacing_provider_or_adjustment_never_merges_old_price_basis(self):
        self.db.save_bars("sh600000", sample_rows("first"))
        for source, adjustment in (("second", "qfq"), ("first", "hfq")):
            with self.assertRaises(ValueError):
                self.db.save_bars("sh600000", sample_rows(source, 3), adjustment=adjustment, replace=False)
        self.db.save_bars("sh600000", sample_rows("second", 3), adjustment="hfq", replace=True)
        self.assertEqual([row["date"] for row in self.db.load_bars("sh600000")], ["2025-01-03", "2025-01-04"])
        self.assertEqual(self.db.overview()[0]["adjustment"], "hfq")
        self.assertEqual(self.db.overview()[0]["source"], "second")

    def test_same_basis_append_updates_dates_without_duplicates(self):
        self.db.save_bars("sh600000", sample_rows())
        self.db.save_bars("sh600000", sample_rows(start=2), replace=False)
        self.assertEqual(len(self.db.load_bars("sh600000")), 3)

    def test_legacy_import_is_read_only_idempotent_and_does_not_revert_newer_data(self):
        path = self.root / "legacy.json"
        path.write_text(json.dumps({"format": "symbols[code].klines[]", "source": "东方财富日K", "symbols": {"sh600000": {"klines": sample_rows()}}}), encoding="utf-8")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        first = self.db.import_legacy_cache(path)
        self.assertEqual((first["imported"], first["symbols"], first["bars"]), (True, 1, 2))
        self.db.save_bars("sh600000", sample_rows("new provider", 3))
        second = MarketDatabase(self.path).import_legacy_cache(path)
        self.assertTrue(second["skipped"])
        self.assertEqual(self.db.load_bars("sh600000")[0]["date"], "2025-01-03")
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)

    def test_multi_symbol_import_failure_rolls_back_whole_migration_and_marker(self):
        self.db.save_bars("sh600000", sample_rows())
        original = self.db.load_bars("sh600000")
        path = self.root / "legacy.json"
        path.write_text(json.dumps({"adjustment": "qfq", "symbols": {"sh600000": {"klines": sample_rows("new", 3)}, "hk01810": {"klines": sample_rows()}}}), encoding="utf-8")
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("CREATE TRIGGER fail_hk BEFORE INSERT ON bars WHEN NEW.code='hk01810' BEGIN SELECT RAISE(ABORT, 'fixture failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.import_legacy_cache(path)
        self.assertEqual(self.db.load_bars("sh600000"), original)
        self.assertEqual(self.db.load_bars("hk01810"), [])
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM imports").fetchone()[0], 0)
            connection.execute("DROP TRIGGER fail_hk")
        self.assertTrue(self.db.import_legacy_cache(path)["imported"])

    def test_research_cache_metadata_and_unidentified_adjustment_are_preserved(self):
        path = self.root / "research.json"
        path.write_text(json.dumps({"metadata": {"symbol": "sh600000", "provider": "fixture", "adjustment": "forward_adjusted"}, "klines": sample_rows()}), encoding="utf-8")
        self.db.import_legacy_cache(path)
        self.assertEqual(self.db.overview()[0]["adjustment"], "qfq")
        path.write_text(json.dumps({"stocks": {"hk01810": {"klines": sample_rows()}}}), encoding="utf-8")
        self.db.import_legacy_cache(path)
        self.assertEqual(next(item for item in self.db.overview() if item["code"] == "hk01810")["adjustment"], "unknown")

    def test_csv_round_trip_and_declared_adjustment_mismatch(self):
        self.db.save_bars("sh600000", sample_rows(), adjustment="hfq")
        original = self.db.load_bars("sh600000")
        path = self.root / "bars.csv"
        self.assertEqual(self.db.export_csv(path, "sh600000"), 2)
        with self.assertRaises(ValueError):
            self.db.import_csv(path, "sh600000", adjustment="qfq")
        self.assertEqual(self.db.delete_bars("sh600000"), 2)
        self.assertEqual(self.db.overview(), [])
        self.assertEqual(self.db.import_csv(path, "sh600000", adjustment="hfq"), 2)
        self.assertEqual(self.db.load_bars("sh600000"), original)

    def test_invalid_csv_cannot_replace_good_dataset(self):
        self.db.save_bars("sh600000", sample_rows())
        path = self.root / "bad.csv"
        path.write_text("date,open,high,low,close,volume\n2025-01-03,10,11,9,10,100\n2025-01-04,10,11,9,10,-1\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.db.import_csv(path, "sh600000")
        self.assertEqual(self.db.overview()[0]["first"], "2025-01-01")

    def test_export_cannot_overwrite_its_database(self):
        self.db.save_bars("sh600000", sample_rows())
        with self.assertRaises(ValueError):
            self.db.export_csv(self.path, "sh600000")
        self.assertEqual(len(self.db.load_bars("sh600000")), 2)

    def test_event_log_has_no_credentials_or_ai_config(self):
        self.db.append_event("order.changed", {"code": "sh600000", "qty": 100, "api_key": "fixture-secret", "ai": {"api_key": "more-secret"}, "details": {"access_token": "hidden", "status": "ACTIVE"}, "reason": "Authorization=Bearer TOKEN_VALUE api_key=OTHER_SECRET"})
        event = self.db.recent_events()[0]
        text = json.dumps(event)
        for secret in ("fixture-secret", "more-secret", "hidden", "TOKEN_VALUE", "OTHER_SECRET"):
            self.assertNotIn(secret, text)
        self.assertEqual(event["data"]["details"], {"status": "ACTIVE"})
        self.assertEqual(event["data"]["qty"], 100)
        with self.assertRaises(ValueError):
            self.db.append_event("ai.config", {"api_key": "not-allowed"})

    def test_parallel_calls_use_independent_connections_and_survive_restart(self):
        def write(index):
            self.db.append_event("market.quote", {"code": "sh600000", "sequence": index})
            self.db.save_bars("sh600000", sample_rows(start=(index % 4) + 1), replace=False)
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(write, range(24)))
        restarted = MarketDatabase(self.path)
        self.assertEqual(len(restarted.recent_events()), 24)
        self.assertEqual(len(restarted.load_bars("sh600000")), 5)

    def test_market_cache_migration_rejects_account_document(self):
        path = self.root / "portfolio.json"
        path.write_text(json.dumps({"cash": 123, "ai": {"api_key": "fixture-secret"}}), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.db.import_legacy_cache(path)
        self.assertEqual(self.db.overview(), [])
        self.assertEqual(self.db.recent_events(), [])


if __name__ == "__main__":
    unittest.main()
