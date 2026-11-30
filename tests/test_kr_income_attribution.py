"""한국 순이익·자본의 귀속 — 주주 몫과 회사 전체를 가른다 (ADR-0057).

연결재무제표의 `당기순이익`과 `자본총계`는 **비지배지분을 포함한 회사 전체** 값이다.
주가·주당 값·ROE는 **지배주주 몫**끼리 견줘야 하는데, 예전에는 순이익은 전체를, 자본은
지배 몫을 읽어 ROE가 부풀었다(현대차 총순이익 ÷ 지배순이익 = 1.09 · 두산은 부호가 다르다).
"""
from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from src.data import opendart as od


M = 1_000_000      # 금액은 백만원으로 적는다 — 항등식의 허용오차(1,000원)가 원 단위 기준이다


def row(sj, account_id, name, cur, prev=None, prev2=None):
    """DART 원문 한 줄. 금액은 백만원 단위로 받아 원으로 적는다(빈 칸은 None)."""
    won = lambda v: "" if v is None else str(v * M)                      # noqa: E731
    return {"sj_div": sj, "account_id": account_id, "account_nm": name,
            "thstrm_amount": won(cur), "frmtrm_amount": won(prev),
            "bfefrmtrm_amount": won(prev2)}


def parse(rows, base=2024):
    return od._parse_report({"list": rows}, base)


NCI_ON_BS = row("BS", "ifrs-full_NoncontrollingInterests", "비지배지분", 500, 400, 300)


class ParentIncomeTests(unittest.TestCase):
    def test_net_income_is_the_owners_share_and_the_total_is_kept_apart(self):
        out = parse([
            row("IS", "ifrs-full_ProfitLoss", "당기순이익", 1000, 900, 800),
            row("IS", "ifrs-full_ProfitLossAttributableToOwnersOfParent",
                "지배기업 소유주지분", 700, 650, 600),
            row("IS", "ifrs-full_ProfitLossAttributableToNoncontrollingInterests",
                "비지배지분", 300, 250, 200),
        ])
        self.assertEqual(out[2024]["net_income"], 700 * M)
        self.assertEqual(out[2024]["net_income_total"], 1000 * M)
        self.assertEqual(out[2022]["net_income"], 600 * M)
        self.assertEqual(out[2022]["net_income_total"], 800 * M)

    def test_old_reports_carry_the_ifrs_prefix(self):
        # 2015~2018년에 낸 보고서는 계정 코드가 `ifrs_`로 시작한다 — `ifrs-full_`만 보면
        # 코드로는 한 줄도 못 찾는다.
        out = parse([
            row("CIS", "ifrs_ProfitLoss", "당기순이익", 1000),
            row("CIS", "ifrs_ProfitLossAttributableToOwnersOfParent", "지배기업 소유주지분", 700),
            row("CIS", "ifrs_ProfitLossAttributableToNoncontrollingInterests", "비지배지분", 300),
        ], base=2016)
        self.assertEqual(out[2016]["net_income"], 700 * M)

    def test_parent_is_derived_when_only_the_minority_row_has_a_code(self):
        # 지배 줄 없이 비지배 줄만 코드로 있는 보고서가 있다(실측: NAVER 2019).
        out = parse([
            row("IS", "ifrs-full_ProfitLoss", "당기순이익", 1000, 900),
            row("IS", "ifrs-full_ProfitLossAttributableToNoncontrollingInterests",
                "비지배지분", -150, 50),
        ])
        self.assertEqual(out[2024]["net_income"], 1150 * M)
        self.assertEqual(out[2023]["net_income"], 850 * M)

    def test_identity_tells_the_income_split_from_the_comprehensive_income_split(self):
        # 코드가 없으면 이름만 남는데, 순이익의 귀속 줄과 총포괄손익의 귀속 줄은 **이름이 같다.**
        # `지배 + 비지배 = 당기순이익`을 만족하는 쌍이 순이익의 귀속이다.
        out = parse([
            row("CIS", "", "당기순이익", 1000),
            row("CIS", "", "총포괄손익", 1300),
            row("CIS", "", "지배기업 소유주지분", 950),      # 총포괄손익의 귀속 (950+350=1300)
            row("CIS", "", "비지배지분", 350),
            row("CIS", "", "지배기업 소유주지분", 700),      # 순이익의 귀속 (700+300=1000)
            row("CIS", "", "비지배지분", 300),
            NCI_ON_BS,
        ])
        self.assertEqual(out[2024]["net_income"], 700 * M)

    def test_identity_adds_up_continuing_and_discontinued_rows(self):
        # 귀속을 계속영업·중단영업으로 나눠 두 쌍으로 적는 회사가 있다(실측: 사조씨푸드 2019).
        out = parse([
            row("IS", "", "당기순이익", 1000),
            row("IS", "", "계속영업 지배기업 소유주지분", 600),
            row("IS", "", "계속영업 비지배지분", 250),
            row("IS", "", "중단영업 지배기업 소유주지분", 100),
            row("IS", "", "중단영업 비지배지분", 50),
            NCI_ON_BS,
        ])
        self.assertEqual(out[2024]["net_income"], 700 * M)

    def test_without_minority_interest_the_total_is_the_owners_share(self):
        # 별도재무제표나 자회사를 100% 가진 회사 — 귀속 줄이 아예 없다.
        out = parse([row("IS", "ifrs-full_ProfitLoss", "당기순이익", 1000, 900, 800)])
        self.assertEqual(out[2024]["net_income"], 1000 * M)
        self.assertEqual(out[2022]["net_income"], 800 * M)

    def test_unresolved_parent_is_left_out_rather_than_guessed(self):
        # 비지배지분이 있는데 귀속을 못 가려내면 **지배 몫이라고 부르지 않는다.**
        out = parse([row("IS", "ifrs-full_ProfitLoss", "당기순이익", 1000), NCI_ON_BS])
        self.assertTrue(pd.isna(out[2024].get("net_income", np.nan)))
        self.assertEqual(out[2024]["net_income_total"], 1000 * M)


