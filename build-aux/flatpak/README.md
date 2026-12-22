# Flatpak

0.1 ships as Flatpak on `org.gnome.Platform` 51 (x86_64 and aarch64).

## Build

```sh
flatpak-builder --user --force-clean --install-deps-from=flathub --install \
    --repo=repo --state-dir=.flatpak-state build \
    io.github.rramirezacosta.runciter.json
flatpak run io.github.rramirezacosta.runciter
```

Requires `org.gnome.Sdk//51` and `org.gnome.Platform//51` (install with
`flatpak install flathub org.gnome.Sdk//51`).

## Layout

- `io.github.rramirezacosta.runciter.json` - app manifest (runtime, finish
  args, module list).
- `modules/libslirp.json` - user-mode networking for QEMU.
- `modules/pyyaml.json` - Python yaml module needed by virglrenderer's build
  (installed into `/app/lib/python3.14/site-packages`, matching the SDK's
  Python; revisit when the runtime's Python changes).
- `modules/virglrenderer.json` - virgl 3D acceleration for the GL scanout.
- `modules/vte.json` + `modules/libmks.json` - the console stack (VTE is a
  libmks dependency).
- `modules/libtpms.json` + `modules/swtpm.json` - the software TPM 2.0 used by
  the Windows 11 preset.
- `modules/libcap-ng.json` + `modules/virtiofsd.json` - the `virtiofsd` shared
  folder daemon (installed to `/app/libexec/virtiofsd`, built with
  `org.freedesktop.Sdk.Extension.rust-stable`).
- `modules/qemu.json` - QEMU from source with the D-Bus display, KVM,
  OpenGL + virglrenderer and slirp support; it also builds the edk2 firmware
  that lands in `/app/share/qemu`.
- `modules/runciter.json` - the Python app, desktop files, icon and the
  `runciter` launcher.

## Notes

- QEMU runs configure from the source root, which now creates `./build`;
  the module uses `ninja -C build`.
- `--disable-fdt` is fine for x86_64-softmmu; the aarch64 build will need the
  dtc module (or an FDT-enabled build).
- Not in the manifest yet: libmks (needs VTE, which the SDK does not ship),
  edk2 firmware, swtpm, and the aarch64 build. The console window shows an
  explanatory page when libmks is unavailable, and UEFI VMs need firmware from
  the host until edk2 is bundled.
- The `runciter` module needs network access at build time for the PyPI
  dependencies (`qemu-qmp`, `tomli-w`); pin them as offline sources before a
  Flathub submission.
- Shared directories (`virtiofs`) use the bundled `/app/libexec/virtiofsd`
  and automatically run it with `--sandbox=none` when `FLATPAK_ID` is set.
  The `virtiofsd` module currently fetches crates at build time; pin them with
  `flatpak-cargo-generator` before a Flathub submission.
