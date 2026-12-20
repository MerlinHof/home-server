#!/usr/bin/env python3
"""Authenticated control room with LAN access and trusted local HTTPS proxy support."""

from html.parser import HTMLParser
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import hashlib, hmac, ipaddress, json, mimetypes, os, re, secrets, shutil, socket, sys, threading, time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

WEBSITE_ROOT = Path(__file__).resolve().parent
SERVER_ROOT = WEBSITE_ROOT.parents[2]
sys.path.insert(0, str(SERVER_ROOT))
from server_manager import (CONTROL_COMMAND_DIR, HISTORY_FILE, MONITORING_SNAPSHOT_FILE,
                            SITE_CONTROL_FILE, UPDATE_INSTALL_STATE_FILE,
                            atomic_json, load_server_config, read_json, validate_lock_scope, write_site_config)
from support.monitoring import MonitoringStore
from support.site_config import compact_global, compact_site
from support.site_icons import BUSY as ICON_BUSY, public_favicon
from support.deployments import DeploymentService, github_config, server_update_config

PORT, HOST = int(os.environ["SERVER_PORT"]), os.environ.get("SERVER_HOST", "0.0.0.0")
STORE, HISTORY_CACHE, SESSIONS, LOGIN_FAILURES = MonitoringStore(
    HISTORY_FILE, SERVER_ROOT / ".server_runtime" / "logs",
    int(read_json(SERVER_ROOT / "config.json", {}).get("manager", {}).get("history_sample_seconds", 15)),
    int(read_json(SERVER_ROOT / "config.json", {}).get("manager", {}).get("health_check_seconds", 60))), {}, {}, {}
HISTORY_LOCK, SESSION_LOCK, UPDATE_LOCK = threading.Lock(), threading.Lock(), threading.Lock()
SESSION_SECONDS = 8 * 3600
AUTH_FILE = SERVER_ROOT / ".server_runtime" / "observatory-auth.json"
SITES_ROOT = SERVER_ROOT / "websites"
SITE_TEMPLATES = SERVER_ROOT / "support" / "site_templates"
PRIVILEGED_REQUEST_DIR = SERVER_ROOT / ".server_runtime" / "privileged-requests"
UPLOADS = {}
DEPLOYMENTS = DeploymentService(SERVER_ROOT)
LOGIN_LOCK = threading.Lock()
SITE_CREATE_LOCK = threading.Lock()
MAX_TEXT_BYTES = 2_000_000
PBKDF2_ROUNDS = 600_000


def max_upload_bytes() -> int:
    value = read_json(SERVER_ROOT / "config.json", {}).get("server_control", {}).get("max_upload_size_gb", 10)
    try: return max(1, min(100, int(value))) * 1_000_000_000
    except (TypeError, ValueError): return 10_000_000_000


def create_from_template(site_type: str, destination: Path, domain: str, port: int | None, upstream: str | None) -> None:
    source = SITE_TEMPLATES / site_type
    if not source.is_dir(): raise ValueError(f"The {site_type} site template is missing")
    shutil.copytree(source, destination)
    for file in destination.rglob("*"):
        if file.is_file():
            try: file.write_text(file.read_text(encoding="utf-8").replace("{{DOMAIN}}", domain), encoding="utf-8")
            except UnicodeDecodeError: pass
    config_file = destination / "config.json"; cfg = read_json(config_file, {})
    if site_type in {"python", "php"}: cfg["port"] = port
    if site_type == "proxy": cfg["upstream"] = upstream
    atomic_json(config_file, cfg, 0o600)


def next_free_port() -> int:
    settings = load_server_config().get("python", {})
    minimum, maximum = settings.get("port_min", 8099), settings.get("port_max", 8999)
    used = set()
    for config in SITES_ROOT.glob("*/config.json"):
        try: used.add(int(read_json(config, {}).get("port", 0)))
        except (ValueError, TypeError, OSError): continue
    for port in range(minimum, maximum + 1):
        if port in used: continue
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("0.0.0.0", port))
            return port
        except OSError: continue
    raise ValueError("No free backend port in the configured range")


def password_record(password: str) -> dict:
    salt = secrets.token_bytes(24)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS)
    return {"version": 1, "algorithm": "pbkdf2-sha256", "rounds": PBKDF2_ROUNDS,
            "salt": salt.hex(), "digest": digest.hex(), "changed_at": int(time.time())}


