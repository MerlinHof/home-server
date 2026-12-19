"""Small, version-independent helpers for Ubuntu PHP-FPM integration."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess

PHP_PACKAGES = (
    "php-fpm", "php-cli", "php-curl", "php-mbstring", "php-xml", "php-zip",
    "php-sqlite3", "php-mysql", "composer",
)
PHP_SOCKET = Path("/run/php/php-fpm.sock")


def fpm_service() -> str | None:
    """Return the installed versioned FPM unit without hard-coding a PHP release."""
    units = sorted(Path("/usr/lib/systemd/system").glob("php*-fpm.service"))
    units += sorted(Path("/lib/systemd/system").glob("php*-fpm.service"))
    for unit in units:
        if re.fullmatch(r"php\d+(?:\.\d+)?-fpm\.service", unit.name):
            return unit.name
    return None


def fpm_running() -> bool:
    service = fpm_service()
    if not service:
        return False
    return subprocess.run(
        ["systemctl", "is-active", "--quiet", service],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0
