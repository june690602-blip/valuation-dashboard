"""규칙 기반 해설(commentary.py)이 **실제로 계산한 것만** 말하는가.

두 무리를 지킨다.

1. 판정↔근거 충돌 문장(`verdict_conflict`) — 판정에 ④가 들던 시절의 설명("이 판정은
   미래 이익 기준입니다")이 `fundamental_only=True`(①③⑤만으로 낸 판정)에서도 나오고
   있었다. 그때 선행 EPS는 판정에 들어가지 않는다 — 거짓 원인이다.
2. 근거 해설의 작은 논리 오류 — 음수 기준의 상대 하락, 영업적자의 이자보상배율,
   YoY를 '연평균'이라 부르기, 자체계산 PER과 공시 피어 중앙값 비교(ADR-0020).
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace

import pandas as pd

from src.analysis.capital_cost import CapitalCost
from src.analysis.commentary import (ABOUT_PRICE, Comment, build_commentary,
                                     verdict_conflict)
from src.analysis.indicators import Indicators
from src.analysis.valuation import ValuationResult


def _priced(kind: str, n: int = 2, in_verdict: bool = True) -> list[Comment]:
    return [Comment(kind, f"가격 관찰 {i}", about=ABOUT_PRICE, in_verdict=in_verdict)
            for i in range(n)]


def _val(**kw) -> ValuationResult:
    base = dict(verdict="저평가", fundamental_only=True,
                weights={"업종 상대가치": 0.5, "정규화 이익": 0.5})
    base.update(kw)
    return ValuationResult(**base)


def _both(c) -> str:
    return c.short + "\n" + c.detail


class ConflictCauseTests(unittest.TestCase):
    """충돌 문장이 판정에 실제로 든 재료를 말하는가."""

    def test_fundamental_verdict_does_not_blame_forward_eps(self):
        """①③⑤만으로 낸 판정에 '미래 이익 기준'이라고 말하면 거짓 원인이다."""
        c = verdict_conflict(_val(forward_growth=0.32), _priced("bad"))
        self.assertIsNotNone(c)
        text = _both(c)
        self.assertNotIn("미래 이익", text)
        self.assertNotIn("선행 EPS를 반영한 종합", text)
        self.assertNotIn("선행 EPS", text)

    def test_consensus_fallback_verdict_still_names_forward_eps(self):
        """④에만 기대 낸 폴백 판정이면 그 설명이 사실이다 — 그때는 남긴다."""
        c = verdict_conflict(
            _val(forward_growth=0.32, fundamental_only=False,
                 weights={"선행 이익(컨센서스)": 1.0}),
            _priced("bad"))
        text = _both(c)
        self.assertIn("미래 이익", text)
        self.assertIn("선행 EPS", text)
        self.assertIn("+32%", text)

    def test_names_the_normalized_earnings_gap_when_it_exists(self):
        """⑤가 판정에 들고 8년 평균 이익이 현재와 크게 다르면 그 숫자를 말한다."""
        c = verdict_conflict(
            _val(normalized_ratio=2.0, normalized_years=8), _priced("bad"))
        text = _both(c)
        self.assertIn("8년 평균", text)
        self.assertIn("2.00배", text)
        self.assertIn("⑤", text)
        # 인과를 단정하지 않는다 — '~를 봅니다' 수준
        self.assertNotIn("때문입니다", text)

    def test_ratio_in_the_opposite_direction_is_not_offered_as_the_reason(self):
        """평균 이익이 현재보다 **낮은데** 판정이 저평가면, 그 비율은 갈림을 설명하지 못한다."""
        c = verdict_conflict(
            _val(normalized_ratio=0.5, normalized_years=8), _priced("bad"))
        self.assertNotIn("평균 이익", _both(c))

    def test_ratio_is_not_mentioned_when_normalized_axis_is_not_in_the_verdict(self):
        c = verdict_conflict(
            _val(normalized_ratio=2.0, normalized_years=8,
                 weights={"업종 상대가치": 1.0}),
            _priced("bad"))
        self.assertNotIn("평균 이익", _both(c))

    def test_names_the_regression_multiple_when_relative_axis_uses_it(self):
        parts = [{"leg": "per", "multiple": 18.4}, {"leg": "pbr", "multiple": 1.9}]
        c = verdict_conflict(
            _val(relative_basis="regression", relative_parts=parts), _priced("bad"))
        text = _both(c)
        self.assertIn("회귀", text)
        self.assertIn("18.4배", text)

    def test_falls_back_to_the_general_sentence_without_materials(self):
        c = verdict_conflict(_val(), _priced("bad"))
        text = _both(c)
        self.assertIn("가중 종합", text)
        self.assertNotIn("평균 이익", text)
        self.assertNotIn("미래 이익", text)

    def test_verdict_composition_comes_from_weights(self):
        c = verdict_conflict(
            _val(weights={"업종 상대가치": 0.4, "수익가치(RIM)": 0.2, "정규화 이익": 0.4}),
            _priced("bad"))
        self.assertIn("①③⑤", c.detail)

    def test_band_observation_is_not_called_verdict_basis(self):
        """② 밴드 해설은 판정에서 뺀 축이다 — 충돌 계산에는 그대로 세되, 문장이 밝힌다."""
        basis = _priced("bad", 1) + _priced("bad", 1, in_verdict=False)
        c = verdict_conflict(_val(), basis)
        self.assertIsNotNone(c, "충돌 계산은 바꾸지 않는다 — ② 해설도 그대로 센다")
        self.assertIn("②", c.detail)
        self.assertIn("판정에 넣지 않는", c.detail)

    def test_no_band_sentence_when_band_observation_did_not_count(self):
        c = verdict_conflict(_val(), _priced("bad"))
        self.assertNotIn("②", c.detail)

    def test_counting_is_unchanged(self):
        """문장만 고쳤다 — 반대 근거 2건 미만이면 여전히 아무 말도 하지 않는다."""
        self.assertIsNone(verdict_conflict(_val(), _priced("bad", 1)))
        self.assertIsNone(verdict_conflict(_val(verdict="적정 수준"), _priced("bad", 3)))
        self.assertIsNotNone(verdict_conflict(_val(verdict="고평가"), _priced("good")))


# ── 근거 해설의 작은 논리 오류 ─────────────────────────────────────────────
def _company(peers: pd.DataFrame | None = None):
    return SimpleNamespace(peers=peers if peers is not None else pd.DataFrame(),
                           currency="KRW", financial_currency="KRW",
                           is_financial=False)


def _ind(valuation=None, roe=None, growth=None, stability=None, roe_series=None):
    series = {"roe": pd.Series(roe_series)} if roe_series is not None else {}
    return Indicators(valuation=valuation or {}, profitability={"roe": roe},
                      growth=growth or {}, stability=stability or {},
                      cashflow={}, series=series)


def _texts(d, ind, val=None) -> list[str]:
    return [c.text for c in build_commentary(d, ind, SimpleNamespace(), CapitalCost(),
                                             val or ValuationResult())]


class RoeTrendTests(unittest.TestCase):
    def test_negative_base_improving_is_not_called_falling(self):
        """ROE −10% → −9.5%는 개선이다. `cur < base * 0.9`는 음수에서 방향이 뒤집힌다."""
        txt = _texts(_company(), _ind(roe=-0.095, roe_series=[-0.10, -0.12, -0.095]))
        trend = [t for t in txt if "ROE 추이" in t]
        self.assertEqual(len(trend), 1)
        self.assertNotIn("하락", trend[0])

    def test_negative_base_worsening_is_falling(self):
        txt = _texts(_company(), _ind(roe=-0.15, roe_series=[-0.10, -0.12, -0.15]))
        self.assertIn("하락", next(t for t in txt if "ROE 추이" in t))

    def test_positive_base_falling_still_detected(self):
        txt = _texts(_company(), _ind(roe=0.08, roe_series=[0.10, 0.12, 0.08]))
        self.assertIn("하락", next(t for t in txt if "ROE 추이" in t))


class InterestCoverageTests(unittest.TestCase):
    def test_operating_loss_is_warned(self):
        """영업적자(배율 < 0)는 '빠듯'보다 나쁜 경우다 — 빠지면 안 된다."""
        txt = _texts(_company(), _ind(stability={"interest_coverage": -1.5}))
        hit = [t for t in txt if "이자" in t]
        self.assertEqual(len(hit), 1, txt)
        self.assertIn("감당하지 못합니다", hit[0])
        self.assertNotIn("빠듯", hit[0])

    def test_thin_coverage_still_says_tight(self):
        txt = _texts(_company(), _ind(stability={"interest_coverage": 1.5}))
        self.assertTrue(any("빠듯" in t for t in txt))


class GrowthWordingTests(unittest.TestCase):
    def test_yoy_fallback_is_not_called_annual_average(self):
        txt = _texts(_company(), _ind(growth={"rev_cagr3": None, "rev_yoy": -0.05}))
        hit = [t for t in txt if t.startswith("매출이")]
        self.assertEqual(len(hit), 1)
        self.assertIn("전년 대비", hit[0])
        self.assertNotIn("연평균", hit[0])

    def test_cagr_is_called_annual_average(self):
        txt = _texts(_company(), _ind(growth={"rev_cagr3": 0.20, "rev_yoy": 0.05}))
        self.assertIn("연평균", next(t for t in txt if t.startswith("매출이")))


def _peers(self_per):
    return pd.DataFrame([
        {"ticker": "SELF", "is_self": True, "per": self_per},
        {"ticker": "A", "is_self": False, "per": 18.0},
        {"ticker": "B", "is_self": False, "per": 20.0},
        {"ticker": "C", "is_self": False, "per": 22.0},
    ])


class PerRulerTests(unittest.TestCase):
    """PER과 업종 중앙값은 같은 자(공시값)로 잰다 — ADR-0020."""

    def test_uses_disclosed_self_multiple_not_own_calc(self):
        txt = _texts(_company(_peers(10.0)), _ind(valuation={"per": 14.5}))
        hit = [t for t in txt if "업종 중앙값" in t]
        self.assertEqual(len(hit), 1, txt)
        self.assertIn("10.0배", hit[0])
        self.assertNotIn("14.5배", hit[0])

    def test_no_comparison_when_only_own_calc_exists(self):
        """공시값이 없으면 자가 달라진다 — 비교 문장을 내지 않는다."""
        txt = _texts(_company(_peers(float("nan"))), _ind(valuation={"per": 5.0}, roe=0.12))
        self.assertFalse(any("업종 중앙값" in t for t in txt), txt)
        self.assertFalse(any("업종 대비 낮은 멀티플" in t for t in txt), txt)

    def test_value_trap_rule_uses_the_same_ruler(self):
        txt = _texts(_company(_peers(10.0)),
                     _ind(valuation={"per": 30.0},
                          growth={"rev_cagr3": -0.05}))
        self.assertTrue(any("밸류트랩" in t for t in txt), txt)


if __name__ == "__main__":
    unittest.main()
