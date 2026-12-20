import io
import os
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from support.deployments import (apply_overlay, digest, extract_archive, github_config, is_protected,
                                 relative_path, self_allowed, restore, DeploymentService, remote_head, server_update_config, fetch_snapshot)


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.target = self.base / 'live'; self.target.mkdir()
        self.stage = self.base / 'stage'; self.stage.mkdir()
        self.backup = self.base / 'backup'

    def test_site_polling_default_and_override_do_not_affect_server(self):
        sites = self.base / 'websites'
        def site(name, **options):
            git = {'repository': 'owner/project', **options}
            self.write(sites / name, 'config.json', json.dumps({'type': 'static', 'github': git}))
        site('inherit')
        site('override', interval_seconds=300)
        deployments = DeploymentService(self.base)
        self.assertEqual(deployments.targets()['site-inherit'][0]['interval_seconds'], 300)
        self.write(self.base, 'config.json', json.dumps({'site_updates': {'interval_seconds': 600}}))
        targets = deployments.targets()
        self.assertEqual(targets['site-inherit'][0]['interval_seconds'], 600)
        self.assertEqual(targets['site-override'][0]['interval_seconds'], 300)
        self.assertEqual(targets['server'][0]['interval_seconds'], 900)

    def write(self, root, name, content):
        p = root / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(content); return digest(p)

    def test_existing_untracked_and_protected_data(self):
        old = self.write(self.target, 'index.html', 'old')
        self.write(self.target, 'data/users.json', 'precious')
        self.write(self.target, 'untracked.txt', 'local')
        self.write(self.target, 'keep.json', 'custom')
        new = self.write(self.stage, 'index.html', 'new')
        protected = self.write(self.stage, 'keep.json', 'replace')
        apply_overlay(self.target, self.stage, {'index.html': new, 'keep.json': protected}, {'index.html': old}, self.backup,
                      protected=lambda p: is_protected(p, ['keep.json']))
        self.assertEqual((self.target / 'index.html').read_text(), 'new')
        self.assertEqual((self.target / 'data/users.json').read_text(), 'precious')
        self.assertEqual((self.target / 'keep.json').read_text(), 'custom')
        self.assertEqual((self.target / 'untracked.txt').read_text(), 'local')
        restore(self.target, self.backup)
        self.assertEqual((self.target / 'index.html').read_text(), 'old')

    def test_local_collision_preflight_no_partial_write(self):
        old = self.write(self.target, 'a', 'old'); self.write(self.target, 'z', 'local')
        new = self.write(self.stage, 'a', 'new'); other = self.write(self.stage, 'z', 'remote')
        with self.assertRaisesRegex(ValueError, 'Local file'):
            apply_overlay(self.target, self.stage, {'a': new, 'z': other}, {'a': old}, self.backup)
        self.assertEqual((self.target / 'a').read_text(), 'old'); self.assertFalse(self.backup.exists())

    def test_remove_owned_only(self):
        old = self.write(self.target, 'old', 'old'); self.write(self.target, 'local', 'local')
        new = self.write(self.stage, 'new', 'new')
        apply_overlay(self.target, self.stage, {'new': new}, {'old': old}, self.backup)
        self.assertFalse((self.target / 'old').exists()); self.assertTrue((self.target / 'local').exists())

    def test_rollback_on_validation_failure(self):
        old = self.write(self.target, 'a', 'old'); new = self.write(self.stage, 'a', 'new'); b = self.write(self.stage, 'b', 'new')
        def fail(): raise ValueError('bad release')
        with self.assertRaises(ValueError):
            apply_overlay(self.target, self.stage, {'a': new, 'b': b}, {'a': old}, self.backup, validate=fail)
        self.assertEqual((self.target / 'a').read_text(), 'old'); self.assertFalse((self.target / 'b').exists())
        self.assertEqual(json.loads((self.backup / 'journal.json').read_text())['status'],'rolled_back')

    def test_symlink_collision(self):
        (self.target / 'link').symlink_to(self.base)
        new = self.write(self.stage, 'link/x', 'new')
        with self.assertRaisesRegex(ValueError, 'Symbolic'):
            apply_overlay(self.target, self.stage, {'link/x': new}, {}, self.backup)
        self.assertFalse((self.base / 'x').exists())

    def test_archive_rejects_traversal_and_symlink(self):
        for name, symlink in [('../outside', False), ('link', True)]:
            tarpath = self.base / 'archive.tar'
            with tarfile.open(tarpath, 'w') as archive:
                info = tarfile.TarInfo(name)
                if symlink: info.type = tarfile.SYMTYPE; info.linkname = '/etc/passwd'; archive.addfile(info)
                else: info.size=1; archive.addfile(info, io.BytesIO(b'x'))
            with self.assertRaises(ValueError): extract_archive(tarpath, self.stage)

    def test_archive_subfolder_and_preservation(self):
        tarpath = self.base / 'archive.tar'
        with tarfile.open(tarpath, 'w') as archive:
            for name in ['site/index.html','site/data/info.json','README.md']:
                info=tarfile.TarInfo(name); info.size=1; archive.addfile(info, io.BytesIO(b'x'))
        files = extract_archive(tarpath, self.stage, source='site', allowed=lambda p: not is_protected(p))
        self.assertEqual(list(files), ['index.html'])

    def test_config_and_self_scope(self):
        for bad in ['https://evil.example/x', 'a/../b', 'a/.', '-a/b']:
            with self.assertRaises(ValueError): github_config({'repository':bad})
        with self.assertRaises(ValueError): github_config({'repository':'a/b','preserve':['../secret']})
        self.assertTrue(self_allowed('websites/server_dashboard/website/app.js'))
        for path in ['config.json','websites/server_dashboard/config.json','websites/another/website/app.js','.server_runtime/state.json','support/.env']:
            self.assertFalse(self_allowed(path))

    def test_self_updates_opt_in_and_fixed_repo(self):
        manual = server_update_config({})
        self.assertFalse(manual['auto_update']); self.assertEqual(manual['repository'], 'MerlinHof/home-server'); self.assertEqual(manual['transport'], 'https')
        automatic = server_update_config({'auto_update': True, 'transport':'https'})
        self.assertTrue(automatic['auto_update']); self.assertEqual(automatic['identity'], '')
        with self.assertRaises(ValueError): server_update_config({'repository':'other/repo'})

    def test_real_git_snapshot_and_two_revisions(self):
        repo = self.base / 'repository'
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.DEVNULL).decode().strip()
        git('init', '-b', 'main')
        git('config', 'user.name', 'Test')
        git('config', 'user.email', 'test@example.invalid')
        self.write(repo, 'index.html', 'first')
        self.write(repo, 'data/users.json', 'ignored even when tracked')
        git('add', '.'); git('commit', '-m', 'first')
        cfg = github_config({'repository': 'owner/project', 'preserve': ['custom.json']})
        env = dict(os.environ, GIT_ALLOW_PROTOCOL='file')
        with patch('support.deployments.git_options', return_value=(str(repo), env)):
            first = remote_head(cfg)
            work = self.base / 'fetch1'; work.mkdir()
            files = fetch_snapshot(cfg, first, work, self.stage)
            self.assertEqual(list(files), ['index.html'])
            apply_overlay(self.target, self.stage, files, {}, self.backup)
            self.write(self.target, 'data/users.json', 'real users')
            self.write(repo, 'index.html', 'second')
            git('add', '.'); git('commit', '-m', 'second')
            second = remote_head(cfg)
            self.assertNotEqual(first, second)
            work2 = self.base / 'fetch2'; work2.mkdir()
            stage2 = self.base / 'stage2'
            updated = fetch_snapshot(cfg, second, work2, stage2)
            apply_overlay(self.target, stage2, updated, files, self.base / 'backup2')
            self.assertEqual((self.target / 'index.html').read_text(), 'second')
            self.assertEqual((self.target / 'data/users.json').read_text(), 'real users')
    
    def test_partial_clone_downloads_only_required_blobs(self):
        repo = self.base / 'partial-repo'
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.DEVNULL).decode().strip()
        git('init', '-b', 'main')
        git('config', 'user.name', 'Test')
        git('config', 'user.email', 'test@example.invalid')
        git('config', 'uploadpack.allowFilter', 'true')
        git('config', 'uploadpack.allowAnySHA1InWant', 'true')
        large = os.urandom(2 * 1024 * 1024)
        (repo / 'photos').mkdir(); (repo / 'photos' / 'large.bin').write_bytes(large)
        (repo / 'same.bin').write_bytes(large)
        (self.target / 'same.bin').write_bytes(large)
        self.write(repo, 'index.html', 'new')
        git('add', '.'); git('commit', '-m', 'first')
        cfg = github_config({'repository': 'owner/project', 'preserve': ['photos']})
        env = dict(os.environ, GIT_ALLOW_PROTOCOL='file')
        work = self.base / 'partial-fetch'; work.mkdir()
        with patch('support.deployments.git_options', return_value=(repo.as_uri(), env)):
            first = remote_head(cfg)
            files = fetch_snapshot(cfg, first, work, self.stage, local_root=self.target)
        self.assertEqual(set(files), {'same.bin', 'index.html'})
        self.assertEqual((self.stage / 'same.bin').read_bytes(), large)
        self.assertEqual((self.stage / 'index.html').read_text(), 'new')
        pack_bytes = sum(p.stat().st_size for p in (work / 'clone/.git/objects/pack').glob('*.pack'))
        self.assertLess(pack_bytes, 100_000, 'Protected and unchanged blobs must not be downloaded')
        self.assertFalse((self.stage / 'photos').exists())

    def test_remote_revision(self):
        cfg=github_config({'repository':'owner/project'})
        sha='a'*40
        with patch('support.deployments.run_git', return_value=f'{sha}\trefs/heads/main\n'.encode()):
            self.assertEqual(remote_head(cfg), sha)
        with patch('support.deployments.run_git', return_value=b'wrong'): 
            with self.assertRaises(ValueError): remote_head(cfg)

if __name__ == '__main__': unittest.main()
