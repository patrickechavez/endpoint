#!/usr/bin/env python3
"""Serve the ShortXLinks bypass page and its local resolve endpoint."""

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


HERE = Path(__file__).resolve().parent
HTML_FILE = HERE / "shortxlinks-bypass.html"
RESOLVER = HERE / "resolve.py"


def normalize_url(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Paste a link first.")
    value = raw.strip()
    if not re.match(r"^https?://", value, re.I):
        value = "https://" + value
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("The URL must start with http:// or https://.")
    if not parsed.hostname:
        raise ValueError("That does not look like a valid URL.")
    return value


class Handler(BaseHTTPRequestHandler):
    server_version = "ShortXLinksBypass/1.0"

    def send_json(self, status_code, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path in {"/", "/shortxlinks-bypass.html"}:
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
        self.send_json(404, {"ok": False, "error": "Not found."})

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/api/resolve":
            self.send_json(404, {"ok": False, "error": "Not found."})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(400, {"ok": False, "error": "Invalid request length."})
            return

        if length <= 0 or length > 100_000:
            self.send_json(400, {"ok": False, "error": "Invalid request body."})
            return

        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            url = normalize_url(payload.get("url"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            self.send_json(400, {"ok": False, "error": str(exc)})
            return

        started = time.monotonic()
        print(f"[resolve] {urlparse(url).netloc}{urlparse(url).path}", flush=True)
        self.stream_resolve(url, started)

    def stream_resolve(self, url, started):
        # Stream newline-delimited JSON events as the resolver emits them,
        # so the page can show live progress during the long wait.
        self.protocol_version = "HTTP/1.1"
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def emit(event):
            line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
            self.wfile.write(b"%X\r\n%s\r\n" % (len(line), line))
            self.wfile.flush()

        try:
            proc = subprocess.Popen(
                [sys.executable, "-u", str(RESOLVER), url],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
        except OSError as exc:
            try:
                emit({"type": "error", "ok": False, "error": f"Could not start the resolver: {exc}"})
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                pass
            return

        watchdog = threading.Timer(160, proc.kill)
        watchdog.start()

        destination = None
        message = ""
        last_line = ""
        client_gone = False

        try:
            for raw_line in proc.stdout:
                line = raw_line.rstrip("\n")
                if not line:
                    continue
                dest_match = re.match(r"^DESTINATION:\s*(.+)$", line)
                if dest_match:
                    destination = dest_match.group(1).strip()
                    continue
                msg_match = re.match(r"^Server message:\s*(.*)$", line)
                if msg_match:
                    message = msg_match.group(1).strip()
                    continue
                if line.startswith(("[", " ", "PROGRESS:")):
                    try:
                        emit({
                            "type": "progress",
                            "message": line.strip(),
                            "elapsed": round(time.monotonic() - started, 1),
                        })
                    except OSError:
                        client_gone = True
                        proc.kill()
                        break
                else:
                    # Unprefixed output is a resolver error/trace line.
                    last_line = line
        finally:
            watchdog.cancel()
            try:
                proc.stdout.close()
            except OSError:
                pass
            proc.wait()

        if client_gone:
            return

        try:
            if destination is not None and proc.returncode == 0:
                emit({
                    "type": "done",
                    "ok": True,
                    "destination": destination,
                    "message": message,
                    "elapsed": round(time.monotonic() - started, 2),
                })
                print(f"[done] {urlparse(destination).netloc}{urlparse(destination).path}", flush=True)
            else:
                if proc.returncode is not None and proc.returncode < 0:
                    error = "The resolver timed out."
                else:
                    error = last_line.strip() or "The resolver failed."
                emit({"type": "error", "ok": False, "error": error})
                print(f"[error] {error}", flush=True)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except OSError:
            pass


def main():
    parser = argparse.ArgumentParser(description="Serve the Link Resolver page.")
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
    if not RESOLVER.exists():
        raise SystemExit(f"Missing resolver: {RESOLVER}")

    host = args.host
    loopback = host in {"127.0.0.1", "localhost", "::1"}

    httpd = None
    if loopback:
        # Locally, hop to the next free port if the default is taken.
        for port in range(args.port, args.port + 11):
            try:
                httpd = ThreadingHTTPServer((host, port), Handler)
                break
            except OSError:
                continue
        if httpd is None:
            raise SystemExit("Could not find a free local port.")
    else:
        # When deployed, bind exactly the assigned port.
        httpd = ThreadingHTTPServer((host, args.port), Handler)

    bound_port = httpd.server_address[1]
    print(f"Link Resolver is running on {host}:{bound_port}", flush=True)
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
