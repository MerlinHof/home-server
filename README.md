# Home Web Server

> **Repository scope:** This is the server platform, including Server Observatory and generic starter templates. Standalone hosted website projects, live runtime state, database files, and authentication records are intentionally excluded. The included global and dashboard configuration contain no credentials. Review the dashboard domain and public setting before deploying to a new host; never commit DDNS passwords or API secrets.

> Host multiple static, Python, or LAN reverse-proxy websites from one Ubuntu computer using one folder, two forwarded ports, automatic HTTPS, and Namecheap Dynamic DNS.

## At a glance

```text
Visitor
  ↓
your-url.com → Namecheap DNS → your public IPv4
  ↓
router forwards TCP 80 + 443
  ↓
Caddy (HTTPS, security headers, domain routing)
  ↓
LAN port 8101 → Python website
LAN port 8102 → another Python website
or static files served directly by Caddy
or a private LAN web app such as 192.168.1.50:80
```

The central controller is `server_manager.py`. It discovers sites, updates DNS, starts and monitors Python backends, generates Caddy configuration, reloads Caddy, and records monitoring history. The private dashboard itself is a normal Python website supervised through its own website configuration.

---

## What is automatic?

| Automatic | One-time manual work |
|---|---|
| Discover changed/new sites within about one minute | Buy/configure the domain |
| Start and restart Python backends | Select Namecheap BasicDNS |
| Generate and reload Caddy routing | Enable Namecheap Dynamic DNS |
| Obtain and renew HTTPS certificates | Reserve the server’s LAN address in the router |
| Redirect HTTP to HTTPS | Forward router TCP ports 80 and 443 |
| Update Namecheap when the public IPv4 changes | Check for CGNAT/public IPv4 |
| Start after every Ubuntu reboot | Enable UFW after checking SSH access |
| Prevent idle/lid-close sleep and hibernation | |
| Rotate logs, check cached Ubuntu/Caddy updates, refresh monitoring | |
| Record permanent traffic, health, temperature, network and system history | |
| Serve a private graphical dashboard on this computer | |

Router and Namecheap account changes cannot be safely performed by a local Python program. UFW is not enabled blindly because doing so could terminate a remote SSH connection.

---

## Folder structure

```text
~/Desktop/Server/
├── server_manager.py             # CLI, installer, Caddy and process supervision
├── config.json                   # global manager, refresh, Python-port-range and log settings
├── README.md                     # this complete rebuild guide
├── support/
│   ├── monitoring.py             # database, health/outages and historical queries
│   ├── php_runtime.py            # PHP-FPM package/socket/service discovery
│   ├── privileged_helper.py      # fixed-action source installed root-owned during installation
│   ├── site_templates/           # config + starter files for all four site types
│   │   ├── static/
│   │   ├── python/
│   │   ├── php/
│   │   └── proxy/
│   └── README.md                 # support-module responsibilities
├── .server_runtime/              # generated; do not edit
│   ├── Caddyfile
│   ├── state.json
│   ├── monitoring.sqlite3        # generated historical monitoring database
│   └── logs/
└── websites/
    ├── python_site/
    │   ├── config.json
    │   └── website/
    │       ├── server.py         # required Python entry point
    │       └── ...               # templates, assets and application files
    ├── static_site/
    │   ├── config.json
    │   └── website/
    │       ├── index.html
    │       └── ...               # CSS, JavaScript, images, etc.
    ├── proxy_site/
    │   └── config.json           # the application lives on another LAN device
    └── server_dashboard/         # ordinary private Python website on port 8099
        ├── config.json
        └── website/
            ├── server.py
            ├── index.html
            ├── style.css
            └── app.js
```

Important separation:

- Root `config.json` controls the manager globally; each website has its own separate `config.json`.
- A website’s `config.json` lives **outside** `website/` and is never served publicly.
- Each Python site has a unique local port from the range configured in root `config.json`.
- Python backends listen on all server interfaces. UFW permits their ports only from the detected private LAN; only Caddy listens publicly.
- Never forward backend ports in the router.

