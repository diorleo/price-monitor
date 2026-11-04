"""Test Best Buy scraper - analyze HTML structure"""
import requests
from bs4 import BeautifulSoup
import re
import json

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

SEARCH_URL = "https://www.bestbuy.com/site/searchpage.jsp?st=MOZA+RACING&intl=nosplash"

print(f"Fetching: {SEARCH_URL}")
resp = requests.get(SEARCH_URL, headers=HEADERS, timeout=30, allow_redirects=True)
print(f"Status: {resp.status_code}")
print(f"Final URL: {resp.url}")
print(f"Content length: {len(resp.text)}")

soup = BeautifulSoup(resp.text, 'html.parser')

# Check for JSON-LD structured data
print("\n=== JSON-LD Structured Data ===")
json_ld_scripts = soup.find_all('script', type='application/ld+json')
for i, script in enumerate(json_ld_scripts):
    try:
        data = json.loads(script.string)
        print(f"\n[Script {i}] Type: {type(data)}")
        if isinstance(data, list):
            for j, item in enumerate(data[:3]):
                print(f"  Item {j}: type={item.get('@type', 'N/A')}, name={item.get('name', 'N/A')[:80]}")
                if 'offers' in item:
                    offers = item['offers']
                    if isinstance(offers, dict):
                        print(f"    Price: {offers.get('price', 'N/A')}, Availability: {offers.get('availability', 'N/A')}")
                    elif isinstance(offers, list):
                        for o in offers[:2]:
                            print(f"    Price: {o.get('price', 'N/A')}, Availability: {o.get('availability', 'N/A')}")
        elif isinstance(data, dict):
            print(f"  Type: {data.get('@type', 'N/A')}, Name: {data.get('name', 'N/A')[:80]}")
            if 'offers' in data:
                offers = data['offers']
                if isinstance(offers, dict):
                    print(f"    Price: {offers.get('price', 'N/A')}, Availability: {offers.get('availability', 'N/A')}")
    except json.JSONDecodeError:
        print(f"  [Script {i}] Parse error, first 200 chars: {script.string[:200]}")

# Check for product list items with various selectors
print("\n=== Product Item Selectors ===")
selectors_to_try = [
    'li.sku-item',
    'li[class*="sku-item"]',
    'div[class*="shop-sku"]',
    'div[class*="list-item"]',
    'li[data-sku-id]',
    'div[data-sku-id]',
    'li[class*="item"]',
    'div[class*="product-item"]',
    'div[class*="search-result"]',
    'article',
    'div[class*="card"]',
]

for sel in selectors_to_try:
    items = soup.select(sel)
    if items:
        print(f"  ✓ {sel}: {len(items)} items found")
        # Show first item's class and structure
        first = items[0]
        print(f"    First item tag: <{first.name} class='{first.get('class', '')}'>")
        # Show text preview
        text = first.get_text(strip=True)[:200]
        print(f"    Text preview: {text}")
    else:
        print(f"  ✗ {sel}: 0 items")

# Try to find price elements
print("\n=== Price Element Selectors ===")
price_selectors = [
    'div.priceView-customer-price span',
    'div[class*="price"] span',
    'span[class*="price"]',
    'div[data-price]',
    'span[aria-hidden]',
    'div[class*="pricing"]',
    'span[class*="sr-only"]',
]

for sel in price_selectors:
    items = soup.select(sel)
    if items:
        print(f"  ✓ {sel}: {len(items)} items")
        for item in items[:3]:
            print(f"    Text: '{item.get_text(strip=True)}', class='{item.get('class', '')}'")

# Try to find product title/link elements
print("\n=== Title/Link Selectors ===")
title_selectors = [
    'a.image-link',
    'a.sku-title',
    'a[class*="title"]',
    'h3 a',
    'h4 a',
    'a[href*="/product/"]',
    'a[href*="/site/"]',
]

for sel in title_selectors:
    items = soup.select(sel)
    if items:
        print(f"  ✓ {sel}: {len(items)} items")
        for item in items[:3]:
            href = item.get('href', '')
            text = item.get_text(strip=True)[:100]
            print(f"    href='{href[:80]}', text='{text}'")

# Check for __NEXT_DATA__ or similar JSON
print("\n=== Next.js / React Data ===")
next_data = soup.find('script', id='__NEXT_DATA__')
if next_data:
    print(f"  Found __NEXT_DATA__ script ({len(next_data.string)} chars)")
    try:
        data = json.loads(next_data.string)
        # Try to find product data in the JSON
        props = data.get('props', {}).get('pageProps', {})
        print(f"  pageProps keys: {list(props.keys())[:10]}")
    except:
        print("  Could not parse JSON")
else:
    print("  No __NEXT_DATA__ found")

# Check for window.__INITIAL_STATE__ or similar
init_state = soup.find(string=re.compile(r'window\.__INITIAL_STATE__|window\.__PRELOADED_STATE__'))
if init_state:
    print(f"  Found initial state script")
else:
    print("  No window.__INITIAL_STATE__ found")

# Print all dollar amounts found in the page
print("\n=== Dollar Amounts in Page ===")
prices = re.findall(r'\$[\d,]+\.?\d*', resp.text)
print(f"  Found {len(prices)} dollar amounts: {prices[:15]}")

# Save a snippet of HTML for analysis
print("\n=== HTML snippet (first product area) ===")
# Try to find the main content area
main = soup.find('main') or soup.find('div', class_='content') or soup.find('div', id='content')
if main:
    print(main.prettify()[:3000])
else:
    # Just print body content
    body = soup.find('body')
    if body:
        print(body.prettify()[:3000])

print("\n=== DONE ===")
