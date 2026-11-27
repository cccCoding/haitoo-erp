"""旧路由下线及旧表结构清理回归。"""

import unittest
from unittest.mock import patch

from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from app.main import app
from app.retire_hub_v4 import CleanupError, cleanup
from app.schema_version import alembic_config
from app.storage import StorageError


def seed_old_and_matrix_tasks(connection):
    connection.execute(text("INSERT INTO companies (id, name, is_active, created_at) VALUES (5, 'Example', 1, CURRENT_TIMESTAMP)"))
    connection.execute(text("""
        INSERT INTO hub_upload_tasks (id, company_id, created_by, source_kind, matrix_item_id, draft_ids,
            export_filename, export_url, export_deleted_at, parameters, status, stage, logs, created_at)
        VALUES (10, 5, 1, 'draft', NULL, '[11]', 'test.xlsx',
                'https://r2.invalid/private/hub-exports/company/5/test.xlsx', CURRENT_TIMESTAMP,
                '{}', 'awaiting_attention', 'manual_attention', '[]', CURRENT_TIMESTAMP),
               (12, 5, 1, 'supply', 21, '[]', 'matrix.xlsx', NULL, NULL,
                '{}', 'running', 'file_ready', '[]', CURRENT_TIMESTAMP)
    """))
    connection.execute(text("""
        INSERT INTO hub_upload_attempts (id, task_id, number, status, logs, started_at)
        VALUES (30, 10, 1, 'awaiting_attention', '[]', CURRENT_TIMESTAMP),
               (31, 10, 2, 'awaiting_attention', '[]', CURRENT_TIMESTAMP),
               (32, 12, 1, 'running', '[]', CURRENT_TIMESTAMP)
    """))
    connection.execute(text("""
        INSERT INTO hub_runtime_locks (id, company_id, container_code, task_id, matrix_item_id, fencing)
        VALUES (5, 5, 'old-env', 10, NULL, 4), (6, 5, 'matrix-env', 12, 21, 8)
    """))
    connection.execute(text("INSERT INTO hub_environment_locks (environment_id, company_id, task_id) VALUES (45, 5, 10)"))


class HubRetirementTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)

    def test_old_routes_are_gone_and_current_pairing_and_matrix_routes_exist(self):
        client = TestClient(app)
        paths = app.openapi()["paths"]
        for method, path in (
            ("POST", "/drafts/submit-to-hubstudio"), ("GET", "/hub-upload-tasks"),
            ("GET", "/hub-upload-tasks/1"), ("POST", "/hub-upload-tasks/1/cancel"),
            ("PUT", "/hubstudio/account"), ("PUT", "/shops/1/hubstudio-binding"),
            ("GET", "/hub-environments"), ("GET", "/hub-agent/config"),
            ("GET", "/hub-agent/templates"), ("GET", "/hub-agent/queue"),
            ("POST", "/hub-agent/claim"), ("POST", "/hub-agent/heartbeat"),
            ("GET", "/hub-agent/tasks/1/file"), ("POST", "/hub-agent/tasks/1/report"),
        ):
            with self.subTest(path=path):
                self.assertIn(client.request(method, path).status_code, (404, 405))
        self.assertFalse(any(path.startswith(("/hub-upload-tasks", "/hub-environments")) for path in paths))
        self.assertNotIn("/drafts/submit-to-hubstudio", paths)
        for path in ("/drafts/export-tiktok", "/hub-agents/register", "/hub-agent/pairings",
                     "/hub-agent/pairings/complete", "/hub-v5/agent/heartbeat",
                     "/hub-v5/agent/items/{identity}/claim", "/hub-v5/runs/{identity}/events"):
            self.assertIn(path, paths)

    def test_cleanup_upgrade_and_downgrade_preserve_matrix_rows(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261127_91")
            seed_old_and_matrix_tasks(connection)

            with self.assertRaisesRegex(RuntimeError, "仍有旧草稿"):
                command.upgrade(config, "head")
            self.assertTrue(inspect(connection).has_table("hub_environments"))
            preview = cleanup(connection, [10])
            self.assertEqual(preview, {"tasks": [(10, 5)], "attempts": 2, "locks": [(5, 5, 10)], "old_locks": 1, "files": 0})
            with patch("app.retire_hub_v4.delete_hub_export") as delete_file:
                self.assertEqual(cleanup(connection, [10], apply=True, expected_attempts=2, expected_locks=[(5, 5, 10)]), preview)
            delete_file.assert_not_called()
            self.assertEqual(cleanup(connection, [10], apply=True, expected_attempts=2, expected_locks=[(5, 5, 10)])["tasks"], [])
            self.assertEqual(connection.execute(text("SELECT id, task_id, matrix_item_id, fencing FROM hub_runtime_locks ORDER BY id")).all(),
                             [(5, None, None, 4), (6, 12, 21, 8)])

            command.upgrade(config, "head")
            inspector = inspect(connection)
            self.assertFalse(inspector.has_table("hub_environments"))
            self.assertFalse(inspector.has_table("hub_environment_access"))
            self.assertFalse(inspector.has_table("hub_environment_locks"))
            self.assertFalse({"draft_ids", "export_blob", "export_url", "shop_id", "environment_id"}
                             & {column["name"] for column in inspector.get_columns("hub_upload_tasks")})
            self.assertFalse(any(column["name"].startswith("hubstudio_") for column in inspector.get_columns("companies")))
            self.assertFalse({"hub_agent_id", "hubstudio_container_code"} & {column["name"] for column in inspector.get_columns("shops")})
            self.assertEqual(connection.execute(text("SELECT id, source_kind, matrix_item_id FROM hub_upload_tasks")).all(), [(12, "supply", 21)])
            self.assertEqual(connection.execute(text("SELECT id, task_id FROM hub_upload_attempts")).all(), [(32, 12)])

            command.downgrade(config, "20261127_91")
            self.assertTrue(inspect(connection).has_table("hub_environment_locks"))
            self.assertEqual(connection.execute(text("SELECT id, draft_ids FROM hub_upload_tasks")).one(), (12, "[]"))
            command.upgrade(config, "head")

    def test_cleanup_rejects_unexpected_references_or_file_failure(self):
        with self.engine.begin() as connection:
            command.upgrade(alembic_config(connection), "20261127_91")
            seed_old_and_matrix_tasks(connection)
            with self.assertRaisesRegex(CleanupError, "尝试数量"):
                cleanup(connection, [10], apply=True, expected_attempts=1)
            with self.assertRaisesRegex(CleanupError, "共享锁"):
                cleanup(connection, [10], apply=True, expected_locks=[])
            with self.assertRaisesRegex(CleanupError, "不是独立"):
                cleanup(connection, [12], apply=True)
            connection.execute(text("UPDATE hub_upload_tasks SET attempt_id=30 WHERE id=12"))
            with self.assertRaisesRegex(CleanupError, "仍被其他上品任务引用"):
                cleanup(connection, [10], apply=True)
            connection.execute(text("UPDATE hub_upload_tasks SET attempt_id=32 WHERE id=12"))

            connection.execute(text("""
                INSERT INTO matrix_items (id, company_id, run_id, environment_id, shop_type, agent_id,
                    status, stage, upload_task_id, submission, collection_status, result)
                VALUES (21, 5, 1, 1, 'local', 1, 'queued', 'queued', 10, 'not_started', 'not_requested', '{}')
            """))
            with self.assertRaisesRegex(CleanupError, "仍被矩阵执行项引用"):
                cleanup(connection, [10], apply=True)
            connection.execute(text("UPDATE matrix_items SET upload_task_id=12 WHERE id=21"))
            connection.execute(text("UPDATE hub_upload_tasks SET export_deleted_at=NULL WHERE id=10"))
            with self.assertRaisesRegex(CleanupError, "R2 文件数量"):
                cleanup(connection, [10], apply=True)
            with patch("app.retire_hub_v4.delete_hub_export", side_effect=StorageError("R2 不可用")):
                with self.assertRaises(StorageError):
                    cleanup(connection, [10], apply=True, expected_files=1)
            self.assertEqual(connection.scalar(text("SELECT task_id FROM hub_runtime_locks WHERE id=5")), 10)
            self.assertEqual(connection.scalar(text("SELECT COUNT(*) FROM hub_upload_tasks")), 2)

    def test_migration_blocks_unexpected_data_in_retired_matrix_column(self):
        with self.engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, "20261127_91")
            seed_old_and_matrix_tasks(connection)
            cleanup(connection, [10], apply=True)
            connection.execute(text("UPDATE hub_upload_tasks SET environment_id=2 WHERE id=12"))
            with self.assertRaisesRegex(RuntimeError, "environment_id"):
                command.upgrade(config, "head")
            self.assertTrue(inspect(connection).has_table("hub_environments"))
