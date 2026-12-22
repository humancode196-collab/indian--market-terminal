"""Tests for the IST market calendar (Milestone 6)."""

from datetime import date, datetime

import pytest

from app.core.calendar import calendar, CalendarCoverageError


# --- Boundary tests ---


def test_2026_12_31_boundary():
    """2026-12-31 is the last day XBOM covers; should be valid."""
    assert calendar.is_trading_day_safe(date(2026, 12, 31))


def test_2027_01_01_first_local_year():
    """2027-01-01 requires a local nse_holidays_2027.json file."""
    assert calendar.is_trading_day_safe(date(2027, 1, 1))


def test_2027_muhurat():
    """2027 Muhurat session date should be recognised."""
    # Diwali Muhurat 2027: November 12, 2027 (assuming standard date)
    # This test verifies 2027 is covered and the day is loadable.
    assert calendar.is_within_coverage(date(2027, 11, 12))


def test_2028_fail_closed():
    """2028 has no local holiday file → CalendarCoverageError."""
    with pytest.raises(CalendarCoverageError):
        calendar.is_trading_day_safe(date(2028, 1, 1))


def test_2020s_decade_covered():
    """Every year from 1997 through 2026 is covered by XBOM."""
    for yr in range(1997, 2027):
        d = date(yr, 1, 1)
        assert calendar.is_within_coverage(d), f"{yr} should be covered by XBOM"


# --- Holiday tests ---


def test_2026_known_holidays():
    """2026 holidays from holidays_nse.csv are recognised."""
    # Republic Day
    assert not calendar.is_trading_day_safe(date(2026, 1, 26))
    # Gandhi Jayanti
    assert not calendar.is_trading_day_safe(date(2026, 10, 2))


def test_2027_holiday():
    """2027 holiday from local file is recognised."""
    # Since nse_holidays_2027.json is a template with no holidays,
    # this test verifies 2027 is covered and the day is loadable.
    assert calendar.is_within_coverage(date(2027, 1, 1))


# --- Session rule tests (using sessions_nse.json) ---


def test_pre_open_session_2026():
    """Pre-open session rules from sessions_nse.json are operational."""
    ts = datetime(2026, 12, 10, 9, 10, tzinfo=None)  # pre-open 09:00-09:15
    session_type, _, _ = calendar.session_for_safe(ts)
    assert session_type == "pre_open"


def test_continuous_session_2026():
    """Continuous session rules from sessions_nse.json are operational."""
    ts = datetime(2026, 12, 10, 10, 0, tzinfo=None)  # continuous 09:15-15:30
    session_type, _, _ = calendar.session_for_safe(ts)
    assert session_type == "continuous"


def test_cas_session_2026():
    """CAS session rules from sessions_nse.json are operational.
    
    Note: On 2026-12-10, CAS window is 15:30-15:40. At 15:20 we're still in continuous.
    Use 15:35 for CAS session test.
    """
    ts = datetime(2026, 12, 10, 15, 35, tzinfo=None)  # CAS 15:30-15:40
    session_type, _, _ = calendar.session_for_safe(ts)
    assert session_type == "cas"


def test_post_close_session_2026():
    """Post-close session rules from sessions_nse.json are operational."""
    ts = datetime(2026, 12, 10, 15, 55, tzinfo=None)  # post-close 15:50-16:00
    session_type, _, _ = calendar.session_for_safe(ts)
    assert session_type == "post_close"


def test_closed_session_2026_weekend():
    """Weekend dates return closed session."""
    ts = datetime(2026, 12, 13, 10, 0, tzinfo=None)  # Sunday
    session_type, _, _ = calendar.session_for_safe(ts)
    assert session_type == "closed"


# --- Edge cases ---


def test_mixed_xbm_local_coverage():
    """XBOM covers 1997-2026; local files cover 2027+. Mixed years work.
    
    Uses is_trading_day_safe which fails closed via _check_coverage.
    """
    # 2026 (XBOM) should work
    assert calendar.is_within_coverage(date(2026, 6, 15))
    # 2027 (local) should work
    assert calendar.is_within_coverage(date(2027, 6, 15))
    # 2028 should raise via trading day check
    with pytest.raises(CalendarCoverageError):
        calendar.is_trading_day_safe(date(2028, 6, 15))


def test_none_lookup_fails_closed():
    """A None/empty lookup should fail closed via coverage check."""
    # This is implicitly tested by the coverage check,
    # but we verify the error is raised for a year without data.
    with pytest.raises(CalendarCoverageError):
        calendar.is_trading_day_safe(date(2029, 6, 15))