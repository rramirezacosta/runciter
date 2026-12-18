"""Registers the bundled fonts with Pango at startup.

The app ships Inter (SIL OFL) under ``resources/fonts`` so typography does not
depend on what the host or Flatpak runtime happens to have installed. The font
files are added to the default font map before any widget is created; Pango's
fontconfig backend exposes ``add_font_file`` for exactly this.
"""

from __future__ import annotations

import logging
from importlib import resources
from pathlib import Path

import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")

from gi.repository import PangoCairo  # noqa: E402

log = logging.getLogger(__name__)

_registered = False


def bundled_font_paths() -> list[Path]:
    """Absolute paths of the bundled font files, if they are real files."""
    fonts_dir = resources.files("runciter.resources").joinpath("fonts")
    paths: list[Path] = []
    for entry in fonts_dir.iterdir():
        if not entry.name.endswith((".ttf", ".otf")):
            continue
        path = Path(str(entry))
        if path.is_file():
            paths.append(path)
    return sorted(paths)


def register_bundled_fonts() -> int:
    """Add bundled fonts to the default Pango font map.

    Must run before the first widget is created. Idempotent; returns the number
    of fonts registered on the first call (0 afterwards or when unsupported).
    """
    global _registered
    if _registered:
        return 0
    _registered = True

    font_map = PangoCairo.font_map_get_default()
    add_font_file = getattr(font_map, "add_font_file", None)
    if add_font_file is None:
        log.info("Pango font map cannot register font files; using system fonts")
        return 0

    count = 0
    for path in bundled_font_paths():
        try:
            add_font_file(str(path))
        except Exception:  # noqa: BLE001 - GLib.Error varies by backend/version
            log.warning("Could not register bundled font %s", path, exc_info=True)
            continue
        count += 1
    return count
