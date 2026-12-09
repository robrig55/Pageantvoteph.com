"""pageants.share_pct: per-pageant organizer share of boost earnings (Vantle parity)

Revision ID: 9a3f61c2d8e5
Revises: 7c1d2e9a4b10
Create Date: 2026-12-03 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '9a3f61c2d8e5'
down_revision: Union[str, Sequence[str], None] = '7c1d2e9a4b10'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Every existing pageant keeps today's 70% (BOOST_COMMISSION).
    op.add_column('pageants', sa.Column('share_pct', sa.Numeric(5, 2), nullable=False, server_default='70'))


def downgrade() -> None:
    op.drop_column('pageants', 'share_pct')
