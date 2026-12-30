"""Per-user pinned sessions, for the history in the side menu.

Revision ID: 084
Revises: 083
Create Date: 2026-12-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "084"
down_revision = "083"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workstream_pins",
        sa.Column("user_id", sa.Text, nullable=False),
        sa.Column("ws_id", sa.Text, nullable=False),
        sa.Column("created", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("user_id", "ws_id"),
    )


def downgrade() -> None:
    op.drop_table("workstream_pins")
