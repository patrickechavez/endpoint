#!/usr/bin/env python3
"""Optional third-party bypass fallback for the Bypass tab.

Endpoint's own resolvers (generic redirect follower, shorte.st, ShortXLinks)
cannot clear CAPTCHA / Cloudflare / ad-gate "unlock" interstitials. When they
stop short, Endpoint can hand the link to an external bypass service
(bypass.city / bypass.vip style) — IF one is configured. These services
change and most need an account key, so the endpoint is not hard-coded:

    ENDPOINT_BYPASS_API   URL of the external resolver. Either contains the
                          literal ``{url}`` (replaced with the url-encoded
                          link) or the link is appended as ``?url=<link>``.
    ENDPOINT_BYPASS_KEY   optional bearer token / API key.

With nothing configured, ``resolve()`` returns ``None`` and the Bypass tab
simply reports what our own resolvers managed. Links are sent to whatever
service is configured, so this is off by default for privacy.
"""

import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
)

_DEST_KEYS = ("destination", "result", "url", "bypassed", "link", "answer")


def is_configured():
    return bool(os.environ.get("ENDPOINT_BYPASS_API", "").strip())


def _endpoint(url):
    template = os.environ.get("ENDPOINT_BYPASS_API", "").strip()
    if not template:
        return None
    encoded = quote(url, safe="")
    if "{url}" in template:
        return template.replace("{url}", encoded)
    sep = "&" if "?" in template else "?"
    return f"{template}{sep}url={encoded}"


def _dig(data):
    """Best-effort hunt for an http(s) destination in a parsed JSON payload."""
    if isinstance(data, str):
        return data if data.startswith("http") else None
    if isinstance(data, dict):
        for key in _DEST_KEYS:
            found = _dig(data.get(key))
            if found:
                return found
        # One level into a nested {"data": {...}} envelope.
        if isinstance(data.get("data"), (dict, list)):
            return _dig(data["data"])
    if isinstance(data, list):
        for entry in data:
            found = _dig(entry)
            if found:
                return found
    return None


def resolve(url, log=lambda *_: None):
    """Ask the configured external service to resolve ``url``.

    Returns a destination URL string, or ``None`` when not configured or when
    the service gives nothing usable.
    """
    api = _endpoint(url)
    if not api:
        return None

    headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"}
    key = os.environ.get("ENDPOINT_BYPASS_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"

    log("Handing the link to the external bypass service…")
    req = Request(api, headers=headers)
    try:
        with urlopen(req, timeout=120) as response:
            body = response.read().decode("utf-8", "replace").strip()
    except (HTTPError, URLError) as exc:
        log(f"External bypass service failed: {exc}")
        return None

    if not body:
        return None
    try:
        return _dig(json.loads(body))
    except json.JSONDecodeError:
        return body if body.startswith("http") else None
