"""Payment methods: Tazapay and Stripe on; order PayMongo, PayPal, Stripe, Tazapay, Direct Deposit (2026-12-04)

Revision ID: c5f8a1e2d704
Revises: b4e2c7d91f03
Create Date: 2026-12-04 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c5f8a1e2d704'
down_revision: Union[str, Sequence[str], None] = 'b4e2c7d91f03'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PUT = sa.text("INSERT INTO settings (key, value) VALUES (:k, :v) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value")


def _put(pairs) -> None:
    for k, v in pairs:
        op.execute(_PUT.bindparams(k=k, v=v))


def upgrade() -> None:
    _put([("payment_method_order", "paymongo,paypal,stripe,tazapay,deposit"),
          ("payment_method_tazapay", "1"), ("payment_method_stripe", "1")])


def downgrade() -> None:
    _put([("payment_method_order", "paymongo,paypal,deposit,tazapay,stripe"),
          ("payment_method_tazapay", "0"), ("payment_method_stripe", "0")])
