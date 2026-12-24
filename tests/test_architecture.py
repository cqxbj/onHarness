"""Architecture invariants for on_core's seven-layer internal design."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INTERNAL = ROOT / "on_core" / "_internal"

LAYER_ORDER = {
    "primitives": 0,
    "state": 1,
    "actions": 2,
    "model": 2,
    "input": 3,
    "guards": 4,
    "loop": 5,
}


def _resolve_relative_target(path: Path, node: ast.ImportFrom) -> list[tuple[str, ...]]:
    package = list(path.relative_to(ROOT).with_suffix("").parts[:-1])
    up = node.level - 1
    if up > len(package):
        return []
    base = package[: len(package) - up]
    if node.module:
        return [tuple(base + node.module.split("."))]
    return [tuple(base + [alias.name]) for alias in node.names]


def test_required_layers_and_single_file_modules_exist() -> None:
    actual_layers = {
        p.name for p in INTERNAL.iterdir() if p.is_dir() and not p.name.startswith("__")
    }
    assert actual_layers == set(LAYER_ORDER), f"layer mismatch: {actual_layers}"
    for layer in LAYER_ORDER:
        assert (INTERNAL / layer).is_dir(), f"missing layer directory: {layer}"
    expected_files = (
        "primitives/persistence.py",
        "primitives/shell_env.py",
        "state/types.py",
        "state/constants.py",
        "state/config.py",
        "state/memory.py",
        "state/skills.py",
        "state/todo.py",
        "actions/mcp.py",
        "actions/tools/_base.py",
        "model/llm.py",
        "input/commands.py",
        "input/messages.py",
        "input/tool_schemas.py",
        "input/prompt.py",
        "input/agent.py",
        "guards/permissions_decision.py",
        "guards/permissions_rules.py",
        "guards/permissions_store.py",
        "guards/hooks.py",
        "loop/session_environment.py",
        "loop/session_orchestrator.py",
        "loop/queue.py",
        "loop/turn.py",
        "loop/tool_dispatch.py",
        "loop/subagent.py",
        "loop/session_models.py",
        "loop/session_store.py",
        "loop/session_bridge.py",
    )
    for rel in expected_files:
        assert (INTERNAL / rel).is_file(), f"missing module: {rel}"


def test_layer_dependencies_point_downward_only() -> None:
    violations: list[str] = []
    allowed_public = {("on_core", "version"), ("on_core", "events")}
    for layer, own_rank in LAYER_ORDER.items():
        for path in sorted((INTERNAL / layer).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                if node.level == 0:
                    parts = (node.module or "").split(".")
                    if parts[:2] == ["on_core", "_internal"]:
                        targets = [tuple(parts[2:])]
                    elif parts[:1] == ["on_core"] and tuple(parts) not in allowed_public:
                        violations.append(f"{path.relative_to(ROOT)} imports {node.module}")
                        continue
                    else:
                        continue
                else:
                    targets = _resolve_relative_target(path, node)
                for target in targets:
                    if target[:2] != ("on_core", "_internal"):
                        if target in allowed_public:
                            continue
                        violations.append(
                            f"{path.relative_to(ROOT)} imports {'.'.join(target)}"
                        )
                        continue
                    if len(target) < 3 or target[2] == layer:
                        continue
                    rank = LAYER_ORDER.get(target[2])
                    if rank is None or rank >= own_rank:
                        violations.append(
                            f"{path.relative_to(ROOT)} ({layer}) imports {'.'.join(target)}"
                        )
    assert violations == []


def test_prompt_module_has_no_runtime_or_feature_imports() -> None:
    forbidden = {
        "memory",
        "skills",
        "permissions",
        "mcp",
        "tools",
        "loop",
        "actions",
        "guards",
        "model",
    }
    path = INTERNAL / "input" / "prompt.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            parts = set((node.module or "").split("."))
            assert not (forbidden & parts), f"{path} imports {node.module}"


def test_tool_modules_do_not_import_input_guards_or_loop() -> None:
    forbidden = {"session_store", "loop", "session_orchestrator", "guards", "input", "model"}
    for path in sorted((INTERNAL / "actions" / "tools").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                parts = set((node.module or "").split("."))
                assert not (forbidden & parts), f"{path} imports {node.module}"


def test_core_does_not_import_flet() -> None:
    offenders: list[str] = []
    for path in sorted((ROOT / "on_core").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                if any(a.name == "flet" or a.name.startswith("flet.") for a in node.names):
                    offenders.append(str(path.relative_to(ROOT)))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "flet" or mod.startswith("flet."):
                    offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []

def test_permission_decision_has_no_io_imports() -> None:
    path = INTERNAL / "guards" / "permissions_decision.py"
    forbidden = {
        "json",
        "os",
        "tempfile",
        "threading",
        "primitives",
        "persistence",
        "permissions_store",
    }
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not (forbidden & set(alias.name.split("."))), alias.name
        elif isinstance(node, ast.ImportFrom):
            parts = set((node.module or "").split("."))
            assert not (forbidden & parts), node.module

def test_browser_use_package_is_a_standalone_core_package() -> None:
    """Browser Use lives in its own ``on_core/_internal_browser_use`` package.

    No internal layer may import it upward; the package must stay Flet-free and
    keep its backend logic out of the desktop frontend.
    """
    browser = ROOT / "on_core" / "_internal_browser_use"
    assert (browser / "__init__.py").is_file()
    assert not (ROOT / "on_core" / "_internal" / "browser_use").exists()
    for path in sorted(browser.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(
                    not alias.name.startswith(("flet", "on_desktop"))
                    for alias in node.names
                ), path
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not (mod == "flet" or mod.startswith("flet.")), path
                assert not (mod == "on_desktop" or mod.startswith("on_desktop.")), path
    for path in sorted((ROOT / "on_core" / "_internal").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all("_internal_browser_use" not in alias.name for alias in node.names), path
            elif isinstance(node, ast.ImportFrom):
                assert "_internal_browser_use" not in (node.module or ""), path
