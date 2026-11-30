"""업종 피어 대비 백분위 점수화 (0~100).

같은 소스(yfinance info + 네이버/KRX 보정)의 값끼리 비교하기 위해
타깃 값도 피어 테이블의 자기 행(is_self)에서 가져온다.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

# 지표별 유효 범위 (이상치·무의미 값 제거)
_BOUNDS = {
    "per": (0.01, 300), "forward_per": (0.01, 300), "pbr": (0.01, 100),
    "psr": (0.01, 100), "ev_ebitda": (0.01, 200), "div_yield": (0.0, 0.30),
    "roe": (-3, 3), "roa": (-2, 2),
    "gross_margin": (-1, 1), "op_margin": (-2, 1), "net_margin": (-3, 1),
    "rev_growth": (-0.95, 5), "earnings_growth": (-0.95, 10),
    "debt_to_equity": (0, 2000), "current_ratio": (0.01, 20),
    "fcf_yield": (-1, 1), "ocf_yield": (-1, 1), "beta": (-1, 5),
}

# 카테고리 → [(피어 컬럼, 높을수록 좋은가)]
CATEGORY_SPECS: dict[str, list[tuple[str, bool]]] = {
    "밸류에이션": [("per", False), ("pbr", False), ("psr", False),
              ("ev_ebitda", False), ("div_yield", True)],
    "수익성": [("roe", True), ("roa", True), ("gross_margin", True),
            ("op_margin", True), ("net_margin", True)],
    "성장성": [("rev_growth", True), ("earnings_growth", True)],
    "재무 안정성": [("debt_to_equity", False), ("current_ratio", True)],
    "현금흐름": [("fcf_yield", True), ("ocf_yield", True)],
}

# 금융업에서 비교가 무의미한 피어 컬럼
_FINANCIAL_SKIP = {"psr", "ev_ebitda", "debt_to_equity", "current_ratio",
                   "fcf_yield", "ocf_yield"}


@dataclass
class CategoryScores:
    scores: dict = field(default_factory=dict)        # 카테고리 → 0~100 | None
    details: dict = field(default_factory=dict)       # 카테고리 → [(지표, 내값, 피어중앙값, 점수)]
    overall: float | None = None
    n_peers: int = 0


def sanitize_peer_frame(peers: pd.DataFrame) -> pd.DataFrame:
    """유효 범위를 벗어난 값(음수 PBR, ROE 1800% 등)을 NaN 처리한 복사본."""
    df = peers.copy()
    for col, (lo, hi) in _BOUNDS.items():
        if col in df.columns:
            v = pd.to_numeric(df[col], errors="coerce")
            df[col] = v.where((v >= lo) & (v <= hi))
    return df


def comparable_peers(peers: pd.DataFrame, self_mcap: float | None,
                     factor: float = 5.0) -> pd.DataFrame:
    """밸류에이션용 규모 비교가능 피어 — 시총이 자사의 1/factor~factor 범위만.

    AI 업종분류가 초소형주를 섞으면(예: 28조 기업의 피어에 0.1조 기업) 멀티플
    중앙값이 소형주 디스카운트에 오염된다. 필터 후 남는 피어가 3개 미만이면
    해당 지표는 peer_median의 최소표본 규칙에 걸려 자연히 건너뛰게 된다
    (오염된 값보다 '계산 불가'가 정직하다). 점수·비교표는 원본 피어를 유지한다.

    **factor는 20에서 5로 좁혔다(ADR-0011).** 20배는 위아래로 400배 폭이라 필터라고
    부르기 어려웠다. 게다가 시총 분포가 오른쪽으로 길어 이 창은 **위로만 열린다** —
    전 종목 실측에서 최소형주의 피어 시총 중앙값이 자사의 2.67배였고, 대형주는 반대로
    0.21배였다. 대형주가 유동성·커버리지로 받는 높은 멀티플이 소형주 적정가로 흘러
    들어가, 시총과 괴리율의 순위상관이 −0.261까지 갔다(scripts/check_size_bias.py).
    5로 좁히면 −0.147이 된다.
    """
    df = sanitize_peer_frame(peers)
    if not self_mcap or "market_cap" not in df.columns or "is_self" not in df.columns:
        return df
    keep = df["is_self"] | (pd.to_numeric(df["market_cap"], errors="coerce")
                            .between(self_mcap / factor, self_mcap * factor))
    return df[keep.fillna(False)]


# 화면이 배수를 어느 자로 재는가 (ADR-0020). `screen_multiple`의 두 번째 반환값.
BASIS_DISCLOSED = "공시"        # 피어 프레임 = 제공자 공시값. 업종 중앙값과 같은 자다
BASIS_OWN = "자체계산"           # indicators = 우리가 계산한 값. 중앙값과 자가 다르다


def self_multiple(peers: pd.DataFrame, col: str):
    """피어 프레임의 **자사 행**에서 배수를 꺼낸다 (없으면 None).

    업종 중앙값(`peer_median`)과 같은 프레임·같은 출처에서 가져오므로, 이 값과 중앙값의
    비교는 양변이 같은 자를 쓴다. 그것이 이 함수가 있는 이유다(#86).
    """
    if col not in peers.columns or "is_self" not in peers.columns:
        return None
    me = peers[peers["is_self"]]
    if me.empty:
        return None
    v = me.iloc[0].get(col)
    return None if v is None or pd.isna(v) else float(v)


def screen_multiple(peers: pd.DataFrame, col: str, own_calc: float | None):
    """화면이 쓸 배수와 그 근거 — `(값, 근거)`.

    **「현재」와 「업종 중앙값」은 같은 자여야 한다**(ADR-0020). 그래서 공시값(피어 프레임)을
    먼저 쓴다. 우리가 계산한 값(`indicators`)은 같은 회사의 같은 지표를 다른 자로 잰
    것이라, 그것을 공시값들의 중앙값과 나란히 놓으면 비교가 기울어진다 — 실측에서 5종목
    중 2종목의 판정이 그 차이만으로 뒤집혔다(`scripts/check_multiple_definition.py`).

    공시값이 없으면 자체계산으로 내려간다. 값을 감추는 것보다 낫지만, **그때는 부르는 쪽이
    비교 판정을 만들면 안 된다** — 근거를 함께 돌려주는 이유가 그것이다.
    """
    v = self_multiple(peers, col)
    if v is not None:
        return v, BASIS_DISCLOSED
    return (own_calc, BASIS_OWN) if own_calc is not None else (None, None)


def peer_median(peers: pd.DataFrame, col: str, exclude_self: bool = True,
                min_n: int = 3):
    """정제된 피어 중앙값 (표본 min_n개 미만이면 None).

    min_n 기본 3. 규모 비교가능 피어(comparable_peers)처럼 품질 필터를 거친
    표본은 호출부에서 2까지 낮춰 쓸 수 있다.
    """
    if col not in peers.columns:
        return None
    df = peers[~peers["is_self"]] if exclude_self and "is_self" in peers.columns else peers
    v = df[col].dropna()
    return float(v.median()) if len(v) >= min_n else None


def _percentile_score(target: float, peer_values: pd.Series, higher_better: bool) -> float:
    """타깃이 피어보다 '나은' 비율 (동률 0.5) × 100."""
    v = peer_values.dropna()
    better = (target > v) if higher_better else (target < v)
    ties = np.isclose(v, target)
    # 비김으로 센 것은 이김에서 뺀다 — 안 그러면 10.00001이 10을 '이기고 비기기도' 해서
    # 부동소수 잡음만으로 점수가 뛴다(16.7 → 50점, 낮을수록 좋은 지표는 100점을 넘었다).
    better = better & ~ties
    return float((better.sum() + 0.5 * ties.sum()) / len(v) * 100)


def compute_scores(peers: pd.DataFrame, self_ticker: str,
                   is_financial: bool = False) -> CategoryScores:
    out = CategoryScores()
    if peers.empty or "is_self" not in peers.columns or not peers["is_self"].any():
        return out
    df = sanitize_peer_frame(peers)
    me = df[df["is_self"]].iloc[0]
    others = df[~df["is_self"]]
    out.n_peers = len(others)

    for cat, specs in CATEGORY_SPECS.items():
        rows, scores = [], []
        for col, higher in specs:
            if is_financial and col in _FINANCIAL_SKIP:
                continue
            target = me.get(col)
            pv = others[col].dropna() if col in others.columns else pd.Series(dtype=float)
            n_avail = int(len(pv))                     # 이 지표 값을 가진 피어 수 (표본 부족 사유 표시용)
            med = float(pv.median()) if n_avail >= 3 else None
            if target is None or (isinstance(target, float) and np.isnan(target)) or n_avail < 3:
                rows.append((col, target, med, None, n_avail))
                continue
            sc = _percentile_score(float(target), pv, higher)
            scores.append(sc)
            rows.append((col, float(target), med, sc, n_avail))
        out.details[cat] = rows
        out.scores[cat] = float(np.mean(scores)) if scores else None

    valid = [v for v in out.scores.values() if v is not None]
    out.overall = float(np.mean(valid)) if valid else None
    return out


# 저평가·우량 랭킹용 지표 (피어 컬럼, 낮을수록 좋은가)
_VALUE_METRICS = [("per", False), ("pbr", False), ("psr", False), ("ev_ebitda", False)]
_QUALITY_METRICS = [("roe", True), ("op_margin", True)]
_RANK_FIN_SKIP = {"psr", "ev_ebitda"}


def _pctrank(series: pd.Series, higher_better: bool) -> pd.Series:
    """피어 내 백분위(0~100). NaN은 유지."""
    r = series.rank(pct=True) * 100
    return r if higher_better else 100 - r


def rank_peers_cheapness(peers: pd.DataFrame, is_financial: bool = False,
                         value_weight: float = 0.6) -> pd.DataFrame:
    """업종 내 '싸고 우량한' 순 랭킹. 이미 로드된 피어 지표만 사용(추가 조회 없음).

    combined = value_weight·가치점수 + (1-value_weight)·우량점수, 둘 다 피어 백분위 평균.

    가중 60/40의 성격(ADR-0005): 학술적 최적값이 아니라 **관례적 기본값**이다 —
    이 랭킹의 목적이 '저평가 후보 발견'(가치가 주), 수익성은 밸류트랩을 거르는
    보정(부)이라 가치에 더 큰 가중을 준다. 정밀한 순위 판단용이 아니라 탐색용이며,
    가중을 바꿔도 상·하위권 구성이 크게 흔들리지 않는지 확인해 문서화했다.
    """
    if peers.empty:
        return pd.DataFrame()
    df = sanitize_peer_frame(peers)
    vcols = [c for c, _ in _VALUE_METRICS
             if c in df.columns and not (is_financial and c in _RANK_FIN_SKIP)]
    qcols = [c for c, _ in _QUALITY_METRICS if c in df.columns]

    vparts = [_pctrank(df[c], False) for c in vcols]
    qparts = [_pctrank(df[c], True) for c in qcols]
    value_score = pd.concat(vparts, axis=1).mean(axis=1) if vparts else pd.Series(np.nan, df.index)
    quality_score = pd.concat(qparts, axis=1).mean(axis=1) if qparts else pd.Series(np.nan, df.index)

    out = pd.DataFrame({
        "name": df.get("name"), "market_cap": df.get("market_cap"),
        "per": df.get("per"), "pbr": df.get("pbr"), "roe": df.get("roe"),
        "value_score": value_score, "quality_score": quality_score,
        "is_self": df.get("is_self", False),
    })
    out["combined"] = (value_weight * out["value_score"].fillna(50)
                       + (1 - value_weight) * out["quality_score"].fillna(50))
    # 가치·우량 점수가 둘 다 없는 행은 랭킹에서 제외
    out = out[value_score.notna() | quality_score.notna()]
    return out.sort_values("combined", ascending=False)
