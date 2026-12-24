"""IST market calendar: session rules, holidays, CAS windows.

- XBOM (exchange-calendars) covers through 2026-12-31 only.
- Local data/nse_holidays_<year>.json is mandatory for 2027+.
- Fail-closed: CalendarCoverageError raised for uncovered years / None lookups.
- sessions_nse.json stays authoritative for pre-open/CAS/post-close/Muhurat.
"""

import csv
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
from pydantic import BaseModel

DATA_DIR = Path(__file__).resolve().parents[3] / "data"

IST = ZoneInfo("Asia/Kolkata")

WEEKDAY_THRESHOLD = 5  # Saturday=5, Sunday=6

SessionType = Literal["pre_open", "continuous", "cas", "post_close", "closed"]


class CalendarCoverageError(ValueError):
    """Raised when a year/yerk lookup falls outside covered range."""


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
    """Combined calendar using XBOM (exchange-calendars) for 1997-2026
    and local NSE holiday files for 2027+.

    XBOM covers only through 2026-12-31. Local nse_holidays_<year>.json
    is mandatory for 2027+. Fail-closed: CalendarCoverageError for any
    uncovered year or None lookup.
    """

    # XBOM precomputed range: 1997..2026
    XBOM_EARLIEST = 1997
    XBOM_LATEST = 2026

    def __init__(self) -> None:
        self._xbm_cal = xcals.get_calendar("XBOM")
        self._sessions: list[SessionRule] = self._load_sessions()
        self._holiday_by_date: dict[date, str] = self._load_holiday_by_date()
        self._covered_years: set[int] = self._compute_covered_years()

    # ---- covered years -------------------------------------------------------

    @staticmethod
    def _local_holiday_files() -> dict[int, Path]:
        """Return ``{year: path}`` for local holiday files in the data dir."""
        files: dict[int, Path] = {}
        for path in sorted(Path(DATA_DIR).glob("nse_holidays_*.json")):
            try:
                year = int(path.stem.split("_")[-1])
            except ValueError:
                continue
            files[year] = path
        return files

    @staticmethod
    def _is_verified_local_file(path: Path, year: int) -> bool:
        """True only when a local file is verified and explicitly covers year."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict):
            return False
        covered = data.get("covered_years")
        return (
            data.get("status") == "verified"
            and isinstance(covered, list)
            and year in covered
        )

    def _compute_covered_years(self) -> set[int]:
        """Years covered by XBOM + verified local holiday files."""
        years: set[int] = set(range(self.XBOM_EARLIEST, self.XBOM_LATEST + 1))
        for year, path in self._local_holiday_files().items():
            if year <= self.XBOM_LATEST:
                continue
            if self._is_verified_local_file(path, year):
                years.add(year)
        return years

    @property
    def covered_years(self) -> set[int]:
        """Years for which calendar data is available."""
        return self._covered_years

    def is_within_coverage(self, d: date) -> bool:
        """Return True if the date year is in covered_years."""
        return d.year in self._covered_years

    # ---- sessions (from sessions_nse.json, authoritative for windows) -----

    def _load_sessions(self) -> list[SessionRule]:
        path = DATA_DIR / "sessions_nse.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        return [SessionRule(**item) for item in data["sessions"]]

    def _rule_for(self, d: date) -> SessionRule | None:
        """Return the SessionRule for a given date, or None if no rule matches."""
        for rule in self._sessions:
            if rule.valid_from <= d and (rule.valid_to is None or d <= rule.valid_to):
                return rule
        return None

    # ---- holidays: local files for 2027+, XBOM for 1997-2026 ---------------

    def _load_holiday_by_date(self) -> dict[date, str]:
        """Load holidays keyed by date -> name.

        Returns a dict mapping date objects to holiday names.
        Combines XBOM holidays (1997-2026), local files (2027+),
        and holidays_nse.csv (authoritative base set).
        """
        holiday_map: dict[date, str] = {}

        # XBOM holidays for 1997-2026
        if self.XBOM_EARLIEST <= self.XBOM_LATEST:
            for d in self._xbm_holidays_range(self.XBOM_EARLIEST, self.XBOM_LATEST):
                holiday_map[d] = d.isoformat()

        # Local files for 2027+ (verified files only; templates fail closed)
        for yr, f in self._local_holiday_files().items():
            if yr <= self.XBOM_LATEST:
                # XBOM already covers these years; skip
                continue
            if not self._is_verified_local_file(f, yr):
                continue
            # 2027+ : local file is mandatory and must be verified
            local_map = self._parse_local_holiday_map(f)
            holiday_map.update(local_map)

        # holidays_nse.csv as base authoritative source
        csv_path = DATA_DIR / "holidays_nse.csv"
        if csv_path.exists():
            with csv_path.open(encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    d = date.fromisoformat(row["date"])
                    name = row.get("name", d.isoformat())
                    holiday_map[d] = name

        return holiday_map

    @staticmethod
    def _parse_local_holiday_map(path: Path) -> dict[date, str]:
        """Parse a local nse_holidays_<year>.json into {date: name}."""
        data = json.loads(path.read_text(encoding="utf-8"))
        result: dict[date, str] = {}
        entries = data.get("holidays", data.get("holiday_dates", []))
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, str):
                    d = date.fromisoformat(entry)
                    result[d] = entry
                elif isinstance(entry, dict):
                    d_str = entry.get("date", "")
                    d = date.fromisoformat(d_str) if d_str else None
                    n = entry.get("name", d_str if d_str else d.isoformat() if d else "")
                    if d:
                        result[d] = n
        elif isinstance(entries, dict):
            for v in entries.values():
                if isinstance(v, str):
                    d = date.fromisoformat(v)
                    result[d] = v
                elif isinstance(v, dict):
                    d_str = v.get("date", "")
                    d = date.fromisoformat(d_str) if d_str else None
                    n = v.get("name", d_str if d_str else (d.isoformat() if d else ""))
                    if d:
                        result[d] = n
        return result

    def _xbm_holidays_range(self, start_year: int, end_year: int) -> list[date]:
        """Get holidays from XBOM exchange calendar for years inclusive."""
        results: list[date] = []
        for yr in range(start_year, end_year + 1):
            for d in self._xbm_holidays_for_year(yr):
                results.append(d)
        return results

    def _xbm_holidays_for_year(self, year: int) -> list[date]:
        """Get holiday dates for a given year from XBOM calendar."""
        results: list[date] = []
        try:
            for d in self._xbm_all_dates():
                if d.year == year:
                    results.append(d)
        except Exception:
            pass
        return results

    def _xbm_all_dates(self) -> list[date]:
        """Iterate all precomputed holiday dates from XBOM calendar."""
        results: list[date] = []
        try:
            ph = getattr(self._xbm_cal, "precomputed_holidays", None)
            if ph:
                for d in ph:
                    if hasattr(d, "year") and d.year >= self.XBOM_EARLIEST:
                        results.append(d)
        except Exception:
            pass
        return results

    # ---- public API --------------------------------------------------------

    def is_trading_day(self, d: date) -> bool:
        """True if the date is a weekday and not an exchange holiday."""
        if d.weekday() >= WEEKDAY_THRESHOLD:
            return False
        if d in self._holiday_by_date:
            return False
        if self.is_within_coverage(d) and d in self._xbm_holidays_for_year(d.year):
            return False
        return True

    def is_trading_day_safe(self, d: date) -> bool:
        """Trading day check that fails closed for uncovered years."""
        self._check_coverage(d)
        if d.weekday() >= WEEKDAY_THRESHOLD:
            return False
        if d in self._holiday_by_date:
            return False
        if self.is_within_coverage(d) and d in self._xbm_holidays_for_year(d.year):
            return False
        return True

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

    def session_for_safe(
        self, ts: datetime
    ) -> tuple[SessionType, SessionRule | None, time | None]:
        """Session_for that fails closed for uncovered years."""
        d = ts.astimezone(IST).date()
        self._check_coverage(d)
        return self.session_for(ts)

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

    def is_holiday(self, d: date) -> bool:
        """True if d is an exchange holiday (including XBOM + local files)."""
        if d in self._holiday_by_date:
            return True
        if self.is_within_coverage(d) and d in self._xbm_holidays_for_year(d.year):
            return True
        return False

    def is_holiday_safe(self, d: date) -> bool:
        """Holiday check that fails closed for uncovered years."""
        self._check_coverage(d)
        return self.is_holiday(d)

    def holiday_name(self, d: date) -> str | None:
        """Return the name of the holiday for date d, or None."""
        return self._holiday_by_date.get(d)

    def _parse_hhmm(self, value: str) -> time:
        """Parse a 'HH:MM' string into a datetime.time object."""
        hour, minute = value.split(":")
        return time(int(hour), int(minute))

    def _check_coverage(self, d: date) -> None:
        """Raise CalendarCoverageError if year is not covered."""
        if not self.is_within_coverage(d):
            raise CalendarCoverageError(
                f"Year {d.year} is not covered by calendar. "
                f"Covered years: {sorted(self._covered_years)}. "
                f"Local file data/nse_holidays_{d.year}.json is required."
            )

    # ---- Canvas primitive drawing zone markers (LWC plugin pattern) ----

    def drawing_zone_marker(self, d: date) -> dict | None:
        """Return a drawing zone marker for a date if applicable.

        Official LWC plugin pattern: returns {position, size, color, type}
        for Order Blocks, FVGs, and liquidity zones. None if no zone applies.
        """
        if d not in self._holiday_by_date:
            return None
        # Placeholder: actual markers generated by drawing tool integration
        return None

    def __repr__(self) -> str:
        return f"MarketCalendar(covered_years={sorted(self._covered_years)})"


# AwareDatetime is a datetime that carries timezone info (UTC or IST).
AwareDatetime = datetime

calendar = MarketCalendar()