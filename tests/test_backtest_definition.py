"""백테스트가 화면과 같은 정의로 채점받는가 (ADR-0057).

수집기(`backtest_collect.py`)는 화면과 같은 `_parse_report`를 쓰고, 패널
(`backtest_panel.py`)은 그 시점의 `CompanyData`를 합성해 판정 코드를 그대로 부른다.
정의를 바꿨으면 두 스크립트도 같은 정의 위에 서야 한다 — 채점받은 계산과 돌아가는 계산이
다르면 안 된다(ADR-0044가 한 번 데인 자리다).
"""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from tests.test_kr_income_attribution import M, NCI_ON_BS, row

ROOT = Path(__file__).resolve().parents[1]


def _script(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_under_test",
                                                  ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


collect = _script("backtest_collect")
panel = _script("backtest_panel")

TOTAL = lambda *v: row("IS", "ifrs-full_ProfitLoss", "당기순이익", *v)                 # noqa: E731
PARENT = lambda *v: row("IS", "ifrs-full_ProfitLossAttributableToOwnersOfParent",   # noqa: E731
                        "지배기업 소유주지분", *v)
ASSETS = row("BS", "ifrs-full_Assets", "자산총계", 10, 10, 10)


class AssembleTests(unittest.TestCase):
    def test_an_older_report_that_resolved_beats_a_newer_one_that_did_not(self):
        # 수집기는 2016년 보고서와 바닥(2015년) 보고서를 둘 다 받아 2014·2015년이 겹친다.
        newer = [TOTAL(1000, 900, 800), NCI_ON_BS, ASSETS]            # 귀속을 못 가려낸 보고서
        older = [TOTAL(900, 800, 700), PARENT(630, 560, 490), NCI_ON_BS, ASSETS]
        df = collect.assemble({2016: newer, 2015: older}, "CFS")
        self.assertEqual(df.at[2015, "net_income"], 630 * M)       # 옛 보고서가 가려낸 값
        self.assertEqual(df.at[2015, "net_income_total"], 900 * M)  # 총액은 최신 보고서 것
        self.assertEqual(df.at[2016, "net_income"], 1000 * M)      # 끝내 못 가려낸 해 — 총액
        self.assertEqual(df.attrs["ni_unresolved"], [2016])

    def test_total_debt_is_still_added_up_from_its_parts(self):
        rows = [TOTAL(100), ASSETS,
                row("BS", "ifrs-full_ShorttermBorrowings", "단기차입금", 30),
                row("BS", "ifrs-full_BondsIssued", "사채", 20)]
        df = collect.assemble({2024: rows}, "CFS")
        self.assertEqual(df.at[2024, "total_debt"], 50 * M)


TOTALS = [
    {"se": "보통주", "istc_totqy": "1,000", "tesstk_co": "100", "distb_stock_co": "900"},
    {"se": "우선주", "istc_totqy": "200", "tesstk_co": "0", "distb_stock_co": "200"},
    {"se": "합계", "istc_totqy": "1,200", "tesstk_co": "100", "distb_stock_co": "1,100"},
]


def _synth(meta_extra: dict):
    years = [2021, 2022, 2023]
    fin = pd.DataFrame({
        "net_income": [110.0, 110.0, 110.0], "total_equity": [1100.0] * 3,
        "revenue": [1000.0] * 3,
        "fiscal_end": [pd.Timestamp(y, 12, 31) for y in years],
        "filed": [pd.Timestamp(y + 1, 3, 15) for y in years],
    }, index=years)
    idx = pd.bdate_range(end="2024-05-31", periods=300)
    px = pd.Series(np.full(len(idx), 50.0), index=idx)
    meta = {"shares": 1000.0, "name": "T", "sector": "A", "market": "KR", **meta_extra}
    return panel.synth("000000", fin, px, meta, pd.Timestamp("2024-06-01"), px)


class SynthTests(unittest.TestCase):
    def test_per_share_denominator_is_all_classes_net_of_treasury(self):
        d = _synth({"share_totals": TOTALS})
        self.assertEqual(d.shares_outstanding, 1100.0)
        self.assertEqual(d.shares_issued, 1200.0)
        self.assertEqual(d.market_cap, 1100.0 * 50.0)
        self.assertAlmostEqual(d.latest("eps"), 110.0 / 1100.0)

    def test_without_share_totals_it_stays_on_the_collected_count(self):
        d = _synth({})                                    # 미국 패널 · 주식총수현황이 없는 종목
        self.assertEqual(d.shares_outstanding, 1000.0)
        self.assertIsNone(d.shares_issued)


class SnapshotRowTests(unittest.TestCase):
    """회귀 학습 표본 — 화면의 학습 대상(네이버 PER·PBR)과 같은 정의여야 한다."""

    def test_per_and_roe_use_issued_shares_and_pbr_uses_the_float(self):
        r = panel.snapshot_row(_synth({"share_totals": TOTALS}))
        self.assertAlmostEqual(r["per"], 50.0 / (110.0 / 1200.0))     # 주가 ÷ (순이익 ÷ 발행수)
        self.assertAlmostEqual(r["pbr"], 50.0 / (1100.0 / 1100.0))    # 주가 ÷ (자본 ÷ 유통수)
        self.assertAlmostEqual(r["roe"], (110.0 / 1200.0) / (1100.0 / 1100.0))   # EPS ÷ BPS

    def test_unchanged_when_the_two_counts_are_the_same(self):
        r = panel.snapshot_row(_synth({}))
        self.assertAlmostEqual(r["per"], 50.0 * 1000.0 / 110.0)
        self.assertAlmostEqual(r["roe"], 110.0 / 1100.0)





class ReparseTests(unittest.TestCase):
    """굳혀 둔 원문에서 재무 프레임을 다시 뽑는다 — 네트워크 없이, 수집기와 같은 규칙으로."""

    def setUp(self):
        self.reparse = _script("backtest_reparse")
        recs = []
        for ry, rows in ((2016, [TOTAL(1000, 900, 800), NCI_ON_BS, ASSETS]),
                         (2015, [TOTAL(900, 800, 700), PARENT(630, 560, 490), NCI_ON_BS, ASSETS])):
            recs += [{"report_year": ry, "fs": "CFS", "ord": i, **r} for i, r in enumerate(rows)]
        self.rows = pd.DataFrame(recs)
        self.old_fin = pd.DataFrame(
            {"net_income": [700.0 * M, 800.0 * M, 900.0 * M, 1000.0 * M],
             "filed": pd.to_datetime(["2014-03-20", "2015-03-21", "2016-03-22", "2017-03-23"])},
            index=pd.Index([2013, 2014, 2015, 2016], name="fiscal_year"))
        self.meta = {"code": "000000", "shares": 1000.0, "years": 4, "filed_known": 4}

    def test_it_runs_the_collectors_rule_on_the_stored_rows(self):
        fin, _ = self.reparse.reparse_one(self.rows, self.old_fin, self.meta, TOTALS)
        self.assertEqual(fin.at[2015, "net_income"], 630 * M)          # 지배주주 몫
        self.assertEqual(fin.at[2015, "net_income_total"], 900 * M)

    def test_filing_dates_are_carried_over_not_refetched(self):
        fin, _ = self.reparse.reparse_one(self.rows, self.old_fin, self.meta, TOTALS)
        self.assertEqual(fin.at[2016, "filed"], pd.Timestamp("2017-03-23"))
        self.assertEqual(fin.index.name, "fiscal_year")

    def test_meta_gains_the_share_totals_and_the_input_is_left_alone(self):
        _, meta = self.reparse.reparse_one(self.rows, self.old_fin, self.meta, TOTALS)
        self.assertEqual(meta["share_totals"], TOTALS)
        self.assertEqual(meta["shares"], 1000.0)
        self.assertNotIn("share_totals", self.meta)

    def test_it_refuses_to_overwrite_the_source(self):
        # 원본 raw/는 다른 브랜치·다른 세션도 읽는다 — 그 자리에서 정의를 바꾸면 안 된다.
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / "raw").mkdir()
            self.assertEqual(self.reparse.run(src, src / "raw"), 1)


if __name__ == "__main__":
    unittest.main()