---

# Global server settings

`~/Desktop/Server/config.json` contains settings for the whole server. It does **not** contain domains or DDNS passwords; those remain in each website’s own configuration.

```json
{
  "monitoring": {
    "snapshot_seconds": 5
  },
  "server_control": {
    "max_upload_size_gb": 10
  },
  "manager": {
    "site_scan_seconds": 60,
    "ddns_refresh_seconds": 300,
    "extended_metrics_seconds": 15,
    "health_check_seconds": 60,
    "history_sample_seconds": 15
  },
  "python": {
    "port_min": 8099,
    "port_max": 8999
  },
  "logs": {
    "backend_max_mb": 10,
    "backend_backups": 5
  }
}
```

The manager validates every value at startup. Python ports are checked for uniqueness across every website, whether public or private; there is no dashboard-specific reservation or exception. Port 8099 is simply occupied by the ordinary `server_dashboard/config.json`, so another Python site cannot reuse it. Restart `server-manager` after changing the global file. Per-website changes are detected within one minute without a restart.

---

# Installation

## Requirements

- Ubuntu 26.04 LTS on a normal user account
- Server folder located inside that user’s home, normally `~/Desktop/Server`
- Internet access during installation
- A public IPv4 for normal IPv4 port forwarding
- Router administration access
- Namecheap BasicDNS, PremiumDNS, or FreeDNS for automatic Namecheap DDNS

The manager uses only Python’s standard library. The installer installs Caddy 2.10+, PHP-FPM, PHP CLI, Composer, common PHP extensions, UFW and ACL tooling.

## Existing complete Server folder

Run:

```bash
cd ~/Desktop/Server
python3 server_manager.py check
sudo python3 server_manager.py install
```

The installer is safe to rerun. It:

1. Checks every public site.
2. Installs required Ubuntu packages, official stable Caddy, PHP-FPM, Composer and common PHP extensions (`curl`, `mbstring`, XML, ZIP, SQLite and MySQL).
3. Creates/repairs inherited filesystem ACLs: Caddy can read website files and PHP-FPM can write inside each PHP site's own `website/` tree.
4. Recursively repairs runtime and access-log ownership and permissions.
5. Installs the `server-manager.service` systemd unit.
6. Connects `/etc/caddy/Caddyfile` to the generated configuration.
7. Adds UFW rules for public TCP 80/443 and restricts Python/PHP LAN ports to the detected private LAN.
8. Disables idle sleep, lid-close suspend and hibernation system-wide.
9. Reloads systemd, enables Caddy, PHP-FPM and Server Manager at boot, and restarts them.
10. Verifies filesystem access, generated Caddy configuration, PHP-FPM discovery and service health.

Then review and enable the firewall:

```bash
sudo ufw status verbose
sudo ufw enable
```

If you use SSH, confirm an SSH allow-rule exists before enabling UFW.

---

# Rebuild on another machine

Restore `server_manager.py`, root `config.json`, this README, `support/`, `websites/server_dashboard/`, and any real website folders into `~/Desktop/Server`, then run the installer once:

```bash
cd ~/Desktop/Server
sudo python3 server_manager.py install
```

The installer creates all runtime/service infrastructure. The monitoring website is intentionally kept outside the Python manager, so preserve its normal website entrypoint, HTML, CSS and JavaScript files. To recreate a first Python website, make this structure:

```text
support/site_templates/python/
├── TEMPLATE.md
├── config.json
└── website/
    ├── index.html
    └── server.py
```

Use the following exact starter files.

### `support/site_templates/python/config.json`

