"""candles_1m hypertable + 5m/15m/1d continuous aggregates (autocommit)

Revision ID: 0002_candles_and_caggs
Revises: 0001_init_timescale
Create Date: 2026-12-23
"""
import sqlalchemy as sa
from alembic import op

revision = "0002_candles_and_caggs"
down_revision = "0001_init_timescale"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "candles_1m",
        sa.Column("instrument_id", sa.Text(), nullable=False),
        sa.Column("time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open", sa.Numeric(18, 4), nullable=False),
        sa.Column("high", sa.Numeric(18, 4), nullable=False),
        sa.Column("low", sa.Numeric(18, 4), nullable=False),
        sa.Column("close", sa.Numeric(18, 4), nullable=False),
        sa.Column("volume", sa.BigInteger(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("instrument_id", "time"),
    )
    op.execute(
        "SELECT create_hypertable('candles_1m', by_range('time', INTERVAL '7 days'));"
    )

    with op.get_context().autocommit_block():
        op.execute(
            """
            CREATE MATERIALIZED VIEW candles_5m
            WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
            SELECT instrument_id, time_bucket(INTERVAL '5 minutes', time) AS time,
                   first(open, time) AS open, max(high) AS high, min(low) AS low,
                   last(close, time) AS close, sum(volume)::bigint AS volume
            FROM candles_1m GROUP BY 1, 2 WITH NO DATA;
            """
        )
        op.execute(
            """
            CREATE MATERIALIZED VIEW candles_15m
            WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
            SELECT instrument_id, time_bucket(INTERVAL '15 minutes', time) AS time,
                   first(open, time) AS open, max(high) AS high, min(low) AS low,
                   last(close, time) AS close, sum(volume)::bigint AS volume
            FROM candles_5m GROUP BY 1, 2 WITH NO DATA;
            """
        )
        op.execute(
            """
            CREATE MATERIALIZED VIEW candles_1d
            WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
            SELECT instrument_id,
                   time_bucket(INTERVAL '1 day', time, 'Asia/Kolkata') AS time,
                   first(open, time) AS open, max(high) AS high, min(low) AS low,
                   last(close, time) AS close, sum(volume)::bigint AS volume
            FROM candles_15m GROUP BY 1, 2 WITH NO DATA;
            """
        )
        op.execute(
            """
            SELECT add_continuous_aggregate_policy(
                'candles_5m',
                start_offset => INTERVAL '7 days',
                end_offset => INTERVAL '5 minutes',
                schedule_interval => INTERVAL '1 minute',
            );
            """
        )
        op.execute(
            """
            SELECT add_continuous_aggregate_policy(
                'candles_15m',
                start_offset => INTERVAL '7 days',
                end_offset => INTERVAL '15 minutes',
                schedule_interval => INTERVAL '5 minutes',
            );
            """
        )
        op.execute(
            """
            SELECT add_continuous_aggregate_policy(
                'candles_1d',
                start_offset => INTERVAL '14 days',
                end_offset => INTERVAL '1 day',
                schedule_interval => INTERVAL '1 hour',
            );
            """
        )


def downgrade() -> None:
    op.execute("DROP MATERIALIZED VIEW IF EXISTS candles_1d;")
    op.execute("DROP MATERIALIZED VIEW IF EXISTS candles_15m;")
    op.execute("DROP MATERIALIZED VIEW IF EXISTS candles_5m;")
    op.drop_table("candles_1m")
