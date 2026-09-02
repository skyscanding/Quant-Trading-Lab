"""P2-0 hermetic-suite meta-tests (D8, D9, D24).

These assert on the *test harness itself*: that no test reaches the network,
that env-var mutations do not leak across tests, and that no test module imports
helpers from a sibling ``test_*`` module (which makes collection fragile).
"""
from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest


# --- D8: no outbound sockets -------------------------------------------------

def test_no_outbound_sockets():
    """The autouse guard blocks httpx at the module level; a real call raises."""
    with pytest.raises(RuntimeError, match="network blocked"):
        httpx.get("http://example.invalid/")
    with pytest.raises(RuntimeError, match="network blocked"):
        httpx.post("http://example.invalid/", json={})
    with pytest.raises(RuntimeError, match="network blocked"):
        httpx.request("GET", "http://example.invalid/")


# --- D9: env is restored between tests ---------------------------------------

_PROBE = "_HERMETIC_LEAK_PROBE"


def test_env_leak_injected():
    """First half of the pair: a raw os.environ write inside a test."""
    os.environ[_PROBE] = "1"                      # NOT via monkeypatch
    assert os.environ[_PROBE] == "1"


def test_env_is_restored_between_tests():
    """Second half: the autouse wholesale-restore removed the leaked var."""
    assert _PROBE not in os.environ


# --- D24: no sibling test imports --------------------------------------------

def test_no_sibling_test_imports():
    """No file under tests/ may import from a sibling test module or conftest."""
    # Assemble the needles so this file does not match itself.
    sibling = "from tests." + "test_"
    conftest_import = "import " + "conftest"
    tests_dir = Path(__file__).parent
    offenders = []
    for py in tests_dir.rglob("*.py"):
        if "__pycache__" in py.parts:
            continue
        text = py.read_text(encoding="utf-8")
        for needle in (sibling, conftest_import):
            if needle in text:
                offenders.append(f"{py.name}: {needle!r}")
    assert not offenders, "fragile sibling imports found: " + "; ".join(offenders)