```json
{
  "public": false,
  "domain": "your-url.com",
  "aliases": ["www.your-url.com"],
  "type": "python",
  "entrypoint": "server.py",
  "port": 8101,
  "health_path": "/api/health",
  "environment": {},
  "ddns": {
    "enabled": true,
    "provider": "namecheap",
    "password": "REPLACE_WITH_NAMECHEAP_DDNS_PASSWORD",
    "hosts": ["@", "www"]
  },
  "security": {
    "max_request_body": "10MB",
    "hsts": true
  }
}
```

It starts non-public intentionally. Its Python backend is available at `http://localhost:8101` and `http://SERVER-LAN-IP:8101`. `public: false` keeps it out of Caddy, DDNS and the internet while allowing LAN access. Replace the domain and password before changing `public` to `true`.

### `support/site_templates/python/website/server.py`

```python
#!/usr/bin/env python3
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
PORT = int(os.environ["SERVER_PORT"])
HOST = os.environ.get("SERVER_HOST", "0.0.0.0")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/health":
            return self.send_json(200, {"status": "ok"})
        if path == "/api/hello":
            return self.send_json(200, {"message": "Hello from Python!"})
        return super().do_GET()


if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
```

### `support/site_templates/python/website/index.html`

```html
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Your Website</title>
</head>
<body>
  <h1>Your website is online</h1>
  <button id="test">Test Python backend</button>
  <output id="result"></output>
  <script>
    document.querySelector('#test').onclick = async () => {
      const response = await fetch('/api/hello');
      const data = await response.json();
      document.querySelector('#result').textContent = data.message;
    };
  </script>
</body>
</html>
```

After configuring Namecheap and the router, set `public` to `true`. The running manager discovers it automatically; no restart is required.

---

# Add a website

## Choose one of the four site types

Every site has its own folder under `websites/` and always needs a `config.json`. What else it needs depends on `type`:

| `type` | Use it when | Minimum files in this Server folder |
|---|---|---|
| `python` | Python on this Ubuntu machine generates responses or provides an API | `config.json`, `website/server.py`, plus files imported or served by the app |
| `php` | A PHP application runs locally through production PHP-FPM | `config.json`, `website/index.php` and application files |
| `static` | This Ubuntu machine directly serves HTML, CSS, JavaScript, images, etc. | `config.json`, `website/index.html`, plus referenced assets |
| `proxy` | The complete site already runs on another private LAN device | **Only `config.json`** |

Do not combine the types. A proxy site does not use local HTML, Python or a `website/` folder; Caddy forwards every request to its configured `upstream` instead.

## Python website

Copy the non-public template:

```bash
cp -a ~/Desktop/Server/support/site_templates/python ~/Desktop/Server/websites/my_site
```

Edit `my_site/config.json`:

- Replace `your-url.com` and `www.your-url.com`.
- Choose a port not used by any existing website configuration; the manager rejects duplicates.
- Insert the separate Namecheap DDNS password.
- Confirm `server.py` reads `SERVER_HOST` and `SERVER_PORT`; the manager supplies `0.0.0.0` for LAN access.
- Change `public` to `true` last.

Validate:

```bash
cd ~/Desktop/Server
python3 server_manager.py check
```

The manager automatically creates correct log permissions, recursively grants Caddy read/traverse access to imported site files, sets inherited access for later files, starts the backend when needed, reloads Caddy, updates DDNS and requests HTTPS certificates.

## PHP website

The easiest route is **Server Control → Websites → New website → PHP backend**. It creates:

```text
websites/my_php_site/
├── config.json
└── website/
    ├── index.php
    └── assets/
        └── style.css
```

A minimal PHP configuration is:

```json
{
  "public": false,
  "domain": "your-php-url.com",
  "aliases": ["www.your-php-url.com"],
  "type": "php",
  "root": ".",
  "port": 8105,
  "health_path": "/"
}
```

The port is the private LAN address served by Caddy, for example `http://192.168.1.72:8105`. It must be unique across Python and PHP sites. `root` is relative to `website/`; frameworks with a public document root can use `"root": "public"` and place `index.php` there.

