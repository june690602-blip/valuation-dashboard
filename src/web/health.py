"""운영 서버의 눈으로 본 바깥 자료 상태 (ADR-0059).

밖에서 도는 검사는 **이 서버만 막힌 것**을 못 본다. 2027-01-02에 거래소가 렌더 서버만
403으로 막았는데, 집 PC와 깃허브에서는 전부 정상으로 보였다. 야후는 석 달째 그랬다(ADR-0060).
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from src.data import bonds, cache, info_source, kr_etf_provider, naver, naver_us, routes, universe

# 여러 주소로 받는 자료 전부. `scripts/check_sources.py`도 이 목록으로 주소를 하나씩 부른다.
ROUTES = (naver.FUNDAMENTAL, naver.OVERVIEW, kr_etf_provider.ANALYSIS, kr_etf_provider.ITEM_LIST,
          bonds.PRICES, bonds.POLICY_RATES, naver_us.SEARCH, naver_us.BASIC, naver_us.EXTRA,
          naver_us.STATEMENT, naver_us.OVERVIEW)
LISTING_MAX_AGE_HOURS = 48.0     # 하루에 한 번 새로 받는다 — 이틀이면 그사이 계속 실패한 것이다
# 누구나 부를 수 있는 주소라 답을 기억한다. 나쁜 답은 짧게 — 검사는 10초·40초 뒤에 다시 물어
# 잠깐의 장애를 가려내는데, 오래 기억하면 세 번 다 같은 답이 간다.
REMEMBER_GOOD_SEC, REMEMBER_BAD_SEC = 600.0, 8.0

_lock = threading.Lock()
_last: dict = {}


def reset() -> None:
    _last.clear()


def _alive(route: routes.Route) -> bool:
    try:
        return routes.fetch(route, **route.sample) is not None
    except Exception as exc:  # noqa: BLE001 — 무엇이 나든 '못 쓴다'로 답하는 것이 일이다
        print(f"[상태] {route.name}을(를) 못 받음: {type(exc).__name__}", flush=True)
        return False


def _listing_is_fresh() -> bool:
    try:
        usable = universe._kr_listing_usable(universe.get_kr_listing())
    except Exception as exc:  # noqa: BLE001
        print(f"[상태] KRX 상장목록을 못 받음: {type(exc).__name__}", flush=True)
        return False
    age = cache.age_hours("kr_listing")
    return usable and age is not None and age < LISTING_MAX_AGE_HOURS


def _probe() -> dict:
    with _lock:                          # 여럿이 함께 불러도 바깥에는 한 번만 나간다
        if _last and time.time() < _last["until"]:
            return _last["seen"]
        with ThreadPoolExecutor(4) as pool:
            alive = list(pool.map(_alive, ROUTES))
        seen = {"kr_listing": _listing_is_fresh(),
                "blocked": [r.name for r, ok in zip(ROUTES, alive) if not ok]}
        good = seen["kr_listing"] and not seen["blocked"]
        _last.update(seen=seen, until=time.time() + (REMEMBER_GOOD_SEC if good else REMEMBER_BAD_SEC))
        return seen


def snapshot() -> dict:
    return {**_probe(), "found_addresses": routes.found(),
            "yahoo_info_paused": info_source.yahoo_paused()}
