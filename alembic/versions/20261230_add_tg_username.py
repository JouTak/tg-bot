"""Add Telegram username to users.

Revision ID: 20261230_tg_username
Revises: 20261006_auth_login
"""

import sqlalchemy as sa
from alembic import op


revision = "20261230_tg_username"
down_revision = "20261006_auth_login"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    if not inspector.has_table("users"):
        return

    columns = {column["name"] for column in inspector.get_columns("users")}
    indexes = {index["name"] for index in inspector.get_indexes("users")}
    index_name = op.f("ix_users_tg_username")

    if "tg_username" not in columns:
        with op.batch_alter_table("users") as batch_op:
            batch_op.add_column(sa.Column("tg_username", sa.String(32), nullable=True))
    if index_name not in indexes:
        with op.batch_alter_table("users") as batch_op:
            batch_op.create_index(index_name, ["tg_username"], unique=False)


def downgrade():
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    if not inspector.has_table("users"):
        return

    columns = {column["name"] for column in inspector.get_columns("users")}
    indexes = {index["name"] for index in inspector.get_indexes("users")}
    index_name = op.f("ix_users_tg_username")

    if index_name in indexes:
        with op.batch_alter_table("users") as batch_op:
            batch_op.drop_index(index_name)
    if "tg_username" in columns:
        with op.batch_alter_table("users") as batch_op:
            batch_op.drop_column("tg_username")
