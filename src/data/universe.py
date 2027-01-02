"""종목 유니버스: 상장 목록·섹터 분류·피어 후보 선정.

- KR: FinanceDataReader KRX 목록(시총·시장) + KRX-DESC(섹터/업종) 병합, pykrx로 공식 멀티플
- US: 위키피디아 S&P 500 구성종목 (GICS Sector / Sub-Industry)
"""
from __future__ import annotations

import time
from datetime import date, timedelta

import numpy as np
import pandas as pd

from .cache import file_cache

# KRX 목록 조회 재시도 — **막히는 것이 상시가 아니라 가끔이기 때문이다**(ADR-0049).
# 2026-08-12 같은 GitHub 러너에서 06:17 성공(2,687행) · 19:43 `Access Denied`.
# 이 한 번의 실패가 KR 경로 전체를 무너뜨린다(계수 · 피어 선정 · 시총 · 업종 라벨).
# 짧은 blip이면 이걸로 넘어가고, 오래 가는 차단이면 못 넘는다 — **차단이 얼마나 지속되는지는
# 재지 못했다.** 그래서 이 재시도는 보험이지 해법이 아니고, 해법은 "실패해도 이전 계수를
# 파괴하지 않는 것"(`scripts/build_coefficients.py`)이다.
KRX_RETRY_WAITS = (2.0, 6.0)

# 업종분류(KRX-DESC)는 fdr이 **그날 날짜의 CSV 한 장**만 본다 — 캐시 저장소가 발행을
# 멈추면 그대로 404다. 실제로 2026-09-17을 끝으로 desc 발행이 멈췄고(같은 저장소의
# 상장목록은 계속 갱신됐다), 그날부터 업종이 통째로 비어 **KR 회귀 계수가 6일간
# 0행**이었다. 업종 분류는 하루 단위로 바뀌는 값이 아니므로 최근에 있는 날짜로 물러난다.
KRX_DESC_URL = ("https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache/"
                "refs/heads/master/data/listing/desc/{day}.csv")
KRX_DESC_LOOKBACK_DAYS = 45
# 업종이 이 비율에 못 미치면 빈 표로 본다(정상은 96%).
SECTOR_USABLE_RATIO = 0.5


def _desc_usable(df) -> bool:
    """업종이 실제로 채워져 있는가.

    fdr 0.9.211부터 KIND가 403을 내면 예외 없이 `Industry`를 비워 돌려준다(2027-01-02).
    같은 코드로 만드는 캐시 저장소의 날짜별 파일도 막힌 날에는 똑같이 빈다.
    """
    cols = getattr(df, "columns", None)
    return (cols is not None and "Industry" in cols and len(df) > 0
            and bool(df["Industry"].notna().mean() >= SECTOR_USABLE_RATIO))


def _krx_desc_recent():
    """**업종이 채워진** 업종분류 표를 최근 날짜로 받아온다. 창 안에 없으면 None."""
    today = date.today()
    for back in range(KRX_DESC_LOOKBACK_DAYS):
        day = today - timedelta(days=back)
        try:
            df = pd.read_csv(KRX_DESC_URL.format(day=day.isoformat()),
                             index_col=0, dtype={"Code": str})
        except Exception:  # noqa: BLE001 — 없는 날짜는 404다. 다음 날짜로 넘어간다
            continue
        if not _desc_usable(df):
            continue
        if back:
            print(f"[universe] KRX 업종분류 최신 파일이 없어 {day}자로 물러났습니다.", flush=True)
        return df
    return None


# 상장목록도 같은 저장소의 날짜별 CSV다. 2026-11-26 실행부터 원천이 '아직 시세가 없는 날'의
# 파일에 값 대신 `-`를 넣기 시작했다(KRX 응답에 `lateInfoMsgCd` 열이 새로 생겼다).
# 직접 본 것은 주말(11-28·29)과 장 시작 전 갱신본(11-30)이고, 평일 11-26·27 파일은 나중에
# 채워졌지만 그날 두 번의 빌드는 모두 0행이었다 — 당일 파일은 늦게까지 비어 있다고 본다.
# 종목·주식수는 있고 `Marcap`이 전부 NaN · `Close`가 "-"라, 계수 빌드의 `Marcap > 0`에서
# **KR 표본이 0행**이 됐고(9회 연속 빨간불) 피어 선정의 규모 근접도 함께 죽었다.
# 시총이 쓸 만한 최근 날짜로 물러난다.
KRX_LISTING_URL = ("https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache/"
                   "refs/heads/master/data/listing/krx/{day}.csv")
