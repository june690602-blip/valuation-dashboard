"""OpenDART(전자공시) 클라이언트 — 한국 종목의 공시 원본 재무제표.

yfinance 대비 이점: ① 계산값이 네이버/DART 공식 숫자와 정렬됨 ② 재무 이력이 길어져
(한 보고서에 당기·전기·전전기 3년 → 보고서 2개로 ~6년) 역사적 밴드·백테스트 표본 확대.

키는 소스에 하드코딩하지 않고 환경변수 OPENDART_API_KEY 또는 .streamlit/secrets.toml에서 읽는다.
키가 없으면 None을 돌려주고, 호출부(KRProvider)는 조용히 yfinance로 폴백한다.
"""
from __future__ import annotations

import datetime as _dt
import io
import os
import re
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

from . import http_client
from .cache import file_cache

BASE = "https://opendart.fss.or.kr/api"
ROOT = Path(__file__).resolve().parents[2]

# (sj_div 후보, account_id 우선순위, 한글명 키워드 폴백) → 표준 컬럼
# sj_div: BS=재무상태표, IS=손익, CIS=포괄손익, CF=현금흐름
DART_MAP: dict[str, tuple] = {
    "revenue": (("IS", "CIS"),
                ["ifrs-full_Revenue", "ifrs-full_RevenueFromContractsWithCustomers"],
                ["매출액", "영업수익", "수익(매출액)"]),
    "gross_profit": (("IS", "CIS"), ["ifrs-full_GrossProfit"], ["매출총이익"]),
    "operating_income": (("IS", "CIS"),
                         ["dart_OperatingIncomeLoss", "ifrs-full_ProfitLossFromOperatingActivities"],
                         ["영업이익"]),
    # **회사 전체**의 순이익(비지배지분 포함)이다 — 자산과 짝짓는 자리(ROA·F-Score) 전용.
    # 주주 몫인 `net_income`은 여기서 읽지 않고 아래 `_attribute`가 가려낸다(ADR-0057).
    # 옛 접두사(`ifrs_`)도 본다 — 못 보면 이름 부분일치로 떨어져 '관계기업 당기순이익에 대한
    # 지분' 같은 줄을 먼저 집는다(실측 19개 보고서).
    "net_income_total": (("IS", "CIS"), ["ifrs-full_ProfitLoss", "ifrs_ProfitLoss"],
                         ["당기순이익"]),
    "pretax_income": (("IS", "CIS"), ["ifrs-full_ProfitLossBeforeTax"],
                      ["법인세비용차감전순이익", "법인세비용차감전순손익"]),
    "tax_expense": (("IS", "CIS"), ["ifrs-full_IncomeTaxExpenseContinuingOperations"],
                    ["법인세비용"]),
    "eps": (("IS", "CIS"), ["ifrs-full_BasicEarningsLossPerShare"],
            ["기본주당이익", "기본주당순이익", "주당순이익"]),
    # 이자비용은 **손익(IS/CIS)의 발생주의 비용**이다. 예전에는 현금흐름표의 '이자의지급'
    # (InterestPaidClassifiedAsOperatingActivities)을 읽었는데, 그건 그해 실제로 나간 현금이라
    # 이름표와 값이 어긋났다. merge_financials가 DART를 우선하므로 yfinance의 손익 항목까지
    # 덮어써, capital_cost._cost_of_debt의 k_d가 현금주의로 계산됐다
    # (실측: 삼성전자 2025년 DART 0.47조 vs 손익 0.61조 → k_d 2.11% vs 2.72%).
    # 손익에 이자비용 계정이 없으면(비금융업에 흔함) 채우지 않고 yfinance 값에 맡긴다.
    # ifrs-full_FinanceCosts('금융비용')는 쓰지 않는다 — 외환차손·파생상품손실까지 묶인
    # 넓은 계정이라 이자비용이 아니다(실측: 삼성전자 2025년 금융비용 11.7조 vs 이자비용 0.61조).
    "interest_expense": (("IS", "CIS"), ["ifrs-full_InterestExpense"], ["이자비용"]),
    "total_assets": (("BS",), ["ifrs-full_Assets"], ["자산총계"]),
    # **회사 전체**의 자본(비지배지분 포함) — 부채비율의 분모와 EV 다리의 비지배지분 차감용.
    # 주주 몫인 `total_equity`는 아래 `_attribute`가 가려낸다(ADR-0057).
    "equity_total": (("BS",), ["ifrs-full_Equity", "ifrs_Equity"], ["자본총계"]),
    "total_liabilities": (("BS",), ["ifrs-full_Liabilities"], ["부채총계"]),
    "current_assets": (("BS",), ["ifrs-full_CurrentAssets"], ["유동자산"]),
    "current_liabilities": (("BS",), ["ifrs-full_CurrentLiabilities"], ["유동부채"]),
    # 표준 컬럼 cash의 이름표는 '현금및현금성자산(+단기금융)'이고 yfinance도 단기금융을
    # 포함한 값을 준다. DART에서 현금및현금성자산만 읽으면 순현금이 과소 잡히고 EV가 그만큼
    # 과대해져 EV/EBITDA가 고평가 쪽으로 치우친다(실측: 삼성전자 2025년 57.9조 vs 125.8조,
    # 순현금 68조 차이 = 시총의 5.3%). 단기금융상품은 별도 계정이라 아래 _sum_rows로 합산한다.
    "cash": (("BS",), ["ifrs-full_CashAndCashEquivalents"], ["현금및현금성자산"]),
    "ocf": (("CF",), ["ifrs-full_CashFlowsFromUsedInOperatingActivities"],
            ["영업활동현금흐름", "영업활동으로인한현금흐름"]),
}

