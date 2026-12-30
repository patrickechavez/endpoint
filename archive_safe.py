#!/usr/bin/env python3
"""List and unpack an archive safely with bsdtar (libarchive).

The archive is untrusted input. Before extracting we list every entry and
reject anything that could write outside the destination (absolute paths,
``..`` components, links, devices). We also cap the number of entries and the
total uncompressed size so a small archive cannot fill the disk.
"""

import os
import shutil
import subprocess
import zipfile
from pathlib import Path, PurePosixPath

MAX_ENTRIES = int(os.environ.get("ENDPOINT_MAX_ENTRIES", "5000"))
MAX_EXTRACTED_BYTES = int(
    os.environ.get("ENDPOINT_MAX_EXTRACTED_BYTES", str(20 * 1024 ** 3))
)
LIST_TIMEOUT = 300
EXTRACT_TIMEOUT = 900

_ARCHIVE_MAGICS = (
    b"PK\x03\x04",       # zip
    b"PK\x05\x06",       # empty zip
    b"Rar!\x1a\x07",     # rar 4/5
    b"7z\xbc\xaf\x27\x1c",
    b"\x1f\x8b",         # gzip
    b"BZh",              # bzip2
    b"\xfd7zXZ\x00",     # xz
)


class ArchiveError(Exception):
    """The downloaded file could not be unpacked safely."""


class PasswordRequired(ArchiveError):
    """The archive is encrypted and no password was supplied."""


class WrongPassword(ArchiveError):
    """The supplied archive password was not accepted."""


def _zip_is_encrypted(path):
    """True if any ZIP member carries the encryption flag."""
    try:
        with zipfile.ZipFile(path) as archive:
            return any(info.flag_bits & 0x1 for info in archive.infolist())
    except (zipfile.BadZipFile, OSError):
        return False


def _reset_dir(dest_dir):
    """Start extraction from a clean folder (after a failed password try)."""
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)


def is_archive(path):
    """Guess by magic bytes whether this downloaded file is an archive."""
    with open(path, "rb") as fh:
        head = fh.read(512)
    if any(head.startswith(magic) for magic in _ARCHIVE_MAGICS):
        return True
    # Old-style tar: "ustar" sits at byte 257 of the first block.
    return b"ustar" in head[257:263]


def _run(args, timeout):
    try:
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError:
        raise ArchiveError("bsdtar is not installed on this server.")
    except subprocess.TimeoutExpired:
        raise ArchiveError("Archive processing timed out.")


