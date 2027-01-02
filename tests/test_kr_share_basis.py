"""한국 종목의 주당 분모 — 전 클래스 유통주식수와 발행주식수 (ADR-0057).

예전에는 KRX 상장목록의 **보통주 수**로만 나눴다. 순이익·자본은 우선주주 몫까지 담은 회사
전체 값이라, 우선주가 많은 회사일수록 주당 값이 부풀었다(우선주 ÷ 보통주: 삼성전자 13.7% ·
현대차 29.6%). 자기주식은 반대 방향의 오차다.

픽스처의 숫자는 2025 사업보고서의 주식총수현황 그대로다.
"""
from __future__ import annotations

import unittest
from unittest import mock

import pandas as pd

from src.data import kr_shares as ks
from src.data.kr_shares import share_basis


def totals(*rows):
    return [{"se": se, "istc_totqy": issued, "tesstk_co": treasury, "distb_stock_co": floated}
            for se, issued, treasury, floated in rows]


SAMSUNG = totals(("보통주", "5,919,637,922", "91,828,987", "5,827,808,935"),
                 ("우선주", "815,974,664", "13,603,461", "802,371,203"),
                 ("합계", "6,735,612,586", "105,432,448", "6,630,180,138"),
                 ("비고", "-", "-", "-"))
HYNIX = totals(("보통주", "728,002,365", "26,310,845", "701,691,520"),
               ("우선주", "-", "-", "-"),
               ("합계", "728,002,365", "26,310,845", "701,691,520"))
DOOSAN = totals(("보통주식", "16,193,835", "2,631,319", "13,562,516"),
                ("종류주식", "4,889,500", "612,104", "4,277,396"),
                ("합계", "21,083,335", "3,243,423", "17,839,912"))


class ShareBasisTests(unittest.TestCase):
    def test_counts_preferred_shares_and_leaves_out_treasury_shares(self):
        b = share_basis(SAMSUNG, common_now=5_919_637_922)
        self.assertEqual(b.outstanding, 6_630_180_138)     # 보통 + 우선 − 자기주식
        self.assertEqual(b.issued, 6_735_612_586)          # 보통 + 우선 (자기주식 포함)

    def test_class_names_vary_between_companies(self):
        # '보통주'가 아니라 '보통주식'·'종류주식'으로 적는 회사가 있다(두산).
        b = share_basis(DOOSAN, common_now=16_193_835)
        self.assertEqual(b.outstanding, 17_839_912)
        self.assertEqual(b.issued, 21_083_335)

    def test_cancelling_treasury_shares_after_year_end_does_not_shrink_the_float(self):
        # 소각은 발행수와 자기주식을 같이 줄일 뿐 **유통주식수는 그대로**다. 옛 비율을 줄어든
        # 발행수에 곱하면 소각분을 두 번 뺀다(실측: SK하이닉스·KB금융·삼성물산·두산의 BPS가
        # 공시값에서 4~14% 멀어졌다).
        b = share_basis(HYNIX, common_now=728_002_365 - 20_000_000)
        self.assertEqual(b.outstanding, 701_691_520)
        self.assertEqual(b.issued, 708_002_365)

    def test_float_cannot_exceed_what_is_issued_now(self):
        # 자기주식보다 더 많이 줄었다면(감자 등) 유통주식수가 발행수를 넘을 수는 없다.
        b = share_basis(HYNIX, common_now=690_000_000)
        self.assertEqual(b.outstanding, 690_000_000)
        self.assertEqual(b.issued, 690_000_000)

    def test_new_shares_after_year_end_add_to_the_float(self):
        b = share_basis(HYNIX, common_now=728_002_365 + 10_000_000)
        self.assertEqual(b.outstanding, 711_691_520)
        self.assertEqual(b.issued, 738_002_365)

    def test_a_split_scales_every_class_by_the_same_ratio(self):
        # 보통주 수가 크게 달라졌으면(여기서는 5배) 분할이다 — 전 클래스가 같은 비율로 는다.
        b = share_basis(SAMSUNG, common_now=5_919_637_922 * 5)
        self.assertAlmostEqual(b.outstanding, 6_630_180_138 * 5, delta=1)
        self.assertAlmostEqual(b.issued, 6_735_612_586 * 5, delta=1)

    def test_float_is_derived_when_the_report_leaves_that_column_blank(self):
        rows = totals(("보통주", "1,000", "100", "-"), ("합계", "1,000", "100", "-"))
        b = share_basis(rows, common_now=1_000)
        self.assertEqual(b.outstanding, 900)

    def test_refuses_instead_of_guessing(self):
        self.assertIsNone(share_basis([], common_now=1_000))                 # 원문이 없다
        self.assertIsNone(share_basis(SAMSUNG, common_now=0))                # 지금의 보통주 수를 모른다
        self.assertIsNone(share_basis(totals(("우선주", "10", "0", "10")), common_now=1_000))
        # 유통주식수가 지금의 보통주 수와 터무니없이 다르면 자료 오류로 본다.
        junk = totals(("보통주", "1,000", "0", "1,000"), ("합계", "100,000", "0", "100,000"))
        self.assertIsNone(share_basis(junk, common_now=1_000))


class GetShareTotalsTests(unittest.TestCase):
    """DART에서 받는 쪽 — 실패해도 분석이 죽으면 안 되고, 실패는 숨기지 않는다."""

    def test_without_a_key_it_falls_back_silently(self):
        with mock.patch.object(ks, "get_api_key", return_value=None):
            self.assertEqual(ks.get_share_totals("005930"), (None, []))

    def test_a_failed_lookup_is_reported_not_raised(self):
        with mock.patch.object(ks, "get_api_key", return_value="k"), \
                mock.patch.object(ks, "_share_totals", side_effect=RuntimeError("boom")):
            rows, warnings = ks.get_share_totals("005930")
        self.assertIsNone(rows)
        self.assertEqual(len(warnings), 1)
        self.assertIn("보통주", warnings[0])

    def test_takes_the_most_recent_report_that_has_numbers(self):
        calls = []

        def fake_get(url, params, timeout):
            calls.append(params["bsns_year"])
            body = {"status": "013"} if params["bsns_year"] == "2025" else \
                {"status": "000", "list": [dict(r, corp_name="x") for r in HYNIX]}
            return mock.Mock(**{"json.return_value": body})

        cmap = pd.DataFrame({"corp_code": ["00164779"]}, index=["000660"])
        clock = mock.Mock(**{"date.today.return_value": mock.Mock(year=2026)})
        with mock.patch.object(ks, "get_api_key", return_value="k"), \
                mock.patch.object(ks, "get_corp_code_map", return_value=cmap), \
                mock.patch.object(ks.http_client, "get", side_effect=fake_get), \
                mock.patch.object(ks, "_dt", clock):
            rows = ks._share_totals.__wrapped__("000660")
        self.assertEqual(calls, ["2025", "2024"])
        self.assertEqual(rows, HYNIX)                       # 쓰는 네 칸만 남긴다


if __name__ == "__main__":
    unittest.main()
