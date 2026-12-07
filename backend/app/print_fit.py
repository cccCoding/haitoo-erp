"""两段式印花贴合在现有任务队列中的执行与存储约定。"""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re
from urllib.parse import quote

from botocore.exceptions import ClientError

from . import ai_image_storage, storage
from .ai_providers import ProviderError
from .config import get_settings

REFERENCE_LIBRARIES = (
    ("model_image_id", "models", "人模"),
    ("background_image_id", "backgrounds", "背景"),
    ("pose_image_id", "poses", "姿势"),
)
INTERMEDIATE_PREFIX = "print-fit-intermediate/"
FIT = "fit"
FINAL = "final"
EXPIRATION_DATE = re.compile(r'expiry-date="([^"]+)"')


def generation_stage(task):
    if task.task_type == "sku_image" and (task.parameters or {}).get("second_stage"):
        return FINAL if (task.storage_context or {}).get("intermediate") else FIT
    return None


def intermediate_path(company_id, task_id, run_id):
    return f"{INTERMEDIATE_PREFIX}company/{company_id}/tasks/{task_id}/{run_id}"


def is_intermediate_url(url):
    settings = get_settings()
    key = storage.r2_object_key(url, settings)
    if not key and settings.r2_ai_pending_public_base_url:
        key = ai_image_storage.key_from_url(url, settings.r2_ai_pending_public_base_url)
    return bool(key and key.startswith(INTERMEDIATE_PREFIX))


def intermediate_is_available(checkpoint, company_id, task_id):
    """确认为原对象时续跑。权限和网络异常交由提交重试处理。"""
    settings = get_settings()
    direct = checkpoint["storage_mode"] == "direct"
    if direct:
        client, bucket, _, base, _ = ai_image_storage.configuration(settings)
    else:
        endpoint, access, secret, bucket, base = storage._configuration(settings)
        client = storage._r2_client(endpoint, access, secret)
    if (bucket, base) != (checkpoint["bucket"], checkpoint["base"]):
        raise ProviderError("中间图存储配置与原任务不一致，请恢复对应环境配置")
    key = checkpoint["key"]
    if (not key.startswith(intermediate_path(company_id, task_id, checkpoint["run_id"]) + "/")
            or checkpoint["url"] != f"{base}/{quote(key, safe='/')}"):
        return False
    try:
        info = ai_image_storage.head(client, bucket, key)
    except ai_image_storage.InvalidCandidate as exc:
        if exc.state == "expired":
            return False
        raise
    except ClientError as exc:
        raise ProviderError("暂时无法核验 R2 中间图") from exc
    if expires := EXPIRATION_DATE.search(info.get("Expiration") or ""):
        if parsedate_to_datetime(expires[1]) <= datetime.now(timezone.utc):
            return False
    if direct:
        try:
            size, mime, _, etag = ai_image_storage.metadata(info, key)
        except ai_image_storage.InvalidCandidate:
            return False
    else:
        size, mime, etag = info.get("ContentLength"), info.get("ContentType"), info.get("ETag")
    return (size, mime, etag) == (checkpoint["size"], checkpoint["mime"], checkpoint["etag"])


def final_prompt(second_stage, ratio, quality):
    labels = {library: label for _, library, label in REFERENCE_LIBRARIES}
    guide = ["图 1 是已贴合印花的商品图，请保留商品版型、颜色和印花。"]
    guide.extend(f"图 {index} 是{labels[ref['library']]}参考图。"
                 for index, ref in enumerate(second_stage["references"], start=2))
    return f"{''.join(guide)}\n{second_stage['prompt']}\n输出商品效果图，比例 {ratio}，清晰度 {quality}。"
