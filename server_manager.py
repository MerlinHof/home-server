#!/usr/bin/env python3
"""KISS home-server controller for Ubuntu 26.04 LTS Desktop.

Standard-library only. Caddy owns ports 80/443 and TLS; this manager discovers
sites, updates Namecheap DDNS, supervises Python apps, reloads Caddy and records
monitoring data. Run ``python3 server_manager.py --help``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import queue
import pwd
import re
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import tempfile
import sys
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from support.monitoring import MonitoringStore
from support.deployments import DeploymentService, github_config, server_update_config, site_update_interval
from support.site_config import compact_global, compact_site, RUNTIME_FIELDS
from support.site_lock import LockServer, PREFIX as LOCK_PREFIX, PORT as LOCK_PORT
from support.php_runtime import PHP_PACKAGES, PHP_SOCKET, fpm_running, fpm_service

ROOT = Path(__file__).resolve().parent
SERVER_CONFIG_FILE = ROOT / "config.json"
SITES_DIR = ROOT / "websites"
RUNTIME = ROOT / ".server_runtime"
LOG_DIR = RUNTIME / "logs"
CADDYFILE = RUNTIME / "Caddyfile"
STATE_FILE = RUNTIME / "state.json"
HISTORY_FILE = RUNTIME / "monitoring.sqlite3"
MONITORING_SNAPSHOT_FILE = RUNTIME / "monitoring-current.json"
SITE_CONTROL_FILE = RUNTIME / "site-control.json"
CONTROL_COMMAND_DIR = RUNTIME / "control-commands"
PRIVILEGED_REQUEST_DIR = RUNTIME / "privileged-requests"
UPDATE_INSTALL_STATE_FILE = RUNTIME / "update-install.json"
MANAGER_LOG = LOG_DIR / "manager.log"


def load_server_config() -> dict[str, Any]:
    """Load and strictly validate the small, global server configuration."""
    try:
        data = json.loads(SERVER_CONFIG_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (json.JSONDecodeError, OSError) as exc:
        raise SystemExit(f"Invalid {SERVER_CONFIG_FILE}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"Invalid {SERVER_CONFIG_FILE}: root must be an object")
    allowed = {"monitoring", "manager", "python", "logs", "server_control", "server_updates", "site_updates"}
    unknown = set(data) - allowed
    if unknown:
        raise SystemExit(f"Invalid {SERVER_CONFIG_FILE}: unknown section {sorted(unknown)[0]!r}")
    for section in allowed:
        if not isinstance(data.get(section, {}), dict):
            raise SystemExit(f"Invalid {SERVER_CONFIG_FILE}: {section!r} must be an object")
    try:
        server_update_config(data.get("server_updates", {}))
        site_update_interval(data.get("site_updates", {}))
    except ValueError as error: raise SystemExit(f"Invalid {SERVER_CONFIG_FILE}: {error}") from error
    numeric_limits = {
        "monitoring": {"snapshot_seconds": (1, 60)},
        "manager": {"ddns_refresh_seconds": (60, 86400), "history_sample_seconds": (5, 3600), "extended_metrics_seconds": (5, 3600), "site_scan_seconds": (10, 3600), "health_check_seconds": (15, 86400)},
        "python": {"port_min": (1024, 65535), "port_max": (1024, 65535)},
        "logs": {"backend_max_mb": (1, 1024), "backend_backups": (1, 50)},
    }
    for section, keys in numeric_limits.items():
        for key, (lo, hi) in keys.items():
            if key in data.get(section, {}):
                value = data[section][key]
                if type(value) is not int or not lo <= value <= hi:
                    raise SystemExit(f"Invalid {SERVER_CONFIG_FILE}: {section}.{key} must be an integer from {lo} to {hi}")
    if data.get("python", {}).get("port_min", 8099) > data.get("python", {}).get("port_max", 8999):
        raise SystemExit(f"Invalid {SERVER_CONFIG_FILE}: python.port_min must not exceed python.port_max")
    upload_gb = data.get("server_control", {}).get("max_upload_size_gb", 10)
    if isinstance(upload_gb, bool) or not isinstance(upload_gb, int) or not 1 <= upload_gb <= 100:
        raise SystemExit(f"Invalid {SERVER_CONFIG_FILE}: server_control.max_upload_size_gb must be an integer from 1 to 100")
    return data


SERVER_CONFIG = load_server_config()


def integer_setting(section: str, key: str, default: int, limits: tuple[int, int]) -> int:
    value = SERVER_CONFIG.get(section, {}).get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not limits[0] <= value <= limits[1]:
        raise SystemExit(f"Invalid {SERVER_CONFIG_FILE}: {section}.{key} must be an integer from {limits[0]} to {limits[1]}")
    return value



DDNS_SECONDS = integer_setting("manager", "ddns_refresh_seconds", 300, (60, 86400))
SNAPSHOT_SECONDS = integer_setting("monitoring", "snapshot_seconds", 5, (1, 60))
HISTORY_SECONDS = integer_setting("manager", "history_sample_seconds", 15, (5, 3600))
EXTENDED_METRICS_SECONDS = integer_setting("manager", "extended_metrics_seconds", 15, (5, 3600))
CONFIG_SECONDS = integer_setting("manager", "site_scan_seconds", 60, (10, 3600))
HEALTH_SECONDS = integer_setting("manager", "health_check_seconds", 60, (15, 86400))
PYTHON_PORT_MIN = integer_setting("python", "port_min", 8099, (1024, 65535))
PYTHON_PORT_MAX = integer_setting("python", "port_max", 8999, (1024, 65535))
if PYTHON_PORT_MIN > PYTHON_PORT_MAX:
    raise SystemExit(f"Invalid {SERVER_CONFIG_FILE}: python.port_min must not exceed python.port_max")
PORT_RANGE = range(PYTHON_PORT_MIN, PYTHON_PORT_MAX + 1)
BACKEND_LOG_MAX_BYTES = integer_setting("logs", "backend_max_mb", 10, (1, 1024)) * 1_000_000
BACKEND_LOG_BACKUPS = integer_setting("logs", "backend_backups", 5, (1, 50))
DOMAIN_RE = re.compile(r"^(localhost|(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})$")
SITE_ERRORS: list[str] = []

log = logging.getLogger("server-manager")


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def atomic_json(path: Path, data: dict[str, Any], mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError(f"Cannot read {path}: {exc}") from exc


def setup_logging(verbose: bool = False) -> None:
    RUNTIME.mkdir(exist_ok=True)
    LOG_DIR.mkdir(exist_ok=True)
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    log.addHandler(console)
    try:
        file_handler = RotatingFileHandler(MANAGER_LOG, maxBytes=5_000_000, backupCount=5)
        file_handler.setFormatter(fmt)
        log.addHandler(file_handler)
    except OSError:
        log.warning("No write access to %s", MANAGER_LOG)


def validate_domain(value: str) -> str:
    domain = value.strip().lower().rstrip(".")
    if not DOMAIN_RE.fullmatch(domain):
        raise ValueError(f"Invalid domain: {value!r}")
    return domain


def safe_relative(value: str, base: Path) -> Path:
    if not value or Path(value).is_absolute():
        raise ValueError(f"Expected a relative path, got {value!r}")
    resolved = (base / value).resolve()
    if resolved != base.resolve() and base.resolve() not in resolved.parents:
        raise ValueError(f"Path leaves website folder: {value!r}")
    return resolved


def write_site_config(path: Path, config: dict, original=None) -> None:
    """Replace with an owner-only file; avoid overwriting a concurrent manual edit."""
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".config-", delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write((json.dumps(config, indent=2, ensure_ascii=False) + "\n").encode())
            handle.flush()
            os.fsync(handle.fileno())
            if original is not None and path.read_bytes() != original:
                return
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def validate_lock_scope(cfg):
    if cfg.get("password") and (not cfg.get("public") or "localhost" in [cfg.get("domain"), *cfg.get("aliases", [])]):
        raise ValueError("A website password lock needs an HTTPS domain; enable public routing first")


def load_sites(*, compact: bool = False) -> dict[str, dict[str, Any]]:
    SITE_ERRORS.clear()
    sites: dict[str, dict[str, Any]] = {}
    if not SITES_DIR.exists():
        return sites
    used_ports: set[int] = set()
    used_domains: set[str] = set()
    for folder in sorted(p for p in SITES_DIR.iterdir() if p.is_dir() and not p.name.startswith(".")):
        config_path = folder / "config.json"
        if not config_path.exists():
            log.warning("Ignoring %s: config.json is missing", folder.name)
            continue
        try:
            original = config_path.read_bytes()
            raw = json.loads(original)
            cfg = saved = compact_site(raw)
            cfg = saved.copy()
            if not isinstance(cfg.get("public", False), bool):
                raise ValueError("public must be true or false")
            kind = cfg.get("type")
            if kind not in {"python", "php", "static", "proxy"}:
                raise ValueError("type must be 'python', 'php', 'static' or 'proxy'")
            common = {"public", "domain", "aliases", "type", "health_path", "ddns", "security", "note", "github", "password", "favicon"}
            if "github" in cfg:
                if kind not in {"static", "python", "php"} or folder.name == "server_dashboard":
                    raise ValueError("GitHub deployments require a static, Python or PHP website")
                cfg["github"] = github_config(cfg["github"])
            type_keys = RUNTIME_FIELDS[kind]
            unknown = set(cfg) - common - type_keys
            if unknown:
                raise ValueError(f"unknown setting: {sorted(unknown)[0]}")
            cfg.setdefault("public", False)
            if not isinstance(cfg.get("aliases", []), list):
                raise ValueError("aliases must be a list")
            health_path = cfg.get("health_path", "/")
            if not isinstance(health_path, str) or not health_path.startswith("/") or "?" in health_path or "#" in health_path:
                raise ValueError("health_path must be an absolute URL path without a query or fragment")
            if not isinstance(cfg.get("ddns", {}), dict) or not isinstance(cfg.get("security", {}), dict):
                raise ValueError("ddns and security must be objects")
            if kind == "python" and not isinstance(cfg.get("environment", {}), dict):
                raise ValueError("environment must be an object")
            if kind == "php":
                rewrites = cfg.get("rewrites", [])
                if not isinstance(rewrites, list) or len(rewrites) > 20:
                    raise ValueError("rewrites must be a list containing at most 20 rules")
                for rule in rewrites:
                    if not isinstance(rule, dict) or set(rule) != {"source", "target"}:
                        raise ValueError("each rewrite needs exactly source and target")
                    source, target = rule["source"], rule["target"]
                    if (not isinstance(source, str) or len(source) > 500 or not source.startswith("^/") or
                            not source.endswith("$") or "(?" in source):
                        raise ValueError("rewrite source must be a simple anchored path regex (^/...$)")
                    try: compiled = re.compile(source)
                    except re.error as error: raise ValueError(f"invalid rewrite source: {error}") from error
                    if (not isinstance(target, str) or len(target) > 1000 or not target.startswith("/") or
                            "\r" in target or "\n" in target):
                        raise ValueError("rewrite target must be an internal absolute path")
                    for reference in re.findall(r"\$(\d+)", target):
                        if int(reference) > compiled.groups: raise ValueError(f"rewrite target references missing group ${reference}")
                private_paths = cfg.get("private_paths", [])
                if (not isinstance(private_paths, list) or len(private_paths) > 50 or
                        any(not isinstance(path, str) or not path.startswith("/") or len(path) > 500 or
                            "\r" in path or "\n" in path for path in private_paths)):
                    raise ValueError("private_paths must contain at most 50 absolute path patterns")
            domain = validate_domain(str(cfg.get("domain", "")))
            aliases = [validate_domain(str(x)) for x in cfg.get("aliases", [])]
            domains = [domain, *aliases]
            if len(domains) != len(set(domains)):
                raise ValueError("domain and aliases must not contain duplicates")
            validate_lock_scope({**cfg, "domain": domain, "aliases": aliases})
            if cfg.get("password") and folder.name == "server_dashboard":
                raise ValueError("Observatory already has its own sign-in; use website locks for hosted sites")
            if "favicon" in cfg and not isinstance(cfg["favicon"], str):
                raise ValueError("favicon must be a path relative to website/")
            duplicates = used_domains.intersection(domains)
            if duplicates:
                raise ValueError(f"domain is already used by another site: {sorted(duplicates)[0]}")
            def compact_on_disk():
                if compact and (saved != raw or config_path.stat().st_mode & 0o077) and not config_path.is_symlink():
                    try: write_site_config(config_path, saved, original)
                    except OSError: log.warning("Could not compact %s; check file ownership and permissions", config_path)
            website = (folder / "website").resolve()
            if kind == "static" and "github" in cfg and website.is_dir() and not any(website.iterdir()):
                compact_on_disk()
                continue  # First deployment pending, do not publish an empty root.
            port = None
            entry = None
            upstream = None
            if kind == "python":
                if not website.is_dir():
                    raise ValueError("website/ directory is missing")
                port = int(cfg.get("port", 0))
                if port not in PORT_RANGE or port in used_ports or port == LOCK_PORT:
                    raise ValueError(f"python port must be unique and between {PYTHON_PORT_MIN} and {PYTHON_PORT_MAX}")
                used_ports.add(port)
                entry = safe_relative(str(cfg.get("entrypoint", "server.py")), website)
                if "github" in cfg and not entry.is_file():
                    compact_on_disk()
                    continue  # First deployment pending.
                if not entry.is_file() or entry.suffix != ".py":
                    raise ValueError("entrypoint must be an existing .py file in website/")
            elif kind in {"php", "static"}:
                if not website.is_dir():
                    raise ValueError("website/ directory is missing")
                static_root = safe_relative(str(cfg.get("root", ".")), website)
                if not static_root.is_dir():
                    if "github" in cfg:
                        compact_on_disk()
                        continue  # First deployment pending.
                    raise ValueError(f"{kind} root is not a directory")
                website = static_root
                if kind == "php":
                    port = int(cfg.get("port", 0))
                    if port not in PORT_RANGE or port in used_ports or port == LOCK_PORT:
                        raise ValueError(f"PHP port must be unique and between {PYTHON_PORT_MIN} and {PYTHON_PORT_MAX}")
                    used_ports.add(port)
                    if not ((website / "index.php").is_file() or (website / "index.html").is_file()):
                        if "github" in cfg:
                            compact_on_disk()
                            continue  # First deployment pending.
                        raise ValueError("PHP root must contain index.php or index.html")
            else:
                parsed = urlsplit(str(cfg.get("upstream", "")))
                if (parsed.scheme not in {"http", "https"} or not parsed.hostname or
                        parsed.username or parsed.password or
                        parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
                    raise ValueError("proxy upstream must look like http://192.168.1.10:80 without a path")
                try:
                    host_ip = ipaddress.ip_address(parsed.hostname)
                except ValueError:
                    host_ip = None
                if host_ip is not None and not (host_ip.is_private or host_ip.is_loopback):
                    raise ValueError("proxy IP upstream must be a private or loopback address")
                if host_ip is None and not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?", parsed.hostname):
                    raise ValueError("invalid proxy upstream hostname")
                upstream_port = parsed.port or (443 if parsed.scheme == "https" else 80)
                if not 1 <= upstream_port <= 65535:
                    raise ValueError("invalid proxy upstream port")
                upstream_host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
                upstream = f"{parsed.scheme}://{upstream_host}:{upstream_port}"
                website = None
            cfg.update({"_name": folder.name, "_folder": folder, "_root": website,
                        "_domain": domain, "_aliases": aliases, "_port": port,
                        "_entry": entry, "_upstream": upstream})
            compact_on_disk()
            sites[folder.name] = cfg
            used_domains.update(domains)
        except (ValueError, TypeError, OSError) as exc:
            message = f"Invalid {config_path}: {exc}"
            SITE_ERRORS.append(message)
            log.error("%s", message)
    return sites


def caddy_escape(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def make_caddyfile(sites: dict[str, dict[str, Any]], *, validation: bool = False, lock_available: bool = True) -> str:
    lines = ["# Generated by server_manager.py. Do not edit.", ""]
    for name, cfg in sites.items():
        if not cfg["public"] and cfg["type"] != "php":
            continue
        domains = [cfg["_domain"], *cfg["_aliases"]]
        # Keep the bundled smoke-test simple: public names get automatic HTTPS,
        # while localhost deliberately uses plain HTTP and needs no local CA trust.
        addresses = [f"http://{item}" if item == "localhost" else item for item in domains] if cfg["public"] else []
        if cfg["type"] == "php" and not cfg.get("password"):
            addresses.append(f"http://:{cfg['_port']}")
        address = ", ".join(addresses)
        sec = cfg.get("security", {})
        max_body = str(sec.get("max_request_body", "10MB"))
        if not re.fullmatch(r"\d+(?:B|KB|MB|GB|KiB|MiB|GiB)", max_body, re.I):
            max_body = "10MB"
        access_log = LOG_DIR / f"access-{name}.json"
        lines += [f"{address} {{", "\tencode zstd gzip", "\theader {",
                  '\t\tX-Content-Type-Options "nosniff"', '\t\tX-Frame-Options "SAMEORIGIN"',
                  '\t\tReferrer-Policy "strict-origin-when-cross-origin"',
                  '\t\tPermissions-Policy "camera=(), microphone=(), geolocation=()"']
        if sec.get("hsts", cfg["_domain"] != "localhost"):
            lines.append('\t\tStrict-Transport-Security "max-age=31536000"')
        lines += ["\t}", "\trequest_body {", f"\t\tmax_size {max_body}", "\t}", "\tlog {"]
        if validation:
            # `caddy validate` provisions log writers. Using stderr prevents a
            # normal-user preflight check from creating private access-log files
            # which the system Caddy account cannot subsequently open.
            lines.append("\t\toutput stderr")
        else:
            lines += [f"\t\toutput file {caddy_escape(str(access_log))} {{",
                      "\t\t\troll_size 10MiB", "\t\t\troll_keep 7",
                      "\t\t\troll_keep_for 168h", "\t\t}"]
        lines += ["\t\tformat json", "\t}"]
        if cfg.get("password") and not lock_available:
            lines += ['\trespond "Website authentication is unavailable" 503', "}", ""]
            continue
        if cfg.get("password"):
            # Everything except the dedicated login route passes the gateway,
            # before any rewrite, file serving or backend dispatch.
            lines += [f"\t@observatory_login path {LOCK_PREFIX}/login",
                      f"\t@observatory_internal path {LOCK_PREFIX} {LOCK_PREFIX}/*",
                      "\troute {",
                      f"\t\treverse_proxy @observatory_login 127.0.0.1:{LOCK_PORT} {{",
                      f"\t\t\theader_up X-Observatory-Site {caddy_escape(name)}",
                      "\t\t\theader_up X-Observatory-Host {http.request.hostport}",
                      "\t\t\theader_up X-Observatory-Client {remote_host}",
                      "\t\t}", "\t\trespond @observatory_internal 404",
                      f"\t\tforward_auth 127.0.0.1:{LOCK_PORT} {{",
                      f"\t\t\turi {LOCK_PREFIX}/verify",
                      f"\t\t\theader_up X-Observatory-Site {caddy_escape(name)}",
                      "\t\t\theader_up X-Observatory-Host {http.request.hostport}",
                      "\t\t}",
                      '\t\trequest_header Cookie "^__Host-observatory-site=[^;]*(;[ ]*)?" ""',
                      '\t\trequest_header Cookie ";[ ]*__Host-observatory-site=[^;]*" ""']
            if not cfg["password"].get("remember"):
                # The browser must contact the lock on each new document load.
                lines += ['\t\theader >Cache-Control "private, no-store"']
        app_start = len(lines)

        if "github" in cfg and cfg["type"] in {"static", "php"}:
            # Keep protected data and credential files out of the web document root.
            protected_paths = ["/.env*", "*/.env*", "*.db*", "*.sqlite*", "*.pem", "*.key", "/.git/*"]
            for private in ["data", "userdata", "user_data", "uploads", "storage", "backups", "logs", "secrets", *cfg["github"]["preserve"]]:
                base = cfg.get("root", ".")
                if base != "." and private.startswith(base + "/"): private = private[len(base)+1:]
                if not re.fullmatch(r"[A-Za-z0-9_./-]+", private): continue
                protected_paths.extend(["/" + private, "/" + private + "/*"])
            lines += ["\t@github_private path " + " ".join(caddy_escape(p) for p in protected_paths), "\trespond @github_private 404"]
        if cfg["type"] == "python":
            lines += [f"\treverse_proxy 127.0.0.1:{cfg['_port']} {{",
                      "\t\ttransport http {", "\t\t\tdial_timeout 3s",
                      "\t\t\tresponse_header_timeout 60s", "\t\t}", "\t}"]
        elif cfg["type"] == "static":
            lines += [f"\troot * {caddy_escape(str(cfg['_root']))}", "\tfile_server"]
        elif cfg["type"] == "php":
            private_paths = ["/.env", "/.env.*", "/.git/*", "/composer.json", "/composer.lock",
                             "/data/*", "/backups/*", "/storage/*", *cfg.get("private_paths", [])]
            lines += ["\t@php_private path " + " ".join(caddy_escape(path) for path in private_paths),
                      "\trespond @php_private 404"]
            for index, rule in enumerate(cfg.get("rewrites", [])):
                matcher = f"rewrite_{re.sub(r'[^a-zA-Z0-9_]', '_', name)}_{index}"
                pattern, target = rule["source"], re.sub(
                    r"\$(\d+)", lambda item: "{re." + matcher + "." + item.group(1) + "}", rule["target"])
                lines += [f"\t@{matcher} path_regexp {matcher} {caddy_escape(pattern)}",
                          f"\trewrite @{matcher} {caddy_escape(target)}"]
            lines += [f"\troot * {caddy_escape(str(cfg['_root']))}",
                      f"\tphp_fastcgi unix/{PHP_SOCKET}", "\tfile_server"]
        else:
            lines.append(f"\treverse_proxy {cfg['_upstream']}")
        if cfg.get("password"):
            lines[app_start:] = ["\t" + line for line in lines[app_start:]]
            lines.append("\t}")
        lines += ["}", ""]
    return "\n".join(lines)


def prepare_runtime_access_logs(sites: dict[str, dict[str, Any]]) -> None:
    """Create live access logs with an ACL-effective group mask.

    Caddy's validation may otherwise create a new file as mode 0600. Although
    the inherited ACL still names the caddy user, a zero ACL mask makes that
    permission ineffective. Creating/chmodding to 0660 activates the inherited
    Caddy ACL before validation and reload.
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    setfacl = shutil.which("setfacl")
    if setfacl:
        # Caddy owns files it creates during rotation. A named ACL for the
        # manager user (not merely the directory owner/group entries) ensures
        # rotated files remain readable/writable by both processes.
        result = run_command([setfacl, "-d", "-m", f"u:{os.getuid()}:rwX", str(LOG_DIR)])
        if result.returncode:
            log.warning("Could not set rotation-safe manager ACL on %s: %s", LOG_DIR, result.stderr.strip())
    for name in sites:
        access_log = LOG_DIR / f"access-{name}.json"
        try:
            descriptor = os.open(access_log, os.O_WRONLY | os.O_CREAT, 0o660)
            try:
                # Only an owner may change a file's mode. Rotated access logs
                # are owned by Caddy, but the inherited ACL already grants the
                # manager access, so chmod is unnecessary for those files.
                if os.fstat(descriptor).st_uid == os.getuid():
                    os.fchmod(descriptor, 0o660)
            finally:
                os.close(descriptor)
        except OSError:
            # A monitoring-log permission problem must never prevent websites
            # and Python backends from starting. The installer can repair an
            # already-rotated file; the default ACL protects future rotations.
            log.error("Cannot access %s; traffic history is temporarily incomplete. Rerun install to repair it.",
                      access_log)


