"""Read retailer-published Schema.org Product/Offer data conservatively.

Only explicit USD prices tied to a product listing are eligible. A malformed
product, an unrelated currency, or an aggregate range must not erase other
valid products or be mistaken for a current price.
"""
import json
import math
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit


class _JsonLdScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.buffer = []
        self.documents = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.active = (
                (dict(attrs).get("type") or "").split(";")[0].strip().lower()
                == "application/ld+json"
            )
            self.buffer = []

    def handle_data(self, data):
        if self.active:
            self.buffer.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.active:
            try:
                self.documents.append(json.loads("".join(self.buffer)))
            except (ValueError, RecursionError):
                pass
            self.active = False
            self.buffer = []


def _types(node):
    types = node.get("@type", [])
    if isinstance(types, str):
        types = [types]
    return {t.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
            for t in types if isinstance(t, str)} if isinstance(types, list) else set()


def _nodes(value):
    """Iteratively walk only schema containers, never arbitrary price objects."""
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(reversed(node))
        elif isinstance(node, dict):
            yield node
            for key in ("@graph", "mainEntity", "itemListElement", "item", "offers"):
                if key in node:
                    pending.append(node[key])


def _listing_url(value, origin, path_pattern):
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        url = urljoin(origin, value)
        target, retailer = urlsplit(url), urlsplit(origin)
        if (target.scheme != "https" or target.username or target.password
                or target.port not in (None, 443)
                or (target.hostname or "").removeprefix("www.")
                != (retailer.hostname or "").removeprefix("www.")
                or not re.fullmatch(path_pattern, target.path, re.I)):
            return ""
        return url
    except ValueError:
        return ""


def _usd_price(offer):
    currency = offer.get("priceCurrency")
    if not isinstance(currency, str) or currency.strip().upper() != "USD":
        return None
    if "AggregateOffer" in _types(offer) or any(k in offer for k in ("lowPrice", "highPrice")):
        return None
    # Do not collect preorders, used/refurbished or out-of-stock offers as
    # currently purchasable new retail prices when the source states otherwise.
    availability = offer.get("availability")
    if availability is not None and (
        not isinstance(availability, str)
        or availability.rsplit("/", 1)[-1].rsplit(":", 1)[-1] not in ("InStock", "LimitedAvailability", "OnlineOnly")
    ):
        return None
    condition = offer.get("itemCondition")
    if condition is not None and (
        not isinstance(condition, str) or condition.rsplit("/", 1)[-1].rsplit(":", 1)[-1] != "NewCondition"
    ):
        return None
    value = offer.get("price")
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    if not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?", str(value).strip()):
        return None
    try:
        price = float(str(value).replace(",", ""))
    except (ValueError, OverflowError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def extract_structured_offers(html, origin, path_pattern):
    parser = _JsonLdScripts()
    try:
        parser.feed(html)
        parser.close()
    except (ValueError, AssertionError):
        pass
    nodes = list(_nodes(parser.documents))
    # Support JSON-LD graph references, but never follow remote references.
    by_id = {n["@id"]: n for n in nodes if isinstance(n.get("@id"), str) and len(n) > 1}
    def resolve(node):
        if isinstance(node, dict) and set(node) == {"@id"} and isinstance(node["@id"], str):
            return by_id.get(node["@id"], node)
        return node

    rows = []
    for product in nodes:
        if "Product" not in _types(product):
            continue
        title = product.get("name")
        if not isinstance(title, str) or not title.strip():
            continue
        offers = product.get("offers", [])
        if isinstance(offers, dict):
            offers = [offers]
        if not isinstance(offers, list):
            continue
        for candidate in offers:
            offer = resolve(candidate)
            if not isinstance(offer, dict) or (_types(offer) and "Offer" not in _types(offer)):
                continue
            price = _usd_price(offer)
            if price is None:
                continue
            url = _listing_url(offer.get("url") or product.get("url"), origin, path_pattern)
            if not url:
                continue
            sku = product.get("sku")
            rows.append({"title": title.strip(), "price": price, "url": url,
                         "sku": str(sku) if isinstance(sku, (str, int)) and not isinstance(sku, bool) else ""})
    return rows
