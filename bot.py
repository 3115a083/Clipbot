import json
import os
import queue
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

import retriever

users = set()
pending = {}
jobs = queue.Queue(6)
max_seconds = int(os.getenv("MAX_SECONDS", "600"))
stage = ""
token = ""


def link(value):
    match = re.search(r"https?://[^\s<>]+", value, re.IGNORECASE)
    if not match:
        return
    url = match.group()
    if re.search(r"https?://", value[match.end() :], re.IGNORECASE) or "\\" in url:
        return
    try:
        u = urlsplit(url)
        if not u.hostname or u.username is not None or u.port not in (None, 80, 443):
            return
        import ipaddress

        try:
            ip = ipaddress.ip_address(u.hostname)
        except ValueError:
            if "." not in u.hostname or u.hostname.endswith(
                (".localhost", ".local", ".internal", ".lan")
            ):
                return
        else:
            if not ip.is_global or ip.is_multicast:
                return
        return url
    except ValueError:
        return


def api(method, files=None, **data):
    url = "https://api.telegram.org/bot" + token + "/" + method
    args = {"data": data, "files": files} if files else {"json": data}
    resp = requests.post(url, timeout=(8, 100 if files else 40), **args).json()
    if not resp.get("ok"):
        print(method, resp.get("error_code"))
        if resp.get("error_code") == 429:
            time.sleep(min(60, resp.get("parameters", {}).get("retry_after", 5)))
        raise RuntimeError(method)
    return resp["result"]


def run(args, timeout):
    return subprocess.run(
        args,
        timeout=timeout,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={
            "PYTHONPATH": os.getenv("PYTHONPATH", ""),
            "PATH": os.environ["PATH"],
            "http_proxy": "http://gateway:8888",
            "https_proxy": "http://gateway:8888",
            "HOME": "/tmp",
            "LANG": "C.UTF-8",
        },
    ).stdout


def convert(src, out):
    meta = json.loads(
        run(
            [
                "ffprobe",
                "-protocol_whitelist",
                "file",
                "-v",
                "error",
                "-show_format",
                "-show_streams",
                "-of",
                "json",
                str(src),
            ],
            15,
        )
    )
    d = float(meta["format"]["duration"])
    if not 0 < d <= max_seconds or not any(
        s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
        for s in meta["streams"]
    ):
        raise ValueError()
    rate = max(120, min(3600, int(46000 * 8 / d) - 112))
    run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-threads",
            "2",
            "-i",
            str(src),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-vf",
            "scale=w='min(1080,iw)':h='min(1920,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "veryfast",
            "-crf",
            "22",
            "-maxrate",
            f"{rate}k",
            "-bufsize",
            f"{rate * 2}k",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ac",
            "2",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            str(out),
        ],
        480,
    )
    if out.stat().st_size > 49000000:
        raise ValueError()
    return int(d + 0.5)


def status(mid, message):
    api(
        "editMessageText",
        inline_message_id=mid,
        text=message,
        reply_markup={"inline_keyboard": []},
    )


def deliver(uid, mid, out, duration):
    target = stage or uid
    with out.open("rb") as f:
        post = api(
            "sendVideo",
            files={"video": ("clip.mp4", f, "video/mp4")},
            chat_id=target,
            disable_notification="true",
            supports_streaming="true",
            duration=duration,
        )
    try:
        api(
            "editMessageMedia",
            inline_message_id=mid,
            media={
                "type": "video",
                "media": post["video"]["file_id"],
                "supports_streaming": True,
            },
            reply_markup={"inline_keyboard": []},
        )
    finally:
        try:
            api("deleteMessage", chat_id=target, message_id=post["message_id"])
        except (RuntimeError, requests.RequestException, KeyError, ValueError):
            print("Temporärer Telegram-Post konnte nicht gelöscht werden.")


def source(folder, url, mid):
    settings = retriever.config()
    if settings:
        target = Path(folder) / "retriever.mp4"
        try:
            retriever.validate_target(url)
            return retriever.download(
                settings, url, target, lambda message: status(mid, message)
            )
        except (
            retriever.Unavailable,
            requests.RequestException,
            socket.gaierror,
        ) as exc:
            target.unlink(missing_ok=True)
            print("Retriever-Fehler", type(exc).__name__)
            if not settings[2]:
                raise
            status(mid, "Retriever nicht verfügbar. Lokaler Download …")
    return local_download(folder, url)


