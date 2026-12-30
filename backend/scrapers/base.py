"""
scrapers/base.py — 爬虫基类，封装重试、延时、请求头轮换、产品匹配等共享逻辑
"""
import re
import time
import random
import logging
import math
from collections import defaultdict, Counter
from contextlib import contextmanager
from contextvars import ContextVar
from html.parser import HTMLParser
from urllib.parse import urlsplit, parse_qsl, urlencode
import requests
from abc import ABC, abstractmethod

logger = logging.getLogger(__name__)

# A failed retailer should not delay every remaining search page. The cooldown
# is keyed by hostname; a healthy source remains available.
_HOST_COOLDOWN = {}
_COOLDOWN_SECONDS = 300

# Per-channel collection evidence: no database schema change or global task
# statistics. Concurrent tasks cannot mix one another's request outcomes.
_FETCH_EVIDENCE = ContextVar("fetch_evidence", default=None)

@contextmanager
def capture_fetch_evidence():
    evidence = Counter()
    token = _FETCH_EVIDENCE.set(evidence)
    try:
        yield evidence
    finally:
        _FETCH_EVIDENCE.reset(token)

def _record_fetch(outcome):
    evidence = _FETCH_EVIDENCE.get()
    if evidence is not None:
        evidence[outcome] += 1

def describe_fetch_evidence(evidence):
    labels = {
        "page_ok": "HTML pages received",
        "timeout": "request timeouts",
        "connection_error": "connection failures",
        "challenge": "verification challenge",
        "cooldown": "cooldown skips",
        "unexpected_error": "unexpected request errors",
    }
    return "; ".join(f"{labels.get(k, k.replace('_', ' '))}: {v}"
                     for k, v in sorted(evidence.items()) if v)

class _PageTitle(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inside = False
        self.title = []

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.inside = True

    def handle_endtag(self, tag):
        if tag == "title":
            self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.title.append(data)

def is_verification_page(html):
    """Identify explicit interstitial titles, not incidental CAPTCHA scripts."""
    parser = _PageTitle()
    try:
        parser.feed(html[:65536])
    except (ValueError, AssertionError):
        return False
    title = " ".join(parser.title).casefold()
    return any(marker in title for marker in (
        "robot or human", "access denied", "just a moment",
        "verify you are human", "captcha", "security check",
        "request blocked", "bot detection",
    ))


def _cooldown(host, reason):
    _HOST_COOLDOWN[host] = time.monotonic() + _COOLDOWN_SECONDS
    logger.warning("[Fetch] Cooling down %s for %ss: %s", host, _COOLDOWN_SECONDS, reason)

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4_1) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4.1 Safari/605.1.15",
]

ACCEPT_LANGUAGES = [
    "en-US,en;q=0.9",
    "en-US,en;q=0.8",
    "en;q=0.9,en-US;q=0.8",
]


def get_headers():
    return {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": random.choice(ACCEPT_LANGUAGES),
        "Accept-Encoding": "gzip, deflate",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "Cache-Control": "max-age=0",
    }


