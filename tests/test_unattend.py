"""Tests for Windows unattended install (`autounattend.xml` and media helpers)."""

from __future__ import annotations

import stat
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from runciter.core import presets, unattend

NS = {"u": "urn:schemas-microsoft-com:unattend"}


def test_render_uefi_x86_64_xml_structure() -> None:
    cfg = unattend.UnattendConfig(
        username="alice",
        password="P&ss<word>",
        computer_name="My Win11 VM!",
        locale="es-MX",
        timezone="Central Standard Time (Mexico)",
        product_key="AAAAA-BBBBB-CCCCC-DDDDD-EEEEE",
        firmware="uefi",
        arch="x86_64",
        auto_logon=True,
        bypass_checks=True,
        install_virtio_tools=True,
    )
    xml_text = unattend.render_autounattend_xml(cfg)
    root = ET.fromstring(xml_text)

    passes = [s.attrib["pass"] for s in root.findall("u:settings", NS)]
    assert passes == ["windowsPE", "specialize", "oobeSystem"]

    # Escaped password survived XML roundtrip cleanly
    pw_values = [el.text for el in root.findall(".//u:Password/u:Value", NS)]
    assert pw_values == ["P&ss<word>", "P&ss<word>"]

    # Computer name sanitized to NetBIOS rules
    comp_name = root.findtext(".//u:ComputerName", namespaces=NS)
    assert comp_name == "My-Win11-VM"

    # UEFI GPT partition layout targets PartitionID 3
    assert root.findtext(".//u:InstallTo/u:PartitionID", namespaces=NS) == "3"

    # BypassNRO, OOBEZDP network disable, & LabConfig bypasses present
    sync_paths = [el.text or "" for el in root.findall(".//u:RunSynchronousCommand/u:Path", NS)]
    assert any("BypassNRO" in p for p in sync_paths)
    assert any("Disable-NetAdapter" in p for p in sync_paths)
    assert any("BypassTPMCheck" in p for p in sync_paths)

    # FirstLogonCommands re-enables network and installs VirtIO guest tools
    first_logon = root.findall(".//u:FirstLogonCommands/u:SynchronousCommand/u:CommandLine", NS)
    first_logon_cmds = [el.text or "" for el in first_logon]
    assert len(first_logon_cmds) == 2
    assert "Enable-NetAdapter" in first_logon_cmds[0]
    assert "runciter-firstlogon.ps1" in first_logon_cmds[1]


def test_product_key_element_is_omitted_when_empty() -> None:
    xml_text = unattend.render_autounattend_xml(unattend.UnattendConfig(username="alice"))
    root = ET.fromstring(xml_text)
    assert root.findall(".//u:ProductKey", NS) == []

    with_key = unattend.render_autounattend_xml(
        unattend.UnattendConfig(username="alice", product_key="AAAAA-BBBBB-CCCCC-DDDDD-EEEEE")
    )
    assert "<ProductKey>" in with_key


def test_render_bios_arm64_no_virtio_no_bypass() -> None:
    cfg = unattend.UnattendConfig(
        username="bob",
        password="",
        computer_name="12345",
        firmware="bios",
        arch="aarch64",
        auto_logon=False,
        bypass_checks=False,
        install_virtio_tools=False,
    )
    root = ET.fromstring(unattend.render_autounattend_xml(cfg))
    assert root.findtext(".//u:InstallTo/u:PartitionID", namespaces=NS) == "2"
    assert root.findtext(".//u:ComputerName", namespaces=NS) == "WIN-VM"
    assert root.find(".//u:AutoLogon", NS) is None
    first_logon = root.findall(".//u:FirstLogonCommands/u:SynchronousCommand/u:CommandLine", NS)
    assert len(first_logon) == 1
    assert "Enable-NetAdapter" in (first_logon[0].text or "")
    comps = root.findall(".//u:component", NS)
    assert all(c.attrib["processorArchitecture"] == "arm64" for c in comps)


@pytest.mark.parametrize(
    "bad_name",
    ["", "   ", "Administrator", "Guest", "user/name", "a" * 21, "trailing."],
)
def test_validate_username_rejects_invalid(bad_name: str) -> None:
    with pytest.raises(ValueError):
        unattend.validate_username(bad_name)


def test_build_and_attach_detach_unattend_iso(tmp_path: Path) -> None:
    vm = presets.build_vm("Windows 11", preset_id="windows11", iso_path="/isos/win11.iso")
    iso_path = unattend.unattend_iso_path(tmp_path)
    unattend.build_unattend_iso(iso_path, unattend.UnattendConfig(username="alice"))

    assert iso_path.is_file()
    assert stat.S_IMODE(iso_path.stat().st_mode) == 0o600

    unattend.attach_unattend_iso(vm, unattend.UNATTEND_FILENAME)
    assert unattend.has_unattend_iso(vm)
    assert len(vm.media) == 2

    removed = unattend.detach_unattend_iso(vm, delete_file=iso_path)
    assert removed
    assert not unattend.has_unattend_iso(vm)
    assert not iso_path.exists()