class ParentEquityTests(unittest.TestCase):
    def test_equity_is_the_owners_and_the_total_is_kept_apart(self):
        out = parse([
            row("BS", "ifrs-full_Equity", "자본총계", 5000, 4500),
            row("BS", "ifrs-full_EquityAttributableToOwnersOfParent",
                "지배기업의 소유주에게 귀속되는 자본", 4500, 4100),
            NCI_ON_BS,
        ])
        self.assertEqual(out[2024]["total_equity"], 4500 * M)
        self.assertEqual(out[2024]["equity_total"], 5000 * M)
        self.assertEqual(out[2023]["total_equity"], 4100 * M)

    def test_old_prefix_no_longer_reads_the_group_total_as_owners_equity(self):
        # 예전에는 코드를 못 찾아 한글 이름으로 떨어졌고, 이름이 조금만 달라도 '자본총계'를
        # 지배자본으로 읽었다(실측: 두산 2013~2016 — 9.06조 대 3.04조).
        out = parse([
            row("BS", "ifrs_Equity", "자본총계", 9060),
            row("BS", "ifrs_EquityAttributableToOwnersOfParent", "지배기업 소유주지분", 3040),
            row("BS", "ifrs_NoncontrollingInterests", "비지배지분", 6020),
        ], base=2016)
        self.assertEqual(out[2016]["total_equity"], 3040 * M)
        self.assertEqual(out[2016]["equity_total"], 9060 * M)

    def test_identity_finds_owners_equity_when_codes_are_missing(self):
        out = parse([
            row("BS", "", "자본총계", 9060),
            row("BS", "", "지배기업 소유주지분", 3040),
            row("BS", "", "비지배지분", 6020),
        ])
        self.assertEqual(out[2024]["total_equity"], 3040 * M)

    def test_without_minority_interest_total_equity_is_the_owners(self):
        out = parse([row("BS", "ifrs-full_Equity", "자본총계", 5000, 4500)])
        self.assertEqual(out[2024]["total_equity"], 5000 * M)
        self.assertEqual(out[2024]["equity_total"], 5000 * M)


class SettleAttributionTests(unittest.TestCase):
    def test_unresolved_years_fall_back_to_the_total_and_are_named(self):
        df = pd.DataFrame({"net_income": [700.0, np.nan], "net_income_total": [1000.0, 900.0],
                           "total_equity": [4500.0, np.nan], "equity_total": [5000.0, 4800.0]},
                          index=[2023, 2024])
        out, unresolved = od.settle_attribution(df)
        self.assertEqual(out.at[2024, "net_income"], 900.0)
        self.assertEqual(out.at[2024, "total_equity"], 4800.0)
        self.assertEqual(out.at[2023, "net_income"], 700.0)      # 가려낸 해는 그대로
        self.assertEqual(unresolved, {"net_income": [2024], "total_equity": [2024]})
        self.assertTrue(pd.isna(df.at[2024, "net_income"]))       # 입력은 건드리지 않는다

    def test_nothing_to_report_when_everything_resolved(self):
        df = pd.DataFrame({"net_income": [700.0], "net_income_total": [1000.0]}, index=[2024])
        _, unresolved = od.settle_attribution(df)
        self.assertEqual(unresolved, {"net_income": [], "total_equity": []})


