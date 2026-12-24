"""Isolation gates: core never imports scanners; scanners stay pure and read-only."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = BACKEND_ROOT / "app"
SCANNERS_DIR = BACKEND_ROOT / "scanners"
CORE_DIRS = ("api", "processor", "ingestor", "providers", "db", "core", "contracts")
FORBIDDEN_FRAGMENTS = (
    ".commit(",
    ".flush(",
    "session.add(",
    "session.add_all(",
    "sa.insert",
    "sa.update",
    "sa.delete",
    "pg_insert",
    "INSERT INTO",
    "UPDATE ",
    "DELETE FROM",
    "DROP ",
    "ALTER ",
    "TRUNCATE ",
    ".hset(",
    ".hdel(",
    ".publish(",
    ".xadd(",
    ".delete(",
    ".set(",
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


def test_core_processes_never_import_scanners() -> None:
    offenders: list[str] = []
    core_files = [
        path
        for directory in CORE_DIRS
        for path in (APP_ROOT / directory).rglob("*.py")
    ] + list(APP_ROOT.glob("*.py"))
    for path in core_files:
        rel = path.relative_to(APP_ROOT)
        if "scanner" in path.read_text(encoding="utf-8").lower():
            offenders.append(f"{rel}: mentions scanner")
        offenders.extend(
            f"{rel}: imports {module}"
            for module in _imported_modules(path)
            if module == "scanners"
            or module.startswith("scanners.")
            or module == "app.scanners"
            or module.startswith("app.scanners.")
        )
    assert offenders == []


def test_scanners_only_import_stdlib_sqlalchemy_and_self() -> None:
    allowed = set(sys.stdlib_module_names) | {"sqlalchemy", "scanners"}
    offenders: list[str] = []
    for path in SCANNERS_DIR.rglob("*.py"):
        for module in _imported_modules(path):
            top = module.split(".", 1)[0]
            if top not in allowed:
                offenders.append(f"{path.name}: imports {module}")
    assert offenders == []


def test_importing_scanners_never_loads_app_modules() -> None:
    code = (
        "import sys, scanners; "
        "loaded = [m for m in sys.modules "
        "if m == 'app' or m.startswith('app.') or m == 'backtest' "
        "or m.startswith('backtest.')]; "
        "assert loaded == [], loaded"
    )
    completed = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_scanners_contain_no_write_paths() -> None:
    assert not (SCANNERS_DIR / "utils.py").exists()
    assert not (SCANNERS_DIR / "helpers.py").exists()
    offenders: list[str] = []
    for path in SCANNERS_DIR.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        offenders.extend(
            f"{path.name}: {fragment}"
            for fragment in FORBIDDEN_FRAGMENTS
            if fragment in text
        )
    assert offenders == []


def test_scanners_public_api_is_importable() -> None:
    import scanners

    for name in (
        "ClosedBar",
        "SnapshotQuote",
        "DailyBar",
        "build_strength_board",
        "detect_structure",
        "build_breadth_strip",
        "load_closed_5m_bars",
        "load_daily_bars_before",
        "load_sector_map",
        "load_snapshots",
    ):
        assert hasattr(scanners, name)
