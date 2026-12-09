"""packages.<method>_price: fixed per-method totals (PageantVote PH legacy pricing)

Revision ID: b4e2c7d91f03
Revises: 9a3f61c2d8e5
Create Date: 2026-12-03 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b4e2c7d91f03'
down_revision: Union[str, Sequence[str], None] = '9a3f61c2d8e5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

METHODS = ("paypal", "stripe", "tazapay", "paymongo")


def upgrade() -> None:
    for m in METHODS:
        op.add_column('packages', sa.Column(f'{m}_price', sa.Numeric(14, 2), nullable=True))


def downgrade() -> None:
    for m in METHODS:
        op.drop_column('packages', f'{m}_price')
