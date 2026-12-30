#!/usr/bin/env python3
"""Resolve a shorte.st (and sister-domain) link past its ad timer.

shorte.st's flow: the short page embeds a `sessionId`, enforces a short ad
timer server-side, then a client AJAX call to ``/shortest-url/end-adsession``
returns the real ``destinationUrl``. This reproduces that flow over plain
HTTP. It does NOT solve CAPTCHAs or evade bot-detection: if the page no
longer exposes a sessionId (e.g. a reCAPTCHA/Cloudflare gate was added), it
fails with a clear message instead of pretending.
"""

import argparse
import json
import re
import time
from urllib.parse import urlsplit

from resolver_common import KeepAliveSession, log as default_log


# The shorte.st network serves the same flow under many domains.
DOMAINS = (
    "shorte.st", "sh.st", "festyy.com", "ceesty.com", "gestyy.com",
    "corneey.com", "destyy.com", "viid.me", "shortest.link",
)

_SESSION_ID = re.compile(r'sessionId["\']?\s*[:=]\s*["\']([A-Za-z0-9_\-]+)["\']')


def _extract_json(text):
    """Pull the JSON object out of a JSONP (callback({...})) or plain body."""
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None


def resolve(url, log=default_log, timeout=60, ad_wait=5, **_):
    """Resolve a shorte.st link. Returns (destination, message)."""
    session = KeepAliveSession(timeout=30)
    try:
        log("[1/3] Opening short link...")
        status, headers, body, final_url = session.request("GET", url)
        parts = urlsplit(final_url)
        host = parts.hostname or urlsplit(url).hostname
        scheme = parts.scheme or "https"
        page = body.decode("utf-8", "replace")

        match = _SESSION_ID.search(page)
        if not match:
            raise SystemExit(
                "No ad session id on the page — shorte.st may have changed its "
                "flow or added a CAPTCHA/bot check this resolver can't pass."
            )
        session_id = match.group(1)
        log(f"      Session established on {host}.")

        endpoint = f"{scheme}://{host}/shortest-url/end-adsession"
        ajax_headers = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": final_url,
        }

        # The ad timer is enforced server-side; calling end-adsession early is
        # rejected. Wait it out (reporting progress), then poll until it yields.
        log("[2/3] Waiting out the ad timer...")
        started = time.monotonic()
        deadline = started + timeout
        while time.monotonic() - started < ad_wait:
            time.sleep(1)
            log(f"PROGRESS: waited {int(time.monotonic() - started)}s")

        log("[3/3] Fetching destination...")
        last_status = None
        while True:
            query = f"?adSessionId={session_id}&callback=_s"
            status, headers, raw, _fu = session.request(
                "GET", endpoint + query, headers=ajax_headers
            )
            data = _extract_json(raw.decode("utf-8", "replace"))
            if isinstance(data, dict):
                destination = data.get("destinationUrl")
                if destination:
                    return destination, ""
                last_status = data.get("status") or last_status
            if time.monotonic() >= deadline:
                raise SystemExit(
                    f"shorte.st did not return a destination ({last_status or 'no destinationUrl'})."
                )
            log(f"PROGRESS: waited {int(time.monotonic() - started)}s")
            time.sleep(2)
    finally:
        session.close()


def main():
    parser = argparse.ArgumentParser(description="Resolve a shorte.st link.")
    parser.add_argument("url")
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()

    destination, message = resolve(args.url, timeout=args.timeout)
    print(f"\nDESTINATION: {destination}", flush=True)
    if message:
        print(f"Server message: {message}", flush=True)


if __name__ == "__main__":
    main()
