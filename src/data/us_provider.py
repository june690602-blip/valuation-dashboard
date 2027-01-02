"""미국 시장 provider — yfinance 단일 소스, 피어는 S&P500 GICS 분류 기반."""
from __future__ import annotations

import pandas as pd
import yfinance as yf

from .base import (PRICE_PERIOD, SHARE_CLASS_GAP, DataProvider, _info_has_substance,
                   build_peer_table, extract_financials, extract_ttm_and_shares,
                   fetch_index_prices, fetch_price_pair,
                   fill_self_from_financials, shares_from_balance_sheet, trim_peers)
from .info_source import fetch_metrics
from .models import CompanyData, Consensus, SourceUnavailable, recomm_label
from .naver_us import SOURCE as NAVER, reconcile_shares
from .parallel import gather
from .universe import (detect_financial, find_us, gics_sector_us, peers_us_by_sector,
                       select_peers_us)

# 야후 종목 정보(info · quoteSummary) 통로만 막혔을 때의 안내. 운영(Render)에서 2026-09-24부터
# 그 통로만 401을 받았는데 yfinance가 예외를 삼키고 빈 info를 돌려줘, 그 실패가
# *"상장폐지·거래정지 종목"*이라는 틀린 원인으로 나갔다. 시세·재무제표 통로는 살아 있었다.
INFO_UNAVAILABLE_MESSAGE = ("미국 종목 정보 원천(야후)이 지금 응답하지 않습니다 — "
                            "잠시 뒤 다시 시도해 주세요.")
SHARES_FROM_STATEMENT_WARNING = (
    "야후 종목 정보를 받지 못해 주식수를 최근 분기 재무상태표(전 클래스 합) 기준으로 "
    "썼습니다 — 컨센서스·공식 배수(PER·PBR)·피어 지표는 빠집니다.")
INFO_FROM_NAVER_WARNING = (
    "야후 종목 정보를 받지 못해 PER·PBR·컨센서스·피어 지표를 네이버금융 값으로 대신했습니다. "
    "네이버의 PER은 일회성 손익을 뺀 이익 기준이라 야후보다 낮게 나오는 종목이 있고, "
    "피어의 이익률·성장률·EV/EBITDA는 빠집니다.")


PEERS_FROM_NAVER_WARNING = (
    "일부 피어의 지표를 야후에서 받지 못해 네이버금융 값으로 대신했습니다 — 네이버의 PER은 일회성 "
    "손익을 뺀 이익 기준이라 야후보다 낮게 나오는 종목이 있습니다.")


def _shares_from_info(info: dict) -> float | None:
    """info의 주식수(전 클래스 환산). **옛 스키마 항목이면 그 `shares`를 믿지 않는다.**

    `fetch_info_metrics`의 캐시 이름은 일부러 올리지 않았다(밤 계수 빌드의 원천 기억 —
    그 함수의 주석 참고). 그래서 `shares`가 '조회 클래스 주식수'이던 때의 항목이 TTL 안에서,
    또는 원천 실패로 낡은 값을 대신 줄 때 섞여 올 수 있다. 새 항목에는 늘 `shares_class`
    키가 있다 — 없으면 옛 것이고, 같은 스냅숏의 `시총 ÷ 가격`으로 다시 구한다(새 정의의
    둘째 후보와 같은 식). 그것도 안 되면 None — 분기 재무상태표가 정한다.
    """
    if "shares_class" in info:
        return info.get("shares")
    mcap, px = info.get("market_cap"), info.get("price")
    try:
        return float(mcap) / float(px) if mcap and px and float(px) > 0 else None
    except (TypeError, ValueError):
        return None


def _us_shares_and_ttm(sym: str, shares: float | None, naver: dict | None = None):
    """(TTM, 경고, 주식수, 재무상태표에서 왔나) — 태스크마다 자기 Ticker를 만든다.

    `naver`는 S&P 1500 밖의 종목을 네이버 값으로 볼 때만 온다 — 해외 회사의 증서(ADR)일 수 있어
    재무상태표 주식수를 그대로 못 쓴다.
    """
    tk = yf.Ticker(sym)
    if naver is not None:
        shares = reconcile_shares(shares_from_balance_sheet(tk.quarterly_balance_sheet), naver)
        if not shares:
            return None, [], None, False
    return extract_ttm_and_shares(tk, shares)


