#!/usr/bin/env python3
"""Measure Runciter startup and sidebar filtering with many VMs (development aid).

Seeds an isolated XDG directory with N VM configs, starts the real app, and
reports the time to the first idle callback plus the cost of filtering the
sidebar. Requires a working display (X11, Wayland or Broadway).

Usage:
    python3 tools/scale_check.py [-n 60] [--max-startup 2.0]

Exits non-zero when startup exceeds --max-startup (the 0.1 goal is 2 s).
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-n", "--vms", type=int, default=60, help="number of VMs to seed")
    parser.add_argument(
        "--max-startup",
        type=float,
        default=2.0,
        help="fail when startup to first idle takes longer than this (seconds)",
    )
    parser.add_argument("--filters", type=int, default=30, help="filter rounds to time")
    args = parser.parse_args()
    process_started = time.monotonic()

    base = Path(tempfile.mkdtemp(prefix="runciter-scale-"))
    os.environ["XDG_DATA_HOME"] = str(base / "share")
    os.environ["XDG_CONFIG_HOME"] = str(base / "config")
    os.environ["XDG_CACHE_HOME"] = str(base / "cache")
    runtime = base / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    runtime.chmod(0o700)
    os.environ["XDG_RUNTIME_DIR"] = str(runtime)

    from gi.repository import GLib

    from runciter import APP_ID
    from runciter.app import RunciterApp
    from runciter.core import presets
    from runciter.core.store import Store

    imports_done = time.monotonic()

    store = Store()
    store.ensure_dirs()
    for index in range(args.vms):
        store.create(presets.build_vm(f"Scale VM {index:02d}", preset_id="linux"))

    started = time.monotonic()
    report: dict[str, float] = {}

    class TimedApp(RunciterApp):
        def do_startup(self) -> None:  # noqa: N802
            super().do_startup()
            report["app startup"] = time.monotonic() - started

        def do_activate(self) -> None:  # noqa: N802
            began = time.monotonic()
            super().do_activate()
            report["window build"] = time.monotonic() - began
            report["activate"] = time.monotonic() - started

    app = TimedApp(application_id=f"{APP_ID}.Scale")
    app.settings["onboarding_done"] = True

    def step() -> bool:
        report["first idle"] = time.monotonic() - started
        window = app.window
        if window is None:
            app.quit()
            return GLib.SOURCE_REMOVE
        report["rows"] = float(len(window.rows))
        t0 = time.monotonic()
        for index in range(args.filters):
            window.search_entry.set_text(f"Scale VM {index:02d}")
            window._filter_rows()
        report["filtering"] = time.monotonic() - t0
        window.search_entry.set_text("no-such-vm")
        window._filter_rows()
        counter = window.count_label.get_text()
        report["matches"] = float(counter.split("/")[0]) if "/" in counter else -1.0
        window._on_search_stopped()
        app.quit()
        return GLib.SOURCE_REMOVE

    GLib.idle_add(step)
    app.run([])

    startup = report.get("first idle", float("inf"))
    imports = imports_done - process_started
    total = imports + startup
    rows = int(report.get("rows", 0))
    filtering = report.get("filtering", 0.0)
    per_filter = filtering / args.filters if args.filters else 0.0
    print(f"VMs seeded:              {args.vms}")
    print(f"Sidebar rows:            {rows}")
    print(f"  {'imports:':<22} {imports:.3f} s")
    for segment in ("app startup", "activate", "window build", "first idle"):
        if segment in report:
            print(f"  {segment + ':':<22} {report[segment]:.3f} s")
    print(f"Startup to first idle:   {startup:.3f} s")
    print(f"Cold start (imports +):  {total:.3f} s")
    print(
        f"{args.filters} filter rounds:        {filtering:.3f} s ({per_filter * 1000:.2f} ms each)"
    )
    print(f"Unmatched query count:   {int(report.get('matches', -1))}/{args.vms}")
    if total > args.max_startup:
        print(f"FAIL: cold start exceeds {args.max_startup:.1f} s", file=sys.stderr)
        return 1
    print("OK: cold start within budget")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
