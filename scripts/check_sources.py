"""바깥 자료가 끊겼는지 하나씩 실제로 받아 본다 (ADR-0059).

    python scripts/check_sources.py                    # 표로 보여준다. 끊긴 것이 있으면 exit 1
    python scripts/check_sources.py --report out.md    # 이슈에 올릴 글도 만든다

매일 아침 `.github/workflows/sources.yml`이 돌린다. 네트워크가 필요하고 API 키는 필요 없다.

## 왜 '응답이 왔는가'로 재지 않나

네이버가 기업개요 화면을 새 주소로 옮겼을 때 **응답은 200이었다.** 다른 화면으로 넘어갔을
뿐이라 오류가 없었고, 화면에는 빈 칸만 남았다. 그래서 여기서는 화면이 쓰는 **바로 그 함수**로
받아 알맹이가 있는지를 본다. 주소가 다른 곳으로 넘어가기 시작하면 아직 되더라도 따로 알린다 —
넘기기는 대개 없애기 전 단계다.

## 새 원천을 붙이면

`SOURCES`에 한 줄 넣는다. 안 넣으면 `tests/test_source_checks.py`가 실패한다.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.data import (  # noqa: E402 — 경로를 먼저 건다
    base, bonds, gemini, http_client, kr_etf_provider, naver, naver_us, news, opendart, routes,
    universe, universe_multiples)

OK, BAD = "[확인]", "[끊김]"
SITE = "https://valuation-dashboard.com"
RETRY_WAITS = (10.0, 40.0)      # 잠깐의 장애로 사람을 부르지 않는다
COEF_MAX_AGE_DAYS = 4           # 하루 두 번 굽는다 — 나흘이면 여덟 번 연달아 실패한 것이다


@dataclass(frozen=True)
class Source:
    name: str
    screen: str                  # 끊기면 어디가 비는가 — 이슈를 읽는 사람이 먼저 묻는 것
    check: Callable[[], str]     # 알맹이를 한 줄로 돌려주거나 예외를 낸다


@dataclass(frozen=True)
class Result:
    name: str
    screen: str
    ok: bool
    detail: str


def need(value, why: str):
    """알맹이가 없으면 끊긴 것이다 — HTTP 200이어도."""
    if value is None or (hasattr(value, "__len__") and len(value) == 0):
        raise ValueError(why)
    return value


def _raw(fn):
    """캐시를 비켜 간다 — 어제 받아 둔 값으로 '살아 있다'고 말하면 안 된다."""
    return getattr(fn, "__wrapped__", fn)


def _count(value, least: int, what: str) -> str:
    n = len(need(value, f"{what}이(가) 비었음"))
    if n < least:
        raise ValueError(f"{what}이(가) {n}건뿐 — {least}건은 넘어야 정상")
    return f"{n:,}건"


# ── 원천마다 하나씩 ─────────────────────────────────────────────────
def _naver_fundamental() -> str:
    got = _raw(naver.fetch_naver_fundamental)("005930")
    for key in ("name", "eps", "bps", "market_cap"):
        need(got.get(key), f"{key} 값이 비었음")
    return f"{got['name']} EPS {got['eps']:,.0f}"


def _naver_overview() -> str:
    text = need(_raw(naver.fetch_company_overview)("005930").get("summary"), "개요 글이 비었음")
    return f"{len(text)}자"


def _naver_us() -> str:
    got = _raw(naver_us.fetch_us_metrics)("AAPL")
    for key in ("market_cap", "price", "per", "pbr", "sector"):
        need(got.get(key), f"{key} 값이 비었음")
    extra = _raw(naver_us.fetch_us_details)("AAPL")
    need(extra.get("target_mean"), "목표주가가 비었음")
    need(extra.get("financial_currency"), "재무제표 통화가 비었음")
    need(_raw(naver_us.fetch_us_overview)("AAPL"), "회사 소개가 비었음")
    return f"PER {got['per']}"


def _naver_bonds() -> str:
    return " · ".join(f"{code} {_count(bonds._naver_prices(code), 10, '시세')}"
                      for code in ("KR10YT=RR", "US10YT=RR"))


def _policy_rates() -> str:
    got = need(_raw(bonds.fetch_policy_rates)(), "기준금리가 비었음")
    need(got.get("한국은행"), "한국은행 기준금리가 없음")
    return f"한국은행 {got['한국은행']}%"


def _naver_etf_list() -> str:
    return _count(kr_etf_provider._fetch_etf_item_list()[0], 500, "ETF 시세 목록")


def _naver_etf_detail() -> str:
    got = need(routes.fetch(kr_etf_provider.ANALYSIS, code="069500"), "ETF 상세가 비었음")
    return f"총보수 {need(got.get('totalFee'), '총보수가 비었음')}"


def every_address(route: routes.Route, fill: dict) -> str:
    """적어 둔 주소를 **하나씩** 부른다 — 화면은 되더라도 예비가 죽었으면 알린다.

    죽은 것이 있으면 원천의 화면에서 새 주소를 찾아 함께 적는다. 사람이든 자동 수리든
    그 주소를 코드에 옮겨 적으면 된다.
    """
    dead = []
    for number, template in enumerate(route.templates, 1):
        alone = replace(route, name=f"{route.name} {number}번", templates=(template,), hunt=None)
        try:
            need(routes.fetch(alone, **fill), "비었음")
        except Exception as exc:  # noqa: BLE001
            dead.append((template, f"{number}번({urlsplit(template).hostname}) {type(exc).__name__}"))
    if not dead:
        return f"주소 {len(route.templates)}곳 모두 살아 있음"
    message = "죽은 주소: " + ", ".join(why for _, why in dead)
    if route.hunt:
        seek = replace(route, name=f"{route.name} 탐색", templates=tuple(t for t, _ in dead))
        try:
            routes.fetch(seek, **fill)
        except Exception:  # noqa: BLE001 — 못 찾은 것은 아래 문구가 말한다
            pass
        new = routes.found().get(seek.name)
        message += f" · 새 주소: {new}" if new and new not in route.templates else ""
    raise ValueError(message)


def _krx_listing() -> str:
    df = _raw(universe.get_kr_listing)()
    if not universe._kr_listing_usable(df):
        raise ValueError("시총이나 업종이 절반도 안 채워졌음")
    return f"{len(df):,}종목"


def _google_news() -> str:
    return " · ".join(f"{m} {_count(news._google_news(q, m, 10), 3, '기사')}"
                      for q, m in (("%EC%82%BC%EC%84%B1%EC%A0%84%EC%9E%90", "KR"), ("apple", "US")))


def _yahoo_prices() -> str:
    return _count(_raw(base.fetch_price_frame)("AAPL", "1mo"), 10, "주가")


def _yahoo_info() -> str:
    got = _raw(base.fetch_info_metrics)("AAPL")
    need(got.get("market_cap"), "시가총액이 비었음")
    need(got.get("per"), "PER이 비었음")
    return f"PER {got['per']:.1f}"


def _yahoo_financials() -> str:
    import yfinance as yf
    return f"{len(need(base.extract_financials(yf.Ticker('AAPL'))[0], '재무제표가 비었음'))}개년"


def _dart() -> str:
    """일부러 틀린 키로 묻는다. 주소가 살아 있으면 '등록되지 않은 키'(010)라고 답한다."""
    for path in ("corpCode.xml", "fnlttSinglAcntAll.json", "stockTotqySttus.json"):
        r = http_client.get(f"{opendart.BASE}/{path}", params={
            "crtfc_key": "0" * 40, "corp_code": "00126380", "bsns_year": "2025",
            "reprt_code": "11011", "fs_div": "CFS"}, timeout=30)
        if "010" not in r.text[:300]:
            raise ValueError(f"{path}가 예상한 답을 주지 않음(HTTP {r.status_code})")
    return "세 주소 모두 응답"


def _gemini() -> str:
    """키 없이 물으면 거절하는 것이 정상이다 — 없는 주소면 404다."""
    r = http_client.get(f"{gemini.BASE}/models", timeout=20)
    if r.status_code not in (400, 401, 403):
        raise ValueError(f"예상한 답을 주지 않음(HTTP {r.status_code})")
    return "주소 살아 있음"


def _coefficients() -> str:
    for market in ("KR", "US"):
        need(universe_multiples._from_repo(market), f"{market} 계수를 못 받거나 깨졌음")
    r = http_client.get(f"{universe_multiples.COEF_BASE_URL}/meta.json", timeout=15)
    r.raise_for_status()
    ages = {}
    for market, info in r.json()["markets"].items():
        built = datetime.strptime(info["built_at"], "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
        ages[market] = (datetime.now(timezone.utc) - built).days
        if ages[market] > COEF_MAX_AGE_DAYS:
            raise ValueError(f"{market} 계수가 {ages[market]}일째 갱신되지 않음")
    return " · ".join(f"{m} {d}일 전" for m, d in ages.items())


def _site() -> str:
    """운영 서버가 **실제로 내보내는 것**을 본다.

    무료 서버가 꺼졌거나 월 시간 한도를 넘겨 정지된 것(ADR-0058), 그리고 그 서버만 막힌
    자료가 여기서 걸린다 — 여기 말고는 그걸 볼 곳이 없다.
    """
    state = http_client.get(f"{SITE}/api/health", timeout=120)
    state.raise_for_status()
    if not state.json().get("kr_listing"):
        raise ValueError("운영 서버가 KRX 상장목록(업종·시총)을 받지 못함")
    seen = [_site_stock("KR", "005930"), _site_stock("US", "KO")]
    if state.json().get("yahoo_info_paused"):
        seen.append("야후 지표가 운영 서버를 막아 네이버로 대신하는 중")
    return " · ".join(seen)


def _site_stock(market: str, query: str) -> str:
    r = http_client.get(f"{SITE}/api/analyze?market={market}&query={query}&news=0", timeout=120)
    r.raise_for_status()
    got = r.json()
    need(got.get("meta"), f"{query} 분석 결과가 비었음")
    need((got.get("company") or {}).get("summary"), f"{query} 기업 소개 글이 비었음")
    rows = (got.get("peers") or {}).get("rows") or []
    _count([row for row in rows if row.get("per")], 3, f"{query} 피어의 PER")
    return f"{got['meta']['name']} {r.elapsed.total_seconds():.1f}초"


ROUTES = ((naver.FUNDAMENTAL, {"code": "005930"}), (naver.OVERVIEW, {"code": "005930"}),
          (kr_etf_provider.ANALYSIS, {"code": "069500"}), (kr_etf_provider.ITEM_LIST, {}),
          (bonds.PRICES, {"code": "KR10YT=RR", "page": 1, "size": 10}), (bonds.POLICY_RATES, {}),
          (naver_us.BASIC, {"code": "AAPL.O"}), (naver_us.EXTRA, {"code": "AAPL.O"}))

OUR_SITE = Source("우리 사이트", "사이트 전체", _site)
SOURCES = (
    OUR_SITE,
    Source("네이버 종목 지표", "한국 종목 · PER·PBR·목표주가·피어 비교", _naver_fundamental),
    Source("네이버 기업개요", "한국 종목 · 기업 소개 글", _naver_overview),
    Source("네이버 미국 종목", "미국 종목 · 야후가 막혔을 때의 지표·컨센서스·소개 글", _naver_us),
    Source("네이버 채권 시세", "채권 화면 · 수익률곡선", _naver_bonds),
    Source("네이버 기준금리", "채권 화면 · 기준금리", _policy_rates),
    Source("네이버 ETF 시세", "한국 ETF · 현재가·순자산", _naver_etf_list),
    Source("네이버 ETF 상세", "한국 ETF · 보수·구성종목", _naver_etf_detail),
    Source("KRX 상장목록", "종목 검색 · 피어 선정", _krx_listing),
    Source("ETF 검색 목록", "검색 자동완성",
           lambda: _count(_raw(universe.get_kr_etf)(), 500, "ETF 목록")),
    Source("DART 공시", "한국 종목 · 재무제표·주식수", _dart),
    Source("위키백과 S&P 500", "미국 피어 선정",
           lambda: _count(_raw(universe.get_sp500)(), 480, "종목")),
    Source("위키백과 S&P 400", "미국 계수",
           lambda: _count(universe._wiki_index_table(universe.SP400_URL), 380, "종목")),
    Source("위키백과 S&P 600", "미국 계수",
           lambda: _count(universe._wiki_index_table(universe.SP600_URL), 570, "종목")),
    Source("야후 주가", "모든 종목 · 주가 차트", _yahoo_prices),
    Source("야후 지표", "미국 종목 · 지표·피어 비교", _yahoo_info),
    Source("야후 재무제표", "미국 종목 · 재무제표", _yahoo_financials),
    Source("야후 뉴스", "미국 종목 · 뉴스(구글이 모자랄 때)",
           lambda: _count(news._yf_news("AAPL", 5), 1, "기사")),
    Source("구글 뉴스", "뉴스 전체", _google_news),
    Source("Gemini", "AI 해설 · 업종 분류", _gemini),
    Source("회귀 계수", "판정 ①⑤(가중의 77%)", _coefficients),
    *(Source(f"{route.name} 주소", "예비 주소 점검 — 화면은 아직 나올 수 있음",
             lambda route=route, fill=fill: every_address(route, fill)) for route, fill in ROUTES),
)

# 검사하지 않는 주소와 그 까닭. 까닭을 적지 못하면 여기 넣지 말고 SOURCES에 넣을 것.
NOT_CHECKED = {
    "analytics.google.com": "관리 화면의 바로가기 링크",
    "clarity.microsoft.com": "관리 화면의 바로가기 링크",
    "analyticsdata.googleapis.com": "방문자 통계 — 서비스계정 키가 있어야 묻는다",
    "www.googleapis.com": "위 통계의 권한 이름(주소가 아니다)",
    "www.clarity.ms": "방문자 통계 — 토큰이 있어야 묻는다",
    "formsubmit.co": "의견 전달 — 2027-01 도메인이 사라졌다. 대체 서비스는 대표 결정 대기",
    "investdashboard.local": "요청 머리글에 적는 이름(주소가 아니다)",
}
CHECKED_HOSTS = {
    "navercomp.wisereport.co.kr", "m.stock.naver.com", "finance.naver.com",
    "stock.naver.com", "api.stock.naver.com", "ac.stock.naver.com",
    "opendart.fss.or.kr", "en.wikipedia.org", "news.google.com",
    "generativelanguage.googleapis.com", "raw.githubusercontent.com",
}


def unchecked_hosts() -> set[str]:
    """데이터·웹 계층 코드에 있는데 검사 목록에도 제외 목록에도 없는 주소."""
    found: set[str] = set()
    for folder in ("src/data", "src/web"):
        for path in (ROOT / folder).glob("*.py"):
            found |= set(re.findall(r"https?://([a-z0-9.-]+\.[a-z]+)", path.read_text(encoding="utf-8")))
    return found - CHECKED_HOSTS - NOT_CHECKED.keys()


# ── 돌리고 적는다 ───────────────────────────────────────────────────
def _safe(text: str) -> str:
    """이슈는 공개된다 — 주소에 실린 키를 가리고 한 줄로 줄인다."""
    text = re.sub(r"(?i)((?:crtfc_)?key|token)=[^&\s'\")]+", r"\1=(가림)", text)
    return re.sub(r"\s+", " ", text).replace("|", "/")[:200]


def run_one(source: Source, sleep: Callable = time.sleep) -> Result:
    detail = ""
    for wait in (*RETRY_WAITS, None):
        try:
            return Result(source.name, source.screen, True, _safe(source.check()))
        except Exception as exc:  # noqa: BLE001 — 무엇이 나든 '끊김'으로 적는 것이 일이다
            detail = _safe(f"{type(exc).__name__}: {exc}")
            if wait is not None:
                sleep(wait)
    return Result(source.name, source.screen, False, detail)


def watch_moves(moved: set[str]) -> None:
    """요청이 **다른 호스트로** 넘어가면 적어 둔다."""
    plain = http_client._request

    def watching(method, url, **kwargs):
        r = plain(method, url, **kwargs)
        here, there = urlsplit(url).hostname, urlsplit(r.url).hostname
        if here != there:
            moved.add(f"{here} → {there}")
        return r

    http_client._request = watching


def report(results: list[Result], moved: set[str]) -> str:
    lines = []
    broken = [r for r in results if not r.ok]
    if broken:
        lines += ["세 번씩 시도했는데 받지 못했습니다. 화면의 그 자리가 비어 있을 수 있습니다.", "",
                  "| 끊긴 자료 | 비는 화면 | 이유 |", "|---|---|---|"]
        lines += [f"| {r.name} | {r.screen} | {r.detail} |" for r in broken]
    if moved:
        lines += ["", "주소가 옮겨지는 중입니다(아직 되더라도 곧 끊길 수 있습니다):"]
        lines += [f"- {m}" for m in sorted(moved)]
    lines += ["", f"정상 {len(results) - len(broken)}개 / 전체 {len(results)}개 · "
                  "다시 재려면 `python scripts/check_sources.py`"]
    return "\n".join(lines).strip() + "\n"


def main() -> int:
    getattr(sys.stdout, "reconfigure", lambda **_: None)(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", type=Path, help="이슈에 올릴 글을 여기 쓴다")
    ap.add_argument("--no-site", action="store_true",
                    help="운영 사이트는 빼고 본다 — 아직 배포하지 않은 코드를 잴 때")
    args = ap.parse_args()

    sources = [s for s in SOURCES if not (args.no_site and s is OUR_SITE)]
    moved: set[str] = set()
    watch_moves(moved)
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(run_one, sources))
    for r in results:
        print(f"{OK if r.ok else BAD} {r.name} — {r.detail}")
    for m in sorted(moved):
        print(f"[이동] {m}")
    broken = [r for r in results if not r.ok]
    print(f"\n정상 {len(results) - len(broken)} · 끊김 {len(broken)} · 이동 {len(moved)}")
    if args.report:
        args.report.write_text(report(results, moved), encoding="utf-8")
    return 1 if broken or moved else 0


if __name__ == "__main__":
    raise SystemExit(main())
