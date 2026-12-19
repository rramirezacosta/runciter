#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
APPIMAGE_AUX="${ROOT_DIR}/build-aux/appimage"
EXCLUDELIST="${APPIMAGE_AUX}/excludelist"

ARCH="${ARCH:-$(uname -m)}"
VERSION="${VERSION:-$(python3 -c 'import tomllib, pathlib; print(tomllib.loads(pathlib.Path("pyproject.toml").read_text())["project"]["version"])')}"
BUILD_DIR="${BUILD_DIR:-${ROOT_DIR}/build/appimage}"
DIST_DIR="${DIST_DIR:-${ROOT_DIR}/dist}"
APPDIR="${BUILD_DIR}/Runciter.AppDir"
OUTPUT="${DIST_DIR}/Runciter-${VERSION}-${ARCH}.AppImage"

PYVER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
QEMU_BIN="qemu-system-${ARCH}"

echo "==> Building Runciter ${VERSION} AppImage for ${ARCH} (Python ${PYVER})"

rm -rf "${APPDIR}"
mkdir -p \
    "${APPDIR}/usr/bin" \
    "${APPDIR}/usr/libexec" \
    "${APPDIR}/usr/lib64/girepository-1.0" \
    "${APPDIR}/usr/lib64/qemu" \
    "${APPDIR}/usr/lib/python${PYVER}" \
    "${APPDIR}/usr/lib64/python${PYVER}" \
    "${APPDIR}/usr/share/runciter" \
    "${APPDIR}/usr/share/applications" \
    "${APPDIR}/usr/share/metainfo" \
    "${APPDIR}/usr/share/glib-2.0/schemas" \
    "${DIST_DIR}"

# 1. Core binaries (Python, QEMU, qemu-img, swtpm, dbus-daemon, virtiofsd)
for bin in python3 "python${PYVER}" "${QEMU_BIN}" qemu-img swtpm dbus-daemon; do
    src="$(command -v "${bin}")"
    cp -L "${src}" "${APPDIR}/usr/bin/${bin}"
done
if [ -x /usr/libexec/virtiofsd ]; then
    cp -L /usr/libexec/virtiofsd "${APPDIR}/usr/libexec/virtiofsd"
elif command -v virtiofsd >/dev/null 2>&1; then
    cp -L "$(command -v virtiofsd)" "${APPDIR}/usr/libexec/virtiofsd"
else
    echo "ERROR: virtiofsd not found (install virtiofsd)" >&2
    exit 1
fi

