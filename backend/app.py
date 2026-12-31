"""
app.py — MOZA RACING US Price Monitor 后端服务
Flask + APScheduler + SQLite
"""
import json
import math
import re
import sqlite3
import hmac
from contextlib import closing
from urllib.parse import urlsplit
import csv
import io
import logging
import os
import threading
from datetime import datetime, timezone, timedelta
from flask import Flask, jsonify, request, send_file, Response
from flask_cors import CORS
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
import atexit

from database import DB_PATH, init_db, seed_defaults, get_conn
from backup import bootstrap_from_configuration, _reported_rows
from scrapers import scraper_class
from crawl_engine import run_crawl

# ── 日志 ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
)
logger = logging.getLogger(__name__)

# ── Flask ────────────────────────────────────────────────────────────────────
# 用绝对路径定位 webapp 静态文件夹，兼容 gunicorn 从任意工作目录启动
_HERE = os.path.dirname(os.path.abspath(__file__))
_WEBAPP = os.path.join(_HERE, '..', 'webapp')
app = Flask(__name__, static_folder=_WEBAPP, static_url_path='')
# Same-origin by default; explicitly allow additional trusted frontend origins.
_extra_origins = [v.strip() for v in os.environ.get("PRICE_MONITOR_ALLOWED_ORIGINS", "").split(",") if v.strip()]
if _extra_origins:
    CORS(app, origins=_extra_origins)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024


@app.before_request
def protect_mutations():
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origin = request.headers.get("Origin")
    if origin and urlsplit(origin).netloc != request.host and origin not in _extra_origins:
        return jsonify(error="Origin not allowed"), 403
    token = os.environ.get("PRICE_MONITOR_WRITE_TOKEN")
    if token and not hmac.compare_digest(request.headers.get("Authorization", ""), f"Bearer {token}"):
        return jsonify(error="Write token required"), 401


def bounded_arg(name, default, maximum):
    return min(maximum, max(1, request.args.get(name, default, type=int)))


def json_object():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data


def product_values(data):
    code, name = data.get("code"), data.get("name")
    if not isinstance(code, str) or not code.strip() or not isinstance(name, str) or not name.strip():
        raise ValueError("Code and name must not be empty")
    msrp = float(data["msrp"])
    if not math.isfinite(msrp) or msrp <= 0:
        raise ValueError("MSRP must be a positive finite number")
    return code.strip(), name.strip(), data.get("catalog", ""), msrp, data.get("status", "Active")


def csv_safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


# ── 安全头（覆盖 Render 默认 CSP，允许 Chart.js 正常运行）──────────────────
@app.after_request
def _relax_csp(response):
    """移除 Render 强制的严格 CSP，允许 inline-script / eval（Chart.js 需要）"""
    response.headers['Content-Security-Policy'] = (
        "default-src 'self' https:; "
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.jsdelivr.net https:; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https:; "
        "img-src 'self' data: https:; "
        "connect-src 'self' https:; "
        "font-src 'self' https://cdn.jsdelivr.net; "
    )
    return response

# ── APScheduler ──────────────────────────────────────────────────────────────
scheduler = BackgroundScheduler(daemon=True)
if os.environ.get('PRICE_MONITOR_SKIP_SCHEDULER') != '1':
    scheduler.start()
    atexit.register(scheduler.shutdown)

crawl_lock = threading.Lock()


# ── 首页 ─────────────────────────────────────────────────────────────────────
@app.get("/healthz")
def healthz():
    """Readiness check: no write or upstream crawl on health probes."""
    try:
        with closing(get_conn(timeout=1)) as conn:
            conn.execute("SELECT 1 FROM products LIMIT 1").fetchone()
        return jsonify(status="ok", service="price-monitor", commit=os.environ.get("RENDER_GIT_COMMIT", "")[:12])
    except sqlite3.Error:
        return jsonify(status="unavailable", service="price-monitor"), 503


@app.route('/')
def index():
    return app.send_static_file('index.html')


