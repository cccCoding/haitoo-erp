from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from app import storage


class HubExportStorageTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        settings = SimpleNamespace(r2_endpoint="https://r2.invalid", r2_account_id=None, r2_access_key_id="access", r2_secret_access_key="secret", r2_hub_export_bucket="private")
        for target, value in (("get_settings", settings), ("_r2_client", self.client)):
            mock = patch.object(storage, target, return_value=value)
            mock.start(); self.addCleanup(mock.stop)

    def test_removes_only_the_verified_legacy_object(self):
        storage.delete_hub_export("https://r2.invalid/private/hub-exports/company/1/a.xlsx", 1)
        self.client.delete_object.assert_called_once_with(Bucket="private", Key="hub-exports/company/1/a.xlsx")

    def test_rejects_foreign_company_arbitrary_paths_and_shared_bucket_prefixes(self):
        for url in (
            "https://evil.invalid/file.xlsx",
            "https://r2.invalid/private/hub-exports/company/2/a.xlsx",
            "https://r2.invalid/private/hub-exports/company/1/%2e%2e/a.xlsx",
            "https://r2.invalid/private/supply-exports/company/1/a.xlsx",
        ):
            with self.subTest(url=url), self.assertRaises(storage.StorageError):
                storage.delete_hub_export(url, 1)
        self.client.delete_object.assert_not_called()

    def test_private_bucket_required(self):
        storage.get_settings().r2_hub_export_bucket = None
        with self.assertRaisesRegex(storage.StorageError, "R2_HUB_EXPORT_BUCKET"):
            storage.delete_hub_export("https://r2.invalid/private/hub-exports/company/1/a.xlsx", 1)
        self.client.delete_object.assert_not_called()