# 업종의 45일을 베끼지 않는다 — 시총은 날마다 바뀌는 값이라 낡은 것은 틀린 것이다.
# 설·추석 연휴(주말 포함 최장 열흘 안팎)를 넘길 만큼만 본다.
KRX_LISTING_LOOKBACK_DAYS = 10
# `Marcap > 0`인 행이 이 비율에 못 미치면 시세가 빈 목록으로 본다(정상은 거의 100%).
MARCAP_USABLE_RATIO = 0.5


def _marcap_usable(df) -> bool:
    """시총이 절반 이상 양수로 채워져 있는가. "-" 같은 문자열은 결측으로 센다."""
    cols = getattr(df, "columns", None)
    if cols is None or "Marcap" not in cols or len(df) == 0:
        return False
    mc = pd.to_numeric(df["Marcap"], errors="coerce")
    return bool((mc > 0).mean() >= MARCAP_USABLE_RATIO)


def _krx_listing_recent():
    """시총이 채워진 상장목록을 최근 날짜로 받아온다. 창 안에 없으면 None.

    받은 파일도 시세가 비어 있을 수 있다(주말·장 시작 전 갱신본) — **시총이 쓸 만할 때만**
    채택하고, 아니면 404처럼 다음 날짜로 넘어간다.
    """
    today = date.today()
    for back in range(KRX_LISTING_LOOKBACK_DAYS):
        day = today - timedelta(days=back)
        try:
            df = pd.read_csv(KRX_LISTING_URL.format(day=day.isoformat()),
                             index_col=0, dtype={"Code": str})
        except Exception:  # noqa: BLE001 — 없는 날짜는 404다. 다음 날짜로 넘어간다
            continue
        if not _marcap_usable(df):
            continue
        print(f"[universe] KRX 상장목록을 쓸 수 없어 {day}자 파일로 바꿨습니다.",
              flush=True)
        return df
    return None


def _krx_desc():
    """업종분류 표. 날짜별 파일을 먼저 보고, 없으면 fdr로 KRX에 직접 묻는다. 둘 다 없으면 None.

    예전에는 fdr이 먼저였다. 렌더 서버는 KIND에 늘 막혀 10초를 버리고, KRX는 자동 조회가
    잦은 IP를 하루 막는다 — 하루 단위로 바뀌지 않는 값 때문에 두드릴 이유가 없다.
    """
    desc = _krx_desc_recent()
    if desc is not None:
        return desc

    import FinanceDataReader as fdr

    try:
        desc = fdr.StockListing("KRX-DESC")
    except Exception:  # noqa: BLE001 — 원인을 가리지 않는다. 호출부가 '없음'을 말한다
        return None
    return desc if _desc_usable(desc) else None


def _kr_listing_usable(df) -> bool:
    """업종이나 시총이 절반도 안 채워진 목록은 **캐시에 남기지 않는다.**

    예전에는 업종 조회 실패를 조용히 삼키고 `Sector`를 NaN으로 채웠다. 그 목록이
    24시간 캐시에 눌러앉으면 그동안 KR 계수·피어 선정이 통째로 죽는데 화면에는
    아무 표시도 없다. 한 번의 원천 실패가 하루를 먹지 않게 여기서 막는다.
    시총도 같다(2026-11-26) — 시세가 빈 목록이 하루 동안 규모 근접을 죽이지 않게 한다.
    """
    cols = getattr(df, "columns", None)
    if cols is None or "Code" not in cols or len(df) < 1000:
        return False
    if not _marcap_usable(df):
        return False
    return "Sector" in cols and bool(df["Sector"].notna().mean() >= 0.5)


