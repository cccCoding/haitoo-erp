"""按白底图和二段参考图文件组合归类素材。"""

from alembic import op
import sqlalchemy as sa


revision = "20261208_98"
down_revision = "20261208_97"
branch_labels = None
depends_on = None

REFERENCE_COLUMNS = ("model_file_id", "background_file_id", "pose_file_id")


def upgrade():
    if op.get_bind().dialect.name in {"mysql", "mariadb"}:
        op.execute(
            "ALTER TABLE material_styles "
            "ADD COLUMN model_file_id INTEGER NOT NULL DEFAULT 0, "
            "ADD COLUMN background_file_id INTEGER NOT NULL DEFAULT 0, "
            "ADD COLUMN pose_file_id INTEGER NOT NULL DEFAULT 0, "
            "ADD COLUMN reference_names JSON, "
            "MODIFY COLUMN name VARCHAR(900) NOT NULL, "
            "ADD CONSTRAINT uq_material_styles_sources "
            "UNIQUE (source_white_image_id, model_file_id, background_file_id, pose_file_id), "
            "DROP INDEX uq_material_styles_white_image"
        )
        return
    with op.batch_alter_table("material_styles") as batch:
        for name in REFERENCE_COLUMNS:
            batch.add_column(sa.Column(name, sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("reference_names", sa.JSON(), nullable=True))
        batch.alter_column("name", existing_type=sa.String(80), type_=sa.String(900), existing_nullable=False)
        batch.create_unique_constraint("uq_material_styles_sources", ["source_white_image_id", *REFERENCE_COLUMNS])
        batch.drop_constraint("uq_material_styles_white_image", type_="unique")


def downgrade():
    db = op.get_bind()
    if db.execute(sa.text(
        "SELECT 1 FROM material_styles WHERE model_file_id <> 0 OR background_file_id <> 0 OR pose_file_id <> 0 LIMIT 1"
    )).scalar():
        raise RuntimeError("存在二段组合分类，无法安全降级")
    if db.dialect.name in {"mysql", "mariadb"}:
        op.execute(
            "ALTER TABLE material_styles "
            "ADD CONSTRAINT uq_material_styles_white_image UNIQUE (source_white_image_id), "
            "DROP INDEX uq_material_styles_sources, "
            "DROP COLUMN model_file_id, DROP COLUMN background_file_id, "
            "DROP COLUMN pose_file_id, DROP COLUMN reference_names, "
            "MODIFY COLUMN name VARCHAR(80) NOT NULL"
        )
        return
    with op.batch_alter_table("material_styles") as batch:
        batch.create_unique_constraint("uq_material_styles_white_image", ["source_white_image_id"])
        batch.drop_constraint("uq_material_styles_sources", type_="unique")
        for name in (*REFERENCE_COLUMNS, "reference_names"):
            batch.drop_column(name)
        batch.alter_column("name", existing_type=sa.String(900), type_=sa.String(80), existing_nullable=False)