PHP runs through the shared, system-managed PHP-FPM service. Caddy executes PHP and serves CSS, JavaScript, images and downloads. The manager detects Ubuntu’s installed PHP version rather than hard-coding it, monitors PHP-FPM, reports failures, and exposes authenticated restart controls in Server Control.

PHP-FPM can write anywhere inside that site's `website/` tree, allowing applications to create data, uploads, caches and backups without extra configuration. It cannot write the outer site folder or `config.json`. Caddy blocks `.env`, `.git`, Composer metadata and the conventional private folders `data/`, `backups/` and `storage/` from direct web downloads. Additional application-specific locations such as `userdata/` can be protected through `private_paths`. Because PHP can modify executable application files, install only PHP code you trust and keep backups. Composer is installed system-wide; run it from the site folder when adding dependencies.

PHP sites can define internal pretty-URL rewrites without Apache or `.htaccess`. Add a validated `rewrites` list to the website configuration, for example:

```json
"rewrites": [
  {
    "source": "^/postimg/([0-9]+)$",
    "target": "/postimg/?id=$1"
  }
]
```

Rules must use an anchored path expression, may only rewrite to an internal absolute path, and can reference captured groups as `$1`, `$2`, and so on.

## Static website

```text
websites/static_site/
├── config.json
└── website/
    └── index.html
```

```json
{
  "public": true,
  "domain": "your-static-url.com",
  "aliases": ["www.your-static-url.com"],
  "type": "static",
  "root": ".",
  "ddns": {
    "enabled": true,
    "provider": "namecheap",
    "password": "REPLACE_WITH_NAMECHEAP_DDNS_PASSWORD",
    "hosts": ["@", "www"]
  },
  "security": {
    "max_request_body": "1MB",
    "hsts": true
  }
}
```

## Existing website on another LAN device

Use a proxy site when the frontend/application already runs on a private device. No `website/` folder is required:

```text
websites/lan_app/
└── config.json
```

```json
{
  "public": true,
  "domain": "your-lan-app.com",
  "aliases": ["www.your-lan-app.com"],
  "type": "proxy",
  "upstream": "http://192.168.1.50:80",
  "ddns": {
    "enabled": true,
    "provider": "namecheap",
    "password": "REPLACE_WITH_NAMECHEAP_DDNS_PASSWORD",
    "hosts": ["@", "www"]
  },
  "security": {
    "max_request_body": "10MB",
    "hsts": true
  }
}
```

Caddy provides public HTTPS and forwards requests to the private HTTP service. The upstream IP must be private/loopback. Keep that device on a reserved LAN address and do not forward its own port in the router.

For a proxy site, everything except `config.json` can be removed from that site's folder. The upstream device remains responsible for its HTML, CSS, JavaScript, assets and backend. If the upstream device is off or changes address, visitors receive a `502 Bad Gateway` response.

> A proxy publishes the upstream service to the internet, including all paths and functions it exposes. Do not proxy a private administration or control interface unless the application has suitable authentication and security.

## Files you must keep

At the Server root, keep:

- `server_manager.py` — the system itself.
- `config.json` — global server settings.
- `README.md` — the rebuild and operating instructions.
- `support/site_templates/` — source templates for static, Python, PHP and proxy site creation.
- `websites/server_dashboard/website/` — the private monitoring frontend.
- `websites/` — one folder and `config.json` per active site, plus local site files required by Python, PHP and static sites.

The manager recreates `.server_runtime/`; it does not need to be kept when rebuilding from source. Do not manually remove it from a running installation, because it contains the generated Caddy configuration, monitoring history, logs and live state.

Inside a site folder:

- Keep `config.json` for every site.
- Keep `website/` and all application files for `python` and `static` sites.
- Remove `website/`, copied frontend code, `server.py`, `__pycache__/` and other local application files from a `proxy` site; none are read or served.

---

# Private monitoring dashboard

