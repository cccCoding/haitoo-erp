from datetime import datetime, timezone
from typing import Literal
from pydantic import ConfigDict, BaseModel, EmailStr, Field, PositiveInt, field_serializer, field_validator, model_validator
from .models import Role, TaskStatus
from .title_markets import TitleMarketSelection


class LoginInput(BaseModel):
    email: EmailStr
    password: str


class UserOut(BaseModel):
    id: int
    name: str
    user_code: str | None
    email: EmailStr
    role: Role
    group_id: int | None
    design_group_id: int | None = None
    company_id: int | None
    is_active: bool
    supply_admin: bool = False
    creative_admin: bool = False
    title_library_admin: bool = False
    supply_agent_id: int | None = None
    supply_expires_at: datetime | None = None
    created_at: datetime

    class Config:
        from_attributes = True

    @field_serializer("created_at", return_type=int)
    def serialize_created_at(self, value: datetime) -> int:
        return int(value.replace(tzinfo=timezone.utc).timestamp() * 1000)

    @field_serializer("supply_expires_at", return_type=int | None)
    def serialize_supply_expires_at(self, value: datetime | None):
        return int(value.replace(tzinfo=timezone.utc).timestamp() * 1000) if value else None


class ShopOut(BaseModel):
    id: int
    name: str
    region: str
    external_shop_id: str | None
    nickname: str | None
    platform: str | None
    auth_status: str
    auth_expires_at: str | None
    shop_type: str

    class Config:
        from_attributes = True


class ShopManagerUpdate(BaseModel):
    """店铺普通成员管理员列表；提交的列表会完整覆盖原有分配。"""
    member_ids: list[int] = Field(default_factory=list, max_length=100)


class ProductLibraryShopAssignment(BaseModel):
    assigned_user_id: int | None = Field(default=None, ge=1)


class LocalShopCreate(BaseModel):
    """旧创建参数，仅用于给旧客户端返回停用提示。"""
    name: str = Field(min_length=1, max_length=120)
    region: str = Field(default="MY", min_length=1, max_length=20)
    nickname: str | None = Field(default=None, max_length=120)


class HubAgentRegisterInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    platform: Literal["macos", "windows"]


class HubAgentPairingCompleteInput(BaseModel):
    code: str = Field(min_length=32, max_length=128)


class TemplateAiPrompt(BaseModel):
    """产品模板中可复用的印花贴合提示词。"""
    name: str = Field(min_length=1, max_length=80)
    content: str = Field(min_length=1, max_length=1000)


class TemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=5)
    group_id: int | None = None
    cover_url: str | None = None
    description: str | None = Field(default=None, max_length=500)
    title_template: str | None = Field(default=None, max_length=500)
    product_description: str | None = Field(default=None, max_length=5000)
    size_chart_url: str | None = None
    package_weight: float | None = Field(default=None, gt=0)
    package_length: float | None = Field(default=None, gt=0)
    package_width: float | None = Field(default=None, gt=0)
    package_height: float | None = Field(default=None, gt=0)
    sku_specifications: dict | None = None
    ai_prompts: list[TemplateAiPrompt] = Field(default_factory=list, max_length=50)
    color_count: int = 1
    sku_count: int = 1

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip().upper()
        if not value or not value.isascii() or not value.isalnum():
            raise ValueError("模板名称同时作为 SKU 前缀，仅支持 1-5 位字母或数字")
        return value


class TemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=5)
    group_id: int | None = None
    cover_url: str | None = None
    description: str | None = Field(default=None, max_length=500)
    title_template: str | None = Field(default=None, max_length=500)
    product_description: str | None = Field(default=None, max_length=5000)
    size_chart_url: str | None = None
    package_weight: float | None = Field(default=None, gt=0)
    package_length: float | None = Field(default=None, gt=0)
    package_width: float | None = Field(default=None, gt=0)
    package_height: float | None = Field(default=None, gt=0)
    sku_specifications: dict | None = None
    ai_prompts: list[TemplateAiPrompt] | None = Field(default=None, max_length=50)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().upper()
        if not value or not value.isascii() or not value.isalnum():
            raise ValueError("模板名称同时作为 SKU 前缀，仅支持 1-5 位字母或数字")
        return value


class TemplateGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


SECOND_STAGE_PROMPT_LIMIT = 2000


class PrintFitSecondStage(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    prompt: str = Field(min_length=1, max_length=SECOND_STAGE_PROMPT_LIMIT)
    model_image_id: PositiveInt | None = None
    background_image_id: PositiveInt | None = None
    pose_image_id: PositiveInt | None = None

    @model_validator(mode="after")
    def require_reference(self):
        if not (self.model_image_id or self.background_image_id or self.pose_image_id):
            raise ValueError("请选择至少一张第二段参考图")
        return self


class PodTaskCreate(BaseModel):
    template_id: int
    white_image_id: int
    # 不传时沿用平台后台配置的默认模型。
    provider: str | None = Field(default=None, max_length=40)
    task_type: Literal["sku_image"] = "sku_image"
    ratio: Literal["1:1", "3:4"] = "1:1"
    quality: Literal["auto", "1K", "2K"] = "1K"
    print_url: str | None = None
    print_urls: list[str] = Field(default_factory=list, max_length=500)
    creative_task_id: PositiveInt | None = None
    creative_material_image_ids: list[PositiveInt] = Field(default_factory=list, max_length=500)
    creative_requirement: str = Field(min_length=1, max_length=1000)
    second_stage: PrintFitSecondStage | None = None


class UserTemplateWhiteImageCreate(BaseModel):
    template_id: int
    user_id: int | None = None
    name: str = Field(min_length=1, max_length=80)
    image_url: str = Field(min_length=1, max_length=500)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("白底图名称不能为空")
        return value


class UserTemplateWhiteImageUpdate(BaseModel):
    model_config = {"extra": "forbid"}
    name: str = Field(min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("白底图名称不能为空")
        return value


class UserTemplatePromptCreate(BaseModel):
    template_id: int
    user_id: int | None = None
    stage: Literal["first", "second"] = "first"
    name: str = Field(min_length=1, max_length=80)
    content: str = Field(min_length=1, max_length=SECOND_STAGE_PROMPT_LIMIT)

    @field_validator("name", "content")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("名称和创作要求不能为空")
        return value


class UserTemplatePromptUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=80)
    content: str | None = Field(default=None, min_length=1, max_length=SECOND_STAGE_PROMPT_LIMIT)

    @field_validator("name", "content")
    @classmethod
    def normalize_text(cls, value: str | None) -> str | None:
        if value is None:
            raise ValueError("名称和创作要求不能为空")
        value = value.strip()
        if not value:
            raise ValueError("名称和创作要求不能为空")
        return value


class UploadPresignInput(BaseModel):
    content_type: str
    content_length: int = Field(gt=0, le=3 * 1024 * 1024)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class ImageUploadPresignItem(UploadPresignInput):
    """直传单张图片的元信息；签名绑定大小与类型，防止中途替换文件。"""


class ImageUploadPresignInput(BaseModel):
    """按业务目录批量签发 R2 直传地址；目录由服务端白名单限制。"""
    category: str = Field(min_length=1, max_length=40)
    files: list[ImageUploadPresignItem] = Field(min_length=1, max_length=20)


class MaterialUploadPresignInput(BaseModel):
    template_id: int = Field(gt=0)
    files: list[ImageUploadPresignItem] = Field(min_length=1, max_length=100)


class ImageUploadCompleteInput(BaseModel):
    category: str
    upload_token: str | None = None
    file_token: str | None = None


class MaterialUploadCommitItem(BaseModel):
    style_id: PositiveInt | None = None
    is_infringing: bool = False
    upload_token: str | None = None
    file_token: str | None = None
    request_key: str = Field(min_length=8, max_length=96)
    force_create: bool = False
    name: str = Field(default="本地素材", max_length=180)


class MaterialUploadCommitInput(BaseModel):
    template_id: int
    items: list[MaterialUploadCommitItem] = Field(min_length=1, max_length=100)


class MaterialInfringementInput(BaseModel):
    is_infringing: bool


class MaterialInfringementBatchInput(MaterialInfringementInput):
    material_asset_ids: list[PositiveInt] = Field(min_length=1, max_length=1000)


class MaterialStyleBatchInput(BaseModel):
    material_asset_ids: list[PositiveInt] = Field(min_length=1, max_length=2000)
    style_id: PositiveInt | None


MAX_PRODUCT_LIBRARY_SELECTION = 2000


class ProductLibraryBatchTemplateInput(BaseModel):
    product_ids: list[int] = Field(default_factory=list, max_length=MAX_PRODUCT_LIBRARY_SELECTION)
    material_asset_ids: list[int] = Field(default_factory=list, max_length=MAX_PRODUCT_LIBRARY_SELECTION)
    template_id: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_selection(self):
        if not 1 <= len(self.product_ids) + len(self.material_asset_ids) <= MAX_PRODUCT_LIBRARY_SELECTION:
            raise ValueError(f"请选择 1-{MAX_PRODUCT_LIBRARY_SELECTION} 条产品或素材")
        if any(record_id <= 0 for record_id in self.product_ids + self.material_asset_ids):
            raise ValueError("产品或素材 ID 必须为正整数")
        return self


class AIProviderSettingUpdate(BaseModel):
    model: str = Field(min_length=1, max_length=120)
    enabled: bool
    is_default: bool = False
    images_per_task: int = Field(default=1, ge=1, le=100)


class TaskQueueSettingUpdate(BaseModel):
    submit_interval_ms: int = Field(default=1000, ge=1, le=3600000)
    result_interval_ms: int = Field(default=5000, ge=1, le=3600000)
    result_concurrency: int | None = Field(default=None, ge=1, le=20, strict=True)
    image_conversion_concurrency: int | None = Field(default=None, ge=1, le=8, strict=True)
    image_download_mbps: int | None = Field(default=None, ge=1, le=1000, strict=True)
    image_upload_mbps: int | None = Field(default=None, ge=1, le=1000, strict=True)


class AdminCompanyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    admin_name: str = Field(min_length=1, max_length=80)
    admin_email: EmailStr
    admin_password: str = Field(min_length=8, max_length=128)


class AdminMatrixUpdate(BaseModel):
    enabled: bool = Field(strict=True)


class AdminPasswordUpdate(BaseModel):
    password: str = Field(min_length=8, max_length=128)


class MiaoshouAccountUpdate(BaseModel):
    app_id: str = Field(min_length=1, max_length=255)
    app_secret: str = Field(min_length=1, max_length=500)

    @field_validator("app_id", "app_secret")
    @classmethod
    def validate_credentials(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("妙手 API Key 不能为空")
        return value


class AIProviderCredentialUpdate(BaseModel):
    api_key: str = Field(min_length=1, max_length=2000)

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("平台密钥不能为空")
        return value


class ClaimMaterials(BaseModel):
    is_infringing: bool = False
    result_urls: list[str] = Field(min_length=0, max_length=1000)
    force_create: bool = False
    request_key: str = Field(min_length=8, max_length=96)


class TaskBatchRetry(BaseModel):
    task_ids: list[int] = Field(min_length=1, max_length=1000)
    regenerate: bool = False


class MaterialDraftCreate(BaseModel):
    """尺码图不再随草稿提交，一律沿用所选产品模版的尺码图。"""
    title_platform: Literal["TikTok", "Shopee"] = "TikTok"
    generation_id: int | None = Field(default=None, gt=0)
    template_id: int
    material_asset_ids: list[int] = Field(min_length=1, max_length=100)
    title: str = Field(min_length=25, max_length=255)
    product_description: str | None = Field(default=None, max_length=5000)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        value = value.strip()
        if not 25 <= len(value) <= 255:
            raise ValueError("商品标题长度须为 25-255 个字符")
        return value


class MaterialDraftBatchGroup(BaseModel):
    generation_id: int | None = Field(default=None, gt=0)
    material_asset_ids: list[int] = Field(min_length=5, max_length=8)
    title: str = Field(min_length=25, max_length=255)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        value = value.strip()
        if not 25 <= len(value) <= 255:
            raise ValueError("商品标题长度须为 25-255 个字符")
        return value


class MaterialDraftBatchCreate(BaseModel):
    title_platform: Literal["TikTok", "Shopee"] = "TikTok"
    template_id: int
    groups: list[MaterialDraftBatchGroup] = Field(min_length=1, max_length=MAX_PRODUCT_LIBRARY_SELECTION // 5)


class DraftTitleGenerate(TitleMarketSelection):
    method: Literal['prompt', 'library'] = 'prompt'
    platform: Literal["TikTok", "Shopee"] = "TikTok"
    request_key: str | None = Field(default=None, min_length=8, max_length=128)
    image_url: str = Field(min_length=1, max_length=500)
    additional_requirements: str = Field(default="", max_length=1000)


class DraftUpdate(BaseModel):
    title_platform: Literal["TikTok", "Shopee"] = "TikTok"
    generation_id: int | None = Field(default=None, gt=0)
    title: str = Field(min_length=25, max_length=255)
    product_description: str | None = Field(default=None, max_length=5000)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        value = value.strip()
        if not 25 <= len(value) <= 255:
            raise ValueError("商品标题长度须为 25-255 个字符")
        return value


class DraftDispatchInput(BaseModel):
    draft_ids: list[int] = Field(min_length=1, max_length=100)
    target_stage: Literal["carousel_pending", "main_image_pending", "ready_to_publish"]


class DraftImageTaskCreate(BaseModel):
    task_type: Literal["carousel", "main_image"]
    source_skus: list[str] = Field(default_factory=list, max_length=9)
    reference_mode: Literal["random", "random_carousel", "random_sku", "manual"] = "random"
    reference_urls: list[str] = Field(default_factory=list, max_length=100)
    provider: str | None = Field(default=None, max_length=40)
    ratio: Literal["1:1", "3:4"] = "1:1"
    quality: Literal["auto", "1K", "2K"] = "1K"
    creative_requirement: str = Field(min_length=1, max_length=1000)


class BatchCarouselDraftSelection(BaseModel):
    draft_id: int = Field(ge=1)
    source_skus: list[str] = Field(min_length=1, max_length=9)


class BatchCarouselTaskCreate(BaseModel):
    drafts: list[BatchCarouselDraftSelection] = Field(min_length=1, max_length=100)
    provider: str | None = Field(default=None, max_length=40)
    ratio: Literal["1:1", "3:4"] = "1:1"
    quality: Literal["auto", "1K", "2K"] = "1K"
    creative_requirement: str = Field(min_length=1, max_length=1000)


class BatchMainImageDraftSelection(BaseModel):
    draft_id: int = Field(ge=1)
    reference_urls: list[str] = Field(default_factory=list, max_length=100)


class BatchMainImageTaskCreate(BaseModel):
    drafts: list[BatchMainImageDraftSelection] = Field(min_length=1, max_length=100)
    reference_mode: Literal["random", "random_carousel", "random_sku", "manual"] = "random"
    provider: str | None = Field(default=None, max_length=40)
    ratio: Literal["1:1", "3:4"] = "1:1"
    quality: Literal["auto", "1K", "2K"] = "1K"
    creative_requirement: str = Field(min_length=1, max_length=1000)


class BatchCarouselSkipInput(BaseModel):
    draft_ids: list[int] = Field(min_length=1, max_length=100)


class BatchMainImageSkipInput(BaseModel):
    draft_ids: list[int] = Field(min_length=1, max_length=100)


class BatchImageReviewTaskSelection(BaseModel):
    draft_id: int = Field(ge=1)
    task_id: int = Field(ge=1)
    result_urls: list[str] = Field(min_length=1, max_length=9)


class BatchImageReviewConfirm(BaseModel):
    task_type: Literal["carousel", "main_image"]
    selections: list[BatchImageReviewTaskSelection] = Field(min_length=1, max_length=900)
    next_stage: Literal["main_image_pending", "ready_to_publish"] | None = None


class DraftImageApply(BaseModel):
    result_url: str = Field(min_length=1, max_length=500)
    remove_carousel_sku: str | None = Field(default=None, max_length=24)


class DraftOrderedImageSelection(BaseModel):
    result_url: str = Field(min_length=1, max_length=500)
    sku: str | None = Field(default=None, max_length=24)
    task_id: int | None = Field(default=None, ge=1)


class DraftImagesConfirm(BaseModel):
    image_items: list[DraftOrderedImageSelection] | None = Field(default=None, max_length=9)
    advance_workflow: bool = True
    # 仅在确认轮播图时使用；未传时保持既有的“进入首图制作”行为。
    next_stage: Literal["main_image_pending", "ready_to_publish"] | None = None


class DraftCarouselOrderUpdate(BaseModel):
    skus: list[str] = Field(max_length=9)


class TiktokDraftProductOverride(BaseModel):
    draft_id: int = Field(ge=1)
    price: float | None = Field(default=None, ge=0.01, le=999999)
    quantity: int | None = Field(default=None, ge=0, le=999999)


class ShopeeDraftProductOverride(BaseModel):
    draft_id: int = Field(ge=1)
    price: float | None = Field(default=None, ge=0.10, le=1_000_000_000)
    quantity: int | None = Field(default=None, ge=0, le=10_000_000)


class TiktokExportOptions(BaseModel):
    category_catalog_id: int = Field(ge=1)
    category: str = Field(min_length=1, max_length=255)
    default_price: float = Field(ge=0.01, le=999999)
    default_quantity: int = Field(default=999, ge=0, le=999999)
    cod: Literal["Y", "N"] = "Y"
    shipping_insurance: Literal["Optional", "Mandatory"] | None = None
    attributes: dict[str, str | list[str]] = Field(default_factory=dict, max_length=14)


class TiktokDraftExportInput(TiktokExportOptions):
    draft_ids: list[int] = Field(min_length=1, max_length=100)
    product_overrides: list[TiktokDraftProductOverride] = Field(default_factory=list, max_length=100)


class ShopeeExportOptions(BaseModel):
    category_catalog_id: int = Field(ge=1)
    category_id: str = Field(min_length=1, max_length=32)
    default_price: float = Field(ge=0.10, le=1_000_000_000)
    default_quantity: int = Field(default=999, ge=0, le=10_000_000)
    shipping_channels: list[str] = Field(min_length=1, max_length=20)


class ShopeeDraftExportInput(ShopeeExportOptions):
    draft_ids: list[int] = Field(min_length=1, max_length=100)
    product_overrides: list[ShopeeDraftProductOverride] = Field(default_factory=list, max_length=100)


class RandomExportSummary(BaseModel):
    template_id: PositiveInt
    platform: Literal["tiktok", "shopee"]
    category_catalog_id: PositiveInt | None = None
    category: str | None = None
    category_id: str | None = None


class RandomSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template_id: PositiveInt
    count: int = Field(strict=True, ge=1, le=100)


class TiktokRandomExport(RandomSelection, TiktokExportOptions):
    pass


class ShopeeRandomExport(RandomSelection, ShopeeExportOptions):
    pass


class TiktokCollectionExportInput(TiktokDraftExportInput):
    collection_versions: list[int] = Field(min_length=1, max_length=100)


class ShopeeCollectionExportInput(ShopeeDraftExportInput):
    collection_versions: list[int] = Field(min_length=1, max_length=100)


class TiktokCategoryAttributeInputModeUpdate(BaseModel):
    category: str = Field(min_length=1, max_length=255)
    field: str = Field(min_length=1, max_length=255)
    input_mode: Literal["text", "select", "select_or_text"]


class TiktokCategoryCatalogUpdate(BaseModel):
    site: Literal["MY", "ID"] | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    attribute_input_modes: list[TiktokCategoryAttributeInputModeUpdate] = Field(default_factory=list, max_length=1000)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("类目库名称不能为空")
        return value


class OperatorGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    leader_user_id: int = Field(ge=1)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("组名不能为空")
        return name


class OperatorGroupUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("组名不能为空")
        return name


class MemberCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    user_code: str = Field(min_length=2, max_length=2)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    role: Literal[Role.COMPANY_ADMIN, Role.MEMBER, Role.TEAM_LEADER, Role.DESIGNER, Role.DESIGN_LEADER] = Role.MEMBER
    group_id: int | None = Field(default=None, ge=1)
    design_group_id: int | None = Field(default=None, ge=1)

    @field_validator("user_code", mode="before")
    @classmethod
    def validate_user_code(cls, value: str) -> str:
        value = value.strip() if isinstance(value, str) else value
        if not value or len(value) != 2:
            raise ValueError("用户代码必须恰好为两个字符")
        return value


class MemberUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    user_code: str | None = Field(default=None, min_length=2, max_length=2)
    email: EmailStr | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)
    is_active: bool | None = None
    role: Literal[Role.MEMBER, Role.TEAM_LEADER, Role.DESIGNER, Role.DESIGN_LEADER] | None = None
    group_id: int | None = Field(default=None, ge=1)
    design_group_id: int | None = Field(default=None, ge=1)

    @field_validator("user_code", mode="before")
    @classmethod
    def validate_user_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip() if isinstance(value, str) else value
        if not value:
            return None
        if len(value) != 2:
            raise ValueError("用户代码必须恰好为两个字符")
        return value


class MyUserCodeUpdate(BaseModel):
    """当前登录账号仅可更新自己的名称和用户代码。"""
    name: str | None = Field(default=None, min_length=1, max_length=80)
    user_code: str | None = Field(default=None, min_length=2, max_length=2)

    @field_validator("user_code")
    @classmethod
    def validate_user_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if len(value) != 2:
            raise ValueError("用户代码必须恰好为两个字符")
        return value

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return value.strip() if value else value


class MiaoshouShopQuery(BaseModel):
    site: str | None = Field(default=None, max_length=20)
    page_no: int = Field(default=1, ge=1, alias="pageNo")
    page_size: int = Field(default=100, ge=1, le=100, alias="pageSize")


class DraftMiaoshouPublishInput(BaseModel):
    """发布前必须明确选择一个有权限的妙手店铺。"""
    shop_id: int = Field(ge=1)


class ProductLibraryDraftSource(BaseModel):
    source_type: Literal["product", "material"]
    id: int = Field(gt=0)


class MaterialImportConfirmInput(BaseModel):
    style_id: PositiveInt | None = None
    is_infringing: bool = False
    template_id: int = Field(gt=0)
    urls: list[str] = Field(default_factory=list, max_length=10000)
    file_token: str | None = None
    force_create: bool = False
    request_key: str = Field(min_length=8, max_length=96)


class ProductLibraryTitleGenerate(ProductLibraryDraftSource, TitleMarketSelection):
    method: Literal['prompt', 'library'] = 'prompt'
    platform: Literal["TikTok", "Shopee"] = "TikTok"
    request_key: str | None = Field(default=None, min_length=8, max_length=128)
    additional_requirements: str = Field(default="", max_length=1000)


class ProductLibraryDraftCreate(BaseModel):
    title_platform: Literal["TikTok", "Shopee"] = "TikTok"
    generation_id: int | None = Field(default=None, gt=0)
    template_id: int
    sources: list[ProductLibraryDraftSource] = Field(min_length=1, max_length=MAX_PRODUCT_LIBRARY_SELECTION)
    title: str = Field(min_length=25, max_length=255)
    product_description: str | None = Field(default=None, max_length=5000)

    _validate_title = field_validator("title")(MaterialDraftCreate.validate_title.__func__)


class ProductLibraryDraftGroup(BaseModel):
    generation_id: int | None = Field(default=None, gt=0)
    sources: list[ProductLibraryDraftSource] = Field(min_length=5, max_length=8)
    title: str = Field(min_length=25, max_length=255)

    _validate_title = field_validator("title")(MaterialDraftCreate.validate_title.__func__)


class ProductLibraryDraftBatchCreate(BaseModel):
    title_platform: Literal["TikTok", "Shopee"] = "TikTok"
    template_id: int
    groups: list[ProductLibraryDraftGroup] = Field(min_length=1, max_length=MAX_PRODUCT_LIBRARY_SELECTION // 5)
