"""采集图片由浏览器解码、计算摘要、直传。API 只签发授权和核对 R2 对象。"""
import base64
import json
import time
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from .config import get_settings
from .credentials import encrypt_secret
from .image_files import _ticket, add_address, by_content
from .models import ImageFile
from .storage import IMAGE_SUFFIXES, _configuration, _r2_client


def _storage():
    endpoint, access, secret, bucket, base = _configuration(get_settings())
    return _r2_client(endpoint, access, secret), bucket, base


def _checksum(sha):
    return base64.b64encode(bytes.fromhex(sha)).decode("ascii")


def presign_picture(db, user, body):
    # 包括去重命中在内的授权都绑定公司、操作者、采集商品版本和图片。
    grant = dict(user=user.id, company=user.company_id, purpose="tk-image", category=body.category,
                 exp=int(time.time()) + 900, sha256=body.sha256, size=body.size, mime=body.mime)
    existing = by_content(db, user.company_id, body.sha256)
    if existing:
        grant["file"] = existing.id
        return {"file_token": encrypt_secret(json.dumps(grant))}
    key = f"image-upload-tmp/company/{user.company_id}/{uuid4().hex}{IMAGE_SUFFIXES[body.mime]}"
    checksum = _checksum(body.sha256)
    try:
        client, bucket, _ = _storage()
        url = client.generate_presigned_url("put_object", ExpiresIn=900, Params={
            "Bucket": bucket, "Key": key, "ContentType": body.mime, "ContentLength": body.size,
            "ChecksumSHA256": checksum})
    except Exception as exc:
        raise HTTPException(503, "无法创建 R2 上传地址，请检查存储配置") from exc
    grant.update(key=key, bucket=bucket)
    return {"upload_url": url, "upload_token": encrypt_secret(json.dumps(grant)),
            "checksum": checksum}


def _grant(user, token, category):
    value = _ticket(user, token, "tk-image")
    if value.get("category") != category:
        raise HTTPException(400, "图片与授权不匹配")
    return value


def verify_upload(user, token, category):
    grant = _grant(user, token, category)
    key = grant.get("key", "")
    if not key.startswith(f"image-upload-tmp/company/{user.company_id}/"):
        raise HTTPException(400, "临时图片授权无效")
    sha, size, mime = grant["sha256"], grant["size"], grant["mime"]
    # 浏览器只有临时对象的 PUT 权限。以临时对象的随机名隔离目标，不能覆盖已有正式图片。
    dest = f"images/company/{user.company_id}/tk/{key.rsplit('/', 1)[1]}"
    try:
        client, bucket, base = _storage()
        if bucket != grant["bucket"]:
            raise HTTPException(409, "存储配置已变更，请重试")
        src = client.head_object(Bucket=bucket, Key=key)
        if (not src.get("ETag") or src.get("ContentLength") != size or src.get("ContentType") != mime
                or (src.get("ChecksumSHA256") and src["ChecksumSHA256"] != _checksum(sha))):
            raise HTTPException(400, "上传的图片与授权不一致")
        # 只在桶内复制，锁定刚核对过的对象版本。API 不接收文件正文。
        client.copy_object(Bucket=bucket, Key=dest, CopySource={"Bucket": bucket, "Key": key},
            CopySourceIfMatch=src["ETag"], MetadataDirective="REPLACE", Metadata={"sha256": sha},
            ContentType=mime, CacheControl="public, max-age=31536000, immutable", ContentDisposition="inline")
        saved = client.head_object(Bucket=bucket, Key=dest)
        if (saved.get("ContentLength") != size or saved.get("ContentType") != mime
                or saved.get("Metadata", {}).get("sha256") != sha):
            raise HTTPException(503, "R2 未确认图片保存，请重试")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "无法确认 R2 图片，请检查上传结果后重试") from exc
    return ImageFile(company_id=user.company_id, object_key=dest, url=f"{base}/{dest}",
                     validation_method="browser_decode", sha256=sha, mime_type=mime, size_bytes=size)


def register_verified(db, user, verified, body):
    if body.file_token:
        grant = _grant(user, body.file_token, body.category)
        image = by_content(db, user.company_id, grant["sha256"], current=True)
        if not image or image.id != grant.get("file"):
            raise HTTPException(409, "复用图片已变更，请重试")
        return image
    image = by_content(db, user.company_id, verified.sha256, current=True)
    if not image:
        try:
            with db.begin_nested():
                db.add(verified)
                db.flush()
            image = verified
        except IntegrityError:
            image = by_content(db, user.company_id, verified.sha256, current=True)
            if not image:
                raise
    add_address(db, user.company_id, image.url, image)
    return image
