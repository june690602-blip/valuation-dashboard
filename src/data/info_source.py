"""화면에 쓰는 종목 정보 — 야후 먼저, 막혔으면 네이버 (ADR-0060).

밤 계수 빌드는 이 모듈을 쓰지 않는다(`base.fetch_info_metrics`를 직접 부른다). 계수의 표본에
다른 원천이 섞이면 판정이 이유 없이 움직인다.
"""
from __future__ import annotations

import threading
import time

from . import base, naver_us

# 야후는 막힌 서버에 종목마다 401을 준다. 피어 열 곳이 저마다 두드리면 그 시간을 방문자가 낸다.
BLANKS_TO_PAUSE = 3
PAUSE_SEC = 600.0

_lock = threading.Lock()
_state = {"blanks": 0, "until": 0.0}


def reset() -> None:
    with _lock:
        _state.update(blanks=0, until=0.0)


def yahoo_paused() -> bool:
    """야후가 이 서버를 막아 네이버로 대신하는 중인가."""
    return time.time() < _state["until"]


def _ask_yahoo(fetch, ticker: str, good) -> tuple[dict | None, bool]:
    """(받은 것, 쓸 만한가). 막혀서 쉬는 중이면 묻지 않고 (None, False)."""
    if yahoo_paused():
        return None, False
    try:
        got = fetch(ticker)
    except Exception:  # noqa: BLE001 — 막힘도 예외로 온다. 물러날 곳이 아래에 있다
        got = None
    ok = bool(got) and good(got)
    with _lock:
        _state["blanks"] = 0 if ok else _state["blanks"] + 1
        if _state["blanks"] >= BLANKS_TO_PAUSE and time.time() >= _state["until"]:
            _state["until"] = time.time() + PAUSE_SEC
            print(f"[야후] 종목 정보가 {BLANKS_TO_PAUSE}번 연달아 비어 "
                  f"{PAUSE_SEC / 60:.0f}분 동안 묻지 않습니다.", flush=True)
    return got, ok


def _is_us(ticker: str) -> bool:
    return "." not in ticker and not ticker.startswith("^")     # 한국은 005930.KS 꼴이다


def fetch_metrics(ticker: str, details: bool = False) -> dict:
    """비교 지표. 어디서도 못 받으면 빈 줄이라도 준다 — 줄이 없으면 나중에 채울 자리가 없다.

    `details`는 화면의 주인공일 때만 켠다(컨센서스·재무 통화). 야후는 늘 함께 준다.
    """
    got, ok = _ask_yahoo(base.fetch_info_metrics, ticker, base._info_has_substance)
    if not ok and _is_us(ticker):
        backup = _or_empty(naver_us.fetch_us_metrics, ticker)
        if backup and details:
            backup = _with_details(ticker, backup)
        got = backup or got
    return got or {"name": ticker}


def _with_details(ticker: str, metrics: dict) -> dict:
    full = {**metrics, **(_or_empty(naver_us.fetch_us_details, ticker) or {})}
    mcap, price = full.get("market_cap"), full.get("price")
    if (full.get("financial_currency") or "USD") != "USD" and mcap and price:
        # 해외 회사의 재무상태표 주식수는 본국 주식 수라 증서 한 장 값(주가)과 단위가 다르다.
        full["shares"] = mcap / price
    return full


def fetch_profile(ticker: str) -> dict:
    """회사 소개 — {summary, website, employees, source}."""
    got, ok = _ask_yahoo(base.fetch_company_profile, ticker, lambda p: bool(p.get("summary")))
    if ok:
        return {**got, "source": "Yahoo Finance"}
    return {"summary": _or_empty(naver_us.fetch_us_overview, ticker) or None,
            "source": naver_us.SOURCE}


def _or_empty(fetch, ticker: str):
    try:
        return fetch(ticker)
    except Exception as exc:  # noqa: BLE001 — 예비까지 죽은 것이다. 화면은 N/A로 말한다
        print(f"[네이버] {ticker} 정보를 못 받음: {type(exc).__name__}", flush=True)
        return None
