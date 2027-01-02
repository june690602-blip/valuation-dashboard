"""미국 종목 지표 — 네이버금융. 야후가 막혔을 때만 쓴다 (ADR-0060).

모양은 `base.fetch_info_metrics`와 같다. 없는 것(이익률·성장률·EV/EBITDA·베타)은 None이다.
S&P 1500에서 150종목을 뽑아 야후와 나란히 재니(2027-01-02) 시총·PBR·배당은 거의 같았다.
**PER은 다르다** — 일회성 손익을 뺀 이익으로 나눈 값이라, 손상차손이 큰 해에는 야후의 몇 분의
일로 나온다(SJM 주당이익: 네이버 7.53 · 야후 2.20 · 야후 일회성 제외 7.64). 화면이 그렇다고
말한다(`us_provider.INFO_FROM_NAVER_WARNING`). 다음 넷은 여기서 막는다.

- 주식 종류가 둘 이상 상장된 회사의 시총은 **그 종류만** 센다 → 시총을 비운다
- 해외 회사의 증서(ADR) 한 장은 본국 주식 여러 주다 → `reconcile_shares`
- 의견 점수의 방향이 반대다 → 야후 척도로 뒤집는다
- 버크셔 B주처럼 주당 이익의 기준이 다른 주식이 섞인다 → 말이 안 되는 배수를 버린다
"""
from __future__ import annotations

import html
import re

import requests

from . import routes
from .cache import file_cache
from .naver import _parse_korean_amount, _parse_number, unwrap

SOURCE = "네이버금융"

_A, _S = "https://api.stock.naver.com/stock", "https://stock.naver.com/api/securityService/stock"
_M = "https://m.stock.naver.com/front-api/stock/foreign"

SEARCH = routes.Route("네이버 미국 종목 코드", ("https://ac.stock.naver.com/ac?q={code}&target=stock",),
                      lambda r: r.json().get("items") or None, sample={"code": "AAPL"})
BASIC = routes.Route(
    "네이버 미국 지표",
    (_A + "/{code}/basic", _S + "/{code}/basic", _M + "/basic?code={code}&endType=stock"),
    lambda r: (lambda b: b if b.get("stockItemTotalInfos") else None)(unwrap(r.json())),
    sample={"code": "AAPL.O"})
EXTRA = routes.Route(
    "네이버 미국 컨센서스",
    (_A + "/{code}/integration", _M + "/integration?code={code}&endType=stock"),
    lambda r: (lambda b: b if "consensusInfo" in b else None)(unwrap(r.json())),
    sample={"code": "AAPL.O"})
# 재무제표 화면의 단위 문구가 'TWD(백만). %, 배 생략' 꼴이다 — 앞 세 글자가 재무 통화다.
STATEMENT = routes.Route("네이버 미국 재무제표", (_A + "/{code}/finance/annual",),
                         lambda r: unwrap(r.json()).get("unit") or None, sample={"code": "AAPL.O"})
OVERVIEW = routes.Route("네이버 미국 기업개요", (_A + "/{code}/overview",),
                        lambda r: unwrap(r.json()).get("summary") or None, sample={"code": "AAPL.O"})

# 네이버 시총이 회사 전체의 4분의 3에 못 미치는 곳. S&P 1500 전체를 야후와 견줘 뽑았고
# (2027-01-02), 그 밖에서 확인한 UHAL · LBTYA를 더했다. 대개 주식 종류가 둘 이상 상장된 회사다.
PARTIAL_CAP = frozenset(
    "GOOGL GOOG BRK-A BRK-B BF-A BF-B FOXA FOX NWSA NWS UA UAA CHTR GEF VNOM BFS CENT CSR NXRT "
    "RUSHB TR VIRT UHAL LBTYA LBTYK".split())
SAME_SHARES = (0.75, 1.35)         # 이 안이면 같은 것을 센 것이다(RIO는 두 나라 상장이라 1.3)
WHOLE_RATIO_GAP = 0.05             # 증서 비율은 정수배다 — 이만큼 넘게 벗어나면 다른 까닭이 있다
MIN_PER = 1.0
# 네이버 업종 코드(TRBC)의 앞자리 → GICS 섹터. 위 표본에서 열에 아홉이 맞았고 금융은 18곳 전부
# 맞았다. S&P 1500 안의 종목은 공식 표를 쓰므로(`gics_sector_us`) 그 밖의 종목에만 쓰인다.
_SECTORS = {"5740": "Communication Services", "50": "Energy", "51": "Materials",
            "52": "Industrials", "53": "Consumer Discretionary", "54": "Consumer Staples",
            "55": "Financials", "56": "Health Care", "57": "Information Technology",
            "59": "Utilities", "60": "Real Estate"}
SUFFIXES = (".O", "", ".K")        # 나스닥 · 뉴욕 · 뉴욕의 네 글자 기호


@file_cache("naver_us_code", ttl_hours=24 * 30, validate=bool)
def reuters_code(symbol: str) -> str | None:
    """야후 기호 → 네이버 종목 코드(AAPL → AAPL.O · KO → KO · BRK-B → BRKb)."""
    if "-" in symbol:
        head, tail = symbol.split("-", 1)
        return head + tail.lower()
    try:
        items = routes.fetch(SEARCH, code=symbol) or []
    except (requests.Timeout, requests.ConnectionError):
        raise                      # 네이버가 통째로 조용하다 — 맞혀 보면 기다리는 시간만 곱절이 된다
    except Exception as exc:  # noqa: BLE001 — 검색 주소만 죽었으면 꼬리표 셋 중에 맞혀 볼 수 있다
        print(f"[네이버] 종목 코드 검색이 안 됨: {type(exc).__name__}", flush=True)
        return _guess_code(symbol)
    for item in items:
        if item.get("code") == symbol and item.get("nationCode") == "USA":
            return item.get("reutersCode")
    return None


