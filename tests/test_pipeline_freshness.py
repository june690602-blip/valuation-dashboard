"""분석 결과 메모가 **낡은 시세를 영원히 내보내지 않는다**(2026-11 감사).

운영 실측(2026-11-30): `GET /api/analyze?market=KR&query=005930` →
`price 285500 · asof 2026-09-23 · computed_at 오늘`. 서버의 30분 캐시는 제대로
만료됐는데, 다시 계산할 때 `analyze()`가 `_pipeline` 메모에서 **9월 24일 기동 예열 때의
`d`**를 꺼냈다. `single_flight_memo`에 TTL이 없었고, 적중할 때마다 `move_to_end` 하므로
**자주 조회되는 종목일수록 영원히 안 밀려났다** — 가장 많이 보는 종목이 가장 낡았다.

함께 지키는 것:
- 주가 기준일이 낡으면 `warnings` **끝에** 한 줄을 붙인다(순서는 계약).
- `computed_at`은 한국 시각이다(운영은 UTC 서버).
- `market`은 KR·US만 받는다(예전엔 그 밖의 값이 전부 미국 경로로 갔다).
"""
from __future__ import annotations

import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from unittest.mock import patch

from src.data import cache
from src.data.cache import single_flight_memo


class _FakeClock:
    """`cache._clock`을 갈아 끼우는 가짜 단조 시계."""

    def __init__(self, start: float = 1000.0):
        self.now = start
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self.now

    def advance(self, sec: float) -> None:
        with self._lock:
            self.now += sec


class _Counter:
    def __init__(self, nap: float = 0.0):
        self.calls = 0
        self.nap = nap
        self._lock = threading.Lock()

    def __call__(self, key: str) -> str:
        with self._lock:
            self.calls += 1
            n = self.calls
        if self.nap:
            time.sleep(self.nap)
        return f"{key}#{n}"


