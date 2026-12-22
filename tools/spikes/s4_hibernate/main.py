#!/usr/bin/env python3
"""S4 spike: hibernate-to-disk via QEMU migration-to-file.

Answers the Phase 0 questions before implementing hibernate in the app:

1. Does `-incoming defer` + QMP `migrate-incoming` round-trip a VM state file?
2. Does the `file:` migration transport work, or do we need `exec:cat`?
3. Do `virtio-vga-gl`/blob VMs migrate, or does QEMU install a migration blocker?
4. What happens to pflash NVRAM files across save/restore?

Each scenario boots QEMU (no guest OS needed), pauses it, dumps a RAM window,
migrates to a file, quits, restarts with `-incoming defer`, loads the state and
compares the RAM window byte-for-byte.

Run from the repo root:

    .venv/bin/python tools/spikes/s4_hibernate/main.py
    .venv/bin/python tools/spikes/s4_hibernate/main.py --tcg --only bios-file
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "src"))

from runciter.core import host, presets, qemu_args, storage  # noqa: E402
from runciter.core.display import PrivateBus  # noqa: E402
from runciter.core.models import DiskConfig  # noqa: E402
from runciter.core.qmp import QmpClient, QmpError  # noqa: E402

RAM_DUMP_ADDR = 0x100000
RAM_DUMP_SIZE = 0x100000  # 1 MiB
MIGRATE_TIMEOUT = 180.0


@dataclass
class Scenario:
    name: str
    description: str
    gl: bool = False
    display: str = "none"
    uefi: bool = False
    transport: str = "file"  # "file" | "exec"
    disk: bool = False


@dataclass
class Result:
    name: str
    status: str = "not run"  # ok | partial | failed | skipped
    migrate_status: str = ""
    migrate_time_s: float = 0.0
    state_size: int = 0
    restore_status: str = ""
    ram_match: bool | None = None
    nvram_after_save: str = ""
    nvram_after_restore: str = ""
    disk_after_save: str = ""
    disk_after_restore: str = ""
    error: str = ""
    notes: list[str] = field(default_factory=list)


def file_hash(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    except OSError:
        return "missing"


def tail(path: Path, limit: int = 2000) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    return data[-limit:].decode("utf-8", "replace").strip()


async def start_qemu(
    vm,
    paths: qemu_args.RuntimePaths,
    options: qemu_args.LaunchOptions,
    *,
    incoming: bool,
    bus_address: str | None,
) -> tuple[asyncio.subprocess.Process, QmpClient, str]:
    """Spawn QEMU and connect QMP. Returns (process, qmp, error)."""
    qmp_path = paths.runtime_dir / "qmp.sock"
    for stale in (qmp_path, paths.runtime_dir / "qemu.pid"):
        stale.unlink(missing_ok=True)
    argv = qemu_args.build_argv(vm, paths, options)
    if incoming:
        argv += ["-incoming", "defer"]
    env = dict(os.environ)
    if bus_address:
        env["DBUS_SESSION_BUS_ADDRESS"] = bus_address
    with open(paths.log_path, "ab") as log_handle:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=log_handle,
            stderr=log_handle,
            env=env,
        )
    qmp = QmpClient(qmp_path)
    try:
        await qmp.connect(timeout=20)
    except Exception as exc:  # noqa: BLE001 - spike: report anything
        if process.returncode is None:
            process.kill()
        await process.wait()
        return process, qmp, f"{exc}\n{tail(paths.log_path)}"
    return process, qmp, ""


async def wait_migration(qmp: QmpClient, process: asyncio.subprocess.Process) -> dict:
    deadline = time.monotonic() + MIGRATE_TIMEOUT
    last: dict = {}
    while time.monotonic() < deadline:
        try:
            last = await qmp.execute("query-migrate", timeout=10)
        except QmpError as exc:
            if process.returncode is not None:
                return {"status": "failed", "error-desc": str(exc)}
            raise
        status = str(last.get("status", ""))
        if status in ("completed", "failed", "cancelled"):
            return last
        if process.returncode is not None:
            return {"status": "failed", "error-desc": "QEMU exited during migration"}
        await asyncio.sleep(0.2)
    return {"status": "failed", "error-desc": f"timed out after {MIGRATE_TIMEOUT}s"}


async def wait_incoming(qmp: QmpClient, process: asyncio.subprocess.Process) -> tuple[str, str]:
    """Wait for an incoming migration to finish. Returns (status, error)."""
    deadline = time.monotonic() + MIGRATE_TIMEOUT
    last_status = ""
    while time.monotonic() < deadline:
        if process.returncode is not None:
            return "failed", "QEMU exited during incoming migration"
        try:
            mig = await qmp.execute("query-migrate", timeout=10)
            run = await qmp.execute("query-status", timeout=10)
        except QmpError as exc:
            return "failed", str(exc)
        last_status = str(mig.get("status", ""))
        run_status = str(run.get("status", ""))
        if last_status == "failed":
            return "failed", str(mig.get("error-desc", "migration failed"))
        if last_status == "completed" and run_status != "inmigrate":
            return "completed", ""
        await asyncio.sleep(0.2)
    return "failed", f"incoming migration timed out (last status {last_status!r})"


async def dump_ram(qmp: QmpClient, path: Path) -> None:
    path.unlink(missing_ok=True)
    reply = await qmp.execute(
        "human-monitor-command",
        {"command-line": f'pmemsave 0x{RAM_DUMP_ADDR:x} 0x{RAM_DUMP_SIZE:x} "{path}"'},
        timeout=60,
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if path.exists() and path.stat().st_size == RAM_DUMP_SIZE:
            return
        await asyncio.sleep(0.05)
    size = path.stat().st_size if path.exists() else 0
    raise RuntimeError(f"pmemsave produced {size} bytes (hmp reply: {reply!r})")


async def run_scenario(sc: Scenario, *, accel: str, base: Path) -> Result:
    result = Result(name=sc.name)
    vm = presets.build_vm("S4 Spike", preset_id="generic", cpus=1, memory_mb=256)
    vm.disks = []
    vm.media = []
    vm.nics = []
    vm.shares = []
    vm.usb_devices = []
    vm.audio.enabled = False
    vm.display.gl = "on" if sc.gl else "off"
    vm.display.width, vm.display.height = 1024, 768

    work = Path(tempfile.mkdtemp(prefix=f"s4-{sc.name}-", dir=base))
    vm_dir = work / "vm"
    runtime = work / "run"
    vm_dir.mkdir()
    runtime.mkdir()
    log_path = work / "qemu.log"
    nvram = vm_dir / "nvram.fd"
    state_path = work / "state.bin"
    before, after = work / "before.bin", work / "after.bin"
    state_path.touch(mode=0o600)

    disk_path = work / "disk0.qcow2"
    if sc.disk:
        await storage.create_disk(disk_path, 1)
        vm.disks = [DiskConfig(id="d0", path=str(disk_path), boot_index=1)]

    firmware = None
    if sc.uefi:
        firmware = host.find_firmware("x86_64")
        if firmware is None:
            result.status = "skipped"
            result.error = "no edk2 firmware found"
            return result
        if firmware.vars_template is None:
            result.status = "skipped"
            result.error = "firmware has no VARS template; cannot test pflash NVRAM"
            return result
        shutil.copyfile(firmware.vars_template, nvram)

    paths = qemu_args.RuntimePaths(
        vm_dir=vm_dir,
        runtime_dir=runtime,
        log_path=log_path,
        nvram_path=nvram,
        disk_paths=(disk_path,) if sc.disk else (),
    )
    options = qemu_args.LaunchOptions(
        qemu_binary=host.find_qemu_binary("x86_64") or "qemu-system-x86_64",
        accel=accel,
        display=sc.display,
        gl=sc.gl,
        audio_backend="none",
        firmware=firmware,
    )

    bus: PrivateBus | None = None
    if sc.display == "dbus":
        if shutil.which("dbus-daemon") is None:
            result.status = "skipped"
            result.error = "dbus-daemon not installed"
            return result
        bus = await PrivateBus.start()

    process = qmp = None
    try:
        process, qmp, error = await start_qemu(
            vm, paths, options, incoming=False, bus_address=bus.address if bus else None
        )
        if error:
            result.status = "failed"
            result.error = f"QEMU did not start: {error}"
            return result

        await qmp.execute("stop", timeout=10)
        await dump_ram(qmp, before)

        uri = (
            f"file:{state_path}"
            if sc.transport == "file"
            else f"exec:cat > {shlex.quote(str(state_path))}"
        )
        load_uri = (
            f"file:{state_path}"
            if sc.transport == "file"
            else f"exec:cat < {shlex.quote(str(state_path))}"
        )
        started = time.monotonic()
        await qmp.execute("migrate-set-parameters", {"max-bandwidth": 0}, timeout=10)
        await qmp.execute("migrate", {"uri": uri}, timeout=30)
        mig = await wait_migration(qmp, process)
        result.migrate_time_s = round(time.monotonic() - started, 2)
        result.migrate_status = str(mig.get("status", "?"))
        result.state_size = state_path.stat().st_size if state_path.exists() else 0
        if result.migrate_status != "completed":
            result.status = "failed"
            result.error = f"migration {result.migrate_status}: {mig.get('error-desc', '')}"
            try:
                await qmp.execute("migrate_cancel", timeout=5)
                await qmp.execute("cont", timeout=5)
            except QmpError:
                pass
            return result

        result.nvram_after_save = file_hash(nvram)
        if sc.disk:
            st = disk_path.stat()
            result.disk_after_save = f"{st.st_size}/{st.st_mtime_ns}"
        await qmp.execute("quit", timeout=10)
        await process.wait()
        process = None
        qmp = None

        # -- restore ----------------------------------------------------
        process, qmp, error = await start_qemu(
            vm, paths, options, incoming=True, bus_address=bus.address if bus else None
        )
        if error:
            result.status = "partial"
            result.error = f"saved ok, restore QEMU did not start: {error}"
            return result

        try:
            await qmp.execute("migrate-incoming", {"uri": load_uri}, timeout=30)
        except QmpError as exc:
            result.status = "partial"
            result.restore_status = "command failed"
            result.error = str(exc)
            return result

        restore_status, restore_error = await wait_incoming(qmp, process)
        result.restore_status = restore_status
        if restore_status != "completed":
            result.status = "partial"
            result.error = f"restore failed: {restore_error}"
            return result

        result.nvram_after_restore = file_hash(nvram)
        if sc.disk:
            st = disk_path.stat()
            result.disk_after_restore = f"{st.st_size}/{st.st_mtime_ns}"
        await dump_ram(qmp, after)
        result.ram_match = before.read_bytes() == after.read_bytes()
        result.status = "ok" if result.ram_match else "partial"
        if not result.ram_match:
            result.error = "RAM window differs after restore"
        return result
    except Exception as exc:  # noqa: BLE001 - spike: report anything
        result.status = "failed"
        result.error = f"{type(exc).__name__}: {exc}"
        return result
    finally:
        if qmp is not None:
            await qmp.disconnect()
        if process is not None and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=10)
            except TimeoutError:
                process.kill()
                await process.wait()
        if bus is not None:
            await bus.stop()


SCENARIOS = [
    Scenario("bios-file", "BIOS, 2D virtio-vga, file: transport", transport="file"),
    Scenario("bios-exec", "BIOS, 2D virtio-vga, exec:cat transport", transport="exec"),
    Scenario("dbus-2d", "BIOS, 2D virtio-vga, private D-Bus display", display="dbus"),
    Scenario("uefi-pflash", "UEFI with pflash NVRAM, file: transport", uefi=True),
    Scenario("disk-qcow2", "BIOS, 2D, one qcow2 disk, file: transport", disk=True),
    Scenario("gl-none", "virtio-vga-gl blob=on, -display none", gl=True, display="none"),
    Scenario("gl-dbus", "virtio-vga-gl blob=on, private D-Bus display", gl=True, display="dbus"),
]


def render(results: list[Result], accel: str) -> str:
    qemu_version = "missing"
    binary = shutil.which("qemu-system-x86_64")
    if binary:
        out = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, check=False
        ).stdout
        qemu_version = out.splitlines()[0] if out else "unknown"
    lines = [
        "# S4 spike results - hibernate-to-disk",
        "",
        f"Generated {time.strftime('%Y-%m-%d %H:%M')} · QEMU {qemu_version} · accel={accel}",
        "",
        "| Scenario | Status | Migrate | State size | Restore | RAM match "
        "| NVRAM (save/restore) | Disk (save/restore) | Error |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        error = " ".join((r.error or "").splitlines())[:160].replace("|", "/")
        lines.append(
            f"| {r.name} | {r.status} | {r.migrate_status or '-'} "
            f"({r.migrate_time_s}s) | {r.state_size / 1e6:.1f} MB | "
            f"{r.restore_status or '-'} | "
            f"{'-' if r.ram_match is None else ('yes' if r.ram_match else 'NO')} | "
            f"{r.nvram_after_save or '-'} / {r.nvram_after_restore or '-'} | "
            f"{r.disk_after_save or '-'} / {r.disk_after_restore or '-'} | "
            f"{error} |"
        )
    return "\n".join(lines) + "\n"


async def main() -> int:
    parser = argparse.ArgumentParser(description="S4 hibernate-to-disk spike")
    parser.add_argument("--tcg", action="store_true", help="force TCG instead of KVM")
    parser.add_argument("--only", action="append", default=[], help="run only these scenario names")
    args = parser.parse_args()

    accel = "tcg" if args.tcg else qemu_args.accel_for()
    base = Path("/tmp/opencode")
    base.mkdir(parents=True, exist_ok=True)

    selected = [s for s in SCENARIOS if not args.only or s.name in args.only]
    results: list[Result] = []
    for sc in selected:
        print(f"== {sc.name}: {sc.description} ==", flush=True)
        result = await run_scenario(sc, accel=accel, base=base)
        results.append(result)
        print(
            f"   {result.status}: migrate={result.migrate_status or '-'} "
            f"restore={result.restore_status or '-'} ram_match={result.ram_match} "
            f"state={result.state_size / 1e6:.1f}MB {result.error}",
            flush=True,
        )

    report = render(results, accel)
    out = Path(__file__).resolve().parent / "RESULTS.md"
    out.write_text(report, encoding="utf-8")
    print()
    print(report)
    print(f"written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
