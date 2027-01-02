"""화면에 쓰는 종목 정보 — 야후 먼저, 막혔으면 네이버 (ADR-0060).

밤 계수 빌드는 이 모듈을 쓰지 않는다(`base.fetch_info_metrics`를 직접 부른다). 계수의 표본에
다른 원천이 섞이면 판정이 이유 없이 움직인다.
"""
from __future__ import annotations

import threading
import time

from . import base, naver_us

YAHOO = "Yahoo Finance"


class _Door:
    """연달아 안 열리면 한동안 두드리지 않는다.

    막힌 문을 피어 열 곳이 저마다 두드리면 그 시간을 방문자가 낸다. 쉬는 시간이 지나면 한 번만
    다시 두드려 보고, 안 열리면 또 쉰다.
    """

    def __init__(self, name: str, limit: int, rest_sec: float) -> None:
        self.name, self.limit, self.rest_sec = name, limit, rest_sec
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self._failed, self._until = 0, 0.0

    def closed(self) -> bool:
        return time.time() < self._until

    def note(self, ok: bool) -> None:
        with self._lock:
            self._failed = 0 if ok else self._failed + 1
            if self._failed < self.limit or self.closed():
                return
            self._until = time.time() + self.rest_sec
        print(f"[{self.name}] 종목 정보를 연달아 못 받아 {self.rest_sec / 60:.0f}분 동안 "
              "묻지 않습니다.", flush=True)


_yahoo = _Door("야후", 3, 1800.0)
_naver = _Door("네이버 미국", 3, 300.0)


def reset() -> None:
    _yahoo.reset()
    _naver.reset()


def yahoo_paused() -> bool:
    """야후가 이 서버를 막아 네이버로 대신하는 중인가."""
    return _yahoo.closed()


def _is_us(ticker: str) -> bool:
    return "." not in ticker and not ticker.startswith("^")     # 한국은 005930.KS 꼴이다


def _ask_yahoo(fetch, ticker: str):
    """쉬는 중이면 받아 둔 것만 본다 — 새로 묻지 않을 뿐, 있는 값을 버리지는 않는다."""
    if _yahoo.closed():
        return fetch.cached(ticker)
    try:
        return fetch(ticker)
    except Exception:  # noqa: BLE001 — 막힘도 예외로 온다. 물러날 곳이 아래에 있다
        return None


def _ask_naver(fetch, ticker: str):
    if _naver.closed():
        return fetch.cached(ticker)
    try:
        got = fetch(ticker)
    except Exception as exc:  # noqa: BLE001 — 예비까지 죽은 것이다. 화면은 N/A로 말한다
        print(f"[네이버] {ticker} 정보를 못 받음: {type(exc).__name__}", flush=True)
        _naver.note(False)
        return None
    _naver.note(True)
    return got


def fetch_metrics(ticker: str, details: bool = False) -> dict:
    """비교 지표. 어디서도 못 받으면 빈 줄이라도 준다 — 줄이 없으면 나중에 채울 자리가 없다.

    `details`는 화면의 주인공일 때만 켠다(컨센서스·재무 통화). 야후는 늘 함께 준다.
    """
    asked = not _yahoo.closed()
    got = _ask_yahoo(base.fetch_info_metrics, ticker)
    if base._info_has_substance(got):
        if asked:
            _yahoo.note(True)
        return got
    backup = _ask_naver(naver_us.fetch_us_metrics, ticker) if _is_us(ticker) else None
    if asked and (backup or not _is_us(ticker)):
        # 실제로 있는 종목인데 야후만 비었다. 네이버도 모르는 기호는 잘못 적힌 것이라 세지 않는다.
        _yahoo.note(False)
    if backup and details:
        backup = {**backup, **(_ask_naver(naver_us.fetch_us_details, ticker) or {})}
    return backup or got or {"name": ticker}


def fetch_profile(ticker: str) -> dict:
    """회사 소개 — {summary, website, employees, source}."""
    got = _ask_yahoo(base.fetch_company_profile, ticker)
    if got and got.get("summary"):
        return {**got, "source": YAHOO}
    return {"summary": _ask_naver(naver_us.fetch_us_overview, ticker) or None,
            "source": naver_us.SOURCE}
