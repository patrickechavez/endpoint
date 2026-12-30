# vplink.in in the Bypass tab

_Added 2026-12-31_

Endpoint now recognizes `vplink.in` links in the **Bypass** tab. The resolver
follows the redirect hops, then stops at vplink's ad-farm gate with a clear
explanation instead of returning the farm article as if it were the destination.

It does **not** fake the ad click and does **not** solve the Turnstile.

## The vplink chain

1. `https://vplink.in/<code>` — a small "Please Wait.. Opening Link" page,
   whose script does:

   ```js
   window.location.href = "https:\/\/pipefitter.in\/studyinsurances\/studyeducations\/?insurancesstudy=<code>&uiso=28918";
   ```

   (The slashes are JSON-escaped — `generic_resolver` now unescapes `\/`.)

2. The `studyeducations` page does another JavaScript redirect to a random
   `pipefitter.in` article (later rebranded to `jobskiki.in`).

3. The farm article shows a full-screen `#gcont` overlay. A monitor checks
   `document.activeElement.tagName === "IFRAME"` — i.e. the user has clicked
   inside an ad iframe. When that happens the page sets an engagement cookie
   (`adcadg=…`), waits 15 seconds, then reveals its Continue/Get Link button.
   A Google **rewarded ad** flow also grants `adcadg` after the ad is watched.

4. Control returns to `vplink.in`, which asks for a **Cloudflare Turnstile**
   check. Only after that does the real destination link appear.

## What Endpoint does

`vplink_resolver.py` (registered for `vplink.in`, `pipefitter.in`,
`jobskiki.in` in `resolve.py`):

- opens the link with `KeepAliveSession`;
- follows the JS/meta redirect hops (up to 5) via
  `generic_resolver._find_client_redirect`;
- if Cloudflare answers with a challenge (`cf-mitigated: challenge` header or
  a "Just a moment…" body), reports that the link needs a real browser;
- when the chain reaches a `pipefitter.in` / `jobskiki.in` page (or a page
  carrying the gate markers `adcadg`, `ggd-container`, `continueBtn`, …),
  raises a `SystemExit` with the gate explanation.

Live output for `https://vplink.in/y6wO`:

```
PROGRESS: hop 1 -> vplink.in/y6wO
PROGRESS: hop 2 -> pipefitter.in/studyinsurances/studyeducations/
vplink.in stops at its ad-farm gate: the page only unlocks after an ad
iframe gets a real click (engagement cookie), a 15-second timer, then a
Cloudflare Turnstile check on vplink.in. Endpoint's HTTP resolver cannot
pass that (no ad click, no Turnstile). Open the link in a browser, or
configure ENDPOINT_BYPASS_API to use an external bypass service.
```

### Challenge detection

`_is_challenge()` looks for:

- the `cf-mitigated: challenge` response header, or
- body text: `just a moment`, `checking your browser`, `cf-browser-verification`.

It deliberately does **not** use `challenge-platform` as a marker — the
normal (non-challenge) Cloudflare pages also load
`/cdn-cgi/challenge-platform/...` scripts.

## Using an external bypass service

The existing fallback still works: when our resolver fails/stops at a gate,
`endpoint_jobs._run_bypass` tries the configured service first.

```bash
export ENDPOINT_BYPASS_API='https://example-service/bypass?url={url}'
# or a template without {url}: the link is appended as ?url=<encoded>
export ENDPOINT_BYPASS_KEY='optional bearer token'
```

With nothing configured, the Bypass tab simply reports the gate message above.

## Files

| File | Change |
|---|---|
| `vplink_resolver.py` | new: hop follower + gate/challenge report |
| `resolve.py` | register `vplink.in`, `pipefitter.in`, `jobskiki.in` |
| `generic_resolver.py` | unescape `\/` in JS/meta redirects; add vplink hosts to `_KNOWN_GATES` |
| `endpoint.html` | Bypass placeholder now includes `https://vplink.in/…` |
| `README.md` | vplink paragraph in the Bypass section |
| `tests/test_endpoint.py` | registry, escaped-redirect and challenge-detector tests |

## Tests

```bash
python3 -m unittest discover -s tests
# Ran 30 tests — OK
```

Covered:

- `pick_resolver("vplink.in")` and `pick_resolver("pipefitter.in")` return
  `vplink_resolver.resolve`;
- `_find_client_redirect()` unescapes `https:\/\/pipefitter.in\/x` to
  `https://pipefitter.in/x`;
- the challenge detector accepts `cf-mitigated: challenge` and "Just a
  moment…", and ignores `challenge-platform` on a normal page.

## Not done

A real vplink resolution needs a browser that can click an ad iframe (or
watch a rewarded ad), wait out the timer, and pass Cloudflare Turnstile.
That is intentionally left to a real browser / an external bypass service.
