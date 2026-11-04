#!/usr/bin/env python3
"""Debug test for MOZA Official and Newegg scrapers."""
import sys
sys.path.insert(0, '.')
from scrapers.base import fetch_page
import re, json

# === MOZA Official: Shopify JSON API ===
print('=== MOZA Official: Shopify JSON API ===')
json_html = fetch_page('https://mozaracing.com/products.json?limit=100', retries=2, delay=1.5, timeout=20)
if json_html:
    try:
        data = json.loads(json_html)
        products = data.get('products', [])
        print(f'  Products from JSON API: {len(products)}')
        for p in products[:15]:
            variants = p.get('variants', [])
            price = variants[0].get('price', '') if variants else ''
            handle = p.get('handle', '')
            title = p.get('title', '')
            print(f'  {title} -> ${price} | handle: {handle}')
    except json.JSONDecodeError as e:
        print(f'  JSON parse error: {e}')
        print(f'  First 500 chars: {json_html[:500]}')
else:
    print('  Failed to fetch JSON API')

# === MOZA Official: collections/all price format ===
print()
print('=== MOZA Official: collections/all price format ===')
html2 = fetch_page('https://mozaracing.com/collections/all', retries=1, delay=1.0, timeout=20)
if html2:
    price_patterns = [
        (r'\$\d[\d,]*\.?\d{2}', 'dollar sign'),
        (r'data-price="([^"]+)"', 'data-price attr'),
        (r'class="price[^"]*"[^>]*>([^<]+)<', 'price class'),
        (r'class="money"[^>]*>([^<]+)<', 'money class'),
        (r'"price":"?(\d+\.?\d*)', 'JSON price'),
    ]
    for pat, desc in price_patterns:
        matches = re.findall(pat, html2)
        if matches:
            print(f'  {desc}: {len(matches)} matches')
            for m in matches[:5]:
                print(f'    {m}')

# === Newegg: use BeautifulSoup to parse item-cell ===
print()
print('=== Newegg: BeautifulSoup parsing ===')
from bs4 import BeautifulSoup

html3 = fetch_page('https://www.newegg.com/p/pl?d=moza+racing', retries=1, delay=1.0, timeout=20)
if html3:
    soup = BeautifulSoup(html3, 'html.parser')
    
    # Find item-cell elements
    cells = soup.find_all(class_='item-cell')
    print(f'  item-cell elements: {len(cells)}')
    
    # Also try item-container
    containers = soup.find_all(class_='item-container')
    print(f'  item-container elements: {len(containers)}')
    
    for cell in containers[:5]:
        # Get title
        title_elem = cell.find(class_='item-title')
        title = title_elem.get_text(strip=True) if title_elem else 'N/A'
        
        # Get link
        link = title_elem.get('href', '') if title_elem else ''
        
        # Get price
        price_elem = cell.find(class_='price-current')
        if price_elem:
            price_text = price_elem.get_text(strip=True)
        else:
            price_text = 'N/A'
        
        print(f'  Title: {title[:80]}')
        print(f'  Link: {link}')
        print(f'  Price: {price_text}')
        print()
else:
    print('  Failed to fetch')

# === B&H: try with different approach ===
print('=== B&H: Connection test ===')
import requests
headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
    'Accept-Encoding': 'gzip, deflate',
}
try:
    resp = requests.get('https://www.bhphotovideo.com/c/search?q=moza&sto=1', 
                        headers=headers, timeout=15, allow_redirects=True)
    print(f'  Status: {resp.status_code}')
    print(f'  Size: {len(resp.text)} bytes')
except Exception as e:
    print(f'  Error: {e}')

# === Adorama: try with different approach ===
print()
print('=== Adorama: Connection test ===')
try:
    resp2 = requests.get('https://www.adorama.com/l/?searchinfo=moza+racing',
                         headers=headers, timeout=15, allow_redirects=True)
    print(f'  Status: {resp2.status_code}')
    print(f'  Size: {len(resp2.text)} bytes')
except Exception as e:
    print(f'  Error: {e}')
