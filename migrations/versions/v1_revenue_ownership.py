"""Pin generated Revenue drafts to the shared dialogue ownership epoch."""
import sqlalchemy as sa
from alembic import op

revision = "v1_revenue_ownership"
down_revision = "v1_revenue_bridge"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("drafts", sa.Column("revenue_ownership_epoch", sa.Integer()))


def downgrade():
    op.drop_column("drafts", "revenue_ownership_epoch")
