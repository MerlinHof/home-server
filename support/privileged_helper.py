#!/usr/bin/env python3
"""Root-owned fixed-action bridge for Server Control. No arbitrary commands."""

import grp, json, os, subprocess, time
from pathlib import Path
import re

CONFIG = Path("/etc/server-manager-privileged.json")

def write_json(path, value, uid, gid):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    os.chown(temporary, uid, gid); os.chmod(temporary, 0o600); os.replace(temporary, path)

def main():
    cfg = json.loads(CONFIG.read_text()); root = Path(cfg["root"]).resolve(); uid, gid = int(cfg["uid"]), int(cfg["gid"])
    requests = root / ".server_runtime" / "privileged-requests"
    state = root / ".server_runtime" / "update-install.json"
    controls = root / ".server_runtime" / "control-commands"
    if requests.resolve().parent != (root / ".server_runtime").resolve(): raise SystemExit("unsafe request path")
    for request in sorted(requests.glob("*.json")):
        try:
            stat = request.stat()
            if stat.st_uid != uid or stat.st_mode & 0o022: continue
            action = json.loads(request.read_text()).get("action")
            if action == "install_updates":
                started = int(time.time()); write_json(state, {"status":"running","started":started,"finished":None,"message":"Installing Ubuntu updates…"}, uid, gid)
                outputs, code = [], 0
                for command in (["/usr/bin/apt-get","update"],["/usr/bin/apt-get","-y","upgrade"]):
                    result = subprocess.run(command, text=True, capture_output=True, timeout=3600)
                    outputs.append(result.stdout + "\n" + result.stderr)
                    if result.returncode: code = result.returncode; break
                write_json(state, {"status":"complete" if code == 0 else "failed","started":started,"finished":int(time.time()),
                           "message":"Updates installed successfully" if code == 0 else "Update installation failed",
                           "output":"\n".join(outputs)[-12000:]}, uid, gid)
                controls.mkdir(parents=True, exist_ok=True); refresh = controls / f"{time.time_ns()}-refresh.json"
                write_json(refresh, {"action":"refresh_updates"}, uid, gid)
            elif action == "restart:caddy": subprocess.run(["/usr/bin/systemctl","restart","caddy"], check=False)
            elif action == "restart:server-manager": subprocess.run(["/usr/bin/systemctl","restart","server-manager"], check=False)
            elif action == "restart:php-fpm":
                units = sorted(Path("/usr/lib/systemd/system").glob("php*-fpm.service"))
                unit = next((item.name for item in units if re.fullmatch(r"php\d+(?:\.\d+)?-fpm\.service", item.name)), None)
                if unit: subprocess.run(["/usr/bin/systemctl", "restart", unit], check=False)
            elif isinstance(action, str) and action.startswith("repair-php-site:"):
                name = action.split(":", 1)[1]
                if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name): raise ValueError("unsafe website name")
                site = (root / "websites" / name).resolve(); website = (site / "website").resolve()
                if site.parent != (root / "websites").resolve() or website.parent != site or not website.is_dir():
                    raise ValueError("unsafe PHP website path")
                site_config = json.loads((site / "config.json").read_text())
                if site_config.get("type") != "php": raise ValueError("write repair requested for non-PHP site")
                php_gid = grp.getgrnam("www-data").gr_gid
                for directory, _, files in os.walk(website, followlinks=False):
                    directory_path = Path(directory)
                    if directory_path.is_symlink(): continue
                    os.chown(directory_path, uid, php_gid)
                    os.chmod(directory_path, directory_path.stat().st_mode | 0o2070)
                    for filename in files:
                        target = directory_path / filename
                        if target.is_symlink(): continue
                        os.chown(target, uid, php_gid)
                        os.chmod(target, target.stat().st_mode | 0o060)
        except Exception as error:
            if 'action' in locals() and action == "install_updates":
                write_json(state, {"status":"failed","started":int(time.time()),"finished":int(time.time()),"message":"Update helper failed","output":str(error)}, uid, gid)
            else:
                print(f"Fixed action failed: {error}", flush=True)
        finally:
            request.unlink(missing_ok=True)

if __name__ == "__main__": main()
