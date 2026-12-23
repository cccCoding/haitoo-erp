import json
from io import StringIO
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from app.db_migrate import upgrade_database
from app.models import CreativeMaterialImage, CreativeTask, ImageFile, PodTask, ProductDraft, TaskStatus
from app.schema_version import alembic_config, assert_schema_current, schema_heads


class SchemaMigrationTests(unittest.TestCase):
    def test_matrix_section_migration_preserves_skus_and_other_steps(self):
        from app.hub_v5.models import MatrixCollection, MatrixPart, MatrixOperation
        from app.supply_common import digest
        from sqlalchemy import select
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261221_113")
            product = {"external_id": "1", "impressions": 0, "skus": [{"stock": 7}]}
            old = [{**product, "views": 1, "views_reason": None}]
            for kind in ("collection", "other"):
                connection.execute(MatrixPart.__table__.insert().values(
                    kind=kind, parent_id=1, number=0, payload=old, digest=digest(old)))
            connection.execute(MatrixCollection.__table__.insert().values(
                company_id=1, item_id=1, shop_id=1, content_hash=digest(old), part_count=1,
                header={"reasons":{"traffic":"近30天；浏览次数独立取商品管理页近28天字段"}},
                quality={"summary":{"views":1,"zero_views":0,"zero_impressions":1}}))
            connection.execute(MatrixOperation.__table__.insert().values(
                company_id=1, owner_id=1, name="测试", config={"collection_steps":["orders","products"]}))
            # 跨页验证游标，并防止回归为对商品大 JSON 排序的查询。
            from sqlalchemy import event
            connection.execute(MatrixPart.__table__.insert(), [
                dict(kind="collection", parent_id=1, number=i, payload=old, digest=digest(old))
                for i in range(1, 53)])
            reads = []
            def check_reads(conn, cursor, statement, parameters, context, executemany):
                if "FROM matrix_parts" in statement and "payload" in statement:
                    self.assertNotIn("ORDER BY", statement)
                    self.assertIn("WHERE matrix_parts.id = ?", statement)
                    reads.append(parameters[0])
            event.listen(connection, "before_cursor_execute", check_reads)
            try:
                command.upgrade(config, "head")
            finally:
                event.remove(connection, "before_cursor_execute", check_reads)
            self.assertEqual(len(reads), 53)
            self.assertEqual(len(set(reads)), 53)
            self.assertEqual(connection.scalar(select(MatrixPart.payload).where(
                MatrixPart.kind=="collection", MatrixPart.number==52)), [product])
            data = connection.execute(select(MatrixPart.payload, MatrixPart.digest).where(
                MatrixPart.kind=="collection", MatrixPart.number==0)).one()
            self.assertEqual(data, ([product], digest([product])))
            self.assertEqual(connection.scalar(select(MatrixPart.payload).where(MatrixPart.kind=="other")), old)
            self.assertEqual(connection.scalar(select(MatrixCollection.quality)), {"summary":{"zero_impressions":1}})
            self.assertEqual(connection.scalar(select(MatrixCollection.header))["reasons"]["traffic"], "近30天")
            self.assertEqual(connection.scalar(select(MatrixOperation.config))["collection_steps"],
                             ["orders","product_list","analysis"])

    def test_tk_retry_migration_preserves_existing_batches(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261217_111")
            items = json.dumps([{"url": "https://vt.tiktok.com/A/", "status": "failed"}])
            connection.execute(text(
                "INSERT INTO tk_capture_batches (id,company_id,owner_id,created_at,updated_at,state,reason,items) "
                "VALUES ('legacy',1,2,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,'done','',:items)"
            ), {"items": items})
            command.upgrade(config, "head")
            self.assertEqual(connection.execute(text(
                "SELECT items,run_id,runs FROM tk_capture_batches WHERE id='legacy'"
            )).one(), (items, None, None))

    def test_matrix_template_source_migration_preserves_snapshots_and_switches(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261210_100")
            connection.execute(text(
                "INSERT INTO matrix_shop_product_templates (id, company_id, owner_id, environment_id, shop_type, name, auto_match) "
                "VALUES (10, 1, 2, 3, 'cross_border', 'M05L', FALSE), (11, 1, 2, 3, 'cross_border', 'Y1', TRUE)"
            ))
            connection.execute(text(
                "INSERT INTO matrix_audits (company_id, actor_id, action, subject_id, payload, created_at) VALUES "
                "(1, 2, 'shop_templates.create', 3, :supplied, CURRENT_TIMESTAMP), "
                "(1, 2, 'shop_templates.create', 3, :manual, CURRENT_TIMESTAMP)"
            ), {"supplied":json.dumps({"id":10,"supply_template_id":42}),
                "manual":json.dumps({"id":11,"supply_template_id":None})})
            command.upgrade(config, "head")
            self.assertEqual(connection.execute(text(
                "SELECT name, auto_match, supply_template_id FROM matrix_shop_product_templates ORDER BY id"
            )).all(), [("M05L", False, 42), ("Y1", True, None)])
            command.downgrade(config, "20261210_100")
            self.assertNotIn("supply_template_id", {column["name"] for column in
                                                   inspect(connection).get_columns("matrix_shop_product_templates")})

    def test_prompt_stage_migration_preserves_existing_records_and_scopes_unique_names(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261206_96")
            connection.execute(text(
                "INSERT INTO user_template_prompts (id, company_id, user_id, template_id, name, content, created_at, updated_at) "
                "VALUES (10, 1, 2, 3, '同名', '旧要求', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ))
            command.upgrade(config, "head")
            self.assertEqual(connection.execute(text(
                "SELECT stage, content FROM user_template_prompts WHERE id=10"
            )).one(), ("first", "旧要求"))
            add_second = text(
                "INSERT INTO user_template_prompts (company_id, user_id, template_id, name, content, stage, created_at, updated_at) "
                "VALUES (1, 2, 3, '同名', '新提示词', 'second', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
            connection.execute(add_second)
            with self.assertRaises(IntegrityError):
                connection.execute(add_second)
            with self.assertRaisesRegex(RuntimeError, "存在二段提示词预设"):
                command.downgrade(config, "20261206_96")
            connection.execute(text("DELETE FROM user_template_prompts WHERE stage = 'second'"))
            command.downgrade(config, "20261206_96")
            self.assertEqual(connection.execute(text("SELECT content FROM user_template_prompts")).scalar_one(), "旧要求")

    def test_flash_sale_product_count_removal_preserves_activity_and_renewal(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261201_95")
            connection.execute(text(
                "INSERT INTO matrix_flash_activities "
                "(id, company_id, environment_id, external_id, name, status, ends_at, product_count, "
                "observed_at, source_item_id, dismissed_by) "
                "VALUES (10, 1, 2, 'old', '旧活动', 'expired', CURRENT_TIMESTAMP, 8, CURRENT_TIMESTAMP, 3, '[]')"
            ))
            connection.execute(text(
                "INSERT INTO matrix_flash_renewals "
                "(id, company_id, activity_id, item_id, stage, new_activity_id, terminated, evidence, updated_at) "
                "VALUES (11, 1, 10, 3, 'published', 'new', 0, '已核对', CURRENT_TIMESTAMP)"
            ))

            command.upgrade(config, "20261206_96")
            table = "matrix_flash_activities"
            self.assertNotIn("product_count", {column["name"] for column in inspect(connection).get_columns(table)})
            self.assertEqual(connection.execute(text(
                "SELECT name, status FROM matrix_flash_activities WHERE id=10"
            )).one(), ("旧活动", "expired"))
            self.assertEqual(connection.execute(text(
                "SELECT activity_id, new_activity_id FROM matrix_flash_renewals WHERE id=11"
            )).one(), (10, "new"))

            command.downgrade(config, "20261201_95")
            self.assertIsNone(connection.execute(text(
                "SELECT product_count FROM matrix_flash_activities WHERE id=10"
            )).scalar_one())

    def test_creative_libraries_preserve_existing_folders_images_and_tasks(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261129_93")
            connection.execute(text(
                "INSERT INTO creative_material_folders (id, company_id, parent_id, depth, name) "
                "VALUES (10, 1, NULL, 1, '花纹'), (11, 1, 10, 2, '花卉'), (12, 1, 11, 3, '玫瑰')"
            ))
            connection.execute(ImageFile.__table__.insert().values(
                id=20, company_id=1, object_key="old.png", url="https://img.example/old.png",
                mime_type="image/png", size_bytes=24))
            connection.execute(CreativeMaterialImage.__table__.insert().values(
                id=21, company_id=1, folder_id=12, image_file_id=20, name="旧图片", created_by=1))
            connection.execute(CreativeTask.__table__.insert().values(
                id=22, company_id=1, folder_id=12, name="旧任务", original_folder_path="花纹 / 花卉 / 玫瑰",
                target_count=1, created_by=1))

            command.upgrade(config, "20261201_94")
            rows = connection.execute(text(
                "SELECT id, parent_id, depth, library FROM creative_material_folders ORDER BY id"
            )).all()
            self.assertEqual(rows, [(10, None, 1, "materials"), (11, 10, 2, "materials"), (12, 11, 3, "materials")])
            self.assertEqual(connection.execute(text(
                "SELECT folder_id, image_file_id FROM creative_material_images WHERE id=21")).one(), (12, 20))
            self.assertEqual(connection.execute(text("SELECT folder_id FROM creative_tasks WHERE id=22")).scalar_one(), 12)
            command.downgrade(config, "20261129_93")
            self.assertNotIn("library", {column["name"] for column in inspect(connection).get_columns("creative_material_folders")})

    def test_matrix_diagnostics_migration_preserves_legacy_history(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, '20261115_81')
            connection.execute(text("INSERT INTO matrix_fires (id, plan_id, revision, fire_at, status) VALUES (900, 1, 1, CURRENT_TIMESTAMP, 'missed')"))
            command.upgrade(config, 'head')
            row = connection.execute(text('SELECT status, checked_at, reason FROM matrix_fires WHERE id=900')).one()
            self.assertEqual(row, ('missed', None, None))
            indexes = {i['name']:i['column_names'] for i in inspect(connection).get_indexes('matrix_fires')}
            self.assertEqual(indexes['ix_matrix_fire_history'], ['plan_id', 'fire_at'])
            command.downgrade(config, '20261115_81')
            self.assertEqual(connection.execute(text('SELECT status FROM matrix_fires WHERE id=900')).scalar_one(), 'missed')

    def test_category_site_migration_defaults_legacy_catalogs_to_my(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261110_75")
            connection.execute(text("INSERT INTO tiktok_category_catalogs "
                "(id, company_id, name, source_filename, template_type, template_blob, parsed_options, created_at, updated_at) "
                "VALUES (900, 1, '旧类目', 'old.xlsx', 'tiktok_cross_border', X'00', '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))
            command.upgrade(config, "head")
            self.assertEqual(connection.execute(text(
                "SELECT name, site FROM tiktok_category_catalogs WHERE id=900")).one(), ('旧类目', 'MY'))
            connection.execute(text("UPDATE tiktok_category_catalogs SET site='ID' WHERE id=900"))
            command.downgrade(config, "20261110_75")
            self.assertNotIn('site', {c['name'] for c in inspect(connection).get_columns('tiktok_category_catalogs')})
            self.assertEqual(connection.execute(text("SELECT name FROM tiktok_category_catalogs WHERE id=900")).scalar_one(), '旧类目')

    def test_supply_counts_migration_creates_empty_summaries_and_preserves_materials(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261108_74")
            connection.execute(text("INSERT INTO material_assets "
                "(id, company_id, url, name, sku, claimed_by, created_at, usage_status, supply_listed) "
                "VALUES (900, 1, 'https://img/old', '旧素材', 'OLD', 1, CURRENT_TIMESTAMP, 'unused', 1)"))
            command.upgrade(config, "head")
            for table in ("supply_template_counts", "supply_user_exhausted_counts"):
                self.assertEqual(connection.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one(), 0)
            indexes = {row["name"]: row["column_names"] for row in inspect(connection).get_indexes("material_assets")}
            self.assertEqual(indexes["ix_material_assets_supply_template"], ["company_id", "supply_listed", "template_id"])
            self.assertEqual(connection.execute(text("SELECT sku, supply_listed FROM material_assets WHERE id=900")).one(), ("OLD", 1))
            command.downgrade(config, "20261108_74")
            self.assertNotIn("supply_template_counts", inspect(connection).get_table_names())
            self.assertNotIn("supply_user_exhausted_counts", inspect(connection).get_table_names())
            self.assertEqual(connection.execute(text("SELECT sku FROM material_assets WHERE id=900")).scalar_one(), "OLD")

    def test_task_list_indexes_preserve_tasks_and_support_scoped_pagination(self):
        names = {
            'ix_pod_tasks_company_type_id_status': ['company_id', 'task_type', 'id', 'status'],
            'ix_pod_tasks_company_creator_type_id_status': ['company_id', 'created_by', 'task_type', 'id', 'status'],
        }
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, '20261104_63')
            connection.execute(PodTask.__table__.insert().values(id=900, company_id=1, template_id=1,
                created_by=1, status=TaskStatus.COMPLETED, parameters={}, result_urls=[], result_map=[]))
            command.upgrade(config, 'head')
            indexes = {row['name']: row['column_names'] for row in inspect(connection).get_indexes('pod_tasks')}
            for name, columns in names.items():
                self.assertEqual(indexes[name], columns)
            self.assertEqual(connection.execute(text('SELECT status FROM pod_tasks WHERE id=900')).scalar_one(), 'COMPLETED')
            command.downgrade(config, '20261104_63')
            self.assertTrue(set(names).isdisjoint(row['name'] for row in inspect(connection).get_indexes('pod_tasks')))
            self.assertEqual(connection.execute(text('SELECT COUNT(*) FROM pod_tasks')).scalar_one(), 1)

    def test_title_library_permission_migration_preserves_users_without_granting_access(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, '20261102_59')
            connection.execute(text("INSERT INTO users "
                "(id, company_id, name, email, password_hash, role, is_active, token_version, created_at) "
                "VALUES (1, 1, '运营', 'operator@example.com', 'hash', 'MEMBER', 1, 0, CURRENT_TIMESTAMP)"))
            command.upgrade(config, 'head')
            self.assertEqual(connection.execute(text(
                'SELECT name, title_library_admin FROM users WHERE id=1')).one(), ('运营', 0))
            command.downgrade(config, '20261102_59')
            self.assertNotIn('title_library_admin', {column['name'] for column in inspect(connection).get_columns('users')})
            self.assertEqual(connection.execute(text('SELECT name FROM users WHERE id=1')).scalar_one(), '运营')

    def test_result_concurrency_preserves_intervals_and_tasks(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261020_43")
            connection.execute(text("INSERT INTO task_queue_settings "
                "(id, submit_interval_ms, result_interval_ms) VALUES (1, 125, 7)"))
            connection.execute(PodTask.__table__.insert().values(id=900, company_id=1, template_id=1,
                status=TaskStatus.RUNNING, created_by=1, parameters={}, result_urls=[], result_map=[]))
            command.upgrade(config, "head")
            row = connection.execute(text("SELECT submit_interval_ms, result_interval_ms, "
                "result_concurrency FROM task_queue_settings WHERE id=1")).one()
            self.assertEqual(tuple(row), (125, 7, 5))
            self.assertEqual(connection.execute(text("SELECT status FROM pod_tasks WHERE id=900")).scalar_one(), TaskStatus.RUNNING.name)
            command.downgrade(config, "20261020_43")
            self.assertEqual(tuple(connection.execute(text("SELECT submit_interval_ms, result_interval_ms "
                "FROM task_queue_settings WHERE id=1")).one()), (125, 7))

    def setUp(self) -> None:
        self.engine = create_engine("sqlite://", poolclass=StaticPool)

    def tearDown(self) -> None:
        self.engine.dispose()

    def test_material_import_migration_preserves_legacy_source(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261008_31")
            connection.execute(text("INSERT INTO material_assets (id, company_id, source_task_id, url, name, sku, claimed_by, created_at, usage_status) VALUES (900, 1, 123, 'https://example.com/old', 'old', 'OLDSKU', 1, CURRENT_TIMESTAMP, 'used')"))
            command.upgrade(config, "head")
            row = connection.execute(text("SELECT source_type, source_task_id, url, sku, usage_status FROM material_assets WHERE id=900")).one()
            self.assertEqual(tuple(row), (None, 123, 'https://example.com/old', 'OLDSKU', 'used'))
            command.downgrade(config, "20261008_31")
            self.assertNotIn('source_type', {c['name'] for c in inspect(connection).get_columns('material_assets')})
            self.assertEqual(connection.execute(text("SELECT sku FROM material_assets WHERE id=900")).scalar_one(), 'OLDSKU')

    def test_unmigrated_database_is_rejected_by_application_check(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "请先执行 python -m app.db_migrate"):
            assert_schema_current(self.engine)

    def test_mysql_hub_xlsx_migration_emits_mediumblob_not_blob(self):
        for dialect in ("mysql", "mariadb"):
            output = StringIO()
            config = alembic_config()
            config.output_buffer = output
            with patch("app.config.get_settings", return_value=SimpleNamespace(database_url=f"{dialect}+pymysql://test@localhost/test")):
                command.upgrade(config, "20261007_28:20261007_29", sql=True)
            self.assertIn("ALTER TABLE hub_upload_tasks MODIFY export_blob MEDIUMBLOB NOT NULL", output.getvalue())

    def test_mysql_r2_migration_retains_nullable_legacy_blob(self):
        for dialect in ("mysql", "mariadb"):
            output = StringIO()
            config = alembic_config(); config.output_buffer = output
            with patch("app.config.get_settings", return_value=SimpleNamespace(database_url=f"{dialect}+pymysql://test@localhost/test")):
                command.upgrade(config, "20261007_29:20261007_30", sql=True)
            sql = output.getvalue()
            self.assertIn("MODIFY export_blob MEDIUMBLOB NULL", sql)
            self.assertIn("ADD COLUMN export_url VARCHAR(1024)", sql)
            self.assertIn("export_expires_at", sql)

    def test_baseline_migration_creates_schema_and_records_current_head(self) -> None:
        with self.engine.begin() as connection:
            upgrade_database(connection)
            current, expected = schema_heads(connection)

        self.assertEqual(current, expected)
        self.assertIn("users", inspect(self.engine).get_table_names())
        self.assertIn("alembic_version", inspect(self.engine).get_table_names())
        self.assertIn("login_rate_limits", inspect(self.engine).get_table_names())
        self.assertIn("product_library_ranking_tasks", inspect(self.engine).get_table_names())
        task_columns = {column["name"] for column in inspect(self.engine).get_columns("product_library_ranking_tasks")}
        self.assertTrue({"company_id", "task_id", "status", "snapshot_date", "requested_at",
                         "started_at", "finished_at", "error"}.issubset(task_columns))
        self.assertTrue({
            "product_library_sources", "product_library_products", "product_library_orders",
            "product_library_order_products",
        }.issubset(inspect(self.engine).get_table_names()))
        draft_columns = {column["name"]: column for column in inspect(self.engine).get_columns("product_drafts")}
        self.assertIn("pending", str(draft_columns["workflow_stage"]["default"]))
        assert_schema_current(self.engine)

    def test_hub_template_backfill_requires_complete_company_consistent_drafts(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261007_30")
            connection.execute(text("INSERT INTO companies (id, name, is_active, created_at) VALUES (1, 'Company', 1, CURRENT_TIMESTAMP)"))
            connection.execute(text("INSERT INTO product_templates (id, company_id, name, is_platform, status, color_count, sku_count) VALUES (1, 1, 'M05L', 0, 'published', 1, 1), (2, 1, 'M06L', 0, 'published', 1, 1)"))
            for identity, company, template in ((1, 1, 1), (2, 1, 2), (3, 2, 1)):
                connection.execute(ProductDraft.__table__.insert().values(id=identity, company_id=company, template_id=template, title="Draft", image_urls=[], sku_items=[], status="draft", created_by=1, updated_by=1))
            for identity, ids in ((1, "[1]"), (2, "[1,999]"), (3, "[1,2]"), (4, "[3]"), (5, "[]")):
                connection.execute(text("INSERT INTO hub_upload_tasks (id, company_id, created_by, draft_ids, export_filename, parameters, status, stage, logs, created_at) VALUES (:id, 1, 1, :ids, 'test.xlsx', '{}', 'queued', 'queued', '[]', CURRENT_TIMESTAMP)"), {"id": identity, "ids": ids})
            command.upgrade(config, "20261008_31")
            rows = connection.execute(text("SELECT template_id, template_name FROM hub_upload_tasks ORDER BY id")).all()
            self.assertEqual(rows, [(1, "M05L"), (None, None), (None, None), (None, None), (None, None)])

    def test_title_requirements_use_revision_25_without_confirmed_info(self) -> None:
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261005_25")
            connection.execute(text("INSERT INTO companies (id, name, is_active, created_at) VALUES (900, 'Existing Company', 1, CURRENT_TIMESTAMP)"))
            connection.execute(text("INSERT INTO product_templates (id, company_id, name, title_template, is_platform, status, color_count, sku_count) VALUES (900, 900, 'TEST', 'Existing title rules', 0, 'published', 1, 1)"))
            command.upgrade(config, "head")
            current, expected = schema_heads(connection)
            self.assertEqual(current, expected)
            columns = {column['name'] for column in inspect(connection).get_columns('product_templates')}
            self.assertNotIn('confirmed_product_info', columns)
            self.assertEqual(connection.execute(text("SELECT title_template FROM product_templates WHERE id=900")).scalar_one(), 'Existing title rules')
            self.assertEqual(connection.execute(text("SELECT name FROM companies WHERE id=900")).scalar_one(), 'Existing Company')
        assert_schema_current(self.engine)

    def test_cross_company_collection_defaults_off_and_preserves_materials(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261011_33")
            connection.execute(text("INSERT INTO companies (id, name, is_active, created_at) VALUES (900, 'Existing', 1, CURRENT_TIMESTAMP)"))
            command.upgrade(config, "head")
            self.assertFalse(connection.scalar(text("SELECT cross_company_collect_enabled FROM companies WHERE id=900")))
            for table in ("cross_company_collection_batches", "cross_company_collection_items", "cross_company_collection_permission_logs"):
                self.assertIn(table, inspect(connection).get_table_names())
            command.downgrade(config, "20261011_33")
            self.assertNotIn('cross_company_collect_enabled', {c['name'] for c in inspect(connection).get_columns('companies')})
            self.assertEqual(connection.scalar(text("SELECT name FROM companies WHERE id=900")), 'Existing')

    def test_hub_upgrade_preserves_history_without_granting_access(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261006_26")
            connection.execute(text("INSERT INTO companies (id, name, is_active, created_at) VALUES (1, 'Legacy', 1, CURRENT_TIMESTAMP)"))
            connection.execute(text("INSERT INTO shops (id, company_id, name, region, auth_status, shop_type, hubstudio_container_code, hub_agent_id) VALUES (1, 1, 'Legacy Local', 'MY', 'local', 'local', 'env-1', 1)"))
            for identity, status in ((1, 'queued'), (2, 'running'), (3, 'completed')):
                connection.execute(text("INSERT INTO hub_upload_tasks (id, company_id, shop_id, agent_id, created_by, draft_ids, export_filename, export_blob, parameters, status, stage, logs, claim_token, created_at) VALUES (:id, 1, 1, 1, 1, '[1]', 'snapshot.xlsx', :blob, '{}', :status, :status, '[]', 'old-token', CURRENT_TIMESTAMP)"), {"id": identity, "status": status, "blob": b'PKsnapshot'})
            command.upgrade(config, "20261127_91")
            env = connection.execute(text("SELECT id, auto_upload_enabled, synced_at FROM hub_environments")).one()
            self.assertFalse(env.auto_upload_enabled)
            self.assertIsNone(env.synced_at)
            self.assertEqual(connection.scalar(text("SELECT COUNT(*) FROM hub_environment_access")), 0)
            records = connection.execute(text("SELECT status, claim_token, environment_id, export_blob, lease_expires_at FROM hub_upload_tasks ORDER BY id")).all()
            self.assertEqual([r.status for r in records], ['awaiting_attention', 'awaiting_attention', 'completed'])
            self.assertIsNone(records[0].claim_token)
            self.assertIsNone(records[1].claim_token)
            self.assertIsNone(records[1].lease_expires_at)
            self.assertTrue(all(r.environment_id == env.id and r.export_blob == b'PKsnapshot' for r in records))
            self.assertEqual(connection.scalar(text("SELECT task_id FROM hub_environment_locks")), 1)
            self.assertEqual(connection.scalar(text("SELECT COUNT(*) FROM shops")), 1)
            self.assertEqual(connection.scalar(text("SELECT task_id FROM hub_runtime_locks")), 1)
            self.assertEqual(connection.scalar(text("SELECT container_code FROM hub_upload_tasks WHERE id=2")), "env-1")

    def test_running_upgrade_again_is_a_no_op(self) -> None:
        with self.engine.connect() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "head")
            first_tables = set(inspect(connection).get_table_names())
            command.upgrade(config, "head")
            second_tables = set(inspect(connection).get_table_names())

        self.assertEqual(first_tables, second_tables)
        with self.engine.connect() as connection:
            current, expected = schema_heads(connection)
            self.assertEqual(current, expected)

    def test_remove_collect_box_sync_deletes_cache_and_preserves_account_shops_and_drafts(self):
        sync_columns = {
            "miaoshou_collect_box_initial_synced_at",
            "miaoshou_collect_box_last_synced_at",
            "miaoshou_collect_box_last_pruned_at",
        }
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261010_32")
            connection.execute(text("INSERT INTO companies (id, name, is_active, miaoshou_app_id, miaoshou_secret_encrypted, miaoshou_collect_box_initial_synced_at, miaoshou_collect_box_last_synced_at, miaoshou_collect_box_last_pruned_at, created_at) VALUES (1, 'Company', 1, 'app-id', 'encrypted-secret', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))
            connection.execute(text("INSERT INTO shops (id, company_id, name, region, external_shop_id, auth_status, shop_type) VALUES (1, 1, 'Shop', 'MY', 'external-1', 'active', 'cross_border')"))
            connection.execute(ProductDraft.__table__.insert().values(id=1, company_id=1, title="Published draft", image_urls=[], sku_items=[], status="published", workflow_stage="published", miaoshou_collect_box_id="901", tiktok_collect_box_id="902"))
            connection.execute(text("INSERT INTO miaoshou_collect_box_items (company_id, common_collect_box_detail_id, title, last_synced_at, created_at, updated_at) VALUES (1, '903', 'External product', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))

            command.upgrade(config, "head")
            self.assertNotIn("miaoshou_collect_box_items", inspect(connection).get_table_names())
            self.assertTrue(sync_columns.isdisjoint(column["name"] for column in inspect(connection).get_columns("companies")))
            self.assertEqual(tuple(connection.execute(text("SELECT miaoshou_app_id, miaoshou_secret_encrypted FROM companies WHERE id=1")).one()), ("app-id", "encrypted-secret"))
            self.assertEqual(connection.scalar(text("SELECT external_shop_id FROM shops WHERE id=1")), "external-1")
            self.assertEqual(tuple(connection.execute(text("SELECT title, miaoshou_collect_box_id, tiktok_collect_box_id FROM product_drafts WHERE id=1")).one()), ("Published draft", "901", "902"))

            command.downgrade(config, "20261010_32")
            self.assertEqual(connection.scalar(text("SELECT COUNT(*) FROM miaoshou_collect_box_items")), 0)
            self.assertEqual(tuple(connection.execute(text("SELECT miaoshou_collect_box_initial_synced_at, miaoshou_collect_box_last_synced_at, miaoshou_collect_box_last_pruned_at FROM companies WHERE id=1")).one()), (None, None, None))
            self.assertEqual(len(inspect(connection).get_indexes("miaoshou_collect_box_items")), 5)
            command.upgrade(config, "head")
        assert_schema_current(self.engine)

    def test_mysql_collect_box_removal_only_drops_sync_storage(self):
        for dialect in ("mysql", "mariadb"):
            output = StringIO()
            config = alembic_config()
            config.output_buffer = output
            with patch("app.config.get_settings", return_value=SimpleNamespace(database_url=f"{dialect}+pymysql://test@localhost/test")):
                command.upgrade(config, "20261010_32:20261011_33", sql=True)
            sql = output.getvalue()
            self.assertIn("DROP TABLE miaoshou_collect_box_items", sql)
            self.assertIn("DROP COLUMN miaoshou_collect_box_initial_synced_at", sql)
            self.assertIn("DROP COLUMN miaoshou_collect_box_last_synced_at", sql)
            self.assertIn("DROP COLUMN miaoshou_collect_box_last_pruned_at", sql)
            self.assertNotIn("ALTER TABLE product_drafts", sql)
            self.assertNotIn("DROP COLUMN miaoshou_app_id", sql)

    def test_queue_intervals_migrate_seconds_to_milliseconds_once(self) -> None:
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261005_25")
            connection.execute(text("INSERT INTO task_queue_settings "
                                    "(id, submit_interval_seconds, result_interval_seconds) VALUES (1, 2, 7)"))
            command.upgrade(config, "head")
            command.upgrade(config, "head")
            self.assertEqual(tuple(connection.execute(text(
                "SELECT submit_interval_ms, result_interval_ms FROM task_queue_settings WHERE id=1"
            )).one()), (2000, 7000))
            command.downgrade(config, "20261005_25")
            self.assertEqual(tuple(connection.execute(text(
                "SELECT submit_interval_seconds, result_interval_seconds FROM task_queue_settings WHERE id=1"
            )).one()), (2, 7))

    def test_shop_identity_constraint_and_hub_upload_task_indexes_are_migrated(self) -> None:
        with self.engine.begin() as connection:
            upgrade_database(connection)
            inspector = inspect(connection)
            shop_constraints = inspector.get_unique_constraints("shops")
            hub_upload_indexes = {item["name"] for item in inspector.get_indexes("hub_upload_tasks")}
            pod_task_indexes = {item["name"] for item in inspector.get_indexes("pod_tasks")}
            material_indexes = {item["name"] for item in inspector.get_indexes("material_assets")}

        self.assertTrue(any(
            item["name"] == "uq_shops_company_external_shop_type"
            and item["column_names"] == ["company_id", "external_shop_id", "shop_type"]
            for item in shop_constraints
        ))
        self.assertTrue({
            "ix_hub_upload_tasks_status",
            "ix_hub_upload_tasks_created_by",
            "ix_hub_upload_tasks_claim_token",
        }.issubset(hub_upload_indexes))
        self.assertIn("ix_pod_tasks_status_created_at_id", pod_task_indexes)
        self.assertIn("ix_material_assets_company_created_id", material_indexes)
        self.assertIn("ix_material_assets_company_creator_created_id", material_indexes)

    def test_shop_identity_migration_rejects_existing_duplicate_cross_border_shops(self) -> None:
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20260920_15")
            connection.execute(text("""
                INSERT INTO companies (id, name, is_active, created_at)
                VALUES (1, 'Test Company', 1, CURRENT_TIMESTAMP)
            """))
            connection.execute(text("""
                INSERT INTO shops (id, company_id, name, region, external_shop_id, auth_status, shop_type)
                VALUES
                    (1, 1, 'First', 'MY', 'external-1', 'active', 'cross_border'),
                    (2, 1, 'Second', 'MY', 'external-1', 'active', 'cross_border')
            """))

            with self.assertRaisesRegex(RuntimeError, "发现重复跨境店"):
                command.upgrade(config, "head")

    def test_existing_unversioned_database_requires_explicit_adoption(self) -> None:
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20260911_01")
            connection.execute(text("""
                INSERT INTO companies (id, name, is_active, created_at)
                VALUES (1, 'Legacy company', 1, CURRENT_TIMESTAMP)
            """))
            connection.execute(text("DROP TABLE alembic_version"))

            with self.assertRaisesRegex(RuntimeError, "--adopt-legacy"):
                upgrade_database(connection)

            upgrade_database(connection, adopt_legacy=True)
            current, expected = schema_heads(connection)
            company_name = connection.scalar(text("SELECT name FROM companies WHERE id = 1"))

        self.assertEqual(current, expected)
        self.assertEqual(company_name, "Legacy company")

    def test_main_image_column_is_migrated_into_ordered_images_then_removed(self) -> None:
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20260911_02")
            connection.execute(text("""
                INSERT INTO product_drafts (
                    id, company_id, title, status, image_urls, sku_items, carousel_items,
                    export_count, created_at, updated_at, main_image_url
                ) VALUES (
                    1, 1, 'Legacy draft', 'pending_publish', '[]', :sku_items, '[]',
                    0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, :main_image_url
                )
            """), {
                "sku_items": json.dumps([{"sku": "SKU1", "image_url": "https://img.example/sku.png"}]),
                "main_image_url": "https://img.example/main.png",
            })
            command.upgrade(config, "head")
            row = connection.execute(text(
                "SELECT carousel_items, image_urls FROM product_drafts WHERE id = 1"
            )).mappings().one()

        self.assertNotIn("main_image_url", {column["name"] for column in inspect(self.engine).get_columns("product_drafts")})
        items = json.loads(row["carousel_items"])
        self.assertEqual([item["image_url"] for item in items], [
            "https://img.example/main.png",
            "https://img.example/sku.png",
        ])
        self.assertEqual(json.loads(row["image_urls"]), [
            "https://img.example/main.png",
            "https://img.example/sku.png",
        ])


if __name__ == "__main__":
    unittest.main()
