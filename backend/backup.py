"""Offline recovery and SQLite-native backup; never overwrites an existing DB.

API archives recover only explicitly backed-up snapshots, settings and tasks.
Multiple verified snapshots can be combined into one private checkpoint.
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
import re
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
        optional = {"history-snapshots.json", "settings.json"}
        data = {k: json.loads(z.read(k)) for k in required | (optional & set(names))}
        if any(not isinstance(data[k], list) or any(not isinstance(x, dict) for x in data[k]) for k in required):
            raise ValueError("Archive members must contain arrays of objects")
        if "history-snapshots.json" in data and not isinstance(data["history-snapshots.json"], list):
            raise ValueError("Invalid history snapshot list")
        if "settings.json" in data:
            _validate_settings(data["settings.json"])
    return manifest, data


def _positive_number(v):
    return isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def _utc_date(value):
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S UTC").date().isoformat()


def _insert(conn, table, fields, rows):
    # Table/field names are constants; every archive value is parameterized.
    conn.executemany(f"INSERT INTO {table} ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",
                     [tuple(row[k] for k in fields) for row in rows])


def _validate_settings(settings):
    keys = {"crawl_time", "tz", "retry", "delay", "thresh_low", "thresh_high", "thresh_critical", "auto_export"}
    if not isinstance(settings, dict) or set(settings) != keys or any(not isinstance(v, str) for v in settings.values()):
        raise ValueError("Invalid or incomplete archived settings")
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", settings["crawl_time"]) or settings["tz"] not in {"ET", "CT", "MT", "PT", "UTC"}:
        raise ValueError("Invalid archived schedule")
    if not 1 <= int(settings["retry"]) <= 5 or not 0.5 <= float(settings["delay"]) <= 60:
        raise ValueError("Invalid archived retry or delay")
    low, high, critical = (float(settings[k]) for k in ("thresh_low", "thresh_high", "thresh_critical"))
    if not (0 < low < critical <= 100 and 0 < high <= 1000) or settings["auto_export"] not in {"yes", "no"}:
        raise ValueError("Invalid archived price settings")


def _validate_snapshot(manifest, prices, by_product, by_channel, by_task):
    if not isinstance(prices, list) or not prices or any(not isinstance(r, dict) for r in prices):
        raise ValueError("Empty or invalid snapshot rows")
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
        if (type(row["id"]) is not int or row["id"] <= 0 or pair in pairs
                or row["id"] in ids or row["task_id"] != latest["id"]):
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
            if not isinstance(row["product_url"], str) or not row["product_url"].startswith(("https://", "http://")):
                raise ValueError("Real price must retain its source URL")
            if any(not isinstance(row[f], (int, float)) or isinstance(row[f], bool) or not math.isfinite(row[f])
                   for f in ("price_diff", "diff_pct")):
                raise ValueError("Invalid real price calculation")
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
    if observed == 0:
        raise ValueError("Snapshot has no verified observations")
    return latest, date, observed


SUMMARY_FIELDS = ("task", "total_rows", "unique_product_channel_pairs",
                  "non_null_prices", "status_counts", "observed_by_channel")


def _catalog_refs(products, channels):
    """Snapshot identity references are frozen at archive time, not at restore."""
    return {"product_codes": sorted(p["code"] for p in products),
            "channels": [{"id": c["id"], "name": c["name"]}
                         for c in sorted(channels, key=lambda c: c["id"])]}


def _historical_refs(refs):
    if not isinstance(refs, dict) or set(refs) != {"product_codes", "channels"}:
        raise ValueError("Invalid archived catalog references")
    codes, channels = refs["product_codes"], refs["channels"]
    if (not isinstance(codes, list) or not codes or
            any(not isinstance(code, str) or not code for code in codes) or len(set(codes)) != len(codes)
            or not isinstance(channels, list) or not channels
            or any(not isinstance(c, dict) or type(c.get("id")) is not int or c["id"] <= 0
                   or not isinstance(c.get("name"), str) or not c["name"] for c in channels)):
        raise ValueError("Invalid archived catalog references")
    by_channel = {c["id"]: c for c in channels}
    if len(by_channel) != len(channels):
        raise ValueError("Duplicate archived channel references")
    return {code: True for code in codes}, by_channel


def _reported_rows(task):
    """The recorded task total discloses rows omitted by a later catalog deletion."""
    m = re.match(r"\[REAL\] \d+/(\d+) observed,", task.get("details", "") or "")
    return int(m[1]) if m else None


def _validated_archive(archive):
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
    latest, date, observed = _validate_snapshot(manifest, prices, by_product, by_channel, by_task)
    snapshots = {}
    current_refs = _catalog_refs(products, channels)
    for entry in data.get("history-snapshots.json", []):
        # Legacy P6 archives use their original top-level catalog. New archives
        # carry immutable references per snapshot, even after catalog changes.
        refs = entry.get("catalog_refs", current_refs)
        archived_products, archived_channels = _historical_refs(refs)
        task, _, _ = _validate_snapshot(entry["summary"], entry["rows"], archived_products, archived_channels, by_task)
        if (task["id"] in snapshots or task["id"] >= latest["id"]
                or task["end_time"] > latest["end_time"]):
            raise ValueError("Duplicate or out-of-order historical snapshot")
        snapshots[task["id"]] = {**entry, "catalog_refs": refs}
    snapshots[latest["id"]] = {"summary": {k: manifest[k] for k in SUMMARY_FIELDS}, "rows": prices,
                              "catalog_refs": current_refs}
    for task in tasks:
        if task["status"] == "running" or not isinstance(task["errors"], list):
            raise ValueError("Archive contains an unfinished or malformed task")
    return manifest, data, snapshots, latest, observed


def combine_api_archives(archives, destination):
    """Combine verified snapshots (earliest or previous combined archive first).

    The final archive supplies the catalog, latest task and settings. Refuse
    conflicting duplicate task snapshots or history absent from its task logs.
    Never derive old rows from a newer price or overwrite an existing archive.
    """
    if not archives:
        raise ValueError("At least one archive is required")
    snapshots = {}
    for archive in archives:
        manifest, data, incoming, latest, _ = _validated_archive(archive)
        for task_id, entry in incoming.items():
            if task_id in snapshots:
                previous = snapshots[task_id]
                if (previous["summary"], previous["rows"]) != (entry["summary"], entry["rows"]):
                    raise ValueError("Conflicting snapshots for the same task")
                continue  # consistent duplicate, retain original catalog references
            snapshots[task_id] = entry
    if max(snapshots) != latest["id"]:
        raise ValueError("Final archive is not the latest snapshot")
    data["history-snapshots.json"] = [snapshots[k] for k in sorted(snapshots) if k != latest["id"]]
    files = {name: json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
             for name, value in data.items()}
    manifest = {**manifest, "sha256": {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, raw in files.items():
            z.writestr(name, raw)
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
    buffer.seek(0)
    # Validate the final representation against the final catalog/task ledger.
    _validated_archive(buffer)
    with new_database(destination) as stage:
        Path(stage).write_bytes(buffer.getvalue())
    return Path(destination)


def restore_api_archive(archive, destination):
    """Import all backed-up snapshots into a new DB; keep provenance unchanged."""
    manifest, data, snapshots, latest, observed = _validated_archive(archive)
    products, channels, tasks, prices = (data[k] for k in
        ("products.json", "channels.json", "tasks.json", "prices-all.json"))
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
            for task_id, entry in sorted(snapshots.items()):
                date = _utc_date(entry["summary"]["task"]["end_time"])
                _insert(conn, "price_history", tuple(f for f in PRICE_FIELDS if f != "id") + ("date",),
                        [{**r, "date": date} for r in entry["rows"]])
            if "settings.json" in data:
                conn.executemany("INSERT INTO settings(key,value) VALUES(?,?)", data["settings.json"].items())
        seed_defaults(stage)
        verify_database(stage)
    return {"rows": len(prices), "observed": observed, "missing": len(prices) - observed,
            "task_id": latest["id"], "history": "all supplied snapshots" if len(snapshots) > 1 else "latest snapshot only",
            "history_rows": sum(len(e["rows"]) for e in snapshots.values()),
            "history_observed": sum(e["summary"]["non_null_prices"] for e in snapshots.values()),
            "history_task_ids": sorted(snapshots),
            "missing_history_task_ids": sorted(t["id"] for t in tasks if t["status"] in {"success", "partial"} and t["id"] not in snapshots),
            "history_row_gaps": {str(task_id): _reported_rows(entry["summary"]["task"]) - len(entry["rows"])
                                 for task_id, entry in snapshots.items()
                                 if (_reported_rows(entry["summary"]["task"]) or 0) > len(entry["rows"])},
            "settings_restored": "settings.json" in data}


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
    restore = sub.add_parser("restore-api", help="Restore all supplied verified API snapshots")
    restore.add_argument("--archive", required=True)
    restore.add_argument("--destination", required=True)
    combine = sub.add_parser("combine-api", help="Combine private API archives, latest last")
    combine.add_argument("--archive", action="append", required=True)
    combine.add_argument("--destination", required=True)
    args = parser.parse_args()
    if args.action == "backup":
        print(f"Verified SQLite copy: {backup_database(args.source, args.destination)}")
    elif args.action == "combine-api":
        print(f"Verified combined archive: {combine_api_archives(args.archive, args.destination)}")
    else:
        print(json.dumps(restore_api_archive(args.archive, args.destination), ensure_ascii=False))


if __name__ == "__main__":
    main()
