"""
scrapers/mozaofficial.py — MOZA 官方网站爬虫 (mozaracing.com)

改进点：
1. 多策略解析：Shopify JSON → CSS 选择器 → 正则回退
2. 智能产品匹配（共享 match_product 方法）
3. 支持 collections/all 和 collections/{category} 页面
4. Shopify 产品 JSON API 回退
5. 官方店价格即 MSRP，状态应始终为 Normal
"""
import re
import json
import logging
from bs4 import BeautifulSoup
from .base import BaseScraper, fetch_page, match_product, extract_price_from_text, distinct_offers

logger = logging.getLogger(__name__)

# Reviewed 2026-12-28 against the public US catalog. A mapped title must
# still match exactly; a changed handle/title or variant is not accepted.
# No cross-generation aliases or inferred replacements for unavailable SKUs.
OFFICIAL_ALIASES = {
    # Exact distinctive new model from the public US product catalog.
    "RS114": ("MOZA Mustang GTD Sim-Racing Steering Wheel", "ford-gtd-wheel", "MOZA Ford Mustang GTD Wheel"),
    # P5: model codes independently corroborated by retailer manufacturer
    # model fields; only the exact US Shopify handle and title are accepted.
    "RS053": ("MOZA R3 Racing Wheel and Pedals", "r3-racing-bundle-xbox", "MOZA R3 Racing Wheel and Pedals for Xbox & PC"),
    "RS071": ("MOZA Truck Driving Simulator", "trucking-bundle", "MOZA Trucking Bundle"),
    "RS032": ("MOZA ES Formula Wheel Mod", "esx-formula-mod", "Formula Wheel Mod for ES, ES Lite & ESX"),
    "RS073": ("MOZA Long Throttle Plate", "crp2-full-length-plate", "CRP2 Full Length Throttle Replacement Plate"),
    "AS008": ("MOZA MTP Throttle Panel", "mtp-throttle", "MOZA MTP Throttle"),
    "AS014": ("MOZA MTQ Throttle Panel", "mtq-throttle", "MOZA MTQ Throttle Quadrant"),
    "AS009": ("MOZA MTLP Take-off Landing Panel", "mtlp-panel", "MOZA MTLP Panel"),
    "RS091": ("MOZA R25 Ultra True Torque DD Wheel Base", "r25-ultra", "MOZA R25 Ultra True Torque Direct Drive Wheel Base"),
    "RS056": ("MOZA GS V2P Formula Wheel", "gs-v2p-gt-wheel", "MOZA GS V2P GT Wheel"),
    "RS068": ("MOZA FSR V2 Formula Wheel", "fsr2-formula-wheel", "MOZA FSR2 Formula Wheel"),
    "RS064": ("MOZA Vision GS Steering Wheel", "vision-gs-wheel", "MOZA Vision GS Wheel"),
    "RS060": ("MOZA TSW Steering Wheel", "tsw-truck-wheel", "MOZA TSW Truck Wheel"),
    "RS096": ("MOZA Lamborghini REVUELTO Simracing Steering Wheel", "revuelto-sim-wheel", "Revuelto Sim-Racing Steering Wheel"),
    "RS070": ("MOZA Lamborghini Essenza SCV12 Sim-Racing Steering Wheel", "lamborghini-essenza-scv12-wheel", "Essenza SCV12 Sim-Racing Steering Wheel"),
    "RS066": ("MOZA CRP2 Pedals", "crp2-pedals", "MOZA CRP2 Load Cell Pedals (Throttle+Brake)"),
    "RS082": ("MOZA mBooster Pedal Set", "mbooster-pedal-set", "MOZA mBooster Active Pedal Set (with CRP2 Throttle)"),
}