# ── 한국 ────────────────────────────────────────────────────────────────
@file_cache("kr_listing", ttl_hours=24, validate=_kr_listing_usable)
def get_kr_listing() -> pd.DataFrame:
    """KRX 상장 목록: Code, Name, Market, Sector(업종분류), SubSector, Marcap, Stocks, Close.

    KRX-DESC의 'Industry' 컬럼이 실제 산업분류(96% 채워짐)이므로 이를 Sector로 사용한다.
    (KRX-DESC의 'Sector' 컬럼은 67%만 채워진 보조 분류 → SubSector)
    """
    import FinanceDataReader as fdr

    base = None
    last: Exception | None = None
    for wait in (*KRX_RETRY_WAITS, None):       # 마지막 None = 더 안 기다리고 끝낸다
        try:
            base = fdr.StockListing("KRX")      # 공식 종가·시총·주식수
            break
        except Exception as exc:               # noqa: BLE001 — 원인을 가리지 않고 보관한다
            last = exc
            if wait is not None:
                time.sleep(wait)
    if base is None:
        # KRX가 이 서버를 막았어도 어제까지의 목록은 파일로 있다. 이걸 안 쓰면 한국 종목이
        # 전부 열리지 않는다.
        base = _krx_listing_recent()
    if base is None:
        # FinanceDataReader 일부 버전은 연결 실패 뒤 내부 지역변수 오류를 다시 내보내
        # 실제 원인을 가린다. 사용자에게 복구 가능한 메시지를 보여주고 원 예외는 보존한다.
        raise RuntimeError(
            "KRX 종목 목록을 가져오지 못했습니다. 인터넷 연결 또는 KRX 서비스 상태를 "
            "확인한 뒤 잠시 후 다시 시도하세요."
        ) from last
    base = base.rename(columns={"Symbol": "Code"})
    if not _marcap_usable(base):
        # 시세 칸만 빈 목록 — 최근 날짜 파일로 **통째로** 바꾼다. 시총만 갈아 끼우면
        # 종가·주식수와 날짜가 어긋난다.
        recent = _krx_listing_recent()
        if recent is None:
            print("[universe] KRX 상장목록의 시총이 비어 있고 최근 "
                  f"{KRX_LISTING_LOOKBACK_DAYS}일 안에 대신 쓸 파일도 없습니다 — 시총 없이 "
                  "진행합니다. 피어 규모 근접과 이번 KR 회귀 계수가 빠집니다.", flush=True)
        else:
            base = recent.rename(columns={"Symbol": "Code"})
    keep = [c for c in ["Code", "Name", "Market", "Marcap", "Stocks", "Close"] if c in base.columns]
    base = base[keep].copy()

    desc = _krx_desc()
    if desc is None:
        # 예전에는 이 실패를 `except Exception: pass`로 삼켰다. 그러면 업종이 빈
        # 목록이 정상처럼 흘러가 KR 계수가 조용히 0행이 된다 — 6일 걸려 발견했다.
        print("[universe] KRX 업종분류를 받지 못했습니다 — 업종 없이 진행합니다. "
              "이번 KR 회귀 계수는 만들어지지 않습니다.", flush=True)
    else:
        desc = desc.rename(columns={"Symbol": "Code",
                                    "Industry": "Sector", "Sector": "SubSector"})
        cols = [c for c in ["Code", "Sector", "SubSector"] if c in desc.columns]
        if "Sector" in cols:
            base = base.merge(desc[cols], on="Code", how="left")
    for c in ("Sector", "SubSector"):
        if c not in base.columns:
            base[c] = np.nan

    base = base.dropna(subset=["Code", "Name"])
    base["Code"] = base["Code"].astype(str).str.zfill(6)
    # 우선주·스팩 등 코드 끝자리가 0이 아닌 종목은 피어 후보에서 제외
    base["is_common"] = base["Code"].str.endswith("0") & ~base["Name"].str.contains("스팩", na=False)
    return base.reset_index(drop=True)


def yahoo_ticker_kr(code: str, market: str) -> str:
    return f"{code}.KQ" if str(market).upper().startswith("KOSDAQ") else f"{code}.KS"


def find_kr(query: str) -> pd.DataFrame:
    """6자리 코드 또는 종목명(부분 일치)으로 검색. 정확명 일치 우선."""
    listing = get_kr_listing()
    q = query.strip()
    if q.isdigit() and len(q) <= 6:
        return listing[listing["Code"] == q.zfill(6)]
    exact = listing[listing["Name"] == q]
    if len(exact) > 0:
        return exact
    part = listing[listing["Name"].str.contains(q, case=False, na=False, regex=False)]
    return part.sort_values("Marcap", ascending=False) if "Marcap" in part.columns else part