# 표준 컬럼에 **더해야** 이름표와 값이 맞는 항목. DART는 계정을 잘게 나눠 공시하는데
# yfinance는 묶어서 주기 때문에, 한쪽만 읽으면 같은 컬럼이 시장마다 다른 값을 갖게 된다.
# (cash 이름표 = '현금및현금성자산(+단기금융)'. 삼성전자 2025년 현금 57.9조 + 단기금융 68.0조
#  = 125.9조로, yfinance의 125.8조와 맞는다. 더하지 않으면 EV가 68조 과대해진다.)
DART_ADDONS: dict[str, tuple] = {
    "cash": (("BS",),
             ["ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents"],
             ["단기금융상품"]),
}


def get_api_key() -> str | None:
    """환경변수 → st.secrets(Streamlit Cloud) → 로컬 secrets.toml 순으로 키를 찾는다."""
    k = os.environ.get("OPENDART_API_KEY")
    if k:
        return k.strip()
    try:  # Streamlit Cloud는 비밀을 st.secrets로 제공
        import streamlit as st
        v = st.secrets.get("OPENDART_API_KEY")
        if v:
            return str(v).strip()
    except Exception:
        pass
    secrets = ROOT / ".streamlit" / "secrets.toml"
    if secrets.exists():
        try:
            import tomllib
            data = tomllib.loads(secrets.read_text(encoding="utf-8"))
            v = data.get("OPENDART_API_KEY")
            if v:
                return str(v).strip()
        except Exception:
            pass
    return None


def _num(s) -> float:
    s = str(s or "").strip().replace(",", "")
    if s in ("", "-", "None"):
        return np.nan
    try:
        return float(s)
    except ValueError:
        return np.nan


