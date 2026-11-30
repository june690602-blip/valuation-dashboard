"""굳혀 둔 DART 원문에서 백테스트 재무 프레임을 다시 뽑는다 — **네트워크 없이.**

    python scripts/backtest_reparse.py --source <수집물이 있는 data/backtest>

왜 필요한가
-----------
`raw/fin_*.parquet`은 원문이 아니라 `_parse_report`가 뽑은 열이다. 그래서 **정의를 바꾸면
다시 받아야 했다**(DART 8천 회 · 48분). `kr_definition_fetch.py`가 원문 행과 주식총수현황을
`raw_dart/`에 굳혀 두므로, 거기에 수집기와 **같은 함수**(`backtest_collect.assemble`)를 다시
돌리면 된다. 정의가 또 바뀌어도 이 스크립트만 다시 돌린다.

무엇을 만드나
-------------
`<이 저장소>/data/backtest/raw/`에 `backtest_panel.py`가 읽는 세 가지를 쓴다.

    fin_{code}.parquet    원문을 지금의 `_parse_report`로 다시 뽑은 것 · `filed`는 원본에서 옮김
    meta_{code}.json      원본 + `share_totals`(주식총수현황 원문 — 전 클래스 주식수의 재료)
    px_{code}.parquet     원본 그대로 복사

**원본 `raw/`는 덮어쓰지 않는다.** 그 폴더는 다른 브랜치·다른 작업이 같이 읽는다 — 그
자리에서 정의를 바꾸면 남의 패널이 말없이 달라진다. 출력이 원본과 같은 폴더면 멈춘다.

원문이 없는 종목은 **넣지 않는다**(옛 정의의 프레임을 섞지 않으려고). 몇 곳인지 센다.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.stdout.reconfigure(encoding="utf-8")

import backtest_collect as bc                                         # noqa: E402

ROW_KEYS = ("report_year", "fs", "ord")       # `kr_definition_fetch.py`가 원문에 얹은 열


def reparse_one(rows: pd.DataFrame, old_fin: pd.DataFrame, meta: dict,
                share_rows: list[dict]) -> tuple[pd.DataFrame, dict]:
    """종목 하나 — (다시 뽑은 재무 프레임, 새 meta). 입력은 건드리지 않는다."""
    reports = {
        int(ry): [{k: v for k, v in rec.items() if k not in ROW_KEYS}
                  for rec in grp.sort_values("ord").to_dict("records")]
        for ry, grp in rows.groupby("report_year")}
    fin = bc.assemble(reports, str(rows["fs"].iloc[0]))
    # 접수일은 원문 행에 없다(`list.json`에서 따로 받는다) — 원본 프레임에서 옮긴다.
    fin["filed"] = pd.to_datetime(old_fin["filed"].reindex(fin.index), errors="coerce") \
        if "filed" in old_fin.columns else pd.NaT
    fin.index.name = "fiscal_year"
    new_meta = {**meta, "share_totals": share_rows, "years": int(len(fin)),
                "filed_known": int(fin["filed"].notna().sum())}
    return fin, new_meta


def run(source: Path, out: Path) -> int:
    raw, raw_dart = source / "raw", source / "raw_dart"
    if out.resolve() == raw.resolve():
        print(f"출력이 원본과 같은 폴더다({raw}) — 원본은 덮어쓰지 않는다. --out을 다르게 줘라.")
        return 1
    out.mkdir(parents=True, exist_ok=True)
    stats: dict[str, int] = {}
    for meta_p in sorted(raw.glob("meta_*.json")):
        code = meta_p.stem[5:]
        rows_p, fin_p, px_p = (raw_dart / f"rows_{code}.parquet", raw / f"fin_{code}.parquet",
                               raw / f"px_{code}.parquet")
        if not (rows_p.exists() and fin_p.exists() and px_p.exists()):
            stats["원문 없음"] = stats.get("원문 없음", 0) + 1
            continue
        sh_p = raw_dart / f"shares_{code}.json"
        share_rows = (json.loads(sh_p.read_text(encoding="utf-8")) or {}).get("rows", []) \
            if sh_p.exists() else []
        fin, meta = reparse_one(pd.read_parquet(rows_p), pd.read_parquet(fin_p),
                                json.loads(meta_p.read_text(encoding="utf-8")), share_rows)
        if fin.empty:
            stats["빈 프레임"] = stats.get("빈 프레임", 0) + 1
            continue
        fin.to_parquet(out / fin_p.name)
        (out / meta_p.name).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        shutil.copy2(px_p, out / px_p.name)
        key = "다시 뽑음" if share_rows else "다시 뽑음(주식총수현황 없음)"
        stats[key] = stats.get(key, 0) + 1
    print(f"결과: {stats}")
    print(f"저장 위치: {out}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", type=Path, default=ROOT / "data" / "backtest",
                    help="raw/와 raw_dart/가 있는 폴더")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "backtest" / "raw",
                    help="다시 뽑은 것을 쓸 폴더(원본 raw/와 달라야 한다)")
    args = ap.parse_args()
    return run(args.source, args.out)


if __name__ == "__main__":
    raise SystemExit(main())
