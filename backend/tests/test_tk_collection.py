import unittest
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import main
from app.image_download import ImageDownloadError
from app.database import Base, get_db
from app.tk_collection_worker import process_next, claim
from app.models import (Company, MaterialAsset, ProductDraft, ProductTemplate, Role, TkItem,
                        TkCollectionLog, TkPicture, User)
from app.security import create_access_token
from tests.image_file_helpers import mock_image_storage

PID = '1737011286732538995'
TITLE = "Women's vacation floral print shirt,V-neck, Malaysian inventory"


def auth(token):
    return {'Authorization': 'Bearer '+token}


class CollectionTests(unittest.TestCase):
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
        download, self.upload = mock_image_storage(self)
        self.content = download.return_value
        self.download = self.enterContext(patch("app.tk_collection_worker.download_image"))
        async def content(url):
            return download.return_value + url.split("?")[0].encode()
        self.download.side_effect = content

    def pair(self, uid):
        code=self.http.post('/tk-collection/authorize', headers=self.headers[uid]).json()['code']
        response=self.http.post('/tk-collection/pair', headers=auth(code))
        self.assertEqual(self.http.post('/tk-collection/pair', headers=auth(code)).status_code,401)
        return auth(response.json()['token'])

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

    def convert(self, *ids, template=1, version=1):
        self.assertEqual(self.action('template', *ids, template_id=template, version=version).status_code, 200)
        return self.move(*ids, version=version+1)

    def move(self, *ids, version):
        results = self.action('convert', *ids, version=version).json()['items']
        while process_next(self.db):
            pass
        with self.db() as db:
            for result in results:
                if result.get('queued'):
                    item = db.get(TkItem, result['id'])
                    if item.move_error:
                        result['error'] = item.move_error
                    else:
                        result['draft_id'] = item.draft_id
        return results

    def test_template_then_confirm(self):
        ids = [self.capture(self.body(pid))['id'] for pid in ('123', '456')]
        def listing(**params):
            return self.http.get('/tk-collection/items', headers=self.headers[2], params=params).json()
        self.assertEqual(listing(page_size=1, page=2)['items'][0]['id'], ids[0])
        self.assertIn('error', self.action('convert', *ids).json()['items'][0])
        self.assertEqual(self.action('template', *ids, template_id=1).status_code, 200)
        self.assertEqual(listing(status='pending')['total'], 0)
        self.assertEqual(self.action('template', *ids, template_id=2, version=2).status_code, 200)
        self.assertEqual(listing(status='ready', template_id=2)['total'], 2)
        self.assertIn('error', self.action('convert', *ids, version=2).json()['items'][0])
        with self.db() as db:
            self.assertEqual(db.query(ProductDraft).count(), 0)
            self.assertEqual(db.query(MaterialAsset).count(), 0)
        self.assertIn('draft_id', self.move(ids[0], version=3)[0])
        self.assertEqual(listing(status='ready')['total'], 1)
        self.assertEqual(listing()['counts'], dict(all=2, pending=0, ready=1, converted=1, moving=0))
        rows = listing(status='all')['items']
        self.assertEqual(len(rows), 2)
        self.assertEqual([row['id'] for row in rows if row['draft_id']], [ids[0]])
        self.assertEqual(listing(status='pending')['total'], 0)
        self.assertEqual(self.action('template', ids[0], version=4, template_id=1).status_code, 409)
        self.assertEqual(self.action('delete', ids[0], version=3).status_code, 409)
        self.assertEqual(self.action('delete', ids[0], version=5).status_code, 200)
        with self.db() as db:
            self.assertEqual(db.query(MaterialAsset).one().template_id, 2)

    def test_delete_mixed_statuses_preserves_draft_source(self):
        pending, ready, moved = [self.capture(self.body(pid))['id'] for pid in ('123','456','789')]
        self.assertEqual(self.action('template', ready, template_id=1).status_code, 200)
        draft_id = self.convert(moved)[0]['draft_id']
        payload = dict(items=[dict(id=pending, version=1), dict(id=ready, version=2), dict(id=moved, version=4)])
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
        self.assertEqual(self.action('template', *ids, template_id=1).status_code, 200)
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
        draft = self.convert(item['id'])[0]['draft_id']
        with self.db() as db:
            self.assertIsNone(db.get(TkPicture, extra_id).position)
            self.assertEqual(len(db.get(ProductDraft, draft).image_urls), 9)
            self.assertEqual(len(db.get(ProductDraft, draft).sku_items), 12)

    def test_large_batch_and_edit(self):
        item=self.capture(dict(self.body('1736936765741171827',count=10,n=25),title='short'))
        other=self.capture(self.body('1737091471569093747',count=9,n=7))
        bad,ok=self.convert(item['id'],other['id'])
        self.assertIn('error',bad)
        self.assertIn('draft_id',ok)
        url='/tk-collection/items/'+str(item['id'])
        row=self.http.get(url,headers=self.headers[3]).json()
        self.assertEqual(len(row['sku']),25)
        edit=dict(version=2,title=TITLE+' edited',sku=[p['id'] for p in row['sku']],
                  gallery=[p['id'] for p in reversed(row['gallery'][1:])])
        self.assertEqual(self.http.patch(url,headers=self.headers[3],json=edit).status_code,200)
        self.assertEqual(self.http.patch(url,headers=self.headers[3],json=edit).status_code,409)
        self.download.reset_mock()
        draft=self.move(item['id'], version=3)[0]['draft_id']
        with self.db() as db:
            self.assertEqual(len(db.get(ProductDraft,draft).sku_items),25)
            self.assertEqual(db.get(ProductDraft,draft).image_urls[0],
                             self.http.get(url,headers=self.headers[3]).json()['gallery'][0]['url'])
            self.assertNotIn(row['gallery'][0]['url'], [c.args[0] for c in self.download.await_args_list])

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
        with patch('app.main.build_product_library_draft',side_effect=main.HTTPException(400,'失败')):
            self.assertIn('error',self.convert(item['id'])[0])
        with self.db() as db:
            self.assertEqual(db.query(MaterialAsset).count(),0)
            self.assertEqual(db.query(ProductDraft).count(),0)
        self.assertIn('draft_id', self.move(item['id'], version=4)[0])

    def test_delayed_transfer_and_revoke(self):
        body = self.body(count=1)
        item = self.capture(body)['id']
        self.action('template', item, template_id=1)
        self.assertEqual(self.action('convert', item, version=2).status_code, 202)
        self.download.assert_not_called()
        self.upload.assert_not_called()
        self.assertEqual(self.action('delete', item, version=3).status_code, 409)
        self.assertEqual(self.action('template', item, version=3, template_id=2).status_code, 409)
        self.assertIn('error', self.action('convert', item, version=3).json()['items'][0])
        self.assertTrue(process_next(self.db))
        self.assertFalse(process_next(self.db))
        self.download.assert_awaited_once()
        self.upload.assert_called_once()
        self.http.delete('/tk-collection/session',headers=self.plugin)
        self.assertEqual(self.http.get('/tk-collection/check?product_id='+PID,headers=self.plugin).status_code,401)


    def test_partial_transfer_and_resume(self):
        body = self.body(count=3)
        item = self.capture(body)['id']
        path = f'/tk-collection/items/{item}'
        def detail():
            return self.http.get(path, headers=self.headers[3]).json()
        row = detail()
        edit = dict(version=1, title=TITLE+' edited', sku=[row['sku'][0]['id']],
                    gallery=[p['id'] for p in reversed(row['gallery'][1:])])
        self.assertEqual(self.http.patch(path,headers=self.headers[3],json=edit).status_code,200)
        original = self.download.side_effect
        async def flaky(url):
            if url.endswith('/1'):
                raise ImageDownloadError('链接失效')
            return await original(url)
        self.download.side_effect = flaky
        self.assertIn('链接失效', self.convert(item, version=2)[0]['error'])
        row = detail()
        self.assertFalse(row['moving'])
        self.assertEqual(row['completed'],2)
        self.assertEqual(self.upload.call_count,1)
        self.assertEqual(row['title'],edit['title'])
        self.assertEqual(row['template_id'],1)
        self.assertEqual([p['id'] for p in row['gallery']],edit['gallery'])
        self.download.side_effect = original
        self.assertIn('draft_id',self.move(item,version=row['version'])[0])
        self.assertEqual(self.download.await_count,3)
        self.assertEqual(self.upload.call_count,2)

    def test_lease_recovery(self):
        item = self.capture(self.body(count=1))['id']
        self.action('template',item,template_id=1)
        self.action('convert',item,version=2)
        with self.db() as db:
            self.assertIsNotNone(claim(db))
            self.assertFalse(process_next(self.db))
            db.get(TkItem,item).move_due = datetime(2000,1,1)
            db.commit()
        self.assertTrue(process_next(self.db))
        with self.db() as db:
            self.assertEqual(db.query(ProductDraft).count(),1)

    def test_invalid_source(self):
        body = self.body(count=1)
        for url in ('http://img.ibyteimg.com/a','https://foo.tiktokcdn.com.example.org/a',
                    'https://foo.ibyteimg.com@localhost/a','https://127.0.0.1/a'):
            body['gallery'][0]['url'] = url
            self.assertEqual(self.http.post('/tk-collection/items',headers=self.plugin,json=body).status_code,422)

    def test_identical_content_at_different_urls(self):
        body = self.body(count=2, n=2)
        self.download.side_effect = None
        self.download.return_value = self.content
        item = self.capture(body)['id']
        draft = self.convert(item)[0]['draft_id']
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
