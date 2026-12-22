"""Isolated test fixtures — no real DB/Redis required for unit tests."""

import pytest


@pytest.fixture
def calendar():
    from app.core.calendar import calendar
    return calendar
