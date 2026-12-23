import json
import queue
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bot


class Test(unittest.TestCase):
    def setUp(self):
        bot.users = {1, 2}
        bot.pending.clear()
        bot.jobs = queue.Queue(6)
        self.api = patch("bot.api").start()
        self.addCleanup(patch.stopall)

    def test_links(self):
        for s in (
            "https://www.instagram.com/reel/ABC_123/",
            "https://vm.tiktok.com/ABC/",
            "https://www.tiktok.com/@person/video/123",
        ):
            self.assertEqual(
                bot.link("Text " + s + "?tracking=test"), s + "?tracking=test"
            )
        for s in (
            "https://example.org:9000/reel/123",
            "https://vm.tiktok.com@localhost/ABC",
            "https://127.0.0.1/",
        ):
            self.assertIsNone(bot.link(s))

    def query(self, uid, chat="private"):
        bot.handle(
            {
                "inline_query": {
                    "id": "q",
                    "from": {"id": uid},
                    "query": "https://vt.tiktok.com/test/",
                    "chat_type": chat,
                }
            }
        )
        return self.api.call_args.kwargs["results"]

    def test_access(self):
        self.assertFalse(self.query(3))
        self.assertFalse(self.query(1, "group"))
        bot.users.clear()
        self.assertFalse(self.query(1))

    def test_start(self):
        key = self.query(2)[0]["id"]
        self.assertTrue(bot.jobs.empty())
        event = {"from": {"id": 1}, "inline_message_id": "i", "id": "c", "data": key}
        bot.handle({"callback_query": event})
        self.assertTrue(bot.jobs.empty())
        event["from"]["id"] = 2
        bot.handle({"chosen_inline_result": dict(event, result_id=key)})
        bot.handle({"callback_query": event})
        self.assertEqual(bot.jobs.qsize(), 1)
        self.assertEqual(bot.jobs.get()[0], 2)

    def test_fallback(self):
        key = self.query(1)[0]["id"]
        bot.handle(
            {
                "callback_query": {
                    "from": {"id": 1},
                    "inline_message_id": "i",
                    "id": "c",
                    "data": key,
                }
            }
        )
        self.assertEqual(bot.jobs.qsize(), 1)

    def test_cleanup(self):
        self.api.side_effect = [
            {"message_id": 4, "video": {"file_id": "f"}},
            RuntimeError(),
            True,
        ]
        with self.assertRaises(RuntimeError):
            bot.deliver(1, "i", Path(__file__), 1)
        self.api.assert_called_with("deleteMessage", chat_id=1, message_id=4)

    def test_video(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "source", Path(d) / "clip.mp4"
            bot.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=blue:s=360x640:d=1",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=duration=1",
                    "-f",
                    "mp4",
                    str(src),
                ],
                20,
            )
            self.assertEqual(bot.convert(src, out), 1)
            streams = json.loads(
                bot.run(
                    [
                        "ffprobe",
                        "-v",
                        "error",
                        "-show_streams",
                        "-of",
                        "json",
                        str(out),
                    ],
                    10,
                )
            )["streams"]
            self.assertEqual([x["codec_name"] for x in streams], ["h264", "aac"])

    def test_generic(self):
        for url in (
            "https://youtu.be/ABC?t=10",
            "https://vimeo.com/123",
            "https://cdn.example.org/a.mp4?sig=12&x=3",
            "http://example.org/a",
        ):
            self.assertEqual(bot.link(url), url)

    def test_gateway(self):
        import gateway

        for ip in (
            "127.0.0.1",
            "10.1.1.1",
            "192.168.10.11",
            "172.17.0.1",
            "169.254.169.254",
            "100.64.0.2",
            "224.0.0.1",
        ):
            with (
                patch(
                    "gateway.socket.getaddrinfo",
                    return_value=[(2, 1, 6, "", (ip, 443))],
                ),
                self.assertRaises(ValueError),
            ):
                gateway.dial("example.org", 443)
