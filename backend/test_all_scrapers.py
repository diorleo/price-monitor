"""
test_all_scrapers.py — 测试所有渠道爬虫的搜索和匹配能力
直接调用各爬虫的 _parse_search_results 方法，验证能否找到 MOZA RACING 产品
"""
import sys
import os
import json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from scrapers.base import fetch_page, extract_keywords, match_product
from scrapers.amazon import AmazonScraper
from scrapers.bestbuy import BestBuyScraper
from scrapers.newegg import NeweggScraper
from scrapers.walmart import WalmartScraper
from scrapers.mozaofficial import MozaOfficialScraper
from scrapers.bhphoto import BHPhotoScraper
from scrapers.adorama import AdoramaScraper

# 测试产品列表（部分代表性产品）
TEST_PRODUCTS = [
    {"code": "RS003", "name": "MOZA R5 Racing Wheel and Pedal System", "catalog": "Sim Racing", "msrp": 399.0, "status": "Active"},
    {"code": "RS005", "name": "MOZA R9 V2 Direct Drive Wheel Base", "catalog": "Sim Racing", "msrp": 499.0, "status": "Active"},
    {"code": "RS008", "name": "MOZA R12 Direct Drive Wheel Base", "catalog": "Sim Racing", "msrp": 599.0, "status": "Active"},
    {"code": "RS010", "name": "MOZA R16 Direct Drive Wheel Base", "catalog": "Sim Racing", "msrp": 699.0, "status": "Active"},
    {"code": "RS020", "name": "MOZA CRP2 Pedals", "catalog": "Sim Racing", "msrp": 319.0, "status": "Active"},
    {"code": "RS025", "name": "MOZA KS Steering Wheel", "catalog": "Sim Racing", "msrp": 199.0, "status": "Active"},
    {"code": "RS030", "name": "MOZA ES Steering Wheel", "catalog": "Sim Racing", "msrp": 149.0, "status": "Active"},
    {"code": "RS040", "name": "MOZA SR-P Pedals Shift Knob Set", "catalog": "Sim Racing", "msrp": 59.0, "status": "Active"},
]

def test_channel(scraper_class, search_query, label):
    """测试单个渠道的搜索结果解析"""
    print(f"\n{'='*60}")
    print(f"  Testing {label}")
    print(f"{'='*60}")

    # 构造搜索URL
    url = scraper_class.SEARCH_URL.format(query=search_query)
    print(f"  URL: {url}")

    # 抓取页面
    print(f"  Fetching page...")
    html = fetch_page(url, retries=2, delay=1.0)
    if not html:
        print(f"  [FAIL] Could not fetch page")
        return None

    print(f"  Page fetched: {len(html)} bytes")

    # 创建爬虫实例来解析
    scraper = scraper_class(TEST_PRODUCTS, delay=0.5, retries=1)

    # 调用解析方法
    products = scraper._parse_search_results(html) if hasattr(scraper, '_parse_search_results') else []

    # 过滤出包含 moza 的结果
    moza_products = [p for p in products if 'moza' in p.get('title', '').lower()]
    with_price = [p for p in moza_products if p.get('price') is not None]

    print(f"  Total products parsed: {len(products)}")
    print(f"  MOZA products found: {len(moza_products)}")
    print(f"  MOZA products with price: {len(with_price)}")

    # 显示前5个MOZA产品
    for p in moza_products[:5]:
        title = p.get('title', '')[:60]
        price = p.get('price', 'N/A')
        url = p.get('url', '')[:60]
        print(f"    - {title} | ${price} | {url}")

    # 测试产品匹配
    if moza_products:
        print(f"\n  --- Product Matching Results ---")
        for prod in TEST_PRODUCTS:
            matched = match_product(prod, moza_products, min_score=15)
            if matched:
                print(f"    MATCH: {prod['code']} ({prod['name'][:30]}) -> {matched.get('title', '')[:40]} @ ${matched.get('price', 'N/A')}")
            else:
                print(f"    MISS:  {prod['code']} ({prod['name'][:30]})")

    return moza_products


def test_moza_official():
    """测试 MOZA 官网（使用 Shopify JSON API）"""
    print(f"\n{'='*60}")
    print(f"  Testing MOZA Official (Shopify JSON API)")
    print(f"{'='*60}")

    scraper = MozaOfficialScraper(TEST_PRODUCTS, delay=0.5, retries=1)
    products = scraper._fetch_from_json_api()

    moza_products = [p for p in products if 'moza' in p.get('title', '').lower() or p.get('title', '')]
    with_price = [p for p in products if p.get('price') is not None]

    print(f"  Total products from JSON API: {len(products)}")
    print(f"  Products with price: {len(with_price)}")

    for p in products[:10]:
        title = p.get('title', '')[:60]
        price = p.get('price', 'N/A')
        url = p.get('url', '')[:60]
        print(f"    - {title} | ${price} | {url}")

    if products:
        print(f"\n  --- Product Matching Results ---")
        for prod in TEST_PRODUCTS:
            matched = match_product(prod, products, min_score=10)
            if matched:
                print(f"    MATCH: {prod['code']} ({prod['name'][:30]}) -> {matched.get('title', '')[:40]} @ ${matched.get('price', 'N/A')}")
            else:
                print(f"    MISS:  {prod['code']} ({prod['name'][:30]})")


if __name__ == '__main__':
    print("=" * 60)
    print("  MOZA RACING Scraper Test Suite")
    print("=" * 60)

    # 测试各渠道
    test_channel(AmazonScraper, "moza+racing", "Amazon US")
    test_channel(BestBuyScraper, "MOZA+RACING", "Best Buy")
    test_channel(NeweggScraper, "moza+racing", "Newegg")
    test_channel(WalmartScraper, "moza+racing", "Walmart")
    test_channel(BHPhotoScraper, "moza+racing", "B&H Photo")
    test_channel(AdoramaScraper, "moza+racing", "Adorama")

    # MOZA 官网特殊测试
    test_moza_official()

    print("\n" + "=" * 60)
    print("  Test Complete!")
    print("=" * 60)