The manager continuously records useful operational history. The graphical dashboard is one ordinary public Python website configured in `websites/server_dashboard/config.json`. Caddy publishes it at `https://server.merlinhof.de`; direct access remains available at `http://127.0.0.1:8099` on the server or `http://SERVER-LAN-IP:8099` from the trusted LAN. No separate proxy website entry is needed. The Namecheap CNAME has Host `server`, Value `merlinhof.de`, TTL Automatic, and follows the parent domain's existing DDNS updates. No extra router port forwarding is needed. Unlock it with its existing separate Server Control password. Only a PBKDF2-SHA256 salted password hash is stored in `.server_runtime/observatory-auth.json`; the password can be changed in the dashboard's Settings tab.

It shows:

- CPU usage/frequency/cores, RAM, disk capacity, and current network throughput.
- System load, uptime, process count, temperatures, OS, kernel, architecture and hostname.
- Battery percentage/status/health/cycles/power draw/time remaining and AC-power state when exposed by Linux.
- Every network interface, address, state and link speed, plus central live totals and historical upload/download throughput.
- Wi-Fi SSID, signal strength, negotiated link rate, frequency and channel utilization when the adapter/driver exposes them.
- Raspberry Pi temperature, CPU frequency and firmware throttling state when `vcgencmd` is available.
- Literal page loads/reloads, privacy-preserving unique IP visitors, all requests, transferred bytes and HTTP error counts per site.
- Periodic HTTPS reachability checks, response latency and availability percentage.
- Caddy/backend state, Python restart counts, public IPv4 and the last DDNS/IP change.
- Permanent historical utilisation, temperature and network-throughput graphs, including useful range peaks and averages.
- Separate system-service and website health panels, prominent warnings, and an event timeline for IP changes, DDNS, checks and backend restarts. Every row always shows slim pause/restart controls; unavailable actions are visibly disabled.
- A permanent Software Updates panel inside System, including every pending package, security-update labels, last result, a refresh button and the install control.
- Authenticated controls to pause/resume public websites, restart Python backends and system services, refresh package information and install updates. Every control asks for the Server Control password again.
- A responsive per-website file manager for navigating folders, editing text files, uploading and downloading files, creating folders and deleting content. It is confined to the selected website folder and rejects symlinks and traversal outside it.
- A **New website** form for static, Python, PHP and proxy sites. Each type receives an appropriate starter structure. Newly created sites always start private/LAN-only so configuration and DNS can be reviewed before publication.
- Recoverable website removal with exact-name and password confirmation. Removed folders are quarantined under `.server_runtime/deleted-websites/`; Server Control cannot remove itself.
- A numbered outage timeline derived from actual failed/recovered checks, with matching markers on the availability graph and durations down to seconds.
- Per-site page-load/visitor graphs, success rates and pages-per-visitor statistics.

Live status is refreshed every 5 seconds, while heavier historical panels redraw every 15 seconds. Historical queries are cached briefly and graphs expose exact values, highlighted data points and a vertical guide on mouse or touch movement. Available ranges are 24 hours, 7 days, 30 days, one year and all recorded time. Aggregated traffic, health checks and detailed historical system samples are written every 15 seconds. Historical aggregates and outage explanations live permanently in `.server_runtime/monitoring.sqlite3`; long ranges are condensed for graph display without deleting underlying records. Caddy access logs continue to rotate separately.

Collection is best-effort and portable across Ubuntu on x86 computers and ARM Raspberry Pis. Missing sensors or unsupported Wi-Fi/battery driver fields appear as unavailable; they never stop the manager. “Wi-Fi channel use” is shown only when the Linux driver supplies active/busy survey counters. It is different from current upload/download throughput and is not available on every adapter.

“Visits” are intentionally literal: every successful document response is one visit, and a reload is another visit. Internal health checks are excluded. “Visitors” are distinct client IP addresses within the selected range. IP identifiers are salted and one-way hashed; plain addresses are never stored in monitoring history.

