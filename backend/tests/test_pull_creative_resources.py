from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

from scripts import pull_creative_resources as sync


class PullCreativeResourcesTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "archive"
        self.records = {"prompts": [], "white-images": []}
        self.pages = []
        self.client = httpx.Client(
            base_url="https://api.example.test", transport=httpx.MockTransport(self.respond),
        )
        self.addCleanup(self.client.close)
        self.logs = StringIO()
        stream = BytesIO()
        Image.new("RGB", (1, 1)).save(stream, format="PNG")
        self.image = stream.getvalue()

    def respond(self, request):
        if request.url.path == "/admin/companies":
            return httpx.Response(200, json=[{"id": 1}])
        self.assertEqual(request.url.path, "/admin/data/creative-resources")
        params = request.url.params
        self.assertEqual(params["company_id"], "1")
        kind, page, size = params["resource_type"], int(params["page"]), int(params["page_size"])
        self.pages.append((kind, page))
        rows = sorted(self.records[kind], key=lambda row: (row["updated_at"], row["id"]), reverse=True)
        return httpx.Response(200, json={"total": len(rows), "items": rows[(page - 1) * size:page * size]})

    def item(self, item_id, updated_at, **fields):
        return {"id": item_id, "company_id": 1, "updated_at": updated_at, **fields}

    def pull(self, *, full_scan=False):
        with patch.object(sync, "PAGE_SIZE", 2), patch.object(sync.sys, "stderr", self.logs):
            return sync.pull(self.client, self.output, [], full_scan)

    def read(self, kind, item_id):
        return json.loads((self.output / "1" / kind / f"{item_id}.json").read_text(encoding="utf-8"))

    def test_incremental_scan_saves_new_and_updated_rows_and_reuses_the_original(self):
        stamp = 1_000_000
        self.records["prompts"] = [
            self.item(1, 1, content="保留旧数据"),
            self.item(2, stamp - sync.OVERLAP_MS, content="时间窗口边界"),
            self.item(3, stamp, content="更新前"),
            self.item(5, 2, content="更早的要求"),
            self.item(6, 3, content="更早的要求"),
        ]
        self.records["white-images"] = [self.item(1, stamp, image_url="https://img.example.test/a.png")]
        download = AsyncMock(return_value=self.image)
        with patch.object(sync, "download_image", download):
            self.assertEqual(self.pull(), 0)
            self.assertIn(("prompts", 3), self.pages)
            self.assertEqual(self.read("prompts", 1)["content"], "保留旧数据")
            file = self.output / "1" / "white-images" / self.read("white-images", 1)["local_file"]
            self.assertEqual(file.read_bytes(), self.image)

            self.pages.clear()
            self.records["prompts"][1]["content"] = "边界同一时间戳仍更新"
            self.records["prompts"][2].update(content="更新后", updated_at=stamp + 1)
            self.records["prompts"].append(self.item(4, stamp + 1, content="新要求"))
            self.records["white-images"][0].update(name="只改图片名称", updated_at=stamp + 1)
            self.assertEqual(self.pull(), 0)
            self.assertEqual(self.read("prompts", 2)["content"], "边界同一时间戳仍更新")
            self.assertEqual(self.read("prompts", 3)["content"], "更新后")
            self.assertEqual(self.read("prompts", 4)["content"], "新要求")
            self.assertNotIn(("prompts", 3), self.pages)
            self.assertEqual(self.read("white-images", 1)["name"], "只改图片名称")
            download.assert_awaited_once_with("https://img.example.test/a.png")
            self.assertEqual(self.pull(), 0)
            self.assertIn("记录新增或更新 0 条", self.logs.getvalue())

    def test_failed_full_scan_retries_old_missing_files_on_the_next_run(self):
        good = "https://img.example.test/good.png"
        missing = "https://img.example.test/missing.png"
        self.records["white-images"] = [
            self.item(1, 1, image_url=missing), self.item(2, 1_000_000, image_url=good),
        ]
        directory = self.output / "1" / "white-images"
        with patch.object(sync, "download_image", AsyncMock(return_value=self.image)):
            self.assertEqual(self.pull(), 0)
        (directory / self.read("white-images", 1)["local_file"]).unlink()
        with patch.object(sync, "download_image", AsyncMock(side_effect=sync.ImageDownloadError("HTTP 404"))) as download:
            self.assertEqual(self.pull(full_scan=True), 1)
            download.assert_awaited_once_with(missing)
        with patch.object(sync, "download_image", AsyncMock(return_value=self.image)) as download:
            self.assertEqual(self.pull(), 0)
            download.assert_awaited_once_with(missing)
            self.assertEqual((directory / self.read("white-images", 1)["local_file"]).read_bytes(), self.image)
        self.assertIn("失败 1 条", self.logs.getvalue())

    def test_different_api_cannot_reuse_the_same_output_directory(self):
        self.assertEqual(self.pull(), 0)
        self.client.base_url = "https://other.example.test"
        self.assertEqual(self.pull(), 1)
        self.assertIn("输出目录已绑定另一个 API 地址", self.logs.getvalue())
