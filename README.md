---
title: Link Resolver
emoji: 🔗
colorFrom: orange
colorTo: pink
sdk: docker
app_port: 7860
pinned: false
---

# Link Resolver

A small self-hosted tool that takes a link and follows it to its final
destination. It picks a resolver by host: a dedicated flow for supported
services, or a generic redirect-follower for everything else, and streams
progress to the page while it works.

## Run locally

```bash
python3 shortxlinks-bypass-server.py
```

Opens `http://127.0.0.1:8765/` in your browser. No dependencies — Python 3
standard library only.

## Deploy (Hugging Face Spaces, Docker)

1. Create a new Space, choose **Docker** as the SDK (blank template).
2. Upload every file in this folder, including `Dockerfile` and this
   `README.md` (its front matter configures the Space).
3. The Space builds and serves on port `7860` automatically.

The same `Dockerfile` works on any container host (Zeabur, Render, Koyeb,
Fly.io): those inject `$PORT`, which the server honours over the default.

## Architecture

- `resolve.py` — dispatcher; routes a URL to a resolver by host, with a
  generic fallback. Register a new provider here.
- `resolver_common.py` — shared keep-alive HTTP client + a basic SSRF guard
  that blocks fetches to private/loopback/link-local/reserved addresses.
- `shortxlinks_resolver.py`, `shortest_resolver.py` — dedicated flows.
- `generic_resolver.py` — follows 3xx / meta-refresh / simple JS redirects.
- `shortxlinks-bypass-server.py` — serves the page and streams progress.

## Note on a public deployment

A public instance is reachable by anyone with the URL and will fetch
arbitrary links server-side. The SSRF guard blocks non-public targets, but
if you don't want it open to the world, set the Space to **private** in its
settings.