class AssemblyTests(unittest.TestCase):
    """보고서 여러 개를 합친 뒤 — 끝내 못 가려낸 해만 총액으로 메우고 그 해를 적어 둔다."""

    def _financials(self, reports: dict):
        def fake_fetch(key, corp, year, fs_div=None):
            rows = reports.get(year)
            return {"list": rows, "_fs": "CFS"} if rows else None

        cmap = pd.DataFrame({"corp_code": ["00000001"]}, index=["000000"])
        clock = mock.Mock(**{"date.today.return_value": mock.Mock(year=2026)})
        with mock.patch.object(od, "get_api_key", return_value="k"), \
                mock.patch.object(od, "get_corp_code_map", return_value=cmap), \
                mock.patch.object(od, "_fetch_report", side_effect=fake_fetch), \
                mock.patch.object(od, "_dt", clock):
            return od._dart_financials_df.__wrapped__("000000")

    def test_years_nobody_resolved_take_the_total_and_are_listed(self):
        assets = lambda *v: row("BS", "ifrs-full_Assets", "자산총계", *v)        # noqa: E731
        newer = [row("IS", "ifrs-full_ProfitLoss", "당기순이익", 1000, 900, 800),
                 NCI_ON_BS, assets(10, 10, 10)]                     # 귀속을 못 가려낸 보고서
        older = [row("IS", "ifrs-full_ProfitLoss", "당기순이익", 800, 700, 600),
                 row("IS", "ifrs-full_ProfitLossAttributableToOwnersOfParent",
                     "지배기업 소유주지분", 560, 490, 420),
                 NCI_ON_BS, assets(10, 10, 10)]
        df = self._financials({2025: newer, 2022: older})
        self.assertEqual(df.at[2022, "net_income"], 560 * M)       # 가려낸 해 — 지배주주 몫
        self.assertEqual(df.at[2022, "net_income_total"], 800 * M)
        self.assertEqual(df.at[2025, "net_income"], 1000 * M)      # 못 가려낸 해 — 총액으로
        self.assertEqual(df.attrs["ni_unresolved"], [2023, 2024, 2025])

    def test_a_frame_cached_under_the_old_definition_is_not_served(self):
        # 정의가 바뀌기 전에 저장된 캐시(순이익 = 회사 전체)를 그대로 읽으면 하루 동안 —
        # 원천이 실패하면 만료된 뒤에도 — 옛 정의와 새 정의가 섞인다.
        import tempfile
        from src.data import cache

        old = pd.DataFrame({"net_income": [1000.0 * M], "revenue": [1.0]}, index=[2025])
        rows = [row("IS", "ifrs-full_ProfitLoss", "당기순이익", 1000),
                row("IS", "ifrs-full_ProfitLossAttributableToOwnersOfParent",
                    "지배기업 소유주지분", 700),
                row("BS", "ifrs-full_Assets", "자산총계", 10)]

        def fake_fetch(key, corp, year, fs_div=None):
            return {"list": rows, "_fs": "CFS"} if year == 2025 else None

        cmap = pd.DataFrame({"corp_code": ["00000001"]}, index=["000000"])
        clock = mock.Mock(**{"date.today.return_value": mock.Mock(year=2026)})
        with tempfile.TemporaryDirectory() as tmp,                 mock.patch.object(cache, "CACHE_DIR", Path(tmp)),                 mock.patch.object(od, "get_api_key", return_value="k"),                 mock.patch.object(od, "get_corp_code_map", return_value=cmap),                 mock.patch.object(od, "_fetch_report", side_effect=fake_fetch),                 mock.patch.object(od, "_dt", clock):
            old.to_parquet(Path(tmp) / f"{cache._key('dart_fin', ('000000',), {})}.parquet")
            df = od._dart_financials_df("000000")
        self.assertEqual(df.at[2025, "net_income"], 700 * M)

    def test_unresolved_years_reach_the_user_as_a_warning(self):
        df = pd.DataFrame({"net_income": [1000.0], "revenue": [1.0]}, index=[2025])
        df.attrs.update(fs_div="CFS", ni_unresolved=[2025])
        with mock.patch.object(od, "get_api_key", return_value="k"), \
                mock.patch.object(od, "_dart_financials_df", return_value=df):
            _, _, warnings = od.get_dart_financials("000000")
        self.assertEqual(len(warnings), 1)
        self.assertIn("2025", warnings[0])
        self.assertIn("비지배", warnings[0])


