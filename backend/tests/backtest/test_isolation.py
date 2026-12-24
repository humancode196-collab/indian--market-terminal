"""Isolation gates: core processes never import backtest; backtest is read-only."""

from __future__ import annotations

import ast
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = BACKEND_ROOT / "app"
BACKTEST_DIR = BACKEND_ROOT / "backtest"
CORE_DIRS = ("api", "processor", "ingestor", "providers", "db", "core", "contracts")
FORBIDDEN_BACKTEST_IMPORTS = (
    "app.ingestor",
    "app.processor",
    "app.api",
    "app.providers",
    "app.db.engine",
    "sqlalchemy.dialects",
)


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
    return modules


def test_core_processes_never_import_backtest() -> None:
    offenders: list[str] = []
    core_files = [
        path
        for directory in CORE_DIRS
        for path in (APP_ROOT / directory).rglob("*.py")
    ] + list(APP_ROOT.glob("*.py"))
    for path in core_files:
        rel = path.relative_to(APP_ROOT)
        if "backtest" in path.read_text(encoding="utf-8"):
            offenders.append(f"{rel}: mentions backtest")
        offenders.extend(
            f"{rel}: imports {module}"
            for module in _imported_modules(path)
            if module == "backtest" or module.startswith("app.backtest")
        )
    assert offenders == []


def test_backtest_never_imports_core_processes() -> None:
    offenders: list[str] = []
    for path in BACKTEST_DIR.rglob("*.py"):
        offenders.extend(
            f"{path.name}: imports {module}"
            for module in _imported_modules(path)
            if any(
                module == prefix or module.startswith(f"{prefix}.")
                for prefix in FORBIDDEN_BACKTEST_IMPORTS
            )
        )
    assert offenders == []


def test_backtest_package_contains_no_write_paths() -> None:
    assert not (BACKTEST_DIR / "utils.py").exists()
    assert not (BACKTEST_DIR / "helpers.py").exists()
    forbidden_fragments = (
        ".commit(",
        ".flush(",
        ".add(",
        ".add_all(",
        "sa.insert",
        "sa.update",
        "sa.delete",
        "pg_insert",
        "INSERT INTO",
        "UPDATE ",
        "DELETE FROM",
    )
    offenders: list[str] = []
    for path in BACKTEST_DIR.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        offenders.extend(
            [f"{path.name}: {fragment}" for fragment in forbidden_fragments
             if fragment in text]
        )
    assert offenders == []


def test_backtest_public_api_is_importable() -> None:
    import backtest

    for name in (
        "Bar",
        "CostSchedule",
        "AccountState",
        "run_backtest",
        "summarize",
        "load_bars_csv",
        "load_eod_bars",
    ):
        assert hasattr(backtest, name)
