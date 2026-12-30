# Any Direct Link + Media Carousel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Endpoint accept a direct download link from any host (not just MediaFire/Pixeldrain), and let users browse the result's images/videos in a fullscreen keyboard-navigable carousel.

**Architecture:** Keep the existing MediaFire/Pixeldrain page resolvers; add a generic "treat the URL as a direct link" branch for every other host. Because the server now fetches arbitrary URLs, add a best-effort SSRF guard (block non-public addresses) on the initial fetch and every redirect hop, with an opt-out toggle for localhost/LAN and tests. The carousel is pure frontend in `endpoint.html`.

**Tech Stack:** Python 3 standard library only (`http.server`, `urllib`, `ipaddress`); `unittest` for tests; vanilla HTML/CSS/JS (no frameworks, no build step).

**Spec:** `docs/superpowers/specs/2026-12-30-any-link-and-carousel-design.md`

## Global Constraints

- **Standard library only.** No new pip dependencies in app code or tests.
- **Tests use `unittest`** and run with `python3 -m unittest discover -s tests` (pytest is not installed).
- **Keep existing caps:** `MAX_DOWNLOAD_BYTES` (5 GB) and the 60s connect timeout in `_download`.
- **Commit messages:** no Claude Code attribution of any kind (per `~/.claude/CLAUDE.md`).
- **SSRF opt-out:** a module flag `endpoint_jobs.ALLOW_PRIVATE_HOSTS`, seeded from env `ENDPOINT_ALLOW_PRIVATE_HOSTS`, read at call time so tests can set it.

## Review Focus

- **Redirect to an internal host** — a public URL that 3xx-redirects to `169.254.169.254` / `127.0.0.1` / `10.x` must be refused mid-download, not followed. (Task 2)
- **Direct link to a single non-archive media file** (e.g. a `.mp4` URL) — must download and appear as one previewable media item, not error. (Task 2)
- **URL with no filename in the path and no `Content-Disposition`** — filename must fall back to `"download"` rather than empty/crash. (Task 2)
- **Carousel with exactly one media item** — prev/next must be hidden/no-op, not wrap onto itself confusingly. (Task 4, manual)
- **Navigating away from a playing video** — the video must pause so audio doesn't continue under the next item. (Task 4, manual)

---

### Task 1: SSRF guard in `endpoint_jobs.py`

**Files:**
- Modify: `endpoint_jobs.py` (add imports + `ALLOW_PRIVATE_HOSTS` + `assert_public_host`)
- Test: `tests/test_endpoint.py` (new `SsrfGuardTests`)

**Interfaces:**
- Produces: `endpoint_jobs.assert_public_host(host: str) -> None` — raises `OSError` if `host` resolves to a non-public address, unless `endpoint_jobs.ALLOW_PRIVATE_HOSTS` is truthy. Empty/unresolvable host returns without raising (the real connection surfaces its own error). Logic is the same as the deleted `resolver_common.assert_public_host`.
- Produces: `endpoint_jobs.ALLOW_PRIVATE_HOSTS: bool`.

- [ ] **Step 1: Write the failing test**

```python
class SsrfGuardTests(unittest.TestCase):
    def setUp(self):
        self.old = endpoint_jobs.ALLOW_PRIVATE_HOSTS
        endpoint_jobs.ALLOW_PRIVATE_HOSTS = False
    def tearDown(self):
        endpoint_jobs.ALLOW_PRIVATE_HOSTS = self.old

    def test_blocks_loopback_and_private_and_metadata(self):
        for host in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1"):
            with self.assertRaises(OSError):
                endpoint_jobs.assert_public_host(host)

    def test_allows_public_literal_ip(self):
        endpoint_jobs.assert_public_host("93.184.216.34")  # no raise

    def test_toggle_disables_guard(self):
        endpoint_jobs.ALLOW_PRIVATE_HOSTS = True
        endpoint_jobs.assert_public_host("127.0.0.1")  # no raise
```

- [ ] **Step 2: Run to verify it fails**

Run: `python3 -m unittest tests.test_endpoint.SsrfGuardTests -v`
Expected: FAIL (`assert_public_host` / `ALLOW_PRIVATE_HOSTS` not defined).

- [ ] **Step 3: Implement the guard in `endpoint_jobs.py`**

Add `import ipaddress`, `import socket`. Add `ALLOW_PRIVATE_HOSTS = bool(os.environ.get("ENDPOINT_ALLOW_PRIVATE_HOSTS"))`. Implement `assert_public_host(host)` reading the module flag at call time: if flag truthy or host falsy, return; `socket.getaddrinfo(host, None)` (on `OSError`, return and let the real connection fail); raise `OSError` if any resolved `ipaddress.ip_address` is `is_private`, `is_loopback`, `is_link_local`, `is_multicast`, `is_reserved`, or `is_unspecified`. (Literal IPs resolve without network DNS.)

