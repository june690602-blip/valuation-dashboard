"""순이익·주당 분모의 정의를 고치면 적정가와 판정이 얼마나 움직이나.

⚠ **이것은 ADR-0057 '이전' 코드를 재는 도구다 — 지금 코드에서 돌리면 뜻이 달라진다.**
측정 문서의 표는 커밋 `d887600`(정의를 바꾸기 직전)에서 낸 것이다. 그 뒤 `src/`가 이
스크립트가 재던 정의를 채택했으므로, 지금 돌리면 '현행'이 이미 새 정의라 **차이가 0에
가깝게** 나온다. 표를 다시 내려면 그 커밋을 `git worktree add`로 따로 꺼내서 돌려라.
채택한 규칙의 본체는 `src/data/opendart.py`(`_attribute`)와 `src/data/kr_shares.py`에 있다.

    python scripts/check_kr_income_definition.py --backtest-dir <메인 트리>/data/backtest
    python scripts/check_kr_income_definition.py --backtest-dir ... --live 005930 005380

사전등록: `docs/review/2026-11-30-순이익-주당분모-사전등록.md` — **거기 적힌 것만 잰다.**
재료는 `kr_definition_fetch.py`가 굳힌 `raw_dart/`(DART 원문 행 · 주식총수현황)다.

무엇을 견주나
-------------
- `N0` 순이익 = 연결 총순이익(`ProfitLoss`) · `N1` = 지배주주 순이익(없으면 총순이익)
- `S0` 주당 분모 = KRX 보통주 수 · `S1` = 보통주+우선주−자기주식 · `S2` = 지배순이익÷기본EPS

**축을 다시 구현하지 않는다**(`backtest_panel.py`와 같은 규약). 입력 프레임의 순이익 열과
주식수만 갈아 끼우고 `backtest_panel.evaluate()` — 곧 `compute_valuation()` — 를 그대로
부른다. 회귀 계수도 변형마다 그 변형의 횡단면으로 다시 적합한다.

이 스크립트는 **예측력을 재지 않는다.** 선행수익률·IC는 결정의 재료가 아니다(사전등록 §1).
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.stdout.reconfigure(encoding="utf-8")

import backtest_panel as bp                                           # noqa: E402
import src.data.opendart as od                                        # noqa: E402
from src.analysis.valuation import FUNDAMENTAL_METHODS, VERDICTS      # noqa: E402

AXES = FUNDAMENTAL_METHODS                      # ① ③ ⑤
# 옛 보고서(2015~2018년 제출분)는 계정 코드 접두사가 `ifrs_`다 — `ifrs-full_`만 보면
# 코드로는 한 건도 못 찾고 한글 이름으로 떨어진다(실측: 2015년 보고서 275/275).
def _both(name: str) -> list[str]:
    return [f"ifrs-full_{name}", f"ifrs_{name}"]


# 재려고 얹는 계정들 — **한글 계정명 폴백을 일부러 비운다.** 지배순이익의 한글 이름
# ('지배기업소유주지분')은 같은 표 안의 총포괄손익 귀속 줄과 글자가 같다(사전등록 §4).
# 이름으로 찾는 일은 아래 `parent_by_identity`가 **항등식으로 확인하면서** 한다.
EXTRA_MAP = {
    "ni_parent": (("IS", "CIS"), _both("ProfitLossAttributableToOwnersOfParent"), []),
    "ni_nci": (("IS", "CIS"), _both("ProfitLossAttributableToNoncontrollingInterests"), []),
    "equity_parent": (("BS",), _both("EquityAttributableToOwnersOfParent"), []),
    "equity_all": (("BS",), _both("Equity"), []),
    "nci_equity": (("BS",), _both("NoncontrollingInterests"), []),
}
AMOUNTS = ("thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")
K_BOUNDS = (0.3, 5.0)       # 주식수 비율이 이 밖이면 자료 오류로 보고 쓰지 않는다


# ── 원문 다시 뽑기 ────────────────────────────────────────────────────
def parent_by_identity(records: list[dict], sj: set, total_ids: list[str],
                       total_names: list[str]) -> dict | None:
    """코드가 없는 보고서에서 지배 몫을 **항등식으로** 찾는다 → {기간 필드: 값}.

    `지배 + 비지배 = 합계`를 만족하면 그 '지배' 쪽이 답이다. 손익에서는 이름만 보면
    총포괄손익의 귀속 줄과 구별이 안 되는데, 그 줄들은 더해서 총포괄손익이 되므로 걸러진다
    (기타포괄손익이 0이면 두 값이 같아 어느 쪽을 집어도 맞다).

    먼저 한 쌍을 찾고, 없으면 **줄 전부의 합**으로 본다 — 귀속을 계속영업·중단영업으로
    나눠 두 쌍으로 적는 회사가 있다(실측: 사조씨푸드 2019). 그때 총포괄손익 귀속 줄은
    계정 코드로 가려낸다.
    """
    part = [r for r in records if r.get("sj_div") in sj]
    tot = od._find_row(records, sj, total_ids, total_names)
    if not tot:
        return None
    nm = lambda r: (r.get("account_nm") or "").replace(" ", "")          # noqa: E731
    mine = [r for r in part if "지배" in nm(r) and "비지배" not in nm(r) and r is not tot]
    theirs = [r for r in part if "비지배" in nm(r)]

    def close(x: float, t: float) -> bool:
        return not pd.isna(x) and abs(x - t) <= max(1e3, 1e-5 * abs(t))

    for field in AMOUNTS:
        t = od._num(tot.get(field))
        if pd.isna(t):
            continue
        for a in mine:
            for b in theirs:
                if close(od._num(a.get(field)) + od._num(b.get(field)), t):
                    return {f: od._num(a.get(f)) for f in AMOUNTS}
        plain = lambda rs: [r for r in rs                                  # noqa: E731
                            if "ComprehensiveIncome" not in (r.get("account_id") or "")
                            and "포괄" not in nm(r)]
        ms, ts = plain(mine), plain(theirs)
        if len(ms) > 1 and close(sum(od._num(r.get(field)) for r in ms + ts), t):
            return {f: sum(od._num(r.get(f)) for r in ms) for f in AMOUNTS}
    return None


INCOME = ({"IS", "CIS"}, _both("ProfitLoss"), ["당기순이익"])
BALANCE = ({"BS"}, _both("Equity"), ["자본총계"])


def reparse(rows: pd.DataFrame) -> pd.DataFrame:
    """굳혀 둔 행에 `_parse_report`를 다시 돌린다. `backtest_collect._financials`의
    병합 규칙(최신 보고서 우선)과 같다 — 같아야 옛 정의가 그대로 재현된다.

    `attrs["parent_src"]`에 연도별로 지배순이익을 **어떻게 찾았는지** 남긴다:
    `id`(계정 코드) · `derived`(총순이익 − 비지배 몫) · `identity`(항등식) ·
    `no_nci`(비지배지분이 없어 총순이익과 같다) ·
    `fallback`(못 찾아 총순이익으로 떨어짐 — 정의가 섞이는 자리).
    """
    saved = od.DART_MAP
    od.DART_MAP = {**saved, **EXTRA_MAP}
    src: dict[int, str] = {}
    try:
        data: dict[int, dict] = {}
        for ry in sorted(rows["report_year"].unique(), reverse=True):
            recs = rows[rows["report_year"] == ry].sort_values("ord").to_dict("records")
            parsed = od._parse_report({"list": recs}, int(ry))
            years = (int(ry), int(ry) - 1, int(ry) - 2)
            has_nci = any("비지배" in (r.get("account_nm") or "") and r.get("sj_div") == "BS"
                          and (od._num(r.get("thstrm_amount")) or 0) != 0 for r in recs)
            if any("ni_parent" in parsed[y] for y in years):
                tag = "id"
            elif any("ni_nci" in parsed[y] for y in years):
                # 지배 줄 없이 비지배 줄만 코드로 있는 보고서(실측: NAVER 2019) — 빼서 구한다.
                tag = "derived"
                for y in years:
                    if "net_income" in parsed[y] and "ni_nci" in parsed[y]:
                        parsed[y]["ni_parent"] = parsed[y]["net_income"] - parsed[y]["ni_nci"]
            else:
                got = parent_by_identity(recs, *INCOME)
                if got is not None:
                    tag = "identity"
                    for y, field in zip(years, AMOUNTS):
                        parsed[y]["ni_parent"] = got[field]
                elif not has_nci:
                    tag = "no_nci"
                    for y in years:
                        if "net_income" in parsed[y]:
                            parsed[y]["ni_parent"] = parsed[y]["net_income"]
                else:
                    tag = "fallback"
            if not any("equity_parent" in parsed[y] for y in years):
                got = parent_by_identity(recs, *BALANCE)
                for y, field in zip(years, AMOUNTS):
                    if got is not None:
                        parsed[y]["equity_parent"] = got[field]
                    elif not has_nci and "total_equity" in parsed[y]:
                        parsed[y]["equity_parent"] = parsed[y]["total_equity"]
            for yr, vals in parsed.items():
                slot = data.setdefault(yr, {})
                for c, v in vals.items():
                    if (c not in slot or pd.isna(slot.get(c))) and not pd.isna(v):
                        slot[c] = v
                        if c == "ni_parent":
                            src[yr] = tag
                if tag == "fallback" and not pd.isna(vals.get("net_income", np.nan)):
                    src.setdefault(yr, "fallback")
    finally:
        od.DART_MAP = saved
    fin = pd.DataFrame.from_dict(data, orient="index").sort_index()
    fin.attrs["parent_src"] = src
    return fin


def share_ratio(sh: dict) -> float | None:
    """`S1`의 비율 — (전 클래스 유통주식수) ÷ (보통주 발행주식수)."""
    # 구분 이름이 회사마다 다르다 — '보통주'·'보통주식'·'의결권있는\n주식'(실측).
    rows = [("".join(str(r["se"]).split()), od._num(r["istc_totqy"]), od._num(r["tesstk_co"]),
             od._num(r["distb_stock_co"])) for r in (sh or {}).get("rows", [])]
    common = [r for r in rows if ("보통" in r[0] or r[0].startswith("의결권있는")) and r[1] > 0]
    if not common:
        return None
    total = [r for r in rows if r[0].startswith(("합계", "계")) and r[1] > 0]
    pick = total[0] if total else None
    if pick is None:        # 합계 줄이 없으면 클래스 줄을 더한다
        parts = [r for r in rows if r[1] > 0 and "비고" not in r[0]]
        pick = ("합", sum(r[1] for r in parts),
                sum(0.0 if pd.isna(r[2]) else r[2] for r in parts), np.nan)
    issued, treasury, floated = pick[1], pick[2], pick[3]
    out_shares = floated if floated > 0 else issued - (0.0 if pd.isna(treasury) else treasury)
    k = out_shares / common[0][1]
    return float(k) if K_BOUNDS[0] <= k <= K_BOUNDS[1] else None


SPLIT_BAND = (2 / 3, 1.5)   # 보통주 수가 이 밖으로 달라졌으면 분할·병합·감자로 본다


def share_basis(sh: dict, common_now: float) -> tuple[float, float] | None:
    """`S1` — 지금의 (전 클래스 유통주식수, 전 클래스 발행주식수).
    **비율이 아니라 절대 수에서 출발한다.**

    처음에는 `(유통 합계 ÷ 보통주 발행수)` 비율을 지금의 보통주 수에 곱했다(위 `share_ratio`).
    그 식은 결산일 뒤에 **자사주를 소각한** 회사에서 소각분을 두 번 뺀다 — 소각은 발행수와
    자기주식을 같이 줄일 뿐 유통주식수는 그대로인데, 줄어든 발행수에 옛 비율을 또 곱하기
    때문이다. 실측: SK하이닉스·KB금융·삼성물산·두산의 BPS가 네이버 공시값에서 4~14% 멀어졌다.

    그래서 결산일의 **유통주식수(절대 수)** 를 쓰고, 그 뒤 보통주 수가 달라진 이유를 가른다.
      · 크게 달라짐(분할·병합·감자) → 같은 비율로 늘리거나 줄인다
      · 늘었음(증자)               → 늘어난 만큼 유통주식이 는 것이다
      · 줄었음(소각)               → 유통주식수는 그대로. 다만 지금의 발행수를 넘을 수는 없다
    """
    cnt = share_counts(sh)
    if cnt is None or not common_now or common_now <= 0:
        return None
    issued_c, floated = cnt
    rows = [("".join(str(r["se"]).split()), od._num(r["istc_totqy"])) for r in sh.get("rows", [])]
    total = next((v for k, v in rows if k.startswith(("합계", "계")) and v > 0), issued_c)
    other_issued = max(total - issued_c, 0.0)           # 우선주 등 다른 클래스의 발행수
    r = common_now / issued_c
    if not SPLIT_BAND[0] <= r <= SPLIT_BAND[1]:
        out, issued_all = floated * r, total * r
    elif r >= 1:
        out, issued_all = floated + (common_now - issued_c), common_now + other_issued
    else:
        issued_all = common_now + other_issued
        out = min(floated, issued_all)
    k = out / common_now
    return (float(out), float(issued_all)) if K_BOUNDS[0] <= k <= K_BOUNDS[1] else None


def share_rule(sh: dict, common_now: float) -> float | None:
    """`share_basis`의 유통주식수만."""
    got = share_basis(sh, common_now)
    return got[0] if got else None


def load_extra(raw_dart: Path, code: str, base_shares: float) -> dict | None:
    """종목 하나의 (지배순이익 열 · S1 비율 · S2 비율 · 곁가지 수치)."""
    rows_p, sh_p = raw_dart / f"rows_{code}.parquet", raw_dart / f"shares_{code}.json"
    if not rows_p.exists():
        return None
    rows = pd.read_parquet(rows_p)
    fin = reparse(rows)
    if fin.empty or "net_income" not in fin.columns:
        return None
    for c in EXTRA_MAP:
        if c not in fin.columns:
            fin[c] = np.nan
    sh = json.loads(sh_p.read_text(encoding="utf-8")) if sh_p.exists() else {}
    k1r = share_ratio(sh)                                   # 처음 등록한 비율식
    basis = share_basis(sh, base_shares)                    # 소각을 가르는 규칙(위 참고)
    s1 = basis[0] if basis else None
    k1 = s1 / base_shares if s1 else None
    # φ = 유통수 ÷ 발행수(둘 다 전 클래스). 자기주식이 많을수록 1보다 작다.
    phi = min(basis[0] / basis[1], 1.0) if basis and basis[1] > 0 else 1.0
    last = fin.dropna(subset=["net_income"]).iloc[-1] if fin["net_income"].notna().any() else None
    k2 = None
    if last is not None and base_shares and pd.notna(last.get("eps")) and last["eps"]:
        ni = last["ni_parent"] if pd.notna(last["ni_parent"]) else last["net_income"]
        if ni and ni / last["eps"] > 0:
            k = (ni / last["eps"]) / base_shares
            k2 = float(k) if K_BOUNDS[0] <= k <= K_BOUNDS[1] else None
    return {"fin": fin, "k1": k1, "k1r": k1r, "k2": k2, "phi": phi, "fs": rows["fs"].iloc[0]}


# ── 변형 만들기 ───────────────────────────────────────────────────────
PLAN_A = "N1+Q1+S1 (제안 전체)"                 # (가) EPS·BPS 모두 유통주식수
PLAN_B = "N1+Q1+S1 · EPS만 발행수"              # (나) BPS는 유통수 · 회귀 PER을 곱하는 EPS는 발행수
VARIANTS = {    # 이름: (순이익 지배?, 자본 전 연도 지배?, 주식수 비율 열, PER용 EPS만 발행수?)
    "현행 N0·S0": (False, False, None, False),
    "N1만": (True, False, None, False),
    "S1만": (False, False, "k1", False),
    "N1+S1": (True, False, "k1", False),
    "N1+S1 비율식(처음 등록한 식)": (True, False, "k1r", False),
    "N1+S2": (True, False, "k2", False),
    PLAN_A: (True, True, "k1", False),
    PLAN_B: (True, True, "k1", True),
}

# ── EPS의 분모: 유통수인가 발행수인가 ────────────────────────────────
# 화면의 회귀 PER은 **네이버 PER**로 적합되고(`universe_multiples.collect_kr`), 네이버의
# EPS는 `지배순이익 ÷ 발행주식수`다(자기주식을 안 뺀다 — `--answer-key`로 934곳 실측).
# 그 배수를 `지배순이익 ÷ 유통주식수`에 곱하면 **학습한 EPS와 다른 정의의 EPS**에 곱하는
# 것이고, 적정가가 종목마다 `발행수 ÷ 유통수`만큼 커진다. BPS는 네이버도 유통주식수라
# PBR 다리와 ③ RIM은 이 문제와 무관하다.
#
# 그래서 (나)는 **회귀 PER을 곱하는 두 자리만** — ①의 PER 다리와 ⑤ — EPS를 발행수 기준으로
# 바꾼다. 회귀에 넣는 ROE도 네이버가 준 `EPS ÷ BPS`(= 참 ROE × φ)라 같이 맞춘다.
# 판정 코드를 다시 쓰지 않고 그 두 함수의 **입력만** φ로 갈아 끼운다.
CUR = {"phi": 1.0}


@contextlib.contextmanager
def eps_on_issued(phi_by_code: dict | None):
    """안에서 도는 `compute_valuation`이 PER용 EPS를 발행수 기준으로 쓰게 한다. None이면 그대로."""
    if phi_by_code is None:
        yield
        return
    from src.analysis import valuation as V
    wf, nv, cv = V._warranted_fairs, V._normalized_value, bp.compute_valuation

    def fairs(coef, mcap, sector, roe, eps, *rest, **kw):
        ph = CUR["phi"]
        return wf(coef, mcap, sector, roe * ph if roe is not None else None,
                  eps * ph if eps is not None else None, *rest, **kw)

    def normalized(fin, shares, equity, mcap, sector, coef):
        ph = CUR["phi"]          # EPS = 이익 ÷ (주식수 ÷ φ) · ROE = 이익 ÷ (자본 ÷ φ)
        return nv(fin, shares / ph if shares else shares,
                  equity / ph if equity else equity, mcap, sector, coef)

    def valuation(d, *a, **kw):
        CUR["phi"] = phi_by_code.get(d.ticker, 1.0)
        return cv(d, *a, **kw)

    V._warranted_fairs, V._normalized_value, bp.compute_valuation = fairs, normalized, valuation
    try:
        yield
    finally:
        V._warranted_fairs, V._normalized_value, bp.compute_valuation = wf, nv, cv
        CUR["phi"] = 1.0


def variant_data(data: dict, extra: dict, parent: bool, eq_parent: bool,
                 kcol: str | None) -> dict:
    out = {}
    for code, (fin, px, meta) in data.items():
        ex = extra.get(code)
        f, m = fin, meta
        if ex is not None and (parent or eq_parent):
            f = fin.copy()
            if parent:
                p = ex["fin"]["ni_parent"].reindex(f.index)
                f["net_income"] = p.where(p.notna(), f["net_income"])
            if eq_parent:
                q = ex["fin"]["equity_parent"].reindex(f.index)
                f["total_equity"] = q.where(q.notna(), f["total_equity"])
        if ex is not None and kcol and ex.get(kcol):
            m = {**meta, "shares": float(meta["shares"]) * ex[kcol]}
        out[code] = (f, px, m)
    return out


# ── 표 ────────────────────────────────────────────────────────────────
def dist_line(label: str, d: pd.Series) -> str:
    d = d.dropna()
    if not len(d):
        return f"  {label:<12} (값 없음)"
    q = d.quantile([.05, .25, .5, .75, .95])
    pct = lambda x: f"{(np.exp(x) - 1) * 100:+6.1f}%"            # noqa: E731
    big10 = (d.abs() > np.log(1.10)).mean() * 100
    big30 = (d.abs() > np.log(1.30)).mean() * 100
    return (f"  {label:<12} n={len(d):4d}  5%={pct(q[.05])} 25%={pct(q[.25])} "
            f"중앙={pct(q[.5])} 75%={pct(q[.75])} 95%={pct(q[.95])}  "
            f"|Δ|>10% {big10:4.1f}% · >30% {big30:4.1f}%")


def compare(base: pd.DataFrame, new: pd.DataFrame, name: str) -> pd.DataFrame:
    b, n = base.set_index("code"), new.set_index("code")
    both = b.index.intersection(n.index)
    b, n = b.loc[both], n.loc[both]
    print(f"\n── {name} (현행 대비 · 종목 {len(both)}곳) ──")
    for ax in AXES:
        if ax in b.columns and ax in n.columns:
            print(dist_line(ax, n[ax] - b[ax]))
            lost = int((b[ax].notna() & n[ax].isna()).sum())
            gained = int((b[ax].isna() & n[ax].notna()).sum())
            if lost or gained:
                print(f"  {'':<12} 축이 빠짐 {lost}곳 · 새로 섬 {gained}곳")
    ok = (b["fair_mid"] > 0) & (n["fair_mid"] > 0)
    dfm = np.log(n.loc[ok, "fair_mid"] / b.loc[ok, "fair_mid"])
    print(dist_line("종합 적정가", dfm))
    tab = pd.crosstab(b["verdict"], n["verdict"]).reindex(
        index=list(VERDICTS), columns=list(VERDICTS), fill_value=0)
    moved = int((b["verdict"] != n["verdict"]).sum())
    print(f"  판정 등급 이동 {moved}곳 / {len(both)}곳 ({moved / len(both) * 100:.1f}%)"
          f"   행=현행 · 열=고친 뒤")
    print("  " + tab.to_string().replace("\n", "\n  "))
    return pd.DataFrame({"d_fair": dfm, "v0": b["verdict"], "v1": n["verdict"]})


def treasury_split(base: pd.DataFrame, plan_a: pd.DataFrame, plan_b: pd.DataFrame,
                   phi: dict) -> None:
    """(가) EPS도 유통수 대 (나) EPS만 발행수 — 전체와 자기주식이 많은 종목을 따로."""
    b, ga, na = (x.set_index("code") for x in (base, plan_a, plan_b))
    idx = b.index.intersection(ga.index).intersection(na.index)
    ph = pd.Series(phi).reindex(idx).fillna(1.0)
    pct = lambda x: f"{(np.exp(x) - 1) * 100:+6.1f}%"            # noqa: E731
    print(f"\n════ EPS의 분모 — (가) 유통수 대 (나) 발행수 · 종목 {len(idx)}곳 ════")
    print(f"발행÷유통: 중앙 {(1 / ph).median():.3f} · 기하평균 {np.exp(-np.log(ph).mean()):.3f} · "
          f"자기주식 5% 이상 {(ph < 0.95).mean() * 100:.1f}% · 10% 이상 {(ph < 0.90).mean() * 100:.1f}% · "
          f"20% 이상 {(ph < 0.80).mean() * 100:.1f}%")

    def row(label: str, new: pd.DataFrame, old: pd.DataFrame, ids) -> None:
        ok = (old.loc[ids, "fair_mid"] > 0) & (new.loc[ids, "fair_mid"] > 0)
        d = np.log(new.loc[ids, "fair_mid"][ok] / old.loc[ids, "fair_mid"][ok])
        moved = int((old.loc[ids, "verdict"] != new.loc[ids, "verdict"]).sum())
        q = d.quantile([.05, .5, .95]) if len(d) else {.05: np.nan, .5: np.nan, .95: np.nan}
        print(f"    {label:<22} 종합 적정가 5%={pct(q[.05])} 중앙={pct(q[.5])} 95%={pct(q[.95])}"
              f" · 판정 이동 {moved}곳/{len(ids)}곳")

    for label, mask in (("전체", ph > 0), ("자기주식 5% 이상", ph < 0.95),
                        ("자기주식 10% 이상", ph < 0.90), ("자기주식 20% 이상", ph < 0.80)):
        ids = idx[mask.to_numpy()]
        if not len(ids):
            continue
        print(f"  ── {label} ({len(ids)}곳) ──")
        row("(가) 대 현행", ga, b, ids)
        row("(나) 대 현행", na, b, ids)
        row("(가) 대 (나)", ga, na, ids)


def panel_mode(args, raw_dart: Path) -> int:
    bp.RAW = args.backtest_dir / "raw"
    data = bp.load_all()
    extra = {}
    for code, (_fin, _px, meta) in data.items():
        ex = load_extra(raw_dart, code, float(meta["shares"]))
        if ex:
            extra[code] = ex
    print(f"패널 종목 {len(data)}곳 · 원문 확보 {len(extra)}곳")

    control(data, extra)
    coverage(data, extra)

    idx_p = raw_dart / "index_KS11.parquet"
    if idx_p.exists():
        h = pd.read_parquet(idx_p)["close"]
    else:
        import yfinance as yf
        from src.data import ca_bundle
        ca_bundle.install()
        h = yf.Ticker("^KS11").history(period="max", auto_adjust=False)["Close"].dropna()
        h.index = pd.to_datetime(h.index).tz_localize(None)
        h.rename("close").to_frame().to_parquet(idx_p)

    t = pd.Timestamp(args.year, bp.REBALANCE_MONTH, bp.REBALANCE_DAY)
    print(f"\n════ 패널 시점 {t.date()} — 변형별 적정가·판정 ════")
    res = {}
    names = [n for i, n in enumerate(VARIANTS)
             if i == 0 or not args.only or any(n.startswith(o) for o in args.only)]
    # 회귀 계수를 어떻게 둘 것인가 — **두 조건이 다른 것을 잰다.**
    #   고정(기본): 현행 횡단면으로 적합한 계수를 모든 변형에 쓴다. 화면이 이렇다 — 화면의 계수는
    #              네이버 PER·PBR로 적합돼 이 변경으로 움직이지 않는다. 종목 자신의 변화만 남는다.
    #   재적합(--refit): 변형마다 그 횡단면으로 다시 적합한다. 백테스트 패널이 이렇다 — 남의
    #              순이익이 바뀌어도 계수가 움직여 **전 종목이 조금씩** 움직인다(ADR-0037).
    fit, kept = bp.build_coefficients, {}

    def capture(snap):
        kept["coef"] = fit(snap)
        return kept["coef"]

    print("회귀 계수: " + ("변형마다 재적합(백테스트 조건)" if args.refit
                          else "현행 계수로 고정(화면 조건)"))
    phi_map = {c: ex["phi"] for c, ex in extra.items()}
    for name in names:
        spec = VARIANTS[name]
        refit_now = args.refit or name == names[0]
        bp.build_coefficients = capture if refit_now else (lambda snap: kept["coef"])
        with eps_on_issued(phi_map if spec[3] else None):
            res[name] = bp.evaluate(t, variant_data(data, extra, *spec[:3]), h)
    bp.build_coefficients = fit
    base = res["현행 N0·S0"]
    dist = base["verdict"].value_counts().reindex(list(VERDICTS), fill_value=0)
    print(f"현행 판정 분포: {dist.to_dict()}")
    for name in names[1:]:
        compare(base, res[name], name)
    if PLAN_A in res and PLAN_B in res:
        treasury_split(base, res[PLAN_A], res[PLAN_B], phi_map)
    if args.out:
        keep = ["code", "verdict", "fair_mid", "price", "mcap", *[a for a in AXES if a in base]]
        pd.concat({k: v[[c for c in keep if c in v]].set_index("code")
                   for k, v in res.items()}, axis=1).to_csv(args.out, encoding="utf-8-sig")
        print(f"\n종목별 결과 → {args.out}")
    return 0


def control(data: dict, extra: dict) -> None:
    """통제 — 옛 정의로 다시 뽑은 값이 굳혀 둔 `fin_*.parquet`과 같은가."""
    cols = ("net_income", "total_equity", "total_assets", "revenue", "eps")
    same = diff = 0
    worst = []
    for code, ex in extra.items():
        old, new = data[code][0], ex["fin"]
        years = old.index.intersection(new.index)
        bad = False
        for c in cols:
            if c not in old.columns or c not in new.columns:
                continue
            a, b = old.loc[years, c].astype(float), new.loc[years, c].astype(float)
            m = ~(np.isclose(a, b, rtol=1e-9, equal_nan=True))
            if m.any():
                bad = True
                worst.append((code, c, int(m.sum())))
        same, diff = same + (not bad), diff + bad
    print(f"\n[통제] 옛 정의 재현 — 일치 {same}곳 · 불일치 {diff}곳"
          + (f" (예: {worst[:5]})" if worst else ""))


def coverage(data: dict, extra: dict) -> None:
    """사전등록 §4 — 폴백이 조용히 정의를 섞는가, 그리고 입력의 크기."""
    cfs_rows = 0
    how: dict[str, int] = {}
    eq_tot = eq_bad = 0
    ratio, k1s, k2s, eq_ratio, gap = [], [], [], [], []
    for code, ex in extra.items():
        f = ex["fin"]
        if ex["fs"] == "CFS":
            for y in f.index[f["net_income"].notna()]:
                cfs_rows += 1
                tag = f.attrs["parent_src"].get(int(y), "fallback")
                how[tag] = how.get(tag, 0) + 1
            # 현행 파서가 읽은 자본이 코드로 확인되는 지배자본과 다른 (종목·연도)
            both = f["total_equity"].notna() & f["equity_parent"].notna()
            eq_tot += int(both.sum())
            eq_bad += int((both & ~np.isclose(f["total_equity"], f["equity_parent"],
                                              rtol=1e-6, equal_nan=True)).sum())
        last = f.dropna(subset=["net_income"]).tail(1)
        if len(last) and pd.notna(last["ni_parent"].iloc[0]) and last["ni_parent"].iloc[0] != 0:
            ratio.append(last["net_income"].iloc[0] / last["ni_parent"].iloc[0])
        ep = last["equity_parent"].iloc[0] if len(last) else np.nan
        if len(last) and pd.notna(last["equity_all"].iloc[0]) and pd.notna(ep) and ep > 0:
            eq_ratio.append(last["equity_all"].iloc[0] / ep)
        if ex["k1"]:
            k1s.append(ex["k1"])
        if ex["k2"]:
            k2s.append(ex["k2"])
        if ex["k1"] and ex["k2"]:
            gap.append(abs(np.log(ex["k2"] / ex["k1"])))
    n = len(extra)
    r, e, g = pd.Series(ratio), pd.Series(eq_ratio), pd.Series(gap)
    def pc(k: str) -> str:
        return f"{how.get(k, 0):,}건({how.get(k, 0) / max(cfs_rows, 1) * 100:.1f}%)"

    print(f"\n[폴백] 연결 재무제표의 (종목·연도) {cfs_rows:,}건 — 지배순이익을 찾은 방법: "
          f"계정 코드 {pc('id')} · 총−비지배 {pc('derived')} · 항등식 {pc('identity')} · "
          f"비지배지분 없음 {pc('no_nci')} · "
          f"못 찾아 총순이익으로 떨어짐 {pc('fallback')}")
    print(f"[발견] 자본 — 지배자본이 확인되는 연결 (종목·연도) {eq_tot:,}건 중 현행 파서가 다른 값"
          f"(대개 비지배 포함 자본총계)을 읽은 것 {eq_bad:,}건 ({eq_bad / max(eq_tot, 1) * 100:.1f}%)")
    print(f"[입력] 총순이익÷지배순이익(최근 연도) n={len(r)} — 중앙 {r.median():.3f} · "
          f"5~95% {r.quantile(.05):.3f}~{r.quantile(.95):.3f} · 부호가 다른 곳 {(r < 0).sum()}곳 · "
          f"5% 넘게 다른 곳 {((r - 1).abs() > .05).mean() * 100:.1f}%")
    print(f"[입력] 자본총계÷지배자본 n={len(e)} — 중앙 {e.median():.3f} · 95% {e.quantile(.95):.3f} · "
          f"5% 넘게 다른 곳 {((e - 1).abs() > .05).mean() * 100:.1f}%")
    for nm, ks in (("S1 (보통+우선−자기주식)÷보통주", k1s), ("S2 (지배순이익÷기본EPS)÷보통주", k2s)):
        s = pd.Series(ks)
        print(f"[입력] {nm}: 값 있음 {len(s)}/{n}곳 ({len(s) / n * 100:.1f}%) — 중앙 {s.median():.3f} · "
              f"5~95% {s.quantile(.05):.3f}~{s.quantile(.95):.3f} · "
              f"5% 넘게 1과 다른 곳 {((s - 1).abs() > .05).mean() * 100:.1f}%")
    print(f"[입력] S1과 S2가 5% 넘게 갈리는 곳 {(g > np.log(1.05)).sum()}/{len(g)}곳 "
          f"({(g > np.log(1.05)).mean() * 100:.1f}%) · 20% 넘게 {(g > np.log(1.2)).sum()}곳")


# ── 바깥 답안지 (사전등록 §2) ─────────────────────────────────────────
NAVER_ANNUAL = "https://m.stock.naver.com/api/stock/{code}/finance/annual"
EOK = 1e8       # 네이버 연간 표의 금액 단위(억원)


def _naver_annual(code: str, cache: Path) -> dict:
    """{'202512': {'BPS': …, 'EPS': …, '지배주주순이익': …}} — 종목별로 굳혀 둔다."""
    p = cache / f"naver_annual_{code}.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    import requests
    from src.data.naver import _HEADERS
    out: dict[str, dict] = {}
    try:
        fi = requests.get(NAVER_ANNUAL.format(code=code), headers=_HEADERS,
                          timeout=15).json().get("financeInfo") or {}
        for row in fi.get("rowList") or []:
            if row.get("title") in ("BPS", "EPS", "지배주주순이익", "당기순이익"):
                for period, cell in (row.get("columns") or {}).items():
                    out.setdefault(period, {})[row["title"]] = od._num(cell.get("value"))
    except Exception:
        return {}
    p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def share_counts(sh: dict) -> tuple[float, float] | None:
    """(보통주 발행주식수, 전 클래스 유통주식수) — 사업보고서 기준일의 **절대 수**."""
    rows = [("".join(str(r["se"]).split()), od._num(r["istc_totqy"]), od._num(r["tesstk_co"]),
             od._num(r["distb_stock_co"])) for r in (sh or {}).get("rows", [])]
    common = [r for r in rows if ("보통" in r[0] or r[0].startswith("의결권있는")) and r[1] > 0]
    total = [r for r in rows if r[0].startswith(("합계", "계")) and r[1] > 0]
    if not common or not total:
        return None
    t = total[0]
    floated = t[3] if t[3] > 0 else t[1] - (0.0 if pd.isna(t[2]) else t[2])
    return float(common[0][1]), float(floated)


def answer_key_mode(args, raw_dart: Path) -> int:
    """정의가 맞는지 — 같은 결산기의 DART 값 ÷ 주식수가 FnGuide 공시 BPS와 같은가.

    **같은 결산기끼리** 견준다(DART 사업연도 ↔ 네이버 연간 열). 그래야 결산일 뒤의 소각·증자가
    섞이지 않고 **정의만** 남는다.
    """
    from concurrent.futures import ThreadPoolExecutor

    codes = [p.stem[5:] for p in sorted(raw_dart.glob("rows_*.parquet"))]
    metas = {c: json.loads((args.backtest_dir / "raw" / f"meta_{c}.json").read_text(encoding="utf-8"))
             for c in codes if (args.backtest_dir / "raw" / f"meta_{c}.json").exists()}
    listed = [c for c in codes if metas.get(c, {}).get("listed", True)]
    with ThreadPoolExecutor(6) as ex:
        naver = dict(zip(listed, ex.map(lambda c: _naver_annual(c, raw_dart), listed)))
    rows = []
    for c in listed:
        sh_p = raw_dart / f"shares_{c}.json"
        sh = json.loads(sh_p.read_text(encoding="utf-8")) if sh_p.exists() else {}
        cnt = share_counts(sh)
        fin = reparse(pd.read_parquet(raw_dart / f"rows_{c}.parquet"))
        if cnt is None or fin.empty or sh.get("year") not in fin.index:
            continue
        y = int(sh["year"])
        fe = pd.Timestamp(fin.at[y, "fiscal_end"]) if "fiscal_end" in fin else pd.Timestamp(y, 12, 31)
        nv = naver.get(c, {}).get(f"{fe.year}{fe.month:02d}")
        if not nv:
            continue
        f = fin.loc[y]
        rows.append({"code": c, "issued_c": cnt[0], "out_all": cnt[1],
                     "eq_parent": f.get("equity_parent"), "eq_now": f.get("total_equity"),
                     "ni_total": f.get("net_income"), "ni_parent": f.get("ni_parent"),
                     "nv_bps": nv.get("BPS"), "nv_eps": nv.get("EPS"),
                     "nv_ni_parent": nv.get("지배주주순이익")})
    df = pd.DataFrame(rows)
    print()
    print(f"════ 바깥 답안지 — 같은 결산기의 네이버(FnGuide) 공시값 · 상장 {len(df)}곳 ════")

    def line(label: str, ours: pd.Series, theirs: pd.Series) -> None:
        ok = ours.notna() & theirs.notna() & (ours > 0) & (theirs > 0)
        e = np.log(ours[ok] / theirs[ok]).abs()
        print(f"  {label:<34} n={int(ok.sum()):4d}  |log 차이| 중앙 {e.median():.4f} · "
              f"1% 안 {(e < 0.01).mean() * 100:5.1f}% · 5% 밖 {(e > 0.05).mean() * 100:5.1f}%")

    print("[BPS] 네이버 BPS와 견줌")
    line("S0 지배자본 ÷ 보통주 발행수", df["eq_parent"] / df["issued_c"], df["nv_bps"])
    line("S1 지배자본 ÷ 전 클래스 유통수", df["eq_parent"] / df["out_all"], df["nv_bps"])
    diff = (df["out_all"] / df["issued_c"] - 1).abs() > 0.03
    print(f"  ↓ 두 분모가 3% 넘게 다른 {int(diff.sum())}곳만")
    line("   S0", (df["eq_parent"] / df["issued_c"])[diff], df["nv_bps"][diff])
    line("   S1", (df["eq_parent"] / df["out_all"])[diff], df["nv_bps"][diff])
    print("[순이익] 네이버 '지배주주순이익'(억원)과 견줌")
    line("N0 연결 총순이익", df["ni_total"] / EOK, df["nv_ni_parent"])
    line("N1 지배주주 순이익", df["ni_parent"] / EOK, df["nv_ni_parent"])
    d2 = (df["ni_total"] / df["ni_parent"] - 1).abs() > 0.03
    print(f"  ↓ 두 순이익이 3% 넘게 다른 {int(d2.sum())}곳만")
    line("   N0", (df["ni_total"] / EOK)[d2], df["nv_ni_parent"][d2])
    line("   N1", (df["ni_parent"] / EOK)[d2], df["nv_ni_parent"][d2])
    print("[EPS] 네이버 EPS와 견줌 — 네이버는 평균 **발행**주식수라 정의가 다르다(참고)")
    line("N0·S0 총순이익 ÷ 보통주 발행수", df["ni_total"] / df["issued_c"], df["nv_eps"])
    line("N1·S1 지배순이익 ÷ 전 클래스 유통수", df["ni_parent"] / df["out_all"], df["nv_eps"])
    if args.out:
        df.to_csv(args.out, index=False, encoding="utf-8-sig")
    return 0


# ── 화면 경로 (대형주) ────────────────────────────────────────────────
def live_mode(args, raw_dart: Path) -> int:
    from src.analysis.capital_cost import compute_capital_cost
    from src.analysis.indicators import compute_indicators
    from src.analysis.valuation import compute_valuation
    from src.data.kr_provider import KRProvider
    from src.data.universe_multiples import coefficients_or_none

    coef = coefficients_or_none("KR")
    print(f"\n════ 화면 경로 (TTM · 네이버 계수{'' if coef else ' 없음 — 피어 폴백'}) ════")

    def run(d):
        ind = compute_indicators(d)
        cc = compute_capital_cost(d, rf=0.035, mrp=0.06)
        return ind, compute_valuation(d, ind, r_equity=cc.k_e, warranted_coef=coef)

    def mids(v):
        return {e.method: e.mid for e in v.estimates}

    rows = []
    for code in args.live:
        try:
            d = KRProvider().load(code, peer_count=10)
        except Exception as e:
            print(f"  {code}: 불러오기 실패 — {type(e).__name__}: {e}")
            continue
        ex = load_extra(raw_dart, code, d.shares_outstanding)
        if ex is None:
            print(f"  {code}: 원문 없음 — kr_definition_fetch.py --codes {code}")
            continue
        basis = share_basis(json.loads((raw_dart / f"shares_{code}.json").read_text(encoding="utf-8")),
                            d.shares_outstanding)
        k = (basis[0] / d.shares_outstanding) if basis else 1.0
        phi = min(basis[0] / basis[1], 1.0) if basis and basis[1] > 0 else 1.0
        ex["k1"] = k
        fin = d.financials.copy()
        p = ex["fin"]["ni_parent"].reindex(fin.index)
        fin["net_income"] = p.where(p.notna(), fin["net_income"])
        ttm = d.ttm.copy() if d.ttm is not None else None
        if ttm is not None and "eps" in ttm.index:
            ttm["eps"] = ttm["eps"] / k
        d1 = dataclasses.replace(d, financials=fin, ttm=ttm,
                                 shares_outstanding=d.shares_outstanding * k,
                                 market_cap=d.market_cap * k)
        (i0, v0), (i1, v1) = run(d), run(d1)
        with eps_on_issued({}):          # (나) — PER을 곱하는 EPS만 발행수 기준
            CUR["phi"] = phi
            _, v2 = run(d1)
        m0, m1 = mids(v0), mids(v1)
        eq = d.latest("total_equity")
        f_last = ex["fin"].dropna(subset=["net_income"]).iloc[-1]
        row = {"종목": d.name, "총÷지배": f_last["net_income"] / f_last["ni_parent"]
               if pd.notna(f_last["ni_parent"]) and f_last["ni_parent"] else np.nan,
               "S1": ex["k1"], "S2": ex["k2"],
               "EPS 현행": d.latest("eps"), "EPS 고침": d1.latest("eps"),
               "EPS 네이버": d.official.get("EPS"),
               "BPS 현행": eq / d.shares_outstanding if eq else np.nan,
               "BPS 고침": eq / d1.shares_outstanding if eq else np.nan,
               "BPS 네이버": d.official.get("BPS"),
               "ROE 현행": i0.profitability.get("roe"), "ROE 고침": i1.profitability.get("roe"),
               "종합 현행": v0.fair_mid, "종합 고침": v1.fair_mid, "주가": d.price,
               "판정 현행": v0.verdict, "판정 고침": v1.verdict}
        for ax in AXES:
            a, b = m0.get(ax), m1.get(ax)
            row[f"Δ{ax}"] = (b / a - 1) if (a and b) else np.nan
        row["Δ종합"] = (v1.fair_mid / v0.fair_mid - 1) if (v0.fair_mid and v1.fair_mid) else np.nan
        row["발행÷유통"] = 1 / phi
        row["Δ종합(나)"] = (v2.fair_mid / v0.fair_mid - 1) if (v0.fair_mid and v2.fair_mid) else np.nan
        row["판정(나)"] = v2.verdict
        # 곁가지 E — EV 다리에서 비지배지분을 빼면 그 다리 값이 얼마나 줄어드나
        nci = f_last.get("nci_equity")
        ev_leg = next((pp for pp in v1.relative_parts if pp.get("leg") == "ev_ebitda"), None)
        ebitda = d1.latest("ebitda")
        if ev_leg and ebitda and pd.notna(nci):
            sh = d1.shares_outstanding
            leg = ev_leg["multiple"] * ebitda / sh - (d1.latest("total_debt") or 0) / sh \
                + (d1.latest("cash") or 0) / sh
            row["E: EV다리 변화"] = -(nci / sh) / leg if leg > 0 else np.nan
        rows.append(row)
    if not rows:
        return 1
    df = pd.DataFrame(rows).set_index("종목")
    pd.set_option("display.width", 250, "display.max_columns", 40,
                  "display.float_format", lambda x: f"{x:,.3f}")
    print("\n[주당 값 — 바깥 답안지(네이버·FnGuide)와의 거리]")
    print(df[["총÷지배", "S1", "S2", "EPS 현행", "EPS 고침", "EPS 네이버",
              "BPS 현행", "BPS 고침", "BPS 네이버"]].to_string())
    for nm in ("EPS", "BPS"):
        ok = df[f"{nm} 네이버"].notna() & (df[f"{nm} 네이버"].astype(float) > 0) \
            & (df[f"{nm} 현행"] > 0) & (df[f"{nm} 고침"] > 0)
        a = np.log(df.loc[ok, f"{nm} 현행"] / df.loc[ok, f"{nm} 네이버"].astype(float)).abs()
        b = np.log(df.loc[ok, f"{nm} 고침"] / df.loc[ok, f"{nm} 네이버"].astype(float)).abs()
        print(f"  {nm}: |log(우리÷네이버)| 중앙값 — 현행 {a.median():.3f} → 고침 {b.median():.3f}"
              f"  (가까워진 종목 {(b < a).sum()}/{int(ok.sum())})")
    print("\n[적정가·판정 — N1+S1]")
    print(df[["ROE 현행", "ROE 고침", *[f"Δ{a}" for a in AXES], "Δ종합", "주가",
              "종합 현행", "종합 고침", "판정 현행", "판정 고침"]].to_string())
    print("\n[EPS의 분모 — (가) 유통수(위 표의 Δ종합) 대 (나) EPS만 발행수]")
    print(df[["발행÷유통", "Δ종합", "Δ종합(나)", "판정 고침", "판정(나)"]]
          .rename(columns={"Δ종합": "Δ종합(가)", "판정 고침": "판정(가)"}).to_string())
    if "E: EV다리 변화" in df:
        print("\n[곁가지 E — EV/EBITDA 다리에서 비지배지분을 뺐을 때 그 다리의 변화]")
        print(df[["E: EV다리 변화"]].dropna().to_string())
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backtest-dir", type=Path, default=ROOT / "data" / "backtest")
    ap.add_argument("--year", type=int, default=2025, help="패널 시점(6월 1일)")
    ap.add_argument("--only", nargs="*", help="이 변형만 잰다(이름의 앞부분)")
    ap.add_argument("--refit", action="store_true",
                    help="회귀 계수를 변형마다 다시 적합한다(백테스트 조건). 기본은 고정(화면 조건)")
    ap.add_argument("--live", nargs="*", help="화면 경로로 잴 종목 코드(네트워크 필요)")
    ap.add_argument("--answer-key", action="store_true",
                    help="네이버(FnGuide) 공시 BPS·순이익과 정의를 대조한다(네트워크 필요)")
    ap.add_argument("--out", type=Path, help="종목별 결과 CSV")
    args = ap.parse_args()
    warnings.filterwarnings("ignore")
    raw_dart = args.backtest_dir / "raw_dart"
    if not raw_dart.exists():
        print("raw_dart/가 없다 — scripts/kr_definition_fetch.py를 먼저 돌려라.")
        return 1
    if args.answer_key:
        return answer_key_mode(args, raw_dart)
    return live_mode(args, raw_dart) if args.live else panel_mode(args, raw_dart)


if __name__ == "__main__":
    raise SystemExit(main())