class IdentityEveryPeriodTests(unittest.TestCase):
    """항등식은 **기간마다** 확인한다 — 한 해에 맞았다고 다른 해의 값까지 믿지 않는다."""

    def test_a_pair_that_adds_up_only_this_year_does_not_decide_the_other_years(self):
        # 실측: 삼성전기 2016년 보고서. 귀속 쌍이 셋인데 첫 쌍은 당기에만 당기순이익과 맞는다
        # (계속영업이익의 귀속). 그 줄의 전기·전전기 값을 그대로 가져가 2015년이 28배가 됐다.
        out = parse([
            row("CIS", "ifrs_ProfitLoss", "당기순이익", 229, 206, 5089),
            row("CIS", "", "지배기업 소유주지분", 147, 3128, 6828),     # 당기에만 우연히 맞는 줄
            row("CIS", "", "비지배지분", 82, 94, 62),
            row("CIS", "", "지배기업 소유주지분", 147, 112, 5027),      # 세 해 모두 맞는 줄
            row("CIS", "", "비지배지분", 82, 94, 62),
            NCI_ON_BS,
        ], base=2016)
        self.assertEqual(out[2016]["net_income"], 147 * M)
        self.assertEqual(out[2015]["net_income"], 112 * M)
        self.assertEqual(out[2014]["net_income"], 5027 * M)

    def test_a_year_where_nothing_adds_up_is_left_unresolved(self):
        out = parse([
            row("CIS", "", "당기순이익", 229, 206),
            row("CIS", "", "지배기업 소유주지분", 147, 999),            # 전기는 더해도 안 맞는다
            row("CIS", "", "비지배지분", 82, 94),
            NCI_ON_BS,
        ])
        self.assertEqual(out[2024]["net_income"], 147 * M)
        self.assertTrue(pd.isna(out[2023].get("net_income", np.nan)))


class EquityDerivedTests(unittest.TestCase):
    """자본도 순이익처럼 `합계 − 비지배`로 구한다 — 지배자본 줄이 아예 없는 보고서가 있다."""

    def test_owners_equity_is_the_total_less_minority_when_it_has_no_row_of_its_own(self):
        # 실측: CJ·아모레G의 2015·2016년 보고서. 자본총계를 지배자본으로 읽어 한 열 안에서
        # 2016년 11.25조 → 2017년 3.93조로 끊겼다.
        out = parse([row("BS", "ifrs_Equity", "자본총계", 11250, 9860),
                     row("BS", "ifrs_NoncontrollingInterests", "비지배지분", 7400, 6500)],
                    base=2016)
        self.assertEqual(out[2016]["total_equity"], 3850 * M)
        self.assertEqual(out[2015]["total_equity"], 3360 * M)

    def test_the_minority_row_is_found_by_name_when_it_is_the_only_one(self):
        out = parse([row("BS", "", "자본총계", 11250), row("BS", "", "비지배지분", 7400)])
        self.assertEqual(out[2024]["total_equity"], 3850 * M)

    def test_several_minority_rows_are_too_ambiguous_to_subtract(self):
        out = parse([row("BS", "", "자본총계", 11250), row("BS", "", "비지배지분", 7400),
                     row("BS", "", "비지배지분(전환우선주)", 100)])
        self.assertTrue(pd.isna(out[2024].get("total_equity", np.nan)))


class TotalIncomeLookupTests(unittest.TestCase):
    def test_the_old_prefix_code_wins_over_a_lookalike_name(self):
        # 실측(009200 · 2015년 보고서): 코드를 못 봐 이름 부분일치로 떨어졌고
        # '관계기업 당기순이익에 대한 지분'이 먼저 잡혔다(−2.7억 · 실제 +0.8억).
        out = parse([row("CIS", "", "관계기업 당기순이익에 대한 지분", -3),
                     row("CIS", "ifrs_ProfitLoss", "당기순이익(손실)", 8)], base=2015)
        self.assertEqual(out[2015]["net_income_total"], 8 * M)