def site_tree_signature(folder: Path) -> tuple[tuple[str, int, int], ...]:
    """Describe paths and permission-changing metadata in one website tree."""
    values = []
    for path in [folder, *folder.rglob("*")]:
        try:
            stat = path.stat()
            values.append((str(path.relative_to(folder)), stat.st_mode, stat.st_ctime_ns))
        except OSError:
            continue
    return tuple(values)


def prepare_caddy_site_files(sites: dict[str, dict[str, Any]],
                             prepared: dict[str, tuple[tuple[str, int, int], ...]]) -> None:
    """Give Caddy read/traverse ACLs on new or permission-changed site trees."""
    setfacl = shutil.which("setfacl")
    reader_accounts = ["caddy", "www-data"]
    try:
        for account in reader_accounts:
            pwd.getpwnam(account)
    except KeyError:
        return
    if not setfacl:
        log.error("setfacl is missing; rerun the installer to repair Caddy site permissions")
        return
    if any(cfg["type"] == "php" for cfg in sites.values()):
        owner_home = Path(pwd.getpwuid(ROOT.stat().st_uid).pw_dir).resolve()
        ancestors, cursor = [owner_home], ROOT.parent
        while cursor != owner_home:
            ancestors.append(cursor); cursor = cursor.parent
        ancestors.append(ROOT)
        result = run_command([setfacl, "-m", "g:www-data:x", *map(str, ancestors)])
        if result.returncode:
            log.error("Could not give PHP-FPM traversal access: %s", result.stderr.strip())
    active_names = set(sites)
    for old_name in set(prepared) - active_names:
        del prepared[old_name]
    for name, cfg in sites.items():
        if cfg["type"] == "proxy":
            continue
        website = cfg["_folder"] / "website"
        before = site_tree_signature(website)
        if prepared.get(name) == before:
            continue
        access_accounts = [("caddy", "rX"), ("www-data", "rwX" if cfg["type"] == "php" else "rX")]
        acl_args = [value for account, permission in access_accounts
                    for value in ("-m", f"u:{account}:{permission}")]
        result = run_command([setfacl, "-R", *acl_args, str(website)])
        if result.returncode:
            log.error("Could not give Caddy access to %s: %s", name, result.stderr.strip())
            continue
        directories = [website, *(p for p in website.rglob("*") if p.is_dir())]
        default_acl = [value for account, permission in access_accounts
                       for value in ("-m", f"d:u:{account}:{permission}")]
        result = run_command([setfacl, *default_acl, *map(str, directories)])
        if result.returncode:
            log.error("Could not set inherited Caddy access for %s: %s", name, result.stderr.strip())
            continue
        if cfg["type"] == "php":
            # Ask the fixed-action root helper to establish stable www-data
            # group ownership. Named ACL identities can become unmapped inside
            # hardened service namespaces on some Ubuntu installations.
            PRIVILEGED_REQUEST_DIR.mkdir(parents=True, exist_ok=True)
            atomic_json(PRIVILEGED_REQUEST_DIR / f"{time.time_ns()}.json",
                        {"action": f"repair-php-site:{name}"}, 0o600)
        prepared[name] = site_tree_signature(website)
        log.info("Prepared Caddy file access for %s", name)


