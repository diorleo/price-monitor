"""Multi-snapshot checkpoint validation without production data."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from test_backup import fixture, TASK
import backup


def edit_archive(path, change):
    with zipfile.ZipFile(path) as z:
        files = {name: json.loads(z.read(name)) for name in z.namelist()}
    manifest = files.pop("manifest.json")
    change(files, manifest)
    raw = {k: json.dumps(v).encode() for k, v in files.items()}
    manifest["sha256"] = {k: hashlib.sha256(v).hexdigest() for k, v in raw.items()}
    with zipfile.ZipFile(path, "w") as z:
        for name, value in raw.items():
            z.writestr(name, value)
        z.writestr("manifest.json", json.dumps(manifest))


class HistoryRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.first, self.second, self.combined, self.db = (
            self.root / k for k in ("one.zip", "two.zip", "combined.zip", "restore.db"))
        fixture(self.first)
        fixture(self.second)
        def advance(files, manifest):
            stamp = "2026-12-30 02:35:33 UTC"
            task = {**TASK, "id": 2, "start_time": stamp, "end_time": stamp}
            manifest["task"] = task
            files["tasks.json"].append(task)
            for row in files["prices-all.json"]:
                row.update(task_id=2, crawl_time=stamp, id=row["id"] + 2)
            files["settings.json"] = {"crawl_time": "09:15", "tz": "UTC", "retry": "2",
                "delay": "3", "thresh_low": "5", "thresh_high": "10",
                "thresh_critical": "20", "auto_export": "no"}
        edit_archive(self.second, advance)

    def test_full_restore_and_recombine_idempotent(self):
        backup.combine_api_archives([self.first, self.second], self.combined)
        info = backup.restore_api_archive(self.combined, self.db)
        self.assertEqual(info["history_task_ids"], [1, 2])
        self.assertEqual(info["missing_history_task_ids"], [])
        self.assertEqual((info["history_rows"], info["history_observed"]), (4, 2))
        self.assertTrue(info["settings_restored"])
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(conn.execute("SELECT DISTINCT task_id FROM price_snapshots").fetchall(), [(2,)])
            self.assertEqual(conn.execute("SELECT task_id, date, data_source FROM price_history ORDER BY task_id,id").fetchall(),
                [(1, "2026-12-29","real"), (1, "2026-12-29","unavailable"),
                 (2, "2026-12-30","real"), (2, "2026-12-30","unavailable")])
            self.assertEqual(conn.execute("SELECT value FROM settings WHERE key='crawl_time'").fetchone(), ("09:15",))
        new = self.root / "again.zip"
        backup.combine_api_archives([self.combined, self.second], new)
        self.assertEqual(backup.restore_api_archive(new, self.root / "again.db"), info)
        with self.assertRaises(FileExistsError):
            backup.combine_api_archives([self.first, self.second], self.combined)

    def test_live_status_reports_missing_history_without_inventing_rows(self):
        from test_regression import app
        from unittest.mock import patch
        backup.restore_api_archive(self.second, self.db)
        with patch("app.get_conn", side_effect=lambda **kw: backup.get_conn(self.db, **kw)):
            status = app.test_client().get("/api/operational-status").json
        self.assertEqual(status["last_task"]["id"], 2)
        self.assertEqual(status["history_rows"], 2)
        self.assertEqual(status["history_verified_rows"], 1)
        self.assertEqual(status["missing_history_task_ids"], [1])
        self.assertEqual(status["mismatched_history_task_ids"], [])

    def test_conflicting_history_rejected_even_with_valid_checksums(self):
        backup.combine_api_archives([self.first, self.second], self.combined)
        edit_archive(self.combined, lambda files, _: files["history-snapshots.json"][0]["rows"][1].update(product_code="A"))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            backup.restore_api_archive(self.combined, self.db)
        self.assertFalse(self.db.exists())

    def test_reject_conflicting_same_task_and_reverse_order(self):
        edited = self.root / "altered.zip"
        fixture(edited, tamper=lambda rows: rows[0].update(listing_price=91,price_diff=-9,diff_pct=-9))
        with self.assertRaisesRegex(ValueError, "Conflicting snapshots"):
            backup.combine_api_archives([self.first, edited, self.second], self.combined)
        with self.assertRaisesRegex(ValueError, "not the latest"):
            backup.combine_api_archives([self.second, self.first], self.combined)
        self.assertFalse(self.combined.exists())

    def test_invalid_settings_and_missing_history_are_explicit(self):
        info = backup.restore_api_archive(self.second, self.db)
        self.assertEqual(info["missing_history_task_ids"], [1])
        edit_archive(self.second, lambda files, _: files["settings.json"].update(retry="999"))
        with self.assertRaisesRegex(ValueError, "retry"):
            backup.restore_api_archive(self.second, self.root / "invalid.db")


if __name__ == "__main__":
    unittest.main()