- [ ] **Step 4: Run to verify it passes**

Run: `python3 -m unittest tests.test_endpoint.SsrfGuardTests -v`
Expected: PASS.

- [ ] **Step 5: Commit** (`git add endpoint_jobs.py tests/test_endpoint.py && git commit`).

---

### Task 2: Generic direct-link download + guarded fetches in `endpoint_jobs.py`

**Files:**
- Modify: `endpoint_jobs.py` — `_run_job` (else branch), `_RedirectGuard.redirect_request`, `_download` (initial-host guard + host-agnostic error text), add `_name_from_url`
- Modify: `tests/test_endpoint.py` — `JobFlowTests.setUp/tearDown` set `ALLOW_PRIVATE_HOSTS`; add generic-link, single-file, and redirect-block tests

**Interfaces:**
- Consumes: `assert_public_host` and `ALLOW_PRIVATE_HOSTS` (Task 1).
- Produces: `_run_job` resolves MediaFire/Pixeldrain hosts as before and treats every other host as a direct link `{download_url: url, filename: _name_from_url(url), size: 0}`; `assert_public_host` is enforced on the initial URL host and on every redirect target.

- [ ] **Step 1: Write the failing tests**

Add to `JobFlowTests` (these reuse the existing loopback `_FixtureHandler`, so the class must allow private hosts — see Step 3):

```python
def test_direct_link_any_host_downloads(self):
    # No mediafire mock: 127.0.0.1 is neither MediaFire nor Pixeldrain,
    # so this exercises the generic direct-link branch end to end.
    job = endpoint_jobs.create_job(self.download_url)  # serves sample.zip
    snap = self._wait_for(job, ("ready", "error"))
    self.assertEqual(snap["phase"], "ready", snap.get("error"))
    names = {f["name"] for f in snap["files"]}
    self.assertIn("cover.png", names)
    endpoint_jobs.delete_job(job.id)

def test_direct_link_single_non_archive_file(self):
    job = endpoint_jobs.create_job(self.png_url)  # serves the 1x1 PNG, not a zip
    snap = self._wait_for(job, ("ready", "error"))
    self.assertEqual(snap["phase"], "ready", snap.get("error"))
    self.assertEqual(len(snap["files"]), 1)
    self.assertEqual(snap["files"][0]["kind"], "image")
    endpoint_jobs.delete_job(job.id)
```

Add a `SsrfJobTests` (guard ON) proving a private initial host is refused:

```python
def test_private_host_job_errors(self):
    endpoint_jobs.ALLOW_PRIVATE_HOSTS = False
    job = endpoint_jobs.create_job("http://127.0.0.1:9/whatever.bin")
    snap = self._wait_for(job, ("ready", "error"))
    self.assertEqual(snap["phase"], "error")
```

(A redirect-to-private case is covered by the same `assert_public_host` call inside `_RedirectGuard`; assert the error path via a fixture route that 302s to `http://169.254.169.254/` and expect phase `error`.)

- [ ] **Step 2: Run to verify they fail**

Run: `python3 -m unittest tests.test_endpoint.JobFlowTests -v`
Expected: FAIL (generic branch raises "accepts MediaFire or Pixeldrain", or guard not wired).

- [ ] **Step 3: Implement**

- `_name_from_url(url)`: unquote the last non-empty path segment, else `"download"`.
- `_run_job`: keep the MediaFire and Pixeldrain branches; replace the `else: raise ...` with the generic dict above. Before dispatch, call `assert_public_host(host)` on the submitted URL's host.
- `_RedirectGuard.redirect_request`: replace the `_is_download_host` allowlist check with `assert_public_host(host)` (raise `mediafire.ResolveError` with a host-agnostic message if it raises). Remove `_is_download_host`.
- `_download`: make the `HTTPError`/`URLError` messages host-agnostic ("the download link" / "the file host" instead of "MediaFire").
- `tests/test_endpoint.py`: in `JobFlowTests.setUp` set `endpoint_jobs.ALLOW_PRIVATE_HOSTS = True` (restore prior value in `tearDown`); extend `_FixtureHandler` with a `/cover.png` route (PNG bytes, `Content-Type image/png`) exposed as `cls.png_url`, and a `/redir-private` route returning 302 → `http://169.254.169.254/`.

- [ ] **Step 4: Run to verify they pass**

Run: `python3 -m unittest tests.test_endpoint -v`
Expected: PASS (all classes, including the pre-existing `test_download_unpack_manifest`).

- [ ] **Step 5: Commit**.

---

### Task 3: Drop the host allowlist in `endpoint-server.py`

