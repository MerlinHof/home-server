"""A loopback-only Caddy authentication service for opted-in websites."""

from concurrent.futures import ThreadPoolExecutor
from html import escape
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
import hashlib
import hmac
import ipaddress
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

PORT = 9077
PREFIX = "/.observatory-lock"
COOKIE = "__Host-observatory-site"
ROUNDS = 600_000
SESSION_TTL = 12 * 3600
REMEMBER_TTL = 30 * 86400
PAGE_GRANTS_MAX = 4096
PAGE_REDIRECT_TTL = 60
HASH_RE = re.compile(r"pbkdf2_sha256\$600000\$([0-9a-f]{32})\$([0-9a-f]{64})")


def password_digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ROUNDS).hex()


def normalize_password(value):
    if not isinstance(value, dict) or set(value) - {"enabled", "password", "password_hash", "remember"}:
        raise ValueError("password must be an object with enabled, remember and password or password_hash")
    enabled, remember = value.get("enabled", False), value.get("remember", False)
    if type(enabled) is not bool or type(remember) is not bool:
        raise ValueError("password.enabled and password.remember must be true or false")
    if not enabled: return {}
    plaintext, stored = value.get("password", ""), value.get("password_hash", "")
    if plaintext:
        if not isinstance(plaintext, str) or not 1 <= len(plaintext) <= 256:
            raise ValueError("Use a non-empty site password of up to 256 characters")
        salt = secrets.token_bytes(16)
        stored = f"pbkdf2_sha256${ROUNDS}${salt.hex()}${password_digest(plaintext, salt)}"
    if not isinstance(stored, str) or not HASH_RE.fullmatch(stored):
        raise ValueError("An enabled site lock needs a valid password")
    return {"enabled": True, **({"remember": True} if remember else {}), "password_hash": stored}


def safe_next(value):
    if (not value.startswith("/") or value.startswith("//") or "\\" in value
            or any(ord(char) < 32 or ord(char) > 126 for char in value) or len(value) > 2048):
        return "/"
    if urlsplit(value).path.startswith(PREFIX): return "/"
    return value


class LockServer(HTTPServer):
    def __init__(self, address=("127.0.0.1", PORT), *, key=None):
        super().__init__(address, LockHandler)
        self.sites = {}
        self.key = key if key is not None else secrets.token_bytes(32)
        self.attempts = {}
        self.page_grants = {}
        self.guard = threading.Lock()
        self.slots = threading.BoundedSemaphore(16)
        self.workers = ThreadPoolExecutor(max_workers=16, thread_name_prefix="site-lock")

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(4)
        return sock, addr

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        self.workers.submit(self.run_request, request, address)

    def run_request(self, request, address):
        try: self.finish_request(request, address)
        except (OSError, ValueError): pass
        finally:
            self.shutdown_request(request)
            self.slots.release()

    def update(self, sites):
        self.sites = {name: (frozenset([cfg["_domain"], *cfg["_aliases"]]), cfg["password"])
                      for name, cfg in sites.items() if cfg.get("password")}

    def issue_page_grant(self, token, destination, expires):
        now = time.time()
        with self.guard:
            self.page_grants = {
                k: v for k, v in self.page_grants.items()
                if (v[1] if v[3] else v[2]) > now
            }
            if len(self.page_grants) >= PAGE_GRANTS_MAX:
                return False
            self.page_grants[token] = (destination, expires, now + PAGE_REDIRECT_TTL, False)
            return True

    def use_page_grant(self, token, destination, navigation, method):
        now = time.time()
        with self.guard:
            grant = self.page_grants.get(token)
            if not grant or grant[1] <= now:
                return False
            if grant[3]:
                return not navigation
            if not navigation or method != "GET" or grant[0] != destination or grant[2] <= now:
                return False
            self.page_grants[token] = (*grant[:3], True)
            return True

    def allow_attempt(self, site, address):
        now = time.monotonic()
        try: address = str(ipaddress.ip_address(address))
        except ValueError: return False
        with self.guard:
            self.attempts = {k: v for k, v in self.attempts.items() if v[0] > now}
            client, total = (site, address), (site, "*")
            if len(self.attempts) >= 4096 and client not in self.attempts: return False
            if self.attempts.get(client, (0, 0))[1] >= 6 or self.attempts.get(total, (0, 0))[1] >= 60:
                return False
            for key in (client, total):
                until, count = self.attempts.get(key, (now + 300, 0))
                self.attempts[key] = (until, count + 1)
            return True