def run_command(args: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, text=True, capture_output=True, check=check)


def caddy_reload() -> bool:
    caddy = shutil.which("caddy")
    if not caddy:
        log.error("Caddy is not installed; run: sudo python3 server_manager.py install")
        return False
    valid = run_command([caddy, "validate", "--config", str(CADDYFILE), "--adapter", "caddyfile"])
    if valid.returncode:
        log.error("Caddy config rejected: %s", valid.stderr.strip())
        return False
    reload_result = run_command([caddy, "reload", "--config", str(CADDYFILE), "--adapter", "caddyfile"])
    if reload_result.returncode:
        log.error("Caddy reload failed: %s", reload_result.stderr.strip())
        return False
    log.info("Caddy configuration reloaded")
    return True


def public_ipv4() -> str | None:
    for url in ("https://api.ipify.org", "https://checkip.amazonaws.com"):
        try:
            req = Request(url, headers={"User-Agent": "UbuntuServerManager/1"})
            value = urlopen(req, timeout=10).read(64).decode().strip()
            socket.inet_aton(value)
            if value.count(".") == 3:
                return value
        except (OSError, URLError, ValueError):
            continue
    return None


def split_namecheap_domain(fqdn: str) -> tuple[str, str]:
    labels = fqdn.split(".")
    if len(labels) < 2:
        raise ValueError(f"Namecheap DDNS needs a public domain, not {fqdn}")
    return ".".join(labels[-2:]), ".".join(labels[:-2]) or "@"


def update_namecheap(site: dict[str, Any], ip: str) -> bool:
    ddns = site.get("ddns", {})
    if not ddns.get("enabled", False):
        return True
    if ddns.get("provider", "namecheap") != "namecheap":
        log.error("%s: only Namecheap DDNS is supported", site["_name"])
        return False
    password = str(ddns.get("password", ""))
    placeholders = ("REPLACE_", "PASTE_", "CHANGE_", "YOUR_", "DEIN_")
    if not password or password.upper().startswith(placeholders):
        log.error("%s: DDNS is enabled but its password is missing", site["_name"])
        return False
    root_domain, inferred_host = split_namecheap_domain(site["_domain"])
    hosts = ddns.get("hosts") or [inferred_host]
    success = True
    for host in hosts:
        query = urlencode({"host": str(host), "domain": root_domain, "password": password, "ip": ip})
        try:
            body = urlopen("https://dynamicdns.park-your-domain.com/update?" + query, timeout=15).read()
            # Namecheap currently sometimes declares UTF-16 while returning
            # UTF-8/ASCII bytes. Decode first and remove that unreliable XML
            # declaration so ElementTree can parse the actual response.
            text = body.decode("utf-8", errors="replace")
            text = re.sub(r"^\ufeff?<\?xml[^?]*\?>", "", text, count=1).lstrip()
            root = ET.fromstring(text)
            code = (root.findtext("ErrCount") or "1").strip()
            if code != "0":
                errors = [x.text or "unknown" for x in root.findall("./errors/Err")]
                raise ValueError(", ".join(errors) or "Namecheap returned an error")
            log.info("Updated Namecheap DDNS: %s.%s -> %s", host, root_domain, ip)
        except (OSError, URLError, ET.ParseError, ValueError) as exc:
            log.error("Namecheap update failed for %s.%s: %s", host, root_domain, exc)
            success = False
    return success


class Backend:
    def __init__(self, cfg: dict[str, Any], previous_restarts: int = 0):
        self.cfg = cfg
        self.process: subprocess.Popen[Any] | None = None
        self.started: str | None = None
        self.started_mono = 0.0
        self.restarts = previous_restarts
        self.log_handle: Any = None

    def start(self, restart: bool = False) -> None:
        if restart:
            self.restarts += 1
        env = os.environ.copy()
        env.update({str(k): str(v) for k, v in self.cfg.get("environment", {}).items()})
        host = "127.0.0.1" if self.cfg.get("password") else "0.0.0.0"
        if self.cfg.get("password"):
            env.update({"BIND_HOST": host, "HOST": host})
        env.update({"SERVER_HOST": host, "SERVER_PORT": str(self.cfg["_port"]),
                    "PYTHONUNBUFFERED": "1"})
        backend_log = LOG_DIR / f"backend-{self.cfg['_name']}.log"
        self.log_handle = open(backend_log, "ab", buffering=0)
        self.process = subprocess.Popen(
            [sys.executable, str(self.cfg["_entry"])], cwd=self.cfg["_root"], env=env,
            stdin=subprocess.DEVNULL, stdout=self.log_handle, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self.started = now()
        self.started_mono = time.monotonic()
        log.info("Started %s on %s:%s (pid %s)",
                 self.cfg["_name"], host, self.cfg["_port"], self.process.pid)

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
                self.process.wait(timeout=10)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if self.log_handle:
            self.log_handle.close()
        self.process = None

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None


def site_runtime_fingerprint(cfg: dict[str, Any]) -> str:
    """Return the configuration subset that requires a backend restart."""
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)


