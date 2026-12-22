"""Add unique natural key to corporate_actions table

Revision ID: 4_cau
Revises: 0003_eod_and_fundamentals
Create Date: 2026-12-23
"""

from alembic import op
import sqlalchemy as sa

revision = "4_cau"
down_revision = "0003_eod_and_fundamentals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Add unique natural key (instrument_id, ex_date, action_type)
    op.create_unique_constraint(
        "uq_corp_actions",
        "corporate_actions",
        ["instrument_id", "ex_date", "action_type"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_corp_actions", "corporate_actions", type_="unique")