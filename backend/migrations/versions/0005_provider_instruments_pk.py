"""M8: provider_instruments primary key (source, instrument_id).

Revision ID: 0005_provider_instruments_pk
Revises: 0004_m7_extensions
Create Date: 2026-12-23 00:00:00.000000
"""

from alembic import op

revision = "0005_provider_instruments_pk"
down_revision = "0004_m7_extensions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "provider_instruments_pkey", "provider_instruments", type_="primary"
    )
    op.create_primary_key(
        "provider_instruments_pkey",
        "provider_instruments",
        ["source", "instrument_id"],
    )
    op.create_unique_constraint(
        "uq_provider_instruments_source_token",
        "provider_instruments",
        ["source", "provider_token"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_provider_instruments_source_token",
        "provider_instruments",
        type_="unique",
    )
    op.drop_constraint(
        "provider_instruments_pkey", "provider_instruments", type_="primary"
    )
    op.create_primary_key(
        "provider_instruments_pkey",
        "provider_instruments",
        ["instrument_id"],
    )
