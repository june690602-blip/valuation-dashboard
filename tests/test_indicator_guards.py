"""지표 계산의 분모·결측 방어(2026-11 감사) — 기대값은 전부 손계산이다.

- ROIC 시계열: 투하자본 0 이하 → None, 적자 해 세율 → 기본값 (capital_cost와 같은 규칙)
- CAGR: 기간 n은 '행 개수'가 아니라 '끝 연도 − 시작 연도'
- 연도별 ROE: 평균자본 0 이하 → None
- 차입금·현금 결측: '없음(0)'과 '못 받음(None)'을 가른다
- 업종 백분위: 비김으로 센 것은 이김에서 뺀다
- F-Score ΔLEVER: 현행(원 논문 문구) 정의는 그대로, 선택 인자로 '늘지 않았으면 1점'
"""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from src.analysis.fscore import fscore
from src.analysis.indicators import _growth_rate, compute_indicators
from src.analysis.scoring import _percentile_score
from src.data.models import FIN_COLUMNS, CompanyData


def _company(cols: dict, years, market: str = "US", price: float = 10.0,
             mcap: float = 1000.0) -> CompanyData:
    """지정한 컬럼만 채우고 나머지 FIN_COLUMNS는 NaN인 최소 CompanyData(TTM 없음)."""
    n = len(years)
    data = {c: cols.get(c, [np.nan] * n) for c in FIN_COLUMNS}
    fin = pd.DataFrame(data, index=list(years), dtype=float)
    px = pd.Series([price] * 10, index=pd.bdate_range("2026-01-05", periods=10))
    return CompanyData(
        ticker="T", yahoo_ticker="T", name="T", market=market,
        currency="KRW" if market == "KR" else "USD", sector="", industry="",
        price=price, market_cap=mcap, shares_outstanding=mcap / price,
        financials=fin, ttm=None, prices=px, index_prices=px,
        benchmark_name="", peers=pd.DataFrame(),
    )


def _roic_company(equity, debt, cash, oi=10.0, pretax=40.0, tax=10.0, market="US"):
    """한 해짜리 ROIC 입력. 기본 세율 = 10/40 = 25%."""
    return _company({"operating_income": [oi], "pretax_income": [pretax],
                     "tax_expense": [tax], "total_equity": [equity],
                     "total_debt": [debt], "cash": [cash]}, [2024], market=market)


class RoicSeriesTests(unittest.TestCase):
    def test_textbook_roic(self):
        """영업이익 10 · 세율 25% · 자본 100 · 차입 50 · 현금 30 → 7.5 / 120 = 6.25%."""
        s = compute_indicators(_roic_company(100.0, 50.0, 30.0)).series["roic"]
        self.assertAlmostEqual(float(s.loc[2024]), 0.0625, places=12)

    def test_negative_invested_capital_is_none(self):
        """자본 100 · 현금 120 · 차입 0 → 투하자본 −20. 옛 코드는 ROIC −39%를 찍었다."""
        s = compute_indicators(_roic_company(100.0, 0.0, 120.0)).series["roic"]
        self.assertNotIn(2024, s.index)

    def test_zero_invested_capital_is_none(self):
        s = compute_indicators(_roic_company(100.0, 20.0, 120.0)).series["roic"]
        self.assertNotIn(2024, s.index)

    def test_loss_year_tax_ratio_falls_back_to_default(self):
        """세전 −40 · 법인세 −10 → 음수÷음수 25%는 세율이 아니다 → 기본값(US 21%).

        10 × (1 − 0.21) / 120 = 0.0658333…  (옛 코드는 25%를 그대로 써 0.0625)
        """
        d = _roic_company(100.0, 50.0, 30.0, pretax=-40.0, tax=-10.0)
        s = compute_indicators(d).series["roic"]
        self.assertAlmostEqual(float(s.loc[2024]), 10 * 0.79 / 120, places=12)

    def test_default_tax_follows_market(self):
        """세율을 못 재면 capital_cost와 같은 법정세율 근사 — KR 24%. 10 × 0.76 / 120."""
        d = _roic_company(100.0, 50.0, 30.0, pretax=np.nan, tax=np.nan, market="KR")
        s = compute_indicators(d).series["roic"]
        self.assertAlmostEqual(float(s.loc[2024]), 10 * 0.76 / 120, places=12)

    def test_missing_debt_year_is_none_not_zero(self):
        """차입금을 못 받은 해를 0으로 보면 투하자본이 줄어 ROIC가 부풀려진다 → None."""
        d = _roic_company(100.0, np.nan, 30.0)
        s = compute_indicators(d).series["roic"]
        self.assertNotIn(2024, s.index)


