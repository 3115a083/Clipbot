import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import bot
import retriever

URL = "https://video.example.org/one"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body):
        self.send_response(self.server.code)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

    def do_POST(self):
        self.server.payload = json.loads(
            self.rfile.read(int(self.headers["Content-Length"]))
        )
        self.server.auth = self.headers.get("Authorization")
        self.reply({"ok": True, "queued": 1, "downloads": [{"id": 12}]})

    def do_GET(self):
        if self.path.startswith("/api/downloads?"):
            self.reply(
                {
                    "items": [
                        {"id": 15, "status": "done"},
                        {"id": 12, "status": self.server.states.pop(0)},
                    ],
                    "pages": 1,
                }
            )
        elif self.path == "/api/downloads/12/file":
            self.reply(b"media")
        else:
            self.send_error(404)


class ClientTest(unittest.TestCase):
    def setUp(self):
        server = self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.states = ["queued", "running", "done"]
        server.code = 200
        server.poll_interval = 0.01
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        env = patch.dict(
            os.environ,
            DOWNLOAD_BACKEND="retriever",
            RETRIEVER_URL=f"http://127.0.0.1:{server.server_port}",
            RETRIEVER_API_KEY="fixture",
            RETRIEVER_FALLBACK="true",
            HTTP_PROXY="http://invalid:1",
        )
        for mock in (
            env,
            patch("bot.status"),
            patch("retriever.validate_target"),
            patch("retriever.time.sleep"),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def test_exact_job(self):
        self.assertEqual(bot.source(self.folder, URL, "i").read_bytes(), b"media")
        self.assertEqual(self.server.payload["url"], URL)
        self.assertEqual(self.server.auth, "Bearer fixture")
        self.assertFalse(self.server.states)

    def test_fallback(self):
        self.server.code = 503
        with patch("bot.local_download") as local:
            bot.source(self.folder, URL, "i")
            local.assert_called_once_with(self.folder, URL)

    def test_no_fallback(self):
        self.server.code = 503
        os.environ["RETRIEVER_FALLBACK"] = "false"
        with self.assertRaises(retriever.Unavailable):
            bot.source(self.folder, URL, "i")

    def test_denied(self):
        self.server.code = 403
        with self.assertRaises(PermissionError):
            bot.source(self.folder, URL, "i")

    def test_cancel(self):
        self.server.states = ["canceled"]
        with self.assertRaises(ValueError):
            bot.source(self.folder, URL, "i")

    def test_limits(self):
        with patch("retriever.LIMIT", 2), patch("bot.local_download") as local:
            bot.source(self.folder, URL, "i")
            local.assert_called_once()
            self.assertFalse((self.folder / "retriever.mp4").exists())
