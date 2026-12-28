"""gettext guardrails: extraction hygiene and catalog validity."""

from __future__ import annotations

import ast
import gettext
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE_ROOT = ROOT / "src" / "runciter"
PO_DIR = ROOT / "po"


def _trees() -> list[tuple[Path, ast.AST]]:
    return [
        (path, ast.parse(path.read_text(encoding="utf-8")))
        for path in sorted(SOURCE_ROOT.rglob("*.py"))
    ]


def test_gettext_never_wraps_an_fstring() -> None:
    """xgettext can't extract f-strings; use _("...").format(...) instead."""
    offenders: list[str] = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not (isinstance(node.func, ast.Name) and node.func.id == "_"):
                continue
            if any(
                not (isinstance(arg, ast.Constant) and isinstance(arg.value, str))
                for arg in node.args
            ):
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not offenders, f"_() must wrap string literals only (use _('…').format(…)): {offenders}"


@pytest.mark.skipif(shutil.which("msgfmt") is None, reason="msgfmt not installed")
def test_po_catalogs_compile() -> None:
    catalogs = sorted(PO_DIR.glob("*.po"))
    assert catalogs, "expected at least one translation catalog"
    for po in catalogs:
        result = subprocess.run(
            ["msgfmt", "--check", "-o", "/dev/null", str(po)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"{po.name}: {result.stderr}"


def test_spanish_catalog_is_loaded_when_compiled() -> None:
    localedir = SOURCE_ROOT / "locale"
    if not (localedir / "es" / "LC_MESSAGES" / "runciter.mo").exists():
        pytest.skip("run `make translations` to compile the catalog")
    translation = gettext.translation("runciter", localedir, languages=["es"])
    assert translation.gettext("New VM") == "Nueva VM"
    assert translation.gettext("Shared folders") == "Carpetas compartidas"
