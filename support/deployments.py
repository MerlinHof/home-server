"""GitHub deployment engine. No shell, build hooks, or destructive git resets.

Only repository-owned regular files are managed; local-only and protected files
are never deleted. All replacements are backed up before any mutation.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath

SERVER_REPOSITORY = 'MerlinHof/home-server'
BRANCH = 'main'
MAX_FILES = 20000
MAX_BYTES = 500 * 1024 * 1024
DEFAULT_PROTECTED = {'data', 'userdata', 'user_data', 'uploads', 'storage', 'backups', 'logs', 'secrets', '.git', '.env', '.venv', 'venv', 'node_modules', '__pycache__'}
SELF_FIXED = {'server_manager.py', 'README.md', 'Open Server Dashboard.html', '.gitignore', 'install_release.py', 'VERSION'}
SELF_PREFIXES = ('support/', 'websites/server_dashboard/website/', 'tests/')


def relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 500 or '\\' in value or any(ord(c) < 32 for c in value):
        raise ValueError('Unsafe relative path')
    p = PurePosixPath(value)
    if p.is_absolute() or any(x in {'', '.', '..'} for x in value.split('/')):
        raise ValueError(f'Unsafe relative path: {value!r}')
    return p.as_posix()


SITE_POLL_SECONDS = 300


def site_update_interval(settings):
    if not isinstance(settings, dict) or set(settings) - {'interval_seconds'}:
        raise ValueError('site_updates accepts only interval_seconds')
    interval = settings.get('interval_seconds', SITE_POLL_SECONDS)
    if type(interval) is not int or not 60 <= interval <= 86400:
        raise ValueError('site_updates.interval_seconds must be an integer from 60 to 86400')
    return interval


def github_config(value: dict, default_interval=SITE_POLL_SECONDS) -> dict:
    if not isinstance(value, dict): raise ValueError('github must be an object')
    if set(value) - {'repository', 'transport', 'identity', 'auto_update', 'interval_seconds', 'preserve', 'source'}:
        raise ValueError('Unknown GitHub configuration field')
    repo = value.get('repository', '')
    if not isinstance(repo, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}', repo) or repo.split('/')[1] in {'.', '..'}:
        raise ValueError('GitHub repository must be owner/name')
    transport = value.get('transport', 'https')
    if transport not in {'https', 'ssh'}: raise ValueError('transport must be https or ssh')
    identity = value.get('identity', '')
    if not isinstance(identity, str) or (identity and (transport != 'ssh' or not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,100}', identity))):
        raise ValueError('SSH identity must name a file in ~/.ssh')
    auto = value.get('auto_update', False)
    interval = value.get('interval_seconds', default_interval)
    if type(auto) is not bool or type(interval) is not int or not 60 <= interval <= 86400:
        raise ValueError('auto_update must be boolean and interval_seconds 60–86400')
    preserve = value.get('preserve', [])
    if not isinstance(preserve, list) or len(preserve) > 100 or any(not isinstance(p, str) for p in preserve): raise ValueError('preserve must be a list of relative paths (max 100)')
    source = value.get('source', '.')
    if source != '.': source = relative_path(source)
    return {'repository': repo, 'transport': transport, 'identity': identity, 'auto_update': auto,
            'interval_seconds': interval, 'preserve': sorted({relative_path(p.rstrip('/')) for p in preserve}), 'source': source}


def server_update_config(settings: dict) -> dict:
    if not isinstance(settings, dict) or set(settings) - {'transport', 'identity', 'auto_update', 'interval_seconds'}:
        raise ValueError('server_updates accepts only transport, identity, auto_update and interval_seconds')
    transport = settings.get('transport', 'https')
    return github_config({'repository': SERVER_REPOSITORY, 'transport': transport,
                          'identity': settings.get('identity', 'home-server-deploy' if transport == 'ssh' else ''),
                          'auto_update': settings.get('auto_update', False),
                          'interval_seconds': settings.get('interval_seconds', 900)})


def is_protected(path: str, extra=()) -> bool:
    parts = PurePosixPath(path).parts
    # Disallow private files and likely mutable databases even if tracked by Git.
    if any(p.lower() in DEFAULT_PROTECTED or p.startswith('.env.') or p.lower().endswith(('.db', '.db-wal', '.db-shm', '.sqlite', '.sqlite3', '.sqlite-wal', '.sqlite-shm', '.sqlite3-wal', '.sqlite3-shm', '.pem', '.key')) for p in parts):
        return True
    return any(path == p or path.startswith(p + '/') for p in extra)


def self_allowed(path: str) -> bool:
    return (path in SELF_FIXED or path.startswith(SELF_PREFIXES)) and not is_protected(path)


def safe_target(root: Path, rel: str) -> Path:
    rel = relative_path(rel)
    if root.is_symlink(): raise ValueError('Deployment root is a symlink')
    p = root
    for part in PurePosixPath(rel).parts:
        p = p / part
        if p.is_symlink(): raise ValueError(f'Symbolic links are not deployed: {rel}')
    return p


def digest(path: Path) -> str:
    with path.open('rb') as f: return hashlib.file_digest(f, 'sha256').hexdigest()


def save_json(path: Path, value: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.state-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f: json.dump(value, f, indent=2); f.write('\n'); f.flush(); os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_state(path: Path) -> dict:
    try: return json.loads(path.read_text())
    except FileNotFoundError: return {}


def git_options(cfg: dict):
    env = os.environ.copy()
    env.update(GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='/bin/false', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
               GIT_PROTOCOL_FROM_USER='0', GIT_ALLOW_PROTOCOL='https:ssh', GIT_SSH_COMMAND='ssh -o BatchMode=yes -o StrictHostKeyChecking=yes')
    if cfg['identity']:
        import shlex
        identity = Path.home() / '.ssh' / cfg['identity']
        env['GIT_SSH_COMMAND'] += ' -o IdentitiesOnly=yes -i ' + shlex.quote(str(identity))
    url = f"git@github.com:{cfg['repository']}.git" if cfg['transport'] == 'ssh' else f"https://github.com/{cfg['repository']}.git"
    return url, env


def run_git(args: list[str], cfg: dict, cwd: Path | None = None, timeout=90, output=None,
            input_data=None, no_lazy=False):
    _, env = git_options(cfg)
    if no_lazy: env['GIT_NO_LAZY_FETCH'] = '1'
    options = {'input': input_data} if input_data is not None else {'stdin': subprocess.DEVNULL}
    result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', *args], cwd=cwd, env=env,
                            stdout=output or subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, **options)
    if result.returncode:
        raise ValueError('GitHub request failed. Check repository access, network and SSH key/known_hosts.')
    return result.stdout


def remote_head(cfg: dict) -> str:
    url, _ = git_options(cfg)
    output = run_git(['ls-remote', '--exit-code', url, 'refs/heads/main'], cfg, timeout=25).decode().split()
    if len(output) != 2 or not re.fullmatch(r'[0-9a-f]{40,64}', output[0]) or output[1] != 'refs/heads/main':
        raise ValueError('GitHub main branch not found')
    return output[0]


def extract_archive(archive: Path, dest: Path, *, source='.', allowed=lambda p: True) -> dict[str, str]:
    """Extract only regular files from a Git archive, safely and within limits."""
    dest.mkdir(parents=True, exist_ok=True)
    files, total = {}, 0
    prefix = '' if source == '.' else source + '/'
    with tarfile.open(archive, 'r:') as tar:
        for member in tar:
            raw = member.name.rstrip('/')
            if not raw: continue
            relative_path(raw)
            if prefix and not raw.startswith(prefix): continue
            rel = raw[len(prefix):]
            if not rel or not allowed(rel): continue
            if member.isdir(): continue
            if not member.isfile(): raise ValueError(f'Repository contains a symlink or unsupported entry: {rel}')
            if rel in files: raise ValueError('Duplicate archive file')
            total += member.size
            if len(files) >= MAX_FILES or total > MAX_BYTES: raise ValueError('Repository exceeds deployment size limit')
            target = safe_target(dest, rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as f, target.open('xb') as out: shutil.copyfileobj(f, out)
            target.chmod(0o755 if member.mode & 0o111 else 0o644)
            files[rel] = digest(target)
    if not files: raise ValueError('No deployable files found in selected repository folder')
    return files


def git_blob_id(path: Path, algorithm='sha1'):
    size = path.stat().st_size
    h = hashlib.new(algorithm)
    h.update(f'blob {size}\0'.encode())
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''): h.update(chunk)
    return h.hexdigest()


def fetch_snapshot(cfg: dict, expected: str, work: Path, dest: Path, *, self_update=False, local_root=None):
    """Fetch tree metadata first; download only blobs not already identical locally.

    No checkout, filters, repository hooks or build commands execute. The fully
    staged tree still passes the existing SHA-256 manifest and overlay checks.
    """
    url, _ = git_options(cfg)
    clone = work / 'clone'
    run_git(['clone', '--filter=blob:none', '--no-checkout', '--depth=1', '--single-branch',
             '--branch', BRANCH, '--', url, str(clone)], cfg, timeout=300)
    actual = run_git(['rev-parse', 'HEAD'], cfg, cwd=clone).decode().strip()
    if actual != expected: raise ValueError('Main changed after the check; check again before deploying')
    algorithm = 'sha256' if len(actual) == 64 else 'sha1'
    # Select the literal subtree before listing entries, so unrelated symlinks,
    # submodules and blobs cannot affect a subfolder deployment.
    source = cfg['source']
    tree_ref = 'HEAD' if source == '.' else f'HEAD:{source}'
    if source != '.' and run_git(['cat-file', '-t', tree_ref], cfg, cwd=clone).strip() != b'tree':
        raise ValueError('GitHub source must name a folder')
    tree = run_git(['ls-tree', '-r', '-z', tree_ref], cfg, cwd=clone)
    allowed = self_allowed if self_update else lambda p: not is_protected(p, cfg['preserve'])
    entries = {}
    for entry in tree.split(b'\0'):
        if not entry: continue
        header, raw = entry.split(b'\t', 1)
        mode, kind, oid = header.decode('ascii').split()
        if mode == '160000': raise ValueError('Git submodules are not supported')
        rel = relative_path(raw.decode('utf-8'))
        if not rel or not allowed(rel): continue
        if mode not in {'100644', '100755'} or kind != 'blob':
            raise ValueError(f'Repository contains a symlink or unsupported entry: {rel}')
        if not re.fullmatch(r'[0-9a-f]{40,64}', oid) or len(oid) != len(actual) or rel in entries:
            raise ValueError('Invalid Git tree entry')
        entries[rel] = (oid, mode)
        if len(entries) > MAX_FILES: raise ValueError('Repository exceeds deployment file limit')
    if not entries: raise ValueError('No deployable files found in selected repository folder')
    dest.mkdir(parents=True, exist_ok=True)
    total, files, missing = 0, {}, {}
    for rel, (oid, mode) in entries.items():
        local = safe_target(local_root, rel) if local_root is not None else None
        target = safe_target(dest, rel)
        if local is not None and local.is_file() and git_blob_id(local, algorithm) == oid:
            size = local.stat().st_size
            if total + size > MAX_BYTES: raise ValueError('Repository exceeds deployment size limit')
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(local, target)
            if git_blob_id(target, algorithm) == oid:
                target.chmod(0o755 if mode == '100755' else 0o644)
                files[rel] = digest(target)
                total += size
                continue
            target.unlink()
        missing.setdefault(oid, []).append((rel, mode))
    if not missing: return files
    ids = list(missing)
    def batch_input(objects):
        return ('\n'.join(objects) + '\n').encode('ascii')
    def sizes():
        result = run_git(['cat-file', '--batch-check=%(objectname) %(objecttype) %(objectsize)'],
                         cfg, cwd=clone, input_data=batch_input(ids), no_lazy=True)
        return {parts[0]: (int(parts[2]) if len(parts) == 3 and parts[1] == 'blob' else None)
                for line in result.decode('ascii').splitlines() if (parts := line.split())}
    available = sizes()
    absent = [oid for oid in ids if available.get(oid) is None]
    if absent:
        # The same bulk object-fetch protocol used by Git's own partial-clone
        # promisor remote: only explicitly requested blob IDs are downloaded.
        run_git(['-c', 'fetch.negotiationAlgorithm=noop', 'fetch', 'origin', '--no-tags', '--no-write-fetch-head', '--recurse-submodules=no',
                 '--filter=blob:none', '--stdin'], cfg, cwd=clone,
                timeout=300, input_data=batch_input(absent), no_lazy=True)
        available = sizes()
    for oid in ids:
        size = available.get(oid)
        if size is None or size < 0: raise ValueError('GitHub did not return every requested file')
        total += size * len(missing[oid])
        if total > MAX_BYTES: raise ValueError('Repository exceeds deployment size limit')
    batch = work / 'blobs'
    with batch.open('wb') as out:
        run_git(['cat-file', '--batch'], cfg, cwd=clone, timeout=300, output=out,
                input_data=batch_input(ids), no_lazy=True)
    with batch.open('rb') as source:
        for oid in ids:
            size = available[oid]
            if source.readline() != f'{oid} blob {size}\n'.encode():
                raise ValueError('Unexpected Git blob stream')
            rel, mode = missing[oid][0]
            first = safe_target(dest, rel)
            first.parent.mkdir(parents=True, exist_ok=True)
            with first.open('xb') as out:
                left = size
                while left:
                    chunk = source.read(min(left, 1024 * 1024))
                    if not chunk: raise ValueError('Truncated Git blob')
                    out.write(chunk)
                    left -= len(chunk)
            if source.read(1) != b'\n' or git_blob_id(first, algorithm) != oid:
                raise ValueError('Git blob integrity check failed')
            sha = digest(first)
            first.chmod(0o755 if mode == '100755' else 0o644)
            files[rel] = sha
            for rel, mode in missing[oid][1:]:
                target = safe_target(dest, rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(first, target)
                target.chmod(0o755 if mode == '100755' else 0o644)
                files[rel] = sha
    return files


def atomic_copy(source: Path, target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.deploy-', dir=target.parent)
    os.close(fd)
    try:
        shutil.copy2(source, temp)
        os.replace(temp, target)
    finally: Path(temp).unlink(missing_ok=True)


def restore(root: Path, backup: Path):
    journal = read_state(backup / 'journal.json')
    for rel, existed in reversed(list(journal['files'].items())):
        target = safe_target(root, rel)
        if existed: atomic_copy(backup / 'previous' / rel, target)
        else: target.unlink(missing_ok=True)


def apply_overlay(root: Path, staged: Path, files: dict[str, str], previous: dict[str, str], backup: Path,
                  *, protected=lambda p: False, adopt=False, validate=None) -> dict:
    """Preflight every collision then write; reverse the journal on failure.

    Never removes directories or local-only files. A modified tracked file is a
    conflict rather than silent data loss. For self-update, adopt only approved paths.
    """
    if root.is_symlink() or not root.is_dir(): raise ValueError('Invalid deployment root')
    changes = {}
    for rel in sorted(set(previous) | set(files)):
        if protected(rel): continue
        target = safe_target(root, rel)
        if target.exists() and not target.is_file(): raise ValueError(f'File/directory collision: {rel}')
        # Check parent components before the first write.
        for ancestor in target.parents:
            if ancestor == root: break
            if ancestor.exists() and not ancestor.is_dir(): raise ValueError(f'Parent is not a directory: {rel}')
        exists = target.is_file()
        disk = digest(target) if exists else None
        desired = files.get(rel)
        if disk == desired: continue
        if exists and not adopt and disk != previous.get(rel):
            raise ValueError(f'Local file would be overwritten: {rel}. Add it to preserve or move it first.')
        if desired is None and not exists: continue
        changes[rel] = exists
    backup.mkdir(parents=True, mode=0o700, exist_ok=False)
    for rel, existed in changes.items():
        if existed:
            old = backup / 'previous' / rel; old.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(safe_target(root, rel), old)
    save_json(backup / 'journal.json', {'files': changes, 'status': 'applying'})
    try:
        for rel in changes:
            target = safe_target(root, rel)
            if rel in files: atomic_copy(staged / rel, target)
            else: target.unlink(missing_ok=True)
        if validate is not None: validate()
        save_json(backup / 'journal.json', {'files': changes, 'status': 'complete'})
    except BaseException:
        restore(root, backup)
        save_json(backup / 'journal.json', {'files': changes, 'status': 'rolled_back'})
        raise
    return {'changed_files': len(changes), 'backup': backup.name}


def validate_python(staged: Path):
    for p in staged.rglob('*.py'):
        ast.parse(p.read_bytes(), filename=str(p.relative_to(staged)))


def self_validate(staged: Path):
    required = ('server_manager.py', 'support/monitoring.py', 'support/deployments.py', 'websites/server_dashboard/website/server.py', 'websites/server_dashboard/website/index.html', 'websites/server_dashboard/website/app.js', 'websites/server_dashboard/website/style.css', 'VERSION')
    if any(not (staged / p).is_file() for p in required): raise ValueError('Incomplete Server Observatory release')
    validate_python(staged)


class DeploymentService:
    """One background worker, status per target, explicit commit approval."""
    def __init__(self, root: Path):
        self.root = root
        self.state_dir = root / '.server_runtime' / 'deployments'
        self.state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)

    def recover_interrupted(self):
        # Called only by the manager before launching its deployment worker.
        for name, (_, target, _) in self.targets().items():
            state = self.status(name)
            if state.get('status') != 'deploying': continue
            for backup in sorted((self.state_dir / 'backups').glob(name + '-[0-9]*'), reverse=True):
                if backup.name.rsplit('-', 1)[0] != name: continue
                journal = read_state(backup / 'journal.json')
                if journal.get('status') == 'applying':
                    restore(target, backup)
                    save_json(backup / 'journal.json', {**journal, 'status': 'rolled_back'})
                break
            self._set(name, status='error', error='Interrupted deployment; check local files and retry')

    def state_path(self, name):
        if not re.fullmatch(r'[a-z0-9_-]{1,70}', name): raise ValueError('Invalid deployment target')
        return self.state_dir / f'{name}.json'

    def status(self, name): return read_state(self.state_path(name))

    def _set(self, name, **updates):
        state = self.status(name); state.update(updates); save_json(self.state_path(name), state); return state

    def targets(self):
        targets = {}
        settings = read_state(self.root / 'config.json')
        interval = site_update_interval(settings.get('site_updates', {}))
        for folder in (self.root / 'websites').iterdir():
            if folder.name == 'server_dashboard' or folder.is_symlink() or not folder.is_dir() or not re.fullmatch(r'[a-z0-9_-]{1,64}', folder.name): continue
            try:
                cfg = json.loads((folder / 'config.json').read_text())
                if isinstance(cfg, dict) and 'github' in cfg:
                    if cfg.get('type') not in {'static', 'python', 'php'}: continue
                    targets['site-'+folder.name] = (github_config(cfg['github'], interval), folder / 'website', cfg)
            except (OSError, ValueError, TypeError): continue
        targets['server'] = (server_update_config(settings.get('server_updates', {})), self.root, {})
        return targets

    @staticmethod
    def matches(state, cfg, revision):
        return (state.get('installed') == revision and state.get('installed_repository') == cfg['repository']
                and state.get('installed_source', '.') == cfg['source'])

    def check(self, name, cfg):
        state = self.status(name)
        try:
            self._set(name, status='checking', error=None)
            head = remote_head(cfg)
            return self._set(name, repository=cfg['repository'], checked_source=cfg['source'], remote=head, checked_at=int(time.time()),
                             status='current' if self.matches(state, cfg, head) else 'available', error=None)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            return self._set(name, repository=cfg['repository'], status='error', error=str(e), checked_at=int(time.time()))

    def deploy(self, name, cfg, target, runtime_cfg, expected):
        state = self.status(name)
        if not re.fullmatch(r'[0-9a-f]{40,64}', str(expected)): raise ValueError('Check for updates first')
        if (state.get('remote') != expected or state.get('repository') != cfg['repository']
                or state.get('checked_source', '.') != cfg['source']):
            raise ValueError('Selected commit or source has changed; check GitHub again')
        if self.matches(state, cfg, expected): return False
        self._set(name, status='deploying', error=None)
        try:
            with tempfile.TemporaryDirectory(prefix='fetch-', dir=self.state_dir) as tmp:
                work = Path(tmp); staged = work / 'staged'; is_self = name == 'server'
                files = fetch_snapshot(cfg, expected, work, staged, self_update=is_self, local_root=target)
                if is_self: self_validate(staged)
                elif runtime_cfg.get('type') == 'python':
                    validate_python(staged)
                    entry = relative_path(runtime_cfg.get('entrypoint', 'server.py'))
                    if entry not in files: raise ValueError('Python entry point is not in this revision')
                elif runtime_cfg.get('type') == 'php':
                    root = runtime_cfg.get('root', '.')
                    prefix = '' if root == '.' else relative_path(root) + '/'
                    if not any(prefix + item in files for item in ('index.php', 'index.html')): raise ValueError('PHP index is missing')
                else:
                    root = runtime_cfg.get('root', '.')
                    if root != '.' and not (staged / relative_path(root)).is_dir(): raise ValueError('Static document root is missing')
                backup = self.state_dir / 'backups' / f'{name}-{time.time_ns()}'
                old = state.get('manifest', {}) if state.get('installed_repository') == cfg['repository'] else {}
                # Self-updates never touch local config or any hosted application.
                protected = (lambda p: not self_allowed(p)) if is_self else (lambda p: is_protected(p, cfg['preserve']))
                def validate_release():
                    if not is_self: return
                    import sys
                    result = subprocess.run([sys.executable, str(target / 'server_manager.py'), 'check'], cwd=target,
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
                    if result.returncode: raise ValueError('New server release failed configuration validation; files restored')
                result = apply_overlay(target, staged, files, old, backup, protected=protected, adopt=is_self, validate=validate_release)
                self._set(name, repository=cfg['repository'], installed=expected, installed_repository=cfg['repository'], installed_source=cfg['source'], remote=expected, status='current',
                          manifest=files, deployed_at=int(time.time()), error=None, **result)
                return True
        except BaseException as e:
            self._set(name, status='error', error=str(e)); raise
