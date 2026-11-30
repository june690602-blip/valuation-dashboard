"""한국 시장 provider.

- 재무제표·시세(차트/베타용): yfinance (005930.KS / 293490.KQ)
- 시총·상장주식수·공식종가: FinanceDataReader KRX 목록 (KRX 공식)
- 공식 멀티플(PER/PBR/EPS/BPS/배당): 네이버 금융 API
"""
from __future__ import annotations

from functools import partial

import numpy as np
import pandas as pd
import yfinance as yf

from .base import (PEER_FETCH_WORKERS, PRICE_PERIOD, DataProvider,
                   build_peer_table, extract_financials, extract_ttm,
                   fetch_index_prices, fetch_price_pair,
                   fill_self_from_financials, trim_peers)
from .kr_shares import get_share_totals, share_basis
from .models import FIN_COLUMNS, CompanyData, Consensus, recomm_label
from .naver import fetch_naver_fundamental
from .opendart import get_dart_financials
from .parallel import gather
from .universe import (detect_financial, find_kr, get_kr_listing,
                       select_peers_kr, yahoo_ticker_kr)


def _ai_classify_kr(name: str, hint_industry: str, listing: pd.DataFrame):
    """(sector, industry, [코드], 실패사유) — Gemini 사용 가능 시 동종기업 코드.

    실패사유는 **시도했다가 실패했을 때만** 채운다. 키가 없어서 안 부른 것은 정상
    동작이라 None이다(키 없이도 앱이 돌아야 한다). 이 구분이 없으면 화면이 '안 쓴
    것'과 '쓰려다 실패한 것'을 같게 보여주는데, 후자는 피어 구성이 통째로 달라지는
    일이라 사용자가 알아야 한다 — 실측 25종목이 전부 할당량 초과로 KRX 폴백을
    탔는데 화면에 아무 표시도 없었다.
    """
    try:
        from ..data.gemini import is_available
        if not is_available():
            return None, None, None, None
        from ..analysis.ai_analysis import classify_peers
        c = classify_peers(name, "KR", hint_industry)
    except Exception as e:
        from ..data.gemini import failure_reason
        return None, None, None, failure_reason(e)
    codes: list[str] = []
    for p in c.get("peers", []):
        nm = p.get("name", "") if isinstance(p, dict) else str(p)
        tk = "".join(ch for ch in str(p.get("ticker", "") if isinstance(p, dict) else "") if ch.isdigit())
        code = None
        if len(tk) == 6 and tk in listing.index:
            code = tk
        elif nm:
            try:
                hit = find_kr(nm)
                if not hit.empty:
                    code = hit.iloc[0]["Code"]
            except Exception:
                code = None
        if code and code in listing.index and code not in codes:
            codes.append(code)
    return c.get("sector"), c.get("industry"), codes, None


def merge_financials(dart: pd.DataFrame, yf_fin: pd.DataFrame) -> pd.DataFrame:
    """DART(우선) + yfinance(보완) 병합. DART에 없는 항목(EBITDA·차입금·CAPEX 등)은 yfinance로 채움."""
    merged = dart.combine_first(yf_fin)
    # 파생 컬럼이 양쪽 원본에 모두 없더라도 아래 재계산이 동작하도록 먼저 표준 스키마를 맞춘다.
    for c in FIN_COLUMNS:
        if c not in merged.columns:
            merged[c] = np.nan
    # 파생 항목 재계산 (영업이익·감가상각·현금흐름 출처가 섞였으므로)
    need = merged["ebitda"].isna() & merged["operating_income"].notna() & merged["da"].notna()
    merged.loc[need, "ebitda"] = merged["operating_income"] + merged["da"]
    need = merged["ocf"].notna() & merged["capex"].notna()
    merged.loc[need, "fcf"] = merged["ocf"] - merged["capex"]
    return merged.sort_index()


def _dart_financials(code: str):
    """(연간재무, 출처, 경고) — DART 실패는 치명이 아니다(yfinance 재무로 간다)."""
    try:
        return get_dart_financials(code)
    except Exception:
        return None, "", []


