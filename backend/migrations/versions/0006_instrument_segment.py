"""Add segment column to instruments table.

Revision ID: 0006_instrument_segment
Revises: 0005_provider_instruments_pk
Create Date: 2026-12-25 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa

revision = "0006_instrument_segment"
down_revision = "0005_provider_instruments_pk"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "instruments",
        sa.Column("segment", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_instruments_segment", "instruments", ["segment"]
    )


def downgrade() -> None:
    op.drop_index("ix_instruments_segment", table_name="instruments")
    op.drop_column("instruments", "segment")
