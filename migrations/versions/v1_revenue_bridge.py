"""Persist structured, chat-scoped Revenue events and reply settlement."""
import sqlalchemy as sa
from alembic import op

revision = "v1_revenue_bridge"
down_revision = "v1_foundation"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("chats", sa.Column("revenue_opted_out", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.alter_column("chats", "revenue_opted_out", server_default=None)
    op.add_column("chats", sa.Column("revenue_disclosed_at", sa.DateTime(timezone=True)))
    op.add_column("drafts", sa.Column("revenue_catalogue", sa.String(64)))
    op.create_table(
        "revenue_commands",
        sa.Column("sequence", sa.Integer(), primary_key=True),
        sa.Column("command_id", sa.String(36), nullable=False, unique=True),
        sa.Column("chat_id", sa.String(32), sa.ForeignKey("chats.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("source_message", sa.BigInteger()),
        sa.Column("depends_on", sa.String(36)),
        sa.Column("catalogue_version", sa.String(64)),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("created", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_revenue_commands_chat_id", "revenue_commands", ["chat_id"])


def downgrade():
    op.drop_table("revenue_commands")
    op.drop_column("drafts", "revenue_catalogue")
    op.drop_column("chats", "revenue_disclosed_at")
    op.drop_column("chats", "revenue_opted_out")
