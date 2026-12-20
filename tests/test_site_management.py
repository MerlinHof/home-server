import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import server_manager as manager
from support.deployments import DeploymentService, fetch_snapshot, github_config
from support.site_config import compact_site
from support.site_icons import discover, public_ip
from support.site_lock import LockHandler, LockServer, normalize_password, safe_next
from test_dashboard_security import module as dashboard


class SiteManagementTests(unittest.TestCase):
    def test_compact_is_idempotent_and_preserves_meaningful_false_values(self):
        raw = {"type": "static", "domain": "example.com", "public": True, "port": 8100,
               "environment": {"OTHER": "x"}, "aliases": [], "root": ".", "note": "",
               "security": {"hsts": False}, "ddns": {"enabled": False},
               "github": {"repository": "a/b", "source": "apps/web", "identity": "",
                          "auto_update": True, "preserve": ["data"]}}
        expected = {"type": "static", "domain": "example.com", "public": True,
                    "security": {"hsts": False},
                    "github": {"repository": "a/b", "source": "apps/web", "auto_update": True, "preserve": ["data"]}}
        self.assertEqual(compact_site(raw), expected)
        self.assertEqual(compact_site(expected), expected)

    def test_compaction_does_not_remove_explicit_polling_override(self):
        site = {"type": "static", "github": {"repository": "a/b", "interval_seconds": 300}}
        self.assertEqual(compact_site(site)["github"]["interval_seconds"], 300)

    def test_scan_compacts_valid_config_only(self):
        with tempfile.TemporaryDirectory() as temp:
            sites = Path(temp)
            site = sites / "static"
            (site / "website").mkdir(parents=True)
            config = site / "config.json"
            config.write_text('{"type":"static","domain":"example.com","aliases":[],"port":8100}')
            with patch.object(manager, "SITES_DIR", sites):
                self.assertIn("static", manager.load_sites())
                self.assertIn("aliases", config.read_text())
                self.assertIn("static", manager.load_sites(compact=True))
                self.assertNotIn("aliases", config.read_text())
                self.assertNotIn("port", config.read_text())
                self.assertEqual(config.stat().st_mode & 0o777, 0o600)
                invalid = '{"type":"static","domain":"example.com","root":"missing","aliases":[]}'
                config.write_text(invalid)
                with self.assertLogs("server-manager", level="ERROR"):
                    self.assertNotIn("static", manager.load_sites(compact=True))
                self.assertEqual(config.read_text(), invalid)

    def test_short_password_is_accepted_but_empty_is_not(self):
        self.assertIn("password_hash", normalize_password({"enabled": True, "password": "x"}))
        with self.assertRaises(ValueError):
            normalize_password({"enabled": True, "password": ""})

    def test_hash_replaces_plaintext_and_requires_https_routing(self):
        raw = {"type": "static", "password": {"enabled": True, "password": "a test password", "remember": True}}
        saved = compact_site(raw)
        self.assertNotIn("a test password", str(saved))
        self.assertTrue(saved["password"]["remember"])
        self.assertEqual(normalize_password(saved["password"]), saved["password"])
        self.assertNotEqual(compact_site(raw), saved)
        with self.assertRaises(ValueError):
            manager.validate_lock_scope(saved)

    def test_login_form_retains_same_origin_post_header(self):
        handler = object.__new__(LockHandler)
        handler.command = "GET"
        for name in ("send_response", "send_header", "end_headers", "wfile"):
            setattr(handler, name, MagicMock())
        handler.page("example.com", "/")
        handler.send_header.assert_any_call("Referrer-Policy", "same-origin")
        self.assertIn(b'method="post"', handler.wfile.write.call_args.args[0])

    def test_gateway_accepts_forwarded_queries_without_bypassing_auth(self):
        handler = object.__new__(LockHandler)
        handler.path = "/.observatory-lock/verify?action=years"
        handler.context = MagicMock(return_value=("demo", "example.com", {}))
        handler.headers = {}
        handler.reply = MagicMock()
        handler.session_token = MagicMock(return_value=None)
        handler.context.return_value[2]["remember"] = True
        handler.do_GET()
        handler.reply.assert_called_once_with(401)
        handler.reply.reset_mock()
        handler.session_token.return_value = "valid-token"
        handler.do_GET()
        handler.reply.assert_called_once_with(204)

    def test_session_grant_admits_one_document_but_allows_assets(self):
        import time
        with LockServer(("127.0.0.1", 0)) as gateway:
            self.assertTrue(gateway.issue_page_grant("token", "/page?q=1", time.time() + 120))
            for path, navigation, method in (("/page", True, "GET"), ("/asset", False, "GET"), ("/page?q=1", True, "POST")):
                self.assertFalse(gateway.use_page_grant("token", path, navigation, method))
            self.assertTrue(gateway.use_page_grant("token", "/page?q=1", True, "GET"))
            self.assertFalse(gateway.use_page_grant("token", "/page?q=1", True, "GET"))
            self.assertTrue(gateway.use_page_grant("token", "/asset.js", False, "GET"))
            self.assertTrue(gateway.use_page_grant("token", "/api", False, "POST"))

    def test_browser_fetch_accepting_html_is_not_a_page_reload(self):
        handler = object.__new__(LockHandler)
        handler.headers = {"Sec-Fetch-Mode": "cors", "Accept": "text/html"}
        self.assertFalse(handler.is_navigation("GET"))
        handler.headers["Sec-Fetch-Mode"] = "navigate"
        self.assertTrue(handler.is_navigation("GET"))

    def test_redirect_is_local(self):
        for value in ("//other.test", "/\\other.test", "/.observatory-lock/login", "/x\ny"):
            self.assertEqual(safe_next(value), "/")
        self.assertEqual(safe_next("/journal?q=1"), "/journal?q=1")

    def test_source_change_with_same_commit_is_available(self):
        sha = "a" * 40
        with tempfile.TemporaryDirectory() as temp:
            deploy = DeploymentService(Path(temp))
            cfg = github_config({"repository": "o/r", "source": "dist"})
            deploy._set("site-test", installed=sha, installed_repository="o/r")
            with patch("support.deployments.remote_head", return_value=sha):
                self.assertEqual(deploy.check("site-test", cfg)["status"], "available")
            deploy._set("site-test", installed_source="dist")
            with patch("support.deployments.remote_head", return_value=sha):
                self.assertEqual(deploy.check("site-test", cfg)["status"], "current")

    def test_fetch_only_selected_subtree(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = root / "repo"
            repo.mkdir()
            def git(*args):
                return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.DEVNULL).decode().strip()
            git("init", "-b", "main")
            git("config", "uploadpack.allowFilter", "true")
            git("config", "uploadpack.allowAnySHA1InWant", "true")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            (repo / "apps/web").mkdir(parents=True)
            (repo / "apps/web/index.html").write_text("only this")
            (repo / "other.bin").write_bytes(os.urandom(2**20))
            (repo / "other-link").symlink_to("other.bin")
            git("add", ".")
            git("commit", "-m", "test")
            work = root / "work"
            work.mkdir()
            stage = root / "stage"
            cfg = github_config({"repository": "o/r", "source": "apps/web"})
            with patch("support.deployments.git_options", return_value=(repo.as_uri(), dict(os.environ, GIT_ALLOW_PROTOCOL="file"))):
                files = fetch_snapshot(cfg, git("rev-parse", "HEAD"), work, stage)
            self.assertEqual(set(files), {"index.html"})
            self.assertEqual((stage / "index.html").read_text(), "only this")
            self.assertLess(sum(p.stat().st_size for p in (work / "clone/.git/objects/pack").glob("*.pack")), 100_000)

    def test_favicon_discovery_handles_dynamic_html_and_rejects_nonpublic_dns(self):
        def dns(*args, **kwargs):
            return [(2, 1, 6, "", ("127.0.0.1", 443))]
        with patch("support.site_icons.socket.getaddrinfo", side_effect=dns):
            self.assertIsNone(public_ip("site.example"))
        root = "https://site.example/"
        def fetch(host, ip, url, limit, deadline, accept):
            if url == root: return "text/html", b'<link rel="icon" href="/app/icon.svg">', url
            if url == root + "app/icon.svg": return "image/svg+xml", b"<svg/>", url
        with patch("support.site_icons.public_ip", return_value="1.1.1.1"), patch("support.site_icons.fetch", side_effect=fetch):
            self.assertEqual(discover("site.example", dashboard.IconLinks, dashboard.FAVICON_TYPES.values(), 500), ("image/svg+xml", b"<svg/>"))