def fetch_page(url: str, retries: int = 3, delay: float = 2.0, timeout: int = 20) -> str | None:
    """Bound page retries and stop hitting a temporarily unavailable host."""
    host = urlsplit(url).hostname or ""
    if _HOST_COOLDOWN.get(host, 0) > time.monotonic():
        logger.info("[Fetch] Skipping %s during cooldown", host)
        _record_fetch("cooldown")
        return None
    _HOST_COOLDOWN.pop(host, None)
    transient_failure = False
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(
                url,
                headers=get_headers(),
                timeout=timeout,
                allow_redirects=True,
            )
            resp.raise_for_status()
            if is_verification_page(resp.text):
                _record_fetch("challenge")
                _cooldown(host, "verification challenge")
                return None
            _record_fetch("page_ok")
            jitter = random.uniform(0.5, 1.5)
            time.sleep(delay * jitter)
            return resp.text
        except requests.exceptions.HTTPError as e:
            status = e.response.status_code if e.response is not None else 0
            logger.warning(f"[Fetch] HTTP {status} on {url} (attempt {attempt}/{retries})")
            _record_fetch(f"HTTP_{status}")
            if status in (401, 403, 429):
                _cooldown(host, f"HTTP {status}")
                return None
            if status not in (500, 502, 503, 504):
                break
            transient_failure = True
            if attempt < retries:
                time.sleep(delay * attempt * 3)
        except requests.exceptions.Timeout:
            _record_fetch("timeout")
            logger.warning(f"[Fetch] Timeout on {url} (attempt {attempt}/{retries})")
            transient_failure = True
            if attempt < retries:
                time.sleep(delay)
        except requests.exceptions.ConnectionError:
            _record_fetch("connection_error")
            logger.warning(f"[Fetch] ConnectionError on {url} (attempt {attempt}/{retries})")
            transient_failure = True
            if attempt < retries:
                time.sleep(delay * attempt)
        except Exception as e:
            _record_fetch("unexpected_error")
            logger.error(f"[Fetch] Unexpected error on {url}: {e}")
            break
    if transient_failure:
        _cooldown(host, "page retry budget exhausted")
    return None


# ═══════════════════════════════════════════════════════════════
# 共享：MOZA 产品型号词模式 & 关键词提取
# ═══════════════════════════════════════════════════════════════

# MOZA 产品型号词模式（含不带数字的型号如 KS, ES, FSR, CS）
MODEL_PATTERN = re.compile(
    r'\b[Rr]\d+\b'                          # R系列: R3, R5, R9, R12, R16, R21, R25
    r'|\b[A-Z]{2,4}\d+\b'                   # 字母+数字: CRP2, SRP2, AB9, AY210, AB6
    r'|\b[A-Z]{2}-[A-Z]\d*\b'               # 连字符型号: SR-P
    r'|\b[A-Z]{2}-[A-Z]\b'                  # 连字符无数字: SR-P
    r'|\b(?:KS|ES|FSR|CS|mBooster|MTLP|AMPCD|CM2|HGP|HBP|SGP|TSW|MRP|MFY|MHG|MTP|MTQ|ESX|AB6|AB9|AY90|AY210|MH16|MA3X|Z-Axis)\b'
    , re.IGNORECASE
)

# 系列关键词（辅助匹配，权重较低）
SERIES_PATTERN = re.compile(
    r'\b(Flight|Racing|Sim|Bundle|Pedal|Wheel|Base|Grip|Throttle|Rudder|Dashboard|Shifter|Clutch|Truck|Formula|Yoke|Panel|Stalks|Adapter|Clamp|Plate|Mod|Kit|Damper|Hub|Stick|Sidestick|Handbrake|Switch|Knob|Performance|Inversion|Extension|Quick Release|Table|Multi-?function)\b'
    , re.IGNORECASE
)


def extract_keywords(name: str) -> list[str]:
    """从产品名中提取关键型号词，如 R5, CRP2, SRP2, R3, R9, KS, ES 等"""
    keywords = MODEL_PATTERN.findall(name)
    series = SERIES_PATTERN.findall(name)
    keywords.extend(series)
    return keywords


def _keyword_in_text(kw: str, text: str) -> bool:
    """检查关键词是否作为独立词出现在文本中（词边界匹配）"""
    # 对短关键词（2-3字母如 ES, KS, CS）使用严格的词边界
    if len(kw) <= 3:
        pattern = r'\b' + re.escape(kw) + r'\b'
        return bool(re.search(pattern, text, re.IGNORECASE))
    # 长关键词可以直接做子串匹配
    return kw.lower() in text


