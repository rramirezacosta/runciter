"""VirtIO Windows guest drivers (virtio-win.iso) discovery, download and attachment."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import tempfile
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from runciter import __version__
from runciter.core.models import MediaConfig, VmConfig
from runciter.core.store import Paths

log = logging.getLogger(__name__)

VIRTIO_WIN_URL = (
    "https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/"
    "stable-virtio/virtio-win.iso"
)
VIRTIO_WIN_FILENAME = "virtio-win.iso"
VIRTIO_MEDIA_ID = "virtio-win"
VIRTIO_DEVICE_ID = "cdrom-virtio"

_SYSTEM_VIRTIO_PATHS: tuple[Path, ...] = (
    Path("/usr/share/virtio-win/virtio-win.iso"),
    Path("/usr/share/drivers/windows/virtio-win.iso"),
)

_CHUNK_BYTES = 256 * 1024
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
    """
    override = os.environ.get("RUNCITER_VIRTIO_ISO", "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file():
            return candidate

    cached = cached_iso_path(paths)
    if cached.is_file() and cached.stat().st_size > 0:
        return cached

    for system_path in _SYSTEM_VIRTIO_PATHS:
        if system_path.is_file() and system_path.stat().st_size > 0:
            return system_path
    return None


def _download_sync(
    dest: Path,
    url: str,
    on_progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
    timeout: float,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".part")
    tmp_path = Path(tmp_name)
    downloaded = 0
    try:
        with os.fdopen(fd, "wb") as out:
            try:
                resp = urllib.request.urlopen(req, timeout=timeout)
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                raise VirtioDownloadError(f"could not download VirtIO drivers: {exc}") from exc
            with resp:
                raw_len = resp.headers.get("Content-Length")
                total: int | None = None
                if raw_len:
                    with contextlib.suppress(ValueError):
                        parsed = int(raw_len)
                        if parsed > 0:
                            total = parsed
                if on_progress is not None:
                    on_progress(0, total)
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise VirtioDownloadCancelled("VirtIO drivers download cancelled")
                    chunk = resp.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total)
            out.flush()
            os.fsync(out.fileno())
        if downloaded == 0:
            raise VirtioDownloadError("downloaded VirtIO drivers ISO is empty")
        os.replace(tmp_path, dest)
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
) -> Path:
    """Download `virtio-win.iso` into `paths.data_dir / 'drivers'` atomically."""
    dest = cached_iso_path(paths)
    return await asyncio.to_thread(
        _download_sync, dest, url, on_progress, cancel_event, timeout
    )


async def ensure_virtio_iso(
    paths: Paths,
    *,
    url: str = VIRTIO_WIN_URL,
    on_progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Return a local `virtio-win.iso`, downloading it first if needed."""
    existing = find_virtio_iso(paths)
    if existing is not None:
        return existing
    return await download_virtio_iso(
        paths, url=url, on_progress=on_progress, cancel_event=cancel_event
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
