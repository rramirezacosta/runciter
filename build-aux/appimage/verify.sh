#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
EXCLUDELIST="${ROOT_DIR}/build-aux/appimage/excludelist"
APPIMAGE="${1:-}"

if [ -z "${APPIMAGE}" ] || [ ! -x "${APPIMAGE}" ]; then
    echo "Usage: $0 <path/to/Runciter-*.AppImage>" >&2
    exit 1
fi

ARCH="${ARCH:-$(uname -m)}"
TMPDIR="$(mktemp -d)"
trap 'rm -rf "${TMPDIR}"' EXIT

echo "==> Extracting ${APPIMAGE} for audit"
(
    cd "${TMPDIR}"
    APPIMAGE_EXTRACT_AND_RUN=1 "${APPIMAGE}" --appimage-extract >/dev/null
)
APPDIR="${TMPDIR}/squashfs-root"

echo "==> Auditing bundled libraries against excludelist"
mapfile -t EXCLUDE_PATTERNS < <(grep -vE '^\s*(#|$)' "${EXCLUDELIST}")
leaked=0
for lib in "${APPDIR}/usr/lib64"/*.so*; do
    [ -e "${lib}" ] || continue
    base="$(basename "${lib}")"
    for pat in "${EXCLUDE_PATTERNS[@]}"; do
        # shellcheck disable=SC2053
        if [[ "${base}" == ${pat} ]]; then
            echo "ERROR: excluded library leaked into AppDir: ${base} (matched ${pat})" >&2
            leaked=1
        fi
    done
done
if [ "${leaked}" -ne 0 ]; then
    exit 1
fi

echo "==> Checking CLI invocation (--help)"
APPIMAGE_EXTRACT_AND_RUN=1 "${APPIMAGE}" --help >/dev/null

echo "==> Checking bundled QEMU dbus display backend"
QEMU_DISPLAYS="$("${APPDIR}/usr/bin/qemu-system-${ARCH}" -display help)"
if ! grep -qx "dbus" <<<"${QEMU_DISPLAYS}"; then
    echo "ERROR: bundled qemu-system-${ARCH} does not advertise 'dbus' display" >&2
    exit 1
fi

echo "==> Checking bundled virtiofsd"
if [ ! -x "${APPDIR}/usr/libexec/virtiofsd" ]; then
    echo "ERROR: virtiofsd missing from AppDir" >&2
    exit 1
fi
LD_LIBRARY_PATH="${APPDIR}/usr/lib64" "${APPDIR}/usr/libexec/virtiofsd" --version >/dev/null

echo "==> Checking bundled libmks typelib"
if [ ! -f "${APPDIR}/usr/lib64/girepository-1.0/Mks-1.typelib" ]; then
    echo "ERROR: Mks-1.typelib missing from AppDir" >&2
    exit 1
fi

echo "==> Verification passed for ${APPIMAGE}"