“Availability” is measured every 15 seconds from this server through each public URL. The universal Public delivery graph aggregates the real checks rather than plotting a redundant Caddy line. A whole-server sampling gap is recorded as one shared outage, while an individual failed site reduces the combined availability proportionally. This is still not an independent outside-in monitor; use an external uptime service if you need proof from another network.

> Remote access uses HTTPS through Caddy on port 443. Port 8099 stays restricted to the trusted LAN. The dashboard trusts forwarded IP/protocol headers only from a loopback proxy, sets Secure session cookies over HTTPS, requires authentication for data/file APIs, and asks for the password again for controls. Direct source-file downloads and directory listings are blocked.

Text status remains available:

```bash
python3 server_manager.py status
```

The manager contains monitoring collection and storage. The dashboard's HTML, CSS, JavaScript and ordinary Python web entrypoint all live in `websites/server_dashboard/website/`. System utilisation includes battery percentage when Linux exposes it, and the uptime chart combines recorded Caddy state with periodic public-site checks. Every graph follows the selected time range.

---


---

# Namecheap setup for each domain

1. Open **Domain List → Manage**.
2. Under **Nameservers**, choose **Namecheap BasicDNS**.
3. Preserve/recreate any required MX and TXT email records.
4. Open **Advanced DNS** and enable **Dynamic DNS**.
5. Copy the separate Dynamic DNS password—not the account password.
6. Add these records:

| Type | Host | Temporary value | TTL |
|---|---|---|---|
| A + Dynamic DNS Record | `@` | `127.0.0.1` | Automatic |
| A + Dynamic DNS Record | `www` | `127.0.0.1` | Automatic |

7. Remove conflicting A, AAAA, CNAME or URL-redirect records for only `@` and `www`.
8. Put the DDNS password in the site’s `config.json`.

The temporary address is replaced automatically by the manager. Namecheap DDNS manages IPv4 A records, not IPv6 AAAA records. Nameserver changes can take several hours and occasionally 24–48 hours to propagate.

> `config.json` contains a password. Never publish the Server folder as a public repository or place `config.json` inside `website/`.

---

# Router and network setup

## Fixed local address

Reserve the Ubuntu machine’s current LAN address in the router using a DHCP reservation/static lease.

## Port forwarding

Forward exactly:

```text
TCP external 80  → server-LAN-IP:80
TCP external 443 → server-LAN-IP:443
```

Do **not** forward ports `8099–8999` and do not use router DMZ/exposed-host mode. UFW allows that range only from the detected private LAN.

Port forwarding does not interfere with normal family Wi-Fi use. It only directs unsolicited incoming web connections to this machine. Heavy site traffic can consume upload bandwidth.

## Public IPv4 / CGNAT check

```bash
curl -4 https://api.ipify.org
echo
```

Compare this with the router’s WAN/Internet IPv4. If they differ—or the router shows a private/CGNAT address—ask the ISP for a public IPv4 or Dual Stack.

## DNS on this Ubuntu machine

If the router caches obsolete DNS after a nameserver change, configure reliable public resolvers for the active NetworkManager connection. Example:

```bash
nmcli connection modify "YOUR-WIFI-NAME" ipv4.ignore-auto-dns yes ipv4.dns "1.1.1.1 8.8.8.8"
nmcli device reapply wlp2s0
resolvectl flush-caches
```

Replace the Wi-Fi connection and device names with those reported by `nmcli connection show --active`.

---

# Configuration reference

