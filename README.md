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

A small private staging tool with three tabs. Whatever you paste, Endpoint
does the work **on the server** and previews images and videos in the page —
nothing is downloaded to your own machine.

- **Bypass** — paste a locked or shortened link; Endpoint resolves it to the
  final URL using its own resolvers first (`POST /api/bypass`), falling back
  to a configured external bypass service for gates it cannot pass.
- **Download** — paste **any direct download link** (from any host); it is
  streamed to the server, archives are unpacked, and media is shown. MediaFire
  and Pixeldrain *page* links are resolved to a direct link for you.
- **Video** — paste a page's **HTML** (or load an `.html` file); Endpoint
  lists **every http(s) URL** it finds (DOM attributes + a raw scan), marks the
  video links playable, and plays them in your browser — hls.js handles HLS
  (`.m3u8`) in Firefox/Chrome, native in Safari; plain `<video>` handles
  `.mp4`/`.webm`/`.mov`. A ▶ Play button on any link lets you try it as a
  video even when it has no file extension. Runs entirely client-side (no
  server fetch), so it works for pages only your browser can reach; it does
  not run JavaScript, so paste the already-rendered HTML. Playback can still
  fail on hotlink/token-protected hosts.
  Pornph player iframes (`player2.pornph.com/pornph/<code>`) are expanded to
  their HLS stream (`https://cdn2.pornph.com/<code>/master.m3u8`) and played
  with hls.js; the code's base64 label is shown as the item name.
  Hovering/focusing an HLS item (and the first result automatically) prefetches
  its manifest + first segment into the browser cache, so clicking starts
  playback from cache; only one prefetch runs at a time.

Supported hosts for the Download tab:

- **Any direct link** — any `http(s)` URL is fetched as-is and previewed.
- **Pixeldrain** — `https://pixeldrain.com/u/<id>`; the public JSON info
  endpoint returns name/size and `https://pixeldrain.com/api/file/<id>` is
  the direct, range-capable download URL. No page scraping, no captcha.
- **MediaFire** — a page link or the generated
  `downloadNNNN.mediafire.com/...` direct link (see the note below).

The **Bypass** tab revives the pluggable resolver registry (`resolve.py`):
plain redirect shorteners and `<meta refresh>` / JS redirects via
`generic_resolver.py`, plus dedicated resolvers for shorte.st
(`shortest_resolver.py`) and ShortXLinks (`shortxlinks_resolver.py`).
CAPTCHA / Cloudflare / ad-gate pages are **reported, not bypassed** — set
`ENDPOINT_BYPASS_API` to hand those to an external service instead.

`vplink.in` has its own dedicated module (`vplink_resolver.py`). It follows
the first hops (vplink → `pipefitter.in`/`jobskiki.in` study page → farm
article) and then stops with an explanation: the farm page unlocks only after
a real ad-iframe click sets its engagement cookie, a 15-second timer, and a
Cloudflare Turnstile check back on vplink.in. The resolver does not fake the
ad click or solve the Turnstile — use a browser, or configure
`ENDPOINT_BYPASS_API`.

## Run locally

```bash
python3 endpoint-server.py
```

Opens `http://127.0.0.1:8765/` in your browser. Python 3.10+; archives need
`bsdtar` (`libarchive-tools` on Linux, built in on macOS).

## How a job works

1. `POST /api/jobs` with `{"url": "..."}` → a background job starts.
2. The host's API gives a direct link: Pixeldrain via its JSON info
   endpoint (`pixeldrain.py`), MediaFire via `file/get_links`
   (`mediafire.py`). A `downloadNNNN.mediafire.com/...` link is used as-is.
3. The file is streamed to `<work>/<job-id>/download.bin` while
   `GET /api/jobs/<id>` reports progress.
4. Archives are unpacked with `bsdtar` (`archive_safe.py`); links, `..`
   paths, absolute paths and oversized archives are refused.
