"""财务导入、隔离、核算与时间范围的业务回归。"""
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import MetaData, Table, create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.finance import router
from app.finance_import import parse_workbook
from app.models import (Company, FinanceAdCost, FinanceBill, FinanceErpItem, FinanceImport, FinanceOrder,
    FinanceShop, FinanceShopSkuCost, FinanceCompanyRate, FinanceExchangeRate, FinanceSkuCost, FinanceSkuMapping, FinanceTemplateCost, ProductTemplate, Role, User)
from app.schema_version import alembic_config
from app.security import create_access_token

BILL_HEADERS = ['交易类型', '订单ID/调整单ID', '货币', '结算总金额', '总收入', '结算单 ID', 'SKU ID']
ERP_HEADERS = ['订单编号', '平台SKU', '商品数量', '下单时间']
AD_HEADERS = ['日期', '成本', '币种']
PAID = '2026-10-20 12:00:00'


def workbook(headers, rows, second_sheet=False):
    w = Workbook()
    w.active.title = '数据'
    w.active.append(headers)
    for row in rows:
        w.active.append(row)
    if second_sheet:
        s = w.create_sheet('另一张订单表')
        s.append(headers)
        for row in rows:
            s.append(row)
    b = BytesIO()
    w.save(b)
    w.close()
    return b.getvalue()


def bill(order='o1', settlement='s1', sku='sku1', amount='20', revenue='30', currency='MYR', kind='订单'):
    return [kind, order, currency, amount, revenue, settlement, sku]


def erp(order='o1', sku='Y1AA001-S', quantity=1, paid=PAID):
    return [order, sku, quantity, paid]