@file_cache("dart_corpmap", ttl_hours=24 * 7)
def get_corp_code_map() -> pd.DataFrame:
    """전체 상장사 stock_code → corp_code 매핑 (DataFrame, index=stock_code).

    **XML을 통째로 트리에 올리지 않는다.** 이 파일은 상장·비상장을 합쳐 10만 건 규모라
    `ET.fromstring`으로 한 번에 올리면 트리가 원본의 몇 배로 부푼다. 그 순간 압축 바이트·
    복사본·압축 해제 바이트·트리가 **동시에** 살아 있다.

    왜 중요한가: 운영 실측에서 기동 예열의 메모리 고점이 **521MB**였고 인스턴스 한도가
    512MiB다. 그 고점은 **첫 종목 분석에서 찍히고 그 뒤로는 오르지 않는다**(예열 로그
    `[완료] KR 005930 … 메모리 283MB(최고 521MB)`). 첫 분석에만 있는 무거운 일이
    이 호출이다 — 7일 캐시라 두 번째부터는 아예 타지 않는다.

    `iterparse`로 한 건씩 읽고 **읽은 가지는 즉시 버린다**. 루트를 비우지 않으면 처리한
    자식이 루트에 계속 매달려 결국 같은 트리가 된다 — 그래서 `root.clear()`가 핵심이다.
    """
    key = get_api_key()
    if not key:
        raise ValueError("OpenDART API 키가 없습니다.")
    r = http_client.get(f"{BASE}/corpCode.xml", params={"crtfc_key": key}, timeout=60)
    r.raise_for_status()
    import xml.etree.ElementTree as ET
    rows = []
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        with z.open(z.namelist()[0]) as fp:       # 압축 해제 바이트도 통째로 들지 않는다
            context = ET.iterparse(fp, events=("start", "end"))
            _event, root = next(context)          # 루트만 잡아 둔다
            for event, li in context:
                if event != "end" or li.tag != "list":
                    continue
                sc = (li.findtext("stock_code") or "").strip()
                if sc and sc != " ":
                    rows.append({"stock_code": sc.zfill(6),
                                 "corp_code": (li.findtext("corp_code") or "").strip(),
                                 "corp_name": (li.findtext("corp_name") or "").strip()})
                root.clear()                      # 읽은 가지를 즉시 버린다
    del r                                          # ZIP 바이트도 더 붙잡지 않는다
    return pd.DataFrame(rows).drop_duplicates("stock_code").set_index("stock_code")


def _find_row(rows: list[dict], sj_set: set, ids: list[str], keywords: list[str]) -> dict | None:
    """account_id 우선 → 한글명 **완전일치** → 한글명 부분일치 순으로 첫 매칭 행.

    부분일치 전에 완전일치를 한 번 도는 이유: 계정명이 서로를 포함하는 경우가 있어
    부분일치만 쓰면 엉뚱한 행을 잡는다(예: '보험금융이자비용'이 '이자비용'을 포함한다).
    """
    for aid in ids:
        for r in rows:
            if r.get("sj_div") in sj_set and r.get("account_id") == aid:
                return r
    for exact in (True, False):
        for kw in keywords:
            for r in rows:
                if r.get("sj_div") not in sj_set:
                    continue
                nm = (r.get("account_nm") or "").replace(" ", "")
                if (nm == kw) if exact else (kw in nm):
                    return r
    return None


# ── 귀속: 주주 몫과 회사 전체를 가른다 (ADR-0057) ─────────────────────
# 연결재무제표의 당기순이익·자본총계는 **비지배지분을 포함한 회사 전체**다. 주가·주당 값·
# ROE는 주주 몫끼리 견줘야 한다. 예전에는 순이익은 전체를, 자본은 지배 몫을 읽어 ROE가
# 부풀었고(상장 934곳 중 22%에서 5% 넘게), 야후 분기 합(TTM — 지배 몫)과도 어긋났다.
_AMOUNTS = ("thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")


def _ids(name: str) -> list[str]:
    """계정 코드의 두 접두사. 2015~2018년에 낸 보고서는 `ifrs_`로 시작한다 —
    `ifrs-full_`만 보면 그 보고서들에서 코드로는 한 줄도 못 찾는다(실측 275/275)."""
    return [f"ifrs-full_{name}", f"ifrs_{name}"]