# 2. Fedora modular QEMU plugins, QEMU data, and edk2 firmware
if [ -d /usr/lib64/qemu ]; then
    cp -a /usr/lib64/qemu/*.so "${APPDIR}/usr/lib64/qemu/"
fi
cp -a /usr/share/qemu "${APPDIR}/usr/share/qemu"

if [ "${ARCH}" = "aarch64" ] && [ -d /usr/share/edk2/aarch64 ]; then
    mkdir -p "${APPDIR}/usr/share/edk2"
    cp -a /usr/share/edk2/aarch64 "${APPDIR}/usr/share/edk2/aarch64"
elif [ -d /usr/share/edk2/ovmf ]; then
    mkdir -p "${APPDIR}/usr/share/edk2"
    cp -a /usr/share/edk2/ovmf "${APPDIR}/usr/share/edk2/ovmf"
fi

# 3. Python stdlib + PyGObject/pycairo + Runciter app + pure-Python deps
cp -a "/usr/lib64/python${PYVER}/." "${APPDIR}/usr/lib64/python${PYVER}/"
if [ -d "/usr/lib/python${PYVER}" ]; then
    cp -a "/usr/lib/python${PYVER}/." "${APPDIR}/usr/lib/python${PYVER}/"
fi
# Trim unneeded stdlib caches/tests to keep AppImage size reasonable
find "${APPDIR}/usr/lib/python${PYVER}" "${APPDIR}/usr/lib64/python${PYVER}" \
    \( -name '__pycache__' -o -name 'test' -o -name 'tests' -o -name 'idlelib' -o -name 'tkinter' \) \
    -prune -exec rm -rf {} + 2>/dev/null || true

cp -a "${ROOT_DIR}/src/runciter" "${APPDIR}/usr/share/runciter/runciter"
python3 -m pip install --no-deps --no-compile --target "${APPDIR}/usr/share/runciter" \
    qemu-qmp tomli-w

# 4. libmks (compiled from source into /usr/local/lib64) + GI typelibs
cp -a /usr/local/lib64/libmks*.so* "${APPDIR}/usr/lib64/"
cp -a /usr/local/lib64/girepository-1.0/Mks-1.typelib "${APPDIR}/usr/lib64/girepository-1.0/"

TYPELIBS=(
    Adw-1.typelib
    Dex-1.typelib
    Gdk-4.0.typelib
    GdkPixbuf-2.0.typelib
    GdkWayland-4.0.typelib
    GdkX11-4.0.typelib
    Gio-2.0.typelib
    GLib-2.0.typelib
    GModule-2.0.typelib
    GObject-2.0.typelib
    Graphene-1.0.typelib
    Gsk-4.0.typelib
    Gtk-4.0.typelib
    HarfBuzz-0.0.typelib
    Pango-1.0.typelib
    PangoCairo-1.0.typelib
    Vte-3.91.typelib
    Vulkan-1.0.typelib
    cairo-1.0.typelib
    freetype2-2.0.typelib
    xlib-2.0.typelib
)
for tl in "${TYPELIBS[@]}"; do
    if [ -f "/usr/lib64/girepository-1.0/${tl}" ]; then
        cp -L "/usr/lib64/girepository-1.0/${tl}" "${APPDIR}/usr/lib64/girepository-1.0/${tl}"
    fi
done

# 5. GSettings schemas, desktop entry, icon, and metainfo
cp -a /usr/share/glib-2.0/schemas/*.xml "${APPDIR}/usr/share/glib-2.0/schemas/" 2>/dev/null || true
glib-compile-schemas "${APPDIR}/usr/share/glib-2.0/schemas"

APP_ID="io.github.rramirezacosta.runciter"
install -Dm644 "${ROOT_DIR}/data/${APP_ID}.desktop" \
    "${APPDIR}/usr/share/applications/${APP_ID}.desktop"
install -Dm644 "${ROOT_DIR}/data/${APP_ID}.metainfo.xml" \
    "${APPDIR}/usr/share/metainfo/${APP_ID}.metainfo.xml"
for size in 16 24 32 48 64 128 256 512; do
    install -Dm644 "${ROOT_DIR}/data/icons/hicolor/${size}x${size}/apps/${APP_ID}.png" \
        "${APPDIR}/usr/share/icons/hicolor/${size}x${size}/apps/${APP_ID}.png"
done

cp "${APPDIR}/usr/share/applications/${APP_ID}.desktop" "${APPDIR}/${APP_ID}.desktop"
cp "${APPDIR}/usr/share/icons/hicolor/256x256/apps/${APP_ID}.png" "${APPDIR}/${APP_ID}.png"
ln -sf "${APP_ID}.png" "${APPDIR}/.DirIcon"
install -Dm755 "${APPIMAGE_AUX}/AppRun" "${APPDIR}/AppRun"

# 6. Bundle shared libraries (excluding host glibc + GPU/driver libs)
mapfile -t EXCLUDE_PATTERNS < <(grep -vE '^\s*(#|$)' "${EXCLUDELIST}")

is_excluded() {
    local base="$1"
    local pat
    for pat in "${EXCLUDE_PATTERNS[@]}"; do
        # shellcheck disable=SC2053
        if [[ "${base}" == ${pat} ]]; then
            return 0
        fi
    done
    return 1
}

# Seed runtime libraries loaded via GI/dlopen that aren't directly linked by binaries
SEED_LIBS=(
    libgtk-4.so.1
    libadwaita-1.so.0
    libvte-2.91-gtk4.so.0
    libgirepository-2.0.so.0
    libpython"${PYVER}".so.1.0
    libvirglrenderer.so.1
    libslirp.so.0
    libtpms.so.0
)
for lib in "${SEED_LIBS[@]}"; do
    for dir in /usr/local/lib64 /usr/lib64; do
        if [ -e "${dir}/${lib}" ]; then
            cp -L "${dir}/${lib}" "${APPDIR}/usr/lib64/${lib}"
            break
        fi
    done
done

collect_deps() {
    local target="$1"
    local libpath base
    while IFS= read -r libpath; do
        [ -n "${libpath}" ] || continue
        [ -e "${libpath}" ] || continue
        base="$(basename "${libpath}")"
        if is_excluded "${base}"; then
            continue
        fi
        if [ ! -e "${APPDIR}/usr/lib64/${base}" ]; then
            cp -L "${libpath}" "${APPDIR}/usr/lib64/${base}"
        fi
    done < <(
        LD_LIBRARY_PATH="/usr/local/lib64:/usr/lib64:${APPDIR}/usr/lib64" \
            ldd "${target}" 2>/dev/null \
            | awk '/=> \// {print $3}'
    )
}

echo "==> Collecting shared library dependencies..."
# Fixed-point loop until no new libraries are copied
prev_count=0
while true; do
    while IFS= read -r elf; do
        collect_deps "${elf}"
    done < <(
        find "${APPDIR}/usr/bin" "${APPDIR}/usr/libexec" "${APPDIR}/usr/lib64" \
            -maxdepth 2 -type f \( -executable -o -name '*.so*' \)
    )
    while IFS= read -r pyext; do
        collect_deps "${pyext}"
    done < <(
        find "${APPDIR}/usr/lib64/python${PYVER}" -type f -name '*.so'
    )
    curr_count="$(find "${APPDIR}/usr/lib64" -maxdepth 1 -type f | wc -l)"
    if [ "${curr_count}" -eq "${prev_count}" ]; then
        break
    fi
    prev_count="${curr_count}"
done

# 7. Pack the AppImage
echo "==> Packing ${OUTPUT}"
APPIMAGE_EXTRACT_AND_RUN=1 ARCH="${ARCH}" \
    appimagetool --no-appstream "${APPDIR}" "${OUTPUT}"
chmod +x "${OUTPUT}"
echo "==> Built ${OUTPUT}"
