from contextlib import asynccontextmanager, suppress
import asyncio
import hashlib
import hmac
from io import BytesIO
import json
import logging
import re
import random
import secrets
import string
import time
from urllib.parse import quote
from uuid import uuid4
import zipfile
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Annotated, Literal
from types import SimpleNamespace
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import and_, case, delete, func, inspect, or_, select, text, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from . import hub
from .config import get_settings
from .database import SessionLocal, engine, get_db
from .models import AIImageConversion, AIProviderSetting, Company, HubAgent, HubAgentPairing, HubUploadTask, MaterialAsset, MaterialStyle, OperatorGroup, PodTask, ProductDraft, ProductLibraryDailySnapshot, ProductLibraryRankingTask, ProductLibraryOrder, ProductLibraryOrderProduct, ProductLibraryOrderSkuQuantity, ProductLibraryProduct, ProductLibrarySource, ProductTemplate, Role, Shop, TaskQueueSetting, TaskStatus, TemplateGroup, TiktokCategoryCatalog, User, UserAIProviderCredential, UserShop, UserTemplatePrompt, UserTemplateWhiteImage
from .product_library_statistics import order_facts, sku_statistics
from .product_library import parse_order_workbook
from .material_styles import router as material_styles_router, style_for_white_image, task_style_id
from .material_import import MAX_IMPORT_BYTES, build_import_template, parse_import_workbook, validate_image_link
from .schemas import MaterialImportConfirmInput, ImageUploadCompleteInput
from .schemas import MaterialInfringementInput, MaterialInfringementBatchInput
from .product_library_rankings import SnapshotAlreadyRunning, company_run_lock, create_daily_snapshot, enqueue_ranking_task, task_payload
from .schemas import MAX_PRODUCT_LIBRARY_SELECTION, HubEnvironmentSync, HubEnvironmentToggle, HubTaskClaimInput, HubTaskAction, ProductLibraryShopAssignment, ProductLibraryTitleGenerate, ProductLibraryDraftSource, ProductLibraryDraftCreate, ProductLibraryDraftBatchCreate
from .login_rate_limit import cleanup_expired_login_counters, clear_email_failures, client_ip, count_ip_attempt, lock_email_failures, record_email_failure
from .schemas import AdminMatrixUpdate, AdminCompanyCreate, AdminPasswordUpdate, AIProviderCredentialUpdate, AIProviderSettingUpdate, BatchCarouselSkipInput, BatchCarouselTaskCreate, BatchImageReviewConfirm, BatchMainImageSkipInput, BatchMainImageTaskCreate, ClaimMaterials, DraftCarouselOrderUpdate, DraftDispatchInput, DraftImageApply, DraftImagesConfirm, DraftImageTaskCreate, DraftMiaoshouPublishInput, DraftTitleGenerate, DraftUpdate, HubAgentPairingCompleteInput, HubAgentRegisterInput, HubShopBindingUpdate, HubUploadTaskCreate, HubUploadTaskReport, HubstudioAccountUpdate, ImageUploadPresignInput, LocalShopCreate, LoginInput, MaterialDraftBatchCreate, MaterialDraftCreate, MaterialUploadCommitInput, MaterialUploadPresignInput, MemberCreate, MemberUpdate, MiaoshouAccountUpdate, MiaoshouShopQuery, MyUserCodeUpdate, OperatorGroupCreate, OperatorGroupUpdate, PodTaskCreate, ProductLibraryBatchTemplateInput, ShopeeDraftExportInput, ShopManagerUpdate, ShopOut, TaskBatchRetry, TaskQueueSettingUpdate, TemplateCreate, TemplateGroupCreate, TemplateUpdate, TiktokCategoryCatalogUpdate, TiktokDraftExportInput, UploadPresignInput, UserOut, UserTemplatePromptCreate, UserTemplatePromptUpdate, UserTemplateWhiteImageCreate, UserTemplateWhiteImageUpdate
from .security import (create_access_token, current_internal_user as current_user, current_creative_user as creative_user,
                       current_user as authenticated_user, hash_password, require_roles,
                       validate_supply_user_access, verify_password)
from .ai_providers import ProviderError, generate_draft_title, provider_supports_user_credentials
from .credentials import decrypt_secret, encrypt_secret
from .creative_resource_sizes import read_white_image_sizes
from .storage import ExportMissingError, upload_hub_export, read_hub_export, delete_hub_export, StorageError
from .image_files import (InvalidImageUploadError, by_url, create_material, file_ticket, finish_upload, ingest_url, prepare_upload, resolve_export_images, ticket_file)
from .ai_images import candidate_views, prefetch_candidate_views, source_result_url, require_prepared
from .image_convert_worker import PUBLIC_FAILURE, failed_conversion_tasks, queue_overview as image_queue_overview
from .logging_config import configure_logging
from .tiktok_export import build_workbook as build_tiktok_workbook, catalog_listing_options, category_base_requirements, parse_listing_options, resolve_shipping_insurance, validate_attributes
from .shopee_export import build_workbook as build_shopee_workbook, parse_listing_options as parse_shopee_listing_options
import httpx


configure_logging()
logger = logging.getLogger(__name__)


# 妙手开放平台按 App Key 限制请求频率。进程内所有入口共用这一节流器，
# 避免连续发布操作在同一秒内重复请求同一账号。
MIAOSHOU_REQUEST_INTERVAL_SECONDS = 1.0
_miaoshou_request_locks: dict[str, asyncio.Lock] = {}
_miaoshou_last_request_started_at: dict[str, float] = {}


def initialize_system_defaults(db: Session) -> None:
    """幂等补齐平台运行所需配置，不创建任何公司或用户。"""
    # 印花贴合默认使用 Nano Banana Fast；两个模型共享 Grsai 员工密钥。
    grsai_setting = db.get(AIProviderSetting, "grsai")
    if not grsai_setting:
        db.execute(update(AIProviderSetting).where(AIProviderSetting.is_default.is_(True)).values(is_default=False))
        db.add(AIProviderSetting(provider="grsai", display_name="Grsai · Nano Banana Fast", model="nano-banana-fast", credential_provider="grsai", enabled=True, is_default=True))
    elif grsai_setting.display_name == "Nano Banana Fast":
        grsai_setting.display_name = "Grsai · Nano Banana Fast"
    grsai_setting = db.get(AIProviderSetting, "grsai")
    if grsai_setting:
        grsai_setting.credential_provider = "grsai"
    if not db.get(AIProviderSetting, "grsai-gpt-image-2"):
        db.add(AIProviderSetting(provider="grsai-gpt-image-2", display_name="Grsai · GPT Image 2", model="gpt-image-2", credential_provider="grsai", enabled=True, is_default=False))
    if not db.get(TaskQueueSetting, 1):
        db.add(TaskQueueSetting(id=1, submit_interval_ms=1000, result_interval_ms=5000))
    # 类目库全部由公司管理员上传创建；清理早期版本自动生成的全局默认类目库。
    db.execute(delete(TiktokCategoryCatalog).where(TiktokCategoryCatalog.company_id.is_(None)))
    # 启动时只补齐必要的系统配置，绝不创建业务账号或公司。
    db.commit()


def ensure_schema(connection=None) -> None:
    """首个 Alembic 基线版本专用的旧数据库兼容逻辑，请勿用于应用启动。"""
    if connection is None:
        with engine.begin() as owned_connection:
            ensure_schema(owned_connection)
        return
    if connection is not None:
        # 一次性清理已经下线的旧计费数据结构；重复启动时无副作用。
        inspector = inspect(connection)
        columns = {column["name"] for column in inspector.get_columns("product_templates")}
        quote = connection.dialect.identifier_preparer.quote
        table_names = set(inspector.get_table_names())
        for table_name in ("non_ai_point_rules", "point_ledgers", "point_accounts"):
            if table_name in table_names:
                connection.execute(text(f"DROP TABLE {quote(table_name)}"))
        for table_name, obsolete_columns in (
            ("pod_tasks", ("estimated_points", "actual_points", "refunded_points")),
        ):
            if table_name not in table_names:
                continue
            existing_columns = {column["name"] for column in inspect(connection).get_columns(table_name)}
            for column_name in obsolete_columns:
                if column_name in existing_columns:
                    connection.execute(text(f"ALTER TABLE {quote(table_name)} DROP COLUMN {quote(column_name)}"))
        # `print_areas` 已从产品模板定义中移除。旧库中若仍保留 NOT NULL 的
        # 无默认值列，会导致 ORM 新建模板时 INSERT 失败（MySQL 1364）。
        if "print_areas" in columns:
            connection.execute(text("ALTER TABLE product_templates DROP COLUMN print_areas"))
        if "description" not in columns:
            connection.execute(text("ALTER TABLE product_templates ADD COLUMN description TEXT"))
        if "title_template" not in columns:
            connection.execute(text("ALTER TABLE product_templates ADD COLUMN title_template VARCHAR(500)"))
        if "product_description" not in columns:
            connection.execute(text("ALTER TABLE product_templates ADD COLUMN product_description TEXT"))
        if "size_chart_url" not in columns:
            connection.execute(text("ALTER TABLE product_templates ADD COLUMN size_chart_url VARCHAR(500)"))
        for column in ("package_weight", "package_length", "package_width", "package_height"):
            if column not in columns:
                connection.execute(text(f"ALTER TABLE product_templates ADD COLUMN {column} FLOAT"))
        if "sku_specifications" not in columns:
            connection.execute(text("ALTER TABLE product_templates ADD COLUMN sku_specifications JSON"))
        if "ai_prompts" not in columns:
            connection.execute(text("ALTER TABLE product_templates ADD COLUMN ai_prompts JSON"))
        draft_columns = {column["name"] for column in inspect(connection).get_columns("product_drafts")}
        draft_title_column = next(
            (column for column in inspect(connection).get_columns("product_drafts") if column["name"] == "title"),
            None,
        )
        if (
            draft_title_column
            and getattr(draft_title_column["type"], "length", None) != 255
            and connection.dialect.name in {"mysql", "mariadb"}
        ):
            connection.execute(text("ALTER TABLE product_drafts MODIFY COLUMN title VARCHAR(255) NOT NULL"))
        if "sku_items" not in draft_columns:
            connection.execute(text("ALTER TABLE product_drafts ADD COLUMN sku_items JSON"))
        if "template_id" not in draft_columns:
            connection.execute(text("ALTER TABLE product_drafts ADD COLUMN template_id INTEGER"))
        if "miaoshou_collect_box_id" not in draft_columns:
            connection.execute(text("ALTER TABLE product_drafts ADD COLUMN miaoshou_collect_box_id VARCHAR(120)"))
        if "tiktok_collect_box_id" not in draft_columns:
            connection.execute(text("ALTER TABLE product_drafts ADD COLUMN tiktok_collect_box_id VARCHAR(120)"))
        if "export_count" not in draft_columns:
            connection.execute(text("ALTER TABLE product_drafts ADD COLUMN export_count INTEGER NOT NULL DEFAULT 0"))
        connection.execute(text("UPDATE product_drafts SET export_count = 0 WHERE export_count IS NULL"))
        if "product_description" not in draft_columns:
            connection.execute(text("ALTER TABLE product_drafts ADD COLUMN product_description TEXT"))
        if "size_chart_url" not in draft_columns:
            connection.execute(text("ALTER TABLE product_drafts ADD COLUMN size_chart_url VARCHAR(500)"))
        if "created_by" not in draft_columns:
            connection.execute(text("ALTER TABLE product_drafts ADD COLUMN created_by INTEGER"))
        if "updated_by" not in draft_columns:
            connection.execute(text("ALTER TABLE product_drafts ADD COLUMN updated_by INTEGER"))
        if "updated_at" not in draft_columns:
            connection.execute(text("ALTER TABLE product_drafts ADD COLUMN updated_at DATETIME"))
            connection.execute(text("UPDATE product_drafts SET updated_at = created_at WHERE updated_at IS NULL"))
        connection.execute(text("""
            UPDATE product_drafts
            SET updated_by = created_by
            WHERE updated_by IS NULL AND created_by IS NOT NULL
        """))
        # 旧批次结构只在首次升级时存在。按已确认的迁移策略清空历史任务，
        # 并先解除素材和草稿引用，避免新任务复用旧 ID 后产生错误关联。
        if "pod_task_batches" in table_names:
            connection.execute(text("UPDATE material_assets SET source_task_id = NULL WHERE source_task_id IS NOT NULL"))
            connection.execute(text("DELETE FROM pod_tasks"))
            connection.execute(text(f"DROP TABLE {quote('pod_task_batches')}"))
        task_columns = {column["name"] for column in inspect(connection).get_columns("pod_tasks")}
        for column, definition in (
            ("provider", "VARCHAR(40)"), ("provider_model", "VARCHAR(120)"),
            ("provider_task_id", "VARCHAR(160)"), ("failure_reason", "VARCHAR(500)"),
            ("result_map", "JSON"), ("submit_attempts", "INTEGER DEFAULT 0"),
            ("submitted_at", "DATETIME"), ("completed_at", "DATETIME"),
        ):
            if column not in task_columns:
                connection.execute(text(f"ALTER TABLE pod_tasks ADD COLUMN {column} {definition}"))
        task_columns = {column["name"] for column in inspect(connection).get_columns("pod_tasks")}
        for obsolete_column in ("total_prints", "total_batches", "completed_batches", "failed_batches"):
            if obsolete_column in task_columns:
                connection.execute(text(f"ALTER TABLE pod_tasks DROP COLUMN {obsolete_column}"))
        provider_columns = {column["name"] for column in inspect(connection).get_columns("ai_provider_settings")}
        if "images_per_task" not in provider_columns:
            connection.execute(text("ALTER TABLE ai_provider_settings ADD COLUMN images_per_task INTEGER DEFAULT 1"))
            if "batch_size" in provider_columns:
                connection.execute(text("UPDATE ai_provider_settings SET images_per_task = batch_size"))
        provider_columns = {column["name"] for column in inspect(connection).get_columns("ai_provider_settings")}
        for obsolete_column in ("batch_size", "max_concurrency"):
            if obsolete_column in provider_columns:
                connection.execute(text(f"ALTER TABLE ai_provider_settings DROP COLUMN {obsolete_column}"))
        task_indexes = {index["name"] for index in inspect(connection).get_indexes("pod_tasks")}
        if "ix_pod_tasks_provider_model" not in task_indexes:
            connection.execute(text("CREATE INDEX ix_pod_tasks_provider_model ON pod_tasks (provider, provider_model)"))
        if "shop_id" in task_columns:
            connection.execute(text("ALTER TABLE pod_tasks DROP COLUMN shop_id"))
        company_columns = {column["name"] for column in inspect(connection).get_columns("companies")}
        if "miaoshou_app_id" not in company_columns:
            connection.execute(text("ALTER TABLE companies ADD COLUMN miaoshou_app_id VARCHAR(255)"))
        if "miaoshou_secret_encrypted" not in company_columns:
            connection.execute(text("ALTER TABLE companies ADD COLUMN miaoshou_secret_encrypted TEXT"))
        user_columns = {column["name"] for column in inspect(connection).get_columns("users")}
        if "user_code" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN user_code VARCHAR(2)"))
        if "token_version" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0"))
        user_indexes = inspect(connection).get_indexes("users")
        user_constraints = inspect(connection).get_unique_constraints("users")
        has_user_code_unique_index = any(
            index.get("name") == "uq_users_company_user_code" or (
                index.get("unique") and index.get("column_names") == ["company_id", "user_code"]
            )
            for index in [*user_indexes, *user_constraints]
        )
        if not has_user_code_unique_index:
            connection.execute(text("CREATE UNIQUE INDEX uq_users_company_user_code ON users (company_id, user_code)"))
        shop_columns = {column["name"] for column in inspect(connection).get_columns("shops")}
        for column, definition in (("nickname", "VARCHAR(120)"), ("platform", "VARCHAR(40)"), ("auth_expires_at", "VARCHAR(50)")):
            if column not in shop_columns:
                connection.execute(text(f"ALTER TABLE shops ADD COLUMN {column} {definition}"))
        material_columns = {column["name"]: column for column in inspect(connection).get_columns("material_assets")}
        if "template_id" not in material_columns:
            connection.execute(text("ALTER TABLE material_assets ADD COLUMN template_id INTEGER"))
        if "sku" not in material_columns:
            connection.execute(text("ALTER TABLE material_assets ADD COLUMN sku VARCHAR(24)"))
        material_indexes = inspect(connection).get_indexes("material_assets")
        material_constraints = inspect(connection).get_unique_constraints("material_assets")
        has_material_sku_unique_index = any(
            index.get("name") == "uq_material_assets_sku" or (
                index.get("unique") and index.get("column_names") == ["sku"]
            )
            for index in material_indexes
        ) or any(
            constraint.get("name") == "uq_material_assets_sku" or constraint.get("column_names") == ["sku"]
            for constraint in material_constraints
        )
        if not has_material_sku_unique_index:
            connection.execute(text("CREATE UNIQUE INDEX uq_material_assets_sku ON material_assets (sku)"))
        if connection.dialect.name == "mysql" and not material_columns["source_task_id"]["nullable"]:
            connection.execute(text("ALTER TABLE material_assets MODIFY COLUMN source_task_id INTEGER NULL"))
        # AI 生成素材归属任务创作人；本地上传素材继续归属上传人。
        # 同步修正历史上由管理员代为领取、但任务实际由员工创作的素材。
        connection.execute(text("""
            UPDATE material_assets
            SET claimed_by = (
                SELECT created_by FROM pod_tasks
                WHERE pod_tasks.id = material_assets.source_task_id
            )
            WHERE source_task_id IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM pod_tasks
                  WHERE pod_tasks.id = material_assets.source_task_id
              )
        """))
        draft_columns = {column["name"]: column for column in inspect(connection).get_columns("product_drafts")}
        if connection.dialect.name == "mysql" and not draft_columns["shop_id"]["nullable"]:
            connection.execute(text("ALTER TABLE product_drafts MODIFY COLUMN shop_id INTEGER NULL"))
        # 项目标准：MySQL 所有关系仅保存 ID，不建立数据库外键。兼容清理旧库。
        if connection.dialect.name == "mysql":
            inspector = inspect(connection)
            quote = connection.dialect.identifier_preparer.quote
            for table_name in inspector.get_table_names():
                for foreign_key in inspector.get_foreign_keys(table_name):
                    constraint_name = foreign_key.get("name")
                    if constraint_name:
                        connection.execute(text(f"ALTER TABLE {quote(table_name)} DROP FOREIGN KEY {quote(constraint_name)}"))


async def _cleanup_login_counters_loop() -> None:
    while True:
        await asyncio.sleep(3600)
        try:
            await asyncio.to_thread(cleanup_expired_login_counters)
        except Exception:
            logger.exception("清理过期登录限流计数失败")


def _expire_hub_leases():
    with SessionLocal() as db:
        hub.sweep_expired(db)


async def _cleanup_hub_leases_loop():
    while True:
        try:
            await asyncio.to_thread(_expire_hub_leases)
        except Exception:
            logger.exception("Hub 运行租约检查失败")
        await asyncio.sleep(15)


def _delete_expired_hub_exports():
    with SessionLocal() as db:
        files = db.execute(select(HubUploadTask.id, HubUploadTask.export_url, HubUploadTask.company_id).where(
            HubUploadTask.export_url.is_not(None), HubUploadTask.export_deleted_at.is_(None),
            HubUploadTask.export_expires_at <= datetime.utcnow()).limit(100)).all()
    for task_id, url, company_id in files:
        try:
            delete_hub_export(url, company_id)
            with SessionLocal() as db:
                db.execute(update(HubUploadTask).where(HubUploadTask.id == task_id).values(export_deleted_at=datetime.utcnow()))
                db.commit()
        except StorageError:
            logger.error("清理过期 Hub Excel 失败，任务 #%s 将稍后重试", task_id)


async def _cleanup_hub_exports_loop():
    while True:
        try:
            await asyncio.to_thread(_delete_expired_hub_exports)
        except Exception:
            logger.exception("Hub Excel 过期清理失败")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("应用初始化开始")
    from .schema_version import assert_schema_current

    assert_schema_current(engine)
    logger.info("应用初始化完成")
    cleanup_task = asyncio.create_task(_cleanup_login_counters_loop())
    hub_cleanup_task = asyncio.create_task(_cleanup_hub_leases_loop())
    export_cleanup_task = asyncio.create_task(_cleanup_hub_exports_loop())
    try:
        yield
    finally:
        export_cleanup_task.cancel()
        cleanup_task.cancel()
        hub_cleanup_task.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup_task
        with suppress(asyncio.CancelledError):
            await hub_cleanup_task
        with suppress(asyncio.CancelledError):
            await export_cleanup_task
        logger.info("应用关闭")


app = FastAPI(title="Haitoro POD API", version="0.1.0", lifespan=lifespan)
from .cross_company_collection import router as cross_company_collection_router
app.include_router(cross_company_collection_router)
from .supply_catalog import router as supply_catalog_router
app.include_router(supply_catalog_router)
from .hub_v5.api import router as matrix_router
from .hub_v5.releases import router as matrix_releases_router
app.include_router(matrix_router)
app.include_router(matrix_releases_router)
from .hub_v5.management import router as matrix_management_router, platform_router as matrix_platform_router
app.include_router(matrix_management_router)
app.include_router(matrix_platform_router)
from .hub_v5.connector_releases import router as connector_releases_router
app.include_router(connector_releases_router)
from .hub_v5.installers import router as agent_installers_router
app.include_router(agent_installers_router)
from .hub_v5.limits import MatrixRequestLimit
app.add_middleware(MatrixRequestLimit)
app.include_router(material_styles_router)
from .creative_materials import router as creative_materials_router
app.include_router(creative_materials_router)
from .creative_tasks import router as creative_tasks_router, validate_task_association
app.include_router(creative_tasks_router)
from .finance import router as finance_router
app.include_router(finance_router)
from .title_api import router as title_router, generate_single
from .title_service import adopt_record
app.include_router(title_router)
from .design import (router as design_router, DESIGN_ROLES, CREATIVE_ROLES, public_template_ids,
                     visible_template_ids, task_read_filters, readable_task, enrich_task_views,
                     apply_design_membership)
from .models import DesignGroup, DesignTemplateVisibility
app.include_router(design_router)
from .ai_images import router as ai_images_router
app.include_router(ai_images_router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins.split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "Retry-After"],
)


@app.middleware("http")
async def log_request(request: Request, call_next):
    """为每个 HTTP 请求记录可关联的结果和耗时。"""
    supplied_request_id = request.headers.get("x-request-id", "")
    request_id = supplied_request_id if re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", supplied_request_id) else uuid4().hex
    started_at = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        duration_ms = (time.perf_counter() - started_at) * 1000
        logger.exception(
            "HTTP 请求异常 | request_id=%s method=%s path=%s duration_ms=%.2f",
            request_id, request.method, request.url.path, duration_ms,
        )
        raise
    duration_ms = (time.perf_counter() - started_at) * 1000
    response.headers["X-Request-ID"] = request_id
    logger.info(
        "HTTP 请求完成 | request_id=%s method=%s path=%s status=%s duration_ms=%.2f client=%s",
        request_id, request.method, request.url.path, response.status_code, duration_ms,
        client_ip(request),
    )
    return response


def allowed_shop_ids(db: Session, user: User) -> set[int]:
    if user.role == Role.SUPER_ADMIN:
        return set(db.scalars(select(Shop.id)).all())
    if user.role == Role.COMPANY_ADMIN:
        return set(db.scalars(select(Shop.id).where(Shop.company_id == user.company_id)).all())
    return set(db.scalars(select(UserShop.shop_id).where(UserShop.user_id == user.id)).all())


OPERATOR_ROLES = (Role.MEMBER, Role.TEAM_LEADER)


def is_operator(user: User) -> bool:
    return user.role in OPERATOR_ROLES


def timestamp_ms(value: datetime) -> int:
    """将数据库中按 UTC 保存的时间统一序列化为 Unix 毫秒时间戳。"""
    return int(value.replace(tzinfo=timezone.utc).timestamp() * 1000)


def serialize_record(record) -> dict:
    """序列化 ORM 记录，确保所有 datetime 字段均返回 Unix 毫秒时间戳。"""
    return {
        column.name: timestamp_ms(value) if isinstance(value := getattr(record, column.name), datetime)
        else value.value if isinstance(value, Enum) else value
        for column in record.__table__.columns
        if not isinstance(record, PodTask) or column.name not in {"storage_context", "provider_result_urls"}
    }


def serialize_template(template) -> dict:
    return serialize_record(template)


def ensure_shop(db: Session, user: User, shop_id: int) -> Shop:
    shop = db.get(Shop, shop_id)
    if not shop or shop_id not in allowed_shop_ids(db, user):
        raise HTTPException(403, "没有该店铺的访问权限")
    return shop


def can_access_task(task: PodTask | None, user: User) -> bool:
    return bool(task and (
        user.role == Role.SUPER_ADMIN
        or task.company_id == user.company_id
        and (user.role == Role.COMPANY_ADMIN or task.created_by == user.id)
    ))


def can_access_draft(draft: ProductDraft | None, user: User) -> bool:
    """普通员工仅可访问自己的草稿，公司管理员可访问本公司全部草稿。"""
    return bool(draft and (
        user.role == Role.SUPER_ADMIN
        or draft.company_id == user.company_id
        and (user.role == Role.COMPANY_ADMIN or draft.created_by == user.id)
    ))


def can_access_hub_upload_task(task: HubUploadTask | None, user: User) -> bool:
    return bool(task and (user.role == Role.SUPER_ADMIN or (
        task.company_id == user.company_id and (user.role == Role.COMPANY_ADMIN or task.created_by == user.id)
    )))


def hub_agent_from_request(request: Request, db: Session) -> HubAgent:
    """本地 Agent 只用自己的一次性终端令牌认证，绝不复用用户 JWT。"""
    token = request.headers.get("X-Hub-Agent-Token", "").strip()
    if not token or len(token) < 32:
        raise HTTPException(401, "Hub 执行器身份无效")
    agent = db.scalar(select(HubAgent).where(HubAgent.token_hash == hashlib.sha256(token.encode()).hexdigest()))
    if not agent or not agent.is_active:
        raise HTTPException(401, "Hub 执行器已停用或身份无效")
    owner = db.get(User, agent.user_id)
    company = db.get(Company, agent.company_id)
    if not owner or not owner.is_active or owner.company_id != agent.company_id or not company or not company.is_active:
        raise HTTPException(401, "执行器所属账号或公司已停用")
    validate_supply_user_access(owner, db)
    agent.last_seen_at = datetime.utcnow()
    db.commit()
    return agent


def hub_task_view(task: HubUploadTask, *, include_logs: bool = True) -> dict:
    result = serialize_record(task)
    result.pop("export_blob", None)
    result.pop("claim_token", None)
    if not include_logs:
        result.pop("logs", None)
    return result


def hub_agent_view(agent: HubAgent) -> dict:
    result = serialize_record(agent)
    result.pop("token_hash", None)
    return result


def hub_protocol_agent(request: Request, db: Session) -> HubAgent:
    if request.headers.get("X-Hub-Protocol") != hub.PROTOCOL:
        raise HTTPException(426, "请升级本地执行器后继续")
    agent = hub_agent_from_request(request, db)
    if db.get(User, agent.user_id).role == Role.SUPPLY_USER:
        raise HTTPException(403, "货盘用户请使用新版 TK 矩阵连接器")
    return agent


def user_code_in_use(db: Session, company_id: int | None, user_code: str, excluding_user_id: int | None = None) -> bool:
    """用户代码在公司内唯一；平台账号则在平台账号范围内唯一。"""
    statement = select(User.id).where(User.user_code == user_code)
    statement = statement.where(User.company_id.is_(None)) if company_id is None else statement.where(User.company_id == company_id)
    if excluding_user_id is not None:
        statement = statement.where(User.id != excluding_user_id)
    return db.scalar(statement) is not None


def commit_user_code_change(db: Session) -> None:
    """以唯一索引作为并发写入时的最终兜底，并保留可直接展示的提示。"""
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if "user_code" in str(exc.orig).lower() or "uq_users_company_user_code" in str(exc.orig).lower():
            raise HTTPException(400, "该用户代码已被使用") from exc
        raise


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/auth/login")
def login(payload: LoginInput, request: Request, db: Session = Depends(get_db)):
    count_ip_attempt(db, client_ip(request))
    failures = lock_email_failures(db, payload.email)
    user = db.scalar(select(User).where(User.email == payload.email))
    if not user or not verify_password(payload.password, user.password_hash):
        record_email_failure(db, failures)
        raise HTTPException(401, "邮箱或密码错误")
    if not user.is_active:
        db.commit()
        raise HTTPException(403, "该账号已被停用，请联系管理员")
    if user.role == Role.SUPPLY_USER:
        try:
            validate_supply_user_access(user, db)
        except HTTPException:
            from .supply_common import cancel_user_jobs
            cancel_user_jobs(db, user.id, "货盘账号不可用")
            db.commit()
            raise
    clear_email_failures(db, failures)
    return {"access_token": create_access_token(user), "token_type": "bearer", "user": UserOut.model_validate(user)}


@app.get("/me")
def me(user: User = Depends(authenticated_user), db: Session = Depends(get_db)):
    company = db.get(Company, user.company_id) if user.company_id else None
    group = (db.get(DesignGroup, user.design_group_id) if user.design_group_id else None) if user.role in DESIGN_ROLES else (db.get(OperatorGroup, user.group_id) if user.group_id else None)
    return {
        "user": UserOut.model_validate(user).model_dump() | {"group_name": group.name if group and group.company_id == user.company_id else None},
        "company": {
            "id": company.id,
            "name": company.name,
            "miaoshou_configured": bool(company.miaoshou_app_id and company.miaoshou_secret_encrypted),
            "hubstudio_configured": bool(company.hubstudio_app_id and company.hubstudio_secret_encrypted and company.hubstudio_group_code),
        } if company else None,
    }


