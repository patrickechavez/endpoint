#!/usr/bin/env python3
"""Background jobs for Endpoint: download a MediaFire file, unpack, index.

Each job gets its own folder under the temporary work root:

    <work>/<job-id>/download.bin     (removed once an archive is unpacked)
    <work>/<job-id>/files/...        (extracted content)

Jobs expire after ENDPOINT_TTL_SECONDS and are removed from disk.
"""

import os
import queue
import re
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
    install_opener,
)

import bypass_external
import mediafire
import pixeldrain
import resolve as resolve_registry
import resolver_common
from archive_safe import (
    ArchiveError,
    PasswordRequired,
    WrongPassword,
    is_archive,
    safe_extract,
)

WORK_ROOT = Path(
    os.environ.get("ENDPOINT_WORK_DIR")
    or (Path(tempfile.gettempdir()) / "endpoint-jobs")
)
TTL_SECONDS = int(os.environ.get("ENDPOINT_TTL_SECONDS", "21600"))
MAX_DOWNLOAD_BYTES = int(
    os.environ.get("ENDPOINT_MAX_DOWNLOAD_BYTES", str(5 * 1024 ** 3))
)
# Always keep at least this much free on the staging volume; a download is
# refused up front, or aborted mid-stream, before it would eat into this margin.
# Default 512 MiB.
DISK_MARGIN_BYTES = int(
    os.environ.get("ENDPOINT_DISK_MARGIN_BYTES", str(512 * 1024 ** 2))
)
# Cap total bytes staged across all jobs (0 = no cap). When exceeded, the oldest
# finished jobs are evicted first, rather than waiting out the TTL.
MAX_TOTAL_BYTES = int(os.environ.get("ENDPOINT_MAX_TOTAL_BYTES", "0"))
# Re-check free space roughly every this many bytes written during a download.
SPACE_CHECK_EVERY = 64 * 1024 ** 2
CHUNK = 256 * 1024
PASSWORD_WAIT_SECONDS = 900
MAX_PASSWORD_ATTEMPTS = 10
# When set, the SSRF guard is a no-op (localhost/LAN use and the test suite,
# which downloads from a 127.0.0.1 fixture server).
ALLOW_PRIVATE_HOSTS = bool(os.environ.get("ENDPOINT_ALLOW_PRIVATE_HOSTS"))
# Route outbound fetches (downloads + MediaFire/Pixeldrain/Gofile API calls)
# through a proxy so region/ISP-blocked hosts become reachable from the server.
# Accepts an http://host:port proxy (stdlib urllib does not speak SOCKS).
# Falls back to the standard HTTP_PROXY / HTTPS_PROXY environment variables.
PROXY = os.environ.get("ENDPOINT_PROXY", "").strip()
_PROXIES = {"http": PROXY, "https": PROXY} if PROXY else None
if _PROXIES:
    # Make plain urlopen() in the resolver modules honor the proxy too.
    install_opener(build_opener(ProxyHandler(_PROXIES)))


def _opener(*handlers):
    if _PROXIES:
        return build_opener(ProxyHandler(_PROXIES), *handlers)
    return build_opener(*handlers)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".m4v", ".mov", ".ogv", ".mkv"}

_jobs = {}
_jobs_lock = threading.Lock()


class Job:
    def __init__(self, url):
        self.id = secrets.token_urlsafe(12)
        self.url = url
        self.created = time.time()
        self.dir = WORK_ROOT / self.id
        self.lock = threading.Lock()
        self.phase = "queued"
        self.message = "Queued."
        self.error = None
        self.name = ""
        self.downloaded = 0
        self.total = 0
        self.files = []
        self.archive_name = ""
        self.destination = ""
        self.password_attempts = 0
        self.password_queue = queue.Queue()

    def set(self, **fields):
        with self.lock:
            for key, value in fields.items():
                setattr(self, key, value)

    def update_progress(self, downloaded):
        with self.lock:
            self.downloaded = downloaded

    def snapshot(self):
        with self.lock:
            files = [
                {
                    "index": item["index"],
                    "name": item["name"],
                    "size": item["size"],
                    "kind": item["kind"],
                    "url": f"/api/jobs/{self.id}/files/{item['index']}",
                }
                for item in self.files
            ]
            return {
                "id": self.id,
                "phase": self.phase,
                "message": self.message,
                "error": self.error,
                "name": self.name,
                "destination": self.destination,
                "downloaded": self.downloaded,
                "total": self.total,
                "files": files,
                "created": self.created,
                "expires": self.created + TTL_SECONDS,
            }


