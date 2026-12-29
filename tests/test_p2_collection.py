"""Offline HTML fixtures: current retail offers and conflict handling."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from scrapers.base import distinct_offers, match_product, extract_price_from_text
from scrapers.amazon import AmazonScraper
from scrapers.newegg import NeweggScraper

PRODUCT = {"code": "RS001", "name": "MOZA KS Steering Wheel", "catalog": "Wheel", "status": "Active", "msrp": 299.99}
URL = "https://www.amazon.com/dp/B012345678"

class CollectionQuality(unittest.TestCase):
    def test_missing_first_quote_does_not_hide_valid_quote(self):
        row = {"title": PRODUCT["name"], "url": URL}
        offers = distinct_offers([{**row, "price": None}, {**row, "price": 259.99}, {**row, "price": 259.99}])
        self.assertEqual(len(offers), 2)
        self.assertEqual(match_product(PRODUCT, offers)["price"], 259.99)

    def test_conflicting_same_listing_is_not_first_or_last_wins(self):
        row = {"title": PRODUCT["name"], "url": URL}
        offers = distinct_offers([{**row, "price": 259.99}, {**row, "price": 299.99, "url": URL+"?ref=search"}])
        self.assertIsNone(match_product(PRODUCT, offers))
        self.assertIsNone(match_product(PRODUCT, list(reversed(offers))))

    def test_amazon_current_price_not_list_price(self):
        html = """<div data-component-type="s-search-result" data-asin="B012345678">
        <a class="a-link-normal" href="/dp/B012345678"><h2><span>MOZA KS Steering Wheel</span></h2></a>
        <span class="a-price a-text-price"><span class="a-offscreen">$399.99</span></span>
        <span class="a-price"><span class="a-price-whole">259.</span><span class="a-price-fraction">99</span></span></div>"""
        rows = AmazonScraper([PRODUCT])._parse_search_results(html)
        self.assertEqual(rows[0]["price"], 259.99)
        self.assertEqual(rows[0]["url"], URL)

    def test_amazon_does_not_use_list_price_alone(self):
        html = """<div data-component-type="s-search-result" data-asin="B012345678"><h2>MOZA KS Steering Wheel</h2>
        <span class="a-price a-text-price"><span class="a-offscreen">$399.99</span></span></div>"""
        rows = AmazonScraper([PRODUCT])._parse_search_results(html)
        self.assertIsNone(rows[0]["price"])

    def test_newegg_split_cents(self):
        html = """<div class="item-container"><a class="item-title" href="/p/N123">MOZA KS Steering Wheel</a>
        <li class="price-current">$<strong>1,259</strong><sup>.99</sup></li></div>"""
        rows = NeweggScraper([PRODUCT])._extract_from_html(html)
        self.assertEqual(rows[0]["price"], 1259.99)

    def test_shared_price_parser_rejects_ranges_and_non_usd(self):
        for text in ("$10 - $20", "CA$30.00", "AU$30", "Save $15", "$20/month", "-$50"):
            with self.subTest(text=text):
                self.assertIsNone(extract_price_from_text(text))

if __name__ == "__main__":
    unittest.main()
