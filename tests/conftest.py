"""Test setup: make `custom_components.brultech_gem` importable.

Some Python packages install their own top level ``custom_components``; extend its
search path so the integration under test is found regardless.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import custom_components  # noqa: E402

_local = str(ROOT / "custom_components")
if _local not in list(custom_components.__path__):
    custom_components.__path__.insert(0, _local)


@pytest.fixture(autouse=True)
def issues(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, Any]]:
    """Replace the issue registry (needs a real hass) with a dict of active issues."""
    from custom_components.brultech_gem import hub as hub_module
    from homeassistant.helpers import issue_registry as ir

    active: dict[str, dict[str, Any]] = {}

    def create(_hass: Any, _domain: str, issue_id: str, **kwargs: Any) -> None:
        active[issue_id] = kwargs

    def delete(_hass: Any, _domain: str, issue_id: str, **_kwargs: Any) -> None:
        active.pop(issue_id, None)

    monkeypatch.setattr(
        hub_module,
        "ir",
        SimpleNamespace(
            IssueSeverity=ir.IssueSeverity, async_create_issue=create, async_delete_issue=delete
        ),
    )
    return active