def authenticate(password: str) -> bool:
    if not password or len(password) > 1024:
        return False
    record = read_json(AUTH_FILE, {})
    try:
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(record["salt"]),
                                    int(record.get("rounds", PBKDF2_ROUNDS)))
        return hmac.compare_digest(digest, bytes.fromhex(record["digest"]))
    except (KeyError, TypeError, ValueError):
        return False


def set_password(password: str) -> None:
    if len(password) < 10 or len(password) > 256:
        raise ValueError("The new password must contain at least 10 characters")
    atomic_json(AUTH_FILE, password_record(password), 0o600)


def history_for(hours: int) -> dict:
    with HISTORY_LOCK:
        cached = HISTORY_CACHE.get(hours)
        if cached and time.monotonic() - cached[0] < 15:
            return cached[1]
        history = STORE.history_data(hours); HISTORY_CACHE[hours] = (time.monotonic(), history)
        return history


def privileged_request(action: str) -> None:
    PRIVILEGED_REQUEST_DIR.mkdir(parents=True, exist_ok=True)
    atomic_json(PRIVILEGED_REQUEST_DIR / f"{time.time_ns()}.json", {"action": action, "requested": int(time.time())}, 0o600)


def site_root(name: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name or ""):
        raise ValueError("Invalid website name")
    root = (SITES_ROOT / name).resolve()
    if root.parent != SITES_ROOT.resolve() or not root.is_dir():
        raise ValueError("Website does not exist")
    return root


def site_path(name: str, relative: str = "") -> Path:
    root = site_root(name); relative = str(relative or "").replace("\\", "/")
    if relative.startswith("/") or any(part in {"", ".", ".."} for part in relative.split("/") if relative):
        raise ValueError("Invalid path")
    target = (root / relative).resolve(strict=False)
    if target != root and root not in target.parents:
        raise ValueError("Path leaves the website folder")
    cursor = root
    for part in Path(relative).parts:
        cursor /= part
        if cursor.is_symlink(): raise ValueError("Symbolic links are not managed here")
    return target


FAVICON_TYPES = {".ico": "image/x-icon", ".svg": "image/svg+xml", ".png": "image/png",
                 ".webp": "image/webp", ".gif": "image/gif", ".jpg": "image/jpeg",
                 ".jpeg": "image/jpeg", ".avif": "image/avif"}
FAVICON_LIMIT = 256 * 1024


class IconLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag != "link": return
        attrs = dict(attrs)
        rel = (attrs.get("rel") or "").lower().split()
        if "icon" in rel or "apple-touch-icon" in rel:
            self.links.append(attrs.get("href") or "")


def website_favicon(name: str):
    """Prefer a local favicon; otherwise use the site’s public HTTPS origin."""
    cfg = read_json(site_path(name, "config.json"), {})
    root = cfg.get("root") if cfg.get("type") in {"static", "php"} else "."
    base = "website" if root in {None, "", "."} else f"website/{root}"
    candidates = []
    explicit = cfg.get("favicon")
    if isinstance(explicit, str) and explicit:
        candidates.append(f"website/{explicit.lstrip('/')}")
    for document in ("index.html", "index.php", "public/index.html", "templates/index.html"):
        try:
            path = site_path(name, f"{base}/{document}")
            if not path.is_file(): continue
            with path.open("rb") as handle:
                parser = IconLinks()
                parser.feed(handle.read(64 * 1024).decode("utf-8", "replace"))
            for link in parser.links:
                url = urlsplit(link)
                if not url.scheme and not url.netloc and url.path:
                    candidates.append(f"{base}/{unquote(url.path).lstrip('/')}")
        except (ValueError, OSError):
            continue
    for folder in ("", "static/", "public/", "assets/", "static/images/"):
        for filename in ("favicon.ico", "favicon.svg", "favicon.png", "favicon.webp", "apple-touch-icon.png"):
            candidates.append(f"{base}/{folder}{filename}")
    for candidate in dict.fromkeys(candidates):
        try:
            path = site_path(name, candidate)
            mime = FAVICON_TYPES.get(path.suffix.lower())
            if not mime or not path.is_file() or path.stat().st_size > FAVICON_LIMIT: continue
            with path.open("rb") as handle:
                body = handle.read(FAVICON_LIMIT + 1)
            if 0 < len(body) <= FAVICON_LIMIT:
                return mime, body
        except (ValueError, OSError):
            continue
    password = cfg.get("password")
    if cfg.get("public") is True and not (isinstance(password, dict) and password.get("enabled") is True):
        domain = cfg.get("domain", "")
        if isinstance(domain, str):
            return public_favicon(domain.strip().lower().rstrip("."), IconLinks, FAVICON_TYPES.values(), FAVICON_LIMIT)
    return None


