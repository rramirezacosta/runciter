#!/usr/bin/env python3
"""Capture a Runciter window to a PNG (development aid).

The live GNOME session does not allow compositor screenshots, so this runs the
real app and renders the window offscreen with the GSK renderer.

Usage:
    python3 tools/capture_window.png out.png [--delay 1.5] [--vm NAME]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")

from gi.repository import GLib, Graphene, Gtk  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from runciter.app import RunciterApp  # noqa: E402


class CaptureApp(RunciterApp):
    def __init__(self, out: Path, delay: float, vm_name: str | None) -> None:
        super().__init__()
        self._out = out
        self._delay = delay
        self._vm_name = vm_name
        self._selection_done = False

    def do_activate(self) -> None:  # noqa: N802
        super().do_activate()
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--delay", type=float, default=1.5)
    parser.add_argument("--vm", help="VM name to select before capturing")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    app = CaptureApp(args.output, args.delay, args.vm)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
