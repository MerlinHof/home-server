"""Small bounded, same-host HTTPS icon lookup for public sites."""

from collections import OrderedDict
from http.client import HTTPException, HTTPSConnection
import ipaddress
import re
import socket
import ssl
import threading
import time
from urllib.parse import urljoin, urlsplit

CACHE_SECONDS = 3600
MISS_SECONDS = 300
CACHE = OrderedDict()
GUARD = threading.Lock()
PENDING = set()
SLOTS = threading.BoundedSemaphore(4)
BUSY = object()


class PinnedHTTPS(HTTPSConnection):
    """Connect to a validated address while verifying TLS for the original host."""
    def __init__(self, host, ip, timeout):
        super().__init__(host, timeout=timeout)
        self.ip = ip

    def connect(self):
        sock = socket.create_connection((self.ip, 443), self.timeout)
        try: self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def public_ip(host):
    addresses = dict.fromkeys(entry[4][0] for entry in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
    ips = [ipaddress.ip_address(a) for a in addresses]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
        return None
    return str(next((ip for ip in ips if ip.version == 4), ips[0]))


def fetch(host, ip, url, limit, deadline, accept):
    for _ in range(3):
        path = urlsplit(url)
        if path.scheme != "https" or path.netloc.lower() != host or not path.path.startswith("/"):
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0: return None
        conn = PinnedHTTPS(host, ip, min(2, remaining))
        try:
            target = path.path + ("?" + path.query if path.query else "")
            conn.request("GET", target, headers={"Accept": accept, "User-Agent": "ObservatoryFavicon/1"})
            response = conn.getresponse()
            if response.status in {301, 302, 303, 307, 308}:
                url = urljoin(url, response.getheader("Location", ""))
                continue
            if response.status != 200: return None
            if response.getheader("Content-Encoding", "identity").lower() != "identity": return None
            content = bytearray()
            while len(content) <= limit:
                if time.monotonic() >= deadline: return None
                chunk = response.read1(min(8192, limit + 1 - len(content)))
                if not chunk: break
                content.extend(chunk)
            if content and len(content) <= limit:
                return response.getheader("Content-Type", "").split(";", 1)[0].strip().lower(), bytes(content), url
            return None
        finally:
            conn.close()


def discover(host, parser_type, image_types, limit):
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,250}\.[a-z]{2,63}", host):
        return None
    ip = public_ip(host)
    if not ip: return None
    deadline = time.monotonic() + 6
    origin = f"https://{host}"
    links = []
    page = fetch(host, ip, origin + "/", 96 * 1024, deadline, "text/html")
    if page and page[0] in {"text/html", "application/xhtml+xml"}:
        parser = parser_type()
        parser.feed(page[1].decode("utf-8", "replace"))
        links.extend(urljoin(page[2], x) for x in parser.links[:12] if x)
    links.extend(origin + path for path in ("/favicon.ico", "/favicon.svg", "/favicon.png", "/apple-touch-icon.png"))
    for link in dict.fromkeys(links):
        result = fetch(host, ip, link, limit, deadline, "image/*")
        if not result: continue
        mime, body, _ = result
        if mime in image_types or mime == "image/vnd.microsoft.icon":
            return mime, body
        if mime == "application/octet-stream" and body.startswith(b"\x00\x00\x01\x00"):
            return "image/x-icon", body
    return None


def public_favicon(host, parser_type, image_types, limit):
    now = time.monotonic()
    with GUARD:
        if host in CACHE and CACHE[host][0] > now:
            CACHE.move_to_end(host)
            return CACHE[host][1]
        if host in PENDING or not SLOTS.acquire(blocking=False): return BUSY
        PENDING.add(host)
    result = None
    try:
        try: result = discover(host, parser_type, image_types, limit)
        except (OSError, HTTPException, ValueError): pass
        return result
    finally:
        with GUARD:
            PENDING.remove(host)
            CACHE[host] = (time.monotonic() + (CACHE_SECONDS if result else MISS_SECONDS), result)
            CACHE.move_to_end(host)
            while len(CACHE) > 64: CACHE.popitem(last=False)
            SLOTS.release()