def list_files(name: str, relative: str) -> dict:
    root, directory = site_root(name), site_path(name, relative)
    if not directory.is_dir(): raise ValueError("Folder does not exist")
    items = []
    for item in sorted(directory.iterdir(), key=lambda value: (not value.is_dir(), value.name.lower())):
        if item.is_symlink(): continue
        stat = item.stat(); rel = item.relative_to(root).as_posix()
        items.append({"name": item.name, "path": rel, "type": "folder" if item.is_dir() else "file",
                      "size": stat.st_size if item.is_file() else None, "modified": int(stat.st_mtime)})
    return {"site": name, "path": relative, "items": items}


def atomic_bytes(path: Path, content: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        with temporary.open("xb") as handle: handle.write(content)
        if path.exists():
            stat = path.stat(); os.chmod(temporary, stat.st_mode & 0o777); os.chown(temporary, stat.st_uid, stat.st_gid)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEBSITE_ROOT), **kwargs)

    @property
    def private_client(self):
        try:
            address = ipaddress.ip_address(self.client_address[0]); return address.is_private or address.is_loopback
        except ValueError:
            return False

    @property
    def local_proxy(self):
        try: return ipaddress.ip_address(self.client_address[0]).is_loopback
        except ValueError: return False

    @property
    def transport_secure(self):
        # Only the local reverse proxy may supply transport information.
        return self.local_proxy and self.headers.get("X-Forwarded-Proto", "").lower() == "https"

    @property
    def visitor_address(self):
        if self.local_proxy:
            forwarded = self.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
            try: return str(ipaddress.ip_address(forwarded))
            except ValueError: pass
        return self.client_address[0]

    @property
    def trusted_transport(self):
        # Direct HTTP may be used on this computer only. Remote/LAN users need HTTPS.
        try: return self.transport_secure or (self.local_proxy and ipaddress.ip_address(self.visitor_address).is_loopback)
        except ValueError: return False

    def same_origin(self):
        if self.headers.get("Sec-Fetch-Site", "") == "cross-site": return False
        origin = self.headers.get("Origin")
        if not origin: return True  # Non-browser clients still require a session and CSRF token.
        expected = ("https" if self.transport_secure else "http") + "://" + self.headers.get("Host", "")
        return origin.lower() == expected.lower()

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_HEAD(self):
        if urlsplit(self.path).path not in {"/", "/index.html", "/app.js", "/style.css"}:
            self.send_error(404); return
        return super().do_HEAD()

    def session(self):
        if not self.trusted_transport: return None, None
        cookie = SimpleCookie(self.headers.get("Cookie", "")); item = cookie.get("observatory_session")
        token = item.value if item else None
        with SESSION_LOCK:
            session = SESSIONS.get(token) if token else None
            if session and (session["expires"] < time.time() or session.get("secure", False) != self.transport_secure):
                SESSIONS.pop(token, None); session = None
        return token, session

    def read_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 14_000_000: return {}
            value = json.loads(self.rfile.read(length)); return value if isinstance(value, dict) else {}
        except (ValueError, json.JSONDecodeError):
            return {}

    def json_response(self, status, value, cookie=None):
        body = json.dumps(value, separators=(",", ":")).encode(); self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(body)))
        if cookie: self.send_header("Set-Cookie", cookie)
        self.end_headers(); self.wfile.write(body)

    def file_response(self, path: Path, download_name: str | None = None):
        stat = path.stat(); self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(stat.st_size))
        if download_name:
            from urllib.parse import quote
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(download_name, safe=""))
        self.end_headers()
        with path.open("rb") as handle: shutil.copyfileobj(handle, self.wfile)

    def require_session(self):
        _, session = self.session()
        if not session:
            self.json_response(401, {"error": "Authentication required"}); return None
        if self.command in {"POST", "PUT"} and (not self.same_origin() or not secrets.compare_digest(self.headers.get("X-CSRF-Token", ""), session["csrf"])):
            self.json_response(403, {"error": "Invalid security token"}); return None
        return session

    def do_GET(self):
        if not self.private_client: return self.json_response(403, {"error": "Server Observatory is LAN-only"})
        parsed = urlsplit(self.path)
        if parsed.path == "/api/session":
            _, session = self.session()
            return self.json_response(200, {"authenticated": bool(session),
                                            "csrf": session["csrf"] if session else None,
                                            "transport_secure": self.transport_secure, "trusted_transport": self.trusted_transport})
        if parsed.path == "/api/dashboard":
            if not self.require_session(): return
            raw = parse_qs(parsed.query).get("hours", ["24"])[0]
            try: hours = 0 if raw in {"0", "all"} else max(1, min(87600, int(raw)))
            except ValueError: hours = 24
            current = read_json(MONITORING_SNAPSHOT_FILE, {})
            current["update_install"] = read_json(UPDATE_INSTALL_STATE_FILE, {"status": "idle"})
            current["deployments"] = {}
            for name, (cfg, _, runtime) in DEPLOYMENTS.targets().items():
                state = DEPLOYMENTS.status(name)
                update_available = (state.get("status") == "available" and
                                    state.get("repository") == cfg["repository"] and
                                    state.get("checked_source", ".") == cfg["source"] and
                                    not DEPLOYMENTS.matches(state, cfg, state.get("remote")))
                current["deployments"][name] = {k: state.get(k) for k in ("installed", "remote", "status", "error", "checked_at", "deployed_at", "changed_files")}
                current["deployments"][name].update(
                    repository=cfg["repository"], auto_update=cfg["auto_update"], preserve=cfg["preserve"],
                    transport=cfg["transport"], source=cfg["source"], update_available=update_available,
                    domain=runtime.get("domain"), runtime=runtime.get("type"), public=runtime.get("public", False),
                )
            current["version"] = (SERVER_ROOT / "VERSION").read_text().strip() if (SERVER_ROOT / "VERSION").is_file() else "legacy"
            return self.json_response(200, {"current": current, "history": history_for(hours)})
        if parsed.path == "/api/site-favicon":
            if not self.require_session(): return
            name = parse_qs(parsed.query).get("site", [""])[0]
            try: icon = website_favicon(name)
            except (ValueError, OSError, TypeError, AttributeError): icon = None
            if icon is ICON_BUSY:
                return self.json_response(503, {"error": "Icon lookup busy; retry shortly"})
            if not icon:
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers(); return
            mime, body = icon
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            # SVG may contain active content if opened directly. Keep it isolated
            # from the authenticated dashboard even outside an image element.
            self.send_header("Content-Security-Policy", "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.end_headers(); self.wfile.write(body); return
        if parsed.path == "/api/files":
            if not self.require_session(): return
            query = parse_qs(parsed.query)
            try: return self.json_response(200, list_files(query.get("site", [""])[0], query.get("path", [""])[0]))
            except (ValueError, OSError) as error: return self.json_response(400, {"error": str(error)})
        if parsed.path == "/api/file":
            if not self.require_session(): return
            query = parse_qs(parsed.query)
            try:
                path = site_path(query.get("site", [""])[0], query.get("path", [""])[0])
                if not path.is_file() or path.stat().st_size > MAX_TEXT_BYTES: raise ValueError("File is unavailable or too large to edit")
                return self.json_response(200, {"path": query.get("path", [""])[0], "content": path.read_text(encoding="utf-8")})
            except (ValueError, OSError, UnicodeDecodeError) as error: return self.json_response(400, {"error": str(error)})
        if parsed.path == "/api/file-download":
            if not self.require_session(): return
            query = parse_qs(parsed.query)
            try:
                path = site_path(query.get("site", [""])[0], query.get("path", [""])[0])
                if not path.is_file(): raise ValueError("File does not exist")
                return self.file_response(path, path.name)
            except (ValueError, OSError) as error: return self.json_response(400, {"error": str(error)})
        if parsed.path == "/api/server-config":
            if not self.require_session(): return
            try: return self.json_response(200, {"content": (SERVER_ROOT / "config.json").read_text(encoding="utf-8")})
            except OSError as error: return self.json_response(400, {"error": str(error)})
        # Serve only the public frontend; never expose Python source or directory listings.
        if parsed.path not in {"/", "/index.html", "/app.js", "/style.css"}:
            return self.json_response(404, {"error": "Not found"})
        return super().do_GET()

    def do_POST(self):
        if not self.private_client: return self.json_response(403, {"error": "Server Observatory is LAN-only"})
        path = urlsplit(self.path).path
        if path == "/api/login":
            if not self.trusted_transport or not self.same_origin():
                return self.json_response(403, {"error": "Use HTTPS or this computer's localhost to sign in securely"})
            stamp, remote = time.time(), self.visitor_address
            with LOGIN_LOCK:
                for address in list(LOGIN_FAILURES):
                    if not LOGIN_FAILURES[address] or stamp - LOGIN_FAILURES[address][-1] >= 300: LOGIN_FAILURES.pop(address, None)
                if len(LOGIN_FAILURES) >= 4096 and remote not in LOGIN_FAILURES: return self.json_response(429, {"error": "Login rate limit reached"})
                recent = [item for item in LOGIN_FAILURES.get(remote, []) if stamp - item < 300]
                if len(recent) >= 5: return self.json_response(429, {"error": "Too many attempts; wait five minutes"})
                recent.append(stamp); LOGIN_FAILURES[remote] = recent
            if not authenticate(str(self.read_body().get("password", ""))):
                time.sleep(1); return self.json_response(401, {"error": "Incorrect Observatory password"})
            with LOGIN_LOCK: LOGIN_FAILURES.pop(remote, None)
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
            with SESSION_LOCK:
                for old_token in list(SESSIONS):
                    if SESSIONS[old_token]["expires"] < stamp: SESSIONS.pop(old_token, None)
                SESSIONS[token] = {"csrf": csrf, "expires": stamp + SESSION_SECONDS, "secure": self.transport_secure}
            cookie = f"observatory_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}"
            if self.transport_secure: cookie += "; Secure"
            return self.json_response(200, {"authenticated": True, "csrf": csrf}, cookie)
        token, _ = self.session()
        if not self.require_session(): return
        if path == "/api/logout":
            with SESSION_LOCK:
                if token: SESSIONS.pop(token, None)
            cookie = "observatory_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
            if self.transport_secure: cookie += "; Secure"
            return self.json_response(200, {"ok": True}, cookie)
        body = self.read_body()
        if path == "/api/change-password":
            if not authenticate(str(body.get("current_password", ""))):
                return self.json_response(403, {"error": "Current Observatory password is incorrect"})
            new_password = str(body.get("new_password", ""))
            if new_password != str(body.get("confirm_password", "")):
                return self.json_response(400, {"error": "The new passwords do not match"})
            try: set_password(new_password)
            except ValueError as error: return self.json_response(400, {"error": str(error)})
            with SESSION_LOCK:
                for old_token in list(SESSIONS):
                    if old_token != token: SESSIONS.pop(old_token, None)
            return self.json_response(200, {"ok": True})
        # Authenticated session + same-origin CSRF token authorise operations.
        # Password re-entry is reserved for changing the password itself.
        if path == "/api/deployment-policy":
            name, enabled = body.get("target"), body.get("auto_update")
            if not isinstance(name, str) or name not in DEPLOYMENTS.targets() or type(enabled) is not bool:
                return self.json_response(400, {"error": "Invalid update policy"})
            if DEPLOYMENTS.status(name).get("status") == "deploying":
                return self.json_response(409, {"error": "Wait until the deployment finishes"})
            try:
                with SITE_CREATE_LOCK:
                    if name == "server":
                        target = SERVER_ROOT / "config.json"
                        config = read_json(target, {}); settings = dict(config.get("server_updates", {})); settings["auto_update"] = enabled
                        server_update_config(settings); config["server_updates"] = settings
                    else:
                        target = site_path(name[5:], "config.json")
                        config = read_json(target, {}); settings = dict(config.get("github", {})); settings["auto_update"] = enabled
                        github_config(settings); config["github"] = settings
                    write_site_config(target, compact_global(config) if name == "server" else compact_site(config))
                if enabled:
                    atomic_json(CONTROL_COMMAND_DIR / f"{time.time_ns()}-deployment.json", {"site": name, "action": "github_check"}, 0o600)
                return self.json_response(200, {"ok": True, "auto_update": enabled})
            except (OSError, ValueError, TypeError) as error:
                return self.json_response(400, {"error": str(error)})
        if path == "/api/deployment":
            name, action, revision = body.get("target"), body.get("action"), body.get("revision")
            if not isinstance(name, str) or name not in DEPLOYMENTS.targets() or action not in {"check", "deploy"}:
                return self.json_response(400, {"error": "Invalid deployment target or action"})
            state = DEPLOYMENTS.status(name)
            if state.get("status") == "deploying": return self.json_response(409, {"error": "Deployment already in progress"})
            config = DEPLOYMENTS.targets()[name][0]
            if action == "deploy" and (not isinstance(revision, str) or state.get("remote") != revision
                                       or state.get("repository") != config["repository"]
                                       or state.get("checked_source", ".") != config["source"]
                                       or DEPLOYMENTS.matches(state, config, revision)):
                return self.json_response(400, {"error": "Check for a new revision first"})
            atomic_json(CONTROL_COMMAND_DIR / f"{time.time_ns()}-deployment.json", {"site": name, "action": "github_" + action, "revision": revision}, 0o600)
            return self.json_response(202, {"ok": True})
        if path in {"/api/site-delete", "/api/file-save", "/api/file-delete", "/api/file-rename", "/api/upload-authorize", "/api/folder-create"}:
            site = str(body.get("site", ""))
            if re.fullmatch(r"[a-z0-9_-]{1,64}", site) and DEPLOYMENTS.status("site-" + site).get("status") == "deploying":
                return self.json_response(409, {"error": "Wait until the deployment finishes"})
        if path == "/api/site-control":
            name, action = body.get("site"), body.get("action")
            websites = read_json(MONITORING_SNAPSHOT_FILE, {}).get("websites", {})
            site = websites.get(name, {})
            if (not site or action not in {"pause", "resume", "restart"} or
                    (action in {"pause", "resume"} and not site.get("public")) or
                    (action == "restart" and site.get("type") not in {"python", "php"})):
                return self.json_response(400, {"error": "Invalid website control"})
            if action in {"pause", "resume"}:
                paused = set(read_json(SITE_CONTROL_FILE, {"paused": []}).get("paused", []))
                paused.add(name) if action == "pause" else paused.discard(name)
                atomic_json(SITE_CONTROL_FILE, {"paused": sorted(paused)}, 0o600)
            else:
                if site.get("type") == "php":
                    privileged_request("restart:php-fpm")
                else:
                    atomic_json(CONTROL_COMMAND_DIR / f"{time.time_ns()}-restart.json",
                                {"action": "restart", "site": name}, 0o600)
            return self.json_response(202, {"ok": True, "action": action, "site": name})
        if path == "/api/site-delete":
            try:
                name = str(body.get("site", "")); root = site_root(name)
                websites = read_json(MONITORING_SNAPSHOT_FILE, {}).get("websites", {})
                site = websites.get(name, {})
                if (not site and "site-" + name not in DEPLOYMENTS.targets()) or name == "server_dashboard": raise ValueError("This website cannot be removed here")
                if str(body.get("confirmation", "")) != name: raise ValueError("The typed website name does not match")
                quarantine = SERVER_ROOT / ".server_runtime" / "deleted-websites"
                quarantine.mkdir(parents=True, exist_ok=True)
                destination = quarantine / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
                if destination.exists(): raise ValueError("A quarantine entry with this name already exists")
                os.replace(root, destination)
                paused = set(read_json(SITE_CONTROL_FILE, {"paused": []}).get("paused", [])); paused.discard(name)
                atomic_json(SITE_CONTROL_FILE, {"paused": sorted(paused)}, 0o600)
                HISTORY_CACHE.clear()
                return self.json_response(200, {"ok": True, "site": name,
                    "message": "Website moved to recoverable quarantine", "quarantine": destination.name})
            except (ValueError, OSError) as error:
                return self.json_response(400, {"error": str(error)})
        if path == "/api/service-control":
            service, action = body.get("service"), body.get("action")
            if service not in {"caddy", "server-manager", "php-fpm"} or action != "restart":
                return self.json_response(400, {"error": "Invalid system-service control"})
            privileged_request(f"restart:{service}")
            return self.json_response(202, {"ok": True, "service": service})
        if path == "/api/install-updates":
            if read_json(UPDATE_INSTALL_STATE_FILE, {}).get("status") == "running":
                return self.json_response(409, {"error": "Update installation is already running"})
            atomic_json(UPDATE_INSTALL_STATE_FILE, {"status": "queued", "started": int(time.time()),
                        "finished": None, "message": "Update installation queued…"}, 0o600)
            privileged_request("install_updates")
            return self.json_response(202, {"ok": True})
        if path == "/api/server-control":
            action = body.get("action")
            if action not in {"refresh_updates"}:
                return self.json_response(400, {"error": "Invalid server control"})
            atomic_json(CONTROL_COMMAND_DIR / f"{time.time_ns()}-{action}.json", {"action": action}, 0o600)
            return self.json_response(202, {"ok": True, "action": action})
        if path == "/api/file-save":
            try:
                target = site_path(str(body.get("site", "")), str(body.get("path", "")))
                content = str(body.get("content", "")).encode()
                if len(content) > MAX_TEXT_BYTES or not target.is_file(): raise ValueError("File is unavailable or too large")
                if target == site_root(str(body.get("site", ""))) / "config.json":
                    site_cfg = compact_site(json.loads(content))
                    validate_lock_scope(site_cfg)
                    write_site_config(target, site_cfg)
                else:
                    atomic_bytes(target, content)
                return self.json_response(200, {"ok": True})
            except (ValueError, OSError) as error: return self.json_response(400, {"error": str(error)})
        if path == "/api/server-config":
            try:
                parsed_config = compact_global(json.loads(str(body.get("content", ""))))
                config_path = SERVER_ROOT / "config.json"; previous = config_path.read_bytes()
                atomic_bytes(config_path, (json.dumps(parsed_config, indent=2) + "\n").encode())
                try: load_server_config()
                except (SystemExit, Exception) as validation_error:
                    atomic_bytes(config_path, previous)
                    raise ValueError(str(validation_error)) from validation_error
                return self.json_response(200, {"ok": True})
            except (ValueError, OSError, json.JSONDecodeError) as error: return self.json_response(400, {"error": str(error)})
        if path == "/api/folder-create":
            try:
                target = site_path(str(body.get("site", "")), str(body.get("path", "")))
                target.mkdir(); return self.json_response(201, {"ok": True})
            except (ValueError, OSError) as error: return self.json_response(400, {"error": str(error)})
        if path == "/api/upload-authorize":
            try:
                name, base = str(body.get("site", "")), str(body.get("path", ""))
                site_path(name, base); upload_token = secrets.token_urlsafe(32)
                UPLOADS[upload_token] = {"site": name, "base": base, "session": token, "expires": time.time() + 1800}
                return self.json_response(201, {"ok": True, "token": upload_token,
                    "max_file_bytes": max_upload_bytes()})
            except (ValueError, OSError) as error: return self.json_response(400, {"error": str(error)})
        if path == "/api/file-delete":
            try:
                target = site_path(str(body.get("site", "")), str(body.get("path", "")))
                if target == site_root(str(body.get("site", ""))): raise ValueError("The website root cannot be deleted")
                if target.is_dir(): shutil.rmtree(target)
                elif target.is_file(): target.unlink()
                else: raise ValueError("File or folder does not exist")
                return self.json_response(200, {"ok": True})
            except (ValueError, OSError) as error: return self.json_response(400, {"error": str(error)})
        if path == "/api/file-rename":
            try:
                site = str(body.get("site", "")); target = site_path(site, str(body.get("path", "")))
                new_name = str(body.get("name", "")).strip()
                if target == site_root(site): raise ValueError("The website root cannot be renamed")
                if not target.exists(): raise ValueError("File or folder does not exist")
                if (not new_name or new_name in {".", ".."} or "/" in new_name or "\\" in new_name or
                        any(ord(character) < 32 for character in new_name)):
                    raise ValueError("Enter a safe file or folder name")
                destination = site_path(site, str(Path(str(body.get("path", ""))).parent / new_name))
                if destination.exists(): raise ValueError("A file or folder with that name already exists")
                os.replace(target, destination)
                return self.json_response(200, {"ok": True, "path": str(destination.relative_to(site_root(site)))})
            except (ValueError, OSError) as error: return self.json_response(400, {"error": str(error)})
        if path == "/api/site-create":
            with SITE_CREATE_LOCK:
                try:
                    name, domain, site_type = str(body.get("name", "")), str(body.get("domain", "")), str(body.get("type", "static"))
                    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,63}", name): raise ValueError("Use 2–64 lowercase letters, numbers, underscores or hyphens")
                    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", domain): raise ValueError("Enter a valid domain")
                    github = None
                    if site_type == "github":
                        if name == "server_dashboard": raise ValueError("Reserved website name")
                        source_config = body.get("github", {})
                        github = github_config(source_config)
                        if "interval_seconds" not in source_config:
                            github.pop("interval_seconds")
                        site_type = str(body.get("runtime", "static"))
                        if site_type not in {"static", "python", "php"}: raise ValueError("Invalid GitHub runtime")
                    if site_type not in {"static", "python", "php", "proxy"}: raise ValueError("Invalid website type")
                    destination = SITES_ROOT / name
                    if destination.exists(): raise ValueError("That website folder already exists")
                    port = None; upstream = None
                    if site_type == "proxy":
                        upstream = str(body.get("upstream", ""))
                        if not re.fullmatch(r"https?://[^\s]+", upstream): raise ValueError("Enter a valid HTTP(S) upstream")
                    else:
                        if site_type in {"python", "php"}:
                            port = next_free_port()
                    temporary = SITES_ROOT / (".create-" + secrets.token_hex(8))
                    try:
                        create_from_template(site_type, temporary, domain, port, upstream)
                        if github:
                            if (temporary / "website").exists(): shutil.rmtree(temporary / "website")
                            (temporary / "website").mkdir()
                            config_file = temporary / "config.json"
                            cfg = read_json(config_file, {}); cfg["github"] = github
                            if site_type == "python": cfg["entrypoint"] = str(body.get("entrypoint", "server.py"))
                            if site_type in {"static", "php"}: cfg["root"] = str(body.get("root", "."))
                            from support.deployments import relative_path
                            if site_type == "python": relative_path(cfg["entrypoint"])
                            elif cfg["root"] != ".": relative_path(cfg["root"])
                            atomic_json(config_file, cfg, 0o600)
                        config_file = temporary / "config.json"
                        cfg = read_json(config_file, {})
                        if type(body.get("public", False)) is not bool: raise ValueError("Invalid publication setting")
                        cfg["public"] = body.get("public", False)
                        if "password" in body: cfg["password"] = body["password"]
                        cfg = compact_site(cfg)
                        validate_lock_scope(cfg)
                        write_site_config(config_file, cfg)
                        os.rename(temporary, destination)
                    finally:
                        if temporary.exists(): shutil.rmtree(temporary, ignore_errors=True)
                    return self.json_response(201, {"ok": True, "site": name, "port": port})
                except (ValueError, OSError) as error:
                    return self.json_response(400, {"error": str(error)})
        return self.json_response(404, {"error": "Unknown control"})

    def do_PUT(self):
        if not self.private_client: return self.json_response(403, {"error": "Server Control is LAN-only"})
        if urlsplit(self.path).path != "/api/file-upload": return self.json_response(404, {"error": "Unknown control"})
        session_token, _ = self.session()
        if not self.require_session(): return
        query = parse_qs(urlsplit(self.path).query); upload_token = query.get("token", [""])[0]
        record = UPLOADS.get(upload_token)
        if not record or record["expires"] < time.time() or record["session"] != session_token:
            return self.json_response(403, {"error": "Upload authorization expired"})
        if DEPLOYMENTS.status("site-" + record["site"]).get("status") == "deploying":
            return self.json_response(409, {"error": "Wait until the deployment finishes"})
        try:
            relative = query.get("path", [""])[0].replace("\\", "/").lstrip("/")
            target_relative = "/".join(part for part in (record["base"], relative) if part)
            target = site_path(record["site"], target_relative)
            if target.exists(): raise ValueError("A file or folder with that name already exists")
            length = int(self.headers.get("Content-Length", "-1")); limit = max_upload_bytes()
            if length < 0: raise ValueError("Upload size is required")
            if length > limit: raise ValueError(f"File exceeds the {limit // 1_000_000_000} GB limit")
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.name}.{secrets.token_hex(6)}.upload")
            remaining = length
            with temporary.open("xb") as handle:
                while remaining:
                    block = self.rfile.read(min(1024 * 1024, remaining))
                    if not block: raise OSError("Upload ended before the complete file arrived")
                    handle.write(block); remaining -= len(block)
            os.link(temporary, target)
            temporary.unlink()
            return self.json_response(201, {"ok": True, "path": target_relative})
        except (ValueError, OSError) as error:
            if 'temporary' in locals(): temporary.unlink(missing_ok=True)
            return self.json_response(400, {"error": str(error)})

    def log_message(self, *_): return


if __name__ == "__main__":
    CONTROL_COMMAND_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Authenticated Server Observatory listening on http://{HOST}:{PORT}", flush=True)
    server.serve_forever()
