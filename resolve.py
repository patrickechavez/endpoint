#!/usr/bin/env python3
"""Dispatch a link to the right resolver and print its final destination.

Output protocol (one line each, consumed by the server and streamed to the
page): stage/progress lines, then:

    DESTINATION: <final url>
    Server message: <optional note>

Add a new provider by writing a module that exposes
``resolve(url, log=..., **kwargs) -> (destination, message)`` and calling
``register(module.resolve, "host.tld", ...)`` below.
"""

import argparse
from urllib.parse import urlsplit

from resolver_common import log
import generic_resolver
import shortest_resolver
import shortxlinks_resolver
import vplink_resolver


# host (registrable domain) -> resolve(url, log=...) -> (destination, message)
REGISTRY = {}


def register(resolver, *hosts):
    for host in hosts:
        REGISTRY[host.lower()] = resolver


# Dedicated resolvers. Everything else falls back to the generic follower.
register(shortxlinks_resolver.resolve, "shortxlinks.in", "shortxlinks.com")
register(shortest_resolver.resolve, *shortest_resolver.DOMAINS)
register(vplink_resolver.resolve, *vplink_resolver.DOMAINS)


def pick_resolver(host):
    if not host:
        return generic_resolver.resolve
    host = host.lower()
    if host.startswith("www."):
        host = host[4:]
    if host in REGISTRY:
        return REGISTRY[host]
    # Match a parent domain, so sub.shortxlinks.in still routes correctly.
    parts = host.split(".")
    for i in range(len(parts) - 1):
        candidate = ".".join(parts[i:])
        if candidate in REGISTRY:
            return REGISTRY[candidate]
    return generic_resolver.resolve


def main():
    parser = argparse.ArgumentParser(
        description="Resolve a link to its final destination."
    )
    parser.add_argument("url", help="Any http(s) link.")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()

    host = urlsplit(args.url).hostname
    resolver = pick_resolver(host)

    try:
        destination, message = resolver(args.url, log=log, timeout=args.timeout)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - surface any resolver failure cleanly
        raise SystemExit(f"{type(exc).__name__}: {exc}")

    if not destination:
        raise SystemExit("No destination could be resolved.")

    print(f"\nDESTINATION: {destination}", flush=True)
    if message:
        print(f"Server message: {message}", flush=True)


if __name__ == "__main__":
    main()
