#!/usr/bin/env python3
"""MediaFire link handling for Endpoint.

Endpoint accepts two shapes of MediaFire URL:

* a generated direct-download link (``downloadNNNN.mediafire.com/...``) —
  used as-is;
* a MediaFire file page (``www.mediafire.com/file/...`` or
  ``/file_premium/...``) — converted to a direct link through MediaFire's
  public JSON API.

MediaFire refuses the direct link for some files ("Insufficient Permissions"),
and its file pages sit behind a Cloudflare challenge. In that case a
ResolveError tells the user to paste the direct link it generated instead.
"""

import json
import re
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

API_ROOT = "https://www.mediafire.com/api/1.5"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
)

_QUICK_KEY = re.compile(r"/(?:file|file_premium|file_download)/([A-Za-z0-9]+)")


class ResolveError(Exception):
    """The link could not be turned into a downloadable URL."""


def is_mediafire_host(host):
    host = (host or "").lower().rstrip(".")
    return host == "mediafire.com" or host.endswith(".mediafire.com")


def quick_key(url):
    match = _QUICK_KEY.search(urlsplit(url).path)
    return match.group(1) if match else None


def _api(method, **params):
    params.setdefault("response_format", "json")
    url = f"{API_ROOT}/{method}.php?{urlencode(params)}"
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=25) as response:
        data = json.load(response)
    return data.get("response") or {}


def _submitted_name(url):
    name = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    return name or "download"


def resolve(url):
    """Return {download_url, filename, size, quick_key} for a MediaFire link."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not is_mediafire_host(host):
        raise ResolveError("Endpoint only accepts MediaFire links.")

    # A direct download host (downloadNNNN.mediafire.com, download.mediafire.com).
    if host != "www.mediafire.com":
        return {
            "download_url": url,
            "filename": _submitted_name(url),
            "size": 0,
            "quick_key": None,
        }

    key = quick_key(url)
    if not key:
        raise ResolveError("Could not find a MediaFire file key in that link.")

    info = _api("file/get_info", quick_key=key).get("file_info") or {}
    filename = info.get("filename") or "download"
    try:
        size = int(info.get("size") or 0)
    except (TypeError, ValueError):
        size = 0

    links = _api("file/get_links", quick_key=key, link_type="direct_download").get("links") or []
    link = links[0] if links else {}
    direct = link.get("direct_download")
    if direct:
        return {
            "download_url": direct,
            "filename": filename,
            "size": size,
            "quick_key": key,
        }

    problem = link.get("direct_download_error_message") or "no direct link returned"
    raise ResolveError(
        "MediaFire did not give up a direct link for this file "
        f"({problem}). Its file page is behind a Cloudflare challenge too. "
        "Paste the generated download link (the downloadNNNN.mediafire.com/... "
        "URL) instead."
    )
