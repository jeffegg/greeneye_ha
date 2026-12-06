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
    from homeassistant.helpers import issue_registry as ir

    from custom_components.brultech_gem import hub as hub_module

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


class FakeStore:
    """In-memory stand-in for the settings Store (needs a real hass otherwise)."""

    saved: dict[str, Any] = {}

    def __init__(self, key: str, initial: dict[str, Any] | None = None) -> None:
        self.key = key
        self.initial = initial

    async def async_load(self) -> dict[str, Any] | None:
        return self.saved.get(self.key, self.initial)

    def async_delay_save(self, data_func: Any, delay: float = 0) -> None:
        self.saved[self.key] = data_func()

    async def async_remove(self) -> None:
        self.saved.pop(self.key, None)


@pytest.fixture(autouse=True)
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace the settings store with an in-memory one; returns what was saved."""
    from custom_components.brultech_gem import hub as hub_module

    FakeStore.saved = {}
    monkeypatch.setattr(
        hub_module, "settings_store", lambda _hass, entry_id: FakeStore(entry_id)
    )
    return FakeStore.saved
