"""IST market calendar: session rules, holidays, CAS windows.

Loads session rules from sessions_nse.json and holidays from holidays_nse.csv.
"""

import csv
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel

DATA_DIR = Path(__file__).resolve().parents[3] / "data"

IST = ZoneInfo("Asia/Kolkata")

WEEKDAY_THRESHOLD = 5  # Saturday=5, Sunday=6

SessionType = Literal["pre_open", "continuous", "cas", "post_close", "closed"]


class SessionRule(BaseModel):
    valid_from: date
    valid_to: date | None = None
    name: str
    timezone: str = "Asia/Kolkata"
    continuous: dict[str, str] | None = None
    pre_open: dict[str, str] | None = None
    cas: dict[str, str] | None = None
    post_close: dict[str, str] | None = None


class Holiday(BaseModel):
    date: date
    name: str
    type: str


class MarketCalendar:
    def __init__(self) -> None:
        self._sessions: list[SessionRule] = self._load_sessions()
        self._holidays: set[date] = self._load_holidays()

    def _load_sessions(self) -> list[SessionRule]:
        path = DATA_DIR / "sessions_nse.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        return [SessionRule(**item) for item in data["sessions"]]

    def _load_holidays(self) -> set[date]:
        path = DATA_DIR / "holidays_nse.csv"
        holidays: set[date] = set()
        with path.open(encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                holidays.add(date.fromisoformat(row["date"]))
        return holidays

    def _rule_for(self, d: date) -> SessionRule | None:
        for rule in self._sessions:
            if rule.valid_from <= d and (rule.valid_to is None or d <= rule.valid_to):
                return rule
        return None

    def is_trading_day(self, d: date) -> bool:
        """True if the date is a weekday and not an exchange holiday."""
        if d.weekday() >= WEEKDAY_THRESHOLD:
            return False
        if d in self._holidays:
            return False
        return self._rule_for(d) is not None

    def _parse_hhmm(self, value: str) -> time:
        hour, minute = value.split(":")
        return time(int(hour), int(minute))

    def session_for(
        self, ts: datetime
    ) -> tuple[SessionType, SessionRule | None, time | None]:
        """Return (session_type, rule, session_end_time) for an aware datetime.

        session_end_time is the end of the current session block (None if closed).
        """
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=IST)
        else:
            ts = ts.astimezone(IST)

        d = ts.date()
        rule = self._rule_for(d)
        if rule is None or not self.is_trading_day(d):
            return "closed", None, None

        t = ts.timetz()

        if rule.pre_open:
            start = self._parse_hhmm(rule.pre_open["start"])
            end = self._parse_hhmm(rule.pre_open["end"])
            if start <= t < end:
                return "pre_open", rule, end

        if rule.continuous:
            start = self._parse_hhmm(rule.continuous["start"])
            end = self._parse_hhmm(rule.continuous["end"])
            if start <= t < end:
                return "continuous", rule, end

        if rule.cas:
            start = self._parse_hhmm(rule.cas["start"])
            end = self._parse_hhmm(rule.cas["end"])
            if start <= t < end:
                return "cas", rule, end

        if rule.post_close:
            start = self._parse_hhmm(rule.post_close["start"])
            end = self._parse_hhmm(rule.post_close["end"])
            if start <= t <= end:
                return "post_close", rule, end

        return "closed", rule, None

    def is_continuous_session(self, ts: datetime) -> bool:
        """True if ts falls in the continuous session (candles build here)."""
        session_type, _, _ = self.session_for(ts)
        return session_type == "continuous"

    def is_cas_session(self, ts: datetime) -> bool:
        """True if the timestamp falls in the CAS (closing auction) window."""
        session_type, _, _ = self.session_for(ts)
        return session_type == "cas"

    def next_session_start(self, ts: datetime) -> datetime | None:
        """Return the start of the next trading session after ts, or None."""
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=IST)
        else:
            ts = ts.astimezone(IST)

        d = ts.date()
        for offset in range(1, 8):
            candidate = d + timedelta(days=offset)
            if not self.is_trading_day(candidate):
                continue
            rule = self._rule_for(candidate)
            if rule is None or rule.continuous is None:
                continue
            start = self._parse_hhmm(rule.continuous["start"])
            return datetime(
                candidate.year, candidate.month, candidate.day,
                start.hour, start.minute, tzinfo=IST,
            )
        return None


# AwareDatetime is a datetime that carries timezone info (UTC or IST).
AwareDatetime = datetime

calendar = MarketCalendar()
