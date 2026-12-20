"""Canonical on-disk configs; never discard unrecognised non-empty settings."""

from support.deployments import github_config, server_update_config, site_update_interval
from support.site_lock import normalize_password

RUNTIME_FIELDS = {
    "static": {"root"},
    "python": {"entrypoint", "port", "environment"},
    "php": {"root", "port", "rewrites", "private_paths"},
    "proxy": {"upstream"},
}
RUNTIME_KEYS = set.union(*RUNTIME_FIELDS.values())


def absent(value):
    return value is None or value in ("", [], {})


def compact_site(raw):
    if not isinstance(raw, dict):
        raise ValueError("config root must be an object")
    kind = raw.get("type")
    if not isinstance(kind, str) or kind not in RUNTIME_FIELDS:
        raise ValueError("type must be 'python', 'php', 'static' or 'proxy'")
    cfg = {key: value for key, value in raw.items()
           if key not in RUNTIME_KEYS or key in RUNTIME_FIELDS[kind]}
    for key in ("aliases", "health_path", "ddns", "security", "note", "github", "favicon",
                "password", "private_paths", "rewrites", "environment", "entrypoint", "root"):
        if key in cfg and absent(cfg[key]):
            del cfg[key]
    if cfg.get("entrypoint") == "server.py": del cfg["entrypoint"]
    if cfg.get("root") == ".": del cfg["root"]
    for key in ("security", "ddns"):
        value = cfg.get(key)
        if isinstance(value, dict):
            cfg[key] = {k: v for k, v in value.items() if not absent(v)}
            if not cfg[key] or (key == "ddns" and cfg[key] == {"enabled": False}):
                cfg.pop(key)
    if "github" in cfg:
        git = cfg["github"]
        if isinstance(git, dict):
            git = {k: v for k, v in git.items()
                   if k not in {"identity", "source", "transport", "preserve", "interval_seconds", "auto_update"} or not absent(v)}
            if git.get("transport", "https") == "https":
                git.pop("identity", None)
        explicit_interval = isinstance(git, dict) and "interval_seconds" in git
        git = github_config(git)
        defaults = {"source": ".", "transport": "https", "identity": "", "preserve": [],
                    "auto_update": False}
        if not explicit_interval:
            git.pop("interval_seconds")
        cfg["github"] = {k: v for k, v in git.items() if k not in defaults or v != defaults[k]}
    if "password" in cfg:
        cfg["password"] = normalize_password(cfg["password"])
        if not cfg["password"]:
            del cfg["password"]
    return cfg


def compact_global(raw):
    if not isinstance(raw, dict):
        raise ValueError("Global configuration must be a JSON object")
    cfg = {}
    for key, value in raw.items():
        if isinstance(value, dict):
            value = {k: v for k, v in value.items() if not absent(v)}
            if key == "server_updates":
                if value.get("transport", "https") == "https":
                    value.pop("identity", None)
                server_update_config(value)
            elif key == "site_updates":
                site_update_interval(value)
        if not absent(value):
            cfg[key] = value
    return cfg