def _shares_and_ttm(yt: str, meta: dict):
    """(TTM, 경고, 유통주식수, 주식수 출처, 발행주식수) — 주식수 확인과 TTM을 **한 태스크로** 묶는다.

    주식수는 **전 클래스(보통주+우선주)** 기준이다(ADR-0057). 상장목록의 보통주 수에 DART
    주식총수현황을 얹어 유통주식수(자기주식 제외)와 발행주식수를 구한다. DART를 못 쓰면
    보통주 수로 물러나고 발행주식수는 None이다 — 실패했을 때만 경고가 붙는다.

    묶는 이유: `extract_ttm(tk, shares)`가 주식수를 필요로 하는데, 그 값은 대개 KRX
    상장목록에 이미 들어 있어 네트워크가 아니다(`tk.info` 폴백은 드물다). 이걸 놓치고
    바깥에서 주식수를 기다렸다 넘기면 **병렬 그룹이 반쪽이 된다** — TTM은 실측 1.0~1.5초로
    이 그룹에서 세 번째로 큰 자리다.

    `yf.Ticker`를 자기가 만든다 — yfinance는 스레드 안전이 보장되지 않아 한 객체를 두
    스레드가 나눠 쓰면 안 된다(생성 비용은 0이다. 네트워크는 속성에 처음 닿을 때 탄다).

    주식수를 못 찾아도 여기서 예외를 내지 않는다 — 그 안내문은 종목명·코드를 담아야 해서
    조인 쪽이 만든다.
    """
    common, source = meta["shares"], "KRX 상장목록"
    if not common:
        common = (yf.Ticker(yt).info or {}).get("sharesOutstanding")
        source = "Yahoo Finance"
    if not common:
        return None, [], None, source, None
    rows, share_w = get_share_totals(meta["ticker"])
    basis = share_basis(rows, common) if rows else None
    if rows and basis is None:
        share_w = share_w + ["DART 주식총수현황을 해석하지 못해 주당 값을 보통주 수만으로 "
                             "계산합니다 — 우선주와 자기주식이 반영되지 않습니다."]
    shares = basis.outstanding if basis else float(common)
    if basis:
        source = f"DART 주식총수현황(보통주+우선주, 자기주식 제외) · {source}으로 최신화"
    ttm, w = extract_ttm(yf.Ticker(yt), shares)
    # 주식수 경고는 TTM 경고 **뒤에** 붙인다 — 앞에 끼우면 기존 경고의 자리가 밀린다.
    return ttm, w + share_w, shares, source, (basis.issued if basis else None)


def _kr_etf_name(query: str) -> str | None:
    """질의가 국내 ETF(6자리 코드 또는 정확한 이름)면 그 이름, 아니면 None. 실패해도 None."""
    try:
        from .universe import get_kr_etf
        etfs = get_kr_etf()
        if not len(etfs):
            return None
        q = query.strip()
        m = etfs[etfs["Code"] == q.zfill(6)] if q.isdigit() else etfs[etfs["Name"].str.upper() == q.upper()]
        return str(m.iloc[0]["Name"]) if len(m) else None
    except Exception:
        return None


