"""운영 서버의 눈으로 본 바깥 자료 상태 (ADR-0059).

밖에서 도는 검사는 **이 서버만 막힌 것**을 못 본다. 2027-01-02에 거래소가 렌더 서버만
403으로 막았는데, 집 PC와 깃허브에서는 전부 정상으로 보였다.
"""
from __future__ import annotations

from src.data import info_source, routes, universe


def snapshot() -> dict:
    try:
        listing = universe._kr_listing_usable(universe.get_kr_listing())
    except Exception as exc:  # noqa: BLE001 — 무엇이 나든 '못 쓴다'로 답하는 것이 일이다
        print(f"[상태] KRX 상장목록을 못 받음: {type(exc).__name__}", flush=True)
        listing = False
    return {"kr_listing": listing, "found_addresses": routes.found(),
            "yahoo_info_paused": info_source.yahoo_paused()}
