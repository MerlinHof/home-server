"""Persistent monitoring storage and history reconstruction."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

class MonitoringStore:
    """Persistent aggregate history. Visitor addresses are salted and one-way hashed."""

    def __init__(self, path: Path, log_dir: Path, history_seconds: int, health_seconds: int):
        self.log_dir, self.history_seconds, self.health_seconds = log_dir, history_seconds, health_seconds
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.lock = threading.Lock()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS samples (ts INTEGER PRIMARY KEY, cpu REAL, memory REAL,
              disk REAL, load1 REAL, temperature REAL, rx INTEGER, tx INTEGER, caddy INTEGER, public_ip TEXT);
            CREATE TABLE IF NOT EXISTS traffic_hourly (bucket INTEGER, site TEXT, requests INTEGER DEFAULT 0,
              pageviews INTEGER DEFAULT 0, bytes INTEGER DEFAULT 0, s2xx INTEGER DEFAULT 0,
              s3xx INTEGER DEFAULT 0, s4xx INTEGER DEFAULT 0, s5xx INTEGER DEFAULT 0,
              PRIMARY KEY(bucket,site));
            CREATE TABLE IF NOT EXISTS page_visitors (bucket INTEGER, site TEXT, visitor_hash TEXT,
              PRIMARY KEY(bucket,site,visitor_hash));
            CREATE TABLE IF NOT EXISTS http_errors (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER,
              site TEXT, status INTEGER, method TEXT, uri TEXT);
            CREATE TABLE IF NOT EXISTS health_checks (ts INTEGER, site TEXT, ok INTEGER,
              status INTEGER, latency_ms INTEGER, PRIMARY KEY(ts,site));
            CREATE TABLE IF NOT EXISTS events (ts INTEGER, kind TEXT, site TEXT, message TEXT);
            CREATE TABLE IF NOT EXISTS battery_samples (ts INTEGER PRIMARY KEY, percentage REAL);
            CREATE TABLE IF NOT EXISTS outages (id INTEGER PRIMARY KEY AUTOINCREMENT, site TEXT,
              started INTEGER, ended INTEGER, reason TEXT, detail TEXT);
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE INDEX IF NOT EXISTS idx_health_checks_site_ts ON health_checks(site,ts);
            CREATE INDEX IF NOT EXISTS idx_page_visitors_site_bucket ON page_visitors(site,bucket);
            CREATE INDEX IF NOT EXISTS idx_http_errors_site_ts ON http_errors(site,ts);
            CREATE INDEX IF NOT EXISTS idx_outages_site_started ON outages(site,started);
        """)
        self.db.execute("PRAGMA optimize")
        self.db.commit()
        self.salt = self._meta("visitor_salt")
        if not self.salt:
            self.salt = os.urandom(24).hex()
            self._set_meta("visitor_salt", self.salt); self.db.commit()

    def _meta(self, key: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def _set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, value))

    def ingest_access_logs(self, sites: dict[str, dict[str, Any]]) -> None:
        with self.lock:
            for name in sites:
                path = self.log_dir / f"access-{name}.json"
                try:
                    stat = path.stat(); identity = f"{stat.st_dev}:{stat.st_ino}"
                    offset = int(self._meta(f"offset:{name}", "0")) if self._meta(f"inode:{name}") == identity else 0
                    if offset > stat.st_size:
                        offset = 0
                    with path.open("rb") as handle:
                        handle.seek(offset)
                        for raw in handle:
                            try:
                                item = json.loads(raw); stamp = float(item.get("ts", time.time()))
                                bucket = int(stamp // 3600 * 3600); status = int(item.get("status", 0))
                                size = max(0, int(item.get("size", 0))); request = item.get("request", {})
                                agent = " ".join(request.get("headers", {}).get("User-Agent", []))
                                if agent.startswith("ServerManagerHealth/"):
                                    continue
                                uri = str(request.get("uri", "")).split("?", 1)[0]
                                successful_get = request.get("method") == "GET" and 200 <= status < 400
                                destination = " ".join(request.get("headers", {}).get("Sec-Fetch-Dest", [])).lower()
                                pageview = int(request.get("method") == "GET" and 200 <= status < 300 and
                                               (destination == "document" or uri == "/" or
                                                uri.endswith(("/", ".html"))))
                                status_column = ("s2xx" if 200 <= status < 300 else "s3xx" if 300 <= status < 400
                                                 else "s4xx" if 400 <= status < 500 else "s5xx" if status >= 500 else None)
                                columns = ["requests", "pageviews", "bytes"] + ([status_column] if status_column else [])
                                values = [1, pageview, size] + ([1] if status_column else [])
                                names = ",".join(columns); placeholders = ",".join("?" for _ in values)
                                updates = ",".join(f"{column}={column}+excluded.{column}" for column in columns)
                                self.db.execute(f"INSERT INTO traffic_hourly(bucket,site,{names}) VALUES(?,?,{placeholders}) "
                                                f"ON CONFLICT(bucket,site) DO UPDATE SET {updates}",
                                                (bucket, name, *values))
                                if status >= 400:
                                    self.db.execute("INSERT INTO http_errors(ts,site,status,method,uri) VALUES(?,?,?,?,?)",
                                                    (int(stamp), name, status,
                                                     str(request.get("method", ""))[:12], uri[:1000]))
                                remote = str(request.get("client_ip") or request.get("remote_ip") or "")
                                if remote and pageview:
                                    visitor = hashlib.sha256((self.salt + name + remote).encode()).hexdigest()[:20]
                                    self.db.execute("INSERT OR IGNORE INTO page_visitors VALUES(?,?,?)",
                                                    (bucket, name, visitor))
                            except (json.JSONDecodeError, TypeError, ValueError, AttributeError):
                                continue
                        self._set_meta(f"offset:{name}", str(handle.tell()))
                    self._set_meta(f"inode:{name}", identity)
                except (FileNotFoundError, PermissionError, OSError, ValueError):
                    continue
            self.db.execute("DELETE FROM http_errors WHERE id NOT IN (SELECT id FROM http_errors ORDER BY ts DESC LIMIT 10000)")
            self.db.commit()

    def add_sample(self, metrics: dict[str, Any], caddy: bool, public_ip: str | None) -> None:
        stamp = int(time.time())
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO samples "
                            "(ts,cpu,memory,disk,load1,temperature,rx,tx,caddy,public_ip) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (stamp, metrics.get("cpu_used_percent"), metrics.get("memory_used_percent"),
                             metrics.get("disk_used_percent"), metrics.get("load_average_1m"),
                             metrics.get("temperature_c"), metrics.get("network_received_bytes"),
                             metrics.get("network_sent_bytes"), int(caddy), public_ip))
            battery_percentage = metrics.get("battery", {}).get("percentage")
            if battery_percentage is not None:
                self.db.execute("INSERT OR REPLACE INTO battery_samples VALUES(?,?)",
                                (stamp, battery_percentage))
            self.db.commit()

    def event(self, kind: str, message: str, site: str | None = None) -> None:
        with self.lock:
            self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (int(time.time()), kind, site, message))
            self.db.execute("DELETE FROM events WHERE rowid NOT IN "
                            "(SELECT rowid FROM events ORDER BY ts DESC, rowid DESC LIMIT 5000)")
            self.db.commit()

    def add_health(self, name: str, ok: bool, status: int, latency_ms: int) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO health_checks VALUES(?,?,?,?,?)",
                            (int(time.time()), name, int(ok), status, latency_ms)); self.db.commit()

    def begin_outage(self, site: str, reason: str, detail: str, started: int | None = None) -> None:
        with self.lock:
            open_row = self.db.execute(
                "SELECT id FROM outages WHERE site=? AND ended IS NULL ORDER BY started DESC LIMIT 1", (site,)
            ).fetchone()
            if not open_row:
                self.db.execute("INSERT INTO outages(site,started,ended,reason,detail) VALUES(?,?,NULL,?,?)",
                                (site, started or int(time.time()), reason, detail[:1000]))
                self.db.commit()

    def end_outage(self, site: str, ended: int | None = None) -> None:
        with self.lock:
            self.db.execute("UPDATE outages SET ended=? WHERE site=? AND ended IS NULL",
                            (ended or int(time.time()), site)); self.db.commit()

    def record_offline_gap(self, sites: dict[str, dict[str, Any]]) -> None:
        """Turn a manager/server sampling gap into an explicit, attributable outage."""
        stamp = int(time.time())
        with self.lock:
            row = self.db.execute("SELECT MAX(ts) FROM samples").fetchone()
            previous = row[0] if row else None
            if previous and stamp - previous > max(self.history_seconds * 3, 60):
                for name, cfg in sites.items():
                    if cfg["public"]:
                        self.db.execute(
                            "INSERT INTO outages(site,started,ended,reason,detail) VALUES(?,?,?,?,?)",
                            (name, previous + self.history_seconds, stamp, "server_offline",
                             "No monitoring samples were recorded; the server or manager was offline"))
                self.db.commit()

    def history_data(self, hours: int) -> dict[str, Any]:
        stamp = int(time.time())
        since = stamp - hours * 3600 if hours else 0
        with self.lock:
            valid_epoch = 946684800  # Ignore corrupt/uninitialised timestamps before 2000.
            first_candidates = [row[0] for row in (
                self.db.execute("SELECT MIN(ts) FROM samples WHERE ts>=?", (valid_epoch,)).fetchone(),
                self.db.execute("SELECT MIN(ts) FROM health_checks WHERE ts>=?", (valid_epoch,)).fetchone(),
                self.db.execute("SELECT MIN(bucket) FROM traffic_hourly WHERE bucket>=?", (valid_epoch,)).fetchone(),
            ) if row[0]]
            first_sample = min(first_candidates) if first_candidates else stamp
            chart_start = since or first_sample
            if not hours: since = chart_start
            bucket_seconds = max(self.history_seconds, max(1, stamp - chart_start) // 1200)
            health_bucket_seconds = max(self.health_seconds, max(1, stamp - chart_start) // 2000)
            sample_keys = ("ts", "cpu", "memory", "disk", "load", "temperature", "rx", "tx",
                           "caddy", "public_ip")
            traffic_keys = ("bucket", "site", "requests", "pageviews", "bytes", "s2xx", "s3xx", "s4xx", "s5xx")
            samples = [dict(zip(sample_keys, row)) for row in self.db.execute(
                "SELECT (ts/?)*?,AVG(cpu),AVG(memory),AVG(disk),AVG(load1),AVG(temperature),"
                "MAX(rx),MAX(tx),MIN(caddy),MAX(public_ip) "
                "FROM samples WHERE ts>=? GROUP BY (ts/?) ORDER BY ts",
                (bucket_seconds, bucket_seconds, since, bucket_seconds))]
            battery_by_time = dict(self.db.execute(
                "SELECT (ts/?)*?,AVG(percentage) FROM battery_samples WHERE ts>=? "
                "GROUP BY (ts/?) ORDER BY ts",
                (bucket_seconds, bucket_seconds, since, bucket_seconds)))
            for sample in samples:
                sample["battery"] = battery_by_time.get(sample["ts"])
            traffic = [dict(zip(traffic_keys, row)) for row in self.db.execute("SELECT * FROM traffic_hourly WHERE bucket>=? ORDER BY bucket", (since - 3600,))]
            visits = dict(self.db.execute(
                "SELECT site,SUM(pageviews) FROM traffic_hourly WHERE bucket>=? GROUP BY site", (since - 3600,)))
            visitors = dict(self.db.execute(
                "SELECT site,COUNT(DISTINCT visitor_hash) FROM page_visitors WHERE bucket>=? GROUP BY site",
                (since - 3600,)))
            visitor_history = [dict(zip(("bucket", "site", "visitors"), row)) for row in self.db.execute(
                "SELECT bucket,site,COUNT(DISTINCT visitor_hash) FROM page_visitors WHERE bucket>=? "
                "GROUP BY bucket,site ORDER BY bucket,site", (since - 3600,))]
            availability = {}
            for site, checks, successful, first_check in self.db.execute(
                    "SELECT site,COUNT(*),SUM(ok),MIN(ts) FROM health_checks WHERE ts>=? GROUP BY site", (since,)):
                period_start = since if hours else first_check
                expected = max(1, round((stamp - period_start) / self.health_seconds))
                availability[site] = {"checks": checks, "successful": successful, "expected": expected,
                                      "percent": round(successful / expected * 100, 2)}
            health_history = [dict(zip(("ts", "site", "successful", "checks"), row)) for row in self.db.execute(
                "SELECT (ts/?)*?,site,SUM(ok),COUNT(*) FROM health_checks WHERE ts>=? "
                "GROUP BY (ts/?),site ORDER BY ts,site",
                (health_bucket_seconds, health_bucket_seconds, since, health_bucket_seconds))]
            summary_row = self.db.execute(
                "SELECT MAX(temperature),AVG(temperature),MAX(cpu),AVG(cpu),MAX(memory),AVG(memory),"
                "MAX(disk),AVG(disk) FROM samples WHERE ts>=?", (since,)).fetchone()
            summary_keys = ("maximum_temperature_c", "average_temperature_c", "maximum_cpu_percent",
                            "average_cpu_percent", "maximum_memory_percent", "average_memory_percent",
                            "maximum_disk_percent", "average_disk_percent")
            summary = {key: (round(value, 2) if value is not None else None)
                       for key, value in zip(summary_keys, summary_row)}
            summary["recorded_from"] = first_sample
            errors = [dict(zip(("ts", "site", "status", "method", "uri"), row)) for row in self.db.execute(
                "SELECT ts,site,status,method,uri FROM http_errors WHERE ts>=? ORDER BY ts DESC LIMIT 200", (since,))]
            error_summary = [dict(zip(("site", "status", "count"), row)) for row in self.db.execute(
                "SELECT site,status,COUNT(*) FROM http_errors WHERE ts>=? GROUP BY site,status ORDER BY COUNT(*) DESC",
                (since,))]
            events = [dict(zip(("ts", "kind", "site", "message"), row)) for row in self.db.execute(
                "SELECT ts,kind,site,message FROM events WHERE ts>=? "
                "ORDER BY ts DESC, rowid DESC LIMIT 200", (since,))]
            # Reconstruct website outages from the authoritative health-check sequence. This
            # prevents stale open records from displaying multi-day durations after recovery
            # and guarantees every failed check visible in the graph has a matching incident.
            stored_outages = [dict(zip(("id", "site", "started", "ended", "reason", "detail"), row))
                              for row in self.db.execute(
                "SELECT id,site,started,ended,reason,detail FROM outages "
                "WHERE COALESCE(ended,?)>=? ORDER BY started", (stamp, since - self.health_seconds))]
            checks = list(self.db.execute(
                "SELECT ts,site,ok,status FROM health_checks WHERE ts>=? ORDER BY site,ts",
                (since - self.health_seconds,)))
            outages, active = [], {}
            def diagnosed(site: str, started: int, ended: int | None) -> tuple[str, str]:
                boundary = ended or stamp
                matches = [item for item in stored_outages if item["site"] == site and
                           item["started"] <= boundary and (item["ended"] or stamp) >= started]
                if matches:
                    match = min(matches, key=lambda item: abs(item["started"] - started))
                    return match["reason"], match["detail"]
                return "connection_failed", "The external HTTP(S) health check failed"
            for checked_at, site, ok, status in checks:
                if not ok:
                    if site not in active:
                        active[site] = [checked_at, status, checked_at]
                    else:
                        active[site][2] = checked_at
                elif site in active:
                    started, failed_status, last_failed = active.pop(site)
                    ended = checked_at if checked_at - last_failed <= self.health_seconds * 3 else last_failed + self.health_seconds
                    reason, detail = diagnosed(site, started, ended)
                    if failed_status >= 500 and reason == "connection_failed":
                        reason, detail = "http_error", f"External check returned HTTP {failed_status}"
                    outages.append({"id": f"health-{site}-{started}", "site": site,
                                    "started": max(started, since), "ended": ended,
                                    "reason": reason, "detail": detail})
            for site, (started, failed_status, last_failed) in active.items():
                ended = None if stamp - last_failed <= self.health_seconds * 3 else last_failed + self.health_seconds
                reason, detail = diagnosed(site, started, ended)
                outages.append({"id": f"health-{site}-{started}", "site": site,
                                "started": max(started, since), "ended": ended,
                                "reason": reason, "detail": detail})
            # Missing health checks are downtime, not implied success. Rebuild gaps for
            # each site so both the chart and incident list show unobserved periods.
            check_times: dict[str, list[int]] = {}
            for checked_at, site, _ok, _status in checks:
                if checked_at >= since:
                    check_times.setdefault(site, []).append(checked_at)
            sites = set(check_times) | {item["site"] for item in stored_outages}
            for site in sites:
                points = sorted(check_times.get(site, []))
                previous = self.db.execute(
                    "SELECT MAX(ts) FROM health_checks WHERE site=? AND ts<?", (site, since)).fetchone()[0]
                window_start = since if previous else (points[0] if points else stamp)
                boundaries = [window_start, *(point for point in points if point > window_start), stamp]
                for left, right in zip(boundaries, boundaries[1:]):
                    gap_start = left if left == window_start and previous else left + self.health_seconds
                    gap_end = right
                    if gap_end - gap_start <= self.health_seconds * 2:
                        continue
                    outages.append({"id": f"gap-{site}-{gap_start}", "site": site,
                                    "started": gap_start, "ended": gap_end,
                                    "reason": "server_offline",
                                    "detail": "No external HTTP(S) health checks were recorded during this period"})
            outages.sort(key=lambda item: item["started"], reverse=True)
            # Derive the headline from the exact same reconstructed intervals shown
            # in the graph/list. Merge overlaps so one incident is never counted twice.
            availability = {}
            known_sites = {row[1] for row in checks} | {item["site"] for item in outages}
            for site in known_sites:
                first_check = self.db.execute(
                    "SELECT MIN(ts) FROM health_checks WHERE site=? AND ts>=?", (site, since)).fetchone()[0]
                previous_check = self.db.execute(
                    "SELECT MAX(ts) FROM health_checks WHERE site=? AND ts<?", (site, since)).fetchone()[0]
                period_start = since if previous_check else (first_check or chart_start)
                intervals = sorted((max(period_start, item["started"]), min(stamp, item["ended"] or stamp))
                                   for item in outages if item["site"] == site and
                                   (item["ended"] or stamp) > period_start and item["started"] < stamp)
                merged = []
                for left, right in intervals:
                    if right <= left: continue
                    if merged and left <= merged[-1][1]: merged[-1][1] = max(merged[-1][1], right)
                    else: merged.append([left, right])
                downtime = sum(right - left for left, right in merged)
                measured = max(1, stamp - period_start)
                checks_row = self.db.execute(
                    "SELECT COUNT(*),COALESCE(SUM(ok),0) FROM health_checks WHERE site=? AND ts>=?", (site, period_start)).fetchone()
                availability[site] = {"checks": checks_row[0], "successful": checks_row[1],
                                      "expected": checks_row[0], "downtime_seconds": downtime,
                                      "measured_seconds": measured,
                                      "percent": round(max(0, measured - downtime) / measured * 100, 2)}
        return {"range": {"start": chart_start, "end": stamp, "bucket_seconds": bucket_seconds,
                           "health_bucket_seconds": health_bucket_seconds,
                           "health_interval_seconds": self.health_seconds},
                "samples": samples, "traffic": traffic, "visits": visits, "visitors": visitors,
                "visitor_history": visitor_history,
                "availability": availability, "health_history": health_history,
                "summary": summary, "http_errors": errors,
                "error_summary": error_summary, "events": events, "outages": outages}
