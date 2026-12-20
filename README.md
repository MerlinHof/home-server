# Observatory

**A self-hosted control room for a home web server.**

Observatory brings deployment, routing, uptime, traffic, machine telemetry, file management and Ubuntu maintenance into one authenticated interface. It runs on ordinary Ubuntu hardware with a Python supervisor, Caddy and optional PHP-FPM. No Docker, Node.js runtime, external database or hosted monitoring service is required.

**2.1.3** · Ubuntu · Python standard library · Caddy · Optional PHP applications

> Source code belongs on GitHub. Application secrets, account data, uploads and databases belong on your server.

[Getting started](#getting-started) · [Host an application](#website-management) · [GitHub deployments](#github-managed-example) · [Automatic server updates](#observatory-self-updates) · [Security](#security-model) · [Recovery](#operations--recovery)

## From commit to production

```mermaid
flowchart LR
    A["Push to GitHub main"] --> B["Observatory checks revision"]
    B --> C{"New revision?"}
    C -->|No| D["Nothing changes"]
    C -->|Yes| E{"Update policy"}
    E -->|Manual| F["Approve in dashboard"]
    E -->|Automatic| G["Fetch changed Git blobs"]
    F --> G
    G --> H["Validate and back up changed files"]
    H --> I["Apply managed code only"]
    I --> J["Restart Python backend if applicable"]
    K["Local user data and config"] -. preserved .-> I
```

A GitHub website checks every five minutes by default. Observatory itself checks every fifteen minutes. Both support immediate checks and manual or automatic approval. No webhook, GitHub token or inbound deployment endpoint is required for public repositories.

---

## What you can do

| Area | Capability |
|---|---|
| Overview | Live health, CPU, memory, uptime, public-site reachability and event timeline |
| Server | Hardware, disks, battery, processes, Ubuntu package updates and global configuration |
| Websites | Static, Python, PHP, reverse-proxy and GitHub-managed sites; files, process controls and recoverable site removal |
| Availability | Historical HTTPS checks, outage timeline and individual site availability |
| Visitors | Page loads, privacy-preserving visitor counts, response codes, transferred bytes and HTTP errors |
| Network | Interface traffic, throughput, Wi-Fi and cumulative machine network statistics |
| GitHub updates | Check and update each GitHub website directly in Websites; manage Observatory releases in Settings |
| Security | Single password login, eight-hour session, CSRF protection, secure HTTPS cookie, logout, login throttling and explicit destructive-action confirmation |

## Getting started

### Already running Observatory?

Open **Settings → Observatory updates → Check now**. If manual approval is enabled, choose **Update server**; in automatic mode, an available revision installs without another click. This is the normal upgrade path—no terminal involved.

### Existing server: bootstrap or recover without losing websites

For installations that do not yet support self-updates, or if the dashboard is unavailable, use a separate checkout of this repository, **not** a clone over your current installation:

```bash
git clone https://github.com/MerlinHof/home-server.git ~/Desktop/Observatory-release
cd ~/Desktop/Observatory-release
python3 install_release.py --target "$HOME/Desktop/Server" --revision "$(git rev-parse HEAD)"
sudo systemctl restart server-manager
```

The release installer validates the incoming Python source, backs up every affected platform file, applies only the allowlisted server files and checks the existing server configuration. It rolls back changed files if validation fails. It never replaces `config.json`, the dashboard's local config, any hosted application directory, monitoring database, password hash, or other runtime data.

After restarting, open **http://localhost:8099** on the host or your existing HTTPS dashboard domain. Check `systemctl status server-manager` and `journalctl -u server-manager -n 100 --no-pager` if needed. Other Python services may briefly restart when the manager restarts.

### New Ubuntu installation

Requirements: Ubuntu 26.04, Python 3, Git, an ordinary desktop user, and the ability to administer system services. Caddy 2.10+, PHP-FPM, ACL tools and Git are installed by the platform installer. Run the initial setup only on a machine you administer.

```bash
git clone https://github.com/MerlinHof/home-server.git ~/Desktop/Server
cd ~/Desktop/Server
# Review config.json and websites/server_dashboard/config.json first.
# For local-only setup: set dashboard domain to localhost and public to false.
python3 server_manager.py check
sudo python3 server_manager.py install
```

The installer provisions Caddy, PHP-FPM, the supervisor's systemd service, protected runtime directories, and a fixed-action privileged helper. It also configures file permissions, UFW rules and always-on power settings. Check the dashboard's hostname and public flag before installing: the repository includes the owner's existing deployment configuration. Review firewall rules before enabling UFW, especially on an SSH-managed machine.

```bash
sudo ufw status verbose
# Only after reviewing the rules and preserving remote access:
sudo ufw enable
```

### First login: create your own administrator password

A fresh installation intentionally has no default password. Set one locally as the normal account that owns the server, not with sudo:

```bash
cd ~/Desktop/Server
SERVER_PORT=8099 python3 - <<'PYTHON'
import getpass
import runpy
from pathlib import Path

auth = Path(".server_runtime/observatory-auth.json")
if auth.exists():
    raise SystemExit("Password already configured. Change it in Settings.")
password = getpass.getpass("New control-room password: ")
if password != getpass.getpass("Confirm password: "):
    raise SystemExit("Passwords do not match.")
auth.parent.mkdir(mode=0o700, exist_ok=True)
(auth.parent / "logs").mkdir(mode=0o700, exist_ok=True)
dashboard = runpy.run_path("websites/server_dashboard/website/server.py")
dashboard["set_password"](password)
print("Administrator password initialized.")
PYTHON
```

Use a unique password of at least 10 characters (a long random password is recommended). The prompt does not echo it or place it in shell history. Only the salted hash is written to the runtime directory.

Open [http://localhost:8099](http://localhost:8099) on the host (substitute your configured port if different). To reach the control room from another device, use your own HTTPS hostname via Caddy, or a VPN with a suitable HTTPS endpoint. Do not reuse the example owner's domain.

## Architecture

```text
Internet ── HTTPS ── Caddy ─────┬── Static files
                               ├── PHP-FPM
                               ├── Python backend (including Observatory)
                               └── Existing LAN services (reverse proxy)
                                      ▲
                            Python Server Manager
                            ├── routing / DDNS / processes
                            ├── monitoring / SQLite / logs
                            ├── GitHub deployment worker
                            └── fixed-action system helper
```

```text
Server/
├── server_manager.py              Supervisor + installation CLI
├── config.json                    Local settings (keep on host)
├── install_release.py             Non-destructive release installer
├── VERSION                        Platform version
├── support/
│   ├── deployments.py             GitHub polling, safe overlay, backups
│   ├── monitoring.py              Monitoring store & history
│   ├── php_runtime.py             PHP-FPM discovery
│   ├── privileged_helper.py       Fixed-action system maintenance helper
│   └── site_templates/            Generic website starter templates
├── websites/
│   ├── server_dashboard/
│   │   ├── config.json            Local routing and port settings
│   │   └── website/               Auth, API, HTML/CSS/JavaScript dashboard
│   └── <your-site>/               Independent site config + application files
├── .server_runtime/               Never committed: logs, SQLite, auth, backups
└── tests/                         Deployment safety regression tests
```

This repository includes the platform and the dashboard, not the other websites or live runtime state. A `.gitignore` prevents routinely adding standalone applications and data directories; it is not a substitute for checking staged changes for secrets.

---

## Website management

Create a website in **Websites → New website**. New sites are not published on the internet until `public` is explicitly enabled. Python and PHP ports are assigned automatically from the configured range, excluding configured ports and ports already bound by another process. Static websites use Caddy and proxies use their upstream; neither needs a dedicated application port.

| Mode | Runtime | Notes |
|---|---|---|
| Static files | Caddy | HTML, CSS, JS and static assets; Caddy serves public sites |
| Python | Python standard runtime | Entry point receives `SERVER_HOST` and `SERVER_PORT` environment variables |
| PHP | Caddy + PHP-FPM | PHP document root, optional internal rewrite rules |
| Proxy | Caddy | Routes to an existing trusted LAN HTTP(S) service |
| GitHub | Static, Python or PHP | Pulls source from `main`; uses the same runtime and routing as ordinary sites |

All sites use `websites/<name>/config.json` and a `website/` subfolder. The manager discovers configuration changes periodically; a local configuration is never replaced by GitHub.

**Working with an existing application:** select **Open files** on its website row to edit text files, upload files, create folders, rename items or inspect its configuration. Removing a website moves the complete site folder into a recovery quarantine; deleting an individual file is permanent. Do not confuse these two operations.

A site with `public: false` has no public Caddy hostname. Python and PHP applications retain their local backend ports; static and reverse-proxy sites need public routing configured to be served through that hostname. Keep backend ports off the public internet.

### Static example

```json
{
  "public": true,
  "type": "static",
  "domain": "www.example.com",
  "aliases": [],
  "root": ".",
  "health_path": "/",
  "ddns": {"enabled": false},
  "security": {"hsts": true, "max_request_body": "10MB"}
}
```

### Python example

```json
{
  "public": false,
  "type": "python",
  "domain": "app.example.com",
  "port": 8100,
  "entrypoint": "server.py",
  "environment": {},
  "health_path": "/"
}
```

In the entry point, bind to the supplied host and port rather than hard-coding a port. Use the dashboard's New website workflow to choose a free port; the example is illustrative. For Python dependencies, install them deliberately on the host in an appropriate environment; the update engine does not execute build/install hooks.

### PHP example

```json
{
  "public": false,
  "type": "php",
  "domain": "notes.example.com",
  "port": 8101,
  "root": ".",
  "health_path": "/",
  "private_paths": ["/userdata/*", "/keys/*"]
}
```

Use the application's public document root when available (for example `"root": "public"`). Do not place secrets in publicly accessible directories. `private_paths` adds HTTP path blocks for PHP sites; it is separate from GitHub deployment preservation. By default Caddy also blocks several common sensitive paths. Confirm that your application's intended API access still works.

### Reverse-proxy example

```json
{
  "public": false,
  "type": "proxy",
  "domain": "service.example.com",
  "upstream": "http://192.168.1.50:8123",
  "health_path": "/"
}
```

A proxy forwards requests to an existing trusted HTTP or HTTPS service; it does not install or supervise that service. Configure the upstream's own authentication and only publish it deliberately.

### GitHub-managed example

You can configure a GitHub deployment at creation time or add a `github` block to an existing website's config. The underlying `type` remains `static`, `python`, or `php` for compatibility with Caddy and monitoring.

```json
{
  "public": false,
  "type": "python",
  "domain": "app.example.com",
  "port": 8100,
  "github": {
    "repository": "your-account/my-project",
    "source": "apps/web",
    "auto_update": true,
    "preserve": ["users.json", "user-content", "settings/local.json"]
  }
}
```

| GitHub field | Meaning |
|---|---|
| `repository` | `owner/name`; only GitHub is accepted |
| `transport` | `https` for public repositories; `ssh` for private repositories |
| `identity` | Optional SSH private key filename under `~/.ssh`, never the key itself |
| `source` | Repository-relative folder, e.g. `apps/web`. Omit for the repo root. |
| `auto_update` | `false` (manual approval) or `true` (deploy changed `main`) |
| `interval_seconds` | 60–86400 seconds; omit to inherit the server-wide website interval (300 seconds by default) |
| `preserve` | Exact relative file or directory paths within local `website/`, including descendants |

GitHub-backed websites are checked every **5 minutes** by default, whether deployment is manual or automatic. To change the default for all websites, merge `"site_updates": {"interval_seconds": 600}` into Observatory’s main `config.json`. A website’s own `github.interval_seconds` takes precedence. Observatory itself uses the separate `server_updates.interval_seconds` setting and defaults to **15 minutes**.

Once created, the website row in **Websites** shows its favicon (or an initial if no local icon is available), runtime, GitHub repository, revision and update status. Use **Check for updates** on any GitHub-backed row to check now. It follows the row’s update policy: automatic sites can deploy immediately, while manual sites still wait for approval. A manual site shows **Update** only when a new revision is available, including the first deploy. Automatic sites deploy new `main` revisions when possible and do not show an Update button. To change a site's policy later, set `github.auto_update` in its local config. A manual update targets the exact checked commit, not a silently changed branch. The updater fetches Git tree metadata using a blob-filtered shallow clone, reuses byte-identical local files, and downloads only missing or changed Git blobs. Protected paths are excluded before blob retrieval. Only changed managed files are written; unchanged files are not replaced. A failed check does not stop the running application.

With `"source": "apps/web"`, an `apps/web/index.html` in GitHub is deployed as `website/index.html`. Neither sibling folders nor their file contents are deployed. `root`, `entrypoint`, and `preserve` are relative to the deployed `website/` folder, not the original repository root. Changing `source` triggers another deployment of the same commit if needed. Unchanged files tracked under the previous source that disappear from the new source are removed by the normal deployment safeguards; local and protected files are retained.

### Compact configuration

Observatory removes empty optional fields and runtime-specific fields that cannot affect the selected site type. For example, a static site has no Python port or environment, and public HTTPS GitHub access needs no SSH identity. Explicit values that affect behavior, such as `security.hsts: false`, are kept. Unknown non-empty keys are not silently discarded. Valid per-site configs are normalized on the periodic site scan and on save in Observatory. The global config removes empty sections and unused SSH identities on save or restart.

### Password-lock a website

Add this section to the **server-local** `config.json` for the site, not to the app repo or its web folder:

```json
"password": {
  "enabled": true,
  "password": "<your own long unique password>",
  "remember": true
}
```

Save via **Websites → Open files → config.json** or edit it on the server. Observatory replaces the password with a salted hash and sets owner-only permissions on the saved config. There is no minimum length setting; the password cannot be blank and must be at most 256 characters. Use a long, unique password for public sites. To change it, enter a new `password` field, which replaces the old hash and invalidates cookies. Remove the section or set `enabled: false` to disable the lock.

- `remember: true` stores a secure, HTTP-only cookie for 30 days. Omit it or use `false` to ask for the password on each full page navigation or reload. The successful login redirect admits that page once; its assets and API requests can continue using the browser-session cookie for up to 12 hours. In-page navigation that does not request a new document is not a reload.
- Locks apply on the site's HTTPS domain and aliases, for static, Python, PHP, and reverse-proxy sites. They do not replace the Observatory dashboard login. Passwords are never accepted over plain HTTP.
- The lock covers requests through Observatory's Caddy. PHP's direct LAN listener is disabled for locked sites. Python is instructed to bind to loopback; make sure your app honors `SERVER_HOST`, `BIND_HOST`, or `HOST` and does not hard-code a public bind. For existing reverse-proxy upstreams, restrict direct access separately. Remove independent port forwards to origins before relying on the lock.
- The login endpoint reserves `/.observatory-lock/`. Existing app logins, if any, remain independent.

### Website favicons

The list prefers local icon files. If none are available, Observatory checks the public site's own HTTPS page and standard favicon paths, including sites served by a reverse proxy. It only follows same-host HTTPS icon URLs with public DNS addresses, sends no cookies or credentials, and caches the result. For a private, locked, or CDN-hosted icon, copy the icon into the site's `website/` folder and point to it with `"favicon": "static/brand-mark.svg"` in the site config. If no icon is available, the row shows the site's initial.

### Why deployment won't overwrite your data

1. Fetch only `main` from GitHub into an isolated temporary directory using Git without shell interpolation or repository hooks.
2. Validate the commit, paths, managed-file limits, runtime entry point and Python syntax where applicable. Symlinks and submodules are unsupported.
3. Exclude protected paths and common data/credential files, including `.env`, database extensions, `.pem` and `.key` files, `data/`, `userdata/`, `uploads/`, `storage/`, `backups/`, `logs/` and `secrets/`. Explicitly preserve application-specific names such as `keys/`, custom attachment folders and locally maintained JSON files.
4. Abort if any untracked file or locally modified tracked file would be overwritten. Move the file or explicitly list it in `preserve` to resolve the conflict.
5. Back up every file that would change, then apply replacements individually. Remove only unchanged files owned by the previous deployed revision and absent from the new one. Never recursively delete the website directory.
6. Roll back changes if file replacement or validation fails. Restart the affected Python backend after a successful deployment.

Backups live under `.server_runtime/deployments/backups/`. They may contain old application code, so keep them private and monitor disk usage. The updater does not perform database migrations, execute arbitrary build scripts or roll back application-level database changes. Test an application and back up data before enabling automatic deployment, especially for dynamic runtimes. File application is journaled with atomic individual replacements, not a zero-downtime multi-file atomic release; a brief mixed-version window is possible for static/PHP assets.

For an existing site, matching existing files may be adopted, but a first deployment never overwrites different unmanaged files. Add all application-specific mutable paths to `preserve` **before** the first deploy. Relative paths refer to the deployed folder, not the original repository when `source` selects a subfolder.

### Connect an existing site to GitHub safely

No special site-specific migration feature is required. Existing website configuration is the source of truth.

1. Back up the entire site, including the database (use its database-native backup mechanism), uploads, keys and configuration.
2. Locate its correct repository and confirm the runtime, entry point or public root.
3. In **Websites → Open files → config.json**, add the `github` object from the example. Begin with `auto_update: false`, and list every application-specific mutable path in `preserve`.
4. Wait for the next check, then select **Update**. Identical local files are adopted. If a collision is reported, compare the local and repository versions, back up the local code, and intentionally resolve the conflict. Do not remove any user-data paths. If changing a runtime entry point, coordinate the change with the initial release.
5. Check the revision, uptime and actual app functionality (including sign-in, existing records and uploads). Only then enable **Auto** if desired.

### Deployment limits and behavior

| Rule | Behavior |
|---|---|
| Branch | `main` only; must match the exact checked commit |
| Managed file count | Up to 20,000 |
| Managed size | Up to 500 MiB across the staged managed files; preserved paths do not count |
| Network transfer | Blob-filtered shallow clone, then fetch only Git blobs not already identical locally (when the remote supports partial clone) |
| Filesystem writes | Only changed managed files; unchanged local files are not overwritten |
| Protected data | Standard protections plus `preserve` paths; these paths do not receive GitHub updates |
| Builds and database migrations | Not run by Observatory; prepare deployable application code and dependencies separately |
| Restart | Python backends restart after successful deployment; server releases restart the supervisor |
| Failure | Conflicts, invalid paths or a failed fetch stop deployment; file-application errors trigger code rollback |

Large repositories can keep original media or other intentionally local immutable archives outside the managed scope. Be aware that excluded files will not receive future updates. Source code and user-data backups remain separate responsibilities.

**Preservation is not a security boundary:** keeping a file out of GitHub deployments does not prevent an application or HTTP server from reading or exposing it. Use private data paths, appropriate permissions, authentication and encrypted off-host backups.

### Private GitHub repositories

Provision a separate **read-only deploy key** for each private repository. Do this as the account running `server-manager`, not root. The noninteractive updater never asks for GitHub credentials and stores no token in the site configuration.

```bash
# Example for a private repository (if needed):
mkdir -p ~/.ssh && chmod 700 ~/.ssh
ssh-keygen -t ed25519 -f ~/.ssh/home-server-deploy -C observatory-deploy -N ''
cat ~/.ssh/home-server-deploy.pub
```

Add **only the public key** to the repository's GitHub Settings → Deploy keys. Leave write access unchecked. Establish and verify the host key using GitHub's published [SSH key fingerprints](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints), then test:

```bash
ssh -T -i ~/.ssh/home-server-deploy -o IdentitiesOnly=yes git@github.com
```

GitHub's SSH test can report successful authentication while denying interactive shell access (exit 1). The daemon requires an already trusted `known_hosts` entry and readable key. Provide a different filename in each site's `github.identity`. Do not reuse deployment keys for unrelated repositories or give them write access.

## Observatory self-updates

The Observatory release card in **Settings** checks the fixed public `MerlinHof/home-server` repository's `main` branch on a 15-minute interval. By default, the server release is **not installed automatically**. Select **Check now**, then **Update server** to approve an exact commit. To make pushing to `main` sufficient for future server updates, enable **Automatic server updates** in Settings (or set `server_updates.auto_update` in the local global configuration). Use this only for your own trusted, tested branch; a bad release can interrupt the control room. The manager validates the release and its current routing configuration, backs up changed platform files, applies only server source paths, and exits so systemd restarts it. No arbitrary repository can replace the server itself. Hosted sites and local config remain in place.

Private repositories do not have to become public: GitHub SSH deploy keys allow unattended read-only fetches. If the owner intentionally publishes the repository, the updater can instead use HTTPS without a key. Merge this object into your existing global configuration under **Server → Global configuration → Edit config.json** (do not replace unrelated settings):

```json
{
  "server_updates": {
    "transport": "https",
    "auto_update": false,
    "interval_seconds": 900
  }
}
```

Keep `auto_update` false for one-click approval, or set it true for push-to-main deployment. Public HTTPS is the default and needs no credentials. If the repository becomes private, set `transport` to `ssh` and `identity` to a local read-only deploy-key filename. This fixed repository cannot be changed through configuration.

The self-update scope includes server code, support modules/templates, Observatory assets, tests and documentation; it excludes both deployed configuration files, application directories and runtime data. The already-installed root-owned helper is not updated automatically. If a release changes that helper or systemd setup, review and rerun the installer manually rather than executing remotely supplied code as root without review.

A watchdog does not guarantee recovery from an application-level regression. If a release fails after the configuration check or cannot start, use the backup recorded by the updater:

```bash
# Use an existing known-good checkout of install_release.py:
python3 ~/Desktop/Observatory-release/install_release.py \
  --target "$HOME/Desktop/Server" \
  --rollback "$HOME/Desktop/Server/.server_runtime/deployments/backups/server-<timestamp>"
sudo systemctl restart server-manager
```

## Local settings

The global `config.json` is intentionally preserved through all updates. Typical values:

```json
{
  "monitoring": {"snapshot_seconds": 5},
  "server_control": {"max_upload_size_gb": 10},
  "manager": {
    "site_scan_seconds": 60,
    "ddns_refresh_seconds": 300,
    "extended_metrics_seconds": 15,
    "health_check_seconds": 15,
    "history_sample_seconds": 15
  },
  "python": {"port_min": 8099, "port_max": 8999},
  "logs": {"backend_max_mb": 10, "backend_backups": 5}
}
```

Restart the manager after changing global settings. Website config changes are discovered automatically. The PHP and Python port range is shared.

### Internet access and DDNS

Reserve the machine's LAN address in your router. Forward TCP 80/443 **only**, and point each public site's DNS records at the public address. For Namecheap dynamic DNS, use the separate DDNS password locally in site configuration. The manager checks the public IP periodically and updates enabled Namecheap host records. Do not commit credentials. Caddy handles TLS certificates, provided DNS and forwarding are working. ISP CGNAT can prevent ordinary inbound IPv4; confirm that the router's WAN address matches the public IP.

Keep application ports and PHP access LAN-restricted. For remote administration use HTTPS through Caddy, or a VPN; do not forward dashboard port 8099 directly.

## Security model

Observatory is an **administrative console for a trusted personal server**, not a multi-tenant hosting platform. A logged-in administrator can manage and execute applications, modify configuration and request fixed system-service operations. Website code running under the manager's Unix account shares trust with the manager; do not deploy untrusted code or grant untrusted collaborators write access to deployment branches. PHP has its own existing execution context but is not a substitute for stronger tenant isolation. Use isolated service users/containers and scoped credentials if you need to host third-party code.

- Login password stored as a salted PBKDF2-SHA256 hash; never in this repository.
- HttpOnly, SameSite=Strict cookie, Secure on HTTPS, eight-hour absolute expiry. Direct HTTP sign-in is limited to loopback; other devices need HTTPS.
- Session and per-session CSRF token required for mutations; origin checks, login throttling, explicit logout, content security policy and no source-file serving by the dashboard.
- One login authorizes ordinary administrative actions; destructive controls still show a confirmation. Changing the password requires the existing password and invalidates other sessions.
- Repository access keys are read-only and local. No automatic root scripts, pip/npm installers or arbitrary shell hooks are run by the deployment worker.
- The root-owned system helper supports fixed maintenance actions; its installed copy is independent of self-updates. Keep the admin account and repository protected with strong credentials and MFA.

## Operations & recovery

```bash
cd ~/Desktop/Server
python3 server_manager.py check            # Validate sites / generated Caddy config
python3 server_manager.py status           # Current monitoring snapshot
sudo systemctl status server-manager      # Supervisor status
sudo journalctl -u server-manager -n 100 --no-pager
sudo systemctl restart server-manager    # Restart platform and Python apps
```

| Problem | Check |
|---|---|
| Dashboard unreachable | `systemctl status server-manager`, backend logs, port 8099, Caddy and TLS |
| GitHub check fails | Repository `owner/name`, `main`, HTTPS/SSH mode, key, known_hosts, internet |
| Deployment conflict | Local or modified file; compare versions, back up and intentionally reconcile before retrying |
| Repository is too large | Choose the actual application subdirectory, audit protected paths and keep oversized local archives outside the managed scope |
| New revision did not deploy | Confirm the policy is Auto or click Update, check the last check time and inspect the row’s error |
| Login after a restart | Sessions are held in memory; sign in again after Observatory restarts |
| Fresh installation cannot log in | Initialize the password locally using the first-login instructions; there is no default password |
| Python crashes after deploy | Backend log, entry point, dependencies, health endpoint; restore code backup if needed |
| Site works on LAN but not externally | DNS, public IP, router port forwarding, CGNAT, Caddy logs |
| No PHP delivery | PHP-FPM status, document root, filesystem ACLs and logs |
| Ubuntu update unavailable | Fixed-action helper/systemd path and package status |

Monitoring is sampled on the host. Missing sensors are reported as unavailable. Public reachability checks originate from the server, not an independent external monitor. Visitor counts are anonymized IP-derived counts, not guaranteed unique people.

For backups, include your full Server folder (all sites, config, `.server_runtime` history and auth state), separately protected credentials, Caddy/systemd configuration and off-machine encrypted copies. A GitHub source repository is not a user-data backup. Regularly verify recovery.

## Development and verification

Python uses the standard library, frontend is native HTML/CSS/JavaScript. Keep the dashboard and supervisor contracts stable; do not add live data or individual hosted sites to the repo.

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall -q server_manager.py support websites/server_dashboard/website
python3 server_manager.py check
# Optional development syntax check if Node.js is installed:
node --check websites/server_dashboard/website/app.js
```

Test deployment and session changes against disposable website directories and a staging host before relying on them for production. The included tests exercise archive traversal, symlinks, file ownership, protected data, collision preflight, commit parsing and rollback. The tests also exercise a real file-protocol partial clone and confirm that protected and unchanged blobs are not downloaded. Live GitHub integration requires network access and systemd permissions; a deploy key is required only for SSH/private repositories.
