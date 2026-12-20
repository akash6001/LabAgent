"""Offline phone access and read-only scene tests. Run with python -m unittest rua_web.test_phone."""

import io
import json
import unittest
from http.client import HTTPResponse
from http.cookies import SimpleCookie
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch
from urllib.parse import urlsplit

if __package__:
    from . import server
else:
    import server


class PhoneTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.assets = root / "scene-assets"
        self.assets.mkdir()
        (self.assets / "scene.js").write_bytes(b"export function mount() {}")
        self.enterContext(patch.object(server, "SCENE_ASSETS", self.assets))
        self.enterContext(patch.object(server, "DATA", root / "data"))
        self.enterContext(patch.object(server.Pipeline, "start"))
        self.enterContext(patch.object(server, "sdk_bridge"))
        self.http = self.enterContext(patch.object(server, "HTTPConnection"))
        self.connection = self.http.return_value
        self.reply = self.connection.getresponse.return_value.__enter__.return_value
        self.reply.status = 200
        self.app = server.App(
            SimpleNamespace(
                key="dashboard-test-key",
                base_url="https://camera.invalid:8000",
                width=640,
                height=480,
                phone=True,
                https=True,
                cam="browser",
                level_cam=None,
                no_sim=False,
            )
        )
        self.app.feed.post = Mock()
        self.handler = server.make_handler(self.app)
        self.sender = f"rua_sender={self.app.sender_key}"
        self.dashboard = f"rua_key={self.app.key}"

    def request(self, path, *, method="GET", cookie="", body=b"", host="192.0.2.20"):
        """Use the real HTTP parser and response headers without binding a socket."""
        handler = self.handler.__new__(self.handler)
        handler.client_address = (host, 50000)
        request = (
            f"{method} {path} HTTP/1.1\r\nHost: camera.invalid\r\n"
            f"Cookie: {cookie}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        )
        handler.rfile = io.BytesIO(request.encode("ascii") + body)
        handler.wfile = io.BytesIO()
        handler.handle_one_request()
        handler.wfile.seek(0)
        with HTTPResponse(SimpleNamespace(makefile=lambda mode: handler.wfile)) as response:
            response.begin()
            return response.status, response.headers, response.read()

    def test_sender_link_sets_restricted_https_cookie_and_accepts_frames(self):
        self.assertTrue(self.app.live_scene)
        self.assertIsNone(self.app.sim)
        self.assertNotEqual(self.app.sender_key, self.app.key)
        url = urlsplit(self.app.send_url)
        self.assertEqual(url.path, "/send")
        self.assertEqual(url.query, f"key={self.app.sender_key}")
        status, headers, _ = self.request(f"{url.path}?{url.query}")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        cookies = SimpleCookie(headers["Set-Cookie"])
        self.assertEqual(set(cookies), {"rua_sender"})
        sender = cookies["rua_sender"]
        self.assertEqual(sender.value, self.app.sender_key)
        self.assertTrue(sender["secure"] and sender["httponly"])
        self.assertEqual(sender["samesite"], "Strict")
        self.assertEqual(sender["path"], "/")
        for path in ["/send", "/send.js", "/style.css"]:
            self.assertEqual(self.request(path, cookie=self.sender)[0], 200)
        status, _, body = self.request("/api/frame", method="POST", cookie=self.sender, body=b"jpeg")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["streams"], ["main"])
        self.app.feed.post.assert_called_once_with(b"jpeg", "", received=ANY)

    def test_secure_dashboard_cookie_and_embedded_relay_state(self):
        status, headers, body = self.request("/api/state?key=dashboard-test-key")
        self.assertEqual(status, 200)
        cookie = SimpleCookie(headers["Set-Cookie"])["rua_key"]
        self.assertTrue(cookie["httponly"] and cookie["secure"])
        self.assertEqual(cookie["samesite"], "Strict")
        self.assertEqual(json.loads(body)["phone_relay"], "embedded")
        self.assertIsNone(server.BrowserFeed().relay)

    def test_browser_feed_offers_only_decoded_original_jpeg(self):
        relay = self.enterContext(patch.object(server.bridge, "RawRelay")).return_value
        feed = server.BrowserFeed(relay=True)
        with patch.object(server.cv2, "imdecode", side_effect=[None, object()]):
            with self.assertRaises(ValueError):
                feed.post(b"invalid")
            relay.offer.assert_not_called()
            feed.post(b"original", received=42)
            relay.offer.assert_called_once_with(b"original", 42)

    def test_sender_key_and_cookie_cannot_access_the_dashboard_or_controls(self):
        for method, path in [
            ("GET", "/"),
            ("GET", "/api/state"),
            ("GET", "/api/scene"),
            ("GET", "/api/frame"),
            ("GET", "/scene-assets/scene.js"),
            ("GET", "/model/arm/robot.urdf"),
            ("GET", "/snapshot/main.jpg"),
            ("POST", "/send"),
            ("POST", "/api/agent"),
            ("POST", "/api/stop"),
            ("POST", "/api/settings"),
            ("POST", "/api/trial"),
        ]:
            with self.subTest(method=method, path=path):
                for url, cookie in [(path, self.sender), (f"{path}?key={self.app.sender_key}", "")]:
                    status, headers, _ = self.request(url, method=method, cookie=cookie)
                    self.assertEqual(status, 403)
                    self.assertIsNone(headers["Set-Cookie"])
        for cookie in ["", "rua_sender=wrong", f"rua_key={self.app.sender_key}"]:
            self.assertEqual(self.request("/api/frame", method="POST", cookie=cookie)[0], 403)
        self.app.feed.post.assert_not_called()
        self.http.assert_not_called()

    def test_scene_is_display_only_and_forwards_no_credentials(self):
        public = {
            "online": True,
            "mode": "holding",
            "arm": "arm_7",
            "age_ms": 37,
            "jointNames": list("abcde"),
            "measuredJoints": [0.1] * 5,
            "gripperOpening": 0.5,
            "basePose": None,
        }
        self.reply.read.return_value = json.dumps(
            {**public, "token": "private", "can_control": True}
        ).encode()
        status, headers, body = self.request(f"/api/scene?key={self.app.key}", cookie=self.sender)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(body), public)
        self.http.assert_called_once_with("127.0.0.1", 8810, timeout=1)
        self.connection.request.assert_called_once_with("GET", "/api/scene")
        self.connection.close.assert_called_once()
        self.assertEqual(self.request("/api/scene", method="POST", cookie=self.dashboard)[0], 404)
        self.connection.request.assert_called_once()

    def test_scene_rejects_redirects_and_invalid_or_missing_feedback(self):
        for status, body in [(302, b"{}"), (200, b"invalid"), (200, b"[]"), (200, b"x" * 65537)]:
            self.reply.status, self.reply.read.return_value = status, body
            _, _, result = self.request("/api/scene", host="127.0.0.1")
            self.assertEqual(json.loads(result), {"online": False, "mode": "offline"})
        self.connection.request.side_effect = TimeoutError
        self.assertFalse(json.loads(self.request("/api/scene", cookie=self.dashboard)[2])["online"])
        self.assertEqual(self.request("/model/arm/robot.urdf", cookie=self.dashboard)[0], 503)

    def test_only_approved_robot_geometry_is_relayed(self):
        self.reply.read.return_value = b"model data"
        for filename in ["robot.urdf", "base_so101_v2.stl", "soft-gripper-camera/body.stl"]:
            path = f"/model/arm_7/{filename}"
            status, headers, body = self.request(f"{path}?key=ignored", cookie=self.dashboard)
            self.assertEqual((status, body), (200, b"model data"))
            self.assertEqual(
                headers["Content-Type"], "model/stl" if filename.endswith("stl") else "application/xml"
            )
            self.http.assert_called_with("127.0.0.1", 8810, timeout=5)
            self.connection.request.assert_called_with("GET", path)
        self.http.reset_mock()
        for path in [
            "/model/arm_7/../secret.stl",
            "/model/arm_7/sub/robot.urdf",
            "/model/arm_7/robot.js",
            "/model/arm_7/other/body.stl",
            "/model/arm_7/%2e%2e%2Fsecret.stl",
            "/model/../robot.urdf",
        ]:
            self.assertEqual(self.request(path, cookie=self.dashboard)[0], 404, path)
        self.http.assert_not_called()

    def test_scene_assets_require_access_and_stay_inside_bundle(self):
        self.assertEqual(self.request("/scene-assets/scene.js")[0], 403)
        status, headers, _ = self.request("/scene-assets/scene.js", cookie=self.dashboard)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "text/javascript")
        (self.assets.parent / "outside.js").write_bytes(b"unrelated")
        for name in ["../outside.js", "%2e%2e/outside.js", "scene.js.map", "missing.js"]:
            self.assertEqual(self.request(f"/scene-assets/{name}", cookie=self.dashboard)[0], 404)
        self.http.assert_not_called()