def _guess_code(symbol: str) -> str | None:
    for suffix in SUFFIXES:
        try:
            body = routes.fetch(BASIC, code=symbol + suffix)
        except Exception:  # noqa: BLE001 — 없는 코드도 오류로 온다. 다음 꼬리표를 본다
            continue
        if body and body.get("symbolCode") == symbol:
            return symbol + suffix
    return None


def is_adr(name: str | None) -> bool:
    return bool(re.search(r"\bADR\b", name or ""))


def reconcile_shares(reported: float | None, info: dict) -> float | None:
    """주가 한 장에 맞는 주식수. 어느 쪽이 맞는지 설명할 수 없으면 None(계산하지 않는다).

    재무상태표의 주식수는 본국 주식을 센 것이라, 증서 한 장이 본국 주식 여섯 주인 BP는 시총이
    여섯 배가 된다. 통화로는 못 가린다 — BP도 HSBC도 달러로 공시한다.
    """
    mcap, price = info.get("market_cap"), info.get("price")
    if not (reported and mcap and price):
        return None
    listed = mcap / price
    ratio = reported / listed
    if SAME_SHARES[0] <= ratio <= SAME_SHARES[1]:
        return float(reported)
    times = max(ratio, 1 / ratio)
    if info.get("adr") and abs(times - round(times)) / times <= WHOLE_RATIO_GAP:
        return listed
    return None


def gics_sector(trbc: str | None) -> str | None:
    trbc = trbc or ""
    return _SECTORS.get(trbc[:4]) or _SECTORS.get(trbc[:2])


@file_cache("naver_us_metrics", ttl_hours=12, validate=bool)
def fetch_us_metrics(symbol: str) -> dict:
    """한 종목의 비교 지표(피어 표에 드는 것만). 네이버에 없는 종목이면 빈 dict."""
    code = reuters_code(symbol)
    body = routes.fetch(BASIC, code=code) if code else None
    if not body:
        return {}
    v = {i.get("code"): i.get("value") for i in body["stockItemTotalInfos"]}
    per, pbr = _parse_number(v.get("per")), _parse_number(v.get("pbr"))
    eps, bps = _parse_number(v.get("eps")), _parse_number(v.get("bps"))
    div = _parse_number(v.get("dividendYieldRatio"))
    return {
        "name": " ".join((body.get("stockNameEng") or symbol).split()),
        "sector": gics_sector((body.get("industryCodeType") or {}).get("code")),
        "adr": is_adr(body.get("stockNameEng")),
        "market_cap": None if symbol in PARTIAL_CAP else _parse_korean_amount(v.get("marketValue")),
        "price": _parse_number(body.get("closePrice")),
        "per": per if per and per >= MIN_PER else None,
        "pbr": pbr if pbr and pbr > 0 else None,
        "div_yield": div / 100.0 if div is not None else None,
        "roe": eps / bps if eps is not None and bps and bps > 0 else None,
        # 주식수는 네이버가 주지 않는다. 키를 두는 까닭은 `_shares_from_info`가 키 없는 것을
        # 옛 항목으로 보고 시총÷가격으로 어림하기 때문이다.
        "shares": None, "shares_class": None,
        "currency": "USD", "financial_currency": None,
        "source": SOURCE,
    }


@file_cache("naver_us_details", ttl_hours=12, validate=lambda d: bool(d.get("financial_currency")))
def fetch_us_details(symbol: str) -> dict:
    """화면의 주인공에게만 필요한 것 — 컨센서스와 재무제표 통화. 하나를 못 받아도 나머지는 준다."""
    code = reuters_code(symbol)
    opinion = (_or_none(EXTRA, code) or {}).get("consensusInfo") or {}
    unit = re.match(r"[A-Z]{3}\b", _or_none(STATEMENT, code) or "")
    score = _parse_number(opinion.get("recommMean"))
    return {
        "target_mean": _parse_number(opinion.get("priceTargetMean")),
        "target_high": _parse_number(opinion.get("priceTargetHigh")),
        "target_low": _parse_number(opinion.get("priceTargetLow")),
        "recomm_mean_yf": 6.0 - score if score else None,
        "financial_currency": unit.group() if unit else None,
    }


def _or_none(route: routes.Route, code: str | None):
    try:
        return routes.fetch(route, code=code) if code else None
    except Exception as exc:  # noqa: BLE001 — 덤이다. 못 받아도 배수는 쓴다
        print(f"[네이버] {code} {route.name}을(를) 못 받음: {type(exc).__name__}", flush=True)
        return None


@file_cache("naver_us_overview", ttl_hours=168, validate=bool)
def fetch_us_overview(symbol: str) -> str:
    """한국말 회사 소개. 없으면 빈 글."""
    code = reuters_code(symbol)
    text = (routes.fetch(OVERVIEW, code=code) if code else None) or ""
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", text)).split())
