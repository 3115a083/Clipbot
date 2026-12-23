"""Outbound HTTP proxy. Resolve once and connect to the checked IPv4 address."""

import ipaddress
import selectors
import shutil
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


def resolve_public(host, port):
    if port not in (80, 443) or not host or "%" in host:
        raise ValueError()
    records = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    for record in records:
        ip = ipaddress.ip_address(record[4][0])
        if (
            not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or str(ip) == "168.63.129.16"
        ):
            raise ValueError()
    return records


def dial(host, port):
    for record in resolve_public(host, port):
        sock = socket.socket()
        sock.settimeout(15)
        try:
            sock.connect(record[4])
            sock.settimeout(60)
            return sock
        except OSError:
            sock.close()
    raise OSError()


class Gateway(BaseHTTPRequestHandler):
    timeout = 45

    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        try:
            dest = urlsplit("//" + self.path)
            remote = dial(dest.hostname, dest.port)
        except (ValueError, OSError, UnicodeError):
            return self.send_error(403)
        with remote, selectors.DefaultSelector() as sel:
            self.send_response_only(200, "Connection established")
            self.end_headers()
            sel.register(remote, selectors.EVENT_READ, self.connection)
            sel.register(self.connection, selectors.EVENT_READ, remote)
            while ready := sel.select(90):
                for key, _ in ready:
                    buf = key.fileobj.recv(65536)
                    if not buf:
                        return
                    key.data.sendall(buf)

    def forward(self):
        if self.command == "HEAD" and self.path == "/check-public":
            try:
                resolve_public(self.headers.get("X-Target-Host"), 443)
            except (ValueError, OSError, UnicodeError):
                return self.send_error(403)
            self.send_response(204)
            self.end_headers()
            return
        try:
            dest = urlsplit(self.path)
            size = int(self.headers.get("Content-Length", 0))
            if (
                dest.scheme != "http"
                or dest.username is not None
                or not 0 <= size <= 8388608
                or "Transfer-Encoding" in self.headers
            ):
                raise ValueError()
            remote = dial(dest.hostname, dest.port or 80)
        except (ValueError, OSError, UnicodeError):
            return self.send_error(403)
        with remote:
            path = (dest.path or "/") + ("?" + dest.query if dest.query else "")
            headers = [
                f"{self.command} {path} HTTP/1.1",
                "Host: " + dest.netloc,
                "Connection: close",
                f"Content-Length: {size}",
            ]
            for name, val in self.headers.items():
                if (
                    name.lower()
                    not in (
                        "host",
                        "connection",
                        "content-length",
                        "proxy-connection",
                        "proxy-authorization",
                        "upgrade",
                        "expect",
                    )
                    and "\r" not in val
                    and "\n" not in val
                ):
                    headers.append(f"{name}: {val}")
            remote.sendall(
                ("\r\n".join(headers) + "\r\n\r\n").encode("latin1")
                + self.rfile.read(size)
            )
            with remote.makefile("rb") as stream:
                shutil.copyfileobj(stream, self.wfile)

    do_GET = do_POST = do_HEAD = do_OPTIONS = do_PUT = do_PATCH = do_DELETE = forward


class Server(ThreadingHTTPServer):
    def handle_error(self, *args):
        pass


if __name__ == "__main__":
    Server(("0.0.0.0", 8888), Gateway).serve_forever()
