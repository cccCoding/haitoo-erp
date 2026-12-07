"""Grsai 审核前逐图处理队列。已开始的编码即使中断也只恢复对象或回退原图。"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import time
from uuid import uuid4

import httpx
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError

from .ai_image_conversion import BandwidthLimit, ConversionStorage, ProcessingError, encode_webp, validate_source
from .ai_image_storage import key_from_url
from .ai_images import digest
from .ai_providers import ProviderError
from .database import SessionLocal, engine
from .image_download import ImageDownloadError, UnsafeImageAddress, _validate_url
from .image_files import add_address, by_content
from .models import AIImageCandidate, AIImageConversion, ImageFile, PodTask, TaskQueueSetting, TaskStatus
from .print_fit import FIT, is_intermediate_url

logger = logging.getLogger(__name__)
LEASE_SECONDS = 90
LOCK_NAME = "haitoro_ai_image_conversion"
LEGACY_TRANSFER_ERROR = "原图读取或保存失败，请重试图片处理"
PUBLIC_FAILURE = "作图原图暂不可用"


class LostLease(Exception):
    pass


def enqueue(db, task: PodTask, urls: list[str]):
    from .main import map_task_results

    def valid_url(url):
        return isinstance(url, str) and bool(url) and len(url) <= 4096

    context = dict(task.storage_context or {})
    intermediate = context.get("generation_stage") == FIT
    if intermediate:
        urls = list(dict.fromkeys(url for url in urls if valid_url(url)))
        if not urls:
            raise ProviderError("第一段未返回可用的图片地址")
    else:
        if not all(valid_url(url) for url in urls):
            raise ProviderError("模型返回的图片地址格式不受支持")
        if context.get("intermediate"):
            urls = [url for url in urls if not is_intermediate_url(url)]
            if not urls:
                raise ProviderError("第二段未返回可用的效果图")
        map_task_results(task, urls)
    context.setdefault("run_id", uuid4().hex)
    task.storage_context = context
    task.provider_result_urls = urls
    task.status, task.failure_reason = TaskStatus.PROCESSING_IMAGES, None
    task.result_urls, task.result_map, task.completed_at = [], [], None
    if intermediate:
        db.add(AIImageConversion(task_id=task.id, run_id=context["run_id"], position=0))
        return
    seen = set()
    for position, url in enumerate(urls):
        if url not in seen:
            db.add(AIImageConversion(task_id=task.id, run_id=context["run_id"], position=position))
            seen.add(url)


def failed_conversion_tasks(db, tasks: list[PodTask]) -> set[int]:
    runs = {task.id: task.storage_context["run_id"] for task in tasks
            if task.status == TaskStatus.FAILED and (task.storage_context or {}).get("run_id")}
    if not runs:
        return set()
    return {task_id for task_id, run_id in db.execute(select(AIImageConversion.task_id, AIImageConversion.run_id)
        .where(AIImageConversion.task_id.in_(runs), AIImageConversion.state == "failed")) if run_id == runs[task_id]}


def direct_original(context, raw_url, source):
    """沿用已核实的候选对象与 ETag，后续采用仍由准备队列按版本复制。"""
    key = key_from_url(raw_url, context["public_base_url"])
    if (not source or not key or key != source["key"] or not key.startswith(context["path"] + "/")
            or datetime.fromisoformat(source["uploaded_at"]) + timedelta(days=30) <= datetime.utcnow()):
        raise ProcessingError("原候选已过期或缺少可用的对象记录", source_unavailable=True)
    return {**source, "url": raw_url, "kind": "original", "original_size": source["size"]}


def external_original(raw_url, size):
    # 只展示可通过既有公网 URL 校验的返回地址；采用时仍使用原有的导入校验。
    try:
        if len(raw_url) > 500:
            raise UnsafeImageAddress("原图地址过长")
        _validate_url(raw_url)
    except UnsafeImageAddress as exc:
        raise ProcessingError(str(exc), source_unavailable=True) from exc
    return {"url": raw_url, "kind": "original", "external": True, "size": size, "original_size": size}


def failure_detail(stage, exc):
    detail = str(exc) if isinstance(exc, ProcessingError) else type(exc).__name__
    cause = exc.__cause__
    if isinstance(exc, ProcessingError) and cause is not None and cause.__cause__ is not None:
        detail = f"{detail}（{type(cause.__cause__).__name__}）"
    return f"{stage}：{detail}"[:500]


def processing_failure(stage, exc):
    return ProcessingError(failure_detail(stage, exc),
        source_unavailable=isinstance(exc, ProcessingError) and exc.source_unavailable)


@dataclass(frozen=True)
class Work:
    task_id: int
    position: int
    company_id: int
    context: dict
    raw_url: str
    source: dict | None
    output: dict | None
    original_only: bool
    created_at: datetime
    intermediate_urls: tuple[str, ...] = ()


def claim_one(session_factory=SessionLocal):
    with session_factory() as db:
        at = datetime.utcnow()
        image = db.scalar(select(AIImageConversion).where(or_(AIImageConversion.state == "queued",
            (AIImageConversion.state == "processing") & (AIImageConversion.lease_expires_at <= at)))
            .order_by(AIImageConversion.created_at, AIImageConversion.id).limit(1).with_for_update(skip_locked=True))
        if image is None:
            return None
        task = db.get(PodTask, image.task_id)
        if (not task or task.status != TaskStatus.PROCESSING_IMAGES
                or (task.storage_context or {}).get("run_id") != image.run_id):
            image.state, image.error, image.finished_at = "failed", "图片执行批次已结束", at
            db.commit()
            return None
        work = Work(task.id, image.position, task.company_id, task.storage_context, task.provider_result_urls[image.position],
                    image.source, image.output, image.original_only, image.created_at,
                    tuple(task.provider_result_urls) if task.storage_context.get("generation_stage") == FIT else ())
        image.state, image.lease_token = "processing", uuid4().hex
        image.lease_expires_at = at + timedelta(seconds=LEASE_SECONDS)
        identity = (image.id, image.lease_token)
        db.commit()
        return identity, work


def locked(db, identity):
    image_id, token = identity
    image = db.scalar(select(AIImageConversion).where(AIImageConversion.id == image_id).with_for_update())
    if (not image or image.state != "processing" or image.lease_token != token
            or image.lease_expires_at <= datetime.utcnow()):
        raise LostLease()
    return image


def checkpoint(identity, values, session_factory=SessionLocal):
    with session_factory() as db:
        image = locked(db, identity)
        for name, value in values.items():
            setattr(image, name, value)
        db.commit()


def registered_output(company_id, output, session_factory=SessionLocal):
    with session_factory() as db:
        existing = by_content(db, company_id, output["sha256"])
        return {**output, "url": existing.url, "key": existing.object_key} if existing else None


def register_output(db, company_id, output):
    image_file = by_content(db, company_id, output["sha256"])
    if image_file is None:
        try:
            with db.begin_nested():
                image_file = ImageFile(company_id=company_id, sha256=output["sha256"], object_key=output["key"],
                    url=output["url"], mime_type=output["mime"], size_bytes=output["size"])
                db.add(image_file)
                db.flush()
        except IntegrityError:
            image_file = by_content(db, company_id, output["sha256"], current=True)
            if image_file is None:
                raise
    add_address(db, company_id, image_file.url, image_file)
    return image_file.url


def publish_results(db, task, images):
    from .main import map_task_results

    urls_by_original = {task.provider_result_urls[image.position]: image.output["url"] for image in images}
    urls = [urls_by_original[url] for url in task.provider_result_urls]
    if task.storage_context.get("mode") == "direct":
        bucket = task.storage_context["bucket"]
        # 旧进程可能在升级前登记过一部分原图，但该批次还未进入审核。
        candidates = {row.source_url: row for row in db.scalars(select(AIImageCandidate).where(
            AIImageCandidate.task_id == task.id, AIImageCandidate.run_id == task.storage_context["run_id"]))}
        for url in candidates.keys() - set(urls):
            db.delete(candidates[url])
        for image in images:
            output = image.output
            candidate = candidates.get(output["url"])
            if candidate is None:
                candidate = AIImageCandidate(company_id=task.company_id, task_id=task.id, run_id=image.run_id,
                    source_url=output["url"], url_hash=digest(output["url"]), bucket=bucket)
                db.add(candidate)
            candidate.position = image.position
            candidate.object_key, candidate.etag = output["key"], output["etag"]
            candidate.size_bytes, candidate.mime_type = output["size"], output["mime"]
            candidate.uploaded_at = datetime.fromisoformat(output["uploaded_at"])
            candidate.expires_at = candidate.uploaded_at + timedelta(days=30)
            candidate.state, candidate.error = "pending", None
    task.result_urls, task.result_map = urls, map_task_results(task, urls)
    task.status, task.failure_reason = TaskStatus.AWAITING_SELECTION, None
    task.provider_result_urls = None
    task.failure_ignored = False


def finalize_task(db, task, images, finished_at):
    if not all(image.state in {"ready", "failed"} for image in images):
        return
    if task.storage_context.get("mode") == "direct":
        for image in images:
            if image.state == "ready" and datetime.fromisoformat(image.output["uploaded_at"]) + timedelta(days=30) <= finished_at:
                image.state, image.error, image.source_unavailable = "failed", "候选图片已过期", True
    if any(image.state == "failed" for image in images):
        task.status, task.failure_reason = TaskStatus.FAILED, PUBLIC_FAILURE
    else:
        publish_results(db, task, images)
    task.completed_at = finished_at


def finish_intermediate(task, image, output, error):
    if error:
        image.state, image.error = "failed", str(error)
        image.source_unavailable = error.source_unavailable
        task.status, task.failure_reason = TaskStatus.FAILED, str(error)
        task.completed_at = image.finished_at
        return
    output = {**output, "provider_task_id": task.provider_task_id}
    image.state, image.output, image.error = "ready", output, None
    task.storage_context = {"regenerate": True, "intermediate": output,
        "fit_restarts": task.storage_context.get("fit_restarts", 0)}
    task.status, task.failure_reason = TaskStatus.QUEUED, None
    task.provider_task_id = task.provider_result_urls = None
    task.submitted_at = task.completed_at = None
    task.submit_attempts = 0


def finish(identity, work: Work, output=None, error: ProcessingError | None = None, session_factory=SessionLocal):
    with session_factory() as db:
        task = db.scalar(select(PodTask).where(PodTask.id == work.task_id).with_for_update())
        image = locked(db, identity)
        if (not task or task.status != TaskStatus.PROCESSING_IMAGES
                or (task.storage_context or {}).get("run_id") != image.run_id):
            raise LostLease()
        image.finished_at = datetime.utcnow()
        image.lease_token, image.lease_expires_at = None, None
        mode = work.context.get("mode") or "legacy"
        if work.intermediate_urls:
            if error:
                image.output = {**(image.output or {}), "storage_mode": mode}
            finish_intermediate(task, image, output, error)
            db.commit()
            return
        if error is not None:
            image.state, image.error = "failed", str(error)
            image.output = {**(image.output or {}), "storage_mode": mode}
            image.source_unavailable, image.original_only = error.source_unavailable, True
        else:
            if mode != "direct" and not output.get("external"):
                output = {**output, "url": register_output(db, task.company_id, output)}
            image.state, image.error = "ready", output.pop("issue", None)
            image.output = {**output, "storage_mode": mode}
        db.flush()
        siblings = db.scalars(select(AIImageConversion).where(AIImageConversion.task_id == task.id,
            AIImageConversion.run_id == image.run_id).order_by(AIImageConversion.position)).all()
        finalize_task(db, task, siblings, image.finished_at)
        db.commit()


async def produce_intermediate(identity, work, storage: ConversionStorage, session_factory):
    def record(output):
        return {**output, "kind": "intermediate", "storage_mode": work.context["mode"],
                "bucket": storage.bucket, "base": storage.base, "run_id": work.context["run_id"]}

    if work.output and (ready := await storage.recover(work.output)):
        return record(ready)
    for raw_url in work.intermediate_urls:
        try:
            source = await storage.source_metadata(raw_url)
            content = await storage.read(raw_url, source)
            mime = await asyncio.to_thread(validate_source, content, storage.max_bytes)
            if storage.direct and source["mime"] != mime:
                raise ProcessingError("R2 原图类型声明与文件内容不一致", source_unavailable=True)
        except ProcessingError as exc:
            if exc.source_unavailable:
                continue
            raise
        except ImageDownloadError as exc:
            if not exc.retryable:
                continue
            raise
        if storage.direct:
            return record({**source, "url": storage.url(source["key"]), "original_size": len(content)})
        output = storage.target(content, mime, "intermediate", work.task_id, work.position, len(content))
        await asyncio.to_thread(checkpoint, identity, {"output": output}, session_factory)
        return record(await storage.store(content, output))
    raise ProcessingError("第一段未生成可用的中间图", source_unavailable=True)


async def produce(identity, work, storage: ConversionStorage, session_factory):
    async def save_checkpoint(**values):
        await asyncio.to_thread(checkpoint, identity, values, session_factory)

    async def save(content, mime, kind, original_size):
        output = storage.target(content, mime, kind, work.task_id, work.position, original_size)
        await save_checkpoint(output=output)
        if not storage.direct:
            if ready := await asyncio.to_thread(registered_output, work.company_id, output, session_factory):
                return ready
        return await storage.store(content, output)

    issue = None
    if work.output:
        if not storage.direct:
            if ready := await asyncio.to_thread(registered_output, work.company_id, work.output, session_factory):
                return ready
        try:
            if ready := await storage.recover(work.output):
                return ready
        except Exception as exc:
            if work.output["kind"] != "converted":
                raise
            issue = failure_detail("核验 WebP", exc)
            logger.warning("AI WebP 检查点核验失败 | task_id=%s position=%s exception_type=%s",
                           work.task_id, work.position, type(exc).__name__)
    source = work.source
    if source is None:
        try:
            source = await storage.source_metadata(work.raw_url)
        except Exception as exc:
            raise processing_failure("核验原图", exc) from exc
        if source is not None:
            await save_checkpoint(source=source)
    try:
        original = await storage.read(work.raw_url, source)
    except (httpx.TransportError, TimeoutError, ProcessingError) as exc:
        if isinstance(exc, ProcessingError) and exc.source_unavailable:
            raise processing_failure("下载原图", exc) from exc
        output = (direct_original(work.context, work.raw_url, source) if storage.direct
                  else external_original(work.raw_url, source["size"] if source else 0))
        return {**output, "issue": failure_detail("下载原图", exc)}
    mime = await asyncio.to_thread(validate_source, original, storage.max_bytes)
    if storage.direct and source["mime"] != mime:
        raise ProcessingError("R2 原图类型声明与文件内容不一致", source_unavailable=True)
    if storage.direct and datetime.fromisoformat(source["uploaded_at"]) + timedelta(days=30) <= datetime.utcnow():
        raise ProcessingError("原图已过期", source_unavailable=True)
    if mime != "image/webp" and not work.original_only:
        # 先持久化唯一编码机会，再开始编码。进程中断后从对象检查点或原图恢复。
        await save_checkpoint(original_only=True)
        stage = "编码 WebP"
        try:
            webp = await asyncio.to_thread(encode_webp, original, storage.max_bytes)
            stage = "保存 WebP"
            return await save(webp, "image/webp", "converted", len(original))
        except LostLease:
            raise
        except Exception as exc:
            issue = failure_detail(stage, exc)
            logger.warning("AI WebP 转换回退原图 | task_id=%s position=%s exception_type=%s",
                           work.task_id, work.position, type(exc).__name__)
    kind = "webp" if mime == "image/webp" else "original"
    if kind == "original" and issue is None:
        issue = "上次转换已中断，使用原图"
    if storage.direct:
        return {**direct_original(work.context, work.raw_url, source), "kind": kind, "issue": issue}
    try:
        return {**await save(original, mime, kind, len(original)), "issue": issue}
    except LostLease:
        raise
    except Exception as exc:
        return {**external_original(work.raw_url, len(original)),
                "issue": f"{issue}；{failure_detail('保存原图', exc)}"[:500] if issue else failure_detail("保存原图", exc)}


async def process_one(identity, work: Work, http, download, upload, session_factory=SessionLocal):
    async def heartbeat():
        while True:
            await asyncio.sleep(15)
            await asyncio.to_thread(checkpoint, identity,
                {"lease_expires_at": datetime.utcnow() + timedelta(seconds=LEASE_SECONDS)}, session_factory)

    async def process():
        storage = ConversionStorage(work.context, work.company_id, http, download, upload)
        if work.intermediate_urls:
            return await produce_intermediate(identity, work, storage, session_factory)
        return await produce(identity, work, storage, session_factory)

    started = time.monotonic()
    queue_wait = max(0, (datetime.utcnow() - work.created_at).total_seconds())
    beat, transfer = asyncio.create_task(heartbeat()), asyncio.create_task(process())
    outcome, output = "interrupted", None
    try:
        done, _ = await asyncio.wait((beat, transfer), return_when=asyncio.FIRST_COMPLETED)
        if beat in done:
            beat.result()
        error = None
        try:
            output = transfer.result()
        except LostLease:
            raise
        except ProcessingError as exc:
            error = exc
        except Exception as exc:
            logger.warning("AI 图片传输失败 | task_id=%s position=%s exception_type=%s",
                           work.task_id, work.position, type(exc).__name__)
            error = processing_failure("处理原图", exc)
        if error and work.intermediate_urls:
            error = processing_failure("准备印花贴合中间图", error)
        await asyncio.to_thread(finish, identity, work, output, error, session_factory)
        outcome = "failed" if error else output["kind"]
    except LostLease:
        outcome = "lease_lost"
    finally:
        beat.cancel()
        transfer.cancel()
        await asyncio.gather(beat, transfer, return_exceptions=True)
        logger.info("AI 图片处理 | task_id=%s position=%s outcome=%s queue_wait_ms=%.2f duration_ms=%.2f original_bytes=%s result_bytes=%s",
            work.task_id, work.position, outcome, queue_wait * 1000,
            (time.monotonic() - started) * 1000, (output or {}).get("original_size"), (output or {}).get("size"))
    return outcome


def restore_direct_fallbacks(session_factory=SessionLocal):
    """补救旧版本因 R2 下载失败而终止、原候选记录仍有效的直存任务。"""
    cursor, restored = 0, 0
    while True:
        with session_factory() as db:
            ids = db.scalars(select(PodTask.id).join(AIImageConversion, AIImageConversion.task_id == PodTask.id)
                .where(PodTask.id > cursor, PodTask.status == TaskStatus.FAILED, PodTask.failure_ignored.is_(False),
                    PodTask.storage_context["mode"].as_string() == "direct", AIImageConversion.state == "failed",
                    AIImageConversion.error == LEGACY_TRANSFER_ERROR, AIImageConversion.source_unavailable.is_(False))
                .distinct().order_by(PodTask.id).limit(100)).all()
        if not ids:
            return restored
        cursor = ids[-1]
        for task_id in ids:
            with session_factory() as db:
                task = db.scalar(select(PodTask).where(PodTask.id == task_id).with_for_update())
                if not task or task.status != TaskStatus.FAILED or task.failure_ignored or not task.provider_result_urls:
                    continue
                context = task.storage_context
                if (context or {}).get("mode") != "direct":
                    continue
                images = db.scalars(select(AIImageConversion).where(AIImageConversion.task_id == task_id,
                    AIImageConversion.run_id == context["run_id"]).order_by(AIImageConversion.position).with_for_update()).all()
                at = datetime.utcnow()
                for image in images:
                    if image.state != "failed" or image.error != LEGACY_TRANSFER_ERROR or image.source_unavailable:
                        continue
                    try:
                        output = direct_original(context, task.provider_result_urls[image.position], image.source)
                    except ProcessingError:
                        continue
                    image.state, image.output = "ready", {**output, "storage_mode": "direct"}
                    image.error = "原图传输失败（历史记录）"
                if images and all(image.state == "ready" for image in images):
                    finalize_task(db, task, images, at)
                    restored += task.status == TaskStatus.AWAITING_SELECTION
                db.commit()


def settings_snapshot():
    with SessionLocal() as db:
        settings = db.get(TaskQueueSetting, 1)
        if settings:
            return settings.image_conversion_concurrency, settings.image_download_mbps, settings.image_upload_mbps
        return 2, 8, 2


def queue_overview(db, at: datetime) -> dict:
    queued, oldest = db.execute(select(func.count(), func.min(AIImageConversion.created_at))
        .where(AIImageConversion.state.in_(("queued", "processing")))).one()
    summary = {"unfinished": queued, "oldest_wait_minutes": int((at - oldest).total_seconds() / 60) if oldest else 0,
               "converted": 0, "original": 0, "failed": 0, "original_bytes": 0, "result_bytes": 0}
    for state, output in db.execute(select(AIImageConversion.state, AIImageConversion.output)
            .where(AIImageConversion.finished_at >= at - timedelta(hours=1))):
        if state == "failed":
            summary["failed"] += 1
        elif state == "ready":
            if output["kind"] in {"converted", "original"}:
                summary[output["kind"]] += 1
            summary["original_bytes"] += output["original_size"]
            summary["result_bytes"] += output["size"]
    return summary


def log_worker_stats(active, download_bytes, upload_bytes):
    with SessionLocal() as db:
        summary = queue_overview(db, datetime.utcnow())
    logger.info("AI 图片处理统计 | active=%s download_bytes=%s upload_bytes=%s last_hour=%s",
                active, download_bytes, upload_bytes, summary)


@contextmanager
def worker_lock():
    # 聚合带宽由单个进程控制；同一个 MySQL 库只运行一个转换 Worker。
    if engine.dialect.name not in {"mysql", "mariadb"}:
        yield None
        return
    with engine.connect() as connection:
        if connection.scalar(text("SELECT GET_LOCK(:name, 0)"), {"name": LOCK_NAME}) != 1:
            raise RuntimeError("已有图片转换 Worker 正在运行")
        connection.commit()
        try:
            yield connection
        finally:
            if not connection.invalidated:
                connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": LOCK_NAME})


async def run_worker():
    active = set()
    download, upload = BandwidthLimit(8), BandwidthLimit(2)
    with worker_lock() as connection:
        if restored := await asyncio.to_thread(restore_direct_fallbacks):
            logger.info("历史直存任务已恢复待审核 | tasks=%s", restored)
        async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=8), follow_redirects=False, trust_env=False) as http:
            try:
                checked_at = logged_at = time.monotonic()
                previous_download = previous_upload = 0
                while True:
                    count, download.mbps, upload.mbps = await asyncio.to_thread(settings_snapshot)
                    if connection is not None and time.monotonic() - checked_at >= 30:
                        own = connection.scalar(text("SELECT IS_USED_LOCK(:name) = CONNECTION_ID()"), {"name": LOCK_NAME})
                        connection.commit()
                        if own != 1:
                            raise RuntimeError("图片转换 Worker 已失去实例锁")
                        checked_at = time.monotonic()
                    for job in [job for job in active if job.done()]:
                        active.remove(job)
                        try:
                            job.result()
                        except Exception as exc:
                            logger.error("AI 图片队列执行失败 | exception_type=%s", type(exc).__name__)
                    while len(active) < count:
                        claim = await asyncio.to_thread(claim_one)
                        if claim is None:
                            break
                        active.add(asyncio.create_task(process_one(*claim, http, download, upload)))
                    if time.monotonic() - logged_at >= 60:
                        downloaded, uploaded = download.total_bytes, upload.total_bytes
                        await asyncio.to_thread(log_worker_stats, len(active), downloaded - previous_download, uploaded - previous_upload)
                        previous_download, previous_upload = downloaded, uploaded
                        logged_at = time.monotonic()
                    await asyncio.sleep(1)
            finally:
                for job in active:
                    job.cancel()
                await asyncio.gather(*active, return_exceptions=True)
