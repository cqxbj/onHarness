"""Public API surface and frontend import-boundary checks."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_TOP_LEVEL = {"on_core", "tests", "dist", "build", "on_tui"}


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            found.append(mod)
            if mod == "on_core":
                found.extend(f"on_core.{alias.name}" for alias in node.names)
    return found


def test_public_exports_are_minimal_and_resolve() -> None:
    import on_core

    assert len(on_core.__all__) == len(set(on_core.__all__))
    assert set(on_core.__all__) == {
        "Engine",
        "Session",
        "BrowserSession",
        "events",
        "views",
        "__version__",
    }
    for name in on_core.__all__:
        assert hasattr(on_core, name)


def test_on_core_init_never_imports_internal() -> None:
    init_path = ROOT / "on_core" / "__init__.py"
    for mod in _imported_modules(init_path):
        assert "_internal" not in mod.split("."), f"on_core/__init__.py imports {mod}"


def test_production_code_never_imports_internal() -> None:
    offenders: list[str] = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if rel.parts[0] in SKIP_TOP_LEVEL or rel.parts[0].startswith("."):
            continue
        if "__pycache__" in rel.parts:
            continue
        imports = _imported_modules(path)
        if any(m == "on_core._internal" or m.startswith("on_core._internal.") for m in imports):
            offenders.append(str(rel))
    assert offenders == []


def test_desktop_imports_only_on_core_root() -> None:
    offenders: list[str] = []
    for path in sorted((ROOT / "on_desktop").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                offenders.extend(
                    f"{path.relative_to(ROOT)}: {a.name}"
                    for a in node.names
                    if a.name.startswith("on_core.")
                )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod.startswith("on_core."):
                    offenders.append(f"{path.relative_to(ROOT)}: {mod}")
    assert offenders == []


def test_desktop_ui_and_state_do_not_import_on_core() -> None:
    offenders: list[str] = []
    for subdir in ("on_desktop/ui", "on_desktop/state"):
        for path in sorted((ROOT / subdir).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            for mod in _imported_modules(path):
                if mod == "on_core" or mod.startswith("on_core."):
                    offenders.append(f"{path.relative_to(ROOT)}: {mod}")
    assert offenders == []


def test_permissions_and_skills_stay_decoupled() -> None:
    guards = ROOT / "on_core" / "_internal" / "guards"
    for perm_path in sorted(guards.glob("permissions_*.py")):
        for mod in _imported_modules(perm_path):
            assert not ({"session", "session_bridge", "loop"} & set(mod.split("."))), mod

    skills_path = ROOT / "on_core" / "_internal" / "state" / "skills.py"
    for mod in _imported_modules(skills_path):
        assert "tools" not in mod.split("."), mod


async def test_browser_session_is_returned_through_public_facade(tmp_path: Path) -> None:
    from on_core import BrowserSession, Engine
    from on_core._internal_browser_use import BrowserSession as InternalBrowserSession

    async with Engine(tmp_path / "data") as engine:
        session = engine.create_browser_session()
        assert isinstance(session, BrowserSession)
        assert not isinstance(session, InternalBrowserSession)
        assert type(session).__module__ == "on_core.browser_session"
        assert not hasattr(session, "workspace")
        await session.close()
