"""Offline verification for non-destructive SQLite and API archive recovery."""
import hashlib
import base64
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

STAMP = "2026-12-29 02:35:33 UTC"
TASK = {"id": 1, "title": "Test", "status": "partial", "start_time": STAMP, "end_time": STAMP,
        "products": 1, "channels": 1, "anomalies": 1, "errors": ["one unavailable"], "details": "fixture"}


def fixture(path, tamper=None, hash_mismatch=False):
    products = [{"id": i, "code": code, "name": code, "catalog": "Test", "msrp": 100,
                 "status": "Active", "created_at": STAMP, "updated_at": STAMP}
                for i, code in enumerate(("A", "B"), 1)]
    channels = [{"id": 1, "name": "Test retailer", "url": "https://example.com", "listing_url": "",
                 "type": "Authorized", "freq": "daily", "status": "Active", "note": "", "created_at": STAMP}]
    rows = [{"id": 1, "channel_id": 1, "channel": "Test retailer", "product_code": "A", "product_name": "A",
             "msrp": 100, "listing_price": 90, "price_diff": -10, "diff_pct": -10, "status": "Low",
             "product_url": "https://example.com/a", "crawl_time": STAMP, "task_id": 1, "data_source": "real"},
            {"id": 2, "channel_id": 1, "channel": "Test retailer", "product_code": "B", "product_name": "B",
             "msrp": 100, "listing_price": None, "price_diff": None, "diff_pct": None, "status": "Missing",
             "product_url": "", "crawl_time": STAMP, "task_id": 1, "data_source": "unavailable"}]
    if tamper:
        tamper(rows)
    payload = {"products.json": products, "channels.json": channels, "tasks.json": [TASK], "prices-all.json": rows}
    files = {k: json.dumps(v).encode() for k, v in payload.items()}
    manifest = {"task": TASK, "total_rows": 2, "unique_product_channel_pairs": 2, "non_null_prices": 1,
                "observed_by_channel": {"Test retailer": 1}, "status_counts": {"Low": 1, "Missing": 1},
                "sha256": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}}
    if hash_mismatch:
        files["prices-all.json"] += b" "
    with zipfile.ZipFile(path, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
        z.writestr("manifest.json", json.dumps(manifest))


class TestBackup(unittest.TestCase):
    def setUp(self):
        import backup
        self.backup = backup
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.archive = root / "backup.zip"
        self.db = root / "restore.db"
        self.copy = root / "native-copy.db"
        fixture(self.archive)

    def test_restore_exact_sources_and_native_copy(self):
        info = self.backup.restore_api_archive(self.archive, self.db)
        self.assertEqual((info["rows"], info["observed"], info["missing"]), (2, 1, 1))
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(conn.execute("SELECT data_source, listing_price FROM price_snapshots ORDER BY id").fetchall(),
                             [("real", 90.0), ("unavailable", None)])
            self.assertEqual(conn.execute("SELECT date FROM price_history").fetchall(), [("2026-12-29",)] * 2)
            conn.execute("UPDATE settings SET value='3' WHERE key='delay'")
        self.backup.backup_database(self.db, self.copy)
        self.backup.verify_database(self.copy)
        with sqlite3.connect(self.copy) as conn:
            self.assertEqual(conn.execute("SELECT value FROM settings WHERE key='delay'").fetchone(), ("3",))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM price_history").fetchone(), (2,))

    def test_no_overwrite_and_bootstrap_idempotent(self):
        self.assertTrue(self.backup.bootstrap_from_archive(self.db, self.archive))
        before = self.db.read_bytes()
        self.assertFalse(self.backup.bootstrap_from_archive(self.db, self.archive))
        with self.assertRaises(FileExistsError):
            self.backup.restore_api_archive(self.archive, self.db)
        with self.assertRaises(FileExistsError):
            self.backup.backup_database(self.db, self.db)
        self.assertEqual(self.db.read_bytes(), before)

    def test_checksums_reject_without_database(self):
        fixture(self.archive, hash_mismatch=True)
        with self.assertRaisesRegex(ValueError, "Checksum"):
            self.backup.restore_api_archive(self.archive, self.db)
        self.assertFalse(self.db.exists())

    def test_duplicate_rows_and_fake_data_rejected(self):
        fixture(self.archive, tamper=lambda rows: rows[1].update(product_code="A"))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            self.backup.restore_api_archive(self.archive, self.db)
        self.assertFalse(self.db.exists())
        fixture(self.archive, tamper=lambda rows: rows[1].update(listing_price=99))
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.backup.restore_api_archive(self.archive, self.db)
        self.assertFalse(self.db.exists())

    def test_text_only_secret_file_archive(self):
        encoded = self.archive.with_suffix(".b64")
        encoded.write_bytes(base64.b64encode(self.archive.read_bytes()) + b"\n")
        self.assertEqual(self.backup.restore_api_archive(encoded, self.db)["observed"], 1)
        encoded.write_bytes(b"not a valid encoded archive!")
        with self.assertRaisesRegex(ValueError, "Invalid base64"):
            self.backup.restore_api_archive(encoded, self.copy)
        self.assertFalse(self.copy.exists())

    def test_chunked_private_checkpoint_and_checksum(self):
        payload = self.archive.read_bytes()
        encoded = base64.b64encode(payload).decode()
        parts = [encoded[i:i+200] for i in range(0, len(encoded), 200)]
        prefix = "PRICE_MONITOR_CHECKPOINT"
        env = {prefix+"_PARTS":str(len(parts)), prefix+"_SHA256":hashlib.sha256(payload).hexdigest(),
               **{f"{prefix}_{i:03d}":p for i,p in enumerate(parts,1)}}
        self.assertTrue(self.backup.bootstrap_from_configuration(self.db, env=env))
        self.assertFalse(self.backup.bootstrap_from_configuration(self.db, env=env))
        env[prefix+"_SHA256"] = "0"*64
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.backup.bootstrap_from_configuration(self.copy, env=env)
        self.assertFalse(self.copy.exists())
        del env[prefix+"_001"]
        with self.assertRaisesRegex(ValueError, "part"):
            self.backup.bootstrap_from_configuration(self.copy, env=env)
        self.assertFalse(self.copy.exists())

    def test_existing_sidecars_are_not_overwritten(self):
        sidecar = Path(str(self.db) + "-wal")
        sidecar.write_bytes(b"do not delete")
        with self.assertRaises(FileExistsError):
            self.backup.restore_api_archive(self.archive, self.db)
        self.assertEqual(sidecar.read_bytes(), b"do not delete")
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    unittest.main()
