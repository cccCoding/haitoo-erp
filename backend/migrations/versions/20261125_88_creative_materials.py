"""Add company creative material folders and image placements."""

from alembic import op
import sqlalchemy as sa

revision = "20261125_88"
down_revision = "20261125_87"
branch_labels = None
depends_on = None

FOLDERS = "creative_material_folders"
IMAGES = "creative_material_images"


def upgrade():
    op.create_table(
        FOLDERS,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("parent_id", sa.Integer(), sa.ForeignKey(f"{FOLDERS}.id")),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
    )
    op.create_index("ix_creative_folder_parent", FOLDERS, ["company_id", "parent_id"])
    op.create_table(
        IMAGES,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("folder_id", sa.Integer(), sa.ForeignKey(f"{FOLDERS}.id"), nullable=False),
        sa.Column("image_file_id", sa.Integer(), sa.ForeignKey("image_files.id"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("company_id", "folder_id", "image_file_id", name="uq_creative_image_folder_file"),
    )
    op.create_index("ix_creative_image_gallery", IMAGES, ["company_id", "folder_id", "id"])


def downgrade():
    op.drop_table(IMAGES)
    op.drop_table(FOLDERS)
