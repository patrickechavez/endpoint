#!/usr/bin/env python3
"""Serve the Endpoint page and its temporary download/preview jobs.

Flow: POST /api/jobs {"url": mediafire-or-pixeldrain-url} → background job → poll
GET /api/jobs/<id> → when ready, preview files come from
GET /api/jobs/<id>/files/<index> (with HTTP Range support for video).
"""

import argparse
import json
import mimetypes
import os
import re
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlparse

import endpoint_jobs

HERE = Path(__file__).resolve().parent
HTML_FILE = HERE / "endpoint.html"

JOB_PATH = re.compile(r"^/api/jobs/([A-Za-z0-9_-]+)$")
FILE_PATH = re.compile(r"^/api/jobs/([A-Za-z0-9_-]+)/files/(\d+)$")
PASSWORD_PATH = re.compile(r"^/api/jobs/([A-Za-z0-9_-]+)/password$")


def normalize_url(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Paste a link first.")
    value = raw.strip()
    # Prepend https only when the input carries no scheme at all, so an
    # explicit non-http scheme (ftp://, file://, …) is rejected below.
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://", value):
        value = "https://" + value
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("That does not look like a valid URL.")
    return value


def content_disposition(name, inline):
    fallback = re.sub(r'[\x00-\x1f\x7f"\\]', "_", name)
    fallback = fallback.encode("ascii", "replace").decode("ascii")
    return (
        f'{"inline" if inline else "attachment"}; '
        f'filename="{fallback}"; filename*=UTF-8\'\'{quote(name)}'
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "Endpoint/2.0"
    # HTTP/1.1 keeps the TCP connection alive between requests, so a gallery of
    # dozens of previews reuses a handful of connections instead of opening (and
    # tearing down) one per file. Every response below sends a Content-Length
    # (or is a 204), so connection framing stays correct. The idle timeout lets
    # a kept-alive connection's thread be reclaimed once the browser goes quiet.
    protocol_version = "HTTP/1.1"
    timeout = 60

    def send_json(self, status_code, payload, close=False):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if close:
            # The request body was not fully read; the connection can't be
            # safely reused, so tell the client and close it after this reply.
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path

        if path in ("/", "/endpoint.html"):
            body = HTML_FILE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/health":
            self.send_json(200, {"ok": True})
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        match = FILE_PATH.match(path)
        if match:
            self.serve_file(match.group(1), int(match.group(2)))
            return

        match = JOB_PATH.match(path)
        if match:
            job = endpoint_jobs.get_job(match.group(1))
            if job is None:
                self.send_json(404, {"ok": False, "error": "That job is gone or expired."})
            else:
                self.send_json(200, job.snapshot())
            return

        self.send_json(404, {"ok": False, "error": "Not found."})

    def do_POST(self):
        path = urlparse(self.path).path
        password_match = PASSWORD_PATH.match(path)
        if path not in ("/api/jobs", "/api/bypass") and not password_match:
            self.send_json(404, {"ok": False, "error": "Not found."})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 100_000:
            # Don't drain a (possibly huge) oversized body; close instead so the
            # unread bytes can't desync the next request on a kept-alive socket.
            self.send_json(400, {"ok": False, "error": "Invalid request body."},
                           close=True)
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            self.send_json(400, {"ok": False, "error": str(exc)})
            return

        if password_match:
            password = payload.get("password")
            if not isinstance(password, str) or not password:
                self.send_json(400, {"ok": False, "error": "Enter the archive password."})
                return
            state = endpoint_jobs.submit_password(password_match.group(1), password)
            if state is None:
                self.send_json(404, {"ok": False, "error": "That job is gone or expired."})
                return
            if state is False:
                self.send_json(409, {
                    "ok": False,
                    "error": "This job is not waiting for a password.",
                })
                return
            self.send_json(202, {"ok": True})
            return

        try:
            url = normalize_url(payload.get("url"))
        except ValueError as exc:
            self.send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/bypass":
            job = endpoint_jobs.create_bypass_job(url)
        else:
            job = endpoint_jobs.create_job(url)
        self.send_json(202, job.snapshot())

    def do_DELETE(self):
        match = JOB_PATH.match(urlparse(self.path).path)
        if not match:
            self.send_json(404, {"ok": False, "error": "Not found."})
            return
        removed = endpoint_jobs.delete_job(match.group(1))
        self.send_json(200 if removed else 404, {"ok": removed})

    def serve_file(self, job_id, index):
        item = endpoint_jobs.get_file(job_id, index)
        if item is None:
            self.send_json(404, {"ok": False, "error": "File not found."})
            return

        path = Path(item["path"])
        try:
            size = path.stat().st_size
        except OSError:
            self.send_json(404, {"ok": False, "error": "File is no longer on the server."})
            return

        start, end, status = 0, size - 1, 200
        range_header = (self.headers.get("Range") or "").strip()
        if range_header:
            match = re.match(r"^bytes=(\d*)-(\d*)$", range_header)
            if match and (match.group(1) or match.group(2)):
                if match.group(1):
                    start = int(match.group(1))
                    end = int(match.group(2)) if match.group(2) else size - 1
                else:
                    suffix = int(match.group(2))
                    start = max(0, size - suffix)
                    end = size - 1
                end = min(end, size - 1)
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            else:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

        ctype = mimetypes.guess_type(item["name"])[0] or "application/octet-stream"
        inline = item["kind"] in ("image", "video")

        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(max(0, end - start + 1)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Disposition", content_disposition(item["name"], inline))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, max-age=600")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()

        if self.command == "HEAD":
            return

        remaining = end - start + 1
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                while remaining > 0:
                    chunk = fh.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            # The client went away mid-stream; the socket is unusable, so don't
            # try to reuse it for another request.
            self.close_connection = True

    def do_HEAD(self):
        match = FILE_PATH.match(urlparse(self.path).path)
        if not match:
            self.send_response(405)
            self.end_headers()
            return
        self.serve_file(match.group(1), int(match.group(2)))


class Server(ThreadingHTTPServer):
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(description="Serve the Endpoint page.")
    parser.add_argument(
        "--host",
        default=os.environ.get("HOST", "127.0.0.1"),
        help="Interface to bind. Use 0.0.0.0 when deploying (or set $HOST).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "8765")),
        help="Port to bind. Defaults to $PORT, else 8765.",
    )
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    if not HTML_FILE.exists():
        raise SystemExit(f"Missing HTML file: {HTML_FILE}")

    host = args.host
    loopback = host in {"127.0.0.1", "localhost", "::1"}

    httpd = None
    if loopback:
        for port in range(args.port, args.port + 11):
            try:
                httpd = Server((host, port), Handler)
                break
            except OSError:
                continue
        if httpd is None:
            raise SystemExit("Could not find a free local port.")
    else:
        httpd = Server((host, args.port), Handler)

    endpoint_jobs.start_cleaner()
    bound_port = httpd.server_address[1]
    print(f"Endpoint is running on {host}:{bound_port}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)

    if loopback and not args.no_browser:
        webbrowser.open(f"http://127.0.0.1:{bound_port}/")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