class MozaOfficialScraper(BaseScraper):
    channel_name = "MOZA Official"
    channel_url = "https://us.mozaracing.com"

    # Shopify collections 页面
    COLLECTIONS_URL = "https://us.mozaracing.com/collections/all"
    # Shopify JSON API（获取产品列表 JSON）
    PRODUCTS_JSON_URL = "https://us.mozaracing.com/products.json"
    # 分页参数
    PRODUCTS_JSON_PAGED = "https://us.mozaracing.com/products.json?page={page}&limit=250"

    def scrape(self) -> list[dict]:
        """多策略获取全量产品列表，然后智能匹配"""
        all_products = []

        # 策略 1: Shopify JSON API（最可靠）
        all_products.extend(self._fetch_from_json_api())

        # The US structured catalog exposes variant identities and current
        # prices. On failure, return Missing instead of parsing ambiguous cards.

        # 去重
        unique = distinct_offers(all_products)

        logger.info(f"[MOZA Official] Total products found: {len(unique)}")

        fallback_url = self.COLLECTIONS_URL
        if not unique:
            logger.warning("[MOZA Official] No products found")
            return [self._make_result(p['code'], p['name'], p['msrp'], None, fallback_url)
                    for p in self.products if p.get('status') == 'Active']

        # Supply only explicitly reviewed aliases for the exact current
        # local catalog name, stock-keeping handle and source variant title.
        local = {p["code"]: p["name"] for p in self.products}
        reverse = {(handle, title.casefold()): code for code, (name, handle, title) in OFFICIAL_ALIASES.items()
                   if local.get(code) == name}
        for item in unique:
            alias = reverse.get((item.get("handle"), item["title"].casefold()))
            if alias:
                item["verified_catalog_code"] = alias
        return self._match_all_products(unique, fallback_url)

    def _fetch_from_json_api(self) -> list[dict]:
        """从 Shopify products.json API 获取产品列表"""
        from .base import get_headers
        import requests
        products = []
        with requests.Session() as session:
            try:
                landing = session.get(self.COLLECTIONS_URL, headers=get_headers(), timeout=20)
                landing.raise_for_status()
                if not landing.url.startswith("https://us.mozaracing.com/"):
                    return []
                currency = re.search(r"Shopify\.currency\s*=\s*(\{[^}]+\})", landing.text)
                if not currency or json.loads(currency.group(1)).get("active") != "USD":
                    logger.warning("[MOZA Official] USD currency not verified")
                    return []
            except (requests.RequestException, ValueError) as exc:
                logger.warning("[MOZA Official] Cannot verify USD storefront: %s", exc)
                return []
            for page in range(1, 11):
                try:
                    resp = session.get(self.PRODUCTS_JSON_PAGED.format(page=page),
                                       headers=get_headers(), timeout=20)
                    resp.raise_for_status()
                    if not resp.url.startswith("https://us.mozaracing.com/"):
                        return []
                    batch = resp.json().get("products", [])
                    if not isinstance(batch, list):
                        return []
                    for prod in batch:
                        products.extend(self._parse_shopify_json_variants(prod))
                    logger.info("[MOZA Official] JSON page %s: %s products", page, len(batch))
                    if len(batch) < 250:
                        break
                except (requests.RequestException, ValueError) as exc:
                    logger.warning("[MOZA Official] Catalog incomplete: %s", exc)
                    return []
        return products

    def _parse_shopify_json_variants(self, prod: dict) -> list[dict]:
        """Keep each available variant separate; never substitute compare-at price."""
        title = prod.get("title", "")
        handle = prod.get("handle", "")
        if not title or not handle:
            return []
        variants = prod.get("variants") or []
        if not isinstance(variants, list):
            return []
        results = []
        for v in variants:
            if not isinstance(v, dict) or v.get("available") is not True:
                continue
            price = extract_price_from_text(str(v.get("price") or ""))
            if price is None:
                continue
            variant_title = str(v.get("title") or "").strip()
            full_title = title if variant_title.casefold() in {"", "default title"} else f"{title} {variant_title}"
            # Multiple variants require a stable distinct source identifier.
            variant_id = v.get("id")
            if len(variants) > 1 and not isinstance(variant_id, int):
                continue
            url = f"https://us.mozaracing.com/products/{handle}"
            if len(variants) > 1:
                url += f"?variant={variant_id}"
            results.append({"title": full_title, "price": price, "url": url,
                            "sku": v.get("sku"), "handle": handle, "source_official": True})
        return results

    def _parse_collections_page(self, html: str) -> list[dict]:
        """从 collections/all 页面 HTML 解析产品"""
        products = []
        soup = BeautifulSoup(html, 'html.parser')

        # Shopify 多版本选择器
        item_selectors = [
            'div.grid__item',
            'div.product-card',
            'div[class*="product-item"]',
            'li.grid__item',
            'div[class*="card"]',
            'article[class*="product"]',
            'div.product-block',
        ]

        items = []
        for sel in item_selectors:
            items = soup.select(sel)
            if items:
                logger.debug(f"[MOZA Official] Found {len(items)} items with: {sel}")
                break

        # 备用：找所有产品链接
        if not items:
            links = soup.select('a[href*="/products/"]')
            for link in links:
                parent = link.find_parent('div') or link.find_parent('li')
                if parent and parent not in items:
                    items.append(parent)

        for item in items:
            product = self._parse_html_item(item)
            if product:
                products.append(product)

        # 如果还是没有，用正则提取
        if not products:
            products.extend(self._extract_with_regex(html))

        return products

    def _parse_html_item(self, item) -> dict | None:
        """解析单个 HTML 产品元素"""
        title = ''
        url = ''

        # 标题和链接
        link_selectors = [
            'a[href*="/products/"]',
            '.product-title a',
            '.card-title a',
            '.product-name a',
            'a.product-card__title',
            '.product-item__title',
        ]
        for sel in link_selectors:
            el = item.select_one(sel)
            if el:
                title = el.get_text(strip=True)
                href = el.get('href', '')
                if href:
                    url = ('https://mozaracing.com' + href) if href.startswith('/') else href
                break

        if not title:
            title_el = item.select_one('.product-title, .card-title, .product-name, .product-item__title')
            if title_el:
                title = title_el.get_text(strip=True)
            if not title:
                title_el = item.select_one('h2, h3, h4')
                if title_el:
                    title = title_el.get_text(strip=True)

        if not title:
            return None

        # 价格
        price = None
        price_selectors = [
            'span.price-item',
            'span.money',
            'span[class*="price"]',
            'div.price',
            'span.price',
            '.product-price',
            '.product-card__price',
        ]
        for sel in price_selectors:
            el = item.select_one(sel)
            if el:
                text = el.get_text(strip=True)
                price = extract_price_from_text(text)
                if price:
                    break

        # 正则回退
        if price is None:
            text = item.get_text()
            price = extract_price_from_text(text)

        return {
            'title': title,
            'price': price,
            'url': url,
        }

    def _extract_with_regex(self, html: str) -> list[dict]:
        """正则回退：从 HTML 中提取产品链接和价格"""
        products = []

        # Shopify 产品链接格式: /products/{handle}
        pattern = re.compile(
            r'href="(/products/[^"?]+)"[^>]*>\s*(?:<[^>]+>)*\s*([^<]+)',
            re.IGNORECASE
        )
        seen_handles = set()
        for match in pattern.finditer(html):
            href = match.group(1)
            if href in seen_handles:
                continue
            seen_handles.add(href)

            title = match.group(2).strip()
            url = 'https://mozaracing.com' + href

            if title and len(title) > 3:
                # 在 URL 附近搜索价格
                idx = html.find(href)
                nearby = html[idx:idx + 3000] if idx >= 0 else ''
                price = extract_price_from_text(nearby) if nearby else None

                products.append({
                    'title': title,
                    'price': price,
                    'url': url,
                })

        return products
