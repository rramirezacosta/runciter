"""XDG paths, atomic TOML/JSON persistence and per-VM runtime state."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import threading
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomli_w

from runciter import APP_ID
from runciter.core.models import VmConfig

log = logging.getLogger(__name__)

SETTINGS_FILE = "settings.toml"
VM_CONFIG_FILE = "vm.toml"
# Renamed config of a VM whose deletion is staged for undo.
STAGED_CONFIG_FILE = "vm.toml.deleted"
STATE_FILE = "state.json"
SNAPSHOTS_FILE = "snapshots.json"

_SAFE_VM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _validate_vm_id(vm_id: str) -> str:
    """Ensure `vm_id` is a safe single path segment (blocks path traversal)."""
    if not _SAFE_VM_ID_RE.fullmatch(vm_id):
        raise ValueError(f"invalid VM id: {vm_id!r}")
    return vm_id


def _xdg_dir(env_var: str, fallback: Path) -> Path:
    """Return an absolute XDG directory from `env_var`, or `fallback` per XDG spec."""
    raw = os.environ.get(env_var, "").strip()
    if raw:
        candidate = Path(raw)
        if candidate.is_absolute():
            return candidate
    return fallback


def fsync_dir(directory: Path) -> None:
    """Persist directory entries (e.g. after rename/unlink) on POSIX filesystems."""
    with contextlib.suppress(OSError):
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


@dataclass(frozen=True, slots=True)
class Paths:
    """XDG base directories for the app (Flatpak maps them under ~/.var/app)."""

    config_dir: Path
    data_dir: Path
    cache_dir: Path
    runtime_dir: Path

    @classmethod
    def default(cls, app_id: str = APP_ID) -> Paths:
        home = Path.home()
        config_home = _xdg_dir("XDG_CONFIG_HOME", home / ".config")
        data_home = _xdg_dir("XDG_DATA_HOME", home / ".local/share")
        cache_home = _xdg_dir("XDG_CACHE_HOME", home / ".cache")
        flatpak_id = os.environ.get("FLATPAK_ID", "").strip()
        runtime_env = os.environ.get("XDG_RUNTIME_DIR", "").strip()
        runtime_base = (
            Path(runtime_env) if runtime_env and Path(runtime_env).is_absolute() else None
        )
        # In Flatpak, XDG_RUNTIME_DIR is a private per-sandbox tmpfs; only
        # $XDG_RUNTIME_DIR/app/$FLATPAK_ID is shared across sandbox instances.
        # Outside Flatpak, keep the name short for the 108-byte Unix socket limit,
        # and scope the /tmp fallback by UID so local users cannot squat on it.
        if runtime_base is not None:
            runtime_dir = (
                runtime_base / "app" / flatpak_id if flatpak_id else runtime_base / "runciter"
            )
        else:
            fallback_base = Path(tempfile.gettempdir())
            runtime_dir = (
                fallback_base / "app" / flatpak_id
                if flatpak_id
                else fallback_base / f"runciter-{os.getuid()}"
            )
        return cls(
            config_dir=config_home / app_id,
            data_dir=data_home / app_id,
            cache_dir=cache_home / app_id,
            runtime_dir=runtime_dir,
        )

    @property
    def vms_dir(self) -> Path:
        return self.data_dir / "vms"

    def vm_dir(self, vm_id: str) -> Path:
        return self.vms_dir / _validate_vm_id(vm_id)

    def runtime_vm_dir(self, vm_id: str) -> Path:
        return self.runtime_dir / _validate_vm_id(vm_id)

    @property
    def settings_path(self) -> Path:
        return self.config_dir / SETTINGS_FILE


def atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    """Write `data` to `path` atomically (tmp file + fsync + rename + dir fsync)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    fsync_dir(path.parent)


def atomic_write_text(path: Path, text: str, *, mode: int = 0o600) -> None:
    """Write `text` to `path` atomically (tmp file + rename, fsync'd)."""
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


