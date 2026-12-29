"""Offline recovery and SQLite-native backup; never overwrites an existing DB.

The API archive restores the *latest* price snapshot, its task logs and catalog.
It cannot reconstruct previous historical snapshots or omitted settings.
"""
import argparse
import base64
import binascii
import io
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile
import zipfile

from database import DB_PATH, get_conn, init_db, seed_defaults
from private_checkpoint import read_checkpoint

MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
TABLES = {"products", "channels", "price_snapshots", "price_history", "task_logs", "settings"}
PRODUCT_FIELDS = ("id", "code", "name", "catalog", "msrp", "status", "created_at", "updated_at")
CHANNEL_FIELDS = ("id", "name", "url", "listing_url", "type", "freq", "status", "note", "created_at")
TASK_FIELDS = ("id", "title", "status", "start_time", "end_time", "products", "channels", "anomalies", "errors", "details")
PRICE_FIELDS = ("id", "channel_id", "channel", "product_code", "product_name", "msrp", "listing_price",
                "price_diff", "diff_pct", "status", "product_url", "crawl_time", "task_id", "data_source")


@contextmanager
def new_database(destination):
    """Stage a complete database in the same directory and publish without clobbering."""
    destination = Path(destination).absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Sidecars may belong to an interrupted/live previous instance.
    if any(Path(str(destination) + suffix).exists() for suffix in ("", "-wal", "-shm", "-journal")):
        raise FileExistsError(f"Destination or SQLite sidecar exists: {destination}")
    fd, name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent)
    os.close(fd)
    try:
        yield name
        # Hard-link is atomic and fails if another process created the destination.
        os.link(name, destination)
    finally:
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(name + suffix).unlink(missing_ok=True)


def verify_database(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not TABLES.issubset(tables):
            raise ValueError("Not a complete price-monitor database")
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("SQLite foreign-key check failed")


def backup_database(source, destination):
    """Online-consistent native SQLite copy including historical data/settings."""
    source = Path(source).resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    with new_database(destination) as stage:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=30)) as src:
            with closing(sqlite3.connect(stage, timeout=30)) as dst:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode=DELETE")
        verify_database(stage)
    return Path(destination)


def _read_api_archive(path):
    required = {"products.json", "channels.json", "tasks.json", "prices-all.json"}
    if isinstance(path, io.BytesIO):
        archive = path
    else:
        archive = Path(path)
    if isinstance(archive, Path) and archive.suffix.lower() == ".b64":
        archive_path = archive
        # Render secret files are plaintext. A base64 ZIP checkpoint fits the
        # same validation path without extracting files or logging contents.
        if archive_path.stat().st_size > MAX_ARCHIVE_BYTES * 2:
            raise ValueError("Encoded archive is oversized")
        try:
            decoded = base64.b64decode(b"".join(archive_path.read_bytes().split()), validate=True)
        except binascii.Error as exc:
            raise ValueError("Invalid base64 archive") from exc
        archive = io.BytesIO(decoded)
    with zipfile.ZipFile(archive) as z:
        infos = z.infolist()
        names = [i.filename for i in infos]
        if len(names) != len(set(names)) or sum(i.file_size for i in infos) > MAX_ARCHIVE_BYTES:
            raise ValueError("Duplicate entries or oversized archive")
        if "manifest.json" not in names or not required.issubset(names):
            raise ValueError("Missing API archive members")
        manifest = json.loads(z.read("manifest.json"))
        hashes = manifest.get("sha256", {})
        if set(hashes) != set(names) - {"manifest.json"}:
            raise ValueError("Manifest must cover all archive members")
        for filename, digest in hashes.items():
            if hashlib.sha256(z.read(filename)).hexdigest() != digest:
                raise ValueError(f"Checksum mismatch: {filename}")
        data = {k: json.loads(z.read(k)) for k in required}
        if any(not isinstance(v, list) or any(not isinstance(x, dict) for x in v) for v in data.values()):
            raise ValueError("Archive members must contain arrays of objects")
    return manifest, data


def _positive_number(v):
    return isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def _utc_date(value):
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S UTC").date().isoformat()


def _insert(conn, table, fields, rows):
    # Table/field names are constants; every archive value is parameterized.
    conn.executemany(f"INSERT INTO {table} ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",
                     [tuple(row[k] for k in fields) for row in rows])