_INCOME = ({"IS", "CIS"}, _ids("ProfitLoss"), ["당기순이익"])
_EQUITY = ({"BS"}, _ids("Equity"), ["자본총계"])
_NI_PARENT = _ids("ProfitLossAttributableToOwnersOfParent")
_NI_MINORITY = _ids("ProfitLossAttributableToNoncontrollingInterests")
_EQ_PARENT = _ids("EquityAttributableToOwnersOfParent")
_EQ_PARENT_NAMES = ["지배기업의소유주에게귀속되는자본"]


def _name(r: dict) -> str:
    return (r.get("account_nm") or "").replace(" ", "")


def _amounts(r: dict) -> dict[str, float]:
    return {f: _num(r.get(f)) for f in _AMOUNTS}


def _close(x: float, t: float) -> bool:
    """두 금액이 같은가 — 반올림 차이(1,000원 또는 10만분의 1)만 봐준다."""
    return not pd.isna(x) and not pd.isna(t) and abs(x - t) <= max(1e3, 1e-5 * abs(t))


def _parent_by_identity(rows: list[dict], sj: set, total_ids: list[str],
                        total_names: list[str], owner_ids: tuple = (),
                        minority_ids: tuple = ()) -> dict[str, float]:
    """지배 몫을 **항등식으로** 찾는다 → {기간 필드: 값}(가려낸 기간만).

    후보는 이름에 '지배'가 든 줄 전부와 `owner_ids`·`minority_ids`의 코드가 붙은 줄이다 —
    **코드가 붙은 줄도 후보일 뿐 답이 아니다**(아래 `_attribute` 참고).

    `지배 + 비지배 = 합계`를 만족하면 그 '지배' 쪽이 답이다. 이름만 보면 순이익의 귀속 줄과
    총포괄손익의 귀속 줄이 구별되지 않는데(글자가 같다), 뒤쪽은 더해서 총포괄손익이 되므로
    걸러진다. 기타포괄손익이 0이면 두 값이 같아 어느 쪽을 집어도 맞다.

    **기간마다 확인한다.** 한 해에 맞았다고 그 줄의 다른 해 값까지 믿으면 안 된다 — 당기에만
    우연히 합계와 맞는 다른 줄(계속영업이익의 귀속 등)이 있다. 삼성전기 2016년 보고서가
    그랬고, 그 줄의 전기 값을 그대로 가져가 2015년 순이익이 28배가 됐다(3,128억 대 112억).
    그래서 **더 많은 기간에서 맞는 쌍을 먼저** 보고, 그 기간에 맞는 쌍이 하나도 없으면 그
    기간은 비워 둔다.

    쌍이 없으면 **줄 전부의 합**으로 본다 — 귀속을 계속영업·중단영업으로 나눠 두 쌍으로
    적는 회사가 있다(실측: 사조씨푸드 2019). 그때 총포괄손익의 귀속 줄은 코드·이름으로 가린다.
    """
    total = _find_row(rows, sj, total_ids, total_names)
    if not total:
        return {}
    part = [r for r in rows if r.get("sj_div") in sj and r is not total]
    mine = [r for r in part if r.get("account_id") in owner_ids
            or ("지배" in _name(r) and "비지배" not in _name(r))]
    theirs = [r for r in part if r.get("account_id") in minority_ids or "비지배" in _name(r)]

    def adds_up(a: dict, b: dict, f: str) -> bool:
        return _close(_num(a.get(f)) + _num(b.get(f)), _num(total.get(f)))

    def plain(rs: list[dict]) -> list[dict]:
        return [r for r in rs if "ComprehensiveIncome" not in (r.get("account_id") or "")
                and "포괄" not in _name(r)]

    # 더 많은 기간에서 맞는 쌍이 앞에 오게 한다(정렬은 안정적이라 같으면 원래 순서다).
    pairs = sorted(((a, b) for a in mine for b in theirs),
                   key=lambda ab: -sum(adds_up(*ab, f) for f in _AMOUNTS))
    ms, ts = plain(mine), plain(theirs)
    out: dict[str, float] = {}
    for f in _AMOUNTS:
        hit = next((a for a, b in pairs if adds_up(a, b, f)), None)
        if hit is not None:
            out[f] = _num(hit.get(f))
        elif len(ms) > 1 and _close(sum(_num(r.get(f)) for r in ms + ts), _num(total.get(f))):
            out[f] = sum(_num(r.get(f)) for r in ms)
    return out