@file_cache("kr_etf", ttl_hours=24 * 7, validate=lambda df: len(df) > 0)   # 실패(빈 표)는 붙들지 않는다
def get_kr_etf() -> pd.DataFrame:
    """국내 ETF 목록: Code, Name, MarCap(억원). 검색 자동완성용. 실패 시 빈 DF.

    주식 밸류에이션 대상은 아니지만(재무제표 없음) 검색에는 노출해, 고르면 포트폴리오로 안내한다.
    """
    import FinanceDataReader as fdr

    try:
        e = fdr.StockListing("ETF/KR")
    except Exception:
        return pd.DataFrame(columns=["Code", "Name", "MarCap"])
    e = e.rename(columns={"Symbol": "Code"})
    keep = [c for c in ["Code", "Name", "MarCap"] if c in e.columns]
    e = e[keep].dropna(subset=["Code", "Name"]).copy()
    e["Code"] = e["Code"].astype(str).str.zfill(6)
    return e.reset_index(drop=True)


def select_peers_kr(code: str, n: int = 10) -> list[str]:
    """같은 섹터에서 **시총이 자사와 가까운** n개 (자기 자신 포함, 보통주만) — ADR-0013.

    예전에는 '시총 상위 n'이었다. 그러면 소형주의 후보가 그 업종의 거인들로만 채워지고
    (참엔지니어링의 피어 8곳이 자사의 161~873배였다), 뒤에 붙은 1/5~5배 창이 전부를
    걸러 ①이 통째로 빠졌다. **창을 고칠 게 아니라 후보를 고르는 이 단계를 고쳐야 한다.**

    KRX 상장목록에 `Marcap`이 있어 **다운로드 전에** 규모로 고를 수 있다. 여기서 고치지
    않으면 잘못된 후보를 받아온 뒤 `trim_peers`가 그중에서 고르게 되어 할 일이 없다.

    거리는 `|log(시총 / 자사 시총)|`이다 — 2배와 1/2배를 같은 거리로 본다.
    자사 시총을 모르거나 비양수면 종전 '시총 상위' 순서로 물러난다.
    """
    listing = get_kr_listing()
    me = listing[listing["Code"] == code]
    if me.empty:
        return [code]
    sector = me.iloc[0].get("Sector")
    pool = listing[listing["is_common"]]
    if isinstance(sector, str) and sector.strip():
        pool = pool[pool["Sector"] == sector]
    else:
        return [code]
    if "Marcap" in pool.columns:
        self_mc = pd.to_numeric(me.iloc[0].get("Marcap"), errors="coerce")
        mc = pd.to_numeric(pool["Marcap"], errors="coerce")
        if pd.notna(self_mc) and self_mc > 0:
            dist = (np.log(mc.where(mc > 0)) - np.log(float(self_mc))).abs()
            pool = pool.assign(_d=dist).sort_values("_d", na_position="last")
        else:
            pool = pool.sort_values("Marcap", ascending=False)
    codes = pool["Code"].tolist()
    if code not in codes:
        codes = [code] + codes
    # 자기 자신을 맨 앞으로 — 거리 0이라 이미 앞이지만, 결측·동률에서도 보장한다
    codes = [code] + [c for c in codes if c != code]
    return codes[:n]


# ── 미국 ────────────────────────────────────────────────────────────────
@file_cache("sp500", ttl_hours=24 * 7)
def get_sp500() -> pd.DataFrame:
    """S&P 500 구성종목: Symbol, Name, Sector(GICS), SubIndustry."""
    import io

    import requests

    url = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            timeout=30,
        )
        resp.raise_for_status()
        tables = pd.read_html(io.StringIO(resp.text))
    except Exception as exc:
        raise RuntimeError(
            "S&P 500 종목 목록을 가져오지 못했습니다. 인터넷 연결 또는 데이터 원본 상태를 "
            "확인한 뒤 잠시 후 다시 시도하세요."
        ) from exc
    df = tables[0]
    df = df.rename(columns={
        "Symbol": "Symbol", "Security": "Name",
        "GICS Sector": "Sector", "GICS Sub-Industry": "SubIndustry",
    })
    df = df[["Symbol", "Name", "Sector", "SubIndustry"]].dropna(subset=["Symbol"])
    # 야후 표기 (BRK.B → BRK-B)
    df["Symbol"] = df["Symbol"].str.replace(".", "-", regex=False)
    return df.reset_index(drop=True)


SP400_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies"
SP600_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies"


