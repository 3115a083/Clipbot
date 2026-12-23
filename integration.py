"""Local end-to-end media test, without real accounts or external network."""

import os
import site
import socket
import tempfile
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import bot
import gateway

os.environ["PYTHONPATH"] = site.getusersitepackages()


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


with tempfile.TemporaryDirectory() as d:
    video = Path(d) / "video.mp4"
    bot.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=360x640:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=2",
            "-c:v",
            "libx264",
            str(video),
        ],
        15,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=d))
    proxy = gateway.Server(("127.0.0.1", 0), gateway.Gateway)
    for service in (server, proxy):
        threading.Thread(target=service.serve_forever, daemon=True).start()

    import requests

    with requests.Session() as session:
        session.trust_env = False
        assert (
            session.head(
                f"http://127.0.0.1:{proxy.server_port}/check-public",
                headers={"X-Target-Host": "127.0.0.1"},
                timeout=3,
            ).status_code
            == 403
        )
        assert (
            session.head(
                f"http://127.0.0.1:{proxy.server_port}/check-public",
                headers={"X-Target-Host": "1.1.1.1"},
                timeout=3,
            ).status_code
            == 204
        )

    def dial(host, port):
        assert host == "media.example.org" and port == 80
        return socket.create_connection(server.server_address)

    original = bot.run

    def run(args, timeout):
        args = [
            a.replace("gateway:8888", "127.0.0.1:" + str(proxy.server_port))
            for a in args
        ]
        return original(args, timeout)

    calls = []

    def api(method, **data):
        calls.append(method)
        if method == "sendVideo":
            assert len(data["files"]["video"][1].read()) > 1000
            return {"message_id": 17, "video": {"file_id": "cached"}}
        if method == "editMessageMedia":
            assert data["media"]["media"] == "cached"

    with patch("gateway.dial", dial), patch("bot.run", run), patch("bot.api", api):
        bot.process(1, "id", "http://media.example.org/video.mp4")
    assert calls[-3:] == ["sendVideo", "editMessageMedia", "deleteMessage"]
    print(calls)
