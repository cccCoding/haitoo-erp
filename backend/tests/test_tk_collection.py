import unittest
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import main
from app.image_files import digest
from app.database import Base, get_db
from app.models import (Company, MaterialAsset, ProductDraft, ProductTemplate, Role, TkItem,
                        TkCollectionLog, TkPicture, User)
from app.security import create_access_token
from tests.image_file_helpers import mock_image_storage

PID = '1737011286732538995'
TITLE = "Women's vacation floral print shirt,V-neck, Malaysian inventory"


def auth(token):
    return {'Authorization': 'Bearer '+token}


class CollectionTests(unittest.TestCase):
    def random_export(self, headers, settings):
        path = "/tk-collection/random-export/strategies"
        saved = self.http.post(path, headers=headers, json=dict(name="测试", settings=settings))
        if saved.status_code != 200:
            return saved
        return self.http.post(f"{path}/{saved.json()['id']}/generate", headers=headers)

    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        engine = create_engine(f'sqlite:///{tmp}/collection.sqlite', connect_args={'check_same_thread': False})
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine, autoflush=False)
        with self.db() as db:
            db.add_all([Company(id=1, name='甲', tk_collection_enabled=True),
                        Company(id=2, name='乙')])
            for i, role in enumerate([Role.SUPER_ADMIN, Role.COMPANY_ADMIN, Role.MEMBER,
                                      Role.TEAM_LEADER, Role.DESIGNER, Role.MEMBER], 1):
                db.add(User(id=i, name=f'u{i}', user_code=f'U{i}', password_hash='x', email=f'{i}@example.com',
                            company_id=None if i==1 else 2 if i==6 else 1, role=role))
            db.add_all([ProductTemplate(id=1, name='ABC', company_id=1, product_description='模板描述',
                          size_chart_url='https://example.com/chart', sku_specifications={'size': {'options':['S','M']}}),
                        ProductTemplate(id=2, name='DEF', company_id=1)])
            db.commit()
            self.headers={i:auth(create_access_token(db.get(User,i))) for i in range(1,7)}

        def override():
            with self.db() as db:
                yield db
        main.app.dependency_overrides[get_db]=override
        self.addCleanup(main.app.dependency_overrides.pop, get_db)
        self.http=TestClient(main.app)
        self.addCleanup(self.http.close)
        self.plugin=self.pair(3)
        self.download, self.upload = mock_image_storage(self)
        self.content = self.download.return_value
        self.r2 = Mock()
        self.objects = {}
        self.r2.generate_presigned_url.side_effect = lambda method, Params, ExpiresIn: Params["Key"]
        self.r2.head_object.side_effect = lambda Bucket, Key: self.objects[Key]
        def copy(**kwargs):
            source = self.objects[kwargs["CopySource"]["Key"]]
            self.assertEqual(kwargs["CopySourceIfMatch"], source["ETag"])
            self.objects[kwargs["Key"]] = dict(source, Metadata=kwargs["Metadata"])
        self.r2.copy_object.side_effect = copy
        self.enterContext(patch('app.tk_upload._storage',return_value=(self.r2,'test','https://images.example')))
        self.addCleanup(self.r2.get_object.assert_not_called)
        self.addCleanup(self.r2.put_object.assert_not_called)
        self.addCleanup(self.download.assert_not_called)
        self.addCleanup(self.upload.assert_not_called)

    def pair(self, uid):
        code=self.http.post('/tk-collection/authorize', headers=self.headers[uid]).json()['code']
        response=self.http.post('/tk-collection/pair', headers=auth(code))
        self.assertEqual(self.http.post('/tk-collection/pair', headers=auth(code)).status_code,401)
        return auth(response.json()['token'])

    def test_shop_batch_links(self):
        path, owner = '/tk-collection/batches', self.headers[3]
        shop = 'https://shop.tiktok.com/my/pdp/'
        direct = 'https://www.tiktok.com/view/product/'
        for link in (shop+'shirt', shop+'shirt/0', shop+'a/b/123',
                     shop.replace('.com/', '.com.example.org/')+PID):
            self.assertEqual(self.http.post(path, headers=owner, json={'text': link}).status_code, 400)
        links = [shop+'baju-kurung/'+PID+'?source=product_detail', shop+'123/#test',
                 direct+PID, shop+PID, shop+'shirt/123']
        key = self.http.post(path, headers=owner, json={'text': '\n'.join(links)}).json()['id']
        result = self.http.post(f'{path}/{key}/start', headers=self.plugin)
        self.assertEqual(result.json()['urls'], [direct+PID, direct+'123'])

    def test_capture_history_and_permissions(self):
        path = '/tk-collection/batches'
        owner = self.headers[3]
        first = 'https://www.tiktok.com/view/product/123'
        short = 'https://vt.tiktok.com/AbC/'
        for link in ('', 'https://vt.tiktok.com.evil.org/test/', 'https://www.tiktok.com/view/product/0'):
            self.assertEqual(self.http.post(path, headers=owner, json={'text':link}).status_code, 400)
        payload = {'text': first + '?foo=1\\n' + first + ' ' + short}
        key = self.http.post(path, headers=owner, json=payload).json()['id']
        url = path + '/' + key
        self.assertEqual(self.http.get(path, headers=self.headers[2]).json()['batches'], [])
        self.assertEqual(self.http.post(url+'/start', headers=self.pair(2)).status_code, 404)
        self.assertEqual(self.http.post(url+'/start', headers=self.plugin).json()['urls'], [first,short])
        self.assertEqual(self.http.post(url+'/start', headers=self.plugin).status_code, 409)
        self.assertEqual(self.http.post(url+'/cancel', headers=owner).status_code, 409)
        def report(index, status):
            return self.http.post(url+'/report', headers=self.plugin,
                                  json=dict(index=index,status=status,error='超时' if status=='failed' else ''))
        self.assertEqual(report(1,'saved').status_code, 409)
        self.assertEqual(report(0,'saved').status_code, 200)
        self.assertEqual(report(0,'failed').status_code, 409)
        self.assertEqual(report(1,'failed').status_code, 200)
        self.assertEqual(report(1,'saved').status_code, 409)
        row = self.http.get(path, headers=owner).json()['batches'][0]
        self.assertEqual(row['state'], 'done')
        self.assertEqual(row['items'][1]['error'], '超时')
        self.assertEqual(row['items'][1]['url'], short)
        new = self.http.post(path, headers=owner, json={'text':short}).json()['id']
        self.assertNotEqual(new, key)
        self.assertEqual(self.http.post(path+'/'+new+'/cancel', headers=owner).status_code, 200)
        self.assertEqual(self.http.post(path+'/'+new+'/start', headers=self.plugin).status_code, 409)
        self.assertEqual(len(self.http.get(path, headers=owner).json()['batches']), 2)

    def test_retry_in_original_batch(self):
        path, owner = '/tk-collection/batches', self.headers[3]
        links = [f'https://vt.tiktok.com/{i}/' for i in range(5)]
        key = self.http.post(path, headers=owner, json={'text': ' '.join(links)}).json()['id']
        retry = f'{path}/{key}/retry'

        def history():
            rows = self.http.get(path, headers=owner).json()['batches']
            self.assertEqual([r['id'] for r in rows], [key])
            return rows[0]

        def start(run):
            return self.http.post(f'{path}/{run}/start', headers=self.plugin).json()['urls']

        def report(run, index, status, error='', expected=200):
            response = self.http.post(f'{path}/{run}/report', headers=self.plugin,
                                      json=dict(index=index, status=status, error=error))
            self.assertEqual(response.status_code, expected, response.text)

        def queue(mode='failed', url=None, expected=200):
            response = self.http.post(retry, headers=owner, json=dict(mode=mode, url=url))
            self.assertEqual(response.status_code, expected, response.text)
            return response.json().get('id')

        self.assertEqual(start(key), links)
        report(key, 0, 'saved')
        report(key, 1, 'failed', '首次超时')
        report(key, 2, 'skipped')
        report(key, 3, 'failed', '解析失败')
        report(key, 4, 'stopped', '手动停止')
        self.assertEqual(self.http.post(retry, headers=self.headers[2], json={'mode':'failed'}).status_code, 404)
        queue(url=links[0], expected=409)
        run = queue(url=links[1])
        queue(expected=409)
        self.assertEqual(start(run), [links[1]])
        self.assertEqual(history()['run_id'], run)
        report(key, 0, 'saved', expected=404)
        report(run, 0, 'failed', '再次超时')
        self.assertEqual(history()['state'], 'stopped')
        run = queue()
        self.assertEqual(start(run), [links[1], links[3]])
        report(run, 0, 'saved')
        report(run, 1, 'stopped')
        self.assertEqual(history()['items'][3]['status'], 'failed')
        run = queue('pending')
        self.assertEqual(start(run), [links[4]])
        report(run, 0, 'saved')
        cancelled = queue()
        self.assertEqual(self.http.post(f'{path}/{cancelled}/cancel', headers=owner).status_code, 200)
        run = queue()
        self.assertEqual(start(run), [links[3]])
        report(run, 0, 'skipped')
        row = history()
        self.assertEqual(row['state'], 'done')
        self.assertEqual([i['status'] for i in row['items']], ['saved','saved','skipped','skipped','saved'])
        attempts = row['items'][1]['history']
        self.assertEqual([i['error'] for i in attempts], ['首次超时','再次超时'])
        self.assertTrue(all(i['at'] for i in attempts))
        queue(expected=409)

    def test_interrupted_batch_retains_unprocessed_links(self):
        from app.models import TkCaptureBatch
        from datetime import timedelta
        path = '/tk-collection/batches'
        key = self.http.post(path, headers=self.headers[3], json={'text':'https://vm.tiktok.com/a/'}).json()['id']
        url = path + '/' + key
        self.http.post(url+'/start', headers=self.plugin)
        with self.db() as db:
            db.get(TkCaptureBatch,key).updated_at = datetime.utcnow()-timedelta(minutes=6)
            db.commit()
        row = self.http.get(path, headers=self.headers[3]).json()['batches'][0]
        self.assertEqual((row['state'],row['items'][0]['status']),('interrupted','pending'))
        self.assertEqual(self.http.post(url+'/report', headers=self.plugin,
                                       json=dict(index=0,status='saved')).status_code,409)

    def body(self, pid=PID, user=3, count=6, n=1):
        pics = [dict(url=f'https://img.ibyteimg.com/{i}') for i in range(count+n-1)]
        return dict(product_id=pid, title=TITLE, gallery=pics[:count], sku=pics[count-1:])

    def capture(self, body, headers=None):
        res=self.http.post('/tk-collection/items', headers=headers or self.plugin, json=body)
        self.assertEqual(res.status_code,200,res.text)
        return res.json()

    def action(self, name, *ids, version=1, uid=2, **params):
        return self.http.post('/tk-collection/'+name, headers=self.headers[uid],
            json=dict(items=[dict(id=i,version=version) for i in ids], **params))

    def legacy_template(self, *ids, template=1):
        """构造 107 版仅关联模板的历史记录。"""
        with self.db() as db:
            for i in ids:
                item = db.get(TkItem, i)
                item.template_id = template
                item.version += 1
            db.commit()

    def post(self, path, body, uid=2):
        return self.http.post('/tk-collection/'+path, headers=self.headers[uid], json=body)

    def transfer(self, body, photo, content=None):
        pic = dict(id=body['id'],version=body['version'],picture_id=photo['id'])
        content = content or self.content + photo['url'].encode()
        sign = self.post('presign',dict(**pic,sha256=digest(content),mime='image/png',size=len(content)))
        self.assertEqual(sign.status_code,200,sign.text)
        data = sign.json()
        if 'upload_url' in data:
            self.objects[data['upload_url']] = dict(ContentLength=len(content),ContentType='image/png',
                                                    ChecksumSHA256=data['checksum'],ETag='"abc"')
        result = self.post('finish-image',dict(**pic,file_token=data.get('file_token'),
                                               upload_token=data.get('upload_token')))
        self.assertEqual(result.status_code,200,result.text)

    def convert(self, item, template=1, version=1, content=None):
        body = dict(id=item,version=version,template_id=template)
        result = self.post('template',body)
        self.assertEqual(result.status_code,200,result.text)
        body['version'] = result.json()['version']
        plan = self.post('prepare',body)
        self.assertEqual(plan.status_code,200,plan.text)
        row = plan.json()
        seen = set()
        for pic in row['gallery']+row['sku']:
            if not pic['stored'] and pic['url'] not in seen:
                self.transfer(body,pic,content)
                seen.add(pic['url'])
        return self.action('convert',item,version=body['version']).json()['items']

    def test_template_then_confirm(self):
        ids = [self.capture(self.body(pid))['id'] for pid in ('123', '456')]
        def listing(**params):
            return self.http.get('/tk-collection/items', headers=self.headers[2], params=params).json()
        self.assertEqual(listing(page_size=1, page=2)['items'][0]['id'], ids[0])
        self.assertIn('error', self.action('convert', *ids).json()['items'][0])
        self.legacy_template(*ids)
        self.assertEqual(listing(status='pending')['total'], 0)
        self.legacy_template(*ids, template=2)
        self.assertEqual(listing(status='ready', template_id=2)['total'], 2)
        self.assertIn('error', self.action('convert', *ids, version=2).json()['items'][0])
        with self.db() as db:
            self.assertEqual(db.query(ProductDraft).count(), 0)
            self.assertEqual(db.query(MaterialAsset).count(), 0)
        self.assertIn('draft_id', self.convert(ids[0], template=2, version=3)[0])
        self.assertEqual(listing(status='ready')['total'], 2)
        self.assertEqual(listing()['counts'], dict(all=2, pending=0, ready=2, converted=1))
        rows = listing(status='all')['items']
        self.assertEqual(len(rows), 2)
        self.assertEqual([row['id'] for row in rows if row['draft_id']], [ids[0]])
        self.assertEqual(listing(status='pending')['total'], 0)
        self.assertEqual(self.http.post('/tk-collection/template',headers=self.headers[2],json=dict(id=ids[0],version=4,template_id=1)).status_code, 409)
        self.assertEqual(self.action('delete', ids[0], version=3).status_code, 409)
        self.assertEqual(self.action('delete', ids[0], version=5).status_code, 200)
        with self.db() as db:
            self.assertEqual(db.query(MaterialAsset).one().template_id, 2)

    def test_delete_mixed_statuses_preserves_draft_source(self):
        pending, ready, moved = [self.capture(self.body(pid))['id'] for pid in ('123','456','789')]
        self.legacy_template(ready)
        draft_id = self.convert(moved)[0]['draft_id']
        payload = dict(items=[dict(id=pending, version=1), dict(id=ready, version=2), dict(id=moved, version=3)])
        path = '/tk-collection/delete'
        self.assertEqual(self.http.post(path, headers=self.headers[4], json=payload).status_code, 404)
        self.assertEqual(self.http.post(path, headers=self.headers[3], json=payload).status_code, 200)
        for status in ('all', 'ready', 'pending', 'converted'):
            res = self.http.get('/tk-collection/items', params=dict(status=status), headers=self.headers[2])
            self.assertEqual(res.json()['total'], 0)
        self.assertEqual(self.http.get(f'/tk-collection/items/{moved}', headers=self.headers[2]).status_code, 404)
        drafts = self.http.get('/drafts?source_type=tk_collection', headers=self.headers[2]).json()
        self.assertEqual([d['id'] for d in drafts['items']], [draft_id])
        with self.db() as db:
            self.assertEqual(db.query(TkPicture).count(), 0)
            self.assertEqual(db.query(MaterialAsset).count(), 1)
        self.assertFalse(self.capture(self.body('789'))['exists'])

    def test_delete(self):
        ids = [self.capture(self.body(pid))['id'] for pid in ('123', '456')]
        self.assertEqual(self.action('delete', *ids, uid=4).status_code, 404)
        self.legacy_template(*ids)
        self.assertEqual(self.action('delete', *ids).status_code, 409)
        self.assertEqual(self.action('delete', *ids, version=2, uid=3).status_code, 200)
        with self.db() as db:
            self.assertEqual(db.query(TkPicture).count(), 0)
            self.assertEqual(db.query(TkItem).count(), 0)
        self.assertFalse(self.capture(self.body('123'))['exists'])

    def test_concurrent_employees(self):
        other = self.pair(4)
        barrier = Barrier(2)
        def submit(params):
            barrier.wait(timeout=10)
            return self.capture(*params)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(submit, [(self.body(), self.plugin), (self.body(user=4), other)]))
        self.assertEqual(sorted(i['exists'] for i in results), [False, True])
        self.assertEqual(next(i for i in results if i['exists']), {'exists': True})
        with self.db() as db:
            self.assertEqual(db.query(TkItem).count(), 1)

    def test_collector_options_and_exact_filter(self):
        with self.db() as db:
            db.get(User,4).name='u3'
            db.commit()
        self.capture(self.body())
        self.capture(self.body('123',4),self.pair(4))
        path='/tk-collection/items?owner_id=4'
        data=self.http.get(path,headers=self.headers[2]).json()
        self.assertEqual(data['owners'],[{'id':3,'name':'u3'},{'id':4,'name':'u3'}])
        self.assertEqual([row['product_id'] for row in data['items']],['123'])
        restricted=self.http.get(path,headers=self.headers[3]).json()
        self.assertEqual(restricted['owners'],[])
        self.assertEqual(restricted['total'],0)

    def test_access(self):
        for i in (5,6):
            self.assertEqual(self.http.post('/tk-collection/authorize',headers=self.headers[i]).status_code,403)
        self.assertEqual(self.http.get('/drafts',headers=self.plugin).status_code,401)
        self.assertEqual(self.http.get('/tk-collection/items',headers=self.plugin).status_code,401)
        self.assertEqual(self.http.get('/tk-collection/items',headers=self.headers[5]).status_code,403)
        path='/admin/companies/2/tk-collection'
        self.assertEqual(self.http.put(path,headers=self.headers[2],json={'enabled':True}).status_code,403)
        self.assertTrue(self.http.put(path,headers=self.headers[1],json={'enabled':True}).json()['enabled'])
        item=self.capture(self.body())
        other=self.pair(4)
        self.assertEqual(self.capture(self.body(user=4),other),{'exists':True})
        self.assertEqual(self.http.get('/tk-collection/items/'+str(item['id']),headers=self.headers[4]).status_code,404)
        self.assertFalse(self.capture(self.body(user=6),self.pair(6))['exists'])
        self.http.put('/admin/companies/1/tk-collection',headers=self.headers[1],json={'enabled':False})
        self.assertEqual(self.http.get('/tk-collection/items',headers=self.headers[2]).status_code,403)
        self.assertEqual(self.http.get('/tk-collection/check?product_id='+PID,headers=other).status_code,401)
        with self.db() as db:
            self.assertEqual(db.query(TkCollectionLog).count(),2)
            self.assertEqual(db.query(TkItem).count(),2)

    def test_draft_source_filter(self):
        item = self.capture(self.body())
        draft_id = self.convert(item['id'])[0]['draft_id']
        with self.db() as db:
            db.add(ProductDraft(company_id=1, created_by=3, title=TITLE, workflow_stage='published'))
            db.commit()

        def drafts(uid=2, **params):
            return self.http.get('/drafts', headers=self.headers[uid], params=params)

        self.assertEqual(drafts().json()['total'], 2)
        result = drafts(source_type='tk_collection', creator_id=3, template_id=1, page_size=1).json()
        self.assertEqual([d['id'] for d in result['items']], [draft_id])
        self.assertEqual(result['tab_counts']['all'], 1)
        self.assertEqual(result['tab_counts']['published'], 0)
        self.assertEqual(drafts(4, source_type='tk_collection').json()['total'], 0)
        other = drafts(3, source_type='other').json()
        self.assertEqual(other['total'], 1)
        self.assertEqual(other['tab_counts']['published'], 1)
        with self.db() as db:
            db.get(Company, 1).tk_collection_enabled = False
            db.commit()
        for source in ('tk_collection', 'other'):
            self.assertEqual(drafts(source_type=source).status_code, 403)
        self.assertEqual(drafts().json()['total'], 2)

    def test_draft_reuse(self):
        first=self.capture(self.body())
        self.assertEqual((first['gallery'],first['sku']),(6,1))
        self.assertEqual(self.convert(first['id'])[0]['draft_id'],1)
        self.assertIn('error', self.action('convert', first['id'], version=3).json()['items'][0])
        second=self.capture(self.body('111'))
        self.convert(second['id'])
        third=self.capture(self.body('112'))
        self.convert(third['id'],template=2)
        fourth=self.capture(self.body('113',4),self.pair(4))
        with self.db() as db:
            db.get(User,4).user_code = None
            db.commit()
        self.convert(fourth['id'])
        with self.db() as db:
            self.assertEqual(db.query(MaterialAsset).count(),2)
            self.assertEqual(db.get(ProductDraft,4).sku_items,db.get(ProductDraft,1).sku_items)
            self.assertEqual(db.get(ProductDraft,4).created_by,4)
            self.assertEqual(db.get(MaterialAsset,1).claimed_by,3)
            draft=db.get(ProductDraft,1)
            self.assertEqual(draft.created_by,3)
            self.assertEqual((draft.workflow_stage,draft.product_description,draft.size_chart_url),
                             ('pending','模板描述','https://example.com/chart'))
            self.assertEqual(main.draft_working_images(draft),main.draft_confirmed_images(draft))
            self.assertEqual(len(draft.image_urls),6)
            self.assertEqual(draft.sku_items[0]['image_url'], draft.image_urls[-1])
            self.assertEqual(draft.sku_items,db.get(ProductDraft,2).sku_items)
            self.assertTrue(draft.sku_items[0]['sku'].startswith('ABCU3'))
            self.assertEqual(db.get(MaterialAsset,1).usage_status,'used')
        data=self.http.get('/drafts?draft_id=1',headers=self.headers[2]).json()
        self.assertEqual([i['id'] for i in data['items']],[1])
        self.assertEqual(self.http.get('/tk-collection/items?status=converted&owner=u3',
                        headers=self.headers[2]).json()['total'],3)

        filtered = self.http.get('/tk-collection/items?status=converted&template_id=2',
                                 headers=self.headers[2]).json()
        self.assertEqual(filtered['total'], 1)
        self.assertEqual(filtered['counts']['all'], 4)
        self.assertEqual(filtered['items'][0]['id'], third['id'])
        self.assertEqual(self.http.get('/tk-collection/items?status=all&template_id=2',
                                      headers=self.headers[2]).json()['total'], 4)

    def test_legacy_gallery_trim_on_convert(self):
        body = self.body(count=10, n=12)
        body['gallery'].insert(1, body['gallery'][0])
        item = self.capture(body)
        self.assertEqual((item['gallery'], item['sku']), (9, 12))
        with self.db() as db:
            extra = TkPicture(item_id=item['id'], kind='gallery', label='', position=9,
                              source_url='https://img.ibyteimg.com/extra')
            db.add(extra)
            db.flush()
            extra_id = extra.id
            db.commit()
        row = self.http.get('/tk-collection/items', headers=self.headers[3]).json()['items'][0]
        self.assertEqual([p['url'] for p in row['gallery']], [p['url'] for p in body['gallery'][1:10]])
        from tests.image_file_helpers import index_urls
        with self.db() as db:
            pics = db.query(TkPicture).filter_by(item_id=item['id']).all()
            files = index_urls(db,1,[p.source_url for p in pics])
            by_url = {f.url: f for f in files}
            for pic in pics:
                if pic.id!=extra_id:
                    pic.file_id = by_url[pic.source_url].id
                    pic.source_url = None
            db.commit()
        self.legacy_template(item['id'])
        res = self.http.post('/tk-collection/template',headers=self.headers[2],
                             json=dict(id=item['id'],version=2,template_id=1))
        self.assertEqual(res.status_code,200,res.text)
        draft = self.action('convert',item['id'],version=3).json()['items'][0]['draft_id']
        with self.db() as db:
            self.assertIsNone(db.get(TkPicture, extra_id).position)
            self.assertEqual(len(db.get(ProductDraft, draft).image_urls), 9)
            self.assertEqual(len(db.get(ProductDraft, draft).sku_items), 12)

    def test_large_batch_and_edit(self):
        item=self.capture(self.body('1736936765741171827',count=10,n=25))
        other=self.capture(self.body('1737091471569093747',count=9,n=7))
        self.legacy_template(item['id'])
        self.assertIn('draft_id',self.convert(other['id'])[0])
        url='/tk-collection/items/'+str(item['id'])
        row=self.http.get(url,headers=self.headers[3]).json()
        self.assertEqual(len(row['sku']),25)
        edit=dict(version=2,title=TITLE+' edited',sku=[p['id'] for p in row['sku']],
                  gallery=[p['id'] for p in reversed(row['gallery'][1:])])
        self.assertEqual(self.http.patch(url,headers=self.headers[3],json=edit).status_code,200)
        self.assertEqual(self.http.patch(url,headers=self.headers[3],json=edit).status_code,409)
        draft=self.convert(item['id'], version=3)[0]['draft_id']
        with self.db() as db:
            self.assertEqual(len(db.get(ProductDraft,draft).sku_items),25)
            self.assertEqual(db.get(ProductDraft,draft).image_urls[0],
                             self.http.get(url,headers=self.headers[3]).json()['gallery'][0]['url'])
            self.assertEqual(len(db.get(ProductDraft,draft).image_urls),8)

    def test_image_workflow_and_dispatch(self):
        item = self.capture(self.body())
        did = self.convert(item['id'])[0]['draft_id']
        headers = self.headers[3]
        res = self.http.post('/drafts/dispatch', headers=headers,
                             json={'draft_ids': [did], 'target_stage': 'carousel_pending'})
        self.assertEqual(res.status_code, 200, res.text)
        workspace = self.http.get(f'/drafts/{did}/image-workspace', headers=headers).json()
        pictures = workspace['carousel_items']
        self.assertEqual(len(pictures), 6)
        ordered = [{'result_url': p['image_url'], 'sku': p['sku']} for p in reversed(pictures)]
        res = self.http.post(f'/drafts/{did}/images/confirm', headers=headers,
                             json={'image_items': ordered, 'next_stage': 'ready_to_publish'})
        self.assertEqual(res.status_code, 200, res.text)
        with self.db() as db:
            draft = db.get(ProductDraft, did)
            self.assertEqual(draft.workflow_stage, 'ready_to_publish')
            self.assertEqual(draft.image_urls[0], pictures[-1]['image_url'])
            self.assertEqual(len(draft.sku_items), 1)

    def test_reject_partial_and_rollback(self):
        bad=self.body()
        bad['sku']=[]
        self.assertEqual(self.http.post('/tk-collection/items',json=bad,headers=self.plugin).status_code,422)

        item=self.capture(self.body(n=2))
        with patch('app.tk_collection.create_material',side_effect=main.HTTPException(400,'失败')):
            self.assertIn('error',self.convert(item['id'])[0])
        with self.db() as db:
            self.assertEqual(db.query(MaterialAsset).count(),0)
            self.assertEqual(db.query(ProductDraft).count(),0)
            self.assertTrue(db.get(TkItem,item['id']).prepared['temporary_skus'])
        count=self.r2.copy_object.call_count
        self.assertIn('draft_id', self.action('convert',item['id'],version=2).json()['items'][0])
        self.assertEqual(self.r2.copy_object.call_count,count)

    def test_capture_and_revoke(self):
        item = self.capture(self.body(count=1))['id']
        body = dict(id=item,version=1,template_id=1)
        self.assertEqual(self.post('prepare',body,uid=4).status_code,404)
        self.assertEqual(self.post('template',body).status_code,200)
        self.r2.generate_presigned_url.assert_not_called()
        self.http.delete('/tk-collection/session',headers=self.plugin)
        self.assertEqual(self.http.get('/tk-collection/check?product_id='+PID,headers=self.plugin).status_code,401)

    def test_partial_transfer_and_resume(self):
        item = self.capture(self.body(count=3))['id']
        path = f'/tk-collection/items/{item}'
        row = self.http.get(path, headers=self.headers[3]).json()
        edit = dict(version=1, title=TITLE+' edited', sku=[row['sku'][0]['id']],
                    gallery=[p['id'] for p in reversed(row['gallery'][1:])])
        self.assertEqual(self.http.patch(path,headers=self.headers[3],json=edit).status_code,200)
        self.legacy_template(item)
        body=dict(id=item,version=3,template_id=1)
        body['version'] = self.post('template',body).json()['version']
        self.transfer(body,row['sku'][0])
        self.assertIn('error',self.action('convert',item,version=4).json()['items'][0])
        row = self.post('prepare',body).json()
        self.assertEqual(row['completed'],2)
        self.assertEqual(row['title'],edit['title'])
        self.assertEqual(row['template_id'],1)
        self.assertEqual([p['id'] for p in row['gallery']],edit['gallery'])
        self.transfer(body,next(pic for pic in row['gallery'] if not pic['stored']))
        self.assertIn('draft_id',self.action('convert',item,version=row['version']).json()['items'][0])
        self.assertEqual(self.r2.copy_object.call_count,2)

    def test_invalid_source(self):
        body = self.body(count=1)
        for url in ('http://img.ibyteimg.com/a','https://foo.tiktokcdn.com.example.org/a',
                    'https://foo.ibyteimg.com@localhost/a','https://127.0.0.1/a'):
            body['gallery'][0]['url'] = url
            self.assertEqual(self.http.post('/tk-collection/items',headers=self.plugin,json=body).status_code,422)

    def test_identical_content_at_different_urls(self):
        body = self.body(count=2, n=2)
        item = self.capture(body)['id']
        draft = self.convert(item,content=self.content)[0]['draft_id']
        with self.db() as db:
            self.assertEqual(db.query(MaterialAsset).count(),1)
            result = db.get(ProductDraft,draft)
            self.assertEqual(len(result.sku_items),1)
            self.assertEqual(result.image_urls,[result.sku_items[0]['image_url']])

    def test_existing_files_need_no_transfer(self):
        from tests.image_file_helpers import index_urls
        with self.db() as db:
            file = index_urls(db,1,['https://images.example/old'])[0]
            item = TkItem(company_id=1, owner_id=3, product_id=PID, title=TITLE, original_title=TITLE)
            db.add(item)
            db.flush()
            item_id = item.id
            db.add_all([TkPicture(item_id=item_id,kind=k,file_id=file.id,label='',position=0)
                        for k in ('sku','gallery')])
            db.commit()
        self.assertIn('draft_id',self.convert(item_id)[0])
        self.download.assert_not_called()
        self.upload.assert_not_called()

    def seed_random_items(self, count):
        from tests.image_file_helpers import index_urls
        from app.tk_collection import template_snapshot
        with self.db() as db:
            template = db.get(ProductTemplate, 1)
            template.package_weight, template.package_length = 0.3, 25
            template.package_width, template.package_height = 18, 3
            image = index_urls(db, 1, ["https://example.com/product"])[0]
            snapshot = template_snapshot(template)
            for start in range(1, count + 1, 500):
                ids = range(start, min(count + 1, start + 500))
                db.execute(TkItem.__table__.insert(), [
                    dict(id=i, company_id=1, owner_id=3, product_id=str(i), original_title=TITLE,
                         title=f"{TITLE} {i}", template_id=1,
                         prepared=dict(template=snapshot, description=TITLE, size_chart_url=None,
                                       skus={str(i*2): f"SKU{i}"})) for i in ids])
                db.execute(TkPicture.__table__.insert(), [
                    dict(id=i*2-j, item_id=i, file_id=image.id, kind=kind, position=0, label="pic")
                    for i in ids for j, kind in enumerate(["sku", "gallery"])])
            db.commit()

    def test_legacy_official_sku_unchanged_on_move(self):
        self.seed_random_items(1)
        with patch("app.tk_collection.create_material") as create:
            draft_id = self.action("convert", 1, version=1).json()["items"][0]["draft_id"]
            create.assert_not_called()
        with self.db() as db:
            self.assertEqual(db.get(ProductDraft, draft_id).sku_items[0]["sku"], "SKU1")

    def test_move_preserves_edits_and_replaces_temporary_skus(self):
        item = self.capture(self.body(count=1, n=2))["id"]
        row = self.post("template", dict(id=item, version=1, template_id=1)).json()
        self.assertEqual(len({p["sku"] for p in row["sku"]}), 2)
        self.assertEqual(row["completed"], 0)
        path = f"/tk-collection/items/{item}"
        edit = dict(version=2, title=TITLE, description="edited before transfer",
                    gallery=[row["gallery"][0]["id"]], sku=[p["id"] for p in reversed(row["sku"])])
        self.assertEqual(self.http.patch(path, headers=self.headers[3], json=edit).status_code, 200)
        for pic in row["sku"]:
            self.transfer(dict(id=item, version=3), pic)
        with self.db() as db:
            self.assertEqual(db.query(MaterialAsset).count(), 0)
        draft_id = self.action("convert", item, version=3).json()["items"][0]["draft_id"]
        updated = self.http.get(path, headers=self.headers[3]).json()
        self.assertFalse(updated["temporary_skus"])
        self.assertEqual([p["id"] for p in updated["sku"]], edit["sku"])
        with self.db() as db:
            draft = db.get(ProductDraft, draft_id)
            self.assertEqual(draft.product_description, edit["description"])
            codes = [p["sku"] for p in draft.sku_items]
            self.assertEqual(codes, [p["sku"] for p in updated["sku"]])
            self.assertEqual(set(codes), {a.sku for a in db.query(MaterialAsset)})

    def test_random_candidates_scope_and_sampling(self):
        from app.tk_collection import random_candidates
        from app.schemas import RandomExportSummary
        from sqlalchemy import event
        self.seed_random_items(1000)
        with self.db() as db:
            db.get(TkItem, 2).title = "  " + TITLE.upper() + "    1 "
            db.get(TkItem, 3).prepared = None
            db.get(TkItem, 4).title = "short"
            db.get(TkItem, 5).owner_id = 4
            db.get(TkItem, 6).product_id = "deleted:6"
            db.get(TkItem, 7).template_id = 2
            db.get(TkItem, 8).company_id = 2
            db.get(TkItem, 9).prepared = dict(db.get(TkItem, 9).prepared, description="")
            db.get(TkPicture, 20).file_id = None
            db.add(ProductTemplate(id=3, name="foreign", company_id=2))
            db.commit()
            calls = []
            event.listen(db.bind, "before_cursor_execute", lambda *args: calls.append(1))
            query = RandomExportSummary(template_id=1, platform="tiktok")
            candidates, excluded = random_candidates(db, db.get(User, 3), query)
            self.assertLess(len(calls), 25)
            self.assertEqual(len(candidates), 992)
            self.assertNotIn("duplicate_title", excluded)
            self.assertEqual(excluded["invalid_title"], 1)
            self.assertEqual(excluded["unprepared"], 2)
            self.assertEqual(excluded["invalid_product"], 1)
            self.assertEqual(len({i for i, _ in candidates} & {1, 2}), 2)
            self.assertIn((1000, 1), candidates)
        path = "/tk-collection/random-export/"
        def summary(uid, template_id):
            return self.http.post(path+"summary", headers=self.headers[uid],
                                  json=dict(template_id=template_id, platform="tiktok"))
        self.assertEqual(summary(2, 1).json()["available"], 993)
        self.assertEqual(summary(4, 1).json()["total"], 1)
        self.assertEqual(summary(2, 3).status_code, 404)
        self.assertEqual(summary(6, 1).status_code, 403)
        with patch("app.main.generate_tiktok_export", return_value={}) as generate:
            response = self.random_export(self.headers[3], dict(
                template_id=1, count=100, category_catalog_id=1, category="category", default_price=12))
            self.assertEqual(response.status_code, 404)
            generate.assert_not_called()
        with patch("app.tk_collection.random_requires_chart", return_value=False), \
             patch("app.main.generate_tiktok_export", return_value={}) as generate:
            response = self.random_export(self.headers[3], dict(
                template_id=1, count=100, category_catalog_id=1, category="category", default_price=12))
            self.assertEqual(response.status_code, 200)
            ids = generate.call_args.args[0].draft_ids
            self.assertEqual(len(set(ids)), 100)
            self.assertTrue(set(ids).isdisjoint(range(3, 11)))

    def test_random_title_collisions_and_lengths(self):
        from types import SimpleNamespace
        for limit in (120, 255):
            title = "Summer Cotton Shirt " + "x" * (limit - 20)
            reserved = title[:-5] + " - 02"
            rows = [SimpleNamespace(title=t) for t in [title, title, reserved, title.upper(), title[:-1]+"Y", title[:-1]+"Y"]]
            main.number_random_titles(rows, shopee=limit == 120)
            self.assertEqual(rows[0].title, title)
            self.assertEqual(rows[2].title, reserved)
            self.assertEqual(rows[1].title, title[:-5]+" - 03")
            self.assertEqual(len({main.normalized_tiktok_product_name(r.title) for r in rows}), len(rows))
            self.assertTrue(all(len(r.title) <= limit for r in rows))
        rows = [SimpleNamespace(title=TITLE) for _ in range(100)]
        main.number_random_titles(rows, shopee=False)
        self.assertEqual(rows[-1].title, TITLE+" - 100")

    def test_random_export_numbers_only_in_workbook(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from app.models import TiktokCategoryCatalog
        from app.tiktok_export import listing_options, TEMPLATE_PATH
        from app.shopee_export import parse_listing_options
        from tests.test_shopee_export import shopee_template_bytes
        from tests.image_file_helpers import index_urls
        self.seed_random_items(3)
        with self.db() as db:
            chart = db.get(ProductTemplate, 1).size_chart_url
            index_urls(db, 1, [chart])
            for item in db.query(TkItem):
                item.title = TITLE
                item.prepared = dict(item.prepared, size_chart_url=chart)
            shopee = shopee_template_bytes()
            for i, typ, content, options in [(1, 'tiktok_local', TEMPLATE_PATH.read_bytes(), listing_options()),
                    (2, 'shopee_basic', shopee, parse_listing_options(shopee,'shopee_basic'))]:
                db.add(TiktokCategoryCatalog(id=i, company_id=1, name=typ, source_filename='cat.xlsx',
                       template_version='v1', template_type=typ, template_blob=content, parsed_options=options, created_by=2))
            db.commit()
        for platform, fields in [
            ("tiktok", dict(category_catalog_id=1, category="女士上装/女士衬衫", attributes={"product_property/100198":"花朵"})),
            ("shopee", dict(category_catalog_id=2, category_id="100350", shipping_channels=["channel_id.2000"])),
        ]:
            headers = self.headers[3]
            summary = self.http.post("/tk-collection/random-export/summary", headers=headers,
                                     json=dict(template_id=1, platform=platform))
            self.assertEqual(summary.json()["available"], 3)
            response = self.random_export(headers, dict(template_id=1, count=3, default_price=10, **fields))
            self.assertEqual(response.status_code, 200, response.content[:300])
            sheet = load_workbook(BytesIO(response.content))["Template"]
            for row, title in [(7, TITLE), (9, TITLE+" - 02"), (11, TITLE+" - 03")]:
                self.assertIn(title, [cell.value for cell in sheet[row]])
            manual = self.http.post("/tk-collection/export-"+platform, headers=headers,
                                    json=dict(draft_ids=[1,2,3], collection_versions=[1,1,1], default_price=10, **fields))
            self.assertEqual(manual.status_code, 400)
            self.assertIn("商品名称必须不同", manual.json()["detail"])
        with self.db() as db:
            self.assertEqual(db.query(TkItem).filter_by(title=TITLE, version=1).count(), 3)

    def test_prepare_export_and_link(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from app.models import TiktokCategoryCatalog
        from app.tiktok_export import listing_options, TEMPLATE_PATH
        from app.shopee_export import parse_listing_options
        from tests.test_shopee_export import shopee_template_bytes
        from tests.image_file_helpers import index_urls
        from app.image_files import digest
        headers = self.headers[2]
        item = self.capture(self.body(count=1))["id"]
        body = dict(id=item, version=1, template_id=1)

        def post(path, payload):
            return self.http.post('/tk-collection/'+path, headers=headers, json=payload)
        with self.db() as db:
            template = db.get(ProductTemplate, 1)
            template.package_weight, template.package_length = 0.3, 25
            template.package_width, template.package_height = 18, 3
            template.product_description = "A long product description for both platforms."
            shopee = shopee_template_bytes()
            for i, typ, content, options in [(1, 'tiktok_local', TEMPLATE_PATH.read_bytes(), listing_options()),
                    (2, 'shopee_basic', shopee, parse_listing_options(shopee,'shopee_basic'))]:
                db.add(TiktokCategoryCatalog(id=i, company_id=1, name=typ, source_filename='cat.xlsx',
                       template_version='v1', template_type=typ, template_blob=content, parsed_options=options, created_by=2))
            url = 'https://example.com/product'
            index_urls(db, 1, [url, template.size_chart_url])
        prepared = post('template',body)
        self.assertEqual(prepared.status_code,200,prepared.text)
        self.assertTrue(prepared.json()['prepared'])
        sku = prepared.json()['sku'][0]['sku']
        self.assertTrue(sku.startswith("ABCU3"))
        self.assertEqual(post('template',body).status_code,409)
        random_base = dict(template_id=1, count=1, default_price=10)
        random_tk = dict(**random_base, category_catalog_id=1, category="女士上装/女士衬衫",
                         attributes={"product_property/100198": "花朵"})
        summary = dict(template_id=1, platform="tiktok")
        self.assertEqual(post("random-export/summary", summary).json()["available"], 1)
        path = "/tk-collection/random-export/strategies"
        self.assertEqual(post("random-export/tiktok", random_tk).status_code, 404)
        config = dict(name="女装", settings=random_tk)
        saved = self.http.post(path, headers=headers, json=config).json()
        url = f"{path}/{saved['id']}"
        other = self.headers[4]
        self.assertEqual(self.http.get(path, headers=other).json(), [])
        self.assertEqual(self.http.post(url+"/generate", headers=other).status_code, 404)
        self.assertEqual(self.http.put(url, headers=other, json=config).status_code, 404)
        self.assertEqual(self.http.delete(url, headers=other).status_code, 404)
        config["name"] = "日常"
        self.assertEqual(self.http.put(url, headers=headers, json=config).json()["name"], "日常")
        self.assertEqual(self.http.get(path, headers=headers).json()[0]["name"], "日常")
        for _ in range(2):
            res = self.http.post(url+"/generate", headers=headers)
            self.assertEqual(res.status_code, 200, res.content[:300])
            self.assertIn(sku+"-S", [c.value for c in load_workbook(BytesIO(res.content))["Template"][7]])
        self.assertEqual(self.http.delete(url, headers=headers).status_code, 200)
        self.assertEqual(self.http.post(url+"/generate", headers=headers).status_code, 404)
        for count, status in [(0, 422), (1.5, 422), (101, 422), (2, 409)]:
            self.assertEqual(self.random_export(headers, dict(random_tk, count=count)).status_code, status)
        self.assertEqual(self.random_export(headers, dict(random_tk, draft_ids=[item])).status_code, 422)
        self.assertEqual(self.random_export(self.headers[4], random_tk).status_code, 409)
        with self.db() as db:
            self.assertEqual(db.query(ProductDraft).count(),0)
            db.get(ProductTemplate,1).sku_specifications = {}
            db.commit()
        self.assertEqual(post("random-export/summary", summary).json()["excluded"]["template_mismatch"], 1)
        common = dict(draft_ids=[item],collection_versions=[2],default_price=10)
        tk = dict(**common,category_catalog_id=1,category="女士上装/女士衬衫",attributes={"product_property/100198":"花朵"})
        res = self.http.post('/tk-collection/export-tiktok',headers=headers,json=tk)
        self.assertEqual(res.status_code,200,res.content[:300])
        sheet = load_workbook(BytesIO(res.content))['Template']
        self.assertIn(sku+'-S',[c.value for c in sheet[7]])
        self.assertEqual(self.http.post('/tk-collection/export-tiktok',headers=self.headers[4],json=tk).status_code,404)
        self.assertIn(self.body(count=1)['gallery'][0]['url'],[c.value for c in sheet[7]])
        shopee = dict(**common,category_catalog_id=2,category_id="100350",shipping_channels=["channel_id.2000"])
        self.assertEqual(post('export-shopee',shopee).status_code,200)
        with self.db() as db:
            self.assertEqual(db.query(MaterialAsset).count(),0)
        self.r2.generate_presigned_url.assert_not_called()
        self.assertTrue(prepared.json()['temporary_skus'])
        self.assertIn('error',self.action('convert',item,version=2).json()['items'][0])
        pic = dict(id=item,version=2,picture_id=prepared.json()['sku'][0]['id'])
        sign = post('presign',dict(**pic,sha256=digest('https://example.com/product'),mime="image/png",size=100)).json()
        self.assertEqual(post('finish-image',dict(**pic,file_token=sign['file_token'])).status_code,200)
        linked = self.action('convert',item,version=2).json()['items'][0]['draft_id']
        self.assertEqual(linked,item)
        self.assertEqual(self.http.post('/tk-collection/export-tiktok',headers=headers,json=tk).status_code,409)
        sh = dict(**common,category_catalog_id=2,category_id="100350",shipping_channels=["channel_id.2000"])
        sh['collection_versions']=[3]
        res = self.http.post('/tk-collection/export-shopee',headers=headers,json=sh)
        self.assertEqual(res.status_code,200,res.content[:300])
        self.assertEqual(load_workbook(BytesIO(res.content))['Template']['D7'].value,'TK1')
        self.assertIn('error',self.action('convert',item,version=3).json()['items'][0])
        self.assertEqual(self.http.get('/tk-collection/items?status=ready&linked=true',headers=headers).json()['total'],1)
        with self.db() as db:
            db.get(ProductTemplate, 1).sku_specifications = {"size": {"options": ["S", "M"]}}
            db.commit()
        res = self.random_export(headers, dict(**random_base, category_catalog_id=2,
                   category_id="100350", shipping_channels=["channel_id.2000"]))
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(load_workbook(BytesIO(res.content))["Template"]["D7"].value, "TK1")
        row=prepared.json()
        edit=dict(title=TITLE+' new',version=3,description="edited",sku=[pic['picture_id']],gallery=[row['gallery'][0]['id']])
        self.assertEqual(self.http.patch(f'/tk-collection/items/{item}',json=edit,headers=headers).status_code,200)
        changed=post('template',dict(id=item,version=4,template_id=2)).json()
        self.assertTrue(changed['sku'][0]['sku'].startswith("DEFU3"))
        with self.db() as db:
            draft=db.get(ProductDraft,linked)
            self.assertEqual((draft.title,draft.workflow_stage,draft.export_count),(TITLE,'pending',0))
            self.assertEqual(draft.sku_items[0]['sku'],db.query(MaterialAsset).one().sku)
            self.assertNotEqual(draft.sku_items[0]['sku'],sku)
            self.assertEqual(db.get(TkItem,item).draft_id,linked)
        self.download.assert_not_called()
        self.upload.assert_not_called()

    def test_signed_upload_scope_and_integrity(self):
        from app.models import ImageFile
        from app.storage import _r2_client
        from urllib.parse import parse_qs, urlparse
        item = self.capture(self.body(count=2))["id"]
        body = dict(id=item,version=1,template_id=1)
        body['version'] = self.post('template',body).json()['version']
        pictures = self.post('prepare',body).json()['gallery']
        pic = dict(id=item,version=2,picture_id=pictures[0]['id'])
        info = dict(**pic,sha256=digest(self.content),mime='image/png',size=len(self.content))
        client = _r2_client('https://r2.invalid','test','test')
        with patch('app.tk_upload._storage',return_value=(client,'test','https://images.example')):
            data = self.post('presign',info).json()
            headers = parse_qs(urlparse(data['upload_url']).query)['X-Amz-SignedHeaders'][0].split(';')
            self.assertTrue({'content-type','content-length','x-amz-checksum-sha256'}<=set(headers))
        sign = self.post('presign',info).json()
        finish = dict(**pic,upload_token=sign['upload_token'])
        self.assertEqual(self.post('finish-image',dict(finish,picture_id=pictures[1]['id'])).status_code,400)
        self.assertEqual(self.post('finish-image',finish,uid=3).status_code,400)
        self.r2.head_object.assert_not_called()
        meta = dict(ContentLength=info['size'],ContentType='image/png',ETag='"v1"',ChecksumSHA256=sign['checksum'])
        for bad in [dict(ContentLength=1),dict(ContentType='text/plain'),dict(ChecksumSHA256='bad'),dict(ETag=None)]:
            self.objects[sign['upload_url']] = dict(meta,**bad)
            self.assertEqual(self.post('finish-image',finish).status_code,400)
        self.r2.copy_object.assert_not_called()
        with self.db() as db:
            self.assertEqual(db.query(ImageFile).count(),0)
        self.objects[sign['upload_url']] = meta
        self.assertEqual(self.post('finish-image',finish).status_code,200)
        self.assertEqual(self.post('finish-image',finish).status_code,409)
        self.assertEqual(self.post('prepare',body).json()['completed'],1)
        self.assertTrue(self.r2.copy_object.call_args.kwargs['Key'].startswith('images/company/1/tk/'))

    def test_upgrade_preserves_old_collection(self):
        from alembic import command
        from app.schema_version import alembic_config
        linked = self.capture(self.body())['id']
        draft = self.convert(linked)[0]['draft_id']
        partial = self.capture(self.body('123'))['id']
        self.post('template',dict(id=partial,version=1,template_id=1))
        body=dict(id=partial,version=2,template_id=1)
        self.transfer(body,self.post('prepare',body).json()['gallery'][0])
        with self.db() as db:
            queued=db.get(TkItem,partial)
            queued.prepared = None
            queued.move_by,queued.move_due=2,datetime.utcnow()
            db.commit()
        with self.db() as db:
            engine = db.get_bind()
            sku = db.get(ProductDraft,draft).sku_items[0]['sku']
        with engine.begin() as connection:
            config = alembic_config(connection)
            command.stamp(config,'head')
            command.downgrade(config,'20261216_107')
            command.upgrade(config,'head')
        with self.db() as db:
            old = db.get(TkItem,linked)
            self.assertEqual(old.draft_id,draft)
            self.assertEqual(list(old.prepared['skus'].values()),[sku])
            self.assertEqual(old.prepared['template']['sku_specifications']['size']['options'],['S','M'])
            self.assertEqual(db.get(TkItem,partial).template_id,1)
            self.assertIsNone(db.get(TkItem,partial).prepared)
            self.assertIsNone(db.get(TkItem,partial).move_by)
            self.assertIsNone(db.get(TkItem,partial).move_due)
            self.assertEqual(db.get(TkItem,partial).version,3)
        self.assertEqual(self.post('prepare',body).status_code,409)
        self.assertEqual(self.http.get(f'/tk-collection/items/{partial}',headers=self.headers[2]).json()['completed'],1)
        self.assertIn('draft_id',self.convert(partial,version=3)[0])
