"""user roles: user / admin / superadmin (the old "vip" role is now "admin")

Everyone who was "admin" or "vip" becomes "admin"; only SUPERADMIN becomes "superadmin".
Sites where that account doesn't exist yet: run tools/set_superadmin.py once it has signed up.

Revision ID: d7a3e5b90c16
Revises: e4b8f27a1c53
Create Date: 2026-12-31 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd7a3e5b90c16'
down_revision: Union[str, Sequence[str], None] = 'e4b8f27a1c53'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SUPERADMIN = 'robert.rigodon@corpen.net'


def upgrade() -> None:
    op.execute("UPDATE users SET role = 'admin' WHERE role = 'vip'")
    # Only an account that already was staff, so nobody gets in by registering the address first.
    op.execute(sa.text("UPDATE users SET role = 'superadmin' WHERE lower(email) = :e AND role = 'admin' "
                       "AND NOT removed AND NOT disabled AND NOT merged").bindparams(e=SUPERADMIN))


def downgrade() -> None:
    op.execute("UPDATE users SET role = 'admin' WHERE role = 'superadmin'")
