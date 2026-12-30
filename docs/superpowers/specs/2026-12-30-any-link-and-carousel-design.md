# Endpoint: accept any direct download link + media carousel

Date: 2026-12-30
Status: proposed (awaiting approval)

## Intent / why

Two changes to Endpoint:

1. **Accept any direct download link**, from any host — not just MediaFire
   and Pixeldrain. A direct link just starts downloading, with no CAPTCHA or
   ad-gate in the way, so there is nothing to "resolve." Restricting the host
   list adds no safety and only turns away working links.
2. **Media carousel (lightbox).** Tapping an image or video in the result
   gallery opens it fullscreen; the left/right arrow keys move to the previous
   / next media item. This makes a multi-file archive (e.g. a photo set)
   actually browsable instead of a wall of thumbnails.
3. **Gofile folder support.** A `gofile.io/d/<id>` link is a *folder* of files,
   not one download. A dedicated resolver expands it into its files via
   Gofile's API and displays the images/videos like any other result —
   accepted in the same input box (no separate tab).

## Goals

- Any valid `http(s)` URL is accepted and downloaded as a direct link.
- MediaFire and Pixeldrain *page* URLs keep resolving as they do today
  (additive — a MediaFire file page still works).
- Clicking any image/video opens a fullscreen viewer; `←` / `→` navigate the
  full set of media items; `Esc`, backdrop click, and a close button dismiss.
- Videos behave in the viewer: controls, no autoplay, pause when navigated
  away from.

## Non-goals

- No per-host page resolver registry (the deleted `resolve.py` world). Page
  resolving hits CAPTCHAs/ad-gates/Cloudflare and is explicitly out.
- No gate/CAPTCHA bypassing.
- No downloading to the user's machine (unchanged: files stay on the
  temporary server and are streamed for preview).

## Approaches considered

- **A — Full per-host resolver registry + generic fallback** (revive the
  deleted design). Rejected by you: resolving arbitrary *pages* runs into
  CAPTCHAs, which direct links avoid entirely.
- **B — Generic-first redirect follower.** Doesn't help file-host pages that
  need an API call; not what's wanted.
- **C — Accept any direct link; keep MediaFire/Pixeldrain resolvers (chosen).**
  Direct links stream as-is; the two existing page resolvers stay as a bonus.
  Smallest change, no gate problem, delivers "any site" for direct links.

## Design

### 1. Accept any direct link

**Server — `endpoint-server.py` `normalize_url`:**
- Drop the MediaFire/Pixeldrain host check. Keep: non-empty, add `https://`
  if no scheme, require `http`/`https` scheme and a hostname. Reject anything
  else with a generic message.

**Server — `endpoint_jobs.py` `_run_job`:**
- Dispatch stays for the two known hosts (MediaFire → `mediafire.resolve`,
  Pixeldrain → `pixeldrain.resolve`). **New else branch:** treat the URL as a
  direct link — `info = {download_url: url, filename: <name from URL path>,
  size: 0}` — the same shape MediaFire already uses for its `downloadNNNN`
  hosts. The filename is refined from `Content-Disposition` during download
  (already handled in `_download`).

**Client — `endpoint.html` `normalizeUrl`:**
- Drop the two-host check; accept any `http(s)` URL. Update the placeholder
  and copy ("Paste a direct download link — MediaFire and Pixeldrain pages
  also work").

**Error messages:** `_download` currently hardcodes "MediaFire" in its error
text; make those host-agnostic ("the download link", "the file host").

### 2. SSRF guard (builder's call: best-effort by default)

Because the server now fetches arbitrary URLs server-side, add a public-host
check so it can't be pointed at internal/loopback/link-local/metadata
addresses:

- Restore a small `assert_public_host(host)` (block `is_private`,
  `is_loopback`, `is_link_local`, `is_reserved`, `is_multicast`,
  `is_unspecified` — covers cloud metadata `169.254.169.254`). The deleted
  `resolver_common.py` already contains exactly this function.
- Replace the host **allowlist** in `_RedirectGuard` (`_is_download_host`)
  with this public-host check, so redirects to *any public* host are allowed
  but internal ones are refused — enforced on every hop.
- Keep the existing `MAX_DOWNLOAD_BYTES` (5 GB) and 60s connect timeout.

This is best-effort (it has a known DNS-rebinding gap and does not pin the
resolved IP). That is sufficient for localhost / trusted-network use. **If
Endpoint is ever exposed on the public internet**, a follow-up should add
rebinding-safe connection pinning and stricter caps. Left as a follow-up
rather than built now.

### 3. Media carousel (frontend only, `endpoint.html`)

No backend change — files are already served with HTTP Range support, which
video seeking needs.

- Build an ordered list of media items (images + videos, in gallery order) as
  the gallery renders. Each `figure` gets a click handler that opens the
  viewer at its index.
- **Viewer overlay** (`role="dialog"`, `aria-modal`): fixed full-screen,
  dark backdrop, the current media centered and large, a caption showing
  `name · (index / count)`, on-screen `‹ ›` buttons, and a `×` close.
- **Keyboard:** `←` / `→` previous/next (wrap around at the ends), `Esc`
  closes. Focus is trapped in the dialog while open; closing returns focus to
  the thumbnail that opened it.
- **Images:** shown at natural size, capped to the viewport (`max-width`/
  `max-height: ~90v*`), centered.
- **Videos:** `controls`, `preload="metadata"`, `playsinline`, **no
  autoplay**; navigating away pauses the current video.
- Also close on backdrop click; `‹ ›` hidden/no-op when there is only one
  media item.

Rough layout:

```
┌───────────────────────────────── ✕ ┐
│                                     │
│  ‹        [ image / video ]       › │
│                                     │
│          photo_03.jpg · 3 / 12      │
└─────────────────────────────────────┘
   (dark translucent backdrop; click to close)
```

## What's left to the builder

- Exact styling of the viewer (reuse existing CSS variables/tokens).
- Whether `←/→` wrap or clamp at the ends (design says wrap; trivial to flip).
- Touch swipe is optional, not required for this change.

## Files touched

- `endpoint-server.py` — `normalize_url`.
- `endpoint_jobs.py` — `_run_job` else-branch, `_RedirectGuard`,
  `assert_public_host`, generic error text.
- `endpoint.html` — `normalizeUrl`, copy, the viewer markup/CSS/JS.
- (maybe) a tiny shared SSRF helper, or inline in `endpoint_jobs.py`.
