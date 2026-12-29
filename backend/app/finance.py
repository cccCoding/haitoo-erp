"""公司管理员财务导入、按下单时间查询和人民币核算。"""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
import hashlib
import json
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from jose import JWTError, jwt
from sqlalchemy import delete, exists, func, literal, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import get_db
from .config import get_settings as app_settings
from .finance_import import LOCAL_TIMEZONE, MAX_BYTES, SheetChoice, decimal_value, parse_workbook
from .finance_export import export_workbook
from .models import (Company, FinanceAdCost, FinanceBill, FinanceErpItem, FinanceExchangeRate, FinanceCompanyRate, FinanceImport,
    FinanceOrder, FinanceShop, FinanceShopSkuCost, Role, User)
from .security import require_roles
from . import finance_sync as sync
from .hub_v5.models import MatrixEnvironment, MatrixShop
from .finance_match import (candidates, chunks, conflict_for_shop, evidence, matches, matrix_evidence, pending_status,
                            recheck_link, write_items, confirm_specified, route_orders, record)
from .models import FinanceMatch, FinanceLink, FinanceExpense, FinanceDispute, FinanceSyncJob

router = APIRouter(prefix='/finance', tags=['finance'])
admin = require_roles(Role.COMPANY_ADMIN)
CENT = Decimal('.01')


def money(value):
    with localcontext() as context:
        context.prec = 64
        return str(value.quantize(CENT, rounding=ROUND_HALF_UP)) if value is not None else None


def timestamp(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


def lock_company(db, user):
    company_id = user.company_id
    # 认证及店铺校验已经进行只读查询。结束其快照，再取得公司锁，确保 MySQL
    # REPEATABLE READ 下等待前次导入完成后能读到最新明细；此调用必须早于任何写入。
    db.rollback()
    if company_id is None or db.scalar(select(Company.id).where(Company.id == company_id).with_for_update()) is None:
        raise HTTPException(403, '当前账号没有有效公司')


def shops_for(db, user, shop_ids):
    ids = set(shop_ids)
    if not ids or any(identity <= 0 for identity in ids) or len(ids) > 500:
        raise HTTPException(400, '必须选择店铺，最多选择 500 个')
    shops = db.scalars(select(FinanceShop).where(FinanceShop.company_id == user.company_id,
        FinanceShop.id.in_(ids)).order_by(FinanceShop.id)).all()
    if len(shops) != len(ids):
        raise HTTPException(404, '店铺不存在或无权访问')
    return shops


def commit(db):
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, '数据发生冲突，请刷新后重试') from exc


class SyncSettings(BaseModel):
    sync_settlements: bool = False
    sync_ads: bool = False


class LinkInput(SyncSettings):
    environment_id: int
    matrix_id: int


class ShopInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    shop_type: Literal['cross_border', 'local'] = 'cross_border'
    matrix: LinkInput | None = None


class ShopTypeInput(BaseModel):
    shop_type: Literal['cross_border', 'local']


class ShopUpdateInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    shop_type: Literal['cross_border', 'local']


def shop_payload(shop, has_platform_data=False):
    return {'id': shop.id, 'name': shop.name, 'shop_type': shop.shop_type,
            'created_at': timestamp(shop.created_at), 'has_platform_data': has_platform_data}


@router.get('/shops')
def list_shops(user: User = Depends(admin), db: Session = Depends(get_db)):
    has_bills = exists().where(FinanceOrder.shop_id == FinanceShop.id, FinanceBill.order_id == FinanceOrder.id)
    return [shop_payload(shop, has_data) for shop, has_data in db.execute(select(FinanceShop, has_bills).where(
        FinanceShop.company_id == user.company_id).order_by(FinanceShop.id))]


class MatrixShopInput(ShopInput):
    matrix: LinkInput


def add_shop(db, user, payload: ShopInput):
    name = payload.name.strip()
    if not name:
        raise HTTPException(400, '请输入店铺名称')
    source, key = matrix_source(db, user, payload.matrix) if payload.matrix else (None, None)
    if db.scalar(select(FinanceShop.id).where(FinanceShop.company_id == user.company_id, FinanceShop.name == name)):
        raise HTTPException(409, '已有同名店铺，请直接选择')
    shop = FinanceShop(company_id=user.company_id, name=name,
                       shop_type=source.shop_type if source else payload.shop_type)
    db.add(shop)
    if source:
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(409, '已有同名店铺，请更换名称') from exc
        queue_matrix_link(db, user, shop.id, source, payload.matrix, key)
    return shop


