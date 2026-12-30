#!/usr/bin/env python3
"""Pixeldrain link handling for Endpoint.

Accepts a Pixeldrain file page (``https://pixeldrain.com/u/<id>``) or its
direct API URL (``https://pixeldrain.com/api/file/<id>``). The public JSON
info endpoint gives the filename and size, and the file endpoint itself is
the direct, range-capable download URL — no page scraping, no captcha.
"""

import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

API_ROOT = "https://pixeldrain.com/api"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
)

_FILE_PAGE = re.compile(r"^/u/([A-Za-z0-9_-]+)/?$")
_API_FILE = re.compile(r"^/api/file/([A-Za-z0-9_-]+)(?:/info)?/?$")


class ResolveError(Exception):
    """The Pixeldrain link could not be turned into a download."""


def is_pixeldrain_host(host):
    host = (host or "").lower().rstrip(".")
    return host == "pixeldrain.com" or host.endswith(".pixeldrain.com")


def file_id(url):
    path = urlsplit(url).path
    match = _FILE_PAGE.match(path) or _API_FILE.match(path)
    return match.group(1) if match else None


def resolve(url):
    """Return {download_url, filename, size, quick_key} for a Pixeldrain link."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not is_pixeldrain_host(host):
        raise ResolveError("Not a Pixeldrain link.")

    fid = file_id(url)
    if not fid:
        raise ResolveError(
            "Could not find a Pixeldrain file id in that link. "
            "Only single-file /u/<id> links are supported (not /l/ lists)."
        )

    req = Request(
        f"{API_ROOT}/file/{fid}/info",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urlopen(req, timeout=25) as response:
            data = json.load(response)
    except HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8", "replace")).get("message", "")
        except Exception:
            pass
        raise ResolveError(detail or f"Pixeldrain returned HTTP {exc.code}.") from exc
    except URLError as exc:
        raise ResolveError(f"Could not reach Pixeldrain: {exc.reason}") from exc

    if not data.get("success", False):
        raise ResolveError(data.get("message") or "Pixeldrain did not recognise that file.")
    if data.get("availability"):
        raise ResolveError(
            data.get("availability_message")
            or f"This Pixeldrain file is not available ({data['availability']})."
        )
    if data.get("can_download") is False:
        raise ResolveError("This Pixeldrain file cannot be downloaded.")

    try:
        size = int(data.get("size") or 0)
    except (TypeError, ValueError):
        size = 0

    return {
        "download_url": f"{API_ROOT}/file/{fid}",
        "filename": data.get("name") or "download",
        "size": size,
        "quick_key": fid,
    }