# Product identity is stricter than search relevance. Generic terms such as
# "wheel", "pedal" or "MOZA" cannot identify a SKU.
_ID_RE = re.compile(
    r"\b(?:r\d+s?|[a-z]{2,4}\d+[a-z]?|gs|rs|ks|es|esx|cs|fsr|"
    r"mhg|mfy|mtp|mtq|mtlp|mrp|tqa|tqb|mbooster|hbp|hgp|sgp|tsw|zaxis|srp)\b"
)
_EDITION_RE = re.compile(r"\b(?:pro|ultra|lite|mini|vision|v\d+[a-z]?|gen\d+)\b")
_CODE_RE = re.compile(r"\b(as|rs)0*(\d+)\b")
_NOT_NEW = re.compile(r"\b(?:refurbished|renewed|used|pre[- ]owned|open[- ]box|second[- ]hand)\b", re.I)
_IGNORE = {"moza", "racing", "simracing", "sim", "gaming", "game", "pc", "controller",
           "for", "with", "and", "the", "a", "of", "by", "simulator", "simulation", "retail",
           "black", "new", "default", "title", "direct", "drive", "true", "force", "feedback", "ffb"}
_COMPONENT = {"clutch", "clamp", "adapter", "plate", "extension", "damper", "module",
              "throttle", "rudder", "wheelbase", "knob", "mount", "mod", "rim", "kit",
              "set", "bundle", "paddle", "shifter", "handbrake", "stalk"}
_PLURALS = {"pedals": "pedal", "wheels": "wheel", "knobs": "knob", "stalks": "stalk",
            "paddles": "paddle", "plates": "plate", "bases": "base", "sticks": "stick"}


def _identity_text(value):
    text = str(value or "").casefold()
    text = re.sub(r"\bsr[- ]?p\s*2\b", "srp2", text)
    text = re.sub(r"\bsr[- ]?p\b", "srp", text)
    text = re.sub(r"\bz[- ]axis\b", "zaxis", text)
    text = re.sub(r"\bflight[ -]?stick\b", "flightstick", text)
    text = re.sub(r"\bside[ -]?stick\b", "sidestick", text)
    text = re.sub(r"\bwheel[ -]?base\b", "wheelbase", text)
    text = re.sub(r"\bsim[ -]?racing\b", "simracing", text)
    text = re.sub(r"\bmulti[ -]?function\b", "multifunction", text)
    text = re.sub(r"\b([rv])\s+(\d+[a-z]?)\b", r"\1\2", text)
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _significant(text):
    return {_PLURALS.get(t, t) for t in _CODE_RE.sub("", text).split() if t not in _IGNORE}


def _code(value):
    match = _CODE_RE.fullmatch(str(value or "").casefold().strip())
    return (match.group(1), int(match.group(2))) if match else None