_MINORITY_IDS = _ids("NoncontrollingInterests")


def _minority_rows(rows: list[dict]) -> list[dict]:
    """재무상태표의 **자본** 쪽 비지배지분 줄. 이름에 '부채'가 든 줄은 자본이 아니다
    (실측: 미래에셋벤처투자의 `비지배지분부채`)."""
    return [r for r in rows if r.get("sj_div") == "BS"
            and (r.get("account_id") in _MINORITY_IDS
                 or ("비지배" in _name(r) and "부채" not in _name(r)))]


def _minority_periods(rows: list[dict]) -> set[str]:
    """비지배지분이 **있는 기간**. 빈 칸과 0은 없는 것이다.

    기간마다 본다 — 당기에는 없고 전기에는 있던 회사가 있고(자회사를 100% 사들였다),
    그때 전기까지 '없음'으로 보면 전기의 총액을 주주 몫이라고 부르게 된다.
    """
    def present(v: float) -> bool:
        return not pd.isna(v) and v != 0

    return {f for f in _AMOUNTS if any(present(_num(r.get(f))) for r in _minority_rows(rows))}


def _minority_row(rows: list[dict]) -> dict | None:
    """`합계 − 비지배`에 쓸 비지배지분 줄 하나. 코드가 있으면 그 줄, 없으면 **하나뿐일 때만**
    이름으로 — 여러 줄이면 어느 것이 합계인지 알 수 없어 빼지 않는다."""
    coded = _find_row(rows, {"BS"}, _MINORITY_IDS, [])
    if coded:
        return coded
    named = _minority_rows(rows)
    return named[0] if len(named) == 1 else None


