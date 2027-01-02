"""야후가 종목 정보를 막으면 네이버로 미국 지표를 채운다 (ADR-0060).

운영 서버에서 2026-09부터 미국 종목의 PER·PBR·피어 표·컨센서스·회사 소개가 비어 있었다.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from src.data import base, info_source, naver_us, routes

BLANK = {"name": "X", "market_cap": None, "price": None, "per": None, "pbr": None}
YAHOO = {**BLANK, "per": 27.5, "market_cap": 4e11}
NAVER = {**BLANK, "per": 26.8, "source": "네이버금융"}


def basic(**over):
    values = {"marketValue": "4조 9,021억 USD", "per": "37.59배", "pbr": "43.73배", "eps": "8.97",
              "bps": "7.71", "dividendYieldRatio": "0.32%", **over}
    return {"stockNameEng": "Apple  Inc", "symbolCode": "AAPL", "closePrice": "335.10",
            "industryCodeType": {"code": "57106020"},
            "stockItemTotalInfos": [{"code": k, "value": v} for k, v in values.items()]}


EXTRA = {"consensusInfo": {"recommMean": "3.63", "priceTargetMean": "347.44",
                           "priceTargetHigh": "425.00", "priceTargetLow": "250.00"}}


class NaverUsTests(unittest.TestCase):
    def ask(self, fn, symbol="AAPL", extra=EXTRA, unit="USD(백만). %, 배 생략", **over):
        answers = {naver_us.BASIC.name: basic(**over), naver_us.EXTRA.name: extra,
                   naver_us.STATEMENT.name: unit}

        def fetch(route, **_):
            if isinstance(answers[route.name], Exception):
                raise answers[route.name]
            return answers[route.name]
        with patch.object(naver_us, "reuters_code", return_value="AAPL.O"), \
                patch.object(routes, "fetch", side_effect=fetch):
            return fn(symbol)

    def metrics(self, symbol="AAPL", **over):
        return self.ask(naver_us.fetch_us_metrics.__wrapped__, symbol, **over)

    def details(self, **over):
        return self.ask(naver_us.fetch_us_details.__wrapped__, **over)

    def test_same_shape_as_yahoo(self):
        got = self.metrics()
        self.assertEqual((got["per"], got["pbr"], got["price"]), (37.59, 43.73, 335.10))
        self.assertEqual(got["market_cap"], 4.9021e12)
        self.assertAlmostEqual(got["div_yield"], 0.0032)
        self.assertEqual(got["name"], "Apple Inc")
        self.assertEqual(got["sector"], "Information Technology")
        self.assertTrue(base._info_has_substance(got))

    def test_opinion_scale_is_turned_to_yahoos(self):
        """네이버는 5가 적극매수, 야후는 1이 적극매수다 — 그대로 넣으면 매수가 매도로 읽힌다."""
        got = self.details()
        self.assertAlmostEqual(got["recomm_mean_yf"], 6 - 3.63)
        self.assertEqual(got["target_mean"], 347.44)

    def test_a_company_with_two_listed_classes_has_no_market_cap(self):
        """네이버는 그 종류의 주식만 센다 — 알파벳이 3.5조가 아니라 1.9조 달러로 나온다."""
        self.assertIsNone(self.metrics("GOOGL")["market_cap"])

    def test_nonsense_multiples_are_dropped(self):
        """버크셔 B주는 A주 이익으로 나눠 PER 0.01이 온다."""
        got = self.metrics(per="0.01배", pbr="-494.84배")
        self.assertIsNone(got["per"])
        self.assertIsNone(got["pbr"])

    def test_a_bank_is_known_as_a_bank(self):
        """업종을 모르면 은행이 일반 회사로 계산된다."""
        from src.data.universe import detect_financial
        self.assertTrue(detect_financial(naver_us.gics_sector("55101010"), None, "US"))
        self.assertIsNone(naver_us.gics_sector(None))

    def test_statement_currency(self):
        """주가는 달러인데 재무제표는 대만 돈인 회사가 있다 — 모르면 계산을 통째로 멈춘다."""
        self.assertEqual(self.details(unit="TWD(백만). %, 배 생략")["financial_currency"], "TWD")
        self.assertIsNone(self.details(unit=None)["financial_currency"])

    def test_one_missing_detail_does_not_take_the_other(self):
        got = self.details(extra=OSError("끊김"))
        self.assertIsNone(got["target_mean"])
        self.assertEqual(got["financial_currency"], "USD")

    def test_overview_has_no_tags(self):
        with patch.object(naver_us, "reuters_code", return_value="KO"), \
                patch.object(routes, "fetch", return_value="음료 회사다.<br><br>코카콜라 &amp; 환타."):
            self.assertEqual(naver_us.fetch_us_overview.__wrapped__("KO"),
                             "음료 회사다. 코카콜라 & 환타.")

    def test_guesses_the_code_when_search_is_down(self):
        def fetch(route, code):
            if route is naver_us.SEARCH:
                raise OSError("끊김")
            if code != "AAPL.O":
                raise OSError("없는 코드")
            return basic()
        with patch.object(routes, "fetch", side_effect=fetch):
            self.assertEqual(naver_us.reuters_code.__wrapped__("AAPL"), "AAPL.O")

    def test_class_b_symbols(self):
        self.assertEqual(naver_us.reuters_code.__wrapped__("BRK-B"), "BRKb")


class InfoSourceTests(unittest.TestCase):
    def setUp(self):
        info_source.reset()
        self.addCleanup(info_source.reset)

    def run_with(self, yahoo, tickers, naver=None, details=False):
        calls = []

        def ask(t):
            calls.append(t)
            return dict(yahoo)
        with patch.object(base, "fetch_info_metrics", side_effect=ask), \
                patch.object(naver_us, "fetch_us_details", return_value={"target_mean": 100.0}), \
                patch.object(naver_us, "fetch_us_metrics",
                             side_effect=lambda t: dict(naver or NAVER)):
            return [info_source.fetch_metrics(t, details=details) for t in tickers], calls

    def test_yahoo_first(self):
        (got,), _ = self.run_with(YAHOO, ["KO"])
        self.assertEqual(got["per"], 27.5)

    def test_naver_when_yahoo_is_blank(self):
        (got,), _ = self.run_with(BLANK, ["KO"])
        self.assertEqual(got["source"], "네이버금융")

    def test_consensus_only_for_the_stock_on_screen(self):
        """피어 열 곳의 목표주가는 아무 데도 안 쓴다 — 받으면 그 시간만 든다."""
        (peer,), _ = self.run_with(BLANK, ["KO"])
        (self_,), _ = self.run_with(BLANK, ["KO"], details=True)
        self.assertNotIn("target_mean", peer)
        self.assertEqual(self_["target_mean"], 100.0)

    def test_stops_knocking_after_three_blanks(self):
        """막힌 문을 피어마다 두드리면 그 시간을 방문자가 낸다."""
        _, calls = self.run_with(BLANK, ["A", "B", "C", "D", "E"])
        self.assertEqual(calls, ["A", "B", "C"])

    def test_korean_stocks_keep_their_row(self):
        """한국 피어의 PER·PBR은 따로 채운다 — 줄이 사라지면 채울 자리가 없다."""
        (got,), _ = self.run_with(BLANK, ["005930.KS"])
        self.assertEqual(got["name"], "X")
        self.assertNotIn("source", got)

    def test_peer_table_builds_when_every_row_is_naver(self):
        """네이버 줄에는 업종 칸이 없다 — 표가 그 칸을 찾다 통째로 멈췄다."""
        with patch.object(base, "fetch_info_metrics", return_value={}), \
                patch.object(naver_us, "fetch_us_metrics", side_effect=lambda t: dict(NAVER, per=20.0)):
            peers = base.build_peer_table(["KO", "PEP"], "KO")
        self.assertEqual(list(peers["per"]), [20.0, 20.0])
        self.assertEqual(list(peers["industry"]), [None, None])

    def test_half_blank_labels_stay_none(self):
        """어떤 줄에만 업종이 있으면 판다스가 나머지를 NaN으로 채운다 — NaN은 참이다."""
        rows = {"KO": dict(NAVER, industry="Beverages"), "PEP": dict(NAVER)}
        with patch.object(info_source, "fetch_metrics", side_effect=rows.get):
            peers = base.build_peer_table(["KO", "PEP"], "KO")
        self.assertIsNone(peers.loc["PEP", "industry"])

    def test_profile_falls_back_to_naver(self):
        with patch.object(base, "fetch_company_profile", return_value={"summary": None}), \
                patch.object(naver_us, "fetch_us_overview", return_value="코카콜라는 음료 회사다."):
            got = info_source.fetch_profile("KO")
        self.assertEqual(got["summary"], "코카콜라는 음료 회사다.")
        self.assertEqual(got["source"], "네이버금융")


if __name__ == "__main__":
    unittest.main()