5. If the archive is password-protected, the job pauses at
   `needs_password` and the page asks for it. `POST
   /api/jobs/<id>/password` with `{"password": "..."}` retries extraction
   (AES ZIP and RAR passwords both go through bsdtar's `--passphrase`).
   A wrong password re-prompts; after 10 attempts the job fails.
6. `GET /api/jobs/<id>` returns a manifest of files; the page shows images
   in a gallery and videos in a player via
   `GET /api/jobs/<id>/files/<index>` (HTTP Range is supported for seeking).
7. `DELETE /api/jobs/<id>` removes a job, and jobs expire automatically.

## Environment

- `ENDPOINT_WORK_DIR` — temp root (default: system temp `/endpoint-jobs`)
- `ENDPOINT_TTL_SECONDS` — job lifetime (default: 21600 = 6 hours)
- `ENDPOINT_MAX_DOWNLOAD_BYTES` — download cap (default: 5 GiB)
- `ENDPOINT_DISK_MARGIN_BYTES` — free space always kept on the staging volume; a
  download is refused up front, or aborted mid-stream, before eating into it
  (default: 512 MiB)
- `ENDPOINT_MAX_TOTAL_BYTES` — cap on total bytes staged across all jobs; when
  exceeded, the oldest finished jobs are evicted first instead of waiting out the
  TTL (default: 0 = no cap)
- `ENDPOINT_MAX_EXTRACTED_BYTES`, `ENDPOINT_MAX_ENTRIES` (in `archive_safe.py`)
- `HOST`, `PORT` — bind address; `PORT` wins over the default 8765
- `ENDPOINT_PROXY` — route all outbound fetches through an `http://host:port`
  proxy, so region/ISP-blocked hosts (e.g. Gofile, Bunkr) become reachable
  **from the server**. Standard `HTTP_PROXY` / `HTTPS_PROXY` are honored too.
  stdlib urllib speaks HTTP/HTTPS proxies only, not SOCKS.
- `ENDPOINT_ALLOW_PRIVATE_HOSTS` — set to disable the SSRF guard so the server
  may fetch loopback/LAN addresses (localhost-only use and the test suite).
- `ENDPOINT_BYPASS_API` — external bypass service for the Bypass tab. Either
  contains the literal `{url}` (url-encoded link substituted) or the link is
  appended as `?url=`. `ENDPOINT_BYPASS_KEY` sets an optional bearer token.

## Notes and limits

- **MediaFire's file page is behind Cloudflare.** Its public API still
  answers `file/get_info`, but `direct_download` is refused for some files
  ("Insufficient Permissions", e.g. `/file_premium/` links). When that
  happens Endpoint says so: paste the generated download link
  (`downloadNNNN.mediafire.com/...`) instead of the page URL.
- **Pixeldrain is the simpler host.** Its API answers directly, but free
  downloads are rate/transfer limited and some files report an
  `availability` error — Endpoint surfaces that message.
- **Blocked hosts.** Endpoint fetches server-side, so access depends on the
  *server's* network, not your browser. A browser-only VPN won't help; a
  system VPN or `ENDPOINT_PROXY` will, and running Endpoint on a VPS in an
  unblocked region solves it outright.
- **SSRF guard.** Since the Download tab accepts any URL, the server refuses
  to fetch non-public addresses (loopback, private, link-local incl. cloud
  metadata) on the initial request and every redirect hop. It is best-effort
  (no DNS-rebinding pinning); harden it before exposing a public instance.
- Deploy only behind auth or on a private network. A public instance is an
  open download sink: anyone who can reach it can make it fetch large files.
- Only download files you have the right to download. You are responsible
  for what you stage.
- Untrusted archives: entries are validated before extraction, but the
  extracted media is still untrusted content — served with `nosniff`, never
  as HTML/SVG, and only images/video are shown inline.

## Deploy (any Docker host)

The `Dockerfile` is portable: it installs `libarchive-tools` and copies the
app. Container hosts inject `$PORT`, which the server honours over its
default; it binds `0.0.0.0` and runs headless when deployed.

## Hosted free tiers

Free-tier card/KYC rules change often — **check the provider's current pricing
before relying on any of this.**

- **Hugging Face Spaces** — this repo is preconfigured for it (the README
  front-matter + `app_port: 7860`). **However, Docker Spaces now require a paid
  PRO plan;** only *Static* Spaces are free, and Static cannot run this server.
  Use HF only if you have PRO. (To deploy there: New Space → SDK **Docker**,
  then `git remote add space https://huggingface.co/spaces/<you>/<name>` and
  `git push space main`.)
- **No-card free tiers that can run a Docker/Python server:** **Render** and
  **Railway** are the most-cited — free tiers exist, though instances may sleep
  when idle and wake on the next request. **Back4app Containers** also
  advertises a no-card free tier. **Fly.io** and **Koyeb** usually ask for a
  card. All of these read the `Dockerfile` directly; hosts inject `$PORT`,
  which the server honours.
- **Your own machine or a VPS** — simplest for full control and privacy.

Set env vars (`ENDPOINT_PROXY`, `ENDPOINT_TTL_SECONDS`, `ENDPOINT_BYPASS_API`)
in the provider's dashboard.

> **Cautions for any hosted instance:** it's an open download/stream endpoint —
> keep it **private** or put authentication in front, since anyone who can reach
> it can make it fetch arbitrary URLs. Streaming video also burns bandwidth
> fast, and free tiers have monthly caps that can suspend the service.

## Layout

- `mediafire.py`, `pixeldrain.py` — turn a host link into a download URL
- `resolve.py` — Bypass-tab resolver registry (host → resolver, fallback)
- `generic_resolver.py`, `shortest_resolver.py`, `shortxlinks_resolver.py`,
  `vplink_resolver.py`, `resolver_common.py` — bypass resolvers + plumbing
- `bypass_external.py` — optional external bypass fallback
- `archive_safe.py` — safe listing/extraction with bsdtar
- `endpoint_jobs.py` — job state, download, bypass, proxy, SSRF guard,
  manifest, expiry
- `endpoint-server.py` — HTTP API + Range file serving + page
- `endpoint.html` — the page (tabs + gallery + media carousel + video finder)
- `tests/` — offline unit tests (local HTTP fixture, sample zip)
