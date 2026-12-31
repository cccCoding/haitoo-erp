import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugins.settlements import calendar_month


class SettlementCalendarTests(unittest.TestCase):
    def test_numeric_headers_across_year_boundary(self):
        december = calendar_month(["12", "2026"])
        january = calendar_month(["1", "2027"])
        self.assertEqual(december, calendar_month(["2026年", "12月"]))
        self.assertEqual(january, calendar_month(["2027年", "01月"]))
        self.assertEqual(january - december, 1)

    def test_invalid_header_stops_selection(self):
        for labels in (["2026", "0"], ["13", "2026"], ["12", "11"], ["", ""]):
            with self.subTest(labels=labels), self.assertRaisesRegex(RuntimeError, "年月格式"):
                calendar_month(labels)