def assert_public_host(host):
    """Best-effort SSRF guard: refuse non-public addresses.

    A no-op when ALLOW_PRIVATE_HOSTS is set (localhost/LAN use and tests).
    Delegates the address classification to resolver_common.
    """
    if ALLOW_PRIVATE_HOSTS:
        return
    resolver_common.assert_public_host((host or "").lower())


class _RedirectGuard(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = (urlsplit(newurl).hostname or "").lower()
        try:
            assert_public_host(host)
        except OSError as exc:
            raise mediafire.ResolveError(
                "The file host redirected to a non-public address Endpoint refuses to fetch."
            ) from exc
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_FILENAME_STAR = re.compile(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;]+)", re.I)
_FILENAME = re.compile(r'filename\s*=\s*"?([^";]+)"?', re.I)


def _disposition_name(header):
    if not header:
        return ""
    match = _FILENAME_STAR.search(header)
    if match:
        return unquote(match.group(1).strip().strip('"'))
    match = _FILENAME.search(header)
    return match.group(1).strip() if match else ""


def _name_from_url(url):
    name = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    return name or "download"


def _kind_for(name):
    ext = Path(name).suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in VIDEO_EXTENSIONS:
        return "video"
    return "other"


def _free_bytes():
    """Free bytes on the staging volume, or None if it can't be determined."""
    try:
        return shutil.disk_usage(WORK_ROOT).free
    except OSError:
        return None


def _fmt_size(num):
    num = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024


def _assert_space_for(expected):
    """Refuse up front when the staging volume can't hold ``expected`` bytes plus
    the safety margin. A no-op when the size is unknown (<= 0) or free space can't
    be read."""
    if expected <= 0:
        return
    free = _free_bytes()
    if free is not None and free < expected + DISK_MARGIN_BYTES:
        raise mediafire.ResolveError(
            f"Not enough free space on the server: this needs about "
            f"{_fmt_size(expected + DISK_MARGIN_BYTES)}, but only "
            f"{_fmt_size(free)} is free."
        )


