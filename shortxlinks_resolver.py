#!/usr/bin/env python3
"""Resolve a ShortXLinks URL to its destination without the article steps."""

import argparse
import json
import re
import time
from html.parser import HTMLParser
from urllib.parse import unquote, urlencode, urljoin, urlsplit

from resolver_common import KeepAliveSession, log as default_log


class GoFormParser(HTMLParser):
    """Read the hidden fields from the #go-link form."""

    def __init__(self):
        super().__init__()
        self.in_form = False
        self.fields = []
        self.action = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and attrs.get("id") == "go-link":
            self.in_form = True
            self.action = attrs.get("action")
        elif self.in_form and tag == "input" and attrs.get("name"):
            self.fields.append((attrs["name"], attrs.get("value", "")))

    def handle_endtag(self, tag):
        if tag == "form" and self.in_form:
            self.in_form = False


def normalize_steplink(value):
    value = unquote(value)
    if value.startswith("//"):
        return "https:" + value
    if not value.startswith(("http://", "https://")):
        return "https://" + value.lstrip("/")
    return value


def extract_wait_hint(body_text):
    """Best-effort: read how many seconds the page says to wait, if it says."""
    patterns = (
        r'var\s+(?:time|timer|count(?:down)?|seconds)\s*=\s*(\d{1,3})',
        r'data-(?:time|timer|seconds|countdown)\s*=\s*["\'](\d{1,3})',
        r'(\d{1,3})\s*seconds?',
    )
    for pattern in patterns:
        match = re.search(pattern, body_text, re.I)
        if match:
            value = int(match.group(1))
            if 0 < value <= 120:
                return value
    return None


def resolve(url, log=default_log, timeout=120, **_):
    """Resolve a ShortXLinks URL. Returns (destination, message)."""
    session = KeepAliveSession(timeout=40)
    try:
        log("[1/3] Opening short link...")
        status, headers, body, final_url = session.request("GET", url)
        log(f"      Landed on: {urlsplit(final_url).netloc}{urlsplit(final_url).path}")

        steplink_value = session.cookies.get("steplink")
        if not steplink_value:
            raise SystemExit("No steplink cookie was issued; the short link may be invalid.")

        steplink = normalize_steplink(steplink_value)

        # The final page gets its own cookie session.
        session.reset_cookies()

        log("[2/3] Waiting for ShortXLinks' final page...")
        started = time.monotonic()
        deadline = started + timeout
        coarse_done = False

        while True:
            status, headers, body, final_url = session.request("GET", steplink)
            if b'id="go-link"' in body or b"links/go" in body:
                break
            if b"Too Early" not in body:
                raise SystemExit("Unexpected response while waiting for the ShortXLinks page.")

            now = time.monotonic()
            if now >= deadline:
                raise SystemExit("The steplink did not become ready before the timeout.")

            waited = int(now - started)
            remaining = deadline - now

            # Adaptive cadence: if the page exposes a countdown, wait that out
            # once; otherwise poll coarsely at first, then tighten to 1s near
            # the flip so we detect readiness within ~1s instead of ~5s.
            if not coarse_done:
                hint = extract_wait_hint(body.decode("utf-8", "replace"))
                if hint and hint > 2:
                    sleep_for = min(hint - 1, remaining)
                    coarse_done = True
                else:
                    sleep_for = min(2.0 if waited < 12 else 1.0, remaining)
            else:
                sleep_for = min(1.0, remaining)

            log(f"PROGRESS: waited {waited}s")
            if sleep_for > 0:
                time.sleep(sleep_for)

        log(f"      Ready after {int(time.monotonic() - started)}s.")

        form = GoFormParser()
        form.feed(body.decode("utf-8", "replace"))
        if not form.fields:
            raise SystemExit("Could not read the submission form fields.")

        action = urljoin(steplink, form.action or "/links/go")
        post_headers = {
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": "https://shortxlinks.com",
            "Referer": steplink,
        }

        log("[3/3] Fetching destination...")
        status, headers, raw, final_url = session.request(
            "POST",
            action,
            data=urlencode(form.fields).encode("utf-8"),
            headers=post_headers,
        )
        try:
            result = json.loads(raw)
        except json.JSONDecodeError:
            raise SystemExit(f"Server returned non-JSON: {raw[:300]!r}")

        destination = result.get("url")
        if not destination:
            raise SystemExit(f"No destination returned: {result}")

        return destination, result.get("message", "") or ""
    finally:
        session.close()


def main():
    parser = argparse.ArgumentParser(
        description="Resolve a ShortXLinks URL to its final destination."
    )
    parser.add_argument("url", help="ShortXLinks URL, e.g. https://shortxlinks.in/XXXX")
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="Seconds to wait for the ShortXLinks download page (default: 120)",
    )
    args = parser.parse_args()

    destination, message = resolve(args.url, timeout=args.timeout)
    print(f"\nDESTINATION: {destination}", flush=True)
    if message:
        print(f"Server message: {message}", flush=True)


if __name__ == "__main__":
    main()
