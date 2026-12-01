"""Shared fixtures: no test touches the network or real credentials."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from smartschool_mcp import session


@pytest.fixture(autouse=True)
def _fresh_session_cache() -> Iterator[None]:
    session.reset_session()
    yield
    session.reset_session()
