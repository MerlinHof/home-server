import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from support import still_migration as migration
from support.deployments import DeploymentService, digest

class StillMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.site = self.root / 'websites/still-journal'
        self.web = self.site / 'website'
        self.web.mkdir(parents=True)
        (self.web / 'old.py').write_text('pass')
        self.original = {'type':'python','domain':'journal.merlinhof.de','public':True,
                         'port':8110,'entrypoint':'old.py','environment':{
                             'DATA_DIR':'../data-v2','STILL_PUBLIC_DIR':'old','PUBLIC_ORIGIN':'https://journal.merlinhof.de'}}
        (self.site / 'config.json').write_text(json.dumps(self.original))
        for folder in ('data','data-v2'):
            d=self.site/folder; d.mkdir()
            with sqlite3.connect(d/'still.sqlite') as c:
                c.execute('create table users (name text)')
                c.execute('insert into users values (?)',('fixture',))
        self.service=DeploymentService(self.root)

    def fake_fetch(self,cfg,sha,work,dest):
        dest.mkdir()
        files={}
        for p in ('server.py','public/index.html','public/app.js','maintenance.py'):
            f=dest/p; f.parent.mkdir(parents=True,exist_ok=True)
            f.write_text('');files[p]=digest(f)
        return files

    def convert(self):
        with patch.object(migration,'remote_head',return_value='a'*40), patch.object(migration,'fetch_snapshot',side_effect=self.fake_fetch):
            return migration.convert(self.root,self.service)

    def test_conversion_preserves_database_and_config(self):
        self.assertTrue(self.convert())
        cfg=json.loads((self.site/'config.json').read_text())
        self.assertEqual(cfg['port'],8110)
        self.assertEqual(cfg['environment']['DATA_DIR'],'../data-v2')
        self.assertTrue(cfg['github']['auto_update'])
        self.assertEqual(cfg['entrypoint'],'server.py')
        self.assertEqual(cfg['environment']['STILL_PUBLIC_DIR'],'public')
        archive=self.service.state_dir / self.service.status(migration.NAME)['conversion_archive']
        self.assertTrue((archive/'website/old.py').is_file())
        self.assertFalse((self.web/'old.py').exists())
        for folder in ('data','data-v2'):
            for db in (self.site/folder/'still.sqlite',archive/(folder+'.sqlite')):
                with sqlite3.connect(db) as c:
                    self.assertEqual(c.execute('select * from users').fetchall(),[('fixture',)])

    def test_protected_paths_abort_without_moving_code(self):
        (self.web/'.env').write_text('private')
        with self.assertRaisesRegex(ValueError,'protected'):
            self.convert()
        self.assertTrue((self.web/'old.py').is_file())
        self.assertNotIn('github',json.loads((self.site/'config.json').read_text()))

    def test_interrupted_conversion_restores_code(self):
        archive=self.service.state_dir/'still-migration-test'
        archive.mkdir()
        (archive/'config.json').write_text(json.dumps(self.original))
        self.web.rename(archive/'website')
        self.web.mkdir()
        (self.web/'new.py').write_text('pass')
        self.service._set(migration.NAME,status='deploying',conversion=True,conversion_archive=archive.name)
        migration.recover(self.root,self.service)
        self.assertTrue((self.web/'old.py').is_file())
        self.assertFalse((self.web/'new.py').exists())
        self.assertEqual(self.service.status(migration.NAME)['status'],'error')