class LockHandler(BaseHTTPRequestHandler):
    def log_message(self, *_): pass

    def reply(self, status, body="", **headers):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        # A no-referrer policy can make a same-origin form POST send Origin: null.
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        for key, value in headers.items(): self.send_header(key.replace("_", "-"), value)
        self.end_headers()
        if self.command != "HEAD" and data: self.wfile.write(data)

    def context(self):
        site = self.headers.get("X-Observatory-Site", "")
        authority = self.headers.get("X-Observatory-Host", "").lower()
        host = authority.split(":")[0]
        config = self.server.sites.get(site)
        if self.headers.get("X-Forwarded-Proto") != "https" or not config or host not in config[0]:
            return None
        return site, authority, config[1]

    def signature(self, context, payload):
        site, host, cfg = context
        return hmac.digest(self.server.key, f"obs-site-v1:{site}:{host}:{cfg['password_hash']}:{bool(cfg.get('remember'))}:{payload}".encode(), "sha256").hex()

    def session_token(self, context):
        jar = SimpleCookie()
        try: jar.load(self.headers.get("Cookie", ""))
        except (ValueError, KeyError): return None
        value = jar.get(COOKIE)
        if not value: return None
        match = re.fullmatch(r"(\d{1,12}\.[0-9a-f]{32})\.([0-9a-f]{64})", value.value)
        if (match and int(match[1].split(".")[0]) > time.time()
                and hmac.compare_digest(self.signature(context, match[1]), match[2])):
            return value.value
        return None

    def is_navigation(self, method):
        mode = self.headers.get("Sec-Fetch-Mode", "").lower()
        if mode:
            return mode == "navigate"
        dest = self.headers.get("Sec-Fetch-Dest", "").lower()
        if dest:
            return dest in {"document", "frame", "iframe"}
        return method in {"GET", "HEAD"} and "text/html" in self.headers.get("Accept", "")

    def page(self, host, destination, status=200, error=""):
        self.reply(status, f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Unlock {escape(host)}</title>
<style>:root{{color-scheme:light dark;font:16px system-ui}}body{{min-height:100vh;margin:0;display:grid;place-items:center;background:Canvas;color:CanvasText}}main{{box-sizing:border-box;width:min(420px,92vw);padding:30px;border:1px solid GrayText;border-radius:20px}}h1{{line-height:1.15;overflow-wrap:anywhere}}label,input,button{{display:block;width:100%;box-sizing:border-box;font:inherit}}input,button{{margin-top:10px;padding:12px;border-radius:9px}}button{{background:#315dd9;color:white;border:0;cursor:pointer}}[role=alert]{{color:#bb4141}}</style>
<main><p>Private website</p><h1>{escape(host)}</h1>
<p role="alert">{escape(error)}</p><form method="post" action="{PREFIX}/login">
<input type="hidden" name="next" value="{escape(destination, quote=True)}">
<label>Website password<input type="password" name="password" autocomplete="current-password" maxlength="256" required autofocus></label>
<button>Unlock website</button></form></main></html>""")

    def do_GET(self):
        context = self.context()
        if not context: return self.reply(403)
        path = urlsplit(self.path)
        remember = bool(context[2].get("remember"))
        token = self.session_token(context)
        if path.path == PREFIX + "/verify":
            original = safe_next(self.headers.get("X-Forwarded-Uri", "/"))
            method = self.headers.get("X-Forwarded-Method", "")
            navigation = self.is_navigation(method)
            if token and (remember or self.server.use_page_grant(token, original, navigation, method)):
                return self.reply(204)
            if method == "GET" and navigation:
                return self.reply(303, Location=PREFIX + "/login?" + urlencode({"next": original}))
            return self.reply(401)
        if path.path != PREFIX + "/login": return self.reply(404)
        destination = safe_next(parse_qs(path.query).get("next", ["/"])[0])
        if remember and token: return self.reply(303, Location=destination)
        self.page(context[1], destination)

    def do_POST(self):
        context = self.context()
        if not context or self.path != PREFIX + "/login": return self.reply(403)
        site, host, cfg = context
        if self.headers.get("Origin") != f"https://{host}": return self.reply(403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192: return self.reply(400)
            fields = parse_qs(self.rfile.read(length).decode(), max_num_fields=4)
        except (ValueError, UnicodeError):
            return self.reply(400)
        destination = safe_next(fields.get("next", ["/"])[0])
        candidate = fields.get("password", [""])[0]
        if not self.server.allow_attempt(site, self.headers.get("X-Observatory-Client", "")):
            return self.page(host, destination, 429, "Too many attempts. Try again in five minutes.")
        salt, expected = HASH_RE.fullmatch(cfg["password_hash"]).groups()
        if not 1 <= len(candidate) <= 256 or not hmac.compare_digest(password_digest(candidate, bytes.fromhex(salt)), expected):
            return self.page(host, destination, 401, "That password didn’t match.")
        remember = bool(cfg.get("remember"))
        ttl = REMEMBER_TTL if remember else SESSION_TTL
        expires = int(time.time()) + ttl
        payload = f"{expires}.{secrets.token_hex(16)}"
        token = f"{payload}.{self.signature(context, payload)}"
        if not remember and not self.server.issue_page_grant(token, destination, expires):
            return self.page(host, destination, 503, "Too many active sessions. Please try again later.")
        cookie = f"{COOKIE}={token}; Path=/; Secure; HttpOnly; SameSite=Lax"
        if remember: cookie += f"; Max-Age={ttl}"
        self.reply(303, Location=destination, Set_Cookie=cookie)