def _wiki_index_table(url: str) -> pd.DataFrame:
    """위키백과 지수 구성종목 표 → Symbol·Sector·SubIndustry.

    페이지마다 표가 여러 개다(구성종목·편입편출 이력·각주). 순서에 기대지 않고
    'Symbol'과 'GICS Sector'를 **둘 다** 가진 표를 골라야 구성종목 표를 집는다 —
    S&P 400 페이지는 편입편출 이력 표가 구성종목 표보다 행이 많다.
    """
    import io

    import requests

    resp = requests.get(
        url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        timeout=30)
    resp.raise_for_status()
    for t in pd.read_html(io.StringIO(resp.text)):
        cols = [str(c) for c in t.columns]
        if "Symbol" in cols and "GICS Sector" in cols:
            out = t[["Symbol", "GICS Sector", "GICS Sub-Industry"]].copy()
            out.columns = ["Symbol", "Sector", "SubIndustry"]
            # 야후는 클래스 구분에 하이픈을 쓴다(BRK.B → BRK-B)
            out["Symbol"] = out["Symbol"].astype(str).str.replace(".", "-", regex=False)
            return out
    raise RuntimeError(f"구성종목 표를 찾지 못했습니다: {url}")


# 축소된 유니버스를 캐시하지 않는다. 임계 1000은 **S&P 600(소형주 계층)이 들어왔는가**를
# 가르는 값이다 — 500만이면 503행(하한 $7.0B), 500+400이면 903행(하한 약 $2B), 600이
# 들어와야 1,100행을 넘고 하한이 $0.54B로 내려간다. 하한을 낮추는 것이 이 유니버스를
# 넓힌 이유이므로, 그 계층이 빠진 결과는 7일 동안 붙들고 있으면 안 된다.
# validate가 실패하면 file_cache는 저장하지 않고 마지막 정상 캐시를 대신 내준다.
# `Index` 열도 validate가 본다 — 캐시 이름(`sp1500`)만으로는 **열이 늘기 전에 저장된
# 7일짜리 캐시가 그대로 통과한다.** 이름에 버전을 붙이는 대신 실제 모양을 확인하는 쪽을
# 골랐다(`_coefficients_usable`이 같은 이유로 같은 선택을 했다 — 버전을 올리는 걸 잊어도
# 이 검사는 막는다).
SP1500_MIN_ROWS = 1000   # 이보다 얇으면 400·600 중 하나를 못 받은 것 — 캐시에 남기지 않는다


@file_cache("sp1500", ttl_hours=24 * 7,
            validate=lambda df: len(df) > SP1500_MIN_ROWS and "Index" in df.columns)
def get_sp1500() -> pd.DataFrame:
    """S&P 500 + 400 MidCap + 600 SmallCap = 약 1,500종목.

    ①의 회귀(ADR-0014)가 학습 표본으로 쓴다. S&P 500만 쓰면 시총 하한이 $7.0B이라
    그보다 작은 종목이 전부 외삽이 되는데, 한국 전 종목 실측에서 **대형주만으로 학습한
    계수는 규모 효과를 크게 과소추정**했다(β 0.066(상위 65) → 0.161(상위 500) →
    0.276(전체)). 게다가 그 예측 편향이 전부 양수라, 외삽은 소형주를 체계적으로
    '저평가' 쪽으로 밀어 올린다 — 이 ADR이 없애려는 바로 그 편향이다.
    400·600을 더하면 하한이 $0.54B로 내려가 외삽 구간이 대부분 사라진다.

    세 목록 모두 같은 위키백과 표 스키마라 새 의존성이 없다. 한 지수를 못 받아도
    나머지로 진행한다 — 표본이 조금 줄 뿐 계수는 여전히 설 수 있다.

    **어느 지수에서 왔는지를 `Index` 열에 남긴다.** 이 표에는 시가총액 열이 없어
    (ADR-0013 결정 넷이 미국 피어 선정에서 같은 제약을 적었다) 규모로 표본을 나눌 수가
    없는데, 세 지수가 곧 대·중·소형 구분이라 그 자체가 규모 층이다. 1,500종목의 시총을
    따로 받으면 종목마다 왕복이 한 번씩 더 드는데, 이미 나뉘어 온 것을 버리고 다시 살
    이유가 없다. `check_confidence.py`가 층화표집에 쓴다.
    """
    frames = [get_sp500()[["Symbol", "Sector", "SubIndustry"]].assign(Index="S&P 500")]
    for url, name in ((SP400_URL, "S&P 400"), (SP600_URL, "S&P 600")):
        try:
            frames.append(_wiki_index_table(url).assign(Index=name))
        except Exception:
            continue
    # 세 지수는 배타적이라 정상적으로는 겹치지 않는다. 재편 중 위키백과 페이지들이
    # 동기화되기 전 잠깐 겹칠 수 있는데, 그때는 먼저 온 S&P 500 쪽 분류를 남긴다.
    return pd.concat(frames, ignore_index=True).drop_duplicates("Symbol")


