"""Console thumbnails, screenshots, VirtIO driver media, and engine actions."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Graphene", "1.0")

from gi.repository import Gdk, GLib, Graphene, Gtk  # noqa: E402

from runciter.core import qemu_args, storage, virtio  # noqa: E402
from runciter.core.events import StateChanged, VmState  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.console_view.helpers import _first_line, _save_texture_png  # noqa: E402

log = logging.getLogger(__name__)


class ConsoleMediaMixin:
    """Texture capture (thumbnails/screenshots) and live VM/media actions."""

    def _render_display_texture(self) -> Gdk.Texture | None:
        if self.display_widget is None:
            return None
        width = self.display_widget.get_width()
        height = self.display_widget.get_height()
        if width <= 0 or height <= 0:
            return None
        with contextlib.suppress(Exception):
            native = self.get_native()
            if native is None:
                return None
            renderer = native.get_renderer()
            if renderer is None:
                return None
            paintable = Gtk.WidgetPaintable.new(self.display_widget)
            snapshot = Gtk.Snapshot.new()
            paintable.snapshot(snapshot, width, height)
            node = snapshot.to_node()
            if node is None:
                return None
            return renderer.render_texture(node, Graphene.Rect().init(0, 0, width, height))
        return None

    def capture_thumbnail(self) -> bool:
        texture = self._render_display_texture()
        if texture is None:
            return False
        self._queue_thumbnail(texture)
        return True

    def _thumbnail_path(self) -> Path:
        return self.store.paths.cache_dir / "thumbnails" / f"{self.vm.id}.png"

    def _queue_thumbnail(self, texture: Gdk.Texture) -> None:
        """Persist `texture` as the VM thumbnail without blocking the main loop.

        The GPU readback must happen on the GTK thread, but PNG encoding and
        the file write run on a worker thread. A generation counter drops
        captures superseded by a newer one.
        """
        self._thumb_gen += 1
        gen = self._thumb_gen
        if not hasattr(Gdk, "TextureDownloader"):
            # GTK < 4.10 has no downloader; fall back to the synchronous path.
            self._write_thumbnail(gen, texture)
            return
        try:
            downloader = Gdk.TextureDownloader.new(texture)
            downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
            pixels, stride = downloader.download_bytes()
        except GLib.Error as exc:
            log.warning("Console [%s]: thumbnail download failed: %s", self.vm.name, exc.message)
            return
        memory = Gdk.MemoryTexture.new(
            texture.get_width(),
            texture.get_height(),
            Gdk.MemoryFormat.R8G8B8A8,
            pixels,
            stride,
        )
        self.bridge.submit(
            asyncio.to_thread(_save_texture_png, memory, self._thumbnail_path()),
            on_done=lambda _result: self._thumbnail_saved(gen),
            on_error=lambda exc: log.warning(
                "Console [%s]: thumbnail write failed: %s", self.vm.name, exc
            ),
        )

    def _write_thumbnail(self, gen: int, texture: Gdk.Texture) -> None:
        try:
            _save_texture_png(texture, self._thumbnail_path())
        except Exception as exc:
            log.warning("Console [%s]: thumbnail write failed: %s", self.vm.name, exc)
            return
        self._thumbnail_saved(gen)

    def _thumbnail_saved(self, gen: int) -> None:
        if self._disposed or gen != self._thumb_gen:
            return
        if self._on_thumbnail_updated is not None:
            self._on_thumbnail_updated()

    def _default_screenshots_dir(self) -> Path:
        pictures = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
        base = Path(pictures) if pictures else (Path.home() / "Pictures")
        return base / "Runciter"

    def take_screenshot(self, dest_dir: Path | None = None) -> Path | None:
        """Capture the current guest frame to a PNG file, clipboard, and VM thumbnail."""
        texture = self._render_display_texture()
        if texture is None:
            self.show_hint(_("No console frame available to capture"), duration_s=3)
            return None

        target_dir = dest_dir if dest_dir is not None else self._default_screenshots_dir()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        slug = qemu_args.slugify(self.vm.name)
        out_path = target_dir / f"{slug}-{stamp}.png"
        suffix = 1
        while out_path.exists():
            out_path = target_dir / f"{slug}-{stamp}-{suffix}.png"
            suffix += 1

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            texture.save_to_png(str(out_path))
        except Exception as exc:
            self.show_hint(
                _("Could not save screenshot: {}").format(_first_line(exc)),
                duration_s=4,
            )
            return None

        self._queue_thumbnail(texture)
        copied = False
        with contextlib.suppress(Exception):
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(texture)
                copied = True

        if copied:
            self.show_hint(
                _("Screenshot saved to {} (also copied)").format(out_path.name),
                duration_s=4,
            )
        else:
            self.show_hint(_("Screenshot saved to {}").format(out_path.name), duration_s=4)
        return out_path

    def toggle_pause(self) -> None:
        manager = self.bridge.manager
        if manager is None:
            return
        self.bridge.submit(
            manager.toggle_pause(self.vm.id),
            on_error=lambda exc: (
                None if self._disposed else self.show_hint(_first_line(exc), duration_s=4)
            ),
        )

    def engine_action(self, action: str) -> None:
        manager = self.bridge.manager
        if manager is None:
            return
        if action == "stop":
            coro = manager.stop(self.vm.id)
        elif action == "reset":
            coro = manager.reset(self.vm.id)
        else:
            return
        self.bridge.submit(
            coro,
            on_error=lambda exc: (
                None if self._disposed else self.show_hint(_first_line(exc), duration_s=4)
            ),
        )

    def insert_virtio_drivers(self) -> None:
        """Download (if needed) and live-insert virtio-win.iso into the VM."""
        manager = self.bridge.manager
        if manager is None or self._virtio_inserting:
            return
        self._virtio_inserting = True

        last_pct = -1

        def on_progress(downloaded: int, total: int | None) -> None:
            nonlocal last_pct
            if total and total > 0:
                pct = min(100, int(downloaded * 100 / total))
                if pct == last_pct:
                    return
                last_pct = pct
                msg = _("Downloading VirtIO drivers… %d%%") % pct
            else:
                msg = _("Downloading VirtIO drivers… %s") % storage.format_bytes(downloaded)
            GLib.idle_add(self.show_hint, msg)

        if virtio.find_virtio_iso(self.store.paths) is None:
            self.show_hint(_("Downloading VirtIO drivers…"))

        async def _run() -> None:
            iso_path = await virtio.ensure_virtio_iso(self.store.paths, on_progress=on_progress)
            await manager.insert_cdrom(self.vm.id, iso_path)

        def on_done(_r: object) -> None:
            self._virtio_inserting = False
            self.show_hint(
                _("VirtIO drivers CD inserted — run virtio-win-guest-tools.exe in Windows"),
                duration_s=6,
            )

        def on_error(exc: BaseException) -> None:
            self._virtio_inserting = False
            self.show_hint(
                _("Could not insert VirtIO drivers: %s") % _first_line(exc),
                duration_s=5,
            )

        self.bridge.submit(_run(), on_done=on_done, on_error=on_error)

    def eject_virtio_drivers(self) -> None:
        """Live-eject the VirtIO drivers CD from the running VM."""
        manager = self.bridge.manager
        if manager is None:
            return
        self.bridge.submit(
            manager.eject_cdrom(self.vm.id),
            on_done=lambda _r: self.show_hint(_("VirtIO drivers CD ejected")),
            on_error=lambda exc: self.show_hint(
                _("Could not eject VirtIO drivers CD: %s") % _first_line(exc),
                duration_s=5,
            ),
        )

    def _notify_state(self) -> None:
        if self._on_state_changed is not None:
            self._on_state_changed(self._vm_state_label, self._is_paused)

    def _on_engine_event(self, event: object) -> None:
        if self._disposed or not isinstance(event, StateChanged) or event.vm_id != self.vm.id:
            return
        self._is_paused = event.state == VmState.PAUSED
        self._apply_pause_chrome()
        if event.state == VmState.PAUSED:
            self.capture_thumbnail()
            self._vm_state_label = _("Paused")
            self._notify_state()
        elif event.state == VmState.RUNNING:
            self._vm_state_label = _("Running")
            self._notify_state()
        elif event.state == VmState.STOPPED:
            self.capture_thumbnail()
            self._vm_state_label = _("Stopped")
            self._notify_state()
            self._show_error(
                _("The VM has stopped"),
                _("You can start it again or return to the overview."),
                restart=True,
            )
        elif event.state == VmState.HIBERNATED:
            self.capture_thumbnail()
            self._vm_state_label = _("Hibernated")
            self._notify_state()
            self._show_error(
                _("The VM was hibernated"),
                _("Resume it from the overview to continue."),
                restart=False,
            )
        elif event.state == VmState.ERROR:
            self._vm_state_label = _("Error")
            self._notify_state()
            self._show_error(
                _("The VM reported an error"),
                event.detail or _("Unknown error"),
                restart=True,
            )
