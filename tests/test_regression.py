"""Offline regression tests for the real-price pipeline and API."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
TMP = tempfile.TemporaryDirectory()
os.environ["PRICE_MONITOR_DB_PATH"] = str(Path(TMP.name) / "test.db")
os.environ["PRICE_MONITOR_SKIP_SCHEDULER"] = "1"
from app import app, _create_task
from database import get_conn
from crawl_engine import run_crawl, _normalize_results
from scrapers.base import extract_price_from_text, match_product, fetch_page, _HOST_COOLDOWN
import requests
from concurrent.futures import ThreadPoolExecutor
from scrapers.mozaofficial import MozaOfficialScraper
from scrapers.newegg import NeweggScraper


class FakeScraper:
    def scrape(self):
        return [{"product_code": "AS017", "listing_price": 350, "product_url": "https://example.com/listing"}]


class TestMonitor(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        with closing(get_conn()) as conn, conn:
            conn.execute("DELETE FROM price_snapshots")
            conn.execute("DELETE FROM price_history")
            conn.execute("DELETE FROM task_logs")

    @patch("crawl_engine.get_scraper", return_value=FakeScraper())
    def test_operational_status_does_not_confuse_failed_attempt_with_verified_quote(self, scraper):
        self.assertTrue(self.client.get("/api/operational-status").json["stale"])
        run_crawl(_create_task("Test", "verified"))
        before = self.client.get("/api/operational-status").json
        self.assertEqual(before["status"],"partial")
        self.assertEqual(before["verified_listings"],7)
        self.assertEqual(before["expected_listings"],72*7)
        scraper.return_value = None
        run_crawl(_create_task("Test", "no data"))
        after = self.client.get("/api/operational-status").json
        self.assertEqual(after["last_task"]["status"],"failed")
        self.assertEqual(after["last_verified_at"],before["last_verified_at"])
        self.assertEqual(after["verified_listings"],before["verified_listings"])

    @patch("crawl_engine.get_scraper", return_value=FakeScraper())
    def test_real_crawl_and_total_failure_retains_snapshot(self, scraper):
        result = run_crawl(_create_task("Test", "offline fixture"))
        self.assertTrue(result["success"])
        self.assertEqual(result["products"], 7)
        dashboard = self.client.get("/api/dashboard").json
        self.assertEqual(dashboard["total_listings"], 72 * 7)
        self.assertEqual(dashboard["last_task_status"], "partial")
        self.assertGreater(dashboard["missing"], 0)
        self.assertEqual(self.client.get("/api/prices?page_size=0").json["page_size"], 1)
        self.assertEqual(self.client.get("/api/prices?page=no").status_code, 200)
        self.assertEqual(self.client.get("/api/export?status=Missing").status_code, 200)
        scraper.return_value = None
        failed = run_crawl(_create_task("Test", "failed fixture"))
        self.assertFalse(failed["success"])
        self.assertEqual(self.client.get("/api/dashboard").json["total_listings"], dashboard["total_listings"])
        self.assertEqual(self.client.get("/api/dashboard").json["last_task_status"], "failed")

    def test_host_cooldown_isolated(self):
        _HOST_COOLDOWN.clear()
        try:
            with patch("scrapers.base.requests.get", side_effect=requests.exceptions.Timeout) as get, patch("scrapers.base.time.sleep"):
                self.assertIsNone(fetch_page("https://slow.invalid/one", retries=2))
                self.assertEqual(get.call_count, 2)
                self.assertIsNone(fetch_page("https://slow.invalid/two", retries=2))
                self.assertEqual(get.call_count, 2)
                self.assertIsNone(fetch_page("https://other.invalid/one", retries=1))
                self.assertEqual(get.call_count, 3)
        finally:
            _HOST_COOLDOWN.clear()

    def test_rollback_journal_and_concurrent_reads_writes(self):
        with closing(get_conn()) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        def task(i):
            if i % 3 == 0:
                _create_task("Test", "concurrent")
                return 200
            return app.test_client().get("/api/dashboard").status_code
        with ThreadPoolExecutor(max_workers=6) as executor:
            self.assertEqual(list(executor.map(task, range(60))), [200] * 60)
        with closing(get_conn()) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    @patch("crawl_engine.get_scraper")
    def test_crawl_progress_keeps_snapshot_atomic(self, get_scraper):
        task_id = _create_task("Test", "progress")
        class CheckingScraper(FakeScraper):
            def scrape(self):
                with closing(get_conn()) as conn:
                    self_outer.assertEqual(conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0], 0)
                    seen.append(conn.execute("SELECT channels FROM task_logs WHERE id=?", (task_id,)).fetchone()[0])
                return super().scrape()
        self_outer = self
        seen = []
        get_scraper.return_value = CheckingScraper()
        result = run_crawl(task_id)
        self.assertTrue(result["success"])
        self.assertEqual(seen, list(range(7)))
        self.assertEqual(self.client.get("/api/dashboard").json["total_listings"], 72 * 7)

    def test_unverified_rows_excluded(self):
        with closing(get_conn()) as conn, conn:
            channel = conn.execute("SELECT id,name FROM channels LIMIT 1").fetchone()
            row = conn.execute("SELECT code,name,msrp FROM products LIMIT 1").fetchone()
            conn.execute("""INSERT INTO price_snapshots(channel_id,channel,product_code,product_name,msrp,
                listing_price,status,crawl_time) VALUES(?,?,?,?,?,?,?,?)""",
                (*channel, *row, 1, "Critical", "2026-01-01"))
        d = self.client.get("/api/dashboard").json
        self.assertEqual(d["unverified_listings"], 1)
        self.assertEqual(d["anomalies"], 0)
        self.assertEqual(self.client.get("/api/prices").json["total"], 0)

    def test_invalid_mutations(self):
        self.assertEqual(self.client.post("/api/settings", json={"crawl_time": "25:00"}).status_code, 400)
        self.assertEqual(self.client.post("/api/products", json=[]).status_code, 400)
        self.assertEqual(self.client.post("/api/products", json={"code":"X","name":"X","msrp":-3}).status_code, 400)
        self.assertEqual(self.client.post("/api/settings", json={}, headers={"Origin":"https://other.invalid"}).status_code, 403)
        with patch.dict(os.environ, {"PRICE_MONITOR_WRITE_TOKEN":"test-token"}):
            self.assertEqual(self.client.post("/api/settings", json={}).status_code, 401)
            self.assertEqual(self.client.post("/api/settings", json={}, headers={"Authorization":"Bearer test-token"}).status_code, 200)

    def test_parser_model_and_currency(self):
        self.assertEqual(extract_price_from_text("$1,299.00"), 1299)
        self.assertEqual(extract_price_from_text("$99"), 99)
        self.assertIsNone(extract_price_from_text("SGD 199.00"))
        self.assertIsNone(extract_price_from_text("MOZA R12 12000 rpm"))
        product = {"name": "MOZA R5 Wheel Base"}
        self.assertIsNone(match_product(product,[{"title":"MOZA R9 Wheel Base"}]))
        self.assertIsNotNone(match_product(product,[{"title":"MOZA R5 Wheel Base"}]))

    def test_catalog_identity_and_variant_price(self):
        ks = {"code":"RS1","name":"MOZA KS Steering Wheel"}
        self.assertIsNone(match_product(ks,[{"title":"MOZA KS Pro Steering Wheel RS001"}]))
        self.assertIsNone(match_product(ks,[{"title":"MOZA KS Steering Wheel Adapter RS001"}]))
        self.assertIsNone(match_product(ks,[{"title":"MOZA KS Steering Wheel RS002"}]))
        self.assertIsNone(match_product(ks,[{"title":"MOZA KS Steering Wheel refurbished"}]))
        self.assertIsNotNone(match_product(ks,[{"title":"MOZA KS Steering Wheel RS001"}]))
        scraper = MozaOfficialScraper([])
        products = scraper._parse_shopify_json_variants({
            "title":"KS Steering Wheel","handle":"ks", "variants":[
                {"title":"Default Title","id":1,"price":"189","compare_at_price":"229","available":True},
                {"title":"Pro","id":2,"price":"300","available":False},
                {"title":"Lite","id":3,"compare_at_price":"99","available":True}]})
        self.assertEqual(len(products), 1)
        self.assertEqual(products[0]["price"],189)
        self.assertTrue(products[0]["url"].endswith("?variant=1"))

    def test_health_and_modern_newegg(self):
        self.assertEqual(self.client.get("/healthz").status_code,200)
        html = """<div class="goods-container"><a class="goods-title" href="/p/123">MOZA KS Steering Wheel</a>
        <div>Save $40.00</div><div class="goods-price-current"><span>$</span><span>189</span><sup>.00</sup></div>
        <div>$229.00</div></div>
        <div class="goods-container"><a class="goods-title" href="/p/456">MOZA KS Pro Steering Wheel</a>
        <div class="goods-price-current">From $99 to $199</div></div>"""
        prod = {"code":"RS047","name":"MOZA KS Steering Wheel","msrp":229,"status":"Active","catalog":"Steering Wheel"}
        scraper=NeweggScraper([prod])
        rows=scraper._parse_search_results(html)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["price"],189)
        self.assertEqual(scraper._match_all_products(rows)[0]["listing_price"],189)

    def test_reviewed_official_alias_exclusive(self):
        prod={"code":"RS068","name":"MOZA FSR V2 Formula Wheel","msrp":649,"status":"Active","catalog":"Steering Wheel"}
        scraper=MozaOfficialScraper([prod])
        source={"title":"MOZA FSR2 Formula Wheel","price":599,"url":"https://us.mozaracing.com/products/fsr2-formula-wheel",
                "handle":"fsr2-formula-wheel","source_official":True}
        with patch.object(scraper,"_fetch_from_json_api",return_value=[source.copy()]):
            self.assertEqual(scraper.scrape()[0]["listing_price"],599)
        with patch.object(scraper,"_fetch_from_json_api",return_value=[{**source,"title":"MOZA FSR2 Pro Formula Wheel"}]):
            self.assertIsNone(scraper.scrape()[0]["listing_price"])
        with patch.object(scraper,"_fetch_from_json_api",return_value=[{**source,"handle":"other-product"}]):
            self.assertIsNone(scraper.scrape()[0]["listing_price"])

    def test_conflicting_observations(self):
        rows = _normalize_results([{"code":"A","name":"A","msrp":100}], {"id":1,"name":"Test"},
                                  [{"product_code":"A","listing_price":100},{"product_code":"A","listing_price":80}],
                                  (5,10,20))
        self.assertIsNone(rows[0][5])
        self.assertEqual(rows[0][11], "unavailable")


if __name__ == "__main__":
    unittest.main()
