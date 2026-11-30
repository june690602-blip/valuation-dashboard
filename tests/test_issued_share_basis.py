"""회귀 PER을 곱하는 EPS의 분모 · EV 다리의 비지배지분 (ADR-0057).

**EPS** — 화면의 회귀 PER은 네이버(FnGuide) PER로 학습된다. 그쪽 EPS는
`지배순이익 ÷ 발행주식수`(자기주식을 안 뺀다)이고 BPS는 `지배자본 ÷ 유통주식수`다.
배수를 학습한 정의와 다른 EPS에 곱하면 적정가가 `발행수 ÷ 유통수`만큼 어긋난다.
그래서 회귀 PER을 곱하는 두 자리(①의 PER 다리 · ⑤)와 회귀에 넣는 ROE만 발행주식수
기준으로 바꾸고, BPS·③ RIM은 유통주식수 그대로 둔다.

**EV 다리** — 기업가치(EV)에는 비지배지분도 들어 있다. 주주 몫을 구하려면 차입금과 함께 뺀다.
"""
from __future__ import annotations

import dataclasses
import unittest
from unittest import mock

from src.analysis import valuation as V
import pandas as pd

from tests.test_analysis_accuracy import (_company_for_band, _company_for_pbr,
                                          _company_with_peers, _flat_indicators)
from tests.test_normalized_earnings import _fin

MULTIPLE = 10.0


def _fake_multiple(seen: list):
    """어느 다리든 배수 10을 돌려주고, 회귀에 들어온 ROE를 적어 둔다."""
    def fake(coef, mcap, sector, roe):
        seen.append(roe)
        return {"multiple": MULTIPLE, "too_small": False}
    return mock.patch("src.analysis.warranted.warranted_multiple", fake)


def _company(**changes):
    """자본 1,000 · 유통주식 100주 · EPS 1.5 · BPS 10 인 회사."""
    return dataclasses.replace(_company_for_pbr(1.0, roe=0.15), **changes)


class IssuedRatioTests(unittest.TestCase):
    def test_unknown_issued_count_means_no_adjustment(self):
        self.assertEqual(V.issued_ratio(_company()), 1.0)          # 미국 · DART를 못 받은 한국

    def test_it_is_the_float_over_the_issued_count(self):
        self.assertAlmostEqual(V.issued_ratio(_company(shares_issued=125.0)), 0.8)

    def test_it_never_exceeds_one(self):
        # 발행수가 유통수보다 작게 오면 자료가 어긋난 것이다 — EPS를 키우지 않는다.
        self.assertEqual(V.issued_ratio(_company(shares_issued=90.0)), 1.0)


class RegressionEpsTests(unittest.TestCase):
    COEF = {"per": {}, "pbr": {}}

    def _relative(self, d):
        seen: list = []
        with _fake_multiple(seen):
            fv, _ = V._relative_value(d, 1.5, 10.0, None, 0.0, 0.0, None, coef=self.COEF)
        return fv, seen

    def test_per_leg_multiplies_issued_basis_eps_and_pbr_leg_keeps_float_bps(self):
        fv, _ = self._relative(_company(shares_issued=125.0))      # φ = 0.8
        self.assertAlmostEqual(fv.low, MULTIPLE * 1.5 * 0.8)       # PER 다리
        self.assertAlmostEqual(fv.high, MULTIPLE * 10.0)           # PBR 다리는 그대로

    def test_regression_roe_follows_the_training_definition(self):
        # 네이버가 주는 ROE 근사는 EPS ÷ BPS = (순이익 ÷ 발행수) ÷ (자본 ÷ 유통수)다.
        _, seen = self._relative(_company(shares_issued=125.0))
        self.assertTrue(all(abs(r - 0.15 * 0.8) < 1e-12 for r in seen), seen)

    def test_nothing_changes_when_the_two_counts_are_the_same(self):
        fv, seen = self._relative(_company())
        self.assertAlmostEqual(fv.low, MULTIPLE * 1.5)
        self.assertTrue(all(abs(r - 0.15) < 1e-12 for r in seen), seen)

    def test_normalized_earnings_axis_uses_the_same_basis(self):
        seen: list = []
        with _fake_multiple(seen):
            fv, meta = V._normalized_value(_fin([100.0] * 5), shares=100.0, equity=1_000.0,
                                           mcap=1e11, sector="B", coef={"per": {}},
                                           issued_ratio=0.8)
        self.assertAlmostEqual(meta["eps"], 100.0 / 100.0 * 0.8)   # 정상 이익 ÷ 발행주식수
        self.assertAlmostEqual(fv.mid, MULTIPLE * 0.8)
        self.assertAlmostEqual(seen[0], 100.0 / 1_000.0 * 0.8)