def rotate_backend_log(name: str) -> None:
    """Bound a backend log without replacing its inode while its process writes."""
    path = LOG_DIR / f"backend-{name}.log"
    try:
        if path.stat().st_size <= BACKEND_LOG_MAX_BYTES:
            return
        path.with_name(path.name + f".{BACKEND_LOG_BACKUPS}").unlink(missing_ok=True)
        for number in range(BACKEND_LOG_BACKUPS - 1, 0, -1):
            source = path.with_name(path.name + f".{number}")
            if source.exists():
                source.replace(path.with_name(path.name + f".{number + 1}"))
        shutil.copy2(path, path.with_name(path.name + ".1"))
        with path.open("r+b") as handle:
            handle.truncate(0)
    except (FileNotFoundError, PermissionError, OSError) as exc:
        log.warning("Could not rotate backend log for %s: %s", name, exc)


def read_cpu_ticks() -> tuple[int, int] | None:
    try:
        values = [int(value) for value in Path("/proc/stat").read_text().splitlines()[0].split()[1:]]
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return sum(values), idle
    except (FileNotFoundError, ValueError, IndexError):
        return None


def io_counters() -> dict[str, float]:
    values: dict[str, float] = {"time": time.monotonic(), "rx": 0, "tx": 0}
    try:
        for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
            interface, fields_text = line.split(":", 1)
            if interface.strip() != "lo":
                fields = fields_text.split(); values["rx"] += int(fields[0]); values["tx"] += int(fields[8])
    except (FileNotFoundError, ValueError, IndexError):
        pass
    cpu = read_cpu_ticks()
    if cpu:
        values.update({"cpu_total": cpu[0], "cpu_idle": cpu[1]})
    return values


def system_metrics(previous: dict[str, float] | None = None) -> tuple[dict[str, Any], dict[str, float]]:
    usage = shutil.disk_usage(ROOT)
    loads = os.getloadavg()
    counters = io_counters()
    result: dict[str, Any] = {
        "load_average_1m": round(loads[0], 2), "cpu_count": os.cpu_count() or 1,
        "disk_total_bytes": usage.total, "disk_used_bytes": usage.used,
        "disk_free_bytes": usage.free,
        "disk_used_percent": round(usage.used / usage.total * 100, 1) if usage.total else 0,
    }
    if previous:
        elapsed = counters["time"] - previous.get("time", counters["time"])
        total_delta = counters.get("cpu_total", 0) - previous.get("cpu_total", 0)
        if total_delta > 0:
            idle_delta = counters.get("cpu_idle", 0) - previous.get("cpu_idle", 0)
            result["cpu_used_percent"] = round((1 - idle_delta / total_delta) * 100, 1)
        if elapsed > 0:
            for output, key in (("network_receive_bytes_per_second", "rx"),
                                ("network_send_bytes_per_second", "tx")):
                result[output] = max(0, round((counters[key] - previous.get(key, counters[key])) / elapsed))
    try:
        meminfo = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, value = line.split(":", 1)
            meminfo[key] = int(value.strip().split()[0]) * 1024
        total, available = meminfo["MemTotal"], meminfo["MemAvailable"]
        result.update({"memory_total_bytes": total, "memory_available_bytes": available,
                       "memory_used_bytes": total - available,
                       "memory_used_percent": round((total - available) / total * 100, 1)})
    except (FileNotFoundError, KeyError, ValueError):
        pass
    try:
        result["system_uptime_seconds"] = int(float(Path("/proc/uptime").read_text().split()[0]))
    except (FileNotFoundError, ValueError, IndexError):
        pass
    try:
        result["temperature_c"] = round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000, 1)
    except (FileNotFoundError, ValueError, OSError):
        pass
    result.update({"network_received_bytes": int(counters["rx"]), "network_sent_bytes": int(counters["tx"])})
    return result, counters


