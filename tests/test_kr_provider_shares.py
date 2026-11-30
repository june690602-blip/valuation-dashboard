"""KRProvider가 주당 분모를 어떻게 세우는가 (ADR-0057).

`shares_outstanding`은 전 클래스 유통주식수, `shares_issued`는 전 클래스 발행주식수다.
시가총액·TTM EPS는 같은 유통주식수 위에 선다 — 그래야 `시총 ÷ 자본 = 주가 ÷ BPS`가 맞는다.
"""
from __future__ import annotations

import unittest

from tests.test_load_parallel import _Harness

# 가짜 상장목록의 삼성전자 보통주 수(5.9e9)에 맞춘 주식총수현황
TOTALS = [
    {"se": "보통주", "istc_totqy": "5,900,000,000", "tesstk_co": "90,000,000",
     "distb_stock_co": "5,810,000,000"},
    {"se": "우선주", "istc_totqy": "800,000,000", "tesstk_co": "10,000,000",
     "distb_stock_co": "790,000,000"},
    {"se": "합계", "istc_totqy": "6,700,000,000", "tesstk_co": "100,000,000",
     "distb_stock_co": "6,600,000,000"},
]
OUTSTANDING, ISSUED, COMMON = 6.6e9, 6.7e9, 5.9e9


def _load(**kw):
    from src.data.kr_provider import KRProvider
    with _Harness(**kw) as h:
        return KRProvider().load("005930", peer_count=9), h


class ShareDenominatorTests(unittest.TestCase):
    def test_per_share_denominator_is_all_classes_net_of_treasury(self):
        d, h = _load(share_totals=(TOTALS, []))
        self.assertEqual(d.shares_outstanding, OUTSTANDING)
        self.assertEqual(d.shares_issued, ISSUED)
        self.assertEqual(h.ttm_shares, OUTSTANDING)               # TTM EPS도 같은 분모
        self.assertEqual(d.market_cap, OUTSTANDING * d.price)     # 시총 ÷ 자본 = 주가 ÷ BPS
        self.assertIn("DART", d.official["데이터출처"]["주식수"])

    def test_without_dart_it_stays_on_common_shares(self):
        d, h = _load()                                            # 키 없음 — 조용한 폴백
        self.assertEqual(d.shares_outstanding, COMMON)
        self.assertIsNone(d.shares_issued)
        self.assertEqual(h.ttm_shares, COMMON)
        self.assertEqual(d.official["데이터출처"]["주식수"], "KRX 상장목록")

    def test_a_failed_lookup_is_told_after_the_ttm_warnings(self):
        d, _ = _load(share_totals=(None, ["주식총수경고"]))
        self.assertEqual(d.shares_outstanding, COMMON)
        self.assertEqual(d.warnings[3:5], ["TTM경고", "주식총수경고"])

    def test_unreadable_totals_fall_back_and_say_so(self):
        junk = [{"se": "우선주", "istc_totqy": "10", "tesstk_co": "0", "distb_stock_co": "10"}]
        d, _ = _load(share_totals=(junk, []))
        self.assertEqual(d.shares_outstanding, COMMON)
        self.assertIsNone(d.shares_issued)
        self.assertTrue(any("주식총수현황" in w and "보통주" in w for w in d.warnings))


if __name__ == "__main__":
    unittest.main()
