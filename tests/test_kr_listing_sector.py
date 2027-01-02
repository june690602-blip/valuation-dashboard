"""업종분류 원천이 끊겼을 때 KR 상장목록이 버티는가 (2026-09-18 장애).

fdr의 `KRX-DESC`는 **그날 날짜의 CSV 한 장**을 본다. 캐시 저장소가 2026-09-17을 끝으로
desc 발행을 멈추자 404가 났고, 옛 코드는 그 실패를 `except Exception: pass`로 삼킨 뒤
`Sector`를 NaN으로 채웠다. 업종이 빈 목록은 정상처럼 흘러가 24시간 캐시에 앉았고,
**KR 회귀 계수가 6일간 0행**이었다(워크플로 빨간불로만 드러났다).

검사하는 것은 셋이다 — 물러나 받는가 · 못 받으면 말하는가 · 나쁜 목록을 캐시에 남기지
않는가. **네트워크는 타지 않는다**(CI가 원천 장애로 빨간불이 되면 아무도 안 믿는다).
"""
from __future__ import annotations

import unittest
from datetime import date, timedelta
from unittest.mock import patch

import pandas as pd

from src.data import universe as U


def _desc_frame():
    return pd.DataFrame({"Code": ["005930", "000660"],
                         "Name": ["삼성전자", "SK하이닉스"],
                         "Industry": ["전자부품 제조업", "반도체 제조업"],
                         "Sector": ["전기전자", "전기전자"]})


def _base_frame():
    return pd.DataFrame({"Code": ["005930", "000660"],
                         "Name": ["삼성전자", "SK하이닉스"],
                         "Market": ["KOSPI", "KOSPI"],
                         "Marcap": [1_000, 900], "Stocks": [10, 9], "Close": [100, 90]})


class KrxDescFallbackTests(unittest.TestCase):
    def test_walks_back_to_the_latest_available_day(self):
        """최신 파일이 없으면 있는 날짜까지 물러난다 — 업종은 하루 단위로 바뀌지 않는다."""
        asked = []

        def fake_read_csv(url, **kw):
            asked.append(url)
            if len(asked) <= 3:
                raise OSError("HTTP Error 404: Not Found")
            return _desc_frame()

        with patch.object(U.pd, "read_csv", side_effect=fake_read_csv):
            got = U._krx_desc_recent()

        self.assertIsNotNone(got)
        self.assertEqual(len(asked), 4)
        used = (date.today() - timedelta(days=3)).isoformat()
        self.assertIn(used, asked[-1])

    def test_gives_up_after_the_window_instead_of_looping_forever(self):
        with patch.object(U.pd, "read_csv", side_effect=OSError("404")) as m:
            self.assertIsNone(U._krx_desc_recent())
        self.assertEqual(m.call_count, U.KRX_DESC_LOOKBACK_DAYS)

    def test_fdr_failure_falls_back(self):
        with patch("FinanceDataReader.StockListing", side_effect=OSError("404")), \
             patch.object(U, "_krx_desc_recent", return_value=_desc_frame()) as fb:
            got = U._krx_desc()
        self.assertTrue(fb.called)
        self.assertIn("Industry", got.columns)


