"""A built-in ``chat`` persona for everyday, non-coding conversations.

The stock interactive persona (``engineer``) frames every session as software
work, which is the wrong voice for "what should I cook tonight".  ``chat`` is
the same interactive workstream with the same tools, MCP and memory — only the
BASE prompt differs, so nothing about permissions or approvals changes.

File-backed like the 063 seeds (prose lives in ``prompts/personas/chat.md``).
An operator may already have made a persona called ``chat``; that row wins and
the seed is skipped, because ``name`` is unique and their prompt is theirs.

Revision ID: 083
Revises: 082
Create Date: 2026-12-30
"""

from __future__ import annotations

import datetime

import sqlalchemy as sa
from alembic import op

revision = "083"
down_revision = "082"
branch_labels = None
depends_on = None

PERSONA_ID = "builtin-chat"
PERSONA_NAME = "chat"


def upgrade() -> None:
    bind = op.get_bind()
    taken = bind.execute(
        sa.text("SELECT 1 FROM personas WHERE name = :n"), {"n": PERSONA_NAME}
    ).fetchone()
    if taken is not None:
        return
    now = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S")
    bind.execute(
        sa.text(
            "INSERT INTO personas (persona_id, name, display_name, description, "
            "base_prompt, base_prompt_file, tool_allowlist, mcp_enabled, memory_enabled, "
            "applies_to_kinds, is_default, enabled, org_id, created_by, created, updated) "
            "VALUES (:pid, :name, 'Chat', :descr, NULL, 'chat.md', NULL, 1, 1, "
            "'[\"interactive\"]', 0, 1, '', 'migration', :now, :now)"
        ),
        {
            "pid": PERSONA_ID,
            "name": PERSONA_NAME,
            "descr": "Everyday assistant for day-to-day life. Full tools, conversational voice.",
            "now": now,
        },
    )


def downgrade() -> None:
    op.get_bind().execute(
        sa.text("DELETE FROM personas WHERE persona_id = :pid"), {"pid": PERSONA_ID}
    )