class MinorityPresenceTests(unittest.TestCase):
    """'비지배지분이 있는가'는 기간마다 본다 — 빈 칸은 없는 것, 부채는 자본이 아니다."""

    INCOME = row("IS", "ifrs-full_ProfitLoss", "당기순이익", 1000, 900)

    def test_a_blank_minority_row_means_there_is_none(self):
        out = parse([self.INCOME,
                     row("BS", "ifrs-full_NoncontrollingInterests", "비지배지분", None)])
        self.assertEqual(out[2024]["net_income"], 1000 * M)        # 못 가려낸 것이 아니다

    def test_a_liability_named_after_minority_interest_is_not_equity(self):
        out = parse([self.INCOME, row("BS", "", "비지배지분부채", 500, 500)])
        self.assertEqual(out[2024]["net_income"], 1000 * M)

    def test_only_the_years_that_have_minority_interest_stay_unresolved(self):
        out = parse([self.INCOME,
                     row("BS", "ifrs-full_NoncontrollingInterests", "비지배지분", 0, 400)])
        self.assertEqual(out[2024]["net_income"], 1000 * M)        # 올해는 비지배지분이 없다
        self.assertTrue(pd.isna(out[2023].get("net_income", np.nan)))


class EquityFallbackIsToldTests(unittest.TestCase):
    def test_years_whose_equity_fell_back_to_the_total_are_named_too(self):
        df = pd.DataFrame({"net_income": [1000.0], "revenue": [1.0]}, index=[2016])
        df.attrs.update(fs_div="CFS", ni_unresolved=[], equity_unresolved=[2016])
        with mock.patch.object(od, "get_api_key", return_value="k"), \
                mock.patch.object(od, "_dart_financials_df", return_value=df):
            _, _, warnings = od.get_dart_financials("000000")
        self.assertEqual(len(warnings), 1)
        self.assertIn("2016", warnings[0])
        self.assertIn("자본총계", warnings[0])


class CodedRowIsCheckedTooTests(unittest.TestCase):
    """계정 코드가 붙어 있어도 **항등식으로 확인한다.**

    중단영업이 있는 회사는 `…AttributableToOwnersOfParent` 코드를 **계속영업이익의 귀속** 줄에
    붙여 공시하는 일이 있다. 그 줄은 비지배 몫과 더해도 당기순이익이 되지 않는다
    (코드로 세 줄이 다 있는 보고서 2,407개 중 33개가 1% 넘게 어긋난다).
    """

    PARENT = "ifrs-full_ProfitLossAttributableToOwnersOfParent"
    MINORITY = "ifrs-full_ProfitLossAttributableToNoncontrollingInterests"

    def test_a_coded_owners_row_that_does_not_add_up_yields_to_the_pair_that_does(self):
        # 실측: 삼성전기 2019년 보고서 — 코드가 붙은 줄은 6,057억, 실제 지배순이익은 5,143억.
        out = parse([
            row("CIS", "ifrs-full_ProfitLoss", "당기순손익", 5280, 6850),
            row("CIS", self.PARENT, "지배기업 소유주지분", 6057, 7761),      # 계속영업이익의 귀속
            row("CIS", self.MINORITY, "비지배지분", 138, 288),
            row("CIS", "", "지배기업 소유주지분", 5142, 6562),               # 당기순손익의 귀속
            row("CIS", "", "비지배지분", 138, 288),
            NCI_ON_BS,
        ])
        self.assertEqual(out[2024]["net_income"], 5142 * M)
        self.assertEqual(out[2023]["net_income"], 6562 * M)

    def test_when_no_pair_adds_up_the_total_less_the_coded_minority_is_used(self):
        # 실측(001140 · 2019년 보고서): 합계 −67 · 코드의 지배 −80 · 비지배 +5. 더하면 −75다.
        out = parse([
            row("CIS", "ifrs-full_ProfitLoss", "당기순이익", -67),
            row("CIS", self.PARENT, "지배기업 소유주지분", -80),
            row("CIS", self.MINORITY, "비지배지분", 5),
            NCI_ON_BS,
        ])
        self.assertEqual(out[2024]["net_income"], -72 * M)

    def test_a_coded_owners_row_stands_when_there_is_nothing_to_check_it_against(self):
        out = parse([row("CIS", "ifrs-full_ProfitLoss", "당기순이익", 1000),
                     row("CIS", self.PARENT, "지배기업 소유주지분", 700), NCI_ON_BS])
        self.assertEqual(out[2024]["net_income"], 700 * M)


if __name__ == "__main__":
    unittest.main()
