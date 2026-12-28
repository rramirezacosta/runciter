"""Display & audio settings page: 3D acceleration, VGA, and sound."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from runciter.core import host, qemu_args  # noqa: E402
from runciter.i18n import _  # noqa: E402
from runciter.ui.settings.base import SettingsPage  # noqa: E402


class DisplayPage(SettingsPage):
    title = "Display & Audio"
    icon_name = "video-display-symbolic"

    def build(self) -> None:
        graphics = self.group(_("Graphics"))
        self.combo(
            graphics,
            _("OpenGL acceleration"),
            [_("Automatic"), _("Always on"), _("Off")],
            {"auto": 0, "on": 1, "off": 2}[self.vm.display.gl],
            lambda index: setattr(self.vm.display, "gl", ("auto", "on", "off")[index]),
            subtitle=_("Uses the GPU when a DRM render node is available"),
            default=0,
        )
        self._width_row = self.spin(
            graphics,
            _("Console width"),
            320,
            16384,
            1,
            self.vm.display.width,
            lambda value: setattr(self.vm.display, "width", int(value)),
            subtitle=_("Initial guest resolution hint"),
            default=1920,
        )
        self._height_row = self.spin(
            graphics,
            _("Console height"),
            200,
            16384,
            1,
            self.vm.display.height,
            lambda value: setattr(self.vm.display, "height", int(value)),
            default=1080,
        )
        presets_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        presets_box.set_valign(Gtk.Align.CENTER)
        for w, h in ((1280, 720), (1920, 1080), (2560, 1440)):
            chip = Gtk.Button(label=f"{w}×{h}")
            chip.add_css_class("ram-chip")
            chip.connect("clicked", lambda _b, ww=w, hh=h: self._apply_resolution(ww, hh))
            presets_box.append(chip)
        res_row = Adw.ActionRow(title=_("Resolution presets"))
        res_row.add_suffix(presets_box)
        graphics.add(res_row)
        self._locked.append(res_row)

        audio = self.group(_("Audio"))
        self._audio_enabled_row = self.switch(
            audio,
            _("Enable audio"),
            _("Route guest sound output to the host audio server"),
            self.vm.audio.enabled,
            self._on_audio_enabled,
        )
        self._audio_model_row = self.combo(
            audio,
            _("Audio device"),
            [_("Intel HDA (recommended)"), _("VirtIO Sound")],
            {"hda": 0, "virtio": 1}.get(self.vm.audio.model, 0),
            self._on_audio_model,
            subtitle=_("Intel HDA works out of the box on Linux, Windows and FreeBSD"),
            default=0,
        )
        self._audio_mic_row = self.switch(
            audio,
            _("Microphone input"),
            _("Allow guest access to the host microphone (Intel HDA duplex)"),
            self.vm.audio.microphone,
            lambda value: setattr(self.vm.audio, "microphone", value),
        )
        self._sync_audio_sensitivity()

        info = self.group(_("Details"))
        use_gl = qemu_args.effective_gl(self.vm, self.dialog.window.gl_supported)
        if self.vm.system.arch == "aarch64":
            device = "virtio-gpu-gl-pci" if use_gl else "virtio-gpu-pci"
        else:
            device = "virtio-vga-gl" if use_gl else "virtio-vga"
        info.add(self.action(_("Display device"), device))
        info.add(self.action(_("Console connection"), _("QEMU D-Bus display + libmks")))
        binary = host.find_qemu_binary(self.vm.system.arch)
        audio_backend = host.preferred_audio_backend(binary)
        backend_labels = {
            "pipewire": _("PipeWire"),
            "pa": _("PulseAudio"),
            "none": _("Unavailable (no host audio backend)"),
        }
        info.add(
            self.action(_("Host audio backend"), backend_labels.get(audio_backend, audio_backend))
        )
        info.add(self.action(_("Changes apply"), _("On the next VM start")))

    def _on_audio_enabled(self, enabled: bool) -> None:
        self.vm.audio.enabled = enabled
        self._sync_audio_sensitivity()

    def _on_audio_model(self, index: int) -> None:
        self.vm.audio.model = ("hda", "virtio")[index]
        self._sync_audio_sensitivity()

    def _sync_audio_sensitivity(self) -> None:
        unlocked = not self.dialog.running
        audio_on = self.vm.audio.enabled
        self._audio_model_row.set_sensitive(unlocked and audio_on)
        self._audio_mic_row.set_sensitive(unlocked and audio_on and self.vm.audio.model == "hda")

    def on_lock_changed(self) -> None:
        super().on_lock_changed()
        self._sync_audio_sensitivity()

    def _apply_resolution(self, width: int, height: int) -> None:
        self._width_row.set_value(width)
        self._height_row.set_value(height)