@router.post('/shops')
def create_shop(payload: ShopInput, user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    shop = add_shop(db, user, payload)
    commit(db)
    return shop_payload(shop)


@router.post('/shops/from-matrix')
def import_matrix_shops(payload: list[MatrixShopInput], user: User = Depends(admin), db: Session = Depends(get_db)):
    if not 1 <= len(payload) <= 500:
        raise HTTPException(400, '请选择 1 至 500 家矩阵店铺')
    if len({item.matrix.matrix_id for item in payload}) != len(payload) or len({
            item.matrix.environment_id for item in payload}) != len(payload):
        raise HTTPException(400, '请勿重复选择同一家矩阵店铺或环境')
    lock_company(db, user)
    shops = []
    for item in payload:
        try:
            shops.append(add_shop(db, user, item))
        except HTTPException as exc:
            db.rollback()
            raise HTTPException(exc.status_code, f'“{item.name}”导入失败，{exc.detail}。本批未导入') from exc
    result = [shop_payload(shop) for shop in shops]
    commit(db)
    return result


def update_shop_details(db, user, shop_id, *, name=None, shop_type):
    shops_for(db, user, [shop_id])
    lock_company(db, user)
    shop = shops_for(db, user, [shop_id])[0]
    name = shop.name if name is None else name.strip()
    if not name:
        raise HTTPException(400, '请输入店铺名称')
    if db.scalar(select(FinanceShop.id).where(FinanceShop.company_id == user.company_id,
            FinanceShop.name == name, FinanceShop.id != shop_id)):
        raise HTTPException(409, '已有同名店铺，请使用其他名称')
    has_data = db.scalar(select(exists().where(FinanceOrder.shop_id == shop_id,
        FinanceBill.order_id == FinanceOrder.id)))
    if shop.shop_type != shop_type:
        if db.get(FinanceLink, shop_id):
            raise HTTPException(409, '请先解除矩阵关联')
        if has_data:
            raise HTTPException(409, '已导入后台账单的店铺不能修改类型，请新建对应类型的店铺')
        shop.shop_type = shop_type
    shop.name = name
    commit(db)
    return shop_payload(shop, has_data)


@router.patch('/shops/{shop_id}')
def update_shop(shop_id: int, payload: ShopUpdateInput, user: User = Depends(admin), db: Session = Depends(get_db)):
    return update_shop_details(db, user, shop_id, name=payload.name, shop_type=payload.shop_type)


@router.patch('/shops/{shop_id}/type')
def change_shop_type(shop_id: int, payload: ShopTypeInput, user: User = Depends(admin), db: Session = Depends(get_db)):
    return update_shop_details(db, user, shop_id, shop_type=payload.shop_type)


EXTRA_SHOP_DATA = dict(expenses=FinanceExpense, links=FinanceLink, jobs=FinanceSyncJob,
                       disputes=FinanceDispute, matches=FinanceMatch)


def deletion_state(db, user, shop):
    """逐行计算预览摘要，包含金额和配置值，避免相同数量的更新绕过校验。"""
    digest = hashlib.sha256()
    def add(value):
        digest.update(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode())
        digest.update(b'\n')
    add([user.company_id, shop.id, shop.name, shop.shop_type, shop.created_at])
    order_ids = select(FinanceOrder.id).where(FinanceOrder.company_id == user.company_id,
        FinanceOrder.shop_id == shop.id)
    queries = {
        'orders': select(FinanceOrder.__table__).where(FinanceOrder.id.in_(order_ids)),
        'bills': select(FinanceBill.__table__).where(FinanceBill.order_id.in_(order_ids)),
        'erp_items': select(FinanceErpItem.__table__).where(FinanceErpItem.order_id.in_(order_ids)),
        'sku_costs': select(FinanceShopSkuCost.__table__).where(
            FinanceShopSkuCost.company_id == user.company_id, FinanceShopSkuCost.shop_id == shop.id),
        'exchange_rates': select(FinanceExchangeRate.__table__).where(FinanceExchangeRate.shop_id == shop.id),
        'ad_costs': select(FinanceAdCost.__table__).where(
            FinanceAdCost.company_id == user.company_id, FinanceAdCost.shop_id == shop.id),
    }
    for name, model in EXTRA_SHOP_DATA.items():
        queries[name] = select(model.__table__).where(model.company_id == user.company_id, model.shop_id == shop.id)
    counts = {}
    for name, query in queries.items():
        add(name)
        counts[name] = 0
        sequence = query.selected_columns.shop_id if name == "links" else query.selected_columns.id
        for row in db.execute(query.order_by(sequence).execution_options(yield_per=400)).mappings():
            add(dict(row))
            counts[name] += 1
    counts = {k: v for k, v in counts.items() if v or k not in EXTRA_SHOP_DATA}
    add(db.scalar(select(func.max(FinanceImport.id)).where(
        FinanceImport.company_id == user.company_id, FinanceImport.shop_id == shop.id)))
    return counts, digest.hexdigest()


@router.get('/shops/{shop_id}/deletion-preview')
def preview_shop_deletion(shop_id: int, user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    shop = shops_for(db, user, [shop_id])[0]
    counts, digest = deletion_state(db, user, shop)
    token = jwt.encode({'purpose': 'finance_shop_deletion', 'user_id': user.id,
        'company_id': user.company_id, 'shop_id': shop.id, 'digest': digest,
        'exp': datetime.now(timezone.utc) + timedelta(minutes=15)}, app_settings().secret_key, algorithm='HS256')
    return {'shop': shop_payload(shop), 'counts': counts, 'preview_token': token}


class ShopDeletionInput(BaseModel):
    confirm_name: str = Field(min_length=1, max_length=120)
    preview_token: str = Field(min_length=1, max_length=4096)


@router.delete('/shops/{shop_id}')
def delete_shop(shop_id: int, payload: ShopDeletionInput, user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    shop = shops_for(db, user, [shop_id])[0]
    if payload.confirm_name != shop.name:
        raise HTTPException(400, '店铺名称不匹配，请输入完整店铺名称')
    try:
        preview = jwt.decode(payload.preview_token, app_settings().secret_key, algorithms=['HS256'])
    except JWTError as exc:
        raise HTTPException(409, '删除预览无效或已过期，请重新预览') from exc
    counts, digest = deletion_state(db, user, shop)
    if any(preview.get(key) != value for key, value in {
            'purpose': 'finance_shop_deletion', 'user_id': user.id,
            'company_id': user.company_id, 'shop_id': shop.id, 'digest': digest}.items()):
        raise HTTPException(409, '店铺或关联数据已变化，请重新预览后确认删除')
    name = shop.name
    try:
        # 历史记录独立于店铺存活；已归档记录不因测试库重用 ID 而被重新命名。
        for record in db.scalars(select(FinanceImport).where(FinanceImport.company_id == user.company_id,
                FinanceImport.shop_id == shop_id)):
            if not record.counts.get('shop_deleted'):
                record.counts = {**record.counts, 'shop_name': name, 'shop_deleted': True}
        order_ids = select(FinanceOrder.id).where(FinanceOrder.company_id == user.company_id,
            FinanceOrder.shop_id == shop_id)
        for model in (FinanceBill, FinanceErpItem):
            db.execute(delete(model).where(model.order_id.in_(order_ids)), execution_options={'synchronize_session': False})
        db.execute(delete(FinanceOrder).where(FinanceOrder.company_id == user.company_id,
            FinanceOrder.shop_id == shop_id), execution_options={'synchronize_session': False})
        db.execute(delete(FinanceShopSkuCost).where(FinanceShopSkuCost.company_id == user.company_id,
            FinanceShopSkuCost.shop_id == shop_id), execution_options={'synchronize_session': False})
        db.execute(delete(FinanceExchangeRate).where(FinanceExchangeRate.shop_id == shop_id),
            execution_options={'synchronize_session': False})
        db.execute(delete(FinanceAdCost).where(FinanceAdCost.company_id == user.company_id,
            FinanceAdCost.shop_id == shop_id), execution_options={'synchronize_session': False})
        for model in EXTRA_SHOP_DATA.values():
            db.execute(delete(model).where(model.company_id == user.company_id, model.shop_id == shop.id))
        db.delete(shop)
        db.add(FinanceImport(company_id=user.company_id, shop_id=shop_id, created_by=user.id,
            kind='deletion', filename='', counts={**counts, 'shop_name': name, 'shop_deleted': True}))
        commit(db)
    except Exception:
        db.rollback()
        raise
    return {'shop_id': shop_id, 'shop_name': name, 'counts': counts}


@router.post('/shops/{shop_id}/imports/{kind}')
def import_file(shop_id: int, kind: Literal['platform', 'erp', 'advertising'], file: UploadFile = File(...),
                sheet_name: str | None = Form(None), user: User = Depends(admin), db: Session = Depends(get_db)):
    shop_type = shops_for(db, user, [shop_id])[0].shop_type
    parsed = parse_upload(file, kind, sheet_name, shop_type)
    return save_upload(db, user, shop_id, kind, shop_type, file, parsed)


def parse_upload(file, kind, sheet_name, shop_type='cross_border'):
    if not (file.filename or '').lower().endswith('.xlsx'):
        raise HTTPException(400, '仅支持 XLSX 文件')
    data = file.file.read(MAX_BYTES + 1)
    try:
        return parse_workbook(data, kind, sheet_name, shop_type=shop_type)
    except SheetChoice as exc:
        raise HTTPException(409, {'message': str(exc), 'sheets': exc.sheets}) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def save_upload(db, user, shop_id, kind, shop_type, file, parsed):
    lock_company(db, user)
    if shops_for(db, user, [shop_id])[0].shop_type != shop_type:
        raise HTTPException(409, '店铺类型已变更，请重新导入')
    if kind == 'advertising':
        return import_ad_costs(db, user, shop_id, file.filename, parsed)
    order_numbers = set(parsed['orders']) | {key[0] for key in parsed['bills']}
    existing_orders = {}
    numbers = sorted(order_numbers)
    for offset in range(0, len(numbers), 400):
        existing_orders.update({o.order_number: o for o in db.scalars(select(FinanceOrder).where(
            FinanceOrder.shop_id == shop_id, FinanceOrder.company_id == user.company_id,
            FinanceOrder.order_number.in_(numbers[offset:offset + 400])))})
    for number in numbers:
        if number not in existing_orders:
            order = FinanceOrder(company_id=user.company_id, shop_id=shop_id, order_number=number)
            db.add(order)
            existing_orders[number] = order
    db.flush()
    counts = {key: 0 for key in ('created', 'updated', 'unchanged')}
    counts.update(source_rows=parsed['source_rows'], ignored=parsed['ignored'], sheet=parsed['sheet'])
    order_ids = [o.id for o in existing_orders.values()]
    if kind == 'platform':
        bills = {}
        for offset in range(0, len(order_ids), 400):
            bills.update({(b.order_id, b.settlement_id, b.sku_id): b for b in db.scalars(select(FinanceBill).where(
                FinanceBill.order_id.in_(order_ids[offset:offset + 400])))})
        if shop_type == 'cross_border':
            # 旧版本允许缺少 SKU 的汇总记录，仅在完整组金额相同时安全补回明细。
            incoming_groups = defaultdict(list)
            for (number, settlement_id, _), values in parsed['bills'].items():
                incoming_groups[(existing_orders[number].id, settlement_id)].append(values)
            removed = False
            for order_id, settlement_id, sku_id in list(bills):
                group = (order_id, settlement_id)
                if sku_id or group not in incoming_groups:
                    continue
                keys = [key for key in bills if key[:2] == group]
                previous = [(bills[key].currency, bills[key].settlement, bills[key].revenue) for key in keys]
                incoming = incoming_groups[group]
                with localcontext() as context:
                    context.prec = 64
                    same = {v[0] for v in previous} == {v[0] for v in incoming} and len({v[0] for v in previous}) == 1 and all(
                        sum(v[i] for v in previous) == sum(v[i] for v in incoming) for i in (1, 2))
                if not same:
                    raise HTTPException(409, '历史结算记录缺少 SKU ID，请先导入金额一致的完整 SKU 明细，再更新金额')
                for key in keys:
                    db.delete(bills.pop(key))
                removed = True
            if removed:
                db.flush()
        for (number, settlement_id, sku_id), values in parsed['bills'].items():
            key = (existing_orders[number].id, settlement_id, sku_id)
            bill = bills.get(key)
            if bill is None:
                bill = FinanceBill(order_id=key[0], settlement_id=settlement_id, sku_id=sku_id)
                db.add(bill)
                counts['created'] += 1
            elif (bill.currency, bill.settlement, bill.revenue) == values:
                counts['unchanged'] += 1
                bill.source_details = parsed['bill_sources'][(number, settlement_id, sku_id)]
                continue
            else:
                counts['updated'] += 1
            bill.matrix_shop_id = None
            bill.currency, bill.settlement, bill.revenue = values
            bill.source_details = parsed['bill_sources'][(number, settlement_id, sku_id)]
        db.flush()
        route_orders(db, user.company_id, numbers)
        # 关联店铺手动补账后重新核对矩阵来源，避免沿用旧的冲突快照。
        if db.get(FinanceLink, shop_id):
            db.add(FinanceSyncJob(company_id=user.company_id, shop_id=shop_id, numbers=numbers))
        counts['unit'] = '账单明细' if shop_type == 'cross_border' else '订单账单'
    else:
        write_items(db, existing_orders, parsed['orders'], counts)
        db.flush()
        confirm_specified(db, user.company_id, shop_id, numbers)
        counts['unit'] = '订单'
    db.add(FinanceImport(company_id=user.company_id, shop_id=shop_id, created_by=user.id,
        kind=kind, filename=(file.filename or '')[:255], counts=counts))
    commit(db)
    return counts


def import_ad_costs(db, user, shop_id, filename, parsed):
    incoming = parsed['ad_costs']
    days = [key[0] for key in incoming]
    existing = {(row.cost_date, row.currency): row for row in db.scalars(select(FinanceAdCost).where(
        FinanceAdCost.company_id == user.company_id, FinanceAdCost.shop_id == shop_id,
        FinanceAdCost.cost_date >= min(days), FinanceAdCost.cost_date <= max(days)))}
    counts = dict(created=0, updated=0, unchanged=0, source_rows=parsed['source_rows'],
        ignored=parsed['ignored'], sheet=parsed['sheet'], unit='条广告日成本')
    for (day, currency), amount in incoming.items():
        row = existing.get((day, currency))
        if row is None:
            row = FinanceAdCost(company_id=user.company_id, shop_id=shop_id, cost_date=day, currency=currency)
            db.add(row)
            counts['created'] += 1
        elif row.amount == amount and row.matrix_shop_id is None:
            counts['unchanged'] += 1
            continue
        else:
            counts['updated'] += 1
        row.matrix_shop_id = None
        row.amount = amount
    db.add(FinanceImport(company_id=user.company_id, shop_id=shop_id, created_by=user.id,
        kind='advertising', filename=(filename or '')[:255], counts=counts))
    commit(db)
    return counts


@router.get('/imports')
def import_history(user: User = Depends(admin), db: Session = Depends(get_db), include_settings: bool = False):
    return [{'id': i.id, 'shop_id': i.shop_id,
             'shop_name': ('全公司' if i.kind == 'rate' else '多店铺') if not i.shop_id else i.counts.get('shop_name', '店铺已删除') if i.counts.get('shop_deleted') else name or i.counts.get('shop_name', '店铺已删除'),
             'shop_deleted': bool(i.counts.get('shop_deleted') or (i.shop_id and name is None)), 'kind': i.kind, 'filename': i.filename,
             'created_by': i.created_by, 'created_by_name': operator_name,
             'created_at': timestamp(i.created_at), 'counts': i.counts}
        for i, name, operator_name in db.execute(select(FinanceImport, FinanceShop.name, User.name).outerjoin(FinanceShop,
            (FinanceShop.id == FinanceImport.shop_id) & (FinanceShop.company_id == FinanceImport.company_id))
            .outerjoin(User, (User.id == FinanceImport.created_by) & (User.company_id == FinanceImport.company_id))
            .where(FinanceImport.company_id == user.company_id,
                   True if include_settings else FinanceImport.kind.not_in(('sku', 'rate')))
            .order_by(FinanceImport.id.desc()).limit(100))]


class CompanyRates:
    def __init__(self, db, company_id):
        self.shared = dict(db.execute(select(FinanceCompanyRate.currency, FinanceCompanyRate.rate)
            .where(FinanceCompanyRate.company_id == company_id)).all())
        self.legacy = defaultdict(dict)
        for row in db.scalars(select(FinanceExchangeRate).join(
                FinanceShop, FinanceShop.id == FinanceExchangeRate.shop_id).where(
                FinanceShop.company_id == company_id).order_by(FinanceExchangeRate.shop_id)):
            self.legacy[row.currency][row.shop_id] = row.rate

    def rate(self, currency, shop_id=None):
        if currency == 'CNY':
            return Decimal(1)
        if currency in self.shared:
            return self.shared[currency]
        return self.legacy.get(currency, {}).get(shop_id)


@router.get('/settings')
def get_settings(user: User = Depends(admin), db: Session = Depends(get_db)):
    company = user.company_id
    rates = CompanyRates(db, company)
    currencies = set(rates.shared) | set(rates.legacy)
    currencies.update(db.scalars(select(FinanceBill.currency).join(
        FinanceOrder, FinanceBill.order_id == FinanceOrder.id).where(FinanceOrder.company_id == company).distinct()))
    for model in (FinanceAdCost, FinanceExpense):
        currencies.update(db.scalars(select(model.currency).where(model.company_id == company).distinct()))
    return {'rates': [dict(currency=currency,
                           rate=str(value) if (value := rates.rate(currency)) is not None else None,
                           legacy=[dict(shop_id=shop, rate=str(rate))
                                   for shop, rate in rates.legacy.get(currency, {}).items()])
                      for currency in sorted(currencies)]}


class RateInput(BaseModel):
    # 拒绝旧页面提交的单店配置，避免误改整家公司。
    model_config = {'extra': 'forbid'}
    currency: str = Field(pattern='^[A-Z]{3}$')
    rate: str = Field(max_length=40)


class RatesInput(BaseModel):
    items: list[RateInput] = Field(min_length=1, max_length=500)


@router.put('/exchange-rates')
def save_rates(payload: RatesInput, user: User = Depends(admin), db: Session = Depends(get_db)):
    values = {}
    try:
        for item in payload.items:
            rate = decimal_value(item.rate, '汇率', places=8, maximum=Decimal('9999999999.99999999'), positive=True)
            if item.currency in values:
                raise ValueError('同一币种不能重复提交')
            if item.currency == 'CNY' and rate != 1:
                raise ValueError('人民币汇率固定为 1')
            values[item.currency] = rate
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    values.pop('CNY', None)
    if not values:
        return {'updated': 0}
    lock_company(db, user)
    company = user.company_id
    existing = {row.currency: row for row in db.scalars(select(FinanceCompanyRate).where(
        FinanceCompanyRate.company_id == company, FinanceCompanyRate.currency.in_(values)))}
    for currency, rate in values.items():
        if currency in existing:
            existing[currency].rate = rate
        else:
            db.add(FinanceCompanyRate(company_id=company, currency=currency, rate=rate))
    db.execute(delete(FinanceExchangeRate).where(
        FinanceExchangeRate.shop_id.in_(select(FinanceShop.id).where(FinanceShop.company_id == company)),
        FinanceExchangeRate.currency.in_(values)), execution_options={'synchronize_session': False})
    changes = '、'.join(f'{code} {value}' for code, value in values.items())
    record(db, company, user.id, None, 'rate', dict(summary=f'公司统一汇率 · {changes}'))
    commit(db)
    return {'updated': len(values)}


SKU_COST_LIMIT = 2000


class ShopSkuInput(BaseModel):
    shop_id: int
    base_sku: str = Field(min_length=1, max_length=120)


class SkuCostsInput(BaseModel):
    items: list[ShopSkuInput] = Field(min_length=1, max_length=SKU_COST_LIMIT)
    unit_cost: str = Field(max_length=40)


@router.put('/sku-costs')
def save_sku_costs(payload: SkuCostsInput, user: User = Depends(admin), db: Session = Depends(get_db)):
    keys = {(item.shop_id, item.base_sku.strip()) for item in payload.items}
    if any(not sku for _, sku in keys):
        raise HTTPException(400, '基础 SKU 无效')
    try:
        cost = decimal_value(payload.unit_cost, '单件衣服成本', places=2, maximum=Decimal('9999999999999999.99'))
        if cost < 0:
            raise ValueError('单件衣服成本不能为负数')
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    lock_company(db, user)
    shop_ids = {shop_id for shop_id, _ in keys}
    shops_for(db, user, list(shop_ids))
    bases = {sku for _, sku in keys}
    known = set(db.execute(select(FinanceOrder.shop_id, FinanceErpItem.base_sku).join(FinanceOrder,
        FinanceOrder.id == FinanceErpItem.order_id).where(FinanceOrder.company_id == user.company_id,
        FinanceOrder.shop_id.in_(shop_ids), FinanceErpItem.base_sku.in_(bases)).distinct()))
    if not keys.issubset(known):
        raise HTTPException(400, '所选 SKU 不存在或无权访问')
    existing = {(row.shop_id, row.base_sku): row for row in db.scalars(select(FinanceShopSkuCost).where(
        FinanceShopSkuCost.company_id == user.company_id, FinanceShopSkuCost.shop_id.in_(shop_ids),
        FinanceShopSkuCost.base_sku.in_(bases)))}
    for shop_id, sku in sorted(keys):
        row = existing.get((shop_id, sku))
        if row is None:
            row = FinanceShopSkuCost(company_id=user.company_id, shop_id=shop_id, base_sku=sku)
            db.add(row)
        row.unit_cost = cost
    for shop_id in shop_ids:
        skus = sorted(base for sid, base in keys if sid == shop_id)
        record(db, user.company_id, user.id, shop_id, 'sku', dict(
            summary=f'{len(skus)} 个 SKU 调整为 ¥{cost}，含 {", ".join(skus[:3])}', skus=skus))
    commit(db)
    return {'updated': len(keys)}


def finance_range(paid_from, paid_to):
    if paid_from.tzinfo is None or paid_to.tzinfo is None:
        raise HTTPException(400, '开始和结束时间必须包含时区')
    start, end = [value.astimezone(timezone.utc).replace(tzinfo=None) for value in (paid_from, paid_to)]
    if start >= end or end - start > timedelta(days=365):
        raise HTTPException(400, '开始时间须早于结束时间，且查询范围不能超过一年（365 天）')
    return start, end


def query_scope(shop_ids: list[int] = Query(..., min_length=1, max_length=500),
                paid_from: datetime = Query(...), paid_to: datetime = Query(...),
                user: User = Depends(admin), db: Session = Depends(get_db)):
    return shops_for(db, user, shop_ids), *finance_range(paid_from, paid_to)


def sku_update_times(db, company_id, keys):
    """按本页已设置的店铺 SKU 倒查最近一次批量设置，旧数据不推测时间。"""
    times = {}
    if not keys:
        return times
    logs = select(FinanceImport.shop_id, FinanceImport.created_at, FinanceImport.counts).where(
        FinanceImport.company_id == company_id, FinanceImport.kind == 'sku',
        FinanceImport.shop_id.in_({sid for sid, _ in keys})).order_by(FinanceImport.id.desc())
    with db.execute(logs.execution_options(yield_per=100)) as records:
        for sid, created, counts in records:
            for sku in counts.get('skus', []):
                if (sid, sku) in keys:
                    times.setdefault((sid, sku), timestamp(created))
            if len(times) == len(keys):
                break
    return times


@router.get('/sku-costs')
def list_sku_costs(shop_ids: list[int] = Query(..., min_length=1, max_length=500),
                   paid_from: datetime | None = None, paid_to: datetime | None = None,
                   sku_search: str = Query('', max_length=120), sku_cost_status: Literal['all', 'set', 'unset'] = 'all',
                   page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=SKU_COST_LIMIT),
                   user: User = Depends(admin), db: Session = Depends(get_db)):
    names = {s.id: s.name for s in shops_for(db, user, shop_ids)}
    sku = FinanceErpItem.base_sku
    known = select(FinanceOrder.shop_id, sku).join(FinanceErpItem, FinanceErpItem.order_id == FinanceOrder.id).where(
        FinanceOrder.company_id == user.company_id, FinanceOrder.shop_id.in_(names))
    if paid_from is not None or paid_to is not None:
        if not paid_from or not paid_to:
            raise HTTPException(400, '请同时指定开始和结束日期')
        known = known.where(FinanceOrder.paid_at.between(*finance_range(paid_from, paid_to)))
    prefix = sku_search.strip()
    if prefix:
        known = known.where(func.substr(sku, 1, len(prefix)) == prefix)
    pairs = known.distinct().subquery()
    cost = FinanceShopSkuCost
    query = select(pairs.c.shop_id, pairs.c.base_sku, cost.unit_cost).outerjoin(cost,
        (cost.company_id == user.company_id) & (cost.shop_id == pairs.c.shop_id) & (cost.base_sku == pairs.c.base_sku))
    total, configured = db.execute(query.with_only_columns(func.count(), func.count(cost.id))).one()
    if sku_cost_status != 'all':
        query = query.where(cost.id.is_not(None) if sku_cost_status == 'set' else cost.id.is_(None))
    rows = db.execute(query.order_by(pairs.c.base_sku, pairs.c.shop_id).offset((page-1)*page_size).limit(page_size)).all()
    times = sku_update_times(db, user.company_id, {(sid, base) for sid, base, unit in rows if unit is not None})
    counts = {'all': total, 'set': configured, 'unset': total - configured}
    return dict(total=counts[sku_cost_status], counts=counts, items=[
        dict(shop_id=sid, shop_name=names[sid], base_sku=base, unit_cost=money(unit), updated_at=times.get((sid, base)))
        for sid, base, unit in rows])


def calculate(db, user, shops, start, end):
    with localcontext() as context:
        context.prec = 64
        return _calculate(db, user, shops, start, end)


def ad_cost_query(user, shops, start, end, model=FinanceAdCost):
    first, last = [value.replace(tzinfo=timezone.utc).astimezone(LOCAL_TIMEZONE).date() for value in (start, end)]
    return select(model).where(model.company_id == user.company_id,
        model.shop_id.in_([s.id for s in shops]),
        model.cost_date >= first, model.cost_date <= last)


def cost_summaries(db, user, shops, start, end, rates, model, daily):
    output = {s.id: {'amount': Decimal(0), 'ad_record_count': 0, 'ad_missing_currencies': []} for s in shops}
    query = ad_cost_query(user, shops, start, end, model).with_only_columns(
        model.shop_id, model.currency, model.cost_date, func.sum(model.amount), func.count(model.id)
    ).group_by(model.shop_id, model.currency, model.cost_date).order_by(model.cost_date)
    for shop_id, currency, day, amount, count in db.execute(query):
        row = output[shop_id]
        row['ad_record_count'] += count
        rate = rates.rate(currency, shop_id)
        if rate is None and amount:
            row['ad_missing_currencies'].append(currency)
            daily[(shop_id, day)][model] = None
        else:
            previous = Decimal(money(row['amount']))
            row['amount'] += amount * (rate if rate is not None else Decimal(0))
            # 分日差额吸收分位尾差，使趋势合计与店铺汇总一致。
            bucket = daily[(shop_id, day)]
            if bucket.get(model, 0) is not None:
                bucket[model] += Decimal(money(row['amount'])) - previous
    for row in output.values():
        row['ad_missing_currencies'].sort()
        row['amount'] = None if row['ad_missing_currencies'] else row['amount'].quantize(CENT, rounding=ROUND_HALF_UP)
    missing = sorted({currency for row in output.values() for currency in row['ad_missing_currencies']})
    output[None] = {'amount': None if missing else sum((row['amount'] for row in output.values()), Decimal(0)),
        'ad_record_count': sum(row['ad_record_count'] for row in output.values()), 'ad_missing_currencies': missing}
    return output


@router.get('/ad-costs')
def list_ad_costs(scope=Depends(query_scope), page: int = Query(1, ge=1),
                  page_size: int = Query(20, ge=1, le=1000),
                  user: User = Depends(admin), db: Session = Depends(get_db)):
    shops, start, end = scope
    names = {s.id: s.name for s in shops}
    query = ad_cost_query(user, shops, start, end)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rates = CompanyRates(db, user.company_id)
    items = []
    with localcontext() as context:
        context.prec = 64
        for row in db.scalars(query.order_by(FinanceAdCost.cost_date.desc(), FinanceAdCost.shop_id,
                FinanceAdCost.currency).offset((page - 1) * page_size).limit(page_size)):
            rate = rates.rate(row.currency, row.shop_id)
            missing = rate is None and row.amount != 0
            items.append({'id': row.id, 'shop_id': row.shop_id, 'shop_name': names[row.shop_id],
                'source': 'matrix' if row.matrix_shop_id else 'manual',
                'cost_date': row.cost_date.isoformat(), 'currency': row.currency, 'amount': str(row.amount),
                'rate': str(rate) if rate is not None else None,
                'cny_amount': None if missing else money(row.amount * (rate if rate is not None else Decimal(0))),
                'status': '缺汇率' if missing else '已换算'})
    return {'items': items, 'total': total}


def _calculate(db, user, shops, start, end):
    shop_names = {s.id: s.name for s in shops}
    shop_types = {s.id: s.shop_type for s in shops}
    query = select(FinanceOrder).where(FinanceOrder.company_id == user.company_id,
        FinanceOrder.shop_id.in_(shop_names), FinanceOrder.paid_at >= start, FinanceOrder.paid_at <= end)
    orders = db.scalars(query.order_by(FinanceOrder.paid_at.desc(), FinanceOrder.id.desc())).all()
    scoped_ids = query.with_only_columns(FinanceOrder.id).order_by(None)
    bills, items = defaultdict(list), defaultdict(list)
    for bill in db.scalars(select(FinanceBill).where(FinanceBill.order_id.in_(scoped_ids))):
        bills[bill.order_id].append(bill)
    for item in db.scalars(select(FinanceErpItem).where(FinanceErpItem.order_id.in_(scoped_ids)).order_by(FinanceErpItem.platform_sku)):
        items[item.order_id].append(item)
    costs = {(c.shop_id, c.base_sku): c.unit_cost for c in db.scalars(select(FinanceShopSkuCost).where(
        FinanceShopSkuCost.company_id == user.company_id, FinanceShopSkuCost.shop_id.in_(shop_names)))}
    rates = CompanyRates(db, user.company_id)
    summaries = {s.id: {'shop_id': s.id, 'shop_name': s.name, 'order_count': 0, 'converted_count': 0,
        'calculated_count': 0, 'erp_only_count': 0, 'unit_count': 0, 'calculated_unit_count': 0,
        'sales': Decimal(0), 'settlement': Decimal(0),
        'cost': Decimal(0), 'profit': Decimal(0)} for s in shops}
    rows, sku_rows = [], {}
    for order in orders:
        statuses, currencies, details = [], {}, []
        settlement, revenue, cost = Decimal(0), Decimal(0), Decimal(0)
        for bill in bills[order.id]:
            raw = currencies.setdefault(bill.currency, {'settlement': Decimal(0), 'revenue': Decimal(0)})
            raw['settlement'] += bill.settlement
            raw['revenue'] += bill.revenue
        converted = bool(currencies)
        currency_rows = []
        for currency, raw in sorted(currencies.items()):
            rate = rates.rate(currency, order.shop_id)
            if rate is None:
                converted = False
                statuses.append('缺汇率')
            else:
                settlement += raw['settlement'] * rate
                revenue += raw['revenue'] * rate
            currency_rows.append({'currency': currency, 'settlement': str(raw['settlement']),
                'revenue': str(raw['revenue']), 'rate': str(rate) if rate is not None else None})
        cost_known = bool(items[order.id])
        for item in items[order.id]:
            unit_cost = costs.get((order.shop_id, item.base_sku))
            if unit_cost is None:
                statuses.append('缺成本')
                cost_known = False
            else:
                cost += unit_cost * item.quantity
            detail = {'platform_sku': item.platform_sku, 'base_sku': item.base_sku, 'quantity': item.quantity,
                'unit_cost': money(unit_cost), 'line_cost': money(unit_cost * item.quantity) if unit_cost is not None else None}
            details.append(detail)
            sku_row = sku_rows.setdefault((order.shop_id, item.base_sku), {'shop_id': order.shop_id,
                'shop_name': shop_names[order.shop_id], 'base_sku': item.base_sku, 'quantity': 0, 'accounted_quantity': 0, 'order_count': 0,
                'unit_cost': detail['unit_cost'],
                '_orders': set()})
            sku_row['quantity'] += item.quantity
            sku_row['_orders'].add(order.id)
        if not currencies:
            statuses.append('缺后台账单')
        if not items[order.id]:
            statuses.append('缺 ERP')
        ready = converted and cost_known
        settlement = settlement.quantize(CENT, rounding=ROUND_HALF_UP) if converted else None
        revenue = revenue.quantize(CENT, rounding=ROUND_HALF_UP) if converted else None
        cost = cost if cost_known else None
        profit = settlement - cost if ready else None
        summary = summaries[order.shop_id]
        units = sum(item.quantity for item in items[order.id])
        summary['unit_count'] += units
        if currencies:
            summary['order_count'] += 1
            if converted:
                summary['converted_count'] += 1
                summary['sales'] += revenue
                summary['settlement'] += settlement
            if ready:
                summary['calculated_count'] += 1
                summary['calculated_unit_count'] += units
                for item in items[order.id]:
                    sku_rows[order.shop_id, item.base_sku]['accounted_quantity'] += item.quantity
                summary['cost'] += cost
                summary['profit'] += profit
        else:
            summary['erp_only_count'] += 1
        rows.append({'id': order.id, 'shop_id': order.shop_id, 'shop_name': shop_names[order.shop_id], 'shop_type': shop_types[order.shop_id],
            'order_number': order.order_number, 'paid_at': timestamp(order.paid_at), 'has_bill': bool(currencies),
            'statuses': sorted(set(statuses)) or ['已核算'], 'sales': money(revenue), 'settlement': money(settlement),
            'cost': money(cost), 'profit': money(profit), 'currencies': currency_rows, 'items': details,
            'bills': [{'source': 'matrix' if b.matrix_shop_id else 'manual', 'settlement_id': b.settlement_id, 'sku_id': b.sku_id or None, 'currency': b.currency,
                      'settlement': str(b.settlement), 'revenue': str(b.revenue),
                      'source_details': b.source_details or []} for b in bills[order.id]]})
    total = {'shop_id': None, 'shop_name': '合计', **{key: sum(s[key] for s in summaries.values()) for key in (
        'order_count', 'converted_count', 'calculated_count', 'erp_only_count', 'unit_count', 'calculated_unit_count', 'sales', 'settlement', 'cost', 'profit')}}
    output_summaries = []
    daily = defaultdict(lambda: defaultdict(Decimal))
    advertising = cost_summaries(db, user, shops, start, end, rates, FinanceAdCost, daily)
    expenses = cost_summaries(db, user, shops, start, end, rates, FinanceExpense, daily)
    for order in rows:
        day = datetime.fromisoformat(order["paid_at"]).astimezone(LOCAL_TIMEZONE).date()
        bucket = daily[(order["shop_id"], day)]
        if order["has_bill"]:
            bucket["count"] += 1
            for field in ("profit", "sales", "settlement"):
                if order[field] is not None:
                    bucket[field] += Decimal(order[field])
                    bucket[field + "_count"] += 1
    trend = defaultdict(list)
    totals = defaultdict(lambda: defaultdict(Decimal))
    for (_, day), bucket in daily.items():
        for key, value in bucket.items():
            if value is None or totals[day][key] is None:
                totals[day][key] = None
            else:
                totals[day][key] += value
    daily.update({(None, day): bucket for day, bucket in totals.items()})
    for (shop_id, day), bucket in sorted(daily.items(), key=lambda pair: pair[0][1]):
        ads, extra = bucket[FinanceAdCost], bucket[FinanceExpense]
        point = dict(day=day.isoformat(), ad_cost=money(ads), other_cost=money(extra),
                     order_count=int(bucket["count"]))
        for field in ("profit", "sales", "settlement"):
            value = bucket[field] if bucket[field + "_count"] or not bucket["count"] else None
            if field == "profit":
                value = None if None in (ads, extra, value) else value - ads - extra
            point[field] = money(value)
        trend[shop_id].append(point)
    unresolved = dict(db.execute(select(FinanceDispute.shop_id, func.count()).join(FinanceOrder,
        (FinanceOrder.shop_id == FinanceDispute.shop_id) & (FinanceOrder.order_number == FinanceDispute.order_number))
        .where(FinanceDispute.company_id == user.company_id, FinanceDispute.decision.is_(None),
               FinanceDispute.shop_id.in_(shop_names), FinanceOrder.paid_at.between(start, end))
        .group_by(FinanceDispute.shop_id)).all())
    unresolved[None] = sum(unresolved.values())
    for summary in [*summaries.values(), total]:
        ad = advertising[summary['shop_id']]
        profit = summary['profit'] if summary['calculated_count'] or not summary['order_count'] else None
        extra = expenses[summary['shop_id']]
        net = None if None in (profit, ad['amount'], extra['amount']) else profit - ad['amount'] - extra['amount']
        calculated_units = summary['calculated_unit_count']
        average = net / calculated_units if net is not None and calculated_units > 0 else None
        partial = summary['order_count'] != summary['calculated_count'] or bool(summary['erp_only_count']) or net is None
        conflict_count = unresolved.get(summary['shop_id'], 0)
        partial = partial or bool(conflict_count)
        output_summaries.append({**summary, 'net_profit': money(net), 'avg_profit_per_unit': money(average),
            'partial': partial, 'conflict_count': conflict_count,
            'other_cost': money(extra['amount']), 'other_missing_currencies': extra['ad_missing_currencies'],
            'trend': trend[summary['shop_id']], 'pending_count': summary['order_count'] - summary['calculated_count'],
            'sales': money(summary['sales']) if summary['converted_count'] or not summary['order_count'] else None,
            'settlement': money(summary['settlement']) if summary['converted_count'] or not summary['order_count'] else None,
            'cost': money(summary['cost']) if summary['calculated_count'] or not summary['order_count'] else None,
            'profit': money(profit), 'ad_cost': money(ad['amount']),
            'ad_record_count': ad['ad_record_count'], 'ad_missing_currencies': ad['ad_missing_currencies'],
            'profit_after_ads': money(profit - ad['amount']) if profit is not None and ad['amount'] is not None else None})
    for row in sku_rows.values():
        row['order_count'] = len(row.pop('_orders'))
        unit_cost = costs.get((row['shop_id'], row['base_sku']))
        row['accounted_cost'] = money(unit_cost * row['accounted_quantity']) if unit_cost is not None else None
        row['total_cost'] = money(unit_cost * row['quantity']) if unit_cost is not None else None
    return rows, sorted(sku_rows.values(), key=lambda row: (row['base_sku'], row['shop_id'])), output_summaries


def beijing(value):
    return datetime.fromisoformat(value).astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)


@router.get('/results')
def results(scope=Depends(query_scope), order_page: int = Query(1, ge=1), sku_page: int = Query(1, ge=1),
            page_size: int = Query(20, ge=1, le=1000), sku_search: str = Query('', max_length=120),
            sku_page_size: int = Query(20, ge=1, le=1000),
            sku_cost_status: Literal['all', 'set', 'unset'] = Query('all'),
            order_status: Literal['all', 'calculated', 'pending', 'settled', 'unsettled'] = Query('all'),
            order_search: str = Query('', max_length=120),
            reason: Literal['', '缺成本', '缺汇率', '缺后台账单', '缺 ERP'] = Query(''),
            download_orders: bool = False,
            user: User = Depends(admin), db: Session = Depends(get_db)):
    shops, start, end = scope
    rows, skus, summaries = calculate(db, user, shops, start, end)
    if order_status == 'calculated':
        rows = [row for row in rows if '已核算' in row['statuses']]
    elif order_status == 'pending':
        rows = [row for row in rows if '已核算' not in row['statuses']]
    elif order_status in ('settled', 'unsettled'):
        rows = [row for row in rows if row['has_bill'] == (order_status == 'settled')]
    if reason:
        rows = [row for row in rows if reason in row['statuses']]
    if term := order_search.strip().casefold():
        rows = [row for row in rows if term in row['order_number'].casefold()]
    if download_orders:
        records = [(row['shop_name'], row['order_number'], beijing(row['paid_at']),
                    *(Decimal(row[k]) if row[k] is not None else None for k in ('sales', 'settlement', 'cost', 'profit')),
                    '、'.join(row['statuses'])) for row in rows]
        return export_workbook('订单明细.xlsx', [('订单明细', ['店铺', '订单编号', '下单时间（北京时间）',
            '销售额', '结算金额', '商品成本', '订单利润', '核算状态'], records)])
    orders = {'items': rows[(order_page - 1) * page_size:order_page * page_size], 'total': len(rows)}
    if order_status == 'pending':
        # 按筛选后的全部订单汇总，与弹窗商品成本列一致，缺成本的整单不计入。
        missing = sum(row['cost'] is None for row in rows)
        with localcontext() as ctx:
            ctx.prec = 64
            cost = sum((Decimal(row['cost']) for row in rows if row['cost'] is not None), Decimal(0))
        orders['cost_total'] = None if rows and missing == len(rows) else money(cost)
        orders['missing_cost_count'] = missing
    skus = [s for s in skus if s['base_sku'].startswith(sku_search.strip())]
    if sku_cost_status != 'all':
        skus = [s for s in skus if (s['unit_cost'] is not None) == (sku_cost_status == 'set')]
    return {'query': {'shop_ids': [s.id for s in shops], 'paid_from': timestamp(start), 'paid_to': timestamp(end)},
        'summaries': summaries[:-1], 'total': summaries[-1],
        'orders': orders,
        'skus': {'items': skus[(sku_page - 1) * sku_page_size:sku_page * sku_page_size], 'total': len(skus)}}


@router.get('/pending-payment-time')
def pending_time(shop_ids: list[int] = Query(..., min_length=1, max_length=500), page: int = Query(1, ge=1),
                 page_size: int = Query(20, ge=1, le=1000), user: User = Depends(admin), db: Session = Depends(get_db)):
    shops = shops_for(db, user, shop_ids)
    names = {s.id: s.name for s in shops}
    query = pending_order_query(user, shops)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(FinanceOrder.id.desc())
        .offset((page - 1) * page_size).limit(page_size)).all()
    return {'total': total, 'items': [{'id': r.id, 'shop_name': names[r.shop_id], 'order_number': r.order_number} for r in rows]}


