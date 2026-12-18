"""Entry point for Runciter (GUI with no arguments, CLI otherwise)."""

from __future__ import annotations

from runciter.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