class SilentlyEmptyDescTests(unittest.TestCase):
    """업종이 **빈 표가 정상처럼** 온다 (2027-01-02 운영 장애).

    fdr 0.9.211은 KIND가 403을 내면 예외 대신 경고만 하고 `Industry`를 비워 돌려준다.
    렌더 서버가 그 403을 맞는다. 목록이 캐시에 못 남아 종목을 열 때마다 10초씩 다시
    받았고, 업종이 비어 피어가 사라졌다. 캐시 저장소의 그날 파일도 똑같이 비어 있었다.
    """

    @staticmethod
    def _blank():
        return _desc_frame().assign(Industry=None)

    def test_skips_a_day_whose_industry_is_blank(self):
        with patch.object(U.pd, "read_csv", side_effect=[self._blank(), _desc_frame()]) as m:
            got = U._krx_desc_recent()
        self.assertEqual(m.call_count, 2)
        self.assertEqual(got["Industry"].notna().sum(), 2)

    def test_blank_from_both_is_reported_as_missing(self):
        with patch("FinanceDataReader.StockListing", return_value=self._blank()), \
             patch.object(U, "_krx_desc_recent", return_value=None):
            self.assertIsNone(U._krx_desc())

    def test_does_not_knock_on_krx_when_the_file_is_there(self):
        """KRX는 자동 조회가 잦은 IP를 하루 막는다 — 파일로 되는 일에 두드리지 않는다."""
        with patch("FinanceDataReader.StockListing") as krx, \
             patch.object(U, "_krx_desc_recent", return_value=_desc_frame()):
            self.assertIsNotNone(U._krx_desc())
        krx.assert_not_called()


class ListingWhenKrxIsDownTests(unittest.TestCase):
    def test_uses_the_recent_file_instead_of_failing_every_korean_stock(self):
        with patch("FinanceDataReader.StockListing", side_effect=OSError("막힘")), \
             patch.object(U, "KRX_RETRY_WAITS", ()), \
             patch.object(U, "_krx_listing_recent", return_value=_base_frame()), \
             patch.object(U, "_krx_desc_recent", return_value=_desc_frame()):
            out = U.get_kr_listing.__wrapped__()
        self.assertEqual(len(out), 2)
        self.assertEqual(out["Sector"].notna().sum(), 2)


class KrListingSectorTests(unittest.TestCase):
    def test_sector_survives_when_fdr_desc_is_down(self):
        """fdr이 404를 내도 목록에 업종이 붙는다 — 이것이 계수 빌드의 입력이다."""
        def fake_listing(market):
            if market == "KRX":
                return _base_frame()
            raise OSError("HTTP Error 404: Not Found")

        with patch("FinanceDataReader.StockListing", side_effect=fake_listing), \
             patch.object(U, "_krx_desc_recent", return_value=_desc_frame()):
            out = U.get_kr_listing.__wrapped__()

        self.assertEqual(out["Sector"].notna().sum(), 2)
        self.assertEqual(out.loc[out["Code"] == "005930", "Sector"].iloc[0], "전자부품 제조업")
        self.assertEqual(out.loc[out["Code"] == "005930", "SubSector"].iloc[0], "전기전자")

    def test_says_so_when_industry_is_unavailable(self):
        """둘 다 실패하면 **말한다**. 조용한 실패가 이 장애를 6일간 숨겼다."""
        def fake_listing(market):
            if market == "KRX":
                return _base_frame()
            raise OSError("404")

        with patch("FinanceDataReader.StockListing", side_effect=fake_listing), \
             patch.object(U, "_krx_desc_recent", return_value=None), \
             patch("builtins.print") as say:
            out = U.get_kr_listing.__wrapped__()

        self.assertTrue(out["Sector"].isna().all())
        said = " ".join(str(c.args[0]) for c in say.call_args_list if c.args)
        self.assertIn("업종분류", said)


class KrListingCacheGuardTests(unittest.TestCase):
    """업종 없는 목록이 24시간 캐시에 눌러앉으면 그동안 KR이 통째로 죽는다."""

    def test_rejects_listing_without_sector(self):
        df = pd.DataFrame({"Code": [f"{i:06d}" for i in range(1500)],
                           "Sector": [None] * 1500})
        self.assertFalse(U._kr_listing_usable(df))

    def test_accepts_listing_with_mostly_filled_sector(self):
        sectors = ["제조업"] * 1440 + [None] * 60      # 96% — 실측 커버리지
        df = pd.DataFrame({"Code": [f"{i:06d}" for i in range(1500)], "Sector": sectors,
                           "Marcap": [1_000.0] * 1500})
        self.assertTrue(U._kr_listing_usable(df))

    def test_rejects_suspiciously_short_listing(self):
        df = pd.DataFrame({"Code": ["005930"], "Sector": ["제조업"], "Marcap": [1_000.0]})
        self.assertFalse(U._kr_listing_usable(df))

    def test_rejects_listing_without_marcap(self):
        """업종이 멀쩡해도 시총이 비면 거부한다 — 2026-11-28부터 계수가 이것으로 0행이었다."""
        df = pd.DataFrame({"Code": [f"{i:06d}" for i in range(1500)],
                           "Sector": ["제조업"] * 1500, "Marcap": [float("nan")] * 1500})
        self.assertFalse(U._kr_listing_usable(df))


