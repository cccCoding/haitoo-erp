"""区分创作素材和三个参考图库，保留已有目录及图片关联。"""

from alembic import op
import sqlalchemy as sa


revision = "20261201_94"
down_revision = "20261129_93"
branch_labels = None
depends_on = None

FOLDERS = "creative_material_folders"


def upgrade():
    op.add_column(FOLDERS, sa.Column("library", sa.String(16), server_default="materials", nullable=False))


def downgrade():
    folders = sa.table(FOLDERS, sa.column("library", sa.String(16)))
    if op.get_bind().scalar(sa.select(folders.c.library).where(folders.c.library != "materials").limit(1)):
        raise RuntimeError("新图库已有目录，请使用发布前备份回退，避免新图库数据混入创作素材")
    op.drop_column(FOLDERS, "library")