def _check_name(name):
    if not name or "\x00" in name:
        raise ArchiveError("Archive contains an entry with an invalid name.")
    if "\\" in name:
        raise ArchiveError(f"Archive contains a suspicious path: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise ArchiveError(f"Archive entry would escape the staging folder: {name!r}")


def _check_entries(names, detailed):
    """Validate names and return (entry_count, total_uncompressed_bytes)."""
    for name in names:
        _check_name(name)

    lines = [line for line in detailed.splitlines() if line.strip()]
    if len(lines) != len(names):
        raise ArchiveError("Could not read the archive listing consistently.")

    total = 0
    for line in lines:
        if line[0] not in "-d":
            raise ArchiveError(
                "Archive contains a link or special file, which Endpoint will not unpack."
            )
        parts = line.split(None, 8)
        if len(parts) < 9:
            raise ArchiveError("Could not parse the archive listing.")
        try:
            total += int(parts[4])
        except ValueError:
            raise ArchiveError("Could not parse an archive entry size.")

    if len(names) > MAX_ENTRIES:
        raise ArchiveError(
            f"Archive has more than {MAX_ENTRIES} entries; refusing to unpack it."
        )
    if total > MAX_EXTRACTED_BYTES:
        raise ArchiveError(
            "Archive unpacks to more than the server's size limit; refusing to unpack it."
        )
    return len(names), total


def _smallest_file(names, detailed):
    """Return the name of the smallest regular-file entry, for a quick password
    probe, or None if there is no plain file to test against."""
    lines = [line for line in detailed.splitlines() if line.strip()]
    if len(lines) != len(names):
        return None
    best, best_size = None, None
    for name, line in zip(names, lines):
        if not line or line[0] != "-":
            continue
        parts = line.split(None, 8)
        if len(parts) < 9:
            continue
        try:
            size = int(parts[4])
        except ValueError:
            continue
        if best is None or size < best_size:
            best, best_size = name, size
    return best


def _verify_password(archive, member, password):
    """Decrypt a single entry to test ``password`` cheaply. Returns False only
    when bsdtar rejects it as a password/encryption error; other failures
    return True so the full extract can surface them."""
    try:
        result = subprocess.run(
            ["bsdtar", "-xOf", str(archive), "--passphrase", password, "--", member],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=EXTRACT_TIMEOUT,
        )
    except FileNotFoundError:
        raise ArchiveError("bsdtar is not installed on this server.")
    except subprocess.TimeoutExpired:
        raise ArchiveError("Archive processing timed out.")
    if result.returncode != 0:
        lowered = (result.stderr or "").lower()
        if "passphrase" in lowered or "password" in lowered or "encrypted" in lowered:
            return False
    return True


def safe_extract(archive, dest_dir, password=None, on_extract_start=None):
    """Unpack ``archive`` into ``dest_dir``; returns (entry_count, bytes).

    Raises PasswordRequired if the archive is encrypted and no password was
    given, and WrongPassword if the given password is rejected. A wrong password
    is caught by a fast single-entry probe before the full unpack. ``on_extract_start``,
    if given, is called once the password is accepted and the real extraction is
    about to begin (so callers can update status from "checking" to "unpacking").
    """
    archive = str(archive)
    dest_dir = Path(dest_dir)
    _reset_dir(dest_dir)

    listed = _run(["bsdtar", "-tf", archive], LIST_TIMEOUT)
    if listed.returncode != 0:
        raise ArchiveError(
            "Could not read the archive: " + (listed.stderr or listed.stdout).strip()[:300]
        )
    names = listed.stdout.splitlines()

    detailed = _run(["bsdtar", "-tvf", archive], LIST_TIMEOUT)
    if detailed.returncode != 0:
        raise ArchiveError(
            "Could not read the archive: " + (detailed.stderr or detailed.stdout).strip()[:300]
        )
    count, total = _check_entries(names, detailed.stdout)

    if password is not None and not password:
        raise WrongPassword("The archive password is empty.")
    if password is None and _zip_is_encrypted(archive):
        raise PasswordRequired("This archive is password-protected. Enter its password.")

    # Fast check: decrypt the single smallest entry before committing to the full
    # unpack, so a wrong password is rejected in about one small file's time.
    if password is not None:
        probe = _smallest_file(names, detailed.stdout)
        if probe is not None and not _verify_password(archive, probe, password):
            _reset_dir(dest_dir)
            raise WrongPassword("Wrong password — try again.")

    if on_extract_start is not None:
        on_extract_start()

    command = ["bsdtar", "-xf", archive, "-C", str(dest_dir),
               "--no-same-owner", "--no-same-permissions"]
    if password is not None:
        command += ["--passphrase", password]

    extracted = _run(
        command,
        EXTRACT_TIMEOUT,
    )
    if extracted.returncode != 0:
        detail = (extracted.stderr or extracted.stdout)
        lowered = detail.lower()
        if "passphrase" in lowered or "password" in lowered or "encrypted" in lowered:
            _reset_dir(dest_dir)
            if password is None:
                raise PasswordRequired(
                    "This archive is password-protected. Enter its password."
                )
            raise WrongPassword("Wrong password — try again.")
        raise ArchiveError("Could not unpack the archive: " + detail.strip()[:300])

    # Belt and braces: make sure extraction did not leave a link behind.
    for root, dirs, files in os.walk(dest_dir, followlinks=False):
        for name in list(dirs) + list(files):
            if (Path(root) / name).is_symlink():
                raise ArchiveError("Archive extraction produced a symbolic link.")

    return count, total
