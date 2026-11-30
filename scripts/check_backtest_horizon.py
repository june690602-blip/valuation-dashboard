"""보유기간을 늘리면 결론이 바뀌나 — 1·2·3·5년을 **전부** 낸다.

    python scripts/check_backtest_horizon.py
    python scripts/check_backtest_horizon.py --market US
    python scripts/check_backtest_horizon.py --data-root <raw가 있는 data 폴더>

사전등록: `docs/review/B1-백테스트-사전등록.md` **개정 2**, 그리고 완전관측 규칙과 기준선은
`docs/review/2026-11-30-기준선-사전등록.md`.

ADR-0028의 결론은 전부 12개월 보유 기준이고, **그 12개월에 근거가 없었다.**
이 도구가 하는 주장은 *"지금 가격이 내재가치에서 벗어나 있다"*이지
*"1년 안에 수렴한다"*가 아니다. ⑤의 근거인 A&B(2006)도 여러 해 누적으로 쟀다.

**읽는 법 — 최고점이 아니라 모양이다**(개정 2):

    A 단조 증가 → 수렴이 천천히 일어난다 (가치 신호가 맞다)
    B 평평     → 1년 결론이 그대로 유효하다
    C 단조 감소 → 1년 효과는 단기 반등이었다 (결론을 좁혀야 한다)
    D 뒤집힘   → 과잉반응 교정 뒤 재이탈 (가장 나쁘다)

**겹치는 구간은 t값을 부풀린다.** 3년 보유를 매년 시작하면 인접 구간이 2년 겹친다.
그래서 비중복 부분표본을 함께 내고, **시점이 3개 이하인 칸은 t값을 아예 적지 않는다** —
적으면 없는 정밀도를 주장하는 것이다.

**완전관측 시점만 채점한다**(2026-11-30). `build()`는 지평이 데이터 끝을 넘으면 상장 유지
종목은 버리고 폐지 종목은 남긴다. 그래서 최근 시점은 **폐지 종목만 남은 단면**이 되고,
이 파일은 그 단면을 다른 시점과 똑같이 평균에 넣고 있었다. ADR-0029의 *"현행 종합이
5년에서 0.054로 무너진다"*가 그 인공물이었다 — 완전관측 시점만 보면 0.150이다.
표의 맨 오른쪽 '옛 방식' 칸이 고치기 전의 값이다(나란히 두어 얼마나 달랐는지 보인다).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(ROOT / "scripts"))

import backtest_baseline as BL                             # noqa: E402
from check_backtest_combos import (AXES, BAND, EPV, NORM,  # noqa: E402
                                   OUT_SAMPLE, REL, RIM, US_EARLY, W,
                                   _plain, score_date)

HORIZONS = {"1년": 365, "2년": 730, "3년": 1095, "5년": 1826}
MIN_T_DATES = 4          # 이보다 적으면 t값을 내지 않는다 (개정 2)
SHORT = {REL: "①상대", BAND: "②밴드", RIM: "③RIM", NORM: "⑤정규", EPV: "EPV"}
RAW_SUFFIX = "_관문전"   # `build(guard=True)`가 관문을 걸기 전 값을 남겨 두는 열의 접미사
# ADR-0033의 조정누락 관문을 거는 시장. 미국은 걸지 않는다(그 ADR의 결정 3).
GUARD_MARKETS = ("KR",)


def _t(x) -> float:
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    if len(x) < 2 or x.std(ddof=1) == 0:
        return np.nan
    return float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x))))


def forward(px: pd.Series, t: pd.Timestamp, entry: float, days: int):
    """(수익률, 완주 여부). 폐지되면 정리매매 종가까지 실현하고 잔여는 현금."""
    end = t + pd.Timedelta(days=days)
    win = px[(px.index > t) & (px.index <= end)]
    if not len(win):
        return np.nan, False
    # 데이터가 그 기간을 덮지 못하면(아직 미래) 이 관측은 버린다 — 폐지와 구분해야 한다
    return float(win.iloc[-1] / entry - 1.0), True


def build(panel: pd.DataFrame, raw: Path, guard: bool = False) -> pd.DataFrame:
    """패널에 기간별 선행수익률을 붙인다. 주가는 수집 원본에서 다시 읽는다.

    `guard=True`면 ADR-0033의 조정누락 관문을 건다 — 창 안에 스케일 점프가 있는 관측을
    버리고(`fwd_<지평>`), 버리기 전 값을 `fwd_<지평>_관문전`에 남긴다. 12개월 패널
    (`fwd_12m`)에는 이 관문이 있는데 **여기에는 없었다.** 창이 길수록 점프를 품을 확률이
    커진다(한국 실측: 1년 29 · 2년 45 · 3년 53 · 5년 57행).

    기본값이 False인 이유: `check_verdict_thresholds.py` · `check_confidence_horizon.py`
    따위가 이 함수를 불러 ADR-0042·0043·0054의 표를 재현한다. 여기서 말없이 켜면 그
    재현이 함께 움직인다. **새로 재는 쪽이 명시해서 켠다.**

    돌려주는 프레임의 `attrs["data_end"]`가 데이터 끝이다(완전관측 판별에 쓴다).
    """
    last_px = {}
    cache = {}
    for code in panel["code"].unique():
        p = raw / f"px_{code}.parquet"
        if not p.exists():
            continue
        s = pd.read_parquet(p)["close"]
        s.index = pd.to_datetime(s.index)
        cache[code] = s.sort_index()
        last_px[code] = s.index[-1]

    jumps = {}
    if guard:
        from backtest_panel import scale_jump_dates
        jumps = {c: j for c, s in cache.items() if (j := scale_jump_dates(s))}

    data_end = max(last_px.values())
    out = panel.copy()
    for label, days in HORIZONS.items():
        vals, clean = [], []
        for r in panel.itertuples():
            s = cache.get(r.code)
            if s is None:
                vals.append(np.nan)
                clean.append(np.nan)
                continue
            horizon_end = r.date + pd.Timedelta(days=days)
            # 구간이 데이터 끝을 넘으면 아직 알 수 없다 — 폐지(정리매매 실현)와 다르다
            if horizon_end > data_end and last_px[r.code] >= data_end - pd.Timedelta(days=30):
                vals.append(np.nan)
                clean.append(np.nan)
                continue
            v, _ok = forward(s, r.date, r.price, days)
            vals.append(v)
            hit = any(r.date < d <= horizon_end for d in jumps.get(r.code, ()))
            clean.append(np.nan if hit else v)
        if guard:
            out[f"fwd_{label}{RAW_SUFFIX}"] = vals
            out[f"fwd_{label}"] = clean
        else:
            out[f"fwd_{label}"] = vals
    out.attrs["data_end"] = data_end
    return out


def non_overlapping(years: list[int], step: int) -> list[int]:
    keep, nxt = [], -1
    for y in sorted(years):
        if y >= nxt:
            keep.append(y)
            nxt = y + step
    return keep


def _by_date(panel: pd.DataFrame, signal: pd.Series, col: str) -> pd.DataFrame:
    rows = []
    for t, sub in panel.groupby("date"):
        s = score_date(signal.loc[sub.index], sub[col])
        s.update({"date": t, "year": t.year})
        rows.append(s)
    return pd.DataFrame(rows).dropna(subset=["ic"])


def report(panel: pd.DataFrame, signal: pd.Series, title: str, complete: dict) -> None:
    """한 신호의 지평별 표. **완전관측 시점만** 채점하고, 옛 방식을 오른쪽에 나란히 둔다.

    옛 방식 = 채점된 모든 시점(폐지 종목만 남은 단면 포함) · 관문 전 수익률.
    """
    print(f"\n{title}")
    print(f"{'보유':<6}{'시점':>5}{'IC':>8}{'t':>7}{'Q5−Q1':>9}{'단조':>7}"
          f"{'양(+)':>7}   │{'비중복 시점':>10}{'IC':>8}{'t':>7}   │{'옛 방식: 시점':>12}{'IC':>8}"
          f"{'Q5−Q1':>9}")
    print("─" * 107)
    for label, days in HORIZONS.items():
        col = f"fwd_{label}"
        d = _by_date(panel, signal, col)
        d = d[d["date"].isin(complete[label])]
        if d.empty:
            continue
        old_col = col + RAW_SUFFIX if col + RAW_SUFFIX in panel.columns else col
        old = _by_date(panel, signal, old_col)
        ic = d["ic"].to_numpy(float)
        tv = _t(ic) if len(d) >= MIN_T_DATES else np.nan
        step = max(1, round(days / 365))
        nz = non_overlapping(d["year"].tolist(), step)
        dn = d[d["year"].isin(nz)]
        icn = dn["ic"].to_numpy(float)
        tn = _t(icn) if len(dn) >= MIN_T_DATES else np.nan
        ts = f"{tv:>7.2f}" if np.isfinite(tv) else f"{'—':>7}"
        tns = f"{tn:>7.2f}" if np.isfinite(tn) else f"{'—':>7}"
        print(f"{label:<6}{len(d):>5}{ic.mean():>8.3f}{ts}"
              f"{np.nanmean(d['spread']):>8.1%}{np.nanmean(d['mono']):>7.2f}"
              f"{int((ic > 0).sum()):>4}/{len(d):<2}   │{len(dn):>10}"
              f"{icn.mean():>8.3f}{tns}   │{len(old):>12}{old['ic'].mean():>8.3f}"
              f"{np.nanmean(old['spread']):>8.1%}")


def report_increment(panel: pd.DataFrame, market: str, complete: dict) -> None:
    """지평별 — 판정은 단순 배수 하나를 넘어 보태나. 완전관측 시점만.

    12개월의 주 검정은 `check_backtest_combos.py`가 낸다(검증기간 2021~2025).
    여기는 **부 결과**다 — 다년은 검증기간 안의 완전관측 시점이 4·3·1개뿐이라
    완전관측 전 시점으로 낸다(사전등록 §표본 규칙 4).
    """
    print(f"\n\n{'=' * 78}\n[기준선] 지평별 — 판정은 단순 배수 하나를 넘어 보태나"
          f" (사전등록 2026-11-30 · 부 결과)\n{'=' * 78}")
    print("완전관측 시점만 · 같은 표본 · '판정|기준선' = 기준선을 통제한 판정의 부분 IC"
          "(괄호: t · 양(+)인 시점 수).\n구간이 겹치므로 다년의 t는 **상한**으로 읽는다."
          " 시점이 3개 이하면 t는 —.")
    windows: list[tuple[str, tuple | None]] = [("완전관측 전 시점", None),
                                               ("└ 그중 2021~2025", OUT_SAMPLE)]
    if market == "US":
        windows.append(("└ 그중 2012~2016", US_EARLY))
    for name, col in BL.BASELINES.items():
        if panel[col].notna().sum() == 0:
            print(f"\n[{name}] ※ 이 기준선은 만들 수 없었다 — 건너뛴다.")
            continue
        print(f"\n[{name}]\n{BL.HEAD}\n{BL.RULE}")
        for label, days in HORIZONS.items():
            per = BL.increment_by_date(panel, col, f"fwd_{label}")
            per = per[per["date"].isin(complete[label])]
            step = max(1, round(days / 365))
            apart = tuple(non_overlapping(per.dropna(subset=["ic_g"])["year"].tolist(), step))
            extra = [("└ 비중복 부분표본", apart)] if step > 1 else []
            for wlabel, years in [windows[0], *extra, *windows[1:]]:
                s = BL.summarise(per, years)
                if s["k"]:
                    print(BL.row_text(f"{label} {wlabel}", s))
    if all(panel[c].notna().sum() for c in (BL.PBR, BL.EP)):
        print("\n(부4) 두 기준선과 규모를 **함께** 통제한 판정 · 완전관측 전 시점")
        for label in HORIZONS:
            j = BL.joint_by_date(panel, f"fwd_{label}")
            j = BL.summarise(j[j["date"].isin(complete[label])])
            print(f"  {label}: {BL.cell(j['g|b1,b2,S'], pos=True)}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", default="KR", choices=["KR", "US"])
    ap.add_argument("--data-root", type=Path, default=ROOT / "data",
                    help="패널·raw를 읽을 data 폴더(다른 작업 트리의 것을 줄 수 있다)")
    ap.add_argument("--since", type=int, metavar="연도",
                    help="이 해 이후 시점만 쓴다(예: 2017 — ADR-0029가 잰 창과 견줄 때)")
    args = ap.parse_args()
    base = BL.base_dir(args.market, args.data_root)
    p = base / "panel.parquet"
    if not p.exists() or not (base / "raw").exists():
        print(f"{base}에 panel.parquet 또는 raw/가 없다 — 패널을 먼저 만들거나"
              " `--data-root`로 raw가 있는 data 폴더를 줘라.")
        return 1
    panel = pd.read_parquet(p)
    panel["date"] = pd.to_datetime(panel["date"])
    for m in AXES:
        if m not in panel.columns:
            panel[m] = np.nan
    if args.since:
        panel = panel[panel["date"].dt.year >= args.since].reset_index(drop=True)
        print(f"※ `--since {args.since}` — {args.since}년 이후 시점만 쓴다.")

    print(f"[{args.market}] 패널 {len(panel):,}행 · 시점 {panel['date'].nunique()}개")
    guard = args.market in GUARD_MARKETS
    panel = build(panel, base / "raw", guard=guard)
    data_end = panel.attrs["data_end"]
    dates = sorted(panel["date"].unique())
    complete = {k: BL.complete_dates(dates, data_end, d) for k, d in HORIZONS.items()}
    panel, notes = BL.attach(panel, base / "raw")
    for n in notes:
        print(f"  · {n}")

    print(f"\n데이터 끝 {data_end.date()} — **완전관측 시점만 채점한다.**")
    for k in HORIZONS:
        cut = [pd.Timestamp(t).year for t in dates if t not in complete[k]]
        n_cut = int(panel[~panel["date"].isin(complete[k])][f"fwd_{k}"].notna().sum())
        what = (f"거기서 채점되던 {n_cut:,}행은 주가가 끊긴(폐지) 종목뿐이다" if n_cut
                else "거기서 채점되던 행은 없다(이 패널에는 폐지 종목이 없다)")
        print(f"  {k}: 완전관측 {len(complete[k])}시점"
              + (f" · 버린 시점 {cut} — {what}" if cut else ""))
    if guard:
        drop = {k: int((panel[f"fwd_{k}{RAW_SUFFIX}"].notna() & panel[f"fwd_{k}"].isna()).sum())
                for k in HORIZONS}
        print(f"조정누락 관문(ADR-0033) 켬 — 창 안에 스케일 점프가 있어 버린 관측: {drop}")
        same = panel["fwd_12m"].notna() & panel["fwd_1년"].notna()
        diff = float((panel.loc[same, "fwd_12m"] - panel.loc[same, "fwd_1년"]).abs().max())
        print(f"  자기 점검 — 관문을 건 1년 수익률과 패널의 `fwd_12m`: 최대 차 {diff:.2e} · "
              f"한쪽만 있는 행 {int((panel['fwd_12m'].notna() != panel['fwd_1년'].notna()).sum())}")
    else:
        print("조정누락 관문(ADR-0033) 끔 — 미국에는 일간 제한폭이 없다(그 ADR의 결정 3).")
    print("기간별 관측 수:", {k: int(panel[f'fwd_{k}'].notna().sum()) for k in HORIZONS})
    print("\n※ t값이 '—'인 칸은 시점이 3개 이하다 — 없는 정밀도를 주장하지 않으려고 비운다."
          "\n※ 겹침 허용 칸의 t는 부풀려져 있다. 오른쪽 비중복 칸과 함께 읽어라."
          "\n※ 맨 오른쪽 '옛 방식'은 고치기 전의 값이다 — 채점된 모든 시점(폐지 종목만 남은"
          " 단면 포함) · 관문 전 수익률.")

    report(panel, panel[BL.GAP], "[판정 ①③⑤ — 화면이 지금 쓰는 계산] 보유기간별", complete)
    report(panel, panel.apply(_plain(W), axis=1),
           "[B1 옛 4축(②포함) — ADR-0029가 '현행 종합'이라 부른 것] 보유기간별", complete)
    for m in (REL, BAND, RIM, NORM, EPV):
        report(panel, panel[m], f"[{SHORT[m]} 단독] 보유기간별", complete)
    for name, col in BL.BASELINES.items():
        if panel[col].notna().sum():
            report(panel, panel[col], f"[{name} 단독 — 기준선] 보유기간별", complete)
    if panel[BL.GAP_FAIR].sub(panel[BL.GAP]).abs().max() > BL.SAME:
        report(panel, panel[BL.GAP_FAIR],
               "[패널의 `fair_mid`로 낸 괴리율 — 이 패널에서는 ①③⑤가 아니다(사전등록의 문면)]",
               complete)

    report_increment(panel, args.market, complete)

    print("\n판정 기준은 **최고점이 아니라 모양**이다(사전등록 개정 2):")
    print("  A 단조증가=수렴이 느리다 · B 평평=1년 결론 유효 · "
          "C 단조감소=1년은 단기반등이었다 · D 뒤집힘=가장 나쁘다")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
