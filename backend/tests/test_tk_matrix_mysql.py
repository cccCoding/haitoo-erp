"""MySQL 领取竞争、迁移兼容及订单筛选回归。"""
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from uuid import uuid4
from fastapi import HTTPException
from sqlalchemy import create_engine,inspect,select,text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from app.models import Company,User,Role,HubAgent
from app.hub_v5.models import *
from app.hub_v5 import service as s, shop_templates
from app.hub_v5.orders import list_orders, matches_seller_sku_prefix
from app.database import SessionLocal, engine
from app.db_migrate import upgrade_database


def test_url():
    name=os.getenv('MATRIX_VALIDATION_DATABASE','')
    if not name.startswith('haitoo_matrix_validation_'):raise RuntimeError('仅允许专用矩阵验证数据库')
    url=make_url(os.environ['DATABASE_URL'])
    if url.get_backend_name() not in {'mysql','mariadb'}:raise RuntimeError('必须使用MySQL')
    return url.set(database=name)


@unittest.skipUnless(os.getenv('MATRIX_VALIDATION_DATABASE'),'需要专用MySQL验证库')
class MatrixMySQLTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine=create_engine(test_url(),pool_pre_ping=True)
        cls.sessions=sessionmaker(bind=cls.engine)
        with cls.engine.begin() as connection:upgrade_database(connection)

    @classmethod
    def tearDownClass(cls):cls.engine.dispose()

    def setUp(self):
        with self.sessions() as db:
            company=Company(name='matrix-'+uuid4().hex);db.add(company);db.flush();self.cid=company.id
            owner=User(company_id=self.cid,name='owner',email=uuid4().hex+'@example.test',role=Role.COMPANY_ADMIN,password_hash='test')
            db.add(owner);db.flush();self.uid=owner.id
            agents=[]
            for _ in range(2):
                a=HubAgent(company_id=self.cid,user_id=owner.id,name=uuid4().hex,platform='macos',token_hash=uuid4().hex*2,last_seen_at=datetime.utcnow())
                db.add(a);db.flush();agents.append(a.id)
                db.add(MatrixDevice(agent_id=a.id,install_uuid=str(uuid4()),version='5.0.0',hub_identity='team',hub_connected=True,capabilities={'shop.collect':['MY']}))
            self.agents=agents
            db.add(MatrixCompany(company_id=self.cid,enabled=True,listing_enabled=True))
            env=MatrixEnvironment(company_id=self.cid,hub_identity='team',container_code='same-env',name='店铺',observed_site='MY',shop_type='cross_border')
            db.add(env);db.flush();self.env=env.id
            self.items=[]
            for aid in agents:
                db.add(MatrixAccess(agent_id=aid,environment_id=env.id,available=True,seen_at=datetime.utcnow()))
                run=MatrixRun(company_id=self.cid,owner_id=owner.id,agent_id=aid,plan_id=1,plan_revision=1,idempotency_key=uuid4().hex,request_hash='a'*64,
                    frozen={'config':{'tasks':['shop.collect']},'environments':[{'id':env.id,'name':env.name,'site':'MY','revision':1,'hub_identity':'team','container_code':'same-env'}]})
                db.add(run);db.flush();item=MatrixItem(company_id=self.cid,run_id=run.id,agent_id=aid,environment_id=env.id);db.add(item);db.flush();self.items.append(item.id)
            db.commit()

    def compete(self,left,right):
        barrier=Barrier(2)
        def call(callback):
            with self.sessions() as db:
                barrier.wait()
                try:return callback(db)
                except HTTPException as e:db.rollback();return e.status_code
        with ThreadPoolExecutor(max_workers=2) as pool:return list(pool.map(call,(left,right)))

    def test_two_devices_only_one_matrix_claim(self):
        def contender(index):
            def callback(db):
                s.claim(db,db.get(HubAgent,self.agents[index]),self.items[index]);return 'claimed'
            return callback
        result=self.compete(contender(0),contender(1))
        self.assertEqual(result.count('claimed'),1,result)
        with self.sessions() as db:self.assertEqual(len(db.scalars(select(MatrixItem).where(MatrixItem.company_id==self.cid,MatrixItem.status=='running')).all()),1)

    def test_matrix_schema_has_no_combination_reservations(self):
        self.assertFalse(inspect(self.engine).has_table("matrix_allocations"))

    def test_shop_templates_match_and_store_case_sensitive_skus(self):
        with self.sessions() as db:
            actor = db.get(User, self.uid)
            upper = shop_templates.create_template(db, actor, self.env, shop_templates.ProductTemplateInput(name="M05L"))
            lower = shop_templates.create_template(db, actor, self.env, shop_templates.ProductTemplateInput(name="m05l"))
            order = MatrixSettlementOrder(company_id=self.cid, owner_id=self.uid, environment_id=self.env,
                order_number="1", shop_type="cross_border", order_created_at=datetime(2026, 12, 10),
                order_items=[{"seller_sku":"M05L-RED", "quantity":1}, {"seller_sku":"m05l-red", "quantity":1}])
            db.add(order)
            db.commit()
            order_id = order.id
            items = list_orders(db, actor, self.env, None, None, 1, 50)["orders"][0]["items"]
            self.assertEqual([item["template"]["id"] for item in items], [upper["id"], lower["id"]])
            for sku, template in (("M05L-RED", lower), ("m05l-red", upper)):
                payload = shop_templates.SetSkuTemplatesInput(template_id=template["id"], skus=[
                    shop_templates.SkuSelection(order_id=order_id, seller_sku=sku)])
                self.assertEqual(shop_templates.set_sku_templates(db, actor, self.env, payload), {"changed":1})
            items = list_orders(db, actor, self.env, None, None, 1, 50)["orders"][0]["items"]
            self.assertEqual([item["template"]["id"] for item in items], [lower["id"], upper["id"]])
            self.assertEqual([item["template"]["source"] for item in items], ["fixed", "fixed"])
            matched = list_orders(db, actor, self.env, None, None, 1, 50, seller_sku_prefix="m05l", product_template=upper["id"])
            self.assertEqual(matched["total"], 1)
            self.assertEqual(matched["orders"][0]["items"], items)
            mismatched = list_orders(db, actor, self.env, None, None, 1, 50, seller_sku_prefix="M05L", product_template=upper["id"])
            self.assertEqual(mismatched["total"], 0)
            unclassified = shop_templates.SetSkuTemplatesInput(template_id="unclassified", skus=[
                shop_templates.SkuSelection(order_id=order_id, seller_sku="M05L-RED")])
            self.assertEqual(shop_templates.set_sku_templates(db, actor, self.env, unclassified), {"changed":1})
            filtered = list_orders(db, actor, self.env, None, None, 1, 50, product_template="unclassified")
            self.assertEqual(filtered["total"], 1)
            self.assertNotIn("template", filtered["orders"][0]["items"][0])
            self.assertEqual(filtered["orders"][0]["items"][1]["template"]["id"], upper["id"])

    def test_ready_filter_json_capability(self):
        with self.sessions() as db:
            actor=db.get(User,self.uid)
            self.assertEqual([e.id for e in db.scalars(s.environment_query(db,actor,{'executable':'ready'}))],[self.env])
            for aid in self.agents:db.get(MatrixDevice,aid).capabilities={}
            db.commit()
            self.assertEqual(list(db.scalars(s.environment_query(db,actor,{'executable':'ready'}))),[])
            self.assertEqual([e.id for e in db.scalars(s.environment_query(db,actor,{'executable':'blocked'}))],[self.env])


