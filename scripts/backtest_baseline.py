"""기준선과 증분 — 판정이 **단순 배수 하나를 넘어** 보태는가를 재는 공용 도구.

이 파일은 혼자 돌지 않는다. `check_backtest_combos.py`(12개월)와
`check_backtest_horizon.py`(1·2·3·5년)가 불러 쓴다.

사전등록: `docs/review/2026-11-30-기준선-사전등록.md` — **이 파일보다 먼저 커밋됐다**
(`3a3533a`). 기준선의 정의 · 자 · 표본 규칙 · 성공선은 거기 적힌 그대로이고, 결과를 보고
고치지 않는다. 고치려면 사전등록을 먼저 고치고 왜 고치는지를 ADR에 남긴다.

왜 필요한가
-----------
ADR-0028은 *"판정에는 예측력이 있다"*고 적으면서 **견줄 기준선을 규모 하나만** 뒀다.
그래서 *"그 예측력이 이 도구의 것인가, 누구나 아는 저PBR 효과인가"*를 묻지 못했다.
판정의 재료가 PBR이므로(③의 괴리율은 1/PBR과 순위상관 0.95 안팎 · ①의 회귀에도 PBR
다리가 있다) 닮은 것은 당연하다. 묻는 것은 **닮은 것 말고 더 있느냐**다.

자 — 부분 IC
-----------
한 시점의 횡단면에서 판정 점수 · 기준선 · 수익률을 각각 순위로 바꾸고, 판정과 수익률을
기준선에 회귀한 **잔차끼리의 상관**을 낸다(부분 스피어만). 그것을 **시점에 대해** 평균하고
t검정한다 — 종목 수로 t검정하면 표본을 1,000배 부풀린 거짓이 된다(B1 §3).
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from src.analysis import valuation as V                                 # noqa: E402

DIRS = {"KR": "backtest", "US": "backtest_us"}
MIN_N = 30            # 시점당 이보다 적으면 그 시점은 못 잰 것이다 (score_date와 같은 하한)
MIN_T_DATES = 4       # 시점이 이보다 적으면 t를 내지 않는다 (B1 개정 2)

GAP, PBR, EP, SIZE = "판정 점수", "1/PBR", "E/P", "규모"
GAP_FAIR = "fair_mid 괴리율"       # 패널이 적어 둔 `fair_mid`로 낸 것 — 사전등록의 **문면**
BASELINES = {"BL1 1/PBR": PBR, "BL2 E/P": EP}      # 사전등록한 기준선 둘. **더하지 않는다**
SAME = 1e-9                        # 두 괴리율이 '같다'고 보는 한계

# 주 검정의 성공선 (사전등록 §주 검정) — 셋 전부. **고치지 않는다**
PASS_FLOOR = 0.010    # 부분 IC 시점 평균의 하한 (B1 개정 4의 F3과 같은 값)
PASS_T = 2.0
PASS_POS = (4, 5)     # 5시점 중 4 이상 양(+) (ADR-0034 재개 조건 2)


def base_dir(market: str, data_root: Path) -> Path:
    return Path(data_root) / DIRS[market]


def verdict_weights() -> dict:
    """판정이 쓰는 축과 가중 — ①③⑤ (ADR-0035). 손으로 적지 않는다."""
    return {m: V.METHOD_WEIGHTS[m] for m in V.FUNDAMENTAL_METHODS}


def gap_now(panel: pd.DataFrame) -> pd.Series:
    """화면이 **지금** 내는 괴리율(로그) — 패널의 축 열에서 ①③⑤로 다시 조립한다.

    `fair_mid = Σ wᵢ·fairᵢ`이므로 `log(fair_mid/price) = log(Σ wᵢ·exp(gᵢ))`이고, 있는 축만으로
    재정규화한다(판정의 `_weighted`와 같은 규칙 · `check_backtest_combos._plain`과 같은 식).

    ⚠ **패널의 `fair_mid` 열을 그대로 믿지 않는다.** 사전등록은 판정 점수를
    `log(fair_mid / price)`라고 적었고 한국 패널에서는 그것이 ①③⑤와 같다(최대 차
    1.8e−15). 그런데 **미국 패널은 ADR-0035 이전(2026-08-06)에 지어져 `fair_mid`가 ②를
    포함한 4축이다** — 전 행에서 4축과 같고 ①③⑤와 같은 행은 22%뿐이었다. 문면
    (`fair_mid`)과 뜻(화면의 판정)이 갈린 자리라 **뜻을 따르고**, 문면대로 낸 값은
    `fair_mid_gap()`으로 따로 남겨 나란히 찍는다.
    """
    num = np.zeros(len(panel))
    den = np.zeros(len(panel))
    for m, w in verdict_weights().items():
        if m not in panel.columns:
            continue
        g = pd.to_numeric(panel[m], errors="coerce").to_numpy(float)
        ok = np.isfinite(g)
        num += np.where(ok, w * np.exp(np.where(ok, g, 0.0)), 0.0)
        den += np.where(ok, w, 0.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        return pd.Series(np.where(den > 0, np.log(num / den), np.nan), index=panel.index)


def fair_mid_gap(panel: pd.DataFrame) -> pd.Series:
    """패널이 적어 둔 `fair_mid`로 낸 로그 괴리율 — 패널을 **지은 날의** 판정이다."""
    ok = (panel["fair_mid"] > 0) & (panel["price"] > 0)
    return np.log(panel["fair_mid"].where(ok) / panel["price"].where(ok))


def verdict_now(panel: pd.DataFrame) -> pd.Series:
    """지금 문턱(`VERDICT_LOG_THRESHOLD`)으로 **다시 내린** 3등급 판정.

    패널의 `verdict` 열은 패널을 지은 날의 라벨이라 옛 5등급이다(ADR-0042 이전).
    그 열을 지금 등급 이름으로 거르면 표본의 70%가 말없이 빠지고, 남는 세 줄은 지금
    문턱으로는 전부 '적정 수준'이다. 그래서 라벨을 읽지 않고 **괴리율로 다시 판정한다** —
    화면이 쓰는 `_verdict()`를 그대로 부른다. 괴리율은 `gap_now()`의 것이다.
    """
    gap = np.expm1(gap_now(panel))
    return gap.map(lambda x: V._verdict(float(x)) if np.isfinite(x) else None)


# ── 완전관측 ────────────────────────────────────────────────────────
def complete_dates(dates, data_end: pd.Timestamp, days: int) -> set:
    """지평 끝이 데이터 끝 **안**에 들어오는 시점만.

    `check_backtest_horizon.build()`는 지평이 데이터 끝을 넘으면 상장 유지 종목은 버리고
    **폐지 종목은 남긴다**(정리매매로 실현된 수익률이라 미래가 아니다 — 그 자체는 옳다).
    그 결과 최근 시점은 **폐지 종목만 남은 단면**이 된다. 한국 5년 지평에서 2022~2025
    시점은 759~879행 중 72~103행만 채점됐고 전부 주가가 끊긴 종목이었다. 그런 시점은
    *"판정이 수익률을 가르는가"*를 재는 표본이 아니므로 **시점째로 버린다.**
    """
    return {t for t in dates if pd.Timestamp(t) + pd.Timedelta(days=days) <= data_end}


# ── 기준선을 패널에 붙인다 ───────────────────────────────────────────
def _known_latest(panel: pd.DataFrame, raw: Path) -> pd.DataFrame:
    """각 행의 (t 시점에 공시돼 있던 최신 자본총계, 최신 순이익).

    *"공시돼 있던"*은 패널을 지은 규칙을 그대로 부른다(`backtest_panel.effective_filed`).
    최신값은 `CompanyData.latest()`와 같게 **결측이 아닌 마지막 값**이다 — 패널의 `pbr` 열이
    그렇게 만들어졌다. 그래서 최신 회계연도의 값이 비어 있으면 **더 옛 해의 값**이 온다.
    그런 행을 `*_stale`로 표시해 몇 행인지 알릴 수 있게 한다(한국 수십 행 · 미국 수백 행).
    """
    from backtest_panel import effective_filed

    eq = np.full(len(panel), np.nan)
    ni = np.full(len(panel), np.nan)
    stale = {"total_equity": np.zeros(len(panel), bool), "net_income": np.zeros(len(panel), bool)}
    pos = {c: i for i, c in enumerate(panel.columns)}
    by_code: dict[str, list[int]] = {}
    for i, code in enumerate(panel["code"].to_numpy()):
        by_code.setdefault(code, []).append(i)
    dates = panel.iloc[:, pos["date"]].to_numpy()
    for code, rows in by_code.items():
        p = Path(raw) / f"fin_{code}.parquet"
        if not p.exists():
            continue
        fin = pd.read_parquet(p)
        eff = effective_filed(fin)
        fin = fin.loc[eff.index]
        for i in rows:
            known = fin[(eff <= dates[i]).to_numpy()]
            for col, out in (("total_equity", eq), ("net_income", ni)):
                if col in known.columns:
                    s = pd.to_numeric(known[col], errors="coerce").dropna()
                    if len(s):
                        out[i] = float(s.iloc[-1])
                        stale[col][i] = s.index[-1] != known.index[-1]
    return pd.DataFrame({"equity": eq, "net_income": ni,
                         "equity_stale": stale["total_equity"],
                         "net_income_stale": stale["net_income"]}, index=panel.index)


def attach(panel: pd.DataFrame, raw: Path | None) -> tuple[pd.DataFrame, list[str]]:
    """판정 점수 · 기준선 둘 · 규모를 열로 붙인다. (패널, 읽는 사람에게 알릴 것들)

    `raw/`가 없으면 한국의 1/PBR(패널 `pbr` 열)까지만 선다. E/P는 **건너뛰었다고 알린다** —
    조용히 빠지면 "E/P는 기준선이 아니었다"로 읽힌다.
    """
    out, notes = panel.copy(), []
    out[GAP] = gap_now(out)
    out[GAP_FAIR] = fair_mid_gap(out)
    both = out[GAP].notna() & out[GAP_FAIR].notna()
    off = int(((out[GAP] - out[GAP_FAIR]).abs() > SAME)[both].sum())
    if off:
        notes.append(f"⚠ 이 패널의 `fair_mid`는 화면의 판정(①③⑤)이 **아니다** — {off:,}행"
                     f"({off / max(int(both.sum()), 1):.0%})에서 다르다. 패널이 ②를 판정에서"
                     " 빼기(ADR-0035) 전에 지어진 것이다.\n    판정 점수는 축 열에서 ①③⑤로 다시"
                     " 조립했고, `fair_mid`로 낸 값(사전등록의 문면)을 표에 한 줄 따로 찍는다.")
    else:
        notes.append("판정 점수 — 축 열에서 ①③⑤로 조립. 패널의 `log(fair_mid/price)`와 "
                     f"최대 차 {float((out[GAP] - out[GAP_FAIR]).abs().max()):.1e}")
    out.attrs["fair_mid_differs"] = bool(off)
    out[SIZE] = -np.log(out["mcap"].where(out["mcap"] > 0))
    out[PBR] = out[EP] = np.nan
    known = _known_latest(out, raw) if raw is not None and Path(raw).exists() else None

    if "pbr" in out.columns:
        out[PBR] = 1.0 / out["pbr"].where(out["pbr"] > 0)
        if known is not None:
            mine = known["equity"].where(known["equity"] > 0) / out["mcap"]
            both = out[PBR].notna() & mine.notna()
            rho = float(out.loc[both, PBR].rank().corr(mine[both].rank()))
            notes.append(f"1/PBR — 패널 `pbr` 열의 역수. raw로 다시 만든 값과 순위상관 "
                         f"{rho:.4f} ({int(both.sum()):,}행)")
    elif known is not None:
        out[PBR] = known["equity"].where(known["equity"] > 0) / out["mcap"]
        notes.append("1/PBR — 패널에 `pbr` 열이 없어 raw의 자본총계 ÷ 패널 시총으로 만들었다"
                     f"(최신 회계연도 값이 비어 더 옛 해의 자본을 쓴 행 "
                     f"{int(known['equity_stale'].sum()):,})")
    else:
        notes.append("※ 1/PBR을 만들 수 없다 — 패널에 `pbr` 열도 raw/도 없다")

    if known is not None:
        out[EP] = known["net_income"] / out["mcap"].where(out["mcap"] > 0)
        notes.append(f"E/P — raw의 순이익 ÷ 패널 시총. 적자 {int((out[EP] < 0).sum()):,}행을 "
                     f"그대로 뒀다(순위 최하위). 최신 회계연도 값이 비어 더 옛 해의 순이익을 쓴 행 "
                     f"{int(known['net_income_stale'].sum()):,}")
    else:
        notes.append("※ E/P는 건너뛴다 — raw/가 없다(`--data-root`로 raw가 있는 data 폴더를 줘라)")
    return out, notes


# ── 자 ──────────────────────────────────────────────────────────────
def t_stat(x) -> float:
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    if len(x) < 2 or x.std(ddof=1) == 0:
        return np.nan
    return float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x))))


def _resid(y: np.ndarray, controls: list[np.ndarray]) -> np.ndarray:
    a = np.column_stack([np.ones(len(y)), *controls])
    beta, *_ = np.linalg.lstsq(a, y, rcond=None)
    return y - a @ beta


def _corr(a: np.ndarray, b: np.ndarray) -> float:
    if a.std() == 0 or b.std() == 0:
        return np.nan
    return float(np.corrcoef(a, b)[0, 1])


def partial_ic(signal: np.ndarray, ret: np.ndarray, controls: list[np.ndarray]) -> float:
    """통제변수를 걷어 낸 순위상관. 인자는 전부 **이미 순위**여야 한다."""
    return _corr(_resid(signal, controls), _resid(ret, controls))


_METRICS = ("ic_g", "ic_b", "diff", "rho", "g|b", "g|b,S", "b|g", "b|g,S")


def increment_by_date(panel: pd.DataFrame, base: str, ret: str,
                      gap: str = GAP) -> pd.DataFrame:
    """시점별 — 같은 표본에서 판정과 기준선을 나란히, 그리고 서로를 통제해서.

    같은 표본: 판정 점수 · 기준선 · 규모 · 수익률이 **모두** 있는 행.
    `gap`은 판정 점수로 쓸 열이다 — 기본은 ①③⑤로 조립한 것, `GAP_FAIR`를 주면 패널의
    `fair_mid`로 낸 것(사전등록의 문면)이다.
    """
    rows = []
    for t, sub in panel.groupby("date"):
        s = sub[[gap, base, SIZE, ret]].replace([np.inf, -np.inf], np.nan).dropna()
        row = {"date": t, "year": pd.Timestamp(t).year, "n": len(s)}
        if len(s) < MIN_N:
            rows.append({**row, **{m: np.nan for m in _METRICS}})
            continue
        g, b, sz, r = (s[c].rank().to_numpy(float) for c in (gap, base, SIZE, ret))
        row.update({
            "ic_g": _corr(g, r), "ic_b": _corr(b, r), "rho": _corr(g, b),
            "g|b": partial_ic(g, r, [b]), "g|b,S": partial_ic(g, r, [b, sz]),
            "b|g": partial_ic(b, r, [g]), "b|g,S": partial_ic(b, r, [g, sz])})
        row["diff"] = row["ic_g"] - row["ic_b"]
        rows.append(row)
    return pd.DataFrame(rows)


def joint_by_date(panel: pd.DataFrame, ret: str) -> pd.DataFrame:
    """부4 — 두 기준선과 규모를 **함께** 통제한 판정의 부분 IC."""
    rows = []
    for t, sub in panel.groupby("date"):
        s = sub[[GAP, PBR, EP, SIZE, ret]].replace([np.inf, -np.inf], np.nan).dropna()
        v = np.nan
        if len(s) >= MIN_N:
            g, b1, b2, sz, r = (s[c].rank().to_numpy(float)
                                for c in (GAP, PBR, EP, SIZE, ret))
            v = partial_ic(g, r, [b1, b2, sz])
        rows.append({"date": t, "year": pd.Timestamp(t).year, "n": len(s), "g|b1,b2,S": v})
    return pd.DataFrame(rows)


def summarise(per_date: pd.DataFrame, years=None, dates=None) -> dict:
    """시점에 대한 평균 · t · 양(+)인 시점 수. t는 시점이 4개 이상일 때만 낸다."""
    d = per_date
    if years is not None:
        d = d[d["year"].isin(years)]
    if dates is not None:
        d = d[d["date"].isin(dates)]
    out = {"n": int(d["n"].sum()), "k": 0}
    for m in (c for c in d.columns if c not in ("date", "year", "n")):
        x = d[m].to_numpy(float)
        x = x[np.isfinite(x)]
        out[m] = (float(x.mean()) if len(x) else np.nan,
                  t_stat(x) if len(x) >= MIN_T_DATES else np.nan,
                  int((x > 0).sum()), len(x))
        out["k"] = max(out["k"], len(x))
    return out


# ── 판정 — 사전등록이 미리 정한 문장을 고른다 ─────────────────────────
def primary_passes(s: dict) -> bool:
    """주 검정: 부분 IC ≥ +0.010 · t > 2 · 5시점 중 4 이상 양(+). **셋 전부.**"""
    mean, t, pos, k = s["g|b"]
    need = PASS_POS[0] if k == PASS_POS[1] else int(np.ceil(k * PASS_POS[0] / PASS_POS[1]))
    return bool(np.isfinite(mean) and mean >= PASS_FLOOR
                and np.isfinite(t) and t > PASS_T and pos >= need)


def _stands(v: tuple) -> bool:
    """단독 상관이 '섰다' — 양(+)이고 t > 2."""
    mean, t, _pos, _k = v
    return bool(np.isfinite(t) and t > PASS_T and mean > 0)


def sentence(s: dict, base: str, test: str = "주 검정") -> list[str]:
    """사전등록 §"결과에 따른 문장"의 표를 그대로 옮긴 것. 여기서 새 문장을 짓지 않는다.

    `test`는 이 줄이 주 검정인지 부 결과인지다 — 성공선은 같고 **이름만** 다르다.
    부 결과가 통과했다고 주 검정의 문장을 바꾸지 않는다(사전등록).
    """
    ic, t, _pos, k = s["ic_g"]
    who = f"기준선({base})"
    if k < MIN_T_DATES:
        # 성공선의 t를 낼 수 없는 창이다. '실패'나 '구별되지 않는다'가 아니라 못 잰 것이다.
        return [f"잴 수 있는 시점이 {k}개뿐이라 t를 낼 수 없다 — 이 창에서는 **잴 수 없다**"
                f"(시점 {MIN_T_DATES}개 이상이 필요하다)"]
    lines = [f"판정 단독: IC {ic:+.3f} · t {t:.2f} → "
             + ("**양의 상관이 있었다**" if _stands(s["ic_g"]) else "**상관은 확인되지 않았다**")]
    if not _stands(s["ic_g"]):
        b_ic, b_t, _, _ = s["ic_b"]
        lines.append(f"판정 단독이 서지 않으므로 {who} 대비 증분은 **잴 바탕이 없다**. "
                     f"{who} 단독은 IC {b_ic:+.3f} · t {b_t:.2f} → "
                     + ("**섰다**" if _stands(s["ic_b"]) else "**서지 않았다**"))
        return lines
    if primary_passes(s):
        lines.append(f"{test} 통과 → 판정은 {who}을 **넘어 보탰다**"
                     f"(부분 IC {s['g|b'][0]:+.3f})")
        return lines
    rev_mean, rev_t, _, _ = s["b|g"]
    if np.isfinite(rev_t) and rev_t > PASS_T and rev_mean > 0:
        lines.append(f"{test} 실패 · 역방향 t {rev_t:.2f} > 2 → 이 상관은 {who}"
                     f"(IC {s['ic_b'][0]:+.3f})으로 **거의 전부 설명되며**, 판정이 그것을 넘어"
                     f" 보탠 예측력은 **확인되지 않았다**")
    else:
        lines.append(f"{test} 실패 · 역방향도 t ≤ 2 → 판정과 {who}은 이 표본에서"
                     f" **구별되지 않는다**")
    d_mean, d_t, _, _ = s["diff"]
    if np.isfinite(d_t) and d_t < -PASS_T:
        lines.append(f"IC 차 {d_mean:+.3f} · t {d_t:.2f} < −2 → 판정이 {who}보다 **못했다**")
    else:
        lines.append("IC 차는 유의하지 않다 → *'판정이 기준선보다 못하다'*고 쓰지 않는다")
    return lines


def cell(v: tuple, signed: bool = True, pos: bool = False) -> str:
    mean, t, p, k = v
    if not np.isfinite(mean):
        return "—"
    ts = f"{t:.2f}" if np.isfinite(t) else "—"
    core = f"{mean:+.3f}" if signed else f"{mean:.3f}"
    return f"{core} (t {ts}" + (f" · {p}/{k}" if pos else "") + ")"


HEAD = (f"{'창':<24}{'시점':>4}{'행':>8}  {'판정 IC':<18}{'기준선 IC':<18}{'차(판정−기준선)':<18}"
        f"{'순위상관':>8}  {'판정|기준선':<24}{'판정|기준선·규모':<20}{'기준선|판정':<18}"
        f"{'기준선|판정·규모':<18}")
RULE = "─" * 168


def row_text(label: str, s: dict) -> str:
    """증분 표의 한 줄. 시점이 3개 이하면 t 자리에 —가 찍힌다."""
    return (f"{label:<24}{s['k']:>4}{s['n']:>8,}  {cell(s['ic_g']):<18}{cell(s['ic_b']):<18}"
            f"{cell(s['diff']):<18}{s['rho'][0]:>8.2f}  {cell(s['g|b'], pos=True):<24}"
            f"{cell(s['g|b,S']):<20}{cell(s['b|g']):<18}{cell(s['b|g,S']):<18}")
