"""mailbox backfill window defaults to 15 days

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-22 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


revision: str = "0011"
down_revision: Union[str, Sequence[str], None] = "0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Only the default for mailboxes connected from now on; existing rows keep their value.
    op.alter_column("mailbox", "backfill_days", server_default="15")


def downgrade() -> None:
    op.alter_column("mailbox", "backfill_days", server_default="7")