# ── 시총이 빈 상장목록 (2026-11-28 장애) ─────────────────────────────────────
# 원천(fdr 캐시 저장소)이 '아직 시세가 없는 날'의 파일에 값 대신 `-`를 넣기 시작했다.
# 업종은 멀쩡한데 `Marcap`이 전부 NaN · `Close`가 "-"라, 계수 빌드의 `Marcap > 0`에서
# 0행이 됐고(9회 연속 빨간불) 런타임 피어 선정의 규모 근접도 함께 죽었다.

def _blank_marcap_frame():
    """원천이 실제로 낸 모양 — 종목·주식수는 있고 시세 칸만 빈다."""
    return pd.DataFrame({"Code": ["005930", "000660"], "Name": ["삼성전자", "SK하이닉스"],
                         "Market": ["KOSPI", "KOSPI"], "Marcap": [float("nan")] * 2,
                         "Stocks": [5_846_278_608, 728_002_365], "Close": ["-", "-"]})


def _dated_frame():
    """날짜별 CSV를 `index_col=0, dtype={"Code": str}`로 읽은 모양."""
    return pd.DataFrame({"Code": ["005930", "000660"], "Name": ["삼성전자", "SK하이닉스"],
                         "Market": ["KOSPI", "KOSPI"],
                         "Marcap": [1_043_560_731_528_000, 781_719_796_858_000],
                         "Stocks": [5_846_278_608, 728_002_365], "Close": [178_500, 1_106_000]})


class MarcapUsableTests(unittest.TestCase):
    def test_all_nan_is_not_usable(self):
        self.assertFalse(U._marcap_usable(_blank_marcap_frame()))

    def test_filled_is_usable(self):
        self.assertTrue(U._marcap_usable(_dated_frame()))

    def test_dash_strings_count_as_missing(self):
        df = _dated_frame().assign(Marcap=["-", "-"])
        self.assertFalse(U._marcap_usable(df))

    def test_missing_column_is_not_usable(self):
        self.assertFalse(U._marcap_usable(_dated_frame().drop(columns="Marcap")))


