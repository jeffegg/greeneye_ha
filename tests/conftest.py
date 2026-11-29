"""Test setup: make `custom_components.brultech_gem` importable.

Some Python packages install their own top level ``custom_components``; extend its
search path so the integration under test is found regardless.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import custom_components  # noqa: E402

_local = str(ROOT / "custom_components")
if _local not in list(custom_components.__path__):
    custom_components.__path__.insert(0, _local)