class Store:
    """VM configs on disk plus ephemeral runtime state."""

    def __init__(self, paths: Paths | None = None) -> None:
        self.paths = paths or Paths.default()
        # Parsed vm.toml data keyed by VM id and stamped with the file's
        # (mtime_ns, size): a stat hit avoids re-reading and re-parsing, while
        # external edits still invalidate. Callers get a fresh VmConfig per
        # load so mutations cannot leak into the cache.
        self._vm_cache: dict[str, tuple[tuple[int, int, int], dict[str, Any]]] = {}
        self._vm_lock = threading.Lock()

    # -- directories ----------------------------------------------------

    def ensure_dirs(self) -> None:
        self.paths.vms_dir.mkdir(parents=True, exist_ok=True)
        self.paths.config_dir.mkdir(parents=True, exist_ok=True)
        self.paths.cache_dir.mkdir(parents=True, exist_ok=True)
        self.paths.runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.paths.runtime_dir.is_symlink():
            raise OSError(f"runtime directory must not be a symlink: {self.paths.runtime_dir}")
        st = self.paths.runtime_dir.stat()
        if st.st_uid != os.getuid():
            raise PermissionError(
                f"runtime directory {self.paths.runtime_dir} is not owned by uid {os.getuid()}"
            )
        with contextlib.suppress(OSError):
            os.chmod(self.paths.runtime_dir, 0o700)

    def vm_dir(self, vm_id: str) -> Path:
        return self.paths.vm_dir(vm_id)

    def runtime_dir(self, vm_id: str) -> Path:
        return self.paths.runtime_vm_dir(vm_id)

    def config_path(self, vm_id: str) -> Path:
        return self.vm_dir(vm_id) / VM_CONFIG_FILE

    # -- paths stored relative to the VM dir ------------------------------

    def resolve_path(self, vm: VmConfig, path: str) -> Path:
        """Resolve a path from `vm.toml` against the VM directory."""
        candidate = Path(path).expanduser()
        if candidate.is_absolute():
            return candidate
        return self.vm_dir(vm.id) / candidate

    def relative_path(self, vm: VmConfig, path: Path) -> str:
        """Store paths inside the VM dir relatively, everything else absolute."""
        try:
            return str(path.resolve().relative_to(self.vm_dir(vm.id).resolve()))
        except ValueError:
            return str(path.resolve())

    def is_internal_path(self, vm: VmConfig, path: Path) -> bool:
        """True when `path` resolves inside the VM's own directory."""
        try:
            path.resolve().relative_to(self.vm_dir(vm.id).resolve())
            return True
        except ValueError:
            return False

    def default_disks_dir(self) -> Path | None:
        """Configured global custom disk directory from `settings.toml`, if any."""
        raw = str(self.load_settings().get("disks_dir", "")).strip()
        return Path(raw).expanduser() if raw else None

    def default_disk_path(
        self,
        vm: VmConfig,
        filename: str = "disk0.qcow2",
        *,
        base_dir: Path | None = None,
    ) -> Path:
        """Compute where a newly created disk for `vm` should live.

        Uses `base_dir` if given, otherwise `settings["disks_dir"]` if set,
        otherwise `<vm_dir>/disks/<filename>`. External locations nest under
        `<dir>/<vm.id>/<filename>` to prevent collisions across VMs.
        """
        target = base_dir if base_dir is not None else self.default_disks_dir()
        if target is not None:
            return target.expanduser() / vm.id / filename
        return self.vm_dir(vm.id) / "disks" / filename

    def external_disk_paths(self, vm: VmConfig) -> list[tuple[Path, bool]]:
        """Return `(resolved_path, managed)` for disks stored outside `vm_dir`."""
        result: list[tuple[Path, bool]] = []
        for disk in vm.disks:
            resolved = self.resolve_path(vm, disk.path)
            if not self.is_internal_path(vm, resolved):
                result.append((resolved, disk.managed))
        return result

    # -- CRUD -------------------------------------------------------------

    def list_vms(self) -> list[VmConfig]:
        vms: list[VmConfig] = []
        if not self.paths.vms_dir.is_dir():
            return vms
        present: set[str] = set()
        for entry in sorted(self.paths.vms_dir.iterdir()):
            if not entry.is_dir():
                continue
            present.add(entry.name)
            try:
                vms.append(self.load(entry.name))
            except (OSError, ValueError, TypeError) as exc:
                log.warning("skipping VM %s: %s", entry.name, exc)
        with self._vm_lock:
            for stale in [vm_id for vm_id in self._vm_cache if vm_id not in present]:
                del self._vm_cache[stale]
        vms.sort(key=lambda vm: vm.name.lower())
        return vms

    def load(self, vm_id: str) -> VmConfig:
        vm_id = _validate_vm_id(vm_id)
        path = self.config_path(vm_id)
        try:
            st = path.stat()
        except OSError:
            stamp: tuple[int, int, int] | None = None
        else:
            stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
        with self._vm_lock:
            cached = self._vm_cache.get(vm_id)
        if cached is not None and stamp is not None and cached[0] == stamp:
            data = cached[1]
            fresh = False
        else:
            with open(path, "rb") as handle:
                fst = os.fstat(handle.fileno())
                stamp = (fst.st_ino, fst.st_mtime_ns, fst.st_size)
                data = tomllib.load(handle)
            fresh = True
        vm = VmConfig.from_dict(data)
        vm.validate()
        if vm.id != vm_id:
            raise ValueError(f"VM config id {vm.id!r} does not match directory {vm_id!r}")
        if fresh and stamp is not None:
            # Only cache configs that parsed and validated; a broken file can
            # be fixed on disk and picked up on the next load.
            with self._vm_lock:
                self._vm_cache[vm_id] = (stamp, data)
        return vm

    def save(self, vm: VmConfig) -> None:
        vm.validate()
        vm.touch()
        path = self.config_path(vm.id)
        payload = vm.to_dict()
        serialized = tomli_w.dumps(payload)
        with self._vm_lock:
            if path.exists():
                backup = path.with_suffix(".toml.bak")
                with contextlib.suppress(OSError):
                    atomic_write_bytes(backup, path.read_bytes(), mode=0o600)
            atomic_write_text(path, serialized)
            try:
                st = path.stat()
            except OSError:
                self._vm_cache.pop(vm.id, None)
            else:
                self._vm_cache[vm.id] = ((st.st_ino, st.st_mtime_ns, st.st_size), payload)

    def create(self, vm: VmConfig) -> Path:
        self.ensure_dirs()
        vm_dir = self.vm_dir(vm.id)
        (vm_dir / "disks").mkdir(parents=True, exist_ok=True)
        (vm_dir / "logs").mkdir(parents=True, exist_ok=True)
        self.save(vm)
        return vm_dir

    def delete(
        self,
        vm_id: str,
        *,
        remove_files: bool = True,
        remove_external_disks: bool = False,
    ) -> None:
        vm_id = _validate_vm_id(vm_id)
        external_paths: list[Path] = []
        if remove_files and remove_external_disks:
            with contextlib.suppress(OSError, ValueError):
                vm = self.load(vm_id)
                external_paths = [p for p, _managed in self.external_disk_paths(vm)]
        runtime = self.runtime_dir(vm_id)
        if runtime.exists():
            _remove_tree(runtime)
        if remove_files:
            vm_dir = self.vm_dir(vm_id)
            if vm_dir.exists():
                _remove_tree(vm_dir)
            with self._vm_lock:
                self._vm_cache.pop(vm_id, None)
            for path in external_paths:
                with contextlib.suppress(OSError):
                    if path.is_file() and not path.is_symlink():
                        path.unlink()
                    parent = path.parent
                    if parent.name == vm_id and parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
        else:
            # Unregister the VM while keeping its disk images and logs intact.
            for cfg in (
                self.config_path(vm_id),
                self.vm_dir(vm_id) / f"{VM_CONFIG_FILE}.bak",
                self.vm_dir(vm_id) / STAGED_CONFIG_FILE,
            ):
                with contextlib.suppress(OSError):
                    cfg.unlink()
            with self._vm_lock:
                self._vm_cache.pop(vm_id, None)

    def stage_delete(self, vm_id: str) -> None:
        """Hide a VM from listings while keeping its files for a possible undo.

        The config is renamed aside so `list_vms()` skips the directory;
        `unstage_delete()` brings it back and `purge_staged_deletions()`
        finishes the deletion once the undo window is over.
        """
        self.config_path(vm_id).replace(self.vm_dir(vm_id) / STAGED_CONFIG_FILE)
        with self._vm_lock:
            self._vm_cache.pop(vm_id, None)

    def unstage_delete(self, vm_id: str) -> None:
        """Undo a staged deletion."""
        (self.vm_dir(vm_id) / STAGED_CONFIG_FILE).replace(self.config_path(vm_id))

    def purge_staged_deletions(self) -> None:
        """Complete staged deletions left behind by a quit or crash."""
        if not self.paths.vms_dir.is_dir():
            return
        for entry in self.paths.vms_dir.iterdir():
            if not entry.is_dir():
                continue
            if not (entry / STAGED_CONFIG_FILE).exists():
                continue
            if (entry / VM_CONFIG_FILE).exists():
                # A live config wins; drop the stale marker instead.
                with contextlib.suppress(OSError):
                    (entry / STAGED_CONFIG_FILE).unlink()
                continue
            _remove_tree(entry)
            runtime = self.runtime_dir(entry.name)
            if runtime.exists():
                _remove_tree(runtime)
            with self._vm_lock:
                self._vm_cache.pop(entry.name, None)

    # -- runtime state -----------------------------------------------------

    def read_state(self, vm_id: str) -> dict[str, Any]:
        path = self.runtime_dir(vm_id) / STATE_FILE
        try:
            raw: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        # A hand-edited or corrupted file can hold valid JSON that is not an
        # object; callers always treat the result as a mapping.
        return raw if isinstance(raw, dict) else {}

    def write_state(self, vm_id: str, state: dict[str, Any]) -> None:
        path = self.runtime_dir(vm_id) / STATE_FILE
        atomic_write_text(path, json.dumps(state, indent=2, sort_keys=True))

    def clear_state(self, vm_id: str) -> None:
        with contextlib.suppress(OSError):
            (self.runtime_dir(vm_id) / STATE_FILE).unlink()

    # -- settings -----------------------------------------------------------

    def load_settings(self) -> dict[str, Any]:
        try:
            with open(self.paths.settings_path, "rb") as handle:
                settings: dict[str, Any] = tomllib.load(handle)
                return settings
        except (OSError, ValueError):
            return {}

    def save_settings(self, settings: dict[str, Any]) -> None:
        atomic_write_text(self.paths.settings_path, tomli_w.dumps(settings))


def _remove_tree(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)