def _sys_value(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def extended_system_metrics() -> dict[str, Any]:
    """Portable best-effort metrics; absent hardware simply produces absent fields."""
    result: dict[str, Any] = {"hostname": socket.gethostname(), "kernel": platform.release(),
                              "architecture": platform.machine(), "process_count": 0}
    try:
        os_release = Path("/etc/os-release").read_text()
        match = re.search(r'^PRETTY_NAME="?([^"\n]+)', os_release, re.M)
        if match: result["os_pretty_name"] = match.group(1)
    except OSError:
        pass
    try:
        result["process_count"] = sum(path.name.isdigit() for path in Path("/proc").iterdir())
    except OSError:
        pass
    frequencies = []
    for path in Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_cur_freq"):
        try: frequencies.append(int(path.read_text()) / 1000)
        except (OSError, ValueError): pass
    if frequencies: result["cpu_frequency_mhz"] = round(sum(frequencies) / len(frequencies))
    temperatures = []
    for path in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            value = int(path.read_text()) / 1000
            if 0 < value < 130: temperatures.append(value)
        except (OSError, ValueError): pass
    if temperatures: result["temperature_c"] = round(max(temperatures), 1)
    battery: dict[str, Any] = {}
    # UPower applies the platform's calibration and unit conversion. Prefer it
    # on desktops/laptops; raw sysfs remains the portable fallback.
    upower = shutil.which("upower")
    upower_device = None
    if upower:
        devices = run_command([upower, "-e"])
        if devices.returncode == 0:
            upower_device = next((line for line in devices.stdout.splitlines() if "battery_" in line), None)
    if upower_device:
        details = run_command([upower, "-i", upower_device])
        if details.returncode == 0:
            patterns = {
                "percentage": (r"^\s*percentage:\s*([\d.]+)%", float),
                "status": (r"^\s*state:\s*(.+)$", str),
                "cycle_count": (r"^\s*charge-cycles:\s*(\d+)", int),
                "power_watts": (r"^\s*energy-rate:\s*([\d.]+)\s*W", float),
                "health_percent": (r"^\s*capacity:\s*([\d.]+)%", float),
                "temperature_c": (r"^\s*temperature:\s*([\d.]+)\s*degrees", float),
            }
            for key, (pattern, convert) in patterns.items():
                match = re.search(pattern, details.stdout, re.M | re.I)
                if match:
                    value = match.group(1).strip()
                    battery[key] = value.title() if convert is str else round(convert(value), 1)
            remaining = re.search(r"^\s*time to (?:empty|full):\s*([\d.]+)\s*hours", details.stdout, re.M)
            if remaining:
                battery["time_remaining_seconds"] = round(float(remaining.group(1)) * 3600)
    batteries = [path for path in Path("/sys/class/power_supply").glob("*")
                 if (_sys_value(path / "type") or "").lower() == "battery"]
    if batteries and not battery:
        path = batteries[0]
        for key, filename in (("percentage", "capacity"), ("status", "status"), ("cycle_count", "cycle_count")):
            value = _sys_value(path / filename)
            if value is not None: battery[key] = int(value) if value.isdigit() else value
        def number(*names: str) -> int | None:
            for name in names:
                value = _sys_value(path / name)
                try: return int(value) if value is not None else None
                except ValueError: continue
            return None
        energy_full, charge_full = number("energy_full"), number("charge_full")
        energy_now, charge_now = number("energy_now"), number("charge_now")
        design = number("energy_full_design", "charge_full_design")
        full = energy_full or charge_full
        power = number("power_now")
        current = number("current_now")
        if power is None:
            voltage = number("voltage_now")
            if current is not None and voltage is not None: power = current * voltage // 1_000_000
        if energy_now is not None and energy_full:
            battery["percentage"] = round(energy_now / energy_full * 100, 1)
        elif charge_now is not None and charge_full:
            battery["percentage"] = round(charge_now / charge_full * 100, 1)
        if full and design: battery["health_percent"] = round(full / design * 100, 1)
        if power is not None: battery["power_watts"] = round(power / 1_000_000, 2)
        if power and energy_now is not None:
            battery["time_remaining_seconds"] = round(energy_now / power * 3600)
        elif current and charge_now is not None:
            battery["time_remaining_seconds"] = round(charge_now / current * 3600)
        result["battery"] = battery
    elif battery:
        result["battery"] = battery
    supplies = [(_sys_value(path / "online") == "1") for path in Path("/sys/class/power_supply").glob("*")
                if (_sys_value(path / "type") or "").lower() in {"mains", "usb", "usb_c"}]
    if supplies: result["on_ac_power"] = any(supplies)
    interfaces = []
    addresses: dict[str, list[str]] = {}
    ip_command = shutil.which("ip")
    ip_result = run_command([ip_command, "-j", "address", "show"]) if ip_command else None
    if ip_result and ip_result.returncode == 0:
        try:
            for item in json.loads(ip_result.stdout):
                addresses[item["ifname"]] = [entry["local"] for entry in item.get("addr_info", [])
                                               if entry.get("scope") in {"global", "site"}]
        except (json.JSONDecodeError, KeyError): pass
    wifi_interface = None
    for path in Path("/sys/class/net").glob("*"):
        name = path.name
        if name == "lo": continue
        is_wifi = (path / "wireless").exists() or name.startswith(("wl", "wlan"))
        if is_wifi: wifi_interface = name
        item: dict[str, Any] = {"name": name, "type": "Wi-Fi" if is_wifi else "Ethernet",
                                "state": _sys_value(path / "operstate"), "addresses": addresses.get(name, [])}
        speed = _sys_value(path / "speed")
        try:
            if speed and int(speed) > 0: item["speed_mbps"] = int(speed)
        except ValueError: pass
        interfaces.append(item)
    result["interfaces"] = interfaces
    if wifi_interface:
        wifi: dict[str, Any] = {"interface": wifi_interface}
        iw = shutil.which("iw")
        link = run_command([iw, "dev", wifi_interface, "link"]) if iw else None
        if link and link.returncode == 0:
            for pattern, key, convert in ((r"SSID:\s*(.+)", "ssid", str), (r"signal:\s*(-?[\d.]+)", "signal_dbm", float),
                                           (r"tx bitrate:\s*([\d.]+)", "link_speed_mbps", float)):
                match = re.search(pattern, link.stdout)
                if match: wifi[key] = convert(match.group(1).strip())
        if "signal_dbm" in wifi: wifi["signal_percent"] = round(max(0, min(100, 2 * (wifi["signal_dbm"] + 100))))
        survey = run_command([iw, "dev", wifi_interface, "survey", "dump"]) if iw else None
        survey_text = survey.stdout if survey and survey.returncode == 0 else ""
        active = re.search(r"channel active time:\s*(\d+)", survey_text); busy = re.search(r"channel busy time:\s*(\d+)", survey_text)
        if active and busy and int(active.group(1)): wifi["channel_utilization_percent"] = round(int(busy.group(1)) / int(active.group(1)) * 100, 1)
        nmcli = shutil.which("nmcli")
        if nmcli and ("ssid" not in wifi or "signal_percent" not in wifi):
            scan = run_command([nmcli, "-t", "-f", "IN-USE,SSID,SIGNAL,RATE,FREQ",
                                "device", "wifi", "list", "--rescan", "no"])
            if scan.returncode == 0:
                active_line = next((line for line in scan.stdout.splitlines() if line.startswith("*:")), None)
                if active_line:
                    fields = re.split(r"(?<!\\):", active_line)
                    if len(fields) >= 5:
                        wifi.setdefault("ssid", fields[1].replace("\\:", ":"))
                        try: wifi.setdefault("signal_percent", int(fields[2]))
                        except ValueError: pass
                        rate = re.search(r"[\d.]+", fields[3])
                        if rate: wifi.setdefault("link_speed_mbps", float(rate.group()))
                        try: wifi["frequency_mhz"] = int(fields[4])
                        except ValueError: pass
        result["wifi"] = wifi
    vcgencmd = shutil.which("vcgencmd")
    if vcgencmd:
        throttled = run_command([vcgencmd, "get_throttled"])
        if throttled.returncode == 0: result["raspberry_pi_throttled"] = throttled.stdout.strip().split("=", 1)[-1]
    return result


def package_update_status() -> dict[str, Any]:
    """Read cached APT metadata without refreshing or installing anything."""
    checked_at = now()
    result: dict[str, Any] = {"checked_at": checked_at, "available_count": 0,
                              "security_count": 0, "packages": [], "caddy_update": False,
                              "reboot_required": Path("/var/run/reboot-required").exists()}
    apt = shutil.which("apt")
    if not apt:
        result["error"] = "APT is unavailable"
        return result
    listing = run_command([apt, "list", "--upgradable"])
    if listing.returncode not in {0, 100}:
        result["error"] = listing.stderr.strip() or "Could not read available updates"
        return result
    packages: list[dict[str, Any]] = []
    security = 0
    for line in listing.stdout.splitlines():
        if not line or line.startswith("Listing") or "/" not in line:
            continue
        name, remainder = line.split("/", 1)
        fields = remainder.split()
        source = fields[0]
        is_security = "-security" in source
        packages.append({"name": name, "version": fields[1] if len(fields) > 1 else None,
                         "security": is_security})
        security += int(is_security)
    result.update({"available_count": len(packages), "security_count": security,
                   "packages": packages,
                   "caddy_update": any(package["name"] == "caddy" for package in packages)})
    return result



def caddy_is_running() -> bool:
    result = run_command(["systemctl", "is-active", "--quiet", "caddy"])
    return result.returncode == 0




class Manager:
    def __init__(self):
        self.running = True
        self.lock_gateway = None
        self.sites: dict[str, dict[str, Any]] = {}
        self.backends: dict[str, Backend] = {}
        self.started_at = now()
        self.started_mono = time.monotonic()
        state = read_json(STATE_FILE, {})
        self.last_ip: str | None = state.get("public_ip")
        self.last_ip_change: str | None = state.get("last_ip_change")
        self.update_signature: str | None = state.get("update_signature")
        self.config_text = ""
        self.prepared_site_trees: dict[str, tuple[tuple[str, int, int], ...]] = {}
        self.metric_counters = io_counters()
        self.extended_metrics = extended_system_metrics()
        self.caddy_running = caddy_is_running()
        self.last_ddns_success: str | None = None
        self.last_ddns_error: str | None = None
        self.latest_health: dict[str, dict[str, Any]] = {}
        self.update_status: dict[str, Any] = {"checked_at": None, "available_count": 0,
                                              "security_count": 0, "packages": [],
                                              "caddy_update": False, "reboot_required": False}
        self.monitoring = MonitoringStore(HISTORY_FILE, LOG_DIR, HISTORY_SECONDS, HEALTH_SECONDS)
        self.last_site_errors: tuple[str, ...] = ()
        self.state_lock = threading.Lock()
        self.paused: set[str] = set(read_json(SITE_CONTROL_FILE, {}).get("paused", []))
        self.offline_gap_recorded = False
        self.active_alerts: dict[str, dict[str, str]] = {}
        self.deployments = DeploymentService(ROOT)
        self.deployments.recover_interrupted()
        self.deploy_requests = queue.Queue(maxsize=100)
        self.deploy_results = queue.Queue()
        self.deploy_pending = set()
        self.deploy_thread = threading.Thread(target=self.deployment_worker, daemon=True, name="github-deployments")
        self.deploy_thread.start()

    def deployment_worker(self):
        while self.running:
            try: name, action, revision = self.deploy_requests.get(timeout=1)
            except queue.Empty: continue
            changed = False
            try:
                cfg, target, runtime_cfg = self.deployments.targets()[name]
                if action == "check":
                    status = self.deployments.check(name, cfg)
                    if cfg["auto_update"] and status.get("status") == "available":
                        changed = self.deployments.deploy(name, cfg, target, runtime_cfg, status["remote"])
                elif action == "deploy":
                    changed = self.deployments.deploy(name, cfg, target, runtime_cfg, revision)
            except Exception as error:
                log.warning("Deployment %s: %s", name, error)
            finally:
                self.deploy_results.put((name, action, changed))
                self.deploy_requests.task_done()

    def queue_deployment(self, name, action, revision=None):
        key = (name, action)
        if key in self.deploy_pending: return
        try:
            self.deploy_requests.put_nowait((name, action, revision))
            self.deploy_pending.add(key)
        except queue.Full: log.warning("Deployment queue is full")

    def tick_deployments(self):
        while True:
            try: name, action, changed = self.deploy_results.get_nowait()
            except queue.Empty: break
            self.deploy_pending.discard((name, action))
            if changed and name == "server":
                self.monitoring.event("server_updated", "Server release applied; restarting manager")
                self.running = False
                return
            if changed and name.startswith("site-"):
                site = name[5:]
                backend = self.backends.pop(site, None)
                if backend: backend.stop()
                self.prepared_site_trees.pop(site, None)
                self.monitoring.event("website_updated", "GitHub revision deployed", site)
                self.reconcile()
        for name, (cfg, _, _) in self.deployments.targets().items():
            state = self.deployments.status(name)
            checked = state.get("checked_at") or 0
            changed_source = (state.get("checked_source", ".") != cfg["source"] and
                              state.get("status") != "error")
            if not any(target == name for target, _ in self.deploy_pending) and (
                    changed_source or time.time() - checked >= cfg["interval_seconds"]):
                self.queue_deployment(name, "check")

    def stop(self, *_: Any) -> None:
        self.running = False

    def write_state(self) -> None:
        with self.state_lock:
            atomic_json(STATE_FILE, {
                "public_ip": self.last_ip, "last_ip_change": self.last_ip_change,
                "update_signature": self.update_signature,
            }, 0o600)

    def check_updates(self) -> None:
        status = package_update_status()
        self.update_status = status
        if status.get("error"):
            return
        signature = json.dumps([status["available_count"], status["security_count"],
                                status["caddy_update"], status["reboot_required"]])
        if signature != self.update_signature:
            count = status["available_count"]
            if count:
                details = f"{count} package update{'s are' if count != 1 else ' is'} available"
                if status["security_count"]:
                    details += f", including {status['security_count']} security update(s)"
                if status["caddy_update"]:
                    details += "; Caddy is included"
                self.monitoring.event("updates_available", details)
            elif self.update_signature is not None:
                self.monitoring.event("system_updated", "All detected package updates have been installed")
            if status["reboot_required"]:
                self.monitoring.event("reboot_required", "Ubuntu requires a restart to finish installed updates")
            self.update_signature = signature
            self.write_state()

    def process_controls(self) -> None:
        """Apply authenticated dashboard requests without giving the web process manager privileges."""
        CONTROL_COMMAND_DIR.mkdir(parents=True, exist_ok=True)
        configured = read_json(SITE_CONTROL_FILE, {})
        paused = {name for name in configured.get("paused", []) if isinstance(name, str)}
        if paused != self.paused:
            changed = paused ^ self.paused
            self.paused = paused
            for name in sorted(changed):
                if name in paused:
                    self.monitoring.begin_outage(name, "paused", "Website was paused from Server Observatory")
                    self.monitoring.event("website_paused", "Website serving paused by an authenticated user", name)
                else:
                    self.monitoring.end_outage(name)
                    self.monitoring.event("website_resumed", "Website serving resumed by an authenticated user", name)
            self.reconcile()
        for command in sorted(CONTROL_COMMAND_DIR.glob("*.json")):
            try:
                request = read_json(command, {})
                name, action = request.get("site"), request.get("action")
                if action == "restart" and name in self.backends and name not in self.paused:
                    self.backends[name].stop()
                    self.monitoring.event("backend_restart", "Backend restart requested from Server Observatory", name)
                elif action == "refresh_updates":
                    self.check_updates()
                elif action in {"github_check", "github_deploy"}:
                    if name in self.deployments.targets():
                        self.queue_deployment(name, "check" if action == "github_check" else "deploy", request.get("revision"))
            finally:
                command.unlink(missing_ok=True)

    def reconcile(self) -> None:
        new_sites = load_sites(compact=True)
        old_sites = self.sites
        current_errors = tuple(SITE_ERRORS)
        if current_errors != self.last_site_errors:
            if current_errors:
                self.monitoring.event("configuration_error", current_errors[-1])
            elif self.last_site_errors:
                self.monitoring.event("configuration_recovered", "All website configurations are valid again")
            self.last_site_errors = current_errors
        # An invalid edit must not take a previously working website offline.
        # Keep its last-known-good configuration until the file is corrected;
        # an actually deleted website folder is still removed normally.
        for name, cfg in old_sites.items():
            if name not in new_sites and (path := SITES_DIR / name / "config.json").exists():
                try: proposed = read_json(path, {})
                except ValueError: proposed = {}
                requested = proposed.get("password") if isinstance(proposed, dict) else None
                if isinstance(requested, dict) and requested.get("enabled") is True and not cfg.get("password"):
                    continue
                new_sites[name] = cfg
        old_names, new_names = set(old_sites), set(new_sites)
        active_sites = {name: cfg for name, cfg in new_sites.items() if name not in self.paused}
        prepare_caddy_site_files(active_sites, self.prepared_site_trees)
        prepare_runtime_access_logs(active_sites)
        if any(cfg.get("password") for cfg in active_sites.values()) and self.lock_gateway is None:
            try:
                key_path = RUNTIME / "site-lock.key"
                if not key_path.exists():
                    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "wb") as file: file.write(secrets.token_bytes(32))
                key = key_path.read_bytes()
                if len(key) != 32 or key_path.stat().st_mode & 0o077:
                    raise OSError("the lock signing key needs owner-only permissions")
                self.lock_gateway = LockServer(key=key)
                threading.Thread(target=self.lock_gateway.serve_forever, daemon=True, name="site-password-gateway").start()
            except OSError:
                log.error("Could not start site password gateway; protected routes will stay closed")
        if self.lock_gateway:
            self.lock_gateway.update(active_sites)
        new_text = make_caddyfile(active_sites, lock_available=self.lock_gateway is not None)
        changed = new_text != self.config_text
        for name in list(self.backends):
            cfg = new_sites.get(name)
            old = self.backends[name]
            if (not cfg or name in self.paused or cfg["type"] != "python" or
                    site_runtime_fingerprint(cfg) != site_runtime_fingerprint(old.cfg)):
                old.stop()
                del self.backends[name]
                self.monitoring.event("backend_stopped", "Python backend stopped", name)
        for name, cfg in new_sites.items():
            if name not in self.paused and cfg["type"] == "python" and name not in self.backends:
                backend = Backend(cfg)
                try:
                    backend.start()
                    self.backends[name] = backend
                    self.monitoring.event("backend_started", "Python backend started", name)
                except OSError as exc:
                    backend.stop()
                    log.error("Could not start %s: %s", name, exc)
                    self.monitoring.event("backend_error", f"Could not start Python backend: {exc}", name)
        if changed:
            CADDYFILE.write_text(new_text, encoding="utf-8")
            os.chmod(CADDYFILE, 0o644)
            if caddy_reload():
                self.config_text = new_text
                self.monitoring.event("configuration_applied", "Website routing configuration applied")
            else:
                self.monitoring.event("caddy_error", "Caddy rejected or could not reload the website configuration")
        for name in sorted(new_names - old_names):
            self.monitoring.event("website_added", "Website added to server management", name)
        for name in sorted(old_names - new_names):
            self.monitoring.event("website_removed", "Website removed from server management", name)
        for name in sorted(old_names & new_names):
            if site_runtime_fingerprint(old_sites[name]) != site_runtime_fingerprint(new_sites[name]):
                self.monitoring.event("website_updated", "Website configuration changed", name)
        self.sites = new_sites

    def monitor(self) -> None:
        for backend in self.backends.values():
            rotate_backend_log(backend.cfg["_name"])
            if not backend.running:
                code = backend.process.returncode if backend.process else "unknown"
                log.warning("%s exited (%s); restarting", backend.cfg["_name"], code)
                self.monitoring.event("backend_restart", f"Python backend exited with code {code}; restarting",
                                      backend.cfg["_name"])
                backend.stop()
                time.sleep(1)
                try:
                    backend.start(restart=True)
                except OSError as exc:
                    log.error("Could not restart %s: %s", backend.cfg["_name"], exc)
                    self.monitoring.event("backend_error", f"Python backend restart failed: {exc}",
                                          backend.cfg["_name"])

    def ddns(self) -> None:
        ip = public_ipv4()
        if not ip:
            log.warning("Could not determine public IPv4")
            message = "Could not determine the public IPv4"
            if self.last_ddns_error != message:
                self.monitoring.event("ddns_error", message)
            self.last_ddns_error = message
            return
        changed = ip != self.last_ip
        all_ok = True
        for site in self.sites.values():
            if not site["public"] or site["_name"] in self.paused:
                continue
            ddns = site.get("ddns", {})
            # Refresh every interval, not only after an IP change: this also handles
            # newly added sites and externally altered DNS records.
            if ddns.get("enabled"):
                all_ok = update_namecheap(site, ip) and all_ok
        if all_ok:
            recovered = self.last_ddns_error is not None
            self.last_ddns_success = now()
            self.last_ddns_error = None
            if recovered:
                self.monitoring.event("ddns_recovered", "Dynamic DNS updates are working again")
            if changed:
                self.last_ip_change = now()
                old = self.last_ip or "unknown"
                self.monitoring.event("public_ip_change", f"Public IPv4 changed from {old} to {ip}")
            self.last_ip = ip
            self.write_state()
        else:
            message = "One or more Namecheap DDNS updates failed"
            if self.last_ddns_error != message:
                self.monitoring.event("ddns_error", message)
            self.last_ddns_error = message

    def health_checks(self) -> None:
        for name, cfg in self.sites.items():
            if not cfg["public"]:
                continue
            if name in self.paused:
                self.monitoring.add_health(name, False, 0, 0)
                self.monitoring.begin_outage(name, "paused", "Website was intentionally paused")
                continue
            scheme = "http" if cfg["_domain"] == "localhost" else "https"
            started = time.monotonic(); status = 0; ok = False; failure = "connection_failed"; detail = "No response"
            try:
                request = Request(f"{scheme}://{cfg['_domain']}{cfg.get('health_path', '/')}",
                                  headers={"User-Agent": "ServerManagerHealth/1"})
                with urlopen(request, timeout=10) as response:
                    status = response.status; response.read(1); ok = status < 500
            except HTTPError as exc:
                status = exc.code; ok = status < 500
                failure, detail = "http_error", f"Origin returned HTTP {status}"
            except socket.gaierror as exc:
                failure, detail = "dns_failure", f"DNS lookup failed: {exc}"
            except ssl.SSLCertVerificationError as exc:
                failure, detail = "tls_certificate_error", f"TLS certificate validation failed: {exc}"
            except ssl.SSLError as exc:
                failure, detail = "tls_error", f"TLS negotiation failed: {exc}"
            except TimeoutError:
                failure, detail = "timeout", "Connection or response timed out"
            except URLError as exc:
                cause = exc.reason
                if isinstance(cause, socket.gaierror):
                    failure, detail = "dns_failure", f"DNS lookup failed: {cause}"
                elif isinstance(cause, ssl.SSLCertVerificationError):
                    failure, detail = "tls_certificate_error", f"TLS certificate validation failed: {cause}"
                elif isinstance(cause, ssl.SSLError):
                    failure, detail = "tls_error", f"TLS negotiation failed: {cause}"
                elif isinstance(cause, (TimeoutError, socket.timeout)):
                    failure, detail = "timeout", "Connection or response timed out"
                elif isinstance(cause, ConnectionRefusedError):
                    failure, detail = "connection_refused", "The remote connection was refused"
                else:
                    failure, detail = "connection_failed", str(cause) or "Connection failed"
            except ConnectionRefusedError:
                failure, detail = "connection_refused", "The remote connection was refused"
            except (OSError, ValueError) as exc:
                failure, detail = "connection_failed", str(exc) or "Connection failed"
            latency = int((time.monotonic() - started) * 1000)
            previous = self.latest_health.get(name)
            self.latest_health[name] = {"ok": ok, "status": status, "latency_ms": latency,
                                        "checked_at": now()}
            self.monitoring.add_health(name, ok, status, latency)
            if ok:
                self.monitoring.end_outage(name)
            else:
                backend = self.backends.get(name)
                if not self.caddy_running:
                    failure, detail = "caddy_stopped", "Caddy was not running"
                elif cfg["type"] == "python" and (not backend or not backend.running):
                    failure, detail = "backend_stopped", "The Python backend was not running"
                elif cfg["type"] == "php" and not fpm_running():
                    failure, detail = "php_fpm_stopped", "PHP-FPM was not running"
                elif cfg["type"] == "proxy":
                    try:
                        with urlopen(cfg["_upstream"], timeout=3) as response:
                            if response.status >= 500:
                                failure, detail = "upstream_error", f"Proxy upstream returned HTTP {response.status}"
                    except Exception as exc:
                        failure, detail = "upstream_unreachable", f"Proxy upstream could not be reached: {exc}"
                self.monitoring.begin_outage(name, failure, detail)
            if previous is not None and previous.get("ok") != ok:
                if ok:
                    self.monitoring.event("website_recovered",
                                          f"Website is reachable again (HTTP {status}, {latency} ms)", name)
                else:
                    detail = f"HTTP {status}" if status else "connection failed"
                    self.monitoring.event("website_unreachable",
                                          f"Website became unreachable ({detail}, {latency} ms)", name)

    def refresh_monitoring(self, record_history: bool = False) -> None:
        metrics, self.metric_counters = system_metrics(self.metric_counters)
        metrics.update(self.extended_metrics)
        if record_history:
            self.monitoring.ingest_access_logs(self.sites)
            self.monitoring.add_sample(metrics, self.caddy_running, self.last_ip)
        data: dict[str, Any] = {
            "server_started": self.started_at, "updated_at": now(),
            "uptime_seconds": int(time.monotonic() - self.started_mono), "public_ip": self.last_ip,
            "last_ip_change": self.last_ip_change, "caddy_running": self.caddy_running,
            "privileged_controls_available": Path("/usr/local/libexec/server-manager-privileged").is_file() and Path("/etc/systemd/system/server-manager-privileged.path").is_file(),
            "history_database": str(HISTORY_FILE), "history_retention_days": None,
            "server_settings": {"snapshot_seconds": SNAPSHOT_SECONDS,
                                "health_check_seconds": HEALTH_SECONDS,
                                "history_sample_seconds": HISTORY_SECONDS},
            "ddns": {"status": "error" if self.last_ddns_error else
                     ("ok" if self.last_ddns_success else "checking"),
                     "last_success": self.last_ddns_success, "error": self.last_ddns_error},
            "updates": self.update_status,
            "system": metrics, "websites": {}, "processes": [], "alerts": [],
        }
        processes = [
            {"name": "Server Manager", "kind": "supervisor", "status": "running",
             "detail": f"PID {os.getpid()} · monitoring and website supervision", "restarts": 0},
            {"name": "Caddy", "kind": "web server", "status": "running" if self.caddy_running else "stopped",
             "detail": "HTTPS, certificates and public routing", "restarts": 0},
        ]
        php_active = fpm_running()
        if any(cfg["type"] == "php" for cfg in self.sites.values()):
            processes.append({"name": "PHP-FPM", "kind": "PHP application server",
                              "status": "running" if php_active else "stopped",
                              "detail": f"FastCGI service · {fpm_service() or 'not installed'}", "restarts": 0})
        for name, cfg in self.sites.items():
            backend = self.backends.get(name)
            health = self.latest_health.get(name)
            runtime_ok = (self.caddy_running and (
                cfg["type"] in {"static", "proxy"} or
                (cfg["type"] == "php" and php_active) or
                (cfg["type"] == "python" and bool(backend and backend.running))))
            visible_status = ("paused" if name in self.paused else "offline" if not runtime_ok else
                              "checking" if cfg["public"] and not health else
                              "unreachable" if cfg["public"] and not health.get("ok") else "online")
            process_status = ("paused" if name in self.paused else "stopped" if not runtime_ok else
                              "checking" if cfg["public"] and not health else
                              "error" if cfg["public"] and not health.get("ok") else "running")
            entry = {
                "domain": cfg["_domain"], "type": cfg["type"], "public": cfg["public"],
                "paused": name in self.paused,
                "status": visible_status,
                "backend_port": cfg["_port"], "started": backend.started if backend else self.started_at,
                "uptime_seconds": int(time.monotonic() - backend.started_mono) if backend and backend.running else 0,
                "restart_count": backend.restarts if backend else 0,
            }
            if cfg["type"] == "proxy":
                entry["upstream"] = cfg["_upstream"]
            if "github" in cfg: entry["github"] = cfg["github"]["repository"]
            entry["health"] = health
            data["websites"][name] = entry
            if cfg["type"] == "python":
                processes.append({"name": cfg["_domain"], "kind": "Python website",
                                  "status": process_status,
                                  "detail": f"LAN port {cfg['_port']}",
                                  "restarts": backend.restarts if backend else 0})
            elif cfg["type"] == "php":
                processes.append({"name": cfg["_domain"], "kind": "PHP website",
                                  "status": process_status,
                                  "detail": f"Caddy + PHP-FPM · LAN port {cfg['_port']}", "restarts": 0})
            elif cfg["type"] == "proxy":
                processes.append({"name": cfg["_domain"], "kind": "Proxy upstream",
                                  "status": process_status,
                                  "detail": cfg["_upstream"], "restarts": 0})
            else:
                processes.append({"name": cfg["_domain"], "kind": "Static website",
                                  "status": process_status,
                                  "detail": "served directly by Caddy", "restarts": 0})
        data["processes"] = processes
        alerts: list[dict[str, str]] = []
        def alert(level: str, title: str, message: str) -> None:
            alerts.append({"level": level, "title": title, "message": message})
        if not self.caddy_running:
            alert("critical", "Caddy is stopped", "Public websites cannot accept HTTP or HTTPS traffic.")
        for process in processes:
            if process["status"] in {"stopped", "error"}:
                alert("critical", f"{process['name']} is not healthy", process["detail"])
            if process.get("restarts", 0) >= 3:
                alert("critical", f"{process['name']} is repeatedly crashing",
                      f"It has restarted {process['restarts']} times since the manager started.")
        for name, health in self.latest_health.items():
            if not health.get("ok"):
                domain = data["websites"].get(name, {}).get("domain", name)
                alert("critical", f"{domain} is unreachable",
                      f"The latest public check returned {health.get('status') or 'no response'}.")
        if self.last_ddns_error:
            alert("critical", "Dynamic DNS update failed", self.last_ddns_error)
        cpu = metrics.get("cpu_used_percent")
        if cpu is not None and cpu >= 90: alert("warning", "CPU usage is very high", f"Current usage is {cpu}%.")
        memory = metrics.get("memory_used_percent")
        if memory is not None and memory >= 90: alert("warning", "Memory is nearly full", f"Current usage is {memory}%.")
        disk = metrics.get("disk_used_percent")
        if disk is not None and disk >= 90: alert("critical", "Storage is nearly full", f"Current usage is {disk}%.")
        temperature = metrics.get("temperature_c")
        if temperature is not None and temperature >= 85:
            alert("critical", "System temperature is too high", f"The hottest sensor reports {temperature} °C.")
        battery = metrics.get("battery", {})
        if battery.get("percentage") is not None and battery["percentage"] <= 20 and not metrics.get("on_ac_power"):
            alert("critical", "Battery is low", f"Only {battery['percentage']}% remains and AC power is disconnected.")
        throttled = str(metrics.get("raspberry_pi_throttled", "0x0"))
        if throttled not in {"0", "0x0", ""}:
            alert("critical", "Raspberry Pi throttling detected", f"Firmware status is {throttled}.")
        if SITE_ERRORS:
            alert("critical", "Website configuration error", SITE_ERRORS[-1])
        data["alerts"] = alerts
        current_alerts = {item["title"]: item for item in alerts}
        for title, item in current_alerts.items():
            if title not in self.active_alerts:
                self.monitoring.event("health_warning", f"{title}: {item['message']}")
        for title in self.active_alerts.keys() - current_alerts.keys():
            self.monitoring.event("health_recovered", f"Resolved: {title}")
        self.active_alerts = current_alerts
        atomic_json(MONITORING_SNAPSHOT_FILE, data)

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        next_config = next_ddns = next_snapshot = next_history = next_extended = next_health = next_updates = 0.0
        log.info("Server manager started from %s", ROOT)
        try:
            if SERVER_CONFIG_FILE.is_file() and not SERVER_CONFIG_FILE.is_symlink():
                original = SERVER_CONFIG_FILE.read_bytes()
                raw = json.loads(original)
                # The global config was validated at startup; only rewrite that version.
                if raw == SERVER_CONFIG and (cleaned := compact_global(raw)) != raw:
                    write_site_config(SERVER_CONFIG_FILE, cleaned, original)
        except (ValueError, OSError):
            log.warning("Could not compact the global configuration")
        self.monitoring.event("manager_started", "Server Manager started")
        try:
            while self.running:
                current = time.monotonic()
                self.process_controls()
                self.tick_deployments()
                if not self.running: break
                if current >= next_config:
                    self.reconcile()
                    if not self.offline_gap_recorded:
                        self.monitoring.record_offline_gap(self.sites)
                        self.offline_gap_recorded = True
                    next_config = current + CONFIG_SECONDS
                self.monitor()
                if current >= next_ddns:
                    self.ddns()
                    next_ddns = current + DDNS_SECONDS
                if current >= next_extended:
                    self.extended_metrics = extended_system_metrics()
                    self.caddy_running = caddy_is_running()
                    next_extended = current + EXTENDED_METRICS_SECONDS
                if current >= next_snapshot:
                    record_history = current >= next_history
                    self.refresh_monitoring(record_history)
                    next_snapshot = current + SNAPSHOT_SECONDS
                    if record_history:
                        next_history = current + HISTORY_SECONDS
                if current >= next_health:
                    self.health_checks()
                    next_health = current + HEALTH_SECONDS
                if current >= next_updates:
                    self.check_updates()
                    next_updates = current + 86400
                time.sleep(1)
        finally:
            if self.lock_gateway:
                self.lock_gateway.shutdown()
                self.lock_gateway.server_close()
            self.monitoring.event("manager_stopped", "Server Manager stopped")
            for backend in self.backends.values():
                backend.stop()
            self.refresh_monitoring(True)
            log.info("Server manager stopped")


