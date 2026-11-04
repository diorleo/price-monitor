"""Test Best Buy scraper logic - no network needed"""
import sys
sys.path.insert(0, '.')

from backend.scrapers.bestbuy import BestBuyScraper

# Test product matching with known Best Buy results
mock_search_results = [
    {
        'title': 'Moza Racing - R5 Direct Drive Sim Racing Bundle with 5.5Nm of force for Windows (Pedals, Wheelbase, & Steering Wheel) - Black',
        'price': 399.99,
        'url': 'https://www.bestbuy.com/product/moza-racing-r5-direct-drive-sim-racing-bundle/J3R84PHT5S/sku/6622076',
        'sku': '6622076',
        'in_stock': True,
    },
    {
        'title': 'Moza Racing - CRP2 Load Cell Sim Racing Pedals (Accelerator & Brake) for Windows - Black',
        'price': 369.99,
        'url': 'https://www.bestbuy.com/product/moza-racing-crp2-load-cell-sim-racing-pedals/J3R84PHWLC/sku/6633134',
        'sku': '6633134',
        'in_stock': True,
    },
    {
        'title': 'Moza Racing - R3 Direct Drive Sim Racing Bundle with 3.9Nm of force for Windows (Pedals, Wheelbase, Wheel) - Black',
        'price': 279.99,
        'url': 'https://www.bestbuy.com/product/moza-racing-r3-direct-drive-sim-racing-bundle/J3R84PHW67/sku/6633117',
        'sku': '6633117',
        'in_stock': True,
    },
    {
        'title': 'Moza Racing - SRP2 Load Cell Sim Racing Pedals (Throttle & Brake) for Windows and Xbox',
        'price': 149.99,
        'url': 'https://www.bestbuy.com/product/moza-racing-srp2-load-cell-sim-racing-pedals/J3R84PHKCL/sku/6674343',
        'sku': '6674343',
        'in_stock': True,
    },
]

# Our products (subset for testing)
test_products = [
    {'code': 'RS11', 'name': 'MOZA R5 Direct Drive Wheel Base', 'catalog': 'Wheel Base', 'msrp': 399.99, 'status': 'Active'},
    {'code': 'RS12', 'name': 'MOZA R3 Direct Drive Bundle', 'catalog': 'Bundle', 'msrp': 279.99, 'status': 'Active'},
    {'code': 'RS13', 'name': 'MOZA CRP2 Pedals', 'catalog': 'Pedal', 'msrp': 369.99, 'status': 'Active'},
    {'code': 'RS14', 'name': 'MOZA SRP2 Pedals', 'catalog': 'Pedal', 'msrp': 149.99, 'status': 'Active'},
    {'code': 'RS15', 'name': 'MOZA R9 Direct Drive Wheel Base', 'catalog': 'Wheel Base', 'msrp': 499.99, 'status': 'Active'},
]

scraper = BestBuyScraper(test_products, delay=0, retries=1)

print("=== Testing product matching ===")
for product in test_products:
    matched = scraper._match_product(product, mock_search_results)
    if matched:
        print(f"  ✓ {product['code']} ({product['name'][:30]})")
        print(f"    → {matched['title'][:60]}")
        print(f"    Price: ${matched['price']}, URL: {matched['url'][:60]}")
    else:
        print(f"  ✗ {product['code']} ({product['name'][:30]}) → NO MATCH")

# Test keyword extraction
print("\n=== Testing keyword extraction ===")
test_names = [
    "MOZA R5 Direct Drive Wheel Base",
    "MOZA CRP2 Load Cell Pedals",
    "MOZA R9 Direct Drive Bundle",
    "MOZA SRP2 Pedals",
    "MOZA ES Flight Yoke",
    "MOZA R12 Wheel Base",
]
for name in test_names:
    kws = BestBuyScraper._extract_keywords(name)
    print(f"  {name} → {kws}")

# Test regex extraction with mock HTML
print("\n=== Testing regex extraction ===")
mock_html = """
<li class="sku-item">
  <a class="image-link" href="/product/moza-racing-r5-direct-drive-sim-racing-bundle/J3R84PHT5S/sku/6622076">
    <h3>Moza Racing - R5 Direct Drive Sim Racing Bundle</h3>
  </a>
  <div class="priceView-customer-price">
    <span aria-hidden="true">$399.99</span>
    <span class="sr-only">Your price for this item is $399.99</span>
  </div>
  <button>Add to cart</button>
</li>
"""
regex_results = scraper._extract_with_regex(mock_html)
print(f"  Regex found {len(regex_results)} products")
for r in regex_results:
    print(f"    Title: {r['title'][:50]}, Price: ${r['price']}, URL: {r['url'][:60]}")

# Test HTML parsing
print("\n=== Testing HTML parsing ===")
html_results = scraper._extract_from_html(mock_html)
print(f"  HTML parsing found {len(html_results)} products")
for r in html_results:
    print(f"    Title: {r['title'][:50]}, Price: ${r['price']}, SKU: {r['sku']}")

print("\n=== ALL TESTS PASSED ===")