| Key | Required | Meaning |
|---|---:|---|
| `public` | Yes | `true` enables publication through Caddy/DDNS; `false` keeps dynamic Python/PHP sites LAN-only. Missing values default safely to `false`. |
| `domain` | Yes | Bare hostname without `https://`, path or trailing slash. |
| `aliases` | No | Other hostnames served by the same site, commonly `www`. |
| `type` | Yes | `python`, `php`, `static`, or `proxy`. |
| `entrypoint` | Python | Python file relative to `website/`. |
| `port` | Python/PHP | Unique integer shared across both dynamic types in the root configuration's range (default: 8099 through 8999). |
| `root` | Static/PHP | Document root relative to `website/`; normally `.`, or commonly `public` for a PHP framework. |
| `rewrites` | PHP | Optional validated internal pretty-URL rules, each containing an anchored `source` regex and absolute `target` path. |
| `private_paths` | PHP | Optional Caddy path patterns that must never be downloaded directly, such as `/userdata/*`. |
| `upstream` | Proxy | Private target such as `http://192.168.1.50:80`; no path. |
| `health_path` | No | URL path used by the periodic reachability check; defaults to `/`. |
| `environment` | No | Environment values passed to the Python process. |
| `ddns.enabled` | Yes | Enables Namecheap updates for this site. |
| `ddns.provider` | Yes | Currently only `namecheap`. |
| `ddns.password` | DDNS | Separate Namecheap Dynamic DNS password. |
| `ddns.hosts` | DDNS | Namecheap hosts such as `@` and `www`. |
| `security.max_request_body` | No | Caddy body limit, for example `10MB`. |
| `security.hsts` | No | Sends one-year HSTS; use for permanently HTTPS public domains. |

The manager rejects invalid JSON, unknown settings, wrong value types, missing site folders/entrypoints, unsafe paths, duplicate domains, duplicate ports and obvious password placeholders.

---

# Normal operation

## Quick health check

```bash
cd ~/Desktop/Server
python3 server_manager.py check
systemctl is-active caddy server-manager
python3 server_manager.py status
```

## Prove automatic startup after reboot

```bash
systemctl is-enabled caddy server-manager
sudo reboot
```

After logging back in:

```bash
systemctl is-active caddy server-manager
journalctl -b -u caddy -u server-manager --no-pager
```

Both services should be `enabled` and `active`. The journal should show every public Python backend starting automatically.

## Logs

| Location | Contents |
|---|---|
| `journalctl -u server-manager` | Discovery, DDNS, backend and reload events |
| `journalctl -u caddy` | HTTPS, certificates and Caddy runtime |
| `.server_runtime/logs/manager.log` | Rotating manager log |
| `.server_runtime/logs/backend-NAME.log` | Backend stdout/stderr; 10 MB, five backups |
| `.server_runtime/logs/access-NAME.json` | Caddy access log; rotating JSON |
| `.server_runtime/monitoring.sqlite3` | Aggregated traffic, availability, events and system history |

Follow logs live:

```bash
journalctl -u server-manager -u caddy -f
```

## Change or remove a site

- Edit its configuration: detected within about one minute.
- Make it private: set `public` to `false`.
- Remove it: make it private first, wait briefly, then move/delete its folder.
- Change a domain: prepare Namecheap first, then update `domain`, `aliases` and `ddns.hosts`.

No service restart is normally needed.

## Updates

```bash
sudo apt update
sudo apt full-upgrade
sudo systemctl restart caddy server-manager
```

---

# Troubleshooting

| Symptom | Check |
|---|---|
| Site ignored | Run `python3 server_manager.py check`; inspect JSON, entrypoint, domain and unique port. |
| `502 Bad Gateway` | Backend is unavailable; inspect `backend-NAME.log` and verify `SERVER_HOST` + `SERVER_PORT`. |
| Domain not found | Check Namecheap records/nameservers and propagation with Google/Cloudflare DNS. |
| Old host appears | Remove old A/AAAA/CNAME records and flush local/router DNS caches. |
| HTTPS not issued | Domain must resolve here and public TCP 80/443 must reach Caddy. |
| Local works, mobile fails | Check port forwarding, public IPv4, CGNAT and ISP port filtering. |
| Caddy permission error | Current versions continuously repair new access logs and imported site-file ACLs. Rerun `sudo python3 server_manager.py install` only if ACL tooling itself is missing/broken. |
| Service failed | Run `systemctl status caddy server-manager --no-pager -l`. |

Full diagnostics:

