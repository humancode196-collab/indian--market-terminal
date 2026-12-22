import csv
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Instrument

DATA_DIR = Path(__file__).resolve().parents[4] / "data"


def _parse_meta_line(line: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    for part in line.strip().split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            meta[k.strip()] = v.strip()
    return meta


async def load_instruments_from_csv(
    session: AsyncSession, filename: str = "instruments_nse.csv"
) -> dict[str, int | dict[str, str]]:
    path = DATA_DIR / filename
    lines = path.read_text(encoding="utf-8").splitlines()
    meta = _parse_meta_line(lines[0]) if lines else {}
    data_lines = [ln for ln in lines[1:] if ln.strip() and not ln.startswith("#")]

    count = 0
    reader = csv.DictReader(data_lines)
    for row in reader:
        instrument_id = f"{row['exchange']}:{row['symbol']}"
        existing = await session.get(Instrument, instrument_id)
        if existing:
            continue
        session.add(
            Instrument(
                instrument_id=instrument_id,
                exchange=row["exchange"],
                symbol=row["symbol"],
                name=row.get("name") or None,
                isin=row.get("isin") or None,
                sector=row.get("sector") or None,
                active=True,
            )
        )
        count += 1
    await session.commit()
    return {"loaded": count, "meta": meta}


async def get_instrument(
    session: AsyncSession, instrument_id: str
) -> Instrument | None:
    return await session.get(Instrument, instrument_id)


async def search_instruments(
    session: AsyncSession, q: str, limit: int = 50
) -> list[Instrument]:
    result = await session.execute(
        select(Instrument).where(
            Instrument.instrument_id.ilike(f"%{q}%")
        ).limit(limit)
    )
    return list(result.scalars().all())
