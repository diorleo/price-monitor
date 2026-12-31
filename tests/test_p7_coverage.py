import json
import sqlite3
from unittest.mock import patch
from test_p6_history import edit_archive
import test_p6_history
import backup
from scrapers import scraper_class
from scrapers.microcenter import parse_search_cards, verified_detail, MicroCenterScraper
import unittest

CARD = '''<li class="product_wrapper"><p class="pDescription"><a href="/product/123/moza-hgp-shifter" data-brand="Moza" data-price="129.99">Moza HGP Shifter</a></p><div class="stock">Usually ships in 5-7 business days.</div><div class="price_wrapper"><span itemprop="price">Our price $129.99</span></div><p class="sku">SKU: 892083</p></li>'''
URL = "https://www.microcenter.com/product/123/moza-hgp-shifter"
def detail(**changes):
    offer = {"@type":"Offer","priceCurrency":"USD","price":"129.99","availability":"https://schema.org/InStock",
             "itemCondition":"https://schema.org/NewCondition","url":URL}
    offer.update(changes)
    obj = {"@type":"Product","name":"Moza HGP Shifter","brand":{"@type":"Brand","name":"Moza"},
           "sku":"892083","mpn":"RS039","url":URL,"offers":offer}
    return '<script type="application/ld+json">'+json.dumps(obj)+'</script>'

class MicroCenter(unittest.TestCase):
    def test_evidence(self):
        cards = parse_search_cards(CARD)
        self.assertEqual(len(cards),1)
        self.assertEqual(verified_detail(detail(),cards[0])["sku"],"RS039")
        for changes in ({"priceCurrency":"CAD"},{"price":"119.99"},{"availability":"https://schema.org/OutOfStock"},
                        {"itemCondition":"https://schema.org/UsedCondition"},{"url":"https://example.org/product/123/moza-hgp-shifter"}):
            self.assertIsNone(verified_detail(detail(**changes),cards[0]),changes)
        self.assertEqual(parse_search_cards(CARD.replace("Usually ships in 5-7 business days.","Out of stock")),[])
        self.assertEqual(parse_search_cards(CARD.replace('data-price="129.99"','data-price="119.99"')),[])
        self.assertIs(scraper_class("Micro Center"), MicroCenterScraper)

    def test_match_correct_model_and_reject_wrong_mpn(self):
        products=[{"code":"RS039","name":"MOZA HGP Shifter","msrp":149,"status":"Active"}]
        for html,expected in ((detail(),129.99),(detail().replace("RS039","RS999"),None)):
            with patch("scrapers.microcenter.fetch_page",side_effect=[CARD,"",html]):
                rows=MicroCenterScraper(products).scrape()
            self.assertEqual(rows[0]["listing_price"],expected)

class ChangedCatalog(unittest.TestCase):
    setUp = test_p6_history.HistoryRecovery.setUp
    def test_deleted_product_preserved_and_gap_disclosed(self):
        def delete(files,manifest):
            files["products.json"] = files["products.json"][:1]
            files["prices-all.json"] = files["prices-all.json"][:1]
            task = files["tasks.json"][-1]
            task["details"] = "[REAL] 1/2 observed, deleted product"
            manifest.update(task=task,total_rows=1,unique_product_channel_pairs=1,status_counts={"Low":1})
        edit_archive(self.second, delete)
        backup.combine_api_archives([self.first,self.second],self.combined)
        info=backup.restore_api_archive(self.combined,self.db)
        self.assertEqual(info["history_rows"],3)
        self.assertEqual(info["history_row_gaps"],{"2":1})
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(conn.execute("SELECT code FROM products").fetchall(),[("A",)])
            self.assertEqual(conn.execute("SELECT task_id FROM price_history WHERE product_code='B'").fetchall(),[(1,)])
        from test_regression import app
        with patch("app.get_conn",side_effect=lambda **kw:backup.get_conn(self.db,**kw)):
            rows=app.test_client().get("/api/operational-status").json
        self.assertEqual(rows["history_row_gaps"],{"2":1})
        self.assertEqual((rows["expected_listings"],rows["attempted_listings"],rows["verified_listings"],rows["not_yet_checked_listings"]),(1,1,1,0))
        self.assertFalse(rows["channel_coverage"][0]["scraper_supported"])