def pending_order_query(user, shops):
    return select(FinanceOrder).where(FinanceOrder.company_id == user.company_id,
        FinanceOrder.shop_id.in_([s.id for s in shops]), FinanceOrder.paid_at.is_(None),
        exists().where(FinanceBill.order_id == FinanceOrder.id))


@router.get('/exports/missing-bills')
def export_missing_bills(scope=Depends(query_scope), user: User = Depends(admin), db: Session = Depends(get_db)):
    shops, start, end = scope
    rows, _, _ = calculate(db, user, shops, start, end)
    rows = [row for row in rows if not row['has_bill']]
    orders = [(row['shop_name'], row['order_number'], beijing(row['paid_at']),
               Decimal(row['cost']) if row['cost'] is not None else None, '缺后台账单') for row in rows]
    items = [(row['shop_name'], row['order_number'], item['platform_sku'], item['base_sku'], item['quantity'],
              Decimal(item['unit_cost']) if item['unit_cost'] is not None else None,
              Decimal(item['line_cost']) if item['line_cost'] is not None else None) for row in rows for item in row['items']]
    return export_workbook('缺后台账单订单.xlsx', [
        ('订单汇总', ['店铺', '订单编号', '下单时间（北京时间）', '衣服成本（人民币）', '状态'], orders),
        ('商品明细', ['店铺', '订单编号', '平台 SKU', '基础 SKU', '商品数量', '单件成本（人民币）', '商品成本（人民币）'], items)])