def restore_api_archive(archive, destination):
    """Import a verified API export to a new DB. Source provenance is unchanged."""
    manifest, data = _read_api_archive(archive)
    products, channels, tasks, prices = (data[k] for k in
        ("products.json", "channels.json", "tasks.json", "prices-all.json"))
    by_product = {p["code"]: p for p in products}
    by_channel = {c["id"]: c for c in channels}
    by_task = {t["id"]: t for t in tasks}
    if (len(by_product) != len(products) or len(by_channel) != len(channels) or len(by_task) != len(tasks)
        or not products or not channels or not prices):
        raise ValueError("Duplicate or empty catalog, channels, tasks or prices")
    if any(not _positive_number(p["msrp"]) for p in products):
        raise ValueError("Invalid catalog MSRP")
    declared_task = manifest["task"]
    latest = by_task.get(declared_task["id"])
    if latest != declared_task or latest["status"] not in {"success", "partial"}:
        raise ValueError("Archive task is missing, inconsistent or unfinished")
    date = _utc_date(latest["end_time"])
    observed = 0
    pairs = set()
    ids = set()
    observed_channels = Counter()
    statuses = Counter()
    for row in prices:
        pair = (row["channel_id"], row["product_code"])
        if pair in pairs or row["id"] in ids or row["task_id"] != latest["id"]:
            raise ValueError("Conflicting or mixed-task snapshot rows")
        pairs.add(pair)
        ids.add(row["id"])
        channel, product = by_channel.get(pair[0]), by_product.get(pair[1])
        if not channel or not product or row["channel"] != channel["name"]:
            raise ValueError("Unknown catalog/channel reference")
        _utc_date(row["crawl_time"])
        if not _positive_number(row["msrp"]):
            raise ValueError("Invalid snapshot MSRP")
        if row["data_source"] == "real":
            if not _positive_number(row["listing_price"]) or row["status"] not in {"Normal", "Low", "High", "Critical", "Unauthorized"}:
                raise ValueError("Invalid real price observation")
            if not row["product_url"]:
                raise ValueError("Real price must retain its source URL")
            observed += 1
            observed_channels[row["channel"]] += 1
        elif (row["data_source"] != "unavailable" or row["listing_price"] is not None or
              row["price_diff"] is not None or row["diff_pct"] is not None or row["status"] != "Missing"):
            raise ValueError("Invalid unavailable observation or unsupported provenance")
        statuses[row["status"]] += 1
    anomalies = sum(n for k, n in statuses.items() if k not in {"Normal", "Missing"})
    if (len(prices) != manifest["total_rows"] or len(pairs) != manifest["unique_product_channel_pairs"]
            or observed != manifest["non_null_prices"] or observed != latest["products"]
            or anomalies != latest["anomalies"] or dict(statuses) != manifest["status_counts"]
            or dict(observed_channels) != manifest["observed_by_channel"]):
        raise ValueError("Snapshot totals do not agree with manifest and task")
    task_rows = []
    for task in tasks:
        if task["status"] == "running" or not isinstance(task["errors"], list):
            raise ValueError("Archive contains an unfinished or malformed task")
        task_rows.append({**task, "errors": json.dumps(task["errors"], ensure_ascii=False)})
    with new_database(destination) as stage:
        init_db(stage)
        with closing(get_conn(stage)) as conn, conn:
            _insert(conn, "products", PRODUCT_FIELDS, products)
            _insert(conn, "channels", CHANNEL_FIELDS, channels)
            _insert(conn, "task_logs", TASK_FIELDS, task_rows)
            _insert(conn, "price_snapshots", PRICE_FIELDS, prices)
            # Only this snapshot can be recovered as history; do not invent earlier runs.
            _insert(conn, "price_history", tuple(f for f in PRICE_FIELDS if f != "id") + ("date",),
                    [{**r, "date": date} for r in prices])
        seed_defaults(stage)
        verify_database(stage)
    return {"rows": len(prices), "observed": observed, "missing": len(prices) - observed,
            "task_id": latest["id"], "history": "latest snapshot only"}


def bootstrap_from_archive(destination, archive):
    """On a fresh instance only; never overwrite an existing database."""
    if not archive or Path(destination).exists():
        return False
    restore_api_archive(archive, destination)
    return True


def bootstrap_from_configuration(destination, archive=None, env=None):
    """Use either a private file or a checksummed encoded ZIP checkpoint."""
    if Path(destination).exists():
        return False
    payload = read_checkpoint("PRICE_MONITOR_CHECKPOINT", env)
    if payload is not None:
        if archive:
            raise ValueError("Multiple price checkpoint sources configured")
        restore_api_archive(io.BytesIO(payload), destination)
        return True
    return bootstrap_from_archive(destination, archive)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    native = sub.add_parser("backup", help="Consistent SQLite backup or restore to a new path")
    native.add_argument("--source", default=DB_PATH)
    native.add_argument("--destination", required=True)
    restore = sub.add_parser("restore-api", help="Restore latest snapshot from verified API archive")
    restore.add_argument("--archive", required=True)
    restore.add_argument("--destination", required=True)
    args = parser.parse_args()
    if args.action == "backup":
        print(f"Verified SQLite copy: {backup_database(args.source, args.destination)}")
    else:
        print(json.dumps(restore_api_archive(args.archive, args.destination), ensure_ascii=False))


if __name__ == "__main__":
    main()
