# Project Rules
- Read `PROJECT_BLUEPRINT.md`, `ARCHITECTURE.md`, and `PLAN.md` before every milestone. If anything conflicts with an installed package, stop and ask.
- Keep the locked three-process architecture (`ingestor -> Redis Streams -> processor + Lua -> TimescaleDB/Redis -> read-only api`) and `DATA_MODE=mock|live` isolation intact. Off-hours EOD sync, backtests, ML workers, and scanners must never run on the live tick path.
- Edit ONLY files allowed for the current milestone in Section 9 (or explicitly approved plan/doc updates). State a concise file-by-file plan before editing.
- Never upgrade pinned versions or use `^`/`~`. Never create unapproved `utils.py`/`helpers.ts` files. Add dependencies only with exact pins (hash-locked in backend requirements); keep EOD/research/ML deps in their own requirements files.
- Never read or print `.env` secrets. Run `/verify` and invoke `@reviewer` before reporting a milestone done.
