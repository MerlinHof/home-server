import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from test_dashboard_security import module


class WebsiteFaviconTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        sites = Path(directory.name)
        site_patch = patch.object(module, "SITES_ROOT", sites)
        site_patch.start()
        self.addCleanup(site_patch.stop)
        self.root = sites / "test" / "website"
        self.root.mkdir(parents=True)
        self.config = self.root.parent / "config.json"

    def test_prefers_declared_icon_under_document_root(self):
        self.config.write_text('{"type":"static","root":"public"}')
        public = self.root / "public"
        public.mkdir()
        (public / "index.html").write_text('<link rel="icon" href="/brand.png?v=2">')
        (public / "brand.png").write_bytes(b"brand")
        (public / "favicon.ico").write_bytes(b"fallback")
        self.assertEqual(module.website_favicon("test"), ("image/png", b"brand"))

    def test_custom_path_and_standard_python_static_fallback(self):
        self.config.write_text('{"type":"python","favicon":"mark.svg"}')
        (self.root / "mark.svg").write_bytes(b"<svg/>")
        self.assertEqual(module.website_favicon("test"), ("image/svg+xml", b"<svg/>"))
        (self.root / "mark.svg").unlink()
        (self.root / "static").mkdir()
        (self.root / "static/favicon.png").write_bytes(b"fallback")
        self.assertEqual(module.website_favicon("test"), ("image/png", b"fallback"))

    def test_no_remote_traversal_symlinks_or_oversized_content(self):
        self.config.write_text('{"type":"proxy","favicon":"../private.svg"}')
        secret = self.root.parent / "private.svg"
        secret.write_bytes(b"not an icon")
        (self.root / "index.html").write_text('<link rel="icon" href="https://example.test/secret.svg">')
        os.symlink(secret, self.root / "favicon.svg")
        (self.root / "favicon.ico").write_bytes(b"x" * (module.FAVICON_LIMIT + 1))
        self.assertIsNone(module.website_favicon("test"))


    def test_icon_endpoint_requires_authenticated_session(self):
        handler = object.__new__(module.Handler)
        handler.path = "/api/site-favicon?site=test"
        handler.command = "GET"
        handler.client_address = ("127.0.0.1", 12345)
        handler.headers = {}
        handler.json_response = MagicMock()
        handler.do_GET()
        self.assertEqual(handler.json_response.call_args.args[0], 401)

    def test_icon_endpoint_sandboxes_svg_and_returns_no_content_when_missing(self):
        handler = object.__new__(module.Handler)
        handler.path = "/api/site-favicon?site=test"
        handler.client_address = ("127.0.0.1", 12345)
        handler.require_session = MagicMock(return_value={"csrf": "test"})
        for attr in ("send_response", "send_header", "end_headers", "wfile"):
            setattr(handler, attr, MagicMock())
        handler.do_GET()
        handler.send_response.assert_called_once_with(204)
        (self.root / "favicon.svg").write_bytes(b"<svg/>")
        handler.send_response.reset_mock()
        handler.do_GET()
        handler.send_response.assert_called_once_with(200)
        handler.send_header.assert_any_call("Content-Type", "image/svg+xml")
        handler.send_header.assert_any_call(
            "Content-Security-Policy", "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"
        )
        handler.wfile.write.assert_called_once_with(b"<svg/>")
