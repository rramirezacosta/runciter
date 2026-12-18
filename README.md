# Runciter

A virtual machine manager for Linux with the visual clarity of UTM, built with Python + GTK4/libadwaita and driving QEMU directly (no libvirt).

- Product name: **Runciter** · App ID: `io.github.rramirezacosta.runciter`
- 0.1 target: Flatpak on `org.gnome.Platform` 51 (x86_64 + aarch64)
- Full architecture, UX, packaging and roadmap: [`PLAN.md`](PLAN.md)

## Status

Phases 0–2 are implemented: core engine + CLI, GTK app shell (main window,
New VM wizard, console window). See `docs/phase0/FINDINGS.md` and
`docs/DEV_NOTES.md`.

## Development

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/runciter                  # GUI (or `python -m runciter`)
.venv/bin/runciter create NAME --iso /path/to.iso
.venv/bin/runciter start NAME --headless --timeout 30
.venv/bin/python -m pytest
```

Requires Python 3.12+, GTK 4.16+, libadwaita 1.6+ and PyGObject.