class CagrTests(unittest.TestCase):
    def test_gap_year_does_not_shrink_the_period(self):
        """2019=100 … 2023=146.41, 2021 결측. 3년 CAGR = (146.41/110)^(1/3) − 1 = 10.0%.

        옛 코드는 남은 행 개수로 n을 정해 2019→2023(4년)을 3년으로 나눠 13.6%를 냈다.
        """
        s = pd.Series([100.0, 110.0, np.nan, 133.1, 146.41],
                      index=[2019, 2020, 2021, 2022, 2023])
        self.assertAlmostEqual(_growth_rate(s), 0.10, places=10)

    def test_missing_exact_start_year_is_none(self):
        """정확히 3년 전(2020) 값이 없으면 다른 기간으로 바꿔치지 않고 None."""
        s = pd.Series([100.0, np.nan, 121.0, 133.1, 146.41],
                      index=[2019, 2020, 2021, 2022, 2023])
        self.assertIsNone(_growth_rate(s))

    def test_short_history_is_none(self):
        """2년치뿐이면 '3년 CAGR'이 아니다(옛 코드는 1년 증가율을 3년이라 불렀다)."""
        s = pd.Series([100.0, 120.0], index=[2022, 2023])
        self.assertIsNone(_growth_rate(s))

    def test_negative_to_positive_is_none(self):
        s = pd.Series([-10.0, 5.0, 8.0, 12.0], index=[2020, 2021, 2022, 2023])
        self.assertIsNone(_growth_rate(s))

    def test_zero_start_is_none(self):
        s = pd.Series([0.0, 5.0, 8.0, 12.0], index=[2020, 2021, 2022, 2023])
        self.assertIsNone(_growth_rate(s))

    def test_timestamp_and_string_year_index(self):
        vals = [100.0, 110.0, 121.0, 133.1]
        ts = pd.Series(vals, index=pd.to_datetime(
            ["2020-12-31", "2021-12-31", "2022-12-31", "2023-12-31"]))
        st = pd.Series(vals, index=["2020", "2021", "2022", "2023"])
        self.assertAlmostEqual(_growth_rate(ts), 0.10, places=10)
        self.assertAlmostEqual(_growth_rate(st), 0.10, places=10)

    def test_unreadable_index_is_none(self):
        s = pd.Series([100.0, 110.0, 121.0, 133.1], index=["a", "b", "c", "d"])
        self.assertIsNone(_growth_rate(s))

    def test_peg_uses_the_corrected_cagr(self):
        """EPS 2019..2023 = 1, 1.1, (결측), 1.331, 1.4641 · 주가 14.641.

        PER = 14.641 / 1.4641 = 10 · EPS 3년 CAGR = (1.4641/1.1)^(1/3) − 1 = 10% → PEG 1.0.
        (옛 코드: CAGR 13.6% → PEG 0.73)
        """
        eps = [1.0, 1.1, np.nan, 1.331, 1.4641]
        d = _company({"eps": eps, "net_income": [e * 100 for e in eps]},
                     [2019, 2020, 2021, 2022, 2023], price=14.641, mcap=1464.1)
        v = compute_indicators(d)
        self.assertAlmostEqual(v.growth["eps_cagr3"], 0.10, places=10)
        self.assertAlmostEqual(v.valuation["peg"], 1.0, places=10)


class AnnualRoeTests(unittest.TestCase):
    def test_negative_equity_gives_no_roe(self):
        """순손실 −10 ÷ 평균자본 −50 = +20%는 수익성이 아니다 → None."""
        d = _company({"net_income": [-10.0, -10.0], "total_equity": [-50.0, -50.0]},
                     [2023, 2024])
        self.assertTrue(compute_indicators(d).series["roe"].empty)

    def test_positive_equity_roe_unchanged(self):
        """순이익 12 · 자본 100→140 → 평균 120 → 10%."""
        d = _company({"net_income": [10.0, 12.0], "total_equity": [100.0, 140.0]},
                     [2023, 2024])
        self.assertAlmostEqual(float(compute_indicators(d).series["roe"].loc[2024]), 0.10)

    def test_ttm_roe_guards_negative_equity(self):
        d = _company({"net_income": [-10.0, -10.0], "total_equity": [-50.0, -50.0]},
                     [2023, 2024])
        self.assertIsNone(compute_indicators(d).profitability["roe"])