def _download(url, dest, job, headers=None, progress_base=0, set_total=True, set_name=True):
    assert_public_host((urlsplit(url).hostname or "").lower())
    opener = _opener(_RedirectGuard())
    req_headers = {"User-Agent": mediafire.USER_AGENT, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    req = Request(url, headers=req_headers)
    written = 0
    try:
        with opener.open(req, timeout=60) as response:
            header_length = response.headers.get("Content-Length")
            if header_length:
                try:
                    expected = int(header_length)
                except ValueError:
                    expected = 0
                if set_total and expected:
                    job.set(total=expected)
                # Refuse before writing a byte if the volume can't hold it.
                _assert_space_for(expected)

            if set_name:
                name = _disposition_name(response.headers.get("Content-Disposition"))
                if name:
                    job.set(name=name)

            next_space_check = SPACE_CHECK_EVERY
            with open(dest, "wb") as out:
                while True:
                    chunk = response.read(CHUNK)
                    if not chunk:
                        break
                    written += len(chunk)
                    if progress_base + written > MAX_DOWNLOAD_BYTES:
                        raise mediafire.ResolveError(
                            "The download is larger than this server's limit."
                        )
                    if written >= next_space_check:
                        next_space_check += SPACE_CHECK_EVERY
                        free = _free_bytes()
                        if free is not None and free < DISK_MARGIN_BYTES:
                            raise mediafire.ResolveError(
                                "The server ran out of disk space while downloading."
                            )
                    out.write(chunk)
                    job.update_progress(progress_base + written)
    except HTTPError as exc:
        raise mediafire.ResolveError(
            f"The file host returned HTTP {exc.code} for the download link."
        ) from exc
    except URLError as exc:
        raise mediafire.ResolveError(f"Could not download the file: {exc.reason}") from exc
    return written


def _build_manifest(root):
    entries = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        for name in filenames:
            full = Path(dirpath) / name
            if full.is_symlink() or name == ".DS_Store":
                continue
            rel = full.relative_to(root).as_posix()
            if "__MACOSX" in Path(rel).parts:
                continue
            entries.append({
                "index": len(entries),
                "name": rel,
                "size": full.stat().st_size,
                "kind": _kind_for(rel),
                "path": str(full),
            })
    return entries


def _resolve_info(job, host):
    if mediafire.is_mediafire_host(host):
        job.set(phase="resolving", message="Asking MediaFire for the download link…")
        return mediafire.resolve(job.url)
    if pixeldrain.is_pixeldrain_host(host):
        job.set(phase="resolving", message="Asking Pixeldrain for the file info…")
        return pixeldrain.resolve(job.url)
    # Any other host: treat the URL as a direct download link.
    return {
        "download_url": job.url,
        "filename": _name_from_url(job.url),
        "size": 0,
    }


def _await_password(job, exc):
    """Block until the user submits the next password, delivered via the job's
    queue. A queue (rather than an Event + shared field) delivers each submitted
    password exactly once and never discards one to a clear()/set() race — that
    race was why a correct password used to be rejected until it was re-sent."""
    job.set(phase="needs_password", message=str(exc), error=None)
    try:
        return job.password_queue.get(timeout=PASSWORD_WAIT_SECONDS)
    except queue.Empty:
        raise ArchiveError("Timed out waiting for the archive password.")


def _run_single(job, info):
    job.set(name=info.get("filename") or "download")
    if info.get("size"):
        job.set(total=info["size"])

    download_path = job.dir / "download.bin"
    # Refuse early when the resolver already told us the size (MediaFire /
    # Pixeldrain). Direct links are checked from Content-Length inside _download.
    _assert_space_for(info.get("size") or 0)
    job.set(phase="downloading", message="Downloading to the temporary server…")
    _download(info["download_url"], download_path, job)

    if is_archive(download_path):
        # The archive and its unpacked copy coexist until extraction finishes, so
        # make sure there is room for roughly the archive's size again.
        _assert_space_for(download_path.stat().st_size)
        job.set(phase="extracting", message="Reading the archive…")
        files_dir = job.dir / "files"
        password = None

        def on_extract_start():
            # Fires once the password is accepted (or none is needed) and the
            # real unpack begins, so the status stops saying "checking".
            if password:
                job.set(phase="extracting", message="Password accepted — unpacking…")
            else:
                job.set(phase="extracting", message="Unpacking the archive…")

        while True:
            try:
                safe_extract(download_path, files_dir, password=password,
                             on_extract_start=on_extract_start)
                break
            except PasswordRequired as exc:
                password = _await_password(job, exc)
            except WrongPassword as exc:
                job.password_attempts += 1
                if job.password_attempts >= MAX_PASSWORD_ATTEMPTS:
                    raise ArchiveError("Too many wrong passwords — giving up.")
                password = _await_password(job, exc)
            job.set(phase="extracting", message="Checking the password…")

        files = _build_manifest(files_dir)
        if not files:
            raise ArchiveError("The archive unpacked to an empty folder.")
        # The original archive is no longer needed once unpacked.
        download_path.unlink(missing_ok=True)
    else:
        files = [{
            "index": 0,
            "name": job.name or "download",
            "size": download_path.stat().st_size,
            "kind": _kind_for(job.name or ""),
            "path": str(download_path),
        }]
    return files


def _run_job(job):
    try:
        host = (urlsplit(job.url).hostname or "").lower()
        info = _resolve_info(job, host)
        job.dir.mkdir(parents=True, exist_ok=True)

        files = _run_single(job, info)

        job.set(files=files, phase="ready", message=f"{len(files)} file(s) ready.")
        # A large finished job may push total staging over the cap; reclaim now
        # rather than waiting for the periodic cleaner.
        _enforce_total_cap()
    except (mediafire.ResolveError, pixeldrain.ResolveError, ArchiveError) as exc:
        job.set(phase="error", error=str(exc), message=str(exc))
    except Exception as exc:  # noqa: BLE001 - surface any failure to the page
        job.set(phase="error", error=f"{type(exc).__name__}: {exc}", message=str(exc))


def create_job(url):
    job = Job(url)
    with _jobs_lock:
        _jobs[job.id] = job
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
    return job


def _looks_gated(message):
    message = (message or "").lower()
    return "ad-gate" in message or "interstitial" in message or "gate" in message


def _run_bypass(job):
    """Resolve a locked/shortened link to its final URL (Bypass tab).

    Tries Endpoint's own resolver registry first; if that stops at a gate it
    cannot pass (or fails), hands off to the configured external service.
    """
    host = (urlsplit(job.url).hostname or "").lower()
    try:
        assert_public_host(host)
    except OSError:
        job.set(phase="error", error="That address is not publicly reachable.",
                message="That address is not publicly reachable.")
        return

    def log(line):
        line = str(line)
        if line.startswith("PROGRESS:"):
            line = line[len("PROGRESS:"):].strip()
        if line:
            job.set(message=line)

    job.set(phase="resolving", message="Resolving the link…")
    resolver = resolve_registry.pick_resolver(host)
    destination, message, our_error = "", "", ""
    try:
        destination, message = resolver(job.url, log=log, timeout=120)
    except SystemExit as exc:
        our_error = str(exc)
    except Exception as exc:  # noqa: BLE001 - a resolver failure is not fatal; try fallback
        our_error = f"{type(exc).__name__}: {exc}"

    if our_error or not destination or _looks_gated(message):
        try:
            external = bypass_external.resolve(job.url, log=log)
        except Exception:  # noqa: BLE001 - external service is best-effort
            external = None
        if external:
            job.set(destination=external, phase="ready",
                    message="Resolved via the external bypass service.")
            return
        if destination and not our_error:
            # Our follower reached a final (gated) URL even if it is the gate.
            job.set(destination=destination, phase="ready",
                    message=message or "Stopped at a gate Endpoint cannot pass.")
            return
        reason = our_error or message or "Could not resolve the link."
        if not bypass_external.is_configured():
            reason += " (No external bypass service is configured.)"
        job.set(phase="error", error=reason, message=reason)
        return

    job.set(destination=destination, phase="ready", message=message or "Resolved.")


def create_bypass_job(url):
    job = Job(url)
    with _jobs_lock:
        _jobs[job.id] = job
    threading.Thread(target=_run_bypass, args=(job,), daemon=True).start()
    return job


def get_job(job_id):
    with _jobs_lock:
        return _jobs.get(job_id)


def submit_password(job_id, password):
    """Hand an archive password to a job. Queued so no submission is lost even
    if it arrives while the worker is mid-extraction rather than waiting."""
    job = get_job(job_id)
    if job is None:
        return None
    with job.lock:
        if job.phase not in ("needs_password", "extracting"):
            return False
    job.password_queue.put(password)
    return True


def get_file(job_id, index):
    job = get_job(job_id)
    if job is None:
        return None
    with job.lock:
        for item in job.files:
            if item["index"] == index:
                return dict(item)
    return None


def delete_job(job_id):
    with _jobs_lock:
        job = _jobs.pop(job_id, None)
    if job is None:
        return False
    shutil.rmtree(job.dir, ignore_errors=True)
    return True


def _dir_size(path):
    total = 0
    for dirpath, _dirs, filenames in os.walk(path):
        for name in filenames:
            try:
                total += (Path(dirpath) / name).lstat().st_size
            except OSError:
                pass
    return total


def _enforce_total_cap():
    """Evict the oldest finished jobs until staged bytes are under
    MAX_TOTAL_BYTES. A no-op when the cap is unset (<= 0). A job that is still
    downloading or extracting is never evicted."""
    if MAX_TOTAL_BYTES <= 0:
        return
    with _jobs_lock:
        jobs = sorted(_jobs.values(), key=lambda job: job.created)
    sizes = {job.id: _dir_size(job.dir) for job in jobs}
    total = sum(sizes.values())
    for job in jobs:
        if total <= MAX_TOTAL_BYTES:
            break
        with job.lock:
            finished = job.phase in ("ready", "error")
        if finished and delete_job(job.id):
            total -= sizes.get(job.id, 0)


def _cleaner():
    while True:
        time.sleep(300)
        now = time.time()
        with _jobs_lock:
            expired = [jid for jid, job in _jobs.items()
                       if now - job.created > TTL_SECONDS]
        for jid in expired:
            delete_job(jid)
        _enforce_total_cap()


def start_cleaner():
    threading.Thread(target=_cleaner, daemon=True).start()
