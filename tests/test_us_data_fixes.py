"""미국 데이터 경로의 감사 지적 다섯 가지 (2026-11).

1. 다중 클래스 종목의 주식수 — 야후 `sharesOutstanding`은 **조회한 클래스만** 센다.
   순이익·자본·시총은 회사 전체라 주당 값이 클래스 비율만큼 부풀었다(알파벳 2.09배).
2. 야후 종목 정보(info) 통로만 막혔을 때 — 재무상태표의 주식수로 살리고, 끝내 못 살리면
   '상장폐지'가 아니라 '원천 장애'(`SourceUnavailable`)라고 말한다.
3. S&P 500 밖 종목의 회귀 업종 라벨 — 야후 이름('Technology')이 GICS 계수표에 없어
   조용히 '기타'로 빠지던 것(ADR-0044와 같은 누수).
4. 배당수익률 — 크기로 단위를 추측해 0.25% 이하 종목을 100배로 읽던 것.
5. TTM — 항목마다 '자기 최근 4개 분기'를 합해 기간이 어긋나던 것.

전부 네트워크 없이 돈다. 가짜 info의 숫자는 2026-11-30 실측(yfinance 1.5.1)에서 왔다.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

import pandas as pd

from src.data import base
from src.data.models import SourceUnavailable

# ── 2026-11-30 실측 info (필요한 키만) ─────────────────────────────────────
GOOGL_INFO = {
    "longName": "Alphabet Inc.", "sharesOutstanding": 5_888_000_000,
    "impliedSharesOutstanding": 12_294_000_000, "marketCap": 3_380_358_152_192,
    "currentPrice": 274.96, "trailingPE": 14.26, "dividendYield": 0.32,
    "dividendRate": 0.88, "trailingAnnualDividendYield": 0.0031490296,
    "financialCurrency": "USD", "currency": "USD",
}
AAPL_INFO = {
    "longName": "Apple Inc.", "sharesOutstanding": 14_532_182_000,
    "impliedSharesOutstanding": 14_532_182_000, "marketCap": 5_210_368_901_120,
    "currentPrice": 358.54, "trailingPE": 39.6, "dividendYield": 0.3, "dividendRate": 1.08,
    "trailingAnnualDividendYield": 0.002981045,
    "financialCurrency": "USD", "currency": "USD",
}
TSM_INFO = {   # ADR — 재무 TWD · 주가 USD
    "longName": "Taiwan Semiconductor", "sharesOutstanding": 5_186_472_994,
    "impliedSharesOutstanding": 5_186_472_994, "marketCap": 1_832_588_279_808,
    "currentPrice": 353.34, "dividendYield": 1.07, "dividendRate": 3.77,
    "trailingAnnualDividendYield": 0.08179004,      # TWD 배당 ÷ USD 주가 — 오염돼 있다
    "financialCurrency": "TWD", "currency": "USD",
}


class _InfoTicker:
    def __init__(self, info):
        self.info = info


def _metrics(info: dict) -> dict:
    """`fetch_info_metrics`의 캐시를 건너뛰고 본체만 부른다."""
    with patch("src.data.base.yf.Ticker", lambda t: _InfoTicker(dict(info))):
        return base.fetch_info_metrics.__wrapped__("X")


# ── 1. 주식수 ─────────────────────────────────────────────────────────────
class CompanyWideSharesTests(unittest.TestCase):
    def test_multi_class_uses_implied_company_wide_shares(self):
        m = _metrics(GOOGL_INFO)
        self.assertEqual(m["shares"], 12_294_000_000)
        self.assertEqual(m["shares_class"], 5_888_000_000)

    def test_single_class_is_unchanged(self):
        self.assertEqual(_metrics(AAPL_INFO)["shares"], 14_532_182_000)

    def test_without_implied_falls_back_to_market_cap_over_price(self):
        info = {k: v for k, v in GOOGL_INFO.items() if k != "impliedSharesOutstanding"}
        self.assertAlmostEqual(_metrics(info)["shares"] / 12_294_000_000, 1.0, places=3)

    def test_last_resort_is_class_shares(self):
        info = {"sharesOutstanding": 100.0, "trailingPE": 10.0}
        self.assertEqual(_metrics(info)["shares"], 100.0)

    def test_nothing_gives_none(self):
        self.assertIsNone(_metrics({"trailingPE": 10.0})["shares"])

    def test_adr_is_unchanged(self):
        """ADR은 야후가 증서 단위로 셈 — 세 값이 같아 이 변경이 아무것도 안 한다."""
        self.assertEqual(_metrics(TSM_INFO)["shares"], 5_186_472_994)


# ── 4. 배당수익률 ─────────────────────────────────────────────────────────
class DividendYieldTests(unittest.TestCase):
    def test_low_percent_yield_is_not_inflated(self):
        """0.20(=0.20%) → 0.002. 예전 규칙은 0.25 이하라 소수로 보고 20%로 읽었다."""
        y = base._info_div_yield({"dividendYield": 0.20})
        self.assertAlmostEqual(y, 0.002)

    def test_rate_over_price_comes_first(self):
        y = base._info_div_yield({"dividendRate": 0.88, "currentPrice": 274.96,
                                  "dividendYield": 0.32})
        self.assertAlmostEqual(y, 0.88 / 274.96)

    def test_adr_ignores_contaminated_trailing_yield(self):
        y = base._info_div_yield({k: v for k, v in TSM_INFO.items() if k != "dividendRate"})
        self.assertAlmostEqual(y, 0.0107)

    def test_cross_check_picks_the_matching_unit(self):
        """dividendYield가 혹시 소수로 와도 trailing과 맞는 단위를 고른다."""
        y = base._info_div_yield({"dividendYield": 0.0032,
                                  "trailingAnnualDividendYield": 0.0031,
                                  "financialCurrency": "USD", "currency": "USD"})
        self.assertAlmostEqual(y, 0.0032)

    def test_no_material_gives_none(self):
        self.assertIsNone(base._info_div_yield({}))

    def test_metrics_use_it(self):
        self.assertAlmostEqual(_metrics(GOOGL_INFO)["div_yield"], 0.88 / 274.96)


# ── 5. TTM 공통 창 ────────────────────────────────────────────────────────
Q = pd.to_datetime(["2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"])


class _QTicker:
    def __init__(self, qinc, qbs=None, qcf=None):
        self.quarterly_income_stmt = qinc
        self.quarterly_balance_sheet = qbs if qbs is not None else pd.DataFrame()
        self.quarterly_cashflow = qcf if qcf is not None else pd.DataFrame()


def _qinc(net_income, cols=Q):
    return pd.DataFrame({c: {"Total Revenue": 100.0, "Net Income": ni}
                         for c, ni in zip(cols, net_income)})


class TtmCommonWindowTests(unittest.TestCase):
    def test_complete_window_matches_the_old_sum(self):
        ttm, _ = base.extract_ttm(_QTicker(_qinc([1, 2, 3, 4, 5])), None)
        self.assertEqual(ttm["revenue"], 400.0)
        self.assertEqual(ttm["net_income"], 14.0)

    def test_latest_quarter_missing_net_income_is_not_shifted(self):
        """예전엔 순이익만 한 분기 앞 창(Q2'25~Q1'26)을 합했다."""
        ttm, w = base.extract_ttm(_QTicker(_qinc([1, 2, 3, 4, float("nan")])), None)
        self.assertIsNone(ttm)
        self.assertTrue(any("순이익" in x for x in w), w)

    def test_gap_in_quarters_is_not_summed(self):
        cols = pd.to_datetime(["2025-03-31", "2025-06-30", "2025-12-31", "2026-03-31",
                               "2026-06-30"])           # 9월 분기가 통째로 없다
        df = _qinc([1, 2, 3, 4, 5], cols=cols)
        ttm, w = base.extract_ttm(_QTicker(df), None)
        self.assertIsNone(ttm)
        self.assertTrue(any("연속" in x for x in w), w)

    def test_partial_quarterly_eps_is_silent_when_shares_rebuild_it(self):
        """실측 AAPL: 분기 EPS 한 칸이 비어 거짓 경고가 떴다 — EPS는 순이익/주식수로 다시 정한다."""
        df = _qinc([1, 2, 3, 4, 5])
        df.loc["Basic EPS"] = [0.1, 0.2, 0.3, 0.4, float("nan")]
        ttm, w = base.extract_ttm(_QTicker(df), 10.0)
        self.assertAlmostEqual(ttm["eps"], 1.4)
        self.assertFalse(any("EPS" in x for x in w), w)

    def test_lumpy_dividends_fall_back_to_annual_without_a_warning(self):
        """실측 SK하이닉스·NAVER: 한국은 배당이 연 1~2회라 분기 칸이 비는 것이 정상인데
        '데이터 품질 경고'가 종목마다 떴다. 연간 값으로 내려가되(TTM에 넣지 않는다) 알리지 않는다."""
        row = base._ITEM_CANDIDATES["dividends_paid"][0]
        nan = float("nan")
        qcf = pd.DataFrame({c: {row: v} for c, v in zip(Q, [nan, 50.0, nan, nan, nan])})
        ttm, w = base.extract_ttm(_QTicker(_qinc([1, 2, 3, 4, 5]), qcf=qcf), None)
        self.assertNotIn("dividends_paid", ttm.index)      # 한 분기 값으로 12개월을 지어내지 않는다
        self.assertFalse(any("배당" in x for x in w), w)

    def test_a_blank_quarter_in_a_steady_flow_still_warns(self):
        """매출처럼 매 분기 있어야 할 항목이 비면 여전히 말한다 — 배당 예외가 번지지 않게."""
        df = _qinc([1, 2, 3, 4, 5])
        df.loc["Total Revenue", df.columns[-2]] = float("nan")
        ttm, w = base.extract_ttm(_QTicker(df), None)
        self.assertNotIn("revenue", ttm.index)
        self.assertTrue(any("매출" in x for x in w), w)

    def test_stock_items_take_the_latest_value(self):
        qbs = pd.DataFrame({c: {"Total Assets": float(i)} for i, c in enumerate(Q)})
        ttm, _ = base.extract_ttm(_QTicker(_qinc([1, 2, 3, 4, 5]), qbs=qbs), None)
        self.assertEqual(ttm["total_assets"], 4.0)


# ── 2. 재무상태표 주식수 폴백 ─────────────────────────────────────────────
class StatementSharesTests(unittest.TestCase):
    def test_latest_ordinary_shares(self):
        qbs = pd.DataFrame({Q[-2]: {"Ordinary Shares Number": 12.1e9},
                            Q[-1]: {"Ordinary Shares Number": 12.294e9}})
        self.assertEqual(base.shares_from_balance_sheet(qbs), 12.294e9)

    def test_share_issued_when_ordinary_missing(self):
        qbs = pd.DataFrame({Q[-1]: {"Share Issued": 7e8}})
        self.assertEqual(base.shares_from_balance_sheet(qbs), 7e8)

    def test_none_when_absent(self):
        self.assertIsNone(base.shares_from_balance_sheet(pd.DataFrame()))
        self.assertIsNone(base.shares_from_balance_sheet(None))

    def test_ttm_task_takes_shares_from_statement_only_when_needed(self):
        qbs = pd.DataFrame({c: {"Ordinary Shares Number": 10.0} for c in Q})
        tk = _QTicker(_qinc([1, 2, 3, 4, 5]), qbs=qbs)
        ttm, _, shares, from_stmt = base.extract_ttm_and_shares(tk, None)
        self.assertEqual((shares, from_stmt), (10.0, True))
        self.assertAlmostEqual(ttm["eps"], 14.0 / 10.0)
        _, _, shares, from_stmt = base.extract_ttm_and_shares(tk, 7.0)
        self.assertEqual((shares, from_stmt), (7.0, False))


# ── 2·3. USProvider.load 경로 ─────────────────────────────────────────────
def _prices():
    idx = pd.date_range("2025-01-01", periods=300, freq="D")
    return pd.Series([100.0] * 300, index=idx)


def _fin():
    return pd.DataFrame({"revenue": [1e10, 1.1e10, 1.2e10], "net_income": [1e9, 1.1e9, 1.2e9],
                         "total_equity": [5e9, 5.5e9, 6e9]}, index=[2023, 2024, 2025])


EMPTY_METRICS = {"name": "ZZZ", "market_cap": None, "price": None, "per": None, "pbr": None,
                 "shares": None, "shares_class": None, "sector": None, "industry": None,
                 "financial_currency": None, "currency": None}

SP1500 = pd.DataFrame({"Symbol": ["AAPL", "SMCI6"], "Sector": ["Information Technology"] * 2,
                       "SubIndustry": ["x", "y"], "Index": ["S&P 500", "S&P 600"]})


class _UsHarness:
    def __init__(self, *, info=None, stmt_shares=None, price_ok=True, symbol="SMCI6",
                 sp1500=SP1500, peer_sources=()):
        self.info = EMPTY_METRICS if info is None else info
        self.stmt_shares, self.price_ok = stmt_shares, price_ok
        self.symbol, self.sp1500 = symbol, sp1500
        self.ttm_calls: list = []
        self.peer_sources: list = list(peer_sources)
        self._p: list = []

    def _ttm(self, sym, shares, naver=None):
        if naver is not None:
            from src.data.naver_us import reconcile_shares
            shares = reconcile_shares(self.stmt_shares, naver)
            if not shares:
                return None, [], None, False
        self.ttm_calls.append(shares)
        if shares:
            return pd.Series({"net_income": 1.2e9}), ["TTM경고"], float(shares), False
        if self.stmt_shares:
            return pd.Series({"net_income": 1.2e9}), ["TTM경고"], self.stmt_shares, True
        return pd.Series({"net_income": 1.2e9}), ["TTM경고"], None, False

    def _peers(self):
        df = pd.DataFrame()
        df.attrs["sources"] = self.peer_sources
        return df

    def _price(self, sym):
        if not self.price_ok:
            raise ValueError(f"'{sym}' 시세·재무 데이터를 찾을 수 없습니다 — 상장폐지")
        return _prices(), _prices(), []

    def __enter__(self):
        sym = self.symbol
        targets = {
            "find_us": lambda q: pd.DataFrame(columns=["Symbol", "Name", "Sector", "SubIndustry"]),
            "_us_etf_name": lambda q: None,
            "fetch_metrics": lambda s, details=False: dict(self.info),
            "_ai_classify_us": lambda n, h: (None, None, None, None),
            "extract_financials": lambda tk: (_fin(), []),
            "_us_price_pair": self._price,
            "_us_shares_and_ttm": self._ttm,
            "fetch_index_prices": lambda s, p="5y": _prices(),
            "peers_us_by_sector": lambda s, sec, n=10: ([sym], None),
            "build_peer_table": lambda c, s, labels=None: self._peers(),
            "trim_peers": lambda df, s, n, self_mcap=None: df,
            "fill_self_from_financials": lambda p, *a, **k: p,
            "get_sp1500": lambda: self.sp1500,
        }
        for name, fn in targets.items():
            p = patch(f"src.data.us_provider.{name}", fn, create=True)
            p.start()
            self._p.append(p)
        p = patch("src.data.universe.get_sp1500", lambda: self.sp1500)
        p.start()
        self._p.append(p)
        self._p += _fresh_sp1500_lookup()
        return self

    def __exit__(self, *exc):
        for p in reversed(self._p):
            p.stop()
        return False


def _fresh_sp1500_lookup():
    """가짜 S&P 1500 표는 몇 줄뿐이다 — 실제 코드는 얇은 표를 '위키를 일부 못 받은 것'으로 보고
    그 뒤 10분간 조회를 건너뛴다(`universe._sp1500_or_none`). 테스트끼리 그 기억이 새지 않게
    비우고, 얇다는 판정도 끈다. 그 판정 자체는 `test_audit_review_fixes.py`가 따로 지킨다."""
    from src.data import universe
    universe._sp1500_failed_at = None
    ps = [patch("src.data.universe.SP1500_MIN_ROWS", -1)]
    for p in ps:
        p.start()
    return ps


def _us_load(**kw):
    from src.data.us_provider import USProvider
    h = _UsHarness(**kw)
    with h:
        return USProvider().load(h.symbol, peer_count=5), h


class InfoOutageTests(unittest.TestCase):
    def test_empty_info_with_statement_shares_still_analyzes(self):
        d, h = _us_load(stmt_shares=2e8)
        self.assertEqual(d.shares_outstanding, 2e8)
        self.assertEqual(d.market_cap, 100.0 * 2e8)
        self.assertTrue(any("재무상태표" in w for w in d.warnings), d.warnings)
        self.assertTrue(any("받지 못" in w and "컨센서스" in w for w in d.warnings), d.warnings)
        self.assertFalse(any("소형주에 흔함" in w for w in d.warnings), d.warnings)

    def test_naver_values_are_named_as_naver(self):
        info = dict(EMPTY_METRICS, per=26.8, pbr=10.7, target_mean=100.0, recomm_mean_yf=2.0,
                    price=100.0, source="네이버금융")
        d, _ = _us_load(info=info, stmt_shares=2e8)
        self.assertEqual(d.market_cap, 100.0 * 2e8)
        self.assertEqual(d.official["source"], "네이버금융")
        self.assertEqual(d.consensus.source, "네이버금융")
        self.assertTrue(any("네이버금융 값으로" in w for w in d.warnings), d.warnings)
        self.assertFalse(any("빠집니다" in w and "컨센서스·공식" in w for w in d.warnings), d.warnings)

    def test_naver_market_cap_of_one_class_is_not_used(self):
        """네이버 시총은 그 종류의 주식만 셀 수 있다 — 전 클래스 주식수로 다시 곱한다."""
        info = dict(EMPTY_METRICS, per=26.8, price=100.0, market_cap=1e9, financial_currency="USD",
                    source="네이버금융")
        d, _ = _us_load(info=info, stmt_shares=2e8)
        self.assertEqual(d.market_cap, 100.0 * 2e8)

    def test_foreign_company_opens_with_naver_currency(self):
        """대만 회사: 재무는 TWD, 주가는 USD. 주식수는 증서 기준(시총 ÷ 가격)이어야 한다."""
        info = dict(EMPTY_METRICS, per=22.9, price=100.0, market_cap=1e12, adr=True,
                    financial_currency="TWD", source="네이버금융")
        d, h = _us_load(info=info, stmt_shares=5e10, symbol="TSMX")
        self.assertEqual(h.ttm_calls, [1e10])
        self.assertEqual((d.market_cap, d.financial_currency), (1e12, "TWD"))
        self.assertIn("네이버", d.official["데이터출처"]["주식수·시가총액"])
        self.assertTrue(any("네이버금융 값으로" in w for w in d.warnings), d.warnings)

    def test_dollar_reporting_adr_is_not_multiplied(self):
        """BP처럼 달러로 공시해도 증서는 증서다 — 통화만 보고 지나치면 시총이 여섯 배가 된다."""
        info = dict(EMPTY_METRICS, per=12.0, price=100.0, market_cap=1e11, adr=True,
                    financial_currency="USD", source="네이버금융")
        d, _ = _us_load(info=info, stmt_shares=6e9, symbol="BPX")
        self.assertEqual(d.market_cap, 1e11)

    def test_unexplained_share_count_stops_instead_of_guessing(self):
        info = dict(EMPTY_METRICS, per=12.0, price=100.0, market_cap=1e11, adr=False,
                    financial_currency="USD", source="네이버금융")
        with self.assertRaises(SourceUnavailable):
            _us_load(info=info, stmt_shares=2e9, symbol="LBTX")

    def test_mixed_peer_sources_are_told(self):
        info = dict(EMPTY_METRICS, market_cap=3e10, price=100.0, per=25.0, shares=3e8,
                    shares_class=3e8, financial_currency="USD", currency="USD")
        d, _ = _us_load(info=info, peer_sources=("Yahoo Finance", "네이버금융"))
        self.assertEqual(d.official["데이터출처"]["피어 지표"], "Yahoo Finance · 네이버금융")
        self.assertTrue(any("피어" in w and "네이버금융" in w for w in d.warnings), d.warnings)

    def test_empty_info_and_no_statement_shares_is_source_unavailable(self):
        with self.assertRaises(SourceUnavailable):
            _us_load()

    def test_missing_price_keeps_the_delisting_message_first(self):
        with self.assertRaises(ValueError) as cm:
            _us_load(price_ok=False)
        self.assertIn("상장폐지", str(cm.exception))
        self.assertNotIsInstance(cm.exception, SourceUnavailable)

    def test_healthy_info_does_not_take_the_fallback(self):
        info = dict(EMPTY_METRICS, market_cap=3e10, price=100.0, per=25.0, shares=3e8,
                    shares_class=3e8, sector="Technology", financial_currency="USD",
                    currency="USD")
        d, h = _us_load(info=info)
        self.assertEqual(h.ttm_calls, [3e8])
        self.assertEqual(d.shares_outstanding, 3e8)
        self.assertFalse(any("재무상태표" in w for w in d.warnings), d.warnings)

    def test_unverifiable_currency_outside_sp1500_is_not_guessed(self):
        """info가 없으면 재무 통화를 모른다 — ADR일 수 있는 지수 밖 종목은 계산하지 않는다."""
        with self.assertRaises(SourceUnavailable):
            _us_load(stmt_shares=2e8, symbol="TSMX")

    def test_class_gap_is_reported(self):
        info = dict(EMPTY_METRICS, market_cap=1.229e12, price=100.0, per=14.0,
                    shares=1.229e10, shares_class=5.888e9, financial_currency="USD",
                    currency="USD", sector="Communication Services")
        d, _ = _us_load(info=info)
        self.assertTrue(any("전 클래스" in w for w in d.warnings), d.warnings)


class SectorOfficialTests(unittest.TestCase):
    def _info(self, sector):
        return dict(EMPTY_METRICS, market_cap=3e10, price=100.0, per=25.0, shares=3e8,
                    shares_class=3e8, sector=sector, financial_currency="USD", currency="USD")

    def test_sp600_member_gets_its_gics_sector(self):
        d, _ = _us_load(info=self._info("Technology"))
        self.assertEqual(d.sector_official, "Information Technology")
        self.assertEqual(d.sector, "Technology")      # 표시용은 건드리지 않는다

    def test_outside_sp1500_uses_the_mapping(self):
        d, _ = _us_load(info=self._info("Healthcare"), symbol="OUTX")
        self.assertEqual(d.sector_official, "Health Care")

    def test_unmapped_label_is_kept_and_reported(self):
        d, _ = _us_load(info=self._info("Shell Companies"), symbol="OUTX")
        self.assertEqual(d.sector_official, "Shell Companies")
        self.assertTrue(any("Shell Companies" in w for w in d.warnings), d.warnings)


class GicsLookupTests(unittest.TestCase):
    def setUp(self):
        for p in _fresh_sp1500_lookup():
            self.addCleanup(p.stop)
        from src.data import universe
        self.addCleanup(setattr, universe, "_sp1500_failed_at", None)

    def test_lookup_order(self):
        from src.data import universe
        with patch("src.data.universe.get_sp1500", lambda: SP1500):
            self.assertEqual(universe.gics_sector_us("SMCI6", "Technology"),
                             ("Information Technology", "sp1500"))
            self.assertEqual(universe.gics_sector_us("OUTX", "Consumer Cyclical"),
                             ("Consumer Discretionary", "map"))
            self.assertEqual(universe.gics_sector_us("OUTX", "Weird"), ("Weird", "raw"))

    def test_sp1500_failure_degrades_to_mapping(self):
        from src.data import universe

        def boom():
            raise RuntimeError("offline")
        with patch("src.data.universe.get_sp1500", boom):
            self.assertEqual(universe.gics_sector_us("SMCI6", "Technology"),
                             ("Information Technology", "map"))


if __name__ == "__main__":
    unittest.main()
