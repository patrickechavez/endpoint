---
title: Endpoint
emoji: 🔗
colorFrom: orange
colorTo: pink
sdk: docker
app_port: 7860
pinned: false
---

# Endpoint

A small self-hosted tool that takes a link and follows it to its final
destination (its real *endpoint*). It picks a resolver by host: a dedicated
flow for supported services, or a generic redirect-follower for everything
else, and streams progress to the page while it works.

## Run locally

```bash
python3 endpoint-server.py
```

Opens `http://127.0.0.1:8765/` in your browser. No dependencies — Python 3
standard library only.

## Deploy (any Docker host)

The `Dockerfile` is portable and needs no changes. Container hosts inject
`$PORT`, which the server honours over its default; it binds `0.0.0.0` and
runs headless when deployed.

On **Koyeb** (free tier): Create Service → GitHub → pick this repo → it
auto-detects the `Dockerfile` and builds. The service gets a public
`*.koyeb.app` URL. The same image also runs on Render, Fly.io, Sealos, etc.

(The YAML front matter above is Hugging Face Spaces metadata — harmless and
ignored on other hosts.)

## Architecture

- `resolve.py` — dispatcher; routes a URL to a resolver by host, with a
  generic fallback. Register a new provider here.
- `resolver_common.py` — shared keep-alive HTTP client + a basic SSRF guard
  that blocks fetches to private/loopback/link-local/reserved addresses.
- `shortxlinks_resolver.py`, `shortest_resolver.py` — dedicated flows.
- `generic_resolver.py` — follows 3xx / meta-refresh / simple JS redirects.
- `endpoint-server.py` — serves the page and streams progress.

## Note on a public deployment

A public instance is reachable by anyone with the URL and will fetch
arbitrary links server-side. The SSRF guard blocks non-public targets, but
if you don't want it open to the world, keep the GitHub repo private and
restrict or password-protect the running service.