class MemoTtlTests(unittest.TestCase):
    def setUp(self):
        self.clock = _FakeClock()
        patcher = patch.object(cache, "_clock", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_entry_past_its_ttl_is_recomputed(self):
        counter = _Counter()
        memo = single_flight_memo(maxsize=8, ttl_sec=60)(counter)

        self.assertEqual(memo("005930"), "005930#1")
        self.clock.advance(61)
        self.assertEqual(memo("005930"), "005930#2", "TTL이 지났는데 옛 값을 돌려줬다")
        self.assertEqual(counter.calls, 2)

    def test_within_the_ttl_it_is_computed_once(self):
        counter = _Counter()
        memo = single_flight_memo(maxsize=8, ttl_sec=60)(counter)

        memo("005930")
        self.clock.advance(59)
        memo("005930")
        self.assertEqual(counter.calls, 1)

    def test_frequent_hits_do_not_extend_the_life(self):
        """적중이 수명을 늘리면 **자주 보는 종목일수록 영원히 낡는다** — 고친 버그 그 자체."""
        counter = _Counter()
        memo = single_flight_memo(maxsize=8, ttl_sec=60)(counter)

        memo("005930")
        for _ in range(5):          # 20초마다 누가 본다 — 총 100초
            self.clock.advance(20)
            memo("005930")
        self.assertGreaterEqual(counter.calls, 2, "적중이 TTL을 연장했다")

    def test_no_ttl_keeps_the_entry_forever(self):
        """`ttl_sec=None`(기본값)은 예전과 같은 동작이다 — 다른 사용처를 깨지 않는다."""
        counter = _Counter()
        memo = single_flight_memo(maxsize=8)(counter)

        memo("005930")
        self.clock.advance(10 ** 9)
        memo("005930")
        self.assertEqual(counter.calls, 1)

    def test_after_expiry_racing_callers_still_compute_once(self):
        """만료 뒤에도 single-flight는 그대로다 — 여섯 명이 동시에 와도 한 번."""
        counter = _Counter(nap=0.1)
        memo = single_flight_memo(maxsize=8, ttl_sec=60)(counter)

        memo("005930")
        self.clock.advance(61)
        with ThreadPoolExecutor(max_workers=6) as ex:
            got = list(ex.map(memo, ["005930"] * 6))

        self.assertEqual(counter.calls, 2, f"만료 뒤 {counter.calls - 1}번 계산됐다")
        self.assertEqual(set(got), {"005930#2"})

    def test_a_failure_after_expiry_is_not_remembered(self):
        calls = []

        def flaky(key):
            calls.append(key)
            if len(calls) == 2:
                raise RuntimeError("레이트리밋")
            return f"값{len(calls)}"

        memo = single_flight_memo(maxsize=8, ttl_sec=60)(flaky)
        memo("005930")
        self.clock.advance(61)
        with self.assertRaises(RuntimeError):
            memo("005930")
        self.assertEqual(memo("005930"), "값3")


class PipelineHasTtlTests(unittest.TestCase):
    def test_the_pipeline_memo_expires_with_the_server_cache(self):
        from src.web import serialize as ser

        self.assertEqual(ser.PIPELINE_TTL_SEC, 1800)
        self.assertEqual(getattr(ser._pipeline, "ttl_sec", None), ser.PIPELINE_TTL_SEC,
                         "_pipeline 메모에 TTL이 없다 — 낡은 시세를 영원히 내보낸다")


class StalePriceWarningTests(unittest.TestCase):
    TODAY = date(2026, 11, 30)

    def test_an_old_asof_is_warned_with_its_age(self):
        from src.web import serialize as ser

        age = (self.TODAY - date(2026, 9, 23)).days
        w = ser._stale_price_warning("2026-09-23", today=self.TODAY)
        self.assertIsNotNone(w)
        self.assertIn("2026-09-23", w)
        self.assertIn(f"{age}일 전", w)

    def test_a_recent_asof_is_quiet(self):
        """연휴(설·추석)를 넘기는 정도는 정상이다."""
        from src.web import serialize as ser

        edge = self.TODAY - timedelta(days=ser.STALE_PRICE_DAYS)
        self.assertIsNone(ser._stale_price_warning(edge.isoformat(), today=self.TODAY))
        self.assertIsNone(ser._stale_price_warning("2026-11-27", today=self.TODAY))

    def test_one_day_past_the_threshold_warns(self):
        from src.web import serialize as ser

        past = self.TODAY - timedelta(days=ser.STALE_PRICE_DAYS + 1)
        self.assertIsNotNone(ser._stale_price_warning(past.isoformat(), today=self.TODAY))

    def test_an_unreadable_asof_is_skipped_quietly(self):
        from src.web import serialize as ser

        for bad in (None, "", "—", "2026-13-40", 12345):
            self.assertIsNone(ser._stale_price_warning(bad, today=self.TODAY), repr(bad))

    def test_the_new_warning_goes_after_the_existing_ones(self):
        """경고 순서는 계약이다(CLAUDE.md) — 새 줄은 기존 것들 **뒤에** 붙는다."""
        from src.web import serialize as ser

        src = ["가경고", "피어 기준 9곳", "나경고", "재무제표: 연결"]
        got = ser._quality_warnings(src, "2026-09-23", today=self.TODAY)
        self.assertEqual(got[:2], ["가경고", "나경고"])
        self.assertEqual(len(got), 3)
        self.assertIn("2026-09-23", got[-1])

        fresh = ser._quality_warnings(src, "2026-11-28", today=self.TODAY)
        self.assertEqual(fresh, ["가경고", "나경고"])


class ComputedAtTests(unittest.TestCase):
    def test_computed_at_is_korean_time(self):
        from src.web import serialize as ser

        now = ser._now_kst()
        self.assertEqual(now.utcoffset(), timedelta(hours=9))


class MarketValidationTests(unittest.TestCase):
    def test_market_is_normalized(self):
        from src.web import serialize as ser

        self.assertEqual(ser._normalize_market(" kr "), "KR")
        self.assertEqual(ser._normalize_market("KR "), "KR")
        self.assertEqual(ser._normalize_market("us"), "US")

    def test_blank_market_keeps_its_default(self):
        from src.web import serialize as ser

        self.assertEqual(ser._normalize_market(None), "KR")
        self.assertEqual(ser._normalize_market(""), "KR")
        self.assertEqual(ser._normalize_market("  "), "KR")
        self.assertEqual(ser._normalize_market(None, default="US"), "US")

    def test_an_unknown_market_is_rejected(self):
        from src.web import serialize as ser

        for bad in ("jp", "KRX", "K R"):
            with self.assertRaises(ValueError) as cm:
                ser._normalize_market(bad)
            self.assertEqual(str(cm.exception), "시장(market)은 KR 또는 US여야 합니다.")

    def test_entry_points_reject_an_unknown_market_before_loading(self):
        """예전엔 `jp`가 조용히 미국 경로로 갔다 — 수집을 시작하기 **전에** 거절해야 한다."""
        from src.web import serialize as ser

        def boom(*a, **k):
            raise AssertionError("검증 전에 수집이 시작됐다")

        with patch.object(ser, "_load", boom):
            for fn in (ser.analyze, ser.analyze_etf, ser.ai_news, ser.ai_opinion):
                with self.assertRaises(ValueError, msg=fn.__name__):
                    fn("jp", "005930")


if __name__ == "__main__":
    unittest.main()