@router.get('/exports/pending-order-time')
def export_pending_time(shop_ids: list[int] = Query(..., min_length=1, max_length=500),
                        user: User = Depends(admin), db: Session = Depends(get_db)):
    shops = shops_for(db, user, shop_ids)
    names = {s.id: s.name for s in shops}
    query = pending_order_query(user, shops)
    orders = db.scalars(query.order_by(FinanceOrder.id.desc())).all()
    lookup = {row.id: row for row in orders}
    bills = db.scalars(select(FinanceBill).where(FinanceBill.order_id.in_(
        query.with_only_columns(FinanceOrder.id))).order_by(FinanceBill.order_id.desc(), FinanceBill.id))
    details = [(names[lookup[b.order_id].shop_id], lookup[b.order_id].order_number, b.settlement_id,
        b.sku_id, b.currency, b.revenue, b.settlement) for b in bills]
    return export_workbook('下单时间待补订单.xlsx', [
        ('订单汇总', ['店铺', '订单编号', '待处理'],
            [(names[row.shop_id], row.order_number, '补导 ERP 商品及下单时间') for row in orders]),
        ('账单明细', ['店铺', '订单编号', '结算单 ID', 'SKU ID', '货币', '总收入（原币）', '结算金额（原币）'], details)])


@router.post('/imports/erp')
def multi_import(file: UploadFile = File(...), sheet_name: str | None = Form(None),
                 user: User = Depends(admin), db: Session = Depends(get_db)):
    parsed = parse_upload(file, 'erp', sheet_name)
    lock_company(db, user)
    result = route_orders(db, user.company_id, list(parsed['orders']), parsed['orders'])
    result['summary'] = (f"共 {result['total']} 单，匹配 {result['matched']}，"
                         f"待匹配 {result['pending']}，冲突 {result['conflict']}")
    record(db, user.company_id, user.id, None, 'multi_erp', result, file.filename or '')
    commit(db)
    return result