class MissingDebtTests(unittest.TestCase):
    def _d(self, debt, cash):
        return _company({"ebitda": [100.0], "total_debt": [debt], "cash": [cash]},
                        [2024], mcap=1000.0)

    def test_missing_debt_is_not_zero(self):
        """차입금을 못 받았으면 EV·EV/EBITDA·순차입금/EBITDA 모두 None."""
        v = compute_indicators(self._d(np.nan, 200.0))
        self.assertIsNone(v.valuation["ev_ebitda"])
        self.assertIsNone(v.stability["net_debt_ebitda"])

    def test_missing_cash_is_not_zero(self):
        v = compute_indicators(self._d(300.0, np.nan))
        self.assertIsNone(v.valuation["ev_ebitda"])
        self.assertIsNone(v.stability["net_debt_ebitda"])

    def test_real_zero_debt_is_computed(self):
        """차입 0 · 현금 200 · 시총 1000 · EBITDA 100 → EV 800 → 8.0배 · 순차입/EBITDA −2.0."""
        v = compute_indicators(self._d(0.0, 200.0))
        self.assertAlmostEqual(v.valuation["ev_ebitda"], 8.0)
        self.assertAlmostEqual(v.stability["net_debt_ebitda"], -2.0)

    def test_normal_case(self):
        """차입 300 · 현금 200 → EV 1100 → 11.0배 · 순차입/EBITDA 1.0."""
        v = compute_indicators(self._d(300.0, 200.0))
        self.assertAlmostEqual(v.valuation["ev_ebitda"], 11.0)
        self.assertAlmostEqual(v.stability["net_debt_ebitda"], 1.0)


class PercentileTieTests(unittest.TestCase):
    def test_float_noise_does_not_move_the_score_higher_better(self):
        """10과 10.00001은 [10, 20, 30] 안에서 같은 자리다: (0 + 0.5) / 3 = 16.67점."""
        peers = pd.Series([10.0, 20.0, 30.0])
        a = _percentile_score(10.0, peers, higher_better=True)
        b = _percentile_score(10.00001, peers, higher_better=True)
        self.assertAlmostEqual(a, 100 / 6)
        self.assertAlmostEqual(b, a)

    def test_float_noise_does_not_move_the_score_lower_better(self):
        """낮을수록 좋은 지표: 10은 20·30을 이기고 10과 비김 → (2 + 0.5) / 3 = 83.33점.

        옛 코드는 9.99999를 '세 개 다 이김 + 하나 비김'으로 겹쳐 세어 116.7점(>100)을 냈다.
        """
        peers = pd.Series([10.0, 20.0, 30.0])
        a = _percentile_score(10.0, peers, higher_better=False)
        b = _percentile_score(9.99999, peers, higher_better=False)
        self.assertAlmostEqual(a, 250 / 3)
        self.assertAlmostEqual(b, a)


class FscoreLeverTests(unittest.TestCase):
    def _debt_free(self):
        """무차입 3개년. 다른 신호는 전부 1점이 되게 만든다."""
        return pd.DataFrame({
            "net_income": [5.0, 8.0, 12.0], "total_assets": [100.0, 100.0, 100.0],
            "ocf": [10.0, 12.0, 15.0], "total_debt": [0.0, 0.0, 0.0],
            "current_assets": [50.0, 55.0, 60.0], "current_liabilities": [40.0, 40.0, 40.0],
            "shares_outstanding": [10.0, 10.0, 10.0],
            "gross_profit": [30.0, 33.0, 40.0], "revenue": [100.0, 105.0, 110.0],
        }, index=[2022, 2023, 2024])

    def test_default_keeps_the_scored_definition(self):
        """현행(ADR-0034가 잰 정의): 차입비율이 '줄어야' 1점 → 0 → 0은 0점, 최대 8/9."""
        got = fscore(self._debt_free())
        self.assertEqual(got["signals"]["DELTA_LEVER"], 0)
        self.assertEqual(got["score"], 8)

    def test_optional_not_increased_definition(self):
        got = fscore(self._debt_free(), lever_not_increased=True)
        self.assertEqual(got["signals"]["DELTA_LEVER"], 1)
        self.assertEqual(got["score"], 9)

    def test_optional_definition_still_penalizes_rising_leverage(self):
        fin = self._debt_free()
        fin["total_debt"] = [0.0, 0.0, 10.0]
        self.assertEqual(fscore(fin, lever_not_increased=True)["signals"]["DELTA_LEVER"], 0)


if __name__ == "__main__":
    unittest.main()
