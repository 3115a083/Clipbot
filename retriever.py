"""Small client for Retriever's manual download queue."""

import os
import time
from urllib.parse import urlsplit

import requests

LIMIT = 350 * 1024 * 1024


class Unavailable(RuntimeError):
    """Eligible for local fallback."""


def config():
    backend = os.getenv("DOWNLOAD_BACKEND", "local").strip().lower()
    if backend not in ("retriever", "local"):
        raise ValueError("DOWNLOAD_BACKEND muss local oder retriever sein")
    if backend == "local":
        return None
    url = os.getenv("RETRIEVER_URL", "http://retriever:8000").strip().rstrip("/")
    parts = urlsplit(url)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
        or parts.port == 0
    ):
        raise ValueError("RETRIEVER_URL prüfen")
    fallback = os.getenv("RETRIEVER_FALLBACK", "true").lower()
    if fallback not in ("true", "false"):
        raise ValueError("RETRIEVER_FALLBACK muss true oder false sein")
    return (
        url + "/api/downloads",
        os.getenv("RETRIEVER_API_KEY", "").strip(),
        fallback == "true",
    )


def validate_target(url):
    # Only the gateway can resolve public DNS on isolated Docker networks.
    host = urlsplit(url).hostname.encode("idna").decode("ascii")
    with requests.Session() as session:
        session.trust_env = False
        with session.head(
            "http://gateway:8888/check-public",
            headers={"X-Target-Host": host},
            timeout=10,
            allow_redirects=False,
        ) as response:
            if response.status_code != 204:
                raise ValueError("Kein öffentliches Ziel")


def check(response):
    if response.status_code in (401, 403) or response.is_redirect:
        raise PermissionError("Retriever-Zugang prüfen")
    if response.status_code >= 500 or response.status_code in (404, 408, 422, 429):
        raise Unavailable("Retriever HTTP " + str(response.status_code))
    if response.status_code != 200:
        raise ValueError("Retriever HTTP " + str(response.status_code))


def request_json(session, method, url, **kwargs):
    with session.request(
        method, url, timeout=(5, 90), allow_redirects=False, **kwargs
    ) as response:
        check(response)
        return response.json()


def poll(session, base, job, notify, deadline):
    previous = None
    while time.monotonic() < deadline:
        page = 1
        while page <= 10 and time.monotonic() < deadline:
            data = request_json(
                session, "GET", base, params={"limit": 50, "page": page}
            )
            row = next((x for x in data["items"] if x["id"] == job), None)
            if row:
                break
            if page >= data["pages"]:
                raise Unavailable("Auftrag fehlt")
            page += 1
        else:
            raise Unavailable("Auftrag außerhalb des Suchbereichs")
        state = row["status"]
        if state == "done":
            return
        if state == "canceled":
            raise ValueError("Auftrag abgebrochen")
        if state not in ("running", "queued"):
            raise Unavailable("Download fehlgeschlagen")
        if previous != state:
            notify(
                "Retriever lädt das Video …"
                if state == "running"
                else "In der Retriever-Warteschlange …"
            )
            previous = state
        time.sleep(4)
    raise Unavailable("Zeitlimit erreicht")


def download(settings, url, path, notify):
    base, key, _ = settings
    with requests.Session() as session:
        session.trust_env = False
        if key:
            session.headers["Authorization"] = "Bearer " + key
        data = request_json(
            session,
            "POST",
            base,
            json={
                "url": url,
                "type": "video",
                "format": "mp4",
                "quality": "best",
                "ytdlpArgs": "--no-playlist --playlist-items 1",
            },
        )
        if (
            data.get("ok") is not True
            or data.get("queued") != 1
            or len(data["downloads"]) != 1
        ):
            raise ValueError("Kein einzelner Auftrag")
        job = data["downloads"][0]["id"]
        if type(job) is not int or job <= 0:
            raise ValueError("Ungültige Auftrags-ID")
        deadline = time.monotonic() + 600
        poll(session, base, job, notify, deadline)
        with session.get(
            f"{base}/{job}/file", stream=True, allow_redirects=False, timeout=(5, 30)
        ) as response:
            check(response)
            if int(response.headers.get("Content-Length", 0)) > LIMIT:
                raise Unavailable("Datei zu groß")
            with path.open("wb") as file:
                for chunk in response.iter_content(256 * 1024):
                    if (
                        file.tell() + len(chunk) > LIMIT
                        or time.monotonic() > deadline + 120
                    ):
                        raise Unavailable("Transferlimit")
                    file.write(chunk)
                if not file.tell():
                    raise Unavailable("Leere Datei")
        return path
