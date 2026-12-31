"""Micro Center US public catalog and exact, in-stock product evidence.

Only candidate list cards with explicit current asking price and shipping
availability are followed. A product detail must corroborate the retailer SKU,
listing URL and current USD quote; no search snippet is a real price.
"""
import json
import logging
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from .base import BaseScraper, distinct_offers, fetch_page, match_product, extract_price_from_text
from .structured_offers import extract_structured_offers

logger = logging.getLogger(__name__)
ORIGIN = "https://www.microcenter.com"
SEARCH = ORIGIN + "/search/search_results.aspx?Ntt=MOZA"
PATH = r"/product/\d+/[^/]+/?"


def _listing(value):
    try:
        url = urlsplit(urljoin(ORIGIN, value or ""))
        if (url.scheme == "https" and url.hostname == "www.microcenter.com"
                and not url.username and not url.password and url.port in (None, 443)
                and re.fullmatch(PATH, url.path, re.I)):
            return ORIGIN + url.path.rstrip("/")
    except (TypeError, ValueError):
        pass
    return None


def parse_search_cards(html):
    rows = []
    soup = BeautifulSoup(html or "", "html.parser")
    for card in soup.select("li.product_wrapper"):
        link = card.select_one(".pDescription a[href]")
        stock = card.select_one(".stock")
        price = card.select_one(".price_wrapper [itemprop=price]")
        sku = card.select_one("p.sku")
        if not all((link, stock, price, sku)) or link.get("data-brand", "").casefold() != "moza":
            continue
        text = stock.get_text(" ", strip=True)
        if (not re.search(r"\b(?:usually ships|in stock)\b", text, re.I)
                or re.search(r"out of stock|not be in stock|back.?order|pre.?order|limited availability", text, re.I)):
            continue
        amount = re.fullmatch(r"Our price\s*\$\s*([\d,]+(?:\.\d{2})?)", price.get_text(" ", strip=True), re.I)
        sku_match = re.fullmatch(r"SKU:\s*(\d+)", sku.get_text(" ", strip=True), re.I)
        url = _listing(link.get("href"))
        if not amount or not sku_match or not url:
            continue
        shown = extract_price_from_text(amount[1])
        attribute = extract_price_from_text(link.get("data-price", ""))
        if shown is None or attribute is None or shown != attribute:
            continue
        rows.append({"title": link.get_text(" ", strip=True), "price": shown,
                     "url": url, "sku": sku_match[1]})
    return distinct_offers(rows)


def _code(value):
    m = re.fullmatch(r"(RS|AS|GC|MP)0*(\d+)", str(value or "").strip(), re.I)
    return (m[1].upper(), int(m[2])) if m else None


def verified_detail(html, card):
    """Return one explicitly in-stock new USD offer bound to the exact card."""
    rows = extract_structured_offers(html, ORIGIN, PATH)
    approved = []
    soup = BeautifulSoup(html or "", "html.parser")
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            root = json.loads(script.string or "")
        except (ValueError, TypeError):
            continue
        nodes = root.get("@graph", [root]) if isinstance(root, dict) else root
        if not isinstance(nodes, list):
            continue
        for node in nodes:
            if not isinstance(node, dict) or node.get("@type") != "Product":
                continue
            brand = node.get("brand")
            if not isinstance(brand, dict) or str(brand.get("name", "")).casefold() != "moza":
                continue
            if str(node.get("sku")) != card["sku"]:
                continue
            offer = node.get("offers")
            if not isinstance(offer, dict) or offer.get("priceCurrency") != "USD":
                continue
            if str(offer.get("availability", "")).rsplit("/", 1)[-1] not in {"InStock", "OnlineOnly"}:
                continue
            if str(offer.get("itemCondition", "")).rsplit("/", 1)[-1] != "NewCondition":
                continue
            for row in rows:
                if (row["sku"] == card["sku"] and _listing(row["url"]) == card["url"]
                        and row["title"] == node.get("name") and row["price"] == card["price"]):
                    approved.append({**row, "sku": str(node.get("mpn") or ""), "url": card["url"]})
    rows = distinct_offers(approved)
    return rows[0] if len(rows) == 1 else None


class MicroCenterScraper(BaseScraper):
    channel_name = "MICROCENTER"
    channel_url = ORIGIN
    MAX_PAGES = 3
    MAX_DETAILS = 12

    def scrape(self):
        candidates = []
        for i in range(1, self.MAX_PAGES + 1):
            url = SEARCH + (f"&page={i}" if i > 1 else "")
            html = fetch_page(url, retries=1, delay=self.delay, timeout=20)
            if not html:
                break
            cards = parse_search_cards(html)
            if not cards:
                break
            candidates.extend(cards)
        candidates = distinct_offers(candidates)
        active = [p for p in self.products if p.get("status") == "Active"]
        # Only follow plausible candidates. The normal exact/edition-aware
        # matcher still makes the final decision after detail corroboration.
        selected = [c for c in candidates if any(match_product(p, [c]) for p in active)]
        verified = []
        for card in selected[:self.MAX_DETAILS]:
            html = fetch_page(card["url"], retries=1, delay=self.delay, timeout=20)
            if not html:
                break  # host unavailable/cooldown: never bypass or keep hitting it
            row = verified_detail(html, card)
            if not row:
                continue
            mpn = _code(row.get("sku"))
            # Manufacturer model codes must not be reassigned to a different SKU.
            if mpn:
                compatible = [p for p in active if _code(p["code"]) == mpn and match_product(p, [row])]
                if len(compatible) != 1:
                    continue
                row.update(verified_catalog_code=compatible[0]["code"], source_verified_listing=True)
            verified.append(row)
        logger.info("[Micro Center] %s candidates, %s verified detail offers", len(selected), len(verified))
        return self._match_all_products(verified, SEARCH)