def find_us(query: str) -> pd.DataFrame:
    """심볼 또는 회사명으로 S&P500 내 검색. 없으면 빈 DF (직접 티커 사용은 허용)."""
    sp = get_sp500()
    q = query.strip()
    exact = sp[sp["Symbol"].str.upper() == q.upper()]
    if len(exact) > 0:
        return exact
    return sp[sp["Name"].str.contains(q, case=False, na=False, regex=False)]


# 대표 미국 ETF(심볼, 이름) — 검색 자동완성용 큐레이션. 전체 목록(fdr ETF/US)은 콜드 수집이
# 수십 초라 라이브에서 자동완성을 막으므로, 거래대금 상위·대표 상품만 정적으로 둔다(네트워크 0).
US_ETFS: tuple = (
    ("SPY", "SPDR S&P 500 ETF"), ("VOO", "Vanguard S&P 500 ETF"), ("IVV", "iShares Core S&P 500 ETF"),
    ("VTI", "Vanguard Total Stock Market ETF"), ("QQQ", "Invesco QQQ Trust (Nasdaq 100)"),
    ("QQQM", "Invesco Nasdaq 100 ETF"), ("DIA", "SPDR Dow Jones Industrial Average ETF"),
    ("IWM", "iShares Russell 2000 ETF"), ("VUG", "Vanguard Growth ETF"), ("VTV", "Vanguard Value ETF"),
    ("SCHD", "Schwab US Dividend Equity ETF"), ("VYM", "Vanguard High Dividend Yield ETF"),
    ("VIG", "Vanguard Dividend Appreciation ETF"), ("DGRO", "iShares Core Dividend Growth ETF"),
    ("DVY", "iShares Select Dividend ETF"), ("HDV", "iShares Core High Dividend ETF"),
    ("JEPI", "JPMorgan Equity Premium Income ETF"), ("JEPQ", "JPMorgan Nasdaq Equity Premium Income ETF"),
    ("SCHG", "Schwab US Large-Cap Growth ETF"), ("SCHX", "Schwab US Large-Cap ETF"),
    ("VGT", "Vanguard Information Technology ETF"), ("XLK", "Technology Select Sector SPDR"),
    ("XLF", "Financial Select Sector SPDR"), ("XLE", "Energy Select Sector SPDR"),
    ("XLV", "Health Care Select Sector SPDR"), ("XLY", "Consumer Discretionary Select Sector SPDR"),
    ("XLP", "Consumer Staples Select Sector SPDR"), ("XLI", "Industrial Select Sector SPDR"),
    ("XLU", "Utilities Select Sector SPDR"), ("XLB", "Materials Select Sector SPDR"),
    ("XLRE", "Real Estate Select Sector SPDR"), ("XLC", "Communication Services Select Sector SPDR"),
    ("SMH", "VanEck Semiconductor ETF"), ("SOXX", "iShares Semiconductor ETF"),
    ("VEA", "Vanguard FTSE Developed Markets ETF"), ("VWO", "Vanguard FTSE Emerging Markets ETF"),
    ("VXUS", "Vanguard Total International Stock ETF"), ("EFA", "iShares MSCI EAFE ETF"),
    ("IEMG", "iShares Core MSCI Emerging Markets ETF"), ("EEM", "iShares MSCI Emerging Markets ETF"),
    ("BND", "Vanguard Total Bond Market ETF"), ("AGG", "iShares Core US Aggregate Bond ETF"),
    ("TLT", "iShares 20+ Year Treasury Bond ETF"), ("IEF", "iShares 7-10 Year Treasury Bond ETF"),
    ("SHY", "iShares 1-3 Year Treasury Bond ETF"), ("LQD", "iShares Investment Grade Corporate Bond ETF"),
    ("HYG", "iShares High Yield Corporate Bond ETF"), ("TIP", "iShares TIPS Bond ETF"),
    ("BIL", "SPDR 1-3 Month T-Bill ETF"), ("GLD", "SPDR Gold Shares"), ("IAU", "iShares Gold Trust"),
    ("SLV", "iShares Silver Trust"), ("USO", "United States Oil Fund"),
    ("ARKK", "ARK Innovation ETF"), ("VNQ", "Vanguard Real Estate ETF"),
    ("SCHF", "Schwab International Equity ETF"), ("SCHB", "Schwab US Broad Market ETF"),
    ("SPLG", "SPDR Portfolio S&P 500 ETF"), ("SPYG", "SPDR Portfolio S&P 500 Growth ETF"),
    ("SPYD", "SPDR Portfolio S&P 500 High Dividend ETF"), ("RSP", "Invesco S&P 500 Equal Weight ETF"),
    ("TQQQ", "ProShares UltraPro QQQ (3x)"), ("SQQQ", "ProShares UltraPro Short QQQ (3x)"),
    ("SOXL", "Direxion Daily Semiconductor Bull 3x"), ("UPRO", "ProShares UltraPro S&P500 (3x)"),
    # 2배도 함께 — 3배만 있으면 "QLD는 왜 안 나오나" 같은 혼란이 생긴다.
    ("QLD", "ProShares Ultra QQQ (2x)"), ("SSO", "ProShares Ultra S&P500 (2x)"),
    ("BITO", "ProShares Bitcoin Strategy ETF"), ("IBIT", "iShares Bitcoin Trust"),
    ("MOAT", "VanEck Morningstar Wide Moat ETF"), ("QUAL", "iShares MSCI USA Quality Factor ETF"),
    ("MTUM", "iShares MSCI USA Momentum Factor ETF"), ("USMV", "iShares MSCI USA Min Vol Factor ETF"),
)