def local_download(folder, url):
    run(
        [
            "yt-dlp",
            "--ignore-config",
            "--proxy",
            "http://gateway:8888",
            "--no-cache-dir",
            "--no-playlist",
            "--playlist-items",
            "1",
            "--max-filesize",
            "350M",
            "--socket-timeout",
            "12",
            "--retries",
            "1",
            "--no-progress",
            "--match-filter",
            f"!is_live & duration <=? {max_seconds}",
            "-f",
            "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
            "--print",
            "after_move:filepath",
            "--no-simulate",
            "--merge-output-format",
            "mkv",
            "-o",
            str(Path(folder) / "source.%(ext)s"),
            "--",
            url,
        ],
        240,
    )
    candidates = [p for p in Path(folder).glob("source.*") if p.name.count(".") == 1]
    if len(candidates) != 1:
        raise ValueError()
    src = candidates[0]
    if not src.is_file():
        raise ValueError()
    return src


def process(uid, mid, url):
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "clip.mp4"
        status(mid, "Video wird heruntergeladen …")
        src = source(folder, url, mid)
        status(mid, "Video wird für Telegram vorbereitet …")
        duration = convert(src, out)
        status(mid, "Video wird hochgeladen …")
        deliver(uid, mid, out, duration)


def worker():
    while True:
        job = jobs.get()
        try:
            process(*job)
        except Exception as e:  # noqa: BLE001 - isolate jobs and redact URLs
            print("Auftrag fehlgeschlagen", type(e).__name__)
            try:
                status(
                    job[1],
                    "Video nicht verfügbar. Mögliche Gründe sind Anmeldung, Größenlimit oder ein Übertragungsfehler.",
                )
            except (RuntimeError, requests.RequestException, KeyError, ValueError):
                print("Status konnte nicht gesendet werden.")
        finally:
            jobs.task_done()


def handle(update):
    now = time.monotonic()
    for key in list(pending):
        if pending[key][0] < now:
            del pending[key]
    if "message" in update:
        m = update["message"]
        if m["chat"]["type"] == "private" and m.get("text") in ("/start", "/id"):
            uid = m["from"]["id"]
            if not users or uid in users or m["text"] == "/id":
                api(
                    "sendMessage",
                    chat_id=uid,
                    text=f"Deine Telegram-ID ist {uid}. "
                    + (
                        "Im Chat @Botname und Link eingeben, dann Video teilen antippen."
                        if uid in users
                        else "Freigabe steht aus."
                    ),
                )
        return
    if "inline_query" in update:
        q = update["inline_query"]
        uid = q["from"]["id"]
        url = (
            link(q["query"])
            if uid in users and q.get("chat_type") in ("private", "sender")
            else None
        )
        results = []
        if url:
            key = secrets.token_urlsafe(16)
            if len(pending) >= 256:
                pending.pop(next(iter(pending)))
            pending[key] = (now + 900, uid, url)
            results.append(
                {
                    "type": "article",
                    "id": key,
                    "title": "Video teilen",
                    "description": urlsplit(url).hostname,
                    "input_message_content": {"message_text": "Video angefordert …"},
                    "reply_markup": {
                        "inline_keyboard": [
                            [
                                {
                                    "text": "Falls nötig, Download starten",
                                    "callback_data": key,
                                }
                            ]
                        ]
                    },
                }
            )
        api(
            "answerInlineQuery",
            inline_query_id=q["id"],
            results=results,
            cache_time=0,
            is_personal=True,
        )
        return
    cb = update.get("callback_query")
    q = cb or update.get("chosen_inline_result")
    if not q:
        return
    key = q.get("data" if cb else "result_id")
    item = pending.get(key)
    mid = q.get("inline_message_id")
    uid = q["from"]["id"]
    note = "Bereits gestartet, abgelaufen oder fremder Auftrag."
    if item and mid and uid in users and uid == item[1]:
        del pending[key]
        try:
            jobs.put_nowait((uid, mid, item[2]))
            note = "Download gestartet"
        except queue.Full:
            status(mid, "Warteschlange voll. Bitte später erneut versuchen.")
            note = "Warteschlange voll"
    if cb:
        api("answerCallbackQuery", callback_query_id=q["id"], text=note)


if __name__ == "__main__":
    print("Download-Backend", "retriever" if retriever.config() else "local")
    token = os.environ["BOT_TOKEN"].strip()
    users = {int(x) for x in os.getenv("USERS", "").split(",") if x.strip()}
    stage = int(os.getenv("STAGING_CHAT") or 0)
    if stage > 0 or any(i <= 0 for i in users):
        raise SystemExit("Ungültige IDs")
    threading.Thread(target=worker, daemon=True).start()
    offset = 0
    print("Clipbot 0.1.1-beta", "Freigegebene Nutzer", len(users))
    while True:
        try:
            for u in api(
                "getUpdates",
                offset=offset,
                timeout=25,
                allowed_updates=[
                    "message",
                    "inline_query",
                    "chosen_inline_result",
                    "callback_query",
                ],
            ):
                offset = u["update_id"] + 1
                handle(u)
        except Exception as e:  # noqa: BLE001 - keep polling and redact tokens
            print("Telegram-Fehler", type(e).__name__)
            time.sleep(5)
