"""어느 조합이 맞았나 — 사전등록한 후보만 채점한다.

    python scripts/check_backtest_combos.py
    python scripts/check_backtest_combos.py --full     # 분할 안 한 전체기간도 함께
    python scripts/check_backtest_combos.py --market US --data-root <raw가 있는 data 폴더>

사전등록: `docs/review/B1-백테스트-사전등록.md` §3·§4·§5, 그리고 기준선은
`docs/review/2026-11-30-기준선-사전등록.md`.
**이 파일은 거기 적힌 후보만 잰다.** 새 후보를 넣고 싶으면 사전등록 문서를 먼저 고치고
왜 고치는지를 ADR에 남긴다(ADR-0024가 그 전례다).

**맨 위에 찍는 것이 화면의 판정이다**(①③⑤ · ADR-0035). 아래 'B1 옛 4축'은 ADR-0028이
*"현행 4축"*이라 부르며 헤드라인으로 삼았던 계산이고, ②가 판정에서 빠진 뒤로는 화면이
쓰지 않는다 — 이름이 낡은 채로 남아 문서가 화면에 없는 계산의 숫자를 인용하고 있었다.

채점(사전등록 §3)
-----------------
- **주** IC — 시점별 횡단면 Spearman(로그 괴리율, 이후 12개월 수익률).
  **9개 시점에 대해** 평균·t검정한다. 종목 수로 t검정하면 표본을 1,500배 부풀린 거짓이다.
- **부** Q5−Q1 — 괴리율 5분위 동일가중 롱숏 스프레드, 시점별로 낸 뒤 평균.
- **부** 단조성 — 5분위 평균수익률이 단조 증가하는가.
- 커버리지를 **반드시 함께** 낸다. 축을 빼면 눈금은 좋아지고 표본은 줄어든다.

종합 괴리율은 **판정과 같은 방식**으로 낸다 — `fair_mid = Σ wᵢ·fairᵢ`이므로
`fair_mid/price = Σ wᵢ·exp(gᵢ)`이고, 로그 괴리율은 `log(Σ wᵢ·exp(gᵢ))`다.
로그를 그냥 평균하면(기하평균) 판정과 다른 값이 되고, 그것이 ADR-0009이 잡아낸
*"우리 툴이 아닌 것을 검증하고 있었다"*와 같은 종류의 실수다.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.stdout.reconfigure(encoding="utf-8")

import backtest_baseline as BL                                          # noqa: E402
from src.analysis import valuation as V                                 # noqa: E402
from src.analysis.valuation import METHOD_WEIGHTS                       # noqa: E402

DATA = ROOT / "data" / "backtest"       # main()이 시장·--data-root에 맞춰 덮어쓴다 (읽는 곳)
OUT = DATA                              # 시점별 원자료 CSV를 쓰는 곳 — **언제나 이 작업 트리**

REL, BAND, RIM, NORM, EPV = ("업종 상대가치", "역사적 밴드", "수익가치(RIM)",
                             "정규화 이익", "EPV")
AXES = (REL, BAND, RIM, NORM, EPV)
SHORT = {REL: "①상대", BAND: "②밴드", RIM: "③RIM", NORM: "⑤정규", EPV: "EPV"}

W = {m: METHOD_WEIGHTS[m] for m in (REL, BAND, RIM, NORM)}   # 25/25/15/25 — **옛 4축**
VERDICT_W = BL.verdict_weights()                              # ①③⑤ — 화면이 지금 쓰는 것
# ADR-0028은 이 조합을 "B1 현행 4축"이라 불렀다. ADR-0035가 ②를 판정에서 뺀 뒤로는
# '현행'이 아니다 — 후보 번호(B1)는 사전등록의 것이라 그대로 두고 이름만 사실에 맞춘다.
B1 = "B1 옛 4축(②포함)"
SCREEN = "V  판정 ①③⑤(화면)"
IN_SAMPLE = (2017, 2018, 2019, 2020)                          # 사전등록 §4
OUT_SAMPLE = (2021, 2022, 2023, 2024, 2025)
N_QUANTILE = 5


# ── 후보 (사전등록 §5) — **여기 적힌 것만 잰다** ─────────────────────
def _plain(weights: dict):
    """가중평균 괴리율. 있는 축만으로 재정규화 — 판정의 `_weighted`와 같은 규칙."""
    def f(row):
        num = den = 0.0
        for m, w in weights.items():
            g = row.get(m)
            if g is not None and np.isfinite(g):
                num += w * np.exp(g)
                den += w
        return np.log(num / den) if den > 0 else np.nan
    return f


def _merged_rel_norm(row):
    """①⑤ 통합 — 둘을 먼저 한 축으로 합치고, 그 축이 ②③과 나란히 선다 (후보 B3).

    근거: `n_eff` 중앙 1.65~1.89(ADR-0022) · ①⑤가 **같은 회귀 배수**를 공유(ADR-0015).
    통합 축의 가중은 ①⑤ 가중의 합(0.5)이다 — 정보를 버리는 것이 아니라 이름을
    사실에 맞추는 것이므로 몫은 그대로 둔다.
    """
    pair = [np.exp(row[m]) for m in (REL, NORM)
            if row.get(m) is not None and np.isfinite(row.get(m, np.nan))]
    merged = float(np.mean(pair)) if pair else None
    num = den = 0.0
    if merged is not None:
        num, den = (W[REL] + W[NORM]) * merged, W[REL] + W[NORM]
    for m in (BAND, RIM):
        g = row.get(m)
        if g is not None and np.isfinite(g):
            num += W[m] * np.exp(g)
            den += W[m]
    return np.log(num / den) if den > 0 else np.nan


CANDIDATES = {
    # 5-A 축 하나하나 (질문 1)
    "A1 ①상대 단독":      _plain({REL: 1.0}),
    "A2 ②밴드 단독":      _plain({BAND: 1.0}),
    "A3 ③RIM 단독":       _plain({RIM: 1.0}),
    "A4 ⑤정규 단독":      _plain({NORM: 1.0}),
    "A5 EPV 단독":        _plain({EPV: 1.0}),
    # 5-B 어떻게 묶나 (질문 2)
    B1:                   _plain(W),
    "B2 옛 4축 동일가중":  _plain({m: 1.0 for m in W}),
    "B3 ①⑤통합+②③":     _merged_rel_norm,
    "B4 절대가치 강화":    _plain({**W, RIM: W[RIM] * 2}),
    "B5 EPV추가 5축":     _plain({**W, EPV: W[RIM]}),
    "B6 ②③만(옛 백테)":  _plain({BAND: W[BAND], RIM: W[RIM]}),
}
CANDIDATE_COUNT_NOTE = ("A 5개 + B 6개 + C 3개(변형 패널) + F 3개(개정 4) = **17개**를 봤다. "
                        "후보가 많을수록 우연히 잘 맞는 것이 하나는 나온다. "
                        "기준선 2개(1/PBR · E/P)는 2026-11-30 사전등록으로 따로 걸었다.")

# ── 화면의 판정과 기준선 (사전등록 2026-11-30) ───────────────────────
# 기준선은 '괴리율'이 아니라 배수의 역수다. IC와 분위는 순위만 쓰므로 그대로 선다.
HEADLINE = {
    SCREEN:            _plain(VERDICT_W),
    "BL1 1/PBR 단독":  lambda row: row.get(BL.PBR),
    "BL2 E/P 단독":    lambda row: row.get(BL.EP),
}

# ── 사후 관찰 — **사전등록 밖이다** ─────────────────────────────────
# 결과를 보고 만든 후보다. 여기 두는 이유는 숨기지 않기 위해서지 채택하려는 것이 아니다.
# 채택하면 그것이 정확히 사전등록이 막으려던 과최적화다. 다음 표본에서 **미리 등록해**
# 확인할 것 — 그때까지 이 줄들은 '가설'이지 '결과'가 아니다.
POSTHOC = {
    # P1은 ADR-0035로 **화면의 판정이 됐다** — 위 SCREEN과 같은 계산이다(같은 숫자가 나와야 한다).
    "P1 ①③⑤ (②를 뺌)": _plain({REL: W[REL], RIM: W[RIM], NORM: W[NORM]}),
    "P2 ①⑤ 만": _plain({REL: W[REL], NORM: W[NORM]}),
    "P3 ①③⑤+EPV": _plain({REL: W[REL], RIM: W[RIM], NORM: W[NORM], EPV: W[RIM]}),
}

# ── F-Score (사전등록 개정 4) — 후보가 14개에서 17개가 됐다 ────────────
# **다른 축들과 종류가 다르다.** ①②③⑤·EPV는 log(적정가/주가)를 내는데 F-Score는
# 가격을 내지 않으므로 점수 자체가 신호다. IC와 분위는 순위만 쓰므로 그대로 서지만,
# '괴리율'이라는 이름을 붙이지 않는다 — 이름을 잘못 붙이면 다음 사람이 %로 읽는다.
#
# 분모로 나눠 쓰는 이유: `fscore_max`가 9·8·7로 섞인다(실측 2025년 644/183/31).
# 6/9와 6/8을 같은 값으로 두면 데이터가 얇은 종목이 체계적으로 낮은 점수를 받는다.
# **F2의 바구니는 둘이고 서로 다른 것이다.**
#   · 사전등록(개정 4)이 못 박은 것 — 옛 5등급의 "크게 저평가". 패널의 `verdict` 열이
#     바로 그 옛 라벨이므로(패널은 ADR-0042 이전 코드로 지었다) 그 열에서 읽는다.
#   · 화면이 지금 쓰는 최상위 등급 — `VERDICTS[0]`("저평가" · 로그 괴리율 ≥ 0.897).
#     괴리율로 **다시 판정해서** 얻는다(`BL.verdict_now`).
# 여기 `BIG_UNDER = VERDICTS[0]` 한 줄이 있었다. 이름을 손으로 적지 않으려던 것인데,
# 옛 라벨이 든 열을 **새 이름으로** 걸러서 "크게 저평가"(2,666행) 대신 옛 "저평가"
# (574행 · 시점당 34~70행)에서 F2가 돌았고, 바구니가 얇아 잴 수 없는 것을 '실패'로 찍었다.
LEGACY_BIG_UNDER = "크게 저평가"   # 개정 4의 바구니 (표본의 42% · ADR-0028)
TOP_NOW = V.VERDICTS[0]            # 지금 화면의 최상위 등급 — 참고로만 잰다
FS_HIGH, FS_LOW = (7, 9), (0, 3)   # 사전등록 개정 4가 못 박은 바구니. **고치지 않는다**
FS_MIN_BUCKET = 15                 # 한쪽 바구니가 이보다 얇으면 그 시점은 못 잰다


def _fs_ratio(row):
    """F-Score ÷ 분모. 못 서면 NaN — 다른 후보와 같은 결측 규약."""
    s, m = row.get("fscore"), row.get("fscore_max")
    if s is None or m is None or not np.isfinite(s) or not np.isfinite(m) or m <= 0:
        return np.nan
    return float(s) / float(m)


def _fs_ratio_ex_eq(row):
    """7번(신주발행)을 뺀 8점 척도 — 그 신호가 유통주식수 근사라 가장 약하다."""
    s, m = row.get("fscore_ex_eq"), row.get("fscore_max")
    if s is None or m is None or not np.isfinite(s) or not np.isfinite(m) or m <= 0:
        return np.nan
    den = float(m) - (1.0 if float(m) >= 8 else 0.0)   # EQ_OFFER가 섰던 만큼만 뺀다
    return float(s) / den if den > 0 else np.nan


def _rank_blend(gap_fn):
    """판정 괴리율과 F-Score를 **순위로** 반반 섞는다 (F3).

    **이 결합식은 사전등록에 없다.** 개정 4는 *"판정에 얹으면"*이라고만 적었고 어떻게
    얹는지를 못 박지 않았다 — 그래서 F3은 셋 중 가장 약한 증거이고, 개정 4가 이미
    *"F3만 통과하면 채택하지 않는다"*고 적어 둔 이유가 이것이다.
    가장 단순한 것을 하나만 고른다: 두 순위의 평균. 여러 결합식을 재서 좋은 것을
    고르면 그것이 과최적화다.

    두 신호의 단위가 다르므로(로그 괴리율 vs 0~1 비율) **값이 아니라 순위**를 섞는다.
    """
    def f(sub: pd.DataFrame) -> pd.Series:
        gap = sub.apply(gap_fn, axis=1)
        fs = sub.apply(_fs_ratio, axis=1)
        both = gap.notna() & fs.notna()
        out = pd.Series(np.nan, index=sub.index)
        if both.sum() < 30:
            return out
        out[both] = (gap[both].rank(pct=True) + fs[both].rank(pct=True)) / 2.0
        return out
    return f


FSCORE_CANDIDATES = {
    "F1 F점수 단독":       _fs_ratio,
    "F1b F점수 8점척도":   _fs_ratio_ex_eq,
}


def fscore_within_verdict(panel: pd.DataFrame, in_bucket: pd.Series) -> pd.DataFrame:
    """**F2 — 핵심 가설.** 같은 판정 바구니 안에서 F-Score가 수익률을 가르나.

    사전등록 개정 4: *"'크게 저평가' 안 F-Score 상위(7~9) − 하위(0~3) 수익률 차
    ≥ +3.0%p 이고 t > 2"*. 바구니는 **원점수**로 자른다 — 개정 4가 그렇게 적었다.
    분모가 섞이는 문제는 비율 기준 결과를 나란히 내서 드러낸다.

    `in_bucket`은 어느 행이 그 바구니인지다 — 라벨 이름을 여기서 고르지 않는다.
    """
    rows = []
    for t, sub in panel.groupby("date"):
        b = sub[in_bucket.loc[sub.index] & sub["fwd_12m"].notna()
                & sub["fscore"].notna()]
        hi = b[b["fscore"].between(*FS_HIGH)]["fwd_12m"]
        lo = b[b["fscore"].between(*FS_LOW)]["fwd_12m"]
        rows.append({
            "date": t, "year": t.year, "n_bucket": len(b),
            "n_hi": len(hi), "n_lo": len(lo),
            "ret_hi": float(hi.mean()) if len(hi) >= FS_MIN_BUCKET else np.nan,
            "ret_lo": float(lo.mean()) if len(lo) >= FS_MIN_BUCKET else np.nan,
            "ic_in_bucket": (float(b["fscore"].rank().corr(b["fwd_12m"].rank()))
                             if len(b) >= 30 else np.nan)})
    df = pd.DataFrame(rows)
    df["diff"] = df["ret_hi"] - df["ret_lo"]
    return df


# ── 채점 ────────────────────────────────────────────────────────────
def score_date(g: pd.Series, r: pd.Series) -> dict:
    """한 시점 한 후보. g=로그 괴리율, r=이후 12개월 수익률."""
    ok = g.notna() & r.notna() & np.isfinite(g) & np.isfinite(r)
    g, r = g[ok], r[ok]
    n = len(g)
    if n < 30:
        return {"n": n, "ic": np.nan, "spread": np.nan, "mono": np.nan}
    ic = float(g.rank().corr(r.rank()))
    try:
        q = pd.qcut(g.rank(method="first"), N_QUANTILE, labels=False)
    except ValueError:
        return {"n": n, "ic": ic, "spread": np.nan, "mono": np.nan}
    means = r.groupby(q).mean()
    spread = float(means.iloc[-1] - means.iloc[0]) if len(means) == N_QUANTILE else np.nan
    mono = (float(np.corrcoef(np.arange(len(means)), means.to_numpy())[0, 1])
            if len(means) == N_QUANTILE else np.nan)
    return {"n": n, "ic": ic, "spread": spread, "mono": mono}


def _t_stat(x: np.ndarray) -> float:
    x = x[np.isfinite(x)]
    if len(x) < 2 or x.std(ddof=1) == 0:
        return np.nan
    return float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x))))


def evaluate(panel: pd.DataFrame, name: str, fn) -> pd.DataFrame:
    rows = []
    for t, sub in panel.groupby("date"):
        g = sub.apply(fn, axis=1)
        s = score_date(g, sub["fwd_12m"])
        s.update({"date": t, "year": t.year, "cand": name,
                  "cover": s["n"] / len(sub) if len(sub) else np.nan})
        rows.append(s)
    return pd.DataFrame(rows)


def summarise(per_date: pd.DataFrame, years) -> dict:
    d = per_date[per_date["year"].isin(years)]
    ic = d["ic"].to_numpy(float)
    return {"ic": float(np.nanmean(ic)) if len(ic) else np.nan,
            "t": _t_stat(ic),
            "spread": float(np.nanmean(d["spread"].to_numpy(float))) if len(d) else np.nan,
            "mono": float(np.nanmean(d["mono"].to_numpy(float))) if len(d) else np.nan,
            "cover": float(np.nanmean(d["cover"].to_numpy(float))) if len(d) else np.nan,
            "pos": int((ic > 0).sum()), "k": int(np.isfinite(ic).sum())}


def _table(title: str, rows: list[tuple[str, dict, dict]]) -> None:
    print(f"\n{title}")
    print(f"{'후보':<20}{'선택 IC':>9}{'검증 IC':>9}{'검증 t':>8}"
          f"{'검증 Q5−Q1':>11}{'단조':>7}{'양(+)':>7}{'커버':>7}")
    print("─" * 78)
    for name, ins, oos in rows:
        print(f"{name:<20}{ins['ic']:>9.3f}{oos['ic']:>9.3f}{oos['t']:>8.2f}"
              f"{oos['spread']:>10.1%}{oos['mono']:>7.2f}"
              f"{oos['pos']:>4d}/{oos['k']:<2d}{oos['cover']:>7.0%}")


def load(variant: str) -> pd.DataFrame | None:
    p = DATA / ("panel.parquet" if variant == "base" else f"panel_{variant}.parquet")
    if not p.exists():
        return None
    df = pd.read_parquet(p)
    df["date"] = pd.to_datetime(df["date"])
    for m in AXES:
        if m not in df.columns:
            df[m] = np.nan
    return df


def drop_high_drift(panel: pd.DataFrame, limit: float) -> pd.DataFrame:
    """주식수가 크게 늘어난 종목을 뺀다 — 시총 근사가 결론을 만들었는지 보는 검사.

    `backtest_shares.py`가 잰 드리프트를 쓴다. 근사의 방향이 '나중에 증자한 회사를
    과거에 비싸 보이게' 하는 쪽이고, 증자 많은 회사는 실제로 이후 수익률이 나쁘다 —
    즉 근사가 예측력을 **지어낼 수** 있다. 빼고도 결론이 남는지가 그 검사다.
    """
    p = DATA / "share_drift.parquet"
    if not p.exists():
        print("  ※ share_drift.parquet이 없다 — backtest_shares.py를 먼저 돌려라.")
        return panel
    d = pd.read_parquet(p)
    cols = [c for c in d.columns if c.startswith("drift")]
    worst = d[cols].max(axis=1)
    bad = set(worst[worst > limit].index)
    out = panel[~panel["code"].isin(bad)]
    print(f"  드리프트 >{limit}배 종목 {len(bad)}곳 제외 → "
          f"패널 {len(panel):,} → {len(out):,}행")
    return out


def _print_f2(fv: pd.DataFrame, bucket: str, floor: float) -> bool | None:
    """F2 표 하나. 통과 여부를 돌려주되, **잴 수 없으면 None**이다(False가 아니다)."""
    out = fv[fv["year"].isin(OUT_SAMPLE)]
    vals = out["diff"].to_numpy(float)
    vals = vals[np.isfinite(vals)]
    print(f"\n[F2] {bucket}")
    print(f"{'시점':<12}{'바구니':>7}{'상위n':>7}{'하위n':>7}"
          f"{'상위수익':>10}{'하위수익':>10}{'차':>9}")
    print("─" * 62)
    for r in fv.itertuples():
        mark = "" if r.year in OUT_SAMPLE else "  (선택)"
        hi = f"{r.ret_hi:>9.1%}" if np.isfinite(r.ret_hi) else "        —"
        lo = f"{r.ret_lo:>9.1%}" if np.isfinite(r.ret_lo) else "        —"
        df_ = f"{r.diff:>8.1%}" if np.isfinite(r.diff) else "       —"
        print(f"{str(r.date.date()):<12}{r.n_bucket:>7}{r.n_hi:>7}{r.n_lo:>7}"
              f"{hi}{lo}{df_}{mark}")
    if not len(vals):
        print(f"\n  검증기간에 상위·하위 바구니가 둘 다 {FS_MIN_BUCKET}행 이상인 시점이 없다"
              " — **잴 수 없다**")
        return None
    diff, tval = float(vals.mean()), _t_stat(vals)
    print(f"\n  검증기간 평균 차 {diff:+.1%} · t {tval:.2f} · {len(vals)}시점 중"
          f" {int((vals > 0).sum())}개 양(+)"
          f"  (바구니 안 IC 평균 {np.nanmean(out['ic_in_bucket']):.3f})")
    print(f"  통과 조건: 차 ≥ {floor:.1%} 이고 t > 2  "
          f"(바구니 {FS_HIGH[0]}~{FS_HIGH[1]}점 vs {FS_LOW[0]}~{FS_LOW[1]}점, 개정 4가 못 박은 그대로)")
    if not np.isfinite(tval):
        # 잴 수 있는 시점이 하나뿐이면 t가 없다. 통과 조건의 절반을 못 잰 것이므로
        # '실패'가 아니라 '잴 수 없다'이다.
        print("  t를 낼 수 없다(잰 시점이 2개 미만) — **잴 수 없다**")
        return None
    return bool(diff >= floor and tval > 2)


def report_fscore(panel: pd.DataFrame, keep: dict) -> None:
    """F1·F2·F3 — 사전등록 개정 4. **통과 조건을 화면에 함께 찍는다.**

    조건을 옆에 안 찍으면 읽는 사람이 숫자를 보고 선을 새로 긋는다. 개정 4가
    효과 크기 하한을 넣은 이유가 그것이라, 하한도 코드에 상수로 둔다.
    """
    F1_SPREAD_FLOOR, F2_DIFF_FLOOR, F3_IC_FLOOR = 0.030, 0.030, 0.010

    if "fscore" not in panel.columns or panel["fscore"].notna().sum() == 0:
        print("\n[F-Score] 패널에 fscore 열이 없다 — backtest_panel.py를 다시 돌려라.")
        return

    cov = panel["fscore"].notna().mean()
    mx = panel["fscore_max"].dropna().value_counts().sort_index(ascending=False)
    print(f"\n\n{'=' * 78}\n[개정 4] F-Score — 사전등록한 가설 셋\n{'=' * 78}")
    print(f"커버리지 {cov:.1%} · 분모 분포 "
          + " · ".join(f"{int(k)}점척도 {v}" for k, v in mx.items()))

    # ── F1 단독 ──
    f_rows = []
    for name, fn in FSCORE_CANDIDATES.items():
        pdf = evaluate(panel, name, fn)
        f_rows.append((name, summarise(pdf, IN_SAMPLE), summarise(pdf, OUT_SAMPLE)))
    _table("[F1] F-Score 단독으로 예측력이 있나", f_rows)
    o = f_rows[0][2]
    ok1 = (o["ic"] > 0 and o["t"] > 2 and o["spread"] >= F1_SPREAD_FLOOR
           and o["pos"] >= 3)
    print(f"  통과 조건: IC>0 · t>2 · Q5−Q1 ≥ {F1_SPREAD_FLOOR:.1%} · 5시점 중 3 이상 양(+)")
    print(f"  → F1 {'통과' if ok1 else '실패'}"
          f"  (IC {o['ic']:.3f} · t {o['t']:.2f} · 스프레드 {o['spread']:.1%}"
          f" · 양 {o['pos']}/{o['k']})")

    # ── F2 '크게 저평가' 안에서 갈리나 (핵심) ──
    # 개정 4의 바구니는 옛 5등급 라벨이다. **그 라벨이 패널에 있는지 먼저 확인한다** —
    # 없으면 '실패'가 아니라 '사전등록한 대로는 잴 수 없다'이다.
    labels = set(panel["verdict"].dropna().unique())
    ok2: bool | None = None            # None = 잴 수 없었다. **False와 다르다**
    fv = None
    if LEGACY_BIG_UNDER not in labels:
        print(f"\n[F2] ※ 패널의 `verdict` 열에 '{LEGACY_BIG_UNDER}'가 없다"
              f"(있는 라벨: {sorted(labels)}).\n     개정 4가 못 박은 바구니가 이 패널에"
              " 없으므로 **F2는 사전등록한 대로 잴 수 없다** — '실패'가 아니다.")
    else:
        fv = fscore_within_verdict(panel, panel["verdict"] == LEGACY_BIG_UNDER)
        res = _print_f2(fv, f"'{LEGACY_BIG_UNDER}' 바구니 안에서 F-Score가 가르나 — **핵심 가설**"
                            " · 개정 4가 못 박은 바구니(패널의 옛 라벨)", F2_DIFF_FLOOR)
        print("  → F2 **측정 불가**" if res is None else f"  → F2 {'통과' if res else '실패'}")
        ok2 = res
    _print_f2(fscore_within_verdict(panel, BL.verdict_now(panel) == TOP_NOW),
              f"(참고) '{TOP_NOW}' 바구니 — 지금 화면의 최상위 등급(다시 판정한 것)."
              " **사전등록한 바구니가 아니다**", F2_DIFF_FLOOR)

    # ── F3 판정에 얹으면 ──
    b1 = summarise(keep[B1], OUT_SAMPLE)
    blend_rows = []
    for t, sub in panel.groupby("date"):
        g = _rank_blend(_plain(W))(sub)
        s = score_date(g, sub["fwd_12m"])
        s.update({"date": t, "year": t.year, "cand": "F3 B1+F점수",
                  "cover": s["n"] / len(sub) if len(sub) else np.nan})
        blend_rows.append(s)
    bl = pd.DataFrame(blend_rows)
    _table("[F3] 옛 4축에 F-Score를 순위로 반반 얹으면 (기준선 = B1 · 개정 4가 건 그대로)",
           [("B1 옛 4축(기준선)", summarise(keep[B1], IN_SAMPLE), b1),
            ("F3 B1+F점수", summarise(bl, IN_SAMPLE), summarise(bl, OUT_SAMPLE))])
    d3 = summarise(bl, OUT_SAMPLE)["ic"] - b1["ic"]
    t3 = _t_stat((bl[bl["year"].isin(OUT_SAMPLE)]["ic"].to_numpy(float)
                  - keep[B1][keep[B1]["year"].isin(OUT_SAMPLE)]
                  ["ic"].to_numpy(float)))
    ok3 = np.isfinite(d3) and d3 >= F3_IC_FLOOR and np.isfinite(t3) and t3 > 2
    print(f"  Δ IC {d3:+.4f} · t {t3:.2f}  |  통과 조건: Δ ≥ +{F3_IC_FLOOR:.3f} 이고 t > 2")
    print(f"  → F3 {'통과' if ok3 else '실패'}")
    print("  ※ F3의 결합식(순위 반반)은 **사전등록에 없다.** 개정 4가 'F3만 통과하면"
          " 채택하지 않는다'고 적은 이유다.")

    # ── 개정 4가 미리 정한 판단표 ──
    print(f"\n{'─' * 78}\n[판단] 개정 4가 숫자를 보기 전에 정한 것")
    if ok2 is None:
        # 판단표는 F2의 통과/실패로 갈린다. 못 쟀으면 어느 줄도 고를 수 없다 —
        # 'F2 실패' 줄을 찍으면 재지 않은 것을 잰 것처럼 말하게 된다.
        print("  F2를 **잴 수 없었다** → 개정 4의 판단표를 **적용할 수 없다.** 화면에 넣지 않는"
              " 것은 그대로다(ADR-0034 결정 3 — 무기한 보류).")
    elif ok2:
        print("  F2 통과 → **품질 층으로 넣는다.** 판정 문구를 F-Score와 함께 읽게 한다.")
    elif ok1:
        print("  F2 실패·F1 통과 → **넣지 않는다.** 예측은 하지만 우리 판정과 겹친다는 뜻이다.")
    else:
        print("  F1·F2 둘 다 실패 → **넣지 않는다.** 문헌에 있어도 넣지 않는다.")
    if ok3 and ok2 is False:
        print("  F3만 통과 → **채택 근거로 쓰지 않는다**(파생 통계, ADR-0031의 교훈).")
    if fv is not None:
        fv.to_csv(OUT / "fscore_by_date.csv", index=False)
        print(f"  시점별 원자료 → {OUT / 'fscore_by_date.csv'}")


# ── 화면의 판정과 기준선 (사전등록 2026-11-30) ───────────────────────
US_EARLY = (2012, 2013, 2014, 2015, 2016)        # ADR-0031의 '새 검증기간'


def _windows(market: str) -> list[tuple[str, tuple | None]]:
    """증분을 내는 창 — 사전등록 §표본 규칙 4. 첫 줄이 주 창이다."""
    w: list[tuple[str, tuple | None]] = [("검증 2021~2025 (주 창)", OUT_SAMPLE)]
    if market == "US":
        w.append(("2012~2016 (ADR-0031)", US_EARLY))
    return [*w, ("전 시점 (참고)", None)]


def report_increment(panel: pd.DataFrame, market: str, ret: str = "fwd_12m") -> None:
    """판정은 단순 배수 하나를 넘어 보태나 — **주 검정은 BL1 · 검증기간 한 줄이다.**"""
    print(f"\n\n{'=' * 78}\n[기준선] 판정은 단순 배수 하나를 넘어 보태나"
          f" — 사전등록 2026-11-30 · 12개월\n{'=' * 78}")
    print("같은 표본(판정 점수 · 기준선 · 규모 · 수익률이 모두 있는 행)에서 시점별로 재고,"
          " **시점에 대해** 평균·t.\n'판정|기준선' = 기준선을 통제한 판정의 부분 IC"
          "(괄호: t · 양(+)인 시점 수). 시점이 3개 이하면 t는 —.")
    verdicts = {}
    for label, col in BL.BASELINES.items():
        if panel[col].notna().sum() == 0:
            print(f"\n[{label}] ※ 이 기준선은 만들 수 없었다 — 건너뛴다(위 알림 참조).")
            continue
        per = BL.increment_by_date(panel, col, ret)
        print(f"\n[{label}]\n{BL.HEAD}\n{BL.RULE}")
        for wlabel, years in _windows(market):
            s = BL.summarise(per, years)
            print(BL.row_text(wlabel, s))
            verdicts.setdefault(label, s)             # 첫 창 = 주 창
        if "listed_at_t" in panel.columns:
            kept = panel[panel["listed_at_t"].astype(bool)]
            s = BL.summarise(BL.increment_by_date(kept, col, ret), OUT_SAMPLE)
            print(BL.row_text("상장 유지만·검증 (참고)", s))
        if panel.attrs.get("fair_mid_differs"):
            s = BL.summarise(BL.increment_by_date(panel, col, ret, gap=BL.GAP_FAIR), OUT_SAMPLE)
            print(BL.row_text("fair_mid로·검증 (문면)", s))
    if all(panel[c].notna().sum() for c in (BL.PBR, BL.EP)):
        j = BL.summarise(BL.joint_by_date(panel, ret), OUT_SAMPLE)
        print(f"\n(부4) 두 기준선과 규모를 **함께** 통제한 판정 · 검증기간: "
              f"{BL.cell(j['g|b1,b2,S'], pos=True)}")

    print(f"\n{'─' * 78}\n[판단] 사전등록이 숫자를 보기 전에 정한 것"
          " — 주 검정은 BL1 · 검증기간 **한 줄**")
    print(f"  통과 조건(셋 전부): 부분 IC ≥ +{BL.PASS_FLOOR:.3f} · t > {BL.PASS_T:.0f} · "
          f"{BL.PASS_POS[1]}시점 중 {BL.PASS_POS[0]} 이상 양(+)")
    for label, s in verdicts.items():
        tag = "주 검정" if label.startswith("BL1") else "부 결과"
        print(f"  ── {label} ({tag})")
        for line in BL.sentence(s, label.split(" ", 1)[1],
                                "주 검정" if tag == "주 검정" else "같은 조건"):
            print(f"     {line}")
    print("  ※ '확인되지 않았다'는 '없다'가 아니다 — 독립 관측이 5개라 검정력이 낮다.")
    print("  ※ 상장 유지만으로 잰 줄은 생존편향이 되돌아온 표본이다. 업종 라벨 표지의 영향을"
          "\n     가늠하려고 낼 뿐, 주 결과가 아니다.")


def report_verdict_table(panel: pd.DataFrame) -> None:
    """화면의 판정별 이후 12개월 수익률 — **지금 문턱으로 다시 판정해서** 낸다.

    패널의 `verdict` 열로 묶지 않는다. 그 열은 옛 5등급이라, 지금 등급 이름으로 거르면
    검증기간의 70%가 말없이 빠지고 남는 세 줄은 지금 문턱으로는 전부 '적정 수준'이다.
    """
    stale = sorted(set(panel["verdict"].dropna().unique()) - set(V.VERDICTS))
    d = panel.assign(_v=BL.verdict_now(panel))
    d = d[d["date"].dt.year.isin(OUT_SAMPLE)].dropna(subset=["_v", "fwd_12m"])
    if not len(d):
        return
    print("\n[판정] 화면의 판정별 이후 12개월 수익률 — 검증기간 · **지금 문턱으로 다시 판정**")
    if stale:
        print(f"  ※ 패널의 `verdict` 열에는 옛 라벨이 들어 있다({', '.join(stale)}). 그 열을"
              " 쓰지 않고\n     ①③⑤로 조립한 괴리율을 지금의 `_verdict()`에 넣어 다시 판정했다.")
    g = d.groupby("_v")["fwd_12m"].agg(["count", "mean", "median"])
    print(f"{'판정':<12}{'종목수':>7}{'비중':>8}{'평균':>9}{'중앙':>9}")
    print("─" * 46)
    for v in V.VERDICTS:                       # 좋음 → 나쁨 순은 VERDICTS 순서다
        if v not in g.index:
            print(f"{v:<12}{0:>7}{'—':>8}{'—':>9}{'—':>9}")
            continue
        r = g.loc[v]
        print(f"{v:<12}{int(r['count']):>7}{r['count'] / len(d):>8.1%}"
              f"{r['mean']:>9.1%}{r['median']:>9.1%}")
    top, bottom = V.VERDICTS[0], V.VERDICTS[-1]
    by = d.groupby(["date", "_v"])["fwd_12m"].mean().unstack()
    if top in by.columns and bottom in by.columns:
        gap = (by[top] - by[bottom]).dropna()
        print(f"양 끝 간격('{top}' − '{bottom}' 평균) 시점 평균 {gap.mean():+.1%} · "
              f"{len(gap)}시점 중 {int((gap > 0).sum())}개 양(+)")
    if (g["median"] < 0).all():
        print("중앙값이 전부 음수인 것은 수익률 분포가 오른쪽으로 길기 때문이다"
              "(소수의 큰 상승이 평균을 끌어올린다).")


def _report_b1_candidates(panel: pd.DataFrame, full: bool) -> dict:
    """B1 사전등록의 후보 — ADR-0028이 잰 것을 지금 패널로 다시. 시점별 결과를 돌려준다."""
    all_rows, keep = [], {}
    for name, fn in CANDIDATES.items():
        pd_ = evaluate(panel, name, fn)
        keep[name] = pd_
        all_rows.append((name, summarise(pd_, IN_SAMPLE), summarise(pd_, OUT_SAMPLE)))

    print(f"\n\n{'=' * 78}\n[B1 사전등록] 후보 17개 — ADR-0028이 잰 것을 지금 패널로 다시"
          f"\n{'=' * 78}")
    _table("[5-A] 축 하나하나가 예측력이 있나 — 인계문 질문 1",
           [r for r in all_rows if r[0].startswith("A")])
    _table("[5-B] 축을 어떻게 묶을 것인가 — 인계문 질문 2 (**전부 ②가 든 옛 조합이다**)",
           [r for r in all_rows if r[0].startswith("B")])

    # ── 5-C 변형 (다른 패널이 있어야 잰다) ──
    c_rows = []
    for var, label in (("norm5", "C1 ⑤창 5년"), ("nogate", "C2 ③게이트 끔"),
                       ("band5", "C3 ②밴드 5년"),
                       ("roeopen", "C4 ①ROE칸 다시 엶")):
        p = load(var)
        if p is None:
            c_rows.append((label, None))
            continue
        pdv = evaluate(p, label, _plain(W))
        c_rows.append((label, (summarise(pdv, IN_SAMPLE), summarise(pdv, OUT_SAMPLE))))
    base_ins, base_oos = summarise(keep[B1], IN_SAMPLE), summarise(keep[B1], OUT_SAMPLE)
    ready = [(lab, v[0], v[1]) for lab, v in c_rows if v]
    if ready:
        _table("[5-C] 이미 내린 결정을 되짚는다 — 질문 3·4 (기준선 = B1 옛 4축)",
               [("B1 옛 4축(기준선)", base_ins, base_oos), *ready])
    missing = [lab for lab, v in c_rows if not v]
    if missing:
        print(f"\n  ※ 아직 안 돌린 변형: {', '.join(missing)} "
              f"— `backtest_panel.py --variant`로 만든다.")

    if full:
        _table("[참고] 분할 안 한 전체기간 — **성능이 아니라 적합도다**",
               [(n, summarise(keep[n], IN_SAMPLE + OUT_SAMPLE),
                 summarise(keep[n], IN_SAMPLE + OUT_SAMPLE)) for n in CANDIDATES])
    return keep


def main() -> int:
    global DATA, OUT
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", default="KR", choices=list(BL.DIRS))
    ap.add_argument("--data-root", type=Path, default=ROOT / "data",
                    help="패널·raw를 읽을 data 폴더(다른 작업 트리의 것을 줄 수 있다)")
    ap.add_argument("--full", action="store_true", help="분할 안 한 전체기간도 낸다")
    ap.add_argument("--exclude-drift", type=float, metavar="배수",
                    help="주식수가 이 배수 넘게 늘어난 종목을 빼고 다시 잰다(예: 1.5)")
    args = ap.parse_args()
    DATA = BL.base_dir(args.market, args.data_root)
    OUT = BL.base_dir(args.market, ROOT / "data")
    OUT.mkdir(parents=True, exist_ok=True)

    panel = load("base")
    if panel is None:
        print(f"{DATA / 'panel.parquet'}이 없다 — scripts/backtest_panel.py를 먼저 돌려라.")
        return 1
    if args.exclude_drift:
        panel = drop_high_drift(panel, args.exclude_drift)

    dates = sorted(panel["date"].unique())
    print(f"[{args.market}] 패널 {len(panel):,}행 · 시점 {len(dates)}개 "
          f"({pd.Timestamp(dates[0]).date()} ~ {pd.Timestamp(dates[-1]).date()})")
    print(f"시점당 종목 중앙 {int(panel.groupby('date').size().median())}곳 · "
          f"폐지 편입 {int(panel['delisted_in_window'].sum())}건")
    print(f"\n※ 독립 관측은 종목 수가 아니라 **시점 {len(dates)}개**다(사전등록 §2).")

    raw = DATA / "raw"
    panel, notes = BL.attach(panel, raw if raw.exists() else None)
    for n in notes:
        print(f"  · {n}")

    head = {n: evaluate(panel, n, fn) for n, fn in HEADLINE.items()}
    _table("[화면의 판정과 기준선] **첫 줄이 화면이 지금 내는 판정이다**"
           " (각자 설 수 있는 표본 — 같은 표본 비교는 아래 [기준선])",
           [(n, summarise(p, IN_SAMPLE), summarise(p, OUT_SAMPLE)) for n, p in head.items()
            if p["ic"].notna().any()])
    report_increment(panel, args.market)
    report_verdict_table(panel)

    keep = _report_b1_candidates(panel, args.full)
    _table("[사후] 사전등록 밖 — **결론이 아니라 다음 표본에서 확인할 가설이다**",
           [(n, summarise(evaluate(panel, n, f), IN_SAMPLE),
             summarise(evaluate(panel, n, f), OUT_SAMPLE)) for n, f in POSTHOC.items()])

    report_fscore(panel, keep)

    per_date = pd.concat([*head.values(), *keep.values()], ignore_index=True)
    per_date.to_csv(OUT / "ic_by_date.csv", index=False)
    print(f"\n시점별 원자료 → {OUT / 'ic_by_date.csv'}")
    print(f"\n{CANDIDATE_COUNT_NOTE}")
    print("**선택기간에서만 좋은 것은 진 것으로 본다**(사전등록 §3). "
          "결론은 검증기간 열에서만 읽어라.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
