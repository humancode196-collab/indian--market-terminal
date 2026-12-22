"""Calendar tests across the three NSE session eras."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def test_pre_aug_continuous_session(calendar):
    """Before 3 Aug 2026: continuous 09:15-15:30 IST."""
    ts = datetime(2026, 7, 15, 10, 0, tzinfo=IST)
    session_type, _, _ = calendar.session_for(ts)
    assert session_type == "continuous"
    assert calendar.is_trading_day(date(2026, 7, 15)) is True


def test_cas_launch_continuous_halts_at_1515(calendar):
    """3 Aug 2026 - 6 Dec 2026: CAS stocks halt continuous at 15:15."""
    ts = datetime(2026, 8, 10, 15, 20, tzinfo=IST)
    session_type, _, _ = calendar.session_for(ts)
    assert session_type == "cas"


def test_cas_launch_continuous_before_1515(calendar):
    ts = datetime(2026, 8, 10, 15, 10, tzinfo=IST)
    session_type, _, _ = calendar.session_for(ts)
    assert session_type == "continuous"


def test_post_7_dec_pre_open(calendar):
    """From 7 Dec 2026: pre-open 09:00-09:15."""
    ts = datetime(2026, 12, 8, 9, 5, tzinfo=IST)
    session_type, _, _ = calendar.session_for(ts)
    assert session_type == "pre_open"


def test_post_7_dec_continuous(calendar):
    ts = datetime(2026, 12, 8, 10, 0, tzinfo=IST)
    session_type, _, _ = calendar.session_for(ts)
    assert session_type == "continuous"


def test_post_7_dec_cas(calendar):
    ts = datetime(2026, 12, 8, 15, 35, tzinfo=IST)
    session_type, _, _ = calendar.session_for(ts)
    assert session_type == "cas"


def test_post_7_dec_post_close(calendar):
    ts = datetime(2026, 12, 8, 15, 55, tzinfo=IST)
    session_type, _, _ = calendar.session_for(ts)
    assert session_type == "post_close"


def test_holiday_not_trading_day(calendar):
    assert calendar.is_trading_day(date(2026, 10, 2)) is False  # Gandhi Jayanti


def test_weekend_not_trading_day(calendar):
    assert calendar.is_trading_day(date(2026, 10, 3)) is False  # Saturday


def test_is_continuous_session_filters_auction(calendar):
    """Auction ticks do not build 1m bars."""
    ts = datetime(2026, 12, 8, 15, 35, tzinfo=IST)
    assert calendar.is_continuous_session(ts) is False

    ts = datetime(2026, 12, 8, 10, 0, tzinfo=IST)
    assert calendar.is_continuous_session(ts) is True
