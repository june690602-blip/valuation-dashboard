"""감사 고침을 합친 뒤 독립 검토가 찾은 것들 — 파일 경계를 넘는 결함이라 따로 지킨다.

㉠ `fetch_info_metrics`의 캐시 이름을 올리면 안 된다. 그 캐시는 밤 계수 빌드의 원천 기억
   (ADR-0051)이라, 끊기면 야후 예산이 US에서 바닥나 KR 계수가 야후 다리 없이 나간다.
   대신 옛 스키마 항목은 읽는 쪽(`_shares_from_info`)이 가린다.
㉡ S&P 1500 표 조회는 S&P 500 밖 종목의 요청 경로에 있다 — 실패를 기억하지 않으면
   그런 조회마다 위키 타임아웃(최대 60초)이 붙는다.
㉢ AI 엔드포인트의 잘못된 `market`은 500이 아니라 400이다(분석 API와 같은 분류).
"""
from __future__ import annotations

import time
import types
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

import server
from src.data import universe as U
from src.data import us_provider as P
from tests.test_server_hardening import _call

ROOT = Path(__file__).resolve().parents[1]


class InfoCacheNameTests(unittest.TestCase):
    def test_cache_name_is_not_bumped(self):
        src = (ROOT / "src" / "data" / "base.py").read_text(encoding="utf-8")
        self.assertIn('@file_cache("peer_info_v3"', src,
                      "이 이름을 올리면 계수 빌드의 원천 캐시가 통째로 끊긴다(ADR-0051) — "
                      "옛 항목은 us_provider._shares_from_info가 가린다")


class SharesFromInfoTests(unittest.TestCase):
    def test_new_schema_uses_its_shares(self):
        info = {"shares": 12.1e9, "shares_class": 5.87e9, "market_cap": 3.3e12, "price": 275.0}
        self.assertEqual(P._shares_from_info(info), 12.1e9)

    def test_new_schema_with_missing_shares_stays_none(self):
        # 새 항목이 주식수를 못 얻은 것은 '못 받음'이다 — 시총으로 지어내지 않고 재무상태표에 맡긴다.
        self.assertIsNone(P._shares_from_info({"shares": None, "shares_class": None}))

    def test_old_schema_ignores_class_count_and_rederives(self):
        # 옛 항목: shares가 조회 클래스 주식수(알파벳 5.87e9). 시총 ÷ 가격 = 12e9가 맞는 값이다.
        info = {"shares": 5.87e9, "market_cap": 3.3e12, "price": 275.0}
        self.assertAlmostEqual(P._shares_from_info(info), 3.3e12 / 275.0)

    def test_old_schema_without_price_gives_none(self):
        self.assertIsNone(P._shares_from_info({"shares": 5.87e9, "market_cap": 3.3e12}))
        self.assertIsNone(P._shares_from_info({"shares": 5.87e9, "market_cap": 3.3e12, "price": 0}))
        self.assertIsNone(P._shares_from_info({}))


class Sp1500FailureMemoTests(unittest.TestCase):
    def setUp(self):
        U._sp1500_failed_at = None
        self.now = [1000.0]
        clock = types.SimpleNamespace(monotonic=lambda: self.now[0], sleep=time.sleep)
        self._clock = mock.patch.object(U, "time", clock)
        self._clock.start()

    def tearDown(self):
        self._clock.stop()
        U._sp1500_failed_at = None

    def _full(self):
        return pd.DataFrame({"Symbol": [f"S{i}" for i in range(1500)],
                             "Sector": ["Information Technology"] * 1500})

    def test_failure_is_remembered_for_the_window(self):
        calls = []

        def boom():
            calls.append(1)
            raise RuntimeError("위키 차단")

        with mock.patch.object(U, "get_sp1500", boom):
            self.assertEqual(U.gics_sector_us("ZZZ", "Technology"),
                             ("Information Technology", "map"))
            self.now[0] += U.SP1500_RETRY_SEC - 1
            U.gics_sector_us("ZZZ", "Technology")
            self.assertEqual(len(calls), 1, "창 안에서는 위키를 다시 두드리지 않는다")
            self.now[0] += 2
            U.gics_sector_us("ZZZ", "Technology")
            self.assertEqual(len(calls), 2, "창이 지나면 다시 시도한다")

    def test_thin_table_is_used_once_then_treated_as_failure(self):
        calls = []
        thin = pd.DataFrame({"Symbol": ["AAA"], "Sector": ["Health Care"]})

        def partial():
            calls.append(1)
            return thin

        with mock.patch.object(U, "get_sp1500", partial):
            self.assertEqual(U.gics_sector_us("AAA", "Healthcare"), ("Health Care", "sp1500"))
            self.assertEqual(U.gics_sector_us("AAA", "Healthcare"), ("Health Care", "map"))
            self.assertEqual(len(calls), 1)

    def test_success_clears_the_memo_and_keeps_calling(self):
        calls = []

        def ok():
            calls.append(1)
            return self._full()

        with mock.patch.object(U, "get_sp1500", ok):
            self.assertEqual(U.gics_sector_us("S7", "Technology"),
                             ("Information Technology", "sp1500"))
            U.gics_sector_us("S8", "Technology")
            self.assertEqual(len(calls), 2)       # 정상일 때는 파일 캐시가 받는다 — 막지 않는다
            self.assertIsNone(U._sp1500_failed_at)


class AiEndpointInputErrorTests(unittest.TestCase):
    def setUp(self):
        server._AI_CACHE.clear()

    def test_bad_market_on_ai_endpoint_is_400(self):
        with mock.patch("src.data.gemini.is_available", return_value=True):
            code, _hdrs, data, _log = _call("GET", "/api/opinion?market=JP&query=AAPL")
        self.assertEqual(code, 400)
        self.assertIn("KR 또는 US", data["error"])

    def test_value_error_from_ai_helper_is_400_with_its_message(self):
        with mock.patch("src.data.gemini.is_available", return_value=True), \
             mock.patch("src.web.serialize.ai_news", side_effect=ValueError("종목을 찾지 못했습니다")):
            code, _hdrs, data, _log = _call("GET", "/api/news_ai?market=KR&query=없는종목")
        self.assertEqual(code, 400)
        self.assertEqual(data["error"], "종목을 찾지 못했습니다")
        self.assertEqual(len(server._AI_CACHE), 0)


if __name__ == "__main__":
    unittest.main()
