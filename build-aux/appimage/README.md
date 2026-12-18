# AppImage (Fedora)

Builds a portable AppImage targeting latest Fedora (`registry.fedoraproject.org/fedora:latest`),
reusing native Fedora RPMs for Python, GTK4, libadwaita, QEMU, edk2 firmware, `swtpm`, and
`dbus-daemon`, and compiling only `libmks >= 1.0` from source (pinned to the same commit as
`build-aux/flatpak/modules/libmks.json`).

## Build

From the repository root:

```sh
make appimage
make appimage-verify
```

Overrides:

```sh
make appimage FEDORA_VERSION=45 ARCH=x86_64
make appimage CONTAINER_ENGINE=docker
```

The output lands in `dist/Runciter-<version>-<arch>.AppImage`.

## Running

```sh
./dist/Runciter-<version>-<arch>.AppImage
```

If FUSE 2 (`libfuse.so.2`) is not installed on the host, run with:

```sh
APPIMAGE_EXTRACT_AND_RUN=1 ./dist/Runciter-<version>-<arch>.AppImage
```

## Layout

- `Containerfile` — Fedora builder image with RPM runtime deps, `libmks` 1.0+ built from source,
  and `appimagetool`.
- `build.sh` — stages `build/appimage/Runciter.AppDir`, collects non-excluded shared libraries,
  and packs the `.AppImage`.
- `AppRun` — sets runtime environment (`LD_LIBRARY_PATH`, `GI_TYPELIB_PATH`, `PYTHONHOME`,
  `PYTHONPATH`, and `RUNCITER_*` paths) relative to `$APPDIR`.
- `excludelist` — host glibc and GPU/driver libraries excluded from bundling so GTK's GL renderer
  and QEMU's dma-buf/EGL path use the host drivers.
- `verify.sh` — audits the AppDir against `excludelist` and runs headless smoke checks.
