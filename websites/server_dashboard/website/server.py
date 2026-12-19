#!/usr/bin/env python3
"""Authenticated control room with LAN access and trusted local HTTPS proxy support."""

from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import hashlib, hmac, ipaddress, json, mimetypes, os, re, secrets, shutil, sys, threading, time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

WEBSITE_ROOT = Path(__file__).resolve().parent
SERVER_ROOT = WEBSITE_ROOT.parents[2]
sys.path.insert(0, str(SERVER_ROOT))
from server_manager import (CONTROL_COMMAND_DIR, HISTORY_FILE, MONITORING_SNAPSHOT_FILE,
                            SITE_CONTROL_FILE, UPDATE_INSTALL_STATE_FILE,
                            atomic_json, load_server_config, read_json)
from support.monitoring import MonitoringStore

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

    def session(self):
        cookie = SimpleCookie(self.headers.get("Cookie", "")); item = cookie.get("observatory_session")
        token = item.value if item else None
        with SESSION_LOCK:
            session = SESSIONS.get(token) if token else None
            if session and session["expires"] < time.time():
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
        self.send_header("Cache-Control", "no-store")
        if cookie: self.send_header("Set-Cookie", cookie)
        self.end_headers(); self.wfile.write(body)

    def file_response(self, path: Path, download_name: str | None = None):
        stat = path.stat(); self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(stat.st_size))
        if download_name: self.send_header("Content-Disposition", f'attachment; filename="{download_name.replace(chr(34), "")}"')
        self.end_headers()
        with path.open("rb") as handle: shutil.copyfileobj(handle, self.wfile)

    def require_session(self):
        _, session = self.session()
        if not session:
            self.json_response(401, {"error": "Authentication required"}); return None
        if self.command in {"POST", "PUT"} and not secrets.compare_digest(self.headers.get("X-CSRF-Token", ""), session["csrf"]):
            self.json_response(403, {"error": "Invalid security token"}); return None
        return session

    def do_GET(self):
        if not self.private_client: return self.json_response(403, {"error": "Server Observatory is LAN-only"})
        parsed = urlsplit(self.path)
        if parsed.path == "/api/session":
            _, session = self.session()
            return self.json_response(200, {"authenticated": bool(session),
                                            "csrf": session["csrf"] if session else None,
                                            "transport_secure": self.transport_secure})
        if parsed.path == "/api/dashboard":
            if not self.require_session(): return
            raw = parse_qs(parsed.query).get("hours", ["24"])[0]
            try: hours = 0 if raw in {"0", "all"} else max(1, min(87600, int(raw)))
            except ValueError: hours = 24
            current = read_json(MONITORING_SNAPSHOT_FILE, {})
            current["update_install"] = read_json(UPDATE_INSTALL_STATE_FILE, {"status": "idle"})
            return self.json_response(200, {"current": current, "history": history_for(hours)})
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
            stamp, remote = time.time(), self.visitor_address
            recent = [item for item in LOGIN_FAILURES.get(remote, []) if stamp - item < 300]; LOGIN_FAILURES[remote] = recent
            if len(recent) >= 5: return self.json_response(429, {"error": "Too many attempts; wait five minutes"})
            if not authenticate(str(self.read_body().get("password", ""))):
                recent.append(stamp); time.sleep(1); return self.json_response(401, {"error": "Incorrect Observatory password"})
            LOGIN_FAILURES.pop(remote, None); token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
            with SESSION_LOCK: SESSIONS[token] = {"csrf": csrf, "expires": stamp + SESSION_SECONDS}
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
        protected = {"/api/site-control", "/api/site-delete", "/api/service-control", "/api/server-control", "/api/install-updates",
                     "/api/file-save", "/api/file-delete", "/api/file-rename", "/api/upload-authorize", "/api/folder-create",
                     "/api/site-create", "/api/server-config"}
        if path in protected and not authenticate(str(body.get("password", ""))):
            return self.json_response(403, {"error": "Observatory password confirmation failed"})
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
                if not site or name == "server_dashboard": raise ValueError("This website cannot be removed here")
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
                atomic_bytes(target, content); return self.json_response(200, {"ok": True})
            except (ValueError, OSError) as error: return self.json_response(400, {"error": str(error)})
        if path == "/api/server-config":
            try:
                parsed_config = json.loads(str(body.get("content", "")))
                if not isinstance(parsed_config, dict): raise ValueError("Global configuration must be a JSON object")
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
            try:
                name, domain, site_type = str(body.get("name", "")), str(body.get("domain", "")), str(body.get("type", "static"))
                if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,63}", name): raise ValueError("Use 2–64 lowercase letters, numbers, underscores or hyphens")
                if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", domain): raise ValueError("Enter a valid domain")
                if site_type not in {"static", "python", "php", "proxy"}: raise ValueError("Invalid website type")
                destination = SITES_ROOT / name
                if destination.exists(): raise ValueError("That website folder already exists")
                port = None; upstream = None
                if site_type == "proxy":
                    upstream = str(body.get("upstream", ""))
                    if not re.fullmatch(r"https?://[^\s]+", upstream): raise ValueError("Enter a valid HTTP(S) upstream")
                else:
                    if site_type in {"python", "php"}:
                        port = int(body.get("port", 0))
                        if not 8099 <= port <= 8999: raise ValueError("Choose a port from 8099 to 8999")
                        for existing in SITES_ROOT.glob("*/config.json"):
                            if read_json(existing, {}).get("port") == port: raise ValueError("That LAN port is already used")
                create_from_template(site_type, destination, domain, port, upstream)
                return self.json_response(201, {"ok": True, "site": name})
            except (ValueError, OSError) as error:
                if 'destination' in locals() and destination.exists() and not (destination / "config.json").exists(): shutil.rmtree(destination, ignore_errors=True)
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
            os.replace(temporary, target)
            return self.json_response(201, {"ok": True, "path": target_relative})
        except (ValueError, OSError) as error:
            if 'temporary' in locals(): temporary.unlink(missing_ok=True)
            return self.json_response(400, {"error": str(error)})

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, max-age=0"); self.send_header("Pragma", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:; connect-src 'self'")
        super().end_headers()

    def log_message(self, *_): return


if __name__ == "__main__":
    CONTROL_COMMAND_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Authenticated Server Observatory listening on http://{HOST}:{PORT}", flush=True)
    server.serve_forever()
