"""DART 원문 행과 주식총수현황을 받아 둔다 — **정의를 바꿔도 다시 받지 않게.**

    python scripts/kr_definition_fetch.py --backtest-dir <메인 트리>/data/backtest
    python scripts/kr_definition_fetch.py --codes 005380 000150      # 표본 밖 종목 추가
    python scripts/kr_definition_fetch.py --top 10                   # KRX 시총 상위 보통주

사전등록: `docs/review/2026-11-30-순이익-주당분모-사전등록.md`.

왜 따로 받나
------------
`backtest_collect.py`가 굳혀 둔 `raw/fin_*.parquet`은 이름과 달리 **원문이 아니다** —
`opendart._parse_report`가 뽑아낸 표준 열 17개다. 그래서 "순이익을 어느 계정에서 읽느냐"
같은 **정의**를 바꾸면 캐시로는 잴 수 없고 48분짜리 수집을 통째로 다시 돌려야 했다.
여기서는 응답의 행을 그대로 굳힌다. 같은 행에 `_parse_report`를 다시 돌리면 옛 정의도
새 정의도 네트워크 없이 나온다.

무엇을 받나
-----------
- `rows_<코드>.parquet` — `fnlttSinglAcntAll`의 재무상태표·손익·포괄손익·현금흐름 행.
  받는 사업연도는 `backtest_collect._financials`와 **같은 규칙**이다(같아야 통제가 선다).
- `shares_<코드>.json` — `stockTotqySttus`(주식의 총수 현황). 보통주·우선주 발행주식수,
  자기주식수, 유통주식수.

`raw/`가 아니라 `raw_dart/`에 쓴다 — `backtest_pack.py`가 `raw/`의 지문을 매니페스트에
적으므로, 거기에 파일을 보태면 **남의 패널 비교가 조용히 깨진다**(ADR-0037).

네트워크와 `OPENDART_API_KEY`가 필요하다. 종목별로 굳히므로 끊겨도 이어받는다.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.stdout.reconfigure(encoding="utf-8")

import backtest_collect as bc                                         # noqa: E402
import src.data.opendart as od                                        # noqa: E402

STATEMENTS = ("BS", "IS", "CIS", "CF")
ROW_FIELDS = ("sj_div", "account_id", "account_nm", "thstrm_dt", "frmtrm_dt",
              "bfefrmtrm_dt", "thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")
SHARE_FIELDS = ("se", "istc_totqy", "tesstk_co", "distb_stock_co")
WORKERS, RETRIES, BACKOFF = 6, 3, 3.0
QUOTA_STATUS = "020"            # 요청 제한 초과 — '보고서 없음'(013)과 반드시 가른다


class QuotaExceeded(RuntimeError):
    """DART 일일 한도. 이걸 '없음'으로 삼키면 남은 종목이 전부 빈 채로 굳는다."""


def _get(endpoint: str, params: dict) -> dict:
    for attempt in range(RETRIES):
        try:
            j = requests.get(f"{od.BASE}/{endpoint}", params=params, timeout=40).json()
        except Exception:
            if attempt == RETRIES - 1:
                raise
            time.sleep(BACKOFF * (attempt + 1))
            continue
        if j.get("status") == QUOTA_STATUS:
            raise QuotaExceeded(j.get("message", ""))
        return j
    return {}


def _report(key: str, corp: str, year: int, fs_div: str | None = None) -> dict | None:
    """`opendart._fetch_report`와 같은 규칙(연결 우선) — 한도 초과만 예외로 올린다."""
    for fs in ((fs_div,) if fs_div else ("CFS", "OFS")):
        j = _get("fnlttSinglAcntAll.json", {
            "crtfc_key": key, "corp_code": corp, "bsns_year": str(year),
            "reprt_code": "11011", "fs_div": fs})
        if j.get("status") == "000" and j.get("list"):
            j["_fs"] = fs
            return j
    return None


def fetch_rows(key: str, corp: str, last_year: int | None) -> pd.DataFrame:
    """받은 보고서들의 행. `backtest_collect._financials`의 연도 선택을 그대로 따른다."""
    top = min(2025, last_year if last_year else 2025)
    base, reports = None, {}
    for y in range(top, bc.FLOOR_YEAR + 1, -1):
        j = _report(key, corp, y)
        if j:
            base, reports[y] = y, j
            break
    if base is None:
        return pd.DataFrame()
    fs = reports[base]["_fs"]
    for y in bc._report_years(base)[1:]:
        j = _report(key, corp, y, fs_div=fs)
        if j:
            reports[y] = j
    out = []
    for ry, j in reports.items():
        for i, row in enumerate(j["list"]):
            if row.get("sj_div") not in STATEMENTS:
                continue
            out.append({"report_year": ry, "fs": fs, "ord": i,
                        **{f: str(row.get(f) or "") for f in ROW_FIELDS}})
    return pd.DataFrame(out)


def fetch_shares(key: str, corp: str, last_year: int | None) -> dict | None:
    """가장 최근 사업보고서의 주식총수현황. 숫자가 나오는 첫 해를 쓴다."""
    top = min(2025, last_year if last_year else 2025)
    for y in range(top, max(top - 4, 2015), -1):
        j = _get("stockTotqySttus.json", {"crtfc_key": key, "corp_code": corp,
                                          "bsns_year": str(y), "reprt_code": "11011"})
        rows = [{f: str(it.get(f) or "") for f in SHARE_FIELDS}
                for it in (j.get("list") or [])] if j.get("status") == "000" else []
        if any(od._num(r["istc_totqy"]) > 0 for r in rows
               if not pd.isna(od._num(r["istc_totqy"]))):
            return {"year": y, "rows": rows}
    return None


def _one(code: str, last_year: int | None, key: str, cmap: pd.DataFrame, out: Path) -> str:
    rows_p, sh_p = out / f"rows_{code}.parquet", out / f"shares_{code}.json"
    if rows_p.exists() and sh_p.exists():
        # 기준연도가 달라졌으면(아래 `targets` 참고) 굳힌 것을 믿지 않고 다시 받는다.
        got = int(pd.read_parquet(rows_p, columns=["report_year"])["report_year"].max())
        if last_year is None or got == last_year:
            return "cached"
    if code not in cmap.index:
        return "no_corp_code"
    corp = cmap.at[code, "corp_code"]
    corp = corp.iloc[0] if isinstance(corp, pd.Series) else corp
    rows = fetch_rows(key, corp, last_year)
    if rows.empty:
        return "no_report"
    shares = fetch_shares(key, corp, last_year)
    rows.to_parquet(rows_p)
    sh_p.write_text(json.dumps(shares or {}, ensure_ascii=False), encoding="utf-8")
    return "ok" if shares else "ok_no_shares"


def targets(backtest_dir: Path, codes: list[str], top: int) -> dict[str, int | None]:
    """{코드: 기준 사업보고서 연도}. 패널 표본 + 손으로 준 코드 + 시총 상위.

    패널 표본의 기준연도는 **규칙으로 다시 계산하지 않고 굳혀 둔 `fin_*.parquet`에서 읽는다.**
    폐지 종목 일부는 `last_year` 규칙이 생기기 전에 받아져(이어받기라 다시 안 받았다) 폐지
    뒤에 낸 사업보고서까지 들어 있다 — 국보·쌍용C&E가 그렇다. 규칙대로 다시 받으면 기준
    보고서가 달라져 **정의를 안 바꿔도 값이 달라지고**, 그 차이가 정의 변경의 효과에 섞인다.
    """
    out: dict[str, int | None] = {}
    for meta_p in sorted((backtest_dir / "raw").glob("meta_*.json")):
        code = meta_p.stem[5:]
        fin_p = backtest_dir / "raw" / f"fin_{code}.parquet"
        out[code] = int(pd.read_parquet(fin_p).index.max()) if fin_p.exists() else None
    for c in codes:
        out.setdefault(c.zfill(6), None)
    if top:
        from src.data.universe import get_kr_listing
        L = get_kr_listing()
        L = L[L["is_common"] & (L["Marcap"] > 0)].sort_values("Marcap", ascending=False)
        for c in L["Code"].head(top):
            out.setdefault(c, None)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backtest-dir", type=Path, default=ROOT / "data" / "backtest",
                    help="`raw/`가 있는 폴더 — 워크트리에서는 메인 트리 것을 가리킨다")
    ap.add_argument("--codes", nargs="*", default=[], help="표본 밖 종목 추가")
    ap.add_argument("--top", type=int, default=0, help="KRX 시총 상위 보통주 N곳 추가")
    ap.add_argument("--only-extra", action="store_true", help="패널 표본은 빼고 추가분만")
    args = ap.parse_args()

    key = od.get_api_key()
    if not key:
        print("OPENDART_API_KEY가 없다 — 이 수집은 키 없이는 불가능하다.")
        return 1
    out = args.backtest_dir / "raw_dart"
    out.mkdir(parents=True, exist_ok=True)

    todo = targets(args.backtest_dir, args.codes, args.top)
    if args.only_extra:
        panel = {p.stem[5:] for p in (args.backtest_dir / "raw").glob("meta_*.json")}
        todo = {c: y for c, y in todo.items() if c not in panel}
    print(f"대상 {len(todo)}종목 · DART 예상 호출 약 {len(todo) * 6:,}회 (일일 한도 20,000)")

    cmap = od.get_corp_code_map()
    t0, done, stats = time.time(), 0, {}
    with ThreadPoolExecutor(WORKERS) as ex:
        futs = {ex.submit(_one, c, y, key, cmap, out): c for c, y in todo.items()}
        for f in as_completed(futs):
            try:
                st = f.result()
            except QuotaExceeded as e:
                print(f"\nDART 일일 한도 초과 — 여기서 멈춘다({e}). 내일 다시 돌리면 이어받는다.")
                ex.shutdown(wait=False, cancel_futures=True)
                return 2
            except Exception as e:
                st = f"fail:{type(e).__name__}"
            stats[st] = stats.get(st, 0) + 1
            done += 1
            if done % 100 == 0 or done == len(todo):
                print(f"  {done}/{len(todo)}  {time.time() - t0:.0f}초  {stats}", flush=True)
    print(f"\n결과: {stats}\n저장 위치: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
