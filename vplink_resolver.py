#!/usr/bin/env python3
"""vplink.in: follow the first hops, then report the ad-farm gate.

vplink.in links do not resolve with a plain redirect follower:

    vplink.in/<code>  ->  pipefitter.in/.../studyeducations/  ->  farm article
    (click an ad iframe -> engagement cookie -> 15 s timer -> Continue ->
     vplink.in Cloudflare Turnstile -> destination)

The farm page only unlocks after a real ad click sets its engagement cookie
(``adcadg``), and the last step is a Cloudflare Turnstile check on
vplink.in. This resolver follows the redirect hops and then stops with a
clear explanation instead of pretending the farm article is the destination.

It does NOT fake the ad click and does NOT solve the Turnstile. Use a real
browser for those, or set ENDPOINT_BYPASS_API to hand the link to an
external bypass service.
"""

import argparse
from urllib.parse import urlsplit

from resolver_common import KeepAliveSession, log as default_log
from generic_resolver import _find_client_redirect


DOMAINS = ("vplink.in", "pipefitter.in", "jobskiki.in")

_GATE_MARKERS = (
    b"adcadg", b"ggd-container", b"continueBtn", b"tp-time", b"getlink", b"btn6",
)
_CHALLENGE_MARKERS = (b"just a moment", b"checking your browser", b"cf-browser-verification")

_GATE_MESSAGE = (
    "vplink.in stops at its ad-farm gate: the page only unlocks after an ad "
    "iframe gets a real click (engagement cookie), a 15-second timer, then a "
    "Cloudflare Turnstile check on vplink.in. Endpoint's HTTP resolver cannot "
    "pass that (no ad click, no Turnstile). Open the link in a browser, or "
    "configure ENDPOINT_BYPASS_API to use an external bypass service."
)


def _is_challenge(status, headers, body):
    if headers is not None and "challenge" in (headers.get("cf-mitigated") or "").lower():
        return True
    lowered = (body or b"")[:20000].lower()
    return any(marker in lowered for marker in _CHALLENGE_MARKERS)


def resolve(url, log=default_log, timeout=120, **_):
    """Follow vplink's first hops, then stop at the gate with a message."""
    session = KeepAliveSession(timeout=30)
    current = url
    try:
        for hop in range(1, 6):
            status, headers, body, final_url = session.request("GET", current)
            host = (urlsplit(final_url).hostname or "").lower()
            log(f"PROGRESS: hop {hop} -> {host}{urlsplit(final_url).path}")

            if _is_challenge(status, headers, body or b""):
                raise SystemExit(
                    "vplink.in is behind a Cloudflare challenge — it needs a "
                    "real browser, and its Turnstile check is not bypassed here."
                )

            if (host.endswith("pipefitter.in") or host.endswith("jobskiki.in")
                    or any(marker in (body or b"") for marker in _GATE_MARKERS)):
                raise SystemExit(_GATE_MESSAGE)

            next_url = _find_client_redirect(body or b"", final_url)
            if not next_url or next_url == final_url:
                raise SystemExit(_GATE_MESSAGE)
            current = next_url

        raise SystemExit(_GATE_MESSAGE)
    finally:
        session.close()


def main():
    parser = argparse.ArgumentParser(description="Resolve a vplink.in link.")
    parser.add_argument("url", help="vplink.in URL, e.g. https://vplink.in/XXXX")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()

    destination, message = resolve(args.url, timeout=args.timeout)
    print(f"\nDESTINATION: {destination}", flush=True)
    if message:
        print(f"Server message: {message}", flush=True)


if __name__ == "__main__":
    main()
