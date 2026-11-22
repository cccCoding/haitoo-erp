"""将管理端的创作要求和白底图增量归档到本机。"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import fcntl
from getpass import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from time import monotonic
from urllib.parse import urljoin

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.image_download import ImageDownloadError, decode_image, download_image
from app.storage import IMAGE_SUFFIXES


PAGE_SIZE = 200
# 使用重叠窗口吸收分页期间的新写入及时间戳精度差异，同一时间戳的记录一起扫描。
OVERLAP_MS = 5 * 60 * 1000
RESOURCE_TYPES = {"prompts": "创作要求", "white-images": "白底图"}


class PullError(Exception):
    """带简短可展示说明的同步错误。"""


@dataclass
class Progress:
    saved: int = 0
    skipped: int = 0
    downloaded: int = 0
    failed: int = 0

    def summary(self) -> str:
        return (f"记录新增或更新 {self.saved} 条，跳过 {self.skipped} 条，"
                f"下载原图 {self.downloaded} 张，失败 {self.failed} 条")


def progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def read_json(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise PullError(f"本地文件格式异常（{path}）")
    return data


def atomic_write(path: Path, content: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def write_json(path: Path, data: dict) -> None:
    atomic_write(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def api_json(client: httpx.Client, method: str, path: str, **kwargs):
    try:
        response = client.request(method, path, **kwargs)
    except httpx.RequestError as exc:
        raise PullError(f"API 请求失败（{path}，{type(exc).__name__}）") from exc
    if response.status_code in (401, 403):
        raise PullError(f"API 拒绝访问（{path}，HTTP {response.status_code}），请检查超级管理员账号或令牌")
    if not response.is_success:
        raise PullError(f"API 返回 HTTP {response.status_code}（{path}）")
    try:
        return response.json()
    except ValueError as exc:
        raise PullError(f"API 未返回有效 JSON（{path}）") from exc


def authenticate(client: httpx.Client, email: str | None) -> None:
    token = os.environ.get("HAITOO_CREATIVE_SYNC_TOKEN", "").strip()
    if not token:
        email = email or input("超级管理员邮箱：").strip()
        payload = api_json(client, "POST", "auth/login", json={"email": email, "password": getpass("密码：")})
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise PullError("登录响应缺少访问令牌")
    client.headers["Authorization"] = f"Bearer {token}"


def record_timestamp(row: dict, company_id: int) -> int:
    if (not isinstance(row, dict) or row.get("company_id") != company_id
            or type(row.get("id")) is not int or row["id"] <= 0
            or type(row.get("updated_at")) is not int):
        raise PullError(f"公司 {company_id} 的创作素材记录格式异常")
    return row["updated_at"]


def save_record(
    row: dict, directory: Path, resource_type: str, api_url: str, counts: Progress,
) -> None:
    path = directory / f"{row['id']}.json"
    old = read_json(path)
    if resource_type == "white-images":
        url = row.get("image_url")
        if not isinstance(url, str) or not url:
            raise ImageDownloadError("白底图缺少图片链接")
        url_digest = sha256(url.encode("utf-8")).hexdigest()
        filenames = {f"{row['id']}-{url_digest}{suffix}" for suffix in IMAGE_SUFFIXES.values()}
        filename = old.get("local_file")
        size = old.get("local_size")
        if (isinstance(filename, str) and filename in filenames and type(size) is int and size > 0
                and (directory / filename).is_file() and (directory / filename).stat().st_size == size):
            local_file, local_size = filename, size
        else:
            content = asyncio.run(download_image(urljoin(f"{api_url}/", url)))
            suffix = IMAGE_SUFFIXES[decode_image(content)]
            local_file, local_size = f"{row['id']}-{url_digest}{suffix}", len(content)
            atomic_write(directory / local_file, content)
            counts.downloaded += 1
        row = row | {"local_file": local_file, "local_size": local_size}
    if row == old:
        counts.skipped += 1
    else:
        write_json(path, row)
        counts.saved += 1


def pull_type(
    client: httpx.Client, directory: Path, company_id: int, resource_type: str,
    full_scan: bool, counts: Progress,
) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    checkpoint_path = directory / ".checkpoint.json"
    checkpoint = read_json(checkpoint_path).get("updated_at")
    if checkpoint is not None and type(checkpoint) is not int:
        raise PullError(f"同步进度文件格式异常（{checkpoint_path}）")
    if full_scan and checkpoint is not None:
        checkpoint_path.unlink()
        checkpoint = None
    cutoff = None if checkpoint is None else checkpoint - OVERLAP_MS
    label = f"公司 {company_id} · {RESOURCE_TYPES[resource_type]}"
    progress(f"{label} · 开始{'全量扫描' if cutoff is None else '增量拉取'}")

    page = 1
    scanned = 0
    failed_before = counts.failed
    total = latest = previous = None
    seen = set()
    while True:
        payload = api_json(client, "GET", "admin/data/creative-resources", params={
            "company_id": company_id, "resource_type": resource_type,
            "page": page, "page_size": PAGE_SIZE,
        })
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list) or type(payload.get("total")) is not int or payload["total"] < 0:
            raise PullError(f"{label}的分页响应格式异常")
        if total is None:
            total = payload["total"]
        if total != payload["total"] or len(items) != min(PAGE_SIZE, max(0, total - scanned)):
            raise PullError(f"{label}在扫描期间发生变化，请重新执行")

        reached_cutoff = False
        for row in items:
            updated_at = record_timestamp(row, company_id)
            if (previous is not None and updated_at > previous) or row["id"] in seen:
                raise PullError(f"{label}在扫描期间发生变化，请重新执行")
            previous = updated_at
            seen.add(row["id"])
            if latest is None:
                latest = updated_at
            if cutoff is not None and updated_at < cutoff:
                reached_cutoff = True
                break
            scanned += 1
            try:
                save_record(row, directory, resource_type, str(client.base_url).rstrip("/"), counts)
            except ImageDownloadError as exc:
                counts.failed += 1
                progress(f"{label} · 记录 #{row['id']} 下载失败（{exc}）")
            if scanned % 20 == 0 and scanned % PAGE_SIZE != 0:
                progress(f"{label} · 已处理 {scanned}/{total} 条线上记录 · 本次累计 {counts.summary()}")
        progress(f"{label} · 第 {page} 页 · 已处理 {scanned}/{total} 条线上记录 · 本次累计 {counts.summary()}")
        if reached_cutoff or scanned >= total:
            break
        page += 1

    if counts.failed == failed_before and latest is not None and latest != checkpoint:
        write_json(checkpoint_path, {"updated_at": latest})


def pull(client: httpx.Client, output: Path, company_ids: list[int], full_scan: bool) -> int:
    started = monotonic()
    counts = Progress()
    try:
        output.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (output / ".sync.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise PullError("已有另一个进程正在使用该输出目录") from exc
            source_path = output / ".source.json"
            source = {"api_url": str(client.base_url).rstrip("/")}
            existing_source = read_json(source_path)
            if existing_source and existing_source != source:
                raise PullError("输出目录已绑定另一个 API 地址，请使用其他目录")
            if not existing_source:
                write_json(source_path, source)
            if not company_ids:
                progress("读取公司列表")
                companies = api_json(client, "GET", "admin/companies")
                if not isinstance(companies, list) or any(
                    not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0
                    for item in companies
                ):
                    raise PullError("公司列表响应格式异常")
                company_ids = [item["id"] for item in companies]
            for company_id in sorted(set(company_ids)):
                for resource_type in RESOURCE_TYPES:
                    pull_type(client, output / str(company_id) / resource_type, company_id, resource_type,
                              full_scan, counts)
    except (PullError, OSError, ValueError) as exc:
        progress(f"拉取中止（{exc}）")
        return 1
    finally:
        progress(f"本次汇总 · {counts.summary()} · 耗时 {monotonic() - started:.1f} 秒")
    return int(counts.failed > 0)


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True, help="ERP 后端 API 地址")
    parser.add_argument("--email", help="超级管理员邮箱，默认交互输入")
    parser.add_argument("--company-id", type=int, action="append", default=[], help="公司 ID，可重复指定，默认全部公司")
    parser.add_argument("--output", type=Path, default=Path("output/creative-resources"), help="本地归档目录")
    parser.add_argument("--full-scan", action="store_true", help="重新检查全部记录，继续复用已保存的原图")
    args = parser.parse_args(argv)
    try:
        api_url = httpx.URL(args.api_url)
    except httpx.InvalidURL:
        parser.error("--api-url 格式错误")
    loopback = api_url.host in {"localhost", "127.0.0.1", "::1"}
    if (not api_url.host or api_url.userinfo or api_url.query or api_url.fragment
            or not (api_url.scheme == "https" or (loopback and api_url.scheme == "http"))):
        parser.error("--api-url 必须使用 HTTPS，本机环回地址允许 HTTP")
    if any(company_id <= 0 for company_id in args.company_id):
        parser.error("--company-id 必须为正整数")
    output = args.output.resolve()
    progress(f"开始拉取 {api_url} 的创作素材，输出目录 {output}")
    try:
        with httpx.Client(base_url=api_url, timeout=30.0) as client:
            authenticate(client, args.email)
            return pull(client, output, args.company_id, args.full_scan)
    except (PullError, EOFError) as exc:
        progress(f"拉取中止（{exc or '无法读取登录凭据'}）")
        return 1
    except KeyboardInterrupt:
        progress("拉取已中断，重新执行可接续")
        return 130


if __name__ == "__main__":
    raise SystemExit(run())
