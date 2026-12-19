"""One-time Still conversion; retain the data directories and archive the old code."""
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
from support.deployments import (
    fetch_snapshot, github_config, read_state, remote_head, save_json, validate_python,
)

NAME = 'site-still-journal'
REPOSITORY = 'MerlinHof/still-journal'


def eligible(root):
    site = root / 'websites/still-journal'
    cfg = read_state(site / 'config.json')
    env = cfg.get('environment', {})
    return (cfg.get('type') == 'python' and cfg.get('domain') == 'journal.merlinhof.de'
            and 'github' not in cfg and env.get('DATA_DIR') == '../data-v2'
            and (site / 'website').is_dir() and not (site / 'website').is_symlink())


def backup_db(source, destination):
    if not source.is_file() or source.is_symlink():
        raise ValueError('Expected Still database is missing or unsafe')
    with sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True) as db:
        with sqlite3.connect(destination) as backup:
            db.backup(backup)
            if backup.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise ValueError('Still database backup failed integrity check')
    destination.chmod(0o600)


def recover(root, service):
    """Restore an interrupted conversion before the normal deployment worker begins."""
    state = service.status(NAME)
    if state.get('status') != 'deploying' or not state.get('conversion'):
        return
    archive_name = state.get('conversion_archive', '')
    archive = service.state_dir / archive_name
    site = root / 'websites/still-journal'
    website = site / 'website'
    if archive_name.startswith('still-migration-') and archive.parent == service.state_dir and (archive / 'website').is_dir():
        if website.exists():
            os.replace(website, archive / 'interrupted-new-code')
        os.replace(archive / 'website', website)
        shutil.copy2(archive / 'config.json', site / 'config.json')
    service._set(NAME, status='error', error='Interrupted Still conversion; original code restored', conversion=False)


def convert(root, service):
    if not eligible(root):
        raise ValueError('Still is already linked or its configuration has changed')
    site = root / 'websites/still-journal'
    config_path, website = site / 'config.json', site / 'website'
    config = read_state(config_path)
    cfg = github_config({'repository': REPOSITORY, 'auto_update': True,
                         'preserve': ['data', 'data-v2', '.env']})
    service._set(NAME, status='deploying', error=None, conversion=True, conversion_archive='')
    try:
        with tempfile.TemporaryDirectory(prefix='still-fetch-', dir=service.state_dir) as tmp:
            work = Path(tmp)
            stage = work / 'staged'
            sha = remote_head(cfg)
            files = fetch_snapshot(cfg, sha, work, stage)
            validate_python(stage)
            if not {'server.py', 'public/index.html', 'public/app.js', 'maintenance.py'} <= files.keys():
                raise ValueError('GitHub revision lacks required Still application files')
            # Do not silently relocate data inside the old code tree.
            from support.deployments import is_protected
            for p in website.rglob('*'):
                rel = p.relative_to(website).as_posix()
                if p.is_symlink() or (is_protected(rel) and '__pycache__' not in p.parts):
                    raise ValueError('Unexpected protected file in website; conversion stopped: ' + rel)
            archive = service.state_dir / f'still-migration-{time.time_ns()}'
            archive.mkdir(mode=0o700)
            shutil.copy2(config_path, archive / 'config.json')
            for folder in ('data', 'data-v2'):
                backup_db(site / folder / 'still.sqlite', archive / (folder + '.sqlite'))
            service._set(NAME, conversion_archive=archive.name)
            config['entrypoint'] = 'server.py'
            config['environment']['STILL_PUBLIC_DIR'] = 'public'
            config['github'] = cfg
            os.replace(website, archive / 'website')
            os.replace(stage, website)
            save_json(config_path, config)
            service._set(NAME, repository=REPOSITORY, installed_repository=REPOSITORY, remote=sha,
                         installed=sha, manifest=files, status='current', error=None,
                         conversion=False, checked_at=int(time.time()), deployed_at=int(time.time()))
            return True
    except BaseException as error:
        recover(root, service)
        service._set(NAME, status='error', error=str(error), conversion=False)
        raise
