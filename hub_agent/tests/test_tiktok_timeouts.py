"""商品接口超时、重试与分页降级；不访问真实店铺。"""
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from plugins.tiktok import (ANALYSIS_API_PATH,CollectionRequestTimeout,PRODUCTS_PATH,SKUS_PATH,
    SellerApi,collect,interrupted_diagnostic,read_products,request_timeout_ms)

MANAGE_URL='https://seller.tiktokshopglobalselling.com/product/manage?shop_region=MY'


def make_api(results,shop_type='cross_border'):
    page=SimpleNamespace(url=MANAGE_URL,evaluate=AsyncMock(side_effect=results))
    state={}
    progress=AsyncMock()
    api=SellerApi(page,{'api_host':'api16-normal-sg.tiktokshopglobalselling.com'},'MY',shop_type,state,
        AsyncMock(),AsyncMock(return_value=False),AsyncMock(),progress)
    return api,page,state,progress


class RequestTimeoutTests(unittest.IsolatedAsyncioTestCase):
    def test_path_timeouts_are_explicit(self):
        self.assertEqual(request_timeout_ms(PRODUCTS_PATH),90000)
        self.assertEqual(request_timeout_ms(SKUS_PATH),60000)
        self.assertEqual(request_timeout_ms(ANALYSIS_API_PATH),60000)

    async def test_timeout_is_retried_once_then_reported_clearly(self):
        api,page,state,progress=make_api([{'status':None,'data':None,'error':'timeout'}]*2)
        with patch('plugins.tiktok.asyncio.sleep',new_callable=AsyncMock):
            with self.assertRaises(CollectionRequestTimeout) as error:
                await api.get(PRODUCTS_PATH,{'tab_id':'2','page_size':'50'})
        self.assertIn('等待超时',str(error.exception))
        self.assertIn('90 秒',str(error.exception))
        self.assertEqual(page.evaluate.await_count,2)
        self.assertIn('"error":"timeout"',state['last_request_diagnostic'])
        self.assertIn('"timeout_ms":90000',state['last_request_diagnostic'])
        self.assertIn('"attempts":2',state['last_request_diagnostic'])
        self.assertEqual([call.args[0] for call in progress.await_args_list],['collection_api_diagnostic'])

    async def test_interrupted_request_is_retried_before_success(self):
        api,page,state,progress=make_api([{'status':None,'data':None,'error':'interrupted'},
            {'status':200,'data':{'code':0,'data':{'products':[]}}}])
        with patch('plugins.tiktok.asyncio.sleep',new_callable=AsyncMock):
            result=await api.get(PRODUCTS_PATH,{'tab_id':'2'})
        self.assertEqual(result,{'products':[]})
        self.assertEqual(page.evaluate.await_count,2)
        self.assertEqual(progress.await_count,0)

    async def test_page_navigation_is_reported_without_blind_retry(self):
        api,page,state,progress=make_api([
            RuntimeError('Page.evaluate: Execution context was destroyed, most likely because of a navigation')])
        with self.assertRaisesRegex(RuntimeError,'页面被刷新'):
            await api.get(PRODUCTS_PATH,{'tab_id':'2'})
        self.assertEqual(page.evaluate.await_count,1)

    async def test_business_error_keeps_existing_diagnostic(self):
        api,page,state,progress=make_api([{'status':403,'data':{'code':401,'message':'private-token'}}]*2)
        with patch('plugins.tiktok.asyncio.sleep',new_callable=AsyncMock):
            with self.assertRaisesRegex(RuntimeError,'读取失败'):
                await api.get(PRODUCTS_PATH,{'tab_id':'2'})
        self.assertIn('"http":403',state['last_request_diagnostic'])
        message=progress.await_args.args[1]
        self.assertNotIn('private-token',message)


class FakeApi:
    def __init__(self,timeout_sizes,fail_all=False):
        self.timeout_sizes=set(timeout_sizes);self.fail_all=fail_all;self.state={};self.calls=[]

    async def get(self,path,params,body=None):
        self.calls.append({'path':path,**params})
        if self.fail_all or params['page_size'] in self.timeout_sizes:
            raise CollectionRequestTimeout('TikTok商品接口等待超时')
        return {'products':[],'page_number':int(params['page_number']),'total_product_count':0}


class PageSizeFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_page_timeout_falls_back_to_smaller_page(self):
        api=FakeApi({'50'});events=[]
        async def progress(stage,message):events.append((stage,message))
        products,total=await read_products(api,{'tab_id':'2'},progress,AsyncMock())
        self.assertEqual((products,total),([],0))
        self.assertEqual([call['page_size'] for call in api.calls],['50','25'])
        self.assertTrue(any('每页 25' in message for stage,message in events))

    async def test_fallback_stops_at_the_smallest_page_size(self):
        api=FakeApi(set(),fail_all=True)
        with self.assertRaises(CollectionRequestTimeout):
            await read_products(api,{'tab_id':'2'},AsyncMock(),AsyncMock())
        self.assertEqual([call['page_size'] for call in api.calls],['50','25'])

    async def test_fallback_keeps_list_request_parameters(self):
        api=FakeApi({'50'})
        await read_products(api,{'tab_id':'2','seller_id':'fixture'},AsyncMock(),AsyncMock())
        self.assertTrue(all(call['path']==PRODUCTS_PATH for call in api.calls))
        self.assertEqual({call['sku_number'] for call in api.calls},{'100'})
        self.assertEqual({call['is_need_target_stock'] for call in api.calls},{'true'})
        self.assertEqual({call['seller_id'] for call in api.calls},{'fixture'})


class InterruptedDiagnosticTests(unittest.TestCase):
    def test_diagnostic_hides_request_identity(self):
        secret='private-session'
        params={'page_number':'2','page_size':'50','tab_id':'2','seller_id':secret,'msToken':secret}
        message=interrupted_diagnostic(PRODUCTS_PATH,params,90000,'timeout',2)
        self.assertNotIn(secret,message)
        self.assertIn('"page_number":"2"',message)
        self.assertIn('"error":"timeout"',message)
        self.assertLessEqual(len(message),500)


class CollectTimeoutSurfaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_collect_surfaces_plain_runtime_error_after_fallback(self):
        calls=[]
        async def evaluate(script,args):
            calls.append({**args,'params':dict(args['params'])})
            return {'status':None,'data':None,'error':'timeout'}
        tab=SimpleNamespace(wait_for=AsyncMock(),count=AsyncMock(return_value=1),get_attribute=AsyncMock(return_value='true'))
        state={'params':{'tab_id':'2'},'listener':Mock()}
        page=SimpleNamespace(url=MANAGE_URL,_matrix_product_context=state,get_by_role=Mock(return_value=tab),
            locator=Mock(return_value=SimpleNamespace(is_visible=AsyncMock(return_value=False))),
            evaluate=AsyncMock(side_effect=evaluate),remove_listener=Mock())
        progress=AsyncMock()
        with patch('plugins.tiktok.asyncio.sleep',new_callable=AsyncMock):
            with self.assertRaises(RuntimeError) as error:
                await collect(page,'MY',{},AsyncMock(),progress)
        self.assertIs(type(error.exception),RuntimeError)
        self.assertIn('等待超时',str(error.exception))
        self.assertEqual([call['params']['page_size'] for call in calls],['50','50','25','25'])
        self.assertEqual({call['timeout'] for call in calls},{90000})
        self.assertEqual([call.args[0] for call in progress.await_args_list].count('collection_api_diagnostic'),2)
        page.remove_listener.assert_called_once_with('response',state['listener'])
        self.assertFalse(hasattr(page,'_matrix_product_context'))


class StopDuringRequestTests(unittest.IsolatedAsyncioTestCase):
    async def hanging_api(self):
        api,page,state,progress=make_api([])
        async def hang(script,args):await asyncio.sleep(60)
        page.evaluate=AsyncMock(side_effect=hang)
        return api

    async def test_stop_request_interrupts_a_pending_request(self):
        api=await self.hanging_api()
        calls=0
        async def check_stop():
            nonlocal calls
            calls+=1
            if calls>=2:raise asyncio.CancelledError()
        api.check_stop=check_stop
        with patch('plugins.tiktok.REQUEST_POLL_SECONDS',0.01):
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(api.get(PRODUCTS_PATH,{'tab_id':'2'}),timeout=5)

    async def test_lease_error_is_not_masked_as_read_failure(self):
        api=await self.hanging_api()
        calls=0
        async def check_stop():
            nonlocal calls
            calls+=1
            if calls>=2:raise RuntimeError('租约已失效，禁止继续操作')
        api.check_stop=check_stop
        with patch('plugins.tiktok.REQUEST_POLL_SECONDS',0.01):
            with self.assertRaisesRegex(RuntimeError,'租约已失效'):
                await api.get(PRODUCTS_PATH,{'tab_id':'2'})
