"""Windows unattended installation (`autounattend.xml` + ISO packaging).

Pure Python (no GTK, no external ISO tools). Generates an `autounattend.xml`
answer file for Windows 10/11 and packages it into a private (`0600`) ISO 9660
image attached as a secondary CD-ROM during installation.
"""

from __future__ import annotations

import contextlib
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from runciter.core import iso9660
from runciter.core.models import MediaConfig, VmConfig

UNATTEND_MEDIA_ID = "unattend"
UNATTEND_DEVICE_ID = "cdrom-unattend"
UNATTEND_FILENAME = "unattend.iso"

_UNATTEND_NS = "urn:schemas-microsoft-com:unattend"
_WCM_NS = "http://schemas.microsoft.com/WMIConfig/2002/State"

COMMON_LOCALES: tuple[tuple[str, str], ...] = (
    ("en-US", "English (United States)"),
    ("en-GB", "English (United Kingdom)"),
    ("es-ES", "Español (España)"),
    ("es-MX", "Español (México)"),
    ("fr-FR", "Français (France)"),
    ("de-DE", "Deutsch (Deutschland)"),
    ("pt-BR", "Português (Brasil)"),
    ("it-IT", "Italiano (Italia)"),
    ("nl-NL", "Nederlands (Nederland)"),
    ("pl-PL", "Polski (Polska)"),
    ("ja-JP", "日本語 (日本)"),
    ("zh-CN", "中文 (简体)"),
)

_LOCALE_CODES: frozenset[str] = frozenset(code for code, _label in COMMON_LOCALES)

