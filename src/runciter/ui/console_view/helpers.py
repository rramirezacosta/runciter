"""Shared libmks bootstrap, key-combo helpers, and PNG capture utility."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, Gio, Gtk  # noqa: E402

from runciter.i18n import _  # noqa: E402

_MKS_ERROR: str | None = None
try:
    gi.require_version("Mks", "1")

    from gi.repository import Mks

    if not hasattr(Mks, "DBusTransport"):
        ver = getattr(Mks, "VERSION_S", "0.x")
        raise ImportError(f"libmks {ver} is too old; requires libmks >= 1.0")
    try:
        gi.require_version("Dex", "1")
        from gi.repository import Dex

        Dex.init()
    except (ValueError, ImportError):
        pass
    Mks.init()
except (ValueError, ImportError) as _exc:  # pragma: no cover - depends on host
    Mks = None  # type: ignore[assignment]
    _MKS_ERROR = str(_exc)


def grab_hint() -> str:
    return _("Press Ctrl+Alt+G to release input")


# QEMU QNum (AT Set 1) keycodes for the Send Key menu.
def send_key_combos() -> dict[str, tuple[str, tuple[int, ...]]]:
    return {
        "ctrl-alt-del": (_("Ctrl+Alt+Delete"), (29, 56, 211)),
        "ctrl-alt-bs": (_("Ctrl+Alt+Backspace"), (29, 56, 14)),
        "ctrl-alt-f1": (_("Ctrl+Alt+F1"), (29, 56, 59)),
        "ctrl-alt-f2": (_("Ctrl+Alt+F2"), (29, 56, 60)),
        "ctrl-alt-f3": (_("Ctrl+Alt+F3"), (29, 56, 61)),
        "f11": (_("F11"), (87,)),
        "print-screen": (_("Print Screen"), (183,)),
    }


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text.splitlines()[0]


def _animations_enabled() -> bool:
    """Whether the desktop asks for UI animations (reduced-motion aware)."""
    settings = Gtk.Settings.get_default()
    if settings is None:
        return True
    value = settings.get_property("gtk-enable-animations")
    return True if value is None else bool(value)


def _save_texture_png(texture: Gdk.Texture, path: Path) -> None:
    """Encode `texture` as PNG on disk; runs on a worker thread."""
    path.parent.mkdir(parents=True, exist_ok=True)
    texture.save_to_png(str(path))


def build_send_key_button(
    action_prefix: str, on_combo: Callable[[tuple[int, ...]], None]
) -> tuple[Gtk.MenuButton, Gio.SimpleActionGroup]:
    """Build a Send Key menu button and its matching action group."""
    btn = Gtk.MenuButton()
    btn.set_icon_name("input-keyboard-symbolic")
    btn.add_css_class("icon-button")
    btn.set_tooltip_text(_("Send key combination"))
    btn.update_property([Gtk.AccessibleProperty.LABEL], [_("Send key combination")])
    menu = Gio.Menu()
    group = Gio.SimpleActionGroup()
    for combo_id, (combo_label, codes) in send_key_combos().items():
        menu.append(combo_label, f"{action_prefix}.{combo_id}")
        act = Gio.SimpleAction.new(combo_id, None)
        act.connect("activate", lambda _a, _p, c=codes: on_combo(c))
        group.add_action(act)
    btn.set_menu_model(menu)
    return btn, group
