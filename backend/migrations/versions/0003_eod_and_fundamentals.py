"""eod_prices, corporate_actions, fundamentals tables

Revision ID: 0003_eod_and_fundamentals
Revises: 0002_candles_and_caggs
Create Date: 2026-12-23
"""
import sqlalchemy as sa
from alembic import op

revision = "0003_eod_and_fundamentals"
down_revision = "0002_candles_and_caggs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eod_prices",
        sa.Column("instrument_id", sa.Text(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("open", sa.Numeric(18, 4), nullable=False),
        sa.Column("high", sa.Numeric(18, 4), nullable=False),
        sa.Column("low", sa.Numeric(18, 4), nullable=False),
        sa.Column("close", sa.Numeric(18, 4), nullable=False),
        sa.Column("volume", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("adjusted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.PrimaryKeyConstraint("instrument_id", "date"),
    )

    op.create_table(
        "corporate_actions",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("instrument_id", sa.Text(), nullable=False),
        sa.Column("ex_date", sa.Date(), nullable=False),
        sa.Column("action_type", sa.Text(), nullable=False),
        sa.Column("ratio", sa.Numeric(18, 4), nullable=True),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.instrument_id"], ondelete="CASCADE"
        ),
    )
    op.create_index(
        "ix_corporate_actions_instrument", "corporate_actions", ["instrument_id"]
    )

    op.create_table(
        "fundamentals",
        sa.Column("instrument_id", sa.Text(), nullable=False, primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("isin", sa.Text(), nullable=False),
        sa.Column("sector", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("market_cap", sa.Numeric(18, 4), nullable=True),
        sa.Column("pe_ttm", sa.Numeric(18, 4), nullable=True),
        sa.Column("roe_ttm_pct", sa.Numeric(18, 4), nullable=True),
        sa.Column("week52_high", sa.Numeric(18, 4), nullable=True),
        sa.Column("week52_low", sa.Numeric(18, 4), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("synthetic", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.instrument_id"], ondelete="CASCADE"
        ),
    )


def downgrade() -> None:
    op.drop_table("fundamentals")
    op.drop_table("corporate_actions")
    op.drop_table("eod_prices")