**Files:**
- Modify: `endpoint-server.py` — `normalize_url`
- Test: `tests/test_endpoint.py` (new `NormalizeUrlTests`)

**Interfaces:**
- Produces: `normalize_url(raw)` accepts any `http`/`https` URL with a hostname; still rejects empty/blank and non-`http(s)` schemes. No host allowlist.

- [ ] **Step 1: Write the failing test** (load the hyphenated module via importlib):

```python
import importlib.util
_spec = importlib.util.spec_from_file_location(
    "endpoint_server", ROOT / "endpoint-server.py")
endpoint_server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(endpoint_server)

class NormalizeUrlTests(unittest.TestCase):
    def test_accepts_any_http_host(self):
        self.assertEqual(
            endpoint_server.normalize_url("https://example.com/a.zip"),
            "https://example.com/a.zip")
    def test_adds_scheme(self):
        self.assertTrue(
            endpoint_server.normalize_url("example.com/a.zip").startswith("https://"))
    def test_rejects_blank(self):
        with self.assertRaises(ValueError):
            endpoint_server.normalize_url("   ")
    def test_rejects_non_http_scheme(self):
        with self.assertRaises(ValueError):
            endpoint_server.normalize_url("ftp://example.com/a")
```

- [ ] **Step 2: Run to verify it fails**

Run: `python3 -m unittest tests.test_endpoint.NormalizeUrlTests -v`
Expected: FAIL (`test_accepts_any_http_host` raises "accepts MediaFire or Pixeldrain").

- [ ] **Step 3: Implement** — in `normalize_url`, remove the `mediafire.is_mediafire_host / pixeldrain.is_pixeldrain_host` block; keep the blank check, scheme-prepend, and the `scheme in {http,https} and hostname` validation. Update the blank-input message to be host-agnostic ("Paste a download link first.").

- [ ] **Step 4: Run to verify it passes**

Run: `python3 -m unittest tests.test_endpoint.NormalizeUrlTests -v`
Expected: PASS.

- [ ] **Step 5: Commit**.

---

### Task 4: Frontend — any-link copy + media carousel in `endpoint.html`

**Files:**
- Modify: `endpoint.html` — `normalizeUrl`, header/placeholder/hint copy, add viewer markup + CSS + JS

**Interfaces:**
- Consumes: the existing `showReady`/`addFigure` render path and the `/api/jobs/<id>/files/<i>` URLs (already Range-capable).

- [ ] **Step 1: Relax `normalizeUrl` + update copy**
  - Remove the `mediafire.com`/`pixeldrain.com` check; accept any `http(s)` URL (keep the scheme-prepend and `new URL(...)` validity check).
  - Update `.lede`, the input `placeholder`, and `.hint` to say a direct download link from any host works (MediaFire/Pixeldrain pages also work).

- [ ] **Step 2: Add the viewer**
  - As the gallery renders, collect media items (image+video, in order) and give each `figure` a click handler opening the viewer at its index (store the index on the element).
  - Add a hidden overlay element: `role="dialog"`, `aria-modal="true"`, dark backdrop, centered stage, caption (`name · i / n`), `‹`/`›` buttons, `×` close. Style with existing CSS variables; image capped to ~`90vw/90vh`.
  - `open(i)` renders item `i` (img, or video with `controls preload=metadata playsinline`, no autoplay); `‹`/`›` go prev/next wrapping at the ends; hide `‹`/`›` when only one media item.
  - Keyboard (listener added on open, removed on close): `ArrowLeft`/`ArrowRight` navigate, `Escape` closes. Backdrop click and `×` close.
  - On every navigation/close, pause and reset any `<video>` in the stage before showing the next item; on close, return focus to the thumbnail that opened it.

- [ ] **Step 3: Manual verification** — run the server and exercise it in the browser pane:

Run: `python3 endpoint-server.py --no-browser` (then open the printed URL in the browser pane). Fetch a direct link to an image-containing zip (or use a local fixture) and check, as a checklist:
  - Clicking a thumbnail opens the fullscreen viewer on that item.
  - `←`/`→` move through all images and videos and wrap at the ends; caption index updates.
  - A playing video pauses when you navigate to the next/prev item or close.
  - `Esc`, the `×`, and a backdrop click all close; focus returns to the thumbnail.
  - With a single media item, `‹`/`›` are hidden.
  - An all-"other" (no media) result shows no viewer and the gallery stays hidden (unchanged behavior).

- [ ] **Step 4: Commit**.

---

## Notes for the executor

- There is no JS test harness and the project is deliberately zero-dependency; the carousel (Task 4) is verified manually per the checklist, not with an added JS framework.
- Run the whole suite at the end: `python3 -m unittest discover -s tests -v` — everything green, including the pre-existing MediaFire/Pixeldrain/archive tests.
