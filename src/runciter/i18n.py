"""Translation support (gettext).

User-facing strings are wrapped with ``_()`` where they are used. Compiled
catalogs live in ``runciter/locale/<lang>/LC_MESSAGES/runciter.mo`` (shipped by
the Flatpak); ``make pot`` regenerates ``po/runciter.pot`` from the sources.
"""

from __future__ import annotations

import contextlib
import gettext
import locale
from pathlib import Path

_ = gettext.gettext
ngettext = gettext.ngettext

DOMAIN = "runciter"


def setup_i18n() -> None:
    """Bind the bundled locale directory; safe to call more than once."""
    with contextlib.suppress(locale.Error):
        locale.setlocale(locale.LC_ALL, "")
    localedir = Path(__file__).resolve().parent / "locale"
    gettext.bindtextdomain(DOMAIN, localedir)
    gettext.textdomain(DOMAIN)
