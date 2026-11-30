from __future__ import annotations

import pytest

from app.config import Settings


def test_the_deregister_key_is_read_without_surrounding_whitespace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TIGERDUCK_PORTAL_DEREGISTER_KEY", " k3y\n")

    assert Settings.from_env().deregister_reference_key == "k3y"
