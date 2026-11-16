"""商品列表失败诊断与敏感数据隔离；不访问真实店铺。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from plugins.tiktok import PRODUCTS_PATH, collect, request_diagnostic, response_shape


class DiagnosticTests(unittest.TestCase):
    def test_missing_null_and_changed_list_are_distinguishable(self):
        self.assertEqual(response_shape(None),'NoneType')
        self.assertEqual(response_shape({'total_product_count':0}),{'field_count':1,'total_product_count':0})
        self.assertEqual(response_shape({'products':None})['products'],'NoneType')
        self.assertEqual(response_shape({'product_list':[]})['product_list'],'list[0]')
        self.assertEqual(response_shape({'products':[]})['products'],'list[0]')

    def test_diagnostic_does_not_include_credentials_or_business_values(self):
        secret='private-session-and-product-name'
        params={'page_number':'1','tab_id':'2','seller_id':secret,'msToken':secret,'page_size':secret}
        payload={'code':0,'message':secret,'token':secret,'data':{'products':[{'name':secret}],secret:secret,'total_product_count':1}}
        message=request_diagnostic(PRODUCTS_PATH,params,{'status':200,'data':payload})
        self.assertNotIn(secret,message)
        self.assertNotIn('seller_id',message)
        self.assertIn('list[1]',message)
        self.assertIn('"page_number":"1"',message)
        self.assertLessEqual(len(message),500)
        payload['code']=secret
        self.assertNotIn(secret,request_diagnostic(PRODUCTS_PATH,params,{'status':403,'data':payload}))


class CollectionDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def run_failure(self,payload,status=200):
        tab=SimpleNamespace(wait_for=AsyncMock(),count=AsyncMock(return_value=1),get_attribute=AsyncMock(return_value='true'))
        state={'params':{'tab_id':'2'},'listener':Mock()}
        page=SimpleNamespace(url='https://seller.tiktokshopglobalselling.com/product/manage?shop_region=MY',
            _matrix_product_context=state,get_by_role=Mock(return_value=tab),
            locator=Mock(return_value=SimpleNamespace(is_visible=AsyncMock(return_value=False))),
            evaluate=AsyncMock(return_value={'status':status,'data':payload}),remove_listener=Mock())
        progress=AsyncMock()
        with self.assertRaises(RuntimeError) as error:
            await collect(page,'MY',{},AsyncMock(),progress)
        diagnostics=[call.args[1] for call in progress.await_args_list if call.args[0]=='collection_api_diagnostic']
        self.assertEqual(len(diagnostics),1)
        self.assertIn(f'"http":{status}',diagnostics[0])
        self.assertIn('"page_number":"1"',diagnostics[0])
        page.remove_listener.assert_called_once_with('response',state['listener'])
        self.assertFalse(hasattr(page,'_matrix_product_context'))
        return str(error.exception),diagnostics[0]

    async def test_success_envelope_with_missing_products_emits_diagnostic(self):
        error,message=await self.run_failure({'code':0,'data':{'total_product_count':0}})
        self.assertIn('商品列表接口结构无法识别',error)
        self.assertIn('"total_product_count":0',message)

    async def test_null_data_is_not_accepted_as_empty_shop(self):
        error,message=await self.run_failure({'code':'0','data':None})
        self.assertIn('商品列表接口结构无法识别',error)
        self.assertIn('NoneType',message)

    async def test_http_failure_emits_diagnostic_without_response_message(self):
        error,message=await self.run_failure({'code':401,'message':'private-token'},403)
        self.assertIn('读取失败',error)
        self.assertNotIn('private-token',message)

    async def test_non_json_failure_emits_diagnostic(self):
        error,message=await self.run_failure(None,200)
        self.assertIn('读取失败',error)
        self.assertIn('"envelope":"NoneType"',message)