def get_us_etf() -> pd.DataFrame:
    """대표 미국 ETF 목록: Symbol, Name (정적 큐레이션 → 즉시). 검색 자동완성용.

    파일 캐시를 쓰지 않는다 — 소스 상수를 그대로 옮기는 즉시 연산이라 캐시할 게 없고,
    캐시를 걸면 목록에 종목을 추가해도 만료 전까지 반영되지 않아 "분명 넣었는데 검색이
    안 된다"가 된다(실측: QLD 추가 후 7일 캐시 때문에 옛 목록이 계속 나왔다).
    """
    return pd.DataFrame(list(US_ETFS), columns=["Symbol", "Name"])


def select_peers_us(symbol: str, n: int = 10) -> tuple[list[str], str | None]:
    """S&P500 내 같은 GICS Sub-Industry 우선, 부족하면 같은 Sector로 보충.

    반환: (야후 티커 후보 목록, 피어 기준 설명)
    """
    symbol = symbol.upper()
    sp = get_sp500()
    me = sp[sp["Symbol"] == symbol]
    if me.empty:
        return [symbol], None  # S&P500 밖 → provider에서 info 섹터로 재시도
    sub, sec = me.iloc[0]["SubIndustry"], me.iloc[0]["Sector"]
    cands = sp[sp["SubIndustry"] == sub]["Symbol"].tolist()
    basis = f"GICS 세부산업 '{sub}'"
    if len(cands) < max(4, min(n, 6)):
        extra = sp[(sp["Sector"] == sec) & (~sp["Symbol"].isin(cands))]["Symbol"].tolist()
        cands = cands + extra[: max(0, int(n * 1.5) - len(cands))]
        basis = f"GICS 섹터 '{sec}' (세부산업 표본 부족으로 확장)"
    if symbol not in cands:
        cands = [symbol] + cands
    return cands, basis


# 야후 섹터명 → GICS 섹터명 근사 대응. 피어 후보(`peers_us_by_sector`)와 회귀 업종 라벨
# (`gics_sector_us`)이 같은 한 벌을 쓴다 — 미국 계수표의 키가 GICS 이름이라, 야후 이름이
# 그대로 들어가면 계수표에 없어 조용히 '기타'(업종 효과 0)가 된다(ADR-0044와 같은 누수).
YAHOO_TO_GICS_SECTOR = {
    "Technology": "Information Technology", "Financial Services": "Financials",
    "Consumer Cyclical": "Consumer Discretionary", "Consumer Defensive": "Consumer Staples",
    "Healthcare": "Health Care", "Communication Services": "Communication Services",
    "Industrials": "Industrials", "Energy": "Energy", "Utilities": "Utilities",
    "Basic Materials": "Materials", "Real Estate": "Real Estate",
}