def _attribute(rows: list[dict]) -> dict[str, dict[str, float]]:
    """{'net_income'|'total_equity': {기간 필드: 지배주주 몫}} — **가려낸 기간만** 값이 있다.

    **순이익**을 찾는 순서(기간마다 · 앞의 것이 서면 뒤는 보지 않는다):
      1. 항등식 `지배 + 비지배 = 합계`를 만족하는 줄 (`_parent_by_identity` · 코드가 붙은 줄 포함)
      2. 합계 − 비지배 몫(코드) — 비지배 줄만 코드로 있는 보고서(NAVER 2019)
      3. 계정 코드 `…AttributableToOwnersOfParent` — 견줄 비지배 줄이 없을 때
      4. 그 기간에 비지배지분이 없다 → 합계가 곧 주주 몫 (별도재무제표 · 100% 자회사뿐인 회사)

    **코드를 맨 앞에 두지 않는 이유**: 중단영업이 있는 회사는 그 코드를 **계속영업이익의 귀속**
    줄에 붙여 공시하는 일이 있다(실측: 삼성전기 2019 — 코드의 줄 6,057억 · 실제 5,143억).
    코드로 세 줄이 다 있는 보고서 2,407개 중 33개가 더해서 당기순이익이 되지 않는다.
    항등식이 맞는 쌍이 따로 있으면 그것을, 없으면 2번을 쓴다 — 중단영업에 비지배 몫이 없다면
    `합계 − 비지배`가 정확하고, 코드의 줄은 중단영업 손익만큼 틀린다.

    **자본**은 코드 → 항등식 → 합계 − 비지배(CJ 2015·2016) → 비지배지분 없음 → 한글 이름 순이다.
    자본에는 계속·중단의 구분이 없어 코드의 줄을 그대로 믿는다.

    **끝까지 못 가려낸 기간은 비워 둔다.** 전체 값을 주주 몫이라고 부르지 않기 위해서다 —
    그 해는 다른 보고서가 가려낸 값이 먼저 채우고, 그래도 비면 `settle_attribution`이
    전체 값으로 메우며 **몇 년인지 세어서 알린다**(실측 9,397 종목·연도 중 1.1%).
    """
    minority = _minority_periods(rows)
    nan = float("nan")

    def cell(r: dict | None, f: str) -> float:
        return _num(r.get(f)) if r else nan

    def first(*candidates: float) -> float:
        return next((v for v in candidates if not pd.isna(v)), nan)

    total = _find_row(rows, _INCOME[0], DART_MAP["net_income_total"][1],
                      [k.replace(" ", "") for k in DART_MAP["net_income_total"][2]])
    parent = _find_row(rows, _INCOME[0], _NI_PARENT, [])
    theirs = _find_row(rows, _INCOME[0], _NI_MINORITY, [])
    by_identity = _parent_by_identity(rows, *_INCOME, owner_ids=tuple(_NI_PARENT),
                                      minority_ids=tuple(_NI_MINORITY))
    income = {f: first(by_identity.get(f, nan),
                       cell(total, f) - cell(theirs, f),
                       cell(parent, f),
                       cell(total, f) if f not in minority else nan)
              for f in _AMOUNTS}

    whole = _find_row(rows, *_EQUITY)
    parent = _find_row(rows, _EQUITY[0], _EQ_PARENT, [])
    theirs = _minority_row(rows)
    by_identity = _parent_by_identity(rows, *_EQUITY)
    named = _find_row(rows, _EQUITY[0], [], _EQ_PARENT_NAMES)
    equity = {f: first(cell(parent, f),
                       by_identity.get(f, nan),
                       cell(whole, f) - cell(theirs, f),
                       cell(whole, f) if f not in minority else nan,
                       cell(named, f))
              for f in _AMOUNTS}
    return {"net_income": income, "total_equity": equity}


# (주주 몫, 그것을 못 가려냈을 때 대신 쓰는 회사 전체 값)
_ATTRIBUTED = (("net_income", "net_income_total"), ("total_equity", "equity_total"))


def settle_attribution(df: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, list[int]]]:
    """주주 몫을 끝내 못 가려낸 해를 회사 전체 값으로 메운다 → (새 프레임, {열: 그랬던 해}).

    보고서를 **다 합친 뒤에** 부른다 — 한 보고서가 못 가려낸 해를 다른 보고서가 가려냈을 수
    있기 때문이다. 메운 해는 정의가 섞인 자리이므로 호출부가 사용자에게 알린다 —
    순이익도 자본도. 자본만 총액으로 남으면 `지배순이익 ÷ 자본총계`가 되어 ROE가 작아진다.
    """
    out = df.copy()
    unresolved: dict[str, list[int]] = {col: [] for col, _ in _ATTRIBUTED}
    for col, whole in _ATTRIBUTED:
        if whole not in out.columns:
            continue
        if col not in out.columns:
            out[col] = np.nan
        miss = out[col].isna() & out[whole].notna()
        unresolved[col] = [int(y) for y in out.index[miss]]
        out.loc[miss, col] = out.loc[miss, whole]
    return out, unresolved


def _fetch_report(key: str, corp: str, year: int, fs_div: str | None = None) -> dict | None:
    """단일 연간 보고서(전체 재무제표). 연결(CFS) 우선, 없으면 별도(OFS)."""
    for fs in ((fs_div,) if fs_div else ("CFS", "OFS")):
        try:
            r = http_client.get(f"{BASE}/fnlttSinglAcntAll.json", params={
                "crtfc_key": key, "corp_code": corp, "bsns_year": str(year),
                "reprt_code": "11011", "fs_div": fs}, timeout=40)
            j = r.json()
        except Exception:
            continue
        if j.get("status") == "000" and j.get("list"):
            j["_fs"] = fs
            return j
    return None


