"""M7: fundamentals extensions, index constituents, sync ledger.

Revision ID: 0004_m7_extensions
Revises: 4_cau
Create Date: 2026-12-23 00:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "0004_m7_extensions"
down_revision = "4_cau"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ### index_constituents: point-in-time snapshots to avoid survivorship bias
    op.create_table(
        "index_constituents",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("instrument_id", sa.Text(), nullable=False),
        sa.Column("index_name", sa.Text(), nullable=False),
        sa.Column("constituent_symbol", sa.Text(), nullable=False),
        sa.Column("is_constituent", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("added_at", sa.Date(), nullable=True),
        sa.Column("removed_at", sa.Date(), nullable=True),
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.instrument_id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "instrument_id", "index_name", "constituent_symbol", "snapshot_date"
        ),
    )
    op.create_index(
        "ix_index_constituents_snapshot", "index_constituents", ["snapshot_date", "index_name"]
    )

    # ### announcements table
    op.create_table(
        "announcements",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("instrument_id", sa.Text(), nullable=False),
        sa.Column("announcement_date", sa.Date(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=True),
        sa.Column("link", sa.Text(), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.instrument_id"], ondelete="CASCADE"
        ),
    )
    op.create_index(
        "ix_announcements_instrument", "announcements", ["instrument_id"]
    )
    op.create_index(
        "ix_announcements_date", "announcements", ["announcement_date"]
    )

    # ### shareholding table
    op.create_table(
        "shareholding",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("instrument_id", sa.Text(), nullable=False),
        sa.Column("quarter", sa.Text(), nullable=False),
        sa.Column("promoted_holders", sa.Integer(), nullable=True),
        sa.Column("institutional_holders", sa.Integer(), nullable=True),
        sa.Column("public_holders", sa.Integer(), nullable=True),
        sa.Column("promoted_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("institutional_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("public_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.instrument_id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("instrument_id", "quarter", "as_of"),
    )
    op.create_index(
        "ix_shareholding_instrument", "shareholding", ["instrument_id"]
    )

    # ### statement_periods table
    op.create_table(
        "statement_periods",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("instrument_id", sa.Text(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("period_type", sa.Text(), nullable=False),
        sa.Column("basis", sa.Text(), nullable=False),
        sa.Column("audited", sa.Boolean(), nullable=True),
        sa.Column("revenue", sa.Numeric(18, 4), nullable=True),
        sa.Column("operating_profit", sa.Numeric(18, 4), nullable=True),
        sa.Column("net_profit", sa.Numeric(18, 4), nullable=True),
        sa.Column("diluted_eps", sa.Numeric(18, 4), nullable=True),
        sa.Column("total_equity", sa.Numeric(18, 4), nullable=True),
        sa.Column("total_debt", sa.Numeric(18, 4), nullable=True),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.instrument_id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "instrument_id", "period_end", "period_type", "basis"
        ),
    )
    op.create_index(
        "ix_statement_periods_instrument", "statement_periods", ["instrument_id"]
    )

    # ### Delivery columns on eod_prices
    op.add_column(
        "eod_prices",
        sa.Column("delivery_qty", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "eod_prices",
        sa.Column("delivery_percent", sa.Numeric(5, 2), nullable=True),
    )

    # ### sync_ledger table for idempotent run tracking
    op.create_table(
        "sync_ledger",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("run_type", sa.Text(), nullable=False),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("checksum", sa.Text(), nullable=True),
        sa.Column("rows_affected", sa.Integer(), nullable=True),
    )
    op.create_index(
        "ix_sync_ledger_run_type", "sync_ledger", ["run_type"]
    )
    op.create_index(
        "ix_sync_ledger_run_at", "sync_ledger", ["run_at"]
    )


def downgrade() -> None:
    # ### drop sync_ledger last to avoid FK issues in reverse order
    op.drop_index("ix_sync_ledger_run_at", table_name="sync_ledger")
    op.drop_index("ix_sync_ledger_run_type", table_name="sync_ledger")
    op.drop_table("sync_ledger")

    # ### delivery columns
    op.drop_column("eod_prices", "delivery_percent")
    op.drop_column("eod_prices", "delivery_qty")

    # ### statement_periods
    op.drop_index("ix_statement_periods_instrument", table_name="statement_periods")
    op.drop_table("statement_periods")

    # ### shareholding
    op.drop_index("ix_shareholding_instrument", table_name="shareholding")
    op.drop_table("shareholding")

    # ### announcements
    op.drop_index("ix_announcements_date", table_name="announcements")
    op.drop_index("ix_announcements_instrument", table_name="announcements")
    op.drop_table("announcements")

    # ### index_constituents
    op.drop_index("ix_index_constituents_snapshot", table_name="index_constituents")
    op.drop_table("index_constituents")