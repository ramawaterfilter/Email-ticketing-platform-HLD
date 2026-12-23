"""a support address is unique per mailbox, not across all of them

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-23 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


revision: str = "0013"
down_revision: Union[str, Sequence[str], None] = "0012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint("support_address_address_key", "support_address", type_="unique")
    op.create_unique_constraint("support_address_mailbox_address_uq", "support_address", ["mailbox_id", "address"])


def downgrade() -> None:
    op.drop_constraint("support_address_mailbox_address_uq", "support_address", type_="unique")
    op.create_unique_constraint("support_address_address_key", "support_address", ["address"])