def _us_price_pair(sym: str):
    """(수정종가, 미조정종가|None, 경고) — 시세 실패가 **치명**인 것이 KR과 다른 점이다.

    상장폐지·거래정지 종목은 재무·시세가 모두 실패하는데 시세 쪽이 먼저, 그리고 확실히
    실패한다. 그래서 원인을 짚는 안내문을 여기서 만든다 — `Outcome.unwrap()`이 이 예외를
    타입·메시지 그대로 다시 올리므로, 병렬로 바뀌어도 사용자가 보는 문장은 같다.
    """
    try:
        return fetch_price_pair(sym, PRICE_PERIOD)
    except Exception:
        raise ValueError(
            f"'{sym}' 시세·재무 데이터를 찾을 수 없습니다 — 상장폐지·거래정지 상태이거나 "
            "잘못된 티커일 수 있어요. (파산·폐지된 종목은 Yahoo Finance에 데이터가 남지 않아 "
            "분석할 수 없습니다.)")


def _ai_classify_us(name: str, hint_industry: str):
    """(sector, industry, [심볼], 실패사유) — Gemini 사용 가능 시 동종기업 심볼.

    실패사유는 **시도했다가 실패했을 때만** 채운다(키 없음은 정상이라 None).
    한국 쪽 `_ai_classify_kr`과 같은 규칙이다 — 자세한 이유는 그쪽 도크스트링.
    """
    try:
        from .gemini import is_available
        if not is_available():
            return None, None, None, None
        from ..analysis.ai_analysis import classify_peers
        c = classify_peers(name, "US", hint_industry)
    except Exception as e:
        from .gemini import failure_reason
        return None, None, None, failure_reason(e)
    syms: list[str] = []
    for p in c.get("peers", []):
        tk = (p.get("ticker", "") if isinstance(p, dict) else str(p)).strip().upper().replace(".", "-")
        # 심볼 형태만 채택 (검증은 이후 info 조회 실패 시 자동 탈락)
        if tk and tk.replace("-", "").isalnum() and len(tk) <= 6 and tk not in syms:
            syms.append(tk)
    return c.get("sector"), c.get("industry"), syms, None


def _yf_fund_info(symbol: str) -> tuple[str | None, str | None]:
    """(quoteType, 이름) — yfinance가 알려주는 상품 종류. 실패하면 (None, None).

    quoteType은 'ETF' | 'MUTUALFUND' | 'EQUITY' … 로 온다. 두 값을 한 번에 돌려주는 건
    info 조회가 네트워크 왕복이라 종류 확인과 이름 조회를 나눠 부르면 두 번 나가기 때문이다.
    """
    try:
        import yfinance as yf
        info = yf.Ticker(symbol).info or {}
        name = info.get("shortName") or info.get("longName")
        return info.get("quoteType"), (str(name) if name else None)
    except Exception:
        return None, None


def _us_etf_name(query: str) -> str | None:
    """질의가 미국 ETF·펀드면 그 이름, 아니면 None. 실패해도 None(기업 경로로 넘어감).

    1) 큐레이션 목록(US_ETFS)에서 심볼 정확 일치 — 네트워크 없이 즉시.
    2) 목록에 없으면 yfinance quoteType으로 확인.

    2단계가 없으면 목록(71개) 밖의 ETF가 전부 '기업'으로 취급돼 재무제표를 찾다가
    "연간 손익계산서를 가져오지 못했습니다" 오류로 끝난다 — 화면에서 볼 방법이 사라진다
    (실측: QLD·SSO). 목록은 자동완성용이라 인기 종목만 담기므로 판별까지 맡기면 안 된다.
    """
    try:
        from .universe import get_us_etf
        etfs = get_us_etf()
        m = etfs[etfs["Symbol"].str.upper() == query.upper()] if len(etfs) else etfs
        if len(m):
            return str(m.iloc[0]["Name"])
    except Exception:
        pass
    quote_type, name = _yf_fund_info(query)
    if quote_type in ("ETF", "MUTUALFUND"):
        return name or query.upper()
    return None


