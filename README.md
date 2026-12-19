# Observatory

**A self-hosted control room for a home web server.**

Observatory brings deployment, routing, uptime, traffic, machine telemetry, file management and Ubuntu maintenance into one authenticated interface. It runs on ordinary Ubuntu hardware with a Python supervisor, Caddy and optional PHP-FPM. No Docker, Node.js runtime, external database or hosted monitoring service is required.

> Personal project · `MerlinHof/home-server` · main · release 2.1.1

---

## What you can do

| Area | Capability |
|---|---|
| Overview | Live health, CPU, memory, uptime, public-site reachability and event timeline |
| Server | Hardware, disks, battery, network, processes, Ubuntu package updates |
| Websites | Static, Python, PHP, reverse-proxy and GitHub-managed sites; files, process controls and recoverable site removal |
| Availability | Historical HTTPS checks, outage timeline and individual site availability |
| Visitors | Page loads, privacy-preserving visitor counts, response codes, transferred bytes and HTTP errors |
| GitHub updates | Check and update each GitHub website directly in Websites; manage Observatory releases in Settings |
| Security | Single password login, eight-hour session, CSRF protection, secure HTTPS cookie, logout, login throttling and explicit destructive-action confirmation |

## Getting started

### Existing server: upgrade without losing websites

Use a separate checkout of this repository, **not** a clone over your current installation:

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
python3 server_manager.py check
sudo python3 server_manager.py install
```

The installer provisions Caddy, PHP-FPM, the supervisor's systemd service, protected runtime directories, and a fixed-action privileged helper. It also configures file permissions, UFW rules and always-on power settings. Check the dashboard's hostname and public flag before installing: the repository includes the owner's existing deployment configuration. Review firewall rules before enabling UFW, especially on an SSH-managed machine.

```bash
sudo ufw status verbose
# Only after reviewing the rules and preserving remote access:
sudo ufw enable
```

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

### GitHub-managed example

You can configure a GitHub deployment at creation time or add a `github` block to an existing website's config. The underlying `type` remains `static`, `python`, or `php` for compatibility with Caddy and monitoring.

```json
{
  "public": false,
  "type": "python",
  "domain": "app.example.com",
  "port": 8100,
  "entrypoint": "server.py",
  "environment": {},
  "github": {
    "repository": "MerlinHof/my-project",
    "transport": "ssh",
    "identity": "my-project-deploy",
    "source": ".",
    "auto_update": false,
    "interval_seconds": 300,
    "preserve": ["users.json", "user-content", "settings/local.json"]
  }
}
```

| GitHub field | Meaning |
|---|---|
| `repository` | `owner/name`; only GitHub is accepted |
| `transport` | `https` for public repositories; `ssh` for private repositories |
| `identity` | Optional SSH private key filename under `~/.ssh`, never the key itself |
| `source` | Repository subfolder to deploy, `.` for root |
| `auto_update` | `false` (manual approval) or `true` (deploy changed `main`) |
| `interval_seconds` | 60–86400 seconds, default 300 |
| `preserve` | Exact relative file or directory paths within local `website/`, including descendants |

Once created, the website row in **Websites** shows its GitHub repository, revision, update status and policy. Select **Check GitHub** to check immediately. In manual mode, **Deploy** or **Update** appears on that row only when a new revision is available. The **Manual / Auto** control switches the update policy without editing JSON. New sites default to local-only; enable **Publish via HTTPS** in the creation dialog if they should be publicly routed. A manual deployment targets the **exact checked commit**, not a silently changed branch. If the branch changes while fetching, check again. Automatic mode checks and deploys a new `main` revision when possible. A failed check does not stop the running application.

**Existing Still installation:** If the legacy Still Journal site is detected, a one-time **Convert to GitHub** button appears in its website row. It validates the public repository, backs up both SQLite databases, archives the original code and configuration, and links the existing site to automatic updates. Unexpected protected files stop the conversion rather than risking user data.

### Why deployment won't overwrite your data

1. Fetch only `main` from GitHub into an isolated temporary directory using Git without shell interpolation or repository hooks.
2. Validate the commit, paths, archive limits, runtime entry point and Python syntax where applicable. Symlinks and submodules are unsupported.
3. Exclude protected paths and common data/credential files, including `.env`, databases, `data/`, `userdata/`, `uploads/`, `storage/`, `backups/` and `secrets/`.
4. Abort if any untracked file or locally modified tracked file would be overwritten. Move the file or explicitly list it in `preserve` to resolve the conflict.
5. Back up every file that would change, then apply replacements individually. Remove only unchanged files owned by the previous deployed revision and absent from the new one. Never recursively delete the website directory.
6. Roll back changes if file replacement or validation fails. Restart the affected Python backend after a successful deployment.

Backups live under `.server_runtime/deployments/backups/`. They may contain old application code, so keep them private and monitor disk usage. The updater does not perform database migrations, execute arbitrary build scripts or roll back application-level database changes. Test an application and back up data before enabling automatic deployment, especially for dynamic runtimes. File application is journaled with atomic individual replacements, not a zero-downtime multi-file atomic release; a brief mixed-version window is possible for static/PHP assets.

For an existing site, matching existing files may be adopted, but a first deployment never overwrites different unmanaged files. Add all application-specific mutable paths to `preserve` **before** the first deploy. Relative paths refer to the deployed folder, not the original repository when `source` selects a subfolder.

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

Private repositories do not have to become public: GitHub SSH deploy keys allow unattended read-only fetches. If the owner intentionally publishes the repository, the updater can instead use HTTPS without a key. Configure it under Server → Global configuration:

```json
"server_updates": {
  "transport": "https",
  "auto_update": false,
  "interval_seconds": 900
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
| Deployment conflict | Local or modified file; preserve it or intentionally relocate it before retrying |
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

Test deployment and session changes against disposable website directories and a staging host before relying on them for production. The included tests exercise archive traversal, symlinks, file ownership, protected data, collision preflight, commit parsing and rollback. Network access, a configured GitHub key and systemd service permissions are needed for live integration testing.