# S&P 1500 표를 못 받은 뒤 이 시간 동안은 다시 시도하지 않는다. 이 조회는 S&P 500 밖 종목의
# **요청 경로**에 있다 — 위키 두 장을 순서대로 받고(각 타임아웃 30초), 한 장이라도 실패하면
# 표가 얇아 캐시에 안 남는다. 기억하지 않으면 그동안 그런 종목의 조회마다 최대 60초가 붙는다.
SP1500_RETRY_SEC = 600
_sp1500_failed_at: float | None = None


def _sp1500_or_none():
    """S&P 1500 표. 최근에 실패했으면 곧장 None(호출부가 대응표로 내려간다)."""
    global _sp1500_failed_at
    now = time.monotonic()
    if _sp1500_failed_at is not None and now - _sp1500_failed_at < SP1500_RETRY_SEC:
        return None
    try:
        sp = get_sp1500()
    except Exception:  # noqa: BLE001 — 원인을 가리지 않는다. 대응표가 받는다
        sp = None
    # 500만 받고 400·600을 못 받은 얇은 표는 `get_sp1500`의 검사에 걸려 캐시에 안 남는다 —
    # 이번 한 번은 쓰되, 다음 호출들이 위키를 다시 두드리지 않게 실패로 적어 둔다.
    if sp is None or len(sp) <= SP1500_MIN_ROWS:
        _sp1500_failed_at = now
        return sp if sp is not None and len(sp) else None
    _sp1500_failed_at = None
    return sp


def gics_sector_us(symbol: str, yahoo_sector: str | None) -> tuple[str, str]:
    """(회귀·금융업 판별용 GICS 섹터, 출처) — 출처는 'sp1500' | 'map' | 'raw'.

    1. `get_sp1500()`의 GICS 섹터 — S&P 400·600 종목이 여기서 잡힌다. 회귀 학습 표본이
       바로 이 표라, 학습 때와 같은 라벨을 쓰게 된다.
    2. 거기 없으면 야후 섹터를 `YAHOO_TO_GICS_SECTOR`로 옮긴다.
    3. 대응이 없으면 원문 그대로('raw') — 호출부가 사용자에게 알린다.

    S&P 1500 표는 7일 파일 캐시다(`get_sp1500`). 못 받아도 2로 내려간다 — 업종 라벨
    조회가 분석 전체를 죽이면 안 된다.
    """
    sym = (symbol or "").upper()
    sp = _sp1500_or_none()
    if sp is not None:
        try:
            hit = sp[sp["Symbol"].astype(str).str.upper() == sym]
            if len(hit) and isinstance(hit.iloc[0]["Sector"], str) and hit.iloc[0]["Sector"]:
                return hit.iloc[0]["Sector"], "sp1500"
        except Exception:  # noqa: BLE001 — 표 모양이 달라도 라벨 조회가 분석을 죽이면 안 된다
            pass
    raw = yahoo_sector or ""
    if raw in YAHOO_TO_GICS_SECTOR:
        return YAHOO_TO_GICS_SECTOR[raw], "map"
    if raw in YAHOO_TO_GICS_SECTOR.values():       # 이미 GICS 이름으로 온 경우
        return raw, "map"
    return raw, "raw"


def peers_us_by_sector(symbol: str, sector: str, n: int = 10) -> tuple[list[str], str | None]:
    """S&P500 밖 종목: info 섹터와 GICS 섹터를 매칭해 후보 구성 (근사)."""
    sp = get_sp500()
    gics = YAHOO_TO_GICS_SECTOR.get(sector, sector)
    pool = sp[sp["Sector"] == gics]["Symbol"].tolist()
    if not pool:
        return [symbol], None
    cands = [symbol] + pool[: int(n * 1.5)]
    return cands, f"GICS 섹터 '{gics}' (S&P500 밖 종목이라 섹터 기준 근사)"


# ── 공통 ────────────────────────────────────────────────────────────────
KR_FINANCIAL_KEYWORDS = ["은행", "보험", "금융", "증권", "신탁", "투자", "캐피탈", "카드"]
US_FINANCIAL_SECTORS = ["Financial Services", "Financials"]


def detect_financial(sector: str | None, industry: str | None, market: str) -> bool:
    text = f"{sector or ''} {industry or ''}"
    if market == "KR":
        return any(k in text for k in KR_FINANCIAL_KEYWORDS)
    return (sector or "") in US_FINANCIAL_SECTORS or "Insurance" in text or "Bank" in text
