"""Collect real retail prices and publish snapshots atomically.

No simulated data is written to the production database. Missing observations
are explicitly marked; a total scrape failure leaves the last snapshot intact.
"""
import json
import logging
import math
from contextlib import closing
from datetime import datetime, timezone

from database import get_conn
from scrapers import get_scraper
from scrapers.base import capture_fetch_evidence, describe_fetch_evidence

logger = logging.getLogger(__name__)


def _get_settings() -> dict:
    conn = get_conn()
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    conn.close()
    return {r['key']: r['value'] for r in rows}


def _get_products() -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT code, name, catalog, msrp, status FROM products WHERE status='Active'"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _get_active_channels() -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, name, url, listing_url, type, freq, status FROM channels WHERE status='Active'"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _calc_status(diff_pct: float | None, thresh_low: float, thresh_high: float, thresh_crit: float) -> str:
    if diff_pct is None:
        return "Missing"
    if abs(diff_pct) <= 1.0:
        return "Normal"
    if diff_pct < -thresh_crit:
        return "Critical"
    if diff_pct < -thresh_low:
        return "Low"
    if diff_pct > thresh_high:
        return "High"
    return "Normal"


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _normalize_results(products, channel, results, thresholds):
    """One observation per SKU; invalid/ambiguous prices become Missing."""
    by_code = {}
    conflicts = set()
    for result in results:
        code = result.get("product_code")
        price = result.get("listing_price")
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
            continue
        if code in by_code and by_code[code]["listing_price"] != price:
            conflicts.add(code)
        by_code[code] = result
    observations = []
    for product in products:
        code = product["code"]
        result = by_code.get(code, {}) if code not in conflicts else {}
        price = result.get("listing_price")
        msrp = float(product["msrp"])
        diff = round(price - msrp, 2) if price is not None else None
        pct = round(diff / msrp * 100, 2) if diff is not None and msrp > 0 else None
        observations.append((
            channel["id"], channel["name"], code, product["name"], msrp,
            price, diff, pct, _calc_status(pct, *thresholds),
            result.get("product_url") or "", _utc_now(),
            "real" if price is not None else "unavailable",
        ))
    return observations


def _finish_task(conn, task_id, status, observations, channels, errors):
    real_count = sum(row[11] == "real" for row in observations)
    anomalies = sum(row[8] not in ("Normal", "Missing") for row in observations)
    conn.execute("""UPDATE task_logs SET status=?, end_time=?, products=?, channels=?,
        anomalies=?, errors=?, details=? WHERE id=?""", (
        status, _utc_now(), real_count, channels, anomalies, json.dumps(errors),
        f"[REAL] {real_count}/{len(observations)} observed, {anomalies} anomalies. "
        + ("No new snapshot; previous data retained." if status == "failed" else "Unavailable prices are marked Missing."),
        task_id,
    ))
    return {"success": status != "failed", "products": real_count, "channels": channels,
            "anomalies": anomalies, "errors": errors}


def run_crawl(task_id: int) -> dict:
    """Fetch without holding a write lock, then commit snapshot/history/log together."""
    observations, errors = [], []
    try:
        settings = _get_settings()
        thresholds = (float(settings.get("thresh_low", 5)),
                      float(settings.get("thresh_high", 10)),
                      float(settings.get("thresh_critical", 20)))
        products, channels = _get_products(), _get_active_channels()
        if not products or not channels:
            raise ValueError("No active products or channels")
        for channel_index, channel in enumerate(channels, 1):
            name = channel["name"]
            results = []
            with capture_fetch_evidence() as evidence:
                try:
                    scraper = get_scraper(name, products, delay=float(settings.get("delay", 2)),
                                          retries=int(settings.get("retry", 3)))
                    if scraper is None:
                        raise ValueError("No registered scraper")
                    results = scraper.scrape() or []
                except Exception as exc:
                    logger.warning("Crawl failed for %s: %s", name, exc)
                    errors.append(f"{name}: crawl failed")
            normalized = _normalize_results(products, channel, results, thresholds)
            observations.extend(normalized)
            missing = sum(row[11] == "unavailable" for row in normalized)
            if missing:
                reason = describe_fetch_evidence(evidence)
                if evidence.get("page_ok") and not any(r[11] == "real" for r in normalized):
                    reason += "; no unambiguous matching quote"
                errors.append(f"{name}: {missing}/{len(normalized)} prices unavailable"
                              + (f" ({reason})" if reason else ""))
            # Report progress without replacing the current price snapshot.
            real_so_far = sum(row[11] == "real" for row in observations)
            with closing(get_conn()) as conn, conn:
                conn.execute(
                    "UPDATE task_logs SET products=?, channels=?, errors=?, details=? WHERE id=?",
                    (real_so_far, channel_index, json.dumps(errors),
                     f"Processed {channel_index}/{len(channels)} channels; {real_so_far} verified observations. Snapshot pending.", task_id),
                )
        real_count = sum(row[11] == "real" for row in observations)
        status = "failed" if not real_count else "partial" if errors else "success"
        with closing(get_conn()) as conn, conn:
            if real_count:
                # Catalog changes during a crawl must not resurrect removed SKUs.
                active_codes = {r[0] for r in conn.execute("SELECT code FROM products WHERE status='Active'")}
                active_channels = {r[0] for r in conn.execute("SELECT id FROM channels WHERE status='Active'")}
                observations = [r for r in observations if r[0] in active_channels and r[2] in active_codes]
                if not any(r[11] == "real" for r in observations):
                    return _finish_task(conn, task_id, "failed", observations, len(channels), errors + ["Catalog changed"])
                conn.execute("DELETE FROM price_snapshots")
                fields = ("channel_id,channel,product_code,product_name,msrp,listing_price,"
                          "price_diff,diff_pct,status,product_url,crawl_time,data_source,task_id")
                rows = [(*r, task_id) for r in observations]
                conn.executemany(f"INSERT INTO price_snapshots ({fields}) VALUES ({','.join('?' * 13)})", rows)
                today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                conn.executemany(f"INSERT INTO price_history ({fields},date) VALUES ({','.join('?' * 14)})",
                                 [(*r, today) for r in rows])
            return _finish_task(conn, task_id, status, observations, len(channels), errors)
    except Exception:
        logger.exception("Crawl task %s failed", task_id)
        with closing(get_conn()) as conn, conn:
            return _finish_task(conn, task_id, "failed", [], 0, ["Crawl failed; see server log"])