def _parse_report(j: dict, base: int) -> dict[int, dict]:
    """보고서 하나 → {연도: {표준컬럼: 값}} (당기·전기·전전기 3년)."""
    rows = j.get("list", [])
    out = {base: {}, base - 1: {}, base - 2: {}}
    period_fields = ((base, "thstrm_dt"), (base - 1, "frmtrm_dt"),
                     (base - 2, "bfefrmtrm_dt"))
    for year, field in period_fields:
        for row in rows:
            dates = re.findall(r"\d{4}[.-]\d{2}[.-]\d{2}", str(row.get(field) or ""))
            if dates:
                out[year]["fiscal_end"] = pd.to_datetime(dates[-1].replace(".", "-"))
                break
    amounts = ((base, "thstrm_amount"), (base - 1, "frmtrm_amount"),
               (base - 2, "bfefrmtrm_amount"))
    for col, (sj, ids, kws) in DART_MAP.items():
        row = _find_row(rows, set(sj), ids, [k.replace(" ", "") for k in kws])
        if not row:
            continue
        for year, field in amounts:
            out[year][col] = _num(row.get(field))

    # 주주 몫(순이익·자본)은 매핑 표가 아니라 귀속 규칙이 정한다 — 가려낸 것만 들어온다.
    for col, by_field in _attribute(rows).items():
        for year, field in amounts:
            if not pd.isna(by_field[field]):
                out[year][col] = by_field[field]

    # 더해야 이름표와 맞는 항목(단기금융상품 등). 본 계정이 없으면 더하지 않는다 —
    # 단기금융상품만 있는 값을 '현금'이라고 부르면 그게 다시 이름표 불일치가 된다.
    for col, (sj, ids, kws) in DART_ADDONS.items():
        row = _find_row(rows, set(sj), ids, [k.replace(" ", "") for k in kws])
        if not row:
            continue
        for year, field in amounts:
            base_val, add_val = out[year].get(col), _num(row.get(field))
            if base_val is not None and not pd.isna(base_val) and not pd.isna(add_val):
                out[year][col] = base_val + add_val
    return out


# 몇 해를 남길 것인가 — **⑤ 정규화 이익의 창이 이 값을 정한다**(ADR-0025).
# 창이 쓰는 것은 프레임의 마지막 N행이므로 그보다 깊게 받아도 판정은 안 쓴다.
# 이 값이 `valuation.NORMALIZE_WINDOW`보다 작아지면 창이 조용히 짧아진다 —
# `tests/test_normalized_earnings.py`가 그 어긋남을 막는다.
HISTORY_YEARS = 8

# 사업보고서 하나에 3년이 들어 있다(당기·전기·전전기). 그래서 3년 간격으로 받으면
# 빈 해가 없다 — 연도마다 받으면 같은 깊이에 3배를 부른다.
YEARS_PER_REPORT = 3