class FinanceTests(TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        with self.sessions() as db:
            db.add_all([Company(id=1, name='测试甲'), Company(id=2, name='测试乙')])
            for uid, cid, role in [(1, 1, Role.COMPANY_ADMIN), (2, 1, Role.MEMBER), (3, 1, Role.TEAM_LEADER),
                                   (4, 2, Role.COMPANY_ADMIN), (5, None, Role.SUPER_ADMIN)]:
                db.add(User(id=uid, company_id=cid, role=role, name=f'用户{uid}', email=f'u{uid}@example.com', password_hash='unused'))
            db.add_all([ProductTemplate(id=1, company_id=1, name='Y1'),
                ProductTemplate(id=2, company_id=1, name='Y'), ProductTemplate(id=3, company_id=2, name='Z9')])
            db.commit()
            self.tokens = {uid: create_access_token(db.get(User, uid)) for uid in range(1, 6)}
        self.app = FastAPI()
        self.app.include_router(router)
        def database():
            with self.sessions() as db:
                yield db
        self.app.dependency_overrides[get_db] = database
        self.client = TestClient(self.app)
        self.shop = self.request('POST', '/finance/shops', json={'name': '测试店铺'}).json()['id']

    def tearDown(self):
        self.client.close()
        self.engine.dispose()

    def request(self, method, url, uid=1, **kwargs):
        return self.client.request(method, url, headers={'Authorization': f'Bearer {self.tokens[uid]}'}, **kwargs)

    def upload(self, kind, rows, shop=None, uid=1, headers=None, data=None, **kwargs):
        response = self.request('POST', f'/finance/shops/{shop or self.shop}/imports/{kind}', uid=uid,
            files={'file': ('test.xlsx', data or workbook(headers or (AD_HEADERS if kind == 'advertising' else BILL_HEADERS if kind == 'platform' else ERP_HEADERS), rows),
                            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')}, **kwargs)
        return response

    def query(self, shops=None, **kwargs):
        params = {'shop_ids': shops or [self.shop], 'paid_from': '2026-10-01T00:00:00+08:00',
                  'paid_to': '2026-10-25T23:59:59+08:00', **kwargs}
        return self.request('GET', '/finance/results', params=params)

    def ok(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def settings(self, cost='5', rate='1.63'):
        self.ok(self.request('PUT', '/finance/sku-costs', json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in ['Y1AA001']], 'unit_cost':cost}))
        self.ok(self.request('PUT', '/finance/exchange-rates', json={'items': [{'currency': 'MYR', 'rate': rate}]}))

    def deletion_preview(self, shop=None, uid=1):
        return self.request('GET', f'/finance/shops/{shop or self.shop}/deletion-preview', uid=uid)

    def delete_finance_shop(self, preview=None, shop=None, uid=1, name='测试店铺'):
        preview = preview or self.ok(self.deletion_preview(shop, uid))
        return self.request('DELETE', f'/finance/shops/{shop or self.shop}', uid=uid,
            json={'confirm_name': name, 'preview_token': preview['preview_token']})

    def ad_query(self, shops=None, uid=1, **kwargs):
        return self.request('GET', '/finance/ad-costs', uid=uid, params={
            'shop_ids': shops or [self.shop], 'paid_from': '2026-10-01T00:00:00+08:00',
            'paid_to': '2026-10-25T23:59:59.999999+08:00', **kwargs})

    def ad_rate(self, rate='7', currency='USD'):
        self.ok(self.request('PUT', '/finance/exchange-rates', json={'items': [
            {'currency': currency, 'rate': rate}]}))

    def test_ad_daily_aggregation_summary_rows_zero_and_partial_reimport(self):
        rows = [['2026-10-20 00:00:00', '1.001', 'usd'], [date(2026, 10, 20), '2.002', 'USD'],
            [datetime(2026, 10, 21), '0', 'USD'], ['-', '3.003', 'USD'], ['合计', '3.003', 'USD'],
            ['总计', '=SUM(B2:B4)', 'USD'], [None, None, None]]
        counts = self.ok(self.upload('advertising', rows))
        self.assertEqual((counts['created'], counts['ignored'], counts['source_rows']), (2, 3, 6))
        self.assertEqual(self.ok(self.upload('advertising', rows))['unchanged'], 2)
        self.assertEqual(self.ok(self.upload('advertising', [['2026-10-20', '4', 'USD']]))['updated'], 1)
        data = self.ok(self.ad_query())
        self.assertEqual(data['total'], 2)
        self.assertEqual([(r['cost_date'], Decimal(r['amount'])) for r in data['items']],
            [('2026-10-21', Decimal(0)), ('2026-10-20', Decimal(4))])
        with self.sessions() as db:
            self.assertEqual(len(db.scalars(select(FinanceOrder)).all()), 0)
        history = self.ok(self.request('GET', '/finance/imports'))
        self.assertEqual(history[0]['kind'], 'advertising')
        self.assertEqual(history[0]['counts']['updated'], 1)

    def test_ad_subtracts_only_shop_profit_and_recalculates_after_rate_change(self):
        self.ok(self.upload('platform', [bill()]))
        self.ok(self.upload('erp', [erp()]))
        self.settings()
        before = self.ok(self.query())
        self.assertEqual(before['total']['ad_cost'], '0.00')
        self.assertEqual(before['total']['profit_after_ads'], before['total']['profit'])
        self.ok(self.upload('advertising', [['2026-10-20', '2.50', 'USD']]))
        missing = self.ok(self.query())
        self.assertEqual(missing['total']['ad_missing_currencies'], ['USD'])
        self.assertIsNone(missing['total']['ad_cost'])
        self.assertIsNone(missing['total']['profit_after_ads'])
        self.assertEqual(missing['orders'], before['orders'])
        self.assertEqual(missing['skus'], before['skus'])
        self.assertEqual(self.ok(self.ad_query())['items'][0]['status'], '缺汇率')
        rates = self.ok(self.request('GET', '/finance/settings'))['rates']
        self.assertEqual({r['currency'] for r in rates}, {'MYR', 'USD'})
        self.ad_rate()
        result = self.ok(self.query())
        self.assertEqual(result['total']['profit'], '27.60')
        self.assertEqual(result['total']['ad_cost'], '17.50')
        self.assertEqual(result['total']['profit_after_ads'], '10.10')
        self.assertEqual(self.ok(self.ad_query())['items'][0]['cny_amount'], '17.50')
        self.assertEqual(self.ok(self.query(order_status='pending'))['total'], result['total'])
        self.ad_rate('8')
        self.assertEqual(self.ok(self.query())['total']['profit_after_ads'], '7.60')

    def test_ad_without_orders_including_zero_and_missing_order_profit(self):
        self.ok(self.upload('advertising', [['2026-10-20', '0', 'USD']]))
        zero = self.ok(self.query())['total']
        self.assertEqual((zero['ad_record_count'], zero['ad_cost'], zero['profit_after_ads']), (1, '0.00', '0.00'))
        self.assertEqual(zero['ad_missing_currencies'], [])
        self.ok(self.upload('advertising', [['2026-10-20', '3.25', 'rmb']]))
        result = self.ok(self.query())['total']
        self.assertEqual((result['order_count'], result['ad_cost'], result['profit_after_ads']), (0, '3.25', '-3.25'))
        self.ok(self.upload('platform', [bill(currency='CNY')]))
        self.ok(self.upload('erp', [erp()]))
        unknown = self.ok(self.query())['total']
        self.assertEqual(unknown['ad_cost'], '3.25')
        self.assertIsNone(unknown['profit_after_ads'])

    def test_ad_currency_rounding_shop_totals_and_missing_total_are_consistent(self):
        other = self.ok(self.request('POST', '/finance/shops', json={'name': '本土店', 'shop_type': 'local'}))['id']
        self.ok(self.upload('advertising', [['2026-10-20', '.004', 'USD'], ['2026-10-21', '.004', 'USD'],
            ['2026-10-20', '.004', 'CNY']]))
        self.ok(self.upload('advertising', [['2026-10-20', '.005', 'CNY']], shop=other))
        mixed = self.ok(self.query(shops=[self.shop, other]))
        self.assertIsNone(mixed['total']['profit_after_ads'])
        self.assertEqual(mixed['summaries'][1]['ad_cost'], '0.01')
        self.ad_rate('1')
        known = self.ok(self.query(shops=[self.shop, other]))
        self.assertEqual([r['ad_cost'] for r in known['summaries']], ['0.01', '0.01'])
        self.assertEqual(known['total']['ad_cost'], '0.02')
        self.assertEqual(known['total']['profit_after_ads'], '-0.02')
        self.assertEqual(known['total']['ad_record_count'], 4)

    def test_ad_date_types_beijing_boundaries_pagination_and_scope(self):
        from openpyxl.utils.datetime import to_excel
        self.ok(self.upload('advertising', [['2026-10-19', '1', 'CNY'],
            ['2026-10-19T16:00:00+00:00', '2', 'CNY'], [to_excel(datetime(2026, 10, 20)), '3', 'CNY'],
            ['2026-10-21', '4', 'CNY']]))
        bounds = {'paid_from': '2026-10-19T16:00:00Z', 'paid_to': '2026-10-20T15:59:59.999999Z'}
        scoped = self.ok(self.ad_query(**bounds))
        self.assertEqual(scoped['total'], 1)
        self.assertEqual(Decimal(scoped['items'][0]['amount']), Decimal(5))
        self.assertEqual(self.ok(self.query(**bounds))['total']['ad_cost'], '5.00')
        page = self.ok(self.ad_query(page=2, page_size=1))
        self.assertEqual(page['total'], 3)
        self.assertEqual(page['items'][0]['cost_date'], '2026-10-20')
        empty = self.ok(self.ad_query(page=99))
        self.assertEqual(empty['items'], [])
        self.assertEqual(self.ad_query(page_size=1001).status_code, 422)

    def test_ad_invalid_rows_rollback_whole_file_and_reject_formulas(self):
        self.ok(self.upload('advertising', [['2026-10-20', '1', 'CNY']]))
        history = self.ok(self.request('GET', '/finance/imports'))
        for bad in [['bad-date', '2', 'USD'], ['2026-10-20', '-1', 'USD'],
                ['2026-10-20', '=1+1', 'USD'], ['=TODAY()', '2', 'USD'], ['2026-10-20', '2', '=B2'],
                ['2026-10-20', None, 'USD'], ['2026-10-20', True, 'USD'],
                ['2026-10-20', 'NaN', 'USD'], ['2026-10-20', '1.0000001', 'USD'],
                ['2026-10-20', '1', 'US'], [None, '1', 'USD']]:
            with self.subTest(bad=bad):
                response = self.upload('advertising', [['2026-10-20', '9', 'CNY'], bad])
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIn('第 3 行', response.json()['detail'])
                self.assertEqual(self.ok(self.query())['total']['ad_cost'], '1.00')
        self.assertEqual(self.ok(self.request('GET', '/finance/imports')), history)
        for rows in ([], [['-', '1', 'USD']], [['2026-10-20', '999999999999999999.999999', 'USD'],
                ['2026-10-20', '.000001', 'USD']]):
            self.assertEqual(self.upload('advertising', rows).status_code, 400)

    def test_ad_sheet_selection_required_headers_and_reordered_columns(self):
        data = workbook(AD_HEADERS, [['2026-10-20', '1', 'CNY']], second_sheet=True)
        choice = self.upload('advertising', [], data=data)
        self.assertEqual(choice.status_code, 409)
        self.assertEqual(len(choice.json()['detail']['sheets']), 2)
        selected = self.request('POST', f'/finance/shops/{self.shop}/imports/advertising',
            files={'file': ('ads.xlsx', data)}, data={'sheet_name': '数据'})
        self.assertEqual(self.ok(selected)['created'], 1)
        self.assertEqual(self.upload('advertising', [['2026-10-20', '1']], headers=['日期', '成本']).status_code, 400)
        self.assertEqual(self.upload('advertising', [['2026-10-20', '1', 'CNY', 'CNY']],
            headers=[*AD_HEADERS, '币种']).status_code, 400)
        self.ok(self.upload('advertising', [['=unrelated()', 'cny', '2', '2026-10-20']],
            headers=['备注', ' 币 种 ', '成 本', '日 期']))
        self.assertEqual(self.ok(self.query())['total']['ad_cost'], '2.00')

    def test_ad_permissions_and_company_isolation(self):
        self.ok(self.upload('advertising', [['2026-10-20', '1', 'CNY']]))
        for uid in (2, 3, 5):
            self.assertEqual(self.upload('advertising', [['2026-10-20', '5', 'CNY']], uid=uid).status_code, 403)
            self.assertEqual(self.ad_query(uid=uid).status_code, 403)
        self.assertEqual(self.upload('advertising', [['2026-10-20', '5', 'CNY']], uid=4).status_code, 404)
        self.assertEqual(self.ad_query(uid=4).status_code, 404)
        other = self.ok(self.request('POST', '/finance/shops', uid=4, json={'name': '其他公司'}))['id']
        self.ok(self.upload('advertising', [['2026-10-20', '100', 'USD']], uid=4, shop=other))
        self.assertEqual(self.ok(self.query())['total']['ad_cost'], '1.00')
        self.assertEqual([r['currency'] for r in self.ok(self.request('GET', '/finance/settings'))['rates']], ['CNY'])

    def test_ad_deletion_preview_detects_amount_changes_removes_rows_and_keeps_history(self):
        self.ok(self.upload('advertising', [['2026-10-20', '1', 'CNY']]))
        other = self.ok(self.request('POST', '/finance/shops', json={'name': '保留广告店'}))['id']
        self.ok(self.upload('advertising', [['2026-10-20', '2', 'CNY']], shop=other))
        preview = self.ok(self.deletion_preview())
        self.assertEqual(preview['counts']['ad_costs'], 1)
        with self.sessions() as db:
            row = db.scalar(select(FinanceAdCost).where(FinanceAdCost.shop_id == self.shop))
            row.amount = Decimal(3)
            db.commit()
        self.assertEqual(self.delete_finance_shop(preview).status_code, 409)
        self.ok(self.delete_finance_shop())
        with self.sessions() as db:
            self.assertEqual([r.shop_id for r in db.scalars(select(FinanceAdCost))], [other])
        history = self.ok(self.request('GET', '/finance/imports'))
        self.assertTrue(all(r['shop_deleted'] for r in history if r['shop_id'] == self.shop))
        self.assertEqual(self.ok(self.query(shops=[other]))['total']['ad_cost'], '2.00')

    def test_delete_shop_removes_all_data_retains_history_and_isolates_other_shops(self):
        self.ok(self.upload('platform', [bill()]))
        self.ok(self.upload('erp', [erp()]))
        self.settings()
        other = self.ok(self.request('POST', '/finance/shops', json={'name':'保留店铺'}))['id']
        self.ok(self.upload('platform', [bill()], shop=other))
        self.ok(self.upload('erp', [erp()], shop=other))
        with self.sessions() as db:
            db.add(FinanceSkuCost(company_id=1, base_sku='legacy', unit_cost=Decimal('9')))
            db.commit()
        preview = self.ok(self.deletion_preview())
        self.assertEqual(preview['counts'], {'orders':1,'bills':1,'erp_items':1,'sku_costs':1,'exchange_rates':0,'ad_costs':0})
        self.assertEqual(self.ok(self.delete_finance_shop(preview))['counts'], preview['counts'])
        with self.sessions() as db:
            self.assertIsNone(db.get(FinanceShop, self.shop))
            self.assertEqual(len(db.scalars(select(FinanceOrder)).all()), 1)
            self.assertEqual(len(db.scalars(select(FinanceBill)).all()), 1)
            self.assertEqual(len(db.scalars(select(FinanceErpItem)).all()), 1)
            self.assertEqual(len(db.scalars(select(FinanceShopSkuCost)).all()), 0)
            self.assertEqual(len(db.scalars(select(FinanceExchangeRate)).all()), 0)
            self.assertEqual(len(db.scalars(select(FinanceSkuCost)).all()), 1)
        history = self.ok(self.request('GET', '/finance/imports'))
        deleted = [row for row in history if row['shop_id'] == self.shop]
        self.assertEqual(len(deleted), 3)
        self.assertEqual(deleted[0]['kind'], 'deletion')
        self.assertTrue(all(row['shop_deleted'] and row['shop_name']=='测试店铺' for row in deleted))
        self.assertEqual(deleted[0]['created_by'], 1)
        self.assertEqual(self.delete_finance_shop(preview).status_code, 404)
        self.assertEqual(self.ok(self.query(shops=[other]))['total']['order_count'], 1)

    def test_delete_empty_local_and_one_sided_shops_and_recreate(self):
        for kind in ('empty', 'platform', 'erp', 'local'):
            with self.subTest(kind=kind):
                shop = self.ok(self.request('POST','/finance/shops',json={
                    'name':kind, 'shop_type':'local' if kind=='local' else 'cross_border'}))['id']
                if kind in ('platform','local'):
                    self.ok(self.upload('platform',[bill()],shop=shop))
                if kind in ('erp','local'):
                    self.ok(self.upload('erp',[erp()],shop=shop))
                self.ok(self.delete_finance_shop(shop=shop,name=kind))
                replacement=self.ok(self.request('POST','/finance/shops',json={'name':kind}))['id']
                self.assertEqual(self.ok(self.deletion_preview(replacement))['counts'],
                    {'orders':0,'bills':0,'erp_items':0,'sku_costs':0,'exchange_rates':0,'ad_costs':0})
                self.ok(self.request('PATCH',f'/finance/shops/{replacement}',json={'name':kind+'新','shop_type':'local'}))
                old = [row for row in self.ok(self.request('GET','/finance/imports')) if row['kind']=='deletion']
                self.assertIn(kind, [row['shop_name'] for row in old])
        self.ok(self.delete_finance_shop())
        # 无需现存店铺也可读取历史。
        self.assertTrue(self.ok(self.request('GET','/finance/imports')))

    def test_recreated_shop_keeps_company_rate_but_not_sku_costs(self):
        self.ok(self.upload('platform',[bill()]))
        self.ok(self.upload('erp',[erp()]))
        self.settings()
        self.ok(self.delete_finance_shop())
        self.assertEqual(self.ok(self.request('GET','/finance/shops')),[])
        self.assertEqual(len(self.ok(self.request('GET','/finance/imports'))),3)
        recreated=self.ok(self.request('POST','/finance/shops',json={'name':'测试店铺'}))['id']
        self.assertTrue(all(value==0 for value in self.ok(self.deletion_preview(recreated))['counts'].values()))
        self.ok(self.request('PATCH',f'/finance/shops/{recreated}',json={'name':'新店名称','shop_type':'local'}))
        self.assertTrue(all(row['shop_name']=='测试店铺' and row['shop_deleted']
            for row in self.ok(self.request('GET','/finance/imports'))))
        self.ok(self.upload('platform',[bill()],shop=recreated))
        self.ok(self.upload('erp',[erp()],shop=recreated))
        result=self.ok(self.query(shops=[recreated]))
        self.assertEqual(result['skus']['items'][0]['unit_cost'],None)
        self.assertEqual(Decimal(self.ok(self.request('GET','/finance/settings'))['rates'][0]['rate']), Decimal('1.63'))

    def test_deletion_permission_name_and_token_validation(self):
        preview=self.ok(self.deletion_preview())
        for uid in (2,3,5):
            self.assertEqual(self.deletion_preview(uid=uid).status_code,403)
            self.assertEqual(self.delete_finance_shop(preview,uid=uid).status_code,403)
        self.assertEqual(self.deletion_preview(uid=4).status_code,404)
        self.assertEqual(self.delete_finance_shop(preview,uid=4).status_code,404)
        self.assertEqual(self.delete_finance_shop(preview,name='错误名称').status_code,400)
        self.assertEqual(self.delete_finance_shop({'preview_token':'invalid'}).status_code,409)
        self.assertIsNotNone(self.ok(self.deletion_preview()))
        other=self.ok(self.request('POST','/finance/shops',json={'name':'测试店铺2'}))['id']
        self.assertEqual(self.delete_finance_shop(preview,shop=other,name='测试店铺2').status_code,409)
        from jose import jwt
        from app.config import get_settings
        token=jwt.decode(preview['preview_token'],get_settings().secret_key,algorithms=['HS256'])
        token['exp']=0
        expired={'preview_token':jwt.encode(token,get_settings().secret_key,algorithm='HS256')}
        self.assertEqual(self.delete_finance_shop(expired).status_code,409)

    def test_deletion_preview_invalidated_by_updates_with_same_row_counts(self):
        self.ok(self.upload('platform',[bill()]))
        self.ok(self.upload('erp',[erp()]))
        self.settings()
        mutations=[
            lambda:self.upload('platform',[bill(amount='21')]),
            lambda:self.upload('erp',[erp(quantity=2)]),
            lambda:self.request('PUT','/finance/sku-costs',json={'items':[{'shop_id':self.shop,'base_sku':'Y1AA001'}],'unit_cost':'6'}),
            lambda:self.upload('erp',[erp(quantity=2)]),
        ]
        for mutate in mutations:
            preview=self.ok(self.deletion_preview())
            self.ok(mutate())
            self.assertEqual(self.delete_finance_shop(preview).status_code,409)
        preview=self.ok(self.deletion_preview())
        self.ok(self.request('PATCH',f'/finance/shops/{self.shop}',json={'name':'新名称','shop_type':'cross_border'}))
        self.assertEqual(self.delete_finance_shop(preview,name='新名称').status_code,409)

    def test_deletion_rolls_back_all_changes_if_commit_fails(self):
        self.ok(self.upload('platform',[bill()]))
        self.ok(self.upload('erp',[erp()]))
        self.settings()
        preview=self.ok(self.deletion_preview())
        with patch('app.finance.commit',side_effect=RuntimeError('模拟提交失败')):
            with self.assertRaises(RuntimeError):
                self.delete_finance_shop(preview)
        self.assertEqual(self.ok(self.deletion_preview())['counts'],preview['counts'])
        history=self.ok(self.request('GET','/finance/imports'))
        self.assertEqual(len(history),2)
        self.assertTrue(all(not row['shop_deleted'] for row in history))
        self.ok(self.delete_finance_shop(preview))

    def test_writes_recheck_shop_after_company_lock(self):
        from app.finance import lock_company
        for action in ('import','edit','costs'):
            with self.subTest(action=action):
                shop=self.ok(self.request('POST','/finance/shops',json={'name':action}))['id']
                def remove_then_lock(db,user):
                    with self.sessions() as other:
                        other.delete(other.get(FinanceShop,shop))
                        other.commit()
                    lock_company(db,user)
                with patch('app.finance.lock_company',side_effect=remove_then_lock):
                    if action=='import': response=self.upload('platform',[bill()],shop=shop)
                    elif action=='edit': response=self.request('PATCH',f'/finance/shops/{shop}',json={'name':'changed','shop_type':'local'})
                    else: response=self.request('PUT','/finance/sku-costs',json={'items':[{'shop_id':shop,'base_sku':'Y1AA001'}],'unit_cost':'2'})
                self.assertEqual(response.status_code,404,response.text)
                with self.sessions() as db:
                    self.assertIsNone(db.scalar(select(FinanceOrder.id).where(FinanceOrder.shop_id==shop)))
                    self.assertIsNone(db.scalar(select(FinanceExchangeRate.id).where(FinanceExchangeRate.shop_id==shop)))
                    self.assertIsNone(db.scalar(select(FinanceShopSkuCost.id).where(FinanceShopSkuCost.shop_id==shop)))

    def test_only_company_admin_and_all_shop_ids_validated(self):
        for uid in (2, 3, 5):
            self.assertEqual(self.request('GET', '/finance/shops', uid=uid).status_code, 403)
            self.assertEqual(self.upload('platform', [bill()], uid=uid).status_code, 403)
        other = self.ok(self.request('POST', '/finance/shops', uid=4, json={'name': '其他店铺'}))['id']
        self.assertEqual(self.query(shops=[self.shop, other]).status_code, 404)
        self.assertEqual(self.upload('erp', [erp()], shop=other).status_code, 404)
        self.assertEqual(self.request('GET', '/finance/pending-payment-time', params={'shop_ids': [self.shop, other]}).status_code, 404)
        self.assertEqual(self.request('POST', '/finance/shops', json={'name': ' 测试店铺 '}).status_code, 409)
        self.assertEqual(self.request('GET', '/finance/results').status_code, 422)
        self.assertEqual(self.request('GET', '/finance/pending-payment-time').status_code, 422)

    def test_bill_dedup_multiple_settlements_and_erp_replacement(self):
        self.ok(self.upload('platform', [bill(), bill(sku='sku2', amount='4', revenue='8'), bill(kind='调整')] ))
        repeat = self.ok(self.upload('platform', [bill(), bill(sku='sku2', amount='4', revenue='8')]))
        self.assertEqual(repeat['unchanged'], 2)
        self.ok(self.upload('platform', [bill(settlement='s2', amount='-2', revenue='0')]))
        self.ok(self.upload('erp', [erp(quantity=2), erp(None, quantity=1, paid=None), erp(None, sku='Y1AA001-M', paid=None)]))
        self.assertEqual(self.ok(self.upload('erp', [erp(quantity=2), erp(None, quantity=1, paid=None), erp(None, sku='Y1AA001-M', paid=None)]))['unchanged'], 1)
        self.settings()
        result = self.ok(self.query())
        self.assertEqual(result['total']['order_count'], 1)
        self.assertEqual((result['total']['sales'], result['total']['cost'], result['total']['profit']), ('61.94', '20.00', '15.86'))
        self.assertEqual(result['skus']['items'][0]['quantity'], 4)
        self.assertEqual(len(result['orders']['items'][0]['bills']), 3)
        self.assertEqual(len(result['orders']['items'][0]['bills'][0]['source_details']), 1)
        self.ok(self.upload('erp', [erp(quantity=1)]))
        self.assertEqual(self.ok(self.query())['total']['cost'], '5.00')
        with self.sessions() as db:
            self.assertEqual(len(db.scalars(select(FinanceErpItem)).all()), 1)
        self.ok(self.upload('platform', [bill(amount='10')]))
        self.assertEqual(self.ok(self.query())['orders']['items'][0]['settlement'], '19.56')

    def test_shop_rename_keeps_financial_data_and_validates_company_and_type(self):
        self.ok(self.upload('erp',[erp()]))
        self.ok(self.upload('platform',[bill()]))
        self.settings()
        baseline=self.ok(self.query())
        def update(name, shop_type='cross_border', shop=None, uid=1):
            return self.request('PATCH',f'/finance/shops/{shop or self.shop}',uid=uid,
                json={'name':name,'shop_type':shop_type})
        renamed=self.ok(update('  改名后的店铺  '))
        self.assertEqual((renamed['id'],renamed['name'],renamed['has_platform_data']),
                         (self.shop,'改名后的店铺',True))
        result=self.ok(self.query())
        self.assertEqual(result['total'],baseline['total'])
        for row in (result['summaries'][0],result['orders']['items'][0],result['skus']['items'][0]):
            self.assertEqual(row['shop_name'],'改名后的店铺')
        self.assertEqual(self.ok(update('改名后的店铺'))['name'],'改名后的店铺')
        self.assertEqual(update('不能一起保存','local').status_code,409)
        other=self.ok(self.request('POST','/finance/shops',json={'name':'另一店'}))['id']
        self.assertEqual(update('另一店').status_code,409)
        self.assertEqual(update('  ').status_code,400)
        self.assertEqual(update('x'*121).status_code,422)
        self.assertEqual(update('空店改名','local',shop=other).status_code,200)
        self.assertEqual(update('外公司',uid=4).status_code,404)
        for uid in (2,3,5):
            self.assertEqual(update('越权',uid=uid).status_code,403)
        shops=self.ok(self.request('GET','/finance/shops'))
        self.assertEqual(next(s for s in shops if s['id']==self.shop)['name'],'改名后的店铺')
        # 失败的编辑不能变更已有订单、成本或店铺类型。
        self.assertEqual(self.ok(self.query())['total'],baseline['total'])

    def test_local_bills_require_only_five_columns_and_replace_by_order(self):
        self.ok(self.request('PATCH',f'/finance/shops/{self.shop}/type',json={'shop_type':'local'}))
        headers = BILL_HEADERS[:5]
        records = [bill(amount='0.10', revenue='0.20')[:5], bill(amount='0.20', revenue='0.30')[:5],
            bill(order='o2',amount='5',revenue='6')[:5]]
        self.assertEqual(self.ok(self.upload('platform',records,headers=headers))['created'],2)
        self.assertEqual(self.ok(self.upload('platform',records,headers=headers))['unchanged'],2)
        with self.sessions() as db:
            groups = db.scalars(select(FinanceBill).order_by(FinanceBill.id)).all()
            self.assertEqual(len(groups),2)
            self.assertEqual((groups[0].settlement,groups[0].revenue),(Decimal('0.30'),Decimal('0.50')))
            self.assertEqual((groups[0].settlement_id,groups[0].sku_id),('',''))
            self.assertEqual(len(groups[0].source_details),2)
        updated = self.ok(self.upload('platform',[bill(amount='10',revenue='11')[:5]],headers=headers))
        self.assertEqual(updated['updated'],1)
        with self.sessions() as db:
            self.assertEqual([b.settlement for b in db.scalars(select(FinanceBill).order_by(FinanceBill.id))],
                [Decimal('10'),Decimal('5')])
        # 本土店忽略结算单和 SKU ID，即使多余列存在也不能形成另一条账单。
        self.assertEqual(self.ok(self.upload('platform',[bill(sku=None,settlement=None,amount='10',revenue='11')]))['unchanged'],1)
        conflict=self.upload('platform',[bill()[:5],bill(currency='CNY')[:5]],headers=headers)
        self.assertEqual(conflict.status_code,400)
        self.assertEqual(self.request('PATCH',f'/finance/shops/{self.shop}/type',json={'shop_type':'cross_border'}).status_code,409)

    def test_shop_types_and_cross_border_sku_validation_and_aggregation(self):
        shops=self.ok(self.request('GET','/finance/shops'))
        self.assertEqual(shops[0]['shop_type'],'cross_border')
        self.assertFalse(shops[0]['has_platform_data'])
        for headers,record in ((BILL_HEADERS[:-1],bill()[:-1]),(BILL_HEADERS[:-2],bill()[:-2])):
            self.assertEqual(self.upload('platform',[record],headers=headers).status_code,400)
        self.assertEqual(self.upload('platform',[bill(sku=None)]).status_code,400)
        self.assertEqual(self.upload('platform',[bill(),bill(currency='CNY')]).status_code,400)
        first=self.ok(self.upload('platform',[bill(),bill(),bill(sku='second',amount='4')]))
        self.assertEqual(first['created'],2)
        with self.sessions() as db:
            group=db.scalar(select(FinanceBill).where(FinanceBill.sku_id=='sku1'))
            self.assertEqual((group.settlement,group.revenue),(Decimal('40'),Decimal('60')))
            self.assertEqual(len(group.source_details),2)
        self.assertEqual(self.ok(self.upload('platform',[bill(sku='second',amount='9')]))['updated'],1)
        with self.sessions() as db:
            self.assertEqual([b.settlement for b in db.scalars(select(FinanceBill).order_by(FinanceBill.id))],[Decimal('40'),Decimal('9')])
        self.assertTrue(self.ok(self.request('GET','/finance/shops'))[0]['has_platform_data'])
        self.assertEqual(self.request('PATCH',f'/finance/shops/{self.shop}/type',json={'shop_type':'local'}).status_code,409)
        other=self.ok(self.request('POST','/finance/shops',uid=4,json={'name':'其他公司','shop_type':'local'}))['id']
        self.assertEqual(self.request('PATCH',f'/finance/shops/{other}/type',json={'shop_type':'cross_border'}).status_code,404)
        self.assertEqual(self.request('PATCH',f'/finance/shops/{self.shop}/type',uid=2,json={'shop_type':'local'}).status_code,403)
        self.assertEqual(self.request('POST','/finance/shops',json={'name':'无效','shop_type':'invalid'}).status_code,422)

    def test_cross_border_fee_rows_aggregate_and_reimport_without_changing_erp_cost(self):
        records=[bill(amount='-2.90',revenue='0'),bill(amount='-6.44',revenue='0')]
        self.ok(self.upload('erp',[erp()]))
        self.settings(rate='1')
        first=self.ok(self.upload('platform',records))
        self.assertEqual((first['source_rows'],first['created'],first['unit']),(2,1,'账单明细'))
        for rows in (records,list(reversed(records))):
            with self.subTest(rows=rows):
                repeated=self.ok(self.upload('platform',rows))
                self.assertEqual((repeated['created'],repeated['updated'],repeated['unchanged']),(0,0,1))
                result=self.ok(self.query())
                self.assertEqual((result['total']['settlement'],result['total']['sales'],
                    result['total']['cost'],result['total']['profit']),('-9.34','0.00','5.00','-14.34'))
                self.assertEqual(result['skus']['items'][0]['quantity'],1)
                groups=result['orders']['items'][0]['bills']
                self.assertEqual(len(groups),1)
                self.assertEqual([source['settlement'] for source in groups[0]['source_details']],
                    [record[3] for record in rows])

    def test_cross_border_reimport_replaces_only_supplied_groups_and_sources(self):
        def snapshot(db):
            return {b.id:(b.order_id,b.settlement_id,b.sku_id,b.currency,b.settlement,b.revenue,b.source_details)
                for b in db.scalars(select(FinanceBill))}
        records=[bill(),bill(),bill(sku='second',amount='4'),
            bill(settlement='s2',amount='7'),bill(order='o2',amount='8')]
        self.assertEqual(self.ok(self.upload('platform',records))['created'],4)
        with self.sessions() as db:
            before=snapshot(db)
        changed=[bill(amount='10',revenue='15'),bill(amount='5',revenue='10')]
        self.assertEqual(self.ok(self.upload('platform',changed))['updated'],1)
        with self.sessions() as db:
            after=snapshot(db)
            self.assertEqual(before.keys(),after.keys())
            changed_ids=[key for key in before if before[key]!=after[key]]
            self.assertEqual(len(changed_ids),1)
            group=db.get(FinanceBill,changed_ids[0])
            self.assertEqual((group.settlement_id,group.sku_id,group.settlement,group.revenue),
                ('s1','sku1',Decimal('15'),Decimal('25')))
            self.assertEqual(len(group.source_details),2)
        # 合计未变时也要替换来源明细，不能保留上次上传的行。
        self.assertEqual(self.ok(self.upload('platform',[bill(amount='15',revenue='25')]))['unchanged'],1)
        with self.sessions() as db:
            group=db.get(FinanceBill,changed_ids[0])
            self.assertEqual(len(group.source_details),1)
            self.assertEqual(group.source_details[0]['settlement'],'15')

    def test_cross_border_currency_conflict_keeps_existing_data(self):
        self.ok(self.upload('erp',[erp()]))
        self.ok(self.upload('platform',[bill()]))
        baseline=self.ok(self.query())
        with self.sessions() as db:
            imports_before=len(db.scalars(select(FinanceImport)).all())
        response=self.upload('platform',[bill(order='new'),bill(amount='1'),bill(amount='2',currency='CNY')])
        self.assertEqual(response.status_code,400)
        self.assertEqual(response.json()['detail'],'第 4 行同一订单、结算单和 SKU 的货币不一致，无法汇总')
        self.assertEqual(self.ok(self.query()),baseline)
        with self.sessions() as db:
            self.assertIsNone(db.scalar(select(FinanceOrder).where(FinanceOrder.order_number=='new')))
            self.assertEqual(len(db.scalars(select(FinanceImport)).all()),imports_before)

    def test_cross_border_aggregation_decimal_precision_and_limits(self):
        records=[bill(amount='-2.900001',revenue='0.000001'),
            bill(amount='-6.439999',revenue='-0.000001'),bill(amount='0',revenue='0')]
        parsed=parse_workbook(workbook(BILL_HEADERS,records),'platform')
        self.assertEqual(parsed['bills'][('o1','s1','sku1')],('MYR',Decimal('-9.340000'),Decimal('0')))
        self.assertEqual(len(parsed['bill_sources'][('o1','s1','sku1')]),3)
        normalized=parse_workbook(workbook(BILL_HEADERS,[bill(currency='RMB'),bill(currency='cny')]),'platform')
        self.assertEqual(normalized['bills'][('o1','s1','sku1')],('CNY',Decimal('40'),Decimal('60')))
        maximum='999999999999999999.999999'
        for field,label in (('amount','结算总金额'),('revenue','总收入')):
            for sign in ('','-'):
                with self.subTest(field=field,sign=sign):
                    rows=[bill(**{field:sign+maximum}),bill(**{field:sign+'0.000001'})]
                    response=self.upload('platform',rows)
                    self.assertEqual(response.status_code,400)
                    self.assertIn(label+'合计',response.json()['detail'])
            with self.subTest(field=field,precision=7):
                self.assertEqual(self.upload('platform',[bill(**{field:'0.0000001'})]).status_code,400)
        with self.sessions() as db:
            self.assertEqual(len(db.scalars(select(FinanceBill)).all()),0)
            self.assertEqual(len(db.scalars(select(FinanceOrder)).all()),0)
            self.assertEqual(len(db.scalars(select(FinanceImport)).all()),0)

    def test_legacy_unidentified_cross_border_group_requires_matching_full_detail(self):
        self.ok(self.upload('erp',[erp()]))
        with self.sessions() as db:
            order=db.scalar(select(FinanceOrder).where(FinanceOrder.order_number=='o1'))
            db.add(FinanceBill(order_id=order.id,settlement_id='s1',sku_id='',currency='MYR',
                settlement=Decimal('24'),revenue=Decimal('38'),source_details=[{'sku_id':None,'currency':'MYR','settlement':'24','revenue':'38'}]))
            db.commit()
        self.assertEqual(self.upload('platform',[bill()]).status_code,409)
        restored=self.ok(self.upload('platform',[bill(),bill(sku='second',amount='4',revenue='8')]))
        self.assertEqual(restored['created'],2)
        with self.sessions() as db:
            self.assertEqual({b.sku_id for b in db.scalars(select(FinanceBill))},{'sku1','second'})

    def test_missing_time_separate_and_backfill_enters_correct_period(self):
        self.ok(self.upload('platform', [bill(), bill(order='old', settlement='s2')]))
        self.assertEqual(self.ok(self.query())['total']['order_count'], 0)
        missing = self.ok(self.request('GET', '/finance/pending-payment-time', params={'shop_ids': [self.shop]}))
        self.assertEqual(missing['total'], 2)
        self.ok(self.upload('erp', [erp(), erp(order='old', paid='2026-08-01 12:00:00')]))
        self.assertEqual(self.ok(self.query())['total']['order_count'], 1)
        self.assertEqual(self.ok(self.request('GET', '/finance/pending-payment-time', params={'shop_ids': [self.shop]}))['total'], 0)

    def test_missing_bill_export_uses_all_applied_orders_and_literal_identifiers(self):
        malicious='=1+1'
        self.ok(self.request('PATCH',f'/finance/shops/{self.shop}',json={'name':malicious,'shop_type':'cross_border'}))
        numbers=[f'5862952074301615{i:02d}' for i in range(25)]
        self.ok(self.upload('erp',[erp(order=n) for n in numbers]+[erp(order='old',paid='2026-08-01 12:00:00')]))
        self.ok(self.upload('platform',[bill(order='with-bill')]))
        self.ok(self.upload('erp',[erp(order='with-bill')]))
        self.settings()
        params={'shop_ids':[self.shop],'paid_from':'2026-10-01T00:00:00+08:00','paid_to':'2026-10-25T23:59:59+08:00'}
        response=self.request('GET','/finance/exports/missing-bills',params=params)
        self.assertEqual(response.status_code,200,response.text if response.status_code!=200 else '')
        self.assertIn('attachment;',response.headers['content-disposition'])
        self.assertEqual(response.headers['cache-control'],'no-store')
        with BytesIO(response.content) as content:
            book=load_workbook(content)
            orders=book['订单汇总']
            self.assertEqual(orders.max_row,26)
            self.assertEqual({cell.value for cell in orders['B'][1:]},set(numbers))
            self.assertEqual(orders['A2'].value,malicious)
            self.assertEqual(orders['A2'].data_type,'s')
            self.assertEqual(orders['B2'].data_type,'s')
            self.assertEqual(orders['C2'].value,datetime(2026,10,20,12))
            self.assertEqual(orders['D2'].value,5)
            self.assertEqual(book['商品明细'].max_row,26)
            self.assertEqual(book['商品明细']['C2'].value,'Y1AA001-S')
            book.close()
        self.assertEqual(self.request('GET','/finance/exports/missing-bills').status_code,422)
        self.assertEqual(self.request('GET','/finance/exports/missing-bills',params=params,uid=2).status_code,403)
        self.assertEqual(self.request('GET','/finance/exports/missing-bills',params=params,uid=4).status_code,404)

    def test_pending_time_export_is_unpaged_and_scoped_to_all_selected_shops(self):
        other=self.ok(self.request('POST','/finance/shops',json={'name':'另一店'}))['id']
        foreign=self.ok(self.request('POST','/finance/shops',uid=4,json={'name':'外公司'}))['id']
        self.ok(self.upload('platform',[bill(order=f'pending-{i}') for i in range(25)]))
        self.ok(self.upload('platform',[bill(order='pending-other')],shop=other))
        self.ok(self.upload('platform',[bill(order='foreign')],shop=foreign,uid=4))
        self.ok(self.upload('erp',[erp(order='pending-0')]))
        response=self.request('GET','/finance/exports/pending-order-time',params={'shop_ids':[self.shop,other]})
        self.assertEqual(response.status_code,200)
        book=load_workbook(BytesIO(response.content))
        self.assertEqual(book['订单汇总'].max_row,26)
        exported={cell.value for cell in book['订单汇总']['B'][1:]}
        self.assertNotIn('pending-0',exported)
        self.assertNotIn('foreign',exported)
        self.assertIn('pending-other',exported)
        self.assertEqual(book['账单明细'].max_row,26)
        self.assertEqual(book['账单明细']['F2'].value,30)
        self.assertEqual(book['账单明细']['G2'].value,20)
        book.close()
        for endpoint in ('missing-bills','pending-order-time'):
            params={'shop_ids':[self.shop,foreign],'paid_from':'2026-10-01T00:00:00Z','paid_to':'2026-10-25T00:00:00Z'}
            self.assertEqual(self.request('GET',f'/finance/exports/{endpoint}',params=params).status_code,404)

    def test_missing_settings_zero_cost_negative_settlement_and_history_recalculation(self):
        self.ok(self.upload('erp', [erp(), erp(order='erp-only')]))
        self.ok(self.upload('platform', [bill(amount='-2')]))
        result = self.ok(self.query())
        self.assertIsNone(result['total']['sales'])
        self.assertIsNone(result['total']['settlement'])
        self.assertIsNone(result['total']['profit'])
        self.assertEqual(result['total']['erp_only_count'], 1)
        self.assertEqual(result['total']['pending_count'], 1)
        self.assertIn('缺汇率', next(row for row in result['orders']['items'] if row['has_bill'])['statuses'])
        self.settings(cost='0')
        result = self.ok(self.query())
        self.assertEqual(result['total']['cost'], '0.00')
        self.assertEqual(result['total']['profit'], '-3.26')
        self.settings(cost='3', rate='2')
        self.assertEqual(self.ok(self.query())['total']['profit'], '-7.00')
        with self.sessions() as db:
            db.delete(db.get(ProductTemplate, 1)); db.commit()
        result = self.ok(self.query())
        self.assertEqual(result['total']['profit'], '-7.00')
        self.assertEqual(result['total']['pending_count'], 0)
        self.assertNotIn('templates', self.ok(self.request('GET', '/finance/settings')))
        self.assertNotIn('template_id', result['skus']['items'][0])

    def test_order_status_filters_split_calculated_and_pending_before_pagination(self):
        self.ok(self.upload('erp',[
            erp(order='done',sku='READY-S'), erp(order='cost',sku='UNKNOWN-S'),
            erp(order='rate',sku='READY-S'), erp(order='erp-only',sku='READY-S'),
            erp(order='both',sku='UNKNOWN-S'),
        ]))
        self.ok(self.upload('platform',[bill(order='done',currency='CNY'),bill(order='cost',currency='CNY'),
            bill(order='rate'),bill(order='both'),bill(order='no-erp',currency='CNY')]))
        self.ok(self.request('PUT','/finance/sku-costs',json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in ['READY']],'unit_cost':'0'}))
        with self.sessions() as db:
            db.scalar(select(FinanceOrder).where(FinanceOrder.order_number=='no-erp')).paid_at=datetime(2026,10,20,4)
            db.commit()
        baseline=self.ok(self.query())
        expected={'all':{'done','cost','rate','erp-only','both','no-erp'},'calculated':{'done'},
            'pending':{'cost','rate','erp-only','both','no-erp'}}
        for status, numbers in expected.items():
            with self.subTest(status=status):
                result=self.ok(self.query(order_status=status))
                self.assertEqual({r['order_number'] for r in result['orders']['items']},numbers)
                self.assertEqual(result['orders']['total'],len(numbers))
                self.assertEqual(result['total'],baseline['total'])
                self.assertEqual(result['skus'],baseline['skus'])
        self.assertEqual(self.ok(self.query(order_status='settled'))['orders']['total'], 5)
        self.assertEqual(self.ok(self.query(order_status='unsettled'))['orders']['items'][0]['order_number'], 'erp-only')
        self.assertEqual(sum(r['accounted_quantity'] for r in baseline['skus']['items']), 1)
        filters = dict(order_status='pending', reason='缺成本', order_search='O', page_size=1)
        self.assertEqual(self.ok(self.query(**filters))['orders']['total'], 2)
        workbook = load_workbook(BytesIO(self.query(**filters, download_orders=True).content))
        self.assertEqual({c.value for c in workbook.active['B'][1:]}, {'cost', 'both'})
        workbook.close()
        page=self.ok(self.query(order_status='pending',page_size=1,order_page=2))
        self.assertEqual(page['orders']['total'],5)
        self.assertEqual(len(page['orders']['items']),1)
        self.assertNotEqual(page['orders']['items'][0]['order_number'],'done')
        for status in ('invalid','missing_bill','missing_erp','missing_cost','missing_rate'):
            self.assertEqual(self.query(order_status=status).status_code,422)
        self.ok(self.request('PUT','/finance/exchange-rates',json={'items':[{'currency':'MYR','rate':'1'}]}))
        self.assertEqual({r['order_number'] for r in self.ok(self.query(order_status='calculated'))['orders']['items']},
            {'done','rate'})
        pending=self.ok(self.query(order_status='pending'))['orders']['items']
        self.assertEqual({r['order_number'] for r in pending},{'cost','erp-only','both','no-erp'})
        self.assertIn('缺后台账单',next(r for r in pending if r['order_number']=='erp-only')['statuses'])

    def test_exact_time_boundaries_365_days_and_timezone(self):
        self.ok(self.upload('platform', [bill()]))
        self.ok(self.upload('erp', [erp()]))
        response = self.query(paid_from='2026-10-20T04:00:00Z', paid_to='2026-10-20T04:00:01Z')
        self.assertEqual(self.ok(response)['total']['order_count'], 1)
        self.assertEqual(self.ok(self.query(paid_from='2026-10-20T11:59:59+08:00', paid_to='2026-10-20T12:00:00+08:00'))['total']['order_count'], 1)
        self.assertEqual(self.ok(self.query(paid_from='2026-10-20T12:00:01+08:00', paid_to='2026-10-20T12:00:02+08:00'))['total']['order_count'], 0)
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.assertEqual(self.query(paid_from=start.isoformat(), paid_to=(start+timedelta(days=365)).isoformat()).status_code, 200)
        self.assertEqual(self.query(paid_from=start.isoformat(), paid_to=(start+timedelta(days=365,microseconds=1)).isoformat()).status_code, 400)
        for start, end in [('2026-10-20T00:00:00', '2026-10-21T00:00:00'), ('2026-10-21T00:00:00Z','2026-10-20T00:00:00Z'), ('2026-10-20T00:00:00Z','2026-10-20T00:00:00Z')]:
            self.assertEqual(self.query(paid_from=start,paid_to=end).status_code, 400)

    def test_calendar_date_filter_includes_full_beijing_days_for_results_and_exports(self):
        self.ok(self.upload('erp',[
            erp(order='before',paid='2026-10-19 23:59:59'),erp(order='start',paid='2026-10-20 00:00:00'),
            erp(order='end',paid='2026-10-20 23:59:59'),erp(order='after',paid='2026-10-21 00:00:00')]))
        params={'shop_ids':[self.shop],'paid_from':'2026-10-19T16:00:00.000Z',
                'paid_to':'2026-10-20T15:59:59.999999Z'}
        result=self.ok(self.request('GET','/finance/results',params=params))
        self.assertEqual({r['order_number'] for r in result['orders']['items']},{'start','end'})
        exported=self.request('GET','/finance/exports/missing-bills',params=params)
        self.assertEqual(exported.status_code,200)
        book=load_workbook(BytesIO(exported.content))
        self.assertEqual({r[1] for r in book['订单汇总'].iter_rows(min_row=2,values_only=True)},{'start','end'})
        book.close()
        self.assertEqual(self.query(paid_from='2025-12-31T16:00:00Z',
            paid_to='2026-12-31T15:59:59.999999Z').status_code,200)
        self.assertEqual(self.query(paid_from='2025-12-31T16:00:00Z',
            paid_to='2027-01-01T15:59:59.999999Z').status_code,400)

    def test_company_rate_applies_to_new_shop_orders_ads_expenses_and_is_isolated(self):
        self.ad_rate('2','MYR')
        other = self.ok(self.request('POST', '/finance/shops', json={'name': '新店'}))['id']
        for shop in (self.shop, other):
            self.ok(self.upload('platform', [bill()], shop=shop))
            self.ok(self.upload('erp', [erp()], shop=shop))
            self.ok(self.upload('advertising', [['2026-10-20','5','MYR']], shop=shop))
            self.ok(self.request('POST','/finance/expenses',json=dict(
                shop_id=shop,cost_date='2026-10-20',note='人工',currency='MYR',amount='3')))
        self.assertEqual(len(self.ok(self.request('GET','/finance/settings'))['rates']), 1)
        self.assertEqual(self.ok(self.request('GET','/finance/settings',uid=4))['rates'], [])
        payload = dict(items=[dict(currency='MYR',rate='3')])
        for uid in (2,3,5):
            self.assertEqual(self.request('PUT','/finance/exchange-rates',uid=uid,json=payload).status_code,403)
        self.ok(self.request('PUT','/finance/exchange-rates',uid=4,json=payload))
        for rate in (2,3):
            if rate == 3:
                self.ok(self.request('PUT','/finance/exchange-rates',json=payload))
            rows = self.ok(self.query(shops=[self.shop,other]))['summaries']
            for row in rows:
                self.assertEqual([Decimal(row[k]) for k in ('settlement','ad_cost','other_cost')],
                                 [20*rate,5*rate,3*rate])
        self.assertEqual(self.request('PUT','/finance/exchange-rates',
            json=dict(items=payload['items']*2)).status_code,400)
        self.assertEqual(self.request('PUT','/finance/exchange-rates',
            json=dict(items=[dict(shop_id=self.shop,currency='MYR',rate='8')])).status_code,422)

    def test_conflicting_legacy_rates_are_used_until_company_confirmation(self):
        other = self.ok(self.request('POST','/finance/shops',json={'name':'旧店'}))['id']
        for shop, rate in [(self.shop,2),(other,3)]:
            self.ok(self.upload('advertising',[['2026-10-20','5','MYR']],shop=shop))
            with self.sessions() as db:
                db.add(FinanceExchangeRate(shop_id=shop,currency='MYR',rate=rate))
                db.commit()
        row, = self.ok(self.request('GET','/finance/settings'))['rates']
        self.assertIsNone(row['rate'])
        self.assertEqual(len(row['legacy']),2)
        self.assertEqual(self.ok(self.query(shops=[self.shop,other]))['total']['ad_cost'],'25.00')
        self.ad_rate('4','MYR')
        self.assertEqual(self.ok(self.query(shops=[self.shop,other]))['total']['ad_cost'],'40.00')
        self.assertEqual(self.ok(self.request('GET','/finance/settings'))['rates'][0]['legacy'],[])

    def test_multishop_same_number_pagination_and_missing_rates_partial_summary(self):
        other = self.ok(self.request('POST', '/finance/shops', json={'name': '另一店铺'}))['id']
        for shop in (self.shop, other):
            self.ok(self.upload('erp', [erp()], shop=shop))
            self.ok(self.upload('platform', [bill(currency='MYR' if shop == self.shop else 'USD')], shop=shop))
        self.settings()
        result = self.ok(self.query(shops=[self.shop,other],page_size=1))
        self.assertEqual(len(result['orders']['items']), 1)
        self.assertEqual(result['orders']['total'], 2)
        self.assertEqual(result['total']['order_count'], 2)
        self.assertEqual(result['total']['converted_count'], 1)
        self.assertEqual(result['total']['calculated_count'], 1)
        self.assertEqual(result['total']['sales'], '48.90')
        self.assertEqual(result['total']['settlement'], '32.60')
        self.assertEqual([s['settlement'] for s in result['summaries']],['32.60',None])
        self.assertEqual(result['total']['profit'], '27.60')
        self.assertEqual(len(result['skus']['items']), 2)
        self.assertEqual([r['order_count'] for r in result['skus']['items']], [1,1])

    def test_sku_page_sizes_are_independent_and_preserve_summary(self):
        self.ok(self.upload('erp', [erp(order=f'o{i//50}', sku=f'SKU{i:04d}-S') for i in range(1005)]))
        self.ok(self.upload('platform', [bill(order=f'o{i}', currency='CNY') for i in range(21)]))
        baseline = self.ok(self.query())
        self.assertEqual(len(baseline['skus']['items']), 20)
        for size in (20, 50, 100, 500, 1000):
            with self.subTest(size=size):
                result = self.ok(self.query(sku_page_size=size))
                self.assertEqual(len(result['skus']['items']), size)
                self.assertEqual(result['skus']['total'], 1005)
                self.assertEqual(len(result['orders']['items']), 20)
                self.assertEqual(result['total'], baseline['total'])
        second = self.ok(self.query(sku_page_size=500, sku_page=2))
        self.assertEqual(second['skus']['items'][0]['base_sku'], 'SKU0500')
        last = self.ok(self.query(sku_page_size=1000, sku_page=2))
        self.assertEqual([s['base_sku'] for s in last['skus']['items']], [f'SKU{i:04d}' for i in range(1000,1005)])
        for size in (0, 1001):
            self.assertEqual(self.query(sku_page_size=size).status_code, 422)

    def test_order_and_pending_page_sizes_and_boundaries(self):
        with self.sessions() as db:
            for paid in (datetime(2026,10,20,4), None):
                orders = [FinanceOrder(company_id=1, shop_id=self.shop,
                    order_number=f'{"paid" if paid else "pending"}{i:04d}', paid_at=paid) for i in range(1005)]
                db.add_all(orders)
                db.flush()
                db.add_all([FinanceBill(order_id=o.id, settlement_id='s', sku_id='s', currency='CNY',
                    settlement=Decimal('20'), revenue=Decimal('30')) for o in orders])
            db.commit()
        baseline = self.ok(self.query())
        self.assertEqual(len(baseline['orders']['items']), 20)
        def pending(**params):
            return self.request('GET', '/finance/pending-payment-time', params={'shop_ids':[self.shop], **params})
        self.assertEqual(len(self.ok(pending())['items']), 20)
        for size in (20, 50, 100, 500, 1000):
            with self.subTest(size=size):
                result = self.ok(self.query(page_size=size))
                self.assertEqual(len(result['orders']['items']), size)
                self.assertEqual(result['total'], baseline['total'])
                self.assertEqual(len(self.ok(pending(page_size=size))['items']), size)
        for size, page, expected in ((500,2,500),(1000,2,5)):
            self.assertEqual(len(self.ok(self.query(page_size=size,order_page=page))['orders']['items']),expected)
            self.assertEqual(len(self.ok(pending(page_size=size,page=page))['items']),expected)
        for size in (0,1001):
            self.assertEqual(self.query(page_size=size).status_code,422)
            self.assertEqual(pending(page_size=size).status_code,422)

    def test_case_sensitive_prefix_and_selected_sku_costs(self):
        self.ok(self.upload('erp', [erp(sku='Y1AA001-S'), erp(order='o2',sku='y1aa001-S'),
            erp(order='o3',sku='AY1AA001-S'), erp(order='o4',sku='Y1AA002-M')]))
        self.assertEqual([s['base_sku'] for s in self.ok(self.query(sku_search='Y1'))['skus']['items']], ['Y1AA001','Y1AA002'])
        self.assertEqual([s['base_sku'] for s in self.ok(self.query(sku_search='y1'))['skus']['items']], ['y1aa001'])
        self.assertEqual(self.ok(self.query(sku_search='AA'))['skus']['total'],0)
        self.ok(self.request('PUT','/finance/sku-costs',json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in ['Y1AA001','Y1AA002']],'unit_cost':'18.25'}))
        costs={s['base_sku']:s['unit_cost'] for s in self.ok(self.query())['skus']['items']}
        self.assertEqual(costs,{'Y1AA001':'18.25','Y1AA002':'18.25','y1aa001':None,'AY1AA001':None})
        self.ok(self.request('PUT','/finance/sku-costs',json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in ['y1aa001']],'unit_cost':'0'}))
        costs={s['base_sku']:s['unit_cost'] for s in self.ok(self.query())['skus']['items']}
        self.assertEqual((costs['Y1AA001'],costs['y1aa001']),('18.25','0.00'))
        self.assertEqual(self.request('PUT','/finance/sku-costs',json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in ['Y1AA001','Y1aa001']],'unit_cost':'99'}).status_code,400)
        self.assertEqual(self.request('PUT','/finance/sku-costs',uid=4,json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in ['Y1AA001']],'unit_cost':'99'}).status_code,404)
        self.assertEqual(self.request('POST','/finance/sku-mappings',json={'base_skus':['Y1AA001'],'mode':'auto'}).status_code,404)
        self.assertEqual(self.request('PUT','/finance/template-costs',json={'items':[]}).status_code,404)

    def test_sku_maintenance_across_dates_and_shops(self):
        other = self.ok(self.request('POST', '/finance/shops', json={'name':'第二店'}))['id']
        self.ok(self.upload('erp', [erp(), erp('o2', 'Y1AA001-L'), erp('o3', 'y1aa001-L')]))
        self.ok(self.upload('erp', [erp(paid='2024-01-01 12:00:00')], shop=other))
        self.ok(self.request('PUT', '/finance/sku-costs', json=dict(
            items=[dict(shop_id=other, base_sku='Y1AA001')], unit_cost='0')))
        def fetch(uid=1, **params):
            return self.request('GET', '/finance/sku-costs', uid=uid, params=dict(shop_ids=[self.shop,other], **params))
        data = self.ok(fetch(page_size=1))
        self.assertEqual(data['counts'], {'all':3,'set':1,'unset':2})
        self.assertEqual(len(data['items']), 1)
        configured = self.ok(fetch(sku_cost_status='set', sku_search='Y1'))
        self.assertEqual(configured['counts'], {'all':2,'set':1,'unset':1})
        self.assertEqual(configured['total'], 1)
        row = configured['items'][0]
        self.assertEqual((row['shop_id'], row['unit_cost']), (other,'0.00'))
        self.assertTrue(row['updated_at'])
        self.assertEqual(self.ok(fetch(sku_cost_status='unset'))['total'], 2)
        self.assertEqual(self.ok(fetch(paid_from='2026-10-01T00:00:00Z', paid_to='2026-11-01T00:00:00Z'))['total'], 2)
        self.assertEqual(fetch(paid_to='2026-11-01T00:00:00Z').status_code, 400)
        self.assertEqual(fetch(uid=4).status_code, 404)
        self.assertEqual(fetch(uid=2).status_code, 403)

    def test_sku_cost_page_sizes_and_full_page_update(self):
        self.ok(self.upload('erp', [erp(order=f'o{i//50}', sku=f'SKU{i:04d}-S') for i in range(2001)]))
        def fetch(size, page=1):
            return self.request('GET', '/finance/sku-costs', params=dict(
                shop_ids=[self.shop], page_size=size, page=page, sku_cost_status='unset'))
        for size in (200, 500, 1000, 2000):
            rows = self.ok(fetch(size))['items']
            self.assertEqual(len(rows), size)
        self.assertEqual(self.ok(fetch(2000, 2))['items'][0]['base_sku'], 'SKU2000')
        self.assertEqual(fetch(2001).status_code, 422)
        items = [dict(shop_id=self.shop, base_sku=row['base_sku']) for row in rows]
        result = self.ok(self.request('PUT', '/finance/sku-costs', json=dict(items=items, unit_cost='1')))
        self.assertEqual(result['updated'], 2000)
        self.assertEqual(self.ok(fetch(2000))['total'], 1)

    def test_shop_sku_costs_are_independent_and_batches_validate_all_pairs(self):
        other = self.ok(self.request('POST', '/finance/shops', json={'name':'第二店'}))['id']
        foreign = self.ok(self.request('POST', '/finance/shops', uid=4, json={'name':'外公司'}))['id']
        for shop in (self.shop, other):
            self.ok(self.upload('erp', [erp(quantity=2), erp(order='o2', quantity=3)], shop=shop))
            self.ok(self.upload('platform', [bill(currency='CNY'), bill(order='o2', currency='CNY')], shop=shop))
        def save(items, value):
            return self.request('PUT','/finance/sku-costs',json={'items':items,'unit_cost':value})
        first = {'shop_id':self.shop,'base_sku':'Y1AA001'}
        second = {'shop_id':other,'base_sku':'Y1AA001'}
        self.ok(save([first], '5'))
        result = self.ok(self.query(shops=[self.shop,other],sku_page_size=1))
        self.assertEqual(result['skus']['total'],2)
        self.assertEqual(result['total']['cost'],'25.00')
        self.assertEqual(result['total']['calculated_count'],2)
        self.assertEqual(self.ok(self.query(shops=[other],sku_cost_status='unset'))['skus']['total'],1)
        self.ok(save([second], '8'))
        result = self.ok(self.query(shops=[self.shop,other]))
        self.assertEqual({r['shop_id']:r['total_cost'] for r in result['skus']['items']},
                         {self.shop:'25.00',other:'40.00'})
        self.assertEqual((result['total']['cost'],result['total']['profit']),('65.00','15.00'))
        # 越权和不存在的配对均导致整批失败，不能先保存合法项。
        self.assertEqual(save([first,{'shop_id':foreign,'base_sku':'Y1AA001'}], '99').status_code,404)
        self.assertEqual(save([first,{'shop_id':other,'base_sku':'unknown'}], '99').status_code,400)
        self.assertEqual(self.ok(self.query())['total']['cost'],'25.00')
        self.assertEqual(self.ok(save([first, second, first], '0'))['updated'],2)
        self.assertEqual(self.ok(self.query(shops=[self.shop,other]))['total']['cost'],'0.00')
        # 新店导入相同 SKU 不会继承旧成本，旧公司级留档也不能作为 fallback。
        new = self.ok(self.request('POST','/finance/shops',json={'name':'新店'}))['id']
        with self.sessions() as db:
            db.add(FinanceSkuCost(company_id=1,base_sku='Y1AA001',unit_cost=Decimal('99')))
            db.commit()
        self.ok(self.upload('erp',[erp()],shop=new))
        self.assertIsNone(self.ok(self.query(shops=[new]))['skus']['items'][0]['unit_cost'])
        self.assertEqual(self.request('PUT','/finance/sku-costs',json={'base_skus':['Y1AA001'],'unit_cost':'5'}).status_code,422)

    def test_same_order_case_variants_and_missing_cost_block_profit(self):
        self.ok(self.upload('erp',[erp(sku='Y1AA001-S',quantity=2),erp(None,sku='y1aa001-S',paid=None)]))
        self.ok(self.upload('platform',[bill()]))
        self.settings()
        result=self.ok(self.query())
        self.assertIsNone(result['orders']['items'][0]['cost'])
        self.assertEqual(result['total']['calculated_count'],0)
        self.assertEqual(result['orders']['items'][0]['statuses'],['缺成本'])
        self.assertEqual({s['base_sku']:s['total_cost'] for s in result['skus']['items']},
            {'Y1AA001':'10.00','y1aa001':None})
        configured = self.ok(self.query(sku_cost_status='set'))
        self.assertEqual([s['base_sku'] for s in configured['skus']['items']],['Y1AA001'])
        self.assertEqual(configured['total'],result['total'])
        self.assertEqual([s['base_sku'] for s in self.ok(self.query(sku_cost_status='unset'))['skus']['items']],['y1aa001'])
        self.assertEqual(self.ok(self.query(sku_cost_status='unset',sku_search='Y1'))['skus']['total'],0)
        self.assertEqual(self.query(sku_cost_status='invalid').status_code,422)
        self.ok(self.request('PUT','/finance/sku-costs',json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in ['y1aa001']],'unit_cost':'0'}))
        result=self.ok(self.query())
        self.assertEqual((result['total']['cost'],result['total']['profit']),('10.00','22.60'))
        self.assertEqual({s['base_sku']:s['total_cost'] for s in result['skus']['items']},
            {'Y1AA001':'10.00','y1aa001':'0.00'})
        self.assertEqual(self.ok(self.query(sku_cost_status='set'))['skus']['total'],2)
        self.assertEqual(self.ok(self.query(sku_cost_status='unset'))['skus']['total'],0)
        self.ok(self.request('PUT','/finance/sku-costs',json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in ['Y1AA001']],'unit_cost':'9'}))
        self.assertEqual(self.ok(self.query())['total']['cost'],'18.00')

    def test_multicurrency_round_at_order_level_and_cost_once(self):
        self.ok(self.upload('erp',[erp()]))
        self.ok(self.upload('platform',[bill(amount='.105',revenue='.105',currency='CNY'),
            bill(sku='sku2',amount='.105',revenue='.105',currency='CNY'), bill(settlement='s2',sku='sku3',amount='1',revenue='2')]))
        self.settings(cost='0.01',rate='1.63')
        row=self.ok(self.query())['orders']['items'][0]
        self.assertEqual((row['settlement'],row['sales'],row['cost'],row['profit']),('1.84','3.47','0.01','1.83'))
        self.assertEqual(self.ok(self.query())['total']['settlement'],'1.84')

    def test_settlement_summary_counts_converted_orders_without_cost_and_rounds_each_order(self):
        numbers=['a','b','negative','zero','no-rate','erp-only']
        self.ok(self.upload('erp',[erp(order=n) for n in numbers]))
        self.ok(self.upload('platform',[
            bill(order='a',currency='CNY',amount='.105'),bill(order='b',currency='CNY',amount='.105'),
            bill(order='negative',currency='CNY',amount='-.10'),bill(order='zero',currency='CNY',amount='0'),
            bill(order='no-rate',amount='100')]))
        result=self.ok(self.query(page_size=1))
        self.assertEqual(result['total']['settlement'],'0.12')
        self.assertEqual(result['summaries'][0]['settlement'],'0.12')
        self.assertEqual(result['total']['converted_count'],4)
        self.assertEqual(result['total']['calculated_count'],0)
        self.assertIsNone(result['total']['cost'])
        self.assertIsNone(result['total']['profit'])
        self.assertEqual(self.ok(self.query(page_size=100))['total'],result['total'])
        empty=self.ok(self.query(paid_from='2026-10-21T00:00:00Z',paid_to='2026-10-22T00:00:00Z'))
        self.assertEqual(empty['total']['settlement'],'0.00')

    def test_invalid_import_rolls_back_and_numeric_identifiers_rejected(self):
        for rows in ([erp(),erp(order='o2',paid=None)], [erp(quantity=0)], [erp(quantity=-1)],
                     [erp(),erp(None,paid='2026-10-21 12:00:00')], [erp(order=586775103209767953)],
                     [erp(paid='=NOW()')], [erp(None,paid=None)]):
            self.assertEqual(self.upload('erp',rows).status_code,400)
        self.assertEqual(self.upload('platform',[bill(amount='NaN')]).status_code,400)
        self.assertEqual(self.upload('platform',[bill(),bill(currency='CNY')]).status_code,400)
        with self.sessions() as db:
            self.assertEqual(len(db.scalars(select(FinanceOrder)).all()),0)
            self.assertEqual(len(db.scalars(select(FinanceImport)).all()),0)
        for data in (b'garbage', b'PKbad'):
            self.assertEqual(self.upload('erp',[],data=data).status_code,400)
        with patch('app.finance_import.MAX_ROWS',1):
            self.assertEqual(self.upload('erp',[erp(),erp(order='o2')]).status_code,400)
        self.assertEqual(self.upload('erp',[erp()],headers=['订单编号','平台SKU','商品数量']).status_code,400)

    def test_required_columns_allow_aliases_extra_columns_and_reordered_headers(self):
        headers=['备注','总收入','订单 ID','结算单 ID','货币','SKU ID','交易类型','结算总金额']
        self.ok(self.upload('platform', [['无关内容','30','o1','s1','CNY','sku1','订单','20']],headers=headers))
        headers=['商品数量','下单时间','平台 sku','其他列','订单号']
        self.ok(self.upload('erp', [[2,PAID,'Y1AA001-S','=unused()','o1']],headers=headers))
        result=self.ok(self.query())
        self.assertEqual(result['total']['sales'],'30.00')
        self.assertEqual(result['skus']['items'][0]['quantity'],2)
        response=self.upload('erp', [[1,'Y1AA001-S','o2']],headers=['商品数量','平台 SKU','订单号'])
        self.assertEqual(response.status_code,400)
        self.assertIn('缺少：下单时间',response.json()['detail'])
        response=self.upload('erp', [['o2','o2','Y1AA001-S',1,PAID]],
            headers=['订单编号','订单 ID','平台 SKU','商品数量','下单时间'])
        self.assertEqual(response.status_code,400)
        self.assertIn('重复必需列：订单编号',response.json()['detail'])

    def test_erp_requires_order_time_and_never_substitutes_payment_time(self):
        headers=['订单编号','平台SKU','商品数量','付款时间','下单时间']
        self.ok(self.upload('erp',[
            ['o1','Y1AA001-S',1,'2026-10-20 12:00:00','2026-10-19 09:00:00'],
            [None,'Y1AA001-M',2,None,None],
        ],headers=headers))
        self.ok(self.upload('platform',[bill(currency='CNY')]))
        ordered=self.ok(self.query(paid_from='2026-10-19T09:00:00+08:00',paid_to='2026-10-19T09:00:01+08:00'))
        self.assertEqual(ordered['total']['order_count'],1)
        self.assertEqual(datetime.fromisoformat(ordered['orders']['items'][0]['paid_at'].replace('Z','+00:00')),
            datetime(2026,10,19,1,tzinfo=timezone.utc))
        self.assertEqual(ordered['skus']['items'][0]['quantity'],3)
        paid=self.ok(self.query(paid_from='2026-10-20T12:00:00+08:00',paid_to='2026-10-20T12:00:01+08:00'))
        self.assertEqual(paid['orders']['total'],0)
        missing=self.upload('erp',[erp(order='o2')],headers=['订单编号','平台SKU','商品数量','付款时间'])
        self.assertEqual(missing.status_code,400)
        self.assertIn('缺少：下单时间',missing.json()['detail'])
        with self.sessions() as db:
            self.assertIsNone(db.scalar(select(FinanceOrder).where(FinanceOrder.order_number=='o2')))

    def test_header_after_title_row(self):
        w=Workbook()
        w.active.append(['导出说明，仅供参考'])
        w.active.append(ERP_HEADERS)
        w.active.append(erp())
        output=BytesIO(); w.save(output); w.close()
        parsed=parse_workbook(output.getvalue(),'erp')
        self.assertEqual(parsed['orders']['o1']['items'],{'Y1AA001-S':('Y1AA001',1)})

    def test_multiple_sheets_and_wrong_dimensions(self):
        data=workbook(BILL_HEADERS,[bill()],second_sheet=True)
        choice=self.upload('platform',[],data=data)
        self.assertEqual(choice.status_code,409)
        self.assertEqual(choice.json()['detail']['sheets'],['数据','另一张订单表'])
        response=self.request('POST',f'/finance/shops/{self.shop}/imports/platform',data={'sheet_name':'另一张订单表'},files={'file':('test.xlsx',data)})
        self.ok(response)
        # 构造 dimension 声称只有表头、实际存在多条订单的导出文件。
        data=workbook(ERP_HEADERS,[erp(),erp(order='o2')]); output=BytesIO()
        with ZipFile(BytesIO(data)) as source, ZipFile(output,'w',ZIP_DEFLATED) as target:
            for name in source.namelist():
                content=source.read(name)
                if name=='xl/worksheets/sheet1.xml':
                    content=content.replace(b'ref="A1:D3"',b'ref="A1:D1"')
                target.writestr(name,content)
        self.assertEqual(len(parse_workbook(output.getvalue(),'erp')['orders']),2)

    def test_setting_validation_atomicity(self):
        self.ok(self.upload('erp',[erp()]))
        for value in ('-1','NaN','Infinity','0.001','',' ','10000000000000000'):
            response=self.request('PUT','/finance/sku-costs',json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in ['Y1AA001']],'unit_cost':value})
            self.assertEqual(response.status_code,400)
            self.assertIsNone(self.ok(self.query())['skus']['items'][0]['unit_cost'])
        self.assertEqual(self.request('PUT','/finance/sku-costs',json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in ['Y1AA001','unknown']],'unit_cost':'2'}).status_code,400)
        self.assertIsNone(self.ok(self.query())['skus']['items'][0]['unit_cost'])
        self.assertEqual(self.request('PUT','/finance/sku-costs',json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in []],'unit_cost':'2'}).status_code,422)
        for uid in (2,3,5):
            self.assertEqual(self.request('PUT','/finance/sku-costs',uid=uid,json={'items':[{'shop_id':self.shop,'base_sku':sku} for sku in ['Y1AA001']],'unit_cost':'2'}).status_code,403)
        for currency, value in [('MYR','0'),('MYR','-2'),('CNY','2')]:
            self.assertEqual(self.request('PUT','/finance/exchange-rates',json={'items':[{'currency':currency,'rate':value}]}).status_code,400)


    def multi(self, *rows, uid=1):
        return self.request('POST', '/finance/imports/erp', uid=uid,
                            files={'file': ('erp.xlsx', workbook(ERP_HEADERS, rows))})

    def test_history_operator_names_are_scoped_to_company(self):
        with self.sessions() as db:
            for uid in (2, 0, 4, 999):
                db.add(FinanceImport(company_id=1, shop_id=self.shop, created_by=uid,
                                     kind='matrix', filename='', counts={}))
            db.commit()
        history = self.ok(self.request('GET', '/finance/imports?include_settings=true'))
        self.assertEqual({row['created_by']: row['created_by_name'] for row in history},
                         {2: '用户2', 0: None, 4: None, 999: None})

    def test_reconciliation_page_size_and_full_export(self):
        self.ok(self.upload('platform', [bill(f'O{i:02d}') for i in range(53)]))
        url = '/finance/reconciliation?kind=missing_erp'
        self.assertEqual(len(self.ok(self.request('GET', url))['items']), 20)
        second = self.ok(self.request('GET', url + '&page_size=50&page=2'))
        self.assertEqual(second['total'], 53)
        self.assertEqual([row['order_number'] for row in second['items']], ['O50', 'O51', 'O52'])
        for size in (0, 1001):
            self.assertEqual(self.request('GET', url + f'&page_size={size}').status_code, 422)
        export = self.request('GET', url + '&page_size=50&page=2&download=true')
        sheet = load_workbook(BytesIO(export.content)).active
        self.assertEqual(sheet.max_row, 54)

    def test_missing_erp_shop_filter_with_search_and_export(self):
        other = self.ok(self.request('POST', '/finance/shops', json={'name': '另一店铺'}))['id']
        self.ok(self.upload('platform', [bill('A1'), bill('A2'), bill('B1')]))
        self.ok(self.upload('platform', [bill('A3')], shop=other))
        url = '/finance/reconciliation?kind=missing_erp&q=A'
        self.assertEqual(self.ok(self.request('GET', url))['total'], 3)
        filtered = url + f'&shop_id={self.shop}&page_size=1&page=2'
        result = self.ok(self.request('GET', filtered))
        self.assertEqual(result['total'], 2)
        self.assertEqual([row['order_number'] for row in result['items']], ['A2'])
        self.assertEqual(self.ok(self.request('GET', filtered, uid=4))['total'], 0)
        export = self.request('GET', filtered + '&download=true')
        sheet = load_workbook(BytesIO(export.content)).active
        self.assertEqual([row[0] for row in sheet.values][1:], ['A1', 'A2'])

    def test_missing_bill_shop_filter(self):
        other = self.ok(self.request('POST', '/finance/shops', json={'name': '另一店铺'}))['id']
        self.ok(self.upload('erp', [erp('A1')]))
        self.ok(self.upload('erp', [erp('A2')], shop=other))
        url = f'/finance/reconciliation?kind=missing_bill&shop_id={other}'
        result = self.ok(self.request('GET', url))
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['items'][0]['order_number'], 'A2')
        sheet = load_workbook(BytesIO(self.request('GET', url + '&download=true').content)).active
        self.assertEqual([row[0] for row in sheet.values][1:], ['A2'])

    def test_multi_route_late_conflict_and_manual_pin(self):
        shops = [self.shop] + [self.ok(self.request('POST', '/finance/shops', json={'name': str(n)}))['id']
                                for n in range(2)]
        for i, shop in enumerate(shops):
            self.ok(self.upload('platform', [bill(str(i))], shop=shop))
        incoming = [erp(str(i)) for i in range(4)]
        result = self.ok(self.multi(*incoming))
        self.assertEqual((result['matched'], result['pending'], len(result['shops'])), (3, 1, 3))
        self.assertEqual(self.ok(self.multi(*incoming))['shops'][str(self.shop)]['unchanged'], 1)
        self.ok(self.upload('platform', [bill('3'), bill('1')]))
        conflicts = self.ok(self.request('GET', '/finance/reconciliation?kind=conflict'))
        self.assertEqual(conflicts['total'], 1)
        for shop, expected in zip(shops, [1, 1, 0]):
            url = f'/finance/reconciliation?kind=conflict&shop_id={shop}'
            self.assertEqual(self.ok(self.request('GET', url))['total'], expected)
            sheet = load_workbook(BytesIO(self.request('GET', url + '&download=true').content)).active
            self.assertEqual(sheet.max_row, expected + 1)
        key = conflicts['items'][0]['id']
        self.ok(self.request('POST', f'/finance/matches/{key}/{self.shop}'))
        self.assertEqual(self.ok(self.multi(erp('1', quantity=9)))['matched'], 1)
        orders = self.ok(self.query(shops))['orders']['items']
        self.assertEqual(len(orders), 4)
        order = next(o for o in orders if o['order_number'] == '1')
        self.assertEqual((order['shop_id'], order['items'][0]['quantity']), (self.shop, 9))
        self.assertEqual(self.request('GET', '/finance/reconciliation?kind=conflict&download=true').status_code, 200)
        self.assertEqual(self.multi(erp(), uid=2).status_code, 403)
        self.assertEqual(self.ok(self.multi(erp('0'), uid=4))['pending'], 1)

    def matrix_setup(self, kind='cross_border'):
        from app.hub_v5.models import MatrixEnvironment, MatrixShop
        if kind == 'local':
            self.ok(self.request('PATCH', f'/finance/shops/{self.shop}', json={'shop_type': kind, 'name':'本土'}))
        with self.sessions() as db:
            db.add(MatrixEnvironment(id=3, company_id=1, hub_identity='h', container_code='m',
                                     name='MY', shop_id=2, observed_site='MY', shop_type=kind))
            db.add(MatrixShop(id=2, company_id=1, environment_id=3, name='MY', site='MY', shop_type=kind))
            db.commit()
        self.link_url = f'/finance/shops/{self.shop}/matrix'
        self.link_data = dict(environment_id=3, matrix_id=2, sync_settlements=True)

    def matrix_write(self, owner=2, amount=10, local=False, day=10):
        from app.hub_v5.models import MatrixEnvironment
        from app.hub_v5.settlements import save_report
        with self.sessions() as db:
            env = db.get(MatrixEnvironment, 3)
            when = date(2026, 10, day)
            key = ('o1', when, 'CNY') if local else ('o1', 's1', 'sku1')
            parsed = ({key:(when, 'CNY', Decimal(30), Decimal(amount))}, {key:[]}, {})
            save_report(db, 1, owner, env, parsed)
            db.commit()

    def test_sync_settings_preserve_erp_and_history(self):
        from app.finance_sync import run_jobs
        from app.hub_v5.ads import sync_costs
        from app.hub_v5.models import MatrixAdDaily
        from app.models import FinanceLink, FinanceMatch

        self.matrix_setup()
        self.matrix_write()
        self.collect_orders('o1')
        self.ok(self.multi(erp(), erp('new')))
        day = date(2026, 10, 10)
        with self.sessions() as db:
            db.add(MatrixAdDaily(company_id=1, owner_id=2, environment_id=3, matrix_shop_id=2,
                seller_id='1', stat_date=day, timezone='Asia/Shanghai', currency='CNY', cost=3,
                sku_orders=0, gross_revenue=0, item_id=1, updated_at=datetime.utcnow()))
            db.commit()

        def settings(bills, ads):
            self.ok(self.request('PUT', self.link_url+'/settings',
                                 json=dict(sync_settlements=bills, sync_ads=ads)))
            link = self.ok(self.request('GET', '/finance/matrix'))['links'][str(self.shop)]
            self.assertEqual((link['sync_settlements'], link['sync_ads']), (bills, ads))

        def check(bill, cost, matched=('o1', 'new')):
            run_jobs(self.sessions)
            with self.sessions() as db:
                self.assertEqual(db.scalar(select(FinanceBill.settlement)), bill)
                self.assertEqual(db.scalar(select(FinanceAdCost.amount)), cost)
                self.assertCountEqual(db.scalars(select(FinanceMatch.order_number).where(
                    FinanceMatch.shop_id == self.shop)).all(), matched)

        self.ok(self.request('PUT', self.link_url, json=dict(environment_id=3, matrix_id=2)))
        check(None, None, ('o1',))
        self.collect_orders('new')
        self.matrix_write(amount=12)
        check(None, None)
        settings(False, True)
        check(None, 3)
        settings(True, False)
        check(12, 3)
        with self.sessions() as db:
            db.scalar(select(MatrixAdDaily)).cost = 6
            db.flush()
            sync_costs(db, db.get(FinanceLink, self.shop), day, day)
            db.commit()
        self.matrix_write(amount=14)
        check(14, 3)
        settings(True, True)
        check(14, 6)
        self.matrix_write(amount=16)
        settings(False, False)  # 已排队的结算任务也要遵守关闭后的设置
        check(14, 6)
        self.ok(self.request('POST', self.link_url+'/sync'))
        check(14, 6)

    def test_batch_matrix_import_is_atomic(self):
        from app.hub_v5.models import MatrixEnvironment, MatrixShop
        from app.models import FinanceLink, FinanceSyncJob
        self.matrix_setup()
        with self.sessions() as db:
            db.add(MatrixEnvironment(id=4, company_id=1, hub_identity='h', container_code='n',
                                     name='本土', shop_id=5, observed_site='MY', shop_type='local'))
            db.add(MatrixShop(id=5, company_id=1, environment_id=4, name='本土', site='MY', shop_type='local'))
            db.commit()
        url = '/finance/shops/from-matrix'
        first = dict(name='跨境一', matrix=self.link_data)
        second = dict(name='本土二', matrix=dict(environment_id=4, matrix_id=5, sync_ads=True))
        for batch, status in [([], 400), ([first, first], 400),
                              ([first, dict(second, name='测试店铺')], 409),
                              ([first, dict(second, name=' 跨境一 ')], 409),
                              ([first, dict(second, matrix=dict(environment_id=4, matrix_id=99))], 400)]:
            self.assertEqual(self.request('POST', url, json=batch).status_code, status)
        with self.sessions() as db:
            self.assertEqual(list(db.scalars(select(FinanceShop.id))), [self.shop])
            self.assertIsNone(db.scalar(select(FinanceLink)))
            self.assertIsNone(db.scalar(select(FinanceSyncJob)))
        shops = self.ok(self.request('POST', url, json=[first, second]))
        self.assertEqual([(s['name'], s['shop_type']) for s in shops], [('跨境一', 'cross_border'), ('本土二', 'local')])
        with self.sessions() as db:
            self.assertEqual(list(db.scalars(select(FinanceSyncJob.shop_id).order_by(FinanceSyncJob.shop_id))),
                             [s['id'] for s in shops])
            links = [db.get(FinanceLink, s['id']) for s in shops]
            self.assertEqual([(l.matrix_shop_id, l.sync_settlements, l.sync_ads) for l in links],
                             [(2, True, False), (5, False, True)])

    def test_create_from_matrix(self):
        from app.models import FinanceSyncJob
        self.matrix_setup('local')
        choice = self.ok(self.request('GET', '/finance/matrix'))['choices'][0]
        self.assertEqual(choice['name'], 'MY')
        payload = dict(name=choice['name'], matrix=self.link_data)
        self.assertEqual(self.request('POST', '/finance/shops', uid=4, json=payload).status_code, 400)
        self.assertEqual(self.request('POST', '/finance/shops', json={**payload, 'name':'本土'}).status_code, 409)
        shop = self.ok(self.request('POST', '/finance/shops', json=payload))
        self.assertEqual((shop['name'], shop['shop_type']), ('MY', 'local'))
        matrix = self.ok(self.request('GET', '/finance/matrix'))
        self.assertEqual(matrix['choices'], [])
        self.assertEqual(matrix['links'][str(shop['id'])]['status'], '同步中')
        self.assertEqual(self.request('POST', '/finance/shops', json={**payload, 'name':'重复'}).status_code, 409)
        with self.sessions() as db:
            self.assertEqual(list(db.scalars(select(FinanceSyncJob.shop_id))), [shop['id']])
            self.assertEqual(set(db.scalars(select(FinanceShop.id))), {self.shop, shop['id']})

    def test_sync_retry_duplicate_link_and_cross_company(self):
        from app.finance_sync import run_jobs
        from app.models import FinanceSyncJob
        self.matrix_setup()
        other = self.ok(self.request('POST','/finance/shops',json={'name':'第二家'}))['id']
        self.assertEqual(self.request('PUT', self.link_url, uid=4, json=self.link_data).status_code,404)
        self.assertEqual(self.request('PUT', self.link_url, uid=2, json=self.link_data).status_code,403)
        self.ok(self.request('PUT', self.link_url, json=self.link_data))
        self.assertEqual(self.request('PUT', f'/finance/shops/{other}/matrix', json=self.link_data).status_code,409)
        self.matrix_write()
        with patch('app.finance_sync.sync_page',side_effect=RuntimeError('模拟失败')), self.assertLogs('app.finance_sync'):
            run_jobs(self.sessions)
        with self.sessions() as db:
            jobs = list(db.scalars(select(FinanceSyncJob)))
            self.assertEqual(len(jobs),2)
            for job in jobs:
                self.assertEqual(job.attempts,1)
                job.due = datetime(2020,1,1)
            db.commit()
        run_jobs(self.sessions)
        self.assertEqual(self.ok(self.request('GET','/finance/reconciliation?kind=missing_erp'))['total'],1)
        with self.sessions() as db:
            self.assertIsNone(db.scalar(select(FinanceSyncJob)))
            self.assertEqual(len(list(db.scalars(select(FinanceBill)))),1)

    def test_unit_count_includes_unsettled_and_counts_each_item_once(self):
        other = self.ok(self.request('POST', '/finance/shops', json={'name': 'B'}))['id']
        self.ok(self.upload('erp', [erp(quantity=2), erp(sku='Y1AA001-M', quantity=3),
                                    erp('unsettled', quantity=4)]))
        self.ok(self.upload('platform', [bill(), bill(settlement='s2')]))
        self.ok(self.upload('erp', [erp('other', quantity=6)], shop=other))
        result = self.ok(self.query([self.shop, other]))
        self.assertEqual({s['shop_id']: s['unit_count'] for s in result['summaries']},
                         {self.shop: 9, other: 6})
        self.assertEqual(result['total']['unit_count'], 15)
        self.assertIsNone(result['total']['avg_profit_per_unit'])

        self.settings()
        self.ok(self.upload('advertising', [['2026-10-20', '1', 'CNY']]))
        self.ok(self.upload('platform', [bill('other', currency='CNY')], shop=other))
        self.ok(self.request('PUT', '/finance/sku-costs', json={
            'items': [{'shop_id': other, 'base_sku': 'Y1AA001'}], 'unit_cost': '5'}))
        result = self.ok(self.query([self.shop, other]))
        shops = {s['shop_id']: s for s in result['summaries']}
        self.assertEqual(shops[self.shop]['calculated_unit_count'], 5)
        self.assertEqual(shops[self.shop]['avg_profit_per_unit'], '7.84')
        self.assertEqual(shops[other]['avg_profit_per_unit'], '-1.67')
        self.assertEqual(result['total']['calculated_unit_count'], 11)
        self.assertEqual(result['total']['avg_profit_per_unit'], '2.65')

    def test_pending_order_cost_total_across_pages_and_filters(self):
        self.ok(self.upload('erp', [erp(quantity=2), erp('waiting', quantity=3),
                                    erp('unknown', sku='UNKNOWN-S'), erp('done')]))
        self.ok(self.upload('platform', [bill('done', currency='CNY')]))
        self.settings(cost='5.25')

        def pending(**filters):
            return self.ok(self.query(order_status='pending', page_size=1, **filters))['orders']

        for page in (1, 2, 3):
            result = pending(order_page=page)
            self.assertEqual(len(result['items']), 1)
            self.assertEqual(result['total'], 3)
            self.assertEqual(result['cost_total'], '26.25')
            self.assertEqual(result['missing_cost_count'], 1)
        self.assertEqual(pending(order_search='waiting')['cost_total'], '15.75')
        self.assertIsNone(pending(reason='缺成本')['cost_total'])
        self.assertEqual(pending(order_search='done')['cost_total'], '0.00')

    def test_profit_export_trend_and_cost_history(self):
        self.ok(self.upload('platform',[bill(currency='CNY')]))
        self.ok(self.multi(erp()))
        self.settings()
        self.ok(self.request('POST','/finance/expenses',json=dict(
            shop_id=self.shop,cost_date='2026-10-21',note='人工',amount='3')))
        total = self.ok(self.query())['total']
        self.assertEqual(total['net_profit'], '12.00')
        self.assertNotIn('margin', total)
        self.assertEqual([x['profit'] for x in total['trend']],['15.00','-3.00'])
        history=self.ok(self.request('GET','/finance/imports?include_settings=true'))
        self.assertTrue({'expense','sku','rate','multi_erp'}.issubset({r['kind'] for r in history}))
        params=dict(shop_ids=self.shop, paid_from='2026-10-01T00:00:00+08:00',paid_to='2026-10-30T00:00:00+08:00')
        response=self.request('GET','/finance/exports/profit',params=params)
        workbook=load_workbook(BytesIO(response.content))
        self.assertEqual(workbook.active['H3'].value,12)
        self.assertEqual(workbook.active['I1'].value, '状态')
        self.assertEqual(workbook.active.max_column, 15)
        self.assertEqual(workbook.active['O1'].value, '件均利润')
        self.assertEqual(workbook.active['O2'].value, 12)
        self.assertEqual(workbook.active['O3'].value, 12)
        self.assertEqual(workbook.active['N1'].value, '总销量')
        self.assertEqual(workbook.active['N3'].value, 1)
        self.assertEqual(workbook.active['E1'].value, '商品成本')
        workbook.close()

    def collect_orders(self, *numbers, owner=2):
        from app.hub_v5.models import MatrixEnvironment
        from app.hub_v5.orders import save_orders
        with self.sessions() as db:
            save_orders(db, 1, owner, db.get(MatrixEnvironment, 3), {
                n: (datetime(2026, 10, 19), 'Completed', {('TK-ONLY', '1'): 20}) for n in numbers})
            db.commit()

    def test_matrix_first_rematch_and_unlink(self):
        self.matrix_setup()
        self.collect_orders('101', '102')
        self.collect_orders('101', owner=1)
        self.ok(self.multi(erp('101'), erp('103')))
        url = '/finance/reconciliation?kind=pending'
        page = self.ok(self.request('GET', url+'&reason=unlinked'))
        self.assertEqual(page['reasons'], {'missing': 1, 'unlinked': 1})
        self.assertEqual(page['items'][0]['matrix_names'], ['MY'])
        self.ok(self.request('PUT', self.link_url, json=self.link_data))
        self.assertEqual(self.request('POST', '/finance/rematch', uid=2).status_code, 403)
        self.assertEqual(self.ok(self.request('POST', '/finance/rematch'))['sources']['matrix'], 1)
        self.assertEqual(self.ok(self.request('POST', '/finance/rematch'))['matched'], 0)
        self.assertEqual(self.ok(self.multi(erp('102')))['matched'], 1)
        self.assertEqual(self.ok(self.multi(erp('102'), uid=4))['pending'], 1)
        self.ok(self.request('DELETE', self.link_url))
        rows = self.ok(self.request('GET', url+'&reason=unlinked'))['items']
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['payload']['items']['Y1AA001-S'][1], 1)
        self.ok(self.request('PUT', self.link_url, json=self.link_data))
        self.assertEqual(self.ok(self.request('POST','/finance/rematch'))['matched'], 2)

    def test_new_order_job_late_bill_and_manual_pin(self):
        from app.finance_sync import run_jobs
        self.matrix_setup('local')
        self.ok(self.request('PUT', self.link_url, json=self.link_data))
        run_jobs(self.sessions)
        self.ok(self.multi(erp('123', quantity=3)))
        self.collect_orders('123')
        run_jobs(self.sessions)
        url = '/finance/reconciliation?kind='
        self.assertEqual(self.ok(self.request('GET', url+'missing_bill'))['items'][0]['source'], 'matrix')
        other = self.ok(self.request('POST', '/finance/shops', json={'name':'B'}))['id']
        self.ok(self.upload('platform', [bill('123')], shop=other))
        row = self.ok(self.request('GET', url+'conflict'))['items'][0]
        self.assertEqual(set(row['candidates']), {self.shop, other})
        for shop in (self.shop, other):
            filtered = url + f'conflict&shop_id={shop}'
            self.assertEqual(self.ok(self.request('GET', filtered))['items'], [row])
        self.assertEqual(row['payload']['items']['Y1AA001-S'][1], 3)
        self.assertEqual(self.ok(self.request('GET', url+'missing_bill'))['total'], 0)
        self.ok(self.request('POST', f"/finance/matches/{row['id']}/{self.shop}"))
        self.ok(self.multi(erp('123')))
        self.ok(self.request('DELETE', self.link_url))
        self.assertEqual(self.ok(self.request('GET', url+'missing_bill'))['items'][0]['source'], 'manual')

    def test_two_linked_matrix_shops_require_confirmation(self):
        from app.hub_v5.models import MatrixEnvironment, MatrixShop
        from app.hub_v5.orders import save_orders
        self.matrix_setup()
        self.collect_orders('101')
        self.ok(self.request('PUT', self.link_url, json=self.link_data))
        other = self.ok(self.request('POST', '/finance/shops', json={'name':'B'}))['id']
        with self.sessions() as db:
            env = MatrixEnvironment(id=4, company_id=1, hub_identity='h', container_code='b',
                                    name='B', shop_id=5, observed_site='MY', shop_type='cross_border')
            db.add(env)
            db.add(MatrixShop(id=5, company_id=1, environment_id=4, name='B', site='MY', shop_type='cross_border'))
            save_orders(db, 1, 2, env, {'101': (datetime(2026, 10, 19), 'Completed', {('B', '2'): 1})})
            db.commit()
        self.ok(self.request('PUT', f'/finance/shops/{other}/matrix', json=dict(environment_id=4, matrix_id=5)))
        self.assertEqual(self.ok(self.multi(erp('101')))['conflict'], 1)
        row = self.ok(self.request('GET', '/finance/reconciliation?kind=conflict'))['items'][0]
        self.assertEqual(set(row['candidates']), {self.shop, other})
        self.ok(self.request('DELETE', self.link_url))
        missing = self.ok(self.request('GET', '/finance/reconciliation?kind=missing_bill'))['items']
        self.assertEqual([(r['shop_id'], r['source']) for r in missing], [(other, 'matrix')])

    def test_ignore_placeholder_and_stale_identity(self):
        from app.hub_v5.models import MatrixEnvironment
        self.matrix_setup()
        self.matrix_write()
        self.ok(self.request('PUT', self.link_url, json=self.link_data))
        self.assertEqual(self.ok(self.multi(erp()))['pending'], 1)
        self.collect_orders('104')
        with self.sessions() as db:
            db.get(MatrixEnvironment, 3).container_code = 'changed'
            db.commit()
        self.assertEqual(self.ok(self.multi(erp('104')))['pending'], 1)
        result = self.ok(self.request('GET', '/finance/reconciliation?kind=pending'))
        self.assertEqual(result['reasons'], {'invalid': 1, 'missing': 1})

    def test_worker_backfill_update_and_dispute(self):
        from app.finance_sync import run_jobs
        from app.hub_v5.models import MatrixSettlementOrder, MatrixEnvironment
        self.matrix_setup()
        self.matrix_write()
        with self.sessions() as db:
            db.add(MatrixSettlementOrder(company_id=1, owner_id=2, environment_id=3, shop_type='cross_border',
                order_number='only', order_created_at=datetime.utcnow(), order_items=[{'sku':'wrong'}]))
            db.commit()
        self.assertEqual(self.request('GET','/finance/matrix',uid=2).status_code,403)
        self.assertEqual(self.ok(self.request('GET','/finance/matrix',uid=4))['choices'],[])
        self.ok(self.multi(erp(),erp('only')))
        self.ok(self.request('PUT',self.link_url,json=self.link_data))
        run_jobs(self.sessions)
        self.assertEqual(self.ok(self.query())['total']['settlement'],'10.00')
        self.assertEqual(self.ok(self.request('GET','/finance/reconciliation?kind=pending'))['total'],0)
        missing = self.ok(self.request('GET','/finance/reconciliation?kind=missing_bill'))['items']
        self.assertEqual([(r['order_number'], r['source']) for r in missing], [('only', 'matrix')])
        self.matrix_write(amount=15)
        self.matrix_write(owner=1, amount=15)
        run_jobs(self.sessions)
        self.assertEqual(self.ok(self.query())['total']['settlement'],'15.00')
        self.matrix_write(owner=1, amount=25)
        run_jobs(self.sessions)
        url = '/finance/reconciliation?kind=conflict&shop_id='
        self.assertEqual(self.ok(self.request('GET', url + '999'))['total'], 0)
        row = self.ok(self.request('GET', url + str(self.shop)))['items'][0]
        self.ok(self.request('POST',f"/finance/disputes/{row['id']}/1",json=row['options']))
        self.assertEqual(self.ok(self.query())['total']['settlement'],'25.00')
        self.ok(self.request('POST',self.link_url+'/sync'))
        run_jobs(self.sessions)
        self.assertEqual(self.ok(self.request('GET','/finance/reconciliation?kind=conflict'))['total'],0)
        with self.sessions() as db:
            db.get(MatrixEnvironment,3).shop_type='local'
            db.commit()
        self.assertIn('暂停',self.ok(self.request('GET','/finance/matrix'))['links'][str(self.shop)]['status'])
        self.ok(self.request('DELETE',self.link_url))
        self.assertEqual(self.ok(self.query())['total']['settlement'],'25.00')

    def test_local_full_reaggregate_and_manual_conflict(self):
        from app.finance_sync import run_jobs
        self.matrix_setup('local')
        self.ok(self.request('PUT',self.link_url,json=self.link_data))
        self.ok(self.upload('erp',[erp()]))
        self.ok(self.upload('platform',[bill(currency='CNY',amount='8')]))
        self.matrix_write(local=True)
        self.matrix_write(local=True,day=11,amount=12)
        run_jobs(self.sessions)
        self.assertEqual(self.ok(self.query())['total']['settlement'],'8.00')
        row = self.ok(self.request('GET','/finance/reconciliation?kind=conflict'))['items'][0]
        self.ok(self.request('POST',f"/finance/disputes/{row['id']}/0",json=row['options']))
        self.assertEqual(self.ok(self.query())['total']['settlement'],'22.00')
        self.matrix_write(local=True,day=11,amount=2)
        run_jobs(self.sessions)
        self.assertEqual(self.ok(self.query())['total']['settlement'],'12.00')
        self.ok(self.delete_finance_shop(self.ok(self.deletion_preview()), name='本土'))

    def test_expenses_daily_no_orders(self):
        data=dict(shop_id=self.shop,cost_date='2026-10-10',note='仓储',amount='15',currency='MYR')
        key=self.ok(self.request('POST','/finance/expenses',json=data))['id']
        params = dict(shop_ids=[self.shop], paid_from='2026-10-01T00:00:00+08:00',
                      paid_to='2026-10-25T23:59:59+08:00')
        item = self.ok(self.request('GET', '/finance/expenses', params=params))['items'][0]
        self.assertEqual(item['note'], '仓储')
        self.assertNotIn('category', item)
        for term, expected in [('仓',1), ('运费',0), ('%',0)]:
            self.assertEqual(self.ok(self.request('GET', '/finance/expenses', params=dict(params, note=term)))['total'], expected)
        self.assertIsNone(self.ok(self.query())['total']['net_profit'])
        self.ok(self.request('PUT','/finance/exchange-rates',json={'items':[dict(currency='MYR',rate='2')]}))
        result=self.ok(self.query())
        self.assertEqual(result['total']['net_profit'],'-30.00')
        self.assertEqual(result['summaries'][0]['trend'][0]['profit'],'-30.00')
        self.assertEqual(self.ok(self.query(paid_from='2026-10-11T00:00:00+08:00'))['total']['net_profit'],'0.00')
        self.ok(self.request('PUT',f'/finance/expenses/{key}',json={**data,'amount':'20'}))
        self.assertEqual(self.ok(self.query())['total']['net_profit'],'-40.00')
        self.assertEqual(self.request('DELETE',f'/finance/expenses/{key}',uid=4).status_code,404)
        self.ok(self.request('DELETE',f'/finance/expenses/{key}'))
        self.assertEqual(self.ok(self.query())['total']['net_profit'],'0.00')


