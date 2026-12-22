#!/usr/bin/env python3
"""Capture Runciter windows to PNGs (development aid).

The live GNOME session does not allow compositor screenshots, so this runs the
real app and renders the window offscreen with the GSK renderer.

Usage:
    python3 tools/capture_window.py out.png [--delay 1.5] [--vm NAME]
        [--theme light|dark] [--empty] [--wizard] [--size 1180x760]
    python3 tools/capture_window.py --matrix build/captures [--vm NAME]

`--matrix` renders the main window in both themes (plus the wizard) by
running this tool once per shot in a subprocess.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")

from gi.repository import Adw, GLib, Graphene, Gtk  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from runciter.app import RunciterApp  # noqa: E402


class CaptureApp(RunciterApp):
    def __init__(
        self,
        out: Path,
        delay: float,
        vm_name: str | None,
        theme: str | None,
        wizard: bool,
        size: tuple[int, int] | None,
        high_contrast: bool = False,
        rtl: bool = False,
        text_scale: float | None = None,
    ) -> None:
        # A unique ID so captures don't forward to an already-running Runciter.
        super().__init__(application_id=f"io.github.rramirezacosta.runciter.Capture{os.getpid()}")
        self._out = out
        self._delay = delay
        self._vm_name = vm_name
        self._theme = theme
        self._wizard = wizard
        self._size = size
        self._high_contrast = high_contrast
        self._rtl = rtl
        self._text_scale = text_scale
        self._selection_done = False
        self._wizard_dialog: Adw.Dialog | None = None

    def do_startup(self) -> None:  # noqa: N802
        if self._rtl:
            Gtk.Widget.set_default_direction(Gtk.TextDirection.RTL)
        super().do_startup()
        if self._theme is not None:
            scheme = (
                Adw.ColorScheme.FORCE_DARK if self._theme == "dark" else Adw.ColorScheme.FORCE_LIGHT
            )
            Adw.StyleManager.get_default().set_color_scheme(scheme)
        if self._text_scale is not None:
            settings = Gtk.Settings.get_default()
            if settings is not None:
                settings.set_property("text-scaling-factor", self._text_scale)
        if self._high_contrast and self.theme is not None:
            self.theme.apply(Adw.StyleManager.get_default().get_dark(), True)

    def do_activate(self) -> None:  # noqa: N802
        super().do_activate()
        window = self.window
        if window is not None and self._high_contrast:
            window.add_css_class("high-contrast")
        if window is not None and self._size is not None:
            window.set_default_size(*self._size)
            window.queue_resize()
        if self._wizard and window is not None:
            from runciter.ui.wizard import NewVmWizard

            self._wizard_dialog = NewVmWizard(window)
            self._wizard_dialog.present(window)
        GLib.timeout_add(int(self._delay * 1000), self._capture)

    def _capture(self) -> bool:
        window = self.window
        if window is None:
            return True
        if self._vm_name and not self._selection_done:
            for vm_id, row in window.rows.items():
                if row.vm.name == self._vm_name:
                    window.select_vm(vm_id)
                    break
            # Give the stack transition a tick to settle before capturing.
            self._selection_done = True
            return True
        width, height = window.get_width(), window.get_height()
        paintable = Gtk.WidgetPaintable.new(window)
        snapshot = Gtk.Snapshot.new()
        paintable.snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node is None:
            print("window snapshot produced no node, retrying", file=sys.stderr)
            return True
        renderer = window.get_native().get_renderer()
        texture = renderer.render_texture(node, Graphene.Rect().init(0, 0, width, height))
        texture.save_to_png(str(self._out))
        print(f"captured {self._out} ({width}x{height})")
        self.quit()
        return False


def _run_matrix(args: argparse.Namespace) -> int:
    out_dir: Path = args.matrix
    out_dir.mkdir(parents=True, exist_ok=True)
    base = [sys.executable, __file__]
    common = ["--delay", str(args.delay)]
    if args.vm:
        common += ["--vm", args.vm]
    shots = [
        ("main-light.png", ["--theme", "light"]),
        ("main-dark.png", ["--theme", "dark"]),
        ("main-light-hc.png", ["--theme", "light", "--high-contrast"]),
        ("main-dark-hc.png", ["--theme", "dark", "--high-contrast"]),
        ("main-rtl.png", ["--theme", "light", "--rtl"]),
        ("main-text-150.png", ["--theme", "light", "--text-scale", "1.5"]),
        ("wizard-light.png", ["--theme", "light", "--wizard"]),
        ("wizard-dark.png", ["--theme", "dark", "--wizard"]),
        ("empty-light.png", ["--theme", "light", "--empty"]),
        ("empty-dark.png", ["--theme", "dark", "--empty"]),
    ]
    failures = 0
    for name, extra in shots:
        result = subprocess.run([*base, str(out_dir / name), *common, *extra])
        failures += result.returncode != 0
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--delay", type=float, default=1.5)
    parser.add_argument("--vm", help="VM name to select before capturing")
    parser.add_argument("--theme", choices=("light", "dark"), help="force a color scheme")
    parser.add_argument("--wizard", action="store_true", help="present the New VM wizard")
    parser.add_argument("--empty", action="store_true", help="run with scratch XDG dirs")
    parser.add_argument("--size", help="window size as WIDTHxHEIGHT")
    parser.add_argument("--high-contrast", action="store_true", help="force high-contrast tokens")
    parser.add_argument("--rtl", action="store_true", help="lay out right-to-left")
    parser.add_argument("--text-scale", type=float, help="GTK text scaling factor")
    parser.add_argument("--matrix", type=Path, help="render the standard screenshot matrix")
    args = parser.parse_args()

    if args.matrix is not None:
        return _run_matrix(args)
    if args.output is None:
        parser.error("output is required unless --matrix is used")

    if args.empty:
        from runciter import APP_ID

        scratch = tempfile.mkdtemp(prefix="runciter-shots-")
        for var, sub in (
            ("XDG_DATA_HOME", "share"),
            ("XDG_CONFIG_HOME", "config"),
            ("XDG_CACHE_HOME", "cache"),
        ):
            os.environ[var] = str(Path(scratch) / sub)
        os.environ["XDG_RUNTIME_DIR"] = tempfile.mkdtemp(prefix="rc-", dir="/tmp")
        config_dir = Path(os.environ["XDG_CONFIG_HOME"]) / APP_ID
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "settings.toml").write_text("onboarding_done = true\n")

    size = None
    if args.size:
        width, _, height = args.size.partition("x")
        size = (int(width), int(height))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    app = CaptureApp(
        args.output,
        args.delay,
        args.vm,
        args.theme,
        args.wizard,
        size,
        high_contrast=args.high_contrast,
        rtl=args.rtl,
        text_scale=args.text_scale,
    )
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
