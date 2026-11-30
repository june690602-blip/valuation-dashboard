"""ETF 상대위치·초과성과가 같은 잣대끼리 견주는가(2026-11 감사).

한국 ETF의 벤치마크는 `^KS11` 같은 **가격지수**(배당 빠짐)인데 ETF 시세(`prices`)는
수정종가(배당 재투자 = 총수익)다. 둘을 나누면 비율이 배당수익률만큼 꾸준히 올라,
지수를 완벽히 따라가는 ETF도 늘 '5년 기준 비싼 구간'에 선다. 가격지수와는
**미조정 종가**끼리 견줘야 한다.
"""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from src.analysis.etf import compute_etf
from src.data.models import ETFData

DIV_PER_QUARTER = 0.005   # 연 2% 분배


def _perfect_tracker(seed: int = 20261130):
    """(가격지수, ETF 미조정 종가, ETF 수정종가, 분배 이력) — 지수를 완벽히 따라가는 ETF.

    미조정 종가는 지수 × (1 + 아주 작은 추적 잡음) — 분배금은 지급돼 가격에 남지 않는다.
    수정종가는 분배금을 재투자한 총수익 계열이다: 분기마다 0.5%씩 쌓이고, 야후처럼
    마지막 날 값이 미조정 종가와 같도록 정규화한다.
    """
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2021-11-29", periods=1260)
    index = pd.Series(2500.0 * np.cumprod(1 + rng.normal(0.0002, 0.01, len(idx))), index=idx)
    raw = index * (1 + rng.normal(0.0, 0.0005, len(idx)))
    pay_days = idx[40::63]
    factor = pd.Series(1.0, index=idx)
    for day in pay_days:
        factor[factor.index >= day] *= 1 + DIV_PER_QUARTER
    adjusted = raw * factor / factor.iloc[-1]
    divs = pd.Series(raw.loc[pay_days].values * DIV_PER_QUARTER, index=pay_days)
    return index, raw, adjusted, divs


SEEDS = range(1, 31)


def _kr_etf(prices_raw="use", category="Korea Equity", seed: int = 20261130, **over) -> ETFData:
    index, raw, adjusted, divs = _perfect_tracker(seed)
    base = dict(ticker="069500", yahoo_ticker="069500.KS", name="KODEX 200", market="KR",
                currency="KRW", price=float(raw.iloc[-1]), prices=adjusted,
                prices_raw=raw if prices_raw == "use" else prices_raw,
                dividends=divs, index_prices=index, benchmark_name="KOSPI",
                bench_label="코스피(KOSPI)", category=category)
    base.update(over)
    return ETFData(**base)


class PriceIndexBenchmarkTests(unittest.TestCase):
    """한 시드의 현재 백분위는 추적 잡음 탓에 0~100 어디든 나올 수 있다(그게 정상이다).
    그래서 '꼭대기에 붙는가'는 시드 30개의 평균으로 잰다 — 편향이 없으면 ≈ 50."""

    def test_simulation_really_is_biased_on_total_return_basis(self):
        """전제 확인: 수정종가 ÷ 가격지수를 그대로 쓰면 평균이 꼭대기(>95)에 붙는다(옛 동작)."""
        pcts = []
        for s in SEEDS:
            index, _raw, adjusted, _ = _perfect_tracker(s)
            ratio = adjusted / index
            pcts.append(float((ratio < ratio.iloc[-1]).mean() * 100))
        self.assertGreater(np.mean(pcts), 95)

    def test_perfect_tracker_is_not_pinned_to_the_top(self):
        pcts = [compute_etf(_kr_etf(seed=s)).rel_ratio_pct for s in SEEDS]
        self.assertTrue(all(p is not None for p in pcts))
        self.assertGreater(np.mean(pcts), 35)
        self.assertLess(np.mean(pcts), 65)

    def test_perfect_tracker_has_no_excess_return(self):
        """배당 재투자분(+2%)이 '초과성과'로 잡히면 안 된다 — 0 근처."""
        r = compute_etf(_kr_etf())
        self.assertIsNotNone(r.rel_1y)
        self.assertLess(abs(r.rel_1y), 0.005)

    def test_without_raw_prices_relative_position_is_withheld(self):
        """미조정 종가가 없으면 같은 잣대가 없다 → 상대위치·초과성과 None, '비싼 구간' 문구 없음."""
        d = _kr_etf(prices_raw=None, dividends=pd.Series(dtype=float), category="Korea Equity")
        r = compute_etf(d)
        self.assertIsNone(r.rel_ratio_pct)
        self.assertIsNone(r.rel_1y)
        self.assertIsNone(r.stance)
        self.assertFalse(any("비싼 구간" in n for n in r.notes))


class DividendBandWindowWordingTests(unittest.TestCase):
    def test_axis_says_the_window_it_actually_uses(self):
        """배당 밴드 창은 tail(252×4) = 4년이다 — 축 문구가 '5년'이라고 말하면 안 된다."""
        r = compute_etf(_kr_etf())
        div_axis = next(a for a in r.axes if a.key == "dividend")
        self.assertTrue(div_axis.available)
        self.assertIn("4년 밴드", div_axis.value)
        self.assertNotIn("5년", div_axis.value + div_axis.note)


if __name__ == "__main__":
    unittest.main()