def require_ubuntu() -> None:
    info = Path("/etc/os-release").read_text(encoding="utf-8", errors="replace") if Path("/etc/os-release").exists() else ""
    if "ID=ubuntu" not in info:
        raise SystemExit("Installation is supported only on Ubuntu. Copy this folder to Ubuntu 26.04 LTS first.")


def configure_always_on_power() -> None:
    """Prevent an always-on server from disappearing into suspend."""
    logind_dropin = Path("/etc/systemd/logind.conf.d/server-no-suspend.conf")
    logind_dropin.parent.mkdir(parents=True, exist_ok=True)
    logind_dropin.write_text(
        "[Login]\n"
        "# Managed by server_manager.py for this always-on web server.\n"
        "HandleLidSwitch=ignore\n"
        "HandleLidSwitchExternalPower=ignore\n"
        "HandleLidSwitchDocked=ignore\n"
        "IdleAction=ignore\n",
        encoding="utf-8",
    )
    os.chmod(logind_dropin, 0o644)
    # Masking the targets also blocks desktop power settings and accidental
    # manual suspension. It is intentionally system-wide for a server.
    subprocess.run(
        ["systemctl", "mask", "sleep.target", "suspend.target",
         "hibernate.target", "hybrid-sleep.target"],
        check=True,
    )


