"""Per-user speech: allowed text-to-speech models, and chosen engines and voices.

Revision ID: 085
Revises: 084
Create Date: 2026-12-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "085"
down_revision = "084"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_allowed_tts",
        sa.Column("user_id", sa.Text, nullable=False),
        sa.Column("alias", sa.Text, nullable=False),
        sa.Column("created", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("user_id", "alias"),
    )
    op.create_table(
        "voice_settings",
        sa.Column("user_id", sa.Text, primary_key=True),
        sa.Column("data", sa.Text, nullable=False),
        sa.Column("updated", sa.Text, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("voice_settings")
    op.drop_table("user_allowed_tts")
