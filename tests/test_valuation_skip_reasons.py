"""방법이 빠질 때 화면에 나가는 **제외 사유가 실제 원인**을 말하는가.

계산은 한 줄도 바꾸지 않는다 — 여기서 보는 것은 `res.skipped`의 문구뿐이다.
숫자 불변은 `test_analysis_accuracy.py`·`test_warranted.py`·`test_normalized_earnings.py`가 지킨다.
"""
from __future__ import annotations

import unittest

import numpy as np

from src.analysis.valuation import _normalized_value, compute_valuation
from src.analysis.warranted import EXTRAPOLATION_LIMIT, fit_leg
from tests.test_analysis_accuracy import _company_for_pbr, _flat_indicators
from tests.test_normalized_earnings import _fin, _synthetic_per


class RimSkipReasonTests(unittest.TestCase):
    def _reason(self, d, ind=None):
        res = compute_valuation(d, ind or _flat_indicators(), r_equity=0.10)
        self.assertNotIn("수익가치(RIM)", [e.method for e in res.estimates])
        return dict(res.skipped)["수익가치(RIM)"]

    def test_loss_says_loss(self):
        ind = _flat_indicators()
        ind.profitability = {"roe": -0.05}   # TTM과 연간 이력 둘 다 적자
        reason = self._reason(_company_for_pbr(1.0, roe=-0.05), ind)
        self.assertIn("ROE ≤ 0", reason)   # check_dcf_viability.GATES가 이 문구로 분류한다

    def test_missing_roe_is_not_called_a_loss(self):
        """ROE를 못 구한 것과 적자인 것은 다르다 — 결측을 '적자'라고 말하면 오독이다."""
        d = _company_for_pbr(1.0)
        d.financials["net_income"] = np.nan
        ind = _flat_indicators()
        ind.profitability = {"roe": None}
        reason = self._reason(d, ind)
        self.assertNotIn("적자", reason)
        self.assertIn("구하지 못함", reason)


class NormalizedSkipReasonTests(unittest.TestCase):
    def setUp(self):
        self.coef = {"per": fit_leg(_synthetic_per(), leg="per")}

    def test_too_small_says_extrapolation_not_missing_coefficient(self):
        """규모 외삽 거부(too_small)를 '계수 없음'이라 하면 원인이 틀린다."""
        tiny = self.coef["per"]["mcap_min"] / EXTRAPOLATION_LIMIT / 10
        fv, meta = _normalized_value(_fin([100., 200., 300., 400., 500.]),
                                     shares=1_000.0, equity=5_000.0, mcap=tiny,
                                     sector="B", coef=self.coef)
        self.assertIsNone(fv)
        self.assertNotIn("계수 없음", meta["reason"])
        self.assertIn("학습 표본", meta["reason"])
        self.assertIn(f"1/{EXTRAPOLATION_LIMIT:g}", meta["reason"])

    def test_missing_coefficient_still_says_so(self):
        _fv, meta = _normalized_value(_fin([100., 200., 300., 400., 500.]),
                                      shares=1_000.0, equity=5_000.0, mcap=1e11,
                                      sector="B", coef={})
        self.assertIn("계수 없음", meta["reason"])


if __name__ == "__main__":
    unittest.main()
