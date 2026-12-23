"""ADR-0001: domain and rules stay pure so they can be tested without a cluster."""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[2] / "atlas"
FORBIDDEN = ("atlas.sources", "atlas.store", "atlas.executor", "atlas.api", "atlas.recorder")


def imported_modules(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


@pytest.mark.parametrize("module", ["domain", "rules"])
def test_pure_modules_do_not_import_io_layers(module):
    for path in (PACKAGE / module).rglob("*.py"):
        bad = {name for name in imported_modules(path) if name.startswith(FORBIDDEN)}
        assert not bad, f"{path.relative_to(PACKAGE)} imports {sorted(bad)}"


def test_only_the_executor_mentions_executor_credentials():
    """The API and sources read as atlas-reader only."""
    readers = [
        path.relative_to(PACKAGE)
        for path in PACKAGE.rglob("*.py")
        if "EXECUTOR_KUBECONFIG" in path.read_text()
        and "executor" not in path.relative_to(PACKAGE).parts
    ]
    assert readers == []