def canonical_listing_url(url):
    """Ignore tracking queries while keeping product/variant identifiers."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return ""
        key_names = {"variant", "sku", "skuid", "id", "pid", "asin", "productid", "item", "itemid"}
        query = urlencode(sorted((k.lower(), v) for k, v in parse_qsl(parsed.query)
                                 if k.lower() in key_names))
        return parsed.netloc.lower().removeprefix("www.") + parsed.path.rstrip("/") + ("?" + query if query else "")
    except (TypeError, ValueError):
        return ""


def distinct_offers(rows):
    """Remove only identical observations; a later valid price or conflicting
    price for the same listing must reach the identity resolver."""
    unique, seen = [], set()
    for row in rows:
        url = canonical_listing_url(row.get("url", ""))
        if not url:
            continue
        key = (url, str(row.get("title", "")), str(row.get("sku", "")),
               str(row.get("price")), str(row.get("verified_catalog_code", "")))
        if key not in seen:
            seen.add(key)
            unique.append(row)
    return unique


def _match_score(product, result):
    name = product.get("name", "")
    title = str(result.get("title") or "")
    if not title or _NOT_NEW.search(title):
        return None
    if not result.get("source_official") and not re.search(r"\bmoza\b", title, re.I):
        return None
    # The official scraper can attach a curated handle+title mapping after
    # checking the unchanged local SKU. Such a record is exclusive to that SKU.
    verified_code = result.get("verified_catalog_code") if (
        result.get("source_official") or result.get("source_verified_listing")
    ) else None
    if verified_code:
        return 280 if verified_code == product.get("code") else None
    # Explicit retail SKU is stronger than fuzzy text, but a different SKU
    # is a categorical mismatch even if the commercial model is identical.
    expected_code = _code(product.get("code"))
    explicit_codes = {(prefix, int(digits)) for prefix, digits in _CODE_RE.findall(title.casefold())}
    declared_code = _code(result.get("sku"))
    if declared_code:
        explicit_codes.add(declared_code)
    if expected_code and explicit_codes and explicit_codes != {expected_code}:
        return None
    code_bonus = 80 if expected_code and explicit_codes == {expected_code} else 0

    expected, actual = _identity_text(name), _identity_text(title)
    a, b = _significant(expected), _significant(actual)
    if not a or not b:
        return None
    # Product editions must match exactly: e.g. KS is not KS Pro,
    # SR-P 2 is not SR-P Lite, and R5 is not the newer R5 Pro.
    if set(_EDITION_RE.findall(expected)) != set(_EDITION_RE.findall(actual)):
        return None
    if "r3" in a and (("pc" in expected.split()) != ("pc" in actual.split())):
        return None
    for platform in ("xbox", "playstation"):
        if (platform in a) != (platform in b):
            return None
    # Distinctive terms are required; generic category overlap is not enough.
    if not a.issubset(b):
        return None
    expected_models = set(_ID_RE.findall(_CODE_RE.sub("", expected)))
    actual_models = set(_ID_RE.findall(_CODE_RE.sub("", actual)))
    is_bundle = product.get("catalog") == "Bundle" or bool(a & {"set", "bundle", "kit"})
    if expected_models and not expected_models.issubset(actual_models):
        return None
    if not is_bundle and actual_models - expected_models:
        return None
    # Reject accessories/upgrades that merely mention the parent model.
    extras = (b & _COMPONENT) - (a & _COMPONENT)
    if extras - ({"bundle"} if is_bundle else set()):
        return None
    if a == b:
        return 120 + code_bonus
    if len(a) < 2 or len(a) / len(b) < 0.5:
        return None
    return 70 + round(35 * len(a) / len(b)) + code_bonus


def _rank_matches(product, search_results):
    candidates = []
    for result in search_results:
        price = result.get("price")
        # The public match_product helper also accepts title-only examples;
        # actual scraper results must carry a finite positive price.
        if "price" in result and (isinstance(price, bool) or not isinstance(price, (int, float))
                                  or not math.isfinite(price) or price <= 0):
            continue
        score = _match_score(product, result)
        if score is not None:
            candidates.append((score, result))
    candidates.sort(key=lambda item: item[0], reverse=True)
    if not candidates:
        return None
    top = candidates[0]
    # A contradictory quote for the same listing cannot be resolved by a
    # slightly better title match. Keep the SKU unavailable until agreement.
    url = canonical_listing_url(top[1].get("url", ""))
    if url and any(canonical_listing_url(other.get("url", "")) == url
                   and other.get("price") != top[1].get("price")
                   for _, other in candidates[1:]):
        return None
    for score, other in candidates[1:]:
        if top[0] - score >= 12:
            break
        # Identical duplicate observations of the same listing are harmless;
        # otherwise, a close match is ambiguous and must remain missing.
        if not canonical_listing_url(top[1].get("url", "")) or (
            canonical_listing_url(top[1].get("url", "")) != canonical_listing_url(other.get("url", ""))
            or top[1].get("price") != other.get("price")
        ):
            return None
    return top


def match_product(product: dict, search_results: list[dict], min_score: int = 15) -> dict | None:
    """Return an unambiguous identity match, not merely a relevant product."""
    match = _rank_matches(product, search_results)
    return match[1] if match and match[0] >= min_score else None


def extract_price_from_text(text: str) -> float | None:
    """Parse an explicit USD price or an isolated numeric price; never guess
    from SKU numbers, other currencies, or arbitrary product descriptions."""
    text = str(text).strip()
    if re.search(r"\b(?:SGD|EUR|CAD|AUD|GBP|CNY|JPY|HKD|NZD)\b|[€£¥]|(?<![A-Za-z])(?:CA|AU|NZ|HK|SG|A|C)\$", text, re.I):
        return None
    amount = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?"
    matches = list(re.finditer(r"(?:US\$|USD\s*\$?|\$)\s*(" + amount + r")(?![\d.,])", text, re.I))
    if len(matches) > 1 or re.search(r"\b(?:from|save|off|installment|monthly|shipping)\b|/\s*(?:mo|month|yr|year)\b|[-–—]\s*\$|\$\s*-", text, re.I):
        return None
    match = matches[0] if matches else None
    if not match:
        match = re.fullmatch("(" + amount + ")", text)
    if not match:
        return None
    price = float(match.group(1).replace(",", ""))
    return price if math.isfinite(price) and price > 0 else None


class BaseScraper(ABC):
    """所有渠道爬虫的基类"""

    channel_name: str = ""
    channel_url: str = ""

    def __init__(self, products: list[dict], delay: float = 2.0, retries: int = 3):
        self.products = products   # [{code, name, catalog, msrp, status}, ...]
        self.delay = delay
        self.retries = retries

    @abstractmethod
    def scrape(self) -> list[dict]:
        """
        执行爬取，返回列表，每条记录：
        {
          channel, product_code, product_name, msrp,
          listing_price, product_url, crawl_time, status
        }
        """
        raise NotImplementedError

    def _make_result(self, code: str, name: str, msrp: float,
                     price: float | None, url: str) -> dict:
        from datetime import datetime, timezone
        crawl_time = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        if price is None:
            diff = None
            diff_pct = None
            status = "Missing"
        else:
            diff = round(price - msrp, 2)
            diff_pct = round((price - msrp) / msrp * 100, 2) if msrp > 0 else 0
            status = self._calc_status(diff_pct)
        return {
            "channel": self.channel_name,
            "product_code": code,
            "product_name": name,
            "msrp": msrp,
            "listing_price": price,
            "price_diff": diff,
            "diff_pct": diff_pct,
            "status": status,
            "product_url": url,
            "crawl_time": crawl_time,
        }

    @staticmethod
    def _calc_status(diff_pct: float) -> str:
        if diff_pct is None:
            return "Missing"
        if abs(diff_pct) <= 1:
            return "Normal"
        if diff_pct < -20:
            return "Critical"
        if diff_pct < 0:
            return "Low"
        if diff_pct > 10:
            return "High"
        return "Normal"

    # 共享方法：批量匹配产品
    def _match_all_products(self, search_results: list[dict],
                            fallback_url: str = "") -> list[dict]:
        """用 match_product 将所有产品匹配到搜索结果，返回结果列表"""
        active = [p for p in self.products if p.get("status") == "Active"]
        matches = [_rank_matches(p, search_results) for p in active]
        listing_groups = defaultdict(list)
        for i, match in enumerate(matches):
            if match:
                listing = canonical_listing_url(match[1].get("url", ""))
                if not listing:
                    matches[i] = None
                else:
                    listing_groups[listing].append(i)
        # Never publish one source listing for two different catalog SKUs.
        # Keep a clearly stronger identity match; otherwise suppress both.
        for indexes in listing_groups.values():
            if len(indexes) > 1:
                ordered = sorted(indexes, key=lambda i: matches[i][0], reverse=True)
                best, second = matches[ordered[0]][0], matches[ordered[1]][0]
                keep = ordered[0] if best - second >= 20 else None
                for i in indexes:
                    if i != keep:
                        matches[i] = None
        results = []
        for product, match in zip(active, matches):
            result = match[1] if match else {}
            observation = self._make_result(
                product["code"], product["name"], product["msrp"],
                result.get("price"), result.get("url") or fallback_url)
            if result:
                observation["source_title"] = result.get("title", "")
                observation["match_score"] = match[0]
            results.append(observation)
        return results
