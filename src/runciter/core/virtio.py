"""VirtIO Windows guest drivers (virtio-win.iso) discovery, download and attachment."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import http.client
import logging
import os
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import IO

from runciter import __version__
from runciter.core import storage
from runciter.core.models import MediaConfig, VmConfig
from runciter.core.store import Paths, fsync_dir

log = logging.getLogger(__name__)

VIRTIO_WIN_URL = (
    "https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/stable-virtio/virtio-win.iso"
)
VIRTIO_WIN_FILENAME = "virtio-win.iso"
VIRTIO_MEDIA_ID = "virtio-win"
VIRTIO_DEVICE_ID = "cdrom-virtio"

_SYSTEM_VIRTIO_PATHS: tuple[Path, ...] = (
    Path("/usr/share/virtio-win/virtio-win.iso"),
    Path("/usr/share/drivers/windows/virtio-win.iso"),
)

_CHUNK_BYTES = 256 * 1024
_MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB hard cap
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_USER_AGENT = f"Runciter/{__version__}"


class VirtioDownloadError(RuntimeError):
    """Downloading or caching the VirtIO drivers ISO failed."""


class VirtioDownloadCancelled(VirtioDownloadError):
    """The VirtIO drivers ISO download was cancelled."""


ProgressCallback = Callable[[int, int | None], None]


def drivers_dir(paths: Paths) -> Path:
    """Directory inside XDG data where Runciter caches guest driver ISOs."""
    return paths.data_dir / "drivers"


def cached_iso_path(paths: Paths) -> Path:
    """Target path for the Runciter-managed `virtio-win.iso`."""
    return drivers_dir(paths) / VIRTIO_WIN_FILENAME


def find_virtio_iso(paths: Paths) -> Path | None:
    """Return an existing `virtio-win.iso` path, or None if not available locally.

    Lookup order:
    1. `RUNCITER_VIRTIO_ISO` environment override (if it points to a file)
    2. Runciter's cached download under `<data_dir>/drivers/virtio-win.iso`
    3. System package locations (e.g. `/usr/share/virtio-win/virtio-win.iso`)

    Cached and system images must still look like an ISO9660 image, so a
    truncated download is re-fetched instead of attached to a guest. The
    environment override is used as given: the user picked that file.
    """
    override = os.environ.get("RUNCITER_VIRTIO_ISO", "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file():
            return candidate

    cached = cached_iso_path(paths)
    if cached.is_file() and cached.stat().st_size > 0 and storage.iso_magic(cached):
        return cached

    for system_path in _SYSTEM_VIRTIO_PATHS:
        if (
            system_path.is_file()
            and system_path.stat().st_size > 0
            and storage.iso_magic(system_path)
        ):
            return system_path
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_download(path: Path, expected_size: int | None, expected_sha256: str | None) -> None:
    """Reject truncated, non-ISO or checksum-mismatched downloads before caching."""
    actual_size = path.stat().st_size
    if expected_size is not None and actual_size != expected_size:
        raise VirtioDownloadError(
            f"VirtIO drivers ISO download is incomplete ({actual_size} of {expected_size} bytes)"
        )
    if not storage.iso_magic(path):
        raise VirtioDownloadError("downloaded VirtIO drivers image is not an ISO file")
    if expected_sha256:
        actual = _sha256(path)
        if actual != expected_sha256.strip().lower():
            raise VirtioDownloadError(
                f"VirtIO drivers ISO checksum mismatch "
                f"(expected {expected_sha256.strip().lower()}, got {actual})"
            )


def _validate_download_url(url: str, *, require_https: bool = False) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme == "https":
        return parsed
    if not require_https and scheme == "http" and host in _LOOPBACK_HOSTS:
        return parsed
    raise VirtioDownloadError(f"unsupported download URL scheme {scheme!r}: HTTPS is required")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject non-HTTPS redirects (prevents HTTPS->HTTP downgrade & file:// redirects)."""

    def __init__(self, initial_https: bool) -> None:
        super().__init__()
        self._initial_https = initial_https

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        _validate_download_url(newurl, require_https=self._initial_https)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download_sync(
    dest: Path,
    url: str,
    on_progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
    timeout: float,
    expected_sha256: str | None = None,
) -> Path:
    parsed = _validate_download_url(url)
    opener = urllib.request.build_opener(_SafeRedirectHandler(parsed.scheme.lower() == "https"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".part")
    tmp_path = Path(tmp_name)
    downloaded = 0
    try:
        with os.fdopen(fd, "wb") as out:
            try:
                resp = opener.open(req, timeout=timeout)
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                raise VirtioDownloadError(f"could not download VirtIO drivers: {exc}") from exc
            with resp:
                _validate_download_url(
                    resp.geturl(), require_https=parsed.scheme.lower() == "https"
                )
                raw_len = resp.headers.get("Content-Length")
                total: int | None = None
                if raw_len:
                    with contextlib.suppress(ValueError):
                        parsed_len = int(raw_len)
                        if parsed_len > _MAX_DOWNLOAD_BYTES:
                            raise VirtioDownloadError(
                                "VirtIO drivers download exceeds maximum allowed size"
                            )
                        if parsed_len > 0:
                            total = parsed_len
                if on_progress is not None:
                    on_progress(0, total)
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise VirtioDownloadCancelled("VirtIO drivers download cancelled")
                    try:
                        chunk = resp.read(_CHUNK_BYTES)
                    except (OSError, http.client.HTTPException) as exc:
                        raise VirtioDownloadError(f"VirtIO drivers download failed: {exc}") from exc
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > _MAX_DOWNLOAD_BYTES:
                        raise VirtioDownloadError(
                            "VirtIO drivers download exceeded maximum allowed size"
                        )
                    out.write(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total)
            out.flush()
            os.fsync(out.fileno())
        if downloaded == 0:
            raise VirtioDownloadError("downloaded VirtIO drivers ISO is empty")
        _verify_download(tmp_path, total, expected_sha256)
        os.replace(tmp_path, dest)
        fsync_dir(dest.parent)
        log.info("downloaded VirtIO drivers ISO (%d bytes) to %s", downloaded, dest)
        return dest
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


async def download_virtio_iso(
    paths: Paths,
    *,
    url: str = VIRTIO_WIN_URL,
    on_progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    timeout: float = 30.0,
    expected_sha256: str | None = None,
) -> Path:
    """Download `virtio-win.iso` into `paths.data_dir / 'drivers'` atomically.

    The download is rejected unless it is a complete ISO9660 image. When
    `expected_sha256` (or `$RUNCITER_VIRTIO_ISO_SHA256`) is set, its checksum
    must match too.
    """
    dest = cached_iso_path(paths)
    checksum = expected_sha256 or os.environ.get("RUNCITER_VIRTIO_ISO_SHA256", "").strip() or None
    return await asyncio.to_thread(
        _download_sync, dest, url, on_progress, cancel_event, timeout, checksum
    )


async def ensure_virtio_iso(
    paths: Paths,
    *,
    url: str = VIRTIO_WIN_URL,
    on_progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    expected_sha256: str | None = None,
) -> Path:
    """Return a local `virtio-win.iso`, downloading it first if needed."""
    existing = await asyncio.to_thread(find_virtio_iso, paths)
    if existing is not None:
        return existing
    return await download_virtio_iso(
        paths,
        url=url,
        on_progress=on_progress,
        cancel_event=cancel_event,
        expected_sha256=expected_sha256,
    )


# -- VmConfig helpers ------------------------------------------------------


def is_windows_guest(vm: VmConfig) -> bool:
    """True when `vm` is configured as a Windows guest."""
    return vm.os_hint.lower().startswith("windows")


def is_virtio_media(media: MediaConfig) -> bool:
    """True when `media` represents the managed VirtIO drivers ISO."""
    if media.id == VIRTIO_MEDIA_ID:
        return True
    name = Path(media.path).name.lower()
    return name.startswith("virtio-win") and name.endswith(".iso")


def has_virtio_iso(vm: VmConfig) -> bool:
    """True when `vm` currently has an attached VirtIO drivers ISO."""
    return any(item.attached and is_virtio_media(item) for item in vm.media)


def attach_virtio_iso(vm: VmConfig, iso_path: Path) -> MediaConfig:
    """Attach (or update) the VirtIO drivers ISO on `vm` without touching `cd0`."""
    resolved = str(iso_path)
    for item in vm.media:
        if is_virtio_media(item):
            item.id = VIRTIO_MEDIA_ID
            item.type = "cdrom"
            item.path = resolved
            item.attached = True
            return item
    entry = MediaConfig(id=VIRTIO_MEDIA_ID, type="cdrom", path=resolved, attached=True)
    vm.media.append(entry)
    return entry


def detach_virtio_iso(vm: VmConfig) -> bool:
    """Remove any VirtIO drivers ISO entry from `vm.media`. Returns True if changed."""
    before = len(vm.media)
    vm.media = [item for item in vm.media if not is_virtio_media(item)]
    return len(vm.media) != before
