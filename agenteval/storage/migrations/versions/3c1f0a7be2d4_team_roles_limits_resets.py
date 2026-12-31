"""team roles, limits and password resets

Revision ID: 3c1f0a7be2d4
Revises: 25804be94ee9
Create Date: 2026-12-31 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '3c1f0a7be2d4'
down_revision: str | None = '25804be94ee9'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column('teams', sa.Column('span_limit', sa.BigInteger(), nullable=True))
    op.add_column('teams', sa.Column('eval_limit', sa.BigInteger(), nullable=True))
    # Everyone who already has an account could change anything until now, so they stay able to.
    op.add_column('users', sa.Column('role', sa.String(length=16), nullable=False, server_default='owner'))
    op.alter_column('users', 'role', server_default=None)
    op.create_table('password_resets',
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('user_id', sa.String(length=36), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('token_hash')
    )
    op.create_index(op.f('ix_password_resets_user_id'), 'password_resets', ['user_id'], unique=False)
    op.create_table('usage',
    sa.Column('team_id', sa.String(length=36), nullable=False),
    sa.Column('month', sa.String(length=7), nullable=False),
    sa.Column('spans', sa.BigInteger(), nullable=False),
    sa.Column('evals', sa.BigInteger(), nullable=False),
    sa.ForeignKeyConstraint(['team_id'], ['teams.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('team_id', 'month')
    )


def downgrade() -> None:
    op.drop_table('usage')
    op.drop_index(op.f('ix_password_resets_user_id'), table_name='password_resets')
    op.drop_table('password_resets')
    op.drop_column('users', 'role')
    op.drop_column('teams', 'eval_limit')
    op.drop_column('teams', 'span_limit')
