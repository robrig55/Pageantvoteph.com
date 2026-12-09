"""deposit requests: votes, promo, decided by/at, ip (Direct Deposit same as Vantle)

Revision ID: 7c1d2e9a4b10
Revises: 3dca5794b4f8
Create Date: 2026-12-02 01:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '7c1d2e9a4b10'
down_revision: Union[str, Sequence[str], None] = '3dca5794b4f8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('deposit_requests', sa.Column('votes', sa.Integer(), nullable=True))
    op.add_column('deposit_requests', sa.Column('promo_multiplier', sa.String(length=4), nullable=True))
    op.add_column('deposit_requests', sa.Column('decided_by_id', sa.Integer(), nullable=True))
    op.add_column('deposit_requests', sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('deposit_requests', sa.Column('ip', sa.String(length=64), nullable=True))
    op.create_foreign_key('fk_deposit_requests_decided_by_id_users', 'deposit_requests', 'users', ['decided_by_id'], ['id'])
    op.create_index(op.f('ix_deposit_requests_ip'), 'deposit_requests', ['ip'], unique=False)
    # Legacy rows: a decided request counts as decided when it was last updated.
    op.execute("UPDATE deposit_requests SET decided_at = updated_at WHERE status <> 'pending'")


def downgrade() -> None:
    op.drop_index(op.f('ix_deposit_requests_ip'), table_name='deposit_requests')
    op.drop_constraint('fk_deposit_requests_decided_by_id_users', 'deposit_requests', type_='foreignkey')
    for col in ('ip', 'decided_at', 'decided_by_id', 'promo_multiplier', 'votes'):
        op.drop_column('deposit_requests', col)
