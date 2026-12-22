# UI polish notes (0.1)

Design-system and interaction polish pass over the Phase 1–6 UI. Everything
here is verified by the automated suite unless marked as a manual check.

## Design system

- **One source of truth** is `src/runciter/ui/theme.py`:
  - `LIGHT` / `DARK` color tokens (including semantic ones: `console_bg`,
    `console_hint_bg`, `preview_bg`, `tile_fg`, `tile_shadow`).
  - `METRICS` for spacing, radii and motion durations.
  - `TILE_GRADIENTS` for guest badges; the `.tile-*` CSS rules are generated
    from it (`tile_css()`), so Python and CSS cannot disagree.
- `resources/style.css.in` contains **no literal colors**; `render_css()` uses
  `Template.substitute` (strict), so a misspelled `$token` fails immediately
  instead of leaking into the stylesheet.
- **Inter is bundled** (`resources/fonts/`, SIL OFL) and registered at startup
  through `PangoCairo` (`ui/fonts.py`), so typography does not depend on what
  the host or Flatpak runtime has installed. `"Inter Display"` was dropped in
  favor of Inter weights.
- **System accent color**: when the platform exposes accent colors
  (`Adw.StyleManager:accent-color`), the accent tokens follow the desktop's
  choice from `ACCENT_COLORS` in `theme.py`; the curated indigo stays the
  default when the platform does not support accents. Every accent variant is
  contrast-tested, and high-contrast mode keeps its own accent.

## Contrast (WCAG AA / AAA)

Adjusted tokens (light unless noted): `faint`, `success`, `warning`, `danger`,
dark `accent`, and four guest tile gradients (openSUSE, Mint, Manjaro, Linux).
`tests/test_contrast.py` enforces ≥ 4.5:1 for text tokens on every surface and
on soft pill backgrounds, and ≥ 3:1 for guest-tile glyphs.

System **high contrast** is supported by layering `HIGH_CONTRAST_LIGHT` /
`HIGH_CONTRAST_DARK` over the base tokens (`palette(dark, high_contrast)`);
`ThemeLoader` re-applies the stylesheet when `Adw.StyleManager` reports a
change. The HC text tokens are tested at AAA (≥ 7:1 on every surface).

## Focus, keyboard and accessibility

- `:focus-visible` rings for every custom button, row, entry, toggle and card.
- The sidebar quick action is shown on **selection**, not only pointer hover.
- The VM context menu is reachable with the **Menu key / Shift+F10**.
- Accessible labels on icon-only buttons; decorative dots and sparklines are
  marked `PRESENTATION`; guest tiles expose an image label; VM rows announce
  name and state.
- `toolbar` controls are shared by the embedded and standalone consoles
  (`ui/widgets/console_controls.py`).
- **Console focus handoff**: the VM keyboard grab and toolbar navigation no
  longer compete for keys. Ctrl+Alt+G is observed in the capture phase and,
  after libmks releases the grab, focus moves to the toolbar; **F6** cycles
  focus between guest and toolbar, and Escape returns from the toolbar to the
  guest. Both console surfaces share the behavior.
- **RTL**: verified with `capture_window.py --rtl`; the layout relies on
  start/end margins and GTK's automatic mirroring (sidebar, header, cards and
  pills all flip), and the decorative empty-state illustration is mirrored
  too.
- **Text scaling**: font sizes in `style.css.in` are relative (`100%` base and
  `em` throughout), so GTK's `text-scaling-factor` scales the whole UI. This
  was broken while sizes were hardcoded in `px`.

## Motion

- Status dots pulse while running/paused (`rc-pulse`), all durations come from
  `METRICS`, and `prefers-reduced-motion: reduce` disables them.
- The fullscreen console HUD reveals from the top edge, stays for a few
  seconds, then fades out. The reveal is re-armed by pointer movement and its
  transition duration drops to zero when GTK animations are disabled.

## States and layout

- Sidebar selection and visibility are remembered across launches
  (`settings.toml`), and search matches VM notes with a `matches/total`
  counter; Escape clears the query.
