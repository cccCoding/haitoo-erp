import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ad_overview import FIELDS, parse_chart


class AdOverviewTests(unittest.TestCase):
    def setUp(self):
        self.start, self.end = date(2026, 12, 26), date(2026, 12, 27)
        values = {'cost': ['0.00', '1.24'], 'sku_orders': ['0', '2'], 'gross_revenue': ['0', '4.33'],
                  'cost_per_order': ['-', '0.62'], 'roi': ['-', '3.49']}
        self.data = {'statistics': {'cost': '1.24'}, 'chart': {
            'categories': [self.start.isoformat(), self.end.isoformat()],
            'series': [{'name': FIELDS[key], 'data': value} for key, value in reversed(values.items())]}}

    def test_metrics_by_name_and_zero_cost(self):
        first, second = parse_chart(self.data, self.start, self.end)
        self.assertIsNone(first['roi'])
        self.assertEqual(first['cost'], '0.00')
        self.assertEqual(second['sku_orders'], 2)
        self.assertEqual(second['cost'], '1.24')

    def test_reject_partial_or_mismatched_report(self):
        self.data['statistics']['cost'] = '2.00'
        with self.assertRaises(ValueError):
            parse_chart(self.data, self.start, self.end)
        self.data['statistics']['cost'] = '1.24'
        self.data['chart']['series'].pop()
        with self.assertRaises(ValueError):
            parse_chart(self.data, self.start, self.end)


class BalanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_balance_requires_primary_account_and_matching_currency(self):
        import asyncio
        from unittest.mock import AsyncMock, Mock
        from ad_overview import read_balance, parse_balance
        queue = asyncio.Queue()
        for identity, amount in [(9, '99.99'), (6, '0.00')]:
            payload = {'code': 0, 'data': {'adv_full_balance': {'sum_total_balance': {
                'currency': {'currency': 'USD'}, 'valid_amount': amount, 'total_amount': '100'}}}}
            response = Mock(json=AsyncMock(return_value=payload))
            response.request.post_data_json = {'adv_id': str(identity)}
            queue.put_nowait(response)
        self.assertEqual(await read_balance(queue, 6, 'USD'), '0.00')
        self.assertIsNone(parse_balance(payload, 'MYR'))
        self.assertIsNone(parse_balance({'code': 1}, 'USD'))