```bash
python3 ~/Desktop/Server/server_manager.py check
systemctl status caddy server-manager --no-pager -l
journalctl -b -u caddy -u server-manager -n 150 --no-pager -l
```

Test from mobile data to avoid router NAT-loopback and stale local DNS issues.

---

# Security and limitations

- Public traffic enters only through Caddy on TCP 80/443.
- Python backends are unprivileged and reachable only from private LAN networks permitted by UFW.
- Observatory login uses its own strongly hashed password. Every action that pauses, resumes, restarts, edits/uploads/deletes files, creates websites, backs up, refreshes, or updates the server requires that Observatory password again. No plaintext password is stored.
- File management is limited to one validated `websites/NAME/` root at a time. Absolute paths, `..`, symlinks and traversal into the root Server configuration/runtime are rejected. Text editing is limited to 2 MB. Files and recursively selected folders are streamed to disk rather than held in memory; the per-file limit is configured with `server_control.max_upload_size_gb` (10 GB by default).
- Root-owned update/restart actions use `server-manager-privileged.path` and a root-owned fixed-action helper. The unprivileged dashboard can request only `install_updates`, `restart:caddy`, or `restart:server-manager`; it cannot supply executable names, arguments, shell commands or filesystem paths. The main manager and all website processes keep `NoNewPrivileges=true`.
- Caddy adds HSTS (when enabled), MIME-sniffing, frame, referrer and permissions headers.
- Request bodies are limited.
- Paths cannot leave a site’s `website/` directory.
- systemd uses `NoNewPrivileges`, protected system/home settings and restricted write paths.
- Logs rotate so they cannot grow without limit.
- UFW blocks unsolicited ports other than allowed services.

This is not a web-application firewall. Each application must still prevent SQL injection, XSS, insecure uploads, weak authentication and secret leakage.

The server cannot stop a volumetric DDoS that saturates the home internet connection before traffic reaches Ubuntu. Use a correctly configured edge proxy such as Cloudflare if that protection becomes necessary.

The installer disables Ubuntu suspend/hibernation and makes lid-close do nothing. This is deliberately system-wide: a sleeping computer cannot serve websites even when its services are enabled. The display may still turn off normally.

To turn this computer back into a normal laptop, undo the server power policy:

```bash
sudo systemctl unmask sleep.target suspend.target hibernate.target hybrid-sleep.target
sudo rm /etc/systemd/logind.conf.d/server-no-suspend.conf
sudo systemctl reload systemd-logind
```

---

# Backup and recovery

Back up:

1. The complete `Server/` folder, especially site code/configuration.
2. Application databases, uploads and generated data consistently.
3. Router DHCP/port-forwarding settings as notes.
4. Namecheap DNS settings and DDNS passwords in encrypted storage.
5. Optionally `/var/lib/caddy`; certificates can otherwise be issued again.

`.server_runtime/logs/` are disposable runtime data. Keep `.server_runtime/monitoring.sqlite3` only if you want to preserve monitoring history; the server works without it.

On a replacement machine:

1. Install a supported Ubuntu LTS release.
2. Restore `Server/` to the normal user’s Desktop.
3. Repair ownership if needed: `sudo chown -R "$USER:$USER" ~/Desktop/Server`.
4. Run `python3 server_manager.py check`.
5. Run `sudo python3 server_manager.py install`.
6. Point the router’s reservation/forwarding to the replacement machine.
7. Verify DDNS, services and public HTTPS.

---

## External components

- [Caddy installation](https://caddyserver.com/docs/install)
- [Caddy automatic HTTPS](https://caddyserver.com/docs/automatic-https)
- [Caddy reverse proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)
- [Namecheap Dynamic DNS](https://www.namecheap.com/support/knowledgebase/subcategory/11/dynamic-dns/)
- [Ubuntu systemd service management](https://documentation.ubuntu.com/server/how-to/software/manage-services/)

Last updated: August 2026.