- Failed operations toast with a **Copy details** action carrying the full
  exception, and a missing disk image is reported as an expected state
  instead of logging a traceback. An unexpected QEMU exit opens a dialog with
  the reason, the last QEMU output and a **Copy** button; non-fatal guest
  errors stay toasts.
- The console HUD can save a guest screenshot to `~/Pictures/Runciter`, and a
  “Clipboard shared” badge is shown while clipboard redirection is active.
  Each VM remembers whether its console was last used fullscreen.
- Settings pages validate entries inline (warning icon, tooltip, error class)
  and offer per-field reset on the values with a known default; the wizard has
  Low/Medium/High hardware profiles sized from the host, with “Custom” shown
  once a value is edited by hand. The memory row can balloon a running guest
  live when the VM has the balloon device.
- New Cairo empty-state illustration (`ui/widgets/illustration.py`).
- Hero badges are capped at five plus a `+N` overflow pill (tooltip lists the
  rest) instead of stretching or clipping.
- A VM whose disk image is unavailable now shows "Disk image not available
  (unmounted?)" instead of logging a QEMU-img traceback.
- Wizard validates the name and existing-disk choice before leaving the
  hardware page and moves focus per step.
- Onboarding hints say what to do when a capability is missing.

## Internationalization

- `src/runciter/i18n.py` binds the bundled `locale/` directory in `do_startup`.
- All static UI strings **and f-strings** are wrapped: f-strings became
  `_("… {} …").format(…)`, and true plurals use `ngettext`. `po/runciter.pot`
  has 396 messages. `make pot` regenerates the template and `make translations`
  compiles `po/*.po` into `src/runciter/locale/` (gitignored; the Flatpak build
  runs `msgfmt` itself).
- `po/es.po` is the first catalog (Spanish, fully translated).
- `tests/test_i18n.py` enforces that `_()` never wraps an f-string, that every
  `.po` passes `msgfmt --check`, and that the compiled Spanish catalog loads.
- Tests pin `LANGUAGE=en`/`LC_ALL=C.UTF-8` so assertions don't depend on the
  developer's locale.
- **Remaining:** strings assembled from untranslated units (e.g. `"2 vCPU"`,
  `"34%"`, byte/port counters) are intentionally left as formatted values;
  there is no translator documentation yet beyond the POT comments.

## Verification

```sh
make check                                   # ruff, format, mypy, pytest
.venv/bin/python tools/capture_window.py --matrix build/captures
.venv/bin/python tools/scale_check.py         # startup/filtering with 60 VMs
```

`--matrix` renders main (light/dark/high-contrast/RTL/150 % text), wizard
(light/dark) and empty state (light/dark) offscreen; `--vm NAME`, `--size WxH`,
`--empty`, `--wizard`, `--high-contrast`, `--rtl` and `--text-scale F` work for
single shots too. AppStream screenshots in `data/screenshots/` were regenerated
with it.

`tools/scale_check.py` seeds an isolated library with 60 VMs and exits non-zero
if cold start (imports included) exceeds the 2 s target; it also times 30
sidebar filter rounds (measured: 0.7–1.6 s cold start, ~2–3 ms per filter).

Manual checks (see `docs/QA.md`): Orca reading of the main window and wizard,
and a keyboard-only walkthrough.

## Deliberate decisions

- Host↔guest clipboard uses libmks' `ClipboardRedirector`, not the QEMU guest
  agent: upstream qemu-ga exposes no clipboard RPC (only `guest-exec`, which is
  disabled by default and is not a clipboard protocol). The console badge
  reflects the redirector state.
- The main window minimum stays **760×540** (the sidebar collapses via
  `AdwOverlaySplitView`) instead of the 920×600 in `PLAN.md`; the smaller
  minimum works on 1366×768 laptops.
- `Adw.WrapBox` was tried for hero badges but caused a layout hang in the
  offscreen renderer, so the overflow-pill approach is used instead (also
  compatible with libadwaita 1.6).

## Follow-ups (0.1.x)

- More translation catalogs; translate OS color-tag names.
- Wrap and translate the remaining literals (tooltips, dialog response
  labels, some settings-page titles).
- Orca screen-reader review (needs a live session).
- Deeper per-screen visual review of the settings pages.
