#!/usr/bin/env python3
"""Shared HTTP plumbing for the link resolvers."""

import http.client
import ipaddress
import socket
from http.cookies import SimpleCookie
from urllib.parse import urljoin, urlsplit


USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
)


def log(message):
    """Default progress sink: print a line the server can stream verbatim."""
    print(message, flush=True)


def assert_public_host(host):
    """Block fetches aimed at non-public addresses (basic SSRF guard).

    A publicly reachable instance must not be usable to reach loopback,
    private, link-local (incl. cloud metadata) or reserved ranges. If DNS
    can't be resolved here, let the real connection surface that error.
    Note: this is a best-effort check and does not defend against DNS
    rebinding between this lookup and the actual connection.
    """
    if not host:
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_multicast or ip.is_reserved or ip.is_unspecified):
            raise OSError(f"blocked non-public address for host {host!r}")


class KeepAliveSession:
    """Minimal persistent-connection HTTP client (stdlib only).

    Reuses one TCP+TLS connection per host so a polling loop does not
    re-handshake on every check, echoes cookies back by name=value, and
    reconnects transparently if a kept-alive connection has gone stale.
    """

    def __init__(self, timeout=40):
        self.timeout = timeout
        self._conn = None
        self._conn_key = None
        self.cookies = {}

    def reset_cookies(self):
        self.cookies = {}

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None
            self._conn_key = None

    def _connection(self, scheme, host, port):
        key = (scheme, host, port)
        if self._conn is not None and self._conn_key == key:
            return self._conn
        self.close()
        assert_public_host(host)
        if scheme == "https":
            self._conn = http.client.HTTPSConnection(host, port or 443, timeout=self.timeout)
        else:
            self._conn = http.client.HTTPConnection(host, port or 80, timeout=self.timeout)
        self._conn_key = key
        return self._conn

    def _store_cookies(self, headers):
        if headers is None:
            return
        for raw in headers.get_all("Set-Cookie", []) or []:
            jar = SimpleCookie()
            try:
                jar.load(raw)
            except Exception:
                continue
            for name, morsel in jar.items():
                self.cookies[name] = morsel.value

    def _cookie_header(self):
        return "; ".join(f"{name}={value}" for name, value in self.cookies.items())

    def request(self, method, url, data=None, headers=None, max_redirects=5):
        """Send a request, following HTTP 3xx redirects.

        Returns (status, headers, body_bytes, final_url).
        """
        base_headers = {"User-Agent": USER_AGENT, "Connection": "keep-alive"}
        if headers:
            base_headers.update(headers)
        body = data

        status = resp_headers = payload = None
        for _ in range(max_redirects + 1):
            parts = urlsplit(url)
            scheme = parts.scheme or "https"
            host = parts.hostname
            port = parts.port
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query

            send_headers = dict(base_headers)
            if self.cookies:
                send_headers["Cookie"] = self._cookie_header()

            # One retry: a pooled connection may have been closed by the peer.
            for attempt in (1, 2):
                conn = self._connection(scheme, host, port)
                try:
                    conn.request(method, path, body=body, headers=send_headers)
                    resp = conn.getresponse()
                    payload = resp.read()
                    status = resp.status
                    resp_headers = resp.headers
                    break
                except (http.client.HTTPException, OSError):
                    self.close()
                    if attempt == 2:
                        raise

            self._store_cookies(resp_headers)

            if status in (301, 302, 303, 307, 308):
                location = resp_headers.get("Location")
                if not location:
                    return status, resp_headers, payload, url
                url = urljoin(url, location)
                if status in (301, 302, 303) and method == "POST":
                    method = "GET"
                    body = None
                continue

            return status, resp_headers, payload, url

        return status, resp_headers, payload, url