class USProvider(DataProvider):
    market = "US"
    benchmark_name = "S&P 500"

    def resolve(self, query: str) -> dict:
        q = query.strip()
        hits = find_us(q)
        if len(hits) > 0:
            row = hits.iloc[0]
            return {"ticker": row["Symbol"], "yahoo_ticker": row["Symbol"],
                    "name": row["Name"], "sector": row["Sector"],
                    "sub_industry": row["SubIndustry"], "in_sp500": True}
        # ETF는 재무제표가 없어 기업 밸류에이션 불가 — 아래 '직접 티커' 폴백으로 넘어가
        # 손익계산서 오류를 내기 전에 여기서 잡아 ETF 3축 분석으로 넘긴다.
        etf_name = _us_etf_name(q)
        if etf_name:
            from .models import IsETFError
            raise IsETFError(f"'{etf_name}({q.upper()})'은(는) ETF예요 — 기업 재무 대신 "
                             "ETF 분석(괴리·바스켓·배당밴드)으로 보여드릴게요.")
        # S&P500 밖이어도 심볼 형식이면 직접 조회 허용
        if q.replace("-", "").replace(".", "").isalnum() and len(q) <= 6:
            sym = q.upper().replace(".", "-")
            return {"ticker": sym, "yahoo_ticker": sym, "name": sym,
                    "sector": None, "sub_industry": None, "in_sp500": False}
        raise ValueError(f"'{query}'에 해당하는 미국 종목을 찾지 못했습니다. "
                         "티커(예: AAPL) 또는 회사명을 입력하세요.")

    def load(self, query: str, peer_count: int = 10,
             exclude: tuple = (), extra: tuple = ()) -> CompanyData:
        meta = self.resolve(query)
        sym = meta["yahoo_ticker"]
        warnings: list[str] = []

        # ── 이름·업종·주식수를 먼저 받는다 (ADR-0045) ────────────────────
        # US가 KR과 갈리는 자리다. `_ai_classify_us`는 **이름과 업종**을, `extract_ttm`은
        # **주식수**를 필요로 하는데 셋 다 `fetch_info_metrics`에서 나온다 — KR은 이것들이
        # 상장목록(`resolve`)에 있어 한 그룹으로 묶이지만 US는 그럴 수 없다.
        # 이 한 번(info 캐시 24시간)을 먼저 치르고 **나머지를 통째로 겹치는** 편이,
        # 실측 최대 병목인 Gemini를 뒤로 미루는 것보다 빠르다.
        #
        # **실패를 여기서 올리지 않는다.** 시세 실패가 더 친절한 안내문을 갖고 있어
        # 그쪽이 먼저 말해야 하기 때문이다(순차 시절의 순서 = 시세 → 재무 → info).
        # 실패한 경우 아래 태스크들은 빈 정보로 돌지만, 그 결과는 조인에서 버려진다.
        info_got = gather([("info", lambda: fetch_metrics(sym, details=True))])["info"]
        self_info = info_got.or_else({})
        # '없음'과 '못 받음'을 가르는 판정. info가 예외로 실패했든 빈 응답이든 같은 뜻이다 —
        # 시세·재무가 살아 있으면 아래에서 재무상태표 주식수로 분석을 세운다.
        info_ok = _info_has_substance(self_info)
        info_source = self_info.get("source") or "Yahoo Finance"     # 야후가 막히면 네이버금융
        from_yahoo = info_source == "Yahoo Finance"

        name = meta["name"] if meta["in_sp500"] else (self_info.get("name") or sym)
        sector = meta["sector"] or self_info.get("sector") or ""
        industry = self_info.get("industry") or meta.get("sub_industry") or ""
        # AI가 덮어쓰기 **전**의 GICS 섹터를 붙잡아 둔다 — 회귀 계수표와 금융업 판별이
        # 조회하는 문자열이 이것이다(ADR-0044). KR은 `meta["sector"]`가 그 자리다.
        # S&P 500 밖이면 야후 이름('Technology')이 아니라 GICS 이름이어야 계수표에 맞는다 —
        # S&P 1500 표(400·600 포함, 회귀 학습 표본) → 야후→GICS 대응표 → 원문 순.
        if meta["in_sp500"] and meta["sector"]:
            sector_official, sector_src = meta["sector"], "sp500"
        else:
            sector_official, sector_src = gics_sector_us(sym, self_info.get("sector"))
        shares_info = _shares_from_info(self_info)
        maybe_adr = not from_yahoo and sector_src not in ("sp500", "sp1500")

        # 이 다섯은 서로 모른다. 제출 순서 = 느린 것부터(Gemini가 단독 최대 병목이다).
        got = gather([
            ("ai", lambda: _ai_classify_us(name, industry or sector)),
            ("fin", lambda: extract_financials(yf.Ticker(sym))),
            ("price", lambda: _us_price_pair(sym)),
            # 주식수를 info에서 못 얻었으면 이 태스크가 분기 재무상태표에서 정한다
            # (있으면 그대로 넘겨 정상 경로의 호출 수가 같다).
            ("ttm", lambda: _us_shares_and_ttm(sym, shares_info, self_info if maybe_adr else None)),
            ("index", lambda: fetch_index_prices("^GSPC", PRICE_PERIOD)),
        ], stage="자료 수집")

        # ── 조인 ─────────────────────────────────────────────────────────
        # **경고 순서는 순차 시절과 같아야 한다**(합격선: 페이로드 불변). 상장폐지 종목이
        # 보는 안내문의 우선순위도 여기서 지켜진다 — 시세가 먼저, 그 다음이 info다.
        # 미조정 종가는 역사적 PER·PBR 밴드와 52주 범위용이고, 실패해도 분석 계층이 폴백한다.
        prices, prices_raw, w = got["price"].unwrap()
        warnings += w

        financials, w = got["fin"].unwrap()
        warnings += w

        # info 자체의 실패는 더 이상 여기서 올리지 않는다 — 주식수를 재무상태표에서 찾을 수
        # 있으면 분석이 서고, 못 찾으면 아래에서 '원천 장애'로 말한다(시세 안내문 다음이다).
        ttm_got = got["ttm"]
        if ttm_got.ok:
            ttm, ttm_w, shares, shares_from_stmt = ttm_got.value
        else:          # TTM 태스크 자체가 터졌다 — 그 예외는 순차 시절 자리(주식수 확인 뒤)에서 올린다
            ttm, ttm_w, shares, shares_from_stmt = None, [], shares_info, False

        price = float(prices.iloc[-1])
        fin_ccy = self_info.get("financial_currency")
        if not shares:
            if not info_ok or maybe_adr:
                raise SourceUnavailable(INFO_UNAVAILABLE_MESSAGE)
            raise ValueError(
                f"'{name}({sym})' 주식수·시가총액을 확인하지 못했습니다 — 상장폐지·거래정지 "
                "종목이거나 데이터가 불완전할 수 있어요.")
        if (shares_from_stmt or maybe_adr) and not fin_ccy and sector_src not in ("sp500", "sp1500"):
            # info가 없으면 재무 통화도 모른다. S&P 1500 밖이면 ADR(재무 TWD·주가 USD 등)일 수
            # 있고, 그때 재무상태표 주식수는 증서가 아니라 본주 단위라 주당 값이 이중으로
            # 어긋난다. 오염된 값보다 계산 불가가 정직하다(ADR-0011).
            raise SourceUnavailable(INFO_UNAVAILABLE_MESSAGE)
        mcap = self_info.get("market_cap") or price * shares
        if not from_yahoo:        # 네이버 시총은 그 종류의 주식만 센 것일 수 있다
            mcap = price * shares

        if info_ok and not from_yahoo:
            warnings.append(INFO_FROM_NAVER_WARNING)
        elif shares_from_stmt:
            warnings.append(SHARES_FROM_STATEMENT_WARNING)
        else:
            cls = self_info.get("shares_class")
            if cls and float(cls) > 0 and abs(float(shares) / float(cls) - 1.0) > SHARE_CLASS_GAP:
                warnings.append(
                    f"주식수를 전 클래스 기준으로 환산했습니다(상장 클래스 주식수의 "
                    f"{float(shares) / float(cls):.2f}배) — 순이익·자본이 회사 전체 값이라 "
                    "주당 값을 같은 기준에 맞춥니다.")
        warnings += ttm_w
        if not ttm_got.ok:
            ttm_got.unwrap()

        # ADR은 재무를 본국 통화로 공시하는데 주가는 달러다. 그대로 나누면 지표가 환율배만큼
        # 틀어지므로(실측: TSMC 자체 PER 0.93, 야후 공시 35.60) 분석 계층이 해당 지표를
        # 막을 수 있게 통화를 실어 보낸다. 환율 변환은 ADR 비율(1 증서 = 보통주 몇 주)이
        # 무료 소스에 없어 별도 설계가 필요하다.
        if fin_ccy and str(fin_ccy).upper() != "USD":
            warnings.append(
                f"재무제표가 {fin_ccy}로 공시되는데 주가는 USD입니다(ADR 등) — 주가를 재무 값으로 "
                "나누는 지표(PER·PBR·PSR·EV/EBITDA)와 적정가 ①②③은 환율만큼 어긋나 "
                "N/A 처리합니다. 컨센서스 선행이익 방법만 사용합니다.")
        if sector_src == "raw" and sector_official:
            # 계수표(GICS 이름)에 없는 라벨은 회귀에서 조용히 '기타'(업종 효과 0)가 된다 —
            # 그 '조용히'가 ADR-0044 사고의 본질이라 말로 남긴다.
            warnings.append(
                f"업종 라벨 '{sector_official}'을(를) GICS 섹터로 옮기지 못해 적정 배수 회귀에서 "
                "업종 효과 없이('기타') 계산합니다.")

        index_prices = got["index"].unwrap()

        # 피어 선정: (1순위) AI 업종분류 → (폴백) S&P500 GICS 세부산업/섹터
        ai_sector, ai_industry, ai_syms, ai_err = got["ai"].or_else((None, None, None, None))
        if ai_err:
            warnings.append(
                f"AI 업종분류를 시도했으나 실패해 GICS 분류로 대체했습니다({ai_err}). "
                "피어 구성이 달라지므로 업종 비교와 상대가치 결과가 평소와 다를 수 있습니다.")
        if ai_syms and len(ai_syms) >= 4:
            cands = [sym] + [s for s in ai_syms if s != sym]
            basis = f"AI 업종분류 '{ai_sector or ai_industry}'"
            sector = ai_sector or sector
            industry = ai_industry or industry
        elif meta["in_sp500"]:
            cands, basis = select_peers_us(sym, n=peer_count)
        else:
            cands, basis = peers_us_by_sector(sym, sector, n=peer_count)
            if basis is None:
                warnings.append("S&P500 밖 종목이라 업종 피어를 구성하지 못했습니다.")
        # 사용자 피어 편집 — 제외는 다운로드 전에 심볼로 거르고, 추가 심볼은 뒤에 붙인다.
        cands = cands[: peer_count + 8]
        added_syms: list[str] = []
        if exclude:
            ex = {str(e).strip().upper() for e in exclude if str(e).strip()}
            cands = [s for s in cands if s == sym or s.upper() not in ex]
        if extra:
            for q2 in extra:
                s2 = str(q2).strip().upper()
                if s2 and s2 != sym and s2 not in cands:
                    cands.append(s2)
                    added_syms.append(s2)
        added = len(added_syms)
        if (exclude or added) and basis:
            basis += f" · 사용자 편집(제외 {len(exclude)}·추가 {added})"

        peers_full = build_peer_table(cands, sym, labels=None)
        peer_sources = peers_full.attrs.get("sources") or [info_source]
        if from_yahoo and NAVER in peer_sources:
            warnings.append(PEERS_FROM_NAVER_WARNING)
        # 미국은 `trim_peers` 변경만 적용한다(ADR-0013 결정 넷) — S&P500 표에 시가총액
        # 열이 없어 다운로드 **전에** 규모로 고를 수 없다. 후보를 넓게 받아 다운로드 후
        # 여기서 인접순으로 고른다. 한국처럼 후보 단계까지 고치지는 못한다.
        peers = trim_peers(peers_full, sym, peer_count + added, self_mcap=mcap)
        # 사용자가 추가한 피어는 시총 컷에 잘리지 않게 고정(핀). 심볼 오타 등으로
        # 데이터가 아예 없으면 표에 못 실리므로 경고로 알린다.
        if added:
            back = [s for s in added_syms if s in peers_full.index and s not in peers.index]
            if back:
                peers = pd.concat([peers, peers_full.loc[back]])
            for s in added_syms:
                if s not in peers_full.index:
                    warnings.append(f"피어 추가 실패: '{s}' — 데이터를 찾지 못했습니다(심볼 확인).")
        peers = fill_self_from_financials(peers, sym, financials, mcap,
                                          fx_mixed=bool(fin_ccy and str(fin_ccy).upper() != "USD"))
        if basis:
            warnings.append(f"피어 기준: {basis}, {len(peers)}개 종목")
        if len(peers) < 4:
            warnings.append("피어 표본이 적어 업종 비교의 신뢰도가 낮습니다.")

        # 애널리스트 컨센서스 (야후 recommendationMean은 1=적극매수라 6-x로 통일 척도 변환)
        yf_rec = self_info.get("recomm_mean_yf")
        score = (6.0 - float(yf_rec)) if yf_rec is not None else None
        fwd_eps = self_info.get("forward_eps")
        consensus = Consensus(
            forward_eps=fwd_eps if fwd_eps and fwd_eps > 0 else None,
            forward_per=self_info.get("forward_per"),
            target_mean=self_info.get("target_mean"),
            target_high=self_info.get("target_high"),
            target_low=self_info.get("target_low"),
            n_analysts=self_info.get("n_analysts"),
            recomm_score=score, recomm_label=recomm_label(score),
            source=("Yahoo Finance · LSEG I/B/E/S(글로벌 애널리스트 추정치 집계)" if from_yahoo
                    else info_source),
        )
        if not consensus.has_any():
            consensus = None
            if info_ok:
                warnings.append("애널리스트 컨센서스가 없는 종목입니다 "
                                "(커버리지 없음 — 소형주에 흔함).")
            else:
                # info를 못 받았으면 '없다'가 아니라 '못 받았다'다 — 커버리지와 무관하다.
                warnings.append("애널리스트 컨센서스를 받지 못했습니다 "
                                "(야후 종목 정보가 응답하지 않음 — 커버리지 유무와 무관).")

        official = {
            "PER": self_info.get("per"), "PBR": self_info.get("pbr"),
            "DIV": self_info.get("div_yield"), "beta": self_info.get("beta"),
            "source": info_source,
            "데이터출처": {
                "주가": "Yahoo Finance 수정종가",
                "주식수·시가총액": ("Yahoo Finance 분기 재무상태표(종목 정보 미수신)"
                                   if shares_from_stmt else
                                   "Yahoo Finance" if from_yahoo else
                                   "분기 재무상태표를 네이버금융 시총과 견줘 정함"),
                "재무제표": "Yahoo Finance",
                "공식 멀티플": info_source,
                "피어 선정": basis or "업종 분류 불명",
                "피어 지표": " · ".join(peer_sources),
            },
        }

        return CompanyData(
            ticker=meta["ticker"], yahoo_ticker=sym, name=name, market="US",
            currency="USD", sector=sector, industry=industry,
            sector_official=sector_official,
            price=price, market_cap=float(mcap), shares_outstanding=float(shares),
            financials=financials, ttm=ttm, prices=prices, prices_raw=prices_raw,
            index_prices=index_prices, benchmark_name="S&P 500",
            peers=peers, official=official, warnings=warnings,
            # 금융업 판별도 **공식 라벨**로 한다. `US_FINANCIAL_SECTORS`는 GICS 문자열
            # 완전일치 검사라, AI가 'Financial Services'처럼 다르게 부르면 은행이
            # 일반기업으로 취급돼 EV/EBITDA·WACC 마스킹이 풀린다. KR은 이미 원본을
            # 쓰고 있었고(`meta["sector"]`), 그 불일치를 여기서 맞춘다(ADR-0044).
            is_financial=detect_financial(sector_official, industry, "US"),
            consensus=consensus, financial_currency=fin_ccy,
        )