class ExpenseInput(BaseModel):
    shop_id: int
    cost_date: date
    currency: str = Field(default='CNY', pattern='^[A-Z]{3}$')
    amount: str = Field(max_length=40)
    note: str = Field(default='', max_length=523)


@router.get('/expenses')
def expenses(scope=Depends(query_scope), page: int = Query(1, ge=1), note: str = Query('', max_length=523),
             page_size: int = Query(20, ge=1, le=1000),
             user: User = Depends(admin), db: Session = Depends(get_db)):
    shops, start, end = scope
    query = ad_cost_query(user, shops, start, end, FinanceExpense)
    if note.strip():
        query = query.where(FinanceExpense.note.contains(note.strip(), autoescape=True))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rates = CompanyRates(db, user.company_id)
    items = []
    for row in db.scalars(query.order_by(FinanceExpense.cost_date.desc(), FinanceExpense.id.desc())
                          .offset((page-1)*page_size).limit(page_size)):
        rate = rates.rate(row.currency, row.shop_id)
        with localcontext() as ctx:
            ctx.prec = 64
            items.append(dict(id=row.id, shop_id=row.shop_id, cost_date=row.cost_date,
                currency=row.currency, amount=str(row.amount), note=row.note, updated_by=row.updated_by,
                updated_at=timestamp(row.updated_at), cny_amount=money(row.amount * rate) if rate else None))
    return dict(total=total, items=items)


