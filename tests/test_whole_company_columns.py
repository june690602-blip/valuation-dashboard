"""회사 전체 값 두 열 — `net_income_total` · `equity_total` (ADR-0057).

`net_income`·`total_equity`는 **주주 몫**(지배)이다. 자산·부채처럼 회사 전체를 재는 값과
짝지을 때는 비지배지분까지 담은 이 두 열을 쓴다. 야후(미국 · 한국 폴백 · TTM) 쪽도 같은
이름으로 채워야 연간과 TTM, 한국과 미국이 한 정의 위에 선다.
"""
from __future__ import annotations

import unittest

import pandas as pd

from src.data import base
from src.data.models import FIN_COLUMNS

Y = pd.to_datetime(["2023-12-31", "2024-12-31", "2025-12-31"])
Q = pd.to_datetime(["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"])


class _Ticker:
    def __init__(self, inc, bs, cf=None, quarterly=False):
        empty = pd.DataFrame()
        cf = cf if cf is not None else empty
        if quarterly:
            self.quarterly_income_stmt, self.quarterly_balance_sheet = inc, bs
            self.quarterly_cashflow = cf
        else:
            self.income_stmt, self.balance_sheet, self.cashflow = inc, bs, cf


def _frame(cols, rows: dict) -> pd.DataFrame:
    return pd.DataFrame({c: {k: v[i] for k, v in rows.items()} for i, c in enumerate(cols)})


class StandardColumnsTests(unittest.TestCase):
    def test_both_columns_are_part_of_the_standard_schema(self):
        self.assertIn("net_income_total", FIN_COLUMNS)
        self.assertIn("equity_total", FIN_COLUMNS)


class AnnualTests(unittest.TestCase):
    def test_owners_share_and_whole_company_are_read_apart(self):
        inc = _frame(Y, {"Total Revenue": [100.0, 110.0, 120.0],
                         "Net Income": [7.0, 8.0, 9.0],
                         "Net Income Including Noncontrolling Interests": [10.0, 11.0, 12.0]})
        bs = _frame(Y, {"Total Assets": [500.0, 520.0, 540.0],
                        "Stockholders Equity": [45.0, 46.0, 47.0],
                        "Total Equity Gross Minority Interest": [50.0, 52.0, 54.0]})
        fin, _ = base.extract_financials(_Ticker(inc, bs))
        self.assertEqual(fin.at[2025, "net_income"], 9.0)
        self.assertEqual(fin.at[2025, "net_income_total"], 12.0)
        self.assertEqual(fin.at[2025, "total_equity"], 47.0)
        self.assertEqual(fin.at[2025, "equity_total"], 54.0)


class TtmTests(unittest.TestCase):
    def test_ttm_carries_the_same_two_columns(self):
        qinc = _frame(Q, {"Total Revenue": [25.0] * 4, "Net Income": [2.0, 2.0, 2.0, 3.0],
                          "Net Income Including Noncontrolling Interests": [3.0, 3.0, 3.0, 4.0]})
        qbs = _frame(Q, {"Stockholders Equity": [44.0, 45.0, 46.0, 47.0],
                         "Total Equity Gross Minority Interest": [50.0, 51.0, 52.0, 54.0]})
        ttm, warnings = base.extract_ttm(_Ticker(qinc, qbs, quarterly=True), shares=10.0)
        self.assertEqual(ttm["net_income"], 9.0)
        self.assertEqual(ttm["net_income_total"], 13.0)          # 손익은 네 분기 합
        self.assertEqual(ttm["equity_total"], 54.0)              # 재무상태는 최근 분기
        self.assertEqual(warnings, [])


if __name__ == "__main__":
    unittest.main()