class KrxListingRecentTests(unittest.TestCase):
    def test_skips_blank_days_and_uses_the_latest_with_marcap(self):
        """오늘·어제·그제(주말)가 비어 있으면 건너뛰고 그 앞 날짜를 쓴다."""
        asked = []

        def fake_read_csv(url, **kw):
            asked.append(url)
            return _blank_marcap_frame() if len(asked) <= 3 else _dated_frame()

        with patch.object(U.pd, "read_csv", side_effect=fake_read_csv), \
             patch("builtins.print") as say:
            got = U._krx_listing_recent()

        self.assertIsNotNone(got)
        self.assertTrue(U._marcap_usable(got))
        self.assertEqual(len(asked), 4)
        used = (date.today() - timedelta(days=3)).isoformat()
        self.assertIn(used, asked[-1])
        said = " ".join(str(c.args[0]) for c in say.call_args_list if c.args)
        self.assertIn(used, said, "어느 날짜 것을 쓰는지 남겨야 한다")

    def test_reads_code_as_string(self):
        """앞자리 0이 살아야 한다 — 005930이 5930이 되면 조인이 전부 빗나간다."""
        seen = {}

        def fake_read_csv(url, **kw):
            seen.update(kw)
            return _dated_frame()

        with patch.object(U.pd, "read_csv", side_effect=fake_read_csv), \
             patch("builtins.print"):
            U._krx_listing_recent()
        self.assertEqual(seen.get("dtype", {}).get("Code"), str)

    def test_missing_files_are_skipped_too(self):
        calls = []

        def fake_read_csv(url, **kw):
            calls.append(url)
            if len(calls) == 1:
                raise OSError("HTTP Error 404: Not Found")
            return _dated_frame()

        with patch.object(U.pd, "read_csv", side_effect=fake_read_csv), \
             patch("builtins.print"):
            self.assertIsNotNone(U._krx_listing_recent())
        self.assertEqual(len(calls), 2)

    def test_gives_up_after_the_window(self):
        with patch.object(U.pd, "read_csv", return_value=_blank_marcap_frame()) as m:
            self.assertIsNone(U._krx_listing_recent())
        self.assertEqual(m.call_count, U.KRX_LISTING_LOOKBACK_DAYS)

    def test_window_is_short_because_marcap_moves_daily(self):
        """시총은 업종과 달리 날마다 바뀐다 — 업종의 45일을 그대로 쓰면 안 된다."""
        self.assertLess(U.KRX_LISTING_LOOKBACK_DAYS, U.KRX_DESC_LOOKBACK_DAYS)
        self.assertGreaterEqual(U.KRX_LISTING_LOOKBACK_DAYS, 7, "연휴는 넘겨야 한다")


class KrListingMarcapFallbackTests(unittest.TestCase):
    def setUp(self):
        """업종은 날짜별 파일에서 온다 — 여기서 재는 것은 시총 쪽이다."""
        desc = patch.object(U, "_krx_desc_recent", return_value=_desc_frame())
        desc.start()
        self.addCleanup(desc.stop)

    def _fake_fdr(self, base):
        def listing(market):
            if market == "KRX":
                return base
            return _desc_frame()
        return listing

    def test_blank_marcap_is_replaced_by_a_recent_day(self):
        with patch("FinanceDataReader.StockListing",
                   side_effect=self._fake_fdr(_blank_marcap_frame())), \
             patch.object(U, "_krx_listing_recent", return_value=_dated_frame()):
            out = U.get_kr_listing.__wrapped__()

        self.assertTrue((out["Marcap"] > 0).all())
        sam = out[out["Code"] == "005930"].iloc[0]
        self.assertEqual(sam["Close"], 178_500, "시총·종가는 같은 날 것이어야 한다")
        self.assertEqual(sam["Sector"], "전자부품 제조업", "업종은 그대로 붙어야 한다")

    def test_says_so_when_no_recent_day_has_marcap(self):
        """창 안에 쓸 파일이 없으면 원래 목록으로 가되 **말한다**."""
        with patch("FinanceDataReader.StockListing",
                   side_effect=self._fake_fdr(_blank_marcap_frame())), \
             patch.object(U, "_krx_listing_recent", return_value=None), \
             patch("builtins.print") as say:
            out = U.get_kr_listing.__wrapped__()

        self.assertEqual(len(out), 2)
        self.assertTrue(out["Marcap"].isna().all())
        said = " ".join(str(c.args[0]) for c in say.call_args_list if c.args)
        self.assertIn("시총", said)

    def test_a_healthy_listing_never_walks_back(self):
        """정상 목록이면 날짜별 파일을 한 번도 요청하지 않는다."""
        with patch("FinanceDataReader.StockListing",
                   side_effect=self._fake_fdr(_base_frame())), \
             patch.object(U, "_krx_listing_recent") as fb, \
             patch.object(U.pd, "read_csv") as rc:
            out = U.get_kr_listing.__wrapped__()

        fb.assert_not_called()
        rc.assert_not_called()
        self.assertEqual(out["Marcap"].tolist(), [1_000, 900])
        self.assertEqual(out["Close"].tolist(), [100, 90])


if __name__ == "__main__":
    unittest.main()