class FinanceMigrationTests(TestCase):
    def test_existing_links_keep_settlements_only(self):
        with create_engine('sqlite://').begin() as conn:
            config = alembic_config(conn)
            command.upgrade(config, '20261227_115')
            old = Table('finance_links', MetaData(), autoload_with=conn)
            conn.execute(old.insert(), [dict(shop_id=i, company_id=i, matrix_shop_id=i, environment_id=i,
                identity={'site': 'MY'}, created_by=i, error='') for i in (1, 2)])
            ads = Table('finance_ad_costs', MetaData(), autoload_with=conn)
            conn.execute(ads.insert(), dict(company_id=1, shop_id=1, matrix_shop_id=1,
                cost_date=date(2026, 10, 10), currency='CNY', amount=17))
            before = conn.execute(select(old).order_by(old.c.shop_id)).all()
            command.upgrade(config, 'head')
            links = Table('finance_links', MetaData(), autoload_with=conn)
            self.assertEqual(conn.execute(select(old).order_by(old.c.shop_id)).all(), before)
            self.assertEqual(conn.execute(select(ads.c.matrix_shop_id, ads.c.amount)).all(), [(1, 17)])
            self.assertEqual(conn.execute(select(links.c.sync_settlements, links.c.sync_ads)).all(),
                             [(True, False), (True, False)])


    def test_expense_notes_migration(self):
        from sqlalchemy import MetaData, Table
        with create_engine('sqlite://').begin() as conn:
            config = alembic_config(conn)
            command.upgrade(config, '20261214_103')
            old = Table('finance_expenses', MetaData(), autoload_with=conn)
            rows = [('人工', ''), ('其他', '快递'), ('仓储', '租金'), ('服务费', '租'*500), ('其他', '')]
            conn.execute(old.insert(), [
                dict(id=i, company_id=1, shop_id=2, cost_date=date(2026, 11, 1), category=kind,
                     currency='CNY', amount=10, note=note, updated_by=1, updated_at=datetime(2026, 11, 1))
                for i, (kind, note) in enumerate(rows, 1)])
            command.upgrade(config, '20261215_104')
            current = Table('finance_expenses', MetaData(), autoload_with=conn)
            self.assertNotIn('category', current.c)
            self.assertEqual(list(conn.scalars(select(current.c.note).order_by(current.c.id))),
                             ['人工', '快递', '仓储 · 租金', '服务费 · '+'租'*500, ''])
            self.assertIn('ix_expense_scope', {idx.name for idx in current.indexes})
            command.downgrade(config, '20261214_103')
            self.assertEqual(list(conn.execute(select(old.c.category, old.c.note).order_by(old.c.id))), rows)

    def test_company_rates_upgrade_and_downgrade(self):
        with create_engine('sqlite://').begin() as conn:
            config = alembic_config(conn)
            command.upgrade(config, '20261214_102')
            conn.execute(FinanceShop.__table__.insert(), [
                dict(id=i,company_id=c,name=str(i)) for i,c in [(1,1),(2,1),(3,2)]])
            original = [(1,'USD',7),(2,'USD',7),(1,'MYR',2),(2,'MYR',3),(3,'USD',8)]
            conn.execute(FinanceExchangeRate.__table__.insert(), [
                dict(shop_id=shop,currency=currency,rate=rate) for shop,currency,rate in original])
            command.upgrade(config, '20261214_103')
            c, old = FinanceCompanyRate, FinanceExchangeRate
            self.assertEqual(sorted(conn.execute(select(c.company_id,c.currency,c.rate))),
                             [(1,'USD',7),(2,'USD',8)])
            query = select(old.shop_id,old.currency,old.rate)
            self.assertEqual(sorted(conn.execute(query)),[(1,'MYR',2),(2,'MYR',3)])
            command.downgrade(config,'20261214_102')
            self.assertEqual(sorted(conn.execute(query)),sorted(original))


    def test_ad_cost_migration_unique_key_and_downgrade_preserves_shops(self):
        engine = create_engine('sqlite://')
        with engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config, '20261031_56')
            connection.execute(FinanceShop.__table__.insert().values(id=1, company_id=1, name='保留店铺'))
            command.upgrade(config, 'head')
            constraint = next(c for c in inspect(connection).get_unique_constraints('finance_ad_costs')
                if c['name'] == 'uq_finance_ad_cost')
            self.assertEqual(constraint['column_names'], ['shop_id', 'cost_date', 'currency'])
            values = dict(company_id=1, shop_id=1, cost_date=date(2026, 10, 20), currency='USD', amount=Decimal('1.123456'))
            connection.execute(FinanceAdCost.__table__.insert().values(**values))
            with self.assertRaises(IntegrityError):
                with connection.begin_nested():
                    connection.execute(FinanceAdCost.__table__.insert().values(**values))
            self.assertEqual(connection.scalar(select(FinanceAdCost.amount)), Decimal('1.123456'))
            command.downgrade(config, '20261031_56')
            self.assertNotIn('finance_ad_costs', inspect(connection).get_table_names())
            self.assertEqual(connection.scalar(select(FinanceShop.name)), '保留店铺')
        engine.dispose()

    def test_shop_cost_migration_preserves_prices_and_does_not_invent_missing_costs(self):
        engine = create_engine('sqlite://')
        with engine.begin() as connection:
            config = alembic_config(connection)
            command.upgrade(config,'20261026_48')
            connection.execute(FinanceShop.__table__.insert(),[
                {'id':1,'company_id':1,'name':'一店'}, {'id':2,'company_id':1,'name':'二店'},
                {'id':3,'company_id':2,'name':'其他公司'}, {'id':4,'company_id':1,'name':'空店'}])
            connection.execute(FinanceOrder.__table__.insert(),[
                {'id':shop,'company_id':2 if shop==3 else 1,'shop_id':shop,'order_number':'same'} for shop in (1,2,3)])
            connection.execute(FinanceErpItem.__table__.insert(),[
                {'order_id':shop,'platform_sku':sku+'-S','base_sku':sku,'quantity':2}
                for shop in (1,2,3) for sku in ('Abc','abc','missing')])
            connection.execute(FinanceSkuCost.__table__.insert(),[
                {'company_id':1,'base_sku':'Abc','unit_cost':Decimal('18.25')},
                {'company_id':1,'base_sku':'abc','unit_cost':Decimal('0')},
                {'company_id':1,'base_sku':'unused','unit_cost':Decimal('99')},
                {'company_id':2,'base_sku':'Abc','unit_cost':Decimal('3')}])
            command.upgrade(config,'head')
            costs = {(shop,sku):cost for shop,sku,cost in connection.execute(select(
                FinanceShopSkuCost.shop_id,FinanceShopSkuCost.base_sku,FinanceShopSkuCost.unit_cost))}
            self.assertEqual(costs,{(1,'Abc'):Decimal('18.25'),(2,'Abc'):Decimal('18.25'),
                (1,'abc'):Decimal('0'),(2,'abc'):Decimal('0'),(3,'Abc'):Decimal('3')})
            connection.execute(FinanceShopSkuCost.__table__.update().where(FinanceShopSkuCost.shop_id==1).values(unit_cost=Decimal('7')))
            self.assertEqual(connection.scalar(select(FinanceShopSkuCost.unit_cost).where(
                FinanceShopSkuCost.shop_id==2,FinanceShopSkuCost.base_sku=='Abc')),Decimal('18.25'))
            command.downgrade(config,'20261026_48')
            self.assertNotIn('finance_shop_sku_costs',inspect(connection).get_table_names())
            self.assertEqual(len(connection.execute(select(FinanceSkuCost.id)).all()),4)
        engine.dispose()

    def test_shop_types_restore_cross_border_skus_and_keep_unidentified_history(self):
        engine=create_engine('sqlite://')
        with engine.begin() as connection:
            config=alembic_config(connection)
            command.upgrade(config,'20261026_47')
            connection.execute(FinanceShop.__table__.insert(),[{'id':1,'company_id':1,'name':'原有店铺'}])
            connection.execute(FinanceBill.__table__.insert(),[
                {'id':1,'order_id':1,'settlement_id':'s1','sku_id':'','currency':'MYR','settlement':Decimal('3'),'revenue':Decimal('6'),
                 'source_details':[{'sku_id':'A','currency':'MYR','settlement':'1','revenue':'2'},
                                   {'sku_id':'a','currency':'MYR','settlement':'2','revenue':'4'}]},
                {'id':2,'order_id':2,'settlement_id':'s2','sku_id':'','currency':'MYR','settlement':Decimal('5'),'revenue':Decimal('7'),
                 'source_details':[{'sku_id':None,'currency':'MYR','settlement':'5','revenue':'7'}]},
            ])
            command.upgrade(config,'head')
            self.assertEqual(connection.scalar(select(FinanceShop.shop_type)),'cross_border')
            restored=connection.execute(select(*[c for c in FinanceBill.__table__.columns if c.name != 'matrix_shop_id']).order_by(FinanceBill.id)).mappings().all()
            self.assertEqual({r['sku_id'] for r in restored},{'A','a',''})
            self.assertEqual(sum(r['settlement'] for r in restored),Decimal('8'))
            self.assertEqual(sum(len(r['source_details']) for r in restored),3)
            self.assertEqual(next(r for r in restored if r['sku_id']=='a')['source_details'][0]['settlement_id'],'s1')
            constraint=next(c for c in inspect(connection).get_unique_constraints('finance_bills') if c['name']=='uq_finance_bill')
            self.assertEqual(constraint['column_names'],['order_id','settlement_id','sku_id'])
            command.downgrade(config,'20261026_47')
            rows=connection.execute(select(*[c for c in FinanceBill.__table__.columns if c.name != 'matrix_shop_id'])).mappings().all()
            self.assertEqual(len(rows),2)
            self.assertEqual(sum(r['settlement'] for r in rows),Decimal('8'))
            self.assertNotIn('shop_type',{c['name'] for c in inspect(connection).get_columns('finance_shops')})
        engine.dispose()

    def test_settlement_upgrade_merges_legacy_skus_preserves_totals_and_can_restore(self):
        engine=create_engine('sqlite://')
        with engine.begin() as connection:
            config=alembic_config(connection)
            command.upgrade(config,'20261025_46')
            records=[
                {'id':1,'order_id':1,'settlement_id':'s1','sku_id':'A','currency':'MYR','settlement':Decimal('1.111111'),'revenue':Decimal('2.222222')},
                {'id':2,'order_id':1,'settlement_id':'s1','sku_id':'B','currency':'MYR','settlement':Decimal('-0.111111'),'revenue':Decimal('0.777778')},
                {'id':3,'order_id':1,'settlement_id':'s2','sku_id':'A','currency':'CNY','settlement':Decimal('0'),'revenue':Decimal('0')},
                {'id':4,'order_id':2,'settlement_id':'s1','sku_id':'A','currency':'MYR','settlement':Decimal('7'),'revenue':Decimal('8')},
                {'id':5,'order_id':3,'settlement_id':'s1','sku_id':'A','currency':'MYR','settlement':Decimal('-3'),'revenue':Decimal('0')},
            ]
            connection.execute(FinanceBill.__table__.insert(),records)
            columns=[FinanceBill.order_id,FinanceBill.settlement_id,FinanceBill.sku_id,
                FinanceBill.currency,FinanceBill.settlement,FinanceBill.revenue]
            before=connection.execute(select(*columns).order_by(FinanceBill.id)).all()
            command.upgrade(config,'20261026_47')
            merged=connection.execute(select(*[c for c in FinanceBill.__table__.columns if c.name != 'matrix_shop_id']).order_by(FinanceBill.id)).mappings().all()
            self.assertEqual(len(merged),4)
            self.assertEqual((merged[0]['settlement'],merged[0]['revenue']),(Decimal('1'),Decimal('3')))
            self.assertEqual([r['sku_id'] for r in merged[0]['source_details']],['A','B'])
            self.assertEqual(sum(r['settlement'] for r in merged),sum(r[4] for r in before))
            constraint=next(c for c in inspect(connection).get_unique_constraints('finance_bills') if c['name']=='uq_finance_bill')
            self.assertEqual(constraint['column_names'],['order_id','settlement_id'])
            with self.assertRaises(IntegrityError):
                with connection.begin_nested():
                    connection.execute(FinanceBill.__table__.insert().values(order_id=1,settlement_id='s1',
                        sku_id='different',currency='MYR',settlement=Decimal('1'),revenue=Decimal('2')))
            command.downgrade(config,'20261025_46')
            restored=connection.execute(select(*columns)).all()
            self.assertEqual(sorted(restored),sorted(before))
            self.assertNotIn('source_details',{c['name'] for c in inspect(connection).get_columns('finance_bills')})
        engine.dispose()

    def test_settlement_upgrade_rejects_mixed_currencies_before_changing_legacy_rows(self):
        engine=create_engine('sqlite://')
        with engine.begin() as connection:
            config=alembic_config(connection)
            command.upgrade(config,'20261025_46')
            connection.execute(FinanceBill.__table__.insert(),[
                {'order_id':1,'settlement_id':'s1','sku_id':'A','currency':'MYR','settlement':Decimal('1'),'revenue':Decimal('2')},
                {'order_id':1,'settlement_id':'s1','sku_id':'B','currency':'CNY','settlement':Decimal('3'),'revenue':Decimal('4')},
            ])
            with self.assertRaisesRegex(RuntimeError,'不同货币'):
                command.upgrade(config,'20261026_47')
            self.assertEqual(len(connection.execute(select(FinanceBill.id)).all()),2)
            self.assertNotIn('source_details',{c['name'] for c in inspect(connection).get_columns('finance_bills')})
        engine.dispose()

    def test_upgrade_downgrade_preserves_existing_company(self):
        engine=create_engine('sqlite://')
        with engine.begin() as connection:
            config=alembic_config(connection)
            command.upgrade(config,'20261025_44')
            connection.execute(Table('companies', MetaData(), autoload_with=connection).insert().values(id=1,name='已有公司',is_active=True,created_at=datetime.utcnow()))
            command.upgrade(config,'head')
            finance_tables={t.name for t in Base.metadata.tables.values() if t.name.startswith('finance_')}
            self.assertEqual(len(finance_tables),17)
            self.assertTrue(finance_tables.issubset(inspect(connection).get_table_names()))
            command.downgrade(config,'20261025_44')
            self.assertFalse(finance_tables.intersection(inspect(connection).get_table_names()))
            self.assertEqual(connection.scalar(select(Company.name)), '已有公司')
        engine.dispose()

    def test_existing_costs_backfill_raw_case_and_remain_independent(self):
        engine=create_engine('sqlite://')
        with engine.begin() as connection:
            config=alembic_config(connection)
            command.upgrade(config,'20261025_45')
            connection.execute(Table('companies', MetaData(), autoload_with=connection).insert(), [
                dict(id=i, name=name, created_at=datetime.utcnow(), is_active=True)
                for i, name in enumerate(('甲', '乙'), 1)])
            connection.execute(ProductTemplate.__table__.insert(),[{'id':1,'company_id':1,'name':'OLD'},{'id':2,'company_id':2,'name':'OTHER'}])
            connection.execute(FinanceShop.__table__.insert(),[{'id':1,'company_id':1,'name':'甲店'},{'id':2,'company_id':2,'name':'乙店'}])
            connection.execute(FinanceOrder.__table__.insert(),[{'id':1,'company_id':1,'shop_id':1,'order_number':'o1'},{'id':2,'company_id':2,'shop_id':2,'order_number':'o2'}])
            connection.execute(FinanceErpItem.__table__.insert(),[{'id':1,'order_id':1,'platform_sku':'Abc-S','base_sku':'ABC','quantity':2},{'id':2,'order_id':2,'platform_sku':'ABC-M','base_sku':'ABC','quantity':1}])
            connection.execute(FinanceSkuMapping.__table__.insert(),[{'company_id':1,'base_sku':'ABC','template_id':1},{'company_id':2,'base_sku':'ABC','template_id':2},{'company_id':1,'base_sku':'DELETED','template_id':999}])
            connection.execute(FinanceTemplateCost.__table__.insert(),[{'company_id':1,'template_id':1,'unit_cost':Decimal('18.25')},{'company_id':2,'template_id':2,'unit_cost':Decimal('0')},{'company_id':1,'template_id':999,'unit_cost':Decimal('9')}])
            command.upgrade(config,'head')
            costs={(company,sku):value for company,sku,value in connection.execute(select(FinanceSkuCost.company_id,FinanceSkuCost.base_sku,FinanceSkuCost.unit_cost))}
            self.assertEqual(costs,{(1,'ABC'):Decimal('18.25'),(1,'Abc'):Decimal('18.25'),(2,'ABC'):Decimal('0')})
            self.assertEqual(connection.scalar(select(FinanceErpItem.base_sku).where(FinanceErpItem.id==1)),'Abc')
            connection.execute(ProductTemplate.__table__.delete())
            self.assertEqual(connection.scalar(select(FinanceSkuCost.unit_cost).where(FinanceSkuCost.company_id==1,FinanceSkuCost.base_sku=='Abc')),Decimal('18.25'))
            command.downgrade(config,'20261025_45')
            self.assertNotIn('finance_sku_costs',inspect(connection).get_table_names())
            self.assertEqual(connection.scalar(select(FinanceTemplateCost.unit_cost).where(FinanceTemplateCost.company_id==1,FinanceTemplateCost.template_id==1)),Decimal('18.25'))
        engine.dispose()