def install() -> None:
    require_ubuntu()
    if os.geteuid() != 0:
        raise SystemExit("Run the installation once with: sudo python3 server_manager.py install")
    if ROOT == Path("/root") or Path("/root") in ROOT.parents:
        raise SystemExit("Keep Server in the normal user's Desktop, not inside /root.")
    owner = ROOT.stat().st_uid
    if owner == 0:
        raise SystemExit("The Server folder must belong to the normal desktop user.")
    user = pwd.getpwuid(owner).pw_name
    home = Path(pwd.getpwuid(owner).pw_dir).resolve()
    if ROOT != home and home not in ROOT.parents:
        raise SystemExit("The Server folder must be located inside the normal user's home directory.")
    # A restored manager can recreate runtime/service infrastructure.
    SITES_DIR.mkdir(exist_ok=True)
    sites = load_sites()
    if SITE_ERRORS:
        raise SystemExit("Installation stopped: fix every config.json error reported above first.")
    python = shutil.which("python3") or "/usr/bin/python3"
    log.info("Installing required Ubuntu packages")
    subprocess.run(["apt-get", "update"], check=True)
    subprocess.run(["apt-get", "install", "-y", "debian-keyring", "debian-archive-keyring",
                    "apt-transport-https", "curl", "gnupg", "ufw", "acl", "iproute2", "iw", "git", "openssh-client",
                    *PHP_PACKAGES], check=True)
    # Ubuntu 26.04 currently ships an older Caddy. The generated configuration
    # uses request_body, which requires Caddy 2.10+, so install Caddy's official
    # stable package repository as documented by caddyserver.com.
    key_url = "https://dl.cloudsmith.io/public/caddy/stable/gpg.key"
    repo_url = "https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt"
    key_path = Path("/usr/share/keyrings/caddy-stable-archive-keyring.gpg")
    repo_path = Path("/etc/apt/sources.list.d/caddy-stable.list")
    key_data = urlopen(Request(key_url, headers={"User-Agent": "ServerManagerInstaller/1"}), timeout=30).read()
    repo_data = urlopen(Request(repo_url, headers={"User-Agent": "ServerManagerInstaller/1"}), timeout=30).read()
    subprocess.run(["gpg", "--dearmor", "--yes", "--output", str(key_path)], input=key_data, check=True)
    repo_path.write_bytes(repo_data)
    os.chmod(key_path, 0o644)
    os.chmod(repo_path, 0o644)
    subprocess.run(["apt-get", "update"], check=True)
    subprocess.run(["apt-get", "install", "-y", "caddy"], check=True)
    version_result = subprocess.run(["caddy", "version"], text=True, capture_output=True, check=True)
    version_match = re.search(r"v?(\d+)\.(\d+)", version_result.stdout)
    if not version_match or tuple(map(int, version_match.groups())) < (2, 10):
        raise SystemExit(f"Caddy 2.10+ is required, installed version: {version_result.stdout.strip()}")
    pwd.getpwnam("caddy")
    php_service = fpm_service()
    if not php_service:
        raise SystemExit("PHP-FPM was installed but its systemd service could not be found")
    subprocess.run(["systemctl", "enable", "--now", php_service], check=True)
    subprocess.run(["usermod", "-a", "-G", "www-data", "caddy"], check=True)
    # PHP-created files inherit the www-data group. Give the manager account
    # read access too, for ordinary file management of application data.
    subprocess.run(["usermod", "-a", "-G", "www-data", user], check=True)
    RUNTIME.mkdir(exist_ok=True)
    LOG_DIR.mkdir(exist_ok=True)
    # setup_logging() runs before this command and therefore may have created
    # runtime files as root; hand all of them back to the desktop user.
    for runtime_path in [RUNTIME, *RUNTIME.rglob("*")]:
        os.chown(runtime_path, owner, ROOT.stat().st_gid)
    # Caddy must traverse the home/Desktop path and read static files/write access logs.
    traversable = [home]
    cursor = ROOT.parent
    while cursor != home:
        traversable.append(cursor)
        cursor = cursor.parent
    traversable.append(ROOT)
    caddy_acl = "u:caddy"
    subprocess.run(["setfacl", "-m", "g:www-data:x", *map(str, traversable)], check=True)
    subprocess.run(["setfacl", "-Rm", f"{caddy_acl}:rX", str(SITES_DIR)], check=True)
    # Make Caddy permissions inherit onto site files added after installation.
    site_directories = [SITES_DIR, *(p for p in SITES_DIR.rglob("*") if p.is_dir())]
    subprocess.run(["setfacl", "-m", f"d:{caddy_acl}:rX", *map(str, site_directories)], check=True)
    prepare_caddy_site_files(sites, {})
    subprocess.run(["setfacl", "-Rm", f"{caddy_acl}:rwX", str(RUNTIME)], check=True)
    subprocess.run(["setfacl", "-d", "-m", f"{caddy_acl}:rwX,u:{owner}:rwX",
                    str(RUNTIME), str(LOG_DIR)], check=True)
    # Prepare every current access log with rights for both the manager owner
    # (statistics) and Caddy (writes). This also repairs files created by an
    # older version of the preflight checker.
    for name in sites:
        access_log = LOG_DIR / f"access-{name}.json"
        access_log.touch(exist_ok=True)
        os.chown(access_log, owner, ROOT.stat().st_gid)
        os.chmod(access_log, 0o660)
        subprocess.run(["setfacl", "-m", f"{caddy_acl}:rw", str(access_log)], check=True)
    service = f"""[Unit]\nDescription=Home Website Server Manager\nAfter=network-online.target caddy.service {php_service}\nWants=network-online.target {php_service}\nRequires=caddy.service\n\n[Service]\nType=simple\nUser={user}\nGroup={pwd.getpwuid(owner).pw_gid}\nSupplementaryGroups=www-data\nWorkingDirectory={ROOT}\nExecStart={python} {ROOT / 'server_manager.py'} run\nRestart=always\nRestartSec=5\nNoNewPrivileges=true\nPrivateTmp=true\nProtectSystem=strict\nProtectHome=read-only\nReadWritePaths=\"{ROOT}\"\n\n[Install]\nWantedBy=multi-user.target\n"""
    Path("/etc/systemd/system/server-manager.service").write_text(service, encoding="utf-8")
    # Keep the main manager and every website under NoNewPrivileges. A separate
    # root-owned oneshot accepts only a fixed action allowlist; it never accepts
    # command text, arguments or paths from the web process.
    helper_source = ROOT / "support" / "privileged_helper.py"
    monitoring_source = ROOT / "support" / "monitoring.py"
    php_source = ROOT / "support" / "php_runtime.py"
    missing_support = [path for path in (helper_source, monitoring_source, php_source) if not path.is_file()]
    if missing_support:
        raise SystemExit(f"Missing required support file: {missing_support[0]}")
    helper_target = Path("/usr/local/libexec/server-manager-privileged")
    helper_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(helper_source, helper_target); os.chown(helper_target, 0, 0); os.chmod(helper_target, 0o755)
    privileged_config = Path("/etc/server-manager-privileged.json")
    privileged_config.write_text(json.dumps({"root": str(ROOT), "uid": owner,
                                             "gid": pwd.getpwuid(owner).pw_gid}, indent=2) + "\n")
    os.chown(privileged_config, 0, 0); os.chmod(privileged_config, 0o600)
    privileged_service = f"""[Unit]\nDescription=Server Manager fixed privileged actions\n\n[Service]\nType=oneshot\nTimeoutStartSec=infinity\nExecStart={helper_target}\nNoNewPrivileges=false\nPrivateTmp=true\nProtectHome=read-only\nReadWritePaths={RUNTIME} {SITES_DIR}\nProtectKernelTunables=true\nProtectKernelModules=true\nProtectControlGroups=true\nRestrictAddressFamilies=AF_UNIX AF_INET AF_INET6\nLockPersonality=true\n"""
    privileged_path = f"""[Unit]\nDescription=Watch for authenticated Server Manager actions\n\n[Path]\nPathExistsGlob={RUNTIME / 'privileged-requests' / '*.json'}\nMakeDirectory=true\n\n[Install]\nWantedBy=multi-user.target\n"""
    Path("/etc/systemd/system/server-manager-privileged.service").write_text(privileged_service)
    Path("/etc/systemd/system/server-manager-privileged.path").write_text(privileged_path)
    # Ubuntu's hardened Caddy unit may hide /home entirely. Permit read-only
    # traversal of websites and writes only to our runtime/log directory.
    dropin = Path("/etc/systemd/system/caddy.service.d")
    dropin.mkdir(parents=True, exist_ok=True)
    (dropin / "server-manager.conf").write_text(
        f"[Service]\nProtectHome=read-only\nReadWritePaths={RUNTIME}\n", encoding="utf-8"
    )
    # The package service reads this generated file on startup; the manager reloads via Caddy's local admin API.
    CADDYFILE.write_text(make_caddyfile(sites), encoding="utf-8")
    os.chmod(CADDYFILE, 0o644)
    Path("/etc/caddy/Caddyfile").unlink(missing_ok=True)
    Path("/etc/caddy/Caddyfile").symlink_to(CADDYFILE)
    subprocess.run(["ufw", "allow", "OpenSSH"], check=False)
    subprocess.run(["ufw", "allow", "80/tcp"], check=True)
    subprocess.run(["ufw", "allow", "443/tcp"], check=True)
    default_routes = run_command(["ip", "-j", "route", "show", "default"])
    link_routes = run_command(["ip", "-j", "route", "show", "scope", "link"])
    try:
        default_devices = {route.get("dev") for route in json.loads(default_routes.stdout)}
        lan_networks = {route["dst"] for route in json.loads(link_routes.stdout)
                        if route.get("dev") in default_devices and route.get("dst") != "default"
                        and ipaddress.ip_network(route["dst"], strict=False).version == 4
                        and ipaddress.ip_network(route["dst"], strict=False).is_private}
    except (json.JSONDecodeError, KeyError, ValueError):
        lan_networks = set()
    if not lan_networks:
        raise SystemExit("Could not detect the private LAN subnet needed for backend firewall access")
    for network in sorted(lan_networks):
        subprocess.run(["ufw", "allow", "from", network, "to", "any", "port",
                        f"{PYTHON_PORT_MIN}:{PYTHON_PORT_MAX}", "proto", "tcp"], check=True)
    log.info("Disabling sleep, hibernation and lid-close suspend")
    configure_always_on_power()
    # Do not enable UFW blindly: it could lock out a remotely connected installer.
    # Fail during installation rather than at boot if the service account still
    # cannot traverse/write the required paths or the generated config is bad.
    subprocess.run(["runuser", "-u", user, "--", "test", "-w", str(ROOT)], check=True)
    subprocess.run(["caddy", "validate", "--config", str(CADDYFILE), "--adapter", "caddyfile"], check=True)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "reload", "systemd-logind"], check=True)
    subprocess.run(["systemctl", "enable", php_service, "caddy", "server-manager", "server-manager-privileged.path"], check=True)
    # Explicit restart matters on reinstalls: --now alone does not restart an
    # already-running Caddy after its Caddyfile/drop-in has changed.
    subprocess.run(["systemctl", "restart", php_service, "caddy", "server-manager", "server-manager-privileged.path"], check=True)
    for service_name in (php_service, "caddy", "server-manager"):
        subprocess.run(["systemctl", "is-active", "--quiet", service_name], check=True)
    log.info("Installation complete. Review config.json, then enable UFW with: sudo ufw enable")


