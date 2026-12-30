#!/usr/bin/env python3
"""Generic fallback resolver: follow a link to where it finally lands.

Handles plain HTTP redirect shorteners (tinyurl, bit.ly, is.gd, v.gd,
rebrand.ly, google redirect, Location-header services, ...) plus simple
client-side redirects (<meta refresh> and basic `location = "..."` JS).

It cannot defeat ad-gate / "unlock" interstitials, countdown timers,
CAPTCHAs or social-action gates: for those it stops at the interstitial
and reports that, rather than pretending it reached the destination.
"""

import argparse
import re
from urllib.parse import urljoin, urlsplit

from resolver_common import KeepAliveSession, log as default_log


_META_REFRESH = re.compile(
    rb'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]*content=["\'][^;]*;\s*url=([^"\'>]+)',
    re.I,
)
_JS_REDIRECTS = (
    re.compile(rb'location\.replace\(\s*["\']([^"\']+)["\']', re.I),
    re.compile(rb'(?:window\.|top\.|document\.)?location(?:\.href)?\s*=\s*["\']([^"\']+)["\']', re.I),
)

# Hosts whose landing page is an ad-gate / interstitial, so a bare redirect
# follow will stop short of the real destination. Reported, not bypassed.
_KNOWN_GATES = (
    "linkvertise", "rekonise", "sub2unlock", "sub2get", "ad-maven", "admaven",
    "shorte.st", "adfoc.us", "boost.ink", "mboost.me", "ouo.io", "exe.io",
    "lootlink", "lootlabs", "shrinkme", "lockr.to", "quickgate", "linkgec",
    "bstlar", "mavenlink", "razlink", "boostylink", "bstshrt", "cutty",
    "vplink", "pipefitter", "jobskiki",
)


def _find_client_redirect(body, base_url):
    match = _META_REFRESH.search(body)
    if match:
        target = match.group(1).decode("utf-8", "replace").strip().strip('"\'')
        target = target.replace("\\/", "/")
        if target:
            return urljoin(base_url, target)
    for pattern in _JS_REDIRECTS:
        match = pattern.search(body)
        if match:
            target = match.group(1).decode("utf-8", "replace").strip()
            target = target.replace("\\/", "/")  # JSON-escaped slashes
            if target and not target.startswith(("#", "javascript:", "mailto:")):
                return urljoin(base_url, target)
    return None


def resolve(url, log=default_log, max_hops=10, **_):
    """Follow redirects to the final URL. Returns (destination, message)."""
    session = KeepAliveSession(timeout=30)
    current = url
    hops = 0
    log("[1/1] Following redirects...")
    try:
        for _hop in range(max_hops):
            status, headers, body, final_url = session.request("GET", current)
            hops += 1
            log(f"PROGRESS: hop {hops} -> {urlsplit(final_url).netloc}{urlsplit(final_url).path}")

            next_url = _find_client_redirect(body or b"", final_url)
            if next_url and next_url != final_url:
                current = next_url
                continue

            host = (urlsplit(final_url).hostname or "").lower()
            if any(gate in host for gate in _KNOWN_GATES):
                return final_url, (
                    "stopped at an ad-gate/unlock interstitial — this service "
                    "needs a dedicated resolver, not a plain redirect follow"
                )
            return final_url, f"followed {hops} redirect(s)"
        return current, f"stopped after {max_hops} hops (possible redirect loop)"
    finally:
        session.close()


def main():
    parser = argparse.ArgumentParser(description="Follow a link to its final URL.")
    parser.add_argument("url")
    parser.add_argument("--max-hops", type=int, default=10)
    args = parser.parse_args()

    destination, message = resolve(args.url, max_hops=args.max_hops)
    print(f"\nDESTINATION: {destination}", flush=True)
    if message:
        print(f"Server message: {message}", flush=True)


if __name__ == "__main__":
    main()