class MinorityBridgeTests(unittest.TestCase):
    def _with_ev_leg(self, equity_total):
        d = _company()
        fin = d.financials.copy()
        fin["ebitda"], fin["total_debt"], fin["cash"] = 300.0, 500.0, 200.0
        if equity_total is not None:
            fin["equity_total"] = equity_total
        return dataclasses.replace(d, financials=fin)

    def test_minority_interest_is_whole_equity_minus_the_owners(self):
        self.assertEqual(V.minority_interest(self._with_ev_leg(1_200.0)), 200.0)

    def test_no_whole_equity_column_means_no_minority_interest(self):
        self.assertEqual(V.minority_interest(self._with_ev_leg(None)), 0.0)
        self.assertEqual(V.minority_interest(self._with_ev_leg(900.0)), 0.0)   # 음수로 가지 않는다

    def _relative_mid(self, d):
        with _fake_multiple([]):
            res = V.compute_valuation(d, _flat_indicators(), r_equity=0.10,
                                      warranted_coef={"per": {}, "pbr": {}, "ev_ebitda": {}})
        return next(e for e in res.estimates if e.method == "업종 상대가치").mid

    def test_ev_leg_takes_minority_interest_off_before_the_owners_share(self):
        # 다리 셋: PER 15 · PBR 100 · EV/EBITDA. 가운데 값이 EV 다리다.
        # 배수 10 × EBITDA 3 − 차입 5 + 현금 2 = 27, 여기서 비지배지분 2를 더 뺀다.
        self.assertAlmostEqual(self._relative_mid(self._with_ev_leg(1_000.0)), 27.0)
        self.assertAlmostEqual(self._relative_mid(self._with_ev_leg(1_200.0)), 25.0)


class MarketConventionEverywhereTests(unittest.TestCase):
    """네이버·피어가 준 값(PER · 선행 EPS)과 만나는 자리는 전부 발행주식수 기준 EPS다."""

    def test_peer_median_fallback_also_multiplies_issued_basis_eps(self):
        # 계수가 없으면 피어 중앙 PER을 곱한다 — 그 PER도 시장 관례(발행주식수 기준 EPS)다.
        d = dataclasses.replace(_company_with_peers([(1.0, 10.0), (2.0, 10.0)]),
                                shares_issued=125.0)                 # φ = 0.8
        fv, meta = V._relative_value(d, 1.5, 10.0, None, 0.0, 0.0, None, coef=None)
        self.assertEqual(meta["basis"], "peer_median")
        self.assertAlmostEqual(fv.high, 10.0 * 1.5 * 0.8)            # PER 다리 12 (PBR 다리는 10)

    def test_forward_growth_compares_like_with_like(self):
        # 컨센서스 선행 EPS(네이버 · 발행주식수 기준)를 유통주식수 기준 TTM EPS와 견주면,
        # 이익이 그대로여도 자기주식 비중만큼 '역성장'으로 찍힌다.
        d = dataclasses.replace(_company_for_band([4.0, 6.0, 5.0, 10.0], forward_eps=8.0),
                                shares_issued=125.0)                 # TTM EPS 10 → 발행수 기준 8
        res = V.compute_valuation(d, _flat_indicators(), r_equity=0.10)
        self.assertAlmostEqual(res.forward_growth, 0.0)

    def test_scenario_uses_issued_basis_eps_when_the_multiple_is_the_peer_per(self):
        from types import SimpleNamespace

        from src.web.serialize import _scenario
        peers = [(1.0, 10.0), (2.0, 10.0), (0.5, 10.0)]          # 피어 중앙값이 서는 최소 3곳
        d = dataclasses.replace(_company_with_peers(peers), shares_issued=125.0)
        out = _scenario(d, SimpleNamespace(per_q_pricing=None))      # 컨센서스도 자기 밴드도 없다
        self.assertAlmostEqual(out["eps_base"], 1.5 * 0.8)

    def test_minority_interest_does_not_mix_a_quarterly_balance_with_an_annual_one(self):
        # 연간: 자본총계 1,200 · 지배 1,000. TTM에는 지배자본만 있다(1,150).
        # 연간 자본총계에서 분기 지배자본을 빼면 다른 날의 두 값을 뺀 것이 된다.
        d = _company()
        fin = d.financials.copy()
        fin["equity_total"] = 1_200.0
        ttm = pd.Series({"total_equity": 1_150.0, "net_income": 150.0})
        self.assertEqual(V.minority_interest(dataclasses.replace(d, financials=fin, ttm=ttm)), 0.0)


if __name__ == "__main__":
    unittest.main()
