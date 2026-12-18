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

## Contrast (WCAG AA)

Adjusted tokens (light unless noted): `faint`, `success`, `warning`, `danger`,
dark `accent`, and four guest tile gradients (openSUSE, Mint, Manjaro, Linux).
`tests/test_contrast.py` enforces ≥ 4.5:1 for text tokens on every surface and
on soft pill backgrounds, and ≥ 3:1 for guest-tile glyphs.

## Focus, keyboard and accessibility

- `:focus-visible` rings for every custom button, row, entry, toggle and card.
- The sidebar quick action is shown on **selection**, not only pointer hover.
- The VM context menu is reachable with the **Menu key / Shift+F10**.
- Accessible labels on icon-only buttons; decorative dots and sparklines are
  marked `PRESENTATION`; guest tiles expose an image label; VM rows announce
  name and state.
- `toolbar` controls are shared by the embedded and standalone consoles
  (`ui/widgets/console_controls.py`).

## Motion

- Status dots pulse while running/paused (`rc-pulse`), all durations come from
  `METRICS`, and `prefers-reduced-motion: reduce` disables them.

## States and layout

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
- 141 static UI strings are wrapped in `_()`; `po/runciter.pot` has 130
  messages. `make pot` regenerates the template and `make translations`
  compiles `po/*.po` into `src/runciter/locale/`.
- **Not done:** f-strings still need conversion to `_("… {} …").format(…)`
  before they can be extracted, and there are no translation catalogs yet.

## Verification

```sh
make check                                   # ruff, format, mypy, pytest
.venv/bin/python tools/capture_window.py --matrix build/captures
```

`--matrix` renders main (light/dark), wizard (light/dark) and empty state
(light/dark) offscreen; `--vm NAME`, `--size WxH`, `--empty` and `--wizard`
work for single shots too. AppStream screenshots in `data/screenshots/` were
regenerated with it.

Manual checks (see `docs/QA.md`): Orca reading of the main window and wizard,
high-contrast mode, RTL layout and text scaling.

## Deliberate decisions

- The main window minimum stays **760×540** (the sidebar collapses via
  `AdwOverlaySplitView`) instead of the 920×600 in `PLAN.md`; the smaller
  minimum works on 1366×768 laptops.
- `Adw.WrapBox` was tried for hero badges but caused a layout hang in the
  offscreen renderer, so the overflow-pill approach is used instead (also
  compatible with libadwaita 1.6).

## Follow-ups (0.1.x)

- Wrap f-strings for gettext; add a first translation catalog.
- High-contrast (`Adw.StyleManager` high contrast) pass on the custom CSS.
- RTL audit (a few `xalign=0.0` labels do not flip).
- Text-scaling review at 1.25× and 2×.
- System accent color support and per-VM color tags.
- Deeper per-screen visual review of the settings pages.
