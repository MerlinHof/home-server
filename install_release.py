#!/usr/bin/env python3
"""Install the checked-out platform over an existing Server folder, preserving data."""
from pathlib import Path
import argparse
import re
import subprocess
import sys
import time
from support.deployments import apply_overlay, digest, restore, save_json, self_allowed, self_validate

SOURCE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', type=Path, default=Path.home() / 'Desktop' / 'Server')
    parser.add_argument('--revision', help='Exact published Git commit SHA (for release tracking)')
    parser.add_argument('--rollback', type=Path, help='Restore a specific deployment backup')
    args = parser.parse_args()
    target = args.target.expanduser().resolve()
    if target == SOURCE or not (target / 'server_manager.py').is_file() or not (target / 'config.json').is_file():
        parser.error('Choose the existing Server installation, not the source folder')
    if args.revision and not re.fullmatch(r'[0-9a-f]{40,64}', args.revision): parser.error('Invalid commit SHA')
    if args.rollback:
        backup = args.rollback.resolve()
        if backup.parent != target / '.server_runtime' / 'deployments' / 'backups': parser.error('Choose a backup from this installation')
        restore(target, backup)
        state = target / '.server_runtime' / 'deployments' / 'server.json'
        save_json(state, {'status': 'waiting', 'repository': 'MerlinHof/home-server'})
        print('Rollback completed. Restart server-manager.')
        return
    self_validate(SOURCE)
    files = {p.relative_to(SOURCE).as_posix(): digest(p) for p in SOURCE.rglob('*')
             if p.is_file() and not p.is_symlink() and self_allowed(p.relative_to(SOURCE).as_posix())}
    state_dir = target / '.server_runtime' / 'deployments'
    backup = state_dir / 'backups' / f'server-{time.time_ns()}'
    def validate():
        subprocess.run([sys.executable, str(target / 'server_manager.py'), 'check'], cwd=target, check=True, timeout=60)
    result = apply_overlay(target, SOURCE, files, {}, backup, protected=lambda p: not self_allowed(p), adopt=True, validate=validate)
    save_json(state_dir / 'server.json', {'repository': 'MerlinHof/home-server', 'installed_repository': 'MerlinHof/home-server', 'installed': args.revision,
                                       'manifest': files, 'status': 'current' if args.revision else 'waiting', 'deployed_at': int(time.time()), **result})
    print(f"Installed {result['changed_files']} changed platform files. All hosted websites, config files and runtime state preserved.")
    print(f'Backup: {backup}')
    print('Restart the service using: sudo systemctl restart server-manager')

if __name__ == '__main__': main()
