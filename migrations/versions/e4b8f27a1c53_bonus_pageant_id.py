"""bonuses.pageant_id: a bonus tied to a pageant is that pageant's sponsorship money

Revision ID: e4b8f27a1c53
Revises: b41e7c2a9d03
Create Date: 2026-12-31 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e4b8f27a1c53'
down_revision: Union[str, Sequence[str], None] = 'b41e7c2a9d03'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bonuses', sa.Column('pageant_id', sa.Integer(), nullable=True))
    op.create_foreign_key('bonuses_pageant_id_fkey', 'bonuses', 'pageants', ['pageant_id'], ['id'])
    op.create_index(op.f('ix_bonuses_pageant_id'), 'bonuses', ['pageant_id'])


def downgrade() -> None:
    op.drop_index(op.f('ix_bonuses_pageant_id'), table_name='bonuses')
    op.drop_constraint('bonuses_pageant_id_fkey', 'bonuses', type_='foreignkey')
    op.drop_column('bonuses', 'pageant_id')