def expense_row(db, user, expense_id):
    row = db.get(FinanceExpense, expense_id)
    if not row or row.company_id != user.company_id:
        raise HTTPException(404, '费用不存在')
    return row


@router.post('/expenses')
@router.put('/expenses/{expense_id}')
def save_expense(payload: ExpenseInput, expense_id: int | None = None,
                 user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    shops_for(db, user, [payload.shop_id])
    row = expense_row(db, user, expense_id) if expense_id is not None else FinanceExpense(company_id=user.company_id)
    try:
        row.amount = decimal_value(payload.amount, '费用金额', positive=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    row.shop_id, row.cost_date = payload.shop_id, payload.cost_date
    row.currency, row.note, row.updated_by = payload.currency, payload.note.strip(), user.id
    row.updated_at = datetime.utcnow()
    db.add(row)
    db.flush()
    action = '修改' if expense_id else '新增'
    record(db, user.company_id, user.id, row.shop_id, 'expense', dict(
        summary=f"{action} #{row.id} · {row.cost_date} 其他成本 {row.amount} {row.currency}"))
    commit(db)
    return {'id': row.id}


@router.delete('/expenses/{expense_id}')
def delete_expense(expense_id: int, user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    row = expense_row(db, user, expense_id)
    record(db, user.company_id, user.id, row.shop_id, 'expense', dict(
        summary=f"删除 #{row.id} · {row.cost_date} 其他成本 {row.amount} {row.currency}"))
    db.delete(row)
    commit(db)
    return {'deleted': expense_id}


@router.get('/exports/profit')
def export_profit(scope=Depends(query_scope), user: User = Depends(admin), db: Session = Depends(get_db)):
    _, _, summaries = calculate(db, user, *scope)
    rows = [(s['shop_name'], s['order_count'], *[Decimal(s[k]) if s[k] is not None else None
             for k in ('sales', 'settlement', 'cost', 'ad_cost', 'other_cost', 'net_profit')],
             '部分核算' if s['partial'] else '已核算', s['order_count'] + s['erp_only_count'], s['erp_only_count'],
             s['calculated_count'], s['pending_count'] + s['erp_only_count'], s['unit_count'],
             Decimal(s['avg_profit_per_unit']) if s['avg_profit_per_unit'] is not None else None) for s in summaries]
    return export_workbook('店铺利润.xlsx', [('店铺利润', ['店铺', '已结算', '销售额', '结算金额',
        '商品成本', '广告成本', '其他成本', '核算利润', '状态', '总订单', '未结算', '已核算', '待核算', '总销量', '件均利润'], rows)])


@router.get('/matrix')
def matrix_choices(user: User = Depends(admin), db: Session = Depends(get_db)):
    company = user.company_id
    links = list(db.scalars(select(FinanceLink).where(FinanceLink.company_id == company)))
    busy = set(db.scalars(select(FinanceSyncJob.shop_id).where(FinanceSyncJob.company_id == company)))
    bound = {link.matrix_shop_id for link in links}
    choices = []
    names = {}
    for env, shop in db.execute(select(MatrixEnvironment, MatrixShop).join(
            MatrixShop, MatrixShop.id == MatrixEnvironment.shop_id).where(
            MatrixEnvironment.company_id == company, MatrixShop.company_id == company)):
        label = f"{shop.name} · MY · {shop.external_id or shop.verified_seller_id or env.container_code}"
        names[env.id] = label
        if shop.id not in bound and sync.identity(env, shop):
            choices.append(dict(value=env.id, name=shop.name, label=label, shop_type=shop.shop_type, matrix_id=shop.id))
    return dict(choices=choices, links={l.shop_id: dict(
        sync_settlements=l.sync_settlements, sync_ads=l.sync_ads,
        name=names.get(l.environment_id, f"矩阵店铺 #{l.matrix_shop_id}") if sync.valid(db, l) else f"原矩阵店铺 #{l.matrix_shop_id}",
        synced_at=timestamp(l.synced_at), status=('身份变化，已暂停' if not sync.valid(db, l) else
        l.error or ('同步中' if l.shop_id in busy else '已同步'))) for l in links})


def clear_jobs(db, company, shop):
    db.execute(delete(FinanceSyncJob).where(FinanceSyncJob.company_id == company, FinanceSyncJob.shop_id == shop))


def matrix_source(db, user, payload):
    env = db.get(MatrixEnvironment, payload.environment_id)
    source = db.get(MatrixShop, payload.matrix_id)
    key = sync.identity(env, source)
    if not key or source.company_id != user.company_id or source.shop_type not in ('local', 'cross_border'):
        raise HTTPException(400, '请重新选择同公司、同类型的马来西亚店铺')
    if db.scalar(select(FinanceLink).where(FinanceLink.matrix_shop_id == source.id)):
        raise HTTPException(409, '店铺已关联，请刷新后重试')
    return source, key


def queue_matrix_link(db, user, shop_id, source, settings: LinkInput, key):
    db.add(FinanceLink(company_id=user.company_id, shop_id=shop_id, environment_id=settings.environment_id,
                       sync_settlements=settings.sync_settlements, sync_ads=settings.sync_ads,
                       matrix_shop_id=source.id, identity=key, created_by=user.id))
    db.add(FinanceSyncJob(company_id=user.company_id, shop_id=shop_id))
    record(db, user.company_id, user.id, shop_id, 'link', dict(summary=f'关联 {source.name} #{source.id}'))


@router.put('/shops/{shop_id}/matrix')
def link_matrix(shop_id: int, payload: LinkInput, user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    shop = shops_for(db, user, [shop_id])[0]
    source, key = matrix_source(db, user, payload)
    if shop.shop_type != source.shop_type:
        raise HTTPException(400, '请重新选择同公司、同类型的马来西亚店铺')
    if db.get(FinanceLink, shop_id):
        raise HTTPException(409, '店铺已关联，请刷新后重试')
    queue_matrix_link(db, user, shop_id, source, payload, key)
    commit(db)
    return {'queued': True}


@router.put('/shops/{shop_id}/matrix/settings')
def update_matrix_settings(shop_id: int, payload: SyncSettings, user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    shops_for(db, user, [shop_id])
    link = db.get(FinanceLink, shop_id)
    if not link or not sync.valid(db, link):
        raise HTTPException(409, '请检查矩阵店铺身份与类型后重新关联')
    queued = (payload.sync_settlements and not link.sync_settlements) or (payload.sync_ads and not link.sync_ads)
    link.sync_settlements = payload.sync_settlements
    link.sync_ads = payload.sync_ads
    # 保留待处理的订单匹配任务，新增同步项从历史数据开始补齐。
    if queued:
        db.add(FinanceSyncJob(company_id=user.company_id, shop_id=shop_id))
    record(db, user.company_id, user.id, shop_id, 'link', dict(
        summary=f"同步设置：结算单{'开启' if link.sync_settlements else '关闭'}，广告费用{'开启' if link.sync_ads else '关闭'}"))
    commit(db)
    return {'queued': queued}


@router.delete('/shops/{shop_id}/matrix')
def unlink_matrix(shop_id: int, user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    shops_for(db, user, [shop_id])
    link = db.get(FinanceLink, shop_id)
    if link:
        clear_jobs(db, user.company_id, shop_id)
        db.execute(delete(FinanceDispute).where(FinanceDispute.shop_id == shop_id))
        record(db, user.company_id, user.id, shop_id, 'link', dict(summary=f'解除关联 #{link.matrix_shop_id}'))
        db.delete(link)
        db.flush()
        recheck_link(db, user.company_id, shop_id)
        commit(db)
    return {'linked': False}


@router.post('/shops/{shop_id}/matrix/sync')
def resync(shop_id: int, user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    shops_for(db, user, [shop_id])
    link = db.get(FinanceLink, shop_id)
    if not link or not sync.valid(db, link):
        raise HTTPException(409, '请检查矩阵店铺身份与类型后重新关联')
    clear_jobs(db, user.company_id, shop_id)
    link.error = ''
    db.add(FinanceSyncJob(company_id=user.company_id, shop_id=shop_id))
    commit(db)
    return {'queued': True}


@router.post('/rematch')
def rematch(user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    numbers = list(db.scalars(select(FinanceMatch.order_number).where(
        FinanceMatch.company_id == user.company_id, FinanceMatch.state == 'pending')))
    result = route_orders(db, user.company_id, numbers)
    sources = result['sources']
    result['summary'] = (f"检查 {len(numbers)} 单，TK 矩阵匹配 {sources['matrix']} 单，"
                         f"账单匹配 {sources['bill']} 单，指定导入 {sources['specified']} 单，"
                         f"冲突 {result['conflict']} 单，仍待匹配 {result['pending']} 单")
    record(db, user.company_id, user.id, None, 'match', result)
    commit(db)
    return result


@router.get('/reconciliation')
def reconciliation(kind: Literal['pending', 'conflict', 'missing_erp', 'missing_bill'], q: str = '',
                   shop_id: int | None = None,
                   reason: Literal['', 'ready', 'invalid', 'unlinked', 'missing'] = '',
                   page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=1000),
                   download: bool = False,
                   user: User = Depends(admin), db: Session = Depends(get_db)):
    names = dict(db.execute(select(FinanceShop.id, FinanceShop.name).where(
        FinanceShop.company_id == user.company_id)).all())
    reasons = {}
    if kind == 'pending':
        status = pending_status(db, user.company_id, q)
        reasons = dict(db.execute(select(status.c.reason, func.count()).group_by(status.c.reason)).all())
        total = reasons.get(reason, 0) if reason else sum(reasons.values())
        query = select(status).order_by(status.c.order_number, status.c.id)
        if reason:
            query = query.where(status.c.reason == reason)
    else:
        if kind == 'conflict':
            query = select(FinanceMatch.id, FinanceMatch.order_number, FinanceMatch.shop_id,
                FinanceMatch.state).where(FinanceMatch.company_id == user.company_id,
                FinanceMatch.state == kind, FinanceMatch.order_number.contains(q, autoescape=True))
            disputes = select(FinanceDispute.id, FinanceDispute.order_number, FinanceDispute.shop_id,
                literal('bill')).where(FinanceDispute.company_id == user.company_id, FinanceDispute.decision.is_(None),
                FinanceDispute.order_number.contains(q, autoescape=True))
            if shop_id is not None:
                query = query.where(conflict_for_shop(db, user.company_id, shop_id))
                disputes = disputes.where(FinanceDispute.shop_id == shop_id)
            query = query.union_all(disputes)
        else:
            billed = exists().where(FinanceBill.order_id == FinanceOrder.id)
            query = select(FinanceOrder.id, FinanceOrder.order_number, FinanceOrder.shop_id, literal(kind)).where(
                FinanceOrder.company_id == user.company_id, FinanceOrder.order_number.contains(q, autoescape=True),
                (FinanceOrder.paid_at.is_(None) & billed) if kind == 'missing_erp' else
                (FinanceOrder.paid_at.is_not(None) & ~billed))
            if shop_id is not None:
                query = query.where(FinanceOrder.shop_id == shop_id)
        sub = query.subquery()
        total = db.scalar(select(func.count()).select_from(sub))
        query = select(sub).order_by(sub.c.order_number, sub.c.id)
    if not download:
        query = query.offset((page - 1) * page_size).limit(page_size)
    if kind == 'pending':
        rows = [dict(id=i, order_number=n, shop_id=None, shop_name='未分配', state=kind, reason=key)
                for i, n, key in db.execute(query)]
    else:
        rows = [dict(id=i, order_number=n, shop_id=s, shop_name=names.get(s, '未分配'), state=k)
                for i, n, s, k in db.execute(query)]
    labels = dict(pending='ERP 待匹配', conflict='跨店冲突', bill='账单冲突', missing_erp='待补 ERP', missing_bill='缺少结算')
    if download:
        return export_workbook('对账.xlsx', [('对账', ['订单编号', '店铺', '状态'], [
            (r['order_number'], r['shop_name'], labels[r['state']]) for r in rows])])
    for batch in chunks(rows):
        numbers = [r['order_number'] for r in batch]
        tracked = matches(db, user.company_id, numbers)
        if kind in ('pending', 'conflict'):
            matrix = matrix_evidence(db, user.company_id, numbers)
            _, details = evidence(db, user.company_id, numbers, tracked, matrix)
        for r in batch:
            n = r['order_number']
            row = tracked.get(n)
            if r['state'] == 'bill':
                r['options'] = db.get(FinanceDispute, r['id']).options
            elif r['state'] in ('pending', 'conflict'):
                if kind == 'pending':
                    r['matrix_names'] = sorted(matrix[n]['names'])
                r['payload'] = row.payload
                r['candidates'] = sorted(candidates(details[n]))
                r['evidence'] = {key: [names.get(i, str(i)) for i in ids] for key, ids in details[n].items()}
            elif kind == 'missing_bill':
                r['source'] = (row.match_source or ('manual' if row.manual else 'legacy')) if (
                    row and row.shop_id == r['shop_id']) else 'specified'
    return dict(items=rows, total=total, reasons=reasons)


@router.post('/matches/{key}/{shop_id}')
def assign_order(key: int, shop_id: int, user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    shops_for(db, user, [shop_id])
    row = db.get(FinanceMatch, key)
    if not row or row.company_id != user.company_id or row.state == 'matched':
        raise HTTPException(409, '待匹配记录已变化，请刷新')
    if row.state == 'conflict':
        _, details = evidence(db, user.company_id, [row.order_number], {row.order_number: row})
        if shop_id not in candidates(details[row.order_number]):
            raise HTTPException(409, '候选店铺已变化，请刷新')
    route_orders(db, user.company_id, [row.order_number], forced=shop_id)
    record(db, user.company_id, user.id, shop_id, 'match', dict(summary=f'指定订单 {row.order_number} 归属'))
    commit(db)
    return {'matched': True}


@router.post('/disputes/{key}/{choice}')
def decide_bill(key: int, choice: str, options: dict, user: User = Depends(admin), db: Session = Depends(get_db)):
    lock_company(db, user)
    row = db.get(FinanceDispute, key)
    if not row or row.company_id != user.company_id or row.decision or options != row.options:
        raise HTTPException(409, '冲突记录已变化，请刷新')
    link = db.get(FinanceLink, row.shop_id)
    order = db.scalar(select(FinanceOrder).where(FinanceOrder.company_id == user.company_id,
        FinanceOrder.shop_id == row.shop_id, FinanceOrder.order_number == row.order_number))
    bills = list(db.scalars(select(FinanceBill).where(FinanceBill.order_id == order.id)))
    if db.scalar(select(FinanceSyncJob.id).where(FinanceSyncJob.shop_id == row.shop_id)):
        raise HTTPException(409, '该店铺正在同步，请稍后刷新再确认')
    if not link or not sync.valid(db, link) or sync.snapshot(bills) != options['current']:
        raise HTTPException(409, '账单已变化，请重新同步')
    if choice != 'keep':
        lines = options['choices'].get(choice)
        if not lines or (link.identity['type'] == 'local' and len(lines) > 1):
            raise HTTPException(400, '无有效来源或本土订单存在多币种，请先核对原始结算')
        sync.apply_lines(db, order, bills, lines, link)
        db.flush()
        db.expire_all()
        row.options = {**options, 'current': sync.snapshot(list(db.scalars(
            select(FinanceBill).where(FinanceBill.order_id == order.id))))}
        route_orders(db, user.company_id, [row.order_number])
    row.decision = choice
    record(db, user.company_id, user.id, row.shop_id, 'match', dict(summary=f'订单 {row.order_number} 账单选择 {choice}'))
    commit(db)
    return {'resolved': True}
