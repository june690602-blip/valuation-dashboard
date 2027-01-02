"""한국 종목의 주당 분모 — 전 클래스(보통주+우선주) 유통주식수와 발행주식수 (ADR-0057).

KRX 상장목록의 주식수는 **보통주만** 센다. 그런데 순이익·자본은 우선주주 몫까지 담은 회사
전체 값이라, 보통주 수로 나누면 우선주가 많은 회사일수록 주당 값이 부푼다(우선주 ÷ 보통주:
삼성전자 13.7% · 현대차 29.6%). 자기주식은 반대 방향의 오차다 — 회사가 들고 있는 제 주식은
주주의 몫을 나눠 갖지 않는다.

그래서 사업보고서의 **주식총수현황**에서 두 수를 읽는다.

- **유통주식수**(보통+우선−자기주식): BPS와 시가총액의 분모.
- **발행주식수**(보통+우선, 자기주식 포함): **회귀 PER을 곱하는 EPS**의 분모.

둘이 다른 이유는 화면의 회귀 PER이 네이버(FnGuide) PER로 학습되기 때문이다. 그쪽의 EPS는
`지배순이익 ÷ 발행주식수`, BPS는 `지배자본 ÷ 유통주식수`다(상장 934곳 실측). 배수를 학습한
정의와 다른 EPS에 곱하면 적정가가 종목마다 `발행수 ÷ 유통수`만큼 어긋난다.
"""
from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass

import pandas as pd

from . import http_client
from .cache import file_cache
from .opendart import BASE, _num, get_api_key, get_corp_code_map

SHARE_FIELDS = ("se", "istc_totqy", "tesstk_co", "distb_stock_co")
# 사업보고서 기준일 뒤로 보통주 수가 이 범위 밖으로 달라졌으면 분할·병합·감자로 본다.
SPLIT_BAND = (2 / 3, 1.5)
# 구한 유통주식수가 지금의 보통주 수와 이만큼 넘게 다르면 자료 오류로 보고 쓰지 않는다.
SANE_RATIO = (0.3, 5.0)
REPORT_LOOKBACK = 4          # 최근 사업보고서를 몇 해까지 거슬러 찾나


@dataclass(frozen=True)
class ShareBasis:
    outstanding: float       # 전 클래스 유통주식수 (자기주식 제외)
    issued: float            # 전 클래스 발행주식수 (자기주식 포함)


def _rows(rows: list[dict]) -> list[tuple[str, float, float, float]]:
    """(구분, 발행수, 자기주식, 유통수). 구분의 공백·줄바꿈은 지운다 —
    '의결권있는\\n주식'처럼 줄이 갈린 채 오는 회사가 있다."""
    return [("".join(str(r.get("se", "")).split()), _num(r.get("istc_totqy")),
             _num(r.get("tesstk_co")), _num(r.get("distb_stock_co"))) for r in rows or []]


def share_basis(rows: list[dict], common_now: float | None) -> ShareBasis | None:
    """주식총수현황(사업보고서 기준일) + 지금의 보통주 수 → 지금의 전 클래스 주식수.

    **비율이 아니라 절대 수에서 출발한다.** `(유통 합계 ÷ 보통주 발행수)`를 지금의 보통주
    수에 곱하는 식은 결산일 뒤에 **자사주를 소각한** 회사에서 소각분을 두 번 뺀다 — 소각은
    발행수와 자기주식을 같이 줄일 뿐 유통주식수는 그대로인데, 줄어든 발행수에 옛 비율을 또
    곱하기 때문이다(실측: SK하이닉스·KB금융·삼성물산·두산의 BPS가 공시값에서 4~14% 멀어졌다).

    그래서 기준일의 유통주식수를 쓰고, 그 뒤 보통주 수가 달라진 **이유**를 가른다.
      · 크게 달라짐(분할·병합·감자) → 전 클래스를 같은 비율로 늘리거나 줄인다
      · 늘었음(증자)               → 늘어난 만큼 유통주식이 는 것이다
      · 줄었음(소각)               → 유통주식수는 그대로. 다만 지금의 발행수를 넘을 수는 없다

    못 구하면 None — 호출부가 보통주 수로 물러나고 그 사실을 알린다.
    """
    parsed = _rows(rows)
    common = [r for r in parsed if ("보통" in r[0] or r[0].startswith("의결권있는")) and r[1] > 0]
    total = [r for r in parsed if r[0].startswith(("합계", "계")) and r[1] > 0]
    if not common or not total or not common_now or common_now <= 0:
        return None
    issued_common = common[0][1]
    _, issued_all, treasury, floated = total[0]
    if not floated > 0:                      # 유통수 칸이 빈 보고서 — 발행수에서 자기주식을 뺀다
        floated = issued_all - (0.0 if pd.isna(treasury) else treasury)
    other_issued = max(issued_all - issued_common, 0.0)        # 우선주 등 다른 클래스

    change = common_now / issued_common
    if not SPLIT_BAND[0] <= change <= SPLIT_BAND[1]:
        outstanding, issued = floated * change, issued_all * change
    elif change >= 1:
        outstanding, issued = floated + (common_now - issued_common), common_now + other_issued
    else:
        issued = common_now + other_issued
        outstanding = min(floated, issued)
    if not SANE_RATIO[0] <= outstanding / common_now <= SANE_RATIO[1]:
        return None
    return ShareBasis(outstanding=float(outstanding), issued=float(issued))


@file_cache("dart_share_totals", ttl_hours=24, validate=bool)
def _share_totals(stock_code: str) -> list[dict]:
    """가장 최근 사업보고서의 주식총수현황 행(쓰는 네 칸만). 숫자가 나오는 첫 해를 쓴다."""
    key = get_api_key()
    if not key:
        raise ValueError("no key")
    cmap = get_corp_code_map()
    if stock_code not in cmap.index:
        raise ValueError("corp_code not found")
    corp = cmap.at[stock_code, "corp_code"]
    top = _dt.date.today().year - 1
    for year in range(top, top - REPORT_LOOKBACK, -1):
        j = http_client.get(f"{BASE}/stockTotqySttus.json", params={
            "crtfc_key": key, "corp_code": corp, "bsns_year": str(year),
            "reprt_code": "11011"}, timeout=30).json()
        if j.get("status") != "000":
            continue
        rows = [{f: str(it.get(f) or "") for f in SHARE_FIELDS} for it in j.get("list") or []]
        if any(_num(r["istc_totqy"]) > 0 for r in rows):
            return rows
    return []


def get_share_totals(stock_code: str) -> tuple[list[dict] | None, list[str]]:
    """(주식총수현황 행, 경고). 키가 없으면 조용히 (None, []) — 호출부가 보통주 수로 간다.

    `get_dart_financials`와 같은 약속이다: 키 없이도 앱이 돌아야 하고, **시도했다가 실패한
    것만** 알린다.
    """
    if not get_api_key():
        return None, []
    try:
        rows = _share_totals(stock_code)
    except Exception as e:
        rows, reason = None, type(e).__name__
    else:
        reason = "공시 없음"
    if rows:
        return rows, []
    return None, [f"DART 주식총수현황을 받지 못해({reason}) 주당 값을 보통주 수만으로 "
                  "계산합니다 — 우선주와 자기주식이 반영되지 않습니다."]
