"""有界的 Grsai 图片校验、WebP 编码和 R2 正文传输。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from hashlib import sha256
from io import BytesIO
from urllib.parse import quote

import httpx
from botocore.exceptions import ClientError
from PIL import Image, ImageOps

from . import ai_image_storage as pending_storage
from . import storage as formal_storage
from .config import get_settings
from .image_download import MAX_IMAGE_BYTES, ImageDownloadError, _download_once, decode_image, read_image_body
from .print_fit import FIT

CHUNK_BYTES = 64 * 1024
MAX_PIXELS = 16_000_000
CACHE_CONTROL = "public, max-age=31536000, immutable"
INTERMEDIATE_CACHE_CONTROL = "public, max-age=300"


class ProcessingError(Exception):
    def __init__(self, message: str, *, source_unavailable: bool = False):
        super().__init__(message)
        self.source_unavailable = source_unavailable


class BandwidthLimit:
    """向同一事件循环中的所有传输按字节分配时间。"""
    def __init__(self, mbps: int):
        self.mbps = mbps
        self.next_slot = 0.0
        self.total_bytes = 0

    async def take(self, size: int):
        now = asyncio.get_running_loop().time()
        self.next_slot = max(now, self.next_slot) + size * 8 / (self.mbps * 1_000_000)
        await asyncio.sleep(self.next_slot - now)
        self.total_bytes += size


def validate_source(content: bytes, max_bytes: int) -> str:
    try:
        with Image.open(BytesIO(content)) as picture:
            if picture.width * picture.height > MAX_PIXELS:
                raise ProcessingError("原图像素数超过处理限制", source_unavailable=True)
            if getattr(picture, "n_frames", 1) != 1:
                raise ProcessingError("原图不是单帧图片", source_unavailable=True)
        return decode_image(content, max_bytes=max_bytes)
    except (ImageDownloadError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ProcessingError("原图损坏或格式不受支持", source_unavailable=True) from exc


def encode_webp(content: bytes, max_bytes: int) -> bytes:
    target = BytesIO()
    with Image.open(BytesIO(content)) as source:
        icc = source.info.get("icc_profile")
        with ImageOps.exif_transpose(source) as oriented:
            mode = "RGBA" if "A" in oriented.getbands() or "transparency" in oriented.info else "RGB"
            with oriented.convert(mode) as picture:
                size = picture.size
                picture.save(target, format="WEBP", quality=90, method=4, icc_profile=icc or b"")
    if not 0 < target.tell() <= max_bytes:
        raise ValueError("WebP 输出超过大小限制")
    with Image.open(target) as result:
        result.load()
        if result.format != "WEBP" or result.size != size:
            raise ValueError("WebP 输出校验失败")
    return target.getvalue()


class ConversionStorage:
    def __init__(self, context: dict, company_id: int, http: httpx.AsyncClient,
                 download: BandwidthLimit, upload: BandwidthLimit):
        self.context, self.company_id, self.http = context, company_id, http
        self.download, self.upload = download, upload
        self.direct = context.get("mode") == "direct"
        self.max_bytes = pending_storage.MAX_BYTES if self.direct else MAX_IMAGE_BYTES
        self.settings = get_settings()
        if self.direct:
            self.client, self.bucket, _, self.base, _ = pending_storage.configuration(self.settings)
            if (self.bucket, self.base) != (context.get("bucket"), context.get("public_base_url")):
                raise ProcessingError("候选桶配置与作图任务不一致，请恢复对应环境配置")
        else:
            endpoint, access, secret, self.bucket, self.base = formal_storage._configuration(self.settings)
            self.client = formal_storage._r2_client(endpoint, access, secret)

    def url(self, key: str) -> str:
        return f"{self.base}/{quote(key, safe='/')}"

    async def head(self, key: str) -> dict | None:
        try:
            return await asyncio.to_thread(pending_storage._request, "HeadObject", "conversion_head",
                lambda: self.client.head_object(Bucket=self.bucket, Key=key),
                source_bucket=self.bucket, source_key=key, missing_ok=True)
        except ClientError as exc:
            if pending_storage.missing(exc):
                return None
            raise

    async def source_metadata(self, raw_url: str) -> dict | None:
        key = pending_storage.key_from_url(raw_url, self.base)
        if not self.direct:
            if pending_storage.is_pending_url(raw_url):
                raise ProcessingError("非直存任务返回了候选桶地址", source_unavailable=True)
            # 同公司正式文件可走 R2 API，其他地址仍通过公网安全下载器。
            if not key:
                return None
            if f"/company/{self.company_id}/" not in f"/{key}":
                raise ProcessingError("原图不属于当前公司的图片目录", source_unavailable=True)
            info = await self.head(key)
            if info is None:
                raise ProcessingError("原图已不存在", source_unavailable=True)
            if not 0 < info.get("ContentLength", 0) <= self.max_bytes or not info.get("ETag"):
                raise ProcessingError("原图大小或对象版本无效", source_unavailable=True)
            return {"key": key, "etag": info["ETag"], "size": info["ContentLength"]}
        if not key or len(raw_url) > 500 or not key.startswith(self.context["path"] + "/"):
            raise ProcessingError("原图不属于当前任务的候选路径", source_unavailable=True)
        info = await self.head(key)
        if info is None:
            raise ProcessingError("原图已过期或不存在", source_unavailable=True)
        try:
            size, mime, uploaded, etag = pending_storage.metadata(info, key)
        except pending_storage.InvalidCandidate as exc:
            raise ProcessingError(str(exc), source_unavailable=True) from exc
        if uploaded + timedelta(days=30) <= datetime.utcnow():
            raise ProcessingError("原图已过期", source_unavailable=True)
        return {"key": key, "etag": etag, "size": size, "mime": mime, "uploaded_at": uploaded.isoformat()}

    async def read(self, raw_url: str, source: dict | None) -> bytes:
        if source is None:
            try:
                return await _download_once(raw_url, pace=self.download.take)
            except ImageDownloadError as exc:
                raise ProcessingError(str(exc), source_unavailable=not exc.retryable) from exc
        params = {"Bucket": self.bucket, "Key": source["key"], "IfMatch": source["etag"]}
        signed_url = self.client.generate_presigned_url("get_object", Params=params, ExpiresIn=600)
        async with asyncio.timeout(30) as deadline:
            async with self.http.stream("GET", signed_url, headers={"If-Match": source["etag"], "Accept-Encoding": "identity"}) as response:
                if response.status_code in {404, 412}:
                    raise ProcessingError("原图已过期或对象版本已变化", source_unavailable=True)
                if response.status_code != 200:
                    raise ProcessingError(f"读取 R2 原图失败（HTTP {response.status_code}）")
                content = await read_image_body(response, self.max_bytes, deadline, self.download.take)
        if len(content) != source["size"]:
            raise ProcessingError("原图实际大小与对象记录不一致")
        return content

    def target(self, content: bytes, mime: str, kind: str, task_id: int, position: int, original_size: int) -> dict:
        digest = sha256(content).hexdigest()
        suffix = formal_storage.IMAGE_SUFFIXES[mime]
        if self.context.get("generation_stage") == FIT:
            key = f"{self.context['path']}/{digest}{suffix}"
        elif self.direct:
            key = f"review-webp/company/{self.company_id}/tasks/{task_id}/{self.context['run_id']}/{position}-{digest}{suffix}"
        else:
            key = f"images/company/{self.company_id}/{digest}{suffix}"
        return {"key": key, "sha256": digest, "size": len(content), "mime": mime, "kind": kind,
                "original_size": original_size}

    async def recover(self, output: dict) -> dict | None:
        info = await self.head(output["key"])
        if info is None:
            return None
        if (info.get("ContentType") != output["mime"] or info.get("ContentLength") != output["size"]
                or info.get("Metadata", {}).get("sha256") != output["sha256"]):
            raise ProcessingError("R2 目标图片与检查点不一致")
        if self.context.get("generation_stage") == FIT and not self.direct:
            if not info.get("ETag"):
                raise ProcessingError("R2 中间图缺少对象版本")
            return {**output, "url": self.url(output["key"]), "etag": info["ETag"]}
        if not self.direct:
            return {**output, "url": self.url(output["key"])}
        _, _, uploaded, etag = pending_storage.metadata(info, output["key"])
        if uploaded + timedelta(days=30) <= datetime.utcnow():
            raise ProcessingError("候选图片已过期", source_unavailable=True)
        return {**output, "url": self.url(output["key"]), "etag": etag, "uploaded_at": uploaded.isoformat()}

    async def store(self, content: bytes, output: dict) -> dict:
        if ready := await self.recover(output):
            return ready
        async def chunks():
            for start in range(0, len(content), CHUNK_BYTES):
                chunk = content[start:start + CHUNK_BYTES]
                await self.upload.take(len(chunk))
                yield chunk

        cache_control = INTERMEDIATE_CACHE_CONTROL if self.context.get("generation_stage") == FIT else CACHE_CONTROL
        params = {"Bucket": self.bucket, "Key": output["key"], "ContentType": output["mime"],
            "ContentLength": len(content), "CacheControl": cache_control,
            "ContentDisposition": "inline", "Metadata": {"sha256": output["sha256"]}, "IfNoneMatch": "*"}
        headers = {"Content-Type": output["mime"], "Content-Length": str(len(content)),
            "Cache-Control": cache_control, "Content-Disposition": "inline",
            "x-amz-meta-sha256": output["sha256"], "If-None-Match": "*"}
        signed_url = self.client.generate_presigned_url("put_object", Params=params, ExpiresIn=600)
        try:
            async with self.http.stream("PUT", signed_url, headers=headers, content=chunks()) as response:
                code = response.status_code
        except httpx.HTTPError:
            # 请求结果可能未知，先通过检查点确认 R2 是否已提交。
            if ready := await self.recover(output):
                return ready
            raise
        if code not in {200, 201, 204, 409, 412}:
            raise ProcessingError(f"保存 R2 图片失败（HTTP {code}）")
        if ready := await self.recover(output):
            return ready
        raise ProcessingError("R2 图片保存后核验失败")