@unittest.skipUnless(os.environ.get("HAITOO_MYSQL_MATRIX_TEST") == "1" and engine.dialect.name == "mysql",
                     "需显式开启本机矩阵 MySQL 测试")
class MatrixMySQLOrderFilterTests(unittest.TestCase):
    def test_seller_sku_prefix_filters_order_rows(self):
        samples = {
            1: [{"seller_sku": "OTHER"}, {"seller_sku": "M01%_红-M"}],
            2: [{"seller_sku": "XM01%_红-L"}, {"seller_sku": "M01test"}],
            3: [{"sku_id": "M99TEST", "seller_sku": "AB/%_Z"}],
            4: None,
        }
        with SessionLocal() as db:
            db.execute(text("CREATE TEMPORARY TABLE matrix_settlement_orders (id INT PRIMARY KEY, order_items JSON)"))
            try:
                db.execute(text("INSERT INTO matrix_settlement_orders (id, order_items) VALUES (:id, :items)"), [
                    {"id": identity, "items": json.dumps(items, ensure_ascii=False) if items is not None else None}
                    for identity, items in samples.items()
                ])
                for prefix, expected in [("M01", [1, 2]), ("M01%_红", [1]), ("AB/%_", [3]),
                                         ("m01", []), ("01", []), ("M99", [])]:
                    with self.subTest(prefix=prefix):
                        query = select(MatrixSettlementOrder.id).where(matches_seller_sku_prefix(db, prefix))
                        self.assertEqual(db.scalars(query.order_by(MatrixSettlementOrder.id)).all(), expected)
            finally:
                db.execute(text("DROP TEMPORARY TABLE matrix_settlement_orders"))


if __name__ == "__main__":
    unittest.main()
