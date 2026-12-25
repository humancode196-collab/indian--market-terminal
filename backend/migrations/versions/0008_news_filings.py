"""Add news_filings table for NSE press releases and circulars.

Revision ID: 0008_news_filings
Revises: 0006_instrument_segment
Create Date: 2026-12-25 00:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "0008_news_filings"
down_revision = "0006_instrument_segment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "news_filings",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("headline", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=True),
        sa.Column("link", sa.Text(), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("published_date", sa.Date(), nullable=False),
        sa.Column("category", sa.Text(), nullable=True),
        sa.UniqueConstraint(
            "headline", "published_date", "source",
            name="uq_news_filings",
        ),
    )
    op.create_index(
        "ix_news_filings_published", "news_filings", ["published_date"]
    )


def downgrade() -> None:
    op.drop_index("ix_news_filings_published", table_name="news_filings")
    op.drop_table("news_filings")
