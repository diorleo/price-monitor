"""Reviewed official/retailer identities and conflict handling, offline."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from scrapers.bestbuy import BestBuyScraper, REVIEWED_LISTINGS
from scrapers.mozaofficial import MozaOfficialScraper, OFFICIAL_ALIASES


def catalog(code, name):
    return {"code": code, "name": name, "msrp": 100, "status": "Active", "catalog": "Bundle"}


def detail(code, **updates):
    _, sku, listing, title, url = REVIEWED_LISTINGS[code]
    product = {"@type": "Product", "name": title, "sku": sku, "url": url,
               "offers": {"@type": "Offer", "price": "99.99", "priceCurrency": "USD",
                          "availability": "https://schema.org/InStock", "url": url}}
    product.update(updates)
    return '<script type="application/ld+json">' + json.dumps(product) + '</script>'


class ReviewedCollection(unittest.TestCase):
    def test_reviewed_details_only_exact_identity(self):
        for code, (name, *_rest) in REVIEWED_LISTINGS.items():
            p = catalog(code, name)
            s = BestBuyScraper([p])
            with patch('scrapers.bestbuy.fetch_page', return_value=detail(code)):
                rows = s._fetch_reviewed_listings([p])
                self.assertEqual(s._match_all_products(rows)[0]['listing_price'], 99.99)
            for override in ({'sku': 'wrong'}, {'name': 'MOZA changed listing'},
                             {'offers': {'@type': 'Offer', 'priceCurrency': 'CAD', 'price': 99,
                                         'url': REVIEWED_LISTINGS[code][-1]}}):
                with patch('scrapers.bestbuy.fetch_page', return_value=detail(code, **override)):
                    self.assertEqual(s._fetch_reviewed_listings([p]), [])

    def test_wrong_local_name_does_not_fetch(self):
        p = catalog('RS053', 'MOZA R3 PC-only replacement')
        with patch('scrapers.bestbuy.fetch_page') as get:
            self.assertEqual(BestBuyScraper([p])._fetch_reviewed_listings([p]), [])
            get.assert_not_called()

    def test_verified_source_cannot_match_other_sku(self):
        p = catalog('RS053', REVIEWED_LISTINGS['RS053'][0])
        other = catalog('RS074', 'MOZA R3 Racing Wheel and Pedals for PC')
        s = BestBuyScraper([p, other])
        with patch('scrapers.bestbuy.fetch_page', return_value=detail('RS053')):
            rows = s._match_all_products(s._fetch_reviewed_listings([p, other]))
        self.assertEqual([r['listing_price'] for r in rows], [99.99, None])

    def test_conflicting_live_detail_prices_are_not_inferred(self):
        p = catalog('RS053', REVIEWED_LISTINGS['RS053'][0])
        s = BestBuyScraper([p])
        html = detail('RS053') + detail('RS053', offers={
            '@type': 'Offer', 'priceCurrency': 'USD', 'price': 399.99,
            'availability': 'https://schema.org/InStock', 'url': REVIEWED_LISTINGS['RS053'][-1]})
        with patch('scrapers.bestbuy.fetch_page', return_value=html):
            rows = s._match_all_products(s._fetch_reviewed_listings([p]))
        self.assertIsNone(rows[0]['listing_price'])

    def test_official_mapped_title_and_conflict(self):
        for code in ('RS053', 'RS071', 'RS032', 'RS073'):
            name, handle, title = OFFICIAL_ALIASES[code]
            s = MozaOfficialScraper([catalog(code, name)])
            row = {'title': title, 'handle': handle, 'url': f'https://us.mozaracing.com/products/{handle}',
                   'price': 99, 'source_official': True}
            with patch.object(s, '_fetch_from_json_api', return_value=[row.copy()]):
                self.assertEqual(s.scrape()[0]['listing_price'], 99)
            with patch.object(s, '_fetch_from_json_api', return_value=[row.copy(), {**row, 'price': 98}]):
                self.assertIsNone(s.scrape()[0]['listing_price'])


if __name__ == '__main__':
    unittest.main()
