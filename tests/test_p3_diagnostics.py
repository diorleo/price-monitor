"""Request classification and scraper wiring, using mocked HTTP only."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from scrapers.base import (_HOST_COOLDOWN, capture_fetch_evidence,
                           describe_fetch_evidence, fetch_page, is_verification_page)
from scrapers import get_scraper


def response(status, html):
    result = requests.Response()
    result.status_code = status
    result._content = html.encode()
    result.encoding = "utf-8"
    return result


class FetchEvidenceTest(unittest.TestCase):
    def setUp(self):
        _HOST_COOLDOWN.clear()
        self.addCleanup(_HOST_COOLDOWN.clear)

    def test_forbidden_stops_retry_and_reports_reason(self):
        with patch("scrapers.base.requests.get", return_value=response(403, "")) as get:
            with capture_fetch_evidence() as evidence:
                self.assertIsNone(fetch_page("https://retailer.invalid/one", delay=0))
                self.assertIsNone(fetch_page("https://retailer.invalid/two", delay=0))
            self.assertEqual(get.call_count, 1)
        self.assertEqual(evidence, {"HTTP_403": 1, "cooldown": 1})
        self.assertIn("HTTP 403: 1", describe_fetch_evidence(evidence))

    def test_captcha_page_stops_requests(self):
        with patch("scrapers.base.requests.get", return_value=response(
                200, "<title>Robot or human?</title>")) as get:
            with capture_fetch_evidence() as evidence:
                scraper = get_scraper("Walmart", [], delay=0)
                scraper.scrape()
            self.assertEqual(get.call_count, 1)
        self.assertEqual(evidence["challenge"], 1)
        self.assertEqual(evidence["page_ok"], 0)

    def test_normal_page_with_captcha_script_is_not_challenge(self):
        html = "<title>MOZA products</title><script>captcha = false;</script>"
        self.assertFalse(is_verification_page(html))
        with patch("scrapers.base.requests.get", return_value=response(200, html)):
            with capture_fetch_evidence() as evidence:
                self.assertEqual(fetch_page("https://retailer.invalid/list", delay=0), html)
        self.assertEqual(evidence, {"page_ok": 1})

    def test_timeouts_and_separate_counters(self):
        with patch("scrapers.base.requests.get", side_effect=requests.exceptions.ConnectTimeout):
            with capture_fetch_evidence() as first:
                fetch_page("https://retailer.invalid/list", retries=2, delay=0)
            with capture_fetch_evidence() as second:
                fetch_page("https://retailer.invalid/next", delay=0)
        self.assertEqual(first, {"timeout": 2})
        self.assertEqual(second, {"cooldown": 1})

    def test_newegg_unpriced_cards_do_not_hide_structured_offers(self):
        scraper = get_scraper("Newegg", [])
        payload = {"@type": "Product", "name": "MOZA KS Steering Wheel", "url": "/p/N123",
                   "offers": {"price": "259.99", "priceCurrency": "USD"}}
        html = '<div class="goods-container"><a class="goods-title" href="/p/N123">MOZA KS Steering Wheel</a></div>'
        html += '<script type="application/ld+json">' + json.dumps(payload) + '</script>'
        self.assertEqual(scraper._parse_search_results(html)[0]["price"], 259.99)

    def test_all_five_adapters_read_structured_offers(self):
        retailer_paths = {"Best Buy": "/product/moza/sku/1234", "B&H Photo": "/c/product/1234",
                          "Adorama": "/moza.html", "Newegg": "/p/N123", "Walmart": "/ip/moza/123"}
        for channel, path in retailer_paths.items():
            with self.subTest(channel=channel):
                scraper = get_scraper(channel, [])
                payload = {"@graph": [{"@type": "Product", "name": "MOZA KS Steering Wheel",
                    "url": path, "offers": {"@type": "Offer", "price": "259.99", "priceCurrency": "USD"}}]}
                html = '<script type="application/ld+json">' + json.dumps(payload) + '</script>'
                rows = scraper._parse_search_results(html)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["price"], 259.99)


if __name__ == "__main__":
    unittest.main()