@app.patch("/me", response_model=UserOut)
def update_my_user_code(payload: MyUserCodeUpdate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    """公司管理员只能设置自己的名称和用户代码，其他成员由管理员统一维护。"""
    if payload.user_code and user_code_in_use(db, user.company_id, payload.user_code, user.id):
        raise HTTPException(400, "该用户代码已被使用")
    if payload.name is not None:
        user.name = payload.name
    if payload.user_code is not None:
        user.user_code = payload.user_code
    commit_user_code_change(db)
    db.refresh(user)
    return user


@app.get("/shops", response_model=list[ShopOut])
def list_shops(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return db.scalars(select(Shop).where(Shop.id.in_(allowed_shop_ids(db, user))).order_by(Shop.id)).all()


@app.get("/shops/manage")
def list_managed_shops(user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    """公司管理员查看全部店铺及其被分配的普通成员。"""
    shops = db.scalars(select(Shop).where(Shop.company_id == user.company_id).order_by(Shop.id)).all()
    assignments = db.execute(
        select(UserShop.shop_id, User)
        .join(User, User.id == UserShop.user_id)
        .where(UserShop.shop_id.in_([shop.id for shop in shops]), User.company_id == user.company_id, User.role.in_(OPERATOR_ROLES))
        .order_by(User.name, User.id)
    ).all() if shops else []
    members_by_shop: dict[int, list[UserOut]] = {shop.id: [] for shop in shops}
    for shop_id, member in assignments:
        members_by_shop[shop_id].append(UserOut.model_validate(member))
    return [{
        "id": shop.id, "name": shop.name, "region": shop.region, "auth_status": shop.auth_status,
        "external_shop_id": shop.external_shop_id, "nickname": shop.nickname, "platform": shop.platform,
        "auth_expires_at": shop.auth_expires_at, "hubstudio_container_code": shop.hubstudio_container_code,
        "hub_agent_id": shop.hub_agent_id, "shop_type": shop.shop_type,
        "manager_users": members_by_shop[shop.id],
    } for shop in shops]


@app.post("/shops/local")
def create_local_shop(payload: LocalShopCreate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    raise HTTPException(410, "本土店改为从 HubStudio 同步环境，请升级本地执行器")


@app.put("/shops/{shop_id}/managers")
def update_shop_managers(shop_id: int, payload: ShopManagerUpdate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    """为一个店铺分配多个普通成员；公司管理员天然拥有全部店铺权限，无需分配。"""
    shop = db.get(Shop, shop_id)
    if not shop or shop.company_id != user.company_id:
        raise HTTPException(404, "店铺不存在")
    member_ids = set(payload.member_ids)
    members = db.scalars(select(User).where(
        User.id.in_(member_ids), User.company_id == user.company_id, User.role.in_(OPERATOR_ROLES)
    )).all() if member_ids else []
    if len(members) != len(member_ids):
        raise HTTPException(400, "只能分配本公司的运营成员")
    db.execute(delete(UserShop).where(UserShop.shop_id == shop.id))
    db.add_all([UserShop(user_id=member.id, shop_id=shop.id) for member in members])
    db.commit()
    return {"shop_id": shop.id, "member_ids": sorted(member_ids)}


@app.put("/hubstudio/account")
def update_hubstudio_account(payload: HubstudioAccountUpdate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    company = db.get(Company, user.company_id)
    if not company:
        raise HTTPException(404, "公司不存在")
    company.hubstudio_app_id = payload.app_id.strip()
    company.hubstudio_secret_encrypted = encrypt_secret(payload.app_secret.strip())
    company.hubstudio_group_code = payload.group_code.strip()
    db.commit()
    return {"company_id": company.id, "configured": True}


@app.get("/hub-agents")
def list_hub_agents(user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    return [hub_agent_view(agent) | {"online": bool(agent.last_seen_at and agent.last_seen_at >= datetime.utcnow() - timedelta(seconds=45))}
            for agent in db.scalars(select(HubAgent).where(HubAgent.company_id == user.company_id).order_by(HubAgent.name)).all()]


def create_hub_agent(payload: HubAgentRegisterInput, user: User, db: Session) -> tuple[HubAgent, str]:
    if not user.company_id:
        raise HTTPException(400, "请使用所属公司的 ERP 账号授权执行器")
    if user.role == Role.SUPPLY_USER:
        from .hub_v5.permissions import require_access
        require_access(db, user)
    name = payload.name.strip()
    existing = db.scalar(select(HubAgent).where(HubAgent.company_id == user.company_id, HubAgent.name == name))
    if existing and user.role == Role.SUPPLY_USER and existing.user_id != user.id:
        raise HTTPException(403, "不能使用其他成员的设备名称，请更换名称")
    if existing and existing.is_active:
        raise HTTPException(400, "当前公司已存在同名 Hub 执行器")
    raw_token = secrets.token_urlsafe(48)
    if existing:
        existing.user_id, existing.platform, existing.token_hash, existing.is_active = user.id, payload.platform, hashlib.sha256(raw_token.encode()).hexdigest(), True
        existing.last_seen_at = datetime.utcnow()
        agent = existing
    else:
        agent = HubAgent(company_id=user.company_id, user_id=user.id, name=name, platform=payload.platform,
                         token_hash=hashlib.sha256(raw_token.encode()).hexdigest(), last_seen_at=datetime.utcnow())
        db.add(agent)
    db.commit(); db.refresh(agent)
    return agent, raw_token


@app.post("/hub-agents/register")
def register_hub_agent(payload: HubAgentRegisterInput, user: User = Depends(authenticated_user), db: Session = Depends(get_db)):
    agent, raw_token = create_hub_agent(payload, user, db)
    # 仅在首次注册响应中返回，调用方必须写入系统凭据库。
    return {"agent": hub_agent_view(agent), "agent_token": raw_token}


@app.post("/hub-agent/pairings")
def create_hub_agent_pairing(payload: HubAgentRegisterInput, db: Session = Depends(get_db)):
    """本地 Agent 请求一次性配对链接；员工随后在 ERP 网页使用自己的账号登录。"""
    code = secrets.token_urlsafe(32)
    db.add(HubAgentPairing(code_hash=hashlib.sha256(code.encode()).hexdigest(), name=payload.name.strip(), platform=payload.platform,
                           expires_at=datetime.utcnow() + timedelta(minutes=10)))
    db.commit()
    return {"code": code, "expires_in_seconds": 600}


@app.post("/hub-agent/pairings/complete")
def complete_hub_agent_pairing(payload: HubAgentPairingCompleteInput, user: User = Depends(authenticated_user), db: Session = Depends(get_db)):
    from .hub_v5.permissions import require_access
    require_access(db, user)
    pairing = db.get(HubAgentPairing, hashlib.sha256(payload.code.encode()).hexdigest())
    if not pairing or pairing.expires_at < datetime.utcnow():
        raise HTTPException(404, "配对码不存在或已过期，请回到本地执行器重新开始")
    if pairing.agent_id:
        return {"status": "completed"}
    agent, raw_token = create_hub_agent(HubAgentRegisterInput(name=pairing.name, platform=pairing.platform), user, db)
    pairing.agent_id, pairing.token_encrypted = agent.id, encrypt_secret(raw_token)
    db.commit()
    return {"status": "completed", "agent_name": agent.name}


@app.get("/hub-agent/pairings/{code}")
def poll_hub_agent_pairing(code: str, db: Session = Depends(get_db)):
    pairing = db.get(HubAgentPairing, hashlib.sha256(code.encode()).hexdigest())
    if not pairing or pairing.expires_at < datetime.utcnow():
        raise HTTPException(404, "配对码不存在或已过期")
    if not pairing.agent_id or not pairing.token_encrypted:
        return {"status": "pending"}
    if pairing.delivered_at:
        raise HTTPException(410, "该配对码已被使用")
    token = decrypt_secret(pairing.token_encrypted)
    pairing.delivered_at = datetime.utcnow(); db.commit()
    return {"status": "completed", "agent_token": token}


@app.post("/hub-agents/{agent_id}/revoke")
def revoke_hub_agent(agent_id: int, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    agent = db.get(HubAgent, agent_id)
    if not agent or agent.company_id != user.company_id:
        raise HTTPException(404, "Hub 执行器不存在")
    if db.scalar(select(HubUploadTask.id).where(HubUploadTask.agent_id == agent.id, HubUploadTask.status.in_(["queued", "running"])).limit(1)):
        raise HTTPException(400, "该执行器仍有活动任务，无法停用")
    agent.is_active = False; db.commit()
    return {"id": agent.id, "revoked": True}


@app.put("/shops/{shop_id}/hubstudio-binding")
def update_hubstudio_shop_binding(shop_id: int, payload: HubShopBindingUpdate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    raise HTTPException(410, "不再手工绑定店铺，请在本地执行器同步环境")


def mask_api_key(api_key: str) -> str:
    """生成仅供管理员辨认密钥的脱敏预览，不向前端返回原文。"""
    if len(api_key) <= 11:
        return f"{api_key[:3]}...{api_key[-2:]}"
    return f"{api_key[:6]}...{api_key[-5:]}"


def company_operator_group(db: Session, company_id: int, group_id: int, *, lock: bool = False) -> OperatorGroup:
    statement = select(OperatorGroup).where(OperatorGroup.id == group_id, OperatorGroup.company_id == company_id)
    group = db.scalar(statement.with_for_update() if lock else statement)
    if not group:
        raise HTTPException(404, "运营组不存在")
    return group


@app.get("/operator-groups")
def list_operator_groups(user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    groups = db.scalars(select(OperatorGroup).where(OperatorGroup.company_id == user.company_id).order_by(OperatorGroup.id)).all()
    return [serialize_record(group) for group in groups]


@app.post("/operator-groups")
def create_operator_group(payload: OperatorGroupCreate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    leader = db.scalar(select(User).where(User.id == payload.leader_user_id).with_for_update())
    if not leader or leader.company_id != user.company_id or leader.role != Role.MEMBER or not leader.is_active:
        raise HTTPException(400, "请选择本公司已启用的普通运营担任组长")
    if db.scalar(select(OperatorGroup.id).where(OperatorGroup.company_id == user.company_id, OperatorGroup.name == payload.name)):
        raise HTTPException(400, "本公司已有同名运营组")
    try:
        group = OperatorGroup(company_id=user.company_id, name=payload.name, leader_user_id=leader.id)
        db.add(group)
        db.flush()
        leader.group_id = group.id
        leader.role = Role.TEAM_LEADER
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(400, "本公司已有同名运营组")
    db.refresh(group)
    return serialize_record(group)


@app.patch("/operator-groups/{group_id}")
def rename_operator_group(group_id: int, payload: OperatorGroupUpdate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    group = company_operator_group(db, user.company_id, group_id, lock=True)
    group.name = payload.name
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(400, "本公司已有同名运营组")
    db.refresh(group)
    return serialize_record(group)


@app.delete("/operator-groups/{group_id}")
def delete_operator_group(group_id: int, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    group = company_operator_group(db, user.company_id, group_id, lock=True)
    members = db.scalars(select(User).where(User.company_id == user.company_id, User.group_id == group.id).with_for_update()).all()
    for member in members:
        member.group_id = None
        member.role = Role.MEMBER
    db.delete(group)
    db.commit()
    return {"deleted": True, "affected_members": len(members)}


@app.get("/members")
def list_members(user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    members = db.scalars(
        select(User).where(
            User.company_id == user.company_id,
            User.role.in_(CREATIVE_ROLES),
        ).order_by(User.role, User.id.desc())
    ).all()
    member_ids = [member.id for member in members]
    credential_rows = db.scalars(select(UserAIProviderCredential).where(
        UserAIProviderCredential.company_id == user.company_id,
        UserAIProviderCredential.user_id.in_(member_ids),
    )).all() if member_ids else []
    configured = {
        (row.user_id, row.provider)
        for row in credential_rows
    }
    credential_previews = {
        (row.user_id, row.provider): mask_api_key(decrypt_secret(row.secret_encrypted))
        for row in credential_rows
    }
    enabled_providers = db.scalars(
        select(AIProviderSetting).where(AIProviderSetting.enabled.is_(True)).order_by(AIProviderSetting.provider)
    ).all()
    return [
        UserOut.model_validate(member).model_dump() | {
            "grsai_storage_mode": member.grsai_storage_mode,
            "grsai_storage_id": member.grsai_storage_id,
            "ai_provider_credentials": {
                provider.provider: (member.id, provider.credential_provider) in configured
                for provider in enabled_providers
            } | {"deepseek": (member.id, "deepseek") in configured},
            "ai_provider_credential_previews": {
                provider.provider: credential_previews.get((member.id, provider.credential_provider))
                for provider in enabled_providers
                if (member.id, provider.credential_provider) in configured
            } | ({"deepseek": credential_previews[(member.id, "deepseek")]} if (member.id, "deepseek") in configured else {})
        }
        for member in members
    ]


@app.post("/members", response_model=UserOut)
def create_member(payload: MemberCreate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    from .supply_common import lock_company
    lock_company(db, user.company_id)
    email = str(payload.email).lower()
    if db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(400, "该邮箱已被使用")
    if payload.user_code and user_code_in_use(db, user.company_id, payload.user_code):
        raise HTTPException(400, "该用户代码已被使用")
    if payload.role == Role.TEAM_LEADER and payload.group_id is None:
        raise HTTPException(400, "运营组长必须选择运营组")
    if payload.role in DESIGN_ROLES and payload.group_id is not None:
        raise HTTPException(400, "美工不能加入运营组")
    if payload.role not in DESIGN_ROLES and payload.design_group_id is not None:
        raise HTTPException(400, "运营成员不能加入美工组")
    group = company_operator_group(db, user.company_id, payload.group_id, lock=True) if payload.group_id else None
    member = User(company_id=user.company_id, email=email, name=payload.name.strip(), user_code=payload.user_code,
                  password_hash=hash_password(payload.password), role=payload.role, group_id=payload.group_id)
    db.add(member)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        if "user_code" in str(exc.orig).lower():
            raise HTTPException(400, "该用户代码已被使用") from exc
        if "email" in str(exc.orig).lower():
            raise HTTPException(400, "该邮箱已被使用") from exc
        raise
    apply_design_membership(db, member, payload.role, payload.design_group_id, True)
    if group and payload.role == Role.TEAM_LEADER:
        old_leader = db.get(User, group.leader_user_id)
        old_leader.role = Role.MEMBER
        group.leader_user_id = member.id
    commit_user_code_change(db); db.refresh(member)
    return member


@app.put("/members/{member_id}", response_model=UserOut)
def update_member(member_id: int, payload: MemberUpdate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    from .supply_common import lock_company
    lock_company(db, user.company_id)
    target_group = company_operator_group(db, user.company_id, payload.group_id, lock=True) if payload.group_id else None
    member = db.scalar(select(User).where(User.id == member_id).with_for_update())
    if not member or member.company_id != user.company_id or member.role not in (*OPERATOR_ROLES, *DESIGN_ROLES):
        raise HTTPException(404, "成员不存在")
    target_group_id = payload.group_id if "group_id" in payload.model_fields_set else member.group_id
    target_role = payload.role if payload.role is not None else member.role
    if target_role in DESIGN_ROLES and target_group_id is not None:
        if "group_id" in payload.model_fields_set:
            raise HTTPException(400, "美工不能加入运营组")
        target_group_id = None
    design_group_id = payload.design_group_id if "design_group_id" in payload.model_fields_set else (member.design_group_id if target_role in DESIGN_ROLES else None)
    apply_design_membership(db, member, target_role, design_group_id, member.is_active if payload.is_active is None else payload.is_active)
    if target_role == Role.TEAM_LEADER and target_group_id is None:
        raise HTTPException(400, "运营组长必须选择运营组")
    if target_role == Role.TEAM_LEADER and member.role != Role.TEAM_LEADER and target_group is None:
        raise HTTPException(400, "任命运营组长时必须指定运营组")
    if member.role == Role.TEAM_LEADER and (target_role != Role.TEAM_LEADER or target_group_id != member.group_id):
        raise HTTPException(400, "请先为原运营组更换组长")
    if target_role == Role.TEAM_LEADER and not (member.is_active if payload.is_active is None else payload.is_active):
        raise HTTPException(400, "停用成员不能担任运营组长")
    if target_role == Role.TEAM_LEADER and member.role != Role.TEAM_LEADER:
        old_leader = db.get(User, target_group.leader_user_id)
        old_leader.role = Role.MEMBER
        target_group.leader_user_id = member.id
    member.role = target_role
    member.group_id = target_group_id
    if payload.email is not None:
        email = str(payload.email).lower()
        duplicate = db.scalar(select(User.id).where(User.email == email, User.id != member.id))
        if duplicate:
            raise HTTPException(400, "该邮箱已被使用")
        member.email = email
    if payload.name is not None:
        member.name = payload.name.strip()
    if "user_code" in payload.model_fields_set:
        if not payload.user_code:
            raise HTTPException(400, "用户代码不能为空")
        if payload.user_code and user_code_in_use(db, user.company_id, payload.user_code, member.id):
            raise HTTPException(400, "该用户代码已被使用")
        member.user_code = payload.user_code
    if payload.password is not None:
        member.password_hash = hash_password(payload.password)
    if payload.is_active is not None:
        member.is_active = payload.is_active
    commit_user_code_change(db); db.refresh(member)
    return member


def get_company_credential_user(db: Session, user: User, member_id: int) -> User:
    member = db.get(User, member_id)
    if not member or member.company_id != user.company_id or member.role not in CREATIVE_ROLES:
        raise HTTPException(404, "公司用户不存在")
    return member


@app.put("/members/{member_id}/ai-provider-credentials/{provider}")
def update_member_ai_provider_credential(
    member_id: int,
    provider: str,
    payload: AIProviderCredentialUpdate,
    user: User = Depends(require_roles(Role.COMPANY_ADMIN)),
    db: Session = Depends(get_db),
):
    """公司管理员为本公司成员保存独立模型密钥；接口永不返回密钥内容。"""
    member = get_company_credential_user(db, user, member_id)
    setting = db.get(AIProviderSetting, provider)
    if provider != "deepseek" and (not setting or not setting.enabled):
        raise HTTPException(400, "模型平台不存在或未启用")
    if not provider_supports_user_credentials(provider):
        raise HTTPException(400, "该模型平台不支持独立密钥")
    credential_provider = "deepseek" if provider == "deepseek" else setting.credential_provider
    credential = db.scalar(select(UserAIProviderCredential).where(
        UserAIProviderCredential.company_id == user.company_id,
        UserAIProviderCredential.user_id == member.id,
        UserAIProviderCredential.provider == credential_provider,
    ))
    if credential:
        credential.secret_encrypted = encrypt_secret(payload.api_key)
        credential.updated_at = datetime.utcnow()
    else:
        credential = UserAIProviderCredential(
            company_id=user.company_id,
            user_id=member.id,
            provider=credential_provider,
            secret_encrypted=encrypt_secret(payload.api_key),
        )
        db.add(credential)
    db.commit()
    return {"member_id": member.id, "provider": provider, "configured": True}


@app.delete("/members/{member_id}/ai-provider-credentials/{provider}")
def delete_member_ai_provider_credential(
    member_id: int,
    provider: str,
    user: User = Depends(require_roles(Role.COMPANY_ADMIN)),
    db: Session = Depends(get_db),
):
    member = get_company_credential_user(db, user, member_id)
    setting = db.get(AIProviderSetting, provider)
    credential = db.scalar(select(UserAIProviderCredential).where(
        UserAIProviderCredential.company_id == user.company_id,
        UserAIProviderCredential.user_id == member.id,
        UserAIProviderCredential.provider == (setting.credential_provider if setting else provider),
    ))
    if credential:
        db.delete(credential)
        db.commit()
    return {"member_id": member.id, "provider": provider, "configured": False}


@app.post("/miaoshou/shops")
async def list_miaoshou_shops(payload: MiaoshouShopQuery, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    company = db.get(Company, user.company_id)
    if not company or not company.miaoshou_app_id or not company.miaoshou_secret_encrypted:
        raise HTTPException(400, "尚未配置妙手 API Key，请先在妙手管理的店铺管理中完成配置")

    body = {"platform": "tiktok", "pageNo": payload.page_no, "pageSize": payload.page_size}
    if payload.site:
        body["site"] = payload.site.strip().upper()
    path = "/open/v1/product/shop/shop/get_shop_list"
    timestamp = str(int(time.time()))
    app_key = company.miaoshou_app_id
    app_secret = decrypt_secret(company.miaoshou_secret_encrypted)
    body_json = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    signature = miaoshou_request_signature(app_secret, path, timestamp, app_key, body_json)
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                f"https://openapi-erp.91miaoshou.com{path}", content=body_json.encode(), headers={
                    "Content-Type": "application/json", "x-app-key": app_key, "x-timestamp": timestamp, "x-sign": signature,
                },
            )
        response.raise_for_status()
        result = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, f"妙手店铺接口调用失败：{exc}") from exc
    if result.get("code") != "success" and result.get("result") != "success":
        raise HTTPException(400, result.get("message") or result.get("code") or "妙手店铺接口返回失败")
    data = result.get("data") or {"shopList": []}
    synced_count = 0
    for item in data.get("shopList") or []:
        external_shop_id = str(item.get("shopId") or "").strip()
        if not external_shop_id:
            continue
        shop = db.scalar(select(Shop).where(
            Shop.company_id == user.company_id, Shop.external_shop_id == external_shop_id, Shop.shop_type == "cross_border"
        ))
        if not shop:
            # 先读再写不能消除并发请求间的竞争；复合唯一键是最终裁决。
            # 用保存点吸收竞争插入的唯一键冲突，随后读取已由另一请求创建的店铺。
            candidate = Shop(
                company_id=user.company_id,
                external_shop_id=external_shop_id,
                name=external_shop_id,
                shop_type="cross_border",
            )
            try:
                with db.begin_nested():
                    db.add(candidate)
                    db.flush()
                shop = candidate
            except IntegrityError:
                shop = db.scalar(select(Shop).where(
                    Shop.company_id == user.company_id,
                    Shop.external_shop_id == external_shop_id,
                    Shop.shop_type == "cross_border",
                ))
                if not shop:
                    raise
        shop.name = str(item.get("platformShopName") or item.get("shopNick") or external_shop_id).strip()[:120]
        shop.nickname = str(item.get("shopNick") or "").strip()[:120] or None
        shop.platform = str(item.get("platform") or "").strip()[:40] or None
        shop.region = str(item.get("siteName") or item.get("site") or "MY").strip()[:20]
        shop.auth_status = str(item.get("status") or "unknown").strip()[:30]
        shop.auth_expires_at = str(item.get("gmtExpire") or "").strip()[:50] or None
        synced_count += 1
    db.commit()
    data["synced_count"] = synced_count
    return data


@app.put("/miaoshou/account")
def update_miaoshou_account(
    payload: MiaoshouAccountUpdate,
    user: User = Depends(require_roles(Role.COMPANY_ADMIN)),
    db: Session = Depends(get_db),
):
    """公司管理员配置本公司的妙手凭据；接口永不返回密钥内容。"""
    company = db.get(Company, user.company_id)
    if not company:
        raise HTTPException(404, "公司不存在")
    company.miaoshou_app_id = payload.app_id
    company.miaoshou_secret_encrypted = encrypt_secret(payload.app_secret)
    db.commit()
    return {"company_id": company.id, "configured": True}


@app.get("/template-groups")
def list_template_groups(user: User = Depends(creative_user), db: Session = Depends(get_db)):
    stmt = select(TemplateGroup).where(or_(TemplateGroup.is_platform.is_(True), TemplateGroup.company_id == user.company_id)).order_by(TemplateGroup.is_platform.desc(), TemplateGroup.name)
    if user.role == Role.DESIGNER:
        stmt = stmt.where(TemplateGroup.id.in_(select(ProductTemplate.group_id).where(ProductTemplate.id.in_(visible_template_ids(user)))))
    return db.scalars(stmt).all()


@app.post("/template-groups")
def create_template_group(payload: TemplateGroupCreate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    exists = db.scalar(select(TemplateGroup).where(TemplateGroup.company_id == user.company_id, TemplateGroup.name == payload.name))
    if exists:
        raise HTTPException(400, "该模板分类已存在")
    group = TemplateGroup(company_id=user.company_id, name=payload.name)
    db.add(group); db.commit(); db.refresh(group)
    return group


@app.delete("/template-groups/{group_id}")
def delete_template_group(group_id: int, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    group = db.get(TemplateGroup, group_id)
    if not group or group.company_id != user.company_id or group.is_platform:
        raise HTTPException(404, "模板分类不存在或不可删除")
    if db.scalar(select(ProductTemplate.id).where(ProductTemplate.group_id == group.id).limit(1)) is not None:
        raise HTTPException(400, "该模板分类包含模板，无法删除")
    db.delete(group)
    db.commit()
    return {"id": group_id}


@app.get("/templates")
def list_templates(group_id: int | None = None, q: str | None = None, user: User = Depends(creative_user), db: Session = Depends(get_db)):
    filters = [ProductTemplate.is_platform.is_(True)]
    if user.company_id:
        filters.append(ProductTemplate.company_id == user.company_id)
    stmt = select(ProductTemplate).where(or_(*filters), ProductTemplate.id.in_(visible_template_ids(user)))
    if group_id is not None:
        stmt = stmt.where(ProductTemplate.group_id == group_id)
    if q:
        stmt = stmt.where(ProductTemplate.name.contains(q.strip()))
    public_ids = set(db.scalars(public_template_ids(user.company_id)))
    design_notes = dict(db.execute(select(DesignTemplateVisibility.template_id, DesignTemplateVisibility.note)
        .where(DesignTemplateVisibility.company_id == user.company_id)).all()) if user.role in DESIGN_ROLES else {}
    return [serialize_template(template) | {"design_public": template.id in public_ids}
            | ({"design_note": design_notes.get(template.id) or ""} if user.role in DESIGN_ROLES else {})
            for template in db.scalars(stmt.order_by(ProductTemplate.is_platform.desc(), ProductTemplate.id.desc())).all()]


@app.get("/product-library/import-template")
def download_product_library_template(user: User = Depends(require_roles(Role.COMPANY_ADMIN))):
    path = Path(__file__).parent / "resources" / "product_library_import_template.xlsx"
    return Response(
        content=path.read_bytes(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote('产品库导入模版.xlsx')}"},
    )


def product_library_visible_member_ids(user: User):
    """普通运营仅本人；组长按当前组内成员决定可见店铺与素材。"""
    members = select(User.id).where(User.company_id == user.company_id, User.role.in_(OPERATOR_ROLES))
    if user.role == Role.TEAM_LEADER and user.group_id is not None:
        return members.where(User.group_id == user.group_id)
    return members.where(User.id == user.id)


def product_library_source_scope(user: User):
    if user.role == Role.COMPANY_ADMIN:
        return None
    return ProductLibrarySource.assigned_user_id.in_(product_library_visible_member_ids(user))


def product_library_ranking_scope(user: User, db: Session, group_id: int | None, member_id: int | None):
    if user.role == Role.MEMBER:
        if group_id is not None or member_id is not None:
            raise HTTPException(403, "无权使用组或成员筛选")
        return ProductLibrarySource.assigned_user_id == user.id
    if user.role == Role.TEAM_LEADER:
        if user.group_id is None or (group_id is not None and group_id != user.group_id):
            raise HTTPException(403, "无权查看该运营组")
        selected_group = user.group_id
    else:
        if group_id is None:
            if member_id is not None:
                raise HTTPException(400, "请先选择运营组")
            return None
        company_operator_group(db, user.company_id, group_id)
        selected_group = group_id
    if member_id is not None:
        member = db.scalar(select(User).where(User.id == member_id, User.company_id == user.company_id,
                                              User.group_id == selected_group, User.role.in_(OPERATOR_ROLES)))
        if member is None:
            raise HTTPException(403, "成员不在可查看的运营组内")
        return ProductLibrarySource.assigned_user_id == member_id
    return ProductLibrarySource.assigned_user_id.in_(select(User.id).where(
        User.company_id == user.company_id, User.group_id == selected_group, User.role.in_(OPERATOR_ROLES)))


@app.get("/product-library/shops")
def list_product_library_shops(user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    rows = db.execute(select(ProductLibrarySource, User.name).outerjoin(
        User, (User.id == ProductLibrarySource.assigned_user_id) & (User.company_id == user.company_id))
        .where(ProductLibrarySource.company_id == user.company_id)
        .order_by(ProductLibrarySource.platform, ProductLibrarySource.site, ProductLibrarySource.shop_name)).all()
    return [{"id": source.id, "platform": source.platform, "site": source.site,
             "shop_name": source.shop_name, "assigned_user_id": source.assigned_user_id,
             "assigned_user_name": name} for source, name in rows]


@app.put("/product-library/shops/{source_id}/assignment")
def assign_product_library_shop(source_id: int, payload: ProductLibraryShopAssignment,
                                user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    source = db.scalar(select(ProductLibrarySource).where(ProductLibrarySource.id == source_id,
                    ProductLibrarySource.company_id == user.company_id).with_for_update())
    if source is None:
        raise HTTPException(404, "产品库店铺不存在")
    if payload.assigned_user_id is not None:
        assignee = db.scalar(select(User).where(User.id == payload.assigned_user_id,
            User.company_id == user.company_id, User.role.in_(OPERATOR_ROLES), User.is_active.is_(True)))
        if assignee is None:
            raise HTTPException(400, "请选择本公司已启用的运营成员")
    source.assigned_user_id = payload.assigned_user_id
    db.commit()
    return {"id": source.id, "assigned_user_id": source.assigned_user_id}


@app.get("/product-library/ranking-scope-options")
def product_library_ranking_scope_options(
    user: User = Depends(require_roles(Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER)),
    db: Session = Depends(get_db),
):
    if user.role == Role.MEMBER:
        return {"groups": [], "members": []}
    groups = db.scalars(select(OperatorGroup).where(OperatorGroup.company_id == user.company_id,
        *([OperatorGroup.id == user.group_id] if user.role == Role.TEAM_LEADER else [])).order_by(OperatorGroup.id)).all()
    group_ids = [group.id for group in groups]
    members = db.scalars(select(User).where(User.company_id == user.company_id, User.group_id.in_(group_ids),
        User.role.in_(OPERATOR_ROLES)).order_by(User.id)).all() if group_ids else []
    return {"groups": [{"id": group.id, "name": group.name} for group in groups],
            "members": [{"id": member.id, "name": member.name, "group_id": member.group_id,
                         "role": member.role.value} for member in members]}


@app.get("/product-library/filters")
def product_library_filters(user: User = Depends(require_roles(Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER)), db: Session = Depends(get_db)):
    conditions = [ProductLibrarySource.company_id == user.company_id]
    scope = product_library_source_scope(user)
    if scope is not None:
        conditions.append(scope)
    rows = db.execute(select(ProductLibrarySource, User.name).outerjoin(
        User, (User.id == ProductLibrarySource.assigned_user_id) & (User.company_id == user.company_id))
        .where(*conditions)).all()
    sources = [source for source, _ in rows]
    visible_skus = select(ProductLibraryProduct.sku).join(ProductLibrarySource,
        ProductLibrarySource.id == ProductLibraryProduct.source_id).where(*product_library_statistics_scope(user))
    creators = db.execute(select(User.id, User.name).join(MaterialAsset,
        (MaterialAsset.claimed_by == User.id) & (MaterialAsset.company_id == user.company_id))
        .where(User.company_id == user.company_id, MaterialAsset.sku.in_(visible_skus))
        .distinct().order_by(User.id)).all()
    return {
        "creators": [{"id": creator_id, "name": name} for creator_id, name in creators],
        "platforms": sorted({source.platform for source in sources}),
        "sites": sorted({source.site for source in sources}),
        "shop_names": sorted({source.shop_name for source in sources}),
        "shops": [{"id": source.id, "label": f"{source.platform}-{source.site}-{source.shop_name}-{assignee_name or '未分配'}"}
                  for source, assignee_name in sorted(rows, key=lambda row: (row[0].platform, row[0].site, row[0].shop_name, row[0].id))],
    }


def product_library_material_details(db: Session, company_id: int, skus: list[str]) -> dict[str, dict]:
    """仅从本公司素材库按完整 SKU 读取创建人和创建时间。"""
    if not skus:
        return {}
    rows = db.execute(select(MaterialAsset.sku, User.name, MaterialAsset.created_at)
        .select_from(MaterialAsset)
        .outerjoin(User, (User.id == MaterialAsset.claimed_by) & (User.company_id == company_id))
        .where(MaterialAsset.company_id == company_id, MaterialAsset.sku.in_(set(skus)))).all()
    return {sku: {"material_created_by_name": name, "material_created_at": timestamp_ms(created_at)}
            for sku, name, created_at in rows}


def stagnant_material_cutoff() -> datetime:
    """素材入库时间按 UTC 保存；严格超过 90 个完整的 24 小时。"""
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=90)


@app.get("/product-library/stagnant")
def list_stagnant_materials(
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=1000),
    creator_id: int | None = Query(None, ge=1),
    user: User = Depends(require_roles(Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER)), db: Session = Depends(get_db),
):
    # 先按公司和完整 SKU 定位产品，再用产品 ID 索引判断是否关联过订单。
    linked_order = select(ProductLibraryOrderProduct.id).where(
        ProductLibraryOrderProduct.product_id == ProductLibraryProduct.id,
    ).exists()
    has_order = select(ProductLibraryProduct.id).where(
        ProductLibraryProduct.company_id == user.company_id,
        ProductLibraryProduct.sku == MaterialAsset.sku,
        linked_order,
    ).correlate(MaterialAsset).exists()
    conditions = [
        MaterialAsset.company_id == user.company_id,
        MaterialAsset.created_at < stagnant_material_cutoff(),
        MaterialAsset.sku.is_not(None), MaterialAsset.sku != "",
        ~has_order,
    ]
    if is_operator(user):
        conditions.append(MaterialAsset.claimed_by.in_(product_library_visible_member_ids(user)))
    elif creator_id is not None:
        conditions.append(MaterialAsset.claimed_by == creator_id)
    total = db.scalar(select(func.count(MaterialAsset.id)).where(*conditions)) or 0
    page = min(page, max(1, (total + page_size - 1) // page_size))
    rows = db.execute(select(MaterialAsset, ProductTemplate.name, User.name)
        .outerjoin(ProductTemplate, ProductTemplate.id == MaterialAsset.template_id)
        .outerjoin(User, (User.id == MaterialAsset.claimed_by) & (User.company_id == user.company_id))
        .where(*conditions)
        .order_by(MaterialAsset.created_at.asc(), MaterialAsset.id.asc())
        .offset((page - 1) * page_size).limit(page_size)).all()
    return {"total": total, "page": page, "page_size": page_size, "items": [
        {"id": asset.id, "source_type": "material", "template_id": asset.template_id, "title": "", "image_url": asset.url, "sku": asset.sku,
         "template": template_name or ("未设置模板" if asset.template_id is None else "历史模板已删除"),
         "created_by_id": asset.claimed_by, "created_by_name": creator_name or "历史记录缺失",
         "created_at": timestamp_ms(asset.created_at)}
        for asset, template_name, creator_name in rows
    ]}


def new_images_window() -> tuple[datetime, datetime]:
    """按素材库 UTC 创建时间读取最近五个完整的 24 小时。"""
    end = datetime.now(timezone.utc).replace(tzinfo=None)
    return end - timedelta(days=5), end


@app.get("/product-library/new-images")
def list_new_images(
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=1000),
    creator_id: int | None = Query(None, ge=1),
    usage_status: Literal["all", "unused", "used"] = "all",
    user: User = Depends(require_roles(Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER)), db: Session = Depends(get_db),
):
    start, end = new_images_window()
    conditions = [
        MaterialAsset.company_id == user.company_id,
        MaterialAsset.created_at >= start,
        MaterialAsset.created_at <= end,
    ]
    if is_operator(user):
        conditions.append(MaterialAsset.claimed_by.in_(product_library_visible_member_ids(user)))
    elif creator_id is not None:
        conditions.append(MaterialAsset.claimed_by == creator_id)
    if usage_status != "all":
        conditions.append(MaterialAsset.usage_status == usage_status)
    total = db.scalar(select(func.count(MaterialAsset.id)).where(*conditions)) or 0
    page = min(page, max(1, (total + page_size - 1) // page_size))
    rows = db.execute(select(MaterialAsset, ProductTemplate.name, User.name)
        .outerjoin(ProductTemplate, ProductTemplate.id == MaterialAsset.template_id)
        .outerjoin(User, (User.id == MaterialAsset.claimed_by) & (User.company_id == user.company_id))
        .where(*conditions)
        .order_by(MaterialAsset.created_at.desc(), MaterialAsset.id.desc())
        .offset((page - 1) * page_size).limit(page_size)).all()
    return {"total": total, "page": page, "page_size": page_size, "items": [
        {"id": asset.id, "source_type": "material", "template_id": asset.template_id, "title": "", "image_url": asset.url, "sku": asset.sku,
         "template": template_name or ("未设置模板" if asset.template_id is None else "历史模板已删除"),
         "created_by_id": asset.claimed_by, "created_by_name": creator_name or "历史记录缺失",
         "created_at": timestamp_ms(asset.created_at), "usage_status": asset.usage_status}
        for asset, template_name, creator_name in rows
    ]}


@app.get("/product-library/rankings")
def list_product_library_rankings(
    category: Literal["top7", "top15", "top30", "potential", "hot", "booming"],
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=1000),
    source_ids: Annotated[list[int] | None, Query()] = None,
    creator_id: Annotated[int | None, Query(ge=1)] = None,
    user: User = Depends(require_roles(Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER)), db: Session = Depends(get_db),
):
    snapshot = db.scalar(select(ProductLibraryDailySnapshot).where(
        ProductLibraryDailySnapshot.company_id == user.company_id,
        ProductLibraryDailySnapshot.is_complete.is_(True),
    ).order_by(ProductLibraryDailySnapshot.snapshot_date.desc()).limit(1))
    if snapshot is None:
        return {"snapshot_date": None, "through_date": None, "total": 0,
                "page": page, "page_size": page_size, "items": []}
    conditions = product_library_statistics_scope(user, source_ids, creator_id)
    result = sku_statistics(db, conditions, order_facts(snapshot, category),
                            page=page, page_size=page_size, category=category)
    details = product_library_material_details(db, user.company_id, [item["sku"] for item in result["items"]])
    for item in result["items"]:
        item.update(details.get(item["sku"], {"material_created_by_name": None, "material_created_at": None}))
    return {**result, "snapshot_date": snapshot.snapshot_date.isoformat(),
            "through_date": (snapshot.snapshot_date - timedelta(days=1)).isoformat()}


@app.get("/product-library/rankings/refresh/status")
def product_library_ranking_task_status(
    user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db),
):
    return task_payload(db.get(ProductLibraryRankingTask, user.company_id))


@app.post("/product-library/rankings/refresh", status_code=202)
def refresh_product_library_rankings(
    user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db),
):
    try:
        return enqueue_ranking_task(db, user.company_id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(404, str(exc)) from exc


def product_library_statistics_scope(user, source_ids=None, creator_id=None):
    conditions = [ProductLibraryProduct.company_id == user.company_id,
                  ProductLibrarySource.company_id == user.company_id]
    scope = product_library_source_scope(user)
    if scope is not None:
        conditions.append(scope)
    if isinstance(source_ids, list) and source_ids:
        conditions.append(ProductLibrarySource.id.in_(source_ids))
    if creator_id is not None:
        conditions.append(ProductLibraryProduct.sku.in_(select(MaterialAsset.sku).where(
            MaterialAsset.company_id == user.company_id, MaterialAsset.claimed_by == creator_id,
        )))
    return conditions


@app.get("/product-library")
def list_product_library(
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=2000),
    platform: str | None = None, site: str | None = None, shop_name: str | None = None, sku: str | None = None,
    template_id: int | None = Query(None, ge=1), unmatched: bool = False,
    source_ids: Annotated[list[int] | None, Query()] = None,
    creator_id: Annotated[int | None, Query(ge=1)] = None,
    user: User = Depends(require_roles(Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER)), db: Session = Depends(get_db),
):
    if template_id is not None and unmatched:
        raise HTTPException(400, "模版筛选条件不能同时选择已匹配和未匹配")
    conditions = product_library_statistics_scope(user, source_ids, creator_id)
    for value, column in ((platform, ProductLibrarySource.platform), (site, ProductLibrarySource.site),
                          (shop_name, ProductLibrarySource.shop_name)):
        if value:
            conditions.append(column == value)
    if sku and sku.strip():
        prefix = sku.strip()
        sku_prefix = func.substr(ProductLibraryProduct.sku, 1, len(prefix))
        # MySQL 默认排序规则可能忽略大小写；截取前缀后按二进制规则比较。
        if db.get_bind().dialect.name in {"mysql", "mariadb"}:
            sku_prefix = sku_prefix.collate("utf8mb4_bin")
        conditions.append(sku_prefix == prefix)
    if template_id is not None:
        conditions.append(ProductLibraryProduct.template_id == template_id)
    elif unmatched:
        conditions.append(ProductTemplate.id.is_(None))
    facts = order_facts()
    result = sku_statistics(db, conditions, facts, page=page, page_size=page_size)
    details = product_library_material_details(db, user.company_id, [item["sku"] for item in result["items"]])
    for item in result["items"]:
        item.update(details.get(item["sku"], {"material_created_by_name": None, "material_created_at": None}))
    return result


@app.get("/product-library/{product_id}/orders")
def list_product_library_orders(
    product_id: int, page: int = Query(1, ge=1),
    source_ids: Annotated[list[int] | None, Query()] = None,
    page_size: Annotated[int, Query(ge=1, le=1000)] = 20,
    category: Literal["top7", "top15", "top30", "potential", "hot", "booming"] | None = None,
    snapshot_date: str | None = None,
    user: User = Depends(require_roles(Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER)), db: Session = Depends(get_db),
):
    conditions = product_library_statistics_scope(user, source_ids)
    product = db.scalar(select(ProductLibraryProduct).join(ProductLibrarySource,
        ProductLibrarySource.id == ProductLibraryProduct.source_id).where(*conditions, ProductLibraryProduct.id == product_id))
    if product is None:
        raise HTTPException(404, "产品不存在或无权查看")
    snapshot = None
    if category is not None:
        snapshot_conditions = [ProductLibraryDailySnapshot.company_id == user.company_id,
                               ProductLibraryDailySnapshot.is_complete.is_(True)]
        if snapshot_date:
            try:
                selected_date = datetime.strptime(snapshot_date, "%Y-%m-%d").date()
            except ValueError as exc:
                raise HTTPException(400, "统计日期格式无效") from exc
            snapshot_conditions.append(ProductLibraryDailySnapshot.snapshot_date == selected_date)
        snapshot = db.scalar(select(ProductLibraryDailySnapshot).where(*snapshot_conditions)
            .order_by(ProductLibraryDailySnapshot.snapshot_date.desc()).limit(1))
        if snapshot is None:
            raise HTTPException(404, "榜单快照不存在，请刷新榜单")
    elif snapshot_date:
        raise HTTPException(400, "统计日期需要指定榜单分类")
    facts = order_facts(snapshot, category)
    query = select(facts.c.order_id, facts.c.ordered_at, facts.c.order_number,
        ProductLibrarySource.shop_name, ProductLibraryProduct.external_product_id.label("product_id"),
        facts.c.quantity).select_from(facts).join(ProductLibraryProduct,
        ProductLibraryProduct.id == facts.c.product_id).join(ProductLibrarySource,
        ProductLibrarySource.id == ProductLibraryProduct.source_id).where(
        *conditions, ProductLibraryProduct.sku == product.sku)
    if snapshot is None:
        query = query.where(facts.c.company_id == user.company_id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    order_count = db.scalar(select(func.count(func.distinct(query.subquery().c.order_id)))) or 0
    orders = db.execute(query.order_by(facts.c.ordered_at.desc(), facts.c.order_id.desc(), facts.c.product_id.asc())
        .offset((page - 1) * page_size).limit(page_size)).mappings().all()
    return {"total": total, "order_count": order_count, "page": page, "page_size": page_size, "items": [
        {"ordered_at": timestamp_ms(order["ordered_at"]), "order_number": order["order_number"],
         "shop_name": order["shop_name"], "product_id": order["product_id"], "quantity": order["quantity"]}
        for order in orders]}


@app.post("/product-library/templates/batch")
def set_product_library_templates(
    payload: ProductLibraryBatchTemplateInput,
    user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db),
):
    from .supply_common import lock_company
    lock_company(db, user.company_id)
    if len(set(payload.product_ids)) != len(payload.product_ids):
        raise HTTPException(400, "产品不能重复选择")
    if len(set(payload.material_asset_ids)) != len(payload.material_asset_ids):
        raise HTTPException(400, "素材不能重复选择")
    template = db.get(ProductTemplate, payload.template_id)
    if not template or not (template.is_platform or template.company_id == user.company_id):
        raise HTTPException(404, "模版不存在或无权使用")
    products = db.scalars(select(ProductLibraryProduct).where(
        ProductLibraryProduct.company_id == user.company_id,
        ProductLibraryProduct.id.in_(payload.product_ids),
    ).with_for_update()).all()
    if len(products) != len(payload.product_ids):
        raise HTTPException(404, "包含不存在或无权设置的产品")
    assets = db.scalars(select(MaterialAsset).where(
        MaterialAsset.company_id == user.company_id,
        MaterialAsset.id.in_(payload.material_asset_ids),
    ).with_for_update()).all()
    if len(assets) != len(payload.material_asset_ids):
        raise HTTPException(404, "包含不存在或无权设置的素材")
    selected_skus = {product.sku for product in products}
    all_products = db.scalars(select(ProductLibraryProduct).where(
        ProductLibraryProduct.company_id == user.company_id,
        ProductLibraryProduct.sku.in_(selected_skus)).with_for_update()).all()
    for product in all_products:
        product.template_id = template.id
    for asset in assets:
        if asset.template_id != template.id:
            asset.style_id = None
        asset.template_id = template.id
    db.commit()
    return {"updated": len(products) + len(assets), "template_id": template.id, "template": template.name}


@app.post("/product-library/import")
async def import_product_library(
    file: UploadFile = File(...),
    user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db),
):
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(400, "请上传 .xlsx 格式的订单表格")
    data = await file.read(30 * 1024 * 1024 + 1)
    if not data or len(data) > 30 * 1024 * 1024:
        raise HTTPException(400, "订单表格大小须在 30MB 以内")
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist()) > 150 * 1024 * 1024:
                raise ValueError("表格解压后内容超过 150MB")
        imported = parse_order_workbook(data)
    except (ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(400, str(exc)) from exc

    templates = db.scalars(select(ProductTemplate).where(or_(
        ProductTemplate.is_platform.is_(True), ProductTemplate.company_id == user.company_id,
    ))).all()
    templates.sort(key=lambda template: len(template.name or ""), reverse=True)
    sources: dict[tuple[str, str, str], ProductLibrarySource] = {
        (source.platform, source.site, source.shop_name): source
        for source in db.scalars(select(ProductLibrarySource).where(ProductLibrarySource.company_id == user.company_id))
    }
    created_shops = 0
    try:
        for item in imported:
            source_key = (item.platform, item.site, item.shop_name)
            if source_key not in sources:
                source = ProductLibrarySource(company_id=user.company_id, platform=item.platform, site=item.site, shop_name=item.shop_name)
                db.add(source); db.flush()
                sources[source_key] = source
                created_shops += 1
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "数据导入冲突，请重试") from exc
    product_keys = {
        (sources[(item.platform, item.site, item.shop_name)].id, item.external_product_id, item.sku)
        for item in imported
    }
    order_keys = {
        (sources[(item.platform, item.site, item.shop_name)].id, item.order_number)
        for item in imported
    }
    products: dict[tuple[int, str, str], ProductLibraryProduct] = {}
    orders: dict[tuple[int, str], ProductLibraryOrder] = {}
    product_key_list = list(product_keys)
    order_key_list = list(order_keys)
    for keys in (product_key_list[offset:offset + 200] for offset in range(0, len(product_key_list), 200)):
        products.update({(product.source_id, product.external_product_id, product.sku): product for product in db.scalars(
            select(ProductLibraryProduct).where(tuple_(
                ProductLibraryProduct.source_id, ProductLibraryProduct.external_product_id, ProductLibraryProduct.sku,
            ).in_(keys))
        )})
    for keys in (order_key_list[offset:offset + 200] for offset in range(0, len(order_key_list), 200)):
        orders.update({(order.source_id, order.order_number): order for order in db.scalars(
            select(ProductLibraryOrder).where(tuple_(ProductLibraryOrder.source_id, ProductLibraryOrder.order_number).in_(keys))
        )})
    sku_templates = {}
    imported_skus = list({item.sku for item in imported})
    for offset in range(0, len(imported_skus), 200):
        for existing_sku, existing_template in db.execute(select(ProductLibraryProduct.sku, ProductLibraryProduct.template_id)
            .where(ProductLibraryProduct.company_id == user.company_id,
                   ProductLibraryProduct.sku.in_(imported_skus[offset:offset + 200]))
            .order_by(ProductLibraryProduct.id)):
            sku_templates.setdefault(existing_sku, existing_template)
    quantities: dict[tuple[int, int, str], int] = {}
    created_products = 0
    created_product_ids: set[int] = set()
    updated_product_ids: set[int] = set()
    created_orders = 0
    try:
        for item in imported:
            source_key = (item.platform, item.site, item.shop_name)
            source = sources[source_key]
            product_key = (source.id, item.external_product_id, item.sku)
            product = products.get(product_key)
            if product is None:
                matched_template = next((template for template in templates if item.sku.upper().startswith(template.name.upper()) and len(item.sku) >= len(template.name) + 2), None)
                product = ProductLibraryProduct(
                    company_id=user.company_id, source_id=source.id, external_product_id=item.external_product_id,
                    sku=item.sku, template_id=sku_templates.setdefault(item.sku, matched_template.id if matched_template else None),
                    title=item.title, image_url=item.image_url,
                )
                db.add(product); db.flush()
                created_products += 1
                created_product_ids.add(product.id)
                products[product_key] = product
            if item.title and item.title != product.title:
                product.title = item.title
                if product.id not in created_product_ids:
                    updated_product_ids.add(product.id)
            if item.image_url and item.image_url != product.image_url:
                product.image_url = item.image_url
                if product.id not in created_product_ids:
                    updated_product_ids.add(product.id)
            order_key = (source.id, item.order_number)
            order = orders.get(order_key)
            if order is None:
                order = ProductLibraryOrder(
                    company_id=user.company_id, source_id=source.id,
                    order_number=item.order_number, ordered_at=item.ordered_at,
                )
                db.add(order); db.flush()
                created_orders += 1
                orders[order_key] = order
            if order.ordered_at != item.ordered_at:
                raise ValueError(f"第 {item.row_number} 行「下单时间」与同一订单编号的已有记录不一致")
            key = (order.id, product.id, item.platform_sku)
            if key in quantities and quantities[key] != item.quantity:
                raise ValueError(f"第 {item.row_number} 行同一订单、产品 ID 和平台 SKU 的数量冲突")
            quantities[key] = item.quantity
        links = {(order_id, product_id) for order_id, product_id, _ in quantities}
        existing_links = {}
        link_list = list(links)
        for offset in range(0, len(link_list), 200):
            existing_links.update({(link.order_id, link.product_id): link for link in db.scalars(select(
                ProductLibraryOrderProduct).where(tuple_(ProductLibraryOrderProduct.order_id,
                ProductLibraryOrderProduct.product_id).in_(link_list[offset:offset + 200])).with_for_update())})
        for order_id, product_id in links:
            if (order_id, product_id) not in existing_links:
                link = ProductLibraryOrderProduct(order_id=order_id, product_id=product_id, quantity=0)
                db.add(link)
                existing_links[(order_id, product_id)] = link
        db.flush()
        detail_by_key = {}
        link_ids = [link.id for link in existing_links.values()]
        for offset in range(0, len(link_ids), 200):
            detail_by_key.update({(detail.order_product_id, detail.platform_sku): detail
                for detail in db.scalars(select(ProductLibraryOrderSkuQuantity).where(
                    ProductLibraryOrderSkuQuantity.order_product_id.in_(link_ids[offset:offset + 200])))})
        for (order_id, product_id, platform_sku), quantity in quantities.items():
            link = existing_links[(order_id, product_id)]
            key = (link.id, platform_sku)
            detail = detail_by_key.get(key)
            if detail is None:
                detail = ProductLibraryOrderSkuQuantity(order_product_id=link.id, platform_sku=platform_sku, quantity=quantity)
                db.add(detail)
                detail_by_key[key] = detail
            else:
                detail.quantity = quantity
        totals = {}
        for detail in detail_by_key.values():
            totals[detail.order_product_id] = totals.get(detail.order_product_id, 0) + detail.quantity
        for link in existing_links.values():
            if totals[link.id] > 2147483647:
                raise ValueError("同一订单商品的总数量超过支持范围")
            link.quantity = totals[link.id]
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "数据导入冲突，请重试") from exc
    return {"created_shops": created_shops, "created_products": created_products, "updated_products": len(updated_product_ids), "created_orders": created_orders}


@app.post("/templates")
def create_template(payload: TemplateCreate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    data = payload.model_dump()
    data["cover_url"] = validate_template_image_url(data["cover_url"], user.company_id, None, db)
    data["size_chart_url"] = validate_template_image_url(data["size_chart_url"], user.company_id, None, db)
    template = ProductTemplate(company_id=user.company_id, **data)
    db.add(template); db.commit(); db.refresh(template)
    return serialize_template(template)


def get_company_template(db: Session, user: User, template_id: int) -> ProductTemplate:
    template = db.get(ProductTemplate, template_id)
    if not template or template.company_id != user.company_id or template.is_platform:
        raise HTTPException(404, "公司模板不存在或不可修改")
    return template


def get_usable_template(db: Session, user: User, template_id: int) -> ProductTemplate:
    template = db.get(ProductTemplate, template_id)
    if not template or db.scalar(select(ProductTemplate.id).where(ProductTemplate.id == template_id, ProductTemplate.id.in_(visible_template_ids(user)))) is None:
        raise HTTPException(404, "产品模板不存在")
    return template


def get_resource_owner(db: Session, user: User, requested_user_id: int | None) -> User:
    owner_id = requested_user_id or user.id
    if owner_id != user.id and user.role != Role.COMPANY_ADMIN:
        raise HTTPException(403, "只能管理自己的模板资源")
    owner = db.get(User, owner_id)
    if not owner or owner.company_id != user.company_id or owner.role not in CREATIVE_ROLES:
        raise HTTPException(404, "公司用户不存在")
    return owner


def commit_template_resource(db: Session, duplicate_message: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(400, duplicate_message) from exc


@app.get("/user-template-resources")
def list_user_template_resources(
    template_id: int | None = None,
    user_id: int | None = None,
    scope: Literal["own", "company"] = "own",
    white_image_status: Literal["active", "deleted"] = "active",
    user: User = Depends(creative_user),
    db: Session = Depends(get_db),
):
    if scope == "company":
        if user.role not in (Role.COMPANY_ADMIN, *DESIGN_ROLES):
            raise HTTPException(403, "仅公司管理员和美工可查看全部成员的模板资源")
        if user_id is not None:
            raise HTTPException(400, "全部成员范围不能同时指定成员")
        owner = None
    else:
        owner = get_resource_owner(db, user, user_id)
    white_image_query = select(UserTemplateWhiteImage).where(
        UserTemplateWhiteImage.company_id == user.company_id,
        UserTemplateWhiteImage.deleted_at.is_(None) if white_image_status == "active"
        else UserTemplateWhiteImage.deleted_at.is_not(None),
    )
    prompt_query = select(UserTemplatePrompt).where(
        UserTemplatePrompt.company_id == user.company_id,
    )
    if owner is not None:
        white_image_query = white_image_query.where(UserTemplateWhiteImage.user_id == owner.id)
        prompt_query = prompt_query.where(UserTemplatePrompt.user_id == owner.id)
    if user.role == Role.DESIGNER:
        white_image_query = white_image_query.where(UserTemplateWhiteImage.template_id.in_(visible_template_ids(user)))
        prompt_query = prompt_query.where(UserTemplatePrompt.template_id.in_(visible_template_ids(user)))
    if template_id is not None:
        template = get_usable_template(db, user, template_id)
        white_image_query = white_image_query.where(UserTemplateWhiteImage.template_id == template.id)
        prompt_query = prompt_query.where(UserTemplatePrompt.template_id == template.id)
    white_images = db.scalars(white_image_query.order_by(UserTemplateWhiteImage.id.desc())).all()
    prompts = db.scalars(prompt_query.order_by(UserTemplatePrompt.id.desc())).all()
    owner_ids = {item.user_id for item in [*white_images, *prompts]}
    owner_names = dict(db.execute(select(User.id, User.name).where(
        User.company_id == user.company_id, User.id.in_(owner_ids),
    )).all()) if owner_ids else {}
    return {
        "user_id": owner.id if owner is not None else None,
        "scope": scope,
        "white_image_status": white_image_status,
        "template_id": template_id,
        "white_images": [serialize_record(item) | {"user_name": owner_names.get(item.user_id, "历史成员")} for item in white_images],
        "prompts": [serialize_record(item) | {"user_name": owner_names.get(item.user_id, "历史成员")} for item in prompts],
    }


@app.post("/user-template-white-images")
def create_user_template_white_image(
    payload: UserTemplateWhiteImageCreate,
    user: User = Depends(creative_user),
    db: Session = Depends(get_db),
):
    template = get_usable_template(db, user, payload.template_id)
    owner = get_resource_owner(db, user, payload.user_id)
    from .supply_common import lock_company
    lock_company(db, user.company_id)
    count = db.scalar(select(func.count()).select_from(UserTemplateWhiteImage).where(
        UserTemplateWhiteImage.user_id == owner.id,
        UserTemplateWhiteImage.template_id == template.id,
        UserTemplateWhiteImage.deleted_at.is_(None),
    )) or 0
    if count >= 50:
        raise HTTPException(400, "每个模板最多保存 50 张白底图")
    if not registered_image_url(payload.image_url, user.company_id, db):
        raise HTTPException(400, "白底图必须通过当前公司的专用上传接口上传")
    item = UserTemplateWhiteImage(
        company_id=user.company_id, user_id=owner.id, template_id=template.id,
        name=payload.name, image_url=payload.image_url,
    )
    try:
        db.add(item)
        db.flush()
        style = style_for_white_image(db, item)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(400, "该模板下已有同名白底图") from exc
    return serialize_record(item) | {"style_id": style.id}


def get_managed_white_image(db: Session, user: User, item_id: int) -> UserTemplateWhiteImage:
    item = db.get(UserTemplateWhiteImage, item_id)
    if not item or item.company_id != user.company_id or (item.user_id != user.id and user.role != Role.COMPANY_ADMIN):
        raise HTTPException(404, "白底图不存在或无权操作")
    if user.role == Role.DESIGNER:
        get_usable_template(db, user, item.template_id)
    return item


@app.put("/user-template-white-images/{item_id}")
def update_user_template_white_image(
    item_id: int, payload: UserTemplateWhiteImageUpdate,
    user: User = Depends(creative_user), db: Session = Depends(get_db),
):
    from .supply_common import lock_company
    lock_company(db, user.company_id)
    item = get_managed_white_image(db, user, item_id)
    if item.deleted_at is not None:
        raise HTTPException(400, "已删除的白底图不能编辑")
    style = style_for_white_image(db, item)
    item.name = payload.name
    style.name = payload.name
    item.updated_at = datetime.utcnow()
    commit_template_resource(db, "该模板下已有同名白底图"); db.refresh(item)
    return serialize_record(item)


@app.delete("/user-template-white-images/{item_id}")
def delete_user_template_white_image(item_id: int, user: User = Depends(creative_user), db: Session = Depends(get_db)):
    from .supply_common import lock_company
    lock_company(db, user.company_id)
    item = get_managed_white_image(db, user, item_id)
    style_for_white_image(db, item)
    if item.deleted_at is None:
        item.deleted_at = datetime.utcnow()
    db.commit()
    return {"deleted": True}


@app.post("/user-template-prompts")
def create_user_template_prompt(
    payload: UserTemplatePromptCreate,
    user: User = Depends(creative_user), db: Session = Depends(get_db),
):
    template = get_usable_template(db, user, payload.template_id)
    owner = get_resource_owner(db, user, payload.user_id)
    count = db.scalar(select(func.count()).select_from(UserTemplatePrompt).where(
        UserTemplatePrompt.user_id == owner.id,
        UserTemplatePrompt.template_id == template.id,
    )) or 0
    if count >= 50:
        raise HTTPException(400, "每个模板最多保存 50 条创作要求")
    item = UserTemplatePrompt(
        company_id=user.company_id, user_id=owner.id, template_id=template.id,
        name=payload.name, content=payload.content,
    )
    db.add(item); commit_template_resource(db, "该模板下已有同名创作要求"); db.refresh(item)
    return serialize_record(item)


def get_managed_template_prompt(db: Session, user: User, item_id: int) -> UserTemplatePrompt:
    item = db.get(UserTemplatePrompt, item_id)
    if not item or item.company_id != user.company_id or (item.user_id != user.id and user.role != Role.COMPANY_ADMIN):
        raise HTTPException(404, "创作要求不存在或无权操作")
    if user.role == Role.DESIGNER:
        get_usable_template(db, user, item.template_id)
    return item


@app.put("/user-template-prompts/{item_id}")
def update_user_template_prompt(
    item_id: int, payload: UserTemplatePromptUpdate,
    user: User = Depends(creative_user), db: Session = Depends(get_db),
):
    item = get_managed_template_prompt(db, user, item_id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(item, field, value)
    item.updated_at = datetime.utcnow()
    commit_template_resource(db, "该模板下已有同名创作要求"); db.refresh(item)
    return serialize_record(item)


@app.delete("/user-template-prompts/{item_id}")
def delete_user_template_prompt(item_id: int, user: User = Depends(creative_user), db: Session = Depends(get_db)):
    item = get_managed_template_prompt(db, user, item_id)
    db.delete(item); db.commit()
    return {"deleted": True}


SKU_TEMPLATE_PATTERN = re.compile(r"^[A-Z0-9]{1,5}$")
SKU_ALPHABET = string.ascii_uppercase + string.digits


def validate_material_sku_source(template: ProductTemplate, owner: User) -> tuple[str, str]:
    """校验素材入库时生成永久 SKU 所需的模板名称和用户代码。"""
    template_name = (template.name or "").strip().upper()
    if not SKU_TEMPLATE_PATTERN.fullmatch(template_name):
        raise HTTPException(400, "模板名称同时作为 SKU 前缀，仅支持 1-5 位字母或数字，请先修改模板名称")
    if not owner.user_code or len(owner.user_code.strip()) != 2:
        raise HTTPException(400, "请先在账号设置中填写两位用户代码，再上传或领取素材")
    return template_name, owner.user_code.strip().upper()


def add_material_asset_with_sku(
    db: Session, *, template: ProductTemplate, owner: User, company_id: int,
    source_task_id: int | None, url: str, name: str, source_type: str | None = None,
    image_file_id: int | None = None, creation_request_key: str | None = None,
) -> MaterialAsset:
    """写入带永久 SKU 的素材；唯一索引冲突时在保存点内重新生成。"""
    template_name, user_code = validate_material_sku_source(template, owner)
    for _ in range(10):
        random_part = "".join(secrets.choice(SKU_ALPHABET) for _ in range(6))
        asset = MaterialAsset(
            company_id=company_id, source_task_id=source_task_id, template_id=template.id,
            url=url, name=name, sku=f"{template_name}{user_code}{random_part}", claimed_by=owner.id, source_type=source_type,
            image_file_id=image_file_id, creation_request_key=creation_request_key,
        )
        try:
            with db.begin_nested():
                db.add(asset)
                db.flush()
            return asset
        except IntegrityError as exc:
            if "sku" not in str(exc.orig).lower():
                raise
    raise HTTPException(503, "SKU 生成失败，请重试")


def miaoshou_request_signature(app_secret: str, path: str, timestamp: str, app_key: str, body_json: str) -> str:
    """妙手开放平台接口统一使用的 HMAC-SHA256 签名。"""
    source = f"{app_secret}{path}{timestamp}{app_key}{body_json}{app_secret}"
    return hmac.new(app_secret.encode(), source.encode(), hashlib.sha256).hexdigest()


def miaoshou_public_image_url(url: str) -> str:
    """妙手可使用任意能被其服务直接下载的公网 HTTP(S) 图片地址。"""
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "草稿图片必须是可被妙手访问的公网 HTTP(S) 地址")
    return url


def build_common_collect_box_payload(draft: ProductDraft, template: ProductTemplate) -> dict:
    """按妙手「创建公共采集箱产品」接口组装 POD 草稿。"""
    image_urls = list(dict.fromkeys(miaoshou_public_image_url(url) for url in draft_confirmed_images(draft)))
    if not image_urls:
        raise HTTPException(400, "商品草稿没有可发布的图片")
    if len(image_urls) > 9:
        raise HTTPException(400, "商品最终图片最多 9 张，请先调整商品图片")
    sku_items = draft.sku_items or []
    if not sku_items:
        raise HTTPException(400, "商品草稿没有 SKU 信息")

    base_sku_by_image = {}
    for item in sku_items:
        base_sku_by_image.setdefault(item.get("image_url"), item["sku"])

    size_names = (template.sku_specifications or {}).get("size", {}).get("options", [])
    size_names = [str(size).strip() for size in size_names if str(size).strip()] or ["Default"]
    size_map = {name: {"name": name} for name in size_names}
    color_map = {}
    sku_map = {}
    # Color 按原始 SKU 图顺序编号；货号继续使用图片的永久基础 SKU。
    for color_index, (image_url, base_sku) in enumerate(base_sku_by_image.items(), start=1):
        color_name = f"Color {color_index}"
        public_url = miaoshou_public_image_url(image_url)
        color_map[color_name] = {"name": color_name, "imgUrls": [public_url], "imgUrl": public_url}
        for size_name in size_names:
            platform_sku = base_sku if size_name == "Default" else f"{base_sku}-{size_name}"
            sku_map[f"{color_name};{size_name}"] = {
                "itemNum": platform_sku, "price": 0.01, "stock": 999,
                "weight": template.package_weight or 0.01,
                "packageLength": template.package_length or 0,
                "packageWidth": template.package_width or 0,
                "packageHeight": template.package_height or 0,
                "oriPrice": 0.01, "oriStock": 999,
            }
    first_sku = next(iter(sku_map.values()))["itemNum"]
    payload = {
        "title": draft.title, "itemNum": first_sku,
        "notes": draft.product_description or template.product_description or template.description or "POD 定制商品",
        "price": 0.01, "stock": 999, "imgUrls": image_urls,
        "weight": template.package_weight or 0.01,
        "packageLength": template.package_length or 0,
        "packageWidth": template.package_width or 0,
        "packageHeight": template.package_height or 0,
        "colorPropName": "Color", "colorMap": color_map,
        "sizePropName": "Size", "sizeMap": size_map, "skuMap": sku_map,
    }
    if draft.size_chart_url:
        payload["sizeChart"] = miaoshou_public_image_url(draft.size_chart_url)
    return payload


async def miaoshou_post(company: Company, path: str, body: dict) -> dict:
    """调用妙手开放平台，并统一处理鉴权和传输错误。"""
    app_key = company.miaoshou_app_id
    request_lock = _miaoshou_request_locks.setdefault(app_key, asyncio.Lock())
    async with request_lock:
        elapsed = time.monotonic() - _miaoshou_last_request_started_at.get(app_key, float("-inf"))
        if elapsed < MIAOSHOU_REQUEST_INTERVAL_SECONDS:
            await asyncio.sleep(MIAOSHOU_REQUEST_INTERVAL_SECONDS - elapsed)
        _miaoshou_last_request_started_at[app_key] = time.monotonic()

        timestamp = str(int(time.time()))
        app_secret = decrypt_secret(company.miaoshou_secret_encrypted)
        body_json = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        signature = miaoshou_request_signature(app_secret, path, timestamp, app_key, body_json)
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(
                    f"https://openapi-erp.91miaoshou.com{path}", content=body_json.encode(), headers={
                        "Content-Type": "application/json", "x-app-key": app_key, "x-timestamp": timestamp, "x-sign": signature,
                    },
                )
            if response.is_error:
                logger.warning(
                    "妙手接口 HTTP 响应失败 | company_id=%s path=%s status=%s response=%s",
                    company.id, path, response.status_code, response.text,
                )
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(502, f"妙手接口调用失败：{exc}") from exc


async def create_common_collect_box_detail(draft: ProductDraft, company: Company, template: ProductTemplate) -> str:
    if draft.miaoshou_collect_box_id:
        return draft.miaoshou_collect_box_id
    result = await miaoshou_post(company, "/open/v1/product/common_collect_box/common_collect_box/add_common_collect_box_detail", build_common_collect_box_payload(draft, template))
    if result.get("code") != "success" and result.get("result") != "success":
        raise HTTPException(400, result.get("message") or result.get("code") or "妙手公共采集箱接口返回失败")
    collect_box_id = (result.get("data") or {}).get("commonCollectBoxDetailId")
    if collect_box_id is None:
        raise HTTPException(502, "妙手公共采集箱接口未返回商品编号")
    draft.miaoshou_collect_box_id = str(collect_box_id)
    return draft.miaoshou_collect_box_id


async def claim_common_collect_box_to_tiktok(draft: ProductDraft, company: Company) -> str:
    if draft.tiktok_collect_box_id:
        return draft.tiktok_collect_box_id
    if not draft.miaoshou_collect_box_id:
        raise HTTPException(400, "请先创建公共采集箱商品")
    result = await miaoshou_post(company, "/open/v1/product/common_collect_box/common_collect_box/claimed", {
        "detailSerialNumberPlatformList": [{"detailId": int(draft.miaoshou_collect_box_id), "platform": "tiktok", "serialNumber": 1}],
    })
    if result.get("code") != "success" and result.get("result") != "success":
        raise HTTPException(400, result.get("message") or result.get("code") or "妙手 TikTok 认领接口返回失败")
    mappings = ((result.get("data") or {}).get("platformCollectBoxDetailIdMap") or {})
    tiktok_mapping = mappings.get("tiktok") or mappings.get("TK") or mappings.get("TikTok") or {}
    tiktok_detail_id = tiktok_mapping.get(str(draft.miaoshou_collect_box_id)) or tiktok_mapping.get(draft.miaoshou_collect_box_id)
    if tiktok_detail_id is None:
        raise HTTPException(502, "妙手 TikTok 认领接口未返回采集箱商品编号")
    draft.tiktok_collect_box_id = str(tiktok_detail_id)
    return draft.tiktok_collect_box_id


async def assign_tiktok_collect_box_to_shop(draft: ProductDraft, company: Company, shop: Shop) -> None:
    """将已认领的 TikTok 采集箱商品分配给指定妙手店铺。"""
    if not draft.tiktok_collect_box_id:
        raise HTTPException(400, "请先认领到 TikTok 采集箱")
    external_shop_id = (shop.external_shop_id or "").strip()
    if not external_shop_id:
        raise HTTPException(400, "所选店铺未同步妙手店铺编号，无法分配")
    try:
        shop_id = int(external_shop_id)
        detail_id = int(draft.tiktok_collect_box_id)
    except ValueError as exc:
        raise HTTPException(400, "所选店铺或 TikTok 采集箱商品编号无效，无法分配") from exc
    result = await miaoshou_post(company, "/open/v1/product/collect_box/tiktok/collect_box/claim_to_shop", {
        "shopIds": [shop_id], "detailIds": [detail_id],
    })
    if result.get("code") != "success" and result.get("result") != "success":
        raise HTTPException(400, result.get("message") or result.get("code") or "妙手分配店铺接口返回失败")


@app.put("/templates/{template_id}")
def update_template(template_id: int, payload: TemplateUpdate, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    from .supply_common import lock_company
    lock_company(db, user.company_id)
    template = get_company_template(db, user, template_id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        if field == "cover_url":
            value = validate_template_image_url(value, user.company_id, template.cover_url, db)
        elif field == "size_chart_url":
            value = validate_template_image_url(value, user.company_id, template.size_chart_url, db)
        setattr(template, field, value)
    db.commit(); db.refresh(template)
    return serialize_template(template)


@app.delete("/templates/{template_id}")
def delete_template(template_id: int, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db)):
    from .supply_common import lock_company
    lock_company(db, user.company_id)
    template = get_company_template(db, user, template_id)
    if db.scalar(select(PodTask.id).where(PodTask.template_id == template.id).limit(1)):
        raise HTTPException(400, "该模板已有创作任务，无法删除")
    if db.scalar(select(ProductLibraryProduct.id).where(ProductLibraryProduct.template_id == template.id).limit(1)):
        raise HTTPException(400, "该模版已被产品库使用，无法删除")
    db.execute(delete(DesignTemplateVisibility).where(DesignTemplateVisibility.template_id == template.id))
    db.delete(template); db.commit()
    return {"deleted": True}


# 图片上传用途白名单；均经临时区校验后保存正式文件，签名绑定调用方公司。
DIRECT_UPLOAD_CATEGORIES = frozenset({"template", "template-size-chart", "template-white", "creative"})
TEMPLATE_IMAGE_CATEGORIES = ("template", "template-size-chart")
SUPPORTED_UPLOAD_MIME_TYPES = {"image/jpeg", "image/png", "image/webp"}


@app.post("/uploads/presign")
def presign_image_upload(payload: ImageUploadPresignInput, user: User = Depends(creative_user), db: Session = Depends(get_db)):
    if user.role in DESIGN_ROLES and payload.category not in {"template-white", "creative"}:
        raise HTTPException(403, "当前账号不能上传模板图片")
    if payload.category not in DIRECT_UPLOAD_CATEGORIES:
        raise HTTPException(400, "不支持的上传目录")
    if any(item.content_type not in SUPPORTED_UPLOAD_MIME_TYPES for item in payload.files):
        raise HTTPException(400, "请上传 JPG、PNG 或 WebP 图片")
    return [prepare_upload(db, user, sha256=item.sha256, mime_type=item.content_type,
        size=item.content_length, category=payload.category) for item in payload.files]


@app.post("/uploads/complete")
def complete_image_upload(payload: ImageUploadCompleteInput, user: User = Depends(creative_user), db: Session = Depends(get_db)):
    if user.role in DESIGN_ROLES and payload.category not in {"template-white", "creative"}:
        raise HTTPException(403, "当前账号不能上传模板图片")
    if payload.category not in DIRECT_UPLOAD_CATEGORIES:
        raise HTTPException(400, "不支持的上传目录")
    try:
        image_file = finish_upload(db, user, upload_token=payload.upload_token,
            file_token=payload.file_token, category=payload.category)
    except InvalidImageUploadError as exc:
        if payload.category != "creative":
            raise
        return JSONResponse(status_code=400, content={"detail": exc.detail, "code": "invalid_image"})
    return {"url": image_file.url}


def registered_image_url(url: str, company_id: int, db: Session) -> bool:
    return by_url(db, company_id, url) is not None


def validate_template_image_url(url: str | None, company_id: int, current: str | None, db: Session) -> str | None:
    """接受本公司已登记的图片，或保持不变的历史值。"""
    if url is None or url == current:
        return url
    if not registered_image_url(url, company_id, db):
        raise HTTPException(400, "模板图片和尺码图必须通过上传接口上传")
    return url


@app.post("/uploads/creative-asset/presign")
def presign_creative_asset(payload: UploadPresignInput, user: User = Depends(creative_user), db: Session = Depends(get_db)):
    if payload.content_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise HTTPException(400, "请上传 JPG、PNG 或 WebP 图片")
    return prepare_upload(db, user, sha256=payload.sha256, mime_type=payload.content_type,
        size=payload.content_length, category="creative")


MATERIAL_UPLOAD_CATEGORY = "material"


@app.post("/material-assets/presign")
def presign_material_assets(payload: MaterialUploadPresignInput, user: User = Depends(current_user), db: Session = Depends(get_db)):
    template = get_company_template(db, user, payload.template_id)
    validate_material_sku_source(template, user)
    if any(item.content_type not in {"image/jpeg", "image/png", "image/webp"} for item in payload.files):
        raise HTTPException(400, "请上传 JPG、PNG 或 WebP 图片")
    return [prepare_upload(db, user, sha256=item.sha256, mime_type=item.content_type,
        size=item.content_length) for item in payload.files]


@app.post("/material-assets/commit")
def commit_material_assets(payload: MaterialUploadCommitInput, user: User = Depends(current_user), db: Session = Depends(get_db)):
    template = get_company_template(db, user, payload.template_id)
    validate_material_sku_source(template, user)
    results = []
    for item in payload.items:
        try:
            image_file = finish_upload(db, user, upload_token=item.upload_token, file_token=item.file_token)
            result = create_material(db, image_file=image_file, template=template, owner=user,
                is_infringing=item.is_infringing, style_id=item.style_id,
                request_key=f"{user.id}:{item.request_key}", force_create=item.force_create,
                name=(Path(item.name).name.rsplit(".", 1)[0] or "本地素材")[:180])
            results.append({**result, "file_token": file_ticket(user, image_file), "request_key": item.request_key})
        except HTTPException as exc:
            db.rollback()
            results.append({"outcome": "error", "error": exc.detail, "request_key": item.request_key})
    return {"items": results, "created": sum(item["outcome"] == "created" for item in results),
        "duplicates": sum(item["outcome"] == "duplicate" for item in results)}


def serialize_task_view(task: PodTask, creator_name: str, template_name: str, viewer: User, *, include_details: bool,
                        image_failed: bool = False) -> dict:
    """任务列表只返回首图摘要；详情返回完整印花和结果映射。"""
    parameters = dict(task.parameters or {})
    parameters["task_type"] = {"sku_image": "SKU图", "carousel": "轮播图", "main_image": "首图"}.get(task.task_type, "SKU图")
    print_urls = list(parameters.get("reference_urls") or parameters.get("print_urls") or ([parameters["print_url"]] if parameters.get("print_url") else []))
    result_urls = list(task.result_urls or [])
    if not include_details:
        parameters.pop("print_urls", None)
        parameters.pop("reference_urls", None)
        parameters["print_url"] = print_urls[0] if print_urls else None
    if viewer.role not in {Role.COMPANY_ADMIN, Role.SUPER_ADMIN} and viewer.id != task.created_by:
        for key in ("white_image_id", "white_image_url", "white_image_name", "personal_prompt_id", "personal_prompt_name"):
            parameters.pop(key, None)
        parameters["creative_requirement"] = None
        parameters["private_creative_configuration"] = True
    result = serialize_record(task) | {
        "result_images": candidate_views(task) if include_details else candidate_views(task)[:1],
        # 配置键用于区分 Grsai 的模型，不应暴露为面向运营人员的平台名称。
        "provider": "grsai" if task.provider in {"grsai", "grsai-gpt-image-2"} else task.provider,
        "provider_key": task.provider,
        "parameters": parameters,
        "result_urls": result_urls if include_details else result_urls[:1],
        "result_count": len(result_urls),
        "created_by_name": creator_name,
        "template_name": template_name,
        "progress": {
            "total_prints": len(print_urls),
            "result_count": len(result_urls),
            "percent": 100 if task.status in (TaskStatus.AWAITING_SELECTION, TaskStatus.COMPLETED, TaskStatus.FAILED) else 0,
        },
    }
    if image_failed:
        result.update(image_retry="regenerate", failure_reason=PUBLIC_FAILURE)
    return result


@app.get("/tasks")
def list_tasks(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=1000),
    task_type: str = "sku_image",
    creator_id: int | None = Query(default=None, ge=1),
    status: TaskStatus | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    sku_query: str | None = Query(default=None, max_length=10000),
    template_id: Annotated[int | None, Query(ge=1)] = None,
    creative_task_id: Annotated[int | None, Query(ge=1)] = None,
    user: User = Depends(creative_user),
    db: Session = Depends(get_db),
):
    if task_type not in {"sku_image", "carousel", "main_image"}:
        raise HTTPException(422, "不支持的任务类型")
    normalized_created_from = created_from.astimezone(timezone.utc).replace(tzinfo=None) if created_from and created_from.tzinfo else created_from
    normalized_created_to = created_to.astimezone(timezone.utc).replace(tzinfo=None) if created_to and created_to.tzinfo else created_to
    if normalized_created_from and normalized_created_to and normalized_created_from > normalized_created_to:
        raise HTTPException(400, "创建开始时间不能晚于结束时间")
    scope_filters = task_read_filters(user, sku_query)
    filters = list(scope_filters)
    if template_id is not None:
        filters.append(PodTask.template_id == template_id)
    if creative_task_id is not None:
        filters.append(PodTask.creative_task_id == creative_task_id)
    if user.role in {Role.SUPER_ADMIN, Role.COMPANY_ADMIN, Role.DESIGN_LEADER} and creator_id is not None:
        filters.append(PodTask.created_by == creator_id)
    if status is not None:
        filters.append(PodTask.status == status)
    if normalized_created_from is not None:
        filters.append(PodTask.created_at >= normalized_created_from)
    if normalized_created_to is not None:
        filters.append(PodTask.created_at <= normalized_created_to)
    task_type_counts_stmt = select(PodTask.task_type, func.count()).group_by(PodTask.task_type)
    if scope_filters:
        task_type_counts_stmt = task_type_counts_stmt.where(*scope_filters)
    task_type_counts = {kind: count for kind, count in db.execute(task_type_counts_stmt).all()}
    filters.append(PodTask.task_type == task_type)
    # 同一筛选范围只聚合一次；总量和活跃任务数从状态分组推导。
    status_stmt = select(PodTask.status, func.count()).where(*filters).group_by(PodTask.status)
    status_counts = {status.value: count for status, count in db.execute(status_stmt).all()}
    total = sum(status_counts.values())
    active_count = sum(status_counts.get(status.value, 0)
                       for status in (TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.PROCESSING_IMAGES))
    page_count = max(1, (total + page_size - 1) // page_size)
    page = min(page, page_count)
    stmt = select(PodTask)
    if filters:
        stmt = stmt.where(*filters)
    tasks = db.scalars(stmt.order_by(PodTask.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    creator_ids = {task.created_by for task in tasks}
    creator_names = {member.id: member.name for member in db.scalars(select(User).where(User.id.in_(creator_ids))).all()} if creator_ids else {}
    template_ids = {task.template_id for task in tasks}
    template_names = {template.id: template.name for template in db.scalars(select(ProductTemplate).where(ProductTemplate.id.in_(template_ids))).all()} if template_ids else {}
    prefetch_candidate_views(db, tasks)
    image_failures = failed_conversion_tasks(db, tasks)
    return {
        "items": enrich_task_views(db, user, tasks, [
            serialize_task_view(task, creator_names.get(task.created_by, "历史记录缺失"), template_names.get(task.template_id, "历史模板已删除"), user,
                                include_details=False, image_failed=task.id in image_failures)
            for task in tasks
        ]),
        "total": total,
        "page": page,
        "page_size": page_size,
        "status_counts": status_counts,
        "active_count": active_count,
        "task_type_counts": {kind: task_type_counts.get(kind, 0) for kind in ("sku_image", "carousel", "main_image")},
    }


@app.get("/tasks/{task_id}")
def get_task_detail(task_id: int, sku_query: str | None = Query(None, max_length=10000), user: User = Depends(creative_user), db: Session = Depends(get_db)):
    task = readable_task(db, user, task_id, sku_query)
    creator = db.get(User, task.created_by)
    template = db.get(ProductTemplate, task.template_id)
    return enrich_task_views(db, user, [task], [serialize_task_view(task, creator.name if creator else "历史记录缺失",
        template.name if template else "历史模板已删除", user, include_details=True,
        image_failed=task.id in failed_conversion_tasks(db, [task]))])[0]


@app.get("/material-assets/import-template")
def download_material_import_template(user: User = Depends(current_user)):
    return Response(
        content=build_import_template(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote('素材库导入模版.xlsx')}"},
    )


@app.post("/material-assets/import-preview")
async def preview_material_import(file: UploadFile = File(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(400, "请上传 .xlsx 格式的素材表格")
    try:
        urls = parse_import_workbook(await file.read(MAX_IMPORT_BYTES + 1))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    items = []
    for url in urls:
        image_file = by_url(db, user.company_id, url)
        exists = bool(image_file and db.scalar(select(MaterialAsset.id).where(
            MaterialAsset.company_id == user.company_id, MaterialAsset.image_file_id == image_file.id).limit(1)))
        items.append({"url": url, "exists": exists})
    return {"items": items}


@app.post("/material-assets/import-confirm")
def confirm_material_import(payload: MaterialImportConfirmInput, user: User = Depends(current_user), db: Session = Depends(get_db)):
    template = get_company_template(db, user, payload.template_id)
    validate_material_sku_source(template, user)
    if not payload.urls and not payload.file_token:
        raise HTTPException(400, "请选择图片")
    if payload.file_token and payload.urls:
        raise HTTPException(400, "图片授权和来源链接只能提供一项")
    results = []
    sources = list(dict.fromkeys(payload.urls)) if not payload.file_token else [None]
    for index, url in enumerate(sources):
        try:
            image_file = ticket_file(db, user, payload.file_token) if payload.file_token else ingest_url(
                db, user.company_id, validate_image_link(url, index + 2))
            result = create_material(db, image_file=image_file, template=template, owner=user,
                is_infringing=payload.is_infringing, style_id=payload.style_id,
                request_key=f"{user.id}:" + hashlib.sha256(f"{payload.request_key}:{index}".encode()).hexdigest(),
                force_create=payload.force_create, source_type="imported", name=f"导入素材 {index + 1}")
            results.append({**result, "url": url, "file_token": file_ticket(user, image_file)})
        except (HTTPException, ValueError) as exc:
            db.rollback()
            results.append({"outcome": "error", "url": url, "error": exc.detail if isinstance(exc, HTTPException) else str(exc)})
    return {"items": results, "imported": sum(item["outcome"] == "created" for item in results),
        "duplicates": sum(item["outcome"] == "duplicate" for item in results)}


@app.get("/material-assets")
def list_material_assets(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=2000),
    creator_id: int | None = Query(default=None, ge=1),
    template_id: int | None = None,
    usage_status: str = "unused",
    style_id: Annotated[int | None, Query(ge=0)] = None,
    source_type: str = "",
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    sku_query: Annotated[str | None, Query(max_length=10000)] = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    return query_material_assets(db=db, user=user, page=page, page_size=page_size,
        creator_id=creator_id, template_id=template_id, usage_status=usage_status, style_id=style_id,
        source_type=source_type, created_from=created_from, created_to=created_to, sku_query=sku_query)


def query_material_assets(*, db, user, page, page_size, creator_id=None, template_id=None,
                          usage_status="unused", source_type="", created_from=None,
                          created_to=None, extra_filters=(), style_id=None, sku_query=None):
    if usage_status not in {"all", "unused", "used"}:
        raise HTTPException(422, "不支持的素材状态")
    if source_type not in {"", "ai_created", "local_upload", "imported", "cross_company"}:
        raise HTTPException(422, "不支持的素材类型")
    created_from = created_from.astimezone(timezone.utc).replace(tzinfo=None) if created_from and created_from.tzinfo else created_from
    created_to = created_to.astimezone(timezone.utc).replace(tzinfo=None) if created_to and created_to.tzinfo else created_to
    if created_from and created_to and created_from > created_to:
        raise HTTPException(400, "创建开始时间不能晚于结束时间")
    filters = list(extra_filters)
    if user.role != Role.SUPER_ADMIN:
        filters.append(MaterialAsset.company_id == user.company_id)
    if is_operator(user):
        filters.append(MaterialAsset.claimed_by == user.id)
    elif creator_id is not None:
        filters.append(MaterialAsset.claimed_by == creator_id)
    if template_id is not None:
        filters.append(MaterialAsset.template_id == template_id)
    if style_id is not None:
        filters.append(MaterialAsset.style_id.is_(None) if style_id == 0 else MaterialAsset.style_id == style_id)
    if sku_query:
        skus = list(dict.fromkeys(sku.strip() for sku in sku_query.splitlines() if sku.strip()))
        if skus:
            filters.append(MaterialAsset.sku.in_(skus))
    if usage_status != "all":
        filters.append(MaterialAsset.usage_status == usage_status)
    if created_from is not None:
        filters.append(MaterialAsset.created_at >= created_from)
    if created_to is not None:
        filters.append(MaterialAsset.created_at <= created_to)
    if source_type:
        effective_source = func.coalesce(func.nullif(MaterialAsset.source_type, ""), case(
            (MaterialAsset.source_task_id.is_not(None), "ai_created"), else_="local_upload",
        ))
        filters.append(effective_source == source_type)
    total_stmt = select(func.count()).select_from(MaterialAsset)
    if filters:
        total_stmt = total_stmt.where(*filters)
    total = db.scalar(total_stmt) or 0
    page_count = max(1, (total + page_size - 1) // page_size)
    page = min(page, page_count)
    stmt = select(MaterialAsset)
    if filters:
        stmt = stmt.where(*filters)
    assets = db.scalars(stmt.order_by(MaterialAsset.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    style_ids = {asset.style_id for asset in assets if asset.style_id is not None}
    styles = {style.id: style for style in db.scalars(select(MaterialStyle).where(
        MaterialStyle.id.in_(style_ids), MaterialStyle.company_id.in_({asset.company_id for asset in assets})
    )).all()} if style_ids else {}
    creator_ids = {asset.claimed_by for asset in assets}
    creator_names = {
        creator.id: creator.name
        for creator in db.scalars(select(User).where(User.id.in_(creator_ids))).all()
    } if creator_ids else {}
    template_ids = {asset.template_id for asset in assets if asset.template_id is not None}
    template_names = {
        template.id: template.name
        for template in db.scalars(select(ProductTemplate).where(ProductTemplate.id.in_(template_ids))).all()
    } if template_ids else {}
    from .models import CrossCompanyCollectionItem
    provenance = {item.material_asset_id: {
        "source_company_name": item.source_company_name, "source_library": item.source_library,
        "source_sku": item.source_sku, "collected_at": timestamp_ms(item.created_at),
    } for item in db.scalars(select(CrossCompanyCollectionItem).where(
        CrossCompanyCollectionItem.material_asset_id.in_([asset.id for asset in assets]),
        CrossCompanyCollectionItem.company_id.in_({asset.company_id for asset in assets}),
    ))} if assets else {}
    return {
        "items": [
            serialize_record(asset) | {
                "style_name": styles[asset.style_id].name if asset.style_id in styles else None,
                "created_by": asset.claimed_by,
                "created_by_name": creator_names.get(asset.claimed_by, "历史记录缺失"),
                "template_name": template_names.get(asset.template_id, "未设置模板" if asset.template_id is None else "历史模板已删除"),
                "source_type": asset.source_type or ("ai_created" if asset.source_task_id is not None else "local_upload"),
                "collection_source": provenance.get(asset.id),
            }
            for asset in assets
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def update_material_infringement(db, user, asset_ids, is_infringing):
    from .supply_common import lock_company
    if user.role not in {Role.SUPER_ADMIN, Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER}:
        raise HTTPException(403, "当前账号不能修改素材")
    if user.role != Role.SUPER_ADMIN:
        lock_company(db, user.company_id)
    ids = list(dict.fromkeys(asset_ids))
    query = select(MaterialAsset).where(MaterialAsset.id.in_(ids))
    if user.role != Role.SUPER_ADMIN:
        query = query.where(MaterialAsset.company_id == user.company_id)
    if is_operator(user):
        query = query.where(MaterialAsset.claimed_by == user.id)
    assets = db.scalars(query.with_for_update()).all()
    if len(assets) != len(ids):
        raise HTTPException(404, "素材不存在或无权修改，整批操作未执行")
    for asset in assets:
        asset.is_infringing = is_infringing
    db.commit()
    return {"ids": ids, "count": len(ids), "is_infringing": is_infringing}


@app.patch("/material-assets/infringement")
def batch_material_infringement(payload: MaterialInfringementBatchInput,
    user: User = Depends(current_user), db: Session = Depends(get_db)):
    return update_material_infringement(db, user, payload.material_asset_ids, payload.is_infringing)


@app.patch("/material-assets/{asset_id}/infringement")
def patch_material_infringement(asset_id: int, payload: MaterialInfringementInput,
    user: User = Depends(current_user), db: Session = Depends(get_db)):
    return update_material_infringement(db, user, [asset_id], payload.is_infringing)


@app.delete("/material-assets/{asset_id}")
def delete_material_asset(asset_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """从当前公司的素材库移除一张图片。"""
    from .supply_common import lock_company
    if user.role != Role.SUPER_ADMIN:
        lock_company(db, user.company_id)
    stmt = select(MaterialAsset).where(MaterialAsset.id == asset_id)
    if user.role != Role.SUPER_ADMIN:
        stmt = stmt.where(MaterialAsset.company_id == user.company_id)
    if is_operator(user):
        stmt = stmt.where(MaterialAsset.claimed_by == user.id)
    asset = db.scalar(stmt)
    if not asset:
        raise HTTPException(404, "素材不存在或无权删除")

    db.delete(asset)
    db.commit()
    return {"deleted": True}


@app.get("/admin/ai-providers")
def list_ai_providers(user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db)):
    return [serialize_record(setting) for setting in db.scalars(select(AIProviderSetting).order_by(AIProviderSetting.provider)).all()]


@app.get("/admin/overview")
def admin_overview(user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db)):
    settings = get_settings()
    now = datetime.utcnow()
    queued_tasks = db.scalar(select(func.count()).select_from(PodTask).where(PodTask.status == TaskStatus.QUEUED)) or 0
    running_tasks = db.scalar(select(func.count()).select_from(PodTask).where(PodTask.status == TaskStatus.RUNNING)) or 0
    processing_tasks = db.scalar(select(func.count()).select_from(PodTask).where(PodTask.status == TaskStatus.PROCESSING_IMAGES)) or 0
    failed_tasks = db.scalar(select(func.count()).select_from(PodTask).where(PodTask.status == TaskStatus.FAILED)) or 0
    retrying_tasks = db.scalar(select(func.count()).select_from(PodTask).where(PodTask.status == TaskStatus.QUEUED, PodTask.submit_attempts > 0)) or 0
    oldest = db.scalar(select(func.min(PodTask.created_at)).where(PodTask.status == TaskStatus.QUEUED))
    backlog_minutes = int((now - oldest).total_seconds() / 60) if oldest else 0
    terminal_hour = db.scalars(select(PodTask).where(
        PodTask.status.in_([TaskStatus.AWAITING_SELECTION, TaskStatus.COMPLETED, TaskStatus.FAILED]),
        PodTask.completed_at >= now - timedelta(hours=1),
    )).all()
    terminal_15m = [task for task in terminal_hour if task.completed_at and task.completed_at >= now - timedelta(minutes=15)]
    completed_hour = [task for task in terminal_hour if task.status != TaskStatus.FAILED]
    failed_hour = [task for task in terminal_hour if task.status == TaskStatus.FAILED]
    failed_15m = sum(task.status == TaskStatus.FAILED for task in terminal_15m)
    failure_rate_15m = round(failed_15m * 100 / len(terminal_15m), 1) if terminal_15m else 0.0
    model_rows = db.execute(
        select(PodTask.provider, PodTask.provider_model, PodTask.status, func.count())
        .where(PodTask.status.in_([TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.PROCESSING_IMAGES, TaskStatus.FAILED]))
        .group_by(PodTask.provider, PodTask.provider_model, PodTask.status)
    ).all()
    model_backlog: dict[tuple[str, str], dict] = {}
    for provider, model, status, count in model_rows:
        key = (provider or "unknown", model or "unknown")
        item = model_backlog.setdefault(key, {"provider": key[0], "model": key[1], "queued": 0, "running": 0, "processing_images": 0, "failed": 0})
        item[status.value] = count
    image_queue = image_queue_overview(db, now)
    queue_alert = (queued_tasks > 200 or backlog_minutes > 10 or image_queue["oldest_wait_minutes"] > 10
                   or (len(terminal_15m) > 0 and failure_rate_15m > 10))
    return {
        "companies": db.scalar(select(func.count()).select_from(Company)) or 0,
        "shops": db.scalar(select(func.count()).select_from(Shop)) or 0,
        "users": db.scalar(select(func.count()).select_from(User)) or 0,
        "tasks": db.scalar(select(func.count()).select_from(PodTask)) or 0,
        "running_tasks": queued_tasks + running_tasks + processing_tasks,
        "queue": {
            "queued": queued_tasks,
            "running": running_tasks,
            "processing_images": processing_tasks,
            "image_conversion": image_queue,
            "retrying": retrying_tasks,
            "failed": failed_tasks,
            "oldest_wait_minutes": backlog_minutes,
            "completed_tasks_last_hour": len(completed_hour),
            "completed_prints_last_hour": sum(len((task.parameters or {}).get("print_urls") or []) for task in completed_hour),
            "failed_tasks_last_hour": len(failed_hour),
            "failure_rate_15m": failure_rate_15m,
            "model_backlog": sorted(model_backlog.values(), key=lambda item: (-item["queued"], item["provider"], item["model"])),
            "alert": queue_alert,
        },
        "storage_ready": bool(
            settings.r2_access_key_id
            and settings.r2_secret_access_key
            and settings.r2_bucket
            and (settings.r2_endpoint or settings.r2_account_id)
            and settings.r2_public_base_url
        ),
    }


@app.get("/admin/image-conversion-issues")
def admin_image_conversion_issues(page: int = Query(default=1, ge=1),
                                  user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db)):
    image = AIImageConversion
    filters = (image.finished_at.is_not(None), or_(image.state == "failed",
        (image.state == "ready") & or_(image.error.is_not(None), image.output["kind"].as_string() == "original")))
    storage_mode = func.coalesce(image.output["storage_mode"].as_string(), case(
        (image.source["uploaded_at"].as_string().is_not(None), "direct"),
        (image.run_id == PodTask.storage_context["run_id"].as_string(), func.coalesce(PodTask.storage_context["mode"].as_string(), "legacy"))))
    rows = db.execute(select(image.id, image.task_id, image.position, image.state, image.finished_at, image.error,
            PodTask.provider_model, storage_mode.label("storage_mode"), Company.name.label("company"))
        .join(PodTask, image.task_id == PodTask.id).outerjoin(Company, Company.id == PodTask.company_id)
        .where(*filters).order_by(image.finished_at.desc(), image.id.desc()).offset((page - 1) * 20).limit(21)).all()
    return {"items": [{"id": row.id, "task_id": row.task_id, "position": row.position + 1,
        "outcome": "original" if row.state == "ready" else "unavailable", "finished_at": timestamp_ms(row.finished_at),
        "reason": row.error or "已回退原图（历史记录）", "model": row.provider_model,
        "storage_mode": row.storage_mode, "company": row.company} for row in rows[:20]], "has_next": len(rows) > 20}


@app.get("/admin/companies")
def list_admin_companies(user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db)):
    companies = db.scalars(select(Company).order_by(Company.id.desc())).all()
    result = []
    from .models import CrossCompanyCollectionPermissionLog
    from .hub_v5.models import MatrixCompany
    matrix_enabled = dict(db.execute(select(MatrixCompany.company_id, MatrixCompany.enabled)).all())
    for company in companies:
        permission_log = db.scalar(select(CrossCompanyCollectionPermissionLog).where(
            CrossCompanyCollectionPermissionLog.company_id == company.id).order_by(
            CrossCompanyCollectionPermissionLog.id.desc()).limit(1))
        result.append({
            "id": company.id,
            "name": company.name,
            "is_active": company.is_active,
            "cross_company_collect_enabled": company.cross_company_collect_enabled,
            "tk_matrix_enabled": bool(matrix_enabled.get(company.id)),
            "cross_company_collect_updated_at": timestamp_ms(permission_log.created_at) if permission_log else None,
            "cross_company_collect_updated_by": permission_log.changed_by if permission_log else None,
            "created_at": timestamp_ms(company.created_at),
            "admin_users": [UserOut.model_validate(item) for item in db.scalars(select(User).where(User.company_id == company.id, User.role == Role.COMPANY_ADMIN).order_by(User.id)).all()],
        })
    return result


@app.put("/admin/companies/{company_id}/tk-matrix")
def set_admin_company_matrix(company_id: int, payload: AdminMatrixUpdate,
                             user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db)):
    from .hub_v5 import service as matrix_service
    from .hub_v5.models import MatrixCompany
    if db.get(Company, company_id) is None:
        raise HTTPException(404, "公司不存在")
    matrix_service.guard(db, company_id)
    row = db.get(MatrixCompany, company_id)
    if row is None:
        row = MatrixCompany(company_id=company_id)
        db.add(row)
    row.enabled = row.listing_enabled = payload.enabled
    matrix_service.audit(db, SimpleNamespace(company_id=company_id, id=user.id),
                         "company.configure", company_id, {"enabled": payload.enabled})
    db.commit()
    return {"enabled": row.enabled}


def admin_company_read_scope(db: Session, company_id: int):
    """仅为共享查询提供公司范围，不修改当前账号，也不创建登录会话。"""
    if db.get(Company, company_id) is None:
        raise HTTPException(404, "公司不存在")
    return SimpleNamespace(company_id=company_id, role=Role.COMPANY_ADMIN)


@app.get("/admin/data/filters")
def admin_data_filters(
    company_id: int = Query(ge=1),
    user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db),
):
    scope = admin_company_read_scope(db, company_id)
    templates = db.scalars(select(ProductTemplate).where(ProductTemplate.company_id == company_id)
                           .order_by(ProductTemplate.id)).all()
    members = db.scalars(select(User).where(User.company_id == company_id).order_by(User.id)).all()
    return {
        "templates": [{"id": item.id, "name": item.name} for item in templates],
        "members": [{"id": item.id, "name": item.name} for item in members],
        "shops": product_library_filters(user=scope, db=db)["shops"],
    }


@app.get("/admin/data/templates")
def admin_data_templates(
    company_id: int = Query(ge=1),
    user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db),
):
    admin_company_read_scope(db, company_id)
    templates = db.scalars(select(ProductTemplate).where(ProductTemplate.company_id == company_id)
                           .order_by(ProductTemplate.id.desc())).all()
    groups = db.scalars(select(TemplateGroup).where(or_(
        TemplateGroup.company_id == company_id, TemplateGroup.is_platform.is_(True),
    )).order_by(TemplateGroup.is_platform.desc(), TemplateGroup.name)).all()
    return {"items": templates, "groups": [{"id": item.id, "name": item.name} for item in groups]}


@app.get("/admin/data/creative-resources")
def admin_data_creative_resources(
    company_id: int = Query(ge=1),
    resource_type: Literal["prompts", "white-images"] = "prompts",
    creator_id: int | None = Query(None, ge=1), template_id: int | None = Query(None, ge=1),
    query: str = Query("", max_length=1000),
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=200),
    user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db),
):
    admin_company_read_scope(db, company_id)
    resource = UserTemplatePrompt if resource_type == "prompts" else UserTemplateWhiteImage
    conditions = [resource.company_id == company_id]
    if resource_type == "white-images":
        conditions.append(UserTemplateWhiteImage.deleted_at.is_(None))
    if creator_id is not None:
        conditions.append(resource.user_id == creator_id)
    if template_id is not None:
        conditions.append(resource.template_id == template_id)
    if keyword := query.strip():
        match = resource.name.icontains(keyword, autoescape=True)
        if resource_type == "prompts":
            match = or_(match, resource.content.icontains(keyword, autoescape=True))
        conditions.append(match)
    total = db.scalar(select(func.count()).select_from(resource).where(*conditions)) or 0
    statement = select(resource, User.name, ProductTemplate.name).outerjoin(
        User, and_(User.id == resource.user_id, User.company_id == company_id),
    ).outerjoin(ProductTemplate, and_(
        ProductTemplate.id == resource.template_id,
        or_(ProductTemplate.company_id == company_id, ProductTemplate.is_platform.is_(True)),
    )).where(*conditions).order_by(resource.updated_at.desc(), resource.id.desc())
    items = [
        {**serialize_record(item), "user_name": user_name, "template_name": template_name}
        for item, user_name, template_name in db.execute(statement.offset((page - 1) * page_size).limit(page_size))
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@app.get("/admin/data/creative-resources/filters")
def admin_data_creative_resource_filters(
    company_id: int = Query(ge=1),
    user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db),
):
    admin_company_read_scope(db, company_id)
    templates = db.scalars(select(ProductTemplate).where(or_(
        ProductTemplate.company_id == company_id, ProductTemplate.is_platform.is_(True),
    )).order_by(ProductTemplate.id)).all()
    members = db.scalars(select(User).where(User.company_id == company_id).order_by(User.id)).all()
    return {
        "templates": [{"id": item.id, "name": item.name} for item in templates],
        "members": [{"id": item.id, "name": item.name} for item in members],
    }


@app.get("/admin/data/creative-resources/white-image-sizes")
def admin_data_white_image_sizes(
    image_ids: Annotated[list[int], Query(min_length=1, max_length=20)],
    company_id: int = Query(ge=1),
    user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db),
):
    admin_company_read_scope(db, company_id)
    if any(image_id < 1 for image_id in image_ids):
        raise HTTPException(422, "白底图 ID 必须为正整数")
    images = db.execute(select(UserTemplateWhiteImage.id, UserTemplateWhiteImage.image_url).where(
        UserTemplateWhiteImage.company_id == company_id, UserTemplateWhiteImage.id.in_(image_ids),
    )).all()
    if len(images) != len(set(image_ids)):
        raise HTTPException(404, "白底图不存在或不属于所选公司")
    # R2 网络请求前释放只读事务，避免在大小查询期间占用数据库连接。
    db.rollback()
    return {"items": read_white_image_sizes(company_id, [(image_id, url) for image_id, url in images])}


@app.get("/admin/data/materials")
def admin_data_materials(
    company_id: int = Query(ge=1), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=1000),
    creator_id: int | None = Query(None, ge=1), template_id: int | None = Query(None, ge=1),
    usage_status: Literal["all", "unused", "used"] = "unused",
    source_type: Literal["", "ai_created", "local_upload", "imported", "cross_company"] = "",
    user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db),
):
    return list_material_assets(page=page, page_size=page_size, creator_id=creator_id,
        template_id=template_id, usage_status=usage_status, source_type=source_type,
        user=admin_company_read_scope(db, company_id), db=db)


@app.get("/admin/data/shops")
def admin_data_shops(
    company_id: int = Query(ge=1),
    user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db),
):
    return list_product_library_shops(user=admin_company_read_scope(db, company_id), db=db)


@app.get("/admin/data/products")
def admin_data_products(
    company_id: int = Query(ge=1), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=1000),
    category: Literal["products", "top7", "top15", "top30", "potential", "hot", "booming", "stagnant", "new_images"] = "products",
    source_ids: Annotated[list[int] | None, Query()] = None, sku: str | None = None,
    template_id: int | None = Query(None, ge=1), unmatched: bool = False,
    creator_id: int | None = Query(None, ge=1), usage_status: Literal["all", "unused", "used"] = "all",
    user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db),
):
    scope = admin_company_read_scope(db, company_id)
    if category == "stagnant":
        return list_stagnant_materials(page=page, page_size=page_size, creator_id=creator_id, user=scope, db=db)
    if category == "new_images":
        return list_new_images(page=page, page_size=page_size, creator_id=creator_id,
                               usage_status=usage_status, user=scope, db=db)
    if category != "products":
        return list_product_library_rankings(category=category, page=page, page_size=page_size,
                                             source_ids=source_ids, user=scope, db=db)
    return list_product_library(page=page, page_size=page_size, platform=None, site=None, shop_name=None,
        sku=sku, template_id=template_id, unmatched=unmatched, source_ids=source_ids, user=scope, db=db)


@app.get("/admin/data/products/{product_id}/orders")
def admin_data_product_orders(
    product_id: int, company_id: int = Query(ge=1), page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=1000), source_ids: Annotated[list[int] | None, Query()] = None,
    category: Literal["top7", "top15", "top30", "potential", "hot", "booming"] | None = None,
    snapshot_date: str | None = None,
    user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db),
):
    return list_product_library_orders(product_id=product_id, page=page, page_size=page_size,
        source_ids=source_ids, category=category, snapshot_date=snapshot_date,
        user=admin_company_read_scope(db, company_id), db=db)


@app.post("/admin/companies")
def create_admin_company(payload: AdminCompanyCreate, user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db)):
    if db.scalar(select(Company.id).where(Company.name == payload.name.strip())):
        raise HTTPException(400, "公司名称已存在")
    if db.scalar(select(User.id).where(User.email == payload.admin_email)):
        raise HTTPException(400, "管理员邮箱已存在")
    company = Company(name=payload.name.strip())
    db.add(company); db.flush()
    admin = User(company_id=company.id, email=str(payload.admin_email), name=payload.admin_name.strip(), password_hash=hash_password(payload.admin_password), role=Role.COMPANY_ADMIN)
    db.add(admin)
    db.commit(); db.refresh(company)
    return {"id": company.id, "name": company.name}


@app.put("/admin/companies/{company_id}/admins/{admin_id}/password")
def update_company_admin_password(company_id: int, admin_id: int, payload: AdminPasswordUpdate, user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db)):
    admin = db.get(User, admin_id)
    if not admin or admin.company_id != company_id or admin.role != Role.COMPANY_ADMIN:
        raise HTTPException(404, "公司管理员账号不存在")
    admin.password_hash = hash_password(payload.password)
    admin.token_version += 1
    db.commit()
    return {"id": admin.id}


@app.put("/admin/ai-providers/{provider}")
def update_ai_provider(provider: str, payload: AIProviderSettingUpdate, user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db)):
    setting = db.get(AIProviderSetting, provider)
    if not setting:
        raise HTTPException(404, "模型提供方不存在")
    if payload.is_default and not payload.enabled:
        raise HTTPException(400, "默认模型必须处于启用状态")
    if payload.is_default:
        for item in db.scalars(select(AIProviderSetting)).all():
            item.is_default = False
    setting.model = payload.model.strip(); setting.enabled = payload.enabled; setting.is_default = payload.is_default
    setting.images_per_task = payload.images_per_task
    if setting.is_default is False and not db.scalar(select(AIProviderSetting).where(AIProviderSetting.is_default.is_(True), AIProviderSetting.provider != provider)) and payload.enabled:
        setting.is_default = True
    db.commit(); db.refresh(setting)
    return serialize_record(setting)


@app.get("/admin/task-queue-settings")
def get_task_queue_settings(user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db)):
    setting = db.get(TaskQueueSetting, 1)
    if not setting:
        setting = TaskQueueSetting(id=1, submit_interval_ms=1000, result_interval_ms=5000)
        db.add(setting); db.commit(); db.refresh(setting)
    return serialize_record(setting)


@app.put("/admin/task-queue-settings")
def update_task_queue_settings(payload: TaskQueueSettingUpdate, user: User = Depends(require_roles(Role.SUPER_ADMIN)), db: Session = Depends(get_db)):
    setting = db.get(TaskQueueSetting, 1) or TaskQueueSetting(id=1)
    setting.submit_interval_ms = payload.submit_interval_ms
    setting.result_interval_ms = payload.result_interval_ms
    for field in ("result_concurrency", "image_conversion_concurrency", "image_download_mbps", "image_upload_mbps"):
        value = getattr(payload, field)
        if value is not None:
            setattr(setting, field, value)
    db.add(setting); db.commit(); db.refresh(setting)
    return serialize_record(setting)


def map_task_results(task: PodTask, urls: list[str]) -> list[dict]:
    """按任务内印花顺序映射第三方结果，拒绝无法无歧义对应的响应。"""
    parameters = task.parameters or {}
    print_urls = list(parameters.get("print_urls") or ([parameters["print_url"]] if parameters.get("print_url") else []))
    source_urls = list(parameters.get("reference_urls") or print_urls)
    if not source_urls or not urls:
        raise ProviderError("模型未返回可映射的印花结果")
    if task.task_type != "sku_image":
        return [{"source_urls": source_urls, "result_urls": urls}]
    if len(print_urls) == 1:
        return [{"print_url": print_urls[0], "result_urls": urls}]
    if len(urls) % len(print_urls) != 0:
        raise ProviderError("模型返回结果数无法与任务印花逐一对应，请将单个任务印花图数量设为 1")
    per_print = len(urls) // len(print_urls)
    return [
        {"print_url": print_url, "result_urls": urls[index * per_print:(index + 1) * per_print]}
        for index, print_url in enumerate(print_urls)
    ]
async def persist_generated_images(urls: list[str], company_id: int, task_id: int) -> list[str]:
    """所有最终结果保存到自有图片存储，按内容复用。"""
    def persist():
        with SessionLocal() as db:
            return [ingest_url(db, company_id, url, release_before_storage=True).url for url in urls]
    return await asyncio.to_thread(persist)


@app.post("/tasks")
def create_task(payload: PodTaskCreate, user: User = Depends(creative_user), db: Session = Depends(get_db)):
    from .supply_common import lock_company
    lock_company(db, user.company_id)
    template = get_usable_template(db, user, payload.template_id)
    white_image_query = select(UserTemplateWhiteImage).where(
        UserTemplateWhiteImage.id == payload.white_image_id,
        UserTemplateWhiteImage.company_id == user.company_id,
        UserTemplateWhiteImage.template_id == template.id,
        UserTemplateWhiteImage.deleted_at.is_(None),
    )
    if user.role not in DESIGN_ROLES:
        white_image_query = white_image_query.where(UserTemplateWhiteImage.user_id == user.id)
    white_image = db.scalar(white_image_query)
    if not white_image:
        raise HTTPException(400, "请选择当前模板下本公司的有效产品白底图" if user.role in DESIGN_ROLES
                            else "请选择当前模板下自己的产品白底图")
    if not registered_image_url(white_image.image_url, user.company_id, db):
        raise HTTPException(400, "所选产品白底图地址无效，请重新上传")
    raw_print_urls = payload.print_urls or ([payload.print_url] if payload.print_url else [])
    print_urls = list(dict.fromkeys(url for url in raw_print_urls if url))
    if not print_urls:
        raise HTTPException(400, "请至少上传一张印花图")
    if len(print_urls) > 500:
        raise HTTPException(400, "单次印花贴合最多支持 500 张图片")
    if payload.creative_task_id is not None:
        validate_task_association(db, user, payload.creative_task_id, payload.creative_material_image_ids, print_urls)
    if any(not registered_image_url(url, user.company_id, db) for url in print_urls):
        raise HTTPException(400, "印花图必须通过当前公司的图片上传接口保存")
    provider = None
    if payload.provider:
        provider = db.get(AIProviderSetting, payload.provider)
        if not provider or not provider.enabled:
            raise HTTPException(400, "所选 AI 模型不存在或未启用")
    else:
        provider = db.scalar(select(AIProviderSetting).where(AIProviderSetting.is_default.is_(True), AIProviderSetting.enabled.is_(True)))
    if not provider:
        raise HTTPException(400, "暂无已启用的默认 AI 模型，请联系超级管理员配置")
    credential = db.scalar(select(UserAIProviderCredential).where(
        UserAIProviderCredential.company_id == user.company_id,
        UserAIProviderCredential.user_id == user.id,
        UserAIProviderCredential.provider == provider.credential_provider,
    ))
    if not credential:
        raise HTTPException(400, f"尚未配置个人 {provider.display_name} 平台密钥，请联系公司管理员配置")
    images_per_task = max(1, provider.images_per_task or 1)
    chunks = [print_urls[start:start + images_per_task] for start in range(0, len(print_urls), images_per_task)]
    style = style_for_white_image(db, white_image)
    common_parameters = payload.model_dump(exclude={
        "print_urls", "print_url", "white_image_id", "creative_task_id", "creative_material_image_ids",
    }) | {
        "style_id": style.id,
        "white_image_id": white_image.id,
        "white_image_name": white_image.name,
        "white_image_url": white_image.image_url,
        "quality": "1K",
        "ratio": image_task_ratio(provider, payload.ratio),
    }
    tasks = [
        PodTask(
            company_id=user.company_id,
            template_id=template.id,
            created_by=user.id,
            task_type="sku_image",
            creative_task_id=payload.creative_task_id,
            status=TaskStatus.QUEUED,
            parameters=common_parameters | {"print_urls": chunk, "print_url": chunk[0]},
            result_urls=[],
            result_map=[],
            provider=provider.provider,
            provider_model=provider.model,
        )
        for chunk in chunks
    ]
    db.add_all(tasks); db.commit()
    for task in tasks:
        db.refresh(task)
    return {"items": [serialize_record(task) for task in tasks], "total": len(tasks)}


@app.get("/ai-providers")
def list_available_ai_providers(user: User = Depends(creative_user), db: Session = Depends(get_db)):
    """运营端查看可用模型及个人密钥配置状态，不暴露任何凭据内容。"""
    configured_providers = set(db.scalars(select(UserAIProviderCredential.provider).where(
        UserAIProviderCredential.company_id == user.company_id,
        UserAIProviderCredential.user_id == user.id,
    )).all())
    return [
        {
            "provider": setting.provider,
            # 多个模型可复用同一平台凭据；成员管理据此只提供一次配置入口。
            "credential_provider": setting.credential_provider,
            "display_name": setting.display_name,
            "model": setting.model,
            "is_default": setting.is_default,
            "images_per_task": setting.images_per_task,
            "credential_configured": setting.credential_provider in configured_providers,
        }
        for setting in db.scalars(select(AIProviderSetting).where(AIProviderSetting.enabled.is_(True)).order_by(AIProviderSetting.provider)).all()
    ]


def reset_failed_task(task: PodTask) -> None:
    """清除上一次执行结果，使失败任务可以按原参数重新提交。"""
    task.storage_context = None
    task.provider_result_urls = None
    task.status = TaskStatus.QUEUED
    task.provider_task_id = None
    task.failure_reason = None
    task.result_urls = []
    task.result_map = []
    task.selected_result_url = None
    task.failure_ignored = False
    task.submit_attempts = 0
    task.submitted_at = None
    task.completed_at = None


def requeue_failed_tasks(db, tasks: list[PodTask], *, regenerate: bool):
    image_failures = failed_conversion_tasks(db, tasks)
    if image_failures and not regenerate:
        raise HTTPException(409, "部分原图已无法使用，请确认重新作图")
    for task in tasks:
        reset_failed_task(task)
        if task.id in image_failures:
            task.storage_context = {"regenerate": True}


@app.post("/tasks/batch-retry")
def batch_retry_tasks(payload: TaskBatchRetry, user: User = Depends(creative_user), db: Session = Depends(get_db)):
    """校验全部所选任务后，重新提交作图。"""
    task_ids = list(dict.fromkeys(payload.task_ids))
    tasks = list(db.scalars(select(PodTask).where(PodTask.id.in_(task_ids)).order_by(PodTask.id).with_for_update()))
    if len(tasks) != len(task_ids) or any(not can_access_task(task, user) for task in tasks):
        raise HTTPException(404, "任务不存在")
    non_failed_ids = [task.id for task in tasks if task.status != TaskStatus.FAILED]
    if non_failed_ids:
        raise HTTPException(400, f"只有失败任务可以重试：{', '.join(map(str, non_failed_ids))}")
    requeue_failed_tasks(db, tasks, regenerate=payload.regenerate)
    db.commit()
    return {"total": len(tasks), "task_ids": task_ids}


@app.post("/tasks/{task_id}/retry")
def retry_task(task_id: int, user: User = Depends(creative_user), db: Session = Depends(get_db), regenerate: bool = False):
    """重新提交失败的作图。"""
    task = db.scalar(select(PodTask).where(PodTask.id == task_id).with_for_update())
    if not can_access_task(task, user):
        raise HTTPException(404, "任务不存在")
    if task.status != TaskStatus.FAILED:
        raise HTTPException(400, "只有失败任务可以重试")
    requeue_failed_tasks(db, [task], regenerate=regenerate)
    db.commit(); db.refresh(task)
    return serialize_record(task)


@app.post("/tasks/{task_id}/claim-materials")
def claim_task_materials(task_id: int, payload: ClaimMaterials, user: User = Depends(creative_user), db: Session = Depends(get_db)):
    task = db.get(PodTask, task_id)
    if not can_access_task(task, user):
        raise HTTPException(404, "任务不存在")
    if task.status not in (TaskStatus.AWAITING_SELECTION, TaskStatus.COMPLETED) or not task.result_urls:
        raise HTTPException(400, "任务尚未生成可领取的图片")
    selected_urls = list(dict.fromkeys(source_result_url(db, task, url) for url in payload.result_urls))
    if any(not url or url not in task.result_urls for url in selected_urls):
        raise HTTPException(400, "包含不属于该任务的图片")
    claimed_count = 0
    duplicates = 0
    results = []
    if selected_urls:
        template = db.get(ProductTemplate, task.template_id)
        owner = db.get(User, task.created_by)
        if not template or not owner:
            raise HTTPException(400, "任务缺少产品模板或创作人信息")
        validate_material_sku_source(template, owner)
        for url in selected_urls:
            require_prepared(db, task.company_id, url)
        for url in selected_urls:
            image_file = ingest_url(db, task.company_id, url)
            result = create_material(db, image_file=image_file, template=template, owner=owner,
                is_infringing=payload.is_infringing, style_id=task_style_id(db, task),
                request_key=hashlib.sha256(f"claim:{user.id}:{task_id}:{payload.request_key}:{url}".encode()).hexdigest(),
                force_create=payload.force_create, source_type="ai_created", source_task_id=task.id,
                name=f"AI 创作 #{task.id}")
            claimed_count += result["outcome"] == "created"
            duplicates += result["outcome"] == "duplicate"
            results.append({**result, "url": url})
    if task.status == TaskStatus.AWAITING_SELECTION:
        task.selected_result_url = selected_urls[0] if selected_urls else None
        task.status = TaskStatus.COMPLETED
    db.commit()
    return {"claimed": claimed_count, "duplicates": duplicates, "items": results,
        "message": f"已创建 {claimed_count} 张素材，重复跳过 {duplicates} 张"}


def resolve_product_library_sources(db: Session, user: User, sources: list[ProductLibraryDraftSource], *, lock: bool = False):
    keys = [(source.source_type, source.id) for source in sources]
    if len(set(keys)) != len(keys):
        raise HTTPException(400, "同一来源记录不能重复选择或用于多个组合")
    resolved = {}
    for source_type, model in (("product", ProductLibraryProduct), ("material", MaterialAsset)):
        ids = [source.id for source in sources if source.source_type == source_type]
        if not ids:
            continue
        stmt = select(model).where(model.company_id == user.company_id, model.id.in_(ids))
        if source_type == "product":
            stmt = stmt.join(ProductLibrarySource, ProductLibrarySource.id == model.source_id).where(ProductLibrarySource.company_id == user.company_id)
            scope = product_library_source_scope(user)
            if scope is not None:
                stmt = stmt.where(scope)
        elif is_operator(user):
            stmt = stmt.where(MaterialAsset.claimed_by.in_(product_library_visible_member_ids(user)))
        if lock:
            stmt = stmt.with_for_update()
        resolved.update({(source_type, record.id): record for record in db.scalars(stmt).all()})
    if len(resolved) != len(keys):
        raise HTTPException(400, "包含不存在或无权使用的产品库数据")
    return [resolved[key] for key in keys]


def validate_product_library_draft_records(records, template):
    if any(record.template_id != template.id for record in records):
        raise HTTPException(400, "请选择属于同一有效产品模板的数据")
    if any(not record.sku or not record.sku.strip() or not library_record_image(record).strip() for record in records):
        raise HTTPException(400, "所选数据缺少图片或 SKU，请修正后再创建")
    skus = [record.sku.strip() for record in records]
    if len(set(skus)) != len(skus):
        raise HTTPException(400, "同一草稿不能包含重复 SKU，请调整选择")


def library_record_image(record):
    return (record.url if isinstance(record, MaterialAsset) else record.image_url) or ""


def build_product_library_draft(user, template, records, title, description):
    return ProductDraft(
        company_id=user.company_id, shop_id=None, template_id=template.id, workflow_stage="pending",
        title=title, product_description=description, size_chart_url=template.size_chart_url,
        image_urls=[library_record_image(record) for record in records[:9]],
        sku_items=[{"image_url": library_record_image(record), "size": None, "sku": record.sku,
            **({"product_library_image_url": record.image_url} if isinstance(record, ProductLibraryProduct) else {})}
            for record in records],
        created_by=user.id, updated_by=user.id,
    )


@app.post("/drafts/from-product-library")
def create_draft_from_product_library(payload: ProductLibraryDraftCreate,
    user: User = Depends(require_roles(Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER)), db: Session = Depends(get_db)):
    template = get_company_template(db, user, payload.template_id)
    records = resolve_product_library_sources(db, user, payload.sources, lock=True)
    validate_product_library_draft_records(records, template)
    draft = build_product_library_draft(user, template, records, payload.title,
        payload.product_description.strip() if payload.product_description else None)
    db.add(draft)
    db.flush()
    adopt_record(db, draft, user, payload.generation_id, platform=payload.title_platform)
    for record in records:
        if isinstance(record, MaterialAsset):
            record.usage_status = "used"
    db.commit(); db.refresh(draft)
    return serialize_record(draft)


@app.post("/drafts/from-product-library/batch")
def create_drafts_from_product_library_batch(payload: ProductLibraryDraftBatchCreate,
    user: User = Depends(require_roles(Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER)), db: Session = Depends(get_db)):
    sources = [source for group in payload.groups for source in group.sources]
    if len(sources) > MAX_PRODUCT_LIBRARY_SELECTION:
        raise HTTPException(400, f"一次最多选择 {MAX_PRODUCT_LIBRARY_SELECTION} 条数据")
    template = get_company_template(db, user, payload.template_id)
    records = resolve_product_library_sources(db, user, sources, lock=True)
    drafts, offset = [], 0
    for group in payload.groups:
        group_records = records[offset:offset + len(group.sources)]
        offset += len(group.sources)
        validate_product_library_draft_records(group_records, template)
        drafts.append(build_product_library_draft(user, template, group_records, group.title, template.product_description))
    db.add_all(drafts)
    db.flush()
    for draft, group in zip(drafts, payload.groups):
        adopt_record(db, draft, user, group.generation_id, platform=payload.title_platform)
    for record in records:
        if isinstance(record, MaterialAsset):
            record.usage_status = "used"
    db.commit()
    for draft in drafts:
        db.refresh(draft)
    return {"total": len(drafts), "drafts": [serialize_record(draft) for draft in drafts]}


def get_title_generation_api_key(db: Session, user: User) -> str:
    credential = db.scalar(select(UserAIProviderCredential).where(
        UserAIProviderCredential.company_id == user.company_id,
        UserAIProviderCredential.user_id == user.id,
        UserAIProviderCredential.provider == "deepseek",
    ))
    if not credential:
        raise HTTPException(400, "尚未配置个人 DeepSeek 密钥，请联系公司管理员在成员管理中配置")
    return decrypt_secret(credential.secret_encrypted)


@app.post("/product-library/generate-draft-title")
async def generate_product_library_draft_title(payload: ProductLibraryTitleGenerate,
    user: User = Depends(require_roles(Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER)), db: Session = Depends(get_db)):
    record = resolve_product_library_sources(db, user, [payload])[0]
    if record.template_id is None:
        raise HTTPException(400, "请先匹配有效产品模板")
    template = get_company_template(db, user, record.template_id)
    validate_product_library_draft_records([record], template)
    api_key = get_title_generation_api_key(db, user)
    try:
        result = await generate_single(db, user, template, library_record_image(record), payload) if payload.method == 'library' else None
        return result if result is not None else {"title": await generate_draft_title((template.title_template or "").strip(), library_record_image(record), api_key, additional_requirements=payload.additional_requirements)}
    except ProviderError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/drafts/from-material-assets")
def create_draft_from_material_assets(payload: MaterialDraftCreate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """用素材库中选定的一张或多张图片创建商品草稿。"""
    asset_ids = list(dict.fromkeys(payload.material_asset_ids))
    assets = db.scalars(select(MaterialAsset).where(
        MaterialAsset.company_id == user.company_id,
        MaterialAsset.id.in_(asset_ids),
        *([MaterialAsset.claimed_by == user.id] if is_operator(user) else []),
    )).all()
    if len(assets) != len(asset_ids):
        raise HTTPException(400, "包含不存在或无权使用的素材")
    assets_by_id = {asset.id: asset for asset in assets}
    assets = [assets_by_id[asset_id] for asset_id in asset_ids]
    if any(not asset.sku for asset in assets):
        raise HTTPException(400, "包含无 SKU 的历史素材，请重新上传或领取后再创建商品草稿")
    template = get_company_template(db, user, payload.template_id)
    if any(asset.template_id != template.id for asset in assets):
        raise HTTPException(400, "创建商品草稿时只能使用属于所选产品模板的素材")
    draft = build_product_library_draft(user, template, assets, payload.title,
        payload.product_description.strip() if payload.product_description else None)
    db.add(draft)
    db.flush()
    adopt_record(db, draft, user, payload.generation_id, platform=payload.title_platform)
    for asset in assets:
        asset.usage_status = "used"
    db.commit(); db.refresh(draft)
    return serialize_record(draft)


@app.post("/drafts/from-material-assets/batch")
def create_drafts_from_material_assets_batch(payload: MaterialDraftBatchCreate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """将素材按已预览的分组原子创建多个商品草稿，支持复用已使用素材。"""
    template = get_company_template(db, user, payload.template_id)
    groups = [(list(dict.fromkeys(group.material_asset_ids)), group.title) for group in payload.groups]
    if any(len(asset_ids) != len(group.material_asset_ids) for (asset_ids, _title), group in zip(groups, payload.groups)):
        raise HTTPException(400, "同一分组不能重复选择素材")
    all_ids = [asset_id for asset_ids, _title in groups for asset_id in asset_ids]
    if len(set(all_ids)) != len(all_ids):
        raise HTTPException(400, "同一素材不能用于多个组合")
    if len(all_ids) > MAX_PRODUCT_LIBRARY_SELECTION:
        raise HTTPException(400, f"一次最多选择 {MAX_PRODUCT_LIBRARY_SELECTION} 张素材")
    stmt = select(MaterialAsset).where(
        MaterialAsset.company_id == user.company_id,
        MaterialAsset.id.in_(all_ids),
        *([MaterialAsset.claimed_by == user.id] if is_operator(user) else []),
    ).with_for_update()
    assets_by_id = {asset.id: asset for asset in db.scalars(stmt).all()}
    if len(assets_by_id) != len(all_ids):
        raise HTTPException(400, "包含不存在或无权使用的素材")
    if any(not asset.sku for asset in assets_by_id.values()):
        raise HTTPException(400, "包含无 SKU 的历史素材，请重新上传或领取后再创建商品草稿")
    if any(asset.template_id != template.id for asset in assets_by_id.values()):
        raise HTTPException(400, "组合创建时只能使用属于所选产品模板的素材")
    drafts = []
    for asset_ids, title in groups:
        assets = [assets_by_id[asset_id] for asset_id in asset_ids]
        drafts.append(build_product_library_draft(user, template, assets, title, template.product_description))
    db.add_all(drafts)
    db.flush()
    for draft, group in zip(drafts, payload.groups):
        adopt_record(db, draft, user, group.generation_id, platform=payload.title_platform)
    for asset in assets_by_id.values():
        asset.usage_status = "used"
    db.commit()
    for draft in drafts:
        db.refresh(draft)
    return {"total": len(drafts), "drafts": [serialize_record(draft) for draft in drafts]}


@app.post("/templates/{template_id}/generate-draft-title")
async def generate_material_draft_title(template_id: int, payload: DraftTitleGenerate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    template = get_company_template(db, user, template_id)
    asset_filters = [MaterialAsset.company_id == user.company_id, MaterialAsset.url == payload.image_url,
                     MaterialAsset.template_id == template.id]
    if is_operator(user):
        asset_filters.append(MaterialAsset.claimed_by == user.id)
    asset = db.scalar(select(MaterialAsset).where(*asset_filters))
    if not asset:
        raise HTTPException(400, "请使用当前公司素材库中的首图生成标题")
    api_key = get_title_generation_api_key(db, user)
    try:
        result = await generate_single(db, user, template, payload.image_url, payload) if payload.method == 'library' else None
        return result if result is not None else {"title": await generate_draft_title((template.title_template or "").strip(), payload.image_url, api_key, additional_requirements=payload.additional_requirements)}
    except ProviderError as exc:
        raise HTTPException(502, str(exc)) from exc


def get_accessible_draft(db: Session, user: User, draft_id: int) -> ProductDraft:
    draft = db.get(ProductDraft, draft_id)
    if not can_access_draft(draft, user) or (draft.shop_id is not None and draft.shop_id not in allowed_shop_ids(db, user)):
        raise HTTPException(404, "商品草稿不存在")
    return draft


def image_task_provider(db: Session, user: User, provider_name: str | None) -> AIProviderSetting:
    provider = db.get(AIProviderSetting, provider_name) if provider_name else db.scalar(
        select(AIProviderSetting).where(AIProviderSetting.is_default.is_(True), AIProviderSetting.enabled.is_(True))
    )
    if not provider or not provider.enabled:
        raise HTTPException(400, "所选 AI 模型不存在或未启用")
    credential = db.scalar(select(UserAIProviderCredential).where(
        UserAIProviderCredential.company_id == user.company_id,
        UserAIProviderCredential.user_id == user.id,
        UserAIProviderCredential.provider == provider.credential_provider,
    ))
    if not credential:
        raise HTTPException(400, f"尚未配置个人 {provider.display_name} 平台密钥，请联系公司管理员配置")
    return provider


def image_task_ratio(provider: AIProviderSetting, requested_ratio: str) -> str:
    """GPT Image 2 固定生成 1024 方图，任务与提示词使用对应比例。"""
    return "1:1" if provider.model == "gpt-image-2" else requested_ratio


def draft_sku_carousel_items(draft: ProductDraft) -> list[dict]:
    """未自定义轮播图时，以 SKU 图顺序生成默认轮播图，平台最多展示 9 张。"""
    items: list[dict] = []
    seen_skus: set[str] = set()
    seen_urls: set[str] = set()
    for raw in draft.sku_items or []:
        sku = str(raw.get("sku") or "").strip()
        image_url = str(raw.get("image_url") or "").strip()
        if not sku or not image_url or sku in seen_skus or image_url in seen_urls:
            continue
        seen_skus.add(sku)
        seen_urls.add(image_url)
        items.append({"sku": sku, "image_url": image_url, "task_id": None, "source_type": "sku"})
        if len(items) == 9:
            break
    return items


def draft_base_carousel_items(draft: ProductDraft) -> list[dict]:
    """返回首图覆盖之前的有效轮播图；没有自定义编排时回退 SKU 图。"""
    custom_items = [dict(item) for item in (draft.carousel_items or []) if item.get("image_url")]
    return custom_items or draft_sku_carousel_items(draft)


def draft_main_image_reference_urls(draft: ProductDraft) -> tuple[list[str], list[str]]:
    """首图参考素材分开读取：已采用的轮播图，以及全部原始 SKU 图。"""
    carousel_urls = list(dict.fromkeys(
        str(item.get("image_url")).strip()
        for item in (draft.carousel_items or [])
        if item.get("image_url") and item.get("source_type") not in {"sku", "main_image"}
    ))
    sku_urls = list(dict.fromkeys(
        str(item.get("image_url")).strip()
        for item in (draft.sku_items or []) if item.get("image_url")
    ))
    return carousel_urls, sku_urls


def choose_main_image_references(
    mode: str, requested: list[str], carousel_urls: list[str], sku_urls: list[str],
    *, legacy_random_pool: list[str] | None = None,
) -> tuple[list[str], str]:
    """按来源选图；新轮播图随机模式在来源为空时逐草稿回退到 SKU 图。"""
    if mode == "manual":
        if not requested:
            raise HTTPException(400, "请手动选择至少一张首图参考图")
        if len(requested) > 9:
            raise HTTPException(400, "首图参考图最多选择 9 张")
        if any(url not in set(carousel_urls) | set(sku_urls) for url in requested):
            raise HTTPException(400, "包含无效的首图参考图")
        return requested, mode
    if mode == "random_sku":
        pool, effective_mode = sku_urls, mode
    elif mode == "random_carousel":
        pool = carousel_urls or sku_urls
        effective_mode = mode if carousel_urls else "random_sku"
    else:
        pool, effective_mode = legacy_random_pool or carousel_urls or sku_urls, mode
    if not pool:
        raise HTTPException(400, "缺少可用于制作首图的轮播图或 SKU 图")
    return random.sample(pool, min(3, len(pool))), effective_mode


def draft_working_images(draft: ProductDraft) -> list[str]:
    """图片工作台当前编排；第 1 张就是首图。"""
    return list(dict.fromkeys(item["image_url"] for item in draft_base_carousel_items(draft)))


def draft_confirmed_images(draft: ProductDraft) -> list[str]:
    """正式发布图片；历史空值和未制作草稿统一回退到 SKU 图。"""
    confirmed = [str(url).strip() for url in (draft.image_urls or []) if str(url).strip()]
    return list(dict.fromkeys(confirmed or [item["image_url"] for item in draft_sku_carousel_items(draft)]))


def draft_published_images(draft: ProductDraft) -> list[str]:
    """兼容旧调用名：返回图片工作台当前有效编排。"""
    return draft_working_images(draft)


DRAFT_TABS = ("all", "pending", "carousel_pending", "main_image_pending", "ready_to_publish", "published")


def draft_task_summary(tasks: list[PodTask], task_type: str | None = None) -> dict:
    """商品草稿列表的轻量任务摘要；失败只有未忽略时才会阻塞流程。"""
    image_tasks = [task for task in tasks if task.task_type in {"carousel", "main_image"} and (task_type is None or task.task_type == task_type)]
    failed = [task for task in image_tasks if task.status == TaskStatus.FAILED and not task.failure_ignored]
    return {
        "total": len(image_tasks),
        "queued": sum(task.status == TaskStatus.QUEUED for task in image_tasks),
        "running": sum(task.status in (TaskStatus.RUNNING, TaskStatus.PROCESSING_IMAGES) for task in image_tasks),
        "awaiting_selection": sum(task.status == TaskStatus.AWAITING_SELECTION for task in image_tasks),
        "completed": sum(task.status == TaskStatus.COMPLETED for task in image_tasks),
        "failed": len(failed),
        "failure_reasons": [PUBLIC_FAILURE if "张图片处理失败：" in task.failure_reason else task.failure_reason
                            for task in failed if task.failure_reason][:3],
    }


def draft_work_status(summary: dict) -> str:
    # 未处理的失败优先于执行中，避免草稿在列表中被掩盖而遗漏人工处理。
    if summary["failed"]:
        return "failed"
    if not summary["total"]:
        return "not_started"
    if summary["queued"] or summary["running"]:
        return "in_progress"
    if summary["awaiting_selection"]:
        return "awaiting_review"
    return "not_started"


def draft_display_tab(draft: ProductDraft, summary: dict) -> str:
    if draft.workflow_stage == "published" or draft.tiktok_collect_box_id:
        return "published"
    return draft.workflow_stage if draft.workflow_stage in DRAFT_TABS else "pending"


def draft_view(draft: ProductDraft, user_names: dict[int, str], tasks: list[PodTask]) -> dict:
    summary = draft_task_summary(tasks)
    carousel_summary = draft_task_summary(tasks, "carousel")
    main_image_summary = draft_task_summary(tasks, "main_image")
    return serialize_record(draft) | {
        "image_urls": draft_confirmed_images(draft),
        "created_by_name": user_names.get(draft.created_by, "历史记录缺失"),
        "updated_by_name": user_names.get(draft.updated_by, "历史记录缺失"),
        "display_tab": draft_display_tab(draft, summary),
        "image_task_summary": summary,
        "carousel_task_summary": carousel_summary | {"work_status": draft_work_status(carousel_summary)},
        "main_image_task_summary": main_image_summary | {"work_status": draft_work_status(main_image_summary)},
    }


def draft_image_task_views(db: Session, user: User, draft_id: int, task_type: str, limit: int = 20, include_details: bool = False) -> list[dict]:
    """返回该草稿下指定类型的图片任务，字段与任务中心列表保持一致。

    parameters 是 JSON 列，不同数据库的 JSON 取值语法不一致，这里先按可见范围
    取最近的任务再在应用层过滤 draft_id，避免绑定具体方言。
    """
    filters = [PodTask.task_type == task_type]
    if user.role != Role.SUPER_ADMIN:
        filters.append(PodTask.company_id == user.company_id)
    if is_operator(user):
        filters.append(PodTask.created_by == user.id)
    rows = db.scalars(select(PodTask).where(*filters).order_by(PodTask.id.desc()).limit(300)).all()
    matched = [task for task in rows if task.draft_id == draft_id or (task.parameters or {}).get("draft_id") == draft_id][:limit]
    prefetch_candidate_views(db, matched)
    if not matched:
        return []
    creator_ids = {task.created_by for task in matched}
    creator_names = {member.id: member.name for member in db.scalars(select(User).where(User.id.in_(creator_ids))).all()} if creator_ids else {}
    template_ids = {task.template_id for task in matched}
    template_names = {template.id: template.name for template in db.scalars(select(ProductTemplate).where(ProductTemplate.id.in_(template_ids))).all()} if template_ids else {}
    image_failures = failed_conversion_tasks(db, matched)
    return [
        serialize_task_view(task, creator_names.get(task.created_by, "历史记录缺失"), template_names.get(task.template_id, "历史模板已删除"), user,
                            include_details=include_details, image_failed=task.id in image_failures)
        for task in matched
    ]


@app.get("/drafts/{draft_id}/image-workspace")
def get_draft_image_workspace(draft_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    draft = get_accessible_draft(db, user, draft_id)
    using_sku_fallback = not bool(draft.carousel_items)
    return draft_view(draft, {}, [*draft_image_task_views_raw(db, user, draft.id)]) | {
        "carousel_items": draft_base_carousel_items(draft),
        "using_sku_fallback": using_sku_fallback,
        "published": bool(draft.miaoshou_collect_box_id or draft.tiktok_collect_box_id),
        "published_image_urls": draft_confirmed_images(draft),
        "working_image_urls": draft_working_images(draft),
        "carousel_tasks": draft_image_task_views(db, user, draft.id, "carousel"),
        "main_image_tasks": draft_image_task_views(db, user, draft.id, "main_image"),
    }


@app.get("/drafts/batch-image-review")
def get_batch_image_review(draft_ids: list[int] = Query(min_length=1, max_length=100), task_type: str = Query(pattern="^(carousel|main_image)$"), user: User = Depends(current_user), db: Session = Depends(get_db)):
    """批量审核所需的候选图详情；列表页摘要不含全部候选图。"""
    if len(set(draft_ids)) != len(draft_ids):
        raise HTTPException(400, "同一草稿不能重复提交")
    drafts = [get_accessible_draft(db, user, draft_id) for draft_id in draft_ids]
    expected_stage = "carousel_pending" if task_type == "carousel" else "main_image_pending"
    if any(draft.workflow_stage != expected_stage for draft in drafts):
        raise HTTPException(400, "所选草稿不在对应的图片制作阶段")
    return {"items": [serialize_record(draft) | {
        "title": draft.title,
        "tasks": draft_image_task_views(db, user, draft.id, task_type, include_details=True),
    } for draft in drafts]}


def draft_image_task_views_raw(db: Session, user: User, draft_id: int) -> list[PodTask]:
    filters = [PodTask.draft_id == draft_id, PodTask.task_type.in_(("carousel", "main_image"))]
    if user.role != Role.SUPER_ADMIN:
        filters.append(PodTask.company_id == user.company_id)
    if is_operator(user):
        filters.append(PodTask.created_by == user.id)
    return db.scalars(select(PodTask).where(*filters).order_by(PodTask.id.desc())).all()


@app.post("/drafts/{draft_id}/image-tasks")
def create_draft_image_tasks(draft_id: int, payload: DraftImageTaskCreate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    draft = get_accessible_draft(db, user, draft_id)
    is_published = bool(draft.workflow_stage == "published" or draft.miaoshou_collect_box_id or draft.tiktok_collect_box_id)
    if not is_published and draft.workflow_stage in {"pending", "ready_to_publish"}:
        raise HTTPException(400, "该草稿当前阶段不能创建图片任务")
    if not is_published and payload.task_type == "carousel" and draft.workflow_stage != "carousel_pending":
        raise HTTPException(400, "该草稿当前不在轮播图制作阶段")
    # 兼容旧入口直接制作首图：视为显式跳过轮播阶段。
    if payload.task_type == "main_image" and draft.workflow_stage == "carousel_pending":
        draft.workflow_stage = "main_image_pending"
    if not is_published and payload.task_type == "main_image" and draft.workflow_stage != "main_image_pending":
        raise HTTPException(400, "该草稿当前不在主图制作阶段")
    if not draft.template_id:
        raise HTTPException(400, "商品草稿缺少产品模板")
    provider = image_task_provider(db, user, payload.provider)
    quality = "1K"
    ratio = image_task_ratio(provider, payload.ratio)
    tasks: list[PodTask] = []
    if payload.task_type == "carousel":
        source_skus = list(dict.fromkeys(sku.strip() for sku in payload.source_skus if sku.strip()))
        if not source_skus:
            raise HTTPException(400, "请至少选择一个 SKU")
        if len(source_skus) > 9:
            raise HTTPException(400, "一次最多选择 9 个 SKU 制作轮播图")
        sku_items = {str(item.get("sku")): item for item in (draft.sku_items or []) if item.get("sku") and item.get("image_url")}
        missing = [sku for sku in source_skus if sku not in sku_items]
        if missing:
            raise HTTPException(400, f"草稿中不存在 SKU：{', '.join(missing)}")
        for sku in source_skus:
            source_url = sku_items[sku]["image_url"]
            tasks.append(PodTask(
                company_id=draft.company_id, template_id=draft.template_id, created_by=user.id,
                draft_id=draft.id,
                task_type="carousel", status=TaskStatus.QUEUED, provider=provider.provider, provider_model=provider.model,
                parameters={
                    "task_type": "carousel", "draft_id": draft.id, "source_sku": sku,
                    "source_image_url": source_url, "reference_urls": [source_url],
                    "ratio": ratio, "quality": quality,
                    "creative_requirement": payload.creative_requirement,
                }, result_urls=[], result_map=[],
            ))
    else:
        carousel_urls, sku_urls = draft_main_image_reference_urls(draft)
        requested_references = list(dict.fromkeys(url.strip() for url in payload.reference_urls if url.strip()))
        if len(requested_references) > 9:
            raise HTTPException(400, "首图参考图最多选择 9 张")
        carousel_tasks = db.scalars(select(PodTask).where(
            PodTask.task_type == "carousel",
            *([] if user.role == Role.SUPER_ADMIN else [PodTask.company_id == draft.company_id]),
            *([PodTask.created_by == user.id] if is_operator(user) else []),
        )).all()
        generated_urls = {
            url
            for task in carousel_tasks
            if isinstance(task.parameters, dict) and task.parameters.get("draft_id") == draft.id
            for url in (task.result_urls or [])
        }
        legacy_carousel_urls = [item.get("image_url") for item in (draft.carousel_items or []) if item.get("image_url")]
        sku_carousel_urls = [item["image_url"] for item in draft_sku_carousel_items(draft)]
        allowed_references = set(legacy_carousel_urls) | set(sku_urls) | generated_urls
        if any(url not in allowed_references for url in requested_references):
            raise HTTPException(400, "首图只能使用当前草稿的轮播图或 SKU 图作为参考")
        references, effective_mode = choose_main_image_references(
            payload.reference_mode, requested_references, carousel_urls, sku_urls,
            legacy_random_pool=requested_references or legacy_carousel_urls or sku_carousel_urls,
        )
        tasks.append(PodTask(
            company_id=draft.company_id, template_id=draft.template_id, created_by=user.id,
            draft_id=draft.id,
            task_type="main_image", status=TaskStatus.QUEUED, provider=provider.provider, provider_model=provider.model,
            parameters={
                "task_type": "main_image", "draft_id": draft.id, "reference_mode": effective_mode,
                "reference_urls": references, "ratio": ratio, "quality": quality,
                "creative_requirement": payload.creative_requirement,
            }, result_urls=[], result_map=[],
        ))
    db.add_all(tasks); db.commit()
    for task in tasks:
        db.refresh(task)
    return {"items": [serialize_record(task) for task in tasks], "total": len(tasks)}


@app.post("/drafts/batch-carousel-tasks")
def create_batch_carousel_tasks(payload: BatchCarouselTaskCreate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """为最多 100 条尚未创建轮播任务的草稿批量创建任务。"""
    draft_ids = [item.draft_id for item in payload.drafts]
    if len(set(draft_ids)) != len(draft_ids):
        raise HTTPException(400, "同一草稿不能重复提交")
    drafts = {draft.id: draft for draft in db.scalars(select(ProductDraft).where(ProductDraft.id.in_(draft_ids))).all()}
    if len(drafts) != len(draft_ids):
        raise HTTPException(404, "包含不存在的商品草稿")
    if any(not can_access_draft(drafts.get(draft_id), user) for draft_id in draft_ids):
        raise HTTPException(404, "包含无权操作的商品草稿")
    existing_task_drafts = {
        task.draft_id
        for task in db.scalars(select(PodTask).where(
            PodTask.draft_id.in_(draft_ids), PodTask.task_type == "carousel",
        )).all()
        if not (task.status == TaskStatus.FAILED and task.failure_ignored)
    }
    if existing_task_drafts:
        raise HTTPException(400, "所选草稿中存在已创建轮播图任务的记录")
    provider = image_task_provider(db, user, payload.provider)
    quality = "1K"
    ratio = image_task_ratio(provider, payload.ratio)
    tasks: list[PodTask] = []
    for selection in payload.drafts:
        draft = drafts[selection.draft_id]
        if draft.workflow_stage != "carousel_pending":
            raise HTTPException(400, f"草稿 #{draft.id} 当前不在待制作轮播图阶段")
        if not draft.template_id:
            raise HTTPException(400, f"草稿 #{draft.id} 缺少产品模板")
        sku_items = {str(item.get("sku")): item for item in (draft.sku_items or []) if item.get("sku") and item.get("image_url")}
        source_skus = list(dict.fromkeys(sku.strip() for sku in selection.source_skus if sku.strip()))
        if not source_skus or any(sku not in sku_items for sku in source_skus):
            raise HTTPException(400, f"草稿 #{draft.id} 包含无效 SKU")
        for sku in source_skus:
            source_url = sku_items[sku]["image_url"]
            tasks.append(PodTask(
                company_id=draft.company_id, template_id=draft.template_id, created_by=user.id, draft_id=draft.id,
                task_type="carousel", status=TaskStatus.QUEUED, provider=provider.provider, provider_model=provider.model,
                parameters={"task_type": "carousel", "draft_id": draft.id, "source_sku": sku, "source_image_url": source_url,
                            "reference_urls": [source_url], "ratio": ratio, "quality": quality,
                            "creative_requirement": payload.creative_requirement}, result_urls=[], result_map=[],
            ))
    db.add_all(tasks); db.commit()
    return {"draft_total": len(draft_ids), "total": len(tasks)}


@app.post("/drafts/batch-main-image-tasks")
def create_batch_main_image_tasks(payload: BatchMainImageTaskCreate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """为最多 100 条未创建首图任务的草稿批量创建首图任务。"""
    draft_ids = [item.draft_id for item in payload.drafts]
    if len(set(draft_ids)) != len(draft_ids):
        raise HTTPException(400, "同一草稿不能重复提交")
    drafts_by_id = {
        draft.id: draft
        for draft in db.scalars(select(ProductDraft).where(ProductDraft.id.in_(draft_ids))).all()
    }
    if len(drafts_by_id) != len(draft_ids) or any(not can_access_draft(drafts_by_id.get(draft_id), user) for draft_id in draft_ids):
        raise HTTPException(404, "包含不存在或无权操作的商品草稿")
    existing_task_drafts = {
        task.draft_id
        for task in db.scalars(select(PodTask).where(
            PodTask.draft_id.in_(draft_ids), PodTask.task_type == "main_image",
        )).all()
        if not (task.status == TaskStatus.FAILED and task.failure_ignored)
    }
    if existing_task_drafts:
        raise HTTPException(400, "所选草稿中存在已创建首图任务的记录")
    provider = image_task_provider(db, user, payload.provider)
    quality = "1K"
    ratio = image_task_ratio(provider, payload.ratio)
    carousel_results_by_draft: dict[int, set[str]] = {draft_id: set() for draft_id in draft_ids}
    for task in db.scalars(select(PodTask).where(PodTask.draft_id.in_(draft_ids), PodTask.task_type == "carousel")).all():
        carousel_results_by_draft.setdefault(task.draft_id, set()).update(task.result_urls or [])

    tasks: list[PodTask] = []
    for selection in payload.drafts:
        draft = drafts_by_id[selection.draft_id]
        if draft.workflow_stage != "main_image_pending":
            raise HTTPException(400, f"草稿 #{draft.id} 当前不在待制作主图阶段")
        if not draft.template_id:
            raise HTTPException(400, f"草稿 #{draft.id} 缺少产品模板")
        carousel_urls, sku_urls = draft_main_image_reference_urls(draft)
        legacy_carousel_urls = [item.get("image_url") for item in (draft.carousel_items or []) if item.get("image_url")]
        sku_carousel_urls = [item["image_url"] for item in draft_sku_carousel_items(draft)]
        allowed_references = set(legacy_carousel_urls) | set(sku_urls) | carousel_results_by_draft.get(draft.id, set())
        requested_references = list(dict.fromkeys(url.strip() for url in selection.reference_urls if url.strip()))
        if len(requested_references) > 9:
            raise HTTPException(400, f"草稿 #{draft.id} 首图参考图最多选择 9 张")
        if any(url not in allowed_references for url in requested_references):
            raise HTTPException(400, f"草稿 #{draft.id} 包含无效的首图参考图")
        try:
            references, effective_mode = choose_main_image_references(
                payload.reference_mode, requested_references, carousel_urls, sku_urls,
                legacy_random_pool=legacy_carousel_urls or sku_carousel_urls,
            )
        except HTTPException as exc:
            raise HTTPException(exc.status_code, f"草稿 #{draft.id} {exc.detail}") from exc
        tasks.append(PodTask(
            company_id=draft.company_id, template_id=draft.template_id, created_by=user.id, draft_id=draft.id,
            task_type="main_image", status=TaskStatus.QUEUED, provider=provider.provider, provider_model=provider.model,
            parameters={"task_type": "main_image", "draft_id": draft.id, "reference_mode": effective_mode,
                        "reference_urls": references, "ratio": ratio, "quality": quality,
                        "creative_requirement": payload.creative_requirement}, result_urls=[], result_map=[],
        ))
    db.add_all(tasks); db.commit()
    return {"draft_total": len(draft_ids), "total": len(tasks)}


@app.post("/drafts/{draft_id}/image-tasks/{task_id}/apply")
def apply_draft_image_result(draft_id: int, task_id: int, payload: DraftImageApply, user: User = Depends(current_user), db: Session = Depends(get_db)):
    draft = get_accessible_draft(db, user, draft_id)
    task = db.get(PodTask, task_id)
    task_draft_id = task.draft_id or (task.parameters or {}).get("draft_id")
    if not can_access_task(task, user) or task_draft_id != draft.id:
        raise HTTPException(404, "图片任务不存在")
    result_url = source_result_url(db, task, payload.result_url)
    if task.task_type not in {"carousel", "main_image"} or not result_url:
        raise HTTPException(400, "请选择该任务生成的候选图片")
    saved_url = ingest_url(db, draft.company_id, result_url).url
    carousel_items = draft_base_carousel_items(draft)
    if task.task_type == "carousel":
        sku = str((task.parameters or {}).get("source_sku") or "")
        # 生成结果会替换同一 SKU 的默认回退图，而不是与原 SKU 图并列。
        # 已采用的其他生成结果（包括同一 SKU 的其他任务）保持不变。
        generated_item = {"sku": sku, "image_url": saved_url, "task_id": task.id, "source_type": "carousel"}
        fallback_index = next((
            index for index, item in enumerate(carousel_items)
            if item.get("source_type") == "sku" and item.get("sku") == sku
        ), None)
        if fallback_index is not None:
            carousel_items[fallback_index] = generated_item
        elif len(carousel_items) >= 9:
            raise HTTPException(400, "商品最终图片最多 9 张，请先移除一张轮播图")
        else:
            carousel_items.append(generated_item)
    else:
        carousel_items = [item for item in carousel_items if item.get("source_type") != "main_image"]
        if len(carousel_items) == 9:
            remove_sku = payload.remove_carousel_sku
            if not remove_sku or not any(item.get("sku") == remove_sku for item in carousel_items):
                raise HTTPException(400, "采用首图前请选择移除一张轮播图")
            carousel_items = [item for item in carousel_items if item.get("sku") != remove_sku]
        carousel_items.insert(0, {
            "sku": None, "image_url": saved_url,
            "task_id": task.id, "source_type": "main_image",
        })
    draft.carousel_items = carousel_items
    draft.updated_by = user.id
    task.selected_result_url = result_url
    task.status = TaskStatus.COMPLETED
    db.commit(); db.refresh(draft)
    return serialize_record(draft) | {"published_image_urls": draft_published_images(draft)}


@app.post("/drafts/{draft_id}/image-tasks/{task_id}/ignore-failure")
def ignore_draft_image_task_failure(draft_id: int, task_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    draft = get_accessible_draft(db, user, draft_id)
    task = db.get(PodTask, task_id)
    task_draft_id = task.draft_id or (task.parameters or {}).get("draft_id")
    if not can_access_task(task, user) or task_draft_id != draft.id or task.status != TaskStatus.FAILED:
        raise HTTPException(404, "可忽略的失败图片任务不存在")
    task.failure_ignored = True
    db.commit()
    return {"task_id": task.id, "failure_ignored": True}


@app.post("/drafts/batch-image-review/confirm")
def confirm_batch_image_review(payload: BatchImageReviewConfirm, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """保存本次已审核图片；草稿至少审核一张即可推进对应阶段。"""
    if payload.task_type == "carousel" and payload.next_stage not in {"main_image_pending", "ready_to_publish"}:
        raise HTTPException(400, "确认轮播图时请选择下一步阶段")
    if payload.task_type == "main_image" and payload.next_stage is not None:
        raise HTTPException(400, "确认首图时不能指定下一步阶段")
    task_ids = [item.task_id for item in payload.selections]
    if len(set(task_ids)) != len(task_ids):
        raise HTTPException(400, "同一图片任务不能重复提交")
    tasks = {task.id: task for task in db.scalars(select(PodTask).where(PodTask.id.in_(task_ids))).all()}
    if len(tasks) != len(task_ids):
        raise HTTPException(404, "包含不存在的图片任务")
    drafts_by_id: dict[int, ProductDraft] = {}
    selections_by_draft: dict[int, list] = {}
    for selection in payload.selections:
        task = tasks[selection.task_id]
        normalized = [source_result_url(db, task, url) for url in selection.result_urls]
        if any(url is None for url in normalized):
            raise HTTPException(400, "包含不属于任务的图片")
        selection.result_urls = normalized
        task_draft_id = task.draft_id or (task.parameters or {}).get("draft_id")
        valid = (can_access_task(task, user) and task.task_type == payload.task_type and task_draft_id == selection.draft_id
                 and task.status in {TaskStatus.AWAITING_SELECTION, TaskStatus.COMPLETED} and all(url in (task.result_urls or []) for url in selection.result_urls))
        if not valid or (payload.task_type == "main_image" and len(selection.result_urls) != 1):
            raise HTTPException(400, "包含不可审核的图片任务或候选图")
        draft = drafts_by_id.setdefault(selection.draft_id, get_accessible_draft(db, user, selection.draft_id))
        expected_stage = "carousel_pending" if payload.task_type == "carousel" else "main_image_pending"
        if draft.workflow_stage != expected_stage:
            raise HTTPException(400, "所选草稿不在对应的图片制作阶段")
        selections_by_draft.setdefault(draft.id, []).append(selection)
    # 在变更草稿前完成所有文件保存，避免保存服务提交半成品草稿。
    saved_urls = {}
    for selection in payload.selections:
        company_id = drafts_by_id[selection.draft_id].company_id
        for url in selection.result_urls:
            saved_urls[(company_id, url)] = ingest_url(db, company_id, url).url
    advanced = 0
    for draft_id, selections in selections_by_draft.items():
        draft = drafts_by_id[draft_id]
        items = [dict(item) for item in draft_base_carousel_items(draft)]
        for selection in selections:
            task = tasks[selection.task_id]
            # 已采用的任务仅作为本次推进草稿阶段的依据，不能重复追加图片。
            if task.status == TaskStatus.COMPLETED:
                continue
            if payload.task_type == "carousel":
                sku = str((task.parameters or {}).get("source_sku") or "")
                replacement = [{"sku": sku, "image_url": saved_urls[(draft.company_id, url)], "task_id": task.id, "source_type": "carousel"} for url in selection.result_urls]
                fallback_index = next((index for index, item in enumerate(items) if item.get("source_type") == "sku" and item.get("sku") == sku), None)
                if fallback_index is not None:
                    items[fallback_index:fallback_index + 1] = replacement
                else:
                    items.extend(replacement)
            else:
                items = [item for item in items if item.get("source_type") != "main_image"]
                items.insert(0, {"sku": None, "image_url": saved_urls[(draft.company_id, selection.result_urls[0])], "task_id": task.id, "source_type": "main_image"})
            task.selected_result_url = selection.result_urls[0]
            task.status = TaskStatus.COMPLETED
        if len(items) > 9 or len({item.get("image_url") for item in items}) != len(items):
            raise HTTPException(400, f"草稿 #{draft.id} 的最终商品图片最多 9 张且不能重复")
        draft.carousel_items = items
        draft.image_urls = [item["image_url"] for item in items]
        draft.workflow_stage = payload.next_stage if payload.task_type == "carousel" else "ready_to_publish"
        advanced += 1
        draft.updated_by = user.id
    db.commit()
    return {"reviewed_tasks": len(payload.selections), "advanced_drafts": advanced}


@app.post("/drafts/{draft_id}/skip-carousel")
def skip_draft_carousel(draft_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    draft = get_accessible_draft(db, user, draft_id)
    if draft.workflow_stage != "carousel_pending":
        raise HTTPException(400, "当前草稿不能跳过轮播图制作")
    draft.workflow_stage = "main_image_pending"
    draft.updated_by = user.id
    db.commit(); db.refresh(draft)
    return serialize_record(draft)


@app.post("/drafts/dispatch")
def dispatch_drafts(payload: DraftDispatchInput, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """将待处理草稿批量分发到轮播图、主图或待发布阶段。"""
    if len(set(payload.draft_ids)) != len(payload.draft_ids):
        raise HTTPException(400, "同一草稿不能重复提交")
    drafts_by_id = {
        draft.id: draft
        for draft in db.scalars(select(ProductDraft).where(ProductDraft.id.in_(payload.draft_ids))).all()
    }
    if len(drafts_by_id) != len(payload.draft_ids) or any(
        not can_access_draft(drafts_by_id.get(draft_id), user) for draft_id in payload.draft_ids
    ):
        raise HTTPException(404, "包含不存在或无权操作的商品草稿")
    drafts = [drafts_by_id[draft_id] for draft_id in payload.draft_ids]
    if any(draft.workflow_stage != "pending" for draft in drafts):
        raise HTTPException(400, "只能分发待处理状态的商品草稿")
    for draft in drafts:
        draft.workflow_stage = payload.target_stage
        draft.updated_by = user.id
    db.commit()
    return {"total": len(drafts), "target_stage": payload.target_stage}


@app.post("/drafts/batch-skip-carousel")
def batch_skip_draft_carousel(payload: BatchCarouselSkipInput, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if len(set(payload.draft_ids)) != len(payload.draft_ids):
        raise HTTPException(400, "同一草稿不能重复提交")
    drafts_by_id = {
        draft.id: draft
        for draft in db.scalars(select(ProductDraft).where(ProductDraft.id.in_(payload.draft_ids))).all()
    }
    if len(drafts_by_id) != len(payload.draft_ids) or any(not can_access_draft(drafts_by_id.get(draft_id), user) for draft_id in payload.draft_ids):
        raise HTTPException(404, "包含不存在或无权操作的商品草稿")
    drafts = [drafts_by_id[draft_id] for draft_id in payload.draft_ids]
    if any(draft.workflow_stage != "carousel_pending" for draft in drafts):
        raise HTTPException(400, "所选草稿中存在不在待制作轮播图阶段的记录")
    for draft in drafts:
        draft.workflow_stage = "main_image_pending"
        draft.updated_by = user.id
    db.commit()
    return {"total": len(drafts)}


@app.post("/drafts/{draft_id}/skip-main-image")
def skip_draft_main_image(draft_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    draft = get_accessible_draft(db, user, draft_id)
    if draft.workflow_stage != "main_image_pending":
        raise HTTPException(400, "当前草稿不能跳过首图制作")
    draft.workflow_stage = "ready_to_publish"
    draft.updated_by = user.id
    db.commit(); db.refresh(draft)
    return serialize_record(draft)


@app.post("/drafts/batch-skip-main-image")
def batch_skip_draft_main_image(payload: BatchMainImageSkipInput, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if len(set(payload.draft_ids)) != len(payload.draft_ids):
        raise HTTPException(400, "同一草稿不能重复提交")
    drafts_by_id = {
        draft.id: draft
        for draft in db.scalars(select(ProductDraft).where(ProductDraft.id.in_(payload.draft_ids))).all()
    }
    if len(drafts_by_id) != len(payload.draft_ids) or any(not can_access_draft(drafts_by_id.get(draft_id), user) for draft_id in payload.draft_ids):
        raise HTTPException(404, "包含不存在或无权操作的商品草稿")
    drafts = [drafts_by_id[draft_id] for draft_id in payload.draft_ids]
    if any(draft.workflow_stage != "main_image_pending" for draft in drafts):
        raise HTTPException(400, "所选草稿中存在不在待制作主图阶段的记录")
    for draft in drafts:
        draft.workflow_stage = "ready_to_publish"
        draft.updated_by = user.id
    db.commit()
    return {"total": len(drafts)}


@app.put("/drafts/{draft_id}/carousel-order")
def reorder_draft_carousel(draft_id: int, payload: DraftCarouselOrderUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    draft = get_accessible_draft(db, user, draft_id)
    existing = {str(item.get("sku")): dict(item) for item in draft_base_carousel_items(draft)}
    if len(payload.skus) != len(existing) or set(payload.skus) != set(existing):
        raise HTTPException(400, "轮播图排序必须包含当前全部 SKU")
    draft.carousel_items = [existing[sku] for sku in payload.skus]
    draft.updated_by = user.id
    db.commit(); db.refresh(draft)
    return serialize_record(draft) | {"carousel_items": draft_base_carousel_items(draft)}


@app.delete("/drafts/{draft_id}/carousel/{sku}")
def remove_draft_carousel(draft_id: int, sku: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    draft = get_accessible_draft(db, user, draft_id)
    items = draft_base_carousel_items(draft)
    draft.carousel_items = [item for item in items if item.get("sku") != sku]
    if len(items) == len(draft.carousel_items):
        raise HTTPException(404, "轮播图不存在")
    draft.updated_by = user.id
    db.commit(); db.refresh(draft)
    return serialize_record(draft)


@app.delete("/drafts/{draft_id}/main-image")
def remove_draft_main_image(draft_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    draft = get_accessible_draft(db, user, draft_id)
    draft.carousel_items = [
        item for item in draft_base_carousel_items(draft)
        if item.get("source_type") != "main_image"
    ]
    draft.updated_by = user.id
    db.commit(); db.refresh(draft)
    return serialize_record(draft)


@app.post("/drafts/{draft_id}/images/confirm")
def confirm_draft_images(draft_id: int, payload: DraftImagesConfirm | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """确认有效轮播顺序；第 1 张即首图，没有自定义轮播时回退 SKU 图。"""
    draft = get_accessible_draft(db, user, draft_id)
    selected_tasks: dict[int, str] = {}
    if payload is not None and payload.image_items is not None:
        urls = [item.result_url for item in payload.image_items]
        if len(urls) != len(set(urls)):
            raise HTTPException(400, "最终商品图片不能重复")
        existing_items = [dict(item) for item in draft_base_carousel_items(draft)]
        sku_items = draft_sku_carousel_items(draft)
        ordered_items: list[dict] = []
        for selection in payload.image_items:
            existing = next((
                item for item in existing_items
                if item.get("image_url") == selection.result_url
                and (item.get("sku") or None) == selection.sku
                and (selection.task_id is None or selection.task_id == item.get("task_id"))
            ), None)
            if existing:
                require_prepared(db, draft.company_id, existing["image_url"])
                ordered_items.append(existing)
                if existing.get("task_id"):
                    existing_task = db.get(PodTask, int(existing["task_id"]))
                    selected_tasks[int(existing["task_id"])] = (
                        source_result_url(db, existing_task, selection.result_url) or existing_task.selected_result_url or selection.result_url
                    ) if existing_task else selection.result_url
                continue

            sku_item = next((
                item for item in sku_items
                if item.get("image_url") == selection.result_url and item.get("sku") == selection.sku
            ), None)
            if selection.task_id is None and sku_item:
                ordered_items.append(dict(sku_item))
                continue

            task = db.get(PodTask, selection.task_id) if selection.task_id else None
            parameters = task.parameters if task else {}
            result_url = source_result_url(db, task, selection.result_url) if task else None
            valid_task = (
                can_access_task(task, user)
                and task.task_type in {"carousel", "main_image"}
                and parameters.get("draft_id") == draft.id
                and result_url is not None
            )
            if task and task.task_type == "carousel":
                valid_task = valid_task and str(parameters.get("source_sku") or "") == selection.sku
            elif task and task.task_type == "main_image":
                valid_task = valid_task and selection.sku is None
            if not valid_task:
                raise HTTPException(400, "最终商品图片不是该草稿 SKU 图或图片任务的有效结果")
            ordered_items.append({
                "sku": selection.sku,
                "image_url": ingest_url(db, draft.company_id, result_url).url,
                "task_id": task.id,
                "source_type": task.task_type,
            })
            selected_tasks[task.id] = result_url

        fallback_signature = [(item.get("sku"), item.get("image_url")) for item in sku_items]
        if len(ordered_items) != len({item.get("image_url") for item in ordered_items}):
            raise HTTPException(400, "最终商品图片不能重复")
        selected_signature = [(item.get("sku"), item.get("image_url")) for item in ordered_items]
        draft.carousel_items = [] if not ordered_items or selected_signature == fallback_signature else ordered_items

        # 同一草稿的历史任务只保留当前仍被采用的选择状态，避免旧任务继续显示“已采用”。
        candidate_tasks = db.scalars(select(PodTask).where(
            PodTask.draft_id == draft.id,
            PodTask.task_type.in_(("carousel", "main_image")),
            *([] if user.role == Role.SUPER_ADMIN else [PodTask.company_id == draft.company_id]),
        )).all()
        for task in candidate_tasks:
            if not isinstance(task.parameters, dict) or task.parameters.get("draft_id") != draft.id:
                continue
            selected_url = selected_tasks.get(task.id)
            task.selected_result_url = selected_url
            if selected_url:
                task.status = TaskStatus.COMPLETED
    images = draft_published_images(draft)
    for url in images:
        require_prepared(db, draft.company_id, url)
    if len(images) != len(set(images)):
        raise HTTPException(400, "最终商品图片不能重复")
    if not images:
        raise HTTPException(400, "请至少保留一张 SKU 图或轮播图后再保存")
    if len(images) > 9:
        raise HTTPException(400, "商品最终图片最多 9 张")
    draft.image_urls = images
    if payload is None or payload.advance_workflow:
        if draft.workflow_stage == "carousel_pending":
            draft.workflow_stage = payload.next_stage if payload and payload.next_stage else "main_image_pending"
        elif draft.workflow_stage == "main_image_pending":
            if payload and payload.next_stage:
                raise HTTPException(400, "确认首图时不能指定下一步阶段")
            if not any(item.get("source_type") == "main_image" for item in ordered_items):
                raise HTTPException(400, "请先采用一张主图后再进入待发布")
            draft.workflow_stage = "ready_to_publish"
    draft.updated_by = user.id
    db.commit(); db.refresh(draft)
    return serialize_record(draft) | {"published_image_urls": images}


@app.put("/drafts/{draft_id}")
def update_draft(draft_id: int, payload: DraftUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    draft = db.get(ProductDraft, draft_id)
    if not can_access_draft(draft, user) or (draft.shop_id is not None and draft.shop_id not in allowed_shop_ids(db, user)):
        raise HTTPException(404, "商品草稿不存在")
    draft.title = payload.title
    draft.product_description = payload.product_description.strip() if payload.product_description else None
    draft.updated_by = user.id
    adopt_record(db, draft, user, payload.generation_id, platform=payload.title_platform)
    db.commit(); db.refresh(draft)
    return serialize_record(draft)


def visible_tiktok_catalog(db: Session, user: User, catalog_id: int | None = None) -> TiktokCategoryCatalog | None:
    if catalog_id is None:
        return None
    return db.scalar(select(TiktokCategoryCatalog).where(
        TiktokCategoryCatalog.id == catalog_id, TiktokCategoryCatalog.company_id == user.company_id,
    ))


def normalized_tiktok_product_name(value: str | None) -> str:
    """用于同批导出重名校验：忽略首尾、多余空格和英文大小写。"""
    return " ".join((value or "").split()).casefold()


def serialize_tiktok_catalog(catalog: TiktokCategoryCatalog, *, include_options: bool = False) -> dict:
    result = {
        "id": catalog.id, "name": catalog.name, "source_filename": catalog.source_filename, "template_type": catalog.template_type,
        "site": catalog.site, "template_version": catalog.template_version, "category_count": len((catalog.parsed_options or {}).get("categories", [])),
        "created_at": timestamp_ms(catalog.created_at), "updated_at": timestamp_ms(catalog.updated_at),
    }
    if include_options:
        result["options"] = catalog_listing_options(catalog)
    return result


@app.get("/category-catalogs")
@app.get("/tiktok-category-catalogs")
def list_tiktok_category_catalogs(user: User = Depends(current_user), db: Session = Depends(get_db)):
    catalogs = db.scalars(select(TiktokCategoryCatalog).where(
        TiktokCategoryCatalog.company_id == user.company_id,
    ).order_by(TiktokCategoryCatalog.id.desc())).all()
    return [serialize_tiktok_catalog(item) for item in catalogs]


@app.post("/category-catalogs")
@app.post("/tiktok-category-catalogs")
async def create_tiktok_category_catalog(
    name: str = Form(..., min_length=1, max_length=120),
    file: UploadFile = File(...),
    template_type: str = Form("tiktok_local", pattern="^(tiktok_local|tiktok_cross_border|shopee_basic)$"),
    user: User = Depends(require_roles(Role.COMPANY_ADMIN)),
    db: Session = Depends(get_db),
    site: str = Form("MY", pattern="^(MY|ID)$"),
):
    # 直接调用路由函数的旧测试/脚本不会经过 FastAPI 的 Form 注入。
    if template_type not in {"tiktok_local", "tiktok_cross_border", "shopee_basic"}:
        template_type = "tiktok_local"
    if not isinstance(site, str):
        site = "MY"
    if site not in {"MY", "ID"}:
        raise HTTPException(400, "不支持的类目库站点")
    catalog_name = name.strip()
    if not catalog_name:
        raise HTTPException(400, "类目库名称不能为空")
    source_filename = Path(file.filename or "").name
    if not source_filename.lower().endswith(".xlsx"):
        raise HTTPException(400, "请上传 .xlsx 格式的平台批量上传模板")
    template_bytes = await file.read(10 * 1024 * 1024 + 1)
    if not template_bytes or len(template_bytes) > 10 * 1024 * 1024:
        raise HTTPException(400, "模板大小须在 10MB 以内")
    try:
        with zipfile.ZipFile(BytesIO(template_bytes)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 50 * 1024 * 1024:
                raise ValueError("解压后内容过大")
        options = (
            parse_shopee_listing_options(template_bytes, template_type)
            if template_type == "shopee_basic"
            else parse_listing_options(template_bytes, template_type)
        )
    except (ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(400, f"模板解析失败：{exc}") from exc
    if not options.get("categories"):
        raise HTTPException(400, "模板中没有可用类目")
    catalog = TiktokCategoryCatalog(
        company_id=user.company_id, name=catalog_name, source_filename=source_filename, template_type=template_type, site=site,
        template_version=options.get("template_version"), template_blob=template_bytes,
        parsed_options=options, created_by=user.id,
    )
    db.add(catalog)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(400, "本公司已存在同名类目库") from exc
    db.refresh(catalog)
    return serialize_tiktok_catalog(catalog, include_options=True)


@app.patch("/category-catalogs/{catalog_id}")
@app.patch("/tiktok-category-catalogs/{catalog_id}")
def update_tiktok_category_catalog(
    catalog_id: int, payload: TiktokCategoryCatalogUpdate,
    user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db),
):
    from .supply_common import lock_company
    lock_company(db, user.company_id)
    catalog = db.get(TiktokCategoryCatalog, catalog_id)
    if not catalog or catalog.company_id != user.company_id:
        raise HTTPException(404, "类目库不存在")
    if payload.name is not None:
        catalog.name = payload.name
    if payload.site is not None:
        catalog.site = payload.site
    options = json.loads(json.dumps(catalog_listing_options(catalog)))
    for change in payload.attribute_input_modes:
        fields = options.get("attributes_by_category", {}).get(change.category)
        if fields is None:
            raise HTTPException(400, f"类目不存在：{change.category}")
        field = next((item for item in fields if item.get("field") == change.field), None)
        if not field:
            raise HTTPException(400, f"属性不存在：{change.field}")
        if change.input_mode in {"select", "select_or_text"} and not field.get("options"):
            raise HTTPException(400, f"{field.get('label') or change.field} 没有候选属性值，只能设为手动填写")
        field["input_mode"] = change.input_mode
        field["input_mode_overridden"] = True
    catalog.parsed_options = options
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(400, "本公司已存在同名类目库") from exc
    db.refresh(catalog)
    return serialize_tiktok_catalog(catalog, include_options=True)


@app.delete("/category-catalogs/{catalog_id}", status_code=204)
@app.delete("/tiktok-category-catalogs/{catalog_id}", status_code=204)
def delete_tiktok_category_catalog(
    catalog_id: int, user: User = Depends(require_roles(Role.COMPANY_ADMIN)), db: Session = Depends(get_db),
):
    from .supply_common import lock_company
    lock_company(db, user.company_id)
    catalog = db.get(TiktokCategoryCatalog, catalog_id)
    if not catalog or catalog.company_id != user.company_id:
        raise HTTPException(404, "类目库不存在")
    db.delete(catalog)
    db.commit()


@app.get("/category-export/options")
@app.get("/tiktok-export/options")
def get_tiktok_export_options(
    category_catalog_id: int = Query(ge=1),
    user: User = Depends(current_user), db: Session = Depends(get_db),
):
    """返回指定具名类目库中实际可用的类目、属性和输入范围。"""
    catalog = visible_tiktok_catalog(db, user, category_catalog_id)
    if not catalog:
        raise HTTPException(404, "类目库不存在")
    options = catalog_listing_options(catalog)
    if catalog.template_type == "shopee_basic" and "dangerous_goods_options" not in options:
        # 已导入的 Shopee 类目库缺少模板选项元数据，读取原始模板以兼容旧记录。
        options = parse_shopee_listing_options(catalog.template_blob, "shopee_basic")
    return {**options, "category_catalog": serialize_tiktok_catalog(catalog)}


@app.post("/drafts/export-tiktok")
def export_drafts_to_tiktok(payload: TiktokDraftExportInput, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return build_tiktok_export_response(payload, user, db, publish=True)


def build_tiktok_export_response(payload: TiktokDraftExportInput, user: User, db: Session, *, publish: bool):
    """将同一产品模板下的商品草稿导出为 TikTok Seller Center 批量上传表格。"""
    if len(set(payload.draft_ids)) != len(payload.draft_ids):
        raise HTTPException(400, "商品草稿不能重复选择")
    if len({item.draft_id for item in payload.product_overrides}) != len(payload.product_overrides):
        raise HTTPException(400, "同一商品草稿只能设置一组售价和库存覆盖值")

    drafts = db.scalars(select(ProductDraft).where(ProductDraft.id.in_(payload.draft_ids))).all()
    drafts_by_id = {draft.id: draft for draft in drafts}
    if len(drafts_by_id) != len(payload.draft_ids) or any(not can_access_draft(drafts_by_id.get(draft_id), user) for draft_id in payload.draft_ids):
        raise HTTPException(404, "包含不存在或无权导出的商品草稿")
    drafts = [drafts_by_id[draft_id] for draft_id in payload.draft_ids]

    title_groups: dict[str, list[ProductDraft]] = {}
    for draft in drafts:
        title = (draft.title or "").strip()
        if not 25 <= len(title) <= 255:
            raise HTTPException(400, f"商品草稿 #{draft.id} 的标题长度须为 25-255 个字符")
        title_groups.setdefault(normalized_tiktok_product_name(title), []).append(draft)
    duplicate_title_groups = [group for group in title_groups.values() if len(group) > 1]
    if duplicate_title_groups:
        details = "；".join(
            f"“{group[0].title.strip()}”（草稿 #{'、#'.join(str(item.id) for item in group)}）"
            for group in duplicate_title_groups
        )
        raise HTTPException(400, f"同批导出的商品名称必须不同：{details}")

    template_ids = {draft.template_id for draft in drafts}
    if None in template_ids or len(template_ids) != 1:
        raise HTTPException(400, "一次只能导出属于同一产品模板的商品草稿")
    template = db.get(ProductTemplate, next(iter(template_ids)))
    if not template:
        raise HTTPException(400, "商品草稿关联的产品模板不存在")
    missing_logistics = [
        label for label, value in (
            ("包裹重量", template.package_weight), ("包裹长度", template.package_length),
            ("包裹宽度", template.package_width), ("包裹高度", template.package_height),
        ) if value is None or float(value) <= 0
    ]
    if missing_logistics:
        raise HTTPException(400, f"产品模板缺少有效物流信息：{', '.join(missing_logistics)}")

    catalog = visible_tiktok_catalog(db, user, payload.category_catalog_id)
    if not catalog:
        raise HTTPException(404, "TK 类目库不存在或无权使用")
    if catalog.template_type not in {"tiktok_local", "tiktok_cross_border"}:
        raise HTTPException(400, "所选类目库不是 TikTok 模板")
    try:
        options = catalog_listing_options(catalog)
        attributes = validate_attributes(payload.category, payload.attributes, options)
        base_requirements = category_base_requirements(payload.category, options)
        shipping_insurance = resolve_shipping_insurance(payload.shipping_insurance, options.get("shipping_insurance_options", []))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    overrides = {item.draft_id: item for item in payload.product_overrides}
    unknown_override_ids = sorted(set(overrides) - set(payload.draft_ids))
    if unknown_override_ids:
        raise HTTPException(400, "售价或库存覆盖项包含未选择的商品草稿")

    products = []
    for draft in drafts:
        title = (draft.title or "").strip()
        description = (draft.product_description or template.product_description or "").strip()
        if not description:
            raise HTTPException(400, f"商品草稿 #{draft.id} 缺少产品描述")
        image_urls = draft_confirmed_images(draft)
        if not image_urls:
            raise HTTPException(400, f"商品草稿 #{draft.id} 没有商品图片")
        if len(image_urls) > 9:
            raise HTTPException(400, f"商品草稿 #{draft.id} 的商品图片超过 9 张，请先调整")
        if any(not url.lower().startswith(("http://", "https://")) for url in image_urls):
            raise HTTPException(400, f"商品草稿 #{draft.id} 包含非公网 HTTP(S) 图片地址")
        base_sku_by_image = {}
        for item in draft.sku_items or []:
            image_url = str(item.get("image_url") or "").strip()
            sku = str(item.get("sku") or "").strip()
            if image_url and sku:
                base_sku_by_image.setdefault(image_url, sku)
        if not base_sku_by_image:
            raise HTTPException(400, f"商品草稿 #{draft.id} 缺少基础 SKU")
        size_chart_url = (draft.size_chart_url or template.size_chart_url or "").strip()
        if base_requirements.get("size_chart") == "Mandatory" and not size_chart_url:
            raise HTTPException(400, f"商品草稿 #{draft.id} 在所选类目下必须提供尺码图")
        if size_chart_url and not size_chart_url.lower().startswith(("http://", "https://")):
            raise HTTPException(400, f"商品草稿 #{draft.id} 的尺码图必须是公网 HTTP(S) 地址")
        override = overrides.get(draft.id)
        products.append({
            "title": title,
            "description": description,
            "image_urls": image_urls,
            "base_sku_by_image": base_sku_by_image,
            "original_image_urls": [item["product_library_image_url"] for item in draft.sku_items or []
                if item.get("product_library_image_url")],
            "sku_images": [{"image_url": url, "sku": sku} for url, sku in base_sku_by_image.items()],
            "size_chart_url": size_chart_url or None,
            "price": override.price if override and override.price is not None else payload.default_price,
            "quantity": override.quantity if override and override.quantity is not None else payload.default_quantity,
        })

    export_template = SimpleNamespace(**{key: getattr(template, key) for key in (
        "sku_specifications", "package_weight", "package_length", "package_width", "package_height")})
    export_template_blob, export_template_type = bytes(catalog.template_blob), catalog.template_type
    resolve_export_images(db, user.company_id, products)
    try:
        workbook_bytes = build_tiktok_workbook(
            template=export_template, category=payload.category, cod=payload.cod,
            attributes=attributes, products=products, template_bytes=export_template_blob, template_type=export_template_type,
            shipping_insurance=shipping_insurance,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    db.execute(
        update(ProductDraft)
        .where(ProductDraft.id.in_(payload.draft_ids))
        .values(
            export_count=ProductDraft.export_count + 1,
            **({"status": "published", "workflow_stage": "published"} if publish else {}),
            updated_by=user.id,
        )
    )
    if publish:
        db.commit()
    filename = f"TikTok批量上传_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    return Response(
        content=workbook_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@app.post("/drafts/export-shopee")
def export_drafts_to_shopee(payload: ShopeeDraftExportInput, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """将同一产品模板下的商品草稿导出为 Shopee basic 批量上传表格。"""
    if len(set(payload.draft_ids)) != len(payload.draft_ids):
        raise HTTPException(400, "商品草稿不能重复选择")
    if len({item.draft_id for item in payload.product_overrides}) != len(payload.product_overrides):
        raise HTTPException(400, "同一商品草稿只能设置一组售价和库存覆盖值")

    drafts = db.scalars(select(ProductDraft).where(ProductDraft.id.in_(payload.draft_ids))).all()
    drafts_by_id = {draft.id: draft for draft in drafts}
    if len(drafts_by_id) != len(payload.draft_ids) or any(not can_access_draft(drafts_by_id.get(draft_id), user) for draft_id in payload.draft_ids):
        raise HTTPException(404, "包含不存在或无权导出的商品草稿")
    drafts = [drafts_by_id[draft_id] for draft_id in payload.draft_ids]

    title_groups: dict[str, list[ProductDraft]] = {}
    for draft in drafts:
        title = (draft.title or "").strip()
        if not 20 <= len(title) <= 120:
            raise HTTPException(400, f"商品草稿 #{draft.id} 的 Shopee 标题长度须为 20-120 个字符")
        title_groups.setdefault(normalized_tiktok_product_name(title), []).append(draft)
    duplicate_title_groups = [group for group in title_groups.values() if len(group) > 1]
    if duplicate_title_groups:
        details = "；".join(
            f"“{group[0].title.strip()}”（草稿 #{'、#'.join(str(item.id) for item in group)}）"
            for group in duplicate_title_groups
        )
        raise HTTPException(400, f"同批导出的商品名称必须不同：{details}")

    template_ids = {draft.template_id for draft in drafts}
    if None in template_ids or len(template_ids) != 1:
        raise HTTPException(400, "一次只能导出属于同一产品模板的商品草稿")
    template = db.get(ProductTemplate, next(iter(template_ids)))
    if not template:
        raise HTTPException(400, "商品草稿关联的产品模板不存在")
    if template.package_weight is None or float(template.package_weight) <= 0:
        raise HTTPException(400, "产品模板缺少有效包裹重量")

    catalog = visible_tiktok_catalog(db, user, payload.category_catalog_id)
    if not catalog:
        raise HTTPException(404, "Shopee 类目库不存在或无权使用")
    if catalog.template_type != "shopee_basic":
        raise HTTPException(400, "所选类目库不是 Shopee basic 模板")

    overrides = {item.draft_id: item for item in payload.product_overrides}
    unknown_override_ids = sorted(set(overrides) - set(payload.draft_ids))
    if unknown_override_ids:
        raise HTTPException(400, "售价或库存覆盖项包含未选择的商品草稿")

    products = []
    for draft in drafts:
        description = (draft.product_description or template.product_description or "").strip()
        if not 20 <= len(description) <= 3000:
            raise HTTPException(400, f"商品草稿 #{draft.id} 的 Shopee 商品描述长度须为 20-3000 个字符")
        image_urls = draft_confirmed_images(draft)
        if not image_urls:
            raise HTTPException(400, f"商品草稿 #{draft.id} 没有商品图片")
        if len(image_urls) > 9:
            raise HTTPException(400, f"商品草稿 #{draft.id} 的商品图片超过 Shopee 9 张限制")
        if any(not url.lower().startswith(("http://", "https://")) for url in image_urls):
            raise HTTPException(400, f"商品草稿 #{draft.id} 包含非公网 HTTP(S) 图片地址")
        base_sku_by_image = {}
        for item in draft.sku_items or []:
            image_url = str(item.get("image_url") or "").strip()
            sku = str(item.get("sku") or "").strip()
            if image_url and sku:
                base_sku_by_image.setdefault(image_url, sku)
        if not base_sku_by_image:
            raise HTTPException(400, f"商品草稿 #{draft.id} 缺少基础 SKU")
        size_chart_url = (draft.size_chart_url or template.size_chart_url or "").strip()
        if size_chart_url and not size_chart_url.lower().startswith(("http://", "https://")):
            raise HTTPException(400, f"商品草稿 #{draft.id} 的尺码图必须是公网 HTTP(S) 地址")
        override = overrides.get(draft.id)
        products.append({
            "draft_id": draft.id,
            "original_image_urls": [item["product_library_image_url"] for item in draft.sku_items or []
                if item.get("product_library_image_url")],
            "title": draft.title.strip(),
            "description": description,
            "image_urls": image_urls,
            "sku_images": [{"image_url": url, "sku": sku} for url, sku in base_sku_by_image.items()],
            "size_chart_url": size_chart_url or None,
            "price": override.price if override and override.price is not None else payload.default_price,
            "quantity": override.quantity if override and override.quantity is not None else payload.default_quantity,
        })

    resolve_export_images(db, user.company_id, products)
    try:
        workbook_bytes = build_shopee_workbook(
            template=template,
            category_id=payload.category_id,
            shipping_channels=payload.shipping_channels,
            products=products,
            template_bytes=catalog.template_blob,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    db.execute(
        update(ProductDraft)
        .where(ProductDraft.id.in_(payload.draft_ids))
        .values(
            export_count=ProductDraft.export_count + 1,
            status="published",
            workflow_stage="published",
            updated_by=user.id,
        )
    )
    db.commit()
    filename = f"Shopee批量上传_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    return Response(
        content=workbook_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@app.get("/hub-environments")
def list_hub_environments(user: User = Depends(current_user), db: Session = Depends(get_db)):
    raise HTTPException(410, "环境仅在本地工作页同步和选择，不再保存到 ERP")


@app.put("/hub-environments/{environment_id}/auto-upload")
def toggle_hub_environment(environment_id: int, payload: HubEnvironmentToggle, user: User = Depends(current_user), db: Session = Depends(get_db)):
    raise HTTPException(410, "请升级执行器并在本地工作页配置上品策略")


@app.post("/drafts/submit-to-hubstudio")
def create_hubstudio_upload_task(payload: HubUploadTaskCreate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    company = db.get(Company, user.company_id)
    if not company or not (company.hubstudio_app_id and company.hubstudio_secret_encrypted and company.hubstudio_group_code):
        raise HTTPException(400, "尚未配置 HubStudio API 凭据")
    catalog = visible_tiktok_catalog(db, user, payload.category_catalog_id)
    if not catalog or catalog.template_type != "tiktok_local":
        raise HTTPException(400, "自动上品仅支持 tk本土店类目库")
    export_url = None
    committed = False
    try:
        export_payload = TiktokDraftExportInput(**payload.model_dump())
        response = build_tiktok_export_response(export_payload, user, db, publish=False)
        if len(response.body) > hub.MAX_XLSX_BYTES:
            raise HTTPException(413, "上品表格超过 20 MB 单次上传上限，请减少本次草稿数量后重试")
        export_url = upload_hub_export(response.body, user.company_id)
        draft = db.get(ProductDraft, payload.draft_ids[0])
        template = db.get(ProductTemplate, draft.template_id)
        task = HubUploadTask(template_id=template.id, template_name=template.name, company_id=user.company_id,
            created_by=user.id, draft_ids=payload.draft_ids, export_filename=f"TikTok批量上传_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx",
            export_blob=None, export_url=export_url, export_size=len(response.body),
            export_sha256=hashlib.sha256(response.body).hexdigest(), export_expires_at=datetime.utcnow() + timedelta(days=7), parameters=payload.model_dump(exclude={"draft_ids"}), status="queued", stage="queued", logs=[])
        db.add(task); db.commit(); committed = True; db.refresh(task)
    except Exception as exc:
        db.rollback()
        if export_url and not committed:
            try:
                delete_hub_export(export_url, user.company_id)
            except StorageError:
                logger.error("回滚任务后清理 R2 Excel 失败，将由过期清理处理")
        if isinstance(exc, StorageError):
            raise HTTPException(503, str(exc)) from exc
        raise
    return hub.task_view(db, task)


@app.get("/hub-upload-tasks")
def list_hub_upload_tasks(page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=1000), status: str | None = None, template_id: int | None = Query(None, ge=1), scope: Literal["own", "company"] = "own", creator_id: int | None = Query(None, ge=1), user: User = Depends(current_user), db: Session = Depends(get_db)):
    if user.role != Role.COMPANY_ADMIN and (scope == "company" or creator_id is not None and creator_id != user.id):
        raise HTTPException(403, "无权查看其他成员的上品记录")
    return hub.list_tasks(db, user.id, user.company_id, page, page_size, status, company_scope=scope == "company", creator_id=creator_id, template_id=template_id)


@app.get("/hub-upload-tasks/{task_id}")
def get_hub_upload_task(task_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return hub.detail(db, task_id, user.id, user.company_id)


@app.post("/hub-upload-tasks/{task_id}/{action}")
def act_hub_upload_task(task_id: int, action: str, payload: HubTaskAction, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return hub.task_action(db, task_id, user.id, user.company_id, action, payload)


@app.get("/hub-agent/config")
def hub_agent_config(request: Request, db: Session = Depends(get_db)):
    agent = hub_protocol_agent(request, db)
    company, owner = db.get(Company, agent.company_id), db.get(User, agent.user_id)
    configured = bool(company.hubstudio_app_id and company.hubstudio_secret_encrypted and company.hubstudio_group_code)
    credentials = {"app_id": company.hubstudio_app_id, "app_secret": decrypt_secret(company.hubstudio_secret_encrypted), "group_code": company.hubstudio_group_code} if configured else None
    return {"user": {"id": owner.id, "name": owner.name}, "configured": configured, "hubstudio": credentials}


@app.post("/hub-agent/environments/sync")
def sync_hub_agent_environments(payload: HubEnvironmentSync, request: Request, db: Session = Depends(get_db)):
    hub_protocol_agent(request, db)
    raise HTTPException(410, "环境同步仅在本机完成，不再上传到 ERP")


@app.get("/hub-agent/environments")
def get_hub_agent_environments(request: Request, db: Session = Depends(get_db)):
    agent = hub_protocol_agent(request, db)
    raise HTTPException(410, "请在本地工作页查看环境")


@app.put("/hub-agent/environments/{environment_id}/auto-upload")
def toggle_hub_agent_environment(environment_id: int, payload: HubEnvironmentToggle, request: Request, db: Session = Depends(get_db)):
    agent = hub_protocol_agent(request, db)
    raise HTTPException(410, "请升级执行器并在本地工作页配置上品策略")


@app.get("/hub-agent/templates")
def hub_agent_templates(request: Request, db: Session = Depends(get_db)):
    agent = hub_protocol_agent(request, db)
    rows = db.scalars(select(ProductTemplate).where(or_(ProductTemplate.is_platform.is_(True), ProductTemplate.company_id == agent.company_id)).order_by(ProductTemplate.id)).all()
    return [{"id": row.id, "name": row.name} for row in rows]


@app.get("/hub-agent/queue")
def hub_agent_queue(request: Request, after_id: int = Query(0, ge=0), page_size: int = Query(100, ge=1, le=100), db: Session = Depends(get_db)):
    agent = hub_protocol_agent(request, db)
    hub.sweep_expired(db)
    rows = db.scalars(select(HubUploadTask).where(HubUploadTask.company_id == agent.company_id, HubUploadTask.created_by == agent.user_id, HubUploadTask.source_kind == "draft", HubUploadTask.status == "queued", HubUploadTask.id > after_id).order_by(HubUploadTask.id).limit(page_size)).all()
    blocked = db.scalars(select(HubUploadTask.container_code).where(HubUploadTask.company_id == agent.company_id, HubUploadTask.status.in_(["running", "awaiting_attention"]), HubUploadTask.container_code.is_not(None))).all()
    return {"items": [hub.task_view(db, row) for row in rows], "next_after_id": rows[-1].id if len(rows) == page_size else None, "blocked_container_codes": sorted(set(blocked))}


@app.get("/hub-agent/tasks")
def get_hub_agent_tasks(request: Request, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100), status: str | None = None, db: Session = Depends(get_db)):
    agent = hub_protocol_agent(request, db)
    return hub.list_tasks(db, agent.user_id, agent.company_id, page, page_size, status)


@app.get("/hub-agent/tasks/{task_id}")
def get_hub_agent_task(task_id: int, request: Request, db: Session = Depends(get_db)):
    agent = hub_protocol_agent(request, db)
    return hub.detail(db, task_id, agent.user_id, agent.company_id)


@app.post("/hub-agent/tasks/{task_id}/actions/{action}")
def act_hub_agent_task(task_id: int, action: str, payload: HubTaskAction, request: Request, db: Session = Depends(get_db)):
    agent = hub_protocol_agent(request, db)
    return hub.task_action(db, task_id, agent.user_id, agent.company_id, action, payload)


@app.post("/hub-agent/heartbeat")
def hub_agent_heartbeat(request: Request, task_id: int | None = None, claim_token: str | None = None, db: Session = Depends(get_db)):
    return hub.heartbeat(db, hub_protocol_agent(request, db), task_id, claim_token)


@app.post("/hub-agent/claim")
def claim_hub_upload_task(request: Request, payload: HubTaskClaimInput | None = None, db: Session = Depends(get_db)):
    agent = hub_protocol_agent(request, db)
    if payload is None:
        raise HTTPException(400, "请升级执行器并按上品策略领取指定任务")
    return hub.claim(db, agent, payload)


@app.get("/hub-agent/tasks/{task_id}/file")
def download_hub_upload_file(task_id: int, request: Request, claim_token: str = Query(min_length=20), db: Session = Depends(get_db)):
    task, _ = hub.claimed_task(db, hub_protocol_agent(request, db), task_id, claim_token)
    hub.require_file(task)
    content, filename = task.export_blob, task.export_filename
    url, company_id, size, checksum = task.export_url, task.company_id, task.export_size, task.export_sha256
    db.commit()
    if url:
        try:
            content = read_hub_export(url, company_id, size, checksum)
        except ExportMissingError as exc:
            raise HTTPException(410, str(exc)) from exc
        except StorageError as exc:
            raise HTTPException(502, str(exc)) from exc
    return Response(content=content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"})


@app.post("/hub-agent/tasks/{task_id}/report")
def report_hub_upload_task(task_id: int, payload: HubUploadTaskReport, request: Request, claim_token: str = Query(min_length=20), db: Session = Depends(get_db)):
    return hub.report(db, hub_protocol_agent(request, db), task_id, claim_token, payload)


@app.post("/drafts/{draft_id}/publish-to-miaoshou")
async def publish_draft_to_miaoshou(draft_id: int, payload: DraftMiaoshouPublishInput, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """兼容旧入口：发布统一走“认领 TikTok 后分配店铺”的完整流程。"""
    return await claim_draft_to_tiktok(draft_id, payload, user, db)


@app.post("/drafts/{draft_id}/claim-to-tiktok")
async def claim_draft_to_tiktok(draft_id: int, payload: DraftMiaoshouPublishInput, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """选择店铺后创建公共草稿、认领 TikTok 采集箱并分配到该店铺。"""
    draft = db.get(ProductDraft, draft_id)
    if not can_access_draft(draft, user) or (draft.shop_id is not None and draft.shop_id not in allowed_shop_ids(db, user)):
        raise HTTPException(404, "商品草稿不存在")
    shop = ensure_shop(db, user, payload.shop_id)
    if shop.company_id != draft.company_id:
        raise HTTPException(400, "只能选择当前公司的店铺")
    company = db.get(Company, draft.company_id)
    if not company or not company.miaoshou_app_id or not company.miaoshou_secret_encrypted:
        raise HTTPException(400, "尚未配置妙手 API Key，请联系公司管理员在妙手管理的店铺管理中配置")
    template = db.get(ProductTemplate, draft.template_id) if draft.template_id else None
    if not template:
        raise HTTPException(400, "该商品草稿缺少产品模板信息，无法生成公共采集箱商品")
    already_claimed = bool(draft.tiktok_collect_box_id)
    if not already_claimed:
        await create_common_collect_box_detail(draft, company, template)
        # 公共草稿箱创建成功后立即持久化编号。后续 TikTok 认领失败时，
        # 重试只会继续认领，不会在妙手重复创建商品。
        draft.status = "published_to_miaoshou"
        draft.updated_by = user.id
        db.commit()
        await claim_common_collect_box_to_tiktok(draft, company)
    # 认领成功后才调用妙手分配店铺接口；失败时不会写入本地店铺关联，便于重试。
    if draft.shop_id != shop.id:
        await assign_tiktok_collect_box_to_shop(draft, company, shop)
        draft.shop_id = shop.id
    draft.status = "claimed_to_tiktok"
    draft.workflow_stage = "published"
    draft.updated_by = user.id
    db.commit()
    return {"draft_id": draft.id, "shop_id": shop.id, "common_collect_box_detail_id": draft.miaoshou_collect_box_id, "tiktok_collect_box_detail_id": draft.tiktok_collect_box_id, "already_claimed": already_claimed}


@app.get("/drafts")
def list_drafts(
    shop_id: int | None = None,
    creator_id: int | None = Query(default=None, ge=1),
    template_id: int | None = None,
    tab: str = "all",
    page: int = 1,
    page_size: int = 20,
    work_status: str = "all",
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    if tab not in DRAFT_TABS or work_status not in {"all", "not_started", "in_progress", "awaiting_review", "failed"} or page < 1 or not 1 <= page_size <= 1000:
        raise HTTPException(400, "无效的草稿 Tab")
    stmt = select(ProductDraft).where(
        ProductDraft.company_id == user.company_id,
        or_(ProductDraft.shop_id.is_(None), ProductDraft.shop_id.in_(allowed_shop_ids(db, user))),
    )
    if is_operator(user):
        stmt = stmt.where(ProductDraft.created_by == user.id)
    elif creator_id is not None:
        stmt = stmt.where(ProductDraft.created_by == creator_id)
    if shop_id:
        ensure_shop(db, user, shop_id); stmt = stmt.where(ProductDraft.shop_id == shop_id)
    if template_id:
        stmt = stmt.where(ProductDraft.template_id == template_id)
    drafts = db.scalars(stmt.order_by(ProductDraft.id.desc())).all()
    user_ids = {
        user_id
        for draft in drafts
        for user_id in (draft.created_by, draft.updated_by)
        if user_id is not None
    }
    user_names = {
        record.id: record.name
        for record in db.scalars(select(User).where(User.id.in_(user_ids))).all()
    } if user_ids else {}
    draft_ids = [draft.id for draft in drafts]
    tasks_by_draft: dict[int, list[PodTask]] = {draft_id: [] for draft_id in draft_ids}
    if draft_ids:
        for task in db.scalars(select(PodTask).where(PodTask.draft_id.in_(draft_ids), PodTask.task_type.in_(("carousel", "main_image")))).all():
            tasks_by_draft.setdefault(task.draft_id, []).append(task)
    views = [draft_view(draft, user_names, tasks_by_draft.get(draft.id, [])) for draft in drafts]
    tab_counts = {name: 0 for name in DRAFT_TABS}
    tab_counts["all"] = len(views)
    for view in views:
        tab_counts[view["display_tab"]] += 1
    filtered = views if tab == "all" else [view for view in views if view["display_tab"] == tab]
    summary_key = "carousel_task_summary" if tab == "carousel_pending" else "main_image_task_summary" if tab == "main_image_pending" else None
    work_status_counts = {"all": len(filtered), "not_started": 0, "in_progress": 0, "awaiting_review": 0, "failed": 0}
    if summary_key:
        for view in filtered:
            work_status_counts[view[summary_key]["work_status"]] += 1
        if work_status != "all":
            filtered = [view for view in filtered if view[summary_key]["work_status"] == work_status]
    start = (page - 1) * page_size
    return {"items": filtered[start:start + page_size], "total": len(filtered), "tab_counts": tab_counts, "work_status_counts": work_status_counts}
