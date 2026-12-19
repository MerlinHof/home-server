import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, MagicMock

ROOT=Path(__file__).resolve().parents[1]
# Import dashboard without starting a socket; all request methods are tested in memory.
spec=importlib.util.spec_from_file_location('dashboard',ROOT/'websites/server_dashboard/website/server.py')
module=importlib.util.module_from_spec(spec)
with patch.dict(os.environ, {'SERVER_PORT':'8099'}): spec.loader.exec_module(module)


class DashboardSecurityTests(unittest.TestCase):
    def request(self, headers=None, remote='127.0.0.1'):
        h=object.__new__(module.Handler); h.headers=headers or {};h.client_address=(remote, 12345);h.command='POST';h.json_response=MagicMock();return h

    def setUp(self):
        module.SESSIONS.clear();module.SESSIONS['test']={'expires':time.time()+10,'csrf':'csrf','secure':False}

    def test_missing_session_denied(self):
        h=self.request();self.assertIsNone(h.require_session());self.assertEqual(h.json_response.call_args.args[0],401)

    def test_csrf_required_for_mutation(self):
        h=self.request({'Cookie':'observatory_session=test'});self.assertIsNone(h.require_session());self.assertEqual(h.json_response.call_args.args[0],403)

    def test_authenticated_session_no_password(self):
        h=self.request({'Cookie':'observatory_session=test','X-CSRF-Token':'csrf','Host':'localhost:8099','Origin':'http://localhost:8099'});self.assertIsNotNone(h.require_session())

    def test_cross_origin_denied(self):
        h=self.request({'Cookie':'observatory_session=test','X-CSRF-Token':'csrf','Host':'localhost:8099','Origin':'https://evil.example'});self.assertIsNone(h.require_session())

    def test_plain_lan_rejected(self):
        h=self.request({'Cookie':'observatory_session=test','X-CSRF-Token':'csrf'},'192.168.1.5');self.assertFalse(h.trusted_transport);self.assertIsNone(h.require_session())

    def test_forwarded_https_allowed_from_proxy_only(self):
        h=self.request({'X-Forwarded-Proto':'https','X-Forwarded-For':'203.0.113.1'});self.assertTrue(h.trusted_transport)
        attacker=self.request({'X-Forwarded-Proto':'https'},'192.168.1.5');self.assertFalse(attacker.trusted_transport)

    def test_expired_session_denied(self):
        module.SESSIONS['test']['expires']=time.time()-1
        h=self.request({'Cookie':'observatory_session=test','X-CSRF-Token':'csrf'});self.assertIsNone(h.require_session());self.assertNotIn('test',module.SESSIONS)

    def test_port_avoids_configured_and_busy_ports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'existing').mkdir();(root/'existing/config.json').write_text('{"port":8099}')
            fake=MagicMock(); fake.__enter__.return_value=fake
            def bind(addr):
                if addr[1]==8100: raise OSError('in use')
            fake.bind.side_effect=bind
            with patch.object(module,'SITES_ROOT',root),patch.object(module,'load_server_config',return_value={'python':{'port_min':8099,'port_max':8102}}),patch.object(module.socket,'socket',return_value=fake):
                self.assertEqual(module.next_free_port(),8101)

if __name__=='__main__':unittest.main()