# ═══════════════════════════════════════════════════════════════════════════════
# API: Dashboard
# ═══════════════════════════════════════════════════════════════════════════════
@app.get("/api/operational-status")
def operational_status():
    """Only currently active, real quotes count as verified, not failed attempts."""
    try:
        with closing(get_conn(timeout=2)) as conn:
            conn.execute("BEGIN")
            product_count = conn.execute("SELECT COUNT(*) FROM products WHERE status='Active'").fetchone()[0]
            channel_rows = conn.execute("""SELECT c.id, c.name, COUNT(pairs.product_code) AS attempted,
                    COALESCE(SUM(pairs.verified),0) AS verified, MAX(pairs.checked) AS last_verified
                FROM channels c LEFT JOIN (
                    SELECT ps.channel_id, ps.product_code,
                        MAX(CASE WHEN ps.data_source='real' AND ps.listing_price>0 THEN 1 ELSE 0 END) AS verified,
                        MAX(CASE WHEN ps.data_source='real' AND ps.listing_price>0 THEN ps.crawl_time END) AS checked
                    FROM price_snapshots ps JOIN products p ON p.code=ps.product_code AND p.status='Active'
                    WHERE ps.data_source IN ('real','unavailable')
                    GROUP BY ps.channel_id, ps.product_code
                ) pairs ON pairs.channel_id=c.id
                WHERE c.status='Active' GROUP BY c.id,c.name ORDER BY c.name""").fetchall()
            channel_coverage = [
                dict(channel_id=r["id"], name=r["name"], scraper_supported=scraper_class(r["name"]) is not None,
                     expected=product_count, attempted=r["attempted"], verified=r["verified"],
                     unavailable=r["attempted"]-r["verified"], not_yet_checked=product_count-r["attempted"],
                     last_verified_at=r["last_verified"]) for r in channel_rows]
            expected = product_count * len(channel_rows)
            attempted = sum(r["attempted"] for r in channel_rows)
            verified = sum(r["verified"] for r in channel_rows)
            stamp = max((r["last_verified"] for r in channel_rows if r["last_verified"]), default=None)
            last = conn.execute("SELECT id,status,start_time,end_time FROM task_logs ORDER BY id DESC LIMIT 1").fetchone()
            history = [dict(r) for r in conn.execute("""SELECT task_id, COUNT(*) AS rows,
                SUM(CASE WHEN data_source='real' AND listing_price>0 THEN 1 ELSE 0 END) AS verified
                FROM price_history GROUP BY task_id ORDER BY task_id""")]
            completed_tasks = [dict(r) for r in conn.execute(
                "SELECT id,products,details FROM task_logs WHERE status IN ('success','partial') AND products>0")]
            completed = {r["id"]: r["products"] for r in completed_tasks}
        by_task = {r["task_id"]: r["verified"] for r in history if r["task_id"] is not None}
        missing_history = sorted(set(completed) - set(by_task))
        mismatched_history = sorted(k for k in completed if k in by_task and by_task[k] != completed[k])
        by_task_rows = {r["task_id"]: r["rows"] for r in history}
        gaps = {}
        for task in completed_tasks:
            total = _reported_rows(task)
            if total is not None and total != by_task_rows.get(task["id"], 0):
                gaps[str(task["id"])] = total - by_task_rows.get(task["id"], 0)
        age_hours = None
        try:
            ts = datetime.strptime(stamp,"%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
            age_hours = round((datetime.now(timezone.utc)-ts).total_seconds()/3600,2)
        except (TypeError, ValueError):
            pass
        stale = age_hours is None or not 0 <= age_hours <= 48
        state = "stale" if stale else "partial" if verified < expected else "current"
        return jsonify(service="price-monitor", status=state, expected_listings=expected,
                       verified_listings=verified, missing_listings=max(0,expected-verified),
                       attempted_listings=attempted, unavailable_listings=attempted-verified,
                       not_yet_checked_listings=expected-attempted, channel_coverage=channel_coverage,
                       history_row_gaps=gaps,
                       last_verified_at=stamp, age_hours=age_hours, stale=stale,
                       last_task=dict(last) if last else None,
                       history_rows=sum(r["rows"] for r in history),
                       history_verified_rows=sum(r["verified"] for r in history),
                       history_tasks=history, missing_history_task_ids=missing_history,
                       mismatched_history_task_ids=mismatched_history,
                       commit=os.environ.get("RENDER_GIT_COMMIT","")[:12])
    except sqlite3.Error:
        return jsonify(service="price-monitor",status="unavailable"),503



@app.route('/api/dashboard', methods=['GET'])
def api_dashboard():
    conn = get_conn()
    c = conn.cursor()

    total_products = c.execute("SELECT COUNT(*) FROM products WHERE status='Active'").fetchone()[0]
    total_channels = c.execute("SELECT COUNT(*) FROM channels WHERE status='Active'").fetchone()[0]

    anomalies = c.execute(
        "SELECT COUNT(*) FROM price_snapshots WHERE data_source != 'unverified' AND status NOT IN ('Normal', 'Missing')"
    ).fetchone()[0]

    # ── 完整状态分布（供前端环形图使用，避免前端硬编码为 0）──
    status_rows = c.execute(
        "SELECT status, COUNT(*) AS cnt FROM price_snapshots WHERE data_source != 'unverified' GROUP BY status"
    ).fetchall()
    status_counts = {"Normal": 0, "Low": 0, "High": 0,
                     "Critical": 0, "Missing": 0, "Unauthorized": 0}
    for r in status_rows:
        status_counts[r['status']] = r['cnt']

    critical = status_counts["Critical"]
    missing = status_counts["Missing"]
    normal = status_counts["Normal"]

    # ── 最近一次爬取时间：优先取价格快照的 MAX(crawl_time)，
    #    这样即使清空任务日志，也不会丢失「Last Crawl」指示 ──
    last_crawl = c.execute(
        "SELECT MAX(crawl_time) AS t FROM price_snapshots WHERE data_source != 'unverified'"
    ).fetchone()['t']

    last_log = c.execute(
        "SELECT start_time, end_time FROM task_logs WHERE status!='running' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    # A failed task is not proof of a successful price observation.

    # 各渠道异常数统计
    channel_anomalies = c.execute("""
        SELECT channel, COUNT(*) as cnt
        FROM price_snapshots
        WHERE data_source != 'unverified' AND status NOT IN ('Normal', 'Missing')
        GROUP BY channel
        ORDER BY cnt DESC
    """).fetchall()

    # 最近5条异常
    recent_anomalies = c.execute("""
        SELECT channel, product_code, product_name, msrp, listing_price,
               price_diff, diff_pct, status, product_url, crawl_time
        FROM price_snapshots
        WHERE data_source != 'unverified' AND status NOT IN ('Normal', 'Missing')
        ORDER BY ABS(diff_pct) DESC
        LIMIT 10
    """).fetchall()

    unverified = c.execute("SELECT COUNT(*) FROM price_snapshots WHERE data_source='unverified'").fetchone()[0]
    last_task = c.execute("SELECT status, end_time FROM task_logs ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()

    return jsonify({
        "unverified_listings": unverified,
        "last_task_status": last_task["status"] if last_task else None,
        "total_products": total_products,
        "total_channels": total_channels,
        "anomalies": anomalies,
        "critical": critical,
        "missing": missing,
        "normal": normal,
        "low": status_counts["Low"],
        "high": status_counts["High"],
        "unauthorized": status_counts["Unauthorized"],
        "status_counts": status_counts,
        "total_listings": sum(status_counts.values()),
        "last_crawl": last_crawl,
        "channel_anomalies": [dict(r) for r in channel_anomalies],
        "recent_anomalies": [dict(r) for r in recent_anomalies],
    })


# ═══════════════════════════════════════════════════════════════════════════════
# API: Price Monitor (快照)
# ═══════════════════════════════════════════════════════════════════════════════
@app.route('/api/prices', methods=['GET'])
def api_prices():
    q = request.args.get('q', '').strip()
    channel = request.args.get('channel', '')
    status = request.args.get('status', '')
    catalog = request.args.get('catalog', '')
    page = bounded_arg('page', 1, 1_000_000)
    page_size = bounded_arg('page_size', 50, 200)

    # ── 排序：白名单校验，防止 SQL 注入 ──
    sort_field = request.args.get('sort', '')
    sort_dir = request.args.get('dir', 'asc').lower()
    SORTABLE = {
        'channel': 'ps.channel',
        'product_code': 'ps.product_code',
        'msrp': 'ps.msrp',
        'listing_price': 'ps.listing_price',
        'price_diff': 'ps.price_diff',
        'diff_pct': 'ps.diff_pct',
        'status': ('ps.status', "CASE ps.status WHEN 'Critical' THEN 0 WHEN 'Low' THEN 1 "
                                "WHEN 'High' THEN 2 WHEN 'Unauthorized' THEN 3 "
                                "WHEN 'Missing' THEN 4 ELSE 5 END"),
        'crawl_time': 'ps.crawl_time',
    }
    if sort_field in SORTABLE:
        col = SORTABLE[sort_field]
        # status 用严重度排序，其余用列值
        if isinstance(col, tuple):
            order_sql = f"{col[1]} {'ASC' if sort_dir == 'asc' else 'DESC'}, ps.crawl_time DESC"
        else:
            direction = 'ASC' if sort_dir == 'asc' else 'DESC'
            order_sql = f"{col} {direction}, ps.crawl_time DESC"
    else:
        # 默认：严重偏差优先
        order_sql = "ABS(COALESCE(ps.diff_pct,0)) DESC, ps.crawl_time DESC"

    conn = get_conn()
    c = conn.cursor()

    where = ["ps.data_source != 'unverified'"]
    params = []
    if q:
        where.append("(ps.product_code LIKE ? OR ps.product_name LIKE ? OR ps.channel LIKE ?)")
        params += [f'%{q}%', f'%{q}%', f'%{q}%']
    if channel:
        where.append("ps.channel = ?")
        params.append(channel)
    if status:
        where.append("ps.status = ?")
        params.append(status)
    if catalog:
        where.append("p.catalog = ?")
        params.append(catalog)

    where_clause = ("WHERE " + " AND ".join(where)) if where else ""

    total = c.execute(
        f"SELECT COUNT(*) FROM price_snapshots ps LEFT JOIN products p ON ps.product_code=p.code {where_clause}",
        params
    ).fetchone()[0]

    offset = (page - 1) * page_size
    rows = c.execute(
        f"""SELECT ps.*, p.catalog
            FROM price_snapshots ps
            LEFT JOIN products p ON ps.product_code=p.code
            {where_clause}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?""",
        params + [page_size, offset]
    ).fetchall()

    conn.close()
    return jsonify({
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": (total + page_size - 1) // page_size,
        "sort": sort_field or None,
        "dir": sort_dir,
        "data": [dict(r) for r in rows]
    })


# ═══════════════════════════════════════════════════════════════════════════════
# API: Price History (历史趋势)
# ═══════════════════════════════════════════════════════════════════════════════
@app.route('/api/history', methods=['GET'])
def api_history():
    product_code = request.args.get('product_code', '')
    channel = request.args.get('channel', '')
    days = bounded_arg('days', 30, 365)

    if not product_code:
        return jsonify({"error": "product_code required"}), 400

    conn = get_conn()
    c = conn.cursor()

    where = ["product_code = ?", "data_source = 'real'"]
    params = [product_code]
    if channel:
        where.append("channel = ?")
        params.append(channel)

    # ── 按天数过滤（此前只 LIMIT days*10，完全不看日期，导致「近7天」返回全部历史）──
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    where.append("date >= ?")
    params.append(cutoff)

    rows = c.execute(
        f"""SELECT date, channel, listing_price, msrp, diff_pct, status, crawl_time, data_source
            FROM price_history
            WHERE {' AND '.join(where)}
            ORDER BY date ASC, channel ASC""",
        params
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


# ═══════════════════════════════════════════════════════════════════════════════
# API: Products
# ═══════════════════════════════════════════════════════════════════════════════
@app.route('/api/products', methods=['GET'])
def api_products():
    q = request.args.get('q', '')
    catalog = request.args.get('catalog', '')
    status = request.args.get('status', '')

    where, params = [], []
    if q:
        where.append("(code LIKE ? OR name LIKE ?)")
        params += [f'%{q}%', f'%{q}%']
    if catalog:
        where.append("catalog = ?")
        params.append(catalog)
    if status:
        where.append("status = ?")
        params.append(status)

    clause = ("WHERE " + " AND ".join(where)) if where else ""
    conn = get_conn()
    rows = conn.execute(f"SELECT * FROM products {clause} ORDER BY catalog, code", params).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/api/products', methods=['POST'])
def api_product_create():
    conn = get_conn()
    try:
        d = json_object()
        conn.execute(
            "INSERT INTO products(code,name,catalog,msrp,status) VALUES(?,?,?,?,?)",
            product_values(d)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM products WHERE code=?", (d['code'],)).fetchone()
        return jsonify(dict(row)), 201
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    finally:
        conn.close()


@app.route('/api/products/<int:pid>', methods=['PUT'])
def api_product_update(pid):
    conn = get_conn()
    try:
        d = json_object()
        conn.execute(
            "UPDATE products SET code=?,name=?,catalog=?,msrp=?,status=?,updated_at=datetime('now') WHERE id=?",
            (*product_values(d), pid)
        )
        row = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
        conn.commit()
        return jsonify(dict(row)) if row else (jsonify(error='Product not found'), 404)
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    finally:
        conn.close()


@app.route('/api/products/<int:pid>', methods=['DELETE'])
def api_product_delete(pid):
    conn = get_conn()
    with closing(conn), conn:
        row = conn.execute("SELECT code FROM products WHERE id=?", (pid,)).fetchone()
        if not row:
            return jsonify(error="Product not found"), 404
        conn.execute("DELETE FROM price_snapshots WHERE product_code=?", (row["code"],))
        conn.execute("DELETE FROM products WHERE id=?", (pid,))
    return jsonify({"ok": True})


# ═══════════════════════════════════════════════════════════════════════════════
# API: Channels
# ═══════════════════════════════════════════════════════════════════════════════
@app.route('/api/channels', methods=['GET'])
def api_channels():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM channels ORDER BY id").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/api/channels', methods=['POST'])
def api_channel_create():
    conn = get_conn()
    try:
        d = json_object()
        conn.execute(
            "INSERT INTO channels(name,url,listing_url,type,freq,status,note) VALUES(?,?,?,?,?,?,?)",
            (d['name'], d['url'], d.get('listing_url', ''), d.get('type', 'Authorized'),
             d.get('freq', 'daily'), d.get('status', 'Active'), d.get('note', ''))
        )
        conn.commit()
        row = conn.execute("SELECT * FROM channels WHERE name=?", (d['name'],)).fetchone()
        return jsonify(dict(row)), 201
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    finally:
        conn.close()


@app.route('/api/channels/<int:cid>', methods=['PUT'])
def api_channel_update(cid):
    conn = get_conn()
    try:
        d = json_object()
        conn.execute(
            "UPDATE channels SET name=?,url=?,listing_url=?,type=?,freq=?,status=?,note=? WHERE id=?",
            (d['name'], d['url'], d.get('listing_url', ''), d.get('type', 'Authorized'),
             d.get('freq', 'daily'), d.get('status', 'Active'), d.get('note', ''), cid)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
        return jsonify(dict(row)) if row else (jsonify(error='Channel not found'), 404)
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    finally:
        conn.close()


@app.route('/api/channels/<int:cid>', methods=['DELETE'])
def api_channel_delete(cid):
    conn = get_conn()
    with closing(conn), conn:
        conn.execute("DELETE FROM price_snapshots WHERE channel_id=?", (cid,))
        deleted = conn.execute("DELETE FROM channels WHERE id=?", (cid,)).rowcount
    return jsonify({"ok": True}) if deleted else (jsonify(error="Channel not found"), 404)


# ═══════════════════════════════════════════════════════════════════════════════
# API: Task Logs
# ═══════════════════════════════════════════════════════════════════════════════
@app.route('/api/tasks', methods=['GET'])
def api_tasks():
    limit = bounded_arg('limit', 20, 100)
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM task_logs ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        try:
            d['errors'] = json.loads(d['errors'] or '[]')
        except Exception:
            d['errors'] = []
        result.append(d)
    return jsonify(result)


@app.route('/api/tasks', methods=['DELETE'])
def api_tasks_clear():
    """清空所有任务日志（前端 Clear Logs 按钮）"""
    conn = get_conn()
    conn.execute("DELETE FROM task_logs WHERE status != 'running'")
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "deleted": "all"})


# ═══════════════════════════════════════════════════════════════════════════════
# API: Trigger Crawl
# ═══════════════════════════════════════════════════════════════════════════════
@app.route('/api/crawl', methods=['POST'])
def api_crawl():
    if not crawl_lock.acquire(blocking=False):
        return jsonify({"error": "Crawl already in progress"}), 409

    try:
        task_id = _create_task("Manual", "Crawl triggered manually via API.")
        threading.Thread(target=_run_locked_crawl, args=(task_id,), daemon=True).start()
    except Exception:
        crawl_lock.release()
        logger.exception("Could not start crawl")
        return jsonify(error="Could not start crawl"), 500
    return jsonify({"ok": True, "task_id": task_id, "message": "Crawl started"})


def _create_task(kind, details):
    now = datetime.now(timezone.utc)
    with closing(get_conn()) as conn, conn:
        return conn.execute(
            "INSERT INTO task_logs(title,status,start_time,details) VALUES(?,?,?,?)",
            (f"{kind} Crawl — {now:%Y-%m-%d}", "running", now.strftime("%Y-%m-%d %H:%M:%S UTC"), details),
        ).lastrowid


def _run_locked_crawl(task_id):
    try:
        run_crawl(task_id)
    finally:
        crawl_lock.release()


@app.route('/api/crawl/status', methods=['GET'])
def api_crawl_status():
    running = not crawl_lock.acquire(blocking=False)
    if not running:
        crawl_lock.release()
    conn = get_conn()
    last = conn.execute(
        "SELECT * FROM task_logs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    last_task = None
    if last:
        last_task = dict(last)
        # errors 在 DB 里是 JSON 字符串，必须解析为数组，
        # 否则前端 join() 会退化成逐字符拼接输出乱码
        raw_err = last_task.get('errors')
        if isinstance(raw_err, str):
            try:
                last_task['errors'] = json.loads(raw_err or '[]')
            except Exception:
                last_task['errors'] = [raw_err] if raw_err else []
        elif raw_err is None:
            last_task['errors'] = []
    return jsonify({
        "running": running,
        "last_task": last_task,
    })


# ═══════════════════════════════════════════════════════════════════════════════
# API: Settings
# ═══════════════════════════════════════════════════════════════════════════════
@app.route('/api/settings', methods=['GET'])
def api_settings_get():
    conn = get_conn()
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    conn.close()
    return jsonify({r['key']: r['value'] for r in rows})


@app.route('/api/settings', methods=['POST'])
def api_settings_set():
    try:
        data = json_object()
        with closing(get_conn()) as conn, conn:
            current = dict(conn.execute("SELECT key,value FROM settings").fetchall())
            if set(data) - set(current):
                raise ValueError("Unknown settings")
            updated = {**current, **{k: str(v) for k, v in data.items()}}
            if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", updated["crawl_time"]):
                raise ValueError("Invalid crawl time")
            if updated["tz"] not in {"ET", "CT", "MT", "PT", "UTC"}:
                raise ValueError("Invalid timezone")
            if not 1 <= int(updated["retry"]) <= 5 or not 0.5 <= float(updated["delay"]) <= 60:
                raise ValueError("Retry must be 1–5 and delay must be 0.5–60 seconds")
            low, high, critical = (float(updated[k]) for k in ("thresh_low", "thresh_high", "thresh_critical"))
            if not (0 < low < critical <= 100 and 0 < high <= 1000):
                raise ValueError("Invalid price thresholds")
            conn.executemany("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
                             [(k, updated[k]) for k in data])
        _reschedule_cron()
        return jsonify(ok=True)
    except (ValueError, TypeError, KeyError) as exc:
        return jsonify(error=str(exc)), 400


# ═══════════════════════════════════════════════════════════════════════════════
# API: Export
# ═══════════════════════════════════════════════════════════════════════════════
@app.route('/api/export', methods=['GET'])
def api_export():
    fmt = request.args.get('format', 'csv').lower()
    if fmt != 'csv':
        return jsonify(error='Only CSV export is supported'), 400
    channel = request.args.get('channel', '')
    status = request.args.get('status', '')
    q = request.args.get('q', '').strip()
    catalog = request.args.get('catalog', '')

    where, params = ["ps.data_source != 'unverified'"], []
    if channel:
        where.append("channel = ?")
        params.append(channel)
    if status:
        where.append("ps.status = ?")
        params.append(status)
    if q:
        where.append("(product_code LIKE ? OR product_name LIKE ? OR channel LIKE ?)")
        params += [f'%{q}%', f'%{q}%', f'%{q}%']
    if catalog:
        where.append("catalog = ?")
        params.append(catalog)
    clause = ("WHERE " + " AND ".join(where)) if where else ""

    conn = get_conn()
    # catalog 字段通过 LEFT JOIN products 带出
    rows = conn.execute(
        f"""SELECT ps.channel, ps.product_code, ps.product_name, ps.msrp,
                   ps.listing_price, ps.price_diff, ps.diff_pct, ps.status,
                   ps.product_url, ps.crawl_time, p.catalog
            FROM price_snapshots ps
            LEFT JOIN products p ON ps.product_code = p.code
            {clause}
            ORDER BY ps.channel, ps.product_code""",
        params
    ).fetchall()
    conn.close()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Channel", "Product Code", "Product Name", "Category", "MSRP",
                     "Listing Price", "Price Diff", "Diff %", "Status", "URL", "Crawl Time"])
    for r in rows:
        writer.writerow([csv_safe(v) for v in [
            r['channel'], r['product_code'], r['product_name'], r['catalog'] or '',
            f"${r['msrp']:.2f}" if r['msrp'] else '',
            f"${r['listing_price']:.2f}" if r['listing_price'] else 'N/A',
            f"${r['price_diff']:.2f}" if r['price_diff'] is not None else 'N/A',
            f"{r['diff_pct']:.1f}%" if r['diff_pct'] is not None else 'N/A',
            r['status'], r['product_url'] or '', r['crawl_time']
        ]])

    date_str = datetime.now().strftime("%Y%m%d")
    filename = f"moza_price_monitor_{date_str}.csv"

    output.seek(0)
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


# ═══════════════════════════════════════════════════════════════════════════════
# APScheduler: 定时爬取
# ═══════════════════════════════════════════════════════════════════════════════
def _scheduled_crawl():
    """定时任务：自动爬取"""
    if not crawl_lock.acquire(blocking=False):
        logger.warning("[Scheduler] Crawl already running, skipping scheduled run")
        return
    try:
        task_id = _create_task("Scheduled", "Automatic daily crawl.")
    except Exception:
        crawl_lock.release()
        logger.exception("Could not create scheduled crawl task")
        return
    _run_locked_crawl(task_id)


def _reschedule_cron():
    """根据 settings 中 crawl_time 和 tz 更新定时任务"""
    conn = get_conn()
    rows = {r['key']: r['value'] for r in conn.execute("SELECT key,value FROM settings").fetchall()}
    conn.close()

    crawl_time = rows.get('crawl_time', '08:00')
    tz_setting = rows.get('tz', 'ET')

    tz_map = {
        'ET': 'America/New_York',
        'CT': 'America/Chicago',
        'MT': 'America/Denver',
        'PT': 'America/Los_Angeles',
        'UTC': 'UTC',
    }
    tz_name = tz_map.get(tz_setting, 'America/New_York')

    try:
        hour, minute = crawl_time.split(':')
    except ValueError:
        hour, minute = '8', '0'

    scheduler.add_job(
        _scheduled_crawl,
        trigger=CronTrigger(hour=int(hour), minute=int(minute), timezone=tz_name),
        id='daily_crawl',
        replace_existing=True,
    )
    logger.info(f"[Scheduler] Next crawl scheduled at {crawl_time} {tz_setting} ({tz_name})")


# ── 启动 ─────────────────────────────────────────────────────────────────────
# 初始化数据库（gunicorn 启动时也会执行，用 try/except 防止启动崩溃）
try:
    if bootstrap_from_configuration(DB_PATH, os.environ.get("PRICE_MONITOR_BOOTSTRAP_ARCHIVE")):
        logger.info("Restored verified API snapshot into fresh database")
    init_db()
    seed_defaults()
    # A previous process may have exited during a crawl.
    with closing(get_conn()) as conn, conn:
        conn.execute("UPDATE task_logs SET status='failed', end_time=?, details='Interrupted by server restart' WHERE status='running'",
                     (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),))
    _reschedule_cron()
    logger.info("Database and scheduler initialized successfully")
except Exception as e:
    logger.error(f"Startup error: {e}", exc_info=True)
    raise

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    logger.info("=" * 60)
    logger.info("  MOZA RACING US Price Monitor — Backend Server")
    logger.info(f"  http://0.0.0.0:{port}")
    logger.info("=" * 60)
    app.run(host='0.0.0.0', port=port, debug=False, use_reloader=False)
