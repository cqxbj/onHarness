"""Host-tool injection stays removed from the public and internal surface."""

from __future__ import annotations

import pytest

from on_core import Engine
from on_core._internal.actions import tools as tool_catalog
from on_core._internal.state.types import ToolCapability


def test_host_tool_api_is_removed_from_public_and_internal_surface() -> None:
    engine = Engine()
    assert not hasattr(engine, "register_host_tool")
    assert not hasattr(tool_catalog, "_host")
    with pytest.raises(ImportError):
        __import__("on_core._internal.actions.tools._host")
    for forbidden in ("HOST_READ", "HOST_ACTION"):
        assert not hasattr(ToolCapability, forbidden)
