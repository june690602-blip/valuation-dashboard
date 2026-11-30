"""비율의 분자와 분모는 같은 쪽을 본다 — 주주 몫끼리, 회사 전체끼리 (ADR-0057).

- 주주 몫끼리: ROE(지배순이익 ÷ 지배자본) · EPS · PER · PBR
- 회사 전체끼리: ROA(총순이익 ÷ 총자산) · 순이익률(÷ 매출) · 영업현금흐름 ÷ 순이익 ·
  부채비율(부채 ÷ 자본총계) · EV(시총 + 순차입금 + 비지배지분) · F-Score의 이익 신호

기대값은 전부 손계산이다.
"""
from __future__ import annotations

import dataclasses
import unittest

import pandas as pd

from src.analysis.fscore import fscore
from src.analysis.indicators import compute_indicators
from tests.test_fscore import _fin
from tests.test_indicator_guards import _company

# 지배순이익 70 · 총순이익 100 · 지배자본 500 · 자본총계 800 · 자산 2,000 · 부채 1,200
BOOK = {
    "revenue": [1000.0, 1000.0], "operating_income": [150.0, 150.0],
    "net_income": [70.0, 70.0], "net_income_total": [100.0, 100.0],
    "total_equity": [500.0, 500.0], "equity_total": [800.0, 800.0],
    "total_assets": [2000.0, 2000.0], "total_liabilities": [1200.0, 1200.0],
    "total_debt": [600.0, 600.0], "cash": [100.0, 100.0], "ebitda": [200.0, 200.0],
    "ocf": [150.0, 150.0],
}


def _indicators(cols=BOOK, **kw):
    return compute_indicators(_company(cols, [2024, 2025], **kw))


class OwnersShareTests(unittest.TestCase):
    def test_roe_is_owners_income_over_owners_equity(self):
        self.assertAlmostEqual(_indicators().profitability["roe"], 70 / 500)


class WholeCompanyTests(unittest.TestCase):
    def test_roa_is_whole_income_over_assets(self):
        self.assertAlmostEqual(_indicators().profitability["roa"], 100 / 2000)

    def test_net_margin_is_whole_income_over_revenue(self):
        self.assertAlmostEqual(_indicators().profitability["net_margin"], 100 / 1000)

    def test_cash_conversion_is_cash_flow_over_whole_income(self):
        self.assertAlmostEqual(_indicators().cashflow["ocf_ni"], 150 / 100)

    def test_debt_ratio_divides_by_total_equity(self):
        # 부채총계는 회사 전체의 부채다 — 지배자본으로 나누면 비지배지분만큼 비율이 부푼다.
        ind = _indicators()
        self.assertAlmostEqual(ind.stability["debt_ratio"], 1200 / 800)
        self.assertAlmostEqual(float(ind.series["debt_ratio"].loc[2025]), 1200 / 800)

    def test_enterprise_value_includes_minority_interest(self):
        # 시총 1,000 + 순차입금 500 + 비지배지분 300 = 1,800 → ÷ EBITDA 200
        self.assertAlmostEqual(_indicators().valuation["ev_ebitda"], 1800 / 200)

    def test_net_margin_series_matches_the_headline(self):
        self.assertAlmostEqual(float(_indicators().series["net_margin"].loc[2025]), 100 / 1000)


class FallbackTests(unittest.TestCase):
    """회사 전체 값이 없으면(옛 캐시 · 원천에 그 줄이 없음) 주주 몫으로 물러난다."""

    def test_without_the_whole_columns_ratios_use_the_owners_columns(self):
        cols = {k: v for k, v in BOOK.items() if k not in ("net_income_total", "equity_total")}
        ind = _indicators(cols)
        self.assertAlmostEqual(ind.profitability["roa"], 70 / 2000)
        self.assertAlmostEqual(ind.stability["debt_ratio"], 1200 / 500)
        self.assertAlmostEqual(ind.valuation["ev_ebitda"], 1500 / 200)

    def test_a_ttm_without_whole_income_does_not_mix_periods(self):
        # TTM에 지배순이익만 있고 총순이익이 없으면, 연간 총순이익(다른 기간)을 끌어오지 않고
        # 같은 기간의 지배순이익을 쓴다.
        d = _company(BOOK, [2024, 2025])
        ttm = pd.Series({"net_income": 90.0, "revenue": 1200.0})
        ind = compute_indicators(dataclasses.replace(d, ttm=ttm))
        self.assertAlmostEqual(ind.profitability["net_margin"], 90 / 1200)


class FScoreTests(unittest.TestCase):
    def test_profit_signals_read_whole_company_income(self):
        # 지배순이익은 흑자인데 회사 전체는 적자 — 자산이 번 것은 회사 전체의 이익이다.
        got = fscore(_fin(net_income=[50.0, 90.0, 120.0], net_income_total=[50.0, 90.0, -10.0]))
        self.assertEqual(got["signals"]["ROA"], 0)
        self.assertEqual(got["signals"]["DELTA_ROA"], 0)

    def test_without_the_whole_column_it_reads_owners_income(self):
        self.assertEqual(fscore(_fin())["signals"]["ROA"], 1)





class DisplayedPerTests(unittest.TestCase):
    """화면의 PER — 피어·네이버 PER과 나란히 놓이므로 **같은 EPS 정의**여야 한다.

    네이버(FnGuide) PER은 `주가 ÷ (지배순이익 ÷ 발행주식수)`다. 우리 EPS는 유통주식수로
    나눈 값이라, 그대로 나누면 자기주식이 많은 회사일수록 PER이 남들보다 낮게 찍힌다.
    """

    def test_per_uses_issued_basis_eps(self):
        # 주가 10 · EPS 1.0(유통 100주 기준) · 발행 125주 → 발행수 기준 EPS 0.8 → PER 12.5
        d = _company({**BOOK, "eps": [1.0, 1.0]}, [2024, 2025])
        ind = compute_indicators(dataclasses.replace(d, shares_issued=125.0))
        self.assertAlmostEqual(ind.valuation["per"], 10.0 / 0.8)

    def test_per_is_unchanged_without_an_issued_count(self):
        ind = _indicators({**BOOK, "eps": [1.0, 1.0]})
        self.assertAlmostEqual(ind.valuation["per"], 10.0 / 1.0)


class FinancialTabTests(unittest.TestCase):
    """재무 탭의 순이익은 손익계산서의 당기순이익(회사 전체)이다 — 순이익률과 분자가 같다."""

    def test_the_income_line_and_the_margin_share_one_numerator(self):
        from src.web.serialize import _financials
        d = _company(BOOK, [2024, 2025])
        ind = compute_indicators(d)
        out = _financials(d, ind)
        self.assertAlmostEqual(out["net_income"][-1] / out["revenue"][-1], 100 / 1000)
        self.assertAlmostEqual(float(ind.series["net_income"].loc[2025]), 100.0)


if __name__ == "__main__":
    unittest.main()
