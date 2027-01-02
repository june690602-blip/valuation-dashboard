"""네이버 금융 모바일 API — 한국 종목 공식 멀티플 (키 불필요).

pykrx가 KRX 로그인 계정을 요구하게 되어, PER/PBR/EPS/BPS/배당수익률은
네이버 금융이 게시하는 값(KRX 공시 기반)을 사용한다.
"""
from __future__ import annotations

import re
from itertools import product

from . import routes
from .cache import file_cache

_UNIT = {"조": 1e12, "억": 1e8, "만": 1e4}


def _parse_number(text: str | None) -> float | None:
    """'22.35배' '12,372원' '0.60%' 'N/A' → float | None (단위 그대로, %는 소수 아님)."""
    if not text:
        return None
    t = str(text).strip()
    if t in ("N/A", "-", "", "null"):
        return None
    t = t.replace(",", "").replace("배", "").replace("원", "").replace("%", "")
    try:
        return float(t)
    except ValueError:
        return None


def _parse_korean_amount(text: str | None) -> float | None:
    """'1,616조 4,960억' → 1.61649600e15"""
    if not text:
        return None
    total, found = 0.0, False
    for num, unit in re.findall(r"([\d,\.]+)\s*(조|억|만)", str(text)):
        total += float(num.replace(",", "")) * _UNIT[unit]
        found = True
    return total if found else _parse_number(text)


def _parse_overview(page: str) -> str | None:
    import html as _html

    block = re.search(r'class="cmp_comment".*?</div>', page, re.S)
    if not block:
        return None
    lines = [_html.unescape(re.sub(r"<[^>]+>", " ", li))
             for li in re.findall(r"<li[^>]*>(.*?)</li>", block.group(0), re.S)]
    return " ".join(filter(None, (re.sub(r"\s+", " ", ln).strip() for ln in lines))) or None


def find_overview(text: str) -> list[str]:
    """네이버 화면 프로그램에서 기업개요 주소를 다시 짜 맞춘다.

    한 줄로 적혀 있지 않다 — 호스트(`navercomp.…`) · 길(`/v3/company/`) · 화면 번호
    (`c1010001`)가 따로 있다. 앞의 둘은 바뀔 수 있고 화면 번호가 기업개요다.
    """
    hosts = dict.fromkeys(h for h in re.findall(r"[a-z][\w-]*\.wisereport\.co\.kr", text)
                          if not h.startswith("test"))
    paths = dict.fromkeys(re.findall(r"/v\d+/company/", text))
    return [f"https://{h}{p}c1010001.aspx?cmp_cd={{code}}" for h, p in product(hosts, paths)]


# 네이버가 PC 종목 화면을 `stock.naver.com`으로 옮기면서(2027-01 확인) 기업개요가 에프앤가이드
# 화면 안으로 들어갔다. 옛 주소는 200을 주되 개요가 없어 **빈 칸이 조용히 나갔다.**
# 앞이 네이버가 지금 띄우는 판, 뒤가 그 옛 판이다.
OVERVIEW = routes.Route(
    "네이버 기업개요",
    ("https://navercomp.wisereport.co.kr/v3/company/c1010001.aspx?cmp_cd={code}",
     "https://navercomp.wisereport.co.kr/v2/company/c1010001.aspx?cmp_cd={code}"),
    lambda r: _parse_overview(r.text),
    routes.Hunt(("https://finance.naver.com/item/coinfo.naver?code=005930",
                 "https://stock.naver.com/domestic/stock/005930/info/company"), find_overview),
    sample={"code": "005930"})


@file_cache("naver_overview", ttl_hours=168, validate=lambda d: bool(d.get("summary")))
def fetch_company_overview(code: str) -> dict:
    """기업개요 요약문(출처: 에프앤가이드). 주소가 전부 죽었으면 예외 → 호출부 폴백.

    개요문은 자주 안 바뀌므로 7일 캐시. **빈 개요는 캐시하지 않는다** — 붙들면 원천이
    돌아와도 7일 동안 빈 칸이다.
    """
    summary = routes.fetch(OVERVIEW, code=code)
    return {"summary": summary, "source": "에프앤가이드(네이버금융)" if summary else None}


def unwrap(body: dict) -> dict:
    """새 통로(`front-api`)는 같은 알맹이를 `result`에 한 번 더 싸서 준다."""
    return body.get("result") or body


def find_front_api(tail: str):
    """네이버 모바일 화면 프로그램에 적힌 길 중 `tail`로 끝나는 것 → 부를 주소."""
    def find(text: str) -> list[str]:
        paths = dict.fromkeys(re.findall(r'["`](/[\w/-]{0,80}' + tail + r')["`]', text))
        return [f"https://m.stock.naver.com/{base}{p}?code={{code}}&endType=stock"
                for p, base in product(paths, ("front-api", "api"))]
    return find


def _read_fundamental(r) -> dict | None:
    body = unwrap(r.json())
    return body if body.get("stockName") and body.get("totalInfos") else None


# 뒤가 네이버 화면이 지금 부르는 통로다. 앞은 화면에서는 이미 안 쓰여 먼저 끊길 수 있다.
FUNDAMENTAL = routes.Route(
    "네이버 종목 지표",
    ("https://m.stock.naver.com/api/stock/{code}/integration",
     "https://m.stock.naver.com/front-api/stock/domestic/integration?code={code}&endType=stock"),
    _read_fundamental,
    routes.Hunt(("https://m.stock.naver.com/domestic/stock/005930/total",),
                find_front_api("domestic[\\w/-]*/integration")), sample={"code": "005930"})


@file_cache("naver_fund_v2", ttl_hours=12)
def fetch_naver_fundamental(code: str) -> dict:
    """종목 하나의 네이버 공시 지표 + FnGuide 컨센서스. 실패 시 예외 → 호출부에서 폴백."""
    j = routes.fetch(FUNDAMENTAL, code=code)
    if j is None:
        raise ValueError(f"네이버 종목 지표가 비어 있습니다: {code}")
    infos = {i.get("code"): i.get("value") for i in j.get("totalInfos", [])}
    cns = j.get("consensusInfo") or {}   # {"recommMean": "4.04", "priceTargetMean": "513,958", ...}

    per = _parse_number(infos.get("per"))
    eps = _parse_number(infos.get("eps"))
    pbr = _parse_number(infos.get("pbr"))
    bps = _parse_number(infos.get("bps"))
    div = _parse_number(infos.get("dividendYieldRatio"))
    fwd_eps = _parse_number(infos.get("cnsEps"))
    out = {
        "name": j.get("stockName"),
        "per": per if per and per > 0 else None,
        "forward_per": _parse_number(infos.get("cnsPer")),
        "forward_eps": fwd_eps if fwd_eps and fwd_eps > 0 else None,
        "target_mean": _parse_number(cns.get("priceTargetMean")),
        "recomm_score": _parse_number(cns.get("recommMean")),  # 5=적극매수 (FnGuide 척도)
        "consensus_date": str(cns.get("createDate") or ""),
        "eps": eps,
        "bps": bps,
        "pbr": pbr if pbr and pbr > 0 else None,
        "div_yield": (div / 100.0) if div is not None else None,  # % → 소수
        "dps": _parse_number(infos.get("dividend")),
        "market_cap": _parse_korean_amount(infos.get("marketValue")),
        "roe_approx": (eps / bps) if eps is not None and bps and bps > 0 else None,
        "source": "네이버금융(KRX 공시 기반)",
    }
    return out
