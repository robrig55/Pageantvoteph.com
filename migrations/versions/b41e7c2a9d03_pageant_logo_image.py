"""pageants.logo_image: optional transparent PNG logo for the Top 9 infographic

Revision ID: b41e7c2a9d03
Revises: c5f8a1e2d704
Create Date: 2026-12-15 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b41e7c2a9d03'
down_revision: Union[str, Sequence[str], None] = 'c5f8a1e2d704'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Added by hand on pageantvote.com first; only add it where it is missing.
    cols = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('pageants')}
    if 'logo_image' not in cols:
        op.add_column('pageants', sa.Column('logo_image', sa.String(200), nullable=True))


def downgrade() -> None:
    op.drop_column('pageants', 'logo_image')