class KRProvider(DataProvider):
    market = "KR"

    def resolve(self, query: str) -> dict:
        hits = find_kr(query)
        if hits.empty:
            etf_name = _kr_etf_name(query)
            if etf_name:  # ETF는 재무제표가 없어 기업 밸류에이션 불가 — ETF 3축 분석으로 넘긴다
                from .models import IsETFError
                raise IsETFError(f"'{etf_name}'은(는) ETF예요 — 기업 재무 대신 ETF 분석(괴리·바스켓·"
                                 "배당밴드)으로 보여드릴게요.")
            raise ValueError(f"'{query}'에 해당하는 한국 종목을 찾지 못했습니다. "
                             "6자리 코드(예: 005930) 또는 정확한 종목명을 입력하세요.")
        row = hits.iloc[0]

        def _s(v):
            return v if isinstance(v, str) else ""

        return {
            "ticker": row["Code"],
            "yahoo_ticker": yahoo_ticker_kr(row["Code"], row.get("Market", "KOSPI")),
            "name": row["Name"],
            "krx_market": str(row.get("Market", "KOSPI")),
            "sector": _s(row.get("Sector")),
            "industry": _s(row.get("SubSector")),
            "shares": float(row["Stocks"]) if pd.notna(row.get("Stocks")) else None,
            "marcap": float(row["Marcap"]) if pd.notna(row.get("Marcap")) else None,
        }

    def load(self, query: str, peer_count: int = 10,
             exclude: tuple = (), extra: tuple = ()) -> CompanyData:
        meta = self.resolve(query)
        code, yt = meta["ticker"], meta["yahoo_ticker"]
        warnings: list[str] = []
        benchmark = "KOSDAQ" if meta["krx_market"].upper().startswith("KOSDAQ") else "KOSPI"
        # AI 업종분류와 피어 선정이 함께 보는 상장목록. 캐시된 조회라 여기서 미리 잡아 두는
        # 비용이 없고, 병렬 태스크가 같은 프레임을 나눠 쓰게 된다.
        listing = get_kr_listing().set_index("Code")

        # ── 서로 모르는 것들을 한 번에 띄운다 (ADR-0045) ──────────────────
        # 이 아래 일곱은 **서로를 기다릴 이유가 없다.** 진짜 의존은 셋뿐이고 그 셋은
        # 이 그룹 안이나 조인에서 풀린다: 시세 → price → mcap · 주식수 → TTM(같은 태스크)
        # · AI 업종 → 피어 목록(조인 뒤).
        # **제출 순서 = 느린 것부터.** 워커(4)보다 태스크가 많아 먼저 적은 것이 먼저
        # 출발하므로, 실측 최대 병목인 Gemini(cold 4초)와 DART(2.5초)를 앞에 둔다.
        got = gather([
            ("ai", lambda: _ai_classify_kr(meta["name"], meta["sector"], listing)),
            ("dart", lambda: _dart_financials(code)),
            ("fin", lambda: extract_financials(yf.Ticker(yt))),
            ("price", lambda: fetch_price_pair(yt, PRICE_PERIOD)),
            ("ttm", lambda: _shares_and_ttm(yt, meta)),
            ("naver", lambda: fetch_naver_fundamental(code)),
            ("index", lambda: fetch_index_prices("^KQ11" if benchmark == "KOSDAQ" else "^KS11",
                                                 PRICE_PERIOD)),
        ], stage="자료 수집")

        # ── 조인 ─────────────────────────────────────────────────────────
        # **경고는 순차 시절과 똑같은 순서로 이어붙인다.** 완료 순서로 붙이면 매번 달라져
        # 화면 문구 순서가 흔들린다 — 합격선이 "페이로드가 한 바이트도 안 바뀐다"이므로
        # 이 아래 순서는 취향이 아니라 계약이다(tests/test_load_parallel.py가 지킨다).
        financials, w = got["fin"].unwrap()
        warnings += w

        # OpenDART 공시 원본으로 연간 재무 보강 (키 있을 때). yfinance는 결측 보완용.
        fin_source = "Yahoo Finance"
        dart_fin, dart_src, dart_w = got["dart"].or_else((None, "", []))
        warnings += dart_w
        if dart_fin is not None and not dart_fin.empty:
            financials = merge_financials(dart_fin, financials)
            fin_source = dart_src
            warnings.append(f"재무제표: {dart_src} {dart_fin.shape[0]}개년 사용 "
                            "(EBITDA·차입금 등 일부는 yfinance로 보완)")

        # 미조정 종가 — 역사적 PER·PBR 밴드와 52주 범위용(수정종가는 과거를 배당만큼
        # 낮춰 잡아 과거 배수가 실제보다 낮게 나온다). 실패해도 분석 계층이 폴백한다.
        prices, prices_raw, w = got["price"].unwrap()
        warnings += w
        price = float(prices.iloc[-1])

        ttm, ttm_w, shares, shares_source, shares_issued = got["ttm"].unwrap()
        if not shares:
            raise ValueError(f"{meta['name']}({code}) 상장주식수를 확인하지 못했습니다.")
        # 내부 일관성을 위해 시총 = 주당 분모로 쓰는 주식수 × 최근 종가 (공식 시총은 참고치로 보관).
        # 주식수가 전 클래스 유통주식수이므로(ADR-0057) KRX 공식 시총(보통주 × 종가)과 다르다 —
        # 우선주를 보통주 가격으로 치고 자기주식은 뺀 값이다. `시총 ÷ 자본 = 주가 ÷ BPS`가 맞는다.
        mcap = shares * price
        warnings += ttm_w

        official: dict = {"source": None}
        consensus: Consensus | None = None
        try:
            nv = got["naver"].unwrap()
            official = {
                "PER": nv.get("per"), "선행PER": nv.get("forward_per"),
                "PBR": nv.get("pbr"), "EPS": nv.get("eps"), "BPS": nv.get("bps"),
                "DIV": nv.get("div_yield"), "DPS": nv.get("dps"),
                "시가총액": nv.get("market_cap") or meta["marcap"],
                "source": nv.get("source"),
            }
            score = nv.get("recomm_score")   # FnGuide 척도 = 이미 5=적극매수
            consensus = Consensus(
                forward_eps=nv.get("forward_eps"),
                forward_per=nv.get("forward_per"),
                target_mean=nv.get("target_mean"),
                recomm_score=score, recomm_label=recomm_label(score),
                as_of=nv.get("consensus_date") or "",
                source="네이버금융 · FnGuide 컨센서스(국내 42개 증권사 리포트 추정치 평균)",
            )
            if not consensus.has_any():
                consensus = None
                warnings.append("애널리스트 컨센서스가 없는 종목입니다 "
                                "(커버리지 없음 — 소형주에 흔함).")
        except Exception:
            warnings.append("네이버 금융 지표 조회 실패 — 재무제표 기반 계산값만 사용합니다.")
        official["재무출처"] = fin_source

        index_prices = got["index"].unwrap()

        # 피어: (1순위) AI 업종분류 동종기업 → (폴백) KRX 업종분류 시총 상위
        sector, industry = meta["sector"], meta["industry"]
        ai_sector, ai_industry, ai_codes, ai_err = got["ai"].or_else((None, None, None, None))
        if ai_err:
            warnings.append(
                f"AI 업종분류를 시도했으나 실패해 KRX 업종분류로 대체했습니다({ai_err}). "
                "피어 구성이 달라지므로 업종 비교와 상대가치 결과가 평소와 다를 수 있습니다.")
        if ai_codes and len(ai_codes) >= 4:
            peer_codes = [code] + [c for c in ai_codes if c != code]
            # ⚠ 여기서 덮어쓰는 것은 **표시·피어용 라벨**이다. ①⑤의 적정 배수 회귀는
            # KRX 라벨로 적합된 계수표를 조회하므로 아래 `sector_official`을 쓴다 —
            # 이 구분이 없어서 AI가 지은 이름('반도체')이 계수표('반도체 제조업')에
            # 없어 전부 '기타'로 떨어지고 있었다(ADR-0044).
            sector = ai_sector or sector
            industry = ai_industry or industry
            peer_basis = f"AI 업종분류 '{ai_sector or industry}'"
            # AI가 판별하는 것은 **어느 업종인가**이고, 그 업종 안에서 **어느 회사인가**는
            # 규모가 정한다. AI 목록만으로는 창을 못 채운다 — 캐시된 AI 피어 목록 24건에서
            # 한 목록 안 시총 최대/최소 배율의 중앙값이 205배였고 92%가 25배를 넘었다.
            # 25배는 1/5~5배 창이 담을 수 있는 최대 폭이라, 그 목록은 어느 구성원을
            # 기준으로 삼아도 전원을 창에 담을 수 없다. 남는 자리를 시총 인접으로 채운다.
            budget = peer_count + 5
            if len(peer_codes) < budget:
                for c in select_peers_kr(code, n=budget):
                    if len(peer_codes) >= budget:
                        break
                    if c not in peer_codes:
                        peer_codes.append(c)
                if len(peer_codes) > len(ai_codes) + 1:
                    peer_basis += " · 규모 인접 종목으로 보충"
            peer_codes = peer_codes[:budget]
        else:
            peer_codes = select_peers_kr(code, n=peer_count + 5)
            peer_basis = f"KRX 업종분류 '{sector}'" if sector else "업종분류 불명"

        # 사용자 피어 편집 — 제외는 다운로드 전에 걸러 낭비를 없애고, 추가는 검색으로
        # 코드를 찾아 뒤에 붙인다. 편집 사실은 피어 기준 문구에 남긴다(재현성·투명성).
        if exclude:
            ex = {str(e).strip() for e in exclude if str(e).strip()}
            def _kept(c):
                nm = str(listing.loc[c]["Name"]) if c in listing.index else ""
                return c not in ex and nm not in ex
            peer_codes = [c for c in peer_codes if c == code or _kept(c)]
        added_codes: list[str] = []
        if extra:
            for q2 in extra:
                q2 = str(q2).strip()
                if not q2:
                    continue
                try:
                    hit = find_kr(q2)
                    c2 = str(hit.iloc[0]["Code"]) if not hit.empty else None
                except Exception:
                    c2 = None
                if c2 and c2 in listing.index and c2 not in peer_codes:
                    peer_codes.append(c2)
                    added_codes.append(c2)
                else:
                    warnings.append(f"피어 추가 실패: '{q2}' — 상장목록에서 찾지 못했습니다.")
        added = len(added_codes)
        if exclude or added:
            peer_basis += f" · 사용자 편집(제외 {len(exclude)}·추가 {added})"

        peer_yts, labels = [], {}
        for c in peer_codes:
            if c in listing.index:
                r = listing.loc[c]
                pyt = yahoo_ticker_kr(c, r.get("Market", "KOSPI"))
                peer_yts.append(pyt)
                labels[pyt] = r["Name"]
        peers_full = build_peer_table(peer_yts, yt, labels)
        peers_full = self._patch_kr_peers(peers_full, listing)
        peers = trim_peers(peers_full, yt, peer_count + added, self_mcap=mcap)
        # 사용자가 추가한 피어는 시총 컷에 잘리지 않게 고정(핀)
        if added:
            pin = [yahoo_ticker_kr(c, listing.loc[c].get("Market", "KOSPI")) for c in added_codes]
            back = [t for t in pin if t in peers_full.index and t not in peers.index]
            if back:
                peers = pd.concat([peers, peers_full.loc[back]])
        peers = fill_self_from_financials(peers, yt, financials, mcap)
        warnings.append(f"피어 기준: {peer_basis}, {len(peers)}개 종목")
        if len(peers) < 4:
            warnings.append("같은 업종 피어가 적어 업종 비교의 신뢰도가 낮습니다.")
        official["데이터출처"] = {
            "주가": "Yahoo Finance 수정종가",
            "주식수": shares_source,
            "시가총액": ("최근 주가 × 유통주식수(보통주+우선주, 자기주식 제외)"
                     if shares_issued else "최근 주가 × 상장주식수"),
            "재무제표": fin_source,
            "공식 멀티플": official.get("source") or "재무제표 기반 계산",
            "피어 선정": peer_basis,
            "피어 지표": "Yahoo Finance, 결측 시 KRX·네이버 금융 보완 · 자사 심층 지표는 재무제표로 보완",
        }

        return CompanyData(
            ticker=code, yahoo_ticker=yt, name=meta["name"], market="KR",
            currency="KRW", sector=sector, industry=industry,
            # 회귀용 라벨은 **AI가 손대기 전의 KRX 분류**로 고정한다(ADR-0044).
            sector_official=meta["sector"],
            price=price, market_cap=float(mcap), shares_outstanding=float(shares),
            shares_issued=shares_issued,
            financials=financials, ttm=ttm, prices=prices, prices_raw=prices_raw,
            index_prices=index_prices, benchmark_name=benchmark,
            peers=peers, official=official, warnings=warnings,
            is_financial=detect_financial(meta["sector"], meta["industry"], "KR"),
            consensus=consensus,
        )

    @staticmethod
    def _patch_kr_peers(peers: pd.DataFrame, listing: pd.DataFrame) -> pd.DataFrame:
        """yfinance info 결측을 네이버(멀티플)로 보정하고, **시총은 KRX로 덮어쓴다.**

        시총만 '결측 보완'이 아니라 '덮어쓰기'인 이유 — KRX Marcap은 거래소가 내는
        `상장주식수 × 종가`이고 yfinance는 그것을 옮겨 적은 값이라 틀릴 때가 있다.
        무작위 200종목 실측에서 45%가 2% 넘게, 10%가 10% 넘게 어긋났고 **최소형
        구간의 6%는 2배 넘게** 틀렸다. 양방향이다 — 참엔지니어링(009310)은 yfinance가
        5.0배 작고(주가 1,065 대 5,330), 남성(004270)은 10.8배 크다.

        결측일 때만 채우면 **틀린 값이 있는 종목은 영영 안 고쳐진다.** 게다가 판정은
        이미 KRX Marcap을 쓰므로(`d.market_cap`) 피어 표만 yfinance면 규모 창
        비교(`comparable_peers`)가 두 원천을 가로지르고, ADR-0014의 회귀도 KRX
        Marcap으로 학습하므로 기준이 셋으로 갈린다. 한국 시총의 기준을 KRX 하나로 모은다.

        상장목록에 없는 종목(신규 상장·데이터 지연)은 yfinance 값을 남긴다 —
        지우면 그 피어가 규모 창에서 통째로 사라진다.
        """
        if peers.empty:
            return peers
        codes = {yt: str(yt).split(".")[0] for yt in peers.index}

        # ① 시총 덮어쓰기는 네트워크가 아니다 — 조회를 띄우기 전에 끝낸다.
        for yt, code in codes.items():
            if code in listing.index and pd.notna(listing.loc[code].get("Marcap")):
                peers.at[yt, "market_cap"] = float(listing.loc[code]["Marcap"])

        # ② 피어마다 네이버 페이지 **한 장**이고 서로를 기다릴 이유가 없다.
        # ADR-0045가 병렬화한 것은 조인 **앞의** 그룹이라 이 루프는 뒤에 남아 있었다.
        # 캐시(12시간)가 차 있으면 실측 0.01초라 안 보였는데, 캐시가 통째로 빈
        # 첫 조회에서는 **3.60초**였다(완전 콜드 12.33초의 29.2%).
        #
        # 워커 수는 바로 윗줄 `build_peer_table`과 같은 `PEER_FETCH_WORKERS`다.
        # 로드 그룹의 4가 아닌 이유: 그 숫자는 yfinance 레이트리밋(성공률 62%)에
        # 맞춘 것이고 여기는 다른 원천(네이버)이며, 시간대도 피어 풀과 같다.
        got = gather([(yt, partial(fetch_naver_fundamental, code))
                      for yt, code in codes.items()],
                     workers=PEER_FETCH_WORKERS)

        # ③ **표를 채우는 것은 조인 뒤 한 스레드에서** 한다. 워커가 DataFrame을
        # 동시에 건드리지 않게 하는 것이면서, 어느 값이 어느 행에 들어가는지가
        # **완료 순서와 무관**해진다 — 피어 표는 규모 창 비교와 업종 상대점수의
        # 재료라 행이 한 칸 밀리면 판정까지 조용히 달라진다.
        for yt in peers.index:
            nv = got[yt].or_else(None)
            if not nv:      # 실패했거나 빈 응답 — 그 피어만 건너뛴다
                continue
            for col, key in (("per", "per"), ("forward_per", "forward_per"),
                             ("pbr", "pbr"), ("div_yield", "div_yield"),
                             ("roe", "roe_approx")):
                val = nv.get(key)
                if val is not None and pd.isna(peers.at[yt, col]):
                    peers.at[yt, col] = val
        return peers
