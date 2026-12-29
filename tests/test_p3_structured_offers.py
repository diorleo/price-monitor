"""P3 parser fixtures runnable even without network or third-party packages."""
import importlib.util
import json
from pathlib import Path
import unittest

# Load the pure parser alone; GitHub CI additionally exercises full adapters.
spec = importlib.util.spec_from_file_location(
    "structured_offers", Path(__file__).resolve().parents[1] / "backend/scrapers/structured_offers.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
extract = module.extract_structured_offers

ORIGIN = "https://www.newegg.com"
PATH = r"/p/(?!pl/?$).+"
URL = "/p/N123"
TITLE = "MOZA KS Steering Wheel"


def offer(**extra):
    return {"@type": "Offer", "priceCurrency": "USD", "price": "259.99", **extra}


def product(**extra):
    return {"@type": "Product", "name": TITLE, "url": URL, "offers": offer(), **extra}


def page(data):
    return '<script type="application/ld+json">' + json.dumps(data) + "</script>"


class StructuredOffersTest(unittest.TestCase):
    def parse(self, data):
        return extract(page(data), ORIGIN, PATH)

    def test_nested_graph_itemlist_offer_reference(self):
        data = {"@graph": [
            {"@type": "ItemList", "itemListElement": [
                {"@type": "ListItem", "item": product(**{"@type": ["Thing", "https://schema.org/Product"],
                    "offers": {"@id": "#offer"}})}]},
            offer(**{"@id": "#offer", "price": "1,259.99"})]}
        self.assertEqual(self.parse(data), [
            {"title": TITLE, "price": 1259.99, "url": ORIGIN + URL, "sku": ""}])

    def test_invalid_offer_does_not_hide_later_valid_product(self):
        invalid = product(offers=offer(price="not a price"))
        rows = self.parse([invalid, "malformed", product()])
        self.assertEqual([r["price"] for r in rows], [259.99])

    def test_rejects_non_usd_range_and_invalid_price(self):
        for bad in (offer(priceCurrency="CAD"), offer(priceCurrency=None),
                    offer(price=True), offer(price="99-199"), offer(price="NaN"),
                    offer(price=0), offer(price=-1), offer(lowPrice=50),
                    offer(**{"@type": "AggregateOffer"})):
            with self.subTest(bad=bad):
                self.assertFalse(self.parse(product(offers=bad)))

    def test_rejects_unavailable_or_used_offers(self):
        for bad in (offer(availability="https://schema.org/OutOfStock"),
                    offer(availability="PreOrder"), offer(itemCondition="UsedCondition")):
            self.assertFalse(self.parse(product(offers=bad)))
        self.assertEqual(len(self.parse(product(offers=offer(availability="https://schema.org/InStock")))), 1)

    def test_keeps_conflicting_offers_for_identity_resolver(self):
        rows = self.parse(product(offers=[offer(price=259.99), offer(price=299.99)]))
        self.assertEqual([r["price"] for r in rows], [259.99, 299.99])

    def test_requires_retailer_listing_url(self):
        for url in ("https://www.newegg.com.evil.test/p/N123", "http://www.newegg.com/p/N123",
                    "https://user@www.newegg.com/p/N123", "/p/pl?d=moza", "/", None):
            with self.subTest(url=url):
                self.assertFalse(self.parse(product(url=url)))
        self.assertEqual(self.parse(product(offers=offer(url="/p/N456")))[0]["url"], ORIGIN + "/p/N456")

    def test_invalid_json_script_does_not_hide_valid_script(self):
        html = '<script type="application/ld+json">{bad json</script>' + page(product())
        self.assertEqual(len(extract(html, ORIGIN, PATH)), 1)

    def test_product_prices_are_not_inferred_from_review_or_shipping(self):
        self.assertFalse(self.parse(product(offers={"@type": "Offer", "priceCurrency": "USD",
                                                  "shippingDetails": {"price": "50"}})))

if __name__ == "__main__":
    unittest.main()