def _report_years(base: int) -> list[int]:
    """받을 사업연도 — `HISTORY_YEARS`를 덮는 데 필요한 만큼만."""
    n = -(-HISTORY_YEARS // YEARS_PER_REPORT)          # 올림 나눗셈
    return [base - YEARS_PER_REPORT * i for i in range(n)]


# 캐시 이름의 `_v2` — 열의 **정의**가 바뀌었다(ADR-0057: net_income·total_equity가 지배주주
# 몫이 됐다). 이름을 그대로 두면 옛 정의로 저장된 프레임이 하루 동안, 원천이 실패하면 만료된
# 뒤에도 그대로 나와 두 정의가 섞인다. 정의를 또 바꾸면 이 번호도 올릴 것.
@file_cache("dart_fin_v2", ttl_hours=24)
def _dart_financials_df(stock_code: str) -> pd.DataFrame:
    """DART 연간 재무제표 → 표준 스키마 DataFrame (index=회계연도, 과거→최신). 캐시용."""
    key = get_api_key()
    if not key:
        raise ValueError("no key")
    cmap = get_corp_code_map()
    if stock_code not in cmap.index:
        raise ValueError("corp_code not found")
    corp = cmap.at[stock_code, "corp_code"]

    y0 = _dt.date.today().year - 1
    reports = {}
    base = None
    for y in (y0, y0 - 1):  # 가장 최근 사업보고서 연도 찾기
        j = _fetch_report(key, corp, y)
        if j:
            base = y
            reports[y] = j
            break
    if base is None:
        raise ValueError("no annual report")
    fs_div = reports[base].get("_fs", "CFS")
    for y in _report_years(base)[1:]:      # 동일 연결/별도 기준으로 이력 연장
        older = _fetch_report(key, corp, y, fs_div=fs_div)
        if older:
            reports[y] = older

    data: dict[int, dict] = {}
    for ry in sorted(reports, reverse=True):  # 최신 보고서 우선(재작성 반영)
        for yr, vals in _parse_report(reports[ry], ry).items():
            slot = data.setdefault(yr, {})
            for c, v in vals.items():
                if (c not in slot or pd.isna(slot.get(c))) and not pd.isna(v):
                    slot[c] = v

    df = pd.DataFrame.from_dict(data, orient="index").sort_index()
    df, unresolved = settle_attribution(df)
    # 매출 또는 자산총계 중 하나라도 있는 연도만 (은행 등 매출 개념 없는 업종 대응)
    mask = pd.Series(False, index=df.index)
    for c in ("revenue", "total_assets", "net_income"):
        if c in df.columns:
            mask = mask | df[c].notna()
    df = df[mask] if mask.any() else df
    df = df.tail(HISTORY_YEARS)
    fallback_dates = pd.Series(
        [pd.Timestamp(int(y), 12, 31) for y in df.index], index=df.index
    )
    if "fiscal_end" not in df.columns:
        df["fiscal_end"] = fallback_dates
    else:
        df["fiscal_end"] = pd.to_datetime(df["fiscal_end"], errors="coerce").fillna(fallback_dates)
    df.attrs["fs_div"] = fs_div
    df.attrs["ni_unresolved"] = [y for y in unresolved["net_income"] if y in df.index]
    df.attrs["equity_unresolved"] = [y for y in unresolved["total_equity"] if y in df.index]
    return df


def get_dart_financials(stock_code: str) -> tuple[pd.DataFrame | None, str, list[str]]:
    """(DataFrame, 출처라벨, 경고들). 키 없음·실패 시 (None, '', [경고])."""
    if not get_api_key():
        return None, "", []  # 키 없으면 조용히 폴백 (경고는 provider가 판단)
    try:
        df = _dart_financials_df(stock_code)
    except Exception as e:
        return None, "", [f"OpenDART 재무 조회 실패({type(e).__name__}) — yfinance 재무를 사용합니다."]
    if df is None or df.empty:
        return None, "", ["OpenDART에 연간 재무제표가 없어 yfinance를 사용합니다."]
    fs = "연결" if df.attrs.get("fs_div") == "CFS" else "별도"
    warnings = []
    if unresolved := df.attrs.get("ni_unresolved"):
        years = "·".join(str(y) for y in unresolved)
        warnings.append(f"{years}년은 공시에서 지배주주 순이익을 가려내지 못해 비지배지분을 "
                        "포함한 순이익을 썼습니다 — 그 해의 주당 이익·ROE가 실제보다 클 수 있습니다.")
    if unresolved := df.attrs.get("equity_unresolved"):
        years = "·".join(str(y) for y in unresolved)
        warnings.append(f"{years}년은 공시에서 지배주주 자본을 가려내지 못해 자본총계(비지배지분 "
                        "포함)를 썼습니다 — 그 해의 주당 순자산이 실제보다 크고 ROE가 작을 수 있습니다.")
    return df, f"DART {fs}(공시 원본)", warnings
