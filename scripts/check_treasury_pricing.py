"""시장은 자기주식을 어떻게 값 매기나 — EPS의 분모를 가르는 θ.

    python scripts/check_treasury_pricing.py --raw-dart <수집물>/data/backtest/raw_dart

사전등록: `docs/review/2026-11-30-순이익-주당분모-사전등록.md` **개정 2** — 거기 적힌 것만 잰다.

화면 계수와 같은 사양의 횡단면 회귀에 `x = log(전 클래스 발행수 ÷ 전 클래스 유통수)`를
하나 더 넣어 그 계수 θ를 낸다. 유통주식수 기준 값 매김이면 θ ≈ 1, 발행주식수 기준이면 θ ≈ 0.
PBR 식의 계수는 θ − 1이어야 한다(네이버 BPS가 유통주식수 기준이라).

**회귀를 다시 구현하지 않는다.** 표본 준비와 설계행렬은 `warranted._prep`·`_design_matrix`를
그대로 부르고 열 하나만 붙인다. 표준오차만 여기서 낸다(화면은 표준오차를 쓰지 않는다).

네트워크가 필요하다(네이버 약 2,700회 · DART는 받아 둔 주식총수현황이 없는 종목만).
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.stdout.reconfigure(encoding="utf-8")

import kr_definition_fetch as kf                                      # noqa: E402
import src.analysis.warranted as W                                    # noqa: E402
import src.data.opendart as od                                        # noqa: E402
from src.data import ca_bundle                                        # noqa: E402
from src.data.kr_shares import share_basis                            # noqa: E402
from src.data.naver import fetch_naver_fundamental                    # noqa: E402
from src.data.universe_multiples import LEG_BOUNDS                    # noqa: E402
from src.data.universe import get_kr_listing                          # noqa: E402

ca_bundle.install()

NAVER_WORKERS, DART_WORKERS = 8, 6
Z95 = 1.96


def _naver(code: str) -> dict:
    try:
        nv = fetch_naver_fundamental(code)
    except Exception:
        return {}
    return {k: nv.get(k) for k in ("per", "pbr", "roe_approx", "market_cap")}


def _share_rows(code: str, have: Path, store: Path, key: str, cmap: pd.DataFrame) -> list[dict]:
    """주식총수현황 행. 받아 둔 것(`have`) → 이번에 받은 것(`store`) → DART 순."""
    for folder in (have, store):
        p = folder / f"shares_{code}.json"
        if p.exists():
            return (json.loads(p.read_text(encoding="utf-8")) or {}).get("rows", [])
    if code not in cmap.index:
        return []
    corp = cmap.at[code, "corp_code"]
    corp = corp.iloc[0] if isinstance(corp, pd.Series) else corp
    got = kf.fetch_shares(key, corp, None) or {}        # 한도 초과는 예외로 올라온다
    (store / f"shares_{code}.json").write_text(json.dumps(got, ensure_ascii=False),
                                               encoding="utf-8")
    return got.get("rows", [])


def collect(have: Path, store: Path) -> pd.DataFrame:
    """종목별 (per · pbr · roe · mcap · sector · x). 화면 계수의 모집단과 같다."""
    listing = get_kr_listing()
    pool = listing[listing["is_common"] & listing["Sector"].notna()
                   & listing["Stocks"].notna()]
    codes = list(pool["Code"])
    print(f"모집단: KRX 보통주 {len(codes):,}곳")
    with ThreadPoolExecutor(NAVER_WORKERS) as ex:
        naver = dict(zip(codes, ex.map(_naver, codes)))
    key, cmap = od.get_api_key(), od.get_corp_code_map()
    store.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(DART_WORKERS) as ex:
        shares = dict(zip(codes, ex.map(lambda c: _share_rows(c, have, store, key, cmap), codes)))

    rows = []
    for r in pool.itertuples():
        nv, basis = naver.get(r.Code) or {}, share_basis(shares.get(r.Code) or [], float(r.Stocks))
        rows.append({"code": r.Code, "sector": r.Sector, "mcap": nv.get("market_cap"),
                     "per": nv.get("per"), "pbr": nv.get("pbr"), "roe": nv.get("roe_approx"),
                     "x": float(np.log(basis.issued / basis.outstanding)) if basis else np.nan})
    return pd.DataFrame(rows).set_index("code")


def fit_theta(df: pd.DataFrame, leg: str, bounded: bool = True) -> dict | None:
    """화면의 설계행렬 + x 한 열. θ와 표준오차(HC1 · 고전)를 낸다.

    `bounded`: 화면 계수가 적합 전에 거는 배수 범위(`LEG_BOUNDS` — PER 1~200 · PBR 0.05~20)를
    건다. **처음 잰 것은 이것을 빼먹었다** — 사전등록이 "`_prep`·`_design_matrix`를 그대로
    부른다"고만 적어 그대로 했는데, 화면은 그 앞에서 범위 밖 배수를 버린다
    (`build_coefficients`). 등록한 그대로의 값도 함께 낸다(`bounded=False`).
    """
    if bounded:
        lo, hi = LEG_BOUNDS[leg]
        v = pd.to_numeric(df[leg], errors="coerce")
        df = df[(v > lo) & (v < hi)]
    d = W._prep(df.rename(columns={leg: "multiple"}))
    if d is None:
        return None
    X0, *_ = W._design_matrix(d)
    x = df.loc[d.index, "x"].to_numpy(float)
    X, y = np.column_stack([X0, x]), np.log(d["multiple"].to_numpy(float))
    beta, _res, rank, _sv = np.linalg.lstsq(X, y, rcond=None)
    if rank < X.shape[1]:
        return None
    n, k = X.shape
    e = y - X @ beta
    xtx_inv = np.linalg.inv(X.T @ X)
    classic = xtx_inv * (e @ e / (n - k))
    meat = X.T @ (X * (e ** 2)[:, None])
    hc1 = xtx_inv @ meat @ xtx_inv * (n / (n - k))
    theta, se = float(beta[-1]), float(np.sqrt(hc1[-1, -1]))
    return {"n": n, "k": k, "theta": theta, "se": se, "se_classic": float(np.sqrt(classic[-1, -1])),
            "lo": theta - Z95 * se, "hi": theta + Z95 * se, "resid_sd": float(e.std(ddof=k)),
            "x_sd": float(x.std())}


def verdict(lo: float, hi: float) -> str:
    """사전등록 개정 2의 판정표 — 구간이 0과 1 가운데 무엇을 담는가."""
    has0, has1 = lo <= 0.0 <= hi, lo <= 1.0 <= hi
    if has0 and not has1:
        return "(나) 발행주식수"
    if has1 and not has0:
        return "(가) 유통주식수"
    return "못 가른다"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-dart", type=Path, default=ROOT / "data" / "backtest" / "raw_dart",
                    help="받아 둔 주식총수현황(shares_<코드>.json)이 있는 폴더")
    ap.add_argument("--store", type=Path, default=ROOT / "data" / "backtest" / "shares_theta",
                    help="이번에 새로 받은 주식총수현황을 둘 폴더")
    ap.add_argument("--out", type=Path, help="종목별 표본을 CSV로 남긴다")
    ap.add_argument("--sample", type=Path,
                    help="`--out`으로 남겨 둔 표본으로 다시 잰다(네트워크 없음)")
    args = ap.parse_args()

    if args.sample:
        df = pd.read_csv(args.sample, dtype={"code": str}).set_index("code")
    else:
        df = collect(args.raw_dart, args.store)
    if args.out:
        df.to_csv(args.out, encoding="utf-8-sig")
    got = df["x"].notna()
    print(f"주식총수현황으로 x를 만든 종목: {int(got.sum()):,} · 못 만든 종목(뺀다): {int((~got).sum()):,}")
    use = df[got]
    treasury = 1 - np.exp(-use["x"])                 # 자기주식 ÷ 발행주식수
    print("자기주식 비중 — " + " · ".join(
        f"{int(p * 100)}% 이상 {int((treasury >= p).sum()):,}곳" for p in (0.01, 0.05, 0.10, 0.20))
          + f" · 발행÷유통 기하평균 {float(np.exp(use['x'].mean())):.4f}")

    for bounded, title in ((True, "화면과 같은 배수 범위(LEG_BOUNDS)를 건 것"),
                           (False, "등록한 그대로 — 범위를 걸지 않은 것")):
        out = {}
        print(f"\n[{title}]")
        print(f"{'식':<10}{'표본':>7}{'θ':>9}{'SE(HC1)':>10}{'SE(고전)':>10}{'95% 구간':>20}   판정")
        for leg, shift, label in (("per", 0.0, "PER"), ("pbr", 1.0, "PBR 계수+1")):
            r = fit_theta(use, leg, bounded=bounded)
            if r is None:
                print(f"{label:<10} 적합 실패(표본 부족 또는 랭크)")
                continue
            th, lo, hi = r["theta"] + shift, r["lo"] + shift, r["hi"] + shift
            out[leg] = verdict(lo, hi)
            print(f"{label:<10}{r['n']:>7,}{th:>9.3f}{r['se']:>10.3f}{r['se_classic']:>10.3f}"
                  f"{f'[{lo:+.3f}, {hi:+.3f}]':>20}   {out[leg]}"
                  f"   (잔차 SD {r['resid_sd']:.3f} · x SD {r['x_sd']:.4f})")
        if len(out) == 2:
            clash = {out["per"], out["pbr"]} == {"(가) 유통주식수", "(나) 발행주식수"}
            final = "못 가른다 (두 식이 반대 결론)" if clash else out["per"]
            print(f"사전등록 판정(PER 식 기준 · 두 식이 반대면 '못 가른다'): {final}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