def check() -> int:
    errors = 0
    sites = load_sites()
    if SITE_ERRORS:
        errors += len(SITE_ERRORS)
    print(f"Root: {ROOT}")
    public_count = sum(bool(cfg["public"]) for cfg in sites.values())
    private_count = len(sites) - public_count
    print(f"Valid websites: {len(sites)} ({public_count} public, {private_count} private)")
    for name, cfg in sites.items():
        visibility = "public" if cfg["public"] else "private"
        print(f"  OK  {name}: {cfg['_domain']} ({cfg['type']}, {visibility})")
    for message in SITE_ERRORS:
        print(f"ERROR: {message}")
    text = make_caddyfile(sites, validation=True)
    RUNTIME.mkdir(exist_ok=True)
    candidate = RUNTIME / "Caddyfile.check"
    candidate.write_text(text, encoding="utf-8")
    if shutil.which("caddy"):
        result = run_command(["caddy", "validate", "--config", str(candidate), "--adapter", "caddyfile"])
        if result.returncode:
            print("ERROR: Caddy rejected generated config:", result.stderr.strip())
            errors += 1
        else:
            print("OK: generated Caddy configuration is valid")
    else:
        print("INFO: Caddy is not installed on this machine; validation skipped")
    return errors


def print_status() -> int:
    try:
        data = read_json(MONITORING_SNAPSHOT_FILE)
    except (OSError, ValueError):
        print("Live monitoring status is unavailable. Check: systemctl status server-manager")
        return 1
    print(json.dumps(data, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage Caddy, Namecheap DDNS and Python websites on Ubuntu 26.04 LTS.")
    parser.add_argument("command", nargs="?", default="check",
                        choices=("run", "install", "setup", "check", "status"))
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    setup_logging(args.verbose)
    if args.command in {"install", "setup"}:
        install()
    elif args.command == "run":
        Manager().run()
    elif args.command == "status":
        return print_status()
    else:
        return check()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