_FORBIDDEN_USER_CHARS = set('\\/"[]:|<>+=;,?*@')
_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_RESERVED_USERNAMES = frozenset(
    {
        "administrator",
        "guest",
        "defaultaccount",
        "wdagutilityaccount",
        "system",
        "localservice",
        "networkservice",
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)

_IANA_TO_WINDOWS_TZ: dict[str, str] = {
    "UTC": "UTC",
    "Etc/UTC": "UTC",
    "Etc/GMT": "UTC",
    "America/New_York": "Eastern Standard Time",
    "America/Toronto": "Eastern Standard Time",
    "America/Chicago": "Central Standard Time",
    "America/Mexico_City": "Central Standard Time (Mexico)",
    "America/Denver": "Mountain Standard Time",
    "America/Phoenix": "US Mountain Standard Time",
    "America/Los_Angeles": "Pacific Standard Time",
    "America/Vancouver": "Pacific Standard Time",
    "America/Sao_Paulo": "E. South America Standard Time",
    "America/Argentina/Buenos_Aires": "Argentina Standard Time",
    "America/Bogota": "SA Pacific Standard Time",
    "Europe/London": "GMT Standard Time",
    "Europe/Dublin": "GMT Standard Time",
    "Europe/Madrid": "Romance Standard Time",
    "Europe/Paris": "Romance Standard Time",
    "Europe/Berlin": "W. Europe Standard Time",
    "Europe/Rome": "W. Europe Standard Time",
    "Europe/Amsterdam": "W. Europe Standard Time",
    "Europe/Warsaw": "Central European Standard Time",
    "Asia/Tokyo": "Tokyo Standard Time",
    "Asia/Shanghai": "China Standard Time",
    "Asia/Kolkata": "India Standard Time",
    "Australia/Sydney": "AUS Eastern Standard Time",
}

_FIRSTLOGON_SCRIPT = """\
# Runciter first-logon helper: install VirtIO Windows guest tools from CD-ROM only.
$ErrorActionPreference = 'SilentlyContinue'
$drives = Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=5'
foreach ($drive in $drives) {
    $installer = Join-Path ($drive.DeviceID + '\\') 'virtio-win-guest-tools.exe'
    if (Test-Path $installer) {
        Start-Process -FilePath $installer -ArgumentList '/install', '/quiet', '/norestart' -Wait
        break
    }
}
"""


@dataclass(slots=True)
class UnattendConfig:
    """User-facing options for an unattended Windows installation."""

    username: str = "user"
    password: str = ""
    computer_name: str = ""
    locale: str = "en-US"
    timezone: str = ""
    product_key: str = ""
    edition_index: int = 1
    firmware: str = "uefi"
    arch: str = "x86_64"
    auto_logon: bool = True
    bypass_checks: bool = False
    install_virtio_tools: bool = True


def _validate_xml_text(value: str, field_name: str) -> str:
    if _XML_ILLEGAL_RE.search(value):
        raise ValueError(f"{field_name} contains unsupported control characters")
    return value


def validate_username(raw: str) -> str:
    """Validate a Windows local username; raises ValueError if invalid."""
    name = raw.strip()
    if not name:
        raise ValueError("Windows username must not be empty")
    if len(name) > 20:
        raise ValueError("Windows username must be 20 characters or fewer")
    if _XML_ILLEGAL_RE.search(name):
        raise ValueError("Windows username contains unsupported control characters")
    if any(ch in _FORBIDDEN_USER_CHARS for ch in name) or name.endswith("."):
        raise ValueError("Windows username contains unsupported characters")
    if name.lower() in _RESERVED_USERNAMES:
        raise ValueError(f"{name!r} is a reserved Windows account name")
    return name


def default_username() -> str:
    """Best-effort default local username from host $USER, falling back to 'user'."""
    candidate = re.sub(r"[^a-zA-Z0-9._-]", "", os.environ.get("USER", "").strip())[:20].rstrip(".")
    try:
        return validate_username(candidate)
    except ValueError:
        return "user"


def sanitize_computer_name(raw: str) -> str:
    """Convert a VM name into a valid NetBIOS/Windows computer name (<= 15 chars)."""
    cleaned = re.sub(r"[^a-zA-Z0-9-]+", "-", raw.strip()).strip("-")
    cleaned = cleaned[:15].rstrip("-")
    if not cleaned or cleaned.isdigit():
        return "WIN-VM"
    return cleaned


def detect_host_locale() -> str:
    """Detect a supported Windows locale code from host LANG/LC_ALL."""
    raw = os.environ.get("LC_ALL") or os.environ.get("LANG") or ""
    code = raw.split(".", 1)[0].split("@", 1)[0].replace("_", "-")
    if code in _LOCALE_CODES:
        return code
    lang = code.split("-", 1)[0].lower()
    for known, _label in COMMON_LOCALES:
        if known.lower().startswith(f"{lang}-"):
            return known
    return "en-US"


def detect_windows_timezone() -> str:
    """Map the host's IANA timezone to a Windows timezone name, defaulting to UTC."""
    try:
        target = os.readlink("/etc/localtime")
    except OSError:
        return "UTC"
    marker = "zoneinfo/"
    idx = target.find(marker)
    if idx == -1:
        return "UTC"
    iana = target[idx + len(marker) :]
    return _IANA_TO_WINDOWS_TZ.get(iana, "UTC")


def _win_arch(arch: str) -> str:
    return "arm64" if arch == "aarch64" else "amd64"


def _sub(parent: ET.Element, tag: str, text: str | None = None, **attrib: str) -> ET.Element:
    elem = ET.SubElement(parent, tag, attrib)
    if text is not None:
        elem.text = text
    return elem


def _component(settings: ET.Element, name: str, win_arch: str) -> ET.Element:
    return ET.SubElement(
        settings,
        "component",
        {
            "name": name,
            "processorArchitecture": win_arch,
            "publicKeyToken": "31bf3856ad364e35",
            "language": "neutral",
            "versionScope": "nonSxS",
        },
    )


def _wcm_action(elem: ET.Element, action: str = "add") -> None:
    elem.set(f"{{{_WCM_NS}}}action", action)


def _add_sync_command(parent: ET.Element, order: int, path: str, description: str) -> ET.Element:
    cmd = _sub(parent, "RunSynchronousCommand")
    _wcm_action(cmd, "add")
    _sub(cmd, "Order", str(order))
    _sub(cmd, "Path", path)
    _sub(cmd, "Description", description)
    return cmd


def render_autounattend_xml(cfg: UnattendConfig) -> str:
    """Render a complete 3-pass Windows `autounattend.xml` document."""
    username = validate_username(cfg.username)
    password = _validate_xml_text(cfg.password, "Windows password")
    computer_name = sanitize_computer_name(cfg.computer_name)
    locale = _validate_xml_text(cfg.locale.strip() or "en-US", "Windows locale")
    timezone = _validate_xml_text(
        cfg.timezone.strip() or detect_windows_timezone(), "Windows timezone"
    )
    product_key = _validate_xml_text(cfg.product_key.strip(), "Windows product key")
    win_arch = _win_arch(cfg.arch)
    uefi = cfg.firmware == "uefi"

    ET.register_namespace("", _UNATTEND_NS)
    ET.register_namespace("wcm", _WCM_NS)
    root = ET.Element(f"{{{_UNATTEND_NS}}}unattend")

    # -- Pass 1: windowsPE --------------------------------------------------
    pe = _sub(root, "settings", pass_="windowsPE")
    # ElementTree uses the literal attribute name; rename pass_ -> pass.
    pe.attrib["pass"] = pe.attrib.pop("pass_")

    intl_pe = _component(pe, "Microsoft-Windows-International-Core-WinPE", win_arch)
    setup_ui = _sub(intl_pe, "SetupUILanguage")
    _sub(setup_ui, "UILanguage", locale)
    _sub(intl_pe, "InputLocale", locale)
    _sub(intl_pe, "SystemLocale", locale)
    _sub(intl_pe, "UILanguage", locale)
    _sub(intl_pe, "UILanguageFallback", "en-US")
    _sub(intl_pe, "UserLocale", locale)

    setup = _component(pe, "Microsoft-Windows-Setup", win_arch)
    disk_cfg = _sub(setup, "DiskConfiguration")
    disk = _sub(disk_cfg, "Disk")
    _wcm_action(disk, "add")
    _sub(disk, "DiskID", "0")
    _sub(disk, "WillWipeDisk", "true")

    create_parts = _sub(disk, "CreatePartitions")
    modify_parts = _sub(disk, "ModifyPartitions")
    if uefi:
        p1 = _sub(create_parts, "CreatePartition")
        _wcm_action(p1, "add")
        _sub(p1, "Order", "1")
        _sub(p1, "Type", "EFI")
        _sub(p1, "Size", "100")

        p2 = _sub(create_parts, "CreatePartition")
        _wcm_action(p2, "add")
        _sub(p2, "Order", "2")
        _sub(p2, "Type", "MSR")
        _sub(p2, "Size", "16")

        p3 = _sub(create_parts, "CreatePartition")
        _wcm_action(p3, "add")
        _sub(p3, "Order", "3")
        _sub(p3, "Type", "Primary")
        _sub(p3, "Extend", "true")

        m1 = _sub(modify_parts, "ModifyPartition")
        _wcm_action(m1, "add")
        _sub(m1, "Order", "1")
        _sub(m1, "PartitionID", "1")
        _sub(m1, "Format", "FAT32")
        _sub(m1, "Label", "System")

        m2 = _sub(modify_parts, "ModifyPartition")
        _wcm_action(m2, "add")
        _sub(m2, "Order", "2")
        _sub(m2, "PartitionID", "3")
        _sub(m2, "Format", "NTFS")
        _sub(m2, "Label", "Windows")
        _sub(m2, "Letter", "C")
        install_partition = "3"
    else:
        p1 = _sub(create_parts, "CreatePartition")
        _wcm_action(p1, "add")
        _sub(p1, "Order", "1")
        _sub(p1, "Type", "Primary")
        _sub(p1, "Size", "100")

        p2 = _sub(create_parts, "CreatePartition")
        _wcm_action(p2, "add")
        _sub(p2, "Order", "2")
        _sub(p2, "Type", "Primary")
        _sub(p2, "Extend", "true")

        m1 = _sub(modify_parts, "ModifyPartition")
        _wcm_action(m1, "add")
        _sub(m1, "Order", "1")
        _sub(m1, "PartitionID", "1")
        _sub(m1, "Active", "true")
        _sub(m1, "Format", "NTFS")
        _sub(m1, "Label", "System")

        m2 = _sub(modify_parts, "ModifyPartition")
        _wcm_action(m2, "add")
        _sub(m2, "Order", "2")
        _sub(m2, "PartitionID", "2")
        _sub(m2, "Format", "NTFS")
        _sub(m2, "Label", "Windows")
        _sub(m2, "Letter", "C")
        install_partition = "2"

    img_install = _sub(setup, "ImageInstall")
    os_image = _sub(img_install, "OSImage")
    install_from = _sub(os_image, "InstallFrom")
    meta = _sub(install_from, "MetaData")
    _wcm_action(meta, "add")
    _sub(meta, "Key", "/IMAGE/INDEX")
    _sub(meta, "Value", str(max(1, cfg.edition_index)))
    install_to = _sub(os_image, "InstallTo")
    _sub(install_to, "DiskID", "0")
    _sub(install_to, "PartitionID", install_partition)

    user_data = _sub(setup, "UserData")
    _sub(user_data, "AcceptEula", "true")
    if product_key:
        pk = _sub(user_data, "ProductKey")
        _sub(pk, "Key", product_key)
        _sub(pk, "WillShowUI", "OnError")

    if cfg.bypass_checks:
        run_sync = _sub(setup, "RunSynchronous")
        _add_sync_command(
            run_sync,
            1,
            r"reg add HKLM\SYSTEM\Setup\LabConfig /v BypassTPMCheck /t REG_DWORD /d 1 /f",
            "Bypass TPM check",
        )
        _add_sync_command(
            run_sync,
            2,
            r"reg add HKLM\SYSTEM\Setup\LabConfig /v BypassSecureBootCheck /t REG_DWORD /d 1 /f",
            "Bypass Secure Boot check",
        )
        _add_sync_command(
            run_sync,
            3,
            r"reg add HKLM\SYSTEM\Setup\LabConfig /v BypassRAMCheck /t REG_DWORD /d 1 /f",
            "Bypass RAM check",
        )

    # -- Pass 2: specialize -------------------------------------------------
    spec = ET.SubElement(root, "settings", {"pass": "specialize"})
    shell_spec = _component(spec, "Microsoft-Windows-Shell-Setup", win_arch)
    _sub(shell_spec, "ComputerName", computer_name)
    _sub(shell_spec, "TimeZone", timezone)
    if product_key:
        _sub(shell_spec, "ProductKey", product_key)

    deploy_spec = _component(spec, "Microsoft-Windows-Deployment", win_arch)
    spec_sync = _sub(deploy_spec, "RunSynchronous")
    _add_sync_command(
        spec_sync,
        1,
        r"reg add HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\OOBE "
        r"/v BypassNRO /t REG_DWORD /d 1 /f",
        "Allow local account during Windows 11 OOBE",
    )
    _add_sync_command(
        spec_sync,
        2,
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "'
        "Get-NetAdapter -ErrorAction SilentlyContinue | "
        'Disable-NetAdapter -Confirm:$false -ErrorAction SilentlyContinue"',
        "Disable network adapters during OOBE to skip OOBEZDP",
    )

    # -- Pass 3: oobeSystem -------------------------------------------------
    oobe_pass = ET.SubElement(root, "settings", {"pass": "oobeSystem"})
    intl_oobe = _component(oobe_pass, "Microsoft-Windows-International-Core", win_arch)
    _sub(intl_oobe, "InputLocale", locale)
    _sub(intl_oobe, "SystemLocale", locale)
    _sub(intl_oobe, "UILanguage", locale)
    _sub(intl_oobe, "UILanguageFallback", "en-US")
    _sub(intl_oobe, "UserLocale", locale)

    shell_oobe = _component(oobe_pass, "Microsoft-Windows-Shell-Setup", win_arch)
    oobe = _sub(shell_oobe, "OOBE")
    _sub(oobe, "HideEULAPage", "true")
    _sub(oobe, "HideLocalAccountScreen", "true")
    _sub(oobe, "HideOEMRegistrationScreen", "true")
    _sub(oobe, "HideOnlineAccountScreens", "true")
    _sub(oobe, "HideWirelessSetupInOOBE", "true")
    _sub(oobe, "ProtectYourPC", "3")

    accounts = _sub(shell_oobe, "UserAccounts")
    local_accounts = _sub(accounts, "LocalAccounts")
    acct = _sub(local_accounts, "LocalAccount")
    _wcm_action(acct, "add")
    _sub(acct, "Name", username)
    _sub(acct, "DisplayName", username)
    _sub(acct, "Group", "Administrators")
    acct_pw = _sub(acct, "Password")
    _sub(acct_pw, "Value", password)
    _sub(acct_pw, "PlainText", "true")

    if cfg.auto_logon:
        auto = _sub(shell_oobe, "AutoLogon")
        _sub(auto, "Enabled", "true")
        _sub(auto, "Username", username)
        _sub(auto, "LogonCount", "999999")
        auto_pw = _sub(auto, "Password")
        _sub(auto_pw, "Value", password)
        _sub(auto_pw, "PlainText", "true")

    first_logon = _sub(shell_oobe, "FirstLogonCommands")
    net_cmd = _sub(first_logon, "SynchronousCommand")
    _wcm_action(net_cmd, "add")
    _sub(net_cmd, "Order", "1")
    _sub(net_cmd, "Description", "Re-enable network adapters after OOBE")
    _sub(
        net_cmd,
        "CommandLine",
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "'
        "Get-NetAdapter -ErrorAction SilentlyContinue | "
        'Enable-NetAdapter -Confirm:$false -ErrorAction SilentlyContinue"',
    )

    if cfg.install_virtio_tools:
        cmd = _sub(first_logon, "SynchronousCommand")
        _wcm_action(cmd, "add")
        _sub(cmd, "Order", "2")
        _sub(cmd, "Description", "Install VirtIO Windows guest tools")
        _sub(
            cmd,
            "CommandLine",
            'powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "'
            "$s = Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=5' | "
            "Where-Object { $_.VolumeName -eq 'UNATTEND' } | ForEach-Object { "
            "Join-Path ($_.DeviceID + '\\') 'runciter-firstlogon.ps1' } | "
            "Where-Object { Test-Path $_ } | "
            'Select-Object -First 1; if ($s) { & $s }"',
        )

    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def build_unattend_iso(path: Path, cfg: UnattendConfig) -> Path:
    """Render `autounattend.xml` and write a private ISO 9660 image to `path`."""
    xml_bytes = render_autounattend_xml(cfg).encode("utf-8")
    files: dict[str, bytes] = {"autounattend.xml": xml_bytes}
    if cfg.install_virtio_tools:
        files["runciter-firstlogon.ps1"] = _FIRSTLOGON_SCRIPT.encode("utf-8")
    return iso9660.write_iso(path, files, volume_id="UNATTEND", mode=0o600)


# -- VmConfig media helpers ------------------------------------------------


def unattend_iso_path(vm_dir: Path) -> Path:
    """Default location of a VM's generated unattended install ISO."""
    return vm_dir / UNATTEND_FILENAME


def is_unattend_media(media: MediaConfig) -> bool:
    """True when `media` represents a Runciter-generated unattended install ISO."""
    if media.id == UNATTEND_MEDIA_ID:
        return True
    return Path(media.path).name.lower() == UNATTEND_FILENAME


def has_unattend_iso(vm: VmConfig) -> bool:
    """True when `vm` currently has an attached unattended install ISO."""
    return any(item.attached and is_unattend_media(item) for item in vm.media)


def attach_unattend_iso(vm: VmConfig, iso_path: Path | str) -> MediaConfig:
    """Attach (or update) the unattended install ISO on `vm`."""
    resolved = str(iso_path)
    for item in vm.media:
        if is_unattend_media(item):
            item.id = UNATTEND_MEDIA_ID
            item.type = "cdrom"
            item.path = resolved
            item.attached = True
            return item
    entry = MediaConfig(id=UNATTEND_MEDIA_ID, type="cdrom", path=resolved, attached=True)
    vm.media.append(entry)
    return entry


def detach_unattend_iso(vm: VmConfig, *, delete_file: Path | None = None) -> bool:
    """Remove unattended install media from `vm.media` and optionally delete the ISO file."""
    before = len(vm.media)
    vm.media = [item for item in vm.media if not is_unattend_media(item)]
    if delete_file is not None:
        with contextlib.suppress(OSError):
            delete_file.unlink()
    return len(vm.media) != before
